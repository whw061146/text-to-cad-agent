"""Text-to-CAD 后端: FastAPI + Codex Responses API workflow."""
import asyncio
import json
import os
import re
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import codex_api
import live_stream
from workflow import process_turn, rebuild_turn

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT / "workspace"
STATIC = ROOT / "static"

MODEL_FILE_SUFFIXES = {".stl", ".step", ".stp", ".glb", ".urdf"}

app = FastAPI(title="Text-to-CAD Agent")

# session_id 直接参与文件路径拼接, 必须严格白名单:
# Path("workspace") / "/tmp/x" 会丢弃左侧变成 "/tmp/x", ".." 则能穿出工作区。
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# object_id 同样参与路径拼接(objects/<id>/), 必须和 sid 一样白名单化。
OBJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 同一网页会话串行处理，避免同时写同一 conversation.json。
# 用 LRU 上界防止客户端随意造 sid 把锁表撑爆。
MAX_TRACKED_SESSIONS = 512
session_locks: "OrderedDict[str, asyncio.Lock]" = OrderedDict()


def session_lock(sid: str) -> asyncio.Lock:
    lock = session_locks.get(sid)
    if lock is None:
        lock = asyncio.Lock()
        session_locks[sid] = lock
        _evict_idle_locks()
    else:
        session_locks.move_to_end(sid)
    return lock


def _evict_idle_locks() -> None:
    """按 LRU 淘汰, 但跳过正被持有的锁。

    持有者只是拿着 Lock 对象的引用, 这不阻止它从字典里被淘汰; 一旦淘汰,
    同一会话的下一个请求会 new 出另一把锁, 两个请求就能并发改同一份
    conversation.json —— 互斥形同虚设。所以只能回收空闲的锁。
    """
    for sid in [s for s in session_locks if not session_locks[s].locked()]:
        if len(session_locks) <= MAX_TRACKED_SESSIONS:
            break
        del session_locks[sid]


def validate_session_id(sid: str) -> str:
    if not SESSION_ID_RE.fullmatch(sid):
        raise HTTPException(status_code=400, detail="非法 session_id")
    return sid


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


class Answer(BaseModel):
    question_id: str
    type: str                        # option | custom | skip
    option_id: Optional[str] = None
    text: Optional[str] = None


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str = ""
    answers: list[Answer] = []       # 结构化回答，替代旧版的关键词匹配
    # 前端每轮生成的随机 hex。给了它, 生成就跑在后台任务里, 结果落盘
    # ws/results/<token>.json——POST 连接被反代/浏览器掐断也能凭 token 取回。
    round_token: Optional[str] = None
    # 可选参考图片：data:image/(png|jpeg|webp);base64,...，解码后 ≤8MB。
    image: Optional[str] = None
    # 输出类型偏好: static | assembly | dynamic（缺省=auto，规划器自行判断）。
    mode_hint: Optional[str] = None


def ensure_workspace(sid: str) -> Path:
    ws = WORKSPACE / sid
    ws.mkdir(parents=True, exist_ok=True)
    link = ws / ".claude"
    # exists() 会跟随符号链接: 断链的 symlink 返回 False, 但 symlink_to 仍会
    # FileExistsError。必须用 is_symlink() 判断链接本身是否存在。
    if not link.is_symlink() and not link.exists():
        link.symlink_to(ROOT / ".claude")  # 保留工作流与校验资源的会话内路径
    return ws


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


# ============ 后台任务 + 轮询取结果（超时根治） ============
# 病根: POST /api/chat 同步阻塞到整轮生成结束, 最坏 30+ 分钟——反代/浏览器
# 早把连接掐了, 且 uvicorn 在客户端断开时会**取消 handler 协程**, 生成本身
# 也跟着死。所以生成必须跑在独立的后台任务里, handler 只等一小会:
# 快轮次(澄清)直接返回, 慢轮次返回 pending, 前端凭 round_token 轮询取回。

# 快轮次的同步等待窗口。澄清/规划轮通常 1 分钟内, 25 秒够拿到相当一部分,
# 又远低于常见反代 60s 空闲超时。
PENDING_WAIT_SECONDS = 25

# create_task 的返回值必须持有引用, 否则任务可能被 GC 掉(asyncio 官方警告)。
_bg_tasks: set[asyncio.Task] = set()


def validate_round_token(token: Optional[str]) -> Optional[str]:
    if token is None:
        return None
    # 与 session_id 同一套白名单: token 同样参与文件路径拼接
    if not SESSION_ID_RE.fullmatch(token):
        raise HTTPException(status_code=400, detail="非法 round_token")
    return token


def _result_path(ws: Path, token: str) -> Path:
    return ws / "results" / f"{token}.json"


async def _run_round(sid: str, ws: Path, token: Optional[str],
                     initial_events: list[str], worker,
                     not_found_exc: tuple = ()) -> dict:
    """把一轮生成包进后台任务, handler 最多同步等 PENDING_WAIT_SECONDS。

    任务内部完成加锁、进度写盘、结果落盘; 断连只会取消外层的等待,
    不会取消任务本身。
    """
    progress_path = ws / "progress.json"

    async def _job() -> dict:
        events = list(initial_events)
        # Codex 输出直播的分节计数。planner 内部的带错重试不会体现在这里
        # (它不经过 push_event),分节只按"轮次视角"的阶段切。
        stage_counts = {"planner:request": 0, "codex:request": 0}
        stage_titles = {"planner:request": "需求规划", "codex:request": "建模代码生成"}

        def write_events() -> None:
            progress_path.write_text(
                json.dumps(events, ensure_ascii=False), encoding="utf-8"
            )

        def push_event(event: str):
            # 分节标题在去重之前处理: 连续两次 codex:request(上次调用本身失败,
            # 没有中间事件)不会进 events, 但直播里仍是新的一段。
            if event in stage_counts:
                stage_counts[event] += 1
                live_stream.append(
                    sid,
                    f"\n\n━━━ {stage_titles[event]} · 第 {stage_counts[event]} 次 ━━━\n",
                )
            if not events or events[-1] != event:
                events.append(event)
                write_events()

        try:
            # 进度重置必须在锁内: 否则后到的请求会抹掉正在执行的那一轮的进度,
            # 前端轮询到的会是两条时间线交替跳变。
            async with session_lock(sid):
                # 上一轮的零件直播清单必须清: progress 端点是按 mtime 全局扫的,
                # 不清的话新一轮开始时前端会把上一个作品的零件当本轮直播。
                for stale in ws.glob("objects/*/parts_live.json"):
                    stale.unlink(missing_ok=True)
                # 文本直播同理按轮清零。sink 设在本任务的 context 里,
                # 沿 asyncio.to_thread 传播到所有 Codex 调用,中间层无感。
                live_stream.start(sid)
                codex_api.set_stream_sink(lambda t: live_stream.append(sid, t))
                write_events()
                payload = await worker(push_event)
                push_event("round_done")
            out = {"session_id": sid, **payload, "cost_usd": None}
        except not_found_exc as exc:
            out = {"session_id": sid, "status": "error",
                   "http_status": 404, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - API 边界统一返回可读错误
            out = {"session_id": sid, "status": "error",
                   "http_status": 502, "error": f"Codex 工作流失败: {exc}"}
        if token:
            results_dir = ws / "results"
            results_dir.mkdir(exist_ok=True)
            # 先写临时文件再原子改名: 轮询随时可能读, 不能读到半截 JSON
            tmp = results_dir / f"{token}.json.tmp"
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_result_path(ws, token))
        return out

    task = asyncio.create_task(_job())
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)

    # 不直接 await task: 客户端断开时 uvicorn 取消的是本 handler,
    # asyncio.wait 被取消不影响 task 继续跑。
    # 没给 round_token 的老客户端(http_test/e2e_test/脚本)拿到 pending 也没法
    # 轮询取结果, 对它们保持旧的阻塞语义(timeout=None 等到底)。
    done, _ = await asyncio.wait(
        {task}, timeout=PENDING_WAIT_SECONDS if token else None)
    if task not in done:
        return {"session_id": sid, "pending": True}
    out = task.result()
    if out.get("status") == "error" and out.get("http_status"):
        raise HTTPException(status_code=out["http_status"], detail=out["error"])
    return out


@app.post("/api/chat")
async def chat(req: ChatRequest):
    sid = validate_session_id(req.session_id) if req.session_id else uuid.uuid4().hex[:12]
    ws = ensure_workspace(sid)
    token = validate_round_token(req.round_token)
    answers = [a.model_dump() for a in req.answers]
    if req.image:
        decode_image_data_url(req.image)   # 只做校验, 落盘在 workflow 内(有轮次号)

    mode_hint = req.mode_hint if req.mode_hint in ("static", "assembly", "dynamic") else None

    async def worker(push_event):
        return await process_turn(ws, req.message, answers, push_event,
                                  image=req.image, mode_hint=mode_hint)

    return await _run_round(sid, ws, token, ["round_start", "query_start"], worker)


class RebuildRequest(BaseModel):
    session_id: str
    object_id: str
    parameters: dict = {}            # 只有原参数表里已有的键会生效
    round_token: Optional[str] = None


@app.post("/api/rebuild")
async def rebuild(req: RebuildRequest):
    """按用户改过的参数重新生成，跳过澄清与规划，只调一次 Codex。"""
    sid = validate_session_id(req.session_id)
    ws = ensure_workspace(sid)
    token = validate_round_token(req.round_token)

    if not OBJECT_ID_RE.match(req.object_id):
        raise HTTPException(status_code=400, detail="非法的 object_id")

    async def worker(push_event):
        return await rebuild_turn(ws, req.object_id, req.parameters, push_event)

    return await _run_round(sid, ws, token, ["round_start"], worker,
                            not_found_exc=(ValueError,))


@app.get("/api/result/{sid}/{token}")
async def round_result(sid: str, token: str):
    """凭 round_token 取回一轮生成的结果。没好返回 202, 好了返回 200。

    这是断连自愈的另一半: POST 连接死了不要紧, 结果文件在, 就取得回。
    """
    validate_session_id(sid)
    validate_round_token(token)
    data = read_json(_result_path(WORKSPACE / sid, token))
    if data is None:
        return JSONResponse({"pending": True}, status_code=202)
    return data


@app.get("/models/{sid}/{artifact_path:path}")
async def get_model(sid: str, artifact_path: str):
    validate_session_id(sid)
    session_root = (WORKSPACE / sid).resolve()
    path = (session_root / artifact_path).resolve()
    # assembly.json / motion.json 按文件名单独放行, 而不是把 .json 整个加进白名单:
    # 会话目录里还有 planner.json/conversation.json 这类过程数据, 没必要顺手开出去。
    allowed = (path.suffix.lower() in MODEL_FILE_SUFFIXES
               or path.name in ("assembly.json", "motion.json"))
    if not path.is_relative_to(session_root) or not allowed:
        raise HTTPException(status_code=403, detail="非法路径")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path)


def _latest_live(ws: Path, sid: str) -> Optional[dict]:
    """扫所有 object 的 parts_live.json, 取 mtime 最新的一份。

    内容直接内嵌返回, 前端不用再 fetch 一次 manifest(也就不用给 /models
    白名单开 .json 口子)。跨轮的陈旧清单在 _run_round 开锁后已统一删掉,
    这里扫到的一定是当前轮的。
    """
    best, best_mtime = None, -1.0
    for manifest in ws.glob("objects/*/parts_live.json"):
        try:
            mtime = manifest.stat().st_mtime
        except OSError:
            continue
        if mtime > best_mtime:
            best, best_mtime = manifest, mtime
    if best is None:
        return None
    data = read_json(best)
    if not data or not isinstance(data.get("parts"), list):
        return None
    return {"base": f"/models/{sid}/objects/{best.parent.name}/",
            "parts": data["parts"]}


@app.get("/api/progress/{sid}")
async def progress(sid: str, stream_from: int = 0):
    """当前轮次的执行进度事件, 供前端流程演示抽屉与真实链路同步.

    生成期间附带零件直播清单(live), 前端据此把零件流式加载进场景;
    stream 字段是 Codex 文本输出自 stream_from 起的增量(直播面板用)。
    """
    validate_session_id(sid)
    ws = WORKSPACE / sid
    out = {"events": read_json(ws / "progress.json") or []}
    live = _latest_live(ws, sid)
    if live:
        out["live"] = live
    out["stream"] = live_stream.snapshot(sid, stream_from)
    return out


@app.get("/api/debug/tasks")
async def debug_tasks():
    """排障用：列出所有 asyncio 任务的当前 await 点。"""
    import traceback
    out = []
    for t in asyncio.all_tasks():
        frames = t.get_stack(limit=12)
        stack = []
        for f in frames:
            stack.append(f"{f.f_code.co_filename.rsplit('/',1)[-1]}:{f.f_lineno} {f.f_code.co_name}")
        out.append({"name": t.get_name(), "done": t.done(), "stack": stack})
    return out


@app.get("/api/meta")
async def meta():
    """前端启动时取一次：当前 LLM 引擎等展示信息。"""
    import llm
    return {"engine": llm.ENGINE}


@app.get("/api/status/{sid}")
async def status(sid: str):
    validate_session_id(sid)
    ws = WORKSPACE / sid
    if not ws.exists():
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"session_id": sid, "planner": read_json(ws / "planner.json"),
            "result": read_json(ws / "result.json")}


EXPLAINER_DIST = ROOT / "architecture-explainer" / "dist"
if EXPLAINER_DIST.exists():
    app.mount("/explainer", StaticFiles(directory=str(EXPLAINER_DIST), html=True), name="explainer")

app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("T2C_PORT", "30080")))
