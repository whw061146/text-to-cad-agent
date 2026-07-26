"""Codex CAD 代码生成器：按 plan 写 build_model.py，执行、校验、失败回传修复。

与旧版的区别：不再靠 templates/*.py 字符串替换，因此不限于小车和机械臂；
任意物体都由 Codex 现场写 SimpleCADAPI 代码。安全性由 AST 白名单保证。
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
from pathlib import Path
from typing import Callable

from codex_api import CodexAPIError
from llm import complete

ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / ".venv" / "bin" / "python"
SKILL_DIR = ROOT / ".claude" / "skills" / "text-to-cad"
VALIDATOR = SKILL_DIR / "scripts" / "validate_model.py"
CAD_GUIDE = SKILL_DIR / "references" / "simplecadapi_guide.md"
URDF_PLAYBOOK = SKILL_DIR / "references" / "urdf_playbook.md"

MODEL_SUFFIXES = {".stl", ".step", ".stp", ".glb", ".urdf"}
# 可动装配件明显更难：实测两轴云台 3 次机会里有 2 次消耗在布尔运算报错上，
# 几何还没成形就用光了预算。静态单体则基本 1~2 次就过。
MAX_REPAIR_ATTEMPTS = int(os.environ.get("T2C_MAX_REPAIR", "3"))
MAX_REPAIR_ATTEMPTS_ARTICULATED = int(os.environ.get("T2C_MAX_REPAIR_ARTICULATED", "5"))
BUILD_TIMEOUT = 300

# pathlib 故意不在白名单里: 它能完全绕开下面对 open() 的路径限制,
# Path("/etc/x").write_text(...) 就是一次任意文件写。文件读写一律走 open()。
# cadkit 是本仓库自己维护的精加工助手(server/cadkit/)。它能联网下载标准件 STEP,
# 生成代码不能——这是有意的分层: 网络能力只存在于我们审过的代码里, 且受
# host 白名单 + 只 GET + sha256 强校验约束。cadquery 故意不放行: 放了等于把
# Workplane 的全部能力和文件 IO 一起放出来。
ALLOWED_IMPORTS = {"simplecadapi", "trimesh", "math", "json", "cadkit"}

# 回滚开关。解封精加工是有风险的改动(可能推高重试次数), 所以留了一键退回的口子:
# 三块能力互不牵连, 哪块被基准测出有害就单独关掉, 不用改代码。
ALLOW_FINISHING = os.environ.get("T2C_ALLOW_FINISHING", "1") != "0"
ALLOW_STDPARTS = os.environ.get("T2C_STDPARTS", "1") != "0"

# 除了直接的代码执行入口, 还要挡住"间接拿到 builtins"的几条路:
# globals()/vars()/locals() 能取到 __builtins__；getattr 能用字符串绕过属性名
# 检查(getattr(x, "__class__") 不是 ast.Attribute 节点, 属性检查看不到它)。
FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "__import__", "breakpoint", "input",
    "globals", "locals", "vars", "getattr", "setattr", "delattr",
}

# 唯一放行的 dunder 用法: if __name__ == "__main__"。
ALLOWED_DUNDERS = {"__name__", "__main__"}

_GUIDE_CACHE: str | None = None
_URDF_CACHE: str | None = None


class UnsafeCodeError(ValueError):
    pass


def _check_open_call(node: ast.Call) -> None:
    """open() 只允许当前目录下的字面量相对路径（位置参数和关键字参数都要查）。"""
    path_arg = node.args[0] if node.args else None
    if path_arg is None:
        path_arg = next((kw.value for kw in node.keywords if kw.arg == "file"), None)
    if path_arg is None:
        raise UnsafeCodeError("open() 必须显式给出路径")
    if not isinstance(path_arg, ast.Constant) or not isinstance(path_arg.value, str):
        raise UnsafeCodeError("open() 的路径必须是字符串字面量")
    value = path_arg.value
    if Path(value).is_absolute() or ".." in value or value.startswith("~"):
        raise UnsafeCodeError("open() 只允许访问当前目录下的相对路径")


def _code_is_safe(code: str) -> None:
    """AST 白名单检查。生成的代码在本机执行，这是唯一的防线。"""
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    raise UnsafeCodeError(f"不允许导入 {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                raise UnsafeCodeError(f"不允许导入 {node.module}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr not in ALLOWED_DUNDERS:
                raise UnsafeCodeError(f"不允许访问 dunder 属性 {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id not in ALLOWED_DUNDERS:
                raise UnsafeCodeError(f"不允许引用 {node.id}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # 挡住 globals()["__builtins__"] 这类用字符串拼出来的 dunder 访问。
            stripped = node.value.strip()
            if (stripped.startswith("__") and stripped.endswith("__")
                    and stripped not in ALLOWED_DUNDERS):
                raise UnsafeCodeError(f"不允许出现 dunder 字面量 {stripped}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_CALLS:
                raise UnsafeCodeError(f"不允许调用 {node.func.id}")
            if node.func.id == "open":
                _check_open_call(node)


def _extract_code(text: str) -> str:
    """取最长的代码块：模型有时会先给一小段示例再给完整程序，取第一个会拿到示例。"""
    blocks = re.findall(r"```(?:python)?\s*(.*?)```", text, re.S | re.I)
    if not blocks:
        return text.strip()
    return max(blocks, key=lambda b: len(b.strip())).strip()


def _truncation_error(raw: str, code: str) -> str | None:
    """检测「模型输出被截断」，返回给它的整改说明；没截断返回 None。

    典型现场：模型先贴一段片段示意（闭合），再写完整文件（写到一半没了）——
    围栏数变成奇数，而 _extract_code 只认闭合块，于是拿那段片段当成了完整程序，
    build 阶段自然产不出 model.stl。这类失败必须当场点名，否则模型收到的
    是「代码执行成功但没有生成 model.stl」这种完全指错方向的反馈。
    """
    if raw.count("```") % 2 == 1:
        return ("你上一次的输出**被截断了**（代码块没有闭合）。请重新输出，并遵守："
                "整个回复只有一个 ```python 代码块；说明部分用纯文字、不要贴任何代码片段；"
                "如果代码太长，精简注释与装饰性细节，优先保证主体结构和导出调用完整。")
    if code and not re.search(r"cadkit\.export_assembly|export_stl|export_step", code):
        return ("你上一次输出的代码里没有任何导出调用（cadkit.export_assembly() 或 "
                "cadkit.export_stl()），多半是内容被截断了。请重新输出一个完整、"
                "以导出调用结尾的 ```python 代码块，必要时精简注释。")
    return None


def _parameters_section(parameters: dict) -> str:
    """参数表为空只在规划兜底路径出现；这时要求"严格采用"是自相矛盾的。"""
    if not parameters:
        return ("参数：**方案未给出具体数值**。请根据上面的设计细节和这类物体的常见比例，"
                "自己选定一套合理尺寸（单位毫米），并在代码顶部以常量形式写清楚。")
    return ("参数（单位毫米，必须严格采用）：\n"
            + json.dumps(parameters, ensure_ascii=False, indent=2))


def _load_guide() -> str:
    """速查表只读一次并缓存：它在重试循环里被反复用到，
    而且缺失时不该以 FileNotFoundError 穿透成 502。"""
    global _GUIDE_CACHE
    if _GUIDE_CACHE is None:
        try:
            _GUIDE_CACHE = CAD_GUIDE.read_text(encoding="utf-8")
        except OSError:
            _GUIDE_CACHE = "（速查表文件缺失，请只使用 SimpleCADAPI 中确定存在的函数）"
    return _GUIDE_CACHE


def _load_urdf_playbook() -> str:
    """URDF 结构范式。只在可动模型时注入——静态件用不到, 白搭 token。"""
    global _URDF_CACHE
    if _URDF_CACHE is None:
        try:
            _URDF_CACHE = URDF_PLAYBOOK.read_text(encoding="utf-8")
        except OSError:
            _URDF_CACHE = ""
    return _URDF_CACHE


def _is_assembly(plan: dict) -> bool:
    """planner 给出了零件清单就走装配路径。

    做成可选而不是一刀切: 法兰、弹簧这类天生就是单体, 硬拆成"零件"
    只会让模型编造出并不存在的装配关系, 还要多花一轮校验。
    """
    return len(plan.get("parts") or []) >= 2


def _assembly_section(plan: dict) -> str:
    parts = plan.get("parts") or []
    mates = plan.get("mates") or []
    lines = [f"- `{p.get('id')}`：{p.get('desc', '')}"
             + (f"（标准件 {p['std']}）" if p.get("std") else "")
             for p in parts]
    mate_lines = [
        f"- `{m.get('a')}` 装到 `{m.get('b')}` 上，配合类型 `{m.get('type')}`"
        for m in mates
    ]
    return f"""

## 这是一个装配体：必须逐件登记（决定网页能否播放装配过程）
本模型由多个**独立零件**组成。请为每个零件单独建实体，**不要**把它们 union 成
一整块，然后用 cadkit 逐件登记：

零件清单（按此实现，id 必须一致）：
{chr(10).join(lines) or '- （planner 未给出，自行合理拆分）'}

配合关系：
{chr(10).join(mate_lines) or '- （planner 未给出，自行判断）'}

写法：

```python
base = scad.make_box_rsolid(60, 40, 8, bottom_face_center=(0, 0, 0))
cadkit.part("base", base, desc="底板")

post = scad.make_box_rsolid(20, 20, 30, bottom_face_center=(0, 0, 8))
cadkit.part("post", post, desc="立柱")
cadkit.mate("post", "base", "on_face", normal=(0, 0, 1))   # post 贴在 base 顶面

shaft = scad.make_cylinder_rsolid(4, 50, bottom_face_center=(0, -25, 25), axis=(0, 1, 0))
cadkit.part("shaft", shaft, desc="转轴")
cadkit.mate("shaft", "post", "coaxial", axis=(0, 1, 0))    # shaft 与 post 上的孔同轴

cadkit.export_assembly()   # 一次性导出 parts/*.stl + assembly.json + model.stl + model.step
```

规则：
- **末尾只调 `cadkit.export_assembly()`**，不要再单独调 `cadkit.export_stl` 或
  `scad.export_step`——整体预览和 STEP 都由它一并产出。
- 配合类型只有三种：`coaxial`（给 `axis=`）、`on_face`（给 `normal=`）、`touch`（不给方向）。
- 零件之间应当**接触**（面贴面或轴配合），不需要相交。装配体允许有多个连通块，
  这是正常的，不会被判失败。
- 每个零件**自身**必须是水密的合法实体（这一条仍是硬要求）。
- 标准件用 `cadkit.load_part()` 取回后同样要 `cadkit.part()` 登记。
- 配合声明会被服务端回测（同轴度/贴合间隙/干涉）。声明得不对不会中断生成，
  但会在报告里标成未通过，所以**位置要真的摆对**，不要写一条对不上的配合。"""


def _error_signature(error: str) -> str:
    """报错指纹：用来判断"还是同一个坑"。

    数字一律抹掉——同一处干涉每轮体积都会差几个 mm³，不归一化就永远判成
    "新错误"，熔断形同虚设。构建失败取异常行，校验失败取问题描述行。
    """
    import re as _re
    lines = [_re.sub(r"[\d.]+", "#", ln.strip())
             for ln in (error or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    marks = [ln for ln in lines
             if _re.match(r"^\w*(Error|Exception)\b", ln) or "退出码" in ln]
    if not marks:                      # 校验类反馈没有异常行, 取问题描述
        marks = [ln for ln in lines if ln.startswith("-")] or lines[:2]
    return " | ".join(marks[-2:])[:200]


def _stuck(history: list[dict], repeats: int = 2) -> bool:
    """连续 repeats+1 次同一个报错 = 撞死胡同。剩下的重试每次要花一分钟,
    继续撞下去只是让用户白等——不如提前收尾，把最后一次的报错交出去。"""
    sigs = [_error_signature(h.get("error", "")) for h in history[-(repeats + 1):]]
    return len(sigs) > repeats and sigs[0] and len(set(sigs)) == 1


def _clip_error(text: str, head: int = 2000, tail: int = 3000) -> str:
    """报错保留头+尾。只留尾部会把「哪一行、哪个函数出错」挤掉——那正是
    模型定位问题唯一能用的信息，剩下的往往只是内核的通用抱怨。"""
    text = text or ""
    if len(text) <= head + tail:
        return text
    return (f"{text[:head]}\n\n……（中间省略 {len(text) - head - tail} 字符）……\n\n"
            f"{text[-tail:]}")


def _crash_hint(return_code: int, tail: str) -> str:
    """按报错类型给定向提示。通用报错文本不会告诉模型「这条路走不通，换一条」。"""
    hints = []
    if return_code in (-11, 139):
        hints.append(
            "\n【重要】退出码 -11 = CAD 内核（OpenCASCADE）段错误崩溃，不是普通异常。"
            "这类崩溃改参数没用，必须换建模路径：把复杂的一次性布尔拆成几步小布尔、"
            "避免共面/相切的布尔、圆角倒角放到最后做、必要时降级掉引发崩溃的装饰细节。\n")
    if "完全没有接触" in tail or "完全没有交集" in tail:
        hints.append(
            "\n提示：若失败的是装饰性 cut（灯位/门线/浮雕），改用 "
            'cadkit.cut(body, tool, label="...")——位置错会自动跳过该细节'
            "而不是让整轮失败；结构孔才需要 required=True。\n")
    if "超时" in tail:
        hints.append(
            "\n提示：执行超时说明几何运算量爆炸。请减少阵列数量、降低圆角/网格精度、"
            "把大量重复特征改成先做一个再阵列，而不是逐个布尔。\n")
    return "".join(hints)


def _build_prompt(plan: dict, spec: dict, feedback: str | None, previous_code: str | None) -> str:
    guide = _load_guide()
    articulated = spec.get("kind") == "articulated"
    assembly = _is_assembly(plan)
    # URDF 范式只对可动件有用, 静态件注入它纯属浪费 token(而 prompt 进每次重试)
    playbook = _load_urdf_playbook() if articulated else ""
    urdf_section = f"\n## URDF 结构范式（真实工业机器人蒸馏，必须遵守）\n{playbook}" if playbook else ""

    outputs = [
        '`model.stl`（合并后的完整模型，用于网页预览）',
        '`model.step`（CAD 交换格式）',
    ]
    if assembly:
        outputs.append('`assembly.json` + `parts/<零件id>.stl`（由 `cadkit.export_assembly()` 产出）')
    if articulated:
        outputs.append('每个部件一个 `link_<名字>.stl`')
        outputs.append('`model.urdf`（关节树，mesh 用 scale="0.001 0.001 0.001" 把 mm 转成 m）')

    # 重试轮换成「调试」口吻: 实测里旧版开头一句"请写一段 Python 生成这个物体"
    # 给整轮定的调是**生成任务**, 结尾那句"修正后的完整代码"只是附注 ——
    # 模型于是重新构思重写一遍, 修好 A 的同时写坏原本正确的 B, 496 行的可动件
    # 因此永远收敛不了(实测 15 次可动件 0 次一遍过、平均烧 4.3 轮)。
    if feedback and previous_code:
        opening = f"""你是 Text-to-CAD 的**代码调试工程师**。下面有一段已经写好的 SimpleCADAPI
建模代码，它运行失败了。你的任务是**定位并修复它**，不是重写一个新方案。

## 修复纪律（最重要）
0. **整个回复有且只有一个 ```python 代码块**（完整文件）。说明部分用**纯文字**，
   绝对不要贴代码片段示意——多贴一个块会吃掉输出预算，导致真正的完整文件被截断
   （实测发生过：说明里贴了 64 行片段，后面的完整文件被腰斩）。
1. 先在代码块前用 1~3 句话说明：**错在哪一步、根本原因是什么**（只用文字）；
2. 只做**最小必要修改**——没有报错的部分一个字符都不要动，保留原有的变量名、
   参数值、注释、代码顺序和整体结构；
3. 不要"顺手优化"、不要重排步骤、不要改没坏的尺寸参数；
4. 说明之后，输出**修改后的完整文件**（因为系统要整体执行），但它应当与上一版
   逐行高度一致，只有你指出的那几处不同。

## 这个物体的目标（供你理解代码意图，不是让你重做）"""
    else:
        opening = """你是 Text-to-CAD 的代码生成器。请用 SimpleCADAPI 写一段 Python，
在当前工作目录生成下面这个物体的三维模型。

## 要生成的物体"""

    prompt = f"""{opening}
名称：{spec.get('label')}
类型：{'可动（需要 URDF 关节）' if articulated else '静态实体'}
方案总结：{plan.get('summary')}

{_parameters_section(plan.get('parameters') or {})}

建模步骤（按此实现）：
{chr(10).join(f'{i + 1}. {s}' for i, s in enumerate(plan.get('steps', [])))}

已确定的设计细节：
{chr(10).join(f"- {a['topic']}: {a['decision']}" for a in spec.get('assumptions', [])) or '- 无'}

## 必须输出的文件
{chr(10).join(f'- {o}' for o in outputs)}

## 代码硬性约束（违反会被拒绝执行）
- 只能 import：simplecadapi、cadkit、trimesh、math、json（**不能用 pathlib 或 os**）；
- 不能用 eval/exec/compile/__import__/input/getattr/globals/vars；
- 写文件一律用 open()，路径必须是当前目录下的相对路径字面量（如 open("model.urdf", "w")）；
- 不要读取任何外部文件，不要访问网络。

## 几何质量要求（校验器会逐条检查）"""

    if assembly:
        # 装配路径下"必须单连通体"是错的: 真实装配件之间是接触而非相交,
        # 照单体那套要求写, 模型会去 union 掉本该分开的零件, 装配就没了。
        prompt += """
- 每个零件的 `parts/<id>.stl` 必须水密（watertight）、体积为正、且是 **1 个连通体**；
- `model.stl` 是各零件的合并预览，**允许多个连通块**，不要为了凑连通而 union 零件；
- 挖孔/挖腔时工具体要穿出目标面（起点低 1mm、长度多 2mm），避免共面；
- 每次布尔运算只处理两个实体。"""
    else:
        prompt += """
- `model.stl` 必须水密（watertight）、体积为正、且只有 **1 个连通体**；
  所有部件必须真正相交或有实体连接，"刚好贴面"会被判定为多个组件而失败；
- 挖孔/挖腔时工具体要穿出目标面（起点低 1mm、长度多 2mm），避免共面；
- 每次布尔运算只处理两个实体。"""

    # 安全布尔的使用规则。实测五连败 session 里有三轮死于装饰性 cut/union
    # 位置算错直接抛异常——库层已有降级能力, 但只有模型用起来才有价值。
    prompt += """
- 装饰性细节（灯位/门线/浮雕/徽标）一律用 `cadkit.cut(body, tool, label="车灯")`：
  工具体位置算错时自动跳过该细节并记警告，不会让整轮生成失败；
- 结构孔（轴孔/螺栓孔/轴承孔）用 `cadkit.cut(..., required=True)` 或
  `scad.cut_rsolid`——结构孔挖不出来模型就是废的，必须报错。"""

    if not ALLOW_FINISHING:
        # 基线模式: 退回改前行为, 供基准测试做对照。用同一套代码跑基线
        # 比 checkout 旧版本更干净——排除了其他改动的干扰。
        prompt += """
- 禁用 shell_rsolid、fillet_rsolid、chamfer_rsolid。"""
    else:
        prompt += """

## 造型质量要求（这条决定成品像工业产品还是像积木）
- 这个模型要看起来像**真实工业产品**。除非需求明确要求锐边，否则外露的棱边
  都应该有圆角或倒角，孔口应该有倒角。**一个圆角都没有的纯几何体拼接是不合格的。**
- 所有圆角/倒角必须在布尔运算**全部完成之后、导出之前**统一做，用
  `cadkit.fillet` / `cadkit.chamfer`，谓词要同时约束几何类型、位置和尺寸
  （只写位置会匹配到前序圆角新生成的圆弧而失败）。
- 需要薄壁外壳时用 `cadkit.hollow()`，不要用 `shell_rsolid`（本版本有 bug，必然失败）。
- STL 一律用 `cadkit.export_stl()` 导出（自动修掉会导致不水密的退化面）。
- 精加工失败不会中断生成（cadkit 会自动降半径重试或跳过），所以放手用，
  不需要自己写 try/except 包起来。"""

        if assembly:
            prompt += """
- 装配体的圆角/倒角要**在每个零件各自导出前**做完（对该零件的实体做），
  不要等到 export_assembly 之后。"""

        if ALLOW_STDPARTS:
            prompt += """
- 螺钉、螺母、轴承、舵机、铝型材这类**标准件**，用 `cadkit.load_part()` 取真实
  STEP 模型，不要自己用圆柱和方块拼一个近似的。注意标准件要**沉入主体
  0.5~1mm** 才能保证单连通体（真实间隙配合下两者是不相交的）。"""

    if articulated:
        prompt += """
## 可动模型的连通性（最容易失败的一点）
各 `link_*.stl` 是**独立零件**，彼此分离是正常的，不要强行合并它们。
但 `model.stl` 是**合并后的静态预览**，必须是单一连通体——直接把各 link
摆到关节位置再 union，往往因为零件之间有装配间隙而留下多个互不相连的组件。

做法：在合并预览里额外加**连接实体**把相邻 link 桥接起来（例如轴心位置加一段
贯穿两个零件的圆柱轴、转轴处加一个同时嵌入父子件的凸台），让它们至少重叠 1mm。
这些桥接实体只用于 `model.stl`，不要导出到任何 `link_*.stl` 里。"""

    if assembly:
        prompt += _assembly_section(plan)

    base_code = spec.get("base_code")
    if base_code:
        prompt += f"""

## 增量修改模式（在已有作品的代码基础上改）
这个方案是对一个**已生成成功的作品**的修改/增补。下面是那个作品已通过校验的
建模代码，请以它为基础：
- 尽量保留原代码的结构、参数常量和零件划分，只修改方案要求改动的部分、
  新增方案要求新增的部分；
- 原有零件的 id 与尺寸参数保持不变（除非上面的参数表明确改了）；
- 新增结构要与原有结构正确连接/装配（贴合或重叠，遵守前述连通性要求）；
- 输出的必须是**完整可独立运行**的新代码，不是补丁。

基准代码：
```python
{base_code}
```"""

    prompt += f"""

## SimpleCADAPI 速查表（只允许使用下面出现的函数）
{guide}
{urdf_section}

## 输出格式
只输出一段完整的 Python 代码，放在 ```python 代码块里，不要任何解释文字。
"""

    if feedback:
        prompt += f"""
## 要修复的代码
```python
{previous_code}
```

## 它的报错（这是定位问题的唯一线索，请逐行读）
{feedback}

现在按「修复纪律」执行：先 1~3 句说明错在哪一步、根本原因，再输出一个
```python 代码块（修改后的完整文件，与上面逐行高度一致，只改出错处）。
"""
    return prompt


async def _run(command: list[str], cwd: Path, timeout: int = BUILD_TIMEOUT) -> tuple[int, str]:
    # 生成的代码在会话工作区里执行, 但要能 import 本仓库的 cadkit。
    # 注入 PYTHONPATH 而不是把 cadkit 拷进工作区: 拷贝会让几十个会话各持一份
    # 过期副本, 改一次 cadkit 要同步所有工作区。
    env = {**os.environ, "PYTHONPATH": str(ROOT / "server")}
    process = await asyncio.create_subprocess_exec(
        *command, cwd=str(cwd), env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        process.kill()
        await process.wait()
        return 124, f"执行超时（超过 {timeout} 秒）"
    return process.returncode or 0, output.decode(errors="replace")


def _parse_validation(output: str) -> dict:
    """从校验器输出里解析 JSON 报告。

    stderr 被合流进 stdout（要保留 traceback），所以 JSON 前后可能混着
    trimesh/OCC 的警告行。直接 loads 失败就从第一个 '{' 起再试——
    校验器的 JSON 是最后一次性 print 的, 一定是一个连续块。
    解析不出来时反馈也只给非 JSON 的部分, 别把 1500 字符的原始报告
    当"修复建议"喂回给模型（实测那样白烧一轮）。
    """
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        pass
    start = output.find("{")
    if start >= 0:
        try:
            return json.loads(output[start:])
        except json.JSONDecodeError:
            pass
    noise = output[:start] if start > 0 else output
    return {"ok": False, "error": (noise.strip() or "校验器输出无法解析")[:600]}


def _validation_feedback(validation: dict) -> str:
    """把校验报告转成给模型的可执行修复建议。"""
    lines = []
    for report in validation.get("reports", []):
        if report.get("ok"):
            continue
        problems = "；".join(report.get("problems", []))
        lines.append(f"- {report.get('file')}: {problems}")
        if any("互不相连" in p for p in report.get("problems", [])):
            lines.append(
                "  修复方向：这些部件在空间上是分离的。请加连接结构（支撑杆、"
                "过渡实体），或让相邻部件重叠至少 1mm，确保 union 后是单一连通体。"
            )
        if any("不水密" in p for p in report.get("problems", [])):
            lines.append(
                "  修复方向：避免共面布尔。挖孔的工具体起点要低于目标面 1mm、"
                "长度比目标厚度多 2mm。"
            )
    if not lines:
        lines.append(f"- 校验未通过：{validation.get('error', '未知原因')}")
    return "\n".join(lines)


def _assembly_feedback(validation: dict) -> list[str]:
    """把装配校验结果转成给模型的修复指引。

    未通过的配合不算硬失败(不进 problems), 但必须回传——否则模型永远不知道
    自己把零件摆错了位置, 下一轮还会照错的写一遍。
    """
    lines = []
    for report in validation.get("reports", []):
        if report.get("type") != "assembly":
            continue
        for m in report.get("unverified_mates") or []:
            dev = m.get("deviation_mm")
            dev_txt = f"实测偏差 {dev}mm" if dev is not None else "无法测量"
            lines.append(
                f"- 配合 {m.get('a')}--{m.get('b')}（{m.get('type')}）与实际几何对不上：{dev_txt}"
                + (f"，{m['note']}" if m.get("note") else "")
            )
        if lines:
            lines.append(
                "  修复方向：要么把零件挪到声明的位置上（面要真的贴合、轴要真的同心），"
                "要么改成与实际几何相符的配合声明。不要保留对不上的配合。"
            )
    return lines


def _interference_list(validation: dict | None) -> list[str]:
    for report in (validation or {}).get("reports", []):
        if report.get("type") == "assembly":
            return [p for p in report.get("problems", []) if "干涉" in p]
    return []


def _interference_only(validation: dict | None) -> bool:
    """这次校验挂掉的原因是否**只有**零件间干涉。

    判据要同时看三处, 少看一处就会把真坏的模型当成"只是有点重叠"交出去:
    装配报告本身除干涉外无结构问题、每个零件的网格报告都通过、
    整体预览等其余报告也都通过。
    """
    reports = (validation or {}).get("reports")
    if not reports:
        return False
    asm = next((r for r in reports if r.get("type") == "assembly"), None)
    if asm is None or not asm.get("structural_ok") or not asm.get("interference_count"):
        return False
    hits = _interference_list(validation)
    if len(asm.get("problems", [])) != len(hits):
        return False        # 还夹着别的问题, 不能降级交付
    return all(r.get("ok") for r in reports if r is not asm)


def _snapshot(object_dir: Path, snap_dir: Path) -> None:
    """把当前产物快照到 snap_dir。硬校验一通过就存一份。"""
    import shutil
    if snap_dir.exists():
        shutil.rmtree(snap_dir, ignore_errors=True)
    snap_dir.mkdir(parents=True, exist_ok=True)
    for path in object_dir.iterdir():
        if path.name == snap_dir.name:
            continue
        try:
            if path.is_file() and (path.suffix.lower() in MODEL_SUFFIXES
                                   or path.name in ("assembly.json", "build_model.py")):
                shutil.copy2(path, snap_dir / path.name)
            elif path.is_dir() and path.name == "parts":
                shutil.copytree(path, snap_dir / "parts", dirs_exist_ok=True)
        except OSError:
            pass


def _restore(object_dir: Path, snap_dir: Path) -> bool:
    """回滚到 last-good 快照。

    存在的意义: 保证"改完的成功率不可能低于改前"在工程上成立, 而不只是期望。
    后续轮次把一个本来能用的模型改坏时, 用户拿到的仍是那个能用的版本。
    """
    import shutil
    if not snap_dir.is_dir():
        return False
    for path in snap_dir.iterdir():
        try:
            if path.is_file():
                shutil.copy2(path, object_dir / path.name)
            elif path.is_dir():
                shutil.copytree(path, object_dir / path.name, dirs_exist_ok=True)
        except OSError:
            pass
    return True


def _artifact_names(object_dir: Path) -> list[str]:
    """回传给前端的产物清单。

    `assembly.json` 必须在列: 前端是靠在 files 里找到它才切到装配回放的，
    只把它写进 result["assembly"] 等于装配过程在网页上根本播不出来。
    """
    if not object_dir.exists():
        return []
    return sorted(
        p.name for p in object_dir.iterdir()
        if p.is_file() and (p.suffix.lower() in MODEL_SUFFIXES
                            or p.name == "assembly.json")
    )


def _clear_artifacts(object_dir: Path) -> None:
    """清掉上一次尝试留下的模型文件。

    不清会出两种错：这一轮代码没写出文件却因为上一轮的 model.stl 还在而被判成功；
    或者上一轮的 model.urdf/link_*.stl 被当成本轮产物送去校验，报的错和本轮代码
    无关，回传给模型的修复方向也就跟着错了。
    """
    import shutil
    for path in object_dir.iterdir():
        if path.is_file() and path.suffix.lower() in MODEL_SUFFIXES:
            path.unlink()
        # 装配产物同理: 上一轮的 assembly.json 留着, 这一轮代码没写出装配也会
        # 被当成本轮产物送去校验, 报的错和本轮代码无关。
        # parts_live.json 同理: 不清的话前端会把上一轮的零件当本轮的直播。
        elif path.is_file() and path.name in ("assembly.json", "parts_live.json"):
            path.unlink()
        elif path.is_dir() and path.name == "parts":
            shutil.rmtree(path, ignore_errors=True)


async def generate(object_dir: Path, spec: dict, push: Callable[[str], None]) -> dict:
    """生成 → 执行 → 校验 → 失败带错重试。可动装配件给更多次机会。"""
    object_dir.mkdir(parents=True, exist_ok=True)
    plan = spec.get("plan") or {}
    max_attempts = (MAX_REPAIR_ATTEMPTS_ARTICULATED
                    if spec.get("kind") == "articulated" else MAX_REPAIR_ATTEMPTS)
    wants_assembly = _is_assembly(plan)

    feedback: str | None = None
    code: str | None = None
    history: list[dict] = []

    last_validation: dict | None = None   # 只在"最后一轮真的跑到了校验"时才有值
    for attempt in range(1, max_attempts + 1):
        last_validation = None
        push("codex:request")
        try:
            raw = await complete(_build_prompt(plan, spec, feedback, code))
        except CodexAPIError as exc:
            history.append({"attempt": attempt, "stage": "codex", "error": str(exc)})
            feedback = f"上次调用失败：{exc}"
            continue
        push("codex:response")

        code = _extract_code(raw)
        # 截断检测放在安全检查之前: 截断的代码往往语法完全合法(比如停在注释行),
        # 能一路过到 build 才失败, 而那时的报错("没有生成 model.stl")完全指错方向。
        truncated = _truncation_error(raw, code)
        if truncated:
            history.append({"attempt": attempt, "stage": "truncated", "error": truncated})
            feedback = truncated
            continue
        try:
            _code_is_safe(code)
        except (UnsafeCodeError, SyntaxError) as exc:
            history.append({"attempt": attempt, "stage": "safety", "error": str(exc)})
            feedback = f"代码未通过安全/语法检查：{exc}"
            continue

        (object_dir / "build_model.py").write_text(code, encoding="utf-8")
        push("write:build_model.py")

        _clear_artifacts(object_dir)
        push("bash:build")
        return_code, build_output = await _run([str(PYTHON), "build_model.py"], object_dir)
        if return_code != 0 or not (object_dir / "model.stl").is_file():
            tail = _clip_error(build_output)
            history.append({"attempt": attempt, "stage": "build", "error": tail})
            feedback = (
                f"代码执行失败（退出码 {return_code}）。完整报错：\n{tail}\n"
                if return_code != 0 else
                f"代码执行成功但没有生成 model.stl。输出：\n{tail}\n"
            )
            feedback += _crash_hint(return_code, tail)
            if _stuck(history):
                break
            continue

        artifacts = _artifact_names(object_dir)
        targets = ["model.stl"]
        if "model.urdf" in artifacts:
            targets.append("model.urdf")
            targets.extend(
                n for n in artifacts if n.startswith("link_") and n.endswith(".stl")
            )

        has_assembly = (object_dir / "assembly.json").is_file()
        if wants_assembly and not has_assembly:
            # 要求了装配却没产出, 直接回传——这比让它过校验然后前端没得播好。
            feedback = (
                "这是装配体，但代码没有生成 assembly.json。请用 cadkit.part() 逐件登记、"
                "cadkit.mate() 声明配合，末尾调用 cadkit.export_assembly()。"
            )
            history.append({"attempt": attempt, "stage": "assembly", "error": feedback})
            continue

        flags = ["--assembly", "assembly.json"] if has_assembly else []

        push("bash:validate")
        validation_code, validation_output = await _run(
            [str(PYTHON), str(VALIDATOR), *flags, *targets], object_dir
        )
        validation = _parse_validation(validation_output)
        last_validation = validation

        if validation_code == 0 and validation.get("ok"):
            _snapshot(object_dir, object_dir / ".last_good")
            mate_notes = _assembly_feedback(validation)
            result = {
                "status": "ok",
                "files": artifacts,
                "validation": validation,
                "attempts": attempt,
                "engine": "codex-generated",
                "history": history,
                "summary": f"{spec.get('label')}已生成，完整性校验通过（第 {attempt} 次尝试）。",
            }
            if has_assembly:
                result["assembly"] = "assembly.json"
                if mate_notes:
                    # 硬校验过了但配合声明对不上: 模型可用, 只是装配语义存疑。
                    # 报出来而不是咽下去——这正是后续 benchmark 要量化的那个信号。
                    result["summary"] += f"（{len(mate_notes) - 1} 条配合声明与几何不符）"
            return result

        feedback = _validation_feedback(validation)
        extra = _assembly_feedback(validation)
        if extra:
            feedback += "\n" + "\n".join(extra)
        history.append({"attempt": attempt, "stage": "validate", "error": feedback})
        if _stuck(history):
            break

    # 轮次用尽, 但如果卡住的只是"零件之间摆位重叠"这一类装配语义问题
    # （每个零件本身水密、schema 一致）, 交付带告警的模型比交一片空白有用得多:
    # 用户至少能看到零件、能播装配过程, 干涉清单也明明白白摆在面板上。
    if _interference_only(last_validation):
        hits = _interference_list(last_validation)
        _snapshot(object_dir, object_dir / ".last_good")
        return {
            "status": "ok",
            "degraded": "interference",
            "files": _artifact_names(object_dir),
            "validation": last_validation,
            "attempts": max_attempts,
            "engine": "codex-generated",
            "history": history,
            "assembly": "assembly.json",
            "summary": (
                f"{spec.get('label')}已生成，各零件几何合法、装配过程可播放，"
                f"但有 {len(hits)} 处零件互相侵入未能在 {max_attempts} 次尝试内修好，"
                f"该处尺寸需人工复核。"
            ),
        }

    # 所有轮次都失败了: 如果之前某一轮曾经通过, 回滚到那一版而不是把坏的交出去。
    # 现在的循环里第一次通过就 return 了, 这条路径要到"精修轮"落地后才会真正
    # 被触发; 先把机制放好, 免得那时候忘了加。
    restored = _restore(object_dir, object_dir / ".last_good")
    if restored:
        return {
            "status": "ok",
            "files": _artifact_names(object_dir),
            "attempts": max_attempts,
            "engine": "codex-generated",
            "history": history,
            "assembly": "assembly.json" if (object_dir / "assembly.json").is_file() else None,
            "summary": (
                f"后续 {max_attempts} 次尝试均未通过，已回滚到此前校验通过的版本。"
            ),
        }

    return {
        "status": "failed",
        "files": _artifact_names(object_dir),
        "attempts": max_attempts,
        "engine": "codex-generated",
        "history": history,
        "summary": (
            f"尝试 {max_attempts} 次仍未通过校验。最后一次的问题：\n{feedback}"
        ),
    }
