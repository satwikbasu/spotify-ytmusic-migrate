"""Findings from the fourth release test run (and the owner's own testing)."""

import sqlite3
from pathlib import Path
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui import kit, theme


class _P:
    def __init__(self, mode):
        self.theme_mode = mode
        self.overlay = []


def _contrast(a, b):
    def lum(h):
        h = h.lstrip("#")[-6:]
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("mode", [ft.ThemeMode.LIGHT, ft.ThemeMode.DARK])
def test_danger_buttons_are_clearly_readable(mode):
    """Owner: the red pill's text was hard to read in Dark (pale pink with dark red)."""
    b = kit.danger_button(_P(mode), "Stop")
    bg = b.style.bgcolor
    fg = b.style.color
    bg = bg.get(ft.ControlState.DEFAULT) if isinstance(bg, dict) else bg
    fg = fg.get(ft.ControlState.DEFAULT) if isinstance(fg, dict) else fg
    tokens = theme.TOKENS["color"]["dark" if mode == ft.ThemeMode.DARK else "light"]
    by_name = {k.lower(): v for k, v in tokens.items()}

    def hexed(c):
        if str(c).startswith("#"):
            return c
        name = getattr(c, "value", str(c)).split(".")[-1].replace("_", "").lower()
        return by_name[name]
    assert _contrast(hexed(bg), hexed(fg)) >= 4.5       # WCAG AA for normal text
    pad = b.style.padding
    pad = pad.get(ft.ControlState.DEFAULT) if isinstance(pad, dict) else pad
    assert pad.left == pad.right == theme.SPACE["xl"]


# ---------------------------------------------------------------- closing

def test_close_hides_the_window_before_anything_else():
    """Owner: clicking close looked like nothing happened for ~30 s."""
    import main
    page = Mock()
    order = []
    with patch.object(main, "_set_window_hidden", side_effect=lambda p, h: order.append(("hide", h))), \
         patch.object(main, "cleanup_app_state", side_effect=lambda s: order.append(("cleanup",))):
        main.quit_application(page, {})
    assert order[0] == ("hide", True) and ("cleanup",) in order


def test_the_exit_grace_is_short():
    import main
    assert main.EXIT_GRACE_SECONDS <= 2.0


def test_hiding_during_a_migration_says_so_on_the_desktop_once():
    """Owner: if the window goes away the user should know it's still running."""
    import main
    notifier = Mock()
    state = {'notifier': notifier, 'tray_icon': Mock()}
    with patch.object(main, "_set_window_hidden"):
        main.hide_to_background(Mock(), state)
        main.hide_to_background(Mock(), state)
    notifier.notify_running_in_background.assert_called_once_with(in_tray=True)


def test_the_background_notification_names_the_tray():
    from src.utils.notifier import Notifier
    n = Notifier.__new__(Notifier)
    n._send_notification = Mock()
    n.notify_running_in_background(in_tray=True)
    kwargs = n._send_notification.call_args.kwargs
    assert "system tray" in kwargs['message'] and "—" not in kwargs['message']


# ---------------------------------------------------------------- Delete everything

def test_empty_database_removes_every_row(tmp_path):
    from src.ui.screens.settings_screen import empty_database
    from src.utils.cache_manager import CacheManager
    db = tmp_path / "cache.db"
    cm = CacheManager(db_path=str(db))
    cm.cache_match(spotify_id="t", youtube_id="v", confidence=1.0)
    cm.close()
    assert empty_database(db) is True
    conn = sqlite3.connect(str(db))
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                         "AND name NOT LIKE 'sqlite_%'")]
    assert tables and all(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] == 0 for t in tables)
    conn.close()


def test_delete_everything_stops_the_engine_and_empties_a_locked_database(tmp_path, monkeypatch):
    """Release test: cache.db survived 'Delete everything' (PermissionError: the
    engine's worker still had it open)."""
    from config import app_config
    from src.ui.screens import settings_screen as ss
    monkeypatch.setattr(app_config, "APP_DATA_DIR", str(tmp_path))
    manager = Mock()
    page = Mock()
    page.overlay = []
    screen = ss.SettingsScreen(page, {'migration_manager': manager, 'cache_manager': Mock()})
    with patch.object(ss, "wipe_app_data", return_value=["cache.db"]), \
         patch.object(ss, "empty_database") as emptied, \
         patch.object(ss, "delete_master_key"), \
         patch.object(screen, "navigate_to"):
        screen.delete_everything()
    manager.stop.assert_called_once()
    emptied.assert_called_once_with(Path(tmp_path) / "cache.db")


# ---------------------------------------------------------------- resume at launch

def test_interrupted_work_resumes_as_soon_as_both_accounts_connect():
    """Release test: after a hard kill, 'Welcome back' only came after
    pressing 'Choose what to move'."""
    from src.ui.screens.welcome_screen import WelcomeScreen
    page = Mock(spec=ft.Page)
    page.controls, page.overlay = Mock(), []
    s = WelcomeScreen(page, {})
    s.build()
    s.spotify_authenticated = True
    with patch.object(s, "_interrupted_job_ids", return_value=["job"]), \
         patch.object(s, "on_continue_click") as go:
        s._complete_youtube(Mock(), "Sam")
        s._resume_interrupted_if_ready()          # only once per screen
    go.assert_called_once()


def test_nothing_interrupted_means_no_jump():
    from src.ui.screens.welcome_screen import WelcomeScreen
    page = Mock(spec=ft.Page)
    page.controls, page.overlay = Mock(), []
    s = WelcomeScreen(page, {})
    s.build()
    s.spotify_authenticated = True
    with patch.object(s, "_interrupted_job_ids", return_value=[]), \
         patch.object(s, "on_continue_click") as go:
        s._complete_youtube(Mock(), "Sam")
    go.assert_not_called()
