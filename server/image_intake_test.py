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
