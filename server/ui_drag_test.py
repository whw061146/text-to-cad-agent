#!/usr/bin/env python
"""前端回归：浮动对话窗拖到页面顶部后，必须还能抓住标题栏拖回来。

用法（要 playwright，装在 miniconda 里）：
    ../.venv/bin/python server/ui_drag_test.py

Bug 根因：#layout 带 position:relative + z-index:1，形成层叠上下文，把
#chat-card.floating 的 z-index:60 困在里面；而 #topbar 在根层叠上下文里
z-index:20，永远压在浮窗上面。拖动期间 pointer capture 让事件继续流向
标题栏，所以能把窗口拖进顶栏底下；一松手，下一次 pointerdown 全被顶栏
截走 —— 窗口从此抓不回来。

本测试钉住两点：
  1. 把浮窗拖到 top=0 松手后，标题栏中心点 elementFromPoint 命中的
     仍是标题栏自己（没被顶栏盖住）；
  2. 再次用鼠标把它拖回下方，位置真的变了。
"""

import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30097
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-float")

            # 浮动化
            page.click("#chat-float")
            page.wait_for_selector("#chat-card.floating")

            # 抓标题栏拖到最顶上（模拟用户把窗口甩上去）
            t = page.locator("#chat-title").bounding_box()
            page.mouse.move(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
            page.mouse.down()
            page.mouse.move(t["x"] + t["width"] / 2, 0, steps=8)
            page.mouse.up()

            card = page.locator("#chat-card").bounding_box()
            check("窗口已贴顶", card["y"] <= 2, f"top={card['y']:.0f}")

            # 关键断言 1：标题栏中心没有被顶栏盖住
            hit = page.evaluate("""() => {
                const r = document.getElementById('chat-title').getBoundingClientRect();
                const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                return el ? (el.closest('#chat-title') ? 'chat-title' : el.id || el.className) : 'null';
            }""")
            check("贴顶后标题栏仍可命中", hit == "chat-title", f"elementFromPoint -> {hit}")

            # 关键断言 2：还能把它拖回下方
            t2 = page.locator("#chat-title").bounding_box()
            page.mouse.move(t2["x"] + t2["width"] / 2, t2["y"] + t2["height"] / 2)
            page.mouse.down()
            page.mouse.move(t2["x"] + t2["width"] / 2, 400, steps=8)
            page.mouse.up()
            card2 = page.locator("#chat-card").bounding_box()
            check("能从顶部拖回来", card2["y"] > 200, f"top={card2['y']:.0f}")

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
