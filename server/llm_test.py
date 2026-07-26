#!/usr/bin/env python
"""llm 门面单测：按 T2C_ENGINE 分发，默认 claude。"""
import asyncio
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def _dispatch_target(engine_value):
    os.environ.pop("T2C_ENGINE", None)
    if engine_value is not None:
        os.environ["T2C_ENGINE"] = engine_value
    import llm
    importlib.reload(llm)
    calls = []

    async def fake_codex(prompt, on_delta=None, images=None):
        calls.append("codex"); return "c"

    async def fake_claude(prompt, on_delta=None, images=None):
        calls.append("claude"); return "l"

    llm.codex_api.complete = fake_codex
    llm.claude_api.complete = fake_claude
    asyncio.run(llm.complete("x"))
    return calls[0]


def test_default_is_claude():
    assert _dispatch_target(None) == "claude"


def test_codex_switch():
    assert _dispatch_target("codex") == "codex"


def test_claude_explicit():
    assert _dispatch_target("claude") == "claude"


def _reload_llm():
    os.environ.pop("T2C_ENGINE", None)
    import llm
    importlib.reload(llm)
    return llm


def test_fallback_on_claude_failure():
    llm = _reload_llm()
    from codex_api import CodexAPIError
    calls = []

    async def bad_claude(prompt, on_delta=None, images=None):
        calls.append("claude")
        raise CodexAPIError("Claude CLI 轮次失败(error): boom")

    async def good_codex(prompt, on_delta=None, images=None):
        calls.append("codex")
        return "ok"

    llm.claude_api.complete = bad_claude
    llm.codex_api.complete = good_codex
    assert asyncio.run(llm.complete("x")) == "ok"
    assert calls == ["claude", "codex"]
    # 非"不可用"级失败: 不降级, 下一轮仍先试 claude
    assert not llm._downgraded
    asyncio.run(llm.complete("y"))
    assert calls == ["claude", "codex", "claude", "codex"]


def test_downgrade_on_unavailable():
    llm = _reload_llm()
    from codex_api import CodexAPIError
    calls = []

    async def not_logged_in(prompt, on_delta=None, images=None):
        calls.append("claude")
        raise CodexAPIError("Claude CLI 退出码 1: Not logged in · Please run /login")

    async def good_codex(prompt, on_delta=None, images=None):
        calls.append("codex")
        return "ok"

    llm.claude_api.complete = not_logged_in
    llm.codex_api.complete = good_codex
    assert asyncio.run(llm.complete("x")) == "ok"
    assert llm._downgraded
    # 降级后不再撞 claude
    asyncio.run(llm.complete("y"))
    assert calls == ["claude", "codex", "codex"]


if __name__ == "__main__":
    test_default_is_claude()
    test_codex_switch()
    test_claude_explicit()
    test_fallback_on_claude_failure()
    test_downgrade_on_unavailable()
    os.environ.pop("T2C_ENGINE", None)
    print("llm facade tests ok")
