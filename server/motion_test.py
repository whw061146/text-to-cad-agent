#!/usr/bin/env python
"""motion.synthesize_pick 单测：从 URDF 编排夹取关键帧（确定性，不调模型）。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from motion import synthesize_pick

ARM_URDF = """<?xml version="1.0"?>
<robot name="arm">
  <link name="base_link"/><link name="shoulder_link"/><link name="elbow_link"/>
  <link name="gripper_link"/><link name="finger_left_link"/>
  <joint name="j_shoulder" type="revolute">
    <parent link="base_link"/><child link="shoulder_link"/>
    <axis xyz="0 1 0"/><limit lower="-1.57" upper="1.57" effort="10" velocity="1"/></joint>
  <joint name="j_elbow" type="revolute">
    <parent link="shoulder_link"/><child link="elbow_link"/>
    <axis xyz="0 1 0"/><limit lower="-2.0" upper="2.0" effort="10" velocity="1"/></joint>
  <joint name="j_wrist" type="revolute">
    <parent link="elbow_link"/><child link="gripper_link"/>
    <axis xyz="0 1 0"/><limit lower="-1.5" upper="1.5" effort="10" velocity="1"/></joint>
  <joint name="j_grip" type="prismatic">
    <parent link="gripper_link"/><child link="finger_left_link"/>
    <axis xyz="1 0 0"/><limit lower="0" upper="0.03" effort="10" velocity="1"/></joint>
</robot>"""

NO_GRIPPER_URDF = """<?xml version="1.0"?>
<robot name="stick">
  <link name="base_link"/><link name="arm_link"/>
  <joint name="j1" type="revolute">
    <parent link="base_link"/><child link="arm_link"/>
    <axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="10" velocity="1"/></joint>
</robot>"""


def _urdf(text):
    tmp = Path(tempfile.mkdtemp()) / "model.urdf"
    tmp.write_text(text, encoding="utf-8")
    return tmp


def test_pick_motion_shape():
    m = synthesize_pick(_urdf(ARM_URDF))
    assert m is not None
    ks = m["keyframes"]
    assert len(ks) >= 4
    # t 单调递增, 首尾 0/1
    ts = [k["t"] for k in ks]
    assert ts == sorted(ts) and ts[0] == 0.0 and ts[-1] == 1.0
    # 夹爪先开后合
    grips = [k["grip"] for k in ks]
    assert grips[0] == "open" and grips[-1] == "close"
    # attach 恰好标记一次
    assert sum(1 for k in ks if k.get("attach")) == 1
    # attach 帧的夹爪是合拢的
    grasp = next(k for k in ks if k.get("attach"))
    assert grasp["grip"] == "close"


def test_attach_link_is_gripper():
    m = synthesize_pick(_urdf(ARM_URDF))
    assert m["attach_link"] in ("gripper_link", "finger_left_link")


def test_keyframe_joints_exist_in_urdf():
    m = synthesize_pick(_urdf(ARM_URDF))
    valid = {"j_shoulder", "j_elbow", "j_wrist", "j_grip"}
    for k in m["keyframes"]:
        assert set(k["joints"]).issubset(valid), k["joints"]
        # 关节角在限位内
        for name, val in k["joints"].items():
            assert -3.5 <= val <= 3.5


def test_target_present():
    m = synthesize_pick(_urdf(ARM_URDF))
    t = m["target"]
    assert t["kind"] == "egg" and t["radius_mm"] > 0 and t["long_mm"] >= t["radius_mm"]


def test_no_gripper_returns_none():
    assert synthesize_pick(_urdf(NO_GRIPPER_URDF)) is None


def test_bad_urdf_returns_none():
    assert synthesize_pick(_urdf("not xml")) is None




# ---- 规划器任务字段消毒(_normalize_task) ----
from planner import _normalize_task


def test_task_valid_pick():
    d = {"kind": "articulated",
         "plan": {"task": {"type": "pick", "target": "鸡蛋", "target_size_mm": 40}}}
    _normalize_task(d)
    assert d["plan"]["task"] == {"type": "pick", "target": "鸡蛋", "target_size_mm": 40.0}


def test_task_forces_articulated():
    d = {"kind": "static", "plan": {"task": {"type": "pick", "target": "方块"}}}
    _normalize_task(d)
    assert d["kind"] == "articulated"
    assert d["plan"]["task"]["target_size_mm"] == 40.0   # 缺尺寸给默认


def test_task_size_clamped():
    d = {"kind": "articulated",
         "plan": {"task": {"type": "pick", "target": "x", "target_size_mm": 9999}}}
    _normalize_task(d)
    assert d["plan"]["task"]["target_size_mm"] == 40.0   # 超范围回落默认


def test_non_pick_task_dropped():
    d = {"kind": "articulated", "plan": {"task": {"type": "weld"}}}
    _normalize_task(d)
    assert "task" not in d["plan"]
    d2 = {"kind": "static", "plan": {"summary": "笔筒"}}
    _normalize_task(d2)
    assert "task" not in d2["plan"] and d2["kind"] == "static"


if __name__ == "__main__":
    test_pick_motion_shape()
    test_attach_link_is_gripper()
    test_keyframe_joints_exist_in_urdf()
    test_target_present()
    test_no_gripper_returns_none()
    test_bad_urdf_returns_none()
    test_task_valid_pick()
    test_task_forces_articulated()
    test_task_size_clamped()
    test_non_pick_task_dropped()
    print("motion tests ok")
