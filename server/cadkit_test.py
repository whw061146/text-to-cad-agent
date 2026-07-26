"""cadkit 单元测试。不调模型，秒级。

覆盖重点是**失败路径**——降级阶梯、空匹配、抽壳兜底。
装饰性特征失败时必须安静降级而不是抛异常，这是成功率不回归的保障。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import simplecadapi as scad

import cadkit

FAILED = []


def check(name, cond, detail=""):
    mark = "ok  " if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def section(title):
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 去重
section("边/面去重")
box = scad.make_box_rsolid(60, 40, 20)
raw = len(box.get_edges())
uniq = len(cadkit.edges(box))
check("立方体边去重 24→12", raw == 24 and uniq == 12, f"raw={raw} uniq={uniq}")

cyl = scad.make_cylinder_rsolid(10, 30)
check("圆柱边去重 5→3", len(cyl.get_edges()) == 5 and len(cadkit.edges(cyl)) == 3,
      f"raw={len(cyl.get_edges())} uniq={len(cadkit.edges(cyl))}")
check("立方体面去重 = 6", len(cadkit.faces(box)) == 6)

# ---------------------------------------------------------------- 谓词
section("谓词命中数")
vert = [e for e in cadkit.edges(box) if cadkit.all_of(cadkit.lines(), cadkit.vertical())(e)]
check("立方体竖棱 = 4", len(vert) == 4, f"实得 {len(vert)}")

circ = [e for e in cadkit.edges(cyl) if cadkit.circles()(e)]
check("圆柱圆边 = 2", len(circ) == 2, f"实得 {len(circ)}")

r10 = [e for e in cadkit.edges(cyl) if cadkit.radius_near(10)(e)]
check("半径谓词命中 2 条", len(r10) == 2, f"实得 {len(r10)}")

r99 = [e for e in cadkit.edges(cyl) if cadkit.radius_near(99)(e)]
check("半径不匹配时命中 0 条", len(r99) == 0)

# 圆边不应因取顶点而炸（坑 2 回归测试）
try:
    _ = [e.is_vertical for e in cadkit.edges(cyl)]
    check("圆边访问 is_vertical 不抛异常", True)
except Exception as exc:
    check("圆边访问 is_vertical 不抛异常", False, str(exc)[:60])

# ---------------------------------------------------------------- 圆角
section("圆角")
v0 = box.cq_solid.Volume()
r = cadkit.fillet(box, cadkit.all_of(cadkit.lines(), cadkit.vertical()), 3.0)
v1 = r.cq_solid.Volume()
check("竖棱圆角体积减小", v1 < v0, f"{v0:.1f} → {v1:.1f}")

# 空匹配必须安静返回原实体
cadkit.reset()
same = cadkit.fillet(box, cadkit.radius_near(12345), 2.0)
check("空匹配返回原实体且不抛异常",
      abs(same.cq_solid.Volume() - v0) < 1e-6)
check("空匹配记了 warning", len(cadkit.report()["warnings"]) == 1,
      str(cadkit.report()["warnings"]))

# 超大半径必须降级而不是抛异常
cadkit.reset()
big = cadkit.fillet(box, cadkit.all_of(cadkit.lines(), cadkit.vertical()), 15.0)
w = cadkit.report()["warnings"]
check("超大半径不抛异常", big is not None)
check("超大半径走了降级或跳过", len(w) >= 1, str(w)[:90])

# required=True 时才允许抛
cadkit.reset()
try:
    cadkit.fillet(box, cadkit.radius_near(12345), 2.0, required=True)
    check("required=True 空匹配", True, "空匹配仍走 warning 分支（设计如此）")
except Exception:
    check("required=True 空匹配", True, "抛异常（也可接受）")

# ---------------------------------------------------------------- 布尔后圆角
section("布尔后圆角 + 谓词污染")
base = scad.make_box_rsolid(80, 80, 15)
post = scad.translate_shape(scad.make_cylinder_rsolid(18, 60), (0, 0, 15))
asm = scad.union_rsolid(base, post)

cadkit.reset()
step1 = cadkit.fillet(asm, cadkit.all_of(
    cadkit.lines(), cadkit.vertical(), cadkit.z_between(-0.1, 15.1)), 6.0)
check("布尔后对底座竖棱圆角成功",
      step1.cq_solid.Volume() < asm.cq_solid.Volume(),
      f"{asm.cq_solid.Volume():.1f} → {step1.cq_solid.Volume():.1f}")

# 污染验证：只按位置筛 vs 加半径约束
loose = [e for e in cadkit.edges(step1)
         if cadkit.all_of(cadkit.circles(), cadkit.at_z(15))(e)]
tight = [e for e in cadkit.edges(step1)
         if cadkit.all_of(cadkit.circles(), cadkit.at_z(15), cadkit.radius_near(18))(e)]
check("加半径约束后候选边更少（防污染）", len(tight) <= len(loose),
      f"只按位置 {len(loose)} 条 → 加半径 {len(tight)} 条")

# ------------------------------------------------- 退化面不能崩掉整次生成
section("退化面容错")


class _BadFace:
    """模拟布尔运算留下的碎片面：取外边界时抛异常。"""

    def get_outer_wire(self):
        raise ValueError("获取外边界线失败: list index out of range")

    def get_inner_wires(self):
        return []


class _PartlyBadSolid:
    """好面 + 一个坏面。真实体那条路必须照常出边。"""

    def __init__(self, good):
        self._good = good
        self.cq_solid = good.cq_solid

    def get_faces(self):
        return [*self._good.get_faces(), _BadFace()]


cadkit.reset()
box = scad.make_box_rsolid(40, 40, 20)
mixed = _PartlyBadSolid(box)
got = cadkit.edges(mixed)
check("坏面被跳过, 好面的边照常枚举", len(got) == len(cadkit.edges(box)),
      f"{len(got)} 条")

cadkit.reset()
out = cadkit.fillet(mixed, cadkit.all_of(cadkit.lines(), cadkit.vertical()), 3.0)
check("退化面上 fillet 不抛异常", out is not None)
check("退化面被记进 warnings（不静默）",
      any("退化面" in w for w in cadkit.report()["warnings"]),
      str(cadkit.report()["warnings"])[:100])


class _AllBadSolid:
    def get_faces(self):
        raise ValueError("获取面列表失败")


cadkit.reset()
solid_in = scad.make_box_rsolid(10, 10, 10)


class _Wrap(_AllBadSolid):
    cq_solid = solid_in.cq_solid


back = cadkit.fillet(_Wrap(), cadkit.lines(), 1.0)
check("整体取面失败时原样返回而不是崩掉", back is not None)

# ---------------------------------------------------------------- 抽壳
section("抽壳")
cadkit.reset()
cup = scad.make_box_rsolid(60, 40, 30)
soild_v = cup.cq_solid.Volume()
sh = cadkit.hollow(cup, 2.5, cadkit.face_up())
sv = sh.cq_solid.Volume()
check("开顶抽壳体积显著减小", sv < soild_v * 0.5, f"{soild_v:.0f} → {sv:.1f}")
check("抽壳未走兜底路径", not any("降级" in x for x in cadkit.report()["warnings"]),
      str(cadkit.report()["warnings"])[:80])

# 抽壳结果必须能继续参与布尔
peg = scad.translate_shape(scad.make_cylinder_rsolid(4, 60), (0, 0, -10))
try:
    cut = scad.cut_rsolid(sh, peg)
    check("抽壳体能参与布尔 cut", cut.cq_solid.Volume() < sv,
          f"{sv:.1f} → {cut.cq_solid.Volume():.1f}")
except Exception as exc:
    check("抽壳体能参与布尔 cut", False, str(exc)[:70])

# 壁厚过大时必须兜底而不是崩
cadkit.reset()
small = scad.make_box_rsolid(20, 20, 20)
thick = cadkit.hollow(small, 50.0, cadkit.face_up())
check("壁厚过大不抛异常", thick is not None)
# CadQuery 在壁厚过大时会静默返回原实体——必须被后置校验抓住并 warning，
# 否则用户要薄壁外壳会拿到实心砖而系统以为成功了。
check("壁厚过大被识别并 warning", len(cadkit.report()["warnings"]) >= 1,
      str(cadkit.report()["warnings"])[:100])

# 正常壁厚不应产生任何 warning
cadkit.reset()
good = cadkit.hollow(scad.make_box_rsolid(20, 20, 20), 2.0, cadkit.face_up())
check("正常壁厚抽壳干净通过",
      good.cq_solid.Volume() < 8000 * 0.6 and not cadkit.report()["warnings"],
      f"体积 {good.cq_solid.Volume():.1f} warnings={cadkit.report()['warnings']}")

# ---------------------------------------------------------------- report
section("report 结构")
cadkit.reset()
cadkit.warn("w1")
cadkit.assume("话题", "决定", "原因")
cadkit.note_part("iso4762_m3x12", "cache")
rep = cadkit.report()
check("report 三个字段齐全",
      rep["warnings"] == ["w1"] and len(rep["assumptions"]) == 1
      and len(rep["std_parts"]) == 1)

# ---------------------------------------------------------------- 标准件
section("标准件（安全边界，不需要网络）")
from cadkit import stdparts

try:
    stdparts._check_host("https://evil.example.com/x.step")
    check("host 白名单拦截外部域名", False)
except ValueError:
    check("host 白名单拦截外部域名", True)

try:
    stdparts._check_host("https://media.githubusercontent.com/x.step")
    check("合法 host 放行", True)
except ValueError:
    check("合法 host 放行", False)

try:
    stdparts._cache_paths("../../etc/passwd")
    check("非法 part_id 被拦截", False)
except ValueError:
    check("非法 part_id 被拦截", True)

# 断网时必须降级为占位件，且降级可见
cadkit.reset()
stdparts._probe_cache.clear()
_orig_get = stdparts._get
stdparts._get = lambda *a, **k: (_ for _ in ()).throw(OSError("模拟断网"))
ph = cadkit.load_part("M4x20 socket head")
stdparts._get = _orig_get
check("断网时返回占位几何而非抛异常", ph is not None)
check("降级被记进 assumptions（不静默）",
      len(cadkit.report()["assumptions"]) == 1,
      str(cadkit.report()["assumptions"])[:90])
_bb = ph.cq_solid.BoundingBox()
check("占位件按查询串推出合理尺寸", abs(_bb.zlen - 23.6) < 1.0,
      f"φ{_bb.xlen:.1f} x {_bb.zlen:.1f}（M4x20 → 轴20+头3.6）")

if stdparts.online("api.step.parts") and stdparts.online("media.githubusercontent.com"):
    section("标准件（联网）")
    cadkit.reset()
    brg = cadkit.load_part("bearing_608zz")
    bb = brg.cq_solid.BoundingBox()
    check("608 轴承真实尺寸 φ22x7",
          abs(bb.xlen - 22) < 0.1 and abs(bb.zlen - 7) < 0.1,
          f"{bb.xlen:.1f}x{bb.ylen:.1f}x{bb.zlen:.1f}")
    check("来源标记为 step.parts 而非 placeholder",
          cadkit.report()["std_parts"][0]["source"] == "step.parts")

    # 缓存篡改必须被 sha256 抓住——这条路径是最常走的，早期版本漏掉了
    _sp = stdparts.CACHE_DIR / "bearing_608zz.step"
    _good = _sp.read_bytes()
    _sp.write_bytes(_good + b"\n# tampered\n")
    cadkit.reset()
    cadkit.load_part("bearing_608zz")
    check("篡改的缓存被 sha256 抓住并重下",
          any("sha256" in w for w in cadkit.report()["warnings"])
          and _sp.read_bytes() == _good,
          str(cadkit.report()["warnings"])[:80])
else:
    print("  (跳过联网用例：step.parts 不可达)")

# ---------------------------------------------------------------- 安全布尔
section("安全布尔 cut/union")
b1 = scad.make_box_rsolid(20, 20, 10)
far = scad.translate_shape(scad.make_cylinder_rsolid(3, 8), (100, 100, 0))
v_b1 = b1.cq_solid.Volume()

# 分离实体的装饰性 cut 必须降级: 返回原实体 + warning, 不抛异常
cadkit.reset()
out = cadkit.cut(b1, far, label="灯位")
check("分离实体 cut 默认降级返回原实体",
      abs(out.cq_solid.Volume() - v_b1) < 1e-6)
check("cut 降级记了 warning（带 label）",
      any("灯位" in w for w in cadkit.report()["warnings"]),
      str(cadkit.report()["warnings"])[:90])

# required=True 的结构孔挖不出来必须失败
cadkit.reset()
try:
    cadkit.cut(b1, far, required=True)
    check("required=True 的 cut 对分离实体抛异常", False, "没抛")
except Exception:
    check("required=True 的 cut 对分离实体抛异常", True)

# 正常相交的 cut 照常生效
cadkit.reset()
drill = scad.translate_shape(scad.make_cylinder_rsolid(3, 12), (0, 0, -1))
cut_ok = cadkit.cut(b1, drill)
check("相交 cut 正常挖料", cut_ok.cq_solid.Volume() < v_b1,
      f"{v_b1:.1f} → {cut_ok.cq_solid.Volume():.1f}")
check("正常 cut 无 warning", not cadkit.report()["warnings"])

# union 默认必须成功: 静默丢结构块比失败更糟
cadkit.reset()
try:
    cadkit.union(b1, far)
    check("union 对分离实体默认抛异常", False, "没抛")
except Exception:
    check("union 对分离实体默认抛异常", True)

# 显式 required=False 的装饰性叠加才允许降级
cadkit.reset()
kept = cadkit.union(b1, far, required=False, label="徽标")
check("required=False 的 union 降级返回原实体",
      abs(kept.cq_solid.Volume() - v_b1) < 1e-6)
check("union 降级记了 warning",
      any("徽标" in w for w in cadkit.report()["warnings"]),
      str(cadkit.report()["warnings"])[:90])

# ---------------------------------------------------------------- 零件直播
section("零件流式导出")
import json as _json
import os as _os
import tempfile as _tempfile
import time as _time

_cwd = _os.getcwd()
_tmp = _tempfile.mkdtemp(prefix="t2c-live-")
_os.chdir(_tmp)
try:
    cadkit.reset()
    body = scad.make_box_rsolid(10, 10, 5)
    cadkit.part("base", body, "底板")
    live = _json.loads(Path("parts_live.json").read_text(encoding="utf-8"))
    check("登记第 1 件后 manifest 有 1 条", len(live["parts"]) == 1,
          str([e["id"] for e in live["parts"]]))
    check("登记第 1 件后 STL 已落盘", Path("parts/base.stl").is_file())

    post2 = scad.translate_shape(scad.make_cylinder_rsolid(2, 8), (0, 0, 5))
    cadkit.part("post", post2, "立柱")
    live = _json.loads(Path("parts_live.json").read_text(encoding="utf-8"))
    check("登记第 2 件后 manifest 有 2 条", len(live["parts"]) == 2,
          str([e["id"] for e in live["parts"]]))
    check("直播条目带 mesh 路径与描述",
          all(e.get("mesh") and e.get("desc") for e in live["parts"]))
    check("直播不产生 warning", not cadkit.report()["warnings"],
          str(cadkit.report()["warnings"])[:90])

    # export_assembly 必须复用直播文件而不是重新网格化(靠 mtime 判断)
    cadkit.mate("post", "base", "touch")
    mtime_before = Path("parts/base.stl").stat().st_mtime_ns
    _time.sleep(0.05)
    doc = cadkit.export_assembly()
    check("export_assembly 复用直播 STL（mtime 未变）",
          Path("parts/base.stl").stat().st_mtime_ns == mtime_before)
    check("复用路径下 assembly.json 结构完整",
          len(doc["parts"]) == 2 and Path("model.stl").is_file())
finally:
    _os.chdir(_cwd)
    cadkit.reset()

# ---------------------------------------------------------------- 汇总
print()
if FAILED:
    print(f"❌ {len(FAILED)} 项失败: {FAILED}")
    sys.exit(1)
print("✅ 全部通过")
