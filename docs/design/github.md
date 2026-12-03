repo: satwikbasu/spotify-ytmusic-migrate
branch: master

## Last sync
date: 2026-12-02T13:06:42Z

### Updated in this project
- New identity, Light/Dark Material 3 tokens (tokens.json)
- Design rationale + S1 Connect redesign (all card, wizard, dialog and toast states)

## Screen map
| Project screen | Repo files |
|---|---|
| Rationale & Tokens.dc.html | src/ui/components.py, src/ui/base_screen.py (theme to replace) |
| S1 Connect.dc.html / S1Frame.dc.html | src/ui/screens/* (welcome/connect), src/auth/spotify_auth.py, src/auth/youtube_auth.py |
| S2 Choose.dc.html / S2Frame.dc.html | src/ui/screens/* (playlist select), PlaylistCard, SpotifyFetcher.get_user_playlists |
| S3 Move.dc.html / S3Frame.dc.html | src/ui/screens/* (progress), get_batch_progress, get_migration_status, main.py tray |
| S4 Done.dc.html / S4Frame.dc.html | src/ui/screens/* (results + songs we couldn't find), build_results, _export_csv_report |
| S5 Settings.dc.html / S5Frame.dc.html | src/ui/screens/* (settings), credentials store, Notifier, DEFAULT_MATCH_THRESHOLD |
| Tray Icons.dc.html, assets/tray-*.svg | main.py (pystray) |
