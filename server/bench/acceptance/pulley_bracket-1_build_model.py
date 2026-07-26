import simplecadapi as scad
import cadkit
import trimesh
import math
import json

base_width_mm = 70
base_depth_mm = 50
base_thickness_mm = 8
arm_height_mm = 45
arm_thickness_mm = 8
arm_gap_mm = 24
bearing_seat_diameter_mm = 22
bearing_width_mm = 7
fillet_mm = 3

bearing_radius = bearing_seat_diameter_mm / 2.0
arm_center_y = arm_gap_mm / 2.0 + arm_thickness_mm / 2.0
arm_bottom_z = base_thickness_mm - 1.0
arm_solid_height = arm_height_mm + 1.0
arm_top_z = base_thickness_mm + arm_height_mm
bearing_center_z = base_thickness_mm + arm_height_mm * 0.55
ear_width_x = base_width_mm - 20.0

def safe_fillet(solid, pred, radius):
    try:
        return cadkit.fillet(solid, pred, radius)
    except Exception:
        return solid

def safe_chamfer(solid, pred, distance):
    try:
        return cadkit.chamfer(solid, pred, distance)
    except Exception:
        return solid

def make_annular_y(outer_radius, inner_radius, height, bottom_y, center_z):
    outer = scad.make_cylinder_rsolid(
        outer_radius,
        height,
        bottom_face_center=(0, bottom_y, center_z),
        axis=(0, 1, 0)
    )
    inner = scad.make_cylinder_rsolid(
        inner_radius,
        height + 2.0,
        bottom_face_center=(0, bottom_y - 1.0, center_z),
        axis=(0, 1, 0)
    )
    return scad.cut_rsolid(outer, inner)

base = scad.make_box_rsolid(
    base_width_mm,
    base_depth_mm,
    base_thickness_mm,
    bottom_face_center=(0, 0, 0)
)

ear_pos = scad.make_box_rsolid(
    ear_width_x,
    arm_thickness_mm,
    arm_solid_height,
    bottom_face_center=(0, arm_center_y, arm_bottom_z)
)

ear_neg = scad.make_box_rsolid(
    ear_width_x,
    arm_thickness_mm,
    arm_solid_height,
    bottom_face_center=(0, -arm_center_y, arm_bottom_z)
)

part = scad.union_rsolid(base, ear_pos)
part = scad.union_rsolid(part, ear_neg)

part = safe_fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.horizontal(),
        cadkit.at_z(base_thickness_mm),
        cadkit.longer_than(10.0)
    ),
    fillet_mm
)

part = safe_fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.horizontal(),
        cadkit.at_z(arm_top_z),
        cadkit.longer_than(8.0)
    ),
    fillet_mm
)

part = safe_fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.vertical(),
        cadkit.z_between(arm_bottom_z - 0.2, arm_top_z + 0.2),
        cadkit.longer_than(20.0)
    ),
    2.2
)

part = safe_fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.vertical(),
        cadkit.z_between(-0.1, base_thickness_mm + 0.2),
        cadkit.longer_than(5.5)
    ),
    1.6
)

seat_hole_pos = scad.make_cylinder_rsolid(
    bearing_radius,
    arm_thickness_mm + 2.0,
    bottom_face_center=(0, arm_center_y - arm_thickness_mm / 2.0 - 1.0, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, seat_hole_pos)

seat_hole_neg = scad.make_cylinder_rsolid(
    bearing_radius,
    arm_thickness_mm + 2.0,
    bottom_face_center=(0, -arm_center_y - arm_thickness_mm / 2.0 - 1.0, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, seat_hole_neg)

mount_hole_radius = 2.75
mount_x = base_width_mm / 2.0 - 8.0
mount_y = base_depth_mm / 2.0 - 8.0

mount_positions = [
    (mount_x, mount_y),
    (-mount_x, mount_y),
    (mount_x, -mount_y),
    (-mount_x, -mount_y)
]

for p in mount_positions:
    h = scad.make_cylinder_rsolid(
        mount_hole_radius,
        base_thickness_mm + 2.0,
        bottom_face_center=(p[0], p[1], -1.0),
        axis=(0, 0, 1)
    )
    part = scad.cut_rsolid(part, h)

mount_chamfer = 0.65
for p in mount_positions:
    top_tool = scad.make_cone_rsolid(
        mount_hole_radius,
        mount_chamfer + 1.0,
        top_radius=mount_hole_radius + mount_chamfer,
        bottom_face_center=(p[0], p[1], base_thickness_mm - mount_chamfer),
        axis=(0, 0, 1)
    )
    part = scad.cut_rsolid(part, top_tool)

    bottom_tool = scad.make_cone_rsolid(
        mount_hole_radius + mount_chamfer,
        mount_chamfer + 1.0,
        top_radius=mount_hole_radius,
        bottom_face_center=(p[0], p[1], -1.0),
        axis=(0, 0, 1)
    )
    part = scad.cut_rsolid(part, bottom_tool)

seat_chamfer = 0.6

tool = scad.make_cone_rsolid(
    bearing_radius + seat_chamfer,
    1.6,
    top_radius=bearing_radius,
    bottom_face_center=(0, arm_center_y - arm_thickness_mm / 2.0 - 0.8, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, tool)

tool = scad.make_cone_rsolid(
    bearing_radius,
    1.6,
    top_radius=bearing_radius + seat_chamfer,
    bottom_face_center=(0, arm_center_y + arm_thickness_mm / 2.0 - 0.8, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, tool)

tool = scad.make_cone_rsolid(
    bearing_radius + seat_chamfer,
    1.6,
    top_radius=bearing_radius,
    bottom_face_center=(0, -arm_center_y - arm_thickness_mm / 2.0 - 0.8, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, tool)

tool = scad.make_cone_rsolid(
    bearing_radius,
    1.6,
    top_radius=bearing_radius + seat_chamfer,
    bottom_face_center=(0, -arm_center_y + arm_thickness_mm / 2.0 - 0.8, bearing_center_z),
    axis=(0, 1, 0)
)
part = scad.cut_rsolid(part, tool)

lip_outer_radius = bearing_radius + 2.6
lip_inner_radius = bearing_radius - 1.2
lip_height = 2.8

lip_outer_pos = make_annular_y(
    lip_outer_radius,
    lip_inner_radius,
    lip_height,
    arm_center_y + arm_thickness_mm / 2.0 - 1.0,
    bearing_center_z
)
part = scad.union_rsolid(part, lip_outer_pos)

lip_inner_pos = make_annular_y(
    lip_outer_radius,
    lip_inner_radius,
    lip_height,
    arm_center_y - arm_thickness_mm / 2.0 - lip_height + 1.0,
    bearing_center_z
)
part = scad.union_rsolid(part, lip_inner_pos)

lip_outer_neg = make_annular_y(
    lip_outer_radius,
    lip_inner_radius,
    lip_height,
    -arm_center_y - arm_thickness_mm / 2.0 - lip_height + 1.0,
    bearing_center_z
)
part = scad.union_rsolid(part, lip_outer_neg)

lip_inner_neg = make_annular_y(
    lip_outer_radius,
    lip_inner_radius,
    lip_height,
    -arm_center_y + arm_thickness_mm / 2.0 - 1.0,
    bearing_center_z
)
part = scad.union_rsolid(part, lip_inner_neg)

sleeve = make_annular_y(
    bearing_radius + 1.0,
    bearing_radius - 0.8,
    bearing_width_mm + 1.2,
    arm_center_y - bearing_width_mm / 2.0 - 0.6,
    bearing_center_z
)
part = scad.union_rsolid(part, sleeve)

part = safe_chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.any_of(
            cadkit.radius_near(lip_outer_radius),
            cadkit.radius_near(lip_inner_radius),
            cadkit.radius_near(mount_hole_radius)
        )
    ),
    0.25
)

bearing = cadkit.load_part("bearing_608zz", at=(0, 0, 0), align="center")
bearing = scad.rotate_shape(bearing, angle=90, axis=(1, 0, 0), origin=(0, 0, 0))
bearing = scad.translate_shape(bearing, vector=(0, arm_center_y, bearing_center_z))

part = scad.union_rsolid(part, bearing)

cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")