# 图片输入与按图配色 — 设计文档

日期：2026-07-22 ｜ 状态：已批准（方案 A，全链路打通）

## 目标

用户可以在对话中输入图片（附件按钮 或 直接粘贴），系统解析图片中的物体，
生成外形相似的 3D 模型，并按图片配色：方案里展示色卡、3D 预览按零件上色、
导出带材质颜色的 GLB。

已确认的三个决策：
1. 产出形态：**3D 模型复刻 + 配色**（非 2D 浮雕、非仅分析）。
2. 交互流程：**融入现有澄清 → 方案确认 → 生成流程**，图片是消息的附件。
3. 配色范围：**渲染 + 色卡 + GLB**。STL/STEP 格式不支持颜色，保持原样。

## 前置事实（已实测）

- 内网网关 `gpt-5.5-ppio` 经 LiteLLM 的 `/v1/responses` **支持 `input_image`**
  （纯红图正确答出 RGB≈(230,20,20)）。
- `.venv` 有 trimesh 4.12.2，可导出带 PBR 基色的 GLB。
- 装配信息由 `cadkit.export_assembly()` 产出 `assembly.json` + `parts/*.stl`；
  前端 viewer 目前用固定 `PART_COLORS` 轮流上色。
- 后端 planner 走纯文本 prompt（`codex_api.complete(prompt)`），历史存
  `item["history"]`，plan JSON 有 parameters/parts/steps 等字段。

## 组件设计

### 1. 前端输入（static/index.html + main.js + style.css）

- 输入框旁加 📎 附件按钮（隐藏 `<input type=file accept="image/*">`）。
- `#chat-input` 监听 `paste` 事件，取 `clipboardData` 里的图片项。
- 选中图片后，输入框上方显示缩略图 chip（可 × 移除）；一次一张，新图替换旧图。
- 发送前用 canvas 压缩：最长边 ≤1024px，JPEG q≈0.85，输出 data URL。
- `/api/chat` 请求体新增 `image` 字段（data URL，无图时省略）。
- 用户消息气泡内显示缩略图（点击可放大预览可选，非必须）。
- 非图片文件 → 提示拒收；压缩后仍 >8MB → 提示图片过大。

### 2. 后端接入（server/app.py + workflow.py + codex_api.py + planner.py）

- `ChatRequest.image: Optional[str]`；校验 data URL 头（jpeg/png/webp）与
  解码后大小 ≤8MB，非法返回 422。
- 图片落盘 `workspace/<sid>/attachments/round-<n>.<ext>`；history 条目
  `{"role": "user", "text": ..., "image": "attachments/round-<n>.jpg"}`。
- `codex_api.complete(prompt, images=None)`：有图时 body 的 `input` 由字符串
  改为 `[{"role":"user","content":[{"type":"input_text",...},{"type":"input_image",
  "image_url": "data:..."}]}]`；SSE 解析逻辑不变。
- planner 组 prompt 时附带**最近一张**图片（控 token；历史更早的图只在
  history 文本里注明"（用户发过一张图片，方案已吸收）"）。

### 3. 配色管线（server/palette.py 新模块 + planner.py 协议扩展）

- `palette.py`：PIL 把图片缩到 64px，`quantize`/加权统计取 5–6 个主色 hex，
  过滤近白/近黑背景色。纯函数，可单测。
- planner prompt 注入主色列表 + 视觉指令：识别物体几何（用于建模方案），
  并把主色**语义分配**到零件（壶身=红、壶盖=黑…）。
- plan JSON 协议扩展：顶层 `"palette": ["#RRGGBB", ...]`；每个 part 增加
  `"color": "#RRGGBB"`；单体件（无 parts）用顶层 `"color"`。
- `_validate`/`_normalize` 校验 hex 格式；模型漏给 color 时按 palette 顺序回填；
  无图会话这些字段缺省为空，全链路行为与现状一致。

### 4. 渲染与导出（cadkit/assembly.py + generator.py + main.js）

- 颜色写入方式采用 **post-build 合并**：构建成功后由服务端按 plan 里的
  `parts[].color` 合并进 `assembly.json`（按 part id 匹配）。不改
  `export_assembly()` 签名、不依赖模型生成的代码写对颜色——生成代码
  完全无感知，颜色链路 100% 确定性。
- 前端 viewer：零件材质优先 `part.color`，缺省回落 `PART_COLORS`；
  装配清单圆点同步用真实颜色；spec 参数卡顶部渲染色卡条（色块 + hex 文本）。
- post-build 步骤（generator 校验通过后）：trimesh 读 `parts/*.stl` + 颜色 →
  `model.glb`（PBR baseColor）；单体件读 `model.stl` 上整体色。GLB 加入
  files 下载列表。trimesh 失败不阻塞轮次，仅少一个 GLB 产物并记日志。

## 错误处理

| 场景 | 行为 |
|------|------|
| 粘贴/选择非图片 | 前端提示"仅支持图片" |
| 图片过大 | 前端压缩兜底；后端 >8MB 返回 422，气泡显示错误 |
| 模型不回 palette/color | 校验器按 palette 顺序回填；palette 也缺则不上色（回落现状） |
| trimesh GLB 失败 | 记日志跳过，STL/STEP 正常交付 |
| 无图会话 | 所有新字段缺省，行为与现在完全一致（回归测试钉住） |

## 测试

1. `server/ui_image_input_test.py`（stub 后端）：附件/粘贴 → chip 出现与移除 →
   请求体含 `image` → 色卡渲染 → viewer 零件颜色断言。
2. 后端单测：palette 提取（构造双色图）、plan 颜色校验回填、image 字段校验、
   GLB post-build（两个立方体 STL + 颜色 → glb 里材质色正确）。
3. 现有回归全绿：`ui_stream_toggle_test.py`、`ui_drag_test.py`、无图 E2E。
4. 一次真实 E2E：发实物照片 → 澄清 → 方案含色卡 → 生成 → 预览有色 + GLB 下载。

## 非目标

- 纹理贴图 / UV 映射（只做单色材质分配）
- 多图同发（一次一张，新图替换）
- 图生图 / 2D 图案浮雕（另一条产品线）
