#!/usr/bin/env python
"""前端渲染与交互验证（Playwright）。

跑真实浏览器：发一句需求 → 等问题卡出现 → 检查推荐角标/自定义框/跳过按钮
是否都在 → 点选后提交 → 截图。用来确认后端契约真的被前端用起来了。

用法: ../.venv/bin/python ui_test.py [需求]
"""
import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

BASE = "http://localhost:30080/"
OUT = Path(__file__).resolve().parent.parent / "shots"


async def main() -> int:
    request = sys.argv[1] if len(sys.argv) > 1 else "做一个六角笔筒"
    OUT.mkdir(exist_ok=True)
    problems: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1600, "height": 950})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        await page.goto(BASE, wait_until="networkidle")
        await page.wait_for_timeout(800)
        await page.screenshot(path=str(OUT / "01-open.png"))

        await page.fill("#chat-input", request)
        await page.click("#chat-send")
        print(f"已发送需求：{request}，等待规划器返回问题卡…")

        try:
            await page.wait_for_selector(".qcard", timeout=300_000)
        except Exception:
            await page.screenshot(path=str(OUT / "error-no-qcard.png"))
            print("✗ 超时：没有出现问题卡")
            return 1

        await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / "02-questions.png"), full_page=False)

        cards = await page.query_selector_all(".qcard")
        print(f"问题卡数量: {len(cards)}")
        if not cards:
            problems.append("没有渲染出任何问题卡")

        for i, card in enumerate(cards):
            title = (await (await card.query_selector(".qtitle")).inner_text()).strip()
            badges = await card.query_selector_all(".qbadge")
            reasons = await card.query_selector_all(".qopt-reason")
            custom = await card.query_selector(".qcustom input")
            skip = await card.query_selector(".qskip")
            opts = await card.query_selector_all(".qopt")
            print(f"  [{i + 1}] {title}")
            print(f"      选项 {len(opts)} 个 | 推荐角标 {len(badges)} | 推荐理由 {len(reasons)}"
                  f" | 自定义框 {'有' if custom else '无'} | 跳过键 {'有' if skip else '无'}")
            if len(badges) != 1:
                problems.append(f"第{i + 1}题推荐角标 {len(badges)} 个，应为 1")
            if not reasons:
                problems.append(f"第{i + 1}题没有显示推荐理由")
            if custom is None:
                problems.append(f"第{i + 1}题缺少自定义输入框")
            # 方案确认卡（allow_skip=False）本来就没有跳过键：确认要不要开始
            # 建模没有"采用推荐项"这层含义。规划器判断需求已经够清楚时会跳过
            # 澄清轮直接出方案, 这时唯一的卡片就是它。
            if skip is None and "开始生成" not in title:
                problems.append(f"第{i + 1}题缺少跳过按钮")
            if len(opts) < 2:
                problems.append(f"第{i + 1}题选项少于 2 个")

        # 提交按钮在全部作答前必须是禁用的（防止半截提交）。
        submit = await page.query_selector(".qsubmit")
        if submit is None:
            problems.append("没有提交按钮")
        elif not await submit.is_disabled():
            problems.append("未作答时提交按钮就是可点的")
        else:
            print(f"  提交按钮初始文案: {(await submit.inner_text()).strip()}（已正确禁用）")

        # 三种交互路径各走一遍：选项 / 跳过 / 自定义
        paths = []
        for i, card in enumerate(cards):
            if i % 3 == 0:
                await (await card.query_selector(".qopt.recommended")).click()
                paths.append("点推荐项")
            elif i % 3 == 1:
                await (await card.query_selector(".qskip")).click()
                paths.append("跳过")
            else:
                box = await card.query_selector(".qcustom input")
                await box.fill("按你的判断，做结实点")
                paths.append("自定义填写")
            await page.wait_for_timeout(150)
        print(f"交互路径: {' / '.join(paths)}")
        await page.screenshot(path=str(OUT / "03-answered.png"))

        submit = await page.query_selector(".qsubmit")
        if await submit.is_disabled():
            problems.append("全部作答后提交按钮仍然禁用")
        else:
            print(f"  作答后提交按钮: {(await submit.inner_text()).strip()}（已可点）")
            await submit.click()
            print("已提交，等待下一步…")
            try:
                await page.wait_for_function(
                    "() => { const p = document.getElementById('phase-pill');"
                    " return p && /方案待确认|澄清需求中/.test(p.textContent); }",
                    timeout=300_000)
            except Exception:
                problems.append("提交后没有进入下一阶段")
            await page.wait_for_timeout(1200)
            await page.screenshot(path=str(OUT / "04-next.png"))
            pill = await page.inner_text("#phase-pill")
            print(f"  当前阶段: {pill}")

        real_errors = [e for e in errors if "favicon" not in e.lower()]
        if real_errors:
            problems.append(f"页面报错: {real_errors[:3]}")

        await browser.close()

    if problems:
        print(f"\n✗ 发现 {len(problems)} 个问题:")
        for x in problems:
            print(f"  - {x}")
        return 1
    print(f"\n✓ 前端渲染与交互全部正常，截图在 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
