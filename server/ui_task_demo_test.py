#!/usr/bin/env python
"""前端回归：机械臂夹取演示 —— 关键帧驱动关节 + 蛋在抓取帧挂接、随臂移动。

不依赖后端：静态服务 + route 拦截，合成一个带夹爪的臂 URDF 和 motion.json。
用法: ../.venv/bin/python server/ui_task_demo_test.py
"""
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30088
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _stl_box(cx=0.0, cz=0.0):
    s = 4.0
    corners = [(x, y, z) for x in (-s, s) for y in (-s, s) for z in (-s, s)]
    quads = [(0, 1, 3, 2, (-1, 0, 0)), (4, 6, 7, 5, (1, 0, 0)),
             (0, 4, 5, 1, (0, -1, 0)), (2, 3, 7, 6, (0, 1, 0)),
             (0, 2, 6, 4, (0, 0, -1)), (1, 5, 7, 3, (0, 0, 1))]
    tris = []
    for a, b, c, d, n in quads:
        for tri in ((a, b, c), (a, c, d)):
            tris.append((n, [corners[i] for i in tri]))
    out = b"\0" * 80 + struct.pack("<I", len(tris))
    for n, pts in tris:
        out += struct.pack("<3f", *n)
        for px, py, pz in pts:
            out += struct.pack("<3f", px + cx, py, pz + cz)
        out += b"\0\0"
    return out


# 带夹爪的两节臂：base → shoulder(俯仰) → gripper(掌) → finger(开合)
URDF = b"""<?xml version="1.0"?>
<robot name="picker">
  <link name="base_link"><visual><geometry>
    <mesh filename="l0.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <link name="shoulder_link"><visual><geometry>
    <mesh filename="l1.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <link name="gripper_link"><visual><geometry>
    <mesh filename="l2.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <link name="finger_left_link"><visual><geometry>
    <mesh filename="l3.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <joint name="j_shoulder" type="revolute">
    <parent link="base_link"/><child link="shoulder_link"/>
    <origin xyz="0 0 0.05"/><axis xyz="0 1 0"/>
    <limit lower="-1.5" upper="1.5" effort="10" velocity="1"/></joint>
  <joint name="j_wrist" type="revolute">
    <parent link="shoulder_link"/><child link="gripper_link"/>
    <origin xyz="0 0 0.08"/><axis xyz="0 1 0"/>
    <limit lower="-1.5" upper="1.5" effort="10" velocity="1"/></joint>
  <joint name="j_grip" type="prismatic">
    <parent link="gripper_link"/><child link="finger_left_link"/>
    <origin xyz="0 0 0.02"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.03" effort="10" velocity="1"/></joint>
</robot>"""

MOTION = {
    "attach_link": "gripper_link", "grip_joint": "j_grip",
    "target": {"kind": "egg", "radius_mm": 20, "long_mm": 28},
    "keyframes": [
        {"t": 0.0,  "joints": {"j_shoulder": 0.0, "j_wrist": 0.0, "j_grip": 0.03}, "grip": "open"},
        {"t": 0.55, "joints": {"j_shoulder": -1.0, "j_wrist": -1.0, "j_grip": 0.03}, "grip": "open"},
        {"t": 0.65, "joints": {"j_shoulder": -1.0, "j_wrist": -1.0, "j_grip": 0.0}, "grip": "close", "attach": True},
        {"t": 1.0,  "joints": {"j_shoulder": -0.3, "j_wrist": -0.3, "j_grip": 0.0}, "grip": "close"},
    ],
}


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            base = "/models/s/objects/o/"
            page.route(f"**{base}model.urdf",
                       lambda r: r.fulfill(content_type="application/xml", body=URDF))
            page.route(f"**{base}motion.json",
                       lambda r: r.fulfill(content_type="application/json", body=json.dumps(MOTION)))
            def _stl_route(cz):
                body = _stl_box(0, cz)   # 预先算好, handler 只管返回, 不受第二参影响
                return lambda route, *a: route.fulfill(
                    content_type="application/octet-stream", body=body)
            for i, cz in enumerate((0, 50, 130, 150)):
                page.route(f"**{base}l{i}.stl", _stl_route(cz))
            page.route("**/api/meta", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps({"engine": "claude"})))
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input")

            # 走真实路由: motion.json + urdf → loadTaskDemo
            page.evaluate("(f) => window.__t2cRenderFiles(f)",
                          [base + "motion.json", base + "model.urdf",
                           base + "l0.stl", base + "l1.stl", base + "l2.stl", base + "l3.stl"])
            page.wait_for_timeout(3500)

            st0 = page.evaluate("() => window.__t2cTaskState()")
            check("蛋已创建", st0["hasEgg"])

            # 抓取帧之前(t=0.2): 蛋未挂接
            page.evaluate("() => window.__t2cSetTaskProgress(0.2)")
            page.wait_for_timeout(100)
            s_pre = page.evaluate("() => window.__t2cTaskState()")
            check("抓取前蛋未挂接", not s_pre["attached"])
            egg_rest = page.evaluate("() => window.__t2cEggWorldPos()")

            # 关节确实被关键帧驱动: 不同进度 → 不同关节角
            a1 = page.evaluate("""() => Object.values(window.__t2cModelGroup.children[0].joints)
                .map(j => j.angle || 0)""")
            page.evaluate("() => window.__t2cSetTaskProgress(0.55)")
            page.wait_for_timeout(100)
            a2 = page.evaluate("""() => Object.values(window.__t2cModelGroup.children[0].joints)
                .map(j => j.angle || 0)""")
            check("关节被关键帧驱动(姿态随进度变)",
                  any(abs(x - y) > 0.05 for x, y in zip(a1, a2)), f"{a1} -> {a2}")

            # 抓取帧之后(t=0.9): 蛋挂到夹爪
            page.evaluate("() => window.__t2cSetTaskProgress(0.9)")
            page.wait_for_timeout(100)
            s_post = page.evaluate("() => window.__t2cTaskState()")
            check("抓取后蛋挂到夹爪", s_post["attached"] and s_post["eggParentIsLink"])

            # 蛋随臂移动: 抬起(t=1)后蛋世界坐标应不同于静止点
            page.evaluate("() => window.__t2cSetTaskProgress(1.0)")
            page.wait_for_timeout(100)
            egg_lift = page.evaluate("() => window.__t2cEggWorldPos()")
            moved = (abs(egg_lift["x"] - egg_rest["x"]) + abs(egg_lift["y"] - egg_rest["y"])
                     + abs(egg_lift["z"] - egg_rest["z"]))
            check("蛋被夹起后随臂移动", moved > 1.0, f"位移={moved:.1f}mm")

            # 倒放回起点: 蛋解挂放回原位
            page.evaluate("() => window.__t2cSetTaskProgress(0.0)")
            page.wait_for_timeout(100)
            s_back = page.evaluate("() => window.__t2cTaskState()")
            check("倒放回起点蛋解挂", not s_back["attached"])

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
