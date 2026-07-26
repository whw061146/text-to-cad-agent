# 零件级装配与装配过程展示 —— 设计文档

日期：2026-07-20　｜　目标：装配件表示层
决策来源：与用户的 brainstorming 对话（三个已拍板的选择见下）

## 已拍板的三个决策

| 议题 | 选择 | 放弃的选项 |
|---|---|---|
| 组装粒度 | **真零件级**：多个命名零件 + 配合关系 + 装配顺序 | 视觉爆炸图（假）、仅顺序方向 |
| 结构决策层 | **planner 先出 BOM**，用户可在 plan_review 修改 | generator 自由发挥、先 gen 后 planner |
| mate 深度 | **声明 + 服务端校验，不求解** | 真求解变换（>2 周）、只记方向 |

补充默认（用户已同意）：
- **装配路径可选**：planner 判定需要多零件时才走，简单件继续走单体路径，已有跑批不受影响
- **质量线本周只补 last-good 快照**（D6 的保险部分），D5 的 quality 块并入装配校验，精修轮推后

## 背景与约束

现状：所有 `build_model.py` 最终产出**一个布尔融合后的单体**：

```python
cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")
```

系统内部没有"零件"概念。前端有 URDFLoader + 关节动画，但那条路服务于 morph-codesign 的机器人，CAD 路产出单体。

硬约束：
- 7 天工期
- 不能打崩现有 6 个 acceptance case（其中 `pulley_bracket` 本就在失败）
- 单次 Codex 调用，不显著拉长生成时间（现在 44–444 秒）

## 架构：cadkit 注册式

生成代码在建模过程中主动登记零件与配合，而不是末尾凑一个字典：

```python
base = scad.make_box_rsolid(...)
cadkit.part("base", base, desc="底板")

arm_l = scad.make_box_rsolid(...)
cadkit.part("arm_l", arm_l)
cadkit.mate("arm_l", "base", "on_face", normal=(0, 0, 1))

bearing = cadkit.load_part("608")
cadkit.part("bearing", bearing)
cadkit.mate("bearing", "arm_l", "coaxial", axis=(0, 1, 0))

cadkit.export_assembly()
```

选注册式而非末尾声明的理由：
1. 与既有 cadkit 模式一致（`export_stl` / `load_part` / `fillet`），模型学习成本为零
2. **漏报是静默失败**——末尾凑字典时模型可能建了 5 个中间体只报 3 个，且无法在建模途中发现
3. `mate()` 调用即刻回测，失败信息能直接进重试 prompt，复用 `fillet` 那套降级/warning 机制

**assembly.json 的 schema 按"逐件生成"的最终形态定**，这样后续从注册式演进到 BOM 驱动逐件生成时，前端与校验器无需改动。

## 组件划分

| 文件 | 职责 | 状态 |
|---|---|---|
| `server/cadkit/assembly.py` | 注册表、mate 校验、装配导出 | 新增 |
| `server/cadkit/__init__.py` | 导出 `part/mate/export_assembly` | 改 |
| `server/generator.py` | 装配段 prompt、targets 加 assembly.json、last-good 快照 | 改 |
| `server/planner.py` | plan schema 加 `parts`/`mates` | 改 |
| `validate_model.py` | `--assembly` 模式：放宽单连通体，逐件校验 | 改 |
| `static/main.js` | 装配过程回放 | 改 |

### assembly.json schema（`t2c-assembly/1`）

```json
{
  "schema": "t2c-assembly/1",
  "units": "mm",
  "parts": [
    {"id": "base", "desc": "底板", "mesh": "parts/base.stl",
     "volume_mm3": 27440.0, "bbox_min": [...], "bbox_max": [...],
     "source": "modeled"}
  ],
  "mates": [
    {"a": "arm_l", "b": "base", "type": "on_face", "normal": [0,0,1],
     "verified": true, "deviation_mm": 0.02}
  ],
  "order": ["base", "arm_l", "arm_r", "bearing"],
  "insert_dir": {"arm_l": [0,0,-1]},
  "checks": {"interference": [], "ok": true}
}
```

`source` 取 `modeled` 或 `standard:<part_id>`，后者由 `load_part` 自动标注。

### mate 类型与校验判据

| type | 声明参数 | 校验方式 | 通过判据 |
|---|---|---|---|
| `coaxial` | `axis` | 两侧取轴向≈axis 的柱面，比较轴线间距 | < `tol_mm`（默认 0.5） |
| `on_face` | `normal` | 两侧取法向≈normal 的平面，比较沿法向间距 | \|gap\| < `tol_mm` |
| `touch` | 无 | 两实体最小距离 | < `tol_mm` |

**所有类型先过一道包围盒邻近性预筛**（实现时补充）。单一方向的投影距离会放行
横向离题的零件：实测把一个圆柱放在 (100,100,0)、与 z=0 的底板声明
`on_face(normal=(0,0,1))`，沿法向距离恰好是 0，会被判"贴合成立"。要求包围盒
在三轴上都相邻，才能挡住这类"数值上贴合、空间上离题"。

**校验失败不抛异常**，只记 `verified: false` + `deviation_mm` 并 `warn()`。理由同 `fillet`：装配声明不准确不该烧掉一次重试预算，但要可见、要能进反馈。

干涉检查：对所有零件两两做 bbox 预筛，相交的再算布尔交体积。交体积 > `max(1 mm³, 0.1% × 较小件体积)` 记为干涉。标准件按设计要沉入主体 0.5–1mm，故阈值不能取 0。

**过盈配合与真碰撞要分开**（实现时补充）。只看体积会把压装误判成干涉：608 轴承压进
座孔，沿整圈接触面重叠 0.15mm，体积就有 71 mm³——那是设计意图，不是装不进去。
判据改用重叠的**深度**（交集包围盒的最小边）：< 0.5mm 记为 `kind: "fit"`（列入
`checks.press_fits`，不算问题），否则记为 `kind: "collision"`（列入
`checks.interference`，是硬问题）。

### 装配顺序推导

`order` 不由模型声明，服务端推导：
1. 以 mates 建有向图（`a` 依赖 `b`，即 b 先装）
2. 拓扑排序；同层按 bbox `z_min` 升序（从下往上装，符合重力直觉）
3. 有环时（模型声明矛盾）退化为纯 z_min 排序并 `warn`

`insert_dir` 由 mate 推导：`coaxial` 沿 `axis`、`on_face` 沿 `normal` 反向，缺省 `[0,0,-1]`（从上方落下）。

### 整体预览不能用布尔并集（实现时的关键修正）

原计划让 `export_assembly()` 把各零件 union 成 `model.stl`。**这条路走不通**：
`simplecadapi.union_rsolid` 对分离实体直接抛 `ValueError`（"输入的两个实体
完全没有接触，是分离的"），而真实装配体的零件恰恰是接触而非相交的。

改为：
- `model.stl` —— trimesh 层拼接各零件网格（`trimesh.util.concatenate`）
- `model.step` —— OCC `Compound.makeCompound`

两者都容得下分离实体。这也解释了为什么校验侧必须放宽单连通体判据。

## 数据流

```
planner ──plan{parts,mates}──> generator ──prompt──> Codex
                                                       │ build_model.py
                                                       ↓
                        cadkit 注册表 ← part()/mate() 逐条登记 + 即时回测
                                                       │ export_assembly()
                                                       ↓
              parts/*.stl + assembly.json + model.stl + model.step
                                                       │
                        validate_model.py --assembly assembly.json
                                                       ↓
                        前端读 assembly.json → 按 order 回放
```

## 错误处理

分三层，**装配能力永远不能让整次生成失败**（与 `fillet` 同原则）：

1. **mate 校验失败** → `verified: false` + warn，继续导出。反馈进下一轮 prompt。
2. **`export_assembly()` 内部异常** → 捕获后退化为单体导出（照常写 model.stl/step，不写 assembly.json），生成视作成功。装配展示降级为静态预览。
3. **零件本身几何非法**（不水密/零体积）→ 这是硬失败，走既有重试路径。

### 单连通体判据必须放宽

现有 `validate_model.py` 把 `components > 1` 判为硬失败。**真实装配体 union 后本就是多个连通块**（零件之间是接触而非相交）。

处理：`validate_model.py` 新增 `--assembly <path>`。给出时：
- `model.stl` 的多连通体**不再是失败**，但记录 `components` 供参考
- 改为**逐件校验** `parts/*.stl`：每件必须水密、体积为正
- 零件数与 assembly.json 声明不符 → 失败

不给 `--assembly` 时行为完全不变，既有跑批零影响。

### last-good 快照（质量线 D6 的保险部分）

硬校验一通过就快照 `model.stl`/`model.step`/`parts/`/`assembly.json`。后续轮次失败时回滚到快照。保证"改完的成功率不可能低于改前"在工程上成立，而不只是期望。

## 前端：装配过程回放

`static/main.js` 新增：检测到 `assembly.json` 时，按 `order` 逐件加载 `parts/*.stl`，每件沿 `insert_dir` 反方向偏移一段距离淡入并滑到位。

- 进度滑块（0–100%）控制装配完成度，可手动拖拽
- 播放/暂停/重置
- 零件列表：hover 高亮对应零件，显示 `desc` 与体积
- mate 校验失败的零件用告警色标出（把校验结果**可视化**，而不是只写在 JSON 里）

复用既有 `makePartMaterial(i)` 给每件不同颜色，`fitCameraTo` 定位相机。

## 测试

| 层 | 内容 |
|---|---|
| 单元 | `assembly.py` 的拓扑排序（含成环退化）、mate 三种类型的通过/失败样例、干涉阈值边界 |
| 集成 | 构造一个两件装配（底板 + 立柱，`on_face`），跑 `export_assembly()` 验证 JSON 结构与 STL 产出 |
| 回归 | 既有 6 个 acceptance case 不带 `--assembly` 跑一遍，结果须与改前一致 |
| 端到端 | 至少一个真实需求（轴承座）走完整 planner→generator→装配导出→前端渲染 |

**交付判据**：端到端 case 产出的 `assembly.json` 中 `parts` ≥ 3、至少一条 mate `verified: true`，且前端能回放装配过程并截图。

### 实测结果（2026-07-20）

用轴承座（9 零件：底板 + 左右立臂 + 608 轴承 + 转轴 + 4×M4 螺钉，轴承与螺钉是
`load_part` 下载的真实 STEP）跑通：

- `assembly.json`：9 零件、8/8 配合校验通过、无干涉、无过盈误判
- 装配顺序推导：`base → screw×4 → arm_r → arm_l → bearing → shaft`
- 校验器装配模式：9 个零件各自水密、`model.stl` 9 个连通块被正确放行
- 回归：既有单体 case（法兰）不带 `--assembly` 跑，体积 106683.86 mm³、
  单连通体，与改前 bench 记录一致
- 前端（Playwright + Chromium）：9 零件入场景、面板显示 8/8、
  进度 0→1 驱动位移总和 486.0 → 0.0

产物见 `bench/artifacts/assembly-demo/`。

### 测试过程中被抓出的三个真 bug

1. **前端 TDZ 崩溃**：装配状态的 `let` 声明写在 `clearModel()` 之后，而
   `clearModel` 在模块初始化期就被调用 → `Cannot access 'asmPlaying' before
   initialization`，**整个 main.js 加载失败**。声明已上移到与机器人状态同处。
2. **爆炸视图是空的**：`visible = local > 0.001` 让零件在轮到自己之前完全不显示，
   进度 0 时画面全空——而那恰恰是最该看清全貌的一帧。改为始终可见、未装入的半透明待命。
3. **校验器抓出建模错误**（这条是系统按预期工作）：608 轴承内孔轴是 Z 向，
   测试代码没旋转就声明 `coaxial axis=(0,1,0)`，被"找不到该方向的柱面"当场拦下。

### 真实端到端（小车，2026-07-20 晚）

前面那轮实测是绕开 LLM 的（手写 `bearing_block.py` 模拟模型输出）。这一轮走完整
链路：网页请求「生成一个小车，要能看到组装的过程」→ 澄清 → planner 出 BOM →
generator → 装配导出 → 前端回放。

结果：planner 给出 12 零件 + 11 条配合，Codex 按新 prompt 写出 12 次
`cadkit.part()`、11 次 `cadkit.mate()`、`export_assembly()`，
最终 `assembly.json` 11/11 配合校验通过、无干涉，前端 12 件全部回放。
产物见 `bench/artifacts/car-demo/`。

**只有真实链路才暴露的四个 bug**（前一轮静态测试全部漏掉）：

1. **`assembly.json` 不在 `files` 里**。产物清单按 `MODEL_SUFFIXES` 过滤，
   `.json` 不在其中，前端靠"在 files 里找到 assembly.json"才切装配回放 ——
   等于装配过程在网页上根本播不出来。前一轮的 Playwright 测试喂的是静态
   目录，绕过了这个清单。
2. **`/models/...` 白名单挡掉 `.json`**，即便进了清单也会 403。按文件名单独
   放行 `assembly.json`，而不是把 `.json` 整个开出去（会话目录里还有
   planner.json 这类过程数据）。
3. **`cadkit.fillet` 会崩掉整次生成**。`Solid.get_edges()` 对所有面做一个大
   try，任何一个退化面（布尔留下的碎片）都让整个实体一条边都取不到，异常穿透
   `fillet` 的降级保证。改为逐面收边、坏面跳过并计数进 warnings。
   用户端那次崩溃的 `build_model.py` 修完后原样跑通。
4. **压装被误判成碰撞**。判据用「交集包围盒最小边」：轮帽压在 φ4 车轴上，
   径向过盈 0.088mm，但重叠体是个环，包围盒最小边等于**轴向压入长度**
   1.04mm > 0.5mm 阈值 → 4 处标准压配全被判成碰撞，白烧掉 5 次重试。
   改用**等效壁厚 2V/A**：薄壳给出真实壁厚，块状实体给出内切半径量级。
   实测分离度 10 倍（压配 0.088mm vs 真碰撞 0.86/1.14mm）。

### 干涉不再是"全有或全无"

轮次用尽时，若卡住的**只有**零件间干涉（每个零件本身水密、schema 一致、
其余报告全过），交付带告警的模型而不是一片空白：用户至少能看到零件、能播
装配过程，干涉清单明明白白摆在面板上。判据 `_interference_only()` 同时看三处
（装配报告除干涉外无结构问题 / 每个零件网格报告都过 / 其余报告都过），
少看一处就会把真坏的模型当成"只是有点重叠"交出去。

实测：第一辆车（车身真的插进底盘 10mm）在这条路径上从 `failed` 变成
`done + degraded:"interference"`，摘要写明"有 4 处零件互相侵入未能在 5 次
尝试内修好，该处尺寸需人工复核"。

### 取景改按爆炸态

原本按装配完成态取景（完成帧更大），代价是进度 0 时零件飞到视野外被裁掉 ——
而爆炸帧恰恰是"这是几个零件"唯一说得清的一帧。改为按散开形态取景，
同时把散开距离从 `0.6×尺寸` 收到 `0.45×`，完成态仍能占到半屏。

### 体验补强（2026-07-21）

三个实测出来的体验缺口，均已带 Playwright 断言：

1. **生成等待期不再是静默黑盒**。单轮建模 44~444 秒、装配件最多 5 轮，主浮层
   原来只有一句静态的"可能需要几分钟"。进度事件本来就在为流程抽屉轮询，
   现在同步驱动浮层文案：规划期"正在理解需求、拟定方案"，建模期分阶段
   （写代码/执行/校验），重试期标明"第 N 轮：…（上一轮校验未通过，带着报错在修）"。
2. **干涉零件点名**。降级交付时面板原来只写"干涉 4 处"，等于让用户自己翻
   JSON。现在干涉徽标 title 列出零件对，涉事零件行加告警描边 + 行内"与 XX
   发生干涉，该处尺寸需复核"。压装（设计意图）单独出绿色徽标，与干涉分开。
3. **回放时报当前件名字**。原来只有 "3 / 12"，现在滑块下方实时显示
   "正在装入：左前车轮"／"爆炸视图（未开始装配）"／"✓ 装配完成"。

测试：`bench/artifacts/car-demo/ui_real.py`（正常件 + 浮层三段文案）、
`ui_degraded.py`（降级件的干涉点名）。

## 不做（YAGNI）

- mate 求解器与 DOF 分析（用户明确选了不求解）
- 逐件独立 Codex 调用（当期风险太高，schema 已为此预留）
- 精修轮（推后）
- 零件库检索/复用（论文阶段的事，本周只保证 schema 容得下）

## 2026-07-21 追加：安全布尔 / 零件直播 / 超时根治

背景是用户实测 session `e78c820ac28c`（桌面玩具小车）5 轮全灭：第 1、5 轮死于
装饰凹槽 cut 分离崩溃、第 2 轮 union 崩溃、第 3 轮共面布尔不水密、第 4 轮
校验反馈是垃圾 JSON。本轮四项工作全部落地：

### 1. 校验反馈加固

- `validate_model.py` 顶部 `warnings.filterwarnings("ignore")`：stderr 合流进
  stdout 的架构下，一条 trimesh RuntimeWarning 就能让 JSON 解析整体失败。
- `generator._parse_validation()`：loads 失败从第一个 `{` 再试；再失败只回传
  非 JSON 的噪声部分（≤600 字符），不再把原始 JSON 报告当"修复建议"喂模型。

### 2. 安全布尔（cadkit.cut / cadkit.union）

- `cut(base, tool, required=False)`：装饰性细节位置算错 → warn + 返回原实体，
  不烧整轮；`required=True` 用于结构孔（挖不出来必须失败）。
- `union(a, b, required=True)`：默认失败即抛——静默丢结构块比失败更糟；
  只有装饰性叠加值得 `required=False`。
- prompt 层三处引导（库能力只有被模型用起来才有价值）：`_build_prompt` 硬性
  约束区加规则、SimpleCADAPI 速查表布尔一节补用法、build 失败反馈遇
  "完全没有接触/交集"时追加"装饰性 cut 请改用 cadkit.cut"的定向提示。
- 复盘验证：把 e78c820ac28c 的 build_model.py 装饰 cut/union 换成 cadkit 版后
  完整出模（12 件 + assembly.json + URDF），灯位跳过 + warning。顺带发现
  第三种死法：`bore_cleanup` 与已挖的 bore 同轴同径，工具体完全落在空腔里
  必然"无交集"——冗余清理切也该走 cadkit.cut。

### 3. 零件流式展示（直播）

单件建模几十秒、12 件全程几分钟，此前用户面对的是全屏遮罩+静态文案。现在：

- `assembly._stream_part()`：`part()` 登记瞬间导出 `parts/<id>.stl` + 原子写
  `parts_live.json`（tmp+rename，轮询随时在读）；`_STREAMED` 记录已导出的
  solid 引用，`export_assembly()` 对象同一性比对后**复用直播文件**，导出时间
  减半（cadkit_test 用 mtime 断言）。
- `/api/progress/{sid}` 附带 `live`：扫 `objects/*/parts_live.json` 取 mtime
  最新一份**内嵌返回**（不让前端再 fetch manifest，/models 白名单不用动）。
  跨轮陈旧清单在每轮开始时（锁内）统一删除，`_clear_artifacts` 每轮重试也清。
- 前端 `applyLiveParts()`：轮询回调里流式加载新零件（STLLoader + 0.15→1 透明
  渐入），清单条目变少视为重试重置（clearModel 重来）；浮层切 `live` 模式缩成
  底部横条（pointer-events 放开，直播期间可旋转视角），文案追加
  "已成型 N 个零件，最新：<desc>"。生成结束 renderFiles → loadAssembly 自然
  替换直播预览，无需收尾。
- 踩坑重现：直播状态的 `let/const` 声明必须放在 animate() IIFE 之前——第一帧
  是模块初始化期同步跑的，TDZ 直接崩掉整个模块（这是该坑第二次咬人）。

### 4. 超时根治（后台任务 + 轮询取结果）

病根：`POST /api/chat` 同步阻塞整轮生成（最坏 30+ 分钟），反代/浏览器早掐了
连接，且 uvicorn 在客户端断开时**取消 handler 协程**，生成本身也死。

- 前端每轮生成 24 位 hex `round_token` 随请求体发送。
- `app._run_round()`：生成包进 `asyncio.create_task`（模块级 set 持引用防 GC；
  handler 里 `asyncio.wait(timeout=25)` 而不是直接 await——断连取消的是 wait，
  任务照跑）。快轮次（澄清）25 秒内直接返回；慢轮次返回 `{"pending": true}`，
  任务完成时结果原子写 `ws/results/<token>.json`。
- `GET /api/result/{sid}/{token}`：没好 202，好了 200 + payload。token 与
  session_id 同一套白名单正则（token 参与路径拼接）。
- 前端 `requestRound()`：pending 或 fetch 抛网络错误 → 2 秒间隔轮询 result
  端点（上限 40 分钟）；HTTP 4xx/5xx 是明确报错不轮询。`/api/chat` 与
  `/api/rebuild` 共用这条路径。
- 实测（detach_test.py）：POST 1 秒被掐，planner 照跑，23 秒后凭 token 取回
  完整结果。

### 测试增量

- `cadkit_test.py`：安全布尔 8 项（分离降级/required 抛/正常挖料/union 语义）+
  零件直播 7 项（manifest 递增、STL 落盘、export_assembly mtime 复用）。
- `bench/artifacts/car-demo/ui_live.py`：`__t2cApplyLive` 钩子喂两批伪造 live
  数据（mesh 用 cartest01 现成零件），断言场景 mesh 递增、浮层含"已成型"、
  重试重置清场。
- `server/detach_test.py`：断连自愈（本修复的核心断言：断开后生成没被取消）。
- `bench/artifacts/car-demo/ui_gen_live.py`：真实生成全程验收（pending/token
  轮询 + 零件逐个出现的分时截图）。
