#!/usr/bin/env python
"""前端回归：可动件(有 URDF)必须走关节动画路径，不能被 assembly.json 抢先当静态装配。

Bug 现场：可动件同时导出 assembly.json + model.urdf，renderFiles 里 assembly 优先，
于是二连杆/机械臂被当静态装配加载——只能播零件拼装过程，关节不能摆动。
钉住修复：有 URDF 时 renderFiles 走 URDF 路径，robotJoints 非空、运动按钮出现。
"""
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30089
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _stl_box(cx=0.0, cz=0.0):
    s = 5.0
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


URDF = b"""<?xml version="1.0"?>
<robot name="linkage">
  <link name="base_link"><visual><geometry>
    <mesh filename="link_base.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <link name="link1_link"><visual><geometry>
    <mesh filename="link_link1.stl" scale="0.001 0.001 0.001"/></geometry></visual></link>
  <joint name="joint_1" type="revolute">
    <parent link="base_link"/><child link="link1_link"/>
    <origin xyz="0 0 0.02"/><axis xyz="0 1 0"/>
    <limit effort="10" lower="-1.5" upper="1.5" velocity="1"/></joint>
</robot>"""

# 有 URDF 的可动件的完整产物清单（关键：同时含 assembly.json）
FILES = ["/models/s/objects/o/assembly.json", "/models/s/objects/o/model.urdf",
         "/models/s/objects/o/model.stl", "/models/s/objects/o/link_base.stl",
         "/models/s/objects/o/link_link1.stl"]
ASM = {"parts": [{"id": "base", "mesh": "link_base.stl"},
                 {"id": "link1", "mesh": "link_link1.stl"}]}


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route("**/models/s/objects/o/model.urdf",
                       lambda r: r.fulfill(content_type="application/xml", body=URDF))
            page.route("**/models/s/objects/o/assembly.json",
                       lambda r: r.fulfill(content_type="application/json", body=json.dumps(ASM)))
            page.route("**/models/s/objects/o/link_base.stl",
                       lambda r: r.fulfill(content_type="application/octet-stream", body=_stl_box(0, 0)))
            page.route("**/models/s/objects/o/link_link1.stl",
                       lambda r: r.fulfill(content_type="application/octet-stream", body=_stl_box(0, 30)))
            page.route("**/models/s/objects/o/model.stl",
                       lambda r: r.fulfill(content_type="application/octet-stream", body=_stl_box()))
            page.route("**/api/meta", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps({"engine": "claude"})))
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input")

            # 走真实路由，而不是 __t2cLoadModel 直连(那样会绕过 bug)
            page.evaluate("(f) => window.__t2cRenderFiles(f)", FILES)
            page.wait_for_timeout(3500)

            joints = page.evaluate("() => window.__t2cRobotJoints()")
            check("可动件识别出关节(没被当静态装配)", len(joints) >= 1, f"joints={joints}")
            anim = page.evaluate(
                "() => !document.getElementById('btn-animate').classList.contains('hidden')")
            check("运动按钮出现", anim)
            meshes = page.evaluate("""() => {
                let m = 0; window.__t2cModelGroup.traverse(o => { if (o.isMesh) m++; }); return m;
            }""")
            check("网格已渲染", meshes >= 2, f"meshes={meshes}")

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
