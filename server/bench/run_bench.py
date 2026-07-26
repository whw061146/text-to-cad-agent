#!/usr/bin/env python
"""造型质量回归基准。

用固定 spec 直接驱动 generator（绕开 planner 的随机性），跑改前/改后对比。
长期价值大于单次改造本身：以后任何改速查表、改 prompt 的动作，
都能先跑一遍再上线，而不是靠感觉。

用法:
    python bench/run_bench.py                 # 跑全部用例（改后）
    python bench/run_bench.py --baseline      # 关掉精加工与标准件跑基线
    python bench/run_bench.py --case flange   # 只跑一个
    python bench/run_bench.py --repeat 3      # 每例重复 3 次

产出 bench/results/<label>.csv，字段见 FIELDS。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import generator  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CASES_FILE = Path(__file__).parent / "cases.json"
RESULTS = Path(__file__).parent / "results"
WORK = Path(__file__).parent / ".work"

FIELDS = ["case", "tier", "run", "ok", "attempts", "seconds", "faces", "watertight",
          "components", "volume_cm3", "sharp_ratio", "torus", "cone", "cylinder",
          "plane", "fillet_faces", "std_parts", "warnings", "summary"]


def geometry_metrics(object_dir: Path) -> dict:
    """从产物量化造型质量。主指标走 STEP——它保留 B-rep，能直接数出真实圆角面；
    STL 上一切都是三角形，只能做启发式猜测。"""
    out = {k: "" for k in ("faces", "watertight", "components", "volume_cm3",
                           "sharp_ratio", "torus", "cone", "cylinder", "plane",
                           "fillet_faces")}
    stl = object_dir / "model.stl"
    if stl.exists():
        try:
            import numpy as np
            import trimesh
            m = trimesh.load(stl, force="mesh")
            ang = m.face_adjacency_angles
            out.update(faces=len(m.faces), watertight=m.is_watertight,
                       components=m.body_count,
                       volume_cm3=round(m.volume / 1000.0, 2) if m.is_volume else "",
                       sharp_ratio=round(float((ang >= np.radians(60)).sum()) / len(ang), 4)
                       if len(ang) else "")
        except Exception as exc:
            out["faces"] = f"err:{type(exc).__name__}"

    step = object_dir / "model.step"
    if step.exists():
        try:
            import cadquery as cq
            shape = cq.importers.importStep(str(step)).val()
            kinds: dict[str, int] = {}
            for f in shape.Faces():
                kinds[f.geomType()] = kinds.get(f.geomType(), 0) + 1
            bb = shape.BoundingBox()
            smallest = min(bb.xlen, bb.ylen, bb.zlen)
            # 小半径的圆柱/环面 = 圆角、倒角或孔壁，是"精加工存在"的直接证据
            fillet_like = 0
            for f in shape.Faces():
                if f.geomType() not in ("CYLINDER", "TORUS"):
                    continue
                try:
                    r = f._geomAdaptor().Cylinder().Radius() if f.geomType() == "CYLINDER" else 0.0
                except Exception:
                    r = 0.0
                if f.geomType() == "TORUS" or (0 < r < smallest * 0.5):
                    fillet_like += 1
            out.update(torus=kinds.get("TORUS", 0), cone=kinds.get("CONE", 0),
                       cylinder=kinds.get("CYLINDER", 0), plane=kinds.get("PLANE", 0),
                       fillet_faces=fillet_like)
        except Exception as exc:
            out["torus"] = f"err:{type(exc).__name__}"
    return out


def cadkit_report(object_dir: Path) -> tuple[int, int]:
    path = object_dir / "cadkit_report.json"
    if not path.exists():
        return 0, 0
    try:
        rep = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0, 0
    return len(rep.get("std_parts", [])), len(rep.get("warnings", []))


async def run_case(case: dict, run_idx: int) -> dict:
    object_dir = WORK / f"{case['id']}-{run_idx}"
    if object_dir.exists():
        shutil.rmtree(object_dir)
    object_dir.mkdir(parents=True)

    started = time.time()
    try:
        result = await generator.generate(object_dir, case["spec"], lambda _e: None)
    except Exception as exc:
        result = {"status": "error", "attempts": 0,
                  "summary": f"{type(exc).__name__}: {exc}"[:180]}
    elapsed = time.time() - started

    std_parts, warns = cadkit_report(object_dir)
    row = {
        "case": case["id"], "tier": case.get("tier", ""), "run": run_idx,
        "ok": result.get("status") == "ok", "attempts": result.get("attempts", ""),
        "seconds": round(elapsed, 1), "std_parts": std_parts, "warnings": warns,
        "summary": str(result.get("summary", ""))[:120],
    }
    row.update(geometry_metrics(object_dir))
    return row


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", help="只跑指定 id")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--baseline", action="store_true",
                    help="关掉精加工与标准件，跑改前基线")
    ap.add_argument("--label", default=None)
    args = ap.parse_args()

    if args.baseline:
        # 用同一套代码跑基线，比 checkout 旧版本更干净——排除了其他改动的干扰
        os.environ["T2C_ALLOW_FINISHING"] = "0"
        os.environ["T2C_STDPARTS"] = "0"

    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
        if not cases:
            print(f"没有 id 为 {args.case} 的用例")
            return 1

    label = args.label or ("baseline" if args.baseline else "current")
    RESULTS.mkdir(exist_ok=True)
    out_path = RESULTS / f"{label}.csv"

    rows = []
    total = len(cases) * args.repeat
    n = 0
    for run_idx in range(1, args.repeat + 1):
        for case in cases:
            n += 1
            print(f"[{n}/{total}] {case['id']} run{run_idx} ...", flush=True)
            row = await run_case(case, run_idx)
            rows.append(row)
            print(f"    ok={row['ok']} attempts={row['attempts']} "
                  f"{row['seconds']}s 圆角面={row['fillet_faces']} "
                  f"锐边={row['sharp_ratio']}", flush=True)

    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    ok = sum(1 for r in rows if r["ok"])
    att = [r["attempts"] for r in rows if isinstance(r["attempts"], int)]
    fil = [r["fillet_faces"] for r in rows if isinstance(r["fillet_faces"], int)]
    shp = [r["sharp_ratio"] for r in rows if isinstance(r["sharp_ratio"], float)]
    print(f"\n=== {label} ===")
    print(f"通过率      {ok}/{len(rows)} = {ok / len(rows):.1%}")
    if att:
        print(f"平均重试    {sum(att) / len(att):.2f}")
    if fil:
        print(f"平均圆角面  {sum(fil) / len(fil):.1f}   有圆角的占比 "
              f"{sum(1 for x in fil if x > 0) / len(fil):.1%}")
    if shp:
        print(f"平均锐边占比 {sum(shp) / len(shp):.1%}")
    print(f"写出 {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
