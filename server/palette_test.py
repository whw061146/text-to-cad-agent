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
