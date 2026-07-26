#!/usr/bin/env python
"""浏览器全流程验证：需求 → 作答 → 确认方案 → 生成 → 3D 展示。

跑到最后会检查 Three.js 场景里是否真的有网格，以及下载链接是否出现。
用法: ../.venv/bin/python ui_full_test.py [需求]
"""
import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

BASE = "http://localhost:30080/"
OUT = Path(__file__).resolve().parent.parent / "shots"
STEP_TIMEOUT = 900_000


async def answer_all(page, tag: str) -> int:
    """把当前所有问题卡答完并提交；返回问题数。"""
    cards = await page.query_selector_all(".qblock:not(.answered) .qcard")
    for i, card in enumerate(cards):
        if i % 3 == 0:
            target = await card.query_selector(".qopt.recommended")
        elif i % 3 == 1:
            target = await card.query_selector(".qskip")
        else:
            target = await card.query_selector(".qcustom input")
        await target.scroll_into_view_if_needed()
        if i % 3 == 2:
            await target.fill("你来定，稳妥为主")
        else:
            await target.click()
        await page.wait_for_timeout(120)
    await page.screenshot(path=str(OUT / f"{tag}-answered.png"))
    submit = await page.query_selector(".qblock:not(.answered) .qsubmit")
    await submit.scroll_into_view_if_needed()
    await submit.click()
    return len(cards)


async def main() -> int:
    request = sys.argv[1] if len(sys.argv) > 1 else "做一个六角笔筒"
    OUT.mkdir(exist_ok=True)
    problems: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1600, "height": 950})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        await page.goto(BASE, wait_until="networkidle")
        await page.wait_for_timeout(600)

        # 流程抽屉自动弹出会遮挡视图；它初始隐藏，只有可见时才需要收起。
        if await page.is_visible("#flow-drawer"):
            await page.click("#flow-close")

        await page.fill("#chat-input", request)
        await page.click("#chat-send")
        print(f"需求: {request}")

        # 澄清若干轮，直到出现方案确认卡。
        for turn in range(1, 4):
            await page.wait_for_selector(".qblock:not(.answered) .qcard", timeout=STEP_TIMEOUT)
            await page.wait_for_timeout(400)
            confirm = await page.query_selector(".qblock:not(.answered) .qcard .qopt")
            titles = await page.query_selector_all(".qblock:not(.answered) .qtitle")
            first_title = (await titles[0].inner_text()).strip() if titles else ""
            if "可以开始生成" in first_title:
                print(f"第 {turn} 轮: 进入方案确认")
                break
            count = await answer_all(page, f"t{turn}")
            print(f"第 {turn} 轮: 答完 {count} 题并提交")
        else:
            problems.append("澄清超过 3 轮仍未进入方案确认")

        # 参数卡应当已经展示方案与 assumptions。
        await page.wait_for_timeout(600)
        spec_visible = await page.is_visible("#spec-card")
        if not spec_visible:
            problems.append("方案参数卡没有显示")
        else:
            body = await page.inner_text("#spec-body")
            print(f"参数卡内容 {len(body)} 字符，含'已为你决定'="
                  f"{'已为你决定' in body}")
            if "已为你决定" not in body:
                problems.append("参数卡里没有展示模型自行决定的细节")
        await page.screenshot(path=str(OUT / "05-plan.png"))

        # 确认生成：点推荐的"确认，开始生成"。
        rec = await page.query_selector(".qblock:not(.answered) .qopt.recommended")
        if rec is None:
            problems.append("方案确认卡没有推荐项")
        else:
            await rec.scroll_into_view_if_needed()
            await rec.click()
            await page.wait_for_timeout(150)
            submit = await page.query_selector(".qblock:not(.answered) .qsubmit")
            await submit.scroll_into_view_if_needed()
            await submit.click()
            print("已确认，开始生成（可能几分钟）…")
            try:
                await page.wait_for_function(
                    "() => /生成完成|生成失败/.test("
                    "document.getElementById('phase-pill').textContent)",
                    timeout=STEP_TIMEOUT)
            except Exception:
                problems.append("生成阶段超时")

        await page.wait_for_timeout(3000)
        pill = await page.inner_text("#phase-pill")
        print(f"最终阶段: {pill}")
        if "生成完成" not in pill:
            problems.append(f"生成未成功，阶段为 {pill}")

        # 真的有模型被加载进 Three.js 场景吗？
        mesh_count = await page.evaluate(
            "() => { let n = 0;"
            " const g = window.__t2cModelGroup; return g ? (g.traverse(o => { if (o.isMesh) n++; }), n) : -1; }"
        )
        print(f"场景中网格数: {mesh_count}")
        if mesh_count <= 0:
            problems.append(f"Three.js 场景里没有网格（mesh_count={mesh_count}）")

        links = await page.query_selector_all("#download-links a")
        names = [await a.inner_text() for a in links]
        print(f"下载链接: {names}")
        if not names:
            problems.append("没有出现下载链接")

        tickets = await page.query_selector_all(".model-ticket")
        print(f"作品轨道: {len(tickets)} 个")
        if not tickets:
            problems.append("作品历史轨道为空")

        await page.wait_for_timeout(1500)
        await page.screenshot(path=str(OUT / "06-model.png"))

        real_errors = [e for e in errors if "favicon" not in e.lower()]
        if real_errors:
            problems.append(f"页面报错: {real_errors[:3]}")

        await browser.close()

    if problems:
        print(f"\n✗ {len(problems)} 个问题:")
        for x in problems:
            print(f"  - {x}")
        return 1
    print("\n✓ 浏览器全流程通过")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
