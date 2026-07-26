#!/usr/bin/env python
"""兜底路径单元测试（不调真实模型，用假 complete 注入各种坏输出）。

覆盖的是平时跑不到、但线上一定会遇到的分支：模型输出不合协议、
超轮次仍然提问、API 连续失败、AST 白名单绕过尝试。
"""
import asyncio
import json
import sys
from pathlib import Path

import codex_api
import generator
import planner
import workflow

PASS, FAIL = [], []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASS if condition else FAIL).append(name)
    print(f"{'✓' if condition else '✗'} {name}{'  ' + detail if detail else ''}")


def fake_complete(*responses):
    """依次返回给定响应；用完后重复最后一个。"""
    calls = {"n": 0}

    async def _complete(prompt, on_delta=None, images=None):
        i = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        value = responses[i]
        if isinstance(value, Exception):
            raise value
        return value

    _complete.calls = calls
    return _complete


GOOD_QUESTION = {
    "phase": "clarifying", "object_slug": "test-thing", "label": "测试件",
    "kind": "static", "understanding": "理解",
    "questions": [{
        "id": "q1", "question": "多大？", "why": "尺寸决定一切", "importance": "critical",
        "options": [
            {"id": "a", "label": "小", "detail": "50mm", "recommended": True, "reason": "常用"},
            {"id": "b", "label": "大", "detail": "200mm"},
        ],
    }],
    "assumptions": [], "plan": None,
}

GOOD_PLAN = {
    "phase": "plan_ready", "object_slug": "test-thing", "label": "测试件",
    "kind": "static", "understanding": "理解", "questions": [], "assumptions": [],
    "plan": {"summary": "做个测试件", "parameters": {"size_mm": 50},
             "steps": ["造型"], "risks": [], "output_formats": ["stl"]},
}


async def test_protocol_retry():
    """坏 JSON → 缺字段 → 合法：应该重试到成功，而不是抛错。"""
    codex_api.complete = planner.complete = fake_complete(
        "这不是 JSON",
        json.dumps({"phase": "clarifying"}),          # 缺一堆必填字段
        json.dumps(GOOD_QUESTION),
    )
    data = await planner.plan_turn([{"role": "user", "text": "做个东西"}], 0)
    check("坏输出能重试到成功", data["phase"] == "clarifying" and not data.get("degraded"),
          f"phase={data['phase']}")
    check("重试确实发生了 3 次", planner.complete.calls["n"] == 3,
          f"实际 {planner.complete.calls['n']} 次")


async def test_two_recommended_rejected():
    """两个 recommended 必须判违规——这是前端渲染的硬契约。"""
    bad = json.loads(json.dumps(GOOD_QUESTION))
    bad["questions"][0]["options"][1]["recommended"] = True
    planner.complete = fake_complete(json.dumps(bad), json.dumps(GOOD_QUESTION))
    data = await planner.plan_turn([{"role": "user", "text": "x"}], 0)
    check("两个推荐项被判违规并重试", planner.complete.calls["n"] == 2 and not data.get("degraded"))


async def test_budget_exhausted():
    """轮次用尽还提问：应被判违规；模型执意不改就自动收尾成方案。"""
    planner.complete = fake_complete(json.dumps(GOOD_QUESTION))   # 每次都提问
    data = await planner.plan_turn([{"role": "user", "text": "x"}], planner.MAX_CLARIFY_ROUNDS)
    check("超预算强制收尾为 plan_ready", data["phase"] == "plan_ready", f"phase={data['phase']}")
    check("未答问题落定为 assumption",
          any(a.get("from_dropped_question") for a in data["assumptions"]))
    check("收尾结果带 plan 对象", isinstance(data.get("plan"), dict))


async def test_budget_respects_valid_plan():
    """轮次用尽但模型正常给了方案：不该被误判。"""
    planner.complete = fake_complete(json.dumps(GOOD_PLAN))
    data = await planner.plan_turn([{"role": "user", "text": "x"}], planner.MAX_CLARIFY_ROUNDS)
    check("预算用尽时正常方案直接通过",
          data["phase"] == "plan_ready" and not data.get("degraded")
          and planner.complete.calls["n"] == 1)


async def test_api_down_degrades():
    """API 全程失败：给降级问题，不能抛异常让页面白屏。"""
    planner.complete = fake_complete(codex_api.CodexAPIError("网关炸了"))
    data = await planner.plan_turn([{"role": "user", "text": "做个台灯"}], 0)
    check("API 挂了会降级而非抛错", data.get("degraded") is True and data["questions"])
    q = data["questions"][0]
    check("降级问题仍满足前端契约",
          sum(1 for o in q["options"] if o.get("recommended")) == 1
          and q["allow_custom"] and q["allow_skip"])


async def test_question_cap():
    """超过每轮上限的问题降级为 assumption，信息不丢。"""
    many = json.loads(json.dumps(GOOD_QUESTION))
    many["questions"] = []
    for i in range(6):
        q = json.loads(json.dumps(GOOD_QUESTION["questions"][0]))
        q["id"] = f"q{i}"
        q["importance"] = "critical" if i < 2 else "optional"
        many["questions"].append(q)
    planner.complete = fake_complete(json.dumps(many))
    data = await planner.plan_turn([{"role": "user", "text": "x"}], 0)
    check("每轮问题数被裁到上限",
          len(data["questions"]) == planner.MAX_QUESTIONS_PER_ROUND,
          f"实际 {len(data['questions'])} 题")
    check("超出的问题降级为 assumption 而非丢弃",
          len([a for a in data["assumptions"] if a.get("from_dropped_question")]) == 3)
    check("critical 问题被优先保留",
          all(q["importance"] == "critical" for q in data["questions"][:2]))


def test_ast_guard():
    """AST 白名单：常见绕过手法都要拦下（每条都实测过能绕过旧版）。"""
    blocked = {
        "import os": "import os",
        "from os import system": "from os import system",
        "eval": "eval('1')",
        "exec": "exec('x=1')",
        "__import__": "__import__('os')",
        "绝对路径写入": "open('/etc/passwd', 'w')",
        "路径穿越": "open('../../etc/x', 'w')",
        "家目录路径": "open('~/x', 'w')",
        "非字面量路径": "p = 'a'\nopen(p, 'w')",
        "dunder 属性链": "().__class__.__bases__",
        # 以下五条是审查发现、实测能绕过旧白名单的
        "pathlib 读任意文件": "import pathlib\npathlib.Path('/etc/passwd').read_text()",
        "pathlib 写任意文件": "from pathlib import Path\nPath('/tmp/x').write_text('x')",
        "globals 取 builtins": "globals()['__builtins__']['eval']('1')",
        "open 关键字参数": "open(file='/etc/passwd', mode='w')",
        "getattr 字符串绕过": "getattr(getattr((), '__class__'), '__bases__')",
        "vars 取命名空间": "vars()['x']",
        "裸 dunder 名": "__builtins__",
    }
    for name, code in blocked.items():
        try:
            generator._code_is_safe(code)
            check(f"AST 拦截 {name}", False, "未被拦截！")
        except (generator.UnsafeCodeError, SyntaxError):
            check(f"AST 拦截 {name}", True)

    allowed = (
        "import simplecadapi as scad\n"
        "import trimesh, math, json\n"
        "s = scad.make_box_rsolid(1, 2, 3)\n"
        "s = scad.cut_rsolid(s, scad.make_cylinder_rsolid(1, 5))\n"
        "for h in scad.radial_pattern_rsolidlist(s, count=6):\n    s = scad.union_rsolid(s, h)\n"
        "scad.export_stl(s, 'model.stl')\n"
        "scad.export_step(s, 'model.step')\n"
        "with open('model.urdf', 'w') as f:\n    f.write('<robot/>')\n"
        "trimesh.load('model.stl').export('model.glb')\n"
        "if __name__ == '__main__':\n    print('done')\n"
    )
    try:
        generator._code_is_safe(allowed)
        check("AST 放行正常建模代码", True)
    except Exception as e:
        check("AST 放行正常建模代码", False, f"误杀: {e}")


def test_extract_code():
    """模型先给示例片段再给完整程序时，要取完整的那段。"""
    text = ("先看一个片段：\n```python\nx = 1\n```\n"
            "完整代码：\n```python\nimport simplecadapi as scad\n"
            "s = scad.make_box_rsolid(1, 2, 3)\nscad.export_stl(s, 'model.stl')\n```\n")
    code = generator._extract_code(text)
    check("取最长代码块而非第一个", "make_box_rsolid" in code and code.strip() != "x = 1")


def test_empty_parameters_prompt():
    """兜底路径给空参数表时，不能再要求"必须严格采用"。"""
    full = generator._parameters_section({"a_mm": 1})
    empty = generator._parameters_section({})
    check("有参数时要求严格采用", "必须严格采用" in full)
    check("空参数时改为让模型自行选定",
          "必须严格采用" not in empty and "自己选定" in empty)


def test_sse_parsing():
    """流式解析：多段 done 要累加，不能覆盖。"""
    import io
    import codex_api as api

    events = [
        '{"type":"response.output_text.delta","delta":"前半"}',
        '{"type":"response.output_text.done","text":"前半"}',
        '{"type":"response.output_text.delta","delta":"后半"}',
        '{"type":"response.output_text.done","text":"后半"}',
    ]
    body = "".join(f"data: {e}\n\n" for e in events) + "data: [DONE]\n\n"

    class FakeResp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    original = api.urllib.request.urlopen
    api.urllib.request.urlopen = lambda *a, **k: FakeResp(body.encode())
    try:
        text = api._stream("x", None)
    finally:
        api.urllib.request.urlopen = original
    check("多段 output_text.done 被累加而非覆盖", text == "前半后半", f"实际 {text!r}")


def test_sse_failure_event():
    """response.failed 要抛出可读错误，而不是退化成"未返回文本内容"。"""
    import io
    import codex_api as api

    body = ('data: {"type":"response.failed","response":{"error":{"message":"配额用尽"}}}\n\n')

    class FakeResp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    original = api.urllib.request.urlopen
    api.urllib.request.urlopen = lambda *a, **k: FakeResp(body.encode())
    try:
        api._stream("x", None)
        check("response.failed 抛出具体原因", False, "未抛错")
    except api.CodexAPIError as e:
        check("response.failed 抛出具体原因", "配额用尽" in str(e), str(e))
    finally:
        api.urllib.request.urlopen = original


def test_state_recovery():
    """conversation.json 损坏成合法但错误的结构时要能自愈，而不是永久 502。"""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "conversation.json"
        default = {"active_id": None, "objects": []}
        for broken in ("null", "[]", '{"objects": "坏了"}', "不是 JSON"):
            p.write_text(broken, encoding="utf-8")
            state = workflow._read_json(p, default)
            ok = isinstance(state, dict) and isinstance(state.get("objects"), list)
            check(f"状态文件为 {broken[:12]} 时能自愈", ok, str(state))


def test_atomic_write():
    """写状态用临时文件 + 替换，不留半截文件。"""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "state.json"
        workflow._write_json(p, {"中文": "值", "n": 1})
        check("原子写回读一致", json.loads(p.read_text(encoding="utf-8"))["中文"] == "值")
        check("不残留 .tmp 文件", not (Path(d) / "state.json.tmp").exists())


async def test_session_locks():
    """会话锁：sid 白名单、LRU 上界、持有中的锁不能被淘汰。"""
    import app

    for bad in ("/tmp/evil", "../../evil", "a/b", "中文", "", "x" * 65):
        try:
            app.validate_session_id(bad)
            check(f"拒绝非法 sid {bad!r}", False, "未被拒绝！")
        except Exception:
            check(f"拒绝非法 sid {bad!r}", True)
    check("接受合法 sid", app.validate_session_id("ok_ID-123") == "ok_ID-123")

    app.session_locks.clear()
    held = app.session_lock("busy-session")
    await held.acquire()
    try:
        # 灌满超过上限，逼迫淘汰
        for i in range(app.MAX_TRACKED_SESSIONS + 50):
            app.session_lock(f"filler-{i}")
        check("锁表被限制在上界内",
              len(app.session_locks) <= app.MAX_TRACKED_SESSIONS,
              f"实际 {len(app.session_locks)}")
        # 关键：持有中的锁必须还在，且拿到的是同一个对象
        check("持有中的锁未被淘汰", app.session_locks.get("busy-session") is held)
        check("同一 sid 仍拿到同一把锁", app.session_lock("busy-session") is held)
    finally:
        held.release()
        app.session_locks.clear()


def test_answer_translation():
    """结构化回答翻译：跳过要落到推荐项，未知 id 要忽略。"""
    questions = GOOD_QUESTION["questions"]
    out = workflow._describe_answers(questions, [
        {"question_id": "q1", "type": "skip"},
    ])
    check("跳过翻译成推荐项", len(out) == 1 and "小" in out[0]["answer"] and "推荐" in out[0]["answer"],
          out[0]["answer"] if out else "无输出")

    out = workflow._describe_answers(questions, [
        {"question_id": "不存在", "type": "option", "option_id": "a"},
        {"question_id": "q1", "type": "custom", "text": "  "},
    ])
    check("未知问题 id 与空自定义都被忽略", out == [], str(out))

    out = workflow._describe_answers(questions, [
        {"question_id": "q1", "type": "custom", "text": "我要 123mm"},
    ])
    check("自定义文本被保留", out and "123mm" in out[0]["answer"])


def test_confirmation():
    """确认判定：选项优先，自定义视为调整意见，整句同意才算确认。"""
    check("点确认选项 → True",
          workflow._is_confirmation("", [{"question_id": "__confirm__", "type": "option",
                                          "option_id": "confirm"}]) is True)
    check("点调整选项 → False",
          workflow._is_confirmation("", [{"question_id": "__confirm__", "type": "option",
                                          "option_id": "revise"}]) is False)
    check("自定义输入视为调整意见",
          workflow._is_confirmation("", [{"question_id": "__confirm__", "type": "custom",
                                          "text": "底座大点"}]) is False)
    for text in ("确认", "可以", "开始生成", "好的", "没问题。", "OK", "确认，开始生成"):
        check(f"整句同意「{text}」→ True", workflow._is_confirmation(text, []) is True)
    # 这些以前被子串匹配误判成确认，会直接丢掉用户的修改意见去建模
    for text in ("底座可以再大一点", "开始的地方要圆一点", "侧面开孔没问题吗",
                 "可以把灯罩换成圆筒吗", "确认一下尺寸是不是写反了"):
        check(f"修改意见「{text}」→ False", workflow._is_confirmation(text, []) is False)
    check("空消息且无回答 → None", workflow._is_confirmation("", []) is None)


async def main() -> int:
    original = planner.complete
    try:
        await test_protocol_retry()
        await test_two_recommended_rejected()
        await test_budget_exhausted()
        await test_budget_respects_valid_plan()
        await test_api_down_degrades()
        await test_question_cap()
        await test_session_locks()
    finally:
        planner.complete = original
    test_ast_guard()
    test_extract_code()
    test_empty_parameters_prompt()
    test_sse_parsing()
    test_sse_failure_event()
    test_state_recovery()
    test_atomic_write()
    test_answer_translation()
    test_confirmation()

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for name in FAIL:
            print(f"  ✗ {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
