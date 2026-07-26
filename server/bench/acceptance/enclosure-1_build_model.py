import simplecadapi as scad
import cadkit

outer_width_mm = 100.0
outer_depth_mm = 70.0
outer_height_mm = 35.0
wall_thickness_mm = 2.5
corner_fillet_mm = 5.0
boss_diameter_mm = 8.0
boss_hole_diameter_mm = 2.5
boss_height_mm = 20.0

half_w = outer_width_mm / 2.0
half_d = outer_depth_mm / 2.0
boss_radius = boss_diameter_mm / 2.0
hole_radius = boss_hole_diameter_mm / 2.0

outer = scad.make_box_rsolid(
    outer_width_mm,
    outer_depth_mm,
    outer_height_mm,
    bottom_face_center=(0, 0, 0)
)

outer = cadkit.fillet(
    outer,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.vertical(),
        cadkit.longer_than(outer_height_mm - 2.0)
    ),
    corner_fillet_mm
)

part = cadkit.hollow(
    outer,
    wall_thickness_mm,
    cadkit.face_up()
)

floor_top_z = wall_thickness_mm
boss_bottom_z = floor_top_z - 1.0
boss_top_z = floor_top_z + boss_height_mm
boss_solid_height = boss_top_z - boss_bottom_z

boss_center_x = half_w - wall_thickness_mm - boss_radius + 1.0
boss_center_y = half_d - wall_thickness_mm - boss_radius + 1.0

boss_positions = [
    (boss_center_x, boss_center_y),
    (-boss_center_x, boss_center_y),
    (-boss_center_x, -boss_center_y),
    (boss_center_x, -boss_center_y)
]

for p in boss_positions:
    boss = scad.make_cylinder_rsolid(
        boss_radius,
        boss_solid_height,
        bottom_face_center=(p[0], p[1], boss_bottom_z),
        axis=(0, 0, 1)
    )
    part = scad.union_rsolid(part, boss)

blind_hole_depth = 12.0
hole_bottom_z = boss_top_z - blind_hole_depth
hole_cut_height = blind_hole_depth + 1.0

for p in boss_positions:
    hole = scad.make_cylinder_rsolid(
        hole_radius,
        hole_cut_height,
        bottom_face_center=(p[0], p[1], hole_bottom_z),
        axis=(0, 0, 1)
    )
    part = scad.cut_rsolid(part, hole)

part = cadkit.fillet(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.at_z(floor_top_z),
        cadkit.radius_near(boss_radius)
    ),
    0.8
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.at_z(boss_top_z),
        cadkit.radius_near(boss_radius)
    ),
    0.5
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.at_z(boss_top_z),
        cadkit.radius_near(hole_radius)
    ),
    0.35
)

part = cadkit.chamfer(
    part,
    cadkit.any_of(
        cadkit.all_of(
            cadkit.lines(),
            cadkit.horizontal(),
            cadkit.at_z(outer_height_mm),
            cadkit.longer_than(20.0)
        ),
        cadkit.all_of(
            cadkit.circles(),
            cadkit.at_z(outer_height_mm),
            cadkit.radius_near(corner_fillet_mm)
        ),
        cadkit.all_of(
            cadkit.circles(),
            cadkit.at_z(outer_height_mm),
            cadkit.radius_near(corner_fillet_mm - wall_thickness_mm)
        )
    ),
    0.6
)

part = cadkit.chamfer(
    part,
    cadkit.any_of(
        cadkit.all_of(
            cadkit.lines(),
            cadkit.horizontal(),
            cadkit.at_z(0.0),
            cadkit.longer_than(20.0)
        ),
        cadkit.all_of(
            cadkit.circles(),
            cadkit.at_z(0.0),
            cadkit.radius_near(corner_fillet_mm)
        )
    ),
    0.45
)

cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")