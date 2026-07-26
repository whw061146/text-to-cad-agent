"""Planner 驱动的会话状态机。

后端不再猜测用户想要什么：物体类型、要问的问题、参数、建模步骤全部来自
Codex Planner。这里只做三件事——把用户的结构化回答翻译成规划器能读的历史、
控制轮次预算、按 plan 触发生成。
"""

from __future__ import annotations

import base64
import copy
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

import colorize
import generator
import motion
import palette as palette_mod
import planner

CONFIRM_QUESTION_ID = "__confirm__"
CONFIRM_OPTIONS = [
    {"id": "confirm", "label": "确认，开始生成", "detail": "按上面的方案生成模型",
     "recommended": True, "reason": "方案参数已经完整，可以直接建模"},
    {"id": "revise", "label": "我要调整", "detail": "说明想改哪里，重新规划"},
]


def _read_json(path: Path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return default
    # 合法 JSON 但结构不对（半截写入留下 null/[]）也要退回默认值，
    # 否则后面 state["objects"] 会抛 TypeError，该会话此后每次请求都 502。
    if not isinstance(value, type(default)):
        return default
    if isinstance(default, dict):
        for key, fallback in default.items():
            if not isinstance(value.get(key), type(fallback)) and fallback is not None:
                value[key] = fallback
    return value


def _write_json(path: Path, value) -> None:
    """先写临时文件再原子替换，避免进程中断留下半截 JSON。"""
    text = json.dumps(value, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _describe_answers(questions: list[dict], answers: list[dict]) -> list[dict]:
    """把前端回传的结构化回答翻译成规划器能读懂的自然语言。

    跳过（skip）按推荐项落定，并明确标注是系统替用户选的，
    这样规划器知道这不是用户的强需求，后续可以调整。
    """
    by_id = {q["id"]: q for q in questions}
    described = []
    for answer in answers:
        question = by_id.get(answer.get("question_id"))
        if question is None:
            continue
        options = {o["id"]: o for o in question.get("options", [])}
        kind = answer.get("type")

        if kind == "option":
            option = options.get(answer.get("option_id"))
            if option is None:
                continue
            text = f"{option['label']}（{option.get('detail', '')}）"
        elif kind == "custom":
            text = (answer.get("text") or "").strip()
            if not text:
                continue
            text = f"用户自己填写：{text}"
        elif kind == "skip":
            recommended = next(
                (o for o in question.get("options", []) if o.get("recommended")), None
            )
            if recommended is None:
                continue
            text = (f"用户跳过了这题，采用推荐项 {recommended['label']}"
                    f"（{recommended.get('detail', '')}）")
        else:
            continue

        described.append({"question": question["question"], "answer": text})
    return described


_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,(.+)$", re.S)
_ATTACH_EXT = {"png": "png", "jpeg": "jpg", "webp": "webp"}


def _save_attachment(ws: Path, data_url: str, round_no: int) -> str | None:
    """图片落盘 attachments/round-<n>.<ext>，返回相对路径；坏 URL 返回 None。"""
    m = _DATA_URL_RE.match(data_url or "")
    if not m:
        return None
    try:
        data = base64.b64decode(m.group(2))
    except Exception:  # noqa: BLE001
        return None
    rel = f"attachments/round-{round_no}.{_ATTACH_EXT[m.group(1)]}"
    path = ws / rel
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return rel


def _latest_image(ws: Path, item: dict) -> tuple[str | None, list[str] | None]:
    """取该作品历史里最近一张图片 → (data URL, 主色列表)。没有则 (None, None)。"""
    for entry in reversed(item.get("history", [])):
        rel = entry.get("image")
        if not rel:
            continue
        path = ws / rel
        try:
            data = path.read_bytes()
        except OSError:
            return None, None
        mime = "jpeg" if path.suffix == ".jpg" else path.suffix.lstrip(".")
        url = f"data:image/{mime};base64,{base64.b64encode(data).decode()}"
        return url, (palette_mod.extract_palette(data) or None)
    return None, None


def _new_object(state: dict, message: str) -> dict:
    item = {
        "id": f"obj-{len(state['objects']) + 1:02d}",
        "label": "规划中…",
        "kind": "static",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "history": [{"role": "user", "text": message}],
        "rounds_used": 0,
        "planner": None,
        "result": None,
        "files": [],
    }
    state["objects"].append(item)
    state["active_id"] = item["id"]
    return item


def _find_base(state: dict) -> dict | None:
    """最近一个生成成功的作品：增量修改的基准。"""
    for item in reversed(state["objects"]):
        if (item.get("result") or {}).get("status") == "ok":
            return item
    return None


def _base_context(source: dict) -> dict:
    plan = (source.get("planner") or {}).get("plan") or {}
    return {
        "object_id": source["id"],
        "label": source.get("label"),
        "summary": plan.get("summary"),
        "parameters": plan.get("parameters") or {},
        "parts": plan.get("parts") or [],
    }


def _record_planner(item: dict, data: dict) -> None:
    item["planner"] = data
    item["label"] = data.get("label") or item["label"]
    item["kind"] = data.get("kind", "static")
    item["slug"] = data.get("object_slug", item["id"])
    # 增量判定每轮都以规划器最新的说法为准: 用户在澄清中途改主意
    # ("算了, 做个新的")时, mode 会跟着翻回 new。
    item["mode"] = data.get("mode", "new")
    if item["mode"] == "revise" and item.get("base"):
        item["derived_from"] = item["base"]["object_id"]
    else:
        item.pop("derived_from", None)
    item["history"].append({
        "role": "planner",
        "questions": [{"id": q["id"], "question": q["question"]} for q in data.get("questions", [])],
        "phase": data["phase"],
    })


def _clarify_reply(data: dict) -> str:
    lines = [data["understanding"], ""]
    for index, question in enumerate(data["questions"], 1):
        lines.append(f"{index}. {question['question']}")
        lines.append(f"   （{question['why']}）")
    if data.get("assumptions"):
        lines.append("")
        lines.append("这些细节我先替你定了，方案页里可以改：")
        lines.extend(f"· {a['topic']}：{a['decision']}" for a in data["assumptions"])
    return "\n".join(lines)


def _plan_reply(data: dict) -> str:
    plan = data["plan"]
    lines = [data["understanding"], "", f"方案：{plan['summary']}", "", "建模步骤："]
    lines.extend(f"{i}. {s}" for i, s in enumerate(plan["steps"], 1))
    if plan.get("parameters"):
        lines.append("")
        lines.append("关键参数：")
        lines.extend(f"· {k} = {v}" for k, v in plan["parameters"].items())
    if plan.get("risks"):
        lines.append("")
        lines.append("已知风险：")
        lines.extend(f"· {r}" for r in plan["risks"])
    lines.append("")
    lines.append("确认开始生成，还是要调整？")
    return "\n".join(lines)


def _confirm_question(data: dict) -> dict:
    """方案确认本身也走同一套问题协议，前端不需要为它写特例。"""
    return {
        "id": CONFIRM_QUESTION_ID,
        "question": "这个方案可以开始生成吗？",
        "why": "确认后会直接进入建模，生成需要一两分钟",
        "importance": "critical",
        "options": CONFIRM_OPTIONS,
        "allow_custom": True,
        "custom_hint": "想改什么直接说，例如：底座再大一点、去掉侧面开孔",
        "allow_skip": False,
    }


# 只有整句就是一句同意时才算确认。早期用子串匹配 "可以"/"开始"/"没问题",
# 结果 "底座可以再大一点"、"开始的地方要圆一点" 全被判成确认: 用户的修改意见
# 被丢弃、直接跑几分钟建模, 生成完还会被当成新需求换作品, 再也改不回来。
AFFIRMATIONS = {
    "确认", "确认生成", "确认开始生成", "确认，开始生成", "确定", "同意",
    "开始", "开始生成", "生成吧", "可以", "可以了", "行", "好", "好的",
    "没问题", "就这样", "ok", "okay", "yes",
}
_TRIM = " \t　。．，,.!！?？~、"


def _is_confirmation(message: str, answers: list[dict]) -> bool | None:
    """返回 True=确认生成，False=要求调整，None=没有明确表态。"""
    for answer in answers:
        if answer.get("question_id") != CONFIRM_QUESTION_ID:
            continue
        if answer.get("type") == "option":
            return answer.get("option_id") == "confirm"
        return False  # 自定义输入即调整意见

    text = (message or "").strip(_TRIM)
    if not text:
        return None
    return text.lower() in AFFIRMATIONS


def _public_models(state: dict) -> list[dict]:
    return [
        {"id": item["id"], "label": item["label"], "kind": item["kind"],
         "files": item["files"], "planner": item["planner"], "result": item["result"]}
        for item in state["objects"] if (item.get("result") or {}).get("status") == "ok"
    ]


def _payload(item: dict, state: dict, reply: str, phase: str,
             questions: list[dict] | None = None) -> dict:
    data = item.get("planner") or {}
    return {
        "reply": reply,
        "phase": phase,
        "understanding": data.get("understanding", ""),
        "questions": questions if questions is not None else [],
        "assumptions": data.get("assumptions", []),
        "plan": data.get("plan"),
        "label": item["label"],
        "result": item.get("result"),
        "files": item.get("files", []),
        "models": _public_models(state),
        "active_model_id": item["id"],
    }


async def _plan(item: dict, push: Callable[[str], None], ws: Path) -> dict:
    """调规划器并记录结果，同时上报进度供前端流程面板同步。"""
    push("planner:request")
    image_url, pal = _latest_image(ws, item)
    data = await planner.plan_turn(item["history"], item["rounds_used"],
                                   base=item.get("base"),
                                   image=image_url, palette=pal,
                                   mode_hint=item.get("mode_hint"))
    push("planner:response")
    _record_planner(item, data)
    push("write:planner.json")
    return data


# 基准代码超过这个长度就放弃增量(退回全新生成): 过长的代码塞进提示词
# 会挤占修复重试的上下文, 而会撑到这个量级的多半是模型跑飞的产物。
MAX_BASE_CODE_CHARS = 24_000


def _base_code(ws: Path, source_id: str) -> str | None:
    """取 base 作品**已验证通过**的代码。快照优先：objects/<id>/build_model.py
    可能是之后某次失败尝试留下的，.last_good 才保证是过了校验的那版。"""
    object_dir = ws / "objects" / source_id
    for candidate in (object_dir / ".last_good" / "build_model.py",
                      object_dir / "build_model.py"):
        try:
            code = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        if code.strip() and len(code) <= MAX_BASE_CODE_CHARS:
            return code
    return None


async def _do_generate(ws: Path, item: dict, push: Callable[[str], None]) -> None:
    object_dir = ws / "objects" / item["id"]
    spec = {
        "label": item["label"],
        "kind": item["kind"],
        "plan": item["planner"]["plan"],
        "assumptions": item["planner"].get("assumptions", []),
    }
    if item.get("derived_from"):
        code = _base_code(ws, item["derived_from"])
        if code:
            spec["base_code"] = code
    item["result"] = await generator.generate(object_dir, spec, push)
    if item["result"].get("status") == "ok":
        # post-build 配色: 确定性合并 plan 颜色 → assembly.json + 有色 model.glb。
        extra = colorize.apply_plan_colors(object_dir, spec["plan"])
        for name in extra:
            if name not in item["result"].get("files", []):
                item["result"].setdefault("files", []).append(name)
        # post-build 任务演示: 若 plan 是"夹取"任务且产出了 URDF, 合成夹取动作。
        task = (spec["plan"] or {}).get("task") or {}
        urdf_path = object_dir / "model.urdf"
        if task.get("type") == "pick" and urdf_path.is_file():
            m = motion.synthesize_pick(urdf_path)
            if m:
                if task.get("target_size_mm"):        # 用户/规划器指定的目标尺寸
                    r = float(task["target_size_mm"]) / 2
                    m["target"] = {"kind": task.get("target", "egg"),
                                   "radius_mm": r, "long_mm": r * 1.35}
                (object_dir / "motion.json").write_text(
                    json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
                if "motion.json" not in item["result"].get("files", []):
                    item["result"].setdefault("files", []).append("motion.json")
    item["files"] = [
        f"/models/{ws.name}/objects/{item['id']}/{name}"
        for name in item["result"].get("files", [])
    ]
    _write_json(object_dir / "result.json", item["result"])
    push("write:result.json")


async def process_turn(ws: Path, message: str, answers: list[dict],
                       push: Callable[[str], None],
                       image: str | None = None,
                       mode_hint: str | None = None) -> dict:
    state_path = ws / "conversation.json"
    state = _read_json(state_path, {"active_id": None, "objects": []})
    active = next(
        (o for o in state["objects"] if o["id"] == state.get("active_id")), None
    )
    answers = answers or []

    finished = (active or {}).get("result", {}) or {}
    try:
        if active is None or finished.get("status") in {"ok", "failed"}:
            # 新需求：开一个新作品，历史作品保留。若会话里已有生成成功的作品,
            # 附上它的摘要, 让规划器判断这是增量修改(revise)还是独立新物体。
            base_source = _find_base(state)
            active = _new_object(state, message)
            if mode_hint:
                active["mode_hint"] = mode_hint    # 输出类型偏好, 贯穿这个作品
            if base_source is not None:
                active["base"] = _base_context(base_source)
            if image:
                rel = _save_attachment(ws, image, active["rounds_used"] + 1)
                if rel:
                    active["history"][0]["image"] = rel
            data = await _plan(active, push, ws)
            phase, reply, questions = _finish_planning(active, data)

        elif active["planner"] and active["planner"]["phase"] == "plan_ready":
            decision = _is_confirmation(message, answers)
            if decision is True:
                phase = "generating"
                await _do_generate(ws, active, push)
                phase = "done" if active["result"]["status"] == "ok" else "failed"
                reply = active["result"]["summary"]
                if phase == "done":
                    reply += "\n\n可以继续描述下一个物体，历史作品不会丢失。"
                questions = []
            else:
                # 调整意见：连同结构化回答一起交回规划器重新出方案。
                active["history"].append({
                    "role": "answers",
                    "items": _describe_answers(
                        [_confirm_question(active["planner"])], answers),
                    "free_text": message,
                })
                if image:
                    rel = _save_attachment(ws, image, active["rounds_used"] + 1)
                    if rel:
                        active["history"][-1]["image"] = rel
                # 修订也要计入轮次预算，否则 plan_review ↔ revise 可以无限来回，
                # must_finish 永远不触发，「全会话最多 2 轮」在这条路径上失效。
                active["rounds_used"] += 1
                data = await _plan(active, push, ws)
                phase, reply, questions = _finish_planning(active, data)
        else:
            # 澄清阶段：把这一轮回答记进历史，再问规划器下一步。
            current = active["planner"]["questions"] if active["planner"] else []
            active["history"].append({
                "role": "answers",
                "items": _describe_answers(current, answers),
                "free_text": message,
            })
            if image:
                rel = _save_attachment(ws, image, active["rounds_used"] + 1)
                if rel:
                    active["history"][-1]["image"] = rel
            active["rounds_used"] += 1
            data = await _plan(active, push, ws)
            phase, reply, questions = _finish_planning(active, data)
    finally:
        # 即使这一轮抛异常也要落盘：磁盘上可能已经写了产物文件，
        # 状态不写回去会和产物对不上，用户下一轮会拿到错乱的上下文。
        if active is not None:
            _write_json(state_path, state)
            _write_json(ws / "planner.json", active.get("planner"))
    if active.get("result"):
        _write_json(ws / "result.json", active["result"])
    return _payload(active, state, reply, phase, questions)


def _finish_planning(item: dict, data: dict) -> tuple[str, str, list[dict]]:
    if data["phase"] == "clarifying":
        return "clarifying", _clarify_reply(data), data["questions"]
    return "plan_review", _plan_reply(data), [_confirm_question(data)]


async def rebuild_turn(ws: Path, source_id: str, parameters: dict,
                       push: Callable[[str], None]) -> dict:
    """按用户改过的参数重新生成，跳过规划器。

    产出一个**新作品**而不是覆盖原件：用户调参数往往是为了对比大小/比例，
    覆盖掉就没法比了；作品轨道本来就是为累积设计的。

    只调一次 Codex（没有澄清轮次），所以比走完整对话快得多。
    """
    state_path = ws / "conversation.json"
    state = _read_json(state_path, {"active_id": None, "objects": []})
    source = next((o for o in state["objects"] if o["id"] == source_id), None)
    if source is None or not source.get("planner"):
        raise ValueError(f"找不到可复用的作品: {source_id}")

    planner_data = copy.deepcopy(source["planner"])
    plan = planner_data.get("plan") or {}
    old_params = plan.get("parameters") or {}

    # 只接受原参数表里已有的键：前端传什么就建什么会让模型收到臆造的参数名，
    # 生成的代码要么忽略要么按错误语义使用，很难排查。
    changed = {}
    for key, value in (parameters or {}).items():
        if key in old_params and str(old_params[key]) != str(value):
            changed[key] = (old_params[key], value)
            old_params[key] = value
    plan["parameters"] = old_params

    item = {
        "id": f"obj-{len(state['objects']) + 1:02d}",
        "label": f"{source['label']}（调参）",
        "kind": source.get("kind", "static"),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "history": list(source.get("history", [])),
        "rounds_used": source.get("rounds_used", 0),
        "planner": planner_data,
        "result": None,
        "files": [],
        "derived_from": source_id,
        "param_changes": {k: {"from": a, "to": b} for k, (a, b) in changed.items()},
    }
    planner_data["label"] = item["label"]
    state["objects"].append(item)
    state["active_id"] = item["id"]

    try:
        await _do_generate(ws, item, push)
        status = (item.get("result") or {}).get("status")
        phase = "done" if status == "ok" else "failed"
        if changed:
            detail = "、".join(f"{k} {a}→{b}" for k, (a, b) in changed.items())
            reply = f"已按新参数重新生成（{detail}）。"
        else:
            reply = "参数没有变化，按原参数重新生成了一次。"
    finally:
        _write_json(state_path, state)
        _write_json(ws / "planner.json", item.get("planner"))
        if item.get("result"):
            _write_json(ws / "result.json", item["result"])

    return _payload(item, state, reply, phase, [])
