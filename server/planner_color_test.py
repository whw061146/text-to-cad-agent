#!/usr/bin/env python
"""planner 配色协议单测：hex 校验、palette 回填、无图不受影响。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from planner import _normalize_colors, _build_prompt


def test_backfill_from_palette():
    plan = {"palette": ["#C81E1E", "#1E3CC8", "bad", None],
            "parts": [{"id": "a"}, {"id": "b", "color": "#00FF00"}, {"id": "c"}]}
    _normalize_colors(plan)
    assert plan["palette"] == ["#C81E1E", "#1E3CC8"]
    assert plan["parts"][0]["color"] == "#C81E1E"
    assert plan["parts"][1]["color"] == "#00FF00"
    assert plan["parts"][2]["color"] == "#1E3CC8"


def test_single_body_color():
    plan = {"palette": ["#AABBCC"], "parts": []}
    _normalize_colors(plan)
    assert plan["color"] == "#AABBCC"


def test_no_palette_untouched():
    plan = {"parameters": {"d_mm": 10}}
    _normalize_colors(plan)
    assert "palette" not in plan and "color" not in plan


def test_prompt_mentions_image_and_palette():
    p = _build_prompt([{"role": "user", "text": "照这个做"}], 0,
                      palette=["#C81E1E"], has_image=True)
    assert "用户随消息附了一张参考图片" in p and "#C81E1E" in p


def test_prompt_without_image_unchanged():
    p = _build_prompt([{"role": "user", "text": "做个笔筒"}], 0)
    assert "用户随消息附了一张参考图片" not in p and "仅供参考，可修正" not in p




# ---- 输出类型偏好(mode_hint) ----
def test_mode_hint_injected():
    for hint, mark in [("static", "静态模型"), ("assembly", "静态组装"),
                       ("dynamic", "动态演示")]:
        p = _build_prompt([{"role": "user", "text": "做个东西"}], 0, mode_hint=hint)
        assert "输出类型偏好" in p and mark in p, hint


def test_no_mode_hint_unchanged():
    p = _build_prompt([{"role": "user", "text": "做个笔筒"}], 0)
    assert "输出类型偏好" not in p
    # 非法值当作无偏好
    p2 = _build_prompt([{"role": "user", "text": "x"}], 0, mode_hint="garbage")
    assert "输出类型偏好" not in p2


if __name__ == "__main__":
    test_backfill_from_palette()
    test_single_body_color()
    test_no_palette_untouched()
    test_prompt_mentions_image_and_palette()
    test_prompt_without_image_unchanged()
    test_mode_hint_injected()
    test_no_mode_hint_unchanged()
    print("planner color tests ok")
