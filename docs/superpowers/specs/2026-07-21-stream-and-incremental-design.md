# 设计:Codex 输出直播面板 + 增量建模

日期:2026-07-21 · 状态:已实现(自主模式下按 goal 直接推进,用户可事后审阅)

## 背景

两个用户诉求:

1. **过程可见**:生成期间用户只能看到阶段文案("在推演结构…"),看不到 Codex
   实际在输出什么。希望把 Codex 的对话/思考过程以**流式、可折叠**的形式展示,
   内容要"流动"地出现,不能一次性倒出来。
2. **增量建模**:目前每条新需求都从零新建作品。"在小车上放一个水杯"这类请求
   应该在已生成的模型基础上修改,而不是完全重新规划一个新物体。

## 方案 1:Codex 输出直播(流式 + 可折叠)

### 数据通道

- 新模块 `server/live_stream.py`:每会话一份**内存**缓冲(单 uvicorn 进程,够用;
  重启只丢直播视图,不丢任何真实状态)。`start(sid)` 清空、`append(sid, text)`
  线程安全追加、`snapshot(sid, from_)` 返回 `{from, text, len}` 增量切片。
  上限 1MB,超限追加一次截断标记后丢弃。
- `codex_api.py` 增加 contextvar `_stream_sink`:`_stream` 把
  `response.output_text.delta` 与 `response.reasoning_summary_text.delta`
  的增量都喂给 sink。app 层在后台任务里 `set_stream_sink(...)`,
  contextvar 沿 `asyncio.to_thread` 自动传播,**planner/generator 不用改签名**。
- `app.py::_run_round._job`:开锁后 `live_stream.start(sid)` + 设置 sink;
  `push_event` 收到 `planner:request` / `codex:request` 时向缓冲追加分节标题
  (带第 N 次计数),让面板内容天然分段。
- `GET /api/progress/{sid}?stream_from=N`:响应新增 `stream` 字段。
  前端本来就在 1.5s 轮询该端点,零新增请求。

### 前端

- 每轮开始时在对话流里插入一个 `stream-block`:头部"Codex 实时输出"可点击
  折叠/展开(生成中默认展开,轮次结束自动折叠但保留可回看),主体为等宽小字
  `<pre>`,固定高度内滚动。
- 轮询拿到增量后进**打字机队列**,rAF 按帧吐字(积压越多吐得越快,保证追得上),
  实现"流动"观感;贴底时自动滚动,用户上翻则不打扰。
- 服务端返回的 `from` 小于本地偏移(服务重启/新轮)时重置面板。

## 方案 2:增量建模(revise 模式)

### 协议

Planner 输出新增顶层字段 `mode: "new" | "revise"`(仅在提示词里给了
"已有作品上下文"时要求输出;无上下文时缺省为 new)。

### 流程

1. `workflow.process_turn` 开新作品时,取会话里**最近一个 status=ok 的作品**作
   base,把 `{object_id, label, summary, parameters, parts}` 存到新作品的
   `base` 字段,并传给 `planner.plan_turn(history, rounds_used, base=...)`。
2. 提示词里的增量规则:若新输入是对旧作品的修改/增补 → `mode=revise`,方案必须
   是**完整的新方案**(保留部分 + 新增部分),参数沿用原参数名数值、零件 id 不变;
   若是独立新物体 → `mode=new`,忽略旧上下文。
3. `_record_planner` 记录 `item["mode"]`,revise 时设 `derived_from`。
4. `_do_generate`:revise 作品把 base 作品**已验证通过**的
   `.last_good/build_model.py`(退而求其次 `build_model.py`)放进
   `spec["base_code"]`。
5. `generator._build_prompt`:有 `base_code` 时注入"增量修改模式"小节——
   保留原结构/参数/零件 id,只改需求变化的部分,输出完整可运行代码。

修复重试循环不变:`previous_code` 是上一次尝试的代码,`base_code` 始终是
基准参考,两者并存。

### 不做的事(YAGNI)

- 不做几何级增量(直接改 STEP/网格):代码级增量已满足"保留原有结构"的语义,
  且能过全部现有校验。
- 不做跨会话引用、不做多 base 合并。
- 前端不加新交互:revise 生成的是新作品,历史轨道已有展示。

## 测试

`server/feature_test.py`(新):
- live_stream 追加/切片/截断/线程安全冒烟;
- codex_api:伪 SSE 流验证 reasoning+text delta 都进 sink;
- planner:mode 字段校验(合法值/缺省);
- workflow:mock planner+generator,验证 revise 路径带 base_code、new 路径不带;
- app:/api/progress 的 stream 切片语义。
