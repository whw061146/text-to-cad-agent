#!/usr/bin/env python
"""规模闸门单测：超限检测 + 服务端裁剪 + 不误伤正常方案。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from planner import (_check_scale, _trim_scale, MAX_PARTS,
                     MAX_PARTS_ARTICULATED)


def _plan(n, kind="static"):
    return {"kind": kind, "assumptions": [],
            "plan": {"summary": "x", "parameters": {},
                     "parts": [{"id": f"p{i}", "desc": f"零件{i}"} for i in range(n)],
                     "mates": [{"a": f"p{i}", "b": "p0", "type": "on_face"}
                               for i in range(1, n)]}}


def test_within_limit_passes():
    assert _check_scale(_plan(MAX_PARTS)) is None
    assert _check_scale(_plan(MAX_PARTS_ARTICULATED, "articulated")) is None
    assert _check_scale({"plan": None}) is None          # 澄清轮没有 plan
    assert _check_scale(_plan(0)) is None                # 单体件


def test_over_limit_flagged():
    msg = _check_scale(_plan(MAX_PARTS + 1))
    assert msg and "超过" in msg and str(MAX_PARTS) in msg
    msg2 = _check_scale(_plan(MAX_PARTS_ARTICULATED + 1, "articulated"))
    assert msg2 and "可动件" in msg2
    # 六轴臂的最小完整集是 8 件(底座+6关节件+夹爪), 所以 8 件必须放行
    assert _check_scale(_plan(8, "articulated")) is None
    assert _check_scale(_plan(8)) is None


def test_trim_keeps_leading_parts_and_records():
    d = _trim_scale(_plan(16, "articulated"))
    parts = d["plan"]["parts"]
    assert len(parts) == MAX_PARTS_ARTICULATED
    assert [p["id"] for p in parts] == [f"p{i}" for i in range(MAX_PARTS_ARTICULATED)]
    # mates 不能引用被删掉的零件
    kept = {p["id"] for p in parts}
    assert all(m["a"] in kept and m["b"] in kept for m in d["plan"]["mates"])
    # 用户要看得见被砍了什么
    note = [a for a in d["assumptions"] if a["topic"] == "零件精简"]
    assert note and f"省略 {16 - MAX_PARTS_ARTICULATED} 个" in note[0]["decision"]


def test_trim_rescues_end_effector():
    """夹爪排在运动链最后，但不能被当次要件砍掉。"""
    d = _plan(MAX_PARTS_ARTICULATED + 2, "articulated")
    d["plan"]["parts"][-1] = {"id": "gripper", "desc": "两指夹爪"}
    out = _trim_scale(d)
    ids = [p["id"] for p in out["plan"]["parts"]]
    assert len(ids) == MAX_PARTS_ARTICULATED
    assert "gripper" in ids, "末端执行器必须保留"
    assert ids[-1] == "gripper" and ids[0] == "p0"
    # 被换掉的是最后一个主体件，不是首件
    assert f"p{MAX_PARTS_ARTICULATED - 1}" not in ids


def test_trim_end_effector_already_kept():
    """夹爪本来就在保留区内时，不做额外替换。"""
    d = _plan(MAX_PARTS_ARTICULATED + 2, "articulated")
    d["plan"]["parts"][1] = {"id": "claw", "desc": "爪"}
    out = _trim_scale(d)
    ids = [p["id"] for p in out["plan"]["parts"]]
    assert ids == ["p0", "claw"] + [f"p{i}" for i in range(2, MAX_PARTS_ARTICULATED)]


def test_trim_noop_when_within_limit():
    d = _plan(4)
    before = len(d["plan"]["parts"])
    assert len(_trim_scale(d)["plan"]["parts"]) == before
    assert not d["assumptions"]


if __name__ == "__main__":
    test_within_limit_passes()
    test_over_limit_flagged()
    test_trim_keeps_leading_parts_and_records()
    test_trim_rescues_end_effector()
    test_trim_end_effector_already_kept()
    test_trim_noop_when_within_limit()
    print("scale gate tests ok")
