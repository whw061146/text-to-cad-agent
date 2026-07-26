# Claude 生成引擎（双引擎后端）— 设计文档

日期：2026-07-22 ｜ 状态：已批准

## 目标

保留现有 Codex Plan 结构（planner/generator/workflow/校验重试全部不动），
新增 Claude（`claude` CLI 无头模式，`claude-opus-4-8`）作为后端 LLM 引擎，
环境变量一键切换，默认 Claude。规划（澄清/方案）与建模代码生成两段都走新引擎。

## 前置事实（已实测）

- `claude` 是 Claude Code CLI v2.1.217，
  已登录；`Claude Code CLI -p "..." --model claude-opus-4-8` 正常返回。
- `--output-format stream-json --include-partial-messages --verbose` 输出逐行 JSON：
  `stream_event`（内嵌 anthropic API 事件，`content_block_delta`/`text_delta` 为增量文本）、
  末尾 `result`（`subtype: "success"`，`result` 字段为最终文本）。
- `--bare` 会把认证限死到 ANTHROPIC_API_KEY → "Not logged in"，**不能用**；
  代价是每次会话加载全局 CLAUDE.md 与 SessionStart hooks（实测仅增加少量启动延迟）。
- 可用旗标：`--disallowedTools` / `--allowedTools` / `--effort` / `--json-schema` /
  `--max-budget-usd`；prompt 可走 stdin。

## 组件设计

### 1. `server/llm.py` — 引擎门面（planner/generator 唯一入口）

```python
ENGINE = os.environ.get("T2C_ENGINE", "claude")   # claude | codex

async def complete(prompt, on_delta=None, images=None) -> str:
    if ENGINE == "codex":
        return await codex_api.complete(prompt, on_delta, images)
    return await claude_api.complete(prompt, on_delta, images)
```

- `planner.py` 与 `generator.py` 的 `from codex_api import complete` 改为
  `from llm import complete`（异常类仍从 codex_api 导入，见下）。
- 直播 sink（`codex_api.set_stream_sink`，contextvar）保持现状，两个引擎共用：
  `claude_api` 直接调用 `codex_api._emit` 上报增量。

### 2. `server/claude_api.py` — Claude Code CLI 客户端

- 子进程：`<T2C_CLAUDE_BIN> -p --model <T2C_CLAUDE_MODEL>
  --output-format stream-json --include-partial-messages --verbose
  --disallowedTools <全部工具>`；prompt 从 stdin 写入；cwd 固定到
  `workspace/.claude-engine/`（空目录，避免捡起项目 CLAUDE.md）。
- 逐行解析 stdout JSON：
  - `type == "stream_event"` 且 `event.type == "content_block_delta"` 且
    `delta.type == "text_delta"` → 追加增量、`_emit` + `on_delta`；
  - `type == "result"`：`subtype == "success"` 取 `result` 为权威文本
    （与增量拼接比长度，取更完整的一方——同 codex_api 的防漏策略）；
    其它 subtype 抛错。
  - 进程非零退出 / 超时（默认 600s，`T2C_CLAUDE_TIMEOUT`）/ stdout 里出现
    "Not logged in" → 抛 `codex_api.CodexAPIError`（复用现有异常类型，
    planner/generator 的带错重试与降级路径零改动）。
- 图片（`images` 为 data URL 列表）：写入临时文件后在 prompt 前部追加一段
  "请先用 Read 工具查看参考图片：<绝对路径>"，并把 `--disallowedTools` 改为
  `--allowedTools Read` + `--add-dir <附件目录>`。实现时先验证
  `--input-format stream-json` 是否支持 base64 image 块，支持则优先改用
  （无需开任何工具）；两条路径二选一，以实测为准，测试锁行为不锁路径。
- 阻塞 IO 放 `asyncio.to_thread`（与 codex_api 同模式）。

### 3. 配置与运维

- `T2C_ENGINE`（默认 `claude`）、`T2C_CLAUDE_BIN`
  （默认 `claude`）、
  `T2C_CLAUDE_MODEL`（默认 `claude-opus-4-8`）、`T2C_CLAUDE_TIMEOUT`（默认 600）。
- `run.sh` 启动时打印当前引擎；`T2C_ENGINE=codex ./run.sh` 即回切。
- README 更新引擎说明。

## 错误处理

| 场景 | 行为 |
|------|------|
| Claude Code CLI 未登录 | 抛 CodexAPIError，前端显示轮次失败原因 |
| CLI 超时/崩溃 | 同上；planner 3 次带错重试仍适用 |
| stream-json 里无 result | 用增量拼接文本兜底；两者皆空才抛错 |
| T2C_ENGINE=codex | 走原路径，行为与今天完全一致 |

## 测试

1. `server/claude_api_test.py`（不调模型）：命令行构造（含图片路径分支）、
   流式行解析（构造 stream_event/result 行）、错误行为（非零退出→CodexAPIError）。
2. 真实冒烟：`claude_api.complete("只回复：正常")` 返回含"正常"。
3. `T2C_ENGINE=claude` 真实 E2E：无图全流程 + 带图全流程（复用现有 E2E 脚本）。
4. `T2C_ENGINE=codex` 回归：unit_test.py + 一次无图 E2E，确认原路径不变。

## 非目标

- 不做每轮动态切换引擎的 UI（env 级切换够用）
- 不迁移 LiteLLM/网关配置（Codex 路径原样保留）
- 不做两引擎结果对比评测（后续 bench 的事）
