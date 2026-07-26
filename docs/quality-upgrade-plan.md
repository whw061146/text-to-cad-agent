# 造型质量提升方案：从「积木感」到工业级观感

日期：2026-07-19　｜　工期：8 天（→ 7-27）　｜　范围：A 解封建模能力 + B 接标准件库

## 背景

现有系统（浏览器 → FastAPI → planner → Codex 写 build_model.py → 执行 → 校验 → Three.js）
产出的模型全是方块圆柱做布尔，一眼是玩具不是工业产品。用户诉求是「造型太粗糙」
和「只能做简单东西」两条。

## 诊断：三层因果链

对 workspace 下 25 个真实 `build_model.py` 做函数调用统计：

```
144 union  118 cylinder  73 box  60 cut  23 cone  11 sphere  11 loft  5 revolve
fillet / chamfer / shell / sweep / helical / spline / arc / helix / pattern → 全部 0 次
```

系统从未生成过一个圆角。根因不是库能力不足：

1. **速查表砍掉了能力**。`simplecadapi_guide.md` 只收录 22 个函数，包里实际有 91 个。
   第 99 行明确禁用 `shell/fillet/chamfer`；`sweep/helical_sweep/spline/arc/helix` 一次都没提。
2. **prompt 强化了禁令**。`generator.py:158-169` 重申禁用；`ALLOWED_IMPORTS`（L34）不含 numpy。
3. **校验器的反馈信号与质量无关**。`validate_model.py` 只查「可解析 / 水密 / 体积>0 / 单连通体」。
   「校验通过」和「像不像工业产品」完全脱钩，重试循环只教会模型把积木粘牢。

底层内核不是瓶颈：simplecadapi 1.1.2.1 建在 cadquery 2.8.0 / OCP 7.9.3 上，
与参考仓库 earthtojake/text-to-cad 的 build123d 同源。

## 实测结论（已验证，非推测）

| 能力 | 速查表说法 | 实测 |
|---|---|---|
| `fillet_rsolid` | 禁用，「选边易错」 | ✅ 能用，布尔后也能用。48000→47109 mm³，体积变化符合几何直觉 |
| `chamfer_rsolid` | 禁用，同上 | 同机制，签名一致 |
| `shell_rsolid` | 禁用，「面选择不稳定」 | ❌ **永久坏**，但误诊了（见下）。`cadkit.hollow()` 绕过 |
| `api.step.parts` | — | ✅ 可达，16847 个零件，sha256 可校验 |

**三个必须写进速查表的坑：**

1. **`shell_rsolid` 是库 bug，不是选面问题。** simplecadapi 按旧版 CadQuery 调用
   `solid.cq_solid.shell(cq_faces, thickness)`，而 cq 2.8.0 的
   `Shape.shell(self, selector=None) -> Shell` 是拓扑访问器。永远失败，怎么选面都没用。
   绕过：`cq.Workplane(obj=solid.cq_solid).faces(">Z").shell(-2.5)`，实测 72000→19062.5，
   包回 `simplecadapi.Solid` 后能正常参与 union/cut。
2. **圆形边只有 1 个顶点** → `get_start_vertex()/get_end_vertex()` 在圆边上抛异常。
   最直觉的选边写法恰好在最需要选的边上失效。必须走 `edge.cq_edge` 的
   `geomType()/Center()/Length()/radius()`。
3. **谓词污染是「选边易错」的真凶。** 实测：先对竖棱 fillet(r=3)，再筛「z=10 的 CIRCLE」
   会匹配到 5 条（前序圆角在同一平面新生成了 4 条圆弧）→ `StdFail_NotDone`。
   加半径约束后匹配 1 条，成功。**谓词必须是「类型 + 位置 + 尺寸」三元组。**

另有坐标约定陷阱：CadQuery `Workplane.box()` 以原点为中心，
simplecadapi `make_box_rsolid` 以底面中心为基准。混用必踩。

## 方案

### 核心决策：新增 `server/cadkit/` 助手模块

不把套路塞进 prompt 让 Codex 每次现写，而是沉淀成受测试的助手包。理由：
shell 必须封装；选边去重/降级重试是纯样板；step-parts 需要网络 I/O 而生成代码绝不能有网络能力；
速查表能因此变短（它进每一次重试的 prompt，token 成本 × 重试次数）。

| 文件 | 职责 |
|---|---|
| `selectors.py` | 边/面去重枚举 + 谓词构造器（`circles()/at_z()/radius_near()/vertical()/all_of()`） |
| `features.py` | `fillet/chamfer/hollow`，含降级阶梯与空匹配保护 |
| `stdparts.py` | step.parts 客户端：搜索/下载/缓存/sha256/离线降级 |

`EdgeInfo` **刻意不暴露** `get_start_vertex()`，从源头堵死坑 2。
`ALLOWED_IMPORTS` 加 `"cadkit"`，**不加 `"cadquery"`**（加了等于放出全部文件 IO）。
`generator.py::_run` 注入 `PYTHONPATH=<ROOT>/server`。

**安全边界**：这是一次有意的沙箱放宽。cadkit 能联网，生成代码不能。约束为
host 白名单（`api.step.parts` / `media.githubusercontent.com`）、只 GET、
sha256 匹配才落盘、固定缓存目录。

### 改动清单

| 文件 | 改动 | 优先级 |
|---|---|---|
| `server/cadkit/`（新增） | 三个模块 | P0 |
| `simplecadapi_guide.md` | 重写：三条铁律置顶 + 反例/正例配对 + 修正禁令归因 | P0 |
| `references/finishing_playbook.md`（新增） | 进阶篇，仅 tier≥standard 时注入 | P0 |
| `server/generator.py` | 白名单、PYTHONPATH、删禁令、加精加工要求、last-good 快照、精修轮 | P0 |
| `validate_model.py` | 加 `quality` 块（不参与 `ok` 计算） | P1 |
| `server/planner.py` | plan schema 加 `complexity` 和 `standard_parts` 字段 | P1 |
| `SKILL.md` | 同步修正 shell 归因 | P2 |

### 选边决策表（速查表核心内容）

| 目标 | 谓词 |
|---|---|
| 长方体 4 条竖棱 | `lines() ∧ vertical() ∧ longer_than(L)` |
| 圆柱上下口 | `circles() ∧ radius_near(R)` |
| 凸台/筋根部 | `circles() ∧ at_z(z_j) ∧ radius_near(r_boss)`　**半径约束必须有** |
| 孔口 | `circles() ∧ radius_near(r_hole)` |

**永远不用**：`edges[:4]` 索引（布尔会重排边序，且 `get_edges()` 带重复边——
box 返回 24 条实为 12 条）；`get_start_vertex()`（圆边抛异常）。
注意 simplecadapi 自己的 docstring 示例就是 `edges[:4]` 写法，速查表要显式反驳。

**执行顺序**：基本体 → 布尔全做完 → hollow → 通壁孔 → 大圆角 → 小圆角 → 倒角 → 导出。
半径先大后小：小圆角落在大圆角新面上合法，反过来会 `StdFail_NotDone`。

### 不打崩成功率的三道保险

1. **降级阶梯**：`cadkit.fillet` 默认 `required=False`，半径按 `r → 0.6r → 0.3r` 重试，
   走完仍失败就原样返回并记 warning。**圆角永远不会成为构建失败的原因。**
2. **硬失败判据完全不动**。新质量指标全进独立 `quality` 块，不参与 `ok`。
3. **last-good 快照**：硬校验一通过就快照产物；精修轮失败自动回滚。
   保证「改完的成功率不可能低于改前」在工程上成立，而不只是期望。

精修轮独立预算（`T2C_QUALITY_POLISH=1`），不消耗 `MAX_REPAIR_ATTEMPTS`。
反馈文案末尾必须写「已有几何尺寸和布尔结构不要改动」，否则模型会借机重写整个方案。

### 质量指标怎么算

**主指标走 STEP 而非 STL**——STEP 保留 B-rep，能直接数出真实圆角面；STL 上一切都是三角形，只能猜。

- `fillet_faces`：`geomType()` 为 CYLINDER/TORUS 且半径 < bbox 最小边 10% 的面数（直接证据）
- `sharp_convex_ratio`：STL 兜底，夹角 ≥60° 的凸边长度占比。全积木模型接近 1.0
- `bbox_fill_ratio`：`volume / bbox_volume`。接近 1.0 = 实心砖头

阈值保守（0.35），目标是抓「一个圆角都没有」，不是评审美。
STEP 解析失败时 `quality` 降级为 `null`，绝不因此判失败。

### 分级（控制 prompt 长度与风险）

| tier | 注入 | 允许手法 | 精修轮 |
|---|---|---|---|
| `simple` | 核心速查表 | 基本体+布尔+简单圆角 | 关 |
| `standard` | 核心+进阶篇 | 全部 fillet/chamfer/hollow/pattern/标准件 | 开 |
| `advanced` | 核心+进阶+标准件详解 | 再加 sweep/helical/spline/loft | 开 |

simple 档 prompt 比现在还短（禁令段被删），生成时间不升反降。

### 回滚开关

```
T2C_ALLOW_FINISHING=0   # 退回改前行为
T2C_QUALITY_POLISH=0    # 只关精修轮
T2C_STDPARTS=0          # 只关标准件库
```

三块能力互不牵连，哪块被证明有害就单独关掉。

## 验证

12 个基准任务（法兰/角码/电机座/笔筒/电子外壳+M3螺钉/齿轮/台灯/608轴承座/弹簧/弯管/手柄/云台+STS3215舵机），
固定 spec 绕开 planner 随机性，每个跑 3 次。基线用 `T2C_ALLOW_FINISHING=0 T2C_STDPARTS=0`
跑同一套代码——比用 git 旧版本更干净。

**守门指标（不得变坏，一票否决）**

| 指标 | 基线 | 验收线 |
|---|---|---|
| 硬校验通过率 | 82% (18/22) | ≥ 82% |
| 平均重试次数 | 2.05 | ≤ 2.5 |
| P90 墙钟时间 | 待测 | ≤ 基线 × 1.5 |

**目标指标**

| 指标 | 基线 | 目标 |
|---|---|---|
| 含圆角/倒角的模型占比 | 0% | ≥ 70% |
| 平均 `fillet_faces` | 0 | ≥ 6 |
| 高级函数出现次数 | 0 | ≥ 8 |

**最终裁决是盲评**：12 个任务各渲染改前/改后同角度截图，随机左右打乱，
问 3-5 人「哪个更像真实工业产品」，胜出率 ≥ 75%（≥9/12）。

量化指标只是代理，工业感本质主观。若量化全达标但盲评不过，
说明指标选错了——那比成功率回归更值得记录。

基准集固化进 `server/bench/`，以后任何改速查表/prompt 的动作都先跑一遍再上线。

## 工期

| 天 | 内容 | 交付判据 |
|---|---|---|
| D1 | cadkit 骨架（selectors + features）、白名单、PYTHONPATH | 6 类谓词命中数正确；降级阶梯生效；hollow 出正确体积 |
| D2 | 重写速查表 + 进阶篇；改 `_build_prompt()` | 3 个任务生成代码里出现 `cadkit.fillet` 且执行成功 |
| D3 | `stdparts.py` | 在线/离线两种模式下 `load_part("M3 socket head 12")` 都返回可 union 的 Solid |
| D4 | load_part 定位语义；planner 新字段 | 电子外壳、轴承座两个任务端到端跑通 |
| D5 | validate_model.py 质量指标 | 对 25 个历史模型跑一遍，`fillet_faces` 全为 0（验证指标能识别基线） |
| D6 | last-good 快照 + 精修轮 + 分级注入 | 人造低分模型，确认精修触发且失败能回滚 |
| D7 | `server/bench/` 跑批；基线 36 次 + 改后 36 次 | CSV 产出，守门指标全绿 |
| D8 | 盲评 + 调参 + 文档同步 | 盲评 ≥9/12；三个回滚开关各验证一次 |

**落后时按此顺序砍**：planner 改动 → advanced 档（只留 fillet/chamfer/hollow，
已能拿到工业感提升的大头）→ stdparts 在线下载（只留预热缓存 + 占位降级）。
**绝不砍**：D1 的降级阶梯、D6 的 last-good 快照——这两项是成功率不回归的全部保障。

## 待拍板

1. **numpy 加不加白名单**。倾向不加，复杂轮廓用 `make_spline_rwire` 更对路。D7 跑批后看数据再定。
2. **精修轮的时间成本**。约 30-50% 任务会多跑一次 Codex。若生成时间是硬约束，可降级为仅 advanced 档开。
3. **cadkit 的网络能力**是本方案唯一实质放宽沙箱处。若不可接受，替代方案是
   planner 阶段服务端预先下好放进 `object_dir`，生成代码只读本地文件——更安全但更死板
   （建模途中发现还缺一颗螺钉时没法临时取）。
