"""零件级装配：注册表、配合校验、装配导出。

为什么是注册式而不是末尾声明一个 PARTS 字典：漏报是**静默失败**。
模型可能建了 5 个中间实体最后只报 3 个，而末尾声明既看不出漏了什么，
也没法在建模途中就发现配合关系不成立。零件建出来的那一刻就登记，
mate() 调用时立刻回测，失败信息能直接进下一轮 prompt。

设计原则与 features.py 一致——**装配能力永远不能让整次生成失败**。
配合校验不通过只记 verified=false 并 warn；export_assembly() 内部出任何
异常都退化成单体导出，让生成照常成功，展示降级为静态预览。
"""

from __future__ import annotations

import json
import math

from .features import assume, warn

# 模块级注册表。与 _WARNINGS 一样, 每次执行 build_model.py 前由 reset() 清空。
_PARTS: list[dict] = []
_MATES: list[dict] = []
_SOLIDS: dict[str, object] = {}
# 已流式导出的零件: id → 导出时的 solid 对象。export_assembly() 靠对象同一性
# 判断能否直接复用登记时写出的 STL, 避免全部重新网格化一遍。
_STREAMED: dict[str, object] = {}

LIVE_MANIFEST = "parts_live.json"
LIVE_PARTS_DIR = "parts"

# 配合校验容差。0.5mm 是工程上的"贴合"尺度: 比它小的间隙在装配图上看不出来,
# 比它大就是真的没对上。标准件间隙配合通常在 0.1mm 量级, 落在容差内。
DEFAULT_TOL_MM = 0.5

# 干涉判据不能取 0: 标准件按设计要沉入主体 0.5~1mm 才能保证连通,
# 那部分重叠是有意的。只报"大到不可能是有意设计"的干涉。
INTERFERENCE_MIN_MM3 = 1.0
INTERFERENCE_VOLUME_RATIO = 0.001

# 过盈配合 vs 真碰撞: 光看体积会把压装误判成干涉。轴承压进座孔, 沿整圈
# 接触面重叠 0.15mm, 体积就有 70mm³ —— 但那是**设计意图**, 不是装不进去。
# 判据用重叠的**深度**: 薄壳状的大面积重叠是配合, 厚实的重叠才是碰撞。
FIT_MAX_DEPTH_MM = 0.5

VALID_MATE_TYPES = {"coaxial", "on_face", "touch"}


def reset_assembly() -> None:
    _PARTS.clear()
    _MATES.clear()
    _SOLIDS.clear()
    _STREAMED.clear()


def part(part_id: str, solid, desc: str = "", source: str = "modeled") -> object:
    """登记一个零件。返回传入的 solid, 方便链式写法。

    重复 id 会覆盖并 warn——同名多半是模型笔误, 静默覆盖会让装配少一件。
    """
    if not isinstance(part_id, str) or not part_id:
        warn("cadkit.part: 零件 id 必须是非空字符串, 已忽略这次登记")
        return solid
    if part_id in _SOLIDS:
        warn(f"cadkit.part: 零件 id「{part_id}」重复登记, 后一个覆盖前一个")
        _PARTS[:] = [p for p in _PARTS if p["id"] != part_id]
    _SOLIDS[part_id] = solid
    _PARTS.append({"id": part_id, "desc": desc or part_id, "source": source})
    _stream_part(part_id)
    return solid


def _stream_part(part_id: str) -> None:
    """登记瞬间就把这一件导出并更新 parts_live.json。

    这是"让用户看着零件一件件长出来"的数据源: 前端 1.5 秒轮询一次进度,
    读到新条目就把网格流式加载进场景。单件建模动辄几十秒, 没有这条通道,
    用户面对的就是几分钟的黑屏后一次性蹦出全部。

    出任何错都只 warn —— 直播断了不能影响录播(export_assembly 会重新导)。
    """
    import os

    try:
        from .exporting import export_stl

        os.makedirs(LIVE_PARTS_DIR, exist_ok=True)
        mesh_rel = f"{LIVE_PARTS_DIR}/{part_id}.stl"
        export_stl(_SOLIDS[part_id], mesh_rel)
        _STREAMED[part_id] = _SOLIDS[part_id]

        entries = []
        for i, p in enumerate(_PARTS):
            pid = p["id"]
            if pid not in _STREAMED:
                continue
            e = {"id": pid, "desc": p["desc"], "seq": i,
                 "mesh": f"{LIVE_PARTS_DIR}/{pid}.stl"}
            try:
                s = _cq_solid(pid)
                bb = s.BoundingBox()
                e["volume_mm3"] = round(abs(s.Volume()), 3)
                e["bbox_min"] = [round(bb.xmin, 3), round(bb.ymin, 3), round(bb.zmin, 3)]
                e["bbox_max"] = [round(bb.xmax, 3), round(bb.ymax, 3), round(bb.zmax, 3)]
            except Exception:
                pass
            entries.append(e)

        # 先写临时文件再原子改名: 轮询随时可能读, 不能让它读到半截 JSON
        tmp = LIVE_MANIFEST + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"schema": "t2c-parts-live/1", "parts": entries},
                      fh, ensure_ascii=False)
        os.replace(tmp, LIVE_MANIFEST)
    except Exception as exc:
        warn(f"零件 {part_id} 实时导出失败({type(exc).__name__}), 不影响最终导出")


def mate(a: str, b: str, mate_type: str, *, axis=None, normal=None,
         tol_mm: float = DEFAULT_TOL_MM) -> None:
    """声明零件 a 与 b 的配合关系, 并立刻回测它是否真的成立。

    a 装到 b 上（b 是先装的那件）。校验不通过不抛异常, 只记 verified=false。
    """
    if mate_type not in VALID_MATE_TYPES:
        warn(f"cadkit.mate: 未知配合类型「{mate_type}」, 已忽略。"
             f"可用: {sorted(VALID_MATE_TYPES)}")
        return
    for pid in (a, b):
        if pid not in _SOLIDS:
            warn(f"cadkit.mate: 零件「{pid}」尚未用 cadkit.part() 登记, 已忽略这条配合")
            return

    entry = {"a": a, "b": b, "type": mate_type, "tol_mm": tol_mm}
    if axis is not None:
        entry["axis"] = [float(v) for v in axis]
    if normal is not None:
        entry["normal"] = [float(v) for v in normal]

    try:
        verified, deviation, note = _verify_mate(entry)
        entry["verified"] = verified
        if deviation is not None:
            entry["deviation_mm"] = round(deviation, 4)
        if note:
            entry["note"] = note
        if not verified:
            dev = f"{deviation:.3f}mm" if deviation is not None else "无法测量"
            warn(f"配合校验未通过: {a}--{b} ({mate_type}), 偏差 {dev}"
                 + (f" [{note}]" if note else ""))
    except Exception as exc:  # 校验本身出错绝不能中断生成
        entry["verified"] = None
        entry["note"] = f"校验异常: {type(exc).__name__}"
        warn(f"配合校验出错: {a}--{b} ({type(exc).__name__}), 已跳过校验")

    _MATES.append(entry)


# ---------------------------------------------------------------- 校验实现

def _cq_solid(part_id: str):
    return _SOLIDS[part_id].cq_solid


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 1e-9 else [0.0, 0.0, 0.0]


def _cyl_axes(solid, want_dir, angle_tol=0.02):
    """取实体上轴向≈want_dir 的柱面轴线, 返回 [(origin, direction), ...]。"""
    out = []
    want = _unit(want_dir)
    for face in solid.Faces():
        try:
            if face.geomType() != "CYLINDER":
                continue
            surf = face._geomAdaptor().Cylinder()
            ax = surf.Axis()
            d = _unit([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
            # 轴线方向不分正负: 同一根轴正反表示都算命中
            dot = abs(sum(d[k] * want[k] for k in range(3)))
            if dot > 1 - angle_tol:
                loc = ax.Location()
                out.append(([loc.X(), loc.Y(), loc.Z()], d))
        except Exception:
            continue
    return out


def _axis_distance(p1, d1, p2, d2):
    """两条平行轴线之间的距离（把 p2-p1 投影到垂直于 d1 的平面上）。"""
    w = [p2[k] - p1[k] for k in range(3)]
    proj = sum(w[k] * d1[k] for k in range(3))
    perp = [w[k] - proj * d1[k] for k in range(3)]
    return math.sqrt(sum(c * c for c in perp))


def _planes_along(solid, want_normal, angle_tol=0.02):
    """取法向≈want_normal（正负均可）的平面, 返回沿该法向的位置标量列表。"""
    out = []
    want = _unit(want_normal)
    for face in solid.Faces():
        try:
            if face.geomType() != "PLANE":
                continue
            n = face.normalAt()
            nd = _unit([n.x, n.y, n.z])
            if abs(sum(nd[k] * want[k] for k in range(3))) < 1 - angle_tol:
                continue
            c = face.Center()
            out.append(sum([c.x, c.y, c.z][k] * want[k] for k in range(3)))
        except Exception:
            continue
    return out


def _bbox_gap(sa, sb) -> float:
    """两实体包围盒之间的最大轴向间隙（重叠时为负）。

    为什么必须有这一项：沿法向/轴向的单一距离判据会放行**横向离得很远**的零件。
    实测一个放在 (100,100,0) 的圆柱，与 z=0 的底板做 on_face(normal=(0,0,1))
    校验，沿法向距离恰好是 0，会被判定"贴合成立"——但它压根不在底板上方。
    要求包围盒在三个轴向上都接近，才能把这类"数值上贴合、空间上离题"挡掉。
    """
    ba, bb_ = sa.BoundingBox(), sb.BoundingBox()
    gaps = [
        max(ba.xmin - bb_.xmax, bb_.xmin - ba.xmax),
        max(ba.ymin - bb_.ymax, bb_.ymin - ba.ymax),
        max(ba.zmin - bb_.zmax, bb_.zmin - ba.zmax),
    ]
    return max(gaps)


def _verify_mate(entry: dict) -> tuple[bool | None, float | None, str]:
    a, b, kind = entry["a"], entry["b"], entry["type"]
    tol = entry.get("tol_mm", DEFAULT_TOL_MM)
    sa, sb = _cq_solid(a), _cq_solid(b)

    # 先做空间邻近性预筛：离得老远的两件不可能有任何配合关系，
    # 无论沿某个方向的投影距离算出来多好看。
    try:
        gap = _bbox_gap(sa, sb)
        if gap > tol:
            return False, gap, "两件在空间上是分离的（包围盒不相邻）"
    except Exception:
        pass

    if kind == "coaxial":
        axis = entry.get("axis")
        if axis is None:
            return None, None, "coaxial 需要给出 axis"
        aa, ab = _cyl_axes(sa, axis), _cyl_axes(sb, axis)
        if not aa or not ab:
            missing = a if not aa else b
            return False, None, f"{missing} 上找不到该方向的柱面"
        best = min(_axis_distance(p1, d1, p2, d2) for p1, d1 in aa for p2, d2 in ab)
        return best < tol, best, ""

    if kind == "on_face":
        normal = entry.get("normal")
        if normal is None:
            return None, None, "on_face 需要给出 normal"
        pa, pb = _planes_along(sa, normal), _planes_along(sb, normal)
        if not pa or not pb:
            missing = a if not pa else b
            return False, None, f"{missing} 上找不到该法向的平面"
        best = min(abs(x - y) for x in pa for y in pb)
        return best < tol, best, ""

    # touch: 两实体最小距离。BRepExtrema 比布尔快得多, 且相交时返回 0。
    try:
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        calc = BRepExtrema_DistShapeShape(sa.wrapped, sb.wrapped)
        calc.Perform()
        if not calc.IsDone():
            return None, None, "距离计算未完成"
        d = float(calc.Value())
        return d < tol, d, ""
    except ImportError:
        return None, None, "OCP 不可用, 跳过 touch 校验"


def _equiv_thickness(shape, volume: float, fallback: float) -> float:
    """重叠体的等效壁厚 = 2V/A。

    不能用「包围盒最小边」区分压装和真碰撞：轮帽压在 φ4 车轴上，径向过盈
    只有 0.09mm，但重叠体是个环，它的包围盒最小边等于**轴向压入长度**
    （实测 1.04mm），于是一次标准的压配被判成碰撞，白烧掉 5 次重试。

    2V/A 对薄壳给出真实壁厚（V=A_mid·t，表面≈2A_mid → 2V/A=t），
    对块状实体给出内切半径量级，两类天然分得开。
    """
    try:
        area = abs(shape.Area())
    except Exception:
        return fallback
    if area <= 1e-9:
        return fallback
    return 2.0 * volume / area


def _interference() -> list[dict]:
    """两两干涉检查。bbox 预筛后再算布尔交, 避免 N² 次昂贵的布尔。"""
    hits = []
    ids = [p["id"] for p in _PARTS]
    boxes, vols = {}, {}
    for pid in ids:
        try:
            s = _cq_solid(pid)
            boxes[pid] = s.BoundingBox()
            vols[pid] = abs(s.Volume())
        except Exception:
            pass

    for i, x in enumerate(ids):
        for y in ids[i + 1:]:
            if x not in boxes or y not in boxes:
                continue
            bx, by = boxes[x], boxes[y]
            # bbox 不相交 → 实体必不相交, 跳过布尔
            if (bx.xmax < by.xmin or by.xmax < bx.xmin
                    or bx.ymax < by.ymin or by.ymax < bx.ymin
                    or bx.zmax < by.zmin or by.zmax < bx.zmin):
                continue
            try:
                import cadquery as cq
                inter = cq.Workplane(obj=_cq_solid(x)).intersect(
                    cq.Workplane(obj=_cq_solid(y)))
                shape = inter.val()
                v = abs(shape.Volume())
                ib = shape.BoundingBox()
                depth = min(ib.xlen, ib.ylen, ib.zlen)
                thickness = _equiv_thickness(shape, v, depth)
            except Exception:
                continue
            limit = max(INTERFERENCE_MIN_MM3,
                        INTERFERENCE_VOLUME_RATIO * min(vols.get(x, 0), vols.get(y, 0)))
            if v <= limit:
                continue
            if thickness < FIT_MAX_DEPTH_MM:
                # 薄壳状重叠 = 过盈/压装配合, 记下来但不算问题
                hits.append({"a": x, "b": y, "volume_mm3": round(v, 3),
                             "depth_mm": round(depth, 3),
                             "thickness_mm": round(thickness, 4), "kind": "fit"})
                continue
            hits.append({"a": x, "b": y, "volume_mm3": round(v, 3),
                         "depth_mm": round(depth, 3),
                         "thickness_mm": round(thickness, 4), "kind": "collision",
                         "limit_mm3": round(limit, 3)})
    return hits


# ---------------------------------------------------------------- 顺序推导

def _z_min(pid: str) -> float:
    try:
        return _cq_solid(pid).BoundingBox().zmin
    except Exception:
        return 0.0


def _assembly_order() -> list[str]:
    """拓扑排序推装配顺序: mate(a, b) 意味着 b 先装。

    同层按 bbox z_min 升序（从下往上装, 符合重力直觉）。
    声明成环时退化为纯 z 排序并 warn——模型的声明自相矛盾, 但不该因此失败。
    """
    ids = [p["id"] for p in _PARTS]
    deps = {pid: set() for pid in ids}
    for m in _MATES:
        if m["a"] in deps and m["b"] in deps and m["a"] != m["b"]:
            deps[m["a"]].add(m["b"])

    order, placed = [], set()
    while len(order) < len(ids):
        ready = sorted((p for p in ids
                        if p not in placed and deps[p] <= placed),
                       key=_z_min)
        if not ready:
            rest = sorted((p for p in ids if p not in placed), key=_z_min)
            warn("装配顺序: 配合关系存在循环依赖, 已退化为按高度从低到高排序")
            assume("装配顺序", "按 z 从低到高", "声明的配合关系成环")
            order.extend(rest)
            break
        order.extend(ready)
        placed.update(ready)
    return order


def _insert_dirs(order: list[str]) -> dict[str, list[float]]:
    """装入方向: coaxial 沿轴、on_face 沿法向反向, 缺省从上方落下。"""
    dirs: dict[str, list[float]] = {}
    for m in _MATES:
        a = m["a"]
        if a in dirs:
            continue
        if m["type"] == "coaxial" and m.get("axis"):
            dirs[a] = _unit(m["axis"])
        elif m["type"] == "on_face" and m.get("normal"):
            dirs[a] = [-c for c in _unit(m["normal"])]
    for pid in order:
        dirs.setdefault(pid, [0.0, 0.0, -1.0])
    return dirs


# ---------------------------------------------------------------- 导出

def _export_whole(entries: list[dict], parts_dir: str,
                  whole_stl: str, step: str) -> None:
    """整体预览：网格层拼接，不走 union。

    simplecadapi 的 union_rsolid 对**分离实体直接报 ValueError**
    （"输入的两个实体完全没有接触"）。而真实装配体的零件恰恰是接触而非
    相交的，所以整体预览不可能靠布尔并集拼出来。
    STL 走 trimesh 拼网格，STEP 走 OCC Compound——两者都容得下分离实体。
    """
    meshes = []
    try:
        import trimesh
        for e in entries:
            if not e.get("mesh"):
                continue
            try:
                meshes.append(trimesh.load(e["mesh"], force="mesh"))
            except Exception as exc:
                warn(f"预览拼接: 读不回 {e['mesh']}（{type(exc).__name__}）")
        if meshes:
            whole = meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)
            whole.export(whole_stl)
        else:
            warn("预览拼接: 没有任何可用的零件网格, 未生成整体 STL")
    except ImportError:
        warn("预览拼接: trimesh 不可用, 未生成整体 STL")
    except Exception as exc:
        warn(f"预览拼接失败: {type(exc).__name__}: {exc}")

    try:
        import cadquery as cq
        shapes = [_cq_solid(e["id"]).wrapped for e in entries if e["id"] in _SOLIDS]
        compound = cq.Compound.makeCompound([cq.Shape.cast(s) for s in shapes])
        cq.exporters.export(cq.Workplane(obj=compound), step)
    except Exception as exc:
        warn(f"STEP 导出失败: {type(exc).__name__}: {exc}")


def export_assembly(path: str = "assembly.json", *, parts_dir: str = "parts",
                    whole_stl: str = "model.stl", step: str = "model.step") -> dict:
    """导出装配: 逐件 STL + assembly.json + 整体 model.stl/model.step。

    任何环节出错都退化为单体导出——展示可以降级, 生成不能失败。
    """
    from .exporting import export_stl

    if not _PARTS:
        warn("cadkit.export_assembly: 没有登记任何零件, 无法导出装配")
        return {"ok": False, "reason": "no parts"}

    import os

    os.makedirs(parts_dir, exist_ok=True)

    entries = []
    for p in _PARTS:
        pid = p["id"]
        mesh_rel = f"{parts_dir}/{pid}.stl"
        entry = {**p, "mesh": mesh_rel}
        try:
            s = _cq_solid(pid)
            bb = s.BoundingBox()
            entry["volume_mm3"] = round(abs(s.Volume()), 3)
            entry["bbox_min"] = [round(bb.xmin, 3), round(bb.ymin, 3), round(bb.zmin, 3)]
            entry["bbox_max"] = [round(bb.xmax, 3), round(bb.ymax, 3), round(bb.zmax, 3)]
        except Exception:
            entry["volume_mm3"] = None
        try:
            # 直播时已经导过、实体对象没换过、文件还在 → 直接复用。
            # 12 件小车逐件网格化要几十秒, 这一步把导出时间砍掉一半。
            # 对象同一性 (is) 而不是相等: 模型代码若在登记后又改了实体
            # (重新赋值), 引用就不同了, 必须重导。
            if not (_STREAMED.get(pid) is _SOLIDS[pid]
                    and parts_dir == LIVE_PARTS_DIR
                    and os.path.isfile(mesh_rel)):
                export_stl(_SOLIDS[pid], mesh_rel)
        except Exception as exc:
            warn(f"零件 {pid} 的 STL 导出失败: {type(exc).__name__}: {exc}")
            entry["mesh"] = None
        entries.append(entry)

    _export_whole(entries, parts_dir, whole_stl, step)

    order = _assembly_order()
    try:
        interference = _interference()
    except Exception as exc:
        warn(f"干涉检查出错: {type(exc).__name__}, 已跳过")
        interference = []

    doc = {
        "schema": "t2c-assembly/1",
        "units": "mm",
        "parts": entries,
        "mates": list(_MATES),
        "order": order,
        "insert_dir": _insert_dirs(order),
        "checks": {
            # 只有 collision 才是问题; fit 是过盈配合, 单独列出来供参考
            "interference": [h for h in interference if h.get("kind") == "collision"],
            "press_fits": [h for h in interference if h.get("kind") == "fit"],
            "mates_verified": sum(1 for m in _MATES if m.get("verified") is True),
            "mates_total": len(_MATES),
            "ok": not any(h.get("kind") == "collision" for h in interference)
            and all(m.get("verified") is not False for m in _MATES),
        },
    }

    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
    return doc
