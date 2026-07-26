"""从 URDF 编排一段"夹取"演示动作（关键帧，纯运动学，不需要 IK）。

夹取是定式动作：伸出 → 下探 → 合拢 → 抬起。所以关键帧可以由关节名 + 限位
确定性地合成，不必每次让 LLM 现编（LLM 只负责把臂本体建对，那已经够难）。
只产出关节角度关键帧；目标物的世界坐标交给前端用真实变换算（避免服务端 FK
与 three.js URDFLoader 的变换约定对不齐）。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

_GRIP_RE = re.compile(r"grip|finger|claw|jaw|爪|指", re.I)      # 关节名用(宽)
# 子 link 用(窄): 只认真正的手指件。不含 "grip" —— 否则 "gripper_link"(掌/腕的子件)
# 会把腕关节误判成夹爪关节。夹爪的驱动关节, 其子 link 一定是 finger/爪 这类。
_FINGER_RE = re.compile(r"finger|claw|jaw|爪|指", re.I)
# 工具中心点(TCP): 指尖之间的抓取点。生成的臂常有 tool_frame/tcp/flange 这类
# 末端坐标系, 它在掌根前方(指尖处), 才是蛋该放的地方——放掌根会离指尖差一截。
_TCP_RE = re.compile(r"tool|tcp|flange|end.?eff|ee_|端|夹持", re.I)


def _joints(root) -> list[dict]:
    out = []
    for j in root.findall("joint"):
        jtype = j.get("type")
        if jtype == "fixed":
            continue
        lim = j.find("limit")
        lo = float(lim.get("lower", "-1.57")) if lim is not None else -1.57
        hi = float(lim.get("upper", "1.57")) if lim is not None else 1.57
        child = j.find("child")
        parent = j.find("parent")
        out.append({
            "name": j.get("name"), "type": jtype,
            "lo": lo, "hi": hi,
            "child": child.get("link") if child is not None else None,
            "parent": parent.get("link") if parent is not None else None,
        })
    return out


def _lerp(lo: float, hi: float, t: float) -> float:
    return lo + (hi - lo) * t


def synthesize_pick(urdf_path: Path | str) -> dict | None:
    """按 URDF 编排夹取动作。无夹爪关节或 URDF 异常返回 None（退化为普通可动件）。"""
    try:
        root = ET.parse(urdf_path).getroot()
    except Exception:  # noqa: BLE001
        return None
    joints = _joints(root)
    if not joints:
        return None

    # 夹爪关节: 名字含 grip/finger… 或**子 link** 是夹爪件(生成的臂常把关节命名成
    # 通用的 joint_6/joint_7, 但子 link 叫 finger_left_link —— 只看关节名会漏)。
    def _is_grip(j):
        return bool(_GRIP_RE.search(j["name"] or "")
                    or _FINGER_RE.search(j["child"] or ""))
    grip = [j for j in joints if _is_grip(j)]
    arm = [j for j in joints if j not in grip]
    if not grip:
        return None                      # 没有夹爪 → 不是能夹取的臂

    gj = grip[0]
    # 夹爪开=靠 lower(闭)/upper(开)取决于建模, 这里约定 upper 端为张开
    grip_open = gj["hi"]
    grip_close = gj["lo"]

    def arm_pose(reach: float) -> dict:
        """reach∈[0,1]: 0=收起(居中), 1=最大程度前伸下探。

        对每个臂关节, 从居中位插值到限位的一端(取幅度更大的一侧当"伸出"方向),
        reach 越大伸得越远。这是定式, 不追求精确落点——落点由前端读夹爪真实
        坐标来放蛋, 所以只要姿态平滑可信即可。
        """
        pose = {}
        for j in arm:
            mid = (j["lo"] + j["hi"]) / 2
            # 伸出方向: 朝限位里离中点更远的一端摆(通常是俯身向下)
            far = j["lo"] if (mid - j["lo"]) >= (j["hi"] - mid) else j["hi"]
            pose[j["name"]] = _lerp(mid, far, reach * 0.7)
        return pose

    keyframes = [
        {"t": 0.0,  "joints": {**arm_pose(0.0), gj["name"]: grip_open},
         "grip": "open"},
        {"t": 0.35, "joints": {**arm_pose(0.6), gj["name"]: grip_open},
         "grip": "open"},
        {"t": 0.55, "joints": {**arm_pose(1.0), gj["name"]: grip_open},
         "grip": "open"},
        {"t": 0.65, "joints": {**arm_pose(1.0), gj["name"]: grip_close},
         "grip": "close", "attach": True},
        {"t": 1.0,  "joints": {**arm_pose(0.25), gj["name"]: grip_close},
         "grip": "close"},
    ]

    # 挂接点(蛋放这儿并随臂动): 优先 TCP(指尖抓取点), 否则掌根(grip 关节父 link)。
    # TCP 必须是随手掌刚性移动的件——用 tool_joint 一类固定关节挂在掌根上, 正合适。
    # ⚠ tool_joint 多半是 fixed 类型, 被 _joints() 过滤了, 所以这里直接扫全部关节。
    palm = gj["parent"] or gj["child"]
    all_pairs = []
    for j in root.findall("joint"):
        ch = j.find("child")
        pa = j.find("parent")
        all_pairs.append((pa.get("link") if pa is not None else None,
                          ch.get("link") if ch is not None else None))
    tcp = next((c for p, c in all_pairs if c and _TCP_RE.search(c) and p == palm), None)
    if tcp is None:
        tcp = next((c for p, c in all_pairs if c and _TCP_RE.search(c)), None)

    return {
        "keyframes": keyframes,
        "attach_link": tcp or palm,
        "grip_joint": gj["name"],
        "target": {"kind": "egg", "radius_mm": 22.0, "long_mm": 30.0},
    }
