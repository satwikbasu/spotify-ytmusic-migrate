"""Playlists Spotify won't hand over (403: someone else's playlist; 404: gone).

Real machine: a followed playlist by another user was listed on Choose, picked,
then Spotify answered 403 for its songs. Move said "Nothing to migrate: the
selected playlists have no songs", which read as 'nothing was selected'."""

from unittest.mock import Mock, patch

import flet as ft
import pytest
from spotipy.exceptions import SpotifyException

from src.ui import unreadable
from src.utils.cache_manager import CacheManager


@pytest.fixture
def cache(tmp_path):
    c = CacheManager(db_path=str(tmp_path / 'c.db'))
    yield c
    c.close()


@pytest.mark.parametrize("status,reason", [(403, "not_shared"), (404, "gone")])
def test_the_fetcher_says_why_a_playlist_gave_nothing(status, reason, cache):
    from src.fetchers.spotify_fetcher import SpotifyFetcher
    client = Mock()
    client.playlist_items.side_effect = SpotifyException(http_status=status, code=-1, msg='x')
    f = SpotifyFetcher(client, Mock(), cache)
    assert f.get_playlist_tracks('p', use_cache=False) == []        # unchanged contract
    assert f.last_unreadable == reason


def test_a_readable_empty_result_has_no_reason(cache):
    from src.fetchers.spotify_fetcher import SpotifyFetcher
    client = Mock()
    client.playlist_items.return_value = {'items': [], 'next': None, 'total': 0}
    f = SpotifyFetcher(client, Mock(), cache)
    f.get_playlist_tracks('p', use_cache=False)
    assert f.last_unreadable is None


def _manager(cache, fetcher):
    from src.migrators.migration_manager import MigrationManager
    m = MigrationManager.__new__(MigrationManager)
    m.background_worker = Mock()
    m.background_worker.is_running.is_set.return_value = True
    m.background_worker.add_job.side_effect = lambda **k: 'job-' + k['playlist_id']
    m.spotify_fetcher = fetcher
    m.cache_manager = cache
    m.playlist_migrator = Mock()
    m.notifier = Mock()
    import threading
    m._paused, m._paused_lock = False, threading.Lock()
    m._error_lock, m._error_log = threading.Lock(), []
    return m


def test_the_engine_names_the_refused_playlist_and_remembers_it(cache):
    fetcher = Mock()

    def tracks(pid):
        fetcher.last_unreadable = 'not_shared' if pid == 'theirs' else None
        return [] if pid == 'theirs' else [{'id': 't', 'name': 'Song', 'artists': ['A']}]
    fetcher.get_playlist_tracks.side_effect = tracks
    m = _manager(cache, fetcher)
    ids = m.migrate_playlists([{'id': 'theirs', 'name': 'तुला पाहिले मी'},
                               {'id': 'mine', 'name': 'NOV'}])
    assert ids == ['job-mine']
    assert m.get_last_unreadable() == [{'id': 'theirs', 'name': 'तुला पाहिले मी',
                                        'reason': 'not_shared'}]
    assert cache.get_unreadable_playlists() == {'theirs': 'not_shared'}


def test_move_says_why_instead_of_nothing_selected():
    from src.ui.screens.migration_progress_screen import MigrationProgressScreen
    import asyncio
    page = Mock(spec=ft.Page)
    page.controls, page.overlay, page.update = Mock(), [], Mock()
    page.run_task = Mock(return_value=None)
    state = {'spotify_client': Mock(), 'youtube_client': Mock(), 'cache_manager': Mock(),
             'selected_playlists': [{'id': 'theirs', 'name': 'X', 'track_count': 14}]}
    s = MigrationProgressScreen(page, state)
    s.build()
    fake = Mock()
    fake.migrate_playlists.return_value = []
    fake.get_active_job_ids.return_value = []
    fake.get_last_unreadable.return_value = [{'id': 'theirs', 'name': 'X', 'reason': 'not_shared'}]
    with patch('src.ui.screens.migration_progress_screen.MigrationManager', return_value=fake), \
         patch.object(s, '_fail_start') as fail:
        asyncio.run(s.start_migration())
    message = fail.call_args.args[0]
    assert message.startswith("Spotify won't share the songs in “X”.")
    assert "playlists you own" in message and "—" not in message


def test_choose_marks_a_refused_playlist_and_refresh_forgets_it(cache, tmp_path, monkeypatch):
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)
    from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
    cache.mark_playlist_unreadable('theirs', 'not_shared')
    page = Mock(spec=ft.Page)
    page.controls, page.overlay, page.update = Mock(), [], Mock()
    page.run_task = Mock(return_value=None)
    s = PlaylistSelectionScreen(page, {'spotify_client': Mock(), 'cache_manager': cache})
    s.build()
    s.set_playlists([{'id': 'theirs', 'name': 'X', 'tracks_count': 14},
                     {'id': 'mine', 'name': 'NOV', 'tracks_count': 3}])
    assert [p['id'] for p in s._selectable()] == ['mine']
    theirs = next(p for p in s.playlists if p['id'] == 'theirs')
    assert s._sub(theirs) == unreadable.row_note('not_shared')
    import asyncio
    with patch.object(s, 'load_playlists', new=Mock(return_value=asyncio.sleep(0))):
        asyncio.run(s._reload_fresh())
    assert cache.get_unreadable_playlists() == {}


def test_done_mentions_a_refused_playlist(cache):
    from src.ui.screens.results_screen import ResultsScreen
    page = Mock(spec=ft.Page)
    page.overlay = []
    s = ResultsScreen(page, {'cache_manager': cache,
                             'unreadable_skipped': [{'id': 'x', 'name': 'X', 'reason': 'not_shared'}],
                             'migration_results': {'total_playlists': 1, 'total_tracks': 1,
                                                   'matched_count': 1, 'failed_count': 0}})
    assert s.refused_text == "Spotify won't share the songs in “X”. It wasn't moved."
