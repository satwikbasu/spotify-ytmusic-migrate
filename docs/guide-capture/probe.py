"""Probe a browser's extensions page: list buttons/switches and save a grab.

Use it when a browser update moves things and shots.yaml needs new targets:

    docker run ... ferry-guide-capture python docs/guide-capture/probe.py edge --dev-mode
"""

import argparse
import sys
import tempfile
import time
from pathlib import Path

import yaml
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_browsers import HERE, BrowserRun, Screen  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("browser")
    ap.add_argument("--dev-mode", action="store_true")
    ap.add_argument("--out", default="/raw")
    a = ap.parse_args()
    cfg = yaml.safe_load((HERE / "shots.yaml").read_text())
    w, h = cfg["defaults"]["window"]
    s = cfg["defaults"]["scale"]
    screen = Screen(int(w * s), int(h * s))
    with sync_playwright() as pw:
        run = BrowserRun(a.browser, cfg["browsers"][a.browser], cfg["defaults"], screen, pw,
                         Path(tempfile.mkdtemp()), 9400)
        run.open_extensions()
        if a.dev_mode:
            run.locate(run.cfg["dev_mode"]).click()
            time.sleep(1.5)
        for role in ("button", "switch", "checkbox", "link"):
            for el in run.page.get_by_role(role).all():
                try:
                    print(role, repr(el.get_attribute("aria-label") or el.inner_text()[:40]),
                          el.bounding_box())
                except Exception as e:  # noqa: BLE001
                    print(role, "?", e)
        screen.grab().save(Path(a.out) / f"probe-{a.browser}.png")
        run.close()
    screen.stop()


if __name__ == "__main__":
    main()
