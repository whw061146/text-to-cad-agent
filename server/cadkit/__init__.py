"""cadkit —— 给 Codex 生成的 build_model.py 用的精加工助手。

为什么存在：选边去重、降级重试、抽壳绕过、标准件下载都是纯样板代码，
让模型每次现写就是每次都有概率写错；而且速查表进每一次重试的 prompt，
把套路沉淀成受测试的库能显著缩短它。

典型用法：

    import simplecadapi as scad
    import cadkit

    # 阶段 1：主体（所有布尔在这里做完）
    part = scad.union_rsolid(base, boss)
    part = scad.cut_rsolid(part, hole)

    # 阶段 2：精加工（顺序：大圆角 → 小圆角 → 倒角）
    part = cadkit.fillet(part, cadkit.all_of(
        cadkit.lines(), cadkit.vertical(), cadkit.longer_than(8)), 3.0)
    part = cadkit.fillet(part, cadkit.all_of(
        cadkit.circles(), cadkit.at_z(10), cadkit.radius_near(6)), 1.5)
    part = cadkit.chamfer(part, cadkit.all_of(
        cadkit.circles(), cadkit.radius_near(2.25)), 0.4)
"""

from .features import (
    assume,
    chamfer,
    cut,
    fillet,
    hollow,
    note_part,
    report,
    union,
    warn,
)
from .features import reset as _reset_features
from .assembly import export_assembly, mate, part, reset_assembly
from .exporting import export_stl


def reset() -> None:
    """清空所有模块级状态。

    必须同时清 warnings 和装配注册表：同一进程里连着跑两个 build_model.py 时,
    上一次的零件残留在注册表里会让这一次的装配凭空多出几件。
    """
    _reset_features()
    reset_assembly()
from .stdparts import PartInfo, find_part, load_part, online
from .selectors import (
    EdgeInfo,
    FaceInfo,
    all_of,
    any_of,
    at_z,
    circles,
    edges,
    face_at_z,
    face_down,
    face_tagged,
    face_up,
    faces,
    horizontal,
    lines,
    longer_than,
    not_,
    radius_gt,
    radius_lt,
    radius_near,
    shorter_than,
    vertical,
    z_between,
)

__all__ = [
    "EdgeInfo", "FaceInfo",
    "edges", "faces",
    "circles", "lines", "vertical", "horizontal",
    "at_z", "z_between", "radius_near", "radius_gt", "radius_lt",
    "longer_than", "shorter_than", "all_of", "any_of", "not_",
    "face_tagged", "face_up", "face_down", "face_at_z",
    "fillet", "chamfer", "hollow", "cut", "union",
    "PartInfo", "find_part", "load_part", "online", "export_stl",
    "warn", "assume", "note_part", "report", "reset",
    "part", "mate", "export_assembly", "reset_assembly",
]
