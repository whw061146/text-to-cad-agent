---
name: text-to-cad
description: 根据 spec.json 用 SimpleCADAPI 生成 3D 模型文件（STL/STEP/GLB/URDF）并做完整性校验。仅在需求参数表 status=ready 后使用。
---

# Text-to-CAD（模型生成与完整性校验）

## 流程（严格按顺序）

1. `Read` 当前目录的 `spec.json`。
2. **当前 Codex 直接写代码**：完整阅读 `references/simplecadapi_guide.md`，在当前目录创建或修复
   `build_model.py`。禁止调用 `codex_gen.sh`、禁止启动另一个 Codex、禁止把写代码再委派出去。
3. 产物要求（由 Codex 生成的脚本负责实现）：`model.stl` + `model.step`；spec 含 `glb` 时转 `model.glb`；
   `object_kind=robot` 时按下方「机器人专项规定」生成 `link_<名称>.stl` 若干 + `model.urdf` + 合并的 `model.stl`。
4. 执行：`"$PYTHON_BIN" build_model.py`（环境变量 `PYTHON_BIN` 已指向带 simplecadapi 的解释器）。
5. 校验：`"$PYTHON_BIN" .claude/skills/text-to-cad/scripts/validate_model.py model.stl`（有 URDF 时把 `model.urdf` 及所有 link STL 也作为参数传入），读取输出 JSON。
6. 执行报错或校验 `ok=false` → 当前 Codex 根据真实错误直接修复 `build_model.py` 并重试，**最多 3 次**。
7. `Write` `result.json`：

```json
{
  "status": "ok | failed",
  "files": ["model.stl", "model.step"],
  "validation": {"watertight": true, "volume_mm3": 16651.9, "components": 1},
  "attempts": 1,
  "summary": "一句话描述生成结果或失败原因",
  "engine": "codex"
}
```

## 机器人专项规定（object_kind=robot，产出可动模型）

网页端用 urdf-loader 加载 `model.urdf` 并驱动关节做正弦演示运动，因此：

1. **结构**：3~5 个 link（如 base → shoulder → forearm → gripper），相邻 link 用 `revolute` joint 连接；每个 joint 必须写 `<axis>` 和 `<limit lower="-1.3" upper="1.3" effort="10" velocity="1"/>`（弧度，量力给合理范围）。
2. **每个 link 单独建模并导出** `link_<名称>.stl`：**以该 link 自己的 joint 原点为建模原点**（例如上臂以肩关节轴心为原点向上建模），这样 URDF 里只需在 joint 的 `<origin>` 里平移。
3. **单位换算（最容易错）**：STL 是毫米，URDF 是米——每个 `<mesh>` 标签必须写 `scale="0.001 0.001 0.001"`；joint `<origin>` 的 xyz 用**米**（80mm → 0.08）。
4. visual 与 collision 引用同一个 mesh 即可；`filename` 用相对文件名（如 `link_base.stl`，不要路径前缀）。
5. 同时把所有 link 按初始位姿摆好后 union（或直接摆放导出多实体）成 `model.stl` 作为静态预览兜底。
6. 校验时把 `model.urdf` 和所有 `link_*.stl` 都传给 validate_model.py：URDF 会查 joint/link 引用与 mesh 文件存在性；每个 link STL 单独查水密与连通性。

## 建模纪律

- 单位 mm；Z 轴向上；实体必须为闭合正体积。
- 多部件必须**几何交叠 ≥1mm** 后再 `union_rsolid`，严禁悬空/点接触部件（校验会按连通体个数拒绝）。
- 中空容器（花盆/杯/壳）用「外形实体 cut 内腔实体」，**不要用 shell_rsolid**（其面选择在本版本不稳定）。
- 布尔函数每次只接受两个实体，多个依次调用。
- 校验字段含义：`watertight`=网格水密；`components`=独立连通体个数（必须为 1；URDF 多 link 时逐个 link 校验）。
