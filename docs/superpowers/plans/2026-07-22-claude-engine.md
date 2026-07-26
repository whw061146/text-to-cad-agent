# Claude 生成引擎（双引擎后端）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 Claude（Claude Code CLI 无头模式，claude-opus-4-8）作为 planner+generator 的 LLM 引擎，`T2C_ENGINE` 环境变量切换，默认 claude，Codex 路径原样保留。

**Architecture:** `server/llm.py` 门面按 `T2C_ENGINE` 分发到 `codex_api` 或新的 `claude_api`；`claude_api` 子进程调用 Claude Code CLI 的 stream-json 输出，增量喂现有直播 sink，错误统一抛 `CodexAPIError`，planner/generator 的协议校验与重试零改动。

**Tech Stack:** subprocess + threading.Timer 看门狗；Claude Code CLI v2.1.217 `--output-format stream-json --include-partial-messages --verbose`。

## Global Constraints

- 项目**不是 git 仓库**：Commit 步骤改为「运行本任务测试」收尾。
- Claude Code CLI 绝对路径：`claude`；模型 `claude-opus-4-8`。
- **禁止 `--bare`**（会把认证限死到 API key → Not logged in）。
- 无图调用必须 `--disallowedTools` 禁用全部工具；带图调用只放开 `Read`。
- 后端单测用 `.venv/bin/python`；含 playwright 的用 `.venv/bin/python`。
- 环境变量：`T2C_ENGINE`(默认 claude) / `T2C_CLAUDE_BIN` / `T2C_CLAUDE_MODEL` / `T2C_CLAUDE_TIMEOUT`(默认 600)。

---

### Task 1: `server/claude_api.py` 客户端 + 单测

**Files:**
- Create: `server/claude_api.py`
- Test: `server/claude_api_test.py`

**Interfaces:**
- Consumes: `codex_api.CodexAPIError`、`codex_api._emit`（直播 sink 上报）。
- Produces:
  - `complete(prompt: str, on_delta=None, images: list[str] | None = None) -> str`（async，与 codex_api.complete 同签名）
  - `_build_cmd(image_paths: list[str] | None) -> list[str]`（测试用）
  - `_parse_line(line: str) -> tuple[str | None, str]`：返回 `("delta", text)` / `("result", text)` / `(None, "")`；`result` 事件 subtype 非 success 时抛 `CodexAPIError`。

- [ ] **Step 1: 写失败测试 `server/claude_api_test.py`**

```python
#!/usr/bin/env python
"""claude_api 单测：命令构造、stream-json 行解析、错误映射。不调真模型。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from codex_api import CodexAPIError
from claude_api import _build_cmd, _parse_line, BIN, MODEL


def test_cmd_no_image_disables_tools():
    cmd = _build_cmd(None)
    assert cmd[0] == BIN and "-p" in cmd
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == MODEL
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--include-partial-messages" in cmd and "--verbose" in cmd
    assert "--disallowedTools" in cmd
    assert "--allowedTools" not in cmd
    assert "--bare" not in cmd


def test_cmd_with_image_allows_read_only():
    cmd = _build_cmd(["/tmp/att/round-1.jpg"])
    assert "--allowedTools" in cmd and cmd[cmd.index("--allowedTools") + 1] == "Read"
    assert "--add-dir" in cmd and cmd[cmd.index("--add-dir") + 1] == "/tmp/att"
    assert "--disallowedTools" not in cmd


def test_parse_delta_and_result():
    delta_line = json.dumps({"type": "stream_event", "event": {
        "type": "content_block_delta", "index": 0,
        "delta": {"type": "text_delta", "text": "你好"}}})
    assert _parse_line(delta_line) == ("delta", "你好")
    result_line = json.dumps({"type": "result", "subtype": "success",
                              "result": "最终文本"})
    assert _parse_line(result_line) == ("result", "最终文本")
    assert _parse_line("Syncing config…") == (None, "")
    assert _parse_line(json.dumps({"type": "system", "subtype": "init"})) == (None, "")
    # 思考/工具事件不算文本增量
    think_line = json.dumps({"type": "stream_event", "event": {
        "type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "x"}}})
    assert _parse_line(think_line) == (None, "")


def test_parse_failed_result_raises():
    bad = json.dumps({"type": "result", "subtype": "error_during_execution",
                      "error": "boom"})
    try:
        _parse_line(bad)
    except CodexAPIError as e:
        assert "error_during_execution" in str(e)
    else:
        raise AssertionError("failed result should raise")


if __name__ == "__main__":
    test_cmd_no_image_disables_tools()
    test_cmd_with_image_allows_read_only()
    test_parse_delta_and_result()
    test_parse_failed_result_raises()
    print("claude_api tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/claude_api_test.py`
Expected: `ModuleNotFoundError: No module named 'claude_api'`

- [ ] **Step 3: 实现 `server/claude_api.py`**

```python
"""Claude Code CLI无头客户端：与 codex_api.complete 同签名。

为什么走 CLI 而不是直连 API：Claude Code CLI 已带登录态与内网出口，后端零新增
凭证管理。stream-json 输出给我们与 Responses API 等价的增量事件。
禁止 --bare：它把认证限死到 ANTHROPIC_API_KEY，这台机器上只有登录态。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Callable

from codex_api import CodexAPIError, _emit

BIN = os.environ.get("T2C_CLAUDE_BIN",
                     "claude")
MODEL = os.environ.get("T2C_CLAUDE_MODEL", "claude-opus-4-8")
TIMEOUT = int(os.environ.get("T2C_CLAUDE_TIMEOUT", "600"))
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
    if image_paths:
        cmd += ["--allowedTools", "Read"]
        for d in sorted({str(Path(p).parent) for p in image_paths}):
            cmd += ["--add-dir", d]
    else:
        cmd += ["--disallowedTools", _ALL_TOOLS]
    return cmd


def _parse_line(line: str) -> tuple[str | None, str]:
    """一行 stream-json → ("delta", 文本) / ("result", 文本) / (None, "")。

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
        proc = subprocess.Popen(
            _build_cmd(image_paths), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(CWD), text=True)
    except OSError as exc:
        raise CodexAPIError(f"Claude CLI 启动失败: {exc}") from exc

    # 看门狗: CLI 挂起时 readline 会永远阻塞, 只能整个进程杀掉
    timer = threading.Timer(TIMEOUT, proc.kill)
    chunks: list[str] = []
    finals: list[str] = []
    try:
        timer.start()
        proc.stdin.write(prompt)
        proc.stdin.close()
        for line in proc.stdout:
            kind, text = _parse_line(line)
            if kind == "delta":
                chunks.append(text)
                _emit(text)
                if on_delta:
                    on_delta(text)
            elif kind == "result":
                finals.append(text)
        proc.wait()
    finally:
        timer.cancel()
    stderr_tail = (proc.stderr.read() or "")[-500:]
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python server/claude_api_test.py`
Expected: `claude_api tests ok`

---

### Task 2: 真实冒烟（一次最小调用）

**Files:** 无新文件（scratchpad 一次性命令）

- [ ] **Step 1: 无图冒烟**

Run:
```bash
.venv/bin/python - <<'EOF'
import asyncio, sys
sys.path.insert(0, "server")
from claude_api import complete
deltas = []
text = asyncio.run(complete("只回复两个字：正常", on_delta=deltas.append))
print("text:", text, "| deltas:", len(deltas))
assert "正常" in text and len(deltas) >= 1
print("smoke ok")
EOF
```
Expected: `smoke ok`（text 含"正常"，deltas ≥ 1 证明流式增量在动）

- [ ] **Step 2: 带图冒烟**

Run:
```bash
.venv/bin/python - <<'EOF'
import asyncio, base64, io, sys
sys.path.insert(0, "server")
from PIL import Image
from claude_api import complete
buf = io.BytesIO(); Image.new("RGB", (64, 64), (220, 30, 30)).save(buf, format="PNG")
url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
text = asyncio.run(complete("看图回答：图片是什么颜色？只回答颜色名。", images=[url]))
print("text:", text)
assert "红" in text
print("image smoke ok")
EOF
```
Expected: `image smoke ok`（Claude 通过 Read 工具读图并答"红"）

---

### Task 3: `server/llm.py` 门面 + 接线 + run.sh/README

**Files:**
- Create: `server/llm.py`
- Modify: `server/planner.py:12`、`server/generator.py:17`（import 行）
- Modify: `run.sh`（打印/导出引擎）
- Modify: `README.md`（引擎说明）
- Test: `server/llm_test.py`

**Interfaces:**
- Consumes: `claude_api.complete` / `codex_api.complete`（同签名，Task 1）。
- Produces: `llm.complete(prompt, on_delta=None, images=None) -> str`；`llm.ENGINE: str`。

- [ ] **Step 1: 写失败测试 `server/llm_test.py`**

```python
#!/usr/bin/env python
"""llm 门面单测：按 T2C_ENGINE 分发，默认 claude。"""
import asyncio
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def _dispatch_target(engine_value):
    os.environ.pop("T2C_ENGINE", None)
    if engine_value is not None:
        os.environ["T2C_ENGINE"] = engine_value
    import llm
    importlib.reload(llm)
    calls = []

    async def fake_codex(prompt, on_delta=None, images=None):
        calls.append("codex"); return "c"

    async def fake_claude(prompt, on_delta=None, images=None):
        calls.append("claude"); return "l"

    llm.codex_api.complete = fake_codex
    llm.claude_api.complete = fake_claude
    asyncio.run(llm.complete("x"))
    return calls[0]


def test_default_is_claude():
    assert _dispatch_target(None) == "claude"


def test_codex_switch():
    assert _dispatch_target("codex") == "codex"


def test_claude_explicit():
    assert _dispatch_target("claude") == "claude"


if __name__ == "__main__":
    test_default_is_claude()
    test_codex_switch()
    test_claude_explicit()
    os.environ.pop("T2C_ENGINE", None)
    print("llm facade tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/llm_test.py`
Expected: `ModuleNotFoundError: No module named 'llm'`

- [ ] **Step 3: 实现 `server/llm.py`**

```python
"""LLM 引擎门面：planner/generator 唯一入口。

T2C_ENGINE=claude（默认）走 Claude Code CLI；=codex 走内网网关 Responses API。
两个引擎同签名、同异常类型（CodexAPIError）、同直播 sink，上层零感知。
"""
from __future__ import annotations

import os
from typing import Callable

import claude_api
import codex_api

ENGINE = os.environ.get("T2C_ENGINE", "claude").strip().lower()


async def complete(prompt: str, on_delta: Callable[[str], None] | None = None,
                   images: list[str] | None = None) -> str:
    if ENGINE == "codex":
        return await codex_api.complete(prompt, on_delta, images)
    return await claude_api.complete(prompt, on_delta, images)
```

- [ ] **Step 4: 切换 planner/generator 的 import**

`server/planner.py:12`：
```python
from codex_api import CodexAPIError
from llm import complete
```
`server/generator.py:17`：
```python
from codex_api import CodexAPIError
from llm import complete
```

- [ ] **Step 5: run.sh 与 README**

`run.sh` 在 `PORT="${T2C_PORT:-30080}"` 之后加：
```bash
export T2C_ENGINE="${T2C_ENGINE:-claude}"
```
并在"一键启动"横幅 echo 之后加：
```bash
echo "[engine] LLM 引擎: $T2C_ENGINE (T2C_ENGINE=codex|claude 可切换)"
```
`README.md` 「运行」一节加一行：
```markdown
LLM 引擎默认 Claude（`claude` CLI + opus-4.8）；`T2C_ENGINE=codex ./run.sh` 切回内网 Codex 网关。
```

- [ ] **Step 6: 运行测试确认通过**

Run: `.venv/bin/python server/llm_test.py`
Expected: `llm facade tests ok`

---

### Task 4: Codex 路径回归（确认原路径零变化）

**Files:** 无新文件

- [ ] **Step 1: 后端单测全量**

Run: `for t in unit_test claude_api_test llm_test palette_test colorize_test codex_api_input_test planner_color_test image_intake_test; do .venv/bin/python server/$t.py || exit 1; done`
Expected: 8 个测试全部 ok（unit_test.py 直接测 codex_api/planner 内部，能捕捉 import 改动破坏）

- [ ] **Step 2: T2C_ENGINE=codex 引擎冒烟**

Run:
```bash
T2C_ENGINE=codex .venv/bin/python - <<'EOF'
import asyncio, sys
sys.path.insert(0, "server")
from llm import complete, ENGINE
assert ENGINE == "codex"
text = asyncio.run(complete("只回复两个字：正常"))
print("codex engine:", text)
EOF
```
Expected: 输出含"正常"（走 LiteLLM 网关，需要服务里 litellm :40061 在跑；没跑先 `bash run.sh`）

---

### Task 5: Claude 引擎真实 E2E 验收

**Files:** 无新文件（复用现有 E2E 脚本）

- [ ] **Step 1: 以 claude 引擎重启**

Run: `bash run.sh stop; bash run.sh`
Expected: 启动横幅出现 `[engine] LLM 引擎: claude`

- [ ] **Step 2: 无图全流程**

Run: `.venv/bin/python server/ui_full_test.py "做一个六角笔筒"`
Expected: 退出码 0，`✓ 浏览器全流程通过`

- [ ] **Step 3: 带图全流程**

Run: `.venv/bin/python <scratchpad>/image_e2e.py`
（脚本已存在：合成红色马克杯图 → 附件发送 → 断言色卡/红系材质/model.glb）
Expected: `带图 E2E 全部通过 ✔`

- [ ] **Step 4: 前端回归收尾**

Run: `for t in ui_image_input_test ui_palette_render_test ui_stream_toggle_test ui_drag_test; do .venv/bin/python server/$t.py || exit 1; done`
Expected: 4 个全绿

---

## Self-Review 记录

- 规格覆盖：claude_api(T1)、真实冒烟含图片 Read 路径(T2)、门面+import+run.sh+README(T3)、codex 回归(T4)、claude E2E(T5)。`--input-format stream-json` base64 优化按规格属可选路径，实现用 Read 方案（T2 Step 2 锁行为）。
- 类型一致：`complete(prompt, on_delta=None, images=None)` 三处同签名；`_build_cmd`/`_parse_line` 定义与测试一致；异常统一 `CodexAPIError`。
- 无占位符：所有步骤含完整代码/命令/预期输出。
