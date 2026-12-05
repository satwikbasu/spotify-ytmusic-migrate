# Changelog

All notable changes to Ferry are listed here. Versions follow
[Semantic Versioning](https://semver.org/); 0.x releases are public betas.

## [0.9.0] - 2026-12-05

First public beta.

### What Ferry does

- Moves your Spotify playlists, including private ones and your Liked Songs, to
  YouTube Music. Everything runs on your own computer; nothing is sent to a
  Ferry server.
- Connect Spotify with a short guided setup (you create your own free Spotify
  app, so you are never stuck behind someone else's limits).
- Connect YouTube Music with one click through a small browser extension for
  Chrome or Edge. It only reads your YouTube Music sign-in and hands it to the
  app on this computer.
- Pick everything at once, or choose playlists one by one.
- Finds each song on YouTube Music and skips covers, tribute acts and fan
  uploads when the real song is there. Songs that only exist as a music video
  are still found.
- Handles very large libraries (tens of thousands of songs). Very large
  playlists are split into parts of up to 5,000 songs, as YouTube Music
  requires.
- Paces itself to stay within the services' limits, waits out internet drops,
  and keeps going in the background when you close the window (find it in the
  system tray).
- Pause, stop and resume at any time. If your computer restarts, Ferry picks up
  where it left off the next time you open it.
- Top up a playlist you moved earlier with only the songs that are new or were
  missing.
- At the end you see what was moved and which songs could not be found, and can
  save a report.

### Downloads

- Windows 10 and 11: `Ferry-Setup-0.9.0-x64.exe` (installs for your user only,
  no administrator rights needed), or the portable `Ferry-0.9.0-windows-x64.zip`.
- Linux (x86_64): `Ferry-0.9.0-x86_64.AppImage`, or install it with
  `curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh`.

### Known limitations

- The browser extension is not in the Chrome Web Store yet; Ferry walks you
  through adding it with "Load unpacked".
- Firefox, Safari and Snap/Flatpak browsers are not supported yet.
- macOS builds are not available yet.
- Windows and Linux downloads are not code-signed yet, so Windows SmartScreen
  may ask you to confirm ("More info" > "Run anyway").
