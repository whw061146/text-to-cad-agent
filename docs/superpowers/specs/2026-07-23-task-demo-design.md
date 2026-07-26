# 任务演示：机械臂夹取物体 — 设计文档

日期：2026-07-23 ｜ 状态：已批准（用户指示"完成整个流程"）

## 目标

支持"机械臂夹起一个鸡蛋"这类**任务型**需求：一个场景里同时有机械臂 + 目标物，
并**演示夹取过程**（伸过去 → 对准 → 合拢 → 抬起），目标物在合拢那一刻跟随夹爪。

## 与现状的差距（三个缺口）

现状：单物体场景（`clearModel` 先清空）、动画是自由正弦摆动（装饰性）、无挂接机制。
需要补：① 多物体共存 ② 任务编排的关键帧动作 ③ 目标物挂接到夹爪。

## 架构：服务端编排关键帧，前端合成场景

**职责切分**（避免服务端 FK 与 three.js 变换对不齐的风险）：
- **服务端**只产出**关节角度关键帧**（纯运动学编排，确定性、可 python 单测）；
  不算目标物坐标——那交给前端用真实变换算。
- **前端**负责场景合成：加载臂 URDF + 造蛋 + 在"抓取帧"用夹爪 link 的**真实世界坐标**
  放蛋并挂接，然后沿时间轴插值播放。

夹取动作是**定式**（approach→descend→close→lift），所以关键帧可由服务端从
关节名 + 限位确定性合成，不需要每次让 LLM 现编（LLM 只负责把臂建对，已够难）。

### 1. `server/motion.py`（新）— 关键帧合成

`synthesize_pick(urdf_path) -> dict`：
- 解析 URDF：关节树（name/type/axis/limit/父子）。
- 分类关节：夹爪关节（名字含 grip/finger/爪/指）vs 臂关节。
- 编排 5 个关键帧（t∈[0,1]，臂关节取限位内的定式姿态，越靠后越"低头伸出"）：
  | t | 臂姿态 | 夹爪 | 事件 |
  |---|--------|------|------|
  | 0.00 | home（各关节居中） | 开 | |
  | 0.35 | 伸向前下方（pitch 类关节转向下限一侧） | 开 | |
  | 0.55 | 继续下探到位 | 开 | |
  | 0.65 | 同上 | 合 | **attach**（蛋挂到夹爪） |
  | 1.00 | 抬起（pitch 关节回收） | 合 | |
- 返回 `{"keyframes": [{"t", "joints": {name: rad}, "grip": "open|close", "attach": bool}],
  "attach_link": "<夹爪 link 名>", "target": {"kind": "egg", "radius_mm": 22, "long_mm": 30}}`。
- 纯函数，喂合成 URDF 可单测（帧 t 单调、grip 有开有合、attach 恰好一帧、
  引用的关节都在 URDF 里）。

### 2. 前端运动播放器（`static/main.js`）

- `loadTaskDemo(urdfUrl, motion)`：加载臂 URDF（复用现有 loadModel URDF 分支）→
  造蛋（three.js 椭球，按 target 尺寸）→ 复用装配面板的时间轴（滑条 + 播放）。
- 播放：进度 t 落在相邻关键帧之间，对每个关节线性插值 `setJointValue`；
  夹爪 grip open↔close 也用夹爪关节角表达。
- 挂接：进度越过 attach 帧时，把蛋从场景 re-parent 到 `attach_link` 对应的
  three.js 对象（`.add`），并将蛋局部坐标设为夹爪指间——之后蛋随臂一起动；
  倒放回 attach 帧之前则解挂放回原位。
- 蛋初始世界坐标：加载后先把臂摆到 attach 帧姿态，读夹爪 link 的
  `getWorldPosition`，蛋放那儿（这就是"把蛋摆在夹爪够得到的地方"，无需 IK）。

### 3. 规划器识别任务型需求（`server/planner.py`）

- SYSTEM_RULES 增补：用户说"夹/抓/拿起…蛋/物体/方块"这类**动作**时，
  plan 增加 `"task": {"type": "pick", "target": "egg", "target_size_mm": 40}`，
  kind 仍是 articulated（臂本体照常建），末端必须是夹爪。
- `_normalize`：task 字段消毒（type 白名单 pick；无则不加）。

### 4. 接线（`workflow.py` / `generator.py`）

- 可动件 build 成功后，若 plan 有 `task.type == "pick"`，服务端调
  `motion.synthesize_pick(object_dir/"model.urdf")` → 写 `motion.json`，
  加入 files。前端 `renderFiles` 见 motion.json → 走 `loadTaskDemo`。
- 合成失败（无夹爪/URDF 异常）静默跳过，退化成普通可动件（关节自由摆动）。

## 错误处理

| 场景 | 行为 |
|------|------|
| 臂没有夹爪关节 | motion 合成返回 None，退化为普通可动件 |
| 关键帧引用的关节缺失 | 该关节跳过，不崩 |
| 前端挂接时找不到 link | 蛋留在原地不挂，仍可看臂动 |
| 非任务型需求 | 无 task 字段，全链路行为与现状一致 |

## 测试

1. `server/motion_test.py`：合成 URDF → synthesize_pick 帧序合法、attach 唯一、
   夹爪识别、无夹爪返回 None。
2. `server/ui_task_demo_test.py`（playwright）：加载现有 linkage/arm URDF + 合成
   motion → 时间轴推进关节角度变化、蛋出现、越过 attach 帧后蛋成为夹爪子节点。
3. 回归：无 task 的可动件仍走关节自由摆动（urdf_routing_test 不变）。

## 非目标

- 真实逆运动学 / 碰撞检测 / 物理（这是编排动画，不是运动规划）
- 多物体自由摆放（只支持"夹爪 + 一个目标物"）
- 目标物用真实 CAD STL（先用 three.js 椭球，够演示；后续可换生成的 STL）
