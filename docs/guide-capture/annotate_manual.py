"""Add rings and step numbers to the hand-taken shots, and blur what must not show.

Edit ``MANUAL`` below with boxes measured on each picture (in image pixels,
for example with any image viewer that shows the pointer position), then run:

    python docs/guide-capture/annotate_manual.py            # every listed file
    python docs/guide-capture/annotate_manual.py win-02-smartscreen

The original is kept next to it as ``.NAME.orig.png`` (git-ignored), so the
script can be run again after changing a box.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from annotate import Mark, Style, annotate  # noqa: E402

GUIDE = Path(__file__).resolve().parents[1] / "site" / "assets" / "guide"

# file -> {"scale": display scale of the shot (1.5 for 150%),
#          "rings": [(x, y, w, h, number or None)], "blur": [(x, y, w, h)]}
MANUAL: dict = {
    # "win-02-smartscreen": {"scale": 1.5, "rings": [(0, 0, 10, 10, 1)], "blur": []},
}


def blur(img: Image.Image, boxes) -> Image.Image:
    for x, y, w, h in boxes:
        region = img.crop((x, y, x + w, y + h)).filter(ImageFilter.GaussianBlur(max(12, h // 3)))
        img.paste(region, (x, y))
    return img


def main(names):
    for name, spec in MANUAL.items():
        if names and name not in names:
            continue
        path = GUIDE / f"{name}.png"
        orig = GUIDE / f".{name}.orig.png"
        if not orig.exists():
            if not path.exists():
                print("missing", path)
                continue
            path.replace(orig)
        img = blur(Image.open(orig).convert("RGB"), spec.get("blur", []))
        marks = [Mark(box=r[:4], number=r[4]) for r in spec.get("rings", [])]
        annotate(img, marks, Style(scale=spec.get("scale", 1.5))).save(path, optimize=True)
        print("saved", path.name)


if __name__ == "__main__":
    main(sys.argv[1:])
