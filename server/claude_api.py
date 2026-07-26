"""Claude Code CLI 无头客户端：与 codex_api.complete 同签名。

可选引擎。为什么走 CLI 而不是直连 API：CLI 自带登录态，后端零新增凭证管理。
stream-json 输出给我们与 Responses API 等价的增量事件。
禁止 --bare：它把认证限死到 ANTHROPIC_API_KEY，而这里依赖的是登录态。

若本机没装 Claude Code CLI（默认情况），llm.py 会在首轮捕获"CLI 不可用"
并永久降级到 codex_api，服务不受影响——所以外部使用者无需任何配置。
想启用：装好 CLI 后 `export T2C_CLAUDE_BIN=$(which claude)`。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from codex_api import CodexAPIError, _emit

# 默认走 PATH 查找；找不到即触发 llm.py 的自动降级，不会让服务起不来。
BIN = os.environ.get("T2C_CLAUDE_BIN", "claude")
MODEL = os.environ.get("T2C_CLAUDE_MODEL", "claude-opus-4-8")
# 30 分钟: 实测 16 零件可动机械臂的建模代码, opus 光思考就超过 10 分钟,
# 600s 会在它还没吐第一个字时就把进程杀了。
TIMEOUT = int(os.environ.get("T2C_CLAUDE_TIMEOUT", "1800"))
# 固定空目录做 cwd: 避免捡起项目根的 CLAUDE.md 污染生成上下文
CWD = Path(__file__).resolve().parent.parent / "workspace" / ".claude-engine"

# 无图调用禁用全部工具: 引擎只负责"文本进文本出", 不许在服务器上乱跑
_ALL_TOOLS = ("Task,Bash,Glob,Grep,Read,Edit,Write,NotebookEdit,"
              "WebFetch,WebSearch,SlashCommand,TodoWrite")
_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,(.+)$", re.S)
_EXT = {"png": "png", "jpeg": "jpg", "webp": "webp"}


def _build_cmd(image_paths: list[str] | None) -> list[str]:
    cmd = [BIN, "-p", "--model", MODEL, "--output-format", "stream-json",
           "--include-partial-messages", "--verbose"]
    # 思考力度旋钮: medium 能把单轮从 ~60-70s 压到 ~38s(与 Codex 同级),
    # 代价是输出更精简。默认不传 = CLI 默认(high), 建模代码质量优先。
    effort = os.environ.get("T2C_CLAUDE_EFFORT", "").strip()
    if effort:
        cmd += ["--effort", effort]
    if image_paths:
        cmd += ["--allowedTools", "Read"]
        for d in sorted({str(Path(p).parent) for p in image_paths}):
            cmd += ["--add-dir", d]
    else:
        cmd += ["--disallowedTools", _ALL_TOOLS]
    return cmd


def _parse_line(line: str) -> tuple[str | None, str]:
    """一行 stream-json → ("delta"|"think"|"result", 文本) / (None, "")。

    think 是思考过程增量：只进直播面板, 不进最终文本——opus 一轮思考一分钟
    起步, 不放直播的话用户在最漫长的等待期只能对着空面板发呆。
    result 事件 subtype 非 success 时抛 CodexAPIError（沿用 codex 的异常类型,
    planner/generator 的带错重试路径零改动）。
    """
    line = line.strip()
    if not line.startswith("{"):
        return None, ""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None, ""
    kind = obj.get("type")
    if kind == "stream_event":
        event = obj.get("event") or {}
        if event.get("type") == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                return "delta", delta["text"]
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return "think", delta["thinking"]
    elif kind == "result":
        if obj.get("subtype") == "success" and isinstance(obj.get("result"), str):
            return "result", obj["result"]
        if obj.get("subtype") != "success":
            raise CodexAPIError(f"Claude CLI 轮次失败({obj.get('subtype')}): "
                                f"{str(obj)[:300]}")
    return None, ""


def _save_images(images: list[str]) -> list[str]:
    """data URL 落盘成临时文件, 返回绝对路径列表; 坏 URL 跳过。"""
    out = []
    att = CWD / "attachments"
    att.mkdir(parents=True, exist_ok=True)
    for url in images:
        m = _DATA_URL_RE.match(url or "")
        if not m:
            continue
        try:
            data = base64.b64decode(m.group(2))
        except Exception:  # noqa: BLE001
            continue
        name = hashlib.sha1(data).hexdigest()[:16] + "." + _EXT[m.group(1)]
        path = att / name
        if not path.exists():
            path.write_bytes(data)
        out.append(str(path))
    return out


def _stream(prompt: str, on_delta: Callable[[str], None] | None,
            images: list[str] | None = None) -> str:
    image_paths = _save_images(images) if images else None
    if image_paths:
        prompt = ("请先用 Read 工具查看以下参考图片（这是本次任务的视觉输入）：\n"
                  + "\n".join(image_paths) + "\n\n" + prompt)
    CWD.mkdir(parents=True, exist_ok=True)
    try:
        # start_new_session: 超时要杀整个进程组——CLI 的 hook 孙进程继承着
        # stdout 写端, 只杀父进程的话 readline 永远等不到 EOF
        proc = subprocess.Popen(
            _build_cmd(image_paths), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(CWD), text=True, start_new_session=True)
    except OSError as exc:
        raise CodexAPIError(f"Claude CLI 启动失败: {exc}") from exc

    timed_out = threading.Event()

    def _watchdog():
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            proc.kill()
        # 强制关读端, 逼 readline 立刻返回——防孙进程残留写端
        try:
            proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass

    # stderr 必须有人排空: Claude Code CLI 的配置同步/hook 噪音全走 stderr,
    # 攒满 64KB 管道缓冲后子进程会永久阻塞在 stderr 写上(实测踩过, 表现为
    # 首次调用整轮挂死)。stdin 同理: 大 prompt(>64KB, 增量修改带 base_code)
    # 与子进程启动期的输出互相等对方的缓冲, 也是死锁, 所以都放独立线程。
    stderr_parts: list[str] = []

    def _drain_stderr():
        try:
            for line in proc.stderr:
                stderr_parts.append(line)
                if len(stderr_parts) > 200:
                    del stderr_parts[:100]
        except Exception:  # noqa: BLE001
            pass

    def _feed_stdin():
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except Exception:  # noqa: BLE001 - 子进程先死时 BrokenPipe, 主循环收尾
            pass

    timer = threading.Timer(TIMEOUT, _watchdog)
    chunks: list[str] = []
    finals: list[str] = []
    last_out = [time.time()]     # 最后一次有输出的时刻
    stop_beat = threading.Event()

    def _heartbeat():
        """静默期心跳。opus 生成大型建模代码时会先思考 5 分钟以上一个字不吐,
        直播面板干等着像卡死了——每 15 秒补一行"仍在推理"让用户看得见进度。"""
        t0 = time.time()
        while not stop_beat.wait(15):
            if time.time() - last_out[0] >= 15:
                _emit(f"· 仍在推理…（已 {int(time.time() - t0)}s）\n")

    try:
        timer.start()
        threading.Thread(target=_drain_stderr, daemon=True).start()
        threading.Thread(target=_feed_stdin, daemon=True).start()
        threading.Thread(target=_heartbeat, daemon=True).start()
        try:
            for line in proc.stdout:
                kind, text = _parse_line(line)
                if kind == "delta":
                    chunks.append(text)
                    last_out[0] = time.time()
                    _emit(text)
                    if on_delta:
                        on_delta(text)
                elif kind == "think":
                    last_out[0] = time.time()
                    _emit(text)   # 思考只进直播, 不进最终文本
                elif kind == "result":
                    finals.append(text)
        except ValueError:
            pass   # 看门狗关闭了 stdout
        finally:
            stop_beat.set()
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    finally:
        timer.cancel()
    stderr_tail = "".join(stderr_parts)[-500:]
    if timed_out.is_set():
        raise CodexAPIError(f"Claude CLI 超时({TIMEOUT}s)已终止: {stderr_tail}")
    if proc.returncode != 0:
        raise CodexAPIError(
            f"Claude CLI 退出码 {proc.returncode}: {stderr_tail}")
    # result 是权威文本, 但只有不短于增量拼接时才采信(同 codex 的防漏策略)
    joined = "".join(finals)
    streamed = "".join(chunks)
    text = joined if len(joined) >= len(streamed) else streamed
    if not text.strip():
        raise CodexAPIError(f"Claude CLI 未返回文本内容: {stderr_tail}")
    return text


async def complete(prompt: str, on_delta: Callable[[str], None] | None = None,
                   images: list[str] | None = None) -> str:
    """发一次补全请求。与 codex_api.complete 完全同签名。"""
    return await asyncio.to_thread(_stream, prompt, on_delta, images)
