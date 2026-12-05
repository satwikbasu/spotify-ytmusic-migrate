"""Capture the "add the extension" screenshots and clips from real browsers.

Runs inside the ``ferry-guide-capture`` container (see Dockerfile and run.sh),
which has the vendors' own stable builds of Chrome, Edge and Brave and an Xvfb
display. Each browser gets a brand-new profile, English UI, light theme and a
1280x800 window at device scale 2. Nothing is signed in.

The browser is started as a normal program (not through an automation launch),
so there is no "controlled by automated software" bar. Playwright attaches over
the DevTools port to read element positions and press page buttons; browser UI
(the puzzle-piece menu) is clicked with xdotool, like a person would.

"Load unpacked" opens the operating system's folder picker, which is not what
Windows users see, so the extension is loaded through the DevTools
``Extensions.loadUnpacked`` command instead and the picker is shot by hand on
Windows (MANUAL_SHOTS.md).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml
from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from annotate import Mark, Style, annotate, crop  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DISPLAY = ":99"


def log(*a):
    print("[capture]", *a, flush=True)


# ----------------------------------------------------------------------------
# Display, grabbing, mouse
# ----------------------------------------------------------------------------

class Screen:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.proc = subprocess.Popen(
            ["Xvfb", DISPLAY, "-screen", "0", f"{w}x{h}x24", "-dpi", "192", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.environ["DISPLAY"] = DISPLAY
        for _ in range(50):
            if subprocess.run(["xdpyinfo"], capture_output=True).returncode == 0:
                return
            time.sleep(0.1)
        raise RuntimeError("Xvfb did not start")

    def grab(self) -> Image.Image:
        out = subprocess.run(["import", "-display", DISPLAY, "-window", "root", "png:-"],
                             capture_output=True, check=True).stdout
        from io import BytesIO
        return Image.open(BytesIO(out)).convert("RGB")

    def stop(self):
        self.proc.terminate()


def mouse_to(x: float, y: float, steps: int = 0, duration: float = 0.0):
    """Move the real X pointer (screen pixels). With steps, glide there."""
    if steps:
        cur = subprocess.run(["xdotool", "getmouselocation", "--shell"], capture_output=True,
                             text=True).stdout
        vals = dict(line.split("=") for line in cur.split() if "=" in line)
        x0, y0 = float(vals.get("X", 0)), float(vals.get("Y", 0))
        for i in range(1, steps + 1):
            t = i / steps
            t = t * t * (3 - 2 * t)  # ease in-out
            subprocess.run(["xdotool", "mousemove", str(int(x0 + (x - x0) * t)),
                            str(int(y0 + (y - y0) * t))])
            time.sleep(duration / steps)
    subprocess.run(["xdotool", "mousemove", str(int(x)), str(int(y))])


def click():
    subprocess.run(["xdotool", "click", "1"])


class Recorder:
    """Lossless screen recording of a region; encoded for the web afterwards."""

    def __init__(self, path: Path, region, fps: int = 30):
        x, y, w, h = (int(v) for v in region)
        self.path = path
        self.proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "x11grab", "-draw_mouse", "1",
             "-framerate", str(fps), "-video_size", f"{w}x{h}", "-i", f"{DISPLAY}+{x},{y}",
             "-c:v", "libx264rgb", "-crf", "0", "-preset", "ultrafast", str(path)],
            stdin=subprocess.PIPE)
        time.sleep(0.6)

    def stop(self):
        try:
            self.proc.communicate(b"q", timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.send_signal(signal.SIGINT)
            self.proc.wait(10)


def encode_clip(raw: Path, out_base: Path, width: int, trim_start: float = 0.0,
                hold_end: float = 1.2):
    """raw -> .webm (VP9) + .mp4 (H.264) + .poster.jpg, silent, small."""
    vf = (f"tpad=stop_mode=clone:stop_duration={hold_end},"
          f"scale={width}:-2:flags=lanczos,format=yuv420p")
    common = ["ffmpeg", "-loglevel", "error", "-y", "-ss", str(trim_start), "-i", str(raw), "-an",
              "-vf", vf, "-r", "30"]
    subprocess.run(common + ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "42", "-row-mt", "1",
                             "-deadline", "good", "-cpu-used", "2",
                             str(out_base.with_suffix(".webm"))], check=True)
    subprocess.run(common + ["-c:v", "libx264", "-preset", "veryslow", "-crf", "30",
                             "-tune", "stillimage", "-movflags", "+faststart",
                             "-profile:v", "high", str(out_base.with_suffix(".mp4"))], check=True)
    # Poster: the last frame (the finished state reads best as a still).
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-sseof", "-0.6",
                    "-i", str(out_base.with_suffix(".mp4")), "-frames:v", "1", "-update", "1", "-q:v", "4",
                    str(out_base.parent / (out_base.name + ".poster.jpg"))], check=True)


# ----------------------------------------------------------------------------
# Extension copy
# ----------------------------------------------------------------------------

def prepare_extension(cfg: dict, workdir: Path) -> Path:
    src = REPO / cfg.get("source", "extension")
    dst = workdir / "extension"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("dist", "*.sh", "*.md",
                                                            "manifest.firefox.json"))
    ov = cfg.get("preview_overrides") or {}
    manifest = json.loads((dst / "manifest.json").read_text())
    if ov and manifest.get("name") != ov.get("name"):
        # Only until the rebranded extension lands: show what it will look like.
        log("extension is not rebranded yet; applying preview overrides")
        for k in ("name", "description"):
            if k in ov:
                manifest[k] = ov[k]
        if "default_title" in ov:
            manifest.setdefault("action", {})["default_title"] = ov["default_title"]
        if "icons_from" in ov:
            for size in (16, 32, 48, 128):
                p = REPO / ov["icons_from"].format(size=size)
                if p.exists():
                    shutil.copy(p, dst / "icons" / f"icon-{size}.png")
        (dst / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return dst


# ----------------------------------------------------------------------------
# One browser session
# ----------------------------------------------------------------------------

class BrowserRun:
    def __init__(self, key: str, bcfg: dict, dcfg: dict, screen: Screen, pw, workdir: Path,
                 port: int, keep_profile: bool = False):
        self.key, self.cfg, self.d, self.screen = key, bcfg, dcfg, screen
        self.scale = dcfg["scale"]
        self.profile = workdir / f"profile-{key}"
        if not keep_profile:
            if self.profile.exists():
                shutil.rmtree(self.profile)
            self.profile.mkdir(parents=True)
        w, h = dcfg["window"]
        args = [bcfg["executable"], f"--user-data-dir={self.profile}",
                f"--remote-debugging-port={port}", "--enable-unsafe-extension-debugging",
                "--no-first-run", "--no-default-browser-check", "--lang=en-US",
                "--accept-lang=en-US", f"--force-device-scale-factor={self.scale}",
                "--window-position=0,0", f"--window-size={w},{h}",
                "--password-store=basic", "--disable-session-crashed-bubble",
                "--hide-crash-restore-bubble", "--no-sandbox", "--test-type",
                *bcfg.get("args", []), "about:blank"]
        env = dict(os.environ, XCURSOR_SIZE=str(int(24 * self.scale)), LANG="en_US.UTF-8")
        self.proc = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                self.browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        else:
            raise RuntimeError(f"{key} did not open its DevTools port")
        self.context = self.browser.contexts[0]
        time.sleep(2)
        pages = self.context.pages
        self.page = pages[0] if pages else self.context.new_page()
        for extra in pages[1:]:  # welcome tabs
            extra.close()
        self.page.bring_to_front()

    # geometry -------------------------------------------------------------
    def content_origin(self):
        """Screen-pixel position of the page's top-left corner."""
        o = self.page.evaluate(
            "() => ({x: window.screenX, y: window.screenY, ow: window.outerWidth,"
            " oh: window.outerHeight, iw: window.innerWidth, ih: window.innerHeight})")
        top = o["oh"] - o["ih"]
        left = (o["ow"] - o["iw"]) / 2
        return (o["x"] + left) * self.scale, (o["y"] + top) * self.scale

    def window_rect(self):
        w, h = self.d["window"]
        return (0, 0, w * self.scale, h * self.scale)

    def box(self, target: dict):
        """Screen-pixel box of a page element from a target spec."""
        if "card_of" in target:
            # The nearest ancestor of a text at least min_width x min_height:
            # the whole extension card, whatever the browser calls its parts.
            loc = self.page.get_by_text(target["card_of"], exact=True).first
            loc.wait_for(state="visible", timeout=15000)
            b = loc.evaluate("""(el, [minW, minH]) => {
                let n = el;
                while (n) {
                  const r = n.getBoundingClientRect();
                  if (r.width >= minW && r.height >= minH)
                    return {x: r.x, y: r.y, width: r.width, height: r.height};
                  n = n.parentElement || (n.getRootNode() && n.getRootNode().host);
                }
                const r = el.getBoundingClientRect();
                return {x: r.x, y: r.y, width: r.width, height: r.height};
            }""", [target.get("min_width", 0), target.get("min_height", 0)])
        else:
            loc = self.locate(target)
            loc.wait_for(state="visible", timeout=15000)
            b = loc.bounding_box()
        ox, oy = self.content_origin()
        s = self.scale
        return [ox + b["x"] * s, oy + b["y"] * s, b["width"] * s, b["height"] * s]

    def locate(self, t: dict):
        p = self.page
        if "role" in t:
            loc = p.get_by_role(t["role"], name=re.compile(t["name"], re.I))
        elif "label" in t:
            loc = p.get_by_label(re.compile(t["label"], re.I))
        elif "text" in t:
            loc = p.get_by_text(re.compile(t["text"], re.I))
        else:
            loc = p.locator(t["css"])
        return loc.first

    def toolbar_point(self, xy):
        """A browser-UI point from shots.yaml: CSS px from the window's top-left;
        a negative x counts from the right edge."""
        x, y = xy
        w, _ = self.d["window"]
        if x < 0:
            x = w + x
        return x * self.scale, y * self.scale

    def toolbar_box(self, b):
        x, y = self.toolbar_point(b[:2])
        return [x, y, b[2] * self.scale, b[3] * self.scale]

    # actions --------------------------------------------------------------
    def open_extensions(self):
        self.page.goto(self.cfg["extensions_url"])
        self.page.wait_for_timeout(1500)
        for xy in self.cfg.get("dismiss_clicks", []):
            mouse_to(*self.toolbar_point(xy))
            click()
            self.page.wait_for_timeout(800)
        self.unfocus()
        mouse_to(self.screen.w - 4, self.screen.h - 4)  # pointer out of the way

    def unfocus(self):
        """Drop the search box's focus ring: a person arriving by mouse has none."""
        self.page.evaluate("""() => { let a = document.activeElement;
            while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
            if (a && a.blur) a.blur(); }""")
        self.page.wait_for_timeout(300)

    def hide_promos(self):
        """Hide sidebar promo boxes (they come and go between builds and are not
        part of the steps). Only boxes containing a ``hide_text`` from shots.yaml."""
        for text in self.cfg.get("hide_text", []):
            self.page.evaluate("""(text) => {
                const walk = (root) => {
                  for (const el of root.querySelectorAll('*')) {
                    if (el.shadowRoot) walk(el.shadowRoot);
                    const own = [...el.childNodes].some(
                        n => n.nodeType === 3 && n.textContent.includes(text));
                    if (own) el.style.visibility = 'hidden';
                  }
                };
                walk(document);
                // Some promos only appear after Developer mode is switched on.
                window.__ferryHide = window.__ferryHide || [];
                if (!window.__ferryHide.includes(text)) {
                  window.__ferryHide.push(text);
                  setInterval(() => walk(document), 30);
                }
            }""", text)
        self.page.wait_for_timeout(200)

    def dev_mode_on(self):
        sw = self.locate(self.cfg["dev_mode"])
        on = sw.evaluate("""el => el.checked === true
            || el.getAttribute('aria-checked') === 'true'
            || el.getAttribute('aria-pressed') === 'true'
            || el.hasAttribute('checked')""")
        if not on:
            sw.click()
        self.page.wait_for_timeout(1200)
        self.unfocus()

    def load_extension(self, path: Path):
        cdp = self.browser.new_browser_cdp_session()
        res = cdp.send("Extensions.loadUnpacked", {"path": str(path)})
        log(self.key, "loaded extension", res.get("id"))
        self.page.reload()
        self.page.wait_for_timeout(2000)
        self.unfocus()
        return res.get("id")

    def close(self):
        try:
            self.browser.close()
        except Exception:  # noqa: BLE001
            pass
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ----------------------------------------------------------------------------
# Shots
# ----------------------------------------------------------------------------

def save_shot(run: BrowserRun, shot: dict, out_dir: Path, marks_spec, raw_dir: Path):
    name = shot["file"].format(b=run.key)
    img = run.screen.grab()
    img = crop(img, run.window_rect())
    img.save(raw_dir / f"{name}.raw.png")
    marks = []
    for m in marks_spec or []:
        if "target" in m:
            box = run.box(m["target"])
        else:
            box = run.toolbar_box(m["toolbar_box"])
        marks.append(Mark(box=box, number=m.get("n"), pad=m.get("pad", 8),
                          badge_side=m.get("badge", "left")))
    out = annotate(img, marks, Style(scale=run.scale, spotlight=shot.get("spotlight", 0.0)))
    c = shot.get("crop")
    if c:
        if isinstance(c, dict):
            c = c.get(run.key, c.get("default"))
        if c:
            out = crop(out, [v * run.scale for v in c])
    out.save(out_dir / f"{name}.png", optimize=True)
    log("saved", f"{name}.png", out.size)


def run_browser(key: str, cfg: dict, screen: Screen, pw, workdir: Path, out_dir: Path,
                raw_dir: Path, ext_dir: Path, port: int, only=None):
    bcfg = cfg["browsers"][key]
    run = BrowserRun(key, bcfg, cfg["defaults"], screen, pw, workdir, port)
    shots = {s["id"]: s for s in cfg["browser_shots"]}
    tb = bcfg.get("toolbar", {})
    want = lambda sid: only is None or sid in only  # noqa: E731
    try:
        run.open_extensions()

        s = shots["extensions-page"]
        if want(s["id"]):
            save_shot(run, s, out_dir, [{"target": bcfg["dev_mode"]}], raw_dir)

        clip = shots["clip-load-unpacked"]
        if want(clip["id"]):
            region = clip["region"]
            if isinstance(region, dict):
                region = region.get(key, region["default"])
            x, y, w, h = region
            sc = run.scale
            raw = raw_dir / f"{clip['file'].format(b=key)}.raw.mkv"
            # Start with the pointer in the middle of the page header.
            ox, oy = run.content_origin()
            # Give the window keyboard/mouse focus first (no window manager here,
            # so the first click would otherwise only focus it).
            mouse_to(ox + 900 * sc, oy + 700 * sc)
            click()
            time.sleep(0.3)
            run.unfocus()
            run.hide_promos()
            mouse_to(ox + 700 * sc, oy + 150 * sc)
            rec = Recorder(raw, (x * sc, y * sc, w * sc, h * sc))
            time.sleep(1.0)
            bx = run.box(bcfg["dev_mode"])
            log("developer mode switch at", [round(v) for v in bx])
            mouse_to(bx[0] + bx[2] / 2, bx[1] + bx[3] / 2, steps=40, duration=1.1)
            time.sleep(0.4)
            click()
            time.sleep(0.15)
            run.hide_promos()
            time.sleep(1.2)
            lb = run.box(bcfg["load_unpacked"])
            mouse_to(lb[0] + lb[2] / 2, lb[1] + lb[3] / 2, steps=45, duration=1.3)
            time.sleep(2.2)
            rec.stop()
            encode_clip(raw, out_dir / clip["file"].format(b=key), width=clip.get("width", 1280),
                        trim_start=clip.get("trim_start", 0.0))
            mouse_to(screen.w - 4, screen.h - 4)
            log("clip", clip["file"].format(b=key))

        run.dev_mode_on()
        run.hide_promos()
        s = shots["load-unpacked"]
        if want(s["id"]):
            save_shot(run, s, out_dir, [{"target": bcfg["load_unpacked"]}], raw_dir)

        run.load_extension(ext_dir)
        run.hide_promos()
        s = shots["extension-card"]
        if want(s["id"]):
            save_shot(run, s, out_dir, [{"target": bcfg["extension_card"], "pad": 6}], raw_dir)

        # Browser UI: the puzzle-piece Extensions menu. Chrome (and browsers
        # that copy it) may pin a newly added extension by itself; then the
        # "pinned" shot comes first and the pin is not clicked (that would unpin).
        pinned, menu = shots["pinned"], shots["pin-menu"]
        if tb.get("auto_pinned") and want(pinned["id"]) and tb.get("pinned_icon_box"):
            save_shot(run, pinned, out_dir, [{"toolbar_box": tb["pinned_icon_box"], "pad": 3}],
                      raw_dir)
        if tb.get("extensions_button"):
            ox, oy = run.toolbar_point(tb["extensions_button"])
            mouse_to(ox, oy)
            click()
            time.sleep(1.5)
            mouse_to(screen.w - 4, screen.h - 4)
            time.sleep(0.5)
            if want(menu["id"]):
                marks = [{"toolbar_box": tb["extensions_button_box"], "n": 1, "pad": 2,
                          "badge": "left"}]
                if tb.get("pin_button_box"):
                    marks.append({"toolbar_box": tb["pin_button_box"], "n": 2, "pad": 2,
                                  "badge": tb.get("pin_badge", "left")})
                save_shot(run, menu, out_dir, marks, raw_dir)
            if tb.get("pin_button") and not tb.get("auto_pinned"):
                px, py = run.toolbar_point(tb["pin_button"])
                mouse_to(px, py)
                click()
                time.sleep(1.0)
            subprocess.run(["xdotool", "key", "Escape"])
            mouse_to(screen.w - 4, screen.h - 4)
            time.sleep(1.0)
            if not tb.get("auto_pinned") and want(pinned["id"]) and tb.get("pinned_icon_box"):
                save_shot(run, pinned, out_dir,
                          [{"toolbar_box": tb["pinned_icon_box"], "pad": 3}], raw_dir)
    finally:
        run.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=str(HERE / "shots.yaml"))
    ap.add_argument("--browsers", default="chrome,edge,brave")
    ap.add_argument("--only", default=None, help="comma list of shot ids")
    ap.add_argument("--raw-dir", default=None, help="keep raw grabs here (default: temp)")
    a = ap.parse_args(argv)
    cfg = yaml.safe_load(Path(a.config).read_text())
    out_dir = REPO / cfg["defaults"]["out_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="ferry-capture-"))
    raw_dir = Path(a.raw_dir) if a.raw_dir else workdir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    w, h = cfg["defaults"]["window"]
    s = cfg["defaults"]["scale"]
    screen = Screen(int(w * s), int(h * s))
    ext_dir = prepare_extension(cfg.get("extension", {}), workdir)
    only = set(a.only.split(",")) if a.only else None
    try:
        with sync_playwright() as pw:
            for i, key in enumerate(a.browsers.split(",")):
                log("browser", key)
                run_browser(key, cfg, screen, pw, workdir, out_dir, raw_dir, ext_dir,
                            9300 + i, only)
    finally:
        screen.stop()


if __name__ == "__main__":
    main()
