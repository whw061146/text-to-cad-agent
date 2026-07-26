#!/usr/bin/env python
"""把 bench 跑出来的模型渲染成验收报告。

用法（渲染需要 miniconda 的 pybullet/PIL，几何统计需要 .venv 的 cadquery，
所以分两步跑，本脚本自动分派）：

    ../.venv/bin/python bench/make_report.py --stats     # 几何统计 → stats.json
    <miniconda>/bin/python bench/make_report.py --render # 渲染 → PNG + 汇总图

产出 bench/acceptance/：每个模型一张 PNG、一张对比总图、README.md（含路径）。
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

HERE = Path(__file__).parent
WORK = HERE / ".work"
OUT = HERE / "acceptance"
STATS = OUT / "stats.json"


def collect_stats() -> dict:
    """需要 .venv（cadquery + trimesh）。"""
    import numpy as np
    import trimesh

    rows = {}
    for d in sorted(WORK.iterdir()):
        stl = d / "model.stl"
        if not stl.is_file():
            rows[d.name] = {"ok": False, "note": "没有产出 model.stl"}
            continue

        row: dict = {"ok": True, "dir": str(d)}
        m = trimesh.load(stl, force="mesh")
        ang = m.face_adjacency_angles
        row.update(
            faces=len(m.faces),
            watertight=bool(m.is_watertight),
            components=int(m.body_count),
            volume_cm3=round(float(m.volume) / 1000.0, 1) if m.is_volume else None,
            bbox_mm=[round(float(x), 1) for x in m.extents],
            sharp_ratio=round(float((ang >= np.radians(60)).sum()) / len(ang), 4)
            if len(ang) else None,
        )

        step = d / "model.step"
        if step.is_file():
            try:
                import cadquery as cq
                shape = cq.importers.importStep(str(step)).val()
                kinds: dict[str, int] = {}
                for f in shape.Faces():
                    kinds[f.geomType()] = kinds.get(f.geomType(), 0) + 1
                row["step_faces"] = kinds
                row["fillet_evidence"] = kinds.get("TORUS", 0) + kinds.get("CONE", 0)
            except Exception as exc:
                row["step_faces"] = f"err:{type(exc).__name__}"

        rep = d / "cadkit_report.json"
        if rep.is_file():
            try:
                data = json.loads(rep.read_text(encoding="utf-8"))
                row["cadkit_warnings"] = data.get("warnings", [])
                row["std_parts"] = [p["part_id"] for p in data.get("std_parts", [])]
            except Exception:
                pass

        res = d / "result.json"
        if res.is_file():
            try:
                row["attempts"] = json.loads(res.read_text(encoding="utf-8")).get("attempts")
            except Exception:
                pass

        rows[d.name] = row
    return rows


def render_all(stats: dict) -> list[str]:
    """需要 miniconda（pybullet + PIL）。"""
    import numpy as np
    import pybullet as p
    from PIL import Image, ImageDraw

    W, H = 520, 460
    shots = []
    for name, row in sorted(stats.items()):
        if not row.get("ok"):
            continue
        stl = Path(row["dir"]) / "model.stl"
        span = max(row["bbox_mm"]) or 100.0
        dist = span * 2.0

        cid = p.connect(p.DIRECT)
        vs = p.createVisualShape(p.GEOM_MESH, fileName=str(stl),
                                 rgbaColor=[0.66, 0.68, 0.71, 1], physicsClientId=cid)
        p.createMultiBody(baseVisualShapeIndex=vs, physicsClientId=cid)
        eye = [dist * 0.75, -dist * 0.65, dist * 0.55]
        view = p.computeViewMatrix(eye, [0, 0, span * 0.18], [0, 0, 1])
        proj = p.computeProjectionMatrixFOV(42, W / H, 0.1, dist * 6)
        _, _, rgb, _, _ = p.getCameraImage(W, H, view, proj, shadow=1,
                                           lightDirection=[1, -1, 1.5],
                                           renderer=p.ER_TINY_RENDERER,
                                           physicsClientId=cid)
        p.disconnect(physicsClientId=cid)

        img = Image.fromarray(np.reshape(rgb, (H, W, 4))[:, :, :3].astype(np.uint8))
        path = OUT / f"{name}.png"
        img.save(path)
        shots.append(name)

    # 汇总对比图
    if shots:
        cols = min(3, len(shots))
        rows_n = (len(shots) + cols - 1) // cols
        sheet = Image.new("RGB", (W * cols, (H + 34) * rows_n), "white")
        draw = ImageDraw.Draw(sheet)
        for i, name in enumerate(shots):
            r, c = divmod(i, cols)
            sheet.paste(Image.open(OUT / f"{name}.png"), (c * W, r * (H + 34) + 34))
            s = stats[name]
            label = (f"{name}  {s['bbox_mm'][0]}x{s['bbox_mm'][1]}x{s['bbox_mm'][2]}mm  "
                     f"sharp {s['sharp_ratio']:.0%}" if s.get("sharp_ratio") is not None else name)
            draw.text((c * W + 12, r * (H + 34) + 10), label, fill="black")
        sheet.save(OUT / "_all.png")
    return shots


def write_readme(stats: dict) -> None:
    lines = ["# 建模验收报告", "",
             f"共 {len(stats)} 个用例。总览图：`bench/acceptance/_all.png`", "",
             "| 用例 | 校验 | 重试 | 包围盒(mm) | 体积 | 锐边占比 | 圆角证据 | 渲染图 | 模型路径 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, s in sorted(stats.items()):
        if not s.get("ok"):
            lines.append(f"| {name} | ✗ {s.get('note','')} | - | - | - | - | - | - | - |")
            continue
        bbox = "×".join(str(x) for x in s["bbox_mm"])
        sharp = f"{s['sharp_ratio']:.1%}" if s.get("sharp_ratio") is not None else "-"
        ok = "✓ 水密" if s["watertight"] and s["components"] == 1 else "✗"
        lines.append(
            f"| {name} | {ok} | {s.get('attempts','-')} | {bbox} | "
            f"{s.get('volume_cm3','-')}cm³ | {sharp} | "
            f"{s.get('fillet_evidence','-')} 个圆角/倒角面 | "
            f"`acceptance/{name}.png` | `{Path(s['dir']).relative_to(HERE.parent.parent)}/` |")

    lines += ["", "## 说明", "",
              "- **锐边占比**：夹角 ≥60° 的边长占比。纯方块圆柱拼接接近 100%，越低越像加工件。",
              "- **圆角证据**：STEP 里 TORUS + CONE 面的数量。只有真圆角/倒角才会产生 TORUS。",
              "- 每个目录里有 `build_model.py`（生成的代码）、`model.stl`、`model.step`。", ""]

    warn_rows = [(n, s) for n, s in sorted(stats.items())
                 if s.get("cadkit_warnings") or s.get("std_parts")]
    if warn_rows:
        lines += ["## cadkit 运行记录", ""]
        for n, s in warn_rows:
            if s.get("std_parts"):
                lines.append(f"- **{n}** 用了标准件：{'、'.join(s['std_parts'])}")
            for w in s.get("cadkit_warnings", []):
                lines.append(f"- **{n}** ⚠ {w}")
        lines.append("")

    (OUT / "README.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--render", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)

    if args.stats:
        stats = collect_stats()
        STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
        # 顺手把生成的代码拷进来，验收时能直接看模型是怎么建的
        for name, s in stats.items():
            src = Path(s["dir"]) / "build_model.py" if s.get("ok") else None
            if src and src.is_file():
                shutil.copy(src, OUT / f"{name}_build_model.py")
        write_readme(stats)
        print(f"统计完成 {len(stats)} 个 → {STATS}")
    if args.render:
        stats = json.loads(STATS.read_text(encoding="utf-8"))
        shots = render_all(stats)
        print(f"渲染完成 {len(shots)} 个 → {OUT}")
