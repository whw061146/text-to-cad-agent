"""导出包装：STL 网格化后自动修复。

为什么需要：OCC 把 B-rep 网格化成三角面时会偶发**零面积退化三角形**，
一个就足以让 trimesh 判定不水密，而校验器把不水密当硬失败。
实测下载的 M3 螺钉 STEP 在 OCC 层面 BRepCheck 完全有效，
导出 STL 却带 1 个退化面 → 不水密 → 整次生成失败。
加细网格容差没用（8535 面仍不水密），但导出后修一次就干净了。
"""

from __future__ import annotations

from .features import warn


def export_stl(solid, path: str, *, repair: bool = True) -> dict:
    """导出 STL，默认自动修复退化面并校验水密性。

    返回一个小报告，build_model.py 可以打印出来供排查。
    """
    import simplecadapi as scad

    scad.export_stl(solid, path)
    if not repair:
        return {"path": path, "repaired": False}

    try:
        import trimesh
    except ImportError:
        return {"path": path, "repaired": False, "note": "trimesh 不可用，跳过修复"}

    mesh = trimesh.load(path, force="mesh")
    before = {"faces": len(mesh.faces), "watertight": bool(mesh.is_watertight)}
    if before["watertight"]:
        return {"path": path, "repaired": False, **before}

    # 顺序很关键：碎片剔除必须在 merge_vertices 之前做。
    # merge_vertices 会按距离把碎片焊到主体上，此时 split() 看不见它，
    # 但 STL 导出再载入后按顶点身份重新分块，碎片又冒出来 —— 校验照样失败。
    fixed, dropped = _drop_slivers(mesh.copy(), trimesh)
    fixed.process(validate=True)
    fixed.merge_vertices()
    try:
        trimesh.repair.fill_holes(fixed)
        trimesh.repair.fix_normals(fixed)
    except Exception:
        pass

    if not fixed.is_watertight:
        warn(f"{path}：网格修复后仍不水密（{len(fixed.faces)} 面），"
             f"几何本身可能有问题，不只是网格化瑕疵")
        return {"path": path, "repaired": False, **before}

    fixed.export(path)
    removed = before["faces"] - len(fixed.faces)
    if removed:
        warn(f"{path}：修掉 {removed} 个退化面后恢复水密")
    return {"path": path, "repaired": True, "faces": len(fixed.faces),
            "watertight": True, "removed_faces": removed,
            "dropped_slivers": dropped}


# 碎片判定阈值：任一方向尺寸小于 0.3mm 且体积占比不到千分之一。
# 定得很保守——宁可漏掉也不能误删真实零件。可动装配件的各 link 都远大于这个尺度。
SLIVER_MAX_EXTENT_MM = 0.3
SLIVER_MAX_VOLUME_RATIO = 1e-3


def _drop_slivers(mesh, trimesh):
    """丢掉布尔运算残留的零厚度碎片。

    「存在 N 个互不相连的实体」是历史上排第一的失败模式，其中相当一部分不是
    真的装配错位，而是布尔在交界处留下一片 0.0×0.7×0.1mm 的零厚度碎片——
    几何上毫无意义，却足以让「单连通体」校验失败并烧掉一次重试预算。

    只删「小到不可能是有意几何」的部分，且一定 warn，不静默。
    """
    try:
        parts = mesh.split(only_watertight=False)
    except Exception:
        return mesh, 0
    if len(parts) <= 1:
        return mesh, 0

    volumes = [abs(p.volume) for p in parts]
    biggest = max(volumes) if volumes else 0.0
    if biggest <= 0:
        return mesh, 0

    keep, dropped = [], 0
    for part, vol in zip(parts, volumes):
        extents = part.extents
        # 零体积的开放薄片(单三角形之类)也算碎片——它没有厚度,
        # 不可能是有意几何, 但会被校验器当成一个游离组件。
        negligible = (vol < biggest * SLIVER_MAX_VOLUME_RATIO
                      and (min(extents) < SLIVER_MAX_EXTENT_MM or vol <= 0))
        if negligible:
            dropped += 1
            warn(f"丢弃布尔残留碎片：尺寸 "
                 f"{extents[0]:.2f}×{extents[1]:.2f}×{extents[2]:.2f}mm，"
                 f"体积占比 {vol / biggest:.2e}")
        else:
            keep.append(part)

    if not dropped or not keep:
        return mesh, 0
    return (keep[0] if len(keep) == 1 else trimesh.util.concatenate(keep)), dropped
