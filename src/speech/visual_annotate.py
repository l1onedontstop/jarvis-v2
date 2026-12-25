"""Set-of-Mark style screenshot annotation (numbers + zoom inset + ruler).

Independently implemented for jarvis-v2. All drawing happens on an in-memory
copy; the real screen is never modified.

Public API:
    annotate(image, elements, ...) -> (annotated_image, table_text)
    draw_ruler(image, ...) -> PIL.Image
    zoom_inset(image, bbox, ...) -> PIL.Image
    capture_screen() -> PIL.Image
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

_CYAN = (102, 246, 255)
_YELLOW = (255, 214, 64)
_GREEN = (64, 235, 130)
_DARK = (10, 16, 26)
_WHITE = (240, 250, 255)


def _font(size: int, bold: bool = True) -> ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ]
    for path in candidates:
        try:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _badge(draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str,
           bg: tuple[int, int, int] = _YELLOW, fg: tuple[int, int, int] = _DARK,
           font: Optional[ImageFont.ImageFont] = None) -> tuple[int, int, int, int]:
    font = font or _font(18)
    label = str(text)
    try:
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    except Exception:
        tw, th = 8 * len(label), 14
    pad_x, pad_y = 8, 5
    bw, bh = int(tw + pad_x * 2), int(max(th + pad_y * 2, 24))
    x0 = int(cx - bw / 2)
    y0 = int(cy - bh / 2)
    # dark outline + badge
    draw.rounded_rectangle([x0 - 2, y0 - 2, x0 + bw + 2, y0 + bh + 2], radius=7, fill=_DARK)
    draw.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=6, fill=bg)
    tx = x0 + (bw - tw) / 2
    ty = y0 + (bh - th) / 2 - 1
    draw.text((tx, ty), label, fill=fg, font=font)
    return x0, y0, x0 + bw, y0 + bh


def normalize_elements(elements: Iterable[dict], width: int, height: int) -> list[dict]:
    """Normalize element dicts to pixel boxes.

    Accepts either:
      {'x': px, 'y': px, 'w': px, 'h': px, 'label': str}
      {'box': [x0, y0, x1, y1], 'label': str}
      {'nx': 0..1000, 'ny': 0..1000, 'nw': 0..1000, 'nh': 0..1000, 'label': str}
    """
    out = []
    for idx, el in enumerate(elements or []):
        if not isinstance(el, dict):
            continue
        label = str(el.get("label") or el.get("name") or el.get("text") or "").strip()
        try:
            if "box" in el and isinstance(el["box"], (list, tuple)) and len(el["box"]) == 4:
                x0, y0, x1, y1 = [float(v) for v in el["box"]]
            elif all(k in el for k in ("nx", "ny", "nw", "nh")):
                x0 = float(el["nx"]) * width / 1000.0
                y0 = float(el["ny"]) * height / 1000.0
                x1 = (float(el["nx"]) + float(el["nw"])) * width / 1000.0
                y1 = (float(el["ny"]) + float(el["nh"])) * height / 1000.0
            else:
                x0, y0 = float(el.get("x", 0)), float(el.get("y", 0))
                x1, y1 = x0 + float(el.get("w", 0)), y0 + float(el.get("h", 0))
        except Exception:
            continue
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        x0, x1 = max(0.0, min(width, x0)), max(0.0, min(width, x1))
        y0, y1 = max(0.0, min(height, y0)), max(0.0, min(height, y1))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        out.append({
            "index": len(out) + 1,
            "label": label,
            "box": [x0, y0, x1, y1],
            "cx": (x0 + x1) / 2.0,
            "cy": (y0 + y1) / 2.0,
        })
    return out


def table_text(elems: list[dict], width: int, height: int) -> str:
    if not elems:
        return "【坐标标尺】未提供界面元素，已绘制 0-1000 归一化坐标标尺；点击坐标请勿自行估算，按标尺读数。"
    lines = [
        "【编号坐标表】按编号选择目标并原样使用坐标（坐标已归一化到 0-1000）：",
    ]
    for e in elems:
        x0, y0, x1, y1 = e["box"]
        nx = round(e["cx"] * 1000.0 / width)
        ny = round(e["cy"] * 1000.0 / height)
        nx0, ny0 = round(x0 * 1000.0 / width), round(y0 * 1000.0 / height)
        nx1, ny1 = round(x1 * 1000.0 / width), round(y1 * 1000.0 / height)
        label = f" label={e['label']!r}" if e["label"] else ""
        lines.append(f"#{e['index']}: center=({nx},{ny}) box=({nx0},{ny0},{nx1},{ny1}){label}")
    return "\n".join(lines)


def draw_ruler(image: Image.Image) -> Image.Image:
    """Fallback normalized 0-1000 coordinate ruler drawn on a copy."""
    out = image.convert("RGBA")
    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = out.size
    font = _font(14)
    line = (102, 246, 255, 70)
    major = (255, 230, 110, 160)
    for n in range(100, 1001, 100):
        x = round(n * w / 1000.0)
        draw.line([(x, 0), (x, h)], fill=major, width=1)
    for n in range(100, 1001, 100):
        y = round(n * h / 1000.0)
        draw.line([(0, y), (w, y)], fill=line, width=1)
    for n in range(100, 1001, 100):
        x = round(n * w / 1000.0)
        _badge(draw, x, 18, str(n), _YELLOW, _DARK, font)
        _badge(draw, x, h - 18, str(n), _YELLOW, _DARK, font)
        y = round(n * h / 1000.0)
        _badge(draw, 26, y, str(n), (80, 200, 240), _DARK, font)
        _badge(draw, w - 26, y, str(n), (80, 200, 240), _DARK, font)
    return Image.alpha_composite(out, overlay).convert("RGB")


def zoom_inset(image: Image.Image, bbox: tuple[float, float, float, float],
               scale: float = 1.8, max_fraction_of_height: float = 0.28) -> Image.Image:
    """Paste a magnified copy of bbox centered at the top of the image."""
    src = image.convert("RGB")
    w, h = src.size
    x0, y0, x1, y1 = [int(round(v)) for v in bbox]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x1), min(h, y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return src
    crop = src.crop((x0, y0, x1, y1))
    cw, ch = crop.size
    max_w = w - 24
    max_h = int(h * max_fraction_of_height)
    eff = min(scale, max_w / cw, max_h / ch)
    if eff <= 1.05:
        return src
    nw, nh = max(1, int(cw * eff)), max(1, int(ch * eff))
    zoom = crop.resize((nw, nh), Image.Resampling.NEAREST)
    out = src.copy()
    dx, dy = (w - nw) // 2, 8
    draw = ImageDraw.Draw(out)
    draw.rectangle([dx - 4, dy - 4, dx + nw + 4, dy + nh + 4], fill=_DARK, outline=_CYAN, width=2)
    out.paste(zoom, (dx, dy))
    return out


def annotate(image: Image.Image, elements: Optional[Iterable[dict]] = None,
             *, zoom: bool = True, zoom_bbox: Optional[tuple[float, float, float, float]] = None,
             ruler_fallback: bool = True) -> tuple[Image.Image, str]:
    """Draw numbered badges on a copy of the screenshot and return (image, text)."""
    src = image.convert("RGB")
    w, h = src.size
    elems = normalize_elements(elements or [], w, h)
    if not elems:
        if ruler_fallback:
            return draw_ruler(src), table_text([], w, h)
        return src, table_text([], w, h)

    out = src
    # Optional magnified inset before annotation (so badges aren't scaled).
    if zoom:
        if zoom_bbox is None:
            xs0 = min(e["box"][0] for e in elems)
            ys0 = min(e["box"][1] for e in elems)
            xs1 = max(e["box"][2] for e in elems)
            ys1 = max(e["box"][3] for e in elems)
            zoom_bbox = (xs0, ys0, xs1, ys1)
        out = zoom_inset(out, zoom_bbox)

    overlay = Image.new("RGBA", out.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _font(18)
    for e in elems:
        x0, y0, x1, y1 = e["box"]
        draw.rectangle([x0, y0, x1, y1], outline=_CYAN + (220,), width=2)
        # crosshair at click center
        cx, cy = e["cx"], e["cy"]
        draw.line([(cx - 8, cy), (cx + 8, cy)], fill=_GREEN + (255,), width=2)
        draw.line([(cx, cy - 8), (cx, cy + 8)], fill=_GREEN + (255,), width=2)
        # badge above top-left corner, clamped inside image
        bx = max(18, min(w - 18, x0 + 10))
        by = y0 - 14 if y0 > 26 else y1 + 14
        _badge(draw, bx, by, f"#{e['index']}", _YELLOW, _DARK, font)
        if e["label"]:
            lx, ly = x1 + 6, y0
            if lx > w - 120:
                lx = max(4, x0)
                ly = y1 + 4
            draw.text((lx, ly), e["label"][:24], fill=_WHITE + (235,), font=_font(14, bold=False))
    result = Image.alpha_composite(out.convert("RGBA"), overlay).convert("RGB")
    return result, table_text(elems, w, h)


def capture_screen() -> Image.Image:
    """Capture the primary screen (Windows/macOS) with Pillow ImageGrab."""
    from PIL import ImageGrab
    return ImageGrab.grab().convert("RGB")


def annotate_screen_to_files(out_dir: str, elements: Optional[Iterable[dict]] = None,
                             image_path: Optional[str] = None,
                             *, zoom: bool = True) -> tuple[str, str, str]:
    """Capture (or load) a screenshot, annotate it and write PNG + TXT.

    Returns (image_out_path, text_out_path, table_text).
    """
    os.makedirs(out_dir, exist_ok=True)
    image = Image.open(image_path).convert("RGB") if image_path else capture_screen()
    annotated, text = annotate(image, elements, zoom=zoom)
    stamp = str(int(np.datetime64("now", "ms").astype("int64")))
    img_out = os.path.join(out_dir, f"annotated_{stamp}.png")
    txt_out = os.path.join(out_dir, f"annotated_{stamp}.txt")
    annotated.save(img_out)
    with open(txt_out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    return img_out, txt_out, text
