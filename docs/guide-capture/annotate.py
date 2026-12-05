"""Draw guide annotations (highlight ring, step number, optional spotlight) on a PNG.

Everything is drawn with Pillow on a 4x supersampled overlay and scaled down,
so edges stay smooth at any size. Boxes are given in image pixels.

    python annotate.py in.png out.png --ring 100,40,220,36 --badge 1
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FONT_BOLD = REPO / "assets" / "fonts" / "Figtree-Bold.ttf"

# Brand: the light-background spark reads on white browser UI and on dark UI.
SPARK = (217, 70, 42)          # #D9462A
SPARK_SOFT = (255, 107, 74)    # #FF6B4A, used for the outer glow
WHITE = (255, 255, 255)

SS = 4  # supersampling factor for the overlay


@dataclass
class Mark:
    """One thing to point at. ``box`` is (x, y, w, h) in image pixels."""
    box: Sequence[float]
    number: Optional[int] = None
    pad: float = 10.0
    badge_side: str = "left"   # left | right | top | bottom


@dataclass
class Style:
    scale: float = 2.0         # device scale of the screenshot; sizes below are in CSS px
    ring_width: float = 3.0
    radius: float = 10.0
    badge_size: float = 30.0
    spotlight: float = 0.0     # 0..1 darkness outside the rings
    glow: bool = True
    extra: dict = field(default_factory=dict)


def _font(px: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(FONT_BOLD), px)
    except OSError:
        return ImageFont.load_default()


def _ring_rect(m: Mark, s: Style, size=None):
    x, y, w, h = m.box
    p = m.pad * s.scale
    x0, y0, x1, y1 = x - p, y - p, x + w + p, y + h + p
    if size:  # keep the whole ring on the picture
        edge = s.ring_width * s.scale
        W, H = size
        x0, y0 = max(x0, edge), max(y0, edge)
        x1, y1 = min(x1, W - edge), min(y1, H - edge)
    return (x0, y0, x1, y1)


def _badge_center(rect, m: Mark, s: Style, size):
    x0, y0, x1, y1 = rect
    r = size / 2
    gap = 6 * s.scale
    cy = (y0 + y1) / 2
    cx = (x0 + x1) / 2
    if m.badge_side == "right":
        return x1 + gap + r, cy
    if m.badge_side == "top":
        return cx, y0 - gap - r
    if m.badge_side == "bottom":
        return cx, y1 + gap + r
    return x0 - gap - r, cy


def annotate(img: Image.Image, marks: Iterable[Mark], style: Style = Style()) -> Image.Image:
    marks = list(marks)
    base = img.convert("RGBA")
    W, H = base.size
    s = style

    if s.spotlight > 0 and marks:
        shade = Image.new("L", (W * SS, H * SS), int(255 * s.spotlight))
        d = ImageDraw.Draw(shade)
        for m in marks:
            x0, y0, x1, y1 = (v * SS for v in _ring_rect(m, s, (W, H)))
            d.rounded_rectangle((x0, y0, x1, y1), radius=s.radius * s.scale * SS, fill=0)
        shade = shade.resize((W, H), Image.LANCZOS)
        dark = Image.new("RGBA", (W, H), (20, 18, 16, 255))
        dark.putalpha(shade)
        base = Image.alpha_composite(base, dark)

    overlay = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    rw = s.ring_width * s.scale * SS
    rad = s.radius * s.scale * SS
    for m in marks:
        rect = tuple(v * SS for v in _ring_rect(m, s, (W, H)))
        if s.glow:
            glow = Image.new("RGBA", overlay.size, (0, 0, 0, 0))
            ImageDraw.Draw(glow).rounded_rectangle(rect, radius=rad, outline=SPARK_SOFT + (150,),
                                                   width=int(rw * 2.6))
            overlay = Image.alpha_composite(overlay, glow.filter(ImageFilter.GaussianBlur(rw)))
            d = ImageDraw.Draw(overlay)
        d.rounded_rectangle(rect, radius=rad, outline=SPARK + (255,), width=int(rw))
    for m in marks:
        if m.number is None:
            continue
        rect = tuple(v * SS for v in _ring_rect(m, s, (W, H)))
        size = s.badge_size * s.scale * SS
        cx, cy = _badge_center(rect, m, s, size)
        cx = min(max(cx, size / 2 + 2), W * SS - size / 2 - 2)
        cy = min(max(cy, size / 2 + 2), H * SS - size / 2 - 2)
        r = size / 2
        d.ellipse((cx - r - 3 * SS * s.scale, cy - r - 3 * SS * s.scale,
                   cx + r + 3 * SS * s.scale, cy + r + 3 * SS * s.scale), fill=WHITE + (255,))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=SPARK + (255,))
        font = _font(int(size * 0.58))
        d.text((cx, cy + size * 0.02), str(m.number), fill=WHITE + (255,), font=font, anchor="mm")
    overlay = overlay.resize((W, H), Image.LANCZOS)
    return Image.alpha_composite(base, overlay).convert("RGB")


def crop(img: Image.Image, box: Optional[Sequence[float]]) -> Image.Image:
    if not box:
        return img
    x, y, w, h = (int(round(v)) for v in box)
    x, y = max(0, x), max(0, y)
    return img.crop((x, y, min(img.width, x + w), min(img.height, y + h)))


def _parse_box(text: str):
    return [float(v) for v in text.split(",")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--ring", action="append", default=[], type=_parse_box,
                    help="x,y,w,h in image pixels (repeatable)")
    ap.add_argument("--badge", action="append", default=[], type=int)
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--spotlight", type=float, default=0.0)
    a = ap.parse_args(argv)
    marks = [Mark(box=b, number=(a.badge[i] if i < len(a.badge) else None))
             for i, b in enumerate(a.ring)]
    out = annotate(Image.open(a.src), marks, Style(scale=a.scale, spotlight=a.spotlight))
    out.save(a.dst, optimize=True)


if __name__ == "__main__":
    main()
