# Guide pictures and clips

Everything the user guide shows is made here, by scripts, so it can be made
again for each release. Output goes to `docs/site/assets/guide/`, with the
file names listed in `shots.yaml` (the site refers to those names).

| What | How | Script |
|---|---|---|
| Browser extension pages (Chrome, Edge, Brave) | The vendors' own stable builds in a container, real window on an Xvfb screen, 1280 x 800 at scale 2 | `run.sh` (runs `capture_browsers.py`) |
| The Ferry app | The real app in Flet's web mode, throwaway home folder, sample data | `capture_app.py` |
| Windows installer, SmartScreen, folder picker, tray, Spotify dashboard | By hand | `MANUAL_SHOTS.md` |
| Rings and numbers on hand-taken shots | Same drawing code as the scripts | `annotate_manual.py` |
| Screen recordings into small web clips | ffmpeg | `encode_clip.sh` |
| Stand-ins for pictures not taken yet | Pillow | `placeholders.py` |
| Picture sizes in the HTML | Pillow, ffprobe | `fix_sizes.py` |
| Finding new spots after a browser redesign | Playwright | `probe.py` |

## Run it

```sh
# Browser pictures and clips (needs docker; first build takes a few minutes)
docs/guide-capture/run.sh                        # all three browsers
docs/guide-capture/run.sh --browsers edge        # one browser
docs/guide-capture/run.sh --only pin-menu,pinned # some shots

# App pictures (uses the repo's own venv with flet and playwright)
.venv/bin/python docs/guide-capture/capture_app.py
.venv/bin/python docs/guide-capture/capture_app.py app-08-choose

# Fill gaps with "Picture coming soon" cards
.venv/bin/python docs/guide-capture/placeholders.py

# After any new or replaced picture: update width/height in the pages
.venv/bin/python docs/guide-capture/fix_sizes.py
```

Look at every picture before committing. Nothing here signs in to anything,
and the app shots use made-up names ("Alex", "Road trip 2024") and a fake
Client ID.

## How it works

- **Annotations** (`annotate.py`): a rounded ring in brand coral `#D9462A`
  with a soft glow, and, where one picture has two things to click, white-edged
  number badges. Drawn with Pillow at 4x and scaled down, so edges are smooth.
  Rings are placed from the real position of the element: Playwright reads it
  from the page (the extensions page, or Flutter's accessibility tree for the
  app), so a moved button still gets its ring.
- **Browser UI** (the puzzle-piece menu and the toolbar) is not part of the
  page, so it is clicked with `xdotool` and its spots are listed in
  `shots.yaml` as CSS pixels from the window corner. If a browser update moves
  its toolbar, run `probe.py` or keep the raw grabs (`run.sh --raw-dir
  /work/docs/guide-capture/raw`) and adjust those numbers.
- **Clips** are recorded with ffmpeg's `x11grab` (the real pointer included)
  while the script moves the pointer, then encoded twice: VP9 WebM and H.264
  MP4, silent, about 100 KB each. The last frame becomes the poster.
- **Loading the extension**: "Load unpacked" opens the system's folder
  picker, and the Linux one is not what Windows users see. So the script loads
  the extension through the DevTools `Extensions.loadUnpacked` command instead
  (Chrome 137 and later no longer accept `--load-extension`), and the Windows
  picker is shot by hand.
- **What the scripts leave alone**: Chrome and Brave show a small promo in the
  sidebar on some builds; `hide_text` in `shots.yaml` hides it. Brave's
  first-run analytics notice bar is closed with its own X, as a person would.

## Findings from the 2026-12 run (browsers 158)

- Chrome and Brave have **Pin new extensions to Toolbar** on by default, so
  Ferry Connector appears in the toolbar by itself. Edge does not; there the
  pin step is needed. The guide says so.
- Edge keeps **Developer mode** at the bottom of the left sidebar, and
  **Load unpacked** appears top right of the page once it is on.
- Chrome marks unpacked extensions with a small badge on their icon. Normal.
