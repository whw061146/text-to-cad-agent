#!/usr/bin/env python
"""HTTP 层端到端测试：走真实 /api/chat，验证前后端契约。

用法: python http_test.py "做一个直齿圆柱齿轮" [answer_strategy]
strategy: mixed(默认,轮流用选项/跳过/自定义) | recommended(全选推荐) | custom(全自己填)
"""
import json
import sys
import time
import urllib.request

PORT = 30080
URL = f"http://localhost:{PORT}/api/chat"


def post(session_id, message, answers):
    body = json.dumps({
        "session_id": session_id, "message": message, "answers": answers
    }).encode()
    req = urllib.request.Request(
        URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=1800) as resp:
        return json.loads(resp.read())


def answer(questions, strategy, turn):
    out = []
    for i, q in enumerate(questions):
        rec = next((o for o in q["options"] if o.get("recommended")), q["options"][0])
        if strategy == "recommended" or (strategy == "mixed" and i % 3 == 0):
            out.append({"question_id": q["id"], "type": "option", "option_id": rec["id"]})
        elif strategy == "mixed" and i % 3 == 1:
            out.append({"question_id": q["id"], "type": "skip"})
        else:
            out.append({"question_id": q["id"], "type": "custom",
                        "text": "你来定，按最稳妥的做法"})
    return out


def check_contract(payload) -> list[str]:
    """校验后端返回是否满足前端渲染契约。"""
    problems = []
    for q in payload.get("questions", []):
        if not q.get("options"):
            problems.append(f"问题 {q.get('id')} 没有选项")
            continue
        rec = [o for o in q["options"] if o.get("recommended")]
        if len(rec) != 1:
            problems.append(f"问题 {q.get('id')} 的推荐项有 {len(rec)} 个，应为 1")
        if not rec or not rec[0].get("reason"):
            problems.append(f"问题 {q.get('id')} 的推荐项缺少推荐理由")
        if q.get("allow_custom") is not True:
            problems.append(f"问题 {q.get('id')} 不允许自定义输入")
        if q["id"] != "__confirm__" and q.get("allow_skip") is not True:
            problems.append(f"问题 {q.get('id')} 不允许跳过")
        if len(q["options"]) < 2:
            problems.append(f"问题 {q.get('id')} 选项少于 2 个")
    return problems


def main() -> int:
    request = sys.argv[1] if len(sys.argv) > 1 else "做一个直齿圆柱齿轮"
    strategy = sys.argv[2] if len(sys.argv) > 2 else "mixed"
    sid = f"http-test-{int(time.time())}"
    all_problems = []

    print(f"### 会话 {sid} · 策略 {strategy}\n### 用户: {request}\n")
    started = time.time()
    payload = post(sid, request, [])

    turn = 1
    while payload["phase"] == "clarifying":
        problems = check_contract(payload)
        all_problems += problems
        print(f"--- 第 {turn} 轮 (phase={payload['phase']}, "
              f"{len(payload['questions'])} 个问题, 契约问题 {len(problems)}) ---")
        print(payload["reply"][:600])
        for q in payload["questions"]:
            rec = next((o for o in q["options"] if o.get("recommended")), None)
            print(f"  · [{q['importance']}] {q['question']}")
            print(f"    选项 {len(q['options'])} 个 | 推荐: {rec['label'] if rec else '无'}"
                  f" | 可自定义={q.get('allow_custom')} 可跳过={q.get('allow_skip')}")
        answers = answer(payload["questions"], strategy, turn)
        print(f"  → 回答: {json.dumps(answers, ensure_ascii=False)}\n")
        payload = post(sid, "", answers)
        turn += 1
        if turn > 4:
            print("✗ 澄清没有收敛，轮次预算失效")
            return 1

    if payload["phase"] != "plan_review":
        print(f"✗ 预期 plan_review，实际 {payload['phase']}")
        return 1

    all_problems += check_contract(payload)
    plan = payload["plan"]
    print(f"--- 方案 (phase={payload['phase']}) ---")
    print(f"物体: {payload['label']}")
    print(f"总结: {plan['summary']}")
    print(f"参数 {len(plan['parameters'])} 项: "
          f"{json.dumps(plan['parameters'], ensure_ascii=False)}")
    print(f"步骤 {len(plan['steps'])} 步, 风险 {len(plan.get('risks', []))} 条")
    print(f"模型自行决定 {len(payload['assumptions'])} 项细节")
    print(f"澄清耗时 {round(time.time() - started)}s\n")

    print("--- 确认生成 ---")
    gen_start = time.time()
    payload = post(sid, "", [{"question_id": "__confirm__", "type": "option",
                              "option_id": "confirm"}])
    result = payload.get("result") or {}
    print(f"phase = {payload['phase']}  耗时 {round(time.time() - gen_start)}s")
    print(payload["reply"][:500])

    if result.get("history"):
        print(f"\n修复历史 {len(result['history'])} 条:")
        for h in result["history"]:
            print(f"  第{h['attempt']}次 [{h['stage']}] {str(h['error'])[:200]}")

    print(f"\n校验报告: {json.dumps(result.get('validation', {}), ensure_ascii=False)[:800]}")
    print(f"产物: {payload.get('files')}")

    if all_problems:
        print(f"\n✗ 前端契约问题 {len(all_problems)} 个:")
        for p in all_problems:
            print(f"  - {p}")
        return 1
    print("\n✓ 前端契约全部满足")

    if payload["phase"] != "done":
        print(f"✗ 生成失败: {result.get('summary')}")
        return 1
    print(f"✓ 生成成功，尝试 {result.get('attempts')} 次")
    return 0


if __name__ == "__main__":
    sys.exit(main())
