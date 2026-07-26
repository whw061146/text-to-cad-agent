"""Responses API 客户端（流式）。

默认经由本地 LiteLLM 代理（:40061）打到你配置的任意 OpenAI 兼容上游，
配置见 litellm_config.yaml 与 .env.example。

为什么必须走流式：很多网关对**非流式**请求有 60~90 秒的固定超时，
而推理型模型思考一次就要 80 秒以上，因此缓冲式请求几乎必然收到
502 Bad Gateway——与输出长短无关（已用等长 prompt + 极短输出复现）。
流式下连接持续有事件流动，不会被网关掐断。若你的上游没有这个限制，
流式依然是更好的选择：前端的生成直播依赖增量事件。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import urllib.error
import urllib.request
from typing import Callable

# 默认值对应 litellm_config.yaml 里的别名与本地代理端口。
# 想绕开 LiteLLM 直连某个原生 Responses API，把 T2C_BASE_URL/T2C_MODEL 指过去即可。
MODEL = os.environ.get("T2C_MODEL", "t2c-model")
BASE_URL = os.environ.get("T2C_BASE_URL", "http://localhost:40061/v1").rstrip("/")
API_KEY = os.environ.get("T2C_API_KEY", "") or os.environ.get("T2C_MASTER_KEY", "sk-local")
TIMEOUT = int(os.environ.get("T2C_CODEX_TIMEOUT", "600"))

# 直播 sink:app 层在后台任务里设置一次,这里所有 Codex 调用的增量文本都会喂给它。
# 用 contextvar 而不是改 planner/generator 的函数签名——contextvar 沿
# asyncio.to_thread 自动传播,调用链上的中间层完全无感。
_stream_sink: contextvars.ContextVar[Callable[[str], None] | None] = (
    contextvars.ContextVar("codex_stream_sink", default=None)
)


def set_stream_sink(sink: Callable[[str], None] | None) -> None:
    _stream_sink.set(sink)


def _emit(text: str) -> None:
    """喂给直播 sink。直播只是观赏通道,它出任何错都不能影响生成本身。"""
    sink = _stream_sink.get()
    if sink is None or not text:
        return
    try:
        sink(text)
    except Exception:  # noqa: BLE001
        pass


class CodexAPIError(RuntimeError):
    pass


def _build_input(prompt: str, images: list[str] | None):
    """无图保持纯字符串（与线上行为逐字节一致）；有图转多模态数组。"""
    if not images:
        return prompt
    content: list[dict] = [{"type": "input_text", "text": prompt}]
    content += [{"type": "input_image", "image_url": url} for url in images]
    return [{"role": "user", "content": content}]


def _stream(prompt: str, on_delta: Callable[[str], None] | None,
            images: list[str] | None = None) -> str:
    body = json.dumps({"model": MODEL, "input": _build_input(prompt, images),
                       "stream": True}).encode()
    request = urllib.request.Request(
        f"{BASE_URL}/responses",
        data=body,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    chunks: list[str] = []
    # 每个 content part 各发一次 output_text.done。推理模型可能产出多段 message,
    # 所以这里必须逐段累加——早期版本用覆盖赋值, 多段输出只会剩最后一段,
    # 表现为 JSON 被拦腰截断或代码只剩后半截。
    done_parts: list[str] = []

    def flush(buffer: list[str]) -> None:
        """把攒的多行 data 拼成一个事件再解析（SSE 规范允许一个事件跨多行）。"""
        if not buffer:
            return
        payload = "\n".join(buffer)
        buffer.clear()
        if payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            return

        kind = event.get("type")
        if kind == "response.output_text.delta":
            delta = event.get("delta") or ""
            chunks.append(delta)
            _emit(delta)
            if on_delta:
                on_delta(delta)
        elif kind == "response.reasoning_summary_text.delta":
            # 推理摘要只进直播,不进最终文本——它是"思考过程",不是产出。
            _emit(event.get("delta") or "")
        elif kind == "response.output_text.done":
            if isinstance(event.get("text"), str):
                done_parts.append(event["text"])
        elif kind in {"error", "response.failed", "response.incomplete"}:
            reason = (event.get("error")
                      or (event.get("response") or {}).get("error")
                      or (event.get("response") or {}).get("incomplete_details")
                      or event)
            raise CodexAPIError(f"流式响应终止({kind}): {reason}")
        elif event.get("error"):
            raise CodexAPIError(f"流式响应报错: {event['error']}")

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            pending: list[str] = []
            for raw in response:
                line = raw.decode(errors="replace").rstrip("\r\n")
                if not line:              # 空行 = 一个 SSE 事件结束
                    flush(pending)
                    continue
                if line.startswith("data:"):
                    pending.append(line[5:].lstrip())
                # 其余字段(event:/id:/retry:/注释行)对我们没有意义, 跳过
            flush(pending)
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:500].decode(errors="replace")
        raise CodexAPIError(f"Codex Responses API HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CodexAPIError(f"Codex Responses API 调用失败: {exc}") from exc

    # done 事件是权威文本, 但只有在它至少和 delta 拼接结果一样长时才采信——
    # 否则说明我们漏收了某些 part, 这时 delta 拼接更完整。
    joined_done = "".join(done_parts)
    streamed = "".join(chunks)
    text = joined_done if len(joined_done) >= len(streamed) else streamed
    if not text.strip():
        raise CodexAPIError("Responses API 未返回文本内容")
    return text


async def complete(prompt: str, on_delta: Callable[[str], None] | None = None,
                   images: list[str] | None = None) -> str:
    """发一次补全请求。on_delta 可用于上报进度（在工作线程里调用）。"""
    return await asyncio.to_thread(_stream, prompt, on_delta, images)
