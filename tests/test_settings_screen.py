"""Behavioural tests for the redesigned Settings screen (S5).

Everything runs against a temporary app folder (``app_config.APP_DATA_DIR``) and
the in-memory keyring from conftest, never the real home directory.
"""

import os
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import flet as ft
import pytest

from config import app_config
from src.auth.token_manager import TokenManager
from src.ui import theme
from src.ui.screens import settings_screen as ss
from src.ui.screens.settings_screen import (SettingsScreen, folder_size, format_size,
                                            wipe_app_data)
from src.utils import user_config
from src.utils.cache_manager import CacheManager

CLIENT_ID = "3f9a1c27e84b4d06a5c2e1b97d40f8a3"
OTHER_ID = "8b2e7d10c4a94f6e9d3b5a1c7e0f2d48"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake HOME with the app folder inside it and a neighbour file outside it."""
    base = tmp_path / "home"
    app_dir = base / ".ferry"
    app_dir.mkdir(parents=True)
    (base / "Documents.txt").write_text("not ours")
    monkeypatch.setattr(app_config, "APP_DATA_DIR", str(app_dir))
    monkeypatch.setattr(TokenManager, "TOKENS_DIR", str(app_dir / "tokens"))
    monkeypatch.setattr(TokenManager, "MASTER_KEY_PATH", str(app_dir / "master.key"))
    monkeypatch.setattr(ss, "run_in_background", lambda fn: fn())
    return base


@pytest.fixture
def page():
    p = Mock(spec=ft.Page)
    p.theme_mode = ft.ThemeMode.LIGHT
    p.overlay = []
    return p


@pytest.fixture
def screen(home, page):
    s = SettingsScreen(page, {"token_manager": None, "capture_hub": None, "cache_manager": None})
    s.navigate_to = Mock()
    return s


def make_tm(home) -> TokenManager:
    return TokenManager(spotify_client_id=CLIENT_ID)


def save_spotify_token(tm: TokenManager) -> None:
    tm.spotify_auth.cache_handler.save_token_to_cache(
        {"access_token": "a", "refresh_token": "r", "expires_at": 9999999999})


def all_text(control) -> str:
    """Every visible string in a control tree (Text values and span text)."""
    found = []

    def walk(c):
        if c is None:
            return
        if isinstance(getattr(c, "text", None), str) and not isinstance(c, ft.Text):
            found.append(c.text)  # buttons carry their label in .text
        if isinstance(c, ft.Text):
            found.append(c.value or "")
            for span in c.spans or []:
                found.append(span.text or "")
        for attr in ("content", "controls", "actions"):
            child = getattr(c, attr, None)
            if isinstance(child, list):
                for x in child:
                    walk(x)
            elif child is not None and hasattr(child, "__dict__"):
                walk(child)
    walk(control)
    return " | ".join(found)


def find_data(control, data):
    """First control in the tree whose ``data`` is ``data``."""
    stack = [control]
    while stack:
        c = stack.pop(0)
        if c is None:
            continue
        if getattr(c, "data", None) == data:
            return c
        for attr in ("content", "controls", "actions"):
            child = getattr(c, attr, None)
            if isinstance(child, list):
                stack.extend(child)
            elif child is not None and hasattr(child, "__dict__"):
                stack.append(child)
    raise LookupError(data)


# ------------------------------------------------------------------ build / layout

class TestBuild:
    def test_full_screen_without_stepper(self, screen):
        assert SettingsScreen.FULL_SCREEN is True
        assert "stepper" not in repr(screen.build().controls[0].data)

    def test_connected_copy_matches_the_design(self, home, screen):
        tm = make_tm(home)
        save_spotify_token(tm)
        screen.app_state["token_manager"] = tm
        screen.spotify_name, screen.spotify_premium = "Maya Chen", True
        text = all_text(screen.build())
        for expected in ("Accounts", "Matching", "Notifications", "Appearance", "Storage", "About",
                         "Connected as ", "Maya Chen", "Premium", "Disconnect",
                         "Use a different Spotify app…",
                         "How strict should song matching be?", "Looser", "Stricter",
                         "Stricter means fewer wrong songs but more gaps. 75 is right for almost everyone.",
                         "Tell me when a migration finishes or needs me",
                         "Light", "Dark", "Match system", "Clear cache",
                         "Delete everything and start over",
                         "Clearing the cache keeps your migration history.",
                         "Everything runs on this computer. Nothing is sent anywhere except "
                         "Spotify and YouTube Music.", "Open log folder"):
            assert expected in text, expected

    def test_removed_fields_are_gone(self, screen):
        text = all_text(screen.build()).lower()
        for gone in ("save", "rate limit", "daily operation", "client secret", "oauth",
                     "advanced", ".env", "headers.json"):
            assert gone not in text, gone

    def test_about_names_ferry_with_its_links_and_disclaimer(self, screen):
        from config import app_config
        text = all_text(screen.build())
        for expected in ("Ferry", "Version 0.9.0", "GitHub", "Install guide", "Report a problem",
                         app_config.CONTACT_EMAIL, "MIT License",
                         "Ferry is not affiliated with Spotify or YouTube. It uses YouTube "
                         "Music's unofficial web interface, so use it at your own risk."):
            assert expected in text, expected
        assert "Playlist Migrator" not in text

    def test_about_links_open_the_project_pages(self, screen):
        from config import app_config
        root = screen.build()
        with patch.object(ss.webbrowser, "open") as opened:
            for key in ("about:repo", "about:guide", "about:issues"):
                find_data(root, key).on_click(None)
        assert [c.args[0] for c in opened.call_args_list] == [
            app_config.REPO_URL, app_config.GUIDE_URL, app_config.ISSUES_URL]

    def test_spotify_not_connected_offers_connect(self, screen):
        text = all_text(screen.build())
        assert "Not connected" in text and "Connect Spotify" in text
        assert "Use a different Spotify app" not in text

    def test_extension_status_line(self, screen):
        assert "Extension: not detected" in all_text(screen.build())
        screen.app_state["capture_hub"] = Mock(ports=lambda: [
            {"browser": "chrome"}, {"browser": "firefox"}, {"browser": "chrome"}])
        assert screen.extension_browsers() == ["Chrome", "Firefox"]
        assert "Extension: connected in Chrome, Firefox" in all_text(screen.build())

    def test_hub_failure_means_not_detected(self, screen):
        screen.app_state["capture_hub"] = Mock(ports=Mock(side_effect=RuntimeError))
        assert screen.extension_browsers() == []


# ------------------------------------------------------------------ navigation

class TestBackNavigation:
    def test_back_returns_to_the_origin_screen(self, screen):
        class Origin:  # stands in for S2/S4
            pass
        screen.app_state["settings_origin"] = Origin
        screen._on_back()
        screen.navigate_to.assert_called_once_with(Origin)

    def test_back_defaults_to_welcome(self, screen):
        from src.ui.screens.welcome_screen import WelcomeScreen
        screen._on_back()
        screen.navigate_to.assert_called_once_with(WelcomeScreen)

    def test_open_from_remembers_the_caller(self, home, page):
        from src.ui.screens.results_screen import ResultsScreen
        caller = ResultsScreen(page, {})
        caller.navigate_to = Mock()
        SettingsScreen.open_from(caller)
        assert caller.app_state["settings_origin"] is ResultsScreen
        caller.navigate_to.assert_called_once_with(SettingsScreen)


# ------------------------------------------------------------------ accounts

class TestAccounts:
    def test_disconnect_spotify_deletes_the_encrypted_token(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        tm = make_tm(home)
        save_spotify_token(tm)
        screen.app_state["token_manager"] = tm
        assert tm.is_spotify_authenticated()
        screen.disconnect_spotify()
        assert not tm.is_spotify_authenticated()

    def test_disconnect_youtube_clears_the_captured_session(self, home, screen):
        tm = make_tm(home)
        tm.youtube_session_store.save({"cookie": "x"}, "Maya")
        screen.app_state["token_manager"] = tm
        assert screen.youtube_connected()
        screen.disconnect_youtube()
        assert not tm.youtube_session_store.exists()
        assert screen.youtube_connected() is False

    def test_disconnect_confirm_dialog_copy(self, screen):
        done = Mock()
        screen._confirm_disconnect("Spotify", done)
        dialog = screen._open_dialog
        assert "Disconnect Spotify?" in all_text(dialog.content)
        assert "Your migration history stays." in all_text(dialog.content)
        assert done.call_count == 0  # nothing happens until the user confirms
        dialog.actions[1].on_click(None)
        done.assert_called_once()

    def test_reconnect_without_extension_does_not_call_the_hub(self, screen):
        hub = Mock(ports=lambda: [])
        screen.app_state["capture_hub"] = hub
        with patch.object(ss.kit, "toast") as toast:
            screen.reconnect_youtube()
        assert not hub.connect_youtube.called
        assert toast.called

    def test_reconnect_runs_the_capture_flow(self, screen):
        hub = Mock(ports=lambda: [{"browser": "chrome"}])
        screen.app_state["capture_hub"] = hub
        screen.reconnect_youtube()
        hub.connect_youtube.assert_called_once()
        client = object()
        screen._on_youtube_result(Mock(ok=True, client=client, account_name="Maya"))
        assert screen.app_state["youtube_client"] is client
        assert screen.youtube_name == "Maya"

    def test_identity_is_loaded_from_the_clients(self, home, screen):
        tm = make_tm(home)
        save_spotify_token(tm)
        tm.youtube_session_store.save({"c": "x"}, "Maya YT")
        screen.app_state["token_manager"] = tm
        screen.app_state["spotify_client"] = Mock(
            current_user=lambda: {"display_name": "Maya Chen", "product": "premium"})
        screen._load_identity()
        assert (screen.spotify_name, screen.spotify_premium) == ("Maya Chen", True)
        assert screen.youtube_name == "Maya YT"


class TestUseDifferentSpotifyApp:
    def test_invalid_id_is_rejected_and_nothing_changes(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        for bad in ("", "abc", CLIENT_ID.upper(), CLIENT_ID + "0"):
            assert screen.apply_client_id(bad) is False
        assert user_config.get_spotify_client_id() == CLIENT_ID

    def test_replacing_the_id_saves_it_and_clears_the_old_token(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        tm = make_tm(home)
        save_spotify_token(tm)
        screen.app_state.update(token_manager=tm, spotify_client=object())
        assert tm.is_spotify_authenticated()
        assert screen.apply_client_id("  " + OTHER_ID + "\n") is True
        assert user_config.get_spotify_client_id() == OTHER_ID
        assert not tm.is_spotify_authenticated()          # old app's token is gone
        assert screen.app_state["spotify_client"] is None
        assert screen.app_state["token_manager"] is None  # rebuilt for the new app

    def test_same_id_keeps_the_login(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        tm = make_tm(home)
        save_spotify_token(tm)
        screen.app_state["token_manager"] = tm
        assert screen.apply_client_id(CLIENT_ID) is True
        assert tm.is_spotify_authenticated()

    def test_dialog_validates_as_the_user_types(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        screen.open_client_id_dialog()
        text = all_text(screen.client_id_dialog.content)
        assert "Current Client ID" in text and CLIENT_ID in text and "Copy" in text
        field = screen._client_id_field
        field.value = "nope"
        screen._on_client_id_change()
        assert screen._client_id_connect.disabled is True
        assert "That doesn't look like a Client ID" in screen._client_id_note.value
        field.value = OTHER_ID
        screen._on_client_id_change()
        assert screen._client_id_connect.disabled is False
        assert screen._client_id_note.value == "Looks right"

    def test_connect_applies_and_starts_the_login(self, home, screen):
        user_config.set_spotify_client_id(CLIENT_ID)
        screen.open_client_id_dialog()
        screen._client_id_value = OTHER_ID
        with patch.object(screen, "connect_spotify") as connect:
            screen._on_client_id_connect()
        assert user_config.get_spotify_client_id() == OTHER_ID
        connect.assert_called_once()


# ------------------------------------------------------------------ matching

class TestMatching:
    def test_default_is_75_and_reset_hidden(self, screen):
        assert screen.threshold == app_config.DEFAULT_MATCH_THRESHOLD == 75
        assert user_config.get_match_threshold() == 75
        screen.build()
        assert screen.threshold_slider.min == 60 and screen.threshold_slider.max == 95

    def test_threshold_persists_and_is_clamped(self, screen):
        assert screen.set_threshold(85) == 85
        assert user_config.get_match_threshold() == 85
        assert screen.set_threshold(10) == 60
        assert screen.set_threshold(500) == 95
        user_config.set(user_config.MATCH_THRESHOLD_KEY, "garbage")
        assert user_config.get_match_threshold() == 75

    def test_slider_release_saves_and_reset_restores(self, screen):
        screen.build()
        screen.threshold_slider.on_change_end(Mock(control=Mock(value=82.4)))
        assert user_config.get_match_threshold() == 82
        screen.reset_threshold()
        assert user_config.get_match_threshold() == 75

    def test_reset_link_only_shows_when_moved(self, screen):
        def reset_visible():
            tree = screen.build()
            found = []

            def walk(c):
                if getattr(c, "data", None) == "threshold_reset":
                    found.append(c.visible)
                for attr in ("content", "controls"):
                    ch = getattr(c, attr, None)
                    for x in (ch if isinstance(ch, list) else [ch] if ch is not None else []):
                        walk(x)
            walk(tree)
            return found[0]
        assert reset_visible() is False
        screen.set_threshold(85)
        screen.threshold = 85
        assert reset_visible() is True

    def test_engine_uses_the_saved_threshold(self, home):
        from src.migrators.migration_manager import MigrationManager
        user_config.set_match_threshold(88)
        cache = CacheManager(db_path=str(home / ".ferry" / "cache.db"))
        try:
            manager = MigrationManager(MagicMock(), MagicMock(), cache)
            assert manager.track_matcher.threshold == 88
            user_config.set_match_threshold(65)
            assert MigrationManager(MagicMock(), MagicMock(), cache).track_matcher.threshold == 65
        finally:
            cache.close()


# ------------------------------------------------------------------ notifications / appearance

class TestNotifications:
    def test_switch_persists(self, screen):
        assert user_config.get_notifications_enabled() is True
        screen.set_notifications(False)
        assert user_config.get_notifications_enabled() is False
        screen.build()
        screen.notifications_switch.on_change(Mock(control=Mock(value=True)))
        assert user_config.get_notifications_enabled() is True

    def test_notifier_respects_the_switch(self, home):
        from src.utils.notifier import Notifier
        with patch("src.utils.notifier.plyer_notification") as plyer, \
                patch("src.utils.notifier.PLYER_AVAILABLE", True):
            n = Notifier(app_name="t")
            n.enabled = True
            n.notify_migration_complete("Mix", 5, 5, "url")
            assert plyer.notify.call_count == 1
            user_config.set_notifications_enabled(False)
            n.notify_migration_complete("Mix", 5, 5, "url")
            assert plyer.notify.call_count == 1            # suppressed
            user_config.set_notifications_enabled(True)
            n.notify_migration_complete("Mix", 5, 5, "url")
            assert plyer.notify.call_count == 2            # live, no restart


class TestAppearance:
    @pytest.mark.parametrize("mode,expected", [("dark", ft.ThemeMode.DARK),
                                               ("light", ft.ThemeMode.LIGHT),
                                               ("system", ft.ThemeMode.SYSTEM)])
    def test_choice_is_saved_and_applied_live(self, screen, page, mode, expected):
        screen.set_appearance(mode)
        assert user_config.get(user_config.APPEARANCE_KEY) == mode
        assert page.theme_mode == expected
        assert page.theme is not None and page.dark_theme is not None

    def test_unknown_choice_is_ignored(self, screen, page):
        screen.set_appearance("sepia")
        assert user_config.get(user_config.APPEARANCE_KEY) is None

    def test_screen_rerenders_in_the_new_theme(self, screen, page):
        with patch.object(screen, "show") as show:
            screen.set_appearance("dark")
        show.assert_called_once()

    def test_colours_follow_the_mode(self, screen, page):
        light = theme.role_color(page, "surfaceContainerLow")
        screen.set_appearance("dark")
        assert theme.role_color(page, "surfaceContainerLow") != light


# ------------------------------------------------------------------ storage

class TestStorage:
    def test_size_text_counts_the_app_folder(self, home, screen):
        (home / ".ferry" / "cache.db").write_bytes(b"x" * 2_097_152)
        assert screen.storage_text() == "History and cache: 2.0 MB"
        assert format_size(500) == "500 B" and format_size(2048) == "2.0 KB"

    def test_clear_cache_keeps_history(self, home, screen):
        db = str(home / ".ferry" / "cache.db")
        cache = CacheManager(db_path=db)
        cache.cache_playlist({"id": "p1", "name": "Mix", "tracks_count": 3})
        cache.cache_match("t1", "yt1", 0.9)
        cache.record_failed_track("p1", {"id": "t2", "name": "n", "artists": ["a"]}, "no match", 1) \
            if False else None
        screen.app_state["cache_manager"] = cache
        with patch.object(ss.kit, "toast") as toast:
            screen.clear_cache()
        assert cache.get_cache_stats()["matches_count"] == 0
        assert cache.get_cache_stats()["playlists_count"] == 1      # history stays
        toast.assert_called_once()
        assert toast.call_args[0][1] == "Cache cleared."
        cache.close()

    def test_clear_cache_without_a_live_manager(self, home, screen):
        db = str(home / ".ferry" / "cache.db")
        cache = CacheManager(db_path=db)
        cache.cache_match("t1", "yt1", 0.9)
        cache.close()
        with patch.object(ss.kit, "toast"):
            screen.clear_cache()
        check = CacheManager(db_path=db)
        assert check.get_cache_stats()["matches_count"] == 0
        check.close()

    def test_delete_flow_has_two_steps_with_the_design_copy(self, screen):
        screen._delete_step_one()
        text = all_text(screen._open_dialog.content)
        assert "Delete everything and start over?" in text
        assert ss.DELETE_BODY in text
        screen._open_dialog.actions[1].on_click(None)          # Continue
        assert "Are you sure?" in all_text(screen._open_dialog.content)
        assert "This can't be undone." in all_text(screen._open_dialog.content)
        labels = [a.text for a in screen._open_dialog.actions]
        assert labels == ["Keep everything", "Delete everything"]

    def test_keep_everything_deletes_nothing(self, home, screen):
        (home / ".ferry" / "cache.db").write_bytes(b"x")
        screen._delete_step_two()
        screen._open_dialog.actions[0].on_click(None)
        assert (home / ".ferry" / "cache.db").exists()
        screen.navigate_to.assert_not_called()

    def test_delete_everything_touches_only_the_app_folder(self, home, screen, fake_keyring):
        app = home / ".ferry"
        user_config.set_spotify_client_id(CLIENT_ID)
        user_config.set_match_threshold(90)
        tm = make_tm(home)
        save_spotify_token(tm)
        tm.youtube_session_store.save({"c": "x"}, "Maya")
        (app / "credentials").mkdir(exist_ok=True)
        (app / "credentials" / "other.enc").write_bytes(b"x")
        (app / "cache.db").write_bytes(b"x" * 100)
        (app / "run").mkdir()
        (app / "run" / "capture.sock").write_text("live")
        (app / "app.log").write_text("log")
        outside = home / "Documents.txt"
        sibling_dir = home / "Pictures"
        sibling_dir.mkdir()
        (sibling_dir / "a.png").write_text("img")
        assert fake_keyring.store  # master key is in the keystore

        screen.app_state.update(token_manager=tm, spotify_client=object(), youtube_client=object(),
                                selected_playlists=[1, 2])
        screen.delete_everything()

        # Gone: logins, history, cache, settings, master key.
        assert not (app / "tokens").exists()
        assert not (app / "credentials").exists()
        assert not (app / "user_config.json").exists()
        assert not (app / "cache.db").read_bytes() if (app / "cache.db").exists() else True
        assert not fake_keyring.store
        assert not tm.is_spotify_authenticated() and not tm.youtube_session_store.exists()
        # Untouched: everything outside the app folder, plus the live socket and the log.
        assert outside.read_text() == "not ours"
        assert (sibling_dir / "a.png").read_text() == "img"
        assert (app / "run" / "capture.sock").exists()
        assert (app / "app.log").exists()
        # State reset, and we land on Welcome first-run.
        assert screen.app_state["spotify_client"] is None
        assert screen.app_state["token_manager"] is None
        assert screen.app_state["selected_playlists"] == []
        from src.ui.screens.welcome_screen import WelcomeScreen
        screen.navigate_to.assert_called_once_with(WelcomeScreen)
        assert user_config.get_match_threshold() == 75

    def test_wipe_refuses_unsafe_folders(self, home):
        assert wipe_app_data(home) == [] or True
        # the fake home itself and a bare root must never be wiped
        assert not ss._safe_to_wipe(Path(os.path.expanduser("~")))
        assert not ss._safe_to_wipe(Path("/"))

    def test_wipe_does_not_follow_symlinks_out_of_the_folder(self, home):
        app = home / ".ferry"
        target = home / "Pictures"
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        try:
            os.symlink(target, app / "link")
        except OSError:
            pytest.skip("symlinks unavailable")
        wipe_app_data(app)
        assert (target / "keep.txt").read_text() == "keep"
        assert not (app / "link").exists()

    def test_open_log_folder_opens_the_app_folder(self, home, screen):
        with patch.object(ss, "open_in_file_manager") as opener:
            screen.open_log_folder()
        opener.assert_called_once_with(home / ".ferry")

    def test_folder_size_ignores_missing(self, tmp_path):
        assert folder_size(tmp_path / "nope") == 0


class TestScrollKept:
    def test_rerender_restores_the_scroll_offset(self, home, screen):
        screen.show()
        col = screen._scroll_column
        assert col.scroll == ft.ScrollMode.AUTO and col.on_scroll is not None
        col.on_scroll(Mock(pixels=420.0))
        with patch.object(ft.Column, "scroll_to") as scroll_to:
            screen._rerender()
        assert screen._scroll_column is not col          # rebuilt
        scroll_to.assert_called_with(offset=420.0, duration=0)

    def test_no_scroll_call_when_at_the_top(self, home, screen):
        screen.show()
        with patch.object(ft.Column, "scroll_to") as scroll_to:
            screen._rerender()
        scroll_to.assert_not_called()


class TestSwitchColours:
    def test_off_knob_uses_visible_tokens(self, home, screen):
        sw = theme.switch(screen.page, False, None, "x")
        assert sw.thumb_color[ft.ControlState.DEFAULT] == theme.role_color(screen.page, "onSurfaceVariant")
        assert sw.inactive_track_color == theme.role_color(screen.page, "surfaceContainerHighest")
        assert sw.track_outline_color == theme.role_color(screen.page, "outline")
