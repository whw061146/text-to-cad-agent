#!/usr/bin/env python
"""claude_api 单测：命令构造、stream-json 行解析、错误映射。不调真模型。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from codex_api import CodexAPIError
from claude_api import _build_cmd, _parse_line, BIN, MODEL


def test_cmd_no_image_disables_tools():
    cmd = _build_cmd(None)
    assert cmd[0] == BIN and "-p" in cmd
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == MODEL
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--include-partial-messages" in cmd and "--verbose" in cmd
    assert "--disallowedTools" in cmd
    assert "--allowedTools" not in cmd
    assert "--bare" not in cmd


def test_cmd_effort_env():
    import os
    os.environ["T2C_CLAUDE_EFFORT"] = "medium"
    try:
        cmd = _build_cmd(None)
        assert "--effort" in cmd and cmd[cmd.index("--effort") + 1] == "medium"
    finally:
        os.environ.pop("T2C_CLAUDE_EFFORT", None)
    assert "--effort" not in _build_cmd(None)


def test_cmd_with_image_allows_read_only():
    cmd = _build_cmd(["/tmp/att/round-1.jpg"])
    assert "--allowedTools" in cmd and cmd[cmd.index("--allowedTools") + 1] == "Read"
    assert "--add-dir" in cmd and cmd[cmd.index("--add-dir") + 1] == "/tmp/att"
    assert "--disallowedTools" not in cmd


def test_parse_delta_and_result():
    delta_line = json.dumps({"type": "stream_event", "event": {
        "type": "content_block_delta", "index": 0,
        "delta": {"type": "text_delta", "text": "你好"}}})
    assert _parse_line(delta_line) == ("delta", "你好")
    result_line = json.dumps({"type": "result", "subtype": "success",
                              "result": "最终文本"})
    assert _parse_line(result_line) == ("result", "最终文本")
    assert _parse_line("Syncing config…") == (None, "")
    assert _parse_line(json.dumps({"type": "system", "subtype": "init"})) == (None, "")
    # 思考增量单独归类: 进直播但不进最终文本
    think_line = json.dumps({"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "x"}}})
    assert _parse_line(think_line) == ("think", "x")


def test_parse_failed_result_raises():
    bad = json.dumps({"type": "result", "subtype": "error_during_execution",
                      "error": "boom"})
    try:
        _parse_line(bad)
    except CodexAPIError as e:
        assert "error_during_execution" in str(e)
    else:
        raise AssertionError("failed result should raise")


if __name__ == "__main__":
    test_cmd_no_image_disables_tools()
    test_cmd_effort_env()
    test_cmd_with_image_allows_read_only()
    test_parse_delta_and_result()
    test_parse_failed_result_raises()
    print("claude_api tests ok")
