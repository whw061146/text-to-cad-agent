# Plan 系统设计：把 Codex 当作规划 API 从第一轮开始工作

> **状态：已实现并通过端到端验证（2026-07-19）。**
> 实现落在 `server/planner.py`、`server/generator.py`、`server/workflow.py`，
> 实测结论与偏离设计之处记在文末「§9 实现记录」。

## 1. 现状问题

当前 `workflow.py` 是一个硬编码的选择式状态机：

| 环节 | 现状 | 问题 |
|---|---|---|
| 物体识别 | `_kind()` 关键词匹配（"小车"/"机械臂"） | 只认识两种物体，其余全部落到小车 |
| 第 1 轮追问 | `_spec()` 硬编码问题和三个固定选项 | 与用户实际需求无关，缺什么参数不是分析出来的 |
| 第 2 轮方案 | `_plan()` 固定五步文案 | 不是真计划，只是模板文案填参数 |
| 用户选择解析 | `_apply_choice()` 字符串包含匹配 | 用户自由表述会静默落到默认值 |
| Codex 调用 | 确认后仅做一行"设计审查" | Codex 不参与任何决策，纯装饰 |

## 2. 目标架构

Codex 从**第一轮**就作为规划器（Planner）被调用，后端退化为：
协议校验 + 轮次预算控制 + 会话状态存储 + 受控执行。

```text
用户消息
  │
  ▼
FastAPI /api/chat
  │  组装：会话历史 + 当前 plan 状态 + 用户结构化回答
  ▼
Codex Planner（Responses API，强制 JSON 输出）
  │  返回：clarify 问题（含选项/推荐/自定义/跳过） 或 完整 plan
  ▼
后端协议层：JSON 校验（失败重试≤2）、轮次预算裁剪、状态落盘
  │
  ▼
前端：选项卡片 + 自定义输入框 + 跳过按钮
  │  用户点选 → 回传结构化答案（不再是自由文本关键词匹配）
  ▼
plan 确认后 → Codex 生成/填充 build_model.py → AST 安全检查 → 执行 → 校验
```

## 3. 核心协议：Planner 的 JSON 输出 Schema

Planner 每轮必须返回且仅返回如下 JSON（这是整个系统的契约）：

```jsonc
{
  "phase": "clarifying" | "plan_ready",

  // 对需求的当前理解，展示给用户，让用户能纠错
  "understanding": "一段简短中文：我理解你要做一个……",

  // phase == "clarifying" 时非空，本轮要问的问题（≤3 个）
  "questions": [
    {
      "id": "wheel_size",                  // 稳定 id，回答按 id 回传
      "question": "轮子直径选多大？",
      "why": "轮径决定越障能力和整车比例",   // 展示给用户：为什么值得问
      "importance": "critical" | "optional",
      "options": [
        {
          "id": "opt_60",
          "label": "60mm（推荐）",
          "detail": "与 150mm 车身比例均衡，通过性和稳定性折中",
          "recommended": true,             // 每题恰好一个 recommended
          "reason": "为什么推荐它"
        },
        { "id": "opt_45", "label": "45mm", "detail": "紧凑桌面款", "recommended": false }
      ],
      "allow_custom": true,                // 前端渲染自定义输入框
      "custom_hint": "直接填毫米数，例如 55",
      "allow_skip": true,                  // 前端渲染跳过按钮
      "skip_behavior": "use_recommended"   // 跳过 = 采用推荐项并记入 assumptions
    }
  ],

  // 模型自己拍板、不值得问用户的决定（透明化，用户可随时推翻）
  "assumptions": [
    { "topic": "壁厚", "decision": "3mm", "reason": "打印强度与重量折中", "revisable": true }
  ],

  // phase == "plan_ready" 时非空
  "plan": {
    "summary": "一句话方案总结",
    "parameters": { "length_mm": 150, "wheel_diameter_mm": 60 },   // 全部最终参数
    "steps": ["建模底盘…", "装配 URDF…", "校验…"],                  // 真实执行步骤
    "risks": ["细杆件可能不水密，失败后自动加粗重试"],
    "confirm_options": [
      { "id": "confirm", "label": "确认，开始生成", "recommended": true },
      { "id": "revise",  "label": "我要调整某个参数" }
    ]
  }
}
```

### 用户回答的回传格式（前端 → 后端 → 拼进下一轮 prompt）

```jsonc
{
  "answers": [
    { "question_id": "wheel_size", "type": "option", "option_id": "opt_60" },
    { "question_id": "color",      "type": "custom", "text": "哑光军绿色" },
    { "question_id": "battery",    "type": "skip" }
  ],
  "free_text": "另外我希望它看起来更硬朗一点"   // 可选，自由补充永远保留
}
```

自由文本输入（用户不点选项直接打字）不再做关键词匹配——原样交给 Planner，
由模型判断它回答了哪个问题、是否引出新问题。

## 4. 关键设计决策：哪些该问用户、思考到什么程度

这段规则直接写进 Planner 的 system prompt，是整个系统的灵魂：

**该问用户的（进 questions）：**
1. 影响外观、尺寸、功能形态，且无法从需求文本合理推断的选择；
2. 多个方案各有明显取舍、没有客观最优解的选择（大轮越野 vs 紧凑桌面）；
3. 生成成本高、错了要整体重来的选择。

**不该问用户的（进 assumptions，模型自己定）：**
1. 纯工程实现细节：壁厚、网格分辨率、关节限位、圆角半径；
2. 有行业惯例默认值的参数；
3. 用户需求里已经隐含答案的（说了"桌面摆件"就别问要不要 1 米高）。

**思考深度的预算控制（防止无限追问）：**
- 每轮最多 3 个问题，critical 排前面；
- 全会话最多 2 轮澄清（后端硬性裁剪：超预算时强制 `phase=plan_ready`，
  未答问题按 recommended 处理并写入 assumptions）；
- 问题总量装不下时，optional 的问题降级为 assumption 展示，
  用户在方案确认页仍可点开修改——**"能事后改"是"少问"的前提**。

**每个问题的固定三件套（你的核心需求）：**
- 2–4 个具体选项，其中**恰好一个** `recommended: true` 并附推荐理由；
- `allow_custom`: 用户可自己填（前端始终渲染输入框）；
- `allow_skip`: 跳过 = 采用推荐项，并作为 assumption 记录，保持可追溯。

## 5. 服务端改造

### 5.1 新文件 `server/planner.py`

```python
async def plan_turn(history: list[dict], answers: dict | None) -> dict:
    """调 Codex，返回校验过的 planner JSON。"""
    prompt = build_planner_prompt(history, answers)   # system 规则 + 会话历史 + 结构化回答
    for attempt in range(3):
        raw = await codex_api.complete(prompt)
        try:
            data = extract_json(raw)                  # 剥 ```json 围栏后 json.loads
            validate_planner_schema(data)             # jsonschema 校验
            return enforce_budget(data, history)      # 轮次/问题数硬裁剪
        except (ValueError, ValidationError) as exc:
            prompt = prompt + f"\n\n上次输出不合法：{exc}。只输出符合 schema 的 JSON。"
    # 三次都失败：降级为单个通用问题，而不是 500
    return degraded_generic_question()
```

要点：
- **校验-重试-降级**三层兜底，取代现在的"Codex 失败就假装成功"；
- `enforce_budget` 在服务端硬性保证轮次上限，不信任模型自觉；
- 会话历史全量存 `conversation.json`（现有文件，扩展结构），每轮全量带给 Codex——
  Responses API 无状态，上下文由我们自己管理。

### 5.2 `workflow.py` 状态机简化

原来的五个分支状态换成三个，判断依据全部来自 Planner 输出而非关键词：

```text
clarifying   —— planner.phase == "clarifying"，渲染问题
plan_review  —— planner.phase == "plan_ready"，渲染方案 + confirm_options
generating   —— 用户点了 confirm → 进入生成（复用现有 _generate/校验/重试链路）
```

`_kind()`、`_spec()`、`_apply_choice()`、`_plan()` 全部删除。
物体类型、参数、计划步骤都由 Planner 的 JSON 给出。

### 5.3 生成阶段（第二个 Codex 角色）

plan 确认后，`parameters` 不再走字符串替换模板，而是让 Codex 以
"CAD 代码生成器"角色输出 `build_model.py`（prompt 里附
`simplecadapi_guide.md` 速查表 + plan JSON）。保留现有的安全与质量闸门：
- `_code_is_safe()` AST 白名单检查（已有，直接复用）；
- 执行失败 → 把报错回传 Codex 修复，≤3 次（README 里承诺过但现在没实现）；
- 全部失败 → 如果物体恰好是小车/机械臂，`templates/` 降级兜底，否则如实报错。

> **实现时的偏离（见 §9）**：最终**没有保留模板兜底**。理由是模板只覆盖小车和
> 机械臂两种物体，而系统的卖点恰恰是不限物体类型；对一个台灯请求回退成小车
> 毫无意义。失败时如实报告校验问题，比给一个用户没要的东西更好。
> `server/templates/` 因此成为死代码，可以删除。

### 5.4 API 变化

`POST /api/chat` 请求体增加可选字段：

```jsonc
{ "session_id": "...", "message": "自由文本，可为空",
  "answers": [ /* 结构化回答，见 §3 */ ] }
```

响应体把 `spec` 换成 planner JSON 原样透传（`questions`/`assumptions`/`plan`），
前端不再解析文本。

## 6. 前端改造（static/main.js）

- 每个 question 渲染为一组**选项卡片**：recommended 的卡片置顶、高亮并带"推荐"角标 + 理由；
- 卡片组下方固定两个元素：**自定义输入框**（placeholder 用 `custom_hint`）和
  **"跳过，采用推荐"按钮**；
- 多个问题一屏展示，逐题作答后一次性提交（减少往返）；
- `assumptions` 折叠展示为"已为你决定的细节"，每条带"修改"入口
  （点击即把该 topic 变成一个 custom 回答回传）；
- plan_review 页展示 summary/parameters/steps/risks + confirm_options，
  参数表每行可点击修改。

## 7. 分阶段落地

1. **阶段一（协议打通）**：新增 `planner.py` + schema 校验 + 改 `process_turn`
   接入 Planner，前端先用最简渲染（选项按钮 + 输入框 + 跳过）。模板生成链路不动。
2. **阶段二（生成升级）**：Codex 直写 `build_model.py`，接入报错修复循环，
   模板降级为兜底。
3. **阶段三（体验）**：assumptions 可视化编辑、参数表点改、失败原因展示。

## 8. 风险与对策

| 风险 | 对策 |
|---|---|
| 网关不支持 JSON mode，模型输出夹杂闲聊 | 围栏抽取 + jsonschema + 带错重试 ≤2 + 降级问题 |
| 模型追问上瘾，轮次失控 | 服务端 `enforce_budget` 硬裁剪，超限强制 plan_ready |
| 自由生成代码不安全 | 现有 AST 白名单 `_code_is_safe` + 子进程超时（已有）——**实测原白名单有 5 条可绕过路径，见 §9.3** |
| 生成代码质量不如模板 | 报错回传修复 ≤3 次；小车/机械臂保留模板兜底 |
| Codex/LiteLLM 整体不可用 | clarify 阶段降级为通用问题；生成阶段命中模板则兜底，否则如实报"服务不可用" |

---

## 9. 实现记录（2026-07-19）

设计基本按原样落地，以下是实现中发现的、原设计没预料到的问题。

### 9.1 传输层：模型调用必须走流式

原设计假定沿用现有的非流式 `codex_api.complete`。实际上代码生成阶段**必然 502**。

排查过程值得记下来，因为直觉是错的：

- 现象：规划阶段（输出短）全部 200，生成阶段连续 3 次 502。
- 排除中间层：`logs/litellm.log` 里全是 200，没有一条 502 —— 问题在 LiteLLM 上游。
- 直觉假设"输出太长"。**对照实验 A**：同一个 4147 字符 prompt，只在结尾追加
  "只输出一行 print(1)" —— **仍在 94.7 秒 502**。假设被证伪：这是个推理模型，
  思考时间与最终输出长度无关，真正的变量是**请求总耗时**。
- **对照实验 B**：同一 prompt 改 `stream=true` —— 成功，720 个事件，
  首字节 79.1 秒，总计 90.3 秒。

结论：网关对非流式请求有约 90 秒固定超时。`codex_api.py` 因此全程走 SSE。
附带收益是 `on_delta` 让后端能实时上报"模型正在输出"。

### 9.2 校验器的多组件报错路径是坏的（已修）

`validate_model.py` 里 `p.bounds.tolist()` 返回的是**嵌套列表**
（`[[xmin,ymin,zmin],[xmax,ymax,zmax]]`），对它逐项 `float()` 必然 TypeError。
这段代码只在「组件数 > 1」时才执行，所以以前只做单体模型时从未触发。

后果比崩溃本身严重：模型真的散成几块时，校验器崩在**生成错误消息的代码上**，
回传给 Codex 的是无意义的 `无法解析: float()...`，于是它三次重试都不知道
真正的问题是什么。修复后改为逐组件报告 min/max/尺寸，生成端能直接看出
哪一块浮空、离主体多远。

**教训：错误路径本身也要被测到。** 一个只在失败时执行的分支，如果它自己有 bug，
会把所有下游诊断能力一起废掉。

### 9.3 安全：AST 白名单原设计不够

原设计的 `_code_is_safe` 有五条实测可绕过的路径：

| 绕过手法 | 原因 |
|---|---|
| `pathlib.Path("/etc/x").write_text(...)` | pathlib 在白名单里，完全绕开对 `open()` 的路径限制 |
| `globals()["__builtins__"]["eval"](...)` | `globals` 不在禁用名单；`"__builtins__"` 是字符串常量，不是属性访问 |
| `getattr(x, "__class__")` | 属性名写成字符串后，`ast.Attribute` 的 dunder 检查看不到 |
| `open(file="/etc/x", mode="w")` | 路径检查被 `and node.args` 短路，关键字参数形式直接跳过 |
| `__builtins__` 裸名引用 | 只检查了 `ast.Attribute`，没检查 `ast.Name` |

修复：pathlib 移出白名单（文件读写一律走 `open()`）；禁用名单加上
`globals/locals/vars/getattr/setattr/delattr`；dunder 检查覆盖
`ast.Name` 和字符串字面量；`open()` 的关键字参数形式一并校验。
`unit_test.py` 里每条都有对应用例。

### 9.4 sid 直接参与路径拼接（已修）

`WORKSPACE / sid` 中 `sid="/tmp/evil"` 会让 pathlib **丢弃左侧**变成 `/tmp/evil`，
`".."` 则能穿出工作区。三个接收 sid 的路由现在都过
`^[A-Za-z0-9_-]{1,64}$` 白名单。`session_locks` 同时加了 LRU 上界——
在 sid 可任意指定的前提下，无界字典是个内存放大器。

### 9.5 「确认」判定不能用子串匹配（已修）

原实现 `any(w in message for w in ("确认","开始","可以",...))` 会把
**「底座可以再大一点」判成确认**，直接丢掉用户的修改意见跑几分钟建模，
生成完还会被当成新需求换作品——用户再也改不回那个方案。改为整句匹配。

### 9.6 修订轮必须计入轮次预算（已修）

`plan_review → 我要调整 → plan_review` 这条路原本不累加 `rounds_used`，
于是可以无限来回，`must_finish` 永不触发，「全会话最多 2 轮」在这条路径上失效。

### 9.7 实测结果与已知局限

| 物体 | 类型 | 澄清轮 | 生成尝试 | 结果 |
|---|---|---|---|---|
| 桌面台灯 | 静态 | 2 | 2 | ✓ 水密、单连通体、392761 mm³ |
| 直齿圆柱齿轮 | 静态 | 1 | 1 | ✓ 42×42×10mm，符合 `m×(z+2)` 齿顶圆公式 |
| 六角笔筒 | 静态 | 1 | 1 | ✓ 191541 mm³，壁厚/内腔自洽 |
| 带盖六角收纳盒 | 静态·闭合空心 | 1 | 1 | ✓ 188924 mm³ —— 暴露了 §9.8 的内腔误判 |
| 六角蜂窝孔散热板 | 静态·**阵列图案** | 1 | 2 | ✓ 120×120×3mm，开孔率 45.8%，阵列几何全对 |
| 两轴相机云台 | **可动** | 1 | 5 | ✓ 3 个 link、2 个旋转关节、URDF 引用完整 |

蜂窝板是专门为「阵列图案」这条路径补的测试（前面几个都是整体形状）。它验证了两件
原来没覆盖到的事：一是模型能正确处理**特征阵列**（错列六角孔 + 避让四角安装孔），
二是参数确实是按几何关系算出来的而不是编的——对边距 9mm 推出边长 `9/√3=5.196`、
X 节距 `9+2=11`、错列偏移 `11/2=5.5`、行距 `11×√3/2=9.526`，五个关系全部吻合。
代价是布尔运算量大：120×120mm 上百个孔，单次构建耗时明显高于其他物体（总 520s）。

**可动装配件确实更难，但能做出来。** 云台方案有 51 个参数、3 个 link；3 次预算
时失败（两次消耗在 SimpleCADAPI 布尔报错上，第三次俯仰轴销钉脱开成碎块），
把可动模型的预算提到 5 次（`T2C_MAX_REPAIR_ARTICULATED`）并在 prompt 里补上
「合并预览需要桥接实体」后，第 5 次通过。静态单体基本 1~2 次就过。

### 9.8 「单连通体」这条规则误杀了所有闭合空心体（已修）

带盖收纳盒连续三次被判「存在 2 个互不相连的组件」。查下来是**校验规则本身错了**：

- 整体水密 ✓，总体积 188924.3 mm³
- 组件 1 体积 **+579747.2**（外壳），组件 2 体积 **−390823.0**（法线朝内）
- 组件 2 完全被组件 1 包住，且 `579747.2 − 390823.0 = 188924.2` **正好等于总体积**

这是一个合法的闭合空心容器：内腔表面在拓扑上是独立的面连通块，
`trimesh.split()` 就把它算成第二个「组件」。笔筒之所以一直没触发，
只是因为它顶部开口，内外表面在边缘连成一片。

修复：内腔判定要**同时**满足「体积为负」和「被某个实体包住」。只看体积符号不够——
网格不水密时体积符号本就不可靠，一块碰巧算出负体积的游离碎片会被误当成内腔放行。
形状正常的游离零件法线朝外、体积为正，走不到这一步就被算进实体报出来了。

**教训与 §9.2 是同一个：** 这条规则写的时候只想着「零件散落在空间里」这一种失败，
没想过「合法的内部空腔」长得一模一样。判定规则本身也需要用真实的反例去检验，
而不只是测它能不能抓住你设想的那种错误。
