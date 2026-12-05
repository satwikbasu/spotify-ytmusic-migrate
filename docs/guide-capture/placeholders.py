"""Make a plain stand-in for every guide picture the site uses but that does not exist yet.

Stand-ins are small cream cards that say "Picture coming soon", so the site
never shows a broken image while the hand-taken shots are pending. A real
picture saved under the same name simply replaces one. Existing files are
never touched.

    python docs/guide-capture/placeholders.py          # create missing ones
    python docs/guide-capture/placeholders.py --list   # only list what is missing
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SITE = REPO / "docs" / "site"
GUIDE = SITE / "assets" / "guide"
FONT = REPO / "assets" / "fonts" / "Figtree-SemiBold.ttf"
MARK = REPO / "assets" / "icons" / "app-icon-256.png"

CREAM, INK, MUTED, LINE = (246, 239, 232), (30, 27, 24), (94, 85, 77), (226, 214, 202)


def referenced() -> set:
    names = set()
    for page in SITE.glob("*.html"):
        for m in re.finditer(r'assets/guide/([\w.-]+\.(?:png|jpg))', page.read_text()):
            names.add(m.group(1))
    return names


def card(name: str, size=(1600, 1000)) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, CREAM)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((24, 24, w - 24, h - 24), radius=36, outline=LINE, width=6)
    try:
        icon = Image.open(MARK).convert("RGBA").resize((160, 160))
        img.paste(icon, (w // 2 - 80, h // 2 - 210), icon)
    except OSError:
        pass
    big = ImageFont.truetype(str(FONT), 64)
    small = ImageFont.truetype(str(FONT), 36)
    d.text((w // 2, h // 2 + 40), "Picture coming soon", fill=INK, font=big, anchor="mm")
    d.text((w // 2, h // 2 + 120), name, fill=MUTED, font=small, anchor="mm")
    return img


def main(argv):
    missing = sorted(n for n in referenced() if not (GUIDE / n).exists())
    for n in missing:
        print("missing", n)
        if "--list" in argv:
            continue
        img = card(n.rsplit(".", 1)[0].replace(".poster", ""))
        if n.endswith(".jpg"):
            img.save(GUIDE / n, quality=80)
        else:
            img.save(GUIDE / n, optimize=True)


if __name__ == "__main__":
    main(sys.argv[1:])
