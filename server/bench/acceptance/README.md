# 建模验收报告

共 6 个用例。总览图：`bench/acceptance/_all.png`

| 用例 | 校验 | 重试 | 包围盒(mm) | 体积 | 锐边占比 | 圆角证据 | 渲染图 | 模型路径 |
|---|---|---|---|---|---|---|---|---|
| bracket-1 | ✓ 水密 | - | 80.0×50.0×60.0 | 43.1cm³ | 1.0% | 8 个圆角/倒角面 | `acceptance/bracket-1.png` | `server/bench/.work/bracket-1/` |
| enclosure-1 | ✓ 水密 | - | 100.0×70.0×35.0 | 46.7cm³ | 1.9% | 28 个圆角/倒角面 | `acceptance/enclosure-1.png` | `server/bench/.work/enclosure-1/` |
| flange-1 | ✓ 水密 | - | 120.0×120.0×12.0 | 106.7cm³ | 0.0% | 16 个圆角/倒角面 | `acceptance/flange-1.png` | `server/bench/.work/flange-1/` |
| motor_mount-1 | ✓ 水密 | - | 80.0×60.0×30.6 | 39.7cm³ | 2.9% | 36 个圆角/倒角面 | `acceptance/motor_mount-1.png` | `server/bench/.work/motor_mount-1/` |
| pulley_bracket-1 | ✗ | - | 70.0×50.0×53.0 | Nonecm³ | 7.0% | 26 个圆角/倒角面 | `acceptance/pulley_bracket-1.png` | `server/bench/.work/pulley_bracket-1/` |
| spring-1 | ✓ 水密 | - | 20.8×20.8×60.0 | 0.3cm³ | 0.0% | 0 个圆角/倒角面 | `acceptance/spring-1.png` | `server/bench/.work/spring-1/` |

## 说明

- **锐边占比**：夹角 ≥60° 的边长占比。纯方块圆柱拼接接近 100%，越低越像加工件。
- **圆角证据**：STEP 里 TORUS + CONE 面的数量。只有真圆角/倒角才会产生 TORUS。
- 每个目录里有 `build_model.py`（生成的代码）、`model.stl`、`model.step`。
