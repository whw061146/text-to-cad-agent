#!/usr/bin/env python
"""前端图片输入回归：附件/粘贴 → chip → 请求体带 image → 气泡缩略图。

静态服务 + route 拦截 /api/*，不依赖后端。
用法: ../.venv/bin/python server/ui_image_input_test.py
"""
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30094
# 1x1 红色 PNG
RED_PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")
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
                    "reply": "收到图片", "questions": []}))

            page.route("**/api/chat", handle_chat)
            def handle_progress(route):
                url = route.request.url
                frm = int(url.split("stream_from=")[1].split("&")[0]) if "stream_from=" in url else 0
                text = "thinking about the request...\n"
                route.fulfill(content_type="application/json", body=json.dumps({
                    "events": [], "live": None,
                    "stream": {"from": min(frm, len(text)),
                               "text": text[frm:], "len": len(text)}}))

            page.route("**/api/progress/**", handle_progress)
            page.route("**/api/meta", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps({"engine": "claude"})))
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-attach")

            def wait_round(n, timeout=30):
                """等第 n 个 /api/chat 请求到达并完成。

                不能只等 .msg.status 消失: 状态消息还没插入时 detached 立刻为真,
                断言会跑在请求发出之前(实测偶发失败的根源)。
                """
                deadline = time.time() + timeout
                while len(bodies) < n and time.time() < deadline:
                    page.wait_for_timeout(100)
                page.wait_for_selector(".msg.status", state="detached", timeout=30000)
                page.wait_for_timeout(200)

            # 1. 附件按钮选图 → chip 出现
            page.set_input_files("#chat-file", {
                "name": "ref.png", "mimeType": "image/png", "buffer": RED_PX})
            page.wait_for_selector("#attach-preview:not(.hidden)", timeout=5000)
            check("选图后出现缩略图 chip", True)

            # 2. × 移除 chip
            page.click("#attach-remove")
            check("chip 可移除",
                  "hidden" in (page.get_attribute("#attach-preview", "class") or ""))

            # 3. 重新选图并发送 → 请求体带 image, 气泡有缩略图
            page.set_input_files("#chat-file", {
                "name": "ref.png", "mimeType": "image/png", "buffer": RED_PX})
            page.wait_for_selector("#attach-preview:not(.hidden)")
            page.fill("#chat-input", "照这个图做一个")
            page.click("#chat-send")
            wait_round(1)
            check("请求体包含 image data URL",
                  bool(bodies) and str(bodies[0].get("image", "")).startswith("data:image/"))
            check("用户气泡显示缩略图", page.locator(".msg.user img.msg-image").count() >= 1)
            check("发送后 chip 清空",
                  "hidden" in (page.get_attribute("#attach-preview", "class") or ""))

            # 4. 粘贴路径: 直接构造 DataTransfer 派发 paste 事件
            page.evaluate("""async (b64) => {
                const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                const file = new File([bytes], "paste.png", {type: "image/png"});
                const dt = new DataTransfer();
                dt.items.add(file);
                const ev = new ClipboardEvent("paste", {clipboardData: dt, bubbles: true});
                document.getElementById("chat-input").dispatchEvent(ev);
            }""", base64.b64encode(RED_PX).decode())
            page.wait_for_selector("#attach-preview:not(.hidden)", timeout=5000)
            check("粘贴图片出现 chip", True)
            page.click("#attach-remove")

            # 5. 竞态: 选图后不等 chip 立刻发送, 图也不能丢
            page.evaluate("""(b64) => {
                const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                const file = new File([bytes], "fast.png", {type: "image/png"});
                const dt = new DataTransfer();
                const inp = document.getElementById("chat-file");
                dt.items.add(file);
                inp.files = dt.files;
                inp.dispatchEvent(new Event("change"));
                document.getElementById("chat-input").value = "手快党";
                document.getElementById("chat-send").click();   // 不等压缩完成
            }""", base64.b64encode(RED_PX).decode())
            wait_round(2)
            check("选图后秒发图不丢",
                  len(bodies) >= 2 and str(bodies[-1].get("image", "")).startswith("data:image/"))

            # 6. 拖拽图片进对话卡
            page.evaluate("""(b64) => {
                const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                const file = new File([bytes], "drop.png", {type: "image/png"});
                const dt = new DataTransfer();
                dt.items.add(file);
                const card = document.getElementById("chat-card");
                card.dispatchEvent(new DragEvent("dragover", {dataTransfer: dt, bubbles: true}));
                card.dispatchEvent(new DragEvent("drop", {dataTransfer: dt, bubbles: true}));
            }""", base64.b64encode(RED_PX).decode())
            page.wait_for_selector("#attach-preview:not(.hidden)", timeout=5000)
            check("拖拽图片出现 chip", True)

            # 7. 引擎标签跟随 /api/meta
            head_txt = page.evaluate("""() => {
                const h = document.querySelector('.stream-head');
                return h ? h.textContent : '';
            }""")
            check("直播面板标签显示真实引擎", "Claude" in head_txt, head_txt)

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
