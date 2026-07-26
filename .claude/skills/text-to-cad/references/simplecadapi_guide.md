# SimpleCADAPI 1.1.2.1 速查表（实测校准，只用本表出现的函数）

```python
import simplecadapi as scad
```

约定：单位 mm；世界坐标 Z 向上；所有 `bottom_face_center` 指底面中心点。
函数名后缀 = 返回类型：`_rsolid`→Solid，`_rwire`→Wire，`_rface`→Face，`_redge`→Edge。

## 基础实体（返回 Solid）

```python
scad.make_box_rsolid(width, height, depth, bottom_face_center=(0,0,0))      # width=X, height=Y, depth=Z
scad.make_cylinder_rsolid(radius, height, bottom_face_center=(0,0,0), axis=(0,0,1))
scad.make_cone_rsolid(bottom_radius, height, top_radius=0.0, bottom_face_center=(0,0,0), axis=(0,0,1))  # top_radius>0 即圆台
scad.make_sphere_rsolid(radius, center=(0,0,0))
```

## 现成复杂零件（能用就直接用）

```python
scad.make_n_hole_flange_rsolid(flange_outer_diameter=120.0, flange_inner_diameter=60.0,
    flange_thickness=15.0, boss_outer_diameter=80.0, ...)                    # 多孔法兰盘
scad.make_threaded_rod_rsolid(thread_diameter=8.0, thread_length=20.0,
    total_length=30.0, thread_pitch=1.25, ...)                               # 螺纹杆
scad.make_naca_propeller_blade_rsolid(blade_length=5.0, root_chord=1.5, ...) # 螺旋桨叶
```

## 布尔运算（每次恰好两个实体）

```python
part = scad.union_rsolid(a, b)       # 并（a、b 必须交叠 ≥1mm，分离时抛异常）
part = scad.cut_rsolid(a, b)         # 差：从 a 挖掉 b（b 没碰到 a 时抛异常）
part = scad.intersect_rsolid(a, b)   # 交
part = cadkit.cut(part, tool, label="车灯")   # 安全差集：工具体位置错时跳过并记警告
part = cadkit.cut(part, hole, required=True)  # 结构孔：挖不出来必须失败
part = cadkit.union(a, b)                     # 安全并集：默认分离即报错（同 union_rsolid）
```

**装饰性细节（灯位/门线/浮雕/徽标）一律用 `cadkit.cut`**——位置算错 0.5mm 不该烧掉一整轮；
**结构孔（轴孔/螺栓孔/轴承孔）用 `cadkit.cut(..., required=True)` 或 `scad.cut_rsolid`**。

## 变换（返回同类型新对象，原对象不变）

```python
moved   = scad.translate_shape(shape, vector=(dx, dy, dz))
rotated = scad.rotate_shape(shape, angle=90, axis=(0,0,1), origin=(0,0,0))   # angle 单位: 度
mirrored= scad.mirror_shape(shape, plane_origin=(0,0,0), plane_normal=(1,0,0))
```

## 草图 → 实体

```python
w = scad.make_rectangle_rwire(width, height, center=(0,0,0), normal=(0,0,1))
w = scad.make_circle_rwire(center=(0,0,0), radius=10, normal=(0,0,1))
w = scad.make_polyline_rwire([(0,0,0), (10,0,0), (10,5,0)], closed=True)
f = scad.make_face_from_wire_rface(w, normal=(0,0,1))

solid = scad.extrude_rsolid(profile_wire_or_face, direction=(0,0,1), distance=20)
solid = scad.revolve_rsolid(profile, axis=(0,0,1), angle=360, origin=(0,0,0))   # 旋转体（轮廓须在轴一侧）
solid = scad.loft_rsolid([wire1, wire2, ...], ruled=False)                      # 放样（截面间过渡）
```

## 阵列（返回 Solid 列表，逐个 union）

```python
holes = scad.radial_pattern_rsolidlist(hole, center=(0,0,0), axis=(0,0,1), count=6, total_rotation_angle=360)
rows  = scad.linear_pattern_rsolidlist(shape, direction=(1,0,0), count=4, spacing=15)
for h in holes:
    part = scad.cut_rsolid(part, h)
```

## 导出

```python
cadkit.export_stl(part, "model.stl")   # 网页展示用；自动修复退化面
scad.export_step(part, "model.step")   # CAD 交换格式；多实体可传列表
```

STL 一律用 `cadkit.export_stl`，不要用 `scad.export_stl`。
OCC 网格化会偶发零面积退化三角形，**一个就足以让校验判定不水密**
（实测下载的标准件 STEP 在 OCC 层面完全有效，导出 STL 却带 1 个退化面）。
`cadkit.export_stl` 导出后自动修掉并校验，加细容差是没用的。

## STL → GLB（仅当 spec 要求 glb）

```python
import trimesh
trimesh.load("model.stl").export("model.glb")
```

## 常用套路

```python
# 中空花盆（锥台外形 - 内腔 - 排水孔）: 不要用 shell!
outer = scad.make_cone_rsolid(bottom_radius=50, height=120, top_radius=75)
inner = scad.make_cone_rsolid(bottom_radius=47, height=120, top_radius=72, bottom_face_center=(0,0,4))
pot   = scad.cut_rsolid(outer, inner)
hole  = scad.make_cylinder_rsolid(radius=5, height=10, bottom_face_center=(0,0,-1))
pot   = scad.cut_rsolid(pot, hole)

# 带孔安装板
plate = scad.make_box_rsolid(60, 36, 8)
h1 = scad.make_cylinder_rsolid(2.25, 10, bottom_face_center=(22, 12, -1))   # 孔要贯穿: 起点低于底面, 高度大于板厚
plate = scad.cut_rsolid(plate, h1)
```

## 精加工：圆角、倒角、抽壳（用 cadkit，别直接调原函数）

```python
import cadkit
```

**这是让模型看起来像工业产品而不是积木的关键一步。** 除非需求明确要锐边，
否则外露棱边都应该有圆角或倒角，孔口应该有倒角。

### 三条铁律

```
铁律 1：所有圆角/倒角放在【全部布尔运算做完之后、导出之前】。
        每次布尔都会重建拓扑，之前算出来的边全部作废。

铁律 2：选边谓词必须同时约束【几何类型 + 位置 + 尺寸】三项。
        只写位置会匹配到前序圆角新生成的圆弧 —— 实测从 1 条变 5 条，
        导致 fillet 抛 StdFail_NotDone。

铁律 3：绝不对 Edge 调用 get_start_vertex()/get_end_vertex()。
        圆形边只有 1 个顶点，这两个方法会抛异常。用 cadkit 的谓词。
```

### 用法

```python
part = cadkit.fillet(part, 谓词, radius)      # 圆角
part = cadkit.chamfer(part, 谓词, distance)   # 倒角
part = cadkit.hollow(part, thickness, cadkit.face_up())   # 抽壳（开顶）
```

失败会自动降半径重试，再不行就跳过并记 warning —— **精加工永远不会让生成失败**，
所以放心用，不需要自己写 try/except。

### 谓词速查

```python
cadkit.circles()  cadkit.lines()  cadkit.vertical()  cadkit.horizontal()
cadkit.at_z(z)  cadkit.z_between(lo, hi)
cadkit.radius_near(r)  cadkit.radius_gt(r)  cadkit.radius_lt(r)
cadkit.longer_than(L)  cadkit.shorter_than(L)
cadkit.all_of(...)  cadkit.any_of(...)  cadkit.not_(...)
# 面谓词（给 hollow 用）：cadkit.face_up() / face_down() / face_tagged("top") / face_at_z(z)
```

| 要选什么 | 谓词 |
|---|---|
| 长方体 4 条竖棱 | `all_of(lines(), vertical())` |
| 底座竖棱（多层结构里只要底下那层） | `all_of(lines(), vertical(), z_between(0, 15))` |
| 圆柱上下口 | `all_of(circles(), radius_near(R))` |
| 凸台/筋根部 | `all_of(circles(), at_z(z_j), radius_near(r_boss))` |
| 孔口（通孔两端一次拿到） | `all_of(circles(), radius_near(r_hole))` |
| 只要外轮廓不要内孔 | 加 `radius_gt(最大孔半径)` |

### 反例 / 正例（实测数据）

```python
# ❌ 只按位置选 —— 前序圆角在 z=15 新生成了 4 条弧，实测匹配到 5 条，fillet 失败
bad = cadkit.all_of(cadkit.circles(), cadkit.at_z(15))

# ✅ 加上半径约束 —— 实测匹配到 1 条，成功
good = cadkit.all_of(cadkit.circles(), cadkit.at_z(15), cadkit.radius_near(18))
```

```python
# ❌ 用索引选边。布尔会重排边序，且 get_edges() 返回重复边
#    （立方体返回 24 条实为 12 条）。simplecadapi 官方 docstring 里的
#    fillet_rsolid(box, all_edges[:4], 0.5) 写法在这里不适用，不要照抄。
scad.fillet_rsolid(part, part.get_edges()[:4], 3.0)
```

### 完整精加工范例

```python
# --- 阶段 1：主体，所有布尔在这里做完 ---
part = scad.union_rsolid(base_plate, boss)
part = scad.cut_rsolid(part, bolt_hole)

# --- 阶段 2：精加工，顺序 = 大圆角 → 小圆角 → 倒角 ---
part = cadkit.fillet(part, cadkit.all_of(
    cadkit.lines(), cadkit.vertical(), cadkit.longer_than(8)), 3.0)      # 外轮廓竖棱
part = cadkit.fillet(part, cadkit.all_of(
    cadkit.circles(), cadkit.at_z(10), cadkit.radius_near(6)), 1.5)      # 凸台根部
part = cadkit.chamfer(part, cadkit.all_of(
    cadkit.circles(), cadkit.radius_near(2.25)), 0.4)                    # 孔口
```

半径先大后小：小圆角落在大圆角新生成的面上是合法的，反过来大圆角会吃掉小圆角。

## 标准件：螺钉 / 轴承 / 舵机 / 型材

需要这类零件时**取真实 STEP，不要自己用圆柱方块拼近似的** —— 这是观感差距的主要来源之一。

```python
bolt = cadkit.load_part("iso4762_socket_head_cap_screw_m3x12", at=(10, 10, 5))
brg  = cadkit.load_part("bearing_608zz", at=(0, 0, 20))
part = scad.union_rsolid(part, bolt)     # 返回的就是摆好位的 Solid，直接参与布尔
```

**定位语义（`align` 参数，默认 `"bottom"`）**：标准件自身的原点约定各不相同
（M3 螺钉原点在头部支承面、杆朝下；608 轴承原点在几何中心），
所以 `load_part` 默认把**包围盒底面中心**对齐到 `at`，语义与
`make_box_rsolid` 的 `bottom_face_center` 一致，不用记每个零件的脾气。
需要时可传 `align="center"` / `"top"` / `"origin"`。

```python
# 螺钉装进沉孔：头顶面与板顶齐平，杆穿下去
bolt = cadkit.load_part("iso4762_socket_head_cap_screw_m3x12",
                        at=(30, 20, PLATE_T + 3), align="top")
```

标准件必须与主体**真正相交**（`model.stl` 要求单连通体）。悬在表面上方
或刚好贴面都会导致 union 报「两个实体完全没有接触」。

**这里有个工程现实与系统约束的冲突要注意**：真实装配是间隙配合——M3 螺钉
（φ3）穿过 φ4.5 过孔本来就有 0.75mm 间隙，螺钉头正好坐在板面上。但这样
union 出来两者不相交。做法是**故意让标准件沉入主体 0.5~1mm**（例如螺钉头
下沉 0.6mm），这只影响预览模型的连通性，不影响 STEP 里的真实尺寸。

`load_part` 离线或查不到时会自动降级成参数化占位几何并记录假设，不会失败。
不确定 id 时先 `cadkit.find_part("M3 socket head 12")` 查（返回 id 列表）。
常用 id：`iso4762_socket_head_cap_screw_m3x12`、`bearing_608zz`。

## 注意

- `shell_rsolid` **本版本函数本身有 bug**（内部按旧版 CadQuery 签名调用，永远抛
  TypeError），不是选面问题。抽壳一律用 `cadkit.hollow()`。
- `fillet_rsolid`/`chamfer_rsolid` 可以用，但请走 `cadkit.fillet/chamfer`
  （自带去重、降级、空匹配保护）。直接调原函数容易 StdFail_NotDone。
- 挖孔/挖腔时，工具体要**穿出**目标面（起点低 1mm、长度多 2mm），避免共面产生非水密结果。
- 布尔前确认两实体确实相交；"刚好贴面"会产生无效几何。
- CadQuery 的 `Workplane.box()` 以原点为中心，而 `make_box_rsolid` 以**底面中心**
  为基准。两套约定不要混用。
