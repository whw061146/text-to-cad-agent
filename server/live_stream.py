"""每会话一份的 Codex 输出内存直播缓冲。

只服务于"生成期间让用户看到 Codex 在输出什么"这一个目的:单 uvicorn 进程,
进程重启只丢直播视图,不丢任何真实状态(事件与结果都在文件里)。
append 在 asyncio.to_thread 的工作线程里被调用,snapshot 在事件循环里被调用,
所以必须加锁。
"""

from __future__ import annotations

import threading
from collections import OrderedDict

# 单轮直播上限。超过后追加一次截断标记就不再收:面板是给人看的,
# 1MB 文本早已超过任何人会读的量,继续攒只是白占内存。
MAX_CHARS = 1_000_000
# 会话数上限,LRU 淘汰:防止乱造 sid 把内存撑爆(与 app.session_locks 同思路)。
MAX_SESSIONS = 256

_TRUNCATED_MARK = "\n…[输出过长,直播已截断,完整结果不受影响]\n"

_lock = threading.Lock()
_streams: "OrderedDict[str, dict]" = OrderedDict()


def start(sid: str) -> None:
    """新一轮开始:清空该会话的缓冲。"""
    with _lock:
        _streams[sid] = {"chunks": [], "len": 0, "truncated": False}
        _streams.move_to_end(sid)
        while len(_streams) > MAX_SESSIONS:
            _streams.popitem(last=False)


def append(sid: str, text: str) -> None:
    if not text:
        return
    with _lock:
        entry = _streams.get(sid)
        if entry is None or entry["truncated"]:
            return
        if entry["len"] + len(text) > MAX_CHARS:
            text = _TRUNCATED_MARK
            entry["truncated"] = True
        entry["chunks"].append(text)
        entry["len"] += len(text)


def snapshot(sid: str, from_: int = 0) -> dict:
    """返回 from_ 之后的增量。from_ 超界(新轮/重启)时从头给,前端据此重置面板。"""
    with _lock:
        entry = _streams.get(sid)
        if entry is None:
            return {"from": 0, "text": "", "len": 0}
        total = entry["len"]
        from_ = from_ if 0 <= from_ <= total else 0
        if from_ == total:
            return {"from": from_, "text": "", "len": total}
        text = "".join(entry["chunks"])
    return {"from": from_, "text": text[from_:], "len": total}
