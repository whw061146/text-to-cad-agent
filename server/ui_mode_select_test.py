#!/usr/bin/env python
"""前端回归：输出类型选择器 —— 选中态切换 + mode_hint 随请求发送。

'自动' 不传 mode_hint(行为与旧版一致); 其余三档作为偏好发给后端。
用法: ../.venv/bin/python server/ui_mode_select_test.py
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30087
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            bodies = []

            def handle_chat(route):
                bodies.append(route.request.post_data_json)
                route.fulfill(content_type="application/json", body=json.dumps({
                    "session_id": "deadbeef0001", "phase": "clarifying",
                    "reply": "收到", "questions": []}))

            page.route("**/api/chat", handle_chat)
            page.route("**/api/progress/**", lambda r: r.fulfill(
                content_type="application/json",
                body=json.dumps({"events": [], "live": None,
                                 "stream": {"from": 0, "text": "", "len": 0}})))
            page.route("**/api/meta", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps({"engine": "claude"})))
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#mode-row")

            def wait_round(n):
                deadline = time.time() + 30
                while len(bodies) < n and time.time() < deadline:
                    page.wait_for_timeout(100)
                page.wait_for_selector(".msg.status", state="detached", timeout=30000)
                page.wait_for_timeout(150)

            # 默认"自动"选中
            active = page.evaluate(
                "() => document.querySelector('#mode-row .mode-chip.active').dataset.mode")
            check("默认选中自动", active == "auto")

            # 自动模式发消息: 不带 mode_hint
            page.fill("#chat-input", "做个笔筒")
            page.click("#chat-send")
            wait_round(1)
            check("自动模式不传 mode_hint", bodies[0].get("mode_hint") is None,
                  str(bodies[0].get("mode_hint")))

            # 选"动态演示"再发: 带 mode_hint=dynamic
            page.click("#mode-row .mode-chip[data-mode='dynamic']")
            act2 = page.evaluate(
                "() => document.querySelector('#mode-row .mode-chip.active').dataset.mode")
            check("点动态演示后选中态切换", act2 == "dynamic")
            page.fill("#chat-input", "做个机械臂")
            page.click("#chat-send")
            wait_round(2)
            check("动态模式传 mode_hint=dynamic", bodies[1].get("mode_hint") == "dynamic",
                  str(bodies[1].get("mode_hint")))

            # 选"静态组装": mode_hint=assembly
            page.click("#mode-row .mode-chip[data-mode='assembly']")
            page.fill("#chat-input", "做个轴承座")
            page.click("#chat-send")
            wait_round(3)
            check("静态组装传 mode_hint=assembly", bodies[2].get("mode_hint") == "assembly",
                  str(bodies[2].get("mode_hint")))

            # 只有一个 chip 处于 active
            n_active = page.evaluate(
                "() => document.querySelectorAll('#mode-row .mode-chip.active').length")
            check("同时只有一个选中", n_active == 1, f"active={n_active}")

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
