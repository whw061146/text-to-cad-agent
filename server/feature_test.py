#!/usr/bin/env python
"""直播面板 + 增量建模的单元测试（不调真实模型）。

覆盖：live_stream 切片语义、codex_api 的 sink 通道（reasoning + 文本增量）、
planner 的 mode 协议、workflow 的 revise/new 分流与 base_code 注入。
"""
import asyncio
import io
import json
import sys
import tempfile
from pathlib import Path

import codex_api
import live_stream
import planner
import workflow

PASS, FAIL = [], []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASS if condition else FAIL).append(name)
    print(f"{'✓' if condition else '✗'} {name}{'  ' + detail if detail else ''}")


# ---------- live_stream ----------

def test_live_stream_slicing():
    live_stream.start("s1")
    live_stream.append("s1", "abc")
    live_stream.append("s1", "def")
    snap = live_stream.snapshot("s1", 0)
    check("直播全量切片", snap == {"from": 0, "text": "abcdef", "len": 6}, str(snap))
    snap = live_stream.snapshot("s1", 3)
    check("直播增量切片", snap["text"] == "def" and snap["from"] == 3, str(snap))
    snap = live_stream.snapshot("s1", 6)
    check("追平后返回空增量", snap["text"] == "" and snap["len"] == 6, str(snap))
    # 偏移超界(前端还停留在上一轮) → 从头给, from 回到 0, 前端据此重置
    snap = live_stream.snapshot("s1", 999)
    check("偏移超界从头重放", snap["from"] == 0 and snap["text"] == "abcdef", str(snap))
    live_stream.start("s1")
    snap = live_stream.snapshot("s1", 3)
    check("新轮清空旧缓冲", snap == {"from": 0, "text": "", "len": 0}, str(snap))
    snap = live_stream.snapshot("没这个会话", 0)
    check("未知会话返回空", snap["len"] == 0, str(snap))


def test_live_stream_truncation():
    live_stream.start("s2")
    live_stream.append("s2", "x" * (live_stream.MAX_CHARS - 1))
    live_stream.append("s2", "yy")            # 触发截断
    live_stream.append("s2", "zz")            # 截断后丢弃
    snap = live_stream.snapshot("s2", live_stream.MAX_CHARS - 1)
    check("超限追加截断标记且不再收",
          "截断" in snap["text"] and "zz" not in snap["text"], snap["text"][:40])
    live_stream.start("s2")  # 清掉 1MB 测试数据


# ---------- codex_api: sink 通道 ----------

class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_stream_sink():
    events = [
        '{"type":"response.reasoning_summary_text.delta","delta":"想一想…"}',
        '{"type":"response.output_text.delta","delta":"代码"}',
        '{"type":"response.output_text.done","text":"代码"}',
    ]
    body = "".join(f"data: {e}\n\n" for e in events) + "data: [DONE]\n\n"

    got = []
    original = codex_api.urllib.request.urlopen
    codex_api.urllib.request.urlopen = lambda *a, **k: FakeResp(body.encode())
    codex_api.set_stream_sink(got.append)
    try:
        text = codex_api._stream("x", None)
    finally:
        codex_api.set_stream_sink(None)
        codex_api.urllib.request.urlopen = original
    check("最终文本不含推理摘要", text == "代码", repr(text))
    check("sink 同时收到推理与文本增量", got == ["想一想…", "代码"], str(got))


def test_sink_error_isolated():
    body = 'data: {"type":"response.output_text.delta","delta":"a"}\n\n' \
           'data: {"type":"response.output_text.done","text":"a"}\n\ndata: [DONE]\n\n'

    def bad_sink(_):
        raise RuntimeError("sink 坏了")

    original = codex_api.urllib.request.urlopen
    codex_api.urllib.request.urlopen = lambda *a, **k: FakeResp(body.encode())
    codex_api.set_stream_sink(bad_sink)
    try:
        text = codex_api._stream("x", None)
    finally:
        codex_api.set_stream_sink(None)
        codex_api.urllib.request.urlopen = original
    check("sink 抛错不影响生成", text == "a", repr(text))


# ---------- planner: mode 协议 ----------

GOOD_PLAN = {
    "phase": "plan_ready", "object_slug": "test-thing", "label": "测试件",
    "kind": "static", "understanding": "理解", "questions": [], "assumptions": [],
    "plan": {"summary": "做个测试件", "parameters": {"size_mm": 50},
             "steps": ["造型"], "risks": [], "output_formats": ["stl"]},
}


def fake_complete(*responses):
    calls = {"n": 0, "prompts": []}

    async def _complete(prompt, on_delta=None):
        calls["prompts"].append(prompt)
        i = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        value = responses[i]
        if isinstance(value, Exception):
            raise value
        return value

    _complete.calls = calls
    return _complete


async def test_planner_mode():
    bad = dict(GOOD_PLAN, mode="也许")
    good = dict(GOOD_PLAN, mode="revise")
    original = planner.complete
    fake = fake_complete(json.dumps(bad), json.dumps(good))
    planner.complete = fake
    try:
        base = {"object_id": "obj-01", "label": "小车", "summary": "四轮小车",
                "parameters": {"body_length_mm": 80},
                "parts": [{"id": "body", "desc": "车身"}]}
        data = await planner.plan_turn(
            [{"role": "user", "text": "在小车上放一个水杯"}], 0, base=base)
    finally:
        planner.complete = original
    check("非法 mode 被拒并带错重试", data.get("mode") == "revise", str(data.get("mode")))
    check("base 上下文进了提示词",
          "判断 mode 用" in fake.calls["prompts"][0]
          and "小车" in fake.calls["prompts"][0])

    # 没给 base 时缺省 new
    fake = fake_complete(json.dumps(GOOD_PLAN))
    planner.complete = fake
    try:
        data = await planner.plan_turn([{"role": "user", "text": "做个台灯"}], 0)
    finally:
        planner.complete = original
    check("缺省 mode 归一为 new", data.get("mode") == "new", str(data.get("mode")))
    check("无 base 时提示词不带旧作品",
          "判断 mode 用" not in fake.calls["prompts"][0])


# ---------- workflow: revise / new 分流 ----------

def _finished_car(ws: Path) -> dict:
    """在 ws 里造一个"已生成成功的小车"作品(含 .last_good 代码快照)。"""
    obj_dir = ws / "objects" / "obj-01" / ".last_good"
    obj_dir.mkdir(parents=True)
    (obj_dir / "build_model.py").write_text("BODY = 80  # 小车基准代码", encoding="utf-8")
    return {
        "id": "obj-01", "label": "玩具小车", "kind": "static",
        "created_at": "2026-07-21T00:00:00",
        "history": [{"role": "user", "text": "做个小车"}], "rounds_used": 1,
        "planner": {"phase": "plan_ready", "label": "玩具小车",
                    "plan": {"summary": "四轮小车", "parameters": {"body_length_mm": 80},
                             "steps": ["车身"], "parts": [{"id": "body", "desc": "车身"}]},
                    "assumptions": []},
        "result": {"status": "ok"}, "files": [],
    }


async def _run_turn(ws: Path, planner_json: dict, message: str):
    """跑一轮 process_turn: planner 假响应 + generator 假实现, 返回捕获的 spec。"""
    captured = {}

    async def fake_generate(object_dir, spec, push):
        object_dir.mkdir(parents=True, exist_ok=True)  # 与真实现一致
        captured["spec"] = spec
        return {"status": "ok", "files": [], "summary": "ok", "history": []}

    original_complete, original_generate = planner.complete, workflow.generator.generate
    planner.complete = fake_complete(json.dumps(planner_json))
    workflow.generator.generate = fake_generate
    try:
        state = {"active_id": "obj-01", "objects": [_finished_car(ws)]}
        workflow._write_json(ws / "conversation.json", state)
        payload = await workflow.process_turn(ws, message, [], lambda e: None)
        # plan_ready 后再确认一轮触发生成
        if payload["phase"] == "plan_review":
            payload = await workflow.process_turn(ws, "确认", [], lambda e: None)
    finally:
        planner.complete = original_complete
        workflow.generator.generate = original_generate
    state = json.loads((ws / "conversation.json").read_text(encoding="utf-8"))
    return captured, state


async def test_workflow_revise():
    revise_plan = dict(GOOD_PLAN, mode="revise", label="带水杯的小车",
                       object_slug="car-with-cup")
    with tempfile.TemporaryDirectory() as d:
        captured, state = await _run_turn(Path(d), revise_plan, "在小车上放一个水杯")
        new_obj = state["objects"][-1]
        check("revise 记录 derived_from", new_obj.get("derived_from") == "obj-01",
              str(new_obj.get("derived_from")))
        check("revise 生成时带 base_code",
              "小车基准代码" in captured.get("spec", {}).get("base_code", ""),
              str(captured.get("spec", {}).get("base_code"))[:60])


async def test_workflow_new():
    new_plan = dict(GOOD_PLAN, mode="new", label="台灯", object_slug="desk-lamp")
    with tempfile.TemporaryDirectory() as d:
        captured, state = await _run_turn(Path(d), new_plan, "再做一个台灯")
        new_obj = state["objects"][-1]
        check("new 不记录 derived_from", not new_obj.get("derived_from"),
              str(new_obj.get("derived_from")))
        check("new 生成时不带 base_code",
              "base_code" not in captured.get("spec", {}), str(captured.get("spec", {}).keys()))


async def main() -> int:
    test_live_stream_slicing()
    test_live_stream_truncation()
    test_stream_sink()
    test_sink_error_isolated()
    await test_planner_mode()
    await test_workflow_revise()
    await test_workflow_new()
    print(f"\n通过 {len(PASS)}，失败 {len(FAIL)}")
    if FAIL:
        print("失败项：", *FAIL, sep="\n  - ")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
