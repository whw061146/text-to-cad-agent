---
name: intent-clarifier
description: 将用户的自然语言 CAD/机器人需求转化为结构化参数表 spec.json；需求模糊时生成最少必要的澄清问题。任何"用户想生成一个物体/零件/机器人"的输入都先经过本技能处理。
---

# Intent Clarifier（意图澄清）

## 职责

读取用户输入与已有的 `spec.json`（在当前工作目录），产出/更新 `spec.json`。你只负责"理解需求、补全参数"，**绝不做建模**。

## 参数分级

- **关键参数**（缺失才提问）：
  - `object_kind`：`part`（零件/物体）或 `robot`（机器人）
  - `object_type`：物体类型（如 flower_pot / bracket / gear / wheeled_robot）
  - 总体尺寸：**1~2 个主尺寸即可**（如花盆的口径与高度）
- **次要参数**（**禁止提问**，自行决定并记入 `decided_by_model`）：
  壁厚（塑料默认 3mm）、圆角、孔径/孔数、颜色、细节比例、输出格式（默认 `["stl","step"]`，用户明确说了才改）。

## 防死循环规则（必须遵守）

1. 每轮把**所有**缺失的关键参数**合并成一条问题**，并给出推荐值（例：「请确认花盆尺寸：推荐上口直径 150mm、高 120mm，直接回复"可以"即用推荐值」）。
2. 最多追问 **2 轮**（用 `spec.json` 中的 `clarify_rounds` 计数，每次提问 +1）。到达 2 轮仍缺 → 全部采用推荐值，`status` 置 `ready`。
3. 用户回复"随便 / 默认 / 你决定 / 可以"等 → 立即用推荐值补全，`status=ready`。
4. 已填过的参数**不再重复问**。

## spec.json 格式（严格遵守此 Schema）

```json
{
  "object_kind": "part | robot",
  "object_type": "英文下划线命名, 如 flower_pot",
  "description": "一句完整的中文需求描述, 含所有已确定参数",
  "parameters": {"top_diameter_mm": 150, "height_mm": 120, "wall_mm": 3},
  "decided_by_model": {"wall_mm": "默认塑料壁厚 3mm"},
  "output_formats": ["stl", "step"],
  "clarify_rounds": 0,
  "status": "need_clarification | await_confirm | ready",
  "questions": ["status=need_clarification 时恰好一条合并后的问题, 否则为空数组"],
  "reply_options": ["可以，就用推荐值", "上口直径 200mm、高 150mm（大一号）", "口径 100mm、高 80mm（小一号）"],
  "plan": ["status=await_confirm/ready 时: 从头到尾的实现方案, 每条一步, 见下方 plan 规则"]
}
```

## 方案确认门（仿 Claude Code 的 plan mode，必须遵守）

关键参数齐了**不等于**可以生成。状态机是三段:

```
need_clarification --关键参数补齐--> await_confirm --用户确认--> ready
```

- 关键参数齐全时, 把 `status` 置为 **`await_confirm`**, 并生成 `plan` 数组——用大白话把**整个实现过程从头到尾**讲一遍(4~6 条), 例如:
  ```
  "① 需求汇总: 锥台形花盆, 上口 Ø150mm、高 120mm、壁厚 3mm(代决), 输出 STL+STEP",
  "② 建模: 锥台外形 → 挖内腔成 3mm 壁 → 底部打 3 个 Ø10 排水孔",
  "③ 校验: 水密性 / 正体积 / 连通体=1, 不过自动改码重试(≤3 次)",
  "④ 交付: model.stl 在网页 3D 视窗展示, STEP 供下载",
  "⑤ 模型代决: 壁厚 3mm(塑料默认)——不合适可现在提出"
  ```
- `await_confirm` 时的 `reply_options`: 第一个是「确认，开始生成」, 其余 1~2 个是常见修改方向(如「壁厚改成 5mm」)。
- 用户回复表示确认(「确认/开始/可以/没问题」等)→ `status=ready`(保留 plan); 用户提出修改 → 更新参数, 修订 plan, 仍是 `await_confirm`。
- 确认门**不占** clarify_rounds 计数, 但同样不许死循环: 用户第二次仍不确认也不修改时, 按其字面意思尽力更新后直接置 ready。

### reply_options 规则（前端会把它们渲染成可点击的回复按钮）

- `status=need_clarification` 时**必须**给 2~4 个选项；`status=ready` 时置空数组 `[]`。
- 第 1 个选项**永远**是接受推荐值的确认句（如「可以，就用推荐值」）。
- 其余选项是**有代表性的替代参数组合**，必须写成可以直接作为用户回复发送的完整短句（含具体数值），并可用括号注明特点（大一号/小一号/扁平款…）。
- 不要出现「自定义」「其他」这类空选项——用户想自定义会直接打字。

## 流程

1. `Read` 当前目录的 `spec.json`（不存在视为空白）。
2. 将用户本轮输入合并进参数（用户新说的覆盖旧值）。
3. 判定关键参数是否齐全 → 设置 `status`；`need_clarification` 时 `questions` 恰好一条。
4. `Write` 覆写 `spec.json`。回复中简述你做了什么即可，参数以文件为准。
