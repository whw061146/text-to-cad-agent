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
