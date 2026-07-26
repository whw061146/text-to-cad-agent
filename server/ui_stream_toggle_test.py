#!/usr/bin/env python
"""前端回归：对话变长后，折叠的 Codex 输出块必须仍能点开。

用法（要 playwright，装在 miniconda 里）：
    ../.venv/bin/python server/ui_stream_toggle_test.py

Bug 根因：#messages 是纵向 flex 滚动容器，.stream-block 带 overflow:hidden，
其自动最小高度(min-height:auto)因此解析为 0。一旦对话内容超出容器高度，
flex-shrink 就把整个块压成 ~2px —— 标题栏被裁掉，用户"无法打开折叠的
Codex 输出"。普通 .msg 是纯文本，min-content 高度保得住，所以只有
stream-block 遭殃。修法：#messages 的直接子元素一律 flex-shrink:0，
聊天记录本来就该靠容器滚动，而不是靠压扁历史消息。

测试不依赖后端：静态服务 + route 拦截 /api/*，两轮长回复撑满对话区，
然后断言旧块没被压扁、且能点开看到内容。
"""

import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30095
STREAM_TEXT = "".join(f"codex line {i}\n" for i in range(30))
LONG_REPLY = "这是一段很长的回复，用来撑满对话区域触发 flex 收缩。" * 30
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

            def handle_chat(route):
                time.sleep(3.5)  # 留出至少 2 个 progress 轮询周期让直播面板有内容
                route.fulfill(content_type="application/json", body=json.dumps({
                    "session_id": "deadbeef0001", "phase": "clarifying",
                    "reply": LONG_REPLY, "questions": [],
                }))

            def handle_progress(route):
                url = route.request.url
                frm = int(url.split("stream_from=")[1].split("&")[0]) if "stream_from=" in url else 0
                route.fulfill(content_type="application/json", body=json.dumps({
                    "events": ["codex:request"], "live": None,
                    "stream": {"from": frm, "text": STREAM_TEXT[frm:], "len": len(STREAM_TEXT)},
                }))

            page.route("**/api/chat", handle_chat)
            page.route("**/api/progress/**", handle_progress)
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input")

            for msg in ("第一轮：做个笔筒", "第二轮：改成八角形"):
                page.fill("#chat-input", msg)
                page.click("#chat-send")
                page.wait_for_selector(".msg.status", state="detached", timeout=30000)
                page.wait_for_timeout(400)

            blocks = page.locator(".stream-block")
            check("两轮各有一个输出块", blocks.count() == 2, f"count={blocks.count()}")

            sizes = page.evaluate("""() =>
                [...document.querySelectorAll('.stream-block')].map(b => ({
                    block: Math.round(b.getBoundingClientRect().height),
                    head: Math.round(b.querySelector('.stream-head').getBoundingClientRect().height),
                }))""")
            for i, s in enumerate(sizes):
                check(f"块{i} 没被 flex 压扁", s["block"] >= s["head"],
                      f"block={s['block']}px head={s['head']}px")

            # 点开最旧的折叠块，内容可见且非空
            old = blocks.first
            old.locator(".stream-head").click(timeout=5000)
            page.wait_for_timeout(200)
            opened = "open" in (old.get_attribute("class") or "")
            visible = old.locator(".stream-body").is_visible()
            length = old.locator(".stream-body").evaluate("el => el.textContent.length")
            check("旧折叠块能点开", opened and visible and length > 0,
                  f"open={opened} visible={visible} len={length}")

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
