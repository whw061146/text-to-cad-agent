#!/usr/bin/env python
"""模型完整性校验: validate_model.py [--assembly <assembly.json>] <model.stl> [...]

对每个 STL 检查: 可解析 / 水密 / 体积>0 / 独立连通体个数==1(组件必须连接在一起)。
对 URDF 检查: XML 可解析 / joint 引用的 link 都存在 / mesh 文件都存在。
输出一个 JSON 报告到 stdout, 总体通过时 ok=true。

--assembly 模式: 真实装配体的零件是**接触而非相交**的, 合并预览天然就是多个
连通块, 拿单体那套"必须 1 个连通体"去卡它必然误判。给出 --assembly 时:
  - model.stl 的多连通体不再算失败(仍记录 components 供参考);
  - 改为逐件校验 parts/*.stl, 每件必须水密、体积为正;
  - 零件数与 assembly.json 声明不符 → 失败。
不给该参数时行为与改前完全一致, 既有跑批零影响。
"""
import json
import sys
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path

# stdout 是机器读的 JSON 通道。trimesh 算退化网格时会往 stderr 打
# RuntimeWarning, 而调用方(generator._run)把 stderr 合流进了 stdout ——
# 一条警告就能让 json.loads 整体失败, 反馈退化成一坨原始 JSON(实测烧掉过一轮)。
warnings.filterwarnings("ignore")


def describe(part, index: int) -> dict:
    lo, hi = part.bounds.tolist()
    return {
        "组件": index,
        "min": [round(float(v), 1) for v in lo],
        "max": [round(float(v), 1) for v in hi],
        "尺寸": [round(float(hi[k] - lo[k]), 1) for k in range(3)],
    }


def check_stl(path: Path, allow_multi: bool = False) -> dict:
    r = {"file": path.name, "type": "stl", "ok": False}
    try:
        import trimesh
        mesh = trimesh.load(str(path), force="mesh")
        parts = mesh.split(only_watertight=False)

        # 空心闭合体(盒子/瓶子/外壳)的内腔表面在拓扑上是独立的面连通块,
        # split() 会把它算成一个"组件"——但它是合法的内部空腔, 不是散落零件。
        # (笔筒这类顶部开口的容器不受影响: 内外表面在开口边缘连成一片, 本来就只有 1 块。)
        #
        # 判定内腔要同时满足两条: 体积为负(法线朝内) 且 被某个实体完全包住。
        # 只看体积符号不够——网格不水密时体积符号本就不可靠, 一块碰巧算出负体积的
        # 游离碎片会被误当成内腔放行。
        solids = [p for p in parts if p.volume > 0]

        # 用包围盒判断"被包住"是近似的(盒内不等于体内), 但够用:
        # 形状正常的游离零件法线朝外、体积为正, 根本走不到这里就被算进 solids;
        # 能走到这里的负体积块只可能是真内腔, 或者畸形网格——后者已被水密检查拦下。
        def enclosed_by_a_solid(part) -> bool:
            lo, hi = part.bounds
            for s in solids:
                slo, shi = s.bounds
                if all(slo[k] <= lo[k] and hi[k] <= shi[k] for k in range(3)):
                    return True
            return False

        cavities = [p for p in parts
                    if p.volume <= 0 and enclosed_by_a_solid(p)]
        # 体积非正但不被包住的 = 游离碎片, 和实体一样要报出来
        strays = [p for p in parts if p.volume <= 0 and not enclosed_by_a_solid(p)]
        solids = solids + strays

        r.update({
            "watertight": bool(mesh.is_watertight),
            "volume_mm3": round(float(mesh.volume), 2),
            "components": len(solids) if solids else 1,
            "internal_cavities": len(cavities),
            "bbox_mm": [round(float(x), 1) for x in mesh.extents],
        })
        problems = []
        if not r["watertight"]:
            problems.append("网格不水密(有开口/自交)")
        if r["volume_mm3"] <= 0:
            problems.append("体积非正")
        if r["components"] > 1:
            # 逐块报告位置和尺寸，生成端据此能看出哪一块浮空、离主体多远。
            described = [describe(p, i + 1) for i, p in enumerate(solids[:6])]
            r["component_bounds"] = described
            if allow_multi:
                # 装配体的合并预览本就该是多块，这是正常形态不是缺陷。
                r["multi_component_allowed"] = True
            else:
                problems.append(
                    f"存在 {r['components']} 个互不相连的实体（各实体包围盒: {described}）"
                )
        r["problems"] = problems
        r["ok"] = not problems
    except Exception as e:
        r["problems"] = [f"校验时出错: {type(e).__name__}: {e}"]
    return r


def check_urdf(path: Path) -> dict:
    r = {"file": path.name, "type": "urdf", "ok": False, "problems": []}
    try:
        root = ET.parse(path).getroot()
        links = {l.get("name") for l in root.findall("link")}
        r["links"] = sorted(links)
        r["joints"] = []
        for j in root.findall("joint"):
            r["joints"].append(j.get("name"))
            for tag in ("parent", "child"):
                el = j.find(tag)
                ref = el.get("link") if el is not None else None
                if ref not in links:
                    r["problems"].append(f"joint {j.get('name')} 的 {tag} 引用了不存在的 link: {ref}")
        for m in root.iter("mesh"):
            fn = (m.get("filename") or "").replace("package://", "")
            if fn and not (path.parent / fn).exists():
                r["problems"].append(f"mesh 文件不存在: {fn}")
        if not links:
            r["problems"].append("URDF 中没有 link")
        r["ok"] = not r["problems"]
    except Exception as e:
        r["problems"] = [f"URDF 解析失败: {e}"]
    return r


# 关节相连的两个 link 允许咬合到多大：取较小件体积的比例。
# 转动关节本来就是"轴插进孔""叉架夹住凸台"，简化建模下相邻 link 必然重叠——
# 不重叠反而会在关节处露出缝隙、一转就散架。实测机械臂的关节咬合量在
# 较小件体积的 1%~5%，25% 足够宽松，又能拦住"整条小臂陷进大臂里"的真错误。
JOINT_FIT_MAX_RATIO = 0.25


def joint_pairs(paths: list[Path]) -> set[frozenset]:
    """从 URDF 里取出所有 (parent, child) link 对。"""
    pairs = set()
    for p in paths:
        if p.suffix.lower() != ".urdf" or not p.exists():
            continue
        try:
            root = ET.parse(p).getroot()
        except Exception:
            continue
        for j in root.findall("joint"):
            a = j.find("parent"), j.find("child")
            if a[0] is None or a[1] is None:
                continue
            pa, ch = a[0].get("link"), a[1].get("link")
            if pa and ch:
                pairs.add(frozenset((pa, ch)))
    return pairs


def _norm_link(name: str) -> str:
    """归一化零件 id / URDF link 名，让两套命名能对上。

    实测生成的代码里，装配零件叫 base / gripper / finger，同一个东西在 URDF
    里叫 base_link / gripper_link / finger_left_link（左右指镜像各一个 link，
    装配侧合并成一件）。所以要去掉 link_ 前后缀，再去掉左右侧缀。
    """
    s = (name or "").lower().strip()
    for pre in ("link_",):
        s = s.removeprefix(pre)
    for suf in ("_link", "_joint"):
        s = s.removesuffix(suf)
    for suf in ("_left", "_right", "_l", "_r"):
        s = s.removesuffix(suf)
    return s


def _same_link(part_id: str, link: str) -> bool:
    """零件 id 与 URDF link 名是否指同一个部件。"""
    if not part_id or not link:
        return False
    return _norm_link(part_id) == _norm_link(link)


def is_joint_pair(a: str, b: str, pairs: set[frozenset]) -> bool:
    """零件 a、b 是否由某个 URDF 关节直接相连。"""
    for pair in pairs:
        if len(pair) != 2:
            continue
        x, y = tuple(pair)
        if ((_same_link(a, x) and _same_link(b, y))
                or (_same_link(a, y) and _same_link(b, x))):
            return True
    return False


def check_assembly(path: Path, jpairs: set[frozenset] | None = None) -> tuple[dict, list[dict]]:
    """校验 assembly.json 本身, 并逐件校验它声明的零件网格。

    返回 (装配报告, 各零件报告)。零件才是装配体里真正该"每件都是合法实体"的
    对象——合并预览是多块反而正常, 所以硬判据整体搬到零件粒度上来。
    """
    r = {"file": path.name, "type": "assembly", "ok": False, "problems": []}
    part_reports: list[dict] = []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        r["problems"] = [f"assembly.json 解析失败: {e}"]
        return r, part_reports

    parts = doc.get("parts") or []
    r["parts"] = len(parts)
    r["order"] = doc.get("order") or []
    checks = doc.get("checks") or {}
    r["mates_verified"] = checks.get("mates_verified")
    r["mates_total"] = checks.get("mates_total")

    if not parts:
        r["problems"].append("assembly.json 里没有任何零件")

    ids = {p.get("id") for p in parts}
    missing_order = [x for x in r["order"] if x not in ids]
    if missing_order:
        r["problems"].append(f"装配顺序引用了不存在的零件: {missing_order}")
    if len(r["order"]) != len(parts):
        r["problems"].append(
            f"装配顺序有 {len(r['order'])} 项, 但零件有 {len(parts)} 个")

    for p in parts:
        mesh = p.get("mesh")
        if not mesh:
            r["problems"].append(f"零件 {p.get('id')} 没有导出网格")
            continue
        mp = path.parent / mesh
        if not mp.exists():
            r["problems"].append(f"零件网格不存在: {mesh}")
            continue
        pr = check_stl(mp)
        pr["part_id"] = p.get("id")
        part_reports.append(pr)

    # 干涉要驱动重试（所以进 problems, ok=False）, 但和"零件本身几何非法"不是
    # 一个量级: 每个零件都水密、只是摆位重叠了。单独记一份, 让 generator 在
    # 重试轮次用尽时能退而求其次交付带告警的模型, 而不是给用户一片空白。
    structural = len(r["problems"])
    jpairs = jpairs or set()
    vol_by_id = {pr.get("part_id"): pr.get("volume_mm3") or 0 for pr in part_reports}
    real_hits, joint_fits = [], []
    for hit in checks.get("interference") or []:
        a, b = hit.get("a"), hit.get("b")
        smaller = min(vol_by_id.get(a, 0), vol_by_id.get(b, 0))
        ratio = (hit.get("volume_mm3") or 0) / smaller if smaller else 1.0
        # 关节相连的一对 link 咬合是设计意图, 不是错误(见 JOINT_FIT_MAX_RATIO)
        if is_joint_pair(a, b, jpairs) and ratio <= JOINT_FIT_MAX_RATIO:
            joint_fits.append({**hit, "ratio": round(ratio, 4)})
            continue
        real_hits.append(hit)
    for hit in real_hits:
        r["problems"].append(
            f"零件 {hit.get('a')} 与 {hit.get('b')} 干涉 "
            f"{hit.get('volume_mm3')}mm³（阈值 {hit.get('limit_mm3')}mm³）")
    if joint_fits:
        r["joint_fits"] = joint_fits          # 关节咬合: 记录但不算问题
    r["interference_count"] = len(real_hits)
    r["structural_ok"] = structural == 0

    # 配合校验不过不算硬失败——它是"装配声明与几何不符"的信号, 回传给模型
    # 让它下一轮修, 但不该因此判定整个模型不可用。
    bad_mates = [m for m in (doc.get("mates") or []) if m.get("verified") is False]
    if bad_mates:
        r["unverified_mates"] = [
            {"a": m.get("a"), "b": m.get("b"), "type": m.get("type"),
             "deviation_mm": m.get("deviation_mm"), "note": m.get("note")}
            for m in bad_mates
        ]

    r["ok"] = not r["problems"]
    return r, part_reports


def main() -> None:
    args = sys.argv[1:]
    assembly_path = None
    if "--assembly" in args:
        i = args.index("--assembly")
        if i + 1 >= len(args):
            print(json.dumps({"ok": False, "error": "--assembly 需要给出文件路径"}))
            sys.exit(1)
        assembly_path = Path(args[i + 1])
        args = args[:i] + args[i + 2:]

    if not args:
        print(json.dumps({"ok": False, "error": "用法: validate_model.py [--assembly <json>] <文件...>"}))
        sys.exit(1)

    # 先把 URDF 的关节关系读出来: 关节相连的 link 之间咬合是设计意图,
    # 不能按静态装配的"零件不许相交"去判(可动件因此长期误判为失败)。
    jpairs = joint_pairs([Path(a) for a in args])

    reports = []
    if assembly_path is not None:
        if not assembly_path.exists():
            reports.append({"file": str(assembly_path), "ok": False,
                            "problems": ["assembly.json 不存在"]})
        else:
            asm, part_reports = check_assembly(assembly_path, jpairs)
            reports.append(asm)
            reports.extend(part_reports)

    for arg in args:
        p = Path(arg)
        if not p.exists():
            reports.append({"file": arg, "ok": False, "problems": ["文件不存在"]})
        elif p.suffix.lower() == ".urdf":
            reports.append(check_urdf(p))
        else:
            # 装配模式下, 合并预览允许多连通体
            reports.append(check_stl(p, allow_multi=assembly_path is not None))

    print(json.dumps({"ok": all(x["ok"] for x in reports), "reports": reports},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
