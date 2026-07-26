import simplecadapi as scad
import cadkit
import math

wire_diameter_mm = 2.0
wire_radius_mm = wire_diameter_mm / 2.0
coil_mean_diameter_mm = 20.0
coil_mean_radius_mm = coil_mean_diameter_mm / 2.0
free_length_mm = 60.0
active_coils = 6.0
pitch_mm = 9.0

z_extra_mm = 2.0 * wire_radius_mm
sweep_height_mm = free_length_mm + 2.0 * z_extra_mm
sweep_start_z_mm = -z_extra_mm
turns = sweep_height_mm / pitch_mm

def _shift_to_grinding_span(shape):
    return scad.translate_shape(shape, vector=(0.0, 0.0, sweep_start_z_mm))

def make_spring_core():
    profile_radial = scad.make_circle_rwire(
        center=(coil_mean_radius_mm, 0.0, sweep_start_z_mm),
        radius=wire_radius_mm,
        normal=(1.0, 0.0, 0.0)
    )
    profile_tangent = scad.make_circle_rwire(
        center=(coil_mean_radius_mm, 0.0, sweep_start_z_mm),
        radius=wire_radius_mm,
        normal=(0.0, 1.0, 0.0)
    )

    try:
        return scad.helical_sweep_rsolid(
            profile_radial,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        )
    except Exception:
        pass

    try:
        return scad.helical_sweep_rsolid(
            profile_tangent,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        )
    except Exception:
        pass

    try:
        return scad.helical_sweep_rsolid(
            profile_radial,
            radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        )
    except Exception:
        pass

    try:
        return scad.helical_sweep_rsolid(
            profile_tangent,
            radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        )
    except Exception:
        pass

    try:
        return scad.helical_sweep_rsolid(
            profile_wire=profile_radial,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        )
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            wire_radius=wire_radius_mm,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        ))
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            section_radius=wire_radius_mm,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        ))
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            profile_radius=wire_radius_mm,
            helix_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        ))
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            wire_diameter=wire_diameter_mm,
            coil_mean_diameter=coil_mean_diameter_mm,
            pitch=pitch_mm,
            height=sweep_height_mm
        ))
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            wire_radius=wire_radius_mm,
            coil_radius=coil_mean_radius_mm,
            pitch=pitch_mm,
            turns=turns
        ))
    except Exception:
        pass

    try:
        return _shift_to_grinding_span(scad.helical_sweep_rsolid(
            wire_radius_mm,
            coil_mean_radius_mm,
            pitch_mm,
            sweep_height_mm
        ))
    except Exception:
        pass

    return _shift_to_grinding_span(scad.helical_sweep_rsolid(
        coil_mean_radius_mm,
        pitch_mm,
        sweep_height_mm,
        wire_radius_mm
    ))

spring = make_spring_core()

lower_grind = scad.make_box_rsolid(
    80.0, 80.0, 20.0,
    bottom_face_center=(0.0, 0.0, -20.0)
)
spring = scad.cut_rsolid(spring, lower_grind)

upper_grind = scad.make_box_rsolid(
    80.0, 80.0, 20.0,
    bottom_face_center=(0.0, 0.0, free_length_mm)
)
spring = scad.cut_rsolid(spring, upper_grind)

spring = cadkit.chamfer(
    spring,
    cadkit.all_of(
        cadkit.any_of(cadkit.lines(), cadkit.circles()),
        cadkit.any_of(cadkit.at_z(0.0), cadkit.at_z(free_length_mm)),
        cadkit.shorter_than(8.0)
    ),
    0.08
)

cadkit.export_stl(spring, "model.stl")
scad.export_step(spring, "model.step")