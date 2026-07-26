#!/usr/bin/env python
"""重试提示词单测：调试口吻切换、报错头尾保留、崩溃提示、同错熔断。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from generator import (_build_prompt, _clip_error, _crash_hint, _error_signature,
                       _extract_code, _stuck, _truncation_error)

PLAN = {"summary": "六角笔筒", "parameters": {"w_mm": 90}, "steps": ["拉伸", "挖腔"],
        "parts": [], "output_formats": ["stl", "step"]}
SPEC = {"label": "六角笔筒", "kind": "static", "plan": PLAN, "assumptions": []}


def test_first_attempt_is_generation_framing():
    p = _build_prompt(PLAN, SPEC, None, None)
    assert "代码生成器" in p and "代码调试工程师" not in p
    assert "修复纪律" not in p


def test_retry_is_repair_framing():
    p = _build_prompt(PLAN, SPEC, "报错：ValueError", "import scad\n")
    head = p[:400]
    assert "代码调试工程师" in head, "调试口吻必须出现在开头，不能是结尾附注"
    assert "最小必要修改" in p and "修复纪律" in p
    assert "不是重写一个新方案" in p
    # 代码与报错都在
    assert "import scad" in p and "ValueError" in p


def test_clip_error_keeps_head_and_tail():
    text = "HEAD_MARKER\n" + "x" * 20000 + "\nTAIL_MARKER"
    out = _clip_error(text)
    assert "HEAD_MARKER" in out, "首行(定位信息)必须保留"
    assert "TAIL_MARKER" in out, "末行(异常类型)必须保留"
    assert "省略" in out and len(out) < len(text)
    short = "just a short error"
    assert _clip_error(short) == short


def test_crash_hint_segfault():
    h = _crash_hint(-11, "Segmentation fault")
    assert "段错误" in h and "换建模路径" in h
    assert _crash_hint(1, "普通报错") == ""


def test_crash_hint_boolean_and_timeout():
    assert "cadkit.cut" in _crash_hint(1, "ValueError: 两个实体完全没有交集")
    assert "阵列" in _crash_hint(1, "执行超时（超过 300 秒）")


def test_error_signature_ignores_numbers():
    a = _error_signature("- assembly.json: 零件 body 与 handle 干涉 1060.952mm³（阈值 33.883mm³）")
    b = _error_signature("- assembly.json: 零件 body 与 handle 干涉 998.111mm³（阈值 33.883mm³）")
    assert a == b and a, "同一处干涉的体积抖动不该被当成新错误"
    c = _error_signature("ValueError: 输入的两个实体完全没有交集")
    assert c != a and c


def test_stuck_detects_same_error_thrice():
    same = [{"error": "ValueError: 输入的两个实体完全没有交集"}] * 3
    assert _stuck(same)
    assert not _stuck(same[:2]), "只重复两次还不算死胡同"
    mixed = [{"error": "ValueError: A"}, {"error": "ValueError: B"},
             {"error": "ValueError: A"}]
    assert not _stuck(mixed)
    assert not _stuck([])


def test_repair_prompt_forbids_snippets():
    p = _build_prompt(PLAN, SPEC, "报错", "import scad\n")
    assert "只有一个" in p and "不要贴代码片段" in p


def test_truncation_odd_fences():
    """模型先贴片段(闭合)再写完整文件(被截断) → 围栏数为奇数。"""
    raw = ("这是错误说明\n```python\nx = 1\n```\n下面是完整文件\n"
           "```python\nimport math\ncadkit.export_assembly()\n# 写到一半没了")
    code = _extract_code(raw)
    assert code == "x = 1", "只认闭合块时会拿到那段片段"
    err = _truncation_error(raw, code)
    assert err and "被截断" in err and "只有一个" in err


def test_truncation_missing_export():
    raw = "```python\nimport math\nbody = 1\n```"
    code = _extract_code(raw)
    err = _truncation_error(raw, code)
    assert err and "导出调用" in err


def test_complete_output_passes():
    raw = "说明文字\n```python\nimport cadkit\ncadkit.export_assembly()\n```"
    assert _truncation_error(raw, _extract_code(raw)) is None


if __name__ == "__main__":
    test_repair_prompt_forbids_snippets()
    test_truncation_odd_fences()
    test_truncation_missing_export()
    test_complete_output_passes()
    test_first_attempt_is_generation_framing()
    test_retry_is_repair_framing()
    test_clip_error_keeps_head_and_tail()
    test_crash_hint_segfault()
    test_crash_hint_boolean_and_timeout()
    test_error_signature_ignores_numbers()
    test_stuck_detects_same_error_thrice()
    print("repair prompt tests ok")
