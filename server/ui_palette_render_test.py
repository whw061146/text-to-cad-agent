#!/usr/bin/env python
"""前端配色渲染回归：spec 色卡 + 装配零件按 assembly.json 颜色着色。

静态服务 + route 拦截。装配 STL 用两个内联二进制小立方体。
用法: ../.venv/bin/python server/ui_palette_render_test.py
"""
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30093
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _binary_stl_box(cx=0.0):
    """最小二进制 STL: 一个以 (cx,0,0) 为中心的 10mm 立方体(12 三角面)。"""
    tris = []
    s = 5.0
    corners = [(x, y, z) for x in (-s, s) for y in (-s, s) for z in (-s, s)]
    quads = [(0, 1, 3, 2, (-1, 0, 0)), (4, 6, 7, 5, (1, 0, 0)),
             (0, 4, 5, 1, (0, -1, 0)), (2, 3, 7, 6, (0, 1, 0)),
             (0, 2, 6, 4, (0, 0, -1)), (1, 5, 7, 3, (0, 0, 1))]
    for a, b, c, d, n in quads:
        for tri in ((a, b, c), (a, c, d)):
            tris.append((n, [corners[i] for i in tri]))
    out = b"\0" * 80 + struct.pack("<I", len(tris))
    for n, pts in tris:
        out += struct.pack("<3f", *n)
        for px, py, pz in pts:
            out += struct.pack("<3f", px + cx, py, pz)
        out += b"\0\0"
    return out


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            asm = {"parts": [
                {"id": "base", "desc": "底座", "mesh": "parts/base.stl", "color": "#C81E1E"},
                {"id": "cap", "desc": "顶盖", "mesh": "parts/cap.stl", "color": "#1E3CC8"},
            ]}
            reply = {
                "session_id": "deadbeef0001", "phase": "done", "reply": "已生成",
                "questions": [], "label": "彩色件",
                "plan": {"summary": "两件装配", "parameters": {"w_mm": 10},
                         "palette": ["#C81E1E", "#1E3CC8"],
                         "parts": [{"id": "base", "desc": "底座", "color": "#C81E1E"},
                                   {"id": "cap", "desc": "顶盖", "color": "#1E3CC8"}]},
                "assumptions": [], "result": {"status": "ok"},
                "files": ["/models/s/objects/o/assembly.json"], "models": [],
            }
            page.route("**/api/chat", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps(reply)))
            page.route("**/api/progress/**", lambda r: r.fulfill(
                content_type="application/json",
                body=json.dumps({"events": [], "live": None,
                                 "stream": {"from": 0, "text": "", "len": 0}})))
            page.route("**/models/s/objects/o/assembly.json", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps(asm)))
            page.route("**/models/s/objects/o/parts/base.stl", lambda r: r.fulfill(
                content_type="application/octet-stream", body=_binary_stl_box(0)))
            page.route("**/models/s/objects/o/parts/cap.stl", lambda r: r.fulfill(
                content_type="application/octet-stream", body=_binary_stl_box(30)))

            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input")
            page.fill("#chat-input", "来个彩色件")
            page.click("#chat-send")
            page.wait_for_selector(".msg.status", state="detached", timeout=30000)
            page.wait_for_timeout(1500)   # 等 STL 加载

            swatches = page.locator("#spec-card .palette-row .swatch")
            check("spec 卡渲染色卡", swatches.count() == 2, f"count={swatches.count()}")

            colors = page.evaluate("""() => {
                const out = [];
                window.__t2cModelGroup.traverse(o => {
                    if (o.isMesh && o.material && o.material.color)
                        out.push('#' + o.material.color.getHexString().toUpperCase());
                });
                return out;
            }""")
            check("零件材质用 assembly.json 颜色",
                  "#C81E1E" in colors and "#1E3CC8" in colors, str(colors))

            dots = page.evaluate("""() =>
                [...document.querySelectorAll('#asm-parts .asm-dot')]
                    .map(el => el.style.background)""")
            check("装配面板圆点用真实颜色",
                  any("200" in d or "c81e1e" in d.lower() for d in dots), str(dots))

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
