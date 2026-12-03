# UI design (Claude Design export)

Source of truth for the UI rebuild, produced from `docs/DESIGN_BRIEF.md`.

- `tokens.json`: Light/Dark Material 3 color roles plus extras, typography,
  spacing, radius, elevation and motion. The app's theme is generated from it.
- `S1 Connect` / `S2 Choose` / `S3 Move` / `S4 Done` `.dc.html`: every state in
  both themes at 1100×760 (and key states at 860×600), named
  `<screen>/<element>/<state>/<theme>`. `S*Frame.dc.html` hold the frame markup.
- `assets/`: app icon and mono mark (SVG masters).

**Viewing:** the canvases load their frames with `fetch()`, which browsers block
on `file://`. Serve the folder instead, e.g.
`python3 -m http.server 8799 --directory docs/design`, and open
`http://127.0.0.1:8799/S2%20Choose.dc.html`.

Still to come from the designer: Settings (S5), the "Songs we couldn't find"
view, an S2 density pass, A3 timeout copy, and tray icon sizes.
