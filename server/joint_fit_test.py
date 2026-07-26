#!/usr/bin/env python
"""关节咬合豁免单测：URDF 关节相连的 link 之间重叠是设计意图，不是干涉。

背景：可动件长期只有 27% 成功率，根因是校验器把静态装配的「零件不许相交」
规则套到了可动件上——转动关节本来就是轴插孔、叉架夹凸台，相邻 link 必然咬合。
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / ".claude/skills/text-to-cad/scripts"))
import validate_model as V

URDF = """<robot name="arm">
  <link name="base_link"/><link name="turret_link"/><link name="upper_arm_link"/>
  <link name="gripper_link"/><link name="finger_left_link"/><link name="finger_right_link"/>
  <joint name="j1" type="revolute">
    <parent link="base_link"/><child link="turret_link"/></joint>
  <joint name="j2" type="revolute">
    <parent link="turret_link"/><child link="upper_arm_link"/></joint>
  <joint name="j3" type="prismatic">
    <parent link="gripper_link"/><child link="finger_left_link"/></joint>
</robot>"""


def _write_urdf(tmp: Path) -> Path:
    p = tmp / "model.urdf"
    p.write_text(URDF, encoding="utf-8")
    return p


def test_norm_link_matches_naming_conventions():
    # 装配侧叫 base，URDF 侧叫 base_link
    assert V._same_link("base", "base_link")
    assert V._same_link("upper_arm", "upper_arm_link")
    # 左右指在装配侧合并成一件 finger
    assert V._same_link("finger", "finger_left_link")
    assert V._same_link("finger", "finger_right_link")
    # 不同部件不能误配
    assert not V._same_link("base", "turret_link")
    assert not V._same_link("", "base_link")


def test_joint_pairs_parsed():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        pairs = V.joint_pairs([_write_urdf(Path(d))])
    assert frozenset(("base_link", "turret_link")) in pairs
    assert frozenset(("turret_link", "upper_arm_link")) in pairs
    assert len(pairs) == 3


def test_is_joint_pair_across_naming():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        pairs = V.joint_pairs([_write_urdf(Path(d))])
    assert V.is_joint_pair("base", "turret", pairs)
    assert V.is_joint_pair("turret", "base", pairs)          # 顺序无关
    assert V.is_joint_pair("gripper", "finger", pairs)       # 左右指合并后仍能对上
    assert not V.is_joint_pair("base", "upper_arm", pairs)   # 隔了一个关节, 不相连
    assert not V.is_joint_pair("base", "gripper", pairs)


def test_no_urdf_means_no_exemption():
    """纯静态装配没有 URDF，任何重叠都该照旧算干涉。"""
    assert V.joint_pairs([]) == set()
    assert not V.is_joint_pair("base", "turret", set())


def test_ratio_threshold_is_generous_but_bounded():
    # 实测关节咬合量在较小件体积的 1%~5%，阈值要能放行；
    # 但"整条小臂陷进大臂"这类真错误(远超 25%)必须拦住
    assert 0.05 < V.JOINT_FIT_MAX_RATIO < 0.5


if __name__ == "__main__":
    test_norm_link_matches_naming_conventions()
    test_joint_pairs_parsed()
    test_is_joint_pair_across_naming()
    test_no_urdf_means_no_exemption()
    test_ratio_threshold_is_generous_but_bounded()
    print("joint fit tests ok")
