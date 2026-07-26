"""post-build 配色：把 plan 里的颜色合并进 assembly.json 并导出有色 GLB。

放在构建成功之后由服务端确定性执行，不依赖模型生成的建模代码写对颜色。
任何失败只损失 GLB 产物，绝不影响 STL/STEP 交付。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import trimesh

HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _rgba(hexc: str) -> list[float]:
    return [int(hexc[1:3], 16) / 255, int(hexc[3:5], 16) / 255,
            int(hexc[5:7], 16) / 255, 1.0]


def _colored(mesh_path: Path, hexc: str) -> trimesh.Trimesh:
    mesh = trimesh.load(mesh_path, force="mesh")
    mesh.visual = trimesh.visual.TextureVisuals(
        material=trimesh.visual.material.PBRMaterial(
            baseColorFactor=_rgba(hexc), metallicFactor=0.2, roughnessFactor=0.5))
    return mesh


def apply_plan_colors(object_dir: Path, plan: dict) -> list[str]:
    """按 plan 配色产出 model.glb 并回写 assembly.json 的每件 color。

    返回新建文件名列表；plan 无颜色信息返回 [] 且不动任何文件。
    """
    plan = plan or {}
    palette = [c for c in (plan.get("palette") or [])
               if isinstance(c, str) and HEX_RE.match(c)]
    part_colors = {p.get("id"): p.get("color") for p in (plan.get("parts") or [])
                   if isinstance(p.get("color"), str) and HEX_RE.match(p.get("color", ""))}
    single = plan.get("color") if isinstance(plan.get("color"), str) else None
    if single and not HEX_RE.match(single):
        single = None
    if not palette and not part_colors and not single:
        return []

    try:
        asm_path = object_dir / "assembly.json"
        if asm_path.is_file():
            doc = json.loads(asm_path.read_text(encoding="utf-8"))
            scene = trimesh.Scene()
            for i, part in enumerate(doc.get("parts") or []):
                color = part_colors.get(part.get("id")) or (
                    palette[i % len(palette)] if palette else None)
                if not color:
                    continue
                part["color"] = color
                mesh_file = object_dir / (part.get("mesh") or "")
                if mesh_file.is_file():
                    scene.add_geometry(_colored(mesh_file, color),
                                       node_name=str(part.get("id", i)))
            if not len(scene.geometry):
                return []
            scene.export(object_dir / "model.glb")
            asm_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            return ["model.glb"]

        color = single or (palette[0] if palette else None)
        stl = object_dir / "model.stl"
        if color and stl.is_file():
            _colored(stl, color).export(object_dir / "model.glb")
            return ["model.glb"]
        return []
    except Exception:  # noqa: BLE001 - 配色失败不阻塞交付
        return []
