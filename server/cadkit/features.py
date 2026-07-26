"""精加工特征：圆角、倒角、抽壳。

设计原则——**装饰性特征永远不能让整次生成失败**。
圆角做不上去顶多是模型不好看，抛异常却会浪费掉一整次重试预算
（实测重试预算本来就紧张，两轴云台 3 次机会有 2 次消耗在布尔报错上）。
所以这里所有函数默认 required=False：失败就原样返回输入实体并记一条 warning。
"""

from __future__ import annotations

import simplecadapi as scad

from . import selectors as sel

# 模块级 warning 收集。build_model.py 末尾可以 print(cadkit.report())，
# 让 generator 把"圆角降级了/没匹配到边"纳入反馈。
_WARNINGS: list[str] = []
_ASSUMPTIONS: list[dict] = []
_STD_PARTS: list[dict] = []

# 默认降级阶梯：原半径 → 60% → 30%。实测 r=15 在 40x20x10 上抛 StdFail_NotDone，
# 降到 0.6r/0.3r 能拿到结果。
DEFAULT_LADDER = (1.0, 0.6, 0.3)


def warn(msg: str) -> None:
    _WARNINGS.append(msg)


def assume(topic: str, decision: str, reason: str) -> None:
    """记录一条降级/假设。降级必须是可见的，不能静默。"""
    _ASSUMPTIONS.append({"topic": topic, "decision": decision, "reason": reason})


def note_part(part_id: str, source: str) -> None:
    _STD_PARTS.append({"part_id": part_id, "source": source})


def report() -> dict:
    return {
        "warnings": list(_WARNINGS),
        "assumptions": list(_ASSUMPTIONS),
        "std_parts": list(_STD_PARTS),
    }


def reset() -> None:
    _WARNINGS.clear()
    _ASSUMPTIONS.clear()
    _STD_PARTS.clear()
    sel.consume_skipped()   # 上一次没被读走的退化面计数别漏到下一件上


def _pick(solid, pred, label: str = "选边") -> list:
    """按谓词筛边，返回原始 Edge 列表（已去重）。

    枚举本身也可能失败（谓词是用户写的，实体可能带退化面）。这里兜住：
    选不到边最多是特征做不上，不能把整个 build_model.py 崩掉。
    """
    try:
        infos = sel.edges(solid)
    except Exception as exc:
        warn(f"{label}：边枚举失败（{type(exc).__name__}），已跳过")
        return []
    skipped = sel.consume_skipped()
    if skipped:
        warn(f"{label}：{skipped} 个退化面无法取边，已跳过（几何可能有碎片面）")
    try:
        return [e.edge for e in infos if pred(e)]
    except Exception as exc:
        warn(f"{label}：谓词执行出错（{type(exc).__name__}），已跳过")
        return []


def _min_length(solid, pred) -> float:
    lens = [e.length for e in _pick_infos(solid, pred)]
    return min(lens) if lens else 0.0


def _pick_infos(solid, pred) -> list:
    try:
        return [e for e in sel.edges(solid) if pred(e)]
    except Exception:
        return []


def _apply(op, solid, chosen, size, ladder, label, required):
    """带降级阶梯地施加特征操作。

    预检按**每条边**筛，不能用「最短边」一票否决整批：一条 4mm 的短边
    不该让另外 19 条长边都做不成圆角（早期版本就是这个毛病，
    结果整个支架一个圆角都没有，报的还是没调用过 OCC 的 NoneType）。
    """
    last_err = None
    for factor in ladder:
        size_try = size * factor
        # 半径大于边长 45% 必然失败，先把做不了的边剔掉，剩下的照做
        fit = [e for e in chosen if e.cq_edge.Length() * 0.45 > size_try]
        if not fit:
            continue
        try:
            result = op(solid, fit, size_try)
            skipped = len(chosen) - len(fit)
            if factor != 1.0 or skipped:
                detail = f"半径 {size:.2f}→{size_try:.2f}" if factor != 1.0 else f"半径 {size:.2f}"
                extra = f"，{skipped} 条边太短已跳过" if skipped else ""
                warn(f"{label}：{detail} 应用于 {len(fit)} 条边{extra}")
            return result
        except Exception as exc:
            last_err = exc

    reason = type(last_err).__name__ if last_err else "所有边都短于半径要求"
    msg = f"{label}：{len(chosen)} 条边全部未能应用（{reason}），已跳过"
    if required:
        raise RuntimeError(msg)
    warn(msg)
    return solid


def fillet(solid, pred, radius: float, *, required: bool = False,
           ladder=DEFAULT_LADDER, label: str = "圆角"):
    """对满足谓词的边加圆角。

    谓词务必同时约束【类型 + 位置 + 尺寸】，例如：
        cadkit.all_of(cadkit.circles(), cadkit.at_z(10), cadkit.radius_near(6))
    只写位置会匹配到前序圆角新生成的圆弧，导致失败。
    """
    chosen = _pick(solid, pred, label)
    if not chosen:
        warn(f"{label}：谓词没有匹配到任何边，已跳过")
        return solid
    return _apply(scad.fillet_rsolid, solid, chosen, radius, ladder, label, required)


def chamfer(solid, pred, distance: float, *, required: bool = False,
            ladder=DEFAULT_LADDER, label: str = "倒角"):
    chosen = _pick(solid, pred, label)
    if not chosen:
        warn(f"{label}：谓词没有匹配到任何边，已跳过")
        return solid
    return _apply(scad.chamfer_rsolid, solid, chosen, distance, ladder, label, required)


def cut(base, tool, *, required: bool = False, label: str = "切槽"):
    """安全差集: 工具体没碰到目标时跳过而不是崩掉整次生成。

    实测最常见的整轮失败就是装饰性细节(灯位/门线/浮雕)位置算错 0.5mm,
    `scad.cut_rsolid` 对分离实体直接抛 ValueError, 一个可有可无的凹槽
    烧掉一整轮重试。结构性的孔(轴孔/螺栓孔)请传 required=True ——
    孔挖不出来模型就是废的, 该失败得失败。
    """
    try:
        return scad.cut_rsolid(base, tool)
    except Exception as exc:
        if required:
            raise
        warn(f"{label}：布尔差集失败（{type(exc).__name__}），"
             f"已跳过该特征。若这是装饰细节可忽略；若是结构孔请检查工具体位置")
        return base


def union(a, b, *, required: bool = True, label: str = "合并"):
    """安全并集。默认 required=True: 合并失败通常意味着两实体分离,
    静默丢掉 b 会让模型少一块结构——那必须暴露。只有明确的装饰性叠加
    (徽标/凸纹)才值得传 required=False 换取降级。
    """
    try:
        return scad.union_rsolid(a, b)
    except Exception as exc:
        if required:
            raise
        warn(f"{label}：布尔并集失败（{type(exc).__name__}），已跳过叠加体")
        return a


def hollow(solid, thickness: float, open_faces=None, *, label: str = "抽壳"):
    """抽壳成薄壁件。

    不要用 simplecadapi 的 shell_rsolid——本版本它内部按旧版 CadQuery 签名
    调用 `cq_solid.shell(faces, thickness)`，而 cq 2.8 的 Shape.shell 是拓扑
    访问器，永远抛 TypeError。这里走 Workplane 路径重新实现。

    open_faces: 面谓词，选中的面会被开口。None 表示闭合抽壳。
    """
    import cadquery as cq

    from simplecadapi.core import Solid

    targets = []
    if open_faces is not None:
        targets = [f for f in sel.faces(solid) if open_faces(f)]
        if not targets:
            warn(f"{label}：开口面谓词没有匹配到面，改为闭合抽壳")

    try:
        wp = cq.Workplane(obj=solid.cq_solid)
        if targets:
            centers = [f.center for f in targets]

            class _ByCenter(cq.selectors.Selector):
                def filter(self, objectList):
                    out = []
                    for o in objectList:
                        c = o.Center()
                        for t in centers:
                            if (abs(c.x - t[0]) < 1e-4 and abs(c.y - t[1]) < 1e-4
                                    and abs(c.z - t[2]) < 1e-4):
                                out.append(o)
                                break
                    return out

            wp = wp.faces(_ByCenter())
        shelled = wp.shell(-abs(thickness))
        result = Solid(shelled.val())

        # 后置校验：壁厚相对整体尺寸过大时，CadQuery 会**静默返回原实体**
        # （实测 20mm 盒子抽 50mm 壁厚，不报错、体积不变）。
        # 不查这一下，用户要薄壁外壳会拿到一块实心砖而系统以为成功了。
        before = solid.cq_solid.Volume()
        after = result.cq_solid.Volume()
        if after >= before - 1e-6:
            warn(f"{label}：壁厚 {abs(thickness)} 相对整体尺寸过大，"
                 f"抽壳未生效（体积未变），改用内缩挖腔")
            return _hollow_by_cut(solid, thickness, targets, label)
        return result
    except Exception as exc:
        warn(f"{label}：Workplane 抽壳失败（{type(exc).__name__}），"
             f"降级为内缩布尔挖腔")
        return _hollow_by_cut(solid, thickness, targets, label)


def _hollow_by_cut(solid, thickness: float, targets, label: str):
    """抽壳的兜底路径：外形减去一个内缩实体。

    保证 hollow() 永远有输出——精度不如真抽壳，但不会让整次生成挂掉。
    """
    try:
        bb = solid.cq_solid.BoundingBox()
        t = abs(thickness)
        inner_x = (bb.xmax - bb.xmin) - 2 * t
        inner_y = (bb.ymax - bb.ymin) - 2 * t
        inner_z = (bb.zmax - bb.zmin) - 2 * t
        if min(inner_x, inner_y, inner_z) <= 0:
            warn(f"{label}：壁厚 {t} 相对整体尺寸过大，无法挖腔，返回实心件")
            return solid

        # 开口面朝上时，内腔向上穿出；否则做闭合内腔。
        open_up = any(f.faces_up for f in targets) if targets else False
        if open_up:
            inner_z += t + 1.0

        cavity = scad.make_box_rsolid(inner_x, inner_y, inner_z)
        cx = (bb.xmin + bb.xmax) / 2.0
        cy = (bb.ymin + bb.ymax) / 2.0
        cavity = scad.translate_shape(cavity, (cx, cy, bb.zmin + t))
        result = scad.cut_rsolid(solid, cavity)
        assume(f"{label}", "内缩布尔挖腔", "Workplane 抽壳不可用")
        return result
    except Exception as exc:
        warn(f"{label}：挖腔兜底也失败（{type(exc).__name__}），返回实心件")
        return solid
