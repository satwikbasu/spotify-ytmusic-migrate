"""The Spotify library is fetched once per session, not on every visit to Choose.

Before: Back, a trip to Settings, or returning from S3 rebuilt S2 and re-fetched
the whole library each time (slow on a big library, and spends Spotify quota)."""

import asyncio
from pathlib import Path
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui import kit
from src.ui.screens import playlist_selection_screen as mod
from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
from src.utils import user_config

REPO = Path(__file__).resolve().parent.parent
LIB = [{'id': 'p1', 'name': 'Road trip', 'tracks_count': 20},
       {'id': 'p2', 'name': 'Focus', 'tracks_count': 12}]


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)


def _page():
    p = Mock(spec=ft.Page)
    p.overlay = []
    p.run_task = Mock(return_value=None)
    return p


def _visit(app_state, fetcher):
    """Build S2 the way navigation does and run its load."""
    s = PlaylistSelectionScreen(_page(), app_state)
    s.build()
    s.fetcher = fetcher
    real = asyncio.sleep
    with patch("asyncio.sleep", new=lambda *_: real(0)):
        asyncio.run(s.load_playlists())
    return s


def _fetcher():
    f = Mock()
    f.get_user_playlists.return_value = LIB
    return f


def test_second_visit_uses_the_library_fetched_earlier():
    state = {'spotify_client': Mock()}
    f = _fetcher()
    _visit(state, f)
    s = _visit(state, f)
    assert f.get_user_playlists.call_count == 1
    assert [p['id'] for p in s.playlists] == ['p1', 'p2']
    assert s.lib_state == mod.READY


def test_already_moved_is_looked_up_again_on_a_cached_visit():
    """A migration may have just finished, so badges are never stale."""
    state = {'spotify_client': Mock()}
    f = _fetcher()
    _visit(state, f)
    with patch.object(PlaylistSelectionScreen, "_lookup_already_moved",
                      return_value={'p1': {'completed': True}}) as lookup:
        s = _visit(state, f)
    lookup.assert_called_once()
    assert s.already_moved == {'p1': {'completed': True}}


def test_refresh_fetches_fresh():
    state = {'spotify_client': Mock()}
    f = _fetcher()
    s = _visit(state, f)
    real = asyncio.sleep
    with patch("asyncio.sleep", new=lambda *_: real(0)):
        asyncio.run(s.load_playlists(use_cache=False))
    assert f.get_user_playlists.call_count == 2


def test_a_new_spotify_connection_fetches_fresh():
    """Reconnecting (or another account) replaces the client object."""
    state = {'spotify_client': Mock()}
    f = _fetcher()
    _visit(state, f)
    state['spotify_client'] = Mock()
    _visit(state, f)
    assert f.get_user_playlists.call_count == 2


def test_changing_the_liked_songs_setting_fetches_fresh():
    state = {'spotify_client': Mock()}
    f = _fetcher()
    _visit(state, f)
    user_config.set_include_liked_songs(False)
    _visit(state, f)
    assert f.get_user_playlists.call_count == 2
    f.get_user_playlists.assert_called_with(use_cache=True, include_liked_songs=False)


def test_a_failed_fetch_is_not_cached():
    state = {'spotify_client': Mock()}
    f = Mock()
    f.get_user_playlists.side_effect = ConnectionError("offline")
    _visit(state, f)
    assert mod.LIBRARY_KEY not in state


def test_picks_survive_a_trip_to_settings():
    state = {'spotify_client': Mock()}
    s = _visit(state, _fetcher())     # Everything starts off
    s.on_playlist_toggle('p2')
    before = set(s.selected_playlists)
    assert before == {'p2'}
    with patch("src.ui.screens.settings_screen.SettingsScreen.open_from"):
        s._open_settings()
    back = _visit(state, _fetcher())
    assert back.everything is False
    assert back.selected_playlists == before


# ------------------------------------------------------------ Settings

def test_settings_has_the_liked_songs_switch_and_it_persists(tmp_path):
    from src.ui.screens.settings_screen import SettingsScreen
    page = _page()
    s = SettingsScreen(page, {})
    tree = s.build()
    assert s.liked_songs_switch.value is True
    s.set_include_liked_songs(False)
    assert user_config.get_include_liked_songs() is False


# ------------------------------------------------------------ service marks

@pytest.mark.parametrize("service", ["spotify", "youtube", "youtube_music"])
def test_service_marks_are_vector_logos(service):
    mark = kit.service_mark(Mock(theme_mode=ft.ThemeMode.LIGHT), service, size=40)
    assert isinstance(mark.content, ft.Image)
    path = REPO / "assets" / mark.content.src
    assert path.suffix == ".svg" and path.is_file()
    assert "<svg" in path.read_text(encoding="utf-8")


# ------------------------------------------------------------ on disk (restarts)

from datetime import datetime, timedelta

from src.utils.cache_manager import CacheManager


@pytest.fixture
def db(tmp_path):
    cm = CacheManager(db_path=str(tmp_path / "cache.db"))
    yield cm
    cm.close()


def _launch(db, user_id="sam"):
    """A fresh app_state, as after an app restart, sharing the same cache.db."""
    return {'spotify_client': Mock(), 'spotify_user_id': user_id, 'cache_manager': db}


def test_a_restart_shows_the_saved_library_without_fetching(db):
    first = _fetcher()
    _visit(_launch(db), first)
    assert first.get_user_playlists.call_count == 1
    second = _fetcher()
    s = _visit(_launch(db), second)          # new session, new client object
    second.get_user_playlists.assert_not_called()
    assert [p['id'] for p in s.playlists] == ['p1', 'p2']
    assert s.lib_state == mod.READY


def test_the_saved_library_belongs_to_one_spotify_account(db):
    _visit(_launch(db, "sam"), _fetcher())
    other = _fetcher()
    _visit(_launch(db, "alex"), other)
    assert other.get_user_playlists.call_count == 1


def test_a_saved_library_older_than_a_week_is_fetched_fresh(db):
    db.save_library_snapshot("sam", True, LIB)
    with db.connection:
        db.connection.execute("UPDATE library_snapshots SET fetched_at = ?",
                              ((datetime.now() - timedelta(days=8)).isoformat(),))
    f = _fetcher()
    _visit(_launch(db), f)
    assert f.get_user_playlists.call_count == 1


def test_refresh_replaces_the_saved_library(db):
    s = _visit(_launch(db), _fetcher())
    newer = Mock()
    newer.get_user_playlists.return_value = LIB + [{'id': 'p3', 'name': 'New one', 'tracks_count': 3}]
    s.fetcher = newer
    real = asyncio.sleep
    with patch("asyncio.sleep", new=lambda *_: real(0)):
        asyncio.run(s.load_playlists(use_cache=False))
    assert [p['id'] for p in db.get_library_snapshot("sam", True)["items"]] == ['p1', 'p2', 'p3']


def test_without_an_account_id_nothing_is_saved(db):
    state = _launch(db, None)
    _visit(state, _fetcher())
    assert db.connection.execute("SELECT COUNT(*) FROM library_snapshots").fetchone()[0] == 0


def test_an_unreadable_snapshot_means_a_fresh_fetch(db):
    with db.connection:
        db.connection.execute("INSERT INTO library_snapshots VALUES ('sam', 1, 'not json', ?)",
                              (datetime.now().isoformat(),))
    f = _fetcher()
    _visit(_launch(db), f)
    assert f.get_user_playlists.call_count == 1


def test_the_list_says_how_old_it_is_and_offers_refresh(db):
    _visit(_launch(db), _fetcher())
    with db.connection:
        db.connection.execute("UPDATE library_snapshots SET fetched_at = ?",
                              ((datetime.now() - timedelta(hours=3)).isoformat(),))
    s = _visit(_launch(db), _fetcher())
    row = s._status_host.controls[0]
    assert row.data == "library_age"
    assert row.controls[0].value == "Your Spotify library as of 3 hours ago"
    assert row.controls[1].on_click == s.on_refresh


@pytest.mark.parametrize("seconds,text", [
    (5, "just now"), (60, "1 minute ago"), (125, "2 minutes ago"),
    (3600, "1 hour ago"), (86400 * 2, "2 days ago")])
def test_fetched_ago(seconds, text):
    now = datetime(2026, 12, 3, 12, 0)
    assert mod.fetched_ago(now - timedelta(seconds=seconds), now) == text


def test_clear_cache_in_settings_forgets_the_saved_library(db):
    from src.ui.screens.settings_screen import SettingsScreen
    state = _launch(db)
    _visit(state, _fetcher())
    with patch("src.ui.screens.settings_screen.kit.toast"):
        s = SettingsScreen(_page(), state)
        s.build()
        s.clear_cache()
    assert db.get_library_snapshot("sam", True) is None
    assert mod.LIBRARY_KEY not in state


# ------------------------------------------------------------ re-run warning

def _ready(state=None, moved=None):
    # Everything on: both playlists picked (the switch starts off by default)
    s = _visit(state or {'spotify_client': Mock(), mod.EVERYTHING_KEY: True}, _fetcher())
    s.already_moved = moved or {}
    return s


def _labels(dialog):
    return [a.text for a in dialog.actions]


def test_start_with_nothing_moved_before_goes_straight_on():
    s = _ready()
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
    start.assert_called_once()
    assert s.repeats_dialog is None


MOVED = {'completed': True, 'youtube_playlist_ids': ['PL_OLD']}


def _click(dialog, label):
    next(a for a in dialog.actions if a.text == label).on_click(None)


def test_start_with_a_repeat_asks_and_top_up_is_the_main_choice():
    """Audit: re-running NOV '26 silently made a second playlist."""
    s = _ready(moved={'p1': MOVED})
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        start.assert_not_called()
        d = s.repeats_dialog
        assert d.data == "repeats"
        assert "Road trip" in d.title.controls[1].value
        assert _labels(d) == ["Cancel", "New copy", "Skip it", "Top up"]
        _click(d, "Top up")
    sent = start.call_args.args[0]
    assert [p['id'] for p in sent] == ['p1', 'p2']
    assert sent[0]['top_up_into'] == ['PL_OLD']      # into the existing playlist
    assert 'top_up_into' not in sent[1]               # p2 was never moved: a normal move


def test_new_copy_moves_everything_picked_into_new_playlists():
    s = _ready(moved={'p1': MOVED})
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        _click(s.repeats_dialog, "New copy")
    sent = start.call_args.args[0]
    assert [p['id'] for p in sent] == ['p1', 'p2']
    assert not any('top_up_into' in p for p in sent)


def test_skip_moves_only_the_rest():
    s = _ready(moved={'p1': MOVED})
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        _click(s.repeats_dialog, "Skip it")
    assert [p['id'] for p in start.call_args.args[0]] == ['p2']


def test_cancel_starts_nothing():
    s = _ready(moved={'p1': MOVED})
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        _click(s.repeats_dialog, "Cancel")
    start.assert_not_called()


def test_when_every_pick_is_a_repeat_there_is_nothing_to_skip_to():
    s = _ready(moved={'p1': MOVED, 'p2': MOVED})
    s.on_start_migration_click()
    assert _labels(s.repeats_dialog) == ["Cancel", "New copies", "Top up"]
    assert s.repeats_dialog.title.controls[1].value == "You've already moved 2 of these"


def test_a_repeat_without_a_known_playlist_is_moved_normally_on_top_up():
    """Older history rows may not say which playlist was made."""
    s = _ready(moved={'p1': {'completed': True}})
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        _click(s.repeats_dialog, "Top up")
    assert not any('top_up_into' in p for p in start.call_args.args[0])


def test_skipping_can_bring_a_big_run_under_the_confirm_threshold():
    s = _ready(moved={'p1': MOVED})
    s.playlists[0]['tracks_count'] = mod.BIG_RUN_SONGS + 1     # p1 is the huge one
    with patch.object(s, "_start_migration") as start:
        s.on_start_migration_click()
        _click(s.repeats_dialog, "Skip it")
    assert s.big_run_dialog is None
    assert [p['id'] for p in start.call_args.args[0]] == ['p2']


# ------------------------------------------------------------ extension install guide

def test_install_guide_opens_the_bundled_folder_and_copies_the_address():
    from src.ui import extension_install as ei
    assert (ei.EXTENSION_DIR / "manifest.json").is_file()
    page = _page()
    with patch.object(ei, "open_extension_folder", return_value=True) as folder:
        d = ei.open_install_guide(page, "chrome")
    folder.assert_called_once()
    page.open.assert_called_once_with(d)
    copy = [c for c in _walk(d.content) if getattr(c, "data", None) == "copy_address"][0]
    copy.on_click(None)
    page.set_clipboard.assert_called_once_with("chrome://extensions")
    assert d.copy_label.value == "Copied"


def test_bundled_extension_has_the_pinned_id_key():
    """Load unpacked from extension/ must give the ID the native host allows."""
    import json
    from src.capture import constants
    from src.ui import extension_install as ei
    manifest = json.loads((ei.EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["key"] == constants.UNPACKED_EXTENSION_KEY
    assert constants.UNPACKED_EXTENSION_ID in constants.CHROMIUM_ALLOWED_EXTENSION_IDS


def test_install_guide_says_where_the_folder_is_when_it_cannot_open_it():
    from src.ui import extension_install as ei
    with patch.object(ei, "open_extension_folder", return_value=False):
        d = ei.open_install_guide(_page(), "edge")
    texts = [getattr(c, "value", "") for c in _walk(d.content)]
    assert any(str(ei.EXTENSION_DIR) in (t or "") for t in texts)
    assert any("edge://extensions" in (t or "") for t in texts)


def _walk(control):
    yield control
    for attr in ("controls", "content", "actions"):
        child = getattr(control, attr, None)
        for c in (child if isinstance(child, list) else [child] if child is not None else []):
            if isinstance(c, ft.Control):
                yield from _walk(c)


# ------------------------------------------------------------ deleted on YouTube Music

class _YT:
    def __init__(self, library):
        self.library, self.calls = library, 0

    def get_library_playlists(self, limit=25):
        self.calls += 1
        if isinstance(self.library, Exception):
            raise self.library
        return [{'playlistId': i} for i in self.library]


def _moved_screen(yt, moved, state=None):
    state = state or {'spotify_client': Mock(), 'youtube_client': yt}
    with patch.object(PlaylistSelectionScreen, "_lookup_already_moved", return_value=dict(moved)):
        return _visit(state, _fetcher()), state


MOVED_P1 = {'p1': {'completed': True, 'youtube_playlist_ids': ['PL_A']}}


def test_a_playlist_deleted_on_youtube_music_is_no_longer_already_moved():
    s, _ = _moved_screen(_YT(['PL_OTHER']), MOVED_P1)
    assert s.already_moved == {}


def test_a_playlist_still_there_keeps_its_badge():
    s, _ = _moved_screen(_YT(['PL_A']), MOVED_P1)
    assert s.already_moved == MOVED_P1


def test_library_ids_with_the_browse_prefix_still_match():
    s, _ = _moved_screen(_YT(['VLPL_A']), MOVED_P1)
    assert s.already_moved == MOVED_P1


def test_the_library_is_read_once_per_session():
    yt = _YT(['PL_A'])
    _, state = _moved_screen(yt, MOVED_P1)
    _moved_screen(yt, MOVED_P1, state)
    assert yt.calls == 1


def test_an_empty_answer_is_unknown_not_everything_deleted():
    """A signed-out session also returns an empty library."""
    s, _ = _moved_screen(_YT([]), MOVED_P1)
    assert s.already_moved == MOVED_P1


def test_a_failed_read_keeps_every_badge():
    s, _ = _moved_screen(_YT(ConnectionError("reset")), MOVED_P1)
    assert s.already_moved == MOVED_P1


def test_nothing_moved_means_no_library_call():
    yt = _YT(['PL_A'])
    _moved_screen(yt, {})
    assert yt.calls == 0


def test_starting_a_migration_forgets_the_library_snapshot():
    """The run creates playlists the old snapshot doesn't have."""
    yt = _YT(['PL_A'])
    s, state = _moved_screen(yt, MOVED_P1)
    assert mod.YT_LIBRARY_KEY in state
    with patch.object(s, "navigate_to"):
        s._start_migration([LIB[0]])
    assert mod.YT_LIBRARY_KEY not in state


def test_install_guide_copies_the_extension_folder_for_the_folder_picker():
    """Release guide: people had to find the folder in the picker by hand; the
    guide now shows the folder's location with its own Copy button."""
    from src.ui import extension_install as ei
    page = _page()
    with patch.object(ei, "open_extension_folder", return_value=True):
        d = ei.open_install_guide(page, "edge")
    copy = [c for c in _walk(d.content) if getattr(c, "data", None) == "copy_folder"][0]
    copy.on_click(None)
    page.set_clipboard.assert_called_once_with(str(ei.EXTENSION_DIR))
    assert d.folder_copy_label.value == "Copied"
    assert "Paste the folder location" in ei.steps("edge")[2]
