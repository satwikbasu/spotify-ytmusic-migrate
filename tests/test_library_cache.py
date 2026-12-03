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
    s = _visit(state, _fetcher())
    s.on_everything_toggle()          # Everything off → pick some
    s.on_playlist_toggle('p2')
    before = set(s.selected_playlists)
    assert before and before != {'p1', 'p2'}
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
