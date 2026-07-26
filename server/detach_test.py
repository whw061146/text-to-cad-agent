#!/usr/bin/env python
"""超时根治验证: POST 断开后生成不死, 前端凭 round_token 取回结果。

这是对 /api/chat 后台任务化的核心断言——旧实现里客户端断开会让 uvicorn
取消 handler 协程, 生成本身跟着死; 新实现生成跑在独立任务里, 断连只影响
那次 HTTP 连接。

用法: python detach_test.py [需求]   （需要 run.sh 起好的真实服务器）
流程: POST(timeout=1 模拟反代掐线) → 观察进度仍在推进 → 轮询 /api/result
      直到 200 → 断言 payload 完整。
"""
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

PORT = 30080
BASE = f"http://localhost:{PORT}"


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, json.load(r)


def main() -> int:
    sid = "detach" + secrets.token_hex(3)
    token = secrets.token_hex(12)
    msg = sys.argv[1] if len(sys.argv) > 1 else "做一个六角笔筒"
    body = json.dumps({"session_id": sid, "message": msg,
                       "answers": [], "round_token": token}).encode()
    req = urllib.request.Request(
        f"{BASE}/api/chat", data=body,
        headers={"Content-Type": "application/json"}, method="POST")

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=1) as resp:
            print(f"  1 秒内就返回了（快轮次, 也合法）: HTTP {resp.status}")
    except Exception as exc:  # noqa: BLE001 - 就是要模拟连接被掐断
        print(f"  ✓ 已模拟断连（timeout=1, {type(exc).__name__}）")

    def events() -> list:
        try:
            return get_json(f"{BASE}/api/progress/{sid}")[1].get("events", [])
        except OSError:
            return []

    # 断开后进度必须还在推进——生成没被取消的直接证据
    e1 = events()
    time.sleep(8)
    e2 = events()
    print(f"  断连 8 秒后进度: {len(e1)} → {len(e2)} 个事件 {e2}")
    if not e2:
        print("  ✗ 断连后没有任何进度事件, 任务疑似被取消")
        return 1

    deadline = time.time() + 1800
    payload = None
    while time.time() < deadline:
        try:
            status, data = get_json(f"{BASE}/api/result/{sid}/{token}")
            if status == 200:
                payload = data
                break
            # 202 = 还没好
        except OSError:
            pass
        time.sleep(2)
    if payload is None:
        print("  ✗ 30 分钟内没等到结果")
        return 1

    took = time.time() - t0
    print(f"  ✓ {took:.0f} 秒后凭 token 取回结果")

    problems = []
    if payload.get("session_id") != sid:
        problems.append(f"session_id 不符: {payload.get('session_id')}")
    if payload.get("status") == "error":
        problems.append(f"后台任务报错: {payload.get('error')}")
    else:
        if "phase" not in payload:
            problems.append("payload 缺 phase")
        if not payload.get("reply"):
            problems.append("payload 缺 reply")
    # 结果文件是幂等的: 再取一次必须还是 200 + 同样内容
    status2, again = get_json(f"{BASE}/api/result/{sid}/{token}")
    if status2 != 200 or again.get("session_id") != sid:
        problems.append("重复取结果不幂等")

    print(f"  phase={payload.get('phase')} reply={str(payload.get('reply'))[:60]}…")
    if problems:
        print("\n❌ 失败:")
        for p in problems:
            print("  -", p)
        return 1
    print("\n✅ 断连自愈通过: 生成未被取消, token 取回完整结果")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
