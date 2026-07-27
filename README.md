# Text-to-CAD Agent

用一句话描述你想要的三维物体，系统会**反问几个关键问题**，给出完整方案，然后**现场编写
CAD 建模代码并执行**，最后在网页里用 Three.js 展示，可下载 STL / STEP / GLB / URDF。

物体类型不受限——台灯、齿轮、笔筒、两轴云台都是现场规划、现场写代码生成的，
仓库里没有任何模板库。

```
"做一个桌面台灯"
   → 反问 2~3 个带推荐项的选择题（灯罩形状？高度？底座配重方式？）
   → 出完整方案：参数表 + 建模步骤 + 风险提示
   → 你确认
   → 写 build_model.py → AST 白名单安检 → 执行 → 几何校验
   → 校验不过就把 traceback 回传模型自修（静态件 3 次，可动件 5 次）
   → 网页渲染，进作品轨道
```

**核心设计**：后端不猜用户想要什么。物体类型、要问哪些问题、参数取值、建模步骤
全部由 LLM 产出；后端只负责协议校验、轮次预算、安全检查和执行。

## 快速开始

需要 Python 3.10+（推荐 3.13）和一个 OpenAI 兼容的 LLM 端点。

```bash
git clone <你的仓库地址> && cd text-to-cad-agent
cp .env.example .env       # 填 T2C_UPSTREAM_BASE_URL / API_KEY / MODEL 三项
./run.sh                   # 首次会建 venv 并装依赖，约 3~10 分钟
```

打开 http://localhost:30080/ 。停止用 `./run.sh stop`，状态用 `./run.sh status`。

> **模型选择很关键。** 这个系统要求模型一次写出几百行能跑通的 CAD 代码。
> 实测小模型（<30B）在可动装配件上基本无法通过几何校验。建议用一线推理模型。

部署到服务器、Docker、反向代理子路径、完整环境变量表 → 见 **[DEPLOY.md](DEPLOY.md)**。

## 架构

```text
浏览器（static/，原生 JS + Three.js，无构建步骤）
   │ POST /api/chat {session_id, message, answers[], image?}
FastAPI（server/app.py，:30080）
   ├─ workflow.py   会话状态机：clarifying → plan_review → generating
   ├─ planner.py    规划器：出问题 / 出方案，JSON 协议校验 + 轮次预算
   ├─ generator.py  代码生成：写 build_model.py，AST 白名单 + 校验重试
   ├─ cadkit/       精加工库：选边谓词 / 圆角倒角抽壳 / 标准件 / 装配配合
   └─ validate_model.py → result.json + STL / STEP / GLB / URDF
   │
   └─ llm.py（引擎门面）→ codex_api.py（SSE 流式）
                        → LiteLLM :40061 → 你配置的任意 OpenAI 兼容上游
```

| 路径 | 说明 |
|---|---|
| `server/app.py` | FastAPI 路由、模型文件服务、生成进度直播 |
| `server/workflow.py` | 会话状态机、结构化回答翻译、轮次记账 |
| `server/planner.py` | **提问策略在这**：`SYSTEM_RULES` + 协议校验 + 预算裁剪 |
| `server/generator.py` | **建模质量在这**：`_build_prompt()` + AST 白名单 + 带错修复 |
| `server/cadkit/` | 精加工助手（见下文「让模型不像积木」） |
| `server/llm.py` | 引擎门面，`T2C_ENGINE` 切换后端 |
| `server/codex_api.py` | Responses API 流式客户端（**必须流式**，见下文） |
| `.claude/skills/text-to-cad/references/simplecadapi_guide.md` | SimpleCADAPI 实测速查表，随 prompt 注入 |
| `.claude/skills/text-to-cad/scripts/validate_model.py` | STL / URDF 独立完整性校验器 |
| `server/bench/` | 造型质量回归基准（改前 / 改后对照） |
| `docs/plan-system-design.md` | Plan 系统设计文档 |
| `workspace/<session_id>/` | 运行时数据：`conversation.json` + `objects/<id>/` |

## Plan 系统：哪些问用户，哪些自己定

这是整个系统的核心规则（写在 `planner.py` 的 `SYSTEM_RULES` 里）：

- **问用户**——影响外观 / 尺寸 / 功能形态、无法从原话推断、且各方案有明显取舍的选择。
- **自己定**——壁厚、圆角、齿形系数这类有行业惯例默认值的工程细节，记进
  `assumptions` 透明展示，用户可随时推翻。**"能事后改"是"少问"的前提。**

每个问题固定提供四条路径：

1. 点**推荐项**（恰好一个，带推荐理由，置顶高亮）
2. 点其他选项（2~4 个，都写明关键尺寸）
3. **自己填**（任何模型没想到的做法）
4. **跳过**（等于采用推荐项，并记入 assumptions 保持可追溯）

轮次预算由服务端硬保证：每轮最多 3 题、全会话最多 2 轮。模型超轮次仍提问会被当作
协议违规带错重试；最后仍不听就把问题按推荐值落定、自动收尾——**不信任提示词自觉**。

## cadkit：让模型不像积木

早期版本生成的全是方块圆柱做布尔——25 个真实脚本里 `fillet` / `chamfer` / `shell` /
`sweep` 的调用次数是 **0**。根因不是库不行（SimpleCADAPI 建在 CadQuery/OCC 上，能力
充足），而是随 prompt 注入的速查表主动禁用了圆角/倒角/抽壳，又完全没提扫掠/样条。

`server/cadkit/` 把可靠用法沉淀成受测试的库，模型只负责调用：

```python
part = cadkit.fillet(part, cadkit.all_of(
    cadkit.circles(), cadkit.at_z(10), cadkit.radius_near(6)), 1.5)
part = cadkit.hollow(part, 2.5, cadkit.face_up())
bolt = cadkit.load_part("iso4762_socket_head_cap_screw_m3x12",
                        at=(30, 20, 11), align="top")
cadkit.export_stl(part, "model.stl")
```

同一个电机安装板，改前 / 改后：

| | 面数 | 锐边占比 | TORUS | CONE |
|---|---|---|---|---|
| 改前（纯 primitive） | 3052 | 33.3% | 0 | 0 |
| 改后（cadkit） | 25996 | **6.0%** | 1 | 20 |

### 四个实测踩过的坑（都已在 cadkit 里堵住）

1. **`shell_rsolid` 是永久坏的**，不是「面选择不稳定」。simplecadapi 1.1.2.1 按旧版
   CadQuery 调用 `cq_solid.shell(faces, thickness)`，而 cq 2.8 的 `Shape.shell` 是
   拓扑访问器。`cadkit.hollow()` 走 Workplane 路径重新实现。
2. **`get_edges()` 返回重复边**（立方体 24 条实为 12 条），且 **`get_start_vertex()`
   在圆形边上抛异常**（圆边只有 1 个顶点）。`cadkit.edges()` 去重并只暴露几何量。
3. **谓词污染**：先对竖棱 fillet 之后，同一平面会新增圆弧，只按位置筛会从 1 条变
   5 条，导致 `StdFail_NotDone`。所以谓词必须约束**类型 + 位置 + 尺寸**三元组。
4. **OCC 网格化偶发零面积退化面**，一个就足以判定不水密（加细容差无效）。
   `cadkit.export_stl()` 导出后自动修复。

### 标准件库需要联网

`cadkit.load_part()` 从 `api.step.parts` 拉真实 STEP 模型，缓存在 `.cache/step-parts/`。
仓库里**不含**任何标准件模型文件。降级是三级的，且**可见**：

```
缓存命中 → 在线下载 → 参数化占位几何（同时记一条 assumption 告诉用户）
```

所以断网 / 内网环境也能跑，只是螺栓螺母之类会变成简化的占位几何，用户在参数卡里
能看到降级原因。不想联网就直接 `T2C_STDPARTS=0`。

出站请求有 host 白名单（只允许 `api.step.parts` 和 `media.githubusercontent.com`），
下载的 STEP 会做 sha256 与包围盒合理性校验。

### 回滚开关

```bash
T2C_ALLOW_FINISHING=0   # 退回改前行为（速查表恢复禁令）
T2C_STDPARTS=0          # 标准件全走参数化占位，完全不联网
```

三块能力互不牵连，哪块被基准测出有害就单独关掉。

## 其他功能

**图片输入**：对话框支持发参考图（📎 或直接粘贴，png/jpg/webp）。链路是
PIL 提主色 → 图片本体经 `input_image` 进规划器 → plan 多出 `palette` /
`parts[].color` → 构建后 `colorize.py` 合并进 assembly.json → trimesh 导出带
PBR 基色的 `model.glb`。纯文字会话不产生任何配色字段，行为与无图版完全一致。

**参数调节与重新生成**：模型生成后参数表变成可编辑输入框，另有整体缩放
（×0.5 / ×0.8 / ×1.25 / ×2）。走 `POST /api/rebuild` **跳过澄清与规划，只调一次模型**。
结果存为**新作品**而不是覆盖原件。缩放只作用于长度类参数——6 个螺栓孔缩放 0.5 倍
不会变成 3 个孔（`main.js:NON_SCALABLE`）。

**生成直播**：零件级流式，模型每写完一个零件就渐入到 3D 视图里，配 15 秒静默心跳
（推理型模型可能先思考 5~8 分钟一个字不吐，没有心跳时面板看起来像卡死）。

## 两个必须知道的坑

**1. 模型调用必须走流式。** 很多网关对**非流式**请求有 60~90 秒的固定超时，而推理型
模型思考一次就要 80 秒以上，缓冲式请求几乎必然收到 502。已用对照实验确认：把 prompt
原样保留、只要求输出一行，仍在 94.7 秒 502——**与输出长度无关**。`codex_api.py` 因此
全程走 SSE。

**2. 生成的代码要在本机执行，靠 AST 白名单兜底。** 只准 import
`simplecadapi / trimesh / math / json / cadkit`，`open()` 只能是当前目录的相对路径
字面量。这是让模型自由写代码（从而支持任意物体）的前提。边界细节见文末「安全边界」。

## 测试

```bash
cd server
../.venv/bin/python unit_test.py     # 兜底路径单测：协议违规/预算耗尽/AST 绕过/流式解析
../.venv/bin/python cadkit_test.py   # cadkit 几何单测
../.venv/bin/python e2e_test.py "我想要一个桌面台灯"      # 后端全流程（不经 HTTP）
../.venv/bin/python http_test.py "做一个直齿圆柱齿轮" mixed  # HTTP 层 + 前端契约

# 浏览器测试需要 playwright：
#   ../.venv/bin/pip install playwright && ../.venv/bin/playwright install chromium
../.venv/bin/python ui_test.py "做一个六角笔筒"
../.venv/bin/python ui_full_test.py "做一个六角笔筒"   # 直到模型渲染出来

# 造型质量回归基准
../.venv/bin/python bench/run_bench.py --baseline   # 改前基线
../.venv/bin/python bench/run_bench.py              # 改后对照
```

带 `unit_ / cadkit_ / palette_ / colorize_ / repair_prompt_` 前缀的测试不调模型，
秒级完成；`e2e_ / http_ / ui_full_` 会真实调用 LLM，按你的上游计费。

## 实测数据与已知局限

56 次真实生成的通过率：

| 类型 | 最终成功率 | 一次过 |
|---|---|---|
| 静态单体 | 91% | 66% |
| 静态装配 | 86% | — |
| **可动件（带关节 URDF）** | **27%** | **0%**，平均 4.3 轮 |

**瓶颈非常明确在可动装配件上。** 多连杆可动件的方案动辄 50+ 参数、多个 link，
常见失败是布尔运算报错或销钉脱开成碎块。已针对性改过重试 prompt
（`generator.py`：调试口吻替代生成口吻、报错保留头尾、段错误定向提示、同错熔断），
但这仍是本项目最需要改进的地方。欢迎 PR。

早期单物体验证（每个都是无模板的现场生成）：

| 物体 | 类型 | 澄清轮 | 生成尝试 | 校验结果 |
|---|---|---|---|---|
| 桌面台灯 | 静态 | 2 | 2 | ✓ 水密、单连通体、392761 mm³ |
| 直齿圆柱齿轮 | 静态 | 1 | 1 | ✓ 42×42×10mm，符合齿轮公式 |
| 六角笔筒 | 静态 | 1 | 1 | ✓ 191541 mm³，壁厚/内腔自洽 |
| 带盖六角收纳盒 | 静态·闭合空心 | 1 | 1 | ✓ 188924 mm³，外壳 + 内腔 |
| 六角蜂窝孔散热板 | 静态·阵列图案 | 1 | 2 | ✓ 120×120×3mm，开孔率 45.8% |
| 两轴相机云台 | **可动** | 1 | 5 | ✓ 3 个 link、2 个旋转关节、URDF 完整 |

两个例子值得单独说，因为它们能验证"参数是真算出来的、不是编的"：

**齿轮**：模数 1.0、40 齿，模型算出分度圆 `m×z=40mm`、齿顶圆 `m×(z+2)=42mm`、
齿根圆 `m×(z-2.5)=37.5mm`，全部符合渐开线齿轮标准公式，实际包围盒 42×42×10mm
与设计完全吻合。

**蜂窝板**：对边距 9mm → 边长 `9/√3 = 5.196`、对角距 `2×5.196 = 10.392`、X 向节距
`对边距+筋宽 = 11`、错列偏移 `11/2 = 5.5`、行距 `11×√3/2 = 9.526`——六角错列阵列
的五个几何关系一条不差，还正确避让了四角 M4 安装孔。

## 安全边界

生成的代码在本机执行，因此有两道必须守住的闸门（`unit_test.py` 逐条覆盖）：

1. **AST 白名单**（`generator.py:_code_is_safe`）。注意 `pathlib` **故意不在**白名单
   里——它能让 `Path("/etc/x").write_text(...)` 完全绕开对 `open()` 的路径限制。同理
   禁用 `globals / locals / vars / getattr / setattr / delattr`：它们能用字符串间接拿到
   builtins，而字符串不是 `ast.Attribute` 节点，属性名检查看不到它。dunder 检查覆盖
   属性、裸名和字符串字面量三种形式。
2. **session_id 白名单**（`app.py:SESSION_ID_RE`）。sid 直接参与路径拼接，而
   `Path("workspace") / "/tmp/x"` 会**丢弃左侧**变成 `/tmp/x`，`..` 则能穿出工作区。
   三个接收 sid 的路由都要过 `^[A-Za-z0-9_-]{1,64}$`。

⚠️ **这两道闸门是纵深防御，不是沙箱。** 本项目默认在可信环境下单机运行。若要暴露到
公网或多租户使用，请额外把建模子进程放进容器 / seccomp / 独立低权限用户，
不要只依赖 AST 检查。

## 许可

本项目采用 [Apache License 2.0](LICENSE)。

⚠️ 运行时依赖 **SimpleCADAPI（GPL-2.0）**——它不随本仓库分发，由 pip 从 PyPI 安装，
但建模链路离开它无法工作。若你打算商用或闭源集成，请阅读 [NOTICE](NOTICE) 中的
说明并自行评估，或把该层替换为其底层的 CadQuery（Apache-2.0）。

第三方组件完整清单见 [NOTICE](NOTICE)。
