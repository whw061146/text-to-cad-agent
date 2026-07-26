import simplecadapi as scad
import cadkit
import trimesh
import math
import json

leg_a_length_mm = 80.0
leg_b_length_mm = 60.0
width_mm = 50.0
thickness_mm = 6.0
hole_diameter_mm = 6.5
rib_thickness_mm = 5.0
corner_fillet_mm = 4.0

hole_r = hole_diameter_mm / 2.0
half_w = width_mm / 2.0

# 1. 两块互相垂直的板，互相有实体重叠，union 成 L 形角码
horizontal_plate = scad.make_box_rsolid(
    leg_a_length_mm,
    width_mm,
    thickness_mm,
    bottom_face_center=(leg_a_length_mm / 2.0, 0.0, 0.0)
)

vertical_plate = scad.make_box_rsolid(
    thickness_mm,
    width_mm,
    leg_b_length_mm,
    bottom_face_center=(thickness_mm / 2.0, 0.0, 0.0)
)

part = scad.union_rsolid(horizontal_plate, vertical_plate)

# 2. 每条腿上挖 2 个 φ6.5 安装孔
# 工具体均比目标厚度多穿出 2mm 以上，避免共面导致 STL 不水密
hole_y_offset = 15.0
hole_tool_extra = 4.0

# 水平腿安装孔：沿 Z 方向贯穿 6mm 板，起点低于底面
for y in (-hole_y_offset, hole_y_offset):
    hole = scad.make_cylinder_rsolid(
        hole_r,
        thickness_mm + hole_tool_extra,
        bottom_face_center=(52.0, y, -hole_tool_extra / 2.0),
        axis=(0.0, 0.0, 1.0)
    )
    part = scad.cut_rsolid(part, hole)

# 竖直腿安装孔：沿 X 方向贯穿 6mm 板，起点低于外侧面
for y in (-hole_y_offset, hole_y_offset):
    hole = scad.make_cylinder_rsolid(
        hole_r,
        thickness_mm + hole_tool_extra,
        bottom_face_center=(-hole_tool_extra / 2.0, y, 38.0),
        axis=(1.0, 0.0, 0.0)
    )
    part = scad.cut_rsolid(part, hole)

# 3. 内角三角加强筋，5mm 厚；三角形向两块板内部穿入，保证真实相交
rib_wire = scad.make_polyline_rwire(
    [
        (3.0, 0.0, 3.0),
        (3.0, 0.0, 48.0),
        (48.0, 0.0, 3.0)
    ],
    closed=True
)
rib_face = scad.make_face_from_wire_rface(rib_wire, normal=(0.0, 1.0, 0.0))
rib = scad.extrude_rsolid(
    rib_face,
    direction=(0.0, 1.0, 0.0),
    distance=rib_thickness_mm
)
rib = scad.translate_shape(rib, vector=(0.0, -rib_thickness_mm / 2.0, 0.0))

part = scad.union_rsolid(part, rib)

# 4. 所有布尔完成后统一精加工
# 外轮廓竖棱 R4 圆角
part = cadkit.fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.vertical(),
        cadkit.z_between(-0.1, leg_b_length_mm + 0.1),
        cadkit.longer_than(5.0)
    ),
    corner_fillet_mm
)

# 外露非竖直直边做小倒角，让钣金件更接近真实工业产品
part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.not_(cadkit.vertical()),
        cadkit.z_between(-0.1, leg_b_length_mm + 0.1),
        cadkit.longer_than(4.0)
    ),
    0.45
)

# 孔口倒角：水平腿孔与竖直腿孔的圆形边统一倒角
part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.radius_near(hole_r),
        cadkit.any_of(
            cadkit.z_between(-0.2, thickness_mm + 0.2),
            cadkit.z_between(34.0, 42.0)
        )
    ),
    0.6
)

cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")