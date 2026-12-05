"""Set width/height on the site's guide <img> and <video> tags from the real files.

The attributes reserve the right space while a picture loads, so they must
match each file's shape. Run after new pictures are made:

    python docs/guide-capture/fix_sizes.py
"""

import json
import re
import subprocess
from pathlib import Path

from PIL import Image

SITE = Path(__file__).resolve().parents[1] / "site"
GUIDE = SITE / "assets" / "guide"


def video_size(path: Path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "json", str(path)],
                         capture_output=True, text=True).stdout
    st = json.loads(out or "{}").get("streams") or [{}]
    return st[0].get("width"), st[0].get("height")


def size_of(name: str):
    p = GUIDE / name
    if p.suffix in (".png", ".jpg") and p.exists():
        return Image.open(p).size
    if p.suffix in (".webm", ".mp4") and p.exists():
        return video_size(p)
    return None, None


def fix_tag(tag: str) -> str:
    m = re.search(r'\ssrc="assets/guide/([^"]+)"', tag)
    if not m:
        return tag
    w, h = size_of(m.group(1))
    if not w:
        return tag
    tag = re.sub(r'\swidth="\d+"', "", tag)
    tag = re.sub(r'\sheight="\d+"', "", tag)
    return re.sub(r"^<(img|video)", lambda t: f'<{t.group(1)} width="{w}" height="{h}"', tag)


def main():
    for page in sorted(SITE.glob("*.html")):
        s = page.read_text()
        s2 = re.sub(r"<img\b[^>]*>", lambda m: fix_tag(m.group(0)), s)

        def video(m):
            block = m.group(0)
            src = re.search(r'<source src="(assets/guide/[^"]+\.mp4)"', block)
            open_tag = re.match(r"<video\b[^>]*>", block).group(0)
            if not src:
                return block
            w, h = size_of(src.group(1)[len("assets/guide/"):])
            if not w:
                return block
            tag = re.sub(r'\swidth="\d+"', "", open_tag)
            tag = re.sub(r'\sheight="\d+"', "", tag)
            tag = tag.replace("<video", f'<video width="{w}" height="{h}"', 1)
            return tag + block[len(open_tag):]
        s2 = re.sub(r"<video\b.*?</video>", video, s2, flags=re.S)
        if s2 != s:
            page.write_text(s2)
            print("updated", page.name)


if __name__ == "__main__":
    main()
