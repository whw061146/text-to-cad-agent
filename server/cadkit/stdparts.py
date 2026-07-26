"""标准件库客户端：需要螺钉/轴承/舵机时取真实 STEP，而不是自己捏方块。

**安全边界（这是有意的沙箱放宽，改动前请先读懂）**：
本模块能发网络请求，但 Codex 生成的 build_model.py 不能——它只能 import cadkit。
约束有四条，缺一不可：
  1. host 白名单，只允许 api.step.parts 和 media.githubusercontent.com
  2. 只做 GET，不带任何凭据
  3. 下载内容 sha256 必须与 catalog 记录匹配才落盘
  4. 只写进固定缓存目录，路径由 part_id 白名单字符构成

离线降级三级：缓存命中 → 在线下载 → 参数化占位几何（并记 assumption）。
降级必须可见，不能静默——占位件混进模型而用户不知道，比生成失败更糟。
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .features import assume, note_part, warn

API_ROOT = "https://api.step.parts/v1"
ALLOWED_HOSTS = {"api.step.parts", "media.githubusercontent.com"}
CACHE_DIR = Path(__file__).resolve().parents[2] / ".cache" / "step-parts"
PART_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
TIMEOUT = 20
PROBE_TIMEOUT = 4

_probe_cache: dict[str, bool] = {}


@dataclass(frozen=True)
class PartInfo:
    id: str
    name: str
    category: str
    attributes: dict
    step_url: str
    sha256: str
    byte_size: int

    @classmethod
    def from_json(cls, d: dict) -> "PartInfo":
        return cls(
            id=d["id"], name=d.get("name", d["id"]),
            category=d.get("category", ""), attributes=d.get("attributes", {}) or {},
            step_url=d.get("stepUrl", ""), sha256=d.get("sha256", ""),
            byte_size=int(d.get("byteSize", 0) or 0),
        )


def _check_host(url: str) -> None:
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"host 不在白名单: {host}")


def _get(url: str, timeout: int = TIMEOUT) -> bytes:
    _check_host(url)
    req = urllib.request.Request(url, method="GET",
                                 headers={"User-Agent": "agent-plan-cadkit/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def online(host: str = "api.step.parts") -> bool:
    """探测某个 host 是否可达。API 通不代表 STEP 下得下来——两个 host 要分别探。"""
    if host in _probe_cache:
        return _probe_cache[host]
    url = f"{API_ROOT}/catalog/schema" if host == "api.step.parts" else f"https://{host}/"
    try:
        _get(url, timeout=PROBE_TIMEOUT)
        _probe_cache[host] = True
    except Exception:
        _probe_cache[host] = False
    return _probe_cache[host]


def find_part(query: str, *, category: str | None = None,
              limit: int = 5) -> list[PartInfo]:
    """搜索标准件，只查不下载。"""
    params = {"q": query, "limit": str(limit)}
    if category:
        params["category"] = category
    url = f"{API_ROOT}/parts?" + urllib.parse.urlencode(params)
    try:
        data = json.loads(_get(url))
    except Exception as exc:
        warn(f"标准件搜索失败（{type(exc).__name__}）：{query}")
        return []
    return [PartInfo.from_json(x) for x in data.get("items", [])]


def _cache_paths(part_id: str) -> tuple[Path, Path]:
    if not PART_ID_RE.match(part_id):
        raise ValueError(f"非法 part_id: {part_id!r}")
    return CACHE_DIR / f"{part_id}.step", CACHE_DIR / f"{part_id}.json"


def _fetch_step(info: PartInfo) -> Path | None:
    """取回 STEP 文件路径。缓存命中也要校验 sha256。"""
    step_path, meta_path = _cache_paths(info.id)

    if step_path.exists():
        if not info.sha256 or _sha256(step_path) == info.sha256:
            return step_path
        warn(f"缓存的 {info.id} sha256 不匹配，重新下载")

    if not info.step_url:
        return None
    try:
        blob = _get(info.step_url)
    except Exception as exc:
        warn(f"下载 {info.id} 失败（{type(exc).__name__}）")
        return None

    if info.sha256:
        got = hashlib.sha256(blob).hexdigest()
        if got != info.sha256:
            warn(f"{info.id} sha256 校验失败，拒绝落盘")
            return None

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    step_path.write_bytes(blob)
    meta_path.write_text(json.dumps({
        "id": info.id, "name": info.name, "category": info.category,
        "attributes": info.attributes, "sha256": info.sha256,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return step_path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _import_step(path: Path):
    import cadquery as cq
    from simplecadapi.core import Solid
    return Solid(cq.importers.importStep(str(path)).val())


def load_part(query: str, *, at=(0.0, 0.0, 0.0), rotate_deg: float = 0.0,
              axis=(0.0, 0.0, 1.0), align: str = "bottom"):
    """取一个标准件并摆到位，返回可直接参与布尔的 Solid。

    **align 是必须理解的参数**：标准件的内部原点约定各不相同——
    M3 螺钉的原点在头部支承面（z 从 -12 到 +3，杆朝下），
    608 轴承的原点在几何中心（z 从 -3.5 到 +3.5）。
    直接按零件自身原点定位必然装错位，所以默认 align="bottom"：
    把零件**包围盒底面中心**对齐到 `at`，与 make_box_rsolid 的
    bottom_face_center 语义一致，不用记每个零件的脾气。

    align: "bottom"（默认，底面中心对齐）| "center"（几何中心对齐）
           | "top"（顶面中心对齐）| "origin"（用零件自带原点，不做对齐）

    找不到或离线时返回参数化占位几何，并记一条 assumption。
    """
    import os

    import simplecadapi as scad

    # 回滚开关: 关掉标准件库时全部走参数化占位, 供基准测试做对照
    if os.environ.get("T2C_STDPARTS", "1") == "0":
        return _placeholder(query, at, "标准件库已被 T2C_STDPARTS=0 关闭")

    _warn_if_simplified(query)

    info = None
    cached = _find_cached(query)
    if cached is not None:
        info, step_path = cached
    else:
        hits = find_part(query, limit=1)
        if not hits:
            return _placeholder(query, at, "标准件库查不到该零件")
        info = hits[0]
        step_path = _fetch_step(info)

    if step_path is None:
        return _placeholder(query, at, "STEP 下载失败或校验不通过",
                            attributes=info.attributes if info else None)

    try:
        solid = _import_step(step_path)
    except Exception as exc:
        return _placeholder(query, at, f"STEP 解析失败（{type(exc).__name__}）",
                            attributes=info.attributes if info else None)

    # 尺寸合理性断言：标准件不该有半米大的包围盒，多半是单位或选错件
    bb = solid.cq_solid.BoundingBox()
    if max(bb.xlen, bb.ylen, bb.zlen) > 500:
        return _placeholder(query, at, f"零件包围盒异常（{bb.xlen:.0f}mm），疑似选错",
                            attributes=info.attributes if info else None)

    if rotate_deg:
        solid = scad.rotate_shape(solid, axis, rotate_deg)

    solid = _align_to(solid, at, align)
    note_part(info.id if info else query, "step.parts")
    return solid


def _align_to(solid, at, align: str):
    """把零件按 align 语义摆到 at。旋转之后再算包围盒，顺序不能反。"""
    import simplecadapi as scad

    if align == "origin":
        return scad.translate_shape(solid, at) if at != (0.0, 0.0, 0.0) else solid

    bb = solid.cq_solid.BoundingBox()
    cx = (bb.xmin + bb.xmax) / 2.0
    cy = (bb.ymin + bb.ymax) / 2.0
    if align == "center":
        cz = (bb.zmin + bb.zmax) / 2.0
    elif align == "top":
        cz = bb.zmax
    else:  # bottom
        cz = bb.zmin

    return scad.translate_shape(solid, (at[0] - cx, at[1] - cy, at[2] - cz))


# step.parts 的传动件是**简化圆盘**, 不是真齿形 —— 实测 spur_gear_m1_0_40t_bore3
# 外缘半径 21.00~21.00mm 极差 0.00mm(理论应有 2.25mm 齿高), GT2 带轮和链轮同样为 0。
# 紧固件和轴承是真几何(608 轴承外缘极差 4.25mm, 有内外圈)。
# 拿这些"齿轮"去做传动机构会得到一对光圆盘, 而尺寸校验还会通过——必须提醒。
SIMPLIFIED_FAMILIES = ("gear", "pulley", "sprocket", "timing_belt")


def _warn_if_simplified(query: str) -> None:
    q = query.lower()
    if any(f in q for f in SIMPLIFIED_FAMILIES):
        warn(f"{query}：step.parts 的齿轮/带轮/链轮是**简化圆盘没有齿形**"
             f"（实测外缘极差 0.00mm）。只能当外形占位用；需要真实齿廓请参数化生成。")


def _find_cached(query: str):
    """按 id 直接命中缓存（离线时的主路径）。

    缓存命中**必须**校验 sha256。这条路径是最常走的，早期版本在这里直接
    返回文件而只在下载路径校验，等于把完整性保证漏掉了大半——
    篡改过的缓存会被一直复用。校验不过就返回 None，让上层重新下载。
    """
    if not PART_ID_RE.match(query):
        return None
    step_path, meta_path = _cache_paths(query)
    if not step_path.exists() or not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    expected = meta.get("sha256", "")
    if expected and _sha256(step_path) != expected:
        warn(f"缓存的 {query} sha256 不匹配（可能被篡改或写坏），丢弃缓存重新下载")
        step_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        return None

    return PartInfo(id=meta["id"], name=meta.get("name", ""),
                    category=meta.get("category", ""),
                    attributes=meta.get("attributes", {}),
                    step_url="", sha256=expected,
                    byte_size=0), step_path


def _placeholder(query: str, at, reason: str, attributes: dict | None = None):
    """参数化占位几何。

    不是"捏个方块"——按 attributes 里的 thread/lengthMm 生成合规近似，
    这样即便降级了，装配尺寸链仍然大致成立。
    """
    import simplecadapi as scad

    attrs = attributes or {}
    thread = str(attrs.get("thread") or "")
    length = _num(attrs.get("lengthMm")) or _guess_length(query) or 12.0
    dia = _thread_dia(thread) or _guess_dia(query) or 3.0

    shaft = scad.make_cylinder_rsolid(dia / 2.0, length)
    head = scad.make_cylinder_rsolid(dia * 0.9, dia)
    head = scad.translate_shape(head, (0, 0, length))
    part = scad.union_rsolid(shaft, head)
    if at != (0.0, 0.0, 0.0):
        part = scad.translate_shape(part, at)

    assume(f"标准件 {query}", f"参数化占位几何（φ{dia:.1f}×{length:.0f}mm）", reason)
    note_part(query, "placeholder")
    return part


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _thread_dia(thread: str) -> float | None:
    m = re.match(r"[Mm](\d+(?:\.\d+)?)", thread or "")
    return float(m.group(1)) if m else None


def _guess_dia(query: str) -> float | None:
    m = re.search(r"[Mm](\d+(?:\.\d+)?)", query)
    return float(m.group(1)) if m else None


def _guess_length(query: str) -> float | None:
    m = re.search(r"[xX×](\d+(?:\.\d+)?)", query)
    return float(m.group(1)) if m else None
