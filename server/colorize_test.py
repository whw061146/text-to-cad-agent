#!/usr/bin/env python
"""colorize.apply_plan_colors 单测：装配上色 + 单体上色 + 无色不动。"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).parent))
from colorize import apply_plan_colors


def _make_assembly(tmp: Path):
    parts = tmp / "parts"
    parts.mkdir()
    for name, dx in (("base", 0), ("cap", 30)):
        box = trimesh.creation.box(extents=(10, 10, 10))
        box.apply_translation((dx, 0, 0))
        box.export(parts / f"{name}.stl")
    (tmp / "assembly.json").write_text(json.dumps({
        "parts": [
            {"id": "base", "desc": "底座", "mesh": "parts/base.stl"},
            {"id": "cap", "desc": "顶盖", "mesh": "parts/cap.stl"},
        ],
    }), encoding="utf-8")


def test_assembly_colored():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _make_assembly(tmp)
        plan = {"palette": ["#C81E1E", "#1E3CC8"],
                "parts": [{"id": "base", "color": "#C81E1E"},
                          {"id": "cap", "color": "#1E3CC8"}]}
        created = apply_plan_colors(tmp, plan)
        assert created == ["model.glb"]
        doc = json.loads((tmp / "assembly.json").read_text(encoding="utf-8"))
        assert doc["parts"][0]["color"] == "#C81E1E"
        assert doc["parts"][1]["color"] == "#1E3CC8"
        scene = trimesh.load(tmp / "model.glb")
        # GLB 里两件几何、材质基色分别接近红/蓝
        base_colors = []
        for g in scene.geometry.values():
            f = np.asarray(g.visual.material.baseColorFactor, dtype=float)[:3]
            base_colors.append(tuple((f * 255 if f.max() <= 1.0 else f).round()))
        assert any(c[0] > 150 and c[2] < 100 for c in base_colors), base_colors   # 红件
        assert any(c[2] > 150 and c[0] < 100 for c in base_colors), base_colors   # 蓝件


def test_single_body_colored():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        trimesh.creation.box(extents=(10, 10, 10)).export(tmp / "model.stl")
        created = apply_plan_colors(tmp, {"palette": ["#22AA55"], "color": "#22AA55"})
        assert created == ["model.glb"]
        assert (tmp / "model.glb").is_file()


def test_no_colors_noop():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        _make_assembly(tmp)
        before = (tmp / "assembly.json").read_text(encoding="utf-8")
        assert apply_plan_colors(tmp, {"summary": "x"}) == []
        assert (tmp / "assembly.json").read_text(encoding="utf-8") == before
        assert not (tmp / "model.glb").exists()


if __name__ == "__main__":
    test_assembly_colored()
    test_single_body_colored()
    test_no_colors_noop()
    print("colorize tests ok")
