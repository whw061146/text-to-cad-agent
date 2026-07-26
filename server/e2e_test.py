#!/usr/bin/env python
"""端到端冒烟测试：走完整 plan 流程生成一个模板里没有的物体。

用法: python e2e_test.py "我想要一个桌面台灯"
每步都打印真实的规划器输出和生成结果，失败时打印诊断信息。
"""
import asyncio
import json
import shutil
import sys
from pathlib import Path

from workflow import process_turn

ROOT = Path(__file__).resolve().parent.parent


def show(title: str, body: str = "") -> None:
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}")
    if body:
        print(body)


def pick_answers(questions: list[dict], strategy: str) -> list[dict]:
    """按策略作答，覆盖三种交互路径：选项 / 自定义 / 跳过。"""
    answers = []
    for index, q in enumerate(questions):
        if strategy == "confirm":
            answers.append({"question_id": q["id"], "type": "option", "option_id": "confirm"})
        elif index == 0:
            recommended = next(o for o in q["options"] if o.get("recommended"))
            answers.append({"question_id": q["id"], "type": "option",
                            "option_id": recommended["id"]})
        elif index == 1:
            answers.append({"question_id": q["id"], "type": "skip"})
        else:
            answers.append({"question_id": q["id"], "type": "custom",
                            "text": "按你的判断来，做得结实一点"})
    return answers


async def main() -> int:
    request = sys.argv[1] if len(sys.argv) > 1 else "我想要一个桌面台灯"
    ws = ROOT / "workspace" / "e2e-test"
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)

    events: list[str] = []
    push = events.append

    show(f"第 1 轮 · 用户: {request}")
    payload = await process_turn(ws, request, [], push)
    print(f"phase = {payload['phase']}   物体 = {payload['label']}")
    print(payload["reply"])

    turn = 1
    while payload["phase"] == "clarifying":
        turn += 1
        answers = pick_answers(payload["questions"], "mixed")
        show(f"第 {turn} 轮 · 用户作答", json.dumps(answers, ensure_ascii=False, indent=2))
        payload = await process_turn(ws, "", answers, push)
        print(f"phase = {payload['phase']}")
        print(payload["reply"])
        if turn > 4:
            show("✗ 失败", "澄清轮次没有收敛，预算控制失效")
            return 1

    if payload["phase"] != "plan_review":
        show("✗ 失败", f"预期进入 plan_review，实际是 {payload['phase']}")
        return 1

    show("方案参数", json.dumps(payload["plan"]["parameters"], ensure_ascii=False, indent=2))
    show("模型自行决定的细节",
         json.dumps(payload["assumptions"], ensure_ascii=False, indent=2))

    show("确认生成（可能需要几分钟）")
    payload = await process_turn(ws, "", pick_answers(payload["questions"], "confirm"), push)
    print(f"phase = {payload['phase']}")
    print(payload["reply"])

    result = payload["result"] or {}
    show("生成结果", json.dumps({k: v for k, v in result.items() if k != "history"},
                                ensure_ascii=False, indent=2)[:3000])
    if result.get("history"):
        show("修复历史", json.dumps(result["history"], ensure_ascii=False, indent=2)[:2500])

    show("进度事件", " → ".join(events))

    if payload["phase"] == "done":
        show("✓ 通过", f"生成文件: {result.get('files')}\n尝试次数: {result.get('attempts')}")
        return 0
    show("✗ 失败", result.get("summary", "未知"))
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
