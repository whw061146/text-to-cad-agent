import simplecadapi as scad
import cadkit
import math

outer_diameter_mm = 120
center_bore_diameter_mm = 50
thickness_mm = 12
bolt_circle_diameter_mm = 90
bolt_hole_diameter_mm = 9
bolt_hole_count = 6
outer_edge_fillet_mm = 2
bore_chamfer_mm = 1

outer_radius = outer_diameter_mm / 2.0
center_bore_radius = center_bore_diameter_mm / 2.0
bolt_circle_radius = bolt_circle_diameter_mm / 2.0
bolt_hole_radius = bolt_hole_diameter_mm / 2.0

part = scad.make_cylinder_rsolid(
    radius=outer_radius,
    height=thickness_mm,
    bottom_face_center=(0, 0, 0),
    axis=(0, 0, 1)
)

center_bore = scad.make_cylinder_rsolid(
    radius=center_bore_radius,
    height=thickness_mm + 2,
    bottom_face_center=(0, 0, -1),
    axis=(0, 0, 1)
)
part = scad.cut_rsolid(part, center_bore)

for i in range(bolt_hole_count):
    angle = 2.0 * math.pi * i / bolt_hole_count
    x = bolt_circle_radius * math.cos(angle)
    y = bolt_circle_radius * math.sin(angle)
    bolt_hole = scad.make_cylinder_rsolid(
        radius=bolt_hole_radius,
        height=thickness_mm + 2,
        bottom_face_center=(x, y, -1),
        axis=(0, 0, 1)
    )
    part = scad.cut_rsolid(part, bolt_hole)

top_or_bottom = cadkit.any_of(
    cadkit.at_z(0),
    cadkit.at_z(thickness_mm)
)

part = cadkit.fillet(
    part,
    cadkit.all_of(
        cadkit.circles(),
        top_or_bottom,
        cadkit.radius_near(outer_radius)
    ),
    outer_edge_fillet_mm
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        top_or_bottom,
        cadkit.radius_near(center_bore_radius)
    ),
    bore_chamfer_mm
)

part = cadkit.chamfer(
    part,
    cadkit.all_of(
        cadkit.circles(),
        top_or_bottom,
        cadkit.radius_near(bolt_hole_radius)
    ),
    0.5
)

cadkit.export_stl(part, "model.stl")
scad.export_step(part, "model.step")