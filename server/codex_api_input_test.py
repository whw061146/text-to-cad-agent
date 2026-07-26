#!/usr/bin/env python
"""codex_api._build_input 单测：纯文本走字符串，带图走多模态数组。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from codex_api import _build_input


def test_text_only_unchanged():
    assert _build_input("你好", None) == "你好"
    assert _build_input("你好", []) == "你好"


def test_with_image():
    url = "data:image/jpeg;base64,AAAA"
    body = _build_input("描述这张图", [url])
    assert isinstance(body, list) and body[0]["role"] == "user"
    content = body[0]["content"]
    assert content[0] == {"type": "input_text", "text": "描述这张图"}
    assert content[1] == {"type": "input_image", "image_url": url}


if __name__ == "__main__":
    test_text_only_unchanged()
    test_with_image()
    print("codex_api input tests ok")
