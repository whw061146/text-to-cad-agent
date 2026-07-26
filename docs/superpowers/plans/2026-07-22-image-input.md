# 图片输入与按图配色 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用户在对话里发图片（附件或粘贴），系统解析出物体与配色，生成外形相似、按图上色的 3D 模型（色卡 + 有色预览 + 有色 GLB）。

**Architecture:** 图片作为消息附件进现有「澄清 → 方案 → 生成」流程；planner 经 Responses API `input_image` 变多模态；plan JSON 扩展 `palette` / `parts[].color` / `color`；构建成功后服务端 post-build 把颜色合并进 assembly.json 并用 trimesh 产出有色 model.glb；前端负责输入 UI、色卡、按色渲染。

**Tech Stack:** FastAPI + 原生 JS/Three.js + PIL（主色提取）+ trimesh 4.12.2（GLB 导出）+ LiteLLM 网关（已实测支持 input_image）。

## Global Constraints

- 项目**不是 git 仓库**：所有 "Commit" 步骤改为「运行本任务测试 + 全量回归」收尾。
- 测试统一用 `.venv/bin/python`（有 playwright）；后端单测用 `./.venv/bin/python`（有 PIL/trimesh，是运行时环境）。
- 图片仅支持 `data:image/(png|jpeg|webp);base64,`，解码后 ≤ 8MB，一次一张。
- 颜色一律 `#RRGGBB` 大写 hex；palette 最多 8 个。
- 无图会话所有新字段缺省，行为必须与现状完全一致（回归测试钉住）。
- 改完前端后把 `static/index.html` 里 `style.css`/`main.js` 的 `?v=` 提到 `20260722`。
- 全量回归命令（每个任务结束跑）：
  `.venv/bin/python server/ui_stream_toggle_test.py && .venv/bin/python server/ui_drag_test.py`

---

### Task 1: 主色提取模块 `server/palette.py`

**Files:**
- Create: `server/palette.py`
- Test: `server/palette_test.py`

**Interfaces:**
- Produces: `extract_palette(data: bytes, max_colors: int = 6) -> list[str]` — 输入图片字节，返回 `#RRGGBB` 大写 hex 列表（≥1 个，≤max_colors 个），过滤近白/近黑背景色；解析失败返回 `[]`。

- [ ] **Step 1: 写失败测试 `server/palette_test.py`**

```python
#!/usr/bin/env python
"""palette.extract_palette 单测：主色提取、背景过滤、坏输入。"""
import io
import sys

from PIL import Image

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from palette import extract_palette


def _png(colors_and_boxes, size=(120, 120), bg=(255, 255, 255)):
    img = Image.new("RGB", size, bg)
    for color, box in colors_and_boxes:
        img.paste(color, box)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_two_dominant_colors():
    data = _png([((200, 30, 30), (0, 0, 120, 60)), ((30, 60, 200), (0, 60, 120, 120))])
    pal = extract_palette(data)
    assert 2 <= len(pal) <= 6
    assert all(c.startswith("#") and len(c) == 7 and c == c.upper() for c in pal)
    # 红蓝都应在前两位（顺序不限）
    def near(hexc, rgb, tol=60):
        r, g, b = int(hexc[1:3], 16), int(hexc[3:5], 16), int(hexc[5:7], 16)
        return abs(r - rgb[0]) < tol and abs(g - rgb[1]) < tol and abs(b - rgb[2]) < tol
    assert any(near(c, (200, 30, 30)) for c in pal[:2])
    assert any(near(c, (30, 60, 200)) for c in pal[:2])


def test_white_background_filtered():
    # 白底占 3/4, 红块占 1/4: 白色不应出现在结果里
    data = _png([((200, 30, 30), (0, 0, 60, 60))])
    pal = extract_palette(data)
    assert all(not (int(c[1:3], 16) > 240 and int(c[3:5], 16) > 240 and int(c[5:7], 16) > 240)
               for c in pal)


def test_garbage_input():
    assert extract_palette(b"not an image") == []


if __name__ == "__main__":
    test_two_dominant_colors()
    test_white_background_filtered()
    test_garbage_input()
    print("palette tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/palette_test.py`
Expected: `ModuleNotFoundError: No module named 'palette'`

- [ ] **Step 3: 实现 `server/palette.py`**

```python
"""图片主色提取：给规划器的配色参考。纯函数，无 IO 副作用。"""
from __future__ import annotations

import io

from PIL import Image


def extract_palette(data: bytes, max_colors: int = 6) -> list[str]:
    """返回按占比排序的主色 hex 列表（#RRGGBB 大写）。

    近白(min>235)/近黑(max<18)的色块按背景处理直接过滤——参考图多半
    是白底商品照或深底渲染图，背景色进色卡只会污染配色。
    解析失败返回 []，调用方按"无配色参考"处理。
    """
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001 - 任何坏图都按无参考处理
        return []
    img.thumbnail((64, 64))
    quantized = img.quantize(colors=max(8, max_colors * 2))
    counts = quantized.getcolors(64 * 64) or []
    pal = quantized.getpalette() or []
    out: list[str] = []
    for _, idx in sorted(counts, reverse=True):
        r, g, b = pal[idx * 3: idx * 3 + 3]
        if min(r, g, b) > 235 or max(r, g, b) < 18:
            continue
        hexc = f"#{r:02X}{g:02X}{b:02X}"
        if hexc not in out:
            out.append(hexc)
        if len(out) >= max_colors:
            break
    return out
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python server/palette_test.py`
Expected: `palette tests ok`

---

### Task 2: 颜色合并与有色 GLB `server/colorize.py`

**Files:**
- Create: `server/colorize.py`
- Test: `server/colorize_test.py`

**Interfaces:**
- Consumes: 构建产物目录（`assembly.json` + `parts/*.stl`，或单体 `model.stl`）与 plan dict（`palette` / `parts[].color` / `color` 字段，Task 4 定协议）。
- Produces: `apply_plan_colors(object_dir: Path, plan: dict) -> list[str]` — 把颜色按 part id 合并进 assembly.json（新增每件 `"color"` 键），并导出 `model.glb`（装配=多件各自材质色；单体=整体一色）。返回新建文件名列表（`["model.glb"]` 或 `[]`）。plan 无任何颜色信息或 trimesh 失败时返回 `[]` 且不改动任何文件。

- [ ] **Step 1: 写失败测试 `server/colorize_test.py`**

```python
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
        assert any(c[0] > 150 and c[2] < 100 for c in base_colors)   # 红件
        assert any(c[2] > 150 and c[0] < 100 for c in base_colors)   # 蓝件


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
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/colorize_test.py`
Expected: `ModuleNotFoundError: No module named 'colorize'`

- [ ] **Step 3: 实现 `server/colorize.py`**

```python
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
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python server/colorize_test.py`
Expected: `colorize tests ok`
若 `baseColorFactor` 读取断言失败，检查 trimesh 加载后 `visual.material` 类型（PBRMaterial vs SimpleMaterial），断言侧已兼容 0-1 浮点和 0-255 两种存法。

---

### Task 3: `codex_api.complete` 支持图片

**Files:**
- Modify: `server/codex_api.py:51-52`（`_stream` 签名与 body）、`server/codex_api.py:133-135`（`complete` 签名）
- Test: `server/codex_api_input_test.py`

**Interfaces:**
- Produces: `complete(prompt: str, on_delta=None, images: list[str] | None = None) -> str`；`_build_input(prompt: str, images) -> str | list` — 无图返回原字符串，有图返回 Responses API 多模态 input 数组。images 元素是 data URL 字符串。

- [ ] **Step 1: 写失败测试 `server/codex_api_input_test.py`**

```python
#!/usr/bin/env python
"""codex_api._build_input 单测：纯文本走字符串，带图走多模态数组。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from codex_api import _build_input


def test_text_only_unchanged():
    assert _build_input("你好", None) == "你好"
    assert _build_input("你好", []) == "你好"


def test_with_image():
    url = "data:image/jpeg;base64,AAAA"
    body = _build_input("描述这张图", [url])
    assert isinstance(body, list) and body[0]["role"] == "user"
    content = body[0]["content"]
    assert content[0] == {"type": "input_text", "text": "描述这张图"}
    assert content[1] == {"type": "input_image", "image_url": url}


if __name__ == "__main__":
    test_text_only_unchanged()
    test_with_image()
    print("codex_api input tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/codex_api_input_test.py`
Expected: `ImportError: cannot import name '_build_input'`

- [ ] **Step 3: 实现**

在 `server/codex_api.py` 的 `class CodexAPIError` 之后加：

```python
def _build_input(prompt: str, images: list[str] | None):
    """无图保持纯字符串（与线上行为逐字节一致）；有图转多模态数组。"""
    if not images:
        return prompt
    content: list[dict] = [{"type": "input_text", "text": prompt}]
    content += [{"type": "input_image", "image_url": url} for url in images]
    return [{"role": "user", "content": content}]
```

`_stream` 改签名并用它组 body（原 52 行）：

```python
def _stream(prompt: str, on_delta: Callable[[str], None] | None,
            images: list[str] | None = None) -> str:
    body = json.dumps({"model": MODEL, "input": _build_input(prompt, images),
                       "stream": True}).encode()
```

`complete` 改为：

```python
async def complete(prompt: str, on_delta: Callable[[str], None] | None = None,
                   images: list[str] | None = None) -> str:
    """发一次补全请求。on_delta 可用于上报进度（在工作线程里调用）。"""
    return await asyncio.to_thread(_stream, prompt, on_delta, images)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python server/codex_api_input_test.py`
Expected: `codex_api input tests ok`

---

### Task 4: planner 协议扩展（palette / parts.color / 视觉指令）

**Files:**
- Modify: `server/planner.py:55-64`（SYSTEM_RULES 的 plan schema）、`server/planner.py:112` 后追加图片规则、`server/planner.py:273-290`（`_normalize`）、`server/planner.py:392-435`（`_build_prompt` / `plan_turn`）
- Test: `server/planner_color_test.py`

**Interfaces:**
- Consumes: `codex_api.complete(prompt, on_delta=None, images=None)`（Task 3）。
- Produces:
  - `plan_turn(history, rounds_used, base=None, image: str | None = None, palette: list[str] | None = None) -> dict` — image 是 data URL。
  - `_normalize_colors(plan: dict | None) -> None`（纯函数，原地修改）：过滤非法 hex；palette 截到 8 个；parts 缺 color 时按 palette 顺序回填；无 parts 且有 palette 时 `plan["color"]` 缺省取 `palette[0]`。
  - plan JSON 新字段：顶层 `palette: ["#RRGGBB",...]`、`parts[].color`、单体 `color`。

- [ ] **Step 1: 写失败测试 `server/planner_color_test.py`**

```python
#!/usr/bin/env python
"""planner 配色协议单测：hex 校验、palette 回填、无图不受影响。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from planner import _normalize_colors, _build_prompt


def test_backfill_from_palette():
    plan = {"palette": ["#C81E1E", "#1E3CC8", "bad", None],
            "parts": [{"id": "a"}, {"id": "b", "color": "#00FF00"}, {"id": "c"}]}
    _normalize_colors(plan)
    assert plan["palette"] == ["#C81E1E", "#1E3CC8"]
    assert plan["parts"][0]["color"] == "#C81E1E"
    assert plan["parts"][1]["color"] == "#00FF00"
    assert plan["parts"][2]["color"] == "#1E3CC8"


def test_single_body_color():
    plan = {"palette": ["#AABBCC"], "parts": []}
    _normalize_colors(plan)
    assert plan["color"] == "#AABBCC"


def test_no_palette_untouched():
    plan = {"parameters": {"d_mm": 10}}
    _normalize_colors(plan)
    assert "palette" not in plan and "color" not in plan


def test_prompt_mentions_image_and_palette():
    p = _build_prompt([{"role": "user", "text": "照这个做"}], 0,
                      palette=["#C81E1E"], has_image=True)
    assert "参考图片" in p and "#C81E1E" in p


def test_prompt_without_image_unchanged():
    p = _build_prompt([{"role": "user", "text": "做个笔筒"}], 0)
    assert "参考图片" not in p


if __name__ == "__main__":
    test_backfill_from_palette()
    test_single_body_color()
    test_no_palette_untouched()
    test_prompt_mentions_image_and_palette()
    test_prompt_without_image_unchanged()
    print("planner color tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/planner_color_test.py`
Expected: `ImportError: cannot import name '_normalize_colors'`

- [ ] **Step 3: 实现**

3a. SYSTEM_RULES 的 plan schema（原 55-64 行）示例里 `"output_formats"` 之后补两个字段，parts 示例加 color：

```python
plan（phase 为 plan_ready 时必须给出，clarifying 时为 null）：
{
  "summary": "一句话方案总结",
  "parameters": {"英文参数名_mm": 数值, ...},
  "steps": ["真实的建模步骤，不是套话", ...],
  "risks": ["可能的失败点及应对", ...],
  "output_formats": ["stl", "step"],
  "palette": ["#RRGGBB", ...],
  "color": "#RRGGBB（仅一体成型的单件给整体色；有 parts 时省略）",
  "parts": [{"id": "base", "desc": "底板", "color": "#RRGGBB"},
            {"id": "shaft", "desc": "转轴", "std": "608", "color": "#RRGGBB"}],
  "mates": [{"a": "shaft", "b": "base", "type": "coaxial"}]
}
```

3b. SYSTEM_RULES 末尾（原 111 行 mates 规则之后）追加：

```python
## 参考图片（提示词提供了图片时）
- understanding 里先写清你从图里看到的物体（形状、比例、显著特征），用户要能纠错；
- 方案按图片复刻外形：整体轮廓、关键比例、可见的结构特征都要进 steps/parameters；
- 必须输出 palette：从图片提取的主配色（提示词会附机器提取的主色 hex 供参考，
  你可以修正它，比如把阴影色并入本体色）；
- 有 parts 时给每个零件配 color（语义对应：图里壶身是红的，body 就配红）；
  一体成型的单件给顶层 color；
- 颜色一律 #RRGGBB 大写 hex。没有图片的会话不要输出 palette/color。
```

3c. `_normalize` 内（原 273-290 行，函数体末尾 `return data` 之前）调用新函数，并在文件中新增：

```python
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _normalize_colors(plan: dict | None) -> None:
    """配色字段消毒：坏 hex 剔除，缺色按 palette 顺序回填。原地修改。"""
    if not plan:
        return
    palette = [c.upper() for c in plan.get("palette") or []
               if isinstance(c, str) and _HEX_RE.match(c)][:8]
    if palette:
        plan["palette"] = palette
    else:
        plan.pop("palette", None)
    parts = plan.get("parts") or []
    for i, part in enumerate(parts):
        color = part.get("color")
        if isinstance(color, str) and _HEX_RE.match(color):
            part["color"] = color.upper()
        elif palette:
            part["color"] = palette[i % len(palette)]
        else:
            part.pop("color", None)
    single = plan.get("color")
    if isinstance(single, str) and _HEX_RE.match(single):
        plan["color"] = single.upper()
    elif palette and not parts:
        plan["color"] = palette[0]
    else:
        plan.pop("color", None)
```

在 `_normalize(data)` 里加一行 `_normalize_colors(data.get("plan"))`。

3d. `_build_prompt`（原 392 行）加参数并注入图片段：

```python
def _build_prompt(history: list[dict], rounds_used: int, error: str | None = None,
                  base: dict | None = None, palette: list[str] | None = None,
                  has_image: bool = False) -> str:
```

在 `base_note = ...` 之后：

```python
    image_note = ""
    if has_image:
        hint = f"机器提取的主色（仅供参考，可修正）：{', '.join(palette)}\n" if palette else ""
        image_note = ("\n## 参考图片\n用户随消息附了一张参考图片（见多模态输入）。"
                      f"请按上面「参考图片」一节的规则处理。\n{hint}")
```

并把 `image_note` 拼进 prompt（`base_note` 之后）：
`prompt = (f"{SYSTEM_RULES}{base_note}{image_note}\n\n## 当前会话\n" ...`

3e. `plan_turn`（原 417 行）加参数并透传：

```python
async def plan_turn(history: list[dict], rounds_used: int,
                    base: dict | None = None, image: str | None = None,
                    palette: list[str] | None = None) -> dict:
```

内部 `complete(...)` 调用处（原 433 行）改为：

```python
            raw = await complete(
                _build_prompt(history, rounds_used, error, base,
                              palette=palette, has_image=image is not None),
                images=[image] if image else None)
```

（`plan_turn` 里如有多处 complete 调用/重试路径，全部同样透传。）

- [ ] **Step 4: 运行测试确认通过**

Run: `.venv/bin/python server/planner_color_test.py`
Expected: `planner color tests ok`

---

### Task 5: 后端接线（app.py 校验 + workflow 存图/传图/post-build）

**Files:**
- Modify: `server/app.py:77-84`（ChatRequest）、`server/app.py:215-225`（chat 端点）
- Modify: `server/workflow.py:91-106`（`_new_object`）、`server/workflow.py:241-249`（`_plan`）、`server/workflow.py:273-291`（`_do_generate`）、`server/workflow.py:294` 起（`process_turn` 签名与三个分支的 history 追加处）
- Modify: `server/planner.py:348-364`（`_format_history` 提及图片）
- Test: `server/image_intake_test.py`

**Interfaces:**
- Consumes: `palette.extract_palette`（Task 1）、`colorize.apply_plan_colors`（Task 2）、`planner.plan_turn(..., image=, palette=)`（Task 4）。
- Produces:
  - `app.decode_image_data_url(s: str) -> tuple[bytes, str]` — 返回 (字节, 扩展名 "jpg"/"png"/"webp")；非法格式/超 8MB 抛 `HTTPException(422)`。
  - `ChatRequest.image: Optional[str]`。
  - `workflow.process_turn(ws, message, answers, push, image: str | None = None)` — image 为 data URL。
  - history 条目新增可选 `"image": "attachments/round-<n>.<ext>"`。

- [ ] **Step 1: 写失败测试 `server/image_intake_test.py`**

```python
#!/usr/bin/env python
"""图片入口单测：data URL 校验 + workflow 落盘与历史记录。"""
import asyncio
import base64
import io
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from fastapi import HTTPException

from app import decode_image_data_url
import workflow


def _data_url(fmt="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 30, 30)).save(buf, format=fmt)
    mime = {"JPEG": "jpeg", "PNG": "png", "WEBP": "webp"}[fmt]
    return f"data:image/{mime};base64,{base64.b64encode(buf.getvalue()).decode()}"


def test_decode_ok():
    data, ext = decode_image_data_url(_data_url("PNG"))
    assert ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n"


def test_decode_rejects_bad_scheme():
    for bad in ("data:text/html;base64,AAAA", "http://x/a.png", "data:image/png;base64,@@@"):
        try:
            decode_image_data_url(bad)
        except HTTPException as e:
            assert e.status_code == 422
        else:
            raise AssertionError(f"should reject: {bad}")


def test_decode_rejects_oversize():
    blob = base64.b64encode(b"\0" * (8 * 1024 * 1024 + 1)).decode()
    try:
        decode_image_data_url(f"data:image/jpeg;base64,{blob}")
    except HTTPException as e:
        assert e.status_code == 422
    else:
        raise AssertionError("should reject oversize")


def test_workflow_saves_attachment_and_history():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d)
            captured = {}

            async def fake_plan_turn(history, rounds_used, base=None,
                                     image=None, palette=None):
                captured.update(image=image, palette=palette, history=history)
                return {"phase": "clarifying", "label": "测试", "kind": "static",
                        "object_slug": "test", "mode": "new",
                        "understanding": "看到一个红色方块",
                        "questions": [], "assumptions": [], "plan": None}

            orig = workflow.planner.plan_turn
            workflow.planner.plan_turn = fake_plan_turn
            try:
                await workflow.process_turn(ws, "照这个做", [], lambda e: None,
                                            image=_data_url())
            finally:
                workflow.planner.plan_turn = orig

            saved = list((ws / "attachments").glob("round-*.jpg"))
            assert len(saved) == 1, "附件应落盘 attachments/round-1.jpg"
            assert captured["image"].startswith("data:image/jpeg;base64,")
            assert captured["palette"], "应提取出主色"
            assert captured["history"][0].get("image", "").startswith("attachments/")
    asyncio.run(run())


if __name__ == "__main__":
    test_decode_ok()
    test_decode_rejects_bad_scheme()
    test_decode_rejects_oversize()
    test_workflow_saves_attachment_and_history()
    print("image intake tests ok")
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/image_intake_test.py`
Expected: `ImportError: cannot import name 'decode_image_data_url'`

- [ ] **Step 3: 实现 app.py**

`ChatRequest`（原 77-84 行）加字段：

```python
    # 可选参考图片：data:image/(png|jpeg|webp);base64,...，解码后 ≤8MB。
    image: Optional[str] = None
```

`validate_session_id` 之后加：

```python
IMAGE_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_IMAGE_EXT = {"png": "png", "jpeg": "jpg", "webp": "webp"}


def decode_image_data_url(url: str) -> tuple[bytes, str]:
    """校验并解码图片 data URL。非法格式/超限一律 422。"""
    import base64 as _b64
    m = IMAGE_DATA_URL_RE.match(url or "")
    if not m:
        raise HTTPException(status_code=422, detail="图片必须是 png/jpeg/webp 的 data URL")
    # base64 长度先粗筛, 免得为超大 payload 白解码
    if len(m.group(2)) > MAX_IMAGE_BYTES * 4 // 3 + 8:
        raise HTTPException(status_code=422, detail="图片超过 8MB 上限")
    try:
        data = _b64.b64decode(m.group(2), validate=True)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="图片 base64 解码失败") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=422, detail="图片超过 8MB 上限")
    return data, _IMAGE_EXT[m.group(1)]
```

`chat` 端点（原 215-225 行）：

```python
@app.post("/api/chat")
async def chat(req: ChatRequest):
    sid = validate_session_id(req.session_id) if req.session_id else uuid.uuid4().hex[:12]
    ws = ensure_workspace(sid)
    token = validate_round_token(req.round_token)
    answers = [a.model_dump() for a in req.answers]
    if req.image:
        decode_image_data_url(req.image)   # 只做校验, 落盘在 workflow 内(有轮次号)

    async def worker(push_event):
        return await process_turn(ws, req.message, answers, push_event,
                                  image=req.image)

    return await _run_round(sid, ws, token, ["round_start", "query_start"], worker)
```

- [ ] **Step 4: 实现 workflow.py**

文件头 import 区加：`import palette as palette_mod`、`import colorize`、`import base64`、`import re as _re`。

新增两个辅助（放在 `_new_object` 前）：

```python
_DATA_URL_RE = _re.compile(r"^data:image/(png|jpeg|webp);base64,(.+)$", _re.S)
_EXT = {"png": "png", "jpeg": "jpg", "webp": "webp"}


def _save_attachment(ws: Path, data_url: str, round_no: int) -> str | None:
    """图片落盘 attachments/round-<n>.<ext>，返回相对路径；坏 URL 返回 None。"""
    m = _DATA_URL_RE.match(data_url or "")
    if not m:
        return None
    try:
        data = base64.b64decode(m.group(2))
    except Exception:  # noqa: BLE001
        return None
    rel = f"attachments/round-{round_no}.{_EXT[m.group(1)]}"
    path = ws / rel
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return rel


def _latest_image(ws: Path, item: dict) -> tuple[str | None, list[str] | None]:
    """取该作品历史里最近一张图片 → (data URL, 主色列表)。没有则 (None, None)。"""
    for entry in reversed(item.get("history", [])):
        rel = entry.get("image")
        if not rel:
            continue
        path = ws / rel
        try:
            data = path.read_bytes()
        except OSError:
            return None, None
        mime = "jpeg" if path.suffix == ".jpg" else path.suffix.lstrip(".")
        url = f"data:image/{mime};base64,{base64.b64encode(data).decode()}"
        return url, (palette_mod.extract_palette(data) or None)
    return None, None
```

`_plan`（原 241-249 行）改为带图调用：

```python
async def _plan(item: dict, push: Callable[[str], None], ws: Path) -> dict:
    """调规划器并记录结果，同时上报进度供前端流程面板同步。"""
    push("planner:request")
    image_url, pal = _latest_image(ws, item)
    data = await planner.plan_turn(item["history"], item["rounds_used"],
                                   base=item.get("base"),
                                   image=image_url, palette=pal)
    push("planner:response")
    _record_planner(item, data)
    push("write:planner.json")
    return data
```

`process_turn` 签名加 `image: str | None = None`；三个调用 `_plan(active, push)` 的地方都改成 `_plan(active, push, ws)`；并在三个分支把图片挂进历史：

- 新作品分支：`active = _new_object(state, message)` 之后：

```python
            if image:
                rel = _save_attachment(ws, image, active["rounds_used"] + 1)
                if rel:
                    active["history"][0]["image"] = rel
```

- plan_review 调整分支与澄清分支：在 `active["history"].append({ "role": "answers", ...})` 的字典 append 之后：

```python
            if image:
                rel = _save_attachment(ws, image, active["rounds_used"] + 1)
                if rel:
                    active["history"][-1]["image"] = rel
```

`_do_generate`（原 273-291 行）在 `item["result"] = await generator.generate(...)` 之后、`item["files"] = ...` 之前加 post-build：

```python
    if item["result"].get("status") == "ok":
        extra = colorize.apply_plan_colors(object_dir, spec["plan"])
        for name in extra:
            if name not in item["result"].get("files", []):
                item["result"]["files"].append(name)
```

- [ ] **Step 5: 实现 `_format_history` 图片提示（planner.py 原 348-364 行）**

`role == "user"` 分支改为：

```python
        if role == "user":
            note = "（附了一张参考图片）" if entry.get("image") else ""
            lines.append(f"用户: {entry['text']}{note}")
```

`role == "answers"` 分支末尾（`free_text` 处理之后）加：

```python
            if entry.get("image"):
                lines.append("用户附了一张参考图片")
```

- [ ] **Step 6: 运行测试确认通过 + 回归**

Run: `.venv/bin/python server/image_intake_test.py`
Expected: `image intake tests ok`
Run: 此前全部单测 `for t in palette_test colorize_test codex_api_input_test planner_color_test image_intake_test; do .venv/bin/python server/$t.py || break; done`
Expected: 5 个 `... ok`

---

### Task 6: 前端图片输入（附件按钮 + 粘贴 + 缩略图 chip）

**Files:**
- Modify: `static/index.html:106-109`（chat-form）
- Modify: `static/main.js:1237-1276`（send / form submit）与 `main.js:822-829`（addMsg 旁新增图片气泡）
- Modify: `static/style.css`（chip 与气泡缩略图样式，加在 `#chat-form` 规则附近）
- Test: `server/ui_image_input_test.py`

**Interfaces:**
- Consumes: `/api/chat` 的 `image` 字段（Task 5）。
- Produces: 页面元素 `#chat-attach`（📎按钮）、`#chat-file`（隐藏 file input）、`#attach-preview`（chip 容器）、`#attach-thumb`、`#attach-remove`；全局 `pendingImage`（data URL 或 null）；`compressImage(file) -> Promise<string>`。

- [ ] **Step 1: 写失败测试 `server/ui_image_input_test.py`**

```python
#!/usr/bin/env python
"""前端图片输入回归：附件/粘贴 → chip → 请求体带 image → 气泡缩略图。

静态服务 + route 拦截 /api/*，不依赖后端。
用法: .venv/bin/python server/ui_image_input_test.py
"""
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30094
# 1x1 红色 PNG
RED_PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==")
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            bodies = []

            def handle_chat(route):
                bodies.append(route.request.post_data_json)
                route.fulfill(content_type="application/json", body=json.dumps({
                    "session_id": "deadbeef0001", "phase": "clarifying",
                    "reply": "收到图片", "questions": []}))

            page.route("**/api/chat", handle_chat)
            page.route("**/api/progress/**", lambda r: r.fulfill(
                content_type="application/json",
                body=json.dumps({"events": [], "live": None,
                                 "stream": {"from": 0, "text": "", "len": 0}})))
            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-attach")

            # 1. 附件按钮选图 → chip 出现
            page.set_input_files("#chat-file", {
                "name": "ref.png", "mimeType": "image/png", "buffer": RED_PX})
            page.wait_for_selector("#attach-preview:not(.hidden)", timeout=5000)
            check("选图后出现缩略图 chip", True)

            # 2. × 移除 chip
            page.click("#attach-remove")
            check("chip 可移除",
                  "hidden" in (page.get_attribute("#attach-preview", "class") or ""))

            # 3. 重新选图并发送 → 请求体带 image, 气泡有缩略图
            page.set_input_files("#chat-file", {
                "name": "ref.png", "mimeType": "image/png", "buffer": RED_PX})
            page.wait_for_selector("#attach-preview:not(.hidden)")
            page.fill("#chat-input", "照这个图做一个")
            page.click("#chat-send")
            page.wait_for_selector(".msg.status", state="detached", timeout=30000)
            check("请求体包含 image data URL",
                  bool(bodies) and str(bodies[0].get("image", "")).startswith("data:image/"))
            check("用户气泡显示缩略图", page.locator(".msg.user img.msg-image").count() >= 1)
            check("发送后 chip 清空",
                  "hidden" in (page.get_attribute("#attach-preview", "class") or ""))

            # 4. 粘贴路径: 直接构造 DataTransfer 派发 paste 事件
            page.evaluate("""async (b64) => {
                const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                const file = new File([bytes], "paste.png", {type: "image/png"});
                const dt = new DataTransfer();
                dt.items.add(file);
                const ev = new ClipboardEvent("paste", {clipboardData: dt, bubbles: true});
                document.getElementById("chat-input").dispatchEvent(ev);
            }""", base64.b64encode(RED_PX).decode())
            page.wait_for_selector("#attach-preview:not(.hidden)", timeout=5000)
            check("粘贴图片出现 chip", True)

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/ui_image_input_test.py`
Expected: 等待 `#chat-attach` 超时（元素不存在）

- [ ] **Step 3: 实现 index.html**

`chat-form`（原 106-109 行）改为：

```html
        <div id="attach-preview" class="hidden">
          <img id="attach-thumb" alt="参考图">
          <button id="attach-remove" type="button" title="移除图片">×</button>
        </div>
        <form id="chat-form">
          <button id="chat-attach" type="button" title="添加参考图片">📎</button>
          <input id="chat-file" type="file" accept="image/png,image/jpeg,image/webp" hidden>
          <input id="chat-input" type="text" autocomplete="off"
                 placeholder="先说：生成一辆小车；完成后再说：生成一个机械臂">
          <button id="chat-send" type="submit">发送</button></form>
```

（保留原 input 的 placeholder 原文，勿照抄此处示意。）同文件把 `style.css`/`main.js` 的 `?v=` 提到 `20260722`。

- [ ] **Step 4: 实现 main.js（放在「对话」段 `const input = ...` 之后）**

```js
// ============ 参考图片: 附件按钮 + 粘贴, 压缩后随消息发送 ============
const attachBtn = document.getElementById('chat-attach');
const fileInput = document.getElementById('chat-file');
const attachPreview = document.getElementById('attach-preview');
const attachThumb = document.getElementById('attach-thumb');
const attachRemove = document.getElementById('attach-remove');
let pendingImage = null;   // data URL, 随下一条消息发出

function compressImage(file) {
  // canvas 重绘: 最长边 ≤1024, JPEG q=0.85 —— 网关按 token 计图, 原图没必要
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(img.width * scale));
      canvas.height = Math.max(1, Math.round(img.height * scale));
      canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
      resolve(canvas.toDataURL('image/jpeg', 0.85));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片解码失败')); };
    img.src = url;
  });
}

function setPendingImage(dataUrl) {
  pendingImage = dataUrl;
  attachThumb.src = dataUrl || '';
  attachPreview.classList.toggle('hidden', !dataUrl);
}

async function acceptImageFile(file) {
  if (!file || !/^image\/(png|jpeg|webp)$/.test(file.type)) {
    addMsg('仅支持 png / jpg / webp 图片', 'status');
    return;
  }
  try {
    setPendingImage(await compressImage(file));
  } catch {
    addMsg('图片读取失败，换一张试试', 'status');
  }
}

attachBtn.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => {
  acceptImageFile(fileInput.files[0]);
  fileInput.value = '';          // 同一文件可重复选择
});
attachRemove.addEventListener('click', () => setPendingImage(null));
input.addEventListener('paste', (e) => {
  const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith('image/'));
  if (item) { e.preventDefault(); acceptImageFile(item.getAsFile()); }
});
```

`addMsg`（原 822-829 行）加可选图片参数：

```js
function addMsg(text, cls, imageUrl) {
  const div = document.createElement('div');
  div.className = `msg ${cls}`;
  div.textContent = text;
  if (imageUrl) {
    const img = document.createElement('img');
    img.className = 'msg-image';
    img.src = imageUrl;
    div.appendChild(img);
  }
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return div;
}
```

`send`（原 1237-1249 行）带图发送并清 chip：

```js
async function send(text, answers, echo) {
  if (sendBtn.disabled) return;
  const image = pendingImage;          // 先取走: 失败重试也用同一张
  setPendingImage(null);
  if (echo || image) addMsg(echo || '（参考图片）', 'user', image);
  ...
    const data = await requestRound('/api/chat',
      { session_id: sessionId, message: text, answers, image: image || undefined });
```

（`if (echo) addMsg(echo, 'user')` 原行替换为上面的带图版本；requestRound 那行只是加 `image` 字段。）
同时 `form` 的 submit 监听（原 1271-1276 行）允许"只发图不打字"：

```js
form.addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text && !pendingImage) return;
  input.value = '';
  send(text, [], text);
});
```

- [ ] **Step 5: 实现 style.css（`#chat-form` 规则后追加）**

```css
#chat-attach {
  border: 1px solid var(--c-flax);
  background: var(--c-bg);
  border-radius: 14px;
  padding: 0 12px;
  cursor: pointer;
  font-size: 15px;
}
#chat-attach:hover { background: var(--c-caramel); }
#attach-preview {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  padding: 6px;
  border: 1px dashed var(--c-flax);
  border-radius: 10px;
  width: fit-content;
}
#attach-preview.hidden { display: none; }
#attach-thumb { height: 48px; border-radius: 6px; display: block; }
#attach-remove {
  border: none; background: none; cursor: pointer;
  font-size: 15px; color: var(--c-violet);
}
.msg-image {
  display: block; margin-top: 6px; max-width: 200px;
  max-height: 160px; border-radius: 8px;
}
```

- [ ] **Step 6: 运行测试确认通过 + 回归**

Run: `.venv/bin/python server/ui_image_input_test.py`
Expected: `全部通过 ✔`
Run: 全量回归命令（见 Global Constraints）
Expected: 两个 `全部通过 ✔`

---

### Task 7: 前端配色渲染（色卡 + 零件按色渲染 + GLB 不覆材质）

**Files:**
- Modify: `static/main.js:112-119`（makePartMaterial 支持 hex）、`main.js:163-182`（loadModel）、`main.js:251-272`（loadAssembly 用 part.color）、`main.js:355-360`（renderAssemblyPanel 圆点）、`main.js:838-905`（renderSpec 色卡 + 记录 planColors）
- Modify: `static/style.css`（色卡样式）
- Test: `server/ui_palette_render_test.py`

**Interfaces:**
- Consumes: `/api/chat` 响应里 `plan.palette` / `plan.parts[].color` / `plan.color`（Task 4/5）；assembly.json 每件 `color`（Task 2）。
- Produces: 全局 `planColors = { single: null }`（renderSpec 更新）；`makePartMaterial(i, hexColor)`（第二参可选 `#RRGGBB` 字符串，优先于调色板）；spec 卡内 `.palette-row > .swatch` 色卡元素。

- [ ] **Step 1: 写失败测试 `server/ui_palette_render_test.py`**

```python
#!/usr/bin/env python
"""前端配色渲染回归：spec 色卡 + 装配零件按 assembly.json 颜色着色。

静态服务 + route 拦截。装配 STL 用两个内联二进制小立方体。
用法: .venv/bin/python server/ui_palette_render_test.py
"""
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).parent.parent / "static"
PORT = 30093
FAILED = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"   {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _binary_stl_box(cx=0.0):
    """最小二进制 STL: 一个以 (cx,0,0) 为中心的 10mm 立方体(12 三角面)。"""
    tris = []
    s = 5.0
    corners = [(x, y, z) for x in (-s, s) for y in (-s, s) for z in (-s, s)]
    quads = [(0, 1, 3, 2, (-1, 0, 0)), (4, 6, 7, 5, (1, 0, 0)),
             (0, 4, 5, 1, (0, -1, 0)), (2, 3, 7, 6, (0, 1, 0)),
             (0, 2, 6, 4, (0, 0, -1)), (1, 5, 7, 3, (0, 0, 1))]
    for a, b, c, d, n in quads:
        for tri in ((a, b, c), (a, c, d)):
            tris.append((n, [corners[i] for i in tri]))
    out = b"\0" * 80 + struct.pack("<I", len(tris))
    for n, pts in tris:
        out += struct.pack("<3f", *n)
        for px, py, pz in pts:
            out += struct.pack("<3f", px + cx, py, pz)
        out += b"\0\0"
    return out


def main():
    srv = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(PORT), "-d", str(STATIC)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            asm = {"parts": [
                {"id": "base", "desc": "底座", "mesh": "parts/base.stl", "color": "#C81E1E"},
                {"id": "cap", "desc": "顶盖", "mesh": "parts/cap.stl", "color": "#1E3CC8"},
            ]}
            reply = {
                "session_id": "deadbeef0001", "phase": "done", "reply": "已生成",
                "questions": [], "label": "彩色件",
                "plan": {"summary": "两件装配", "parameters": {"w_mm": 10},
                         "palette": ["#C81E1E", "#1E3CC8"],
                         "parts": [{"id": "base", "desc": "底座", "color": "#C81E1E"},
                                   {"id": "cap", "desc": "顶盖", "color": "#1E3CC8"}]},
                "assumptions": [], "result": {"status": "ok"},
                "files": ["/models/s/objects/o/assembly.json"], "models": [],
            }
            page.route("**/api/chat", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps(reply)))
            page.route("**/api/progress/**", lambda r: r.fulfill(
                content_type="application/json",
                body=json.dumps({"events": [], "live": None,
                                 "stream": {"from": 0, "text": "", "len": 0}})))
            page.route("**/models/s/objects/o/assembly.json", lambda r: r.fulfill(
                content_type="application/json", body=json.dumps(asm)))
            page.route("**/models/s/objects/o/parts/base.stl", lambda r: r.fulfill(
                content_type="application/octet-stream", body=_binary_stl_box(0)))
            page.route("**/models/s/objects/o/parts/cap.stl", lambda r: r.fulfill(
                content_type="application/octet-stream", body=_binary_stl_box(30)))

            page.goto(f"http://localhost:{PORT}/", wait_until="domcontentloaded")
            page.wait_for_selector("#chat-input")
            page.fill("#chat-input", "来个彩色件")
            page.click("#chat-send")
            page.wait_for_selector(".msg.status", state="detached", timeout=30000)
            page.wait_for_timeout(1500)   # 等 STL 加载

            swatches = page.locator("#spec-card .palette-row .swatch")
            check("spec 卡渲染色卡", swatches.count() == 2, f"count={swatches.count()}")

            colors = page.evaluate("""() => {
                const out = [];
                window.__t2cModelGroup.traverse(o => {
                    if (o.isMesh && o.material && o.material.color)
                        out.push('#' + o.material.color.getHexString().toUpperCase());
                });
                return out;
            }""")
            check("零件材质用 assembly.json 颜色",
                  "#C81E1E" in colors and "#1E3CC8" in colors, str(colors))

            dots = page.evaluate("""() =>
                [...document.querySelectorAll('#asm-parts .asm-dot')]
                    .map(el => el.style.background)""")
            check("装配面板圆点用真实颜色",
                  any("200" in d or "c81e1e" in d.lower() for d in dots), str(dots))

            browser.close()
    finally:
        srv.terminate()

    if FAILED:
        print(f"\n{len(FAILED)} 项失败: {FAILED}")
        sys.exit(1)
    print("\n全部通过 ✔")


if __name__ == "__main__":
    main()
```

注意：`#spec-card` 若实际 id 不同（见 `renderSpec` 里的 `specCard`/`specBody` 取元素处），以 `static/index.html` 实际 id 为准调整选择器。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python server/ui_palette_render_test.py`
Expected: `spec 卡渲染色卡` FAIL（palette-row 不存在）、零件颜色 FAIL（材质是 PART_COLORS）

- [ ] **Step 3: 实现 main.js**

`makePartMaterial`（原 114-119 行）：

```js
function makePartMaterial(i = 0, hexColor = null) {
  const valid = typeof hexColor === 'string' && /^#[0-9A-Fa-f]{6}$/.test(hexColor);
  return new THREE.MeshPhysicalMaterial({
    color: valid ? new THREE.Color(hexColor) : PART_COLORS[i % PART_COLORS.length],
    metalness: 0.25, roughness: 0.42, clearcoat: 0.5, clearcoatRoughness: 0.35,
  });
}
```

全局 planColors（PART_COLORS 定义旁）：

```js
// 本轮方案的配色(来自图片解析)。single 给单体 STL 用;
// 装配件颜色直接读 assembly.json, 不走这里。
let planColors = { single: null };
```

`renderSpec` 里（`const plan = data.plan;` 之后）：

```js
  planColors.single = (plan && (plan.color
    || (plan.palette && plan.palette[0]))) || null;
  const paletteRow = plan && (plan.palette || []).length
    ? `<div class="palette-row">${plan.palette.map((c) => (
      /^#[0-9A-Fa-f]{6}$/.test(c)
        ? `<span class="swatch" style="background:${esc(c)}" title="${esc(c)}"></span>` : ''
    )).join('')}<span class="palette-label">图片配色</span></div>`
    : '';
```

并把 `paletteRow` 拼进 `specBody.innerHTML`（table 之前）：
`specBody.innerHTML = `${paletteRow}<table>${head}${rows}</table>${tuner}${decided}${steps}${risks}`;`

`loadModel` STL 分支（原 168 行）：`makePartMaterial(0)` → `makePartMaterial(0, planColors.single)`。
`loadModel` GLB 分支（原 173-178 行）——我们产的有色 GLB 自带材质，别再覆掉：

```js
  } else if (url.endsWith('.glb')) {
    new GLTFLoader().load(url, (gltf) => {
      if (planColors.single) {
        // 有配色的 GLB 自带 PBR 材质, 只补阴影设置
        gltf.scene.traverse((o) => { if (o.isMesh) o.castShadow = true; });
      } else {
        decorateMeshes(gltf.scene);
      }
      modelGroup.add(gltf.scene);
      fitCameraTo(modelGroup);
    });
  }
```

`loadAssembly`（原 257 行）：`new THREE.Mesh(geo, makePartMaterial(i))` → `new THREE.Mesh(geo, makePartMaterial(i, p.color))`；`asmParts.push({...})` 里加 `color: p.color || null,`。

`renderAssemblyPanel` 圆点（原 358 行）：

```js
      <span class="asm-dot" style="background:${p.color
        || `#${PART_COLORS[i % PART_COLORS.length].toString(16).padStart(6, '0')}`}"></span>
```

- [ ] **Step 4: 实现 style.css（spec 卡样式区追加）**

```css
.palette-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 2px 0 8px;
}
.palette-row .swatch {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: 1px solid rgba(0, 0, 0, 0.15);
}
.palette-row .palette-label { font-size: 11px; color: var(--c-violet); margin-left: 4px; }
```

- [ ] **Step 5: 运行测试确认通过 + 回归**

Run: `.venv/bin/python server/ui_palette_render_test.py`
Expected: `全部通过 ✔`
Run: 全量回归 + `server/ui_image_input_test.py`
Expected: 全绿

---

### Task 8: 真实端到端验收

**Files:**
- Test: 手动/脚本驱动真实服务（不新增常驻测试文件；脚本放 scratchpad）

- [ ] **Step 1: 重启服务加载新代码**

Run: `bash run.sh stop && bash run.sh`
Expected: `======== 启动完成 ✓ ========`

- [ ] **Step 2: 无图回归——纯文本会话行为不变**

Run: `.venv/bin/python server/ui_full_test.py "做一个六角笔筒"`
Expected: 流程走通（澄清 → 生成 → 3D 展示），退出码 0

- [ ] **Step 3: 带图 E2E**

playwright 脚本（scratchpad）：用 PIL 造一张「红色圆柱杯子在白底上」的合成图（或用仓库里现成照片），走附件路径发送"照这张图做一个"，答完澄清问题确认生成。断言：
- 方案阶段 spec 卡出现 `.palette-row .swatch`（色卡含红色系）；
- 生成完成后 `window.__t2cModelGroup` 里 mesh 材质色含红色系（`r > 0.5`）；
- 下载区出现 `model.glb` 链接；
- 服务端 `workspace/<sid>/attachments/round-1.jpg` 存在；
- 用 `.venv/bin/python -c "import trimesh; s=trimesh.load('<workspace path>/objects/obj-01/model.glb'); print(s)"` 能加载。

- [ ] **Step 4: 全量测试收尾**

Run:
```bash
for t in palette_test colorize_test codex_api_input_test planner_color_test image_intake_test; do
  .venv/bin/python server/$t.py || exit 1
done
for t in ui_image_input_test ui_palette_render_test ui_stream_toggle_test ui_drag_test; do
  .venv/bin/python server/$t.py || exit 1
done
```
Expected: 9 个测试全绿。

---

## Self-Review 记录

- 规格覆盖：附件+粘贴输入(T6)、多模态 planner(T3/T4)、主色提取(T1)、色卡(T7)、按色渲染(T7)、有色 GLB(T2/T5)、错误处理(T5 校验/T2 静默降级/T6 前端提示)、无图回归(T8-2 + 各测试)。
- 类型一致：`plan_turn(..., image, palette)` T4 定义 = T5 调用；`apply_plan_colors(object_dir, plan) -> list[str]` T2 定义 = T5 调用；`makePartMaterial(i, hexColor)` T7 内自洽；history `image` 键 T5 写 = planner `_format_history` 读。
- 无占位符：所有步骤含完整代码/命令/预期输出。
