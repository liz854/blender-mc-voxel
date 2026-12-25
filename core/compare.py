"""多方案对比预览图拼图（纯 numpy + core.png，不依赖 PIL / bpy）。

把若干张已渲染好的预览图（路径或数组）拼成带 ASCII 标题栏的网格 PNG。
标签用 ASCII（方案 id、方块数、平均色差），避免无字体环境下中文乱码。
"""

from __future__ import annotations

import os

import numpy as np

from . import png as core_png

# 5x7 点阵字体（'/' 分隔每一行）
_FONT_5X7 = {
    " ": "00000/00000/00000/00000/00000/00000/00000",
    "0": "01110/10001/10011/10101/11001/10001/01110",
    "1": "00100/01100/00100/00100/00100/00100/01110",
    "2": "01110/10001/00001/00010/00100/01000/11111",
    "3": "11110/00001/00001/01110/00001/00001/11110",
    "4": "00010/00110/01010/10010/11111/00010/00010",
    "5": "11111/10000/11110/00001/00001/10001/01110",
    "6": "00110/01000/10000/11110/10001/10001/01110",
    "7": "11111/00001/00010/00100/01000/01000/01000",
    "8": "01110/10001/10001/01110/10001/10001/01110",
    "9": "01110/10001/10001/01111/00001/00010/01100",
    "A": "01110/10001/10001/11111/10001/10001/10001",
    "B": "11110/10001/10001/11110/10001/10001/11110",
    "C": "01110/10001/10000/10000/10000/10001/01110",
    "D": "11100/10010/10001/10001/10001/10010/11100",
    "E": "11111/10000/10000/11110/10000/10000/11111",
    "F": "11111/10000/10000/11110/10000/10000/10000",
    "G": "01110/10001/10000/10111/10001/10001/01111",
    "H": "10001/10001/10001/11111/10001/10001/10001",
    "I": "01110/00100/00100/00100/00100/00100/01110",
    "J": "00111/00010/00010/00010/00010/10010/01100",
    "K": "10001/10010/10100/11000/10100/10010/10001",
    "L": "10000/10000/10000/10000/10000/10000/11111",
    "M": "10001/11011/10101/10101/10001/10001/10001",
    "N": "10001/11001/10101/10011/10001/10001/10001",
    "O": "01110/10001/10001/10001/10001/10001/01110",
    "P": "11110/10001/10001/11110/10000/10000/10000",
    "Q": "01110/10001/10001/10001/10101/10010/01101",
    "R": "11110/10001/10001/11110/10100/10010/10001",
    "S": "01111/10000/10000/01110/00001/00001/11110",
    "T": "11111/00100/00100/00100/00100/00100/00100",
    "U": "10001/10001/10001/10001/10001/10001/01110",
    "V": "10001/10001/10001/10001/10001/01010/00100",
    "W": "10001/10001/10001/10101/10101/10101/01010",
    "X": "10001/10001/01010/00100/01010/10001/10001",
    "Y": "10001/10001/01010/00100/00100/00100/00100",
    "Z": "11111/00001/00010/00100/01000/10000/11111",
    ".": "00000/00000/00000/00000/00000/01100/01100",
    ":": "00000/01100/01100/00000/01100/01100/00000",
    "-": "00000/00000/00000/11111/00000/00000/00000",
    "_": "00000/00000/00000/00000/00000/00000/11111",
    "/": "00001/00010/00010/00100/01000/01000/10000",
    "=": "00000/00000/11111/00000/11111/00000/00000",
    "(": "00010/00100/01000/01000/01000/00100/00010",
    ")": "01000/00100/00010/00010/00010/00100/01000",
}
_FONT_CACHE = {}


def _glyph(ch: str) -> np.ndarray:
    if ch not in _FONT_CACHE:
        rows = _FONT_5X7[ch].split("/")
        _FONT_CACHE[ch] = np.array([[c == "1" for c in r] for r in rows], dtype=bool)
    return _FONT_CACHE[ch]


def draw_text(canvas, x: int, y: int, text: str, color=(255, 255, 255), scale: int = 2):
    """在 RGB uint8 画布上画 ASCII 文字（超出的部分自动裁剪）。"""
    arr = np.asarray(canvas)
    h, w = arr.shape[:2]
    col = np.asarray(color, dtype=np.uint8)
    cx = int(x)
    for raw_ch in str(text).upper():
        ch = raw_ch if raw_ch in _FONT_5X7 else " "
        g = _glyph(ch)
        big = np.repeat(np.repeat(g, scale, axis=0), scale, axis=1)
        gh, gw = big.shape
        x0, y0 = max(cx, 0), max(int(y), 0)
        x1, y1 = min(cx + gw, w), min(int(y) + gh, h)
        if x1 > x0 and y1 > y0:
            sub = big[y0 - int(y) : y1 - int(y), x0 - cx : x1 - cx]
            region = arr[y0:y1, x0:x1]
            region[sub] = col
        cx += gw + scale
    return canvas


def _load_rgb(item) -> np.ndarray:
    if "rgb" in item and item["rgb"] is not None:
        arr = np.asarray(item["rgb"])
        if arr.ndim == 3 and arr.shape[2] == 4:
            bg = arr[0, 0, :3].astype(np.float64)
            alpha = arr[..., 3:4].astype(np.float64) / 255.0
            arr = arr[..., :3].astype(np.float64) * alpha + bg * (1.0 - alpha)
        return np.clip(np.rint(arr[..., :3]), 0, 255).astype(np.uint8)
    path = item["path"]
    with open(path, "rb") as f:
        _w, _h, rgba = core_png.decode(f.read())
    bg = rgba[0, 0, :3].astype(np.float64)
    alpha = rgba[..., 3:4].astype(np.float64) / 255.0
    blended = rgba[..., :3].astype(np.float64) * alpha + bg * (1.0 - alpha)
    return np.clip(np.rint(blended), 0, 255).astype(np.uint8)


def _fit_into_square(rgb: np.ndarray, size: int) -> np.ndarray:
    """保持宽高比缩放并居中放进 size×size 画布，空白用原图角落背景色填充。"""
    h, w = rgb.shape[:2]
    bg = np.median(
        np.concatenate([rgb[:4, :4].reshape(-1, 3), rgb[-4:, -4:].reshape(-1, 3)]), axis=0
    ).astype(np.uint8)
    canvas = np.empty((size, size, 3), dtype=np.uint8)
    canvas[:] = bg
    scale = min(size / max(w, 1), size / max(h, 1))
    nw = max(1, min(size, int(round(w * scale))))
    nh = max(1, min(size, int(round(h * scale))))
    yi = np.clip(np.rint(np.linspace(0, h - 1, nh)).astype(np.int64), 0, h - 1)
    xi = np.clip(np.rint(np.linspace(0, w - 1, nw)).astype(np.int64), 0, w - 1)
    resized = rgb[yi[:, None], xi[None, :]]
    oy, ox = (size - nh) // 2, (size - nw) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized
    return canvas


def build_comparison_grid(
    cells,
    cols: int = 2,
    cell_size: int = 512,
    header_h: int = 50,
    pad: int = 16,
    background=(238, 240, 244),
) -> np.ndarray:
    """cells: [{"title": str, "subtitle": str, "path" 或 "rgb": ...}, ...] -> (H,W,3) uint8。"""
    items = list(cells)
    if not items:
        raise ValueError("对比预览至少要有一个格子")
    n_cols = max(1, min(int(cols), len(items)))
    n_rows = (len(items) + n_cols - 1) // n_cols
    width = n_cols * cell_size + (n_cols + 1) * pad
    height = n_rows * (header_h + cell_size) + (n_rows + 1) * pad
    canvas = np.empty((height, width, 3), dtype=np.uint8)
    canvas[:] = np.asarray(background, dtype=np.uint8)

    for idx, item in enumerate(items):
        r, c = divmod(idx, n_cols)
        x = pad + c * (cell_size + pad)
        y = pad + r * (header_h + cell_size + pad)
        canvas[y : y + header_h, x : x + cell_size] = np.asarray((28, 32, 40), dtype=np.uint8)
        canvas[y + header_h - 1 : y + header_h, x : x + cell_size] = np.asarray(
            (90, 98, 112), dtype=np.uint8
        )
        title = str(item.get("title") or item.get("label") or "")
        sub = str(item.get("subtitle") or "")
        # 标题最长按宽度截断，防止长参数串画出格子外
        max_chars = max(4, (cell_size - 20) // 12)
        draw_text(canvas, x + 10, y + 6, title[:max_chars], color=(255, 255, 255), scale=2)
        if sub:
            max_sub = max(4, (cell_size - 20) // 12)
            draw_text(canvas, x + 10, y + 27, sub[:max_sub], color=(186, 198, 220), scale=2)

        rgb = _fit_into_square(_load_rgb(item), cell_size)
        iy = y + header_h
        canvas[iy : iy + cell_size, x : x + cell_size] = rgb
    return canvas


def write_comparison_grid(cells, out_path: str, **kwargs) -> dict:
    arr = build_comparison_grid(cells, **kwargs)
    out = os.path.abspath(out_path)
    parent = os.path.dirname(out)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out, "wb") as f:
        f.write(core_png.encode_rgb(arr))
    return {"path": out, "width": int(arr.shape[1]), "height": int(arr.shape[0]), "cells": len(cells)}
