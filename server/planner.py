"""Codex 规划器：把自然语言需求变成结构化澄清问题与建模方案。

与旧版硬编码状态机的区别：物体类型、要问的问题、选项、参数、执行步骤
全部由 Codex 产出；后端只负责协议校验、轮次预算和状态存储。
"""

from __future__ import annotations

import json
import re

from codex_api import CodexAPIError
from llm import complete

# 轮次预算：全会话最多问几轮、每轮最多几个问题。
MAX_CLARIFY_ROUNDS = 2
MAX_QUESTIONS_PER_ROUND = 3
MAX_OPTIONS_PER_QUESTION = 4

SYSTEM_RULES = """你是 Text-to-CAD 系统的需求规划器（Planner）。
用户用自然语言描述想要的三维实体，你要把它变成一份能直接驱动 CAD 代码生成的方案。

## 输出格式（必须严格遵守）
只输出一个 JSON 对象。不要 markdown 代码围栏，不要任何解释性文字。

{
  "phase": "clarifying" 或 "plan_ready",
  "mode": "new 或 revise（只在提示词提供了「已有作品上下文」时需要判断；没有上下文时固定为 new）",
  "object_slug": "英文小写短横线标识，如 desk-lamp / spur-gear，用于目录名",
  "label": "中文展示名，如 折叠桌面台灯",
  "kind": "static 或 articulated",
  "understanding": "一句话中文：我理解你要做的是……（让用户能纠错）",
  "questions": [ ... ],
  "assumptions": [ ... ],
  "plan": { ... } 或 null
}

questions 中每个元素：
{
  "id": "稳定英文 id，如 shade_style",
  "question": "问用户的中文问题",
  "why": "一句话说明为什么这个问题值得问",
  "importance": "critical" 或 "optional",
  "options": [
    {"id": "opt_a", "label": "简短选项名", "detail": "这个选项具体意味着什么（含关键尺寸）",
     "recommended": true, "reason": "为什么推荐它（仅推荐项需要）"}
  ],
  "allow_custom": true,
  "custom_hint": "自定义输入的提示，如：直接写直径毫米数",
  "allow_skip": true
}

assumptions 中每个元素：
{"topic": "壁厚", "decision": "3mm", "reason": "打印强度与重量的折中"}

plan（phase 为 plan_ready 时必须给出，clarifying 时为 null）：
{
  "summary": "一句话方案总结",
  "parameters": {"英文参数名_mm": 数值, ...},
  "steps": ["真实的建模步骤，不是套话", ...],
  "risks": ["可能的失败点及应对", ...],
  "output_formats": ["stl", "step"],
  "palette": ["#RRGGBB", ...],
  "color": "#RRGGBB（仅一体成型的单件给整体色；有 parts 时省略）",
  "task": {"type": "pick", "target": "egg/鸡蛋/方块…", "target_size_mm": 40}（仅"夹取任务"时给，见下）,
  "parts": [{"id": "base", "desc": "底板", "color": "#RRGGBB"},
            {"id": "shaft", "desc": "转轴", "std": "608", "color": "#RRGGBB"}],
  "mates": [{"a": "shaft", "b": "base", "type": "coaxial"}]
}
（palette / color 只在用户提供了参考图片时输出；纯文字会话省略这些字段。）

## 该问用户 vs 自己决定（最重要的规则）
该问用户（放进 questions）：
1. 影响外观、整体尺寸、功能形态，且无法从用户原话合理推断的选择；
2. 几个方案各有明显取舍、客观上没有最优解的选择；
3. 选错了要整体重做的选择。

不要问用户（放进 assumptions，你自己拍板）：
1. 纯工程细节：壁厚、圆角半径、网格精度、关节限位、螺纹参数；
2. 有明显行业惯例默认值的参数；
3. 用户原话里已经隐含答案的（说了"桌面小摆件"就不要问要不要一米高）。

## 每个问题的硬性要求
- 给 2~4 个具体选项，选项要写清楚关键尺寸，不能是"大/中/小"这种空话；
- 其中恰好一个 recommended 为 true，并给出 reason；其余为 false；
- allow_custom 一律为 true（用户可以自己填）；
- allow_skip 一律为 true（跳过表示采用推荐项）。

## 轮次纪律
- 每轮最多 3 个问题，重要的排前面；
- 全会话最多 2 轮澄清。信息够了就直接给 plan_ready，不要为了凑轮次而提问；
- 只有一轮预算时，把最关键的问题问完，其余全部放进 assumptions。

## 参数与步骤的要求
- parameters 必须是最终可直接用于建模的具体数值（单位毫米），不能留空或写范围；
- steps 要写这个物体真实的建模路径（用什么基本体、怎么布尔、怎么阵列），
  不要写"需求汇总/建模/校验/交付"这种通用套话；
- kind 为 articulated 时才输出可动关节，output_formats 才包含 urdf；
  纯静态物体（花盆、齿轮、支架、台灯外壳）用 static，不要强行加 URDF。

## 零件拆分（parts / mates）——决定网页能否播放装配过程
判断这个物体在现实中是否由**多个可分离的零件**装配而成：

给出 parts（≥2 项）的情形：轴承座（底座+立臂+轴承+螺钉）、云台（底座+舵机+支架）、
电子外壳（上盖+下壳+螺钉）、夹具（钳身+活动爪+丝杆）——这些零件现实中是分开
制造再装到一起的。

**不要**给 parts（留空或省略）的情形：法兰、齿轮、弹簧、花盆、笔筒这类**一体成型**
的单件。硬拆成零件只会逼生成器编造出并不存在的装配关系。

规则：
- parts 每项要有唯一的英文 id 和中文 desc；标准件（螺钉/轴承/舵机/型材）加 "std" 字段
  写规格，生成器会用真实 STEP 模型而不是拿圆柱近似；
- mates 描述"a 装到 b 上"，type 只有三种：
  coaxial（同轴，如轴装进轴承孔）、on_face（面贴面，如立臂坐在底板上）、touch（仅接触）；
- mates 里引用的 id 必须都在 parts 里出现过；
- 每个非首个零件都应至少出现在一条 mate 里，否则它在装配里是悬空的。

## 规模纪律（硬性上限，超出必然失败）
生成器要把整个方案写成**一段一次跑通的 Python**，规模越大越不可能一次写对。
实测数据：≤6 个零件的方案九成能成，14~16 个零件的方案**从未成功过**。

- **parts 最多 8 个**（可动件同样 8 个：六轴臂 = 底座 + 6 关节件 + 夹爪，正好用满）；
- **末端执行器（夹爪/吸盘/工具）必须保留**，它是功能主体，宁可合并中间连杆也不能砍它；
- steps 最多 10 条；
- 超出就**合并**：螺钉/垫片/紧固件一律不单独建模（写进 assumptions 说明省略）；
  同一段结构上的舵机+支架+外壳合并成一个零件；左右对称件合并成一个 id；
- 用户要"更完整的版本"时，先交付简化版，再让他在下一轮说"给夹爪加细节"——
  **增量细化永远比一次做全更容易成功**，这一点写进 assumptions 告诉用户。

## 夹取任务（用户想看机械臂"夹起/抓起/拿起"某个东西时）
用户说"机械臂夹起一个鸡蛋""抓起方块""拿起螺母"这类**动作+目标物**时：
- kind 仍是 articulated，正常规划这条**带夹爪的臂**（末端必须有可开合夹爪，
  否则没法夹）——臂本体的 parts/mates 照常给；
- 额外在 plan 里加 `"task": {"type": "pick", "target": "鸡蛋", "target_size_mm": 40}`；
  target 是目标物名字，target_size_mm 是它的大致尺寸（毫米，直径/边长量级）；
- **不要**把目标物（鸡蛋/方块）建进 parts —— 它由系统单独生成并演示夹取过程，
  parts 只放机械臂自己的零件；
- 只有明确是"让臂做某个夹取动作"才加 task；单纯"做一个机械臂"不加。

## 有参考图片时的规则
- understanding 里先写清你从图里看到的物体（形状、比例、显著特征），用户要能纠错；
- 方案按图片复刻外形：整体轮廓、关键比例、可见的结构特征都要进 steps/parameters；
- 必须输出 palette：从图片提取的主配色（提示词会附机器提取的主色 hex 供参考，
  你可以修正它，比如把阴影色并入本体色）；
- 有 parts 时给每个零件配 color（语义对应：图里壶身是红的，body 就配红）；
  一体成型的单件给顶层 color；
- 颜色一律 #RRGGBB 大写 hex。没有图片的会话不要输出 palette/color。
"""


class PlannerError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    """从模型输出里剥出 JSON 对象：先试代码围栏，再试首尾大括号。"""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    candidate = fenced.group(1).strip() if fenced else text.strip()
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("输出里找不到 JSON 对象")
        candidate = candidate[start:end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败: {exc}") from exc


def _validate_plan(plan) -> None:
    """plan 对象的完整性。下游 _plan_reply/generator 直接按这些字段取值。"""
    if not isinstance(plan, dict):
        raise ValueError("plan 必须是对象")
    if not isinstance(plan.get("summary"), str) or not plan["summary"].strip():
        raise ValueError("plan.summary 必须是非空字符串")
    params = plan.get("parameters")
    if not isinstance(params, dict) or not params:
        raise ValueError("plan.parameters 必须是非空对象")
    for key, value in params.items():
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"plan.parameters.{key} 必须是数值")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("plan.steps 必须是非空数组")
    for step in steps:
        if not isinstance(step, str) or not step.strip():
            raise ValueError("plan.steps 的每一项都必须是非空字符串")
    _validate_assembly(plan)


VALID_MATE_TYPES = {"coaxial", "on_face", "touch"}


def _validate_assembly(plan: dict) -> None:
    """parts/mates 是可选字段：单体物体不给才是对的，不能因为缺失就报错。

    但一旦给了就必须自洽——id 唯一、mate 引用得到、类型合法。让下游 generator
    拿到一份不自洽的 BOM，只会把错误推迟到几分钟后的建模阶段才暴露。
    """
    parts = plan.get("parts")
    if parts is None:
        return
    if not isinstance(parts, list):
        raise ValueError("plan.parts 必须是数组")
    if len(parts) == 1:
        raise ValueError("plan.parts 要么省略（单体件），要么至少 2 个零件")

    ids = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            raise ValueError(f"plan.parts[{i}] 必须是对象")
        pid = p.get("id")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError(f"plan.parts[{i}].id 必须是非空字符串")
        if pid in ids:
            raise ValueError(f"plan.parts 里 id 重复: {pid}")
        ids.append(pid)

    mates = plan.get("mates")
    if mates is None:
        return
    if not isinstance(mates, list):
        raise ValueError("plan.mates 必须是数组")
    for i, m in enumerate(mates):
        if not isinstance(m, dict):
            raise ValueError(f"plan.mates[{i}] 必须是对象")
        for key in ("a", "b"):
            if m.get(key) not in ids:
                raise ValueError(
                    f"plan.mates[{i}].{key} 引用了不存在的零件 id: {m.get(key)}")
        if m.get("a") == m.get("b"):
            raise ValueError(f"plan.mates[{i}] 的 a 和 b 不能是同一个零件")
        if m.get("type") not in VALID_MATE_TYPES:
            raise ValueError(
                f"plan.mates[{i}].type 必须是 {sorted(VALID_MATE_TYPES)} 之一")


def _validate(data: dict) -> None:
    """校验 Planner 协议。抛 ValueError 时错误信息会回传给模型重试。"""
    if not isinstance(data, dict):
        raise ValueError("顶层必须是 JSON 对象")

    phase = data.get("phase")
    if phase not in {"clarifying", "plan_ready"}:
        raise ValueError('phase 必须是 "clarifying" 或 "plan_ready"')

    if data.get("mode") not in {None, "new", "revise"}:
        raise ValueError('mode 必须是 "new" 或 "revise"')

    for field in ("object_slug", "label", "understanding"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError(f"{field} 必须是非空字符串")

    if data.get("kind") not in {"static", "articulated"}:
        raise ValueError('kind 必须是 "static" 或 "articulated"')

    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", data["object_slug"]):
        raise ValueError("object_slug 只能是小写字母数字和短横线")

    questions = data.get("questions") or []
    if not isinstance(questions, list):
        raise ValueError("questions 必须是数组")
    for q in questions:
        if not isinstance(q, dict):
            raise ValueError("question 必须是对象")
        for field in ("id", "question", "why"):
            if not isinstance(q.get(field), str) or not q[field].strip():
                raise ValueError(f"question.{field} 必须是非空字符串")
        if q.get("importance") not in {"critical", "optional"}:
            raise ValueError('question.importance 必须是 "critical" 或 "optional"')
        options = q.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS_PER_QUESTION:
            raise ValueError(f"question.options 必须有 2~{MAX_OPTIONS_PER_QUESTION} 个")
        recommended = 0
        for opt in options:
            if not isinstance(opt, dict):
                raise ValueError("option 必须是对象")
            for field in ("id", "label", "detail"):
                if not isinstance(opt.get(field), str) or not opt[field].strip():
                    raise ValueError(f"option.{field} 必须是非空字符串")
            if opt.get("recommended") is True:
                recommended += 1
        if recommended != 1:
            raise ValueError(f"问题 {q['id']} 必须恰好有一个 recommended=true 的选项")

    ids = [q["id"] for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError("questions 里存在重复的 id")

    if phase == "clarifying":
        if not questions:
            raise ValueError("phase 为 clarifying 时 questions 不能为空")
        # clarifying 时 plan 必须是 null 或一个完整的 plan。半成品 plan 曾能蒙混过关,
        # 之后被超预算兜底逻辑原样保留并强行改成 plan_ready, 让 _plan_reply 抛 KeyError。
        if data.get("plan") is not None:
            _validate_plan(data["plan"])
    else:
        _validate_plan(data.get("plan"))

    assumptions = data.get("assumptions") or []
    if not isinstance(assumptions, list):
        raise ValueError("assumptions 必须是数组")
    for item in assumptions:
        if not isinstance(item, dict) or not item.get("topic") or not item.get("decision"):
            raise ValueError("assumption 必须含 topic 和 decision")


_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _normalize_colors(plan: dict | None) -> None:
    """配色字段消毒：坏 hex 剔除，缺色按 palette 顺序回填。原地修改。"""
    if not plan:
        return
    palette = [c.upper() for c in plan.get("palette") or []
               if isinstance(c, str) and _HEX_RE.match(c)][:8]
    if palette:
        plan["palette"] = palette
    else:
        plan.pop("palette", None)
    parts = plan.get("parts") or []
    fill = 0   # 缺色零件单独计数轮转 palette, 避免相邻零件撞色
    for part in parts:
        color = part.get("color")
        if isinstance(color, str) and _HEX_RE.match(color):
            part["color"] = color.upper()
        elif palette:
            part["color"] = palette[fill % len(palette)]
            fill += 1
        else:
            part.pop("color", None)
    single = plan.get("color")
    if isinstance(single, str) and _HEX_RE.match(single):
        plan["color"] = single.upper()
    elif palette and not parts:
        plan["color"] = palette[0]
    else:
        plan.pop("color", None)


# 规模上限：与 SYSTEM_RULES 的「规模纪律」对应。实测 ≤6 零件九成能成，
# 14~16 零件从未成功过——模型不一定自觉遵守，所以服务端也要有一道闸门。
MAX_PARTS = 8
# 8 而不是 6: 六轴臂的最小完整零件集是「底座 + 6 个关节件 + 夹爪 = 8」。
# 卡 6 会把末端夹爪当"末尾的次要件"截掉——它排在运动链最后, 但恰恰是
# 用户最在意的功能件(实测踩过: 方案里还留着夹爪关节, 零件表里却没有夹爪)。
MAX_PARTS_ARTICULATED = 8


def _check_scale(data: dict) -> str | None:
    """规模超限时返回给模型的整改说明；合规返回 None。"""
    plan = data.get("plan")
    if not plan:
        return None
    parts = plan.get("parts") or []
    cap = MAX_PARTS_ARTICULATED if data.get("kind") == "articulated" else MAX_PARTS
    if len(parts) > cap:
        kind_word = "可动件" if data.get("kind") == "articulated" else "静态装配"
        return (f"方案有 {len(parts)} 个零件，超过{kind_word}上限 {cap} 个。"
                "请按「规模纪律」合并：紧固件不单独建模、同段结构的舵机+支架+外壳合成一件、"
                "左右对称件合成一个 id，并把省略的细节写进 assumptions。")
    return None


# 末端执行器：运动链上排最后，但功能上最重要，裁剪时必须保住。
_END_EFFECTOR_RE = re.compile(
    r"grip|finger|claw|jaw|hand|tool|suction|effector|夹|爪|指|吸盘|手")


def _trim_scale(data: dict) -> dict:
    """服务端硬裁剪到规模上限：保留主体零件 + 末端执行器，丢掉悬空的 mates。

    零件清单大体按运动链顺序给（底座→大臂→…→夹爪→紧固件），所以从尾部砍
    通常砍掉的是次要件——但**末端执行器是例外**：它排在链尾却是用户最在意的
    功能件（实测踩过：夹爪被当次要件砍掉，方案里却还留着夹爪关节，自相矛盾）。
    被砍的写进 assumptions，用户看得见、可以下一轮要求补回来。
    """
    plan = data["plan"]
    cap = MAX_PARTS_ARTICULATED if data.get("kind") == "articulated" else MAX_PARTS
    parts = plan.get("parts") or []
    if len(parts) <= cap:
        return data

    def _is_end_effector(p):
        return bool(_END_EFFECTOR_RE.search(
            f"{p.get('id', '')} {p.get('desc', '')}"))

    keep = parts[:cap]
    if not any(_is_end_effector(p) for p in keep):
        ee = next((p for p in parts[cap:] if _is_end_effector(p)), None)
        if ee is not None:                 # 用末端执行器换掉最后一个主体件
            keep = keep[:cap - 1] + [ee]
    kept_ids = {id(p) for p in keep}
    dropped = [p.get("desc") or p.get("id") for p in parts if id(p) not in kept_ids]
    plan["parts"] = keep
    kept = {p.get("id") for p in plan["parts"]}
    plan["mates"] = [m for m in (plan.get("mates") or [])
                     if m.get("a") in kept and m.get("b") in kept]
    data.setdefault("assumptions", []).append({
        "topic": "零件精简",
        "decision": f"本轮省略 {len(dropped)} 个次要件：{'、'.join(dropped[:6])}",
        "reason": f"一次生成超过 {cap} 个零件实测从未成功；先交付主体结构，"
                  "下一轮可以说\"把省略的零件补上\"逐步细化",
    })
    return data


def _normalize(data: dict) -> dict:
    """补默认值，保证下游拿到的结构完整。"""
    data.setdefault("questions", [])
    data.setdefault("assumptions", [])
    data.setdefault("plan", None)
    if data.get("mode") not in {"new", "revise"}:
        data["mode"] = "new"
    for q in data["questions"]:
        q.setdefault("allow_custom", True)
        q.setdefault("allow_skip", True)
        q.setdefault("custom_hint", "也可以直接写你想要的具体数值或做法")
        for opt in q["options"]:
            opt.setdefault("recommended", False)
    if data["plan"] is not None:
        data["plan"].setdefault("risks", [])
        data["plan"].setdefault("output_formats", ["stl", "step"])
        _normalize_colors(data["plan"])
        _normalize_task(data)
    return data


def _normalize_task(data: dict) -> None:
    """夹取任务字段消毒：type 白名单 pick；尺寸限合理范围；非任务则剔除。原地改。"""
    plan = data.get("plan") or {}
    task = plan.get("task")
    if not isinstance(task, dict) or task.get("type") != "pick":
        plan.pop("task", None)
        return
    # 夹取任务的臂必须是可动件, 否则夹不动 —— 强制 articulated
    if data.get("kind") != "articulated":
        data["kind"] = "articulated"
    size = task.get("target_size_mm")
    try:
        size = float(size)
        if not (5 <= size <= 200):
            raise ValueError
    except (TypeError, ValueError):
        size = 40.0
    plan["task"] = {"type": "pick",
                    "target": str(task.get("target") or "物体")[:20],
                    "target_size_mm": size}


def _question_to_assumption(question: dict, reason: str) -> dict:
    recommended = next(
        (o for o in question["options"] if o.get("recommended")), question["options"][0]
    )
    return {
        "topic": question["question"],
        "decision": recommended["label"],
        "reason": f"{reason}（{recommended.get('detail', '')}）",
        "from_dropped_question": True,
    }


def _enforce_budget(data: dict) -> dict:
    """服务端硬裁剪：不信任模型自觉遵守每轮问题数上限。

    超出上限时，多余的 optional 问题降级为 assumption（采用推荐项），
    信息不丢，用户仍能在方案页看到并修改。
    """
    questions = data.get("questions") or []
    if len(questions) > MAX_QUESTIONS_PER_ROUND:
        questions.sort(key=lambda q: 0 if q.get("importance") == "critical" else 1)
        for extra in questions[MAX_QUESTIONS_PER_ROUND:]:
            data["assumptions"].append(
                _question_to_assumption(extra, "本轮问题数已达上限，先采用推荐项")
            )
        data["questions"] = questions[:MAX_QUESTIONS_PER_ROUND]
    return data


def _degraded(user_request: str) -> dict:
    """Codex 连续失败时的兜底：给一个通用问题，而不是抛 500 让页面白屏。"""
    return _normalize({
        "phase": "clarifying",
        "object_slug": "custom-object",
        "label": "自定义模型",
        "kind": "static",
        "understanding": f"我先按「{user_request[:40]}」理解，但规划服务暂时不稳定，需要你补充关键信息。",
        "questions": [{
            "id": "overall_size",
            "question": "这个物体的整体尺寸大概多大？",
            "why": "尺寸决定所有其他参数的比例，是建模的起点",
            "importance": "critical",
            "options": [
                {"id": "opt_small", "label": "桌面小件（约 80mm）",
                 "detail": "最大外廓约 80mm，适合摆件和打印测试",
                 "recommended": True, "reason": "多数需求属于这一档，打印时间也最短"},
                {"id": "opt_medium", "label": "中等（约 150mm）", "detail": "最大外廓约 150mm"},
                {"id": "opt_large", "label": "较大（约 300mm）", "detail": "最大外廓约 300mm"},
            ],
        }],
        "assumptions": [],
        "plan": None,
        "degraded": True,
    })


def _format_history(history: list[dict]) -> str:
    """把会话历史压成给模型看的文本。"""
    lines = []
    for entry in history:
        role = entry.get("role")
        if role == "user":
            note = "（附了一张参考图片）" if entry.get("image") else ""
            lines.append(f"用户: {entry['text']}{note}")
        elif role == "answers":
            for ans in entry["items"]:
                lines.append(f"用户回答[{ans['question']}]: {ans['answer']}")
            if entry.get("free_text"):
                lines.append(f"用户补充: {entry['free_text']}")
            if entry.get("image"):
                lines.append("用户附了一张参考图片")
        elif role == "planner":
            asked = "、".join(q["question"] for q in entry.get("questions", []))
            lines.append(f"你上轮提问: {asked or '(给出了方案)'}")
    return "\n".join(lines)


def _base_section(base: dict) -> str:
    """已有作品上下文。给了它，规划器才需要在 new / revise 之间做判断。"""
    params = json.dumps(base.get("parameters") or {}, ensure_ascii=False)
    parts = "、".join(
        f"{p.get('id')}({p.get('desc', '')})" for p in base.get("parts") or []
    ) or "（单体件，无零件清单）"
    return f"""
## 已有作品上下文（判断 mode 用）
当前会话刚生成完一个作品：
- 名称：{base.get('label')}
- 方案：{base.get('summary') or '（无）'}
- 参数：{params}
- 零件：{parts}

判断用户这次的输入属于哪种：
1. **对这个作品的修改/增补**（如"在小车上放一个水杯"、"把底座加大"、"加个把手"）
   → 输出 "mode": "revise"，并给出**完整的新方案**（保留的部分 + 修改/新增的部分）：
   - parameters 沿用原参数名和数值，只改需要改的、只加新增的；
   - parts 包含原有零件（id 保持不变）和新增零件，mates 补上新零件的装配关系；
   - steps 明确写哪些结构保留、哪些新增/修改；
   - label 要反映修改后的整体（如"带水杯的玩具小车"）。
2. **一个独立的新物体**（如"再做一个台灯"）
   → 输出 "mode": "new"，完全忽略上面的旧作品上下文。
"""


# 用户在界面选的"输出类型"偏好 → 给规划器的强引导。明显不合理时(给笔筒选动态)
# 规划器可以 override 并在 understanding 里说明。
_MODE_HINTS = {
    "static": "【用户偏好：静态模型】优先做成一体成型的静态实体(kind=static, 不拆零件)，"
              "除非物体现实中确实由多个可分离零件组成。",
    "assembly": "【用户偏好：静态组装】优先拆成多个可分离零件的静态装配"
                "(kind=static 且 parts≥2)，以便演示装配过程；但别硬拆一体件。",
    "dynamic": "【用户偏好：动态演示】优先做成可动件(kind=articulated, 带关节)；"
               "若用户描述里含夹取/搬运类动作, 按「夹取任务」规则加 task 字段。"
               "但纯静态物体(花盆/齿轮/笔筒)不要硬加关节。",
}


def _build_prompt(history: list[dict], rounds_used: int, error: str | None = None,
                  base: dict | None = None, palette: list[str] | None = None,
                  has_image: bool = False, mode_hint: str | None = None) -> str:
    remaining = MAX_CLARIFY_ROUNDS - rounds_used
    if remaining <= 0:
        budget_note = (
            "【本轮必须收尾】澄清轮次已用完。phase 必须是 plan_ready，questions 必须为空数组，"
            "所有还没确定的细节自己拍板并写进 assumptions。"
        )
    else:
        budget_note = (
            f"【轮次预算】还剩 {remaining} 轮澄清机会。"
            "如果现有信息已经够建模，就直接给 plan_ready，不要凑轮次。"
        )

    base_note = _base_section(base) if base else ""
    image_note = ""
    if has_image:
        hint = (f"机器提取的主色（仅供参考，可修正）：{', '.join(palette)}\n"
                if palette else "")
        image_note = ("\n## 参考图片\n用户随消息附了一张参考图片（见多模态输入）。"
                      f"请按上面「有参考图片时的规则」一节处理。\n{hint}")
    mode_note = ""
    hint_text = _MODE_HINTS.get((mode_hint or "").strip().lower())
    if hint_text:
        mode_note = f"\n## 输出类型偏好\n{hint_text}\n"
    prompt = (f"{SYSTEM_RULES}{base_note}{image_note}{mode_note}\n\n## 当前会话\n"
              f"{_format_history(history)}\n\n{budget_note}\n")
    if error:
        prompt += (
            f"\n【重要】你上一次的输出不符合协议：{error}\n"
            "请重新输出一个完全符合上述 schema 的 JSON 对象，只要 JSON，不要任何其他内容。\n"
        )
    return prompt


async def plan_turn(history: list[dict], rounds_used: int,
                    base: dict | None = None, image: str | None = None,
                    palette: list[str] | None = None,
                    mode_hint: str | None = None) -> dict:
    """调 Codex 规划一轮。校验失败带错重试，全失败则降级。

    base 是"最近一个生成成功的作品"的摘要；给了它，规划器会判断新输入是
    增量修改（mode=revise）还是独立新物体（mode=new）。

    轮次预算用尽时，"必须返回 plan_ready" 被当作协议的一部分校验：
    模型若仍然提问，会被当成违规带错重试，而不是让对话无限追问下去。
    """
    must_finish = rounds_used >= MAX_CLARIFY_ROUNDS
    error: str | None = None
    last_valid: dict | None = None

    for _ in range(3):
        try:
            raw = await complete(
                _build_prompt(history, rounds_used, error, base,
                              palette=palette, has_image=image is not None,
                              mode_hint=mode_hint),
                images=[image] if image else None)
        except CodexAPIError as exc:
            error = str(exc)
            continue
        try:
            data = _extract_json(raw)
            _validate(data)
        except ValueError as exc:
            error = str(exc)
            continue

        data = _enforce_budget(_normalize(data))
        if must_finish and data["phase"] == "clarifying":
            last_valid = data
            error = ("澄清轮次预算已用完，phase 必须是 plan_ready 且 questions 为空数组，"
                     "剩下的细节请自己决定并写进 assumptions。")
            continue
        # 规模闸门: 零件太多的方案交给生成器必然烧光重试次数还失败,
        # 不如当场退回让规划器自己合并——这一步比事后修代码便宜得多。
        scale_error = _check_scale(data)
        if scale_error:
            last_valid = data
            error = scale_error
            continue
        return data

    if must_finish and last_valid is not None:
        # 模型执意继续提问：把它最后一次的问题按推荐项落定，自己收尾。
        for question in last_valid["questions"]:
            last_valid["assumptions"].append(
                _question_to_assumption(question, "澄清轮次已用完，采用推荐项")
            )
        last_valid["questions"] = []
        last_valid["phase"] = "plan_ready"
        # 这条路上模型从没给过合法 plan（给了就直接 return 了），所以自己造一个。
        # parameters 留空，由生成器按 assumptions 自行推算——generator 对空参数表
        # 有专门的提示分支，不会拿着空表硬套"必须严格采用"。
        decided = "；".join(
            f"{a['topic']}={a['decision']}" for a in last_valid["assumptions"]
        ) or "无"
        last_valid["plan"] = {
            "summary": f"按已确定的设计细节生成{last_valid['label']}",
            "parameters": {},
            "steps": [f"按这些已确定的细节推算具体尺寸并建模：{decided}"],
            "risks": ["参数由系统兜底推断，可能与预期有偏差"],
            "output_formats": ["stl", "step"],
        }
        last_valid["degraded"] = True
        return last_valid

    # 模型三次都不肯瘦身: 方案本身是合法的, 只是太大——服务端裁到上限交付,
    # 比退化成"无参数兜底方案"强得多(那等于把用户的需求整个丢掉)。
    if last_valid is not None and last_valid.get("plan"):
        return _trim_scale(last_valid)

    user_request = next((e["text"] for e in history if e.get("role") == "user"), "你的需求")
    return _degraded(user_request)
