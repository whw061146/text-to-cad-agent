"""边/面的可靠枚举与谓词构造。

为什么需要这个模块——三个实测踩过的坑：

1. `Solid.get_edges()` 返回重复边（每条边被相邻两个面各收录一份）：
   立方体返回 24 条，实为 12 条；圆柱返回 5 条，实为 3 条。
   任何"筛完再计数"的逻辑都会被重复边误导。

2. `Edge.get_start_vertex()` 在圆形边上抛异常（圆边只有 1 个顶点）。
   "用端点坐标筛边"这个最直觉的写法，恰好在最需要筛的圆边上失效。
   所以 EdgeInfo 刻意不暴露顶点访问，只给几何量。

3. 谓词只写位置会被前序圆角污染：先对竖棱 fillet(r=3) 之后，
   z=10 平面上会新生成 4 条圆弧，再筛"z=10 的 CIRCLE"就从 1 条变成 5 条，
   导致 fillet 抛 StdFail_NotDone。谓词必须约束【类型 + 位置 + 尺寸】三元组。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

TOL = 1e-6


@dataclass(frozen=True)
class EdgeInfo:
    """一条边的几何摘要。刻意不暴露顶点访问（圆边上会抛异常）。"""

    kind: str          # "line" | "circle" | "other"
    center: tuple      # (x, y, z)
    length: float
    radius: float | None   # 仅圆弧有；直线为 None
    z_min: float
    z_max: float
    edge: object       # 原始 simplecadapi Edge，传给 fillet/chamfer 用

    @property
    def is_vertical(self) -> bool:
        """沿 Z 方向的直线边。用包围盒判断，避开顶点访问。"""
        return self.kind == "line" and (self.z_max - self.z_min) > TOL

    @property
    def is_horizontal(self) -> bool:
        return self.kind == "line" and (self.z_max - self.z_min) <= TOL


@dataclass(frozen=True)
class FaceInfo:
    kind: str          # "plane" | "cylinder" | "other"
    center: tuple
    normal: tuple
    area: float
    tags: tuple        # simplecadapi 自带的方位标签，如 ("top",)
    face: object

    @property
    def faces_up(self) -> bool:
        return self.normal[2] > 0.999

    @property
    def faces_down(self) -> bool:
        return self.normal[2] < -0.999


def _edge_key(cq_edge) -> tuple:
    """几何去重键。用中心点+长度，不用顶点（圆边取不到顶点）。"""
    c = cq_edge.Center()
    return (round(c.x, 4), round(c.y, 4), round(c.z, 4), round(cq_edge.Length(), 4))


_SKIPPED_FACES = 0


def consume_skipped() -> int:
    """取走并清零"上一次枚举跳过的退化面数"。"""
    global _SKIPPED_FACES
    n, _SKIPPED_FACES = _SKIPPED_FACES, 0
    return n


def _raw_edges(solid) -> list:
    """逐面收边，坏面跳过。

    不能直接用 `Solid.get_edges()`：它内部对所有面做一个大 try，
    **任何一个退化面**（`get_outer_wire()` 抛 "list index out of range"）
    都会让整个实体一条边都取不到，异常一路冒到 `cadkit.fillet` 之外，
    把"圆角失败只降级"的保证直接击穿——实测用户端一次生成就是这样整个崩掉的。
    退化面通常只是布尔运算留下的零面积碎片，跳过它不影响其余边的筛选。
    """
    global _SKIPPED_FACES
    out = []
    try:
        face_list = solid.get_faces()
    except Exception:
        _SKIPPED_FACES += 1
        return out
    for face in face_list:
        try:
            wires = [face.get_outer_wire(), *face.get_inner_wires()]
            for w in wires:
                out.extend(w.get_edges())
        except Exception:
            _SKIPPED_FACES += 1
    return out


def edges(solid) -> list[EdgeInfo]:
    """枚举实体的边，已按几何去重。"""
    seen: dict[tuple, EdgeInfo] = {}
    for e in _raw_edges(solid):
        try:
            ce = e.cq_edge
            key = _edge_key(ce)
        except Exception:
            continue          # 退化边取不到中心/长度，跳过而不是崩掉整次枚举
        if key in seen:
            continue

        try:
            gt = ce.geomType()
            kind = "line" if gt == "LINE" else ("circle" if gt == "CIRCLE" else "other")

            radius = None
            if kind == "circle":
                try:
                    radius = ce.radius()
                except Exception:
                    radius = None

            bb = ce.BoundingBox()
            c = ce.Center()
            info = EdgeInfo(
                kind=kind,
                center=(c.x, c.y, c.z),
                length=ce.Length(),
                radius=radius,
                z_min=bb.zmin,
                z_max=bb.zmax,
                edge=e,
            )
        except Exception:
            continue
        seen[key] = info
    return list(seen.values())


def faces(solid) -> list[FaceInfo]:
    """枚举实体的面，已按几何去重。"""
    global _SKIPPED_FACES
    seen: dict[tuple, FaceInfo] = {}
    try:
        face_list = solid.get_faces()
    except Exception:
        _SKIPPED_FACES += 1
        return []
    for f in face_list:
        try:
            cf = f.cq_face
            c = cf.Center()
            key = (round(c.x, 4), round(c.y, 4), round(c.z, 4), round(cf.Area(), 4))
        except Exception:
            _SKIPPED_FACES += 1
            continue
        if key in seen:
            continue

        gt = cf.geomType()
        kind = {"PLANE": "plane", "CYLINDER": "cylinder"}.get(gt, "other")
        try:
            n = cf.normalAt()
            normal = (n.x, n.y, n.z)
        except Exception:
            normal = (0.0, 0.0, 0.0)

        try:
            tags = tuple(f.get_tags())
        except Exception:
            tags = ()

        seen[key] = FaceInfo(kind=kind, center=(c.x, c.y, c.z), normal=normal,
                             area=cf.Area(), tags=tags, face=f)
    return list(seen.values())


# --------------------------------------------------------------------------
# 谓词构造器。设计意图：让"正确写法"比"错误写法"更短——
# all_of(circles(), at_z(10), radius_near(6)) 比手写 lambda 省事，
# 而这个写法天然满足三元组铁律。
# --------------------------------------------------------------------------

Pred = Callable[[EdgeInfo], bool]


def circles() -> Pred:
    return lambda e: e.kind == "circle"


def lines() -> Pred:
    return lambda e: e.kind == "line"


def vertical() -> Pred:
    return lambda e: e.is_vertical


def horizontal() -> Pred:
    return lambda e: e.is_horizontal


def at_z(z: float, tol: float = 1e-4) -> Pred:
    """边整体位于某个 Z 高度（用中心点判断，适用于水平边和圆弧）。"""
    return lambda e: abs(e.center[2] - z) < tol


def z_between(lo: float, hi: float) -> Pred:
    return lambda e: e.z_min >= lo - TOL and e.z_max <= hi + TOL


def radius_near(r: float, tol: float = 0.01) -> Pred:
    """半径约束——防谓词污染的关键。前序圆角生成的新弧半径不同，会被这条滤掉。"""
    return lambda e: e.radius is not None and abs(e.radius - r) < tol


def radius_gt(r: float) -> Pred:
    """用半径把外轮廓和内孔分开，比按位置可靠。"""
    return lambda e: e.radius is not None and e.radius > r


def radius_lt(r: float) -> Pred:
    return lambda e: e.radius is not None and e.radius < r


def longer_than(length: float) -> Pred:
    return lambda e: e.length > length


def shorter_than(length: float) -> Pred:
    return lambda e: e.length < length


def all_of(*preds: Pred) -> Pred:
    return lambda e: all(p(e) for p in preds)


def any_of(*preds: Pred) -> Pred:
    return lambda e: any(p(e) for p in preds)


def not_(pred: Pred) -> Pred:
    return lambda e: not pred(e)


# 面谓词
def face_tagged(*names: str) -> Callable[[FaceInfo], bool]:
    return lambda f: any(n in f.tags for n in names)


def face_up() -> Callable[[FaceInfo], bool]:
    return lambda f: f.faces_up


def face_down() -> Callable[[FaceInfo], bool]:
    return lambda f: f.faces_down


def face_at_z(z: float, tol: float = 1e-4) -> Callable[[FaceInfo], bool]:
    return lambda f: abs(f.center[2] - z) < tol
