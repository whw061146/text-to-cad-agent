"""LLM 引擎门面：planner/generator 唯一入口。

T2C_ENGINE=claude（默认）走 Claude Code CLI；=codex 走内网网关 Responses API。
两个引擎同签名、同异常类型（CodexAPIError）、同直播 sink，上层零感知。

Claude 失败时本轮自动用 Codex 兜底：部署 pod 上 Claude Code CLI 可能没有登录态
（凭证在各机器自己的 HOME 里），不能让整个网站因此瘫掉。若失败原因是
"CLI 不可用"级别（未登录/启动失败/超时），本进程直接降级，后续轮次不再
反复撞 Claude 的超时。
"""
from __future__ import annotations

import os
import sys
from typing import Callable

import claude_api
import codex_api
from codex_api import CodexAPIError

ENGINE = os.environ.get("T2C_ENGINE", "claude").strip().lower()

# 只有"这台机器上根本用不了 Claude"才永久降级。**超时不算**——大型可动件
# 代码生成本来就要十几分钟，把它当成 CLI 故障会让整个进程从此弃用 Claude
# (实测踩过: 一个 16 零件机械臂超时后，后续所有轮次都掉到 Codex)。
_UNAVAILABLE_MARKS = ("Not logged in", "启动失败")
_downgraded = False


async def complete(prompt: str, on_delta: Callable[[str], None] | None = None,
                   images: list[str] | None = None) -> str:
    global _downgraded
    if ENGINE == "codex" or _downgraded:
        return await codex_api.complete(prompt, on_delta, images)
    try:
        return await claude_api.complete(prompt, on_delta, images)
    except CodexAPIError as exc:
        if any(m in str(exc) for m in _UNAVAILABLE_MARKS):
            _downgraded = True
            print(f"[llm] Claude CLI 不可用, 本进程降级为 Codex: {exc}",
                  file=sys.stderr, flush=True)
        return await codex_api.complete(prompt, on_delta, images)
