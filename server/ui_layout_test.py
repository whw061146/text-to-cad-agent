#!/usr/bin/env python
"""前端布局回归：验证流程图抽屉停靠后不再遮挡 3D 舞台。

用法（要 playwright，装在 miniconda 里）：
    ../.venv/bin/python server/ui_layout_test.py

旧版抽屉是 position:absolute + height:62% 浮在 viewer-pane 上，一打开就盖掉
六成模型。改成停靠后，舞台会被压扁但完整可见 —— 这个测试就是钉住这一点：
抽屉打开时，舞台矩形与抽屉矩形**不能重叠**。
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = "http://localhost:30080/"
OUT = Path(__file__).parent / "bench" / "acceptance"
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def rect(page, sel):
    return page.eval_on_selector(sel, """el => {
        const r = el.getBoundingClientRect();
        return {x: r.x, y: r.y, w: r.width, h: r.height, bottom: r.bottom, top: r.top};
    }""")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(URL, wait_until="networkidle")
        page.wait_for_timeout(1200)

        print("=== 初始状态（抽屉收起）===")
        stage0 = rect(page, "#stage")
        check("3D 舞台有面积", stage0["w"] > 400 and stage0["h"] > 300,
              f"{stage0['w']:.0f}x{stage0['h']:.0f}")
        check("抽屉默认收起", page.is_hidden("#flow-drawer"))
        page.screenshot(path=str(OUT / "ui_1_initial.png"))

        print("\n=== 打开流程图抽屉 ===")
        page.click("#btn-flow")
        page.wait_for_timeout(900)
        check("抽屉已显示", page.is_visible("#flow-drawer"))

        stage1 = rect(page, "#stage")
        drawer = rect(page, "#flow-drawer")
        toolbar = rect(page, "#viewer-toolbar")

        # 核心断言：舞台底边不得越过抽屉顶边（越过就是盖住了）
        overlap = stage1["bottom"] - drawer["top"]
        check("抽屉不遮挡舞台（停靠而非浮层）", overlap <= 2,
              f"舞台底 {stage1['bottom']:.0f} vs 抽屉顶 {drawer['top']:.0f}，重叠 {overlap:.0f}px")
        check("舞台被压扁但仍可见", stage1["h"] > 200,
              f"高度 {stage0['h']:.0f} → {stage1['h']:.0f}")
        check("工具栏没被抽屉压住", toolbar["bottom"] <= drawer["top"] + 2,
              f"工具栏底 {toolbar['bottom']:.0f} vs 抽屉顶 {drawer['top']:.0f}")
        check("抽屉有合理高度", drawer["h"] > 180, f"{drawer['h']:.0f}px")

        # 画布必须跟着 resize，否则模型会被拉变形
        canvas = page.eval_on_selector("#stage canvas", """el => {
            const r = el.getBoundingClientRect();
            return {w: r.width, h: r.height};
        }""")
        check("Three.js 画布跟随舞台高度", abs(canvas["h"] - stage1["h"]) < 8,
              f"画布 {canvas['h']:.0f} vs 舞台 {stage1['h']:.0f}")
        page.screenshot(path=str(OUT / "ui_2_flow_open.png"))

        print("\n=== 收起抽屉 ===")
        page.click("#flow-close")
        page.wait_for_timeout(700)
        stage2 = rect(page, "#stage")
        check("舞台恢复原高度", abs(stage2["h"] - stage0["h"]) < 8,
              f"{stage0['h']:.0f} → {stage2['h']:.0f}")

        print(f"\n截图: {OUT}/ui_1_initial.png, ui_2_flow_open.png")
        browser.close()

    if FAILED:
        print(f"\n❌ {len(FAILED)} 项失败: {FAILED}")
        return 1
    print("\n✅ 布局全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
