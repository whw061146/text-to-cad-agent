import simplecadapi as scad
import cadkit

plate_width = 80.0
plate_depth = 60.0
plate_thickness = 8.0
boss_outer_diameter = 28.0
boss_outer_radius = boss_outer_diameter / 2.0
boss_height = 18.0
bore_diameter = 22.0
bore_radius = bore_diameter / 2.0
bolt_spacing_x = 60.0
bolt_spacing_y = 40.0
corner_fillet = 5.0
boss_root_fillet = 2.0

m3_clearance_radius = 1.7
screw_head_height_m3 = 3.0
screw_sink = 0.6

plate = scad.make_box_rsolid(
    plate_width,
    plate_depth,
    plate_thickness,
    bottom_face_center=(0.0, 0.0, 0.0)
)

boss = scad.make_cylinder_rsolid(
    boss_outer_radius,
    boss_height + 1.0,
    bottom_face_center=(0.0, 0.0, plate_thickness - 1.0)
)

part = scad.union_rsolid(plate, boss)

bore_tool = scad.make_cylinder_rsolid(
    bore_radius,
    plate_thickness + boss_height + 2.0,
    bottom_face_center=(0.0, 0.0, -1.0)
)
part = scad.cut_rsolid(part, bore_tool)

bolt_positions = [
    (-bolt_spacing_x / 2.0, -bolt_spacing_y / 2.0),
    ( bolt_spacing_x / 2.0, -bolt_spacing_y / 2.0),
    (-bolt_spacing_x / 2.0,  bolt_spacing_y / 2.0),
    ( bolt_spacing_x / 2.0,  bolt_spacing_y / 2.0)
]

for x, y in bolt_positions:
    hole_tool = scad.make_cylinder_rsolid(
        m3_clearance_radius,
        plate_thickness + 2.0,
        bottom_face_center=(x, y, -1.0)
    )
    part = scad.cut_rsolid(part, hole_tool)

for x, y in bolt_positions:
    screw = cadkit.load_part(
        "iso4762_socket_head_cap_screw_m3x12",
        at=(x, y, plate_thickness + screw_head_height_m3 - screw_sink),
        align="top"
    )
    part = scad.union_rsolid(part, screw)

part = cadkit.fillet(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.vertical(),
        cadkit.z_between(0.0, plate_thickness),
        cadkit.longer_than(7.5)
    ),
    corner_fillet
)

part = cadkit.fillet(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.at_z(plate_thickness),
        cadkit.radius_near(boss_outer_radius)
    ),
    boss_root_fillet
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.lines(),
        cadkit.horizontal(),
        cadkit.any_of(
            cadkit.at_z(0.0),
            cadkit.at_z(plate_thickness)
        ),
        cadkit.longer_than(15.0)
    ),
    0.5
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.at_z(plate_thickness + boss_height),
        cadkit.radius_near(boss_outer_radius)
    ),
    0.6
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.radius_near(bore_radius)
    ),
    0.6
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        cadkit.radius_near(m3_clearance_radius)
    ),
    0.35
)

cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")