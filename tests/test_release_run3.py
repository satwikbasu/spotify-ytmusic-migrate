"""Findings from the third release test run."""

import logging
import socket
import threading
import time
import urllib.request
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.utils.cache_manager import CacheManager


def _page():
    p = Mock(spec=ft.Page)
    p.controls, p.overlay = Mock(), []
    p.update = Mock()
    p.width = 1100
    p.run_task = Mock(return_value=None)
    return p


@pytest.fixture
def cache(tmp_path):
    c = CacheManager(db_path=str(tmp_path / 'c.db'))
    yield c
    c.close()


# ---------------------------------------------------------------- the report, end to end

def test_the_report_lists_moved_songs_from_what_move_hands_over(cache, tmp_path):
    """#6, again: the earlier test built Done's input by hand WITH a playlist id;
    the real hand-over from Move had none, so the report held only failures.
    This runs Move's own build_results into Done's export."""
    from src.ui.screens.migration_progress_screen import MigrationProgressScreen
    from src.ui.screens.results_screen import ResultsScreen
    tracks = [{'id': f't{i}', 'name': f'Song {i}', 'artists': ['A'], 'duration_ms': 1} for i in (1, 2)]
    cache.cache_tracks(tracks, 'sp_nov')
    cache.cache_match(spotify_id='t1', youtube_id='v1', confidence=1.0)
    cache.cache_match(spotify_id='t2', youtube_id='v2', confidence=0.9)
    move = MigrationProgressScreen(_page(), {'cache_manager': cache})
    batch = {'total_jobs': 1, 'total_tracks': 2, 'matched_tracks': 2, 'failed_tracks': 0, 'jobs': [
        {'job_id': 'j', 'playlist_id': 'sp_nov', 'playlist_name': "NOV '26", 'status': 'completed',
         'total_tracks': 2, 'processed_tracks': 2, 'matched_tracks': 2, 'failed_tracks': 0,
         'youtube_playlist_ids': ['PL1']}]}
    handed = move.build_results(batch)
    state = {'cache_manager': cache, **handed}
    done = ResultsScreen(_page(), state)
    out = tmp_path / 'r.csv'
    done._export_csv_report(str(out))
    import csv
    rows = [r for r in csv.reader(open(out, encoding='utf-8'))][1:]
    assert [(r[1], r[4], r[6]) for r in rows] == [('Song 1', 'v1', 'Success'), ('Song 2', 'v2', 'Success')]


# ---------------------------------------------------------------- counts and words

def test_choose_footer_says_1_song(tmp_path, monkeypatch):
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)
    from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
    s = PlaylistSelectionScreen(_page(), {'spotify_client': Mock()})
    s.build()
    s.set_playlists([{'id': 'd', 'name': "DEC '26", 'tracks_count': 1}])
    s.on_playlist_toggle('d')
    assert s.selection_summary.value.startswith("1 playlist · 1 song · ")


def test_a_batch_with_a_stopped_job_can_finish():
    from src.migrators.migration_manager import MigrationManager
    m = MigrationManager.__new__(MigrationManager)
    m.background_worker = Mock()
    m.background_worker.get_job_status.side_effect = lambda jid: {
        'playlist_name': jid, 'status': {'a': 'completed', 'b': 'cancelled'}[jid],
        'progress': 1, 'total': 1, 'matched_tracks': 1, 'failed_tracks': 0}
    m.get_throttle_state = Mock(return_value={})
    assert m.get_batch_progress(['a', 'b'])['all_done'] is True


# ---------------------------------------------------------------- Done mentions skips

def test_done_says_which_playlists_were_skipped(cache):
    from src.ui.screens.results_screen import ResultsScreen
    s = ResultsScreen(_page(), {'cache_manager': cache, 'skipped_playlists': ["DEC '26"],
                                'migration_results': {'total_playlists': 1, 'total_tracks': 1,
                                                      'matched_count': 1, 'failed_count': 0}})
    assert s.skipped_text == "Skipped 1 playlist you'd already moved: “DEC '26”"


# ---------------------------------------------------------------- Spotify login

def _welcome():
    from src.ui.screens.welcome_screen import WelcomeScreen
    s = WelcomeScreen(_page(), {})
    s.build()
    return s


def test_try_again_after_a_timeout_retries_the_id_just_entered(monkeypatch):
    """It restarted the wizard at step 1 (nothing is saved before a login works)."""
    from src.utils import user_config
    monkeypatch.setattr(user_config, "get_spotify_client_id", lambda: None)
    s = _welcome()
    s._last_attempted_client_id = "a" * 32
    s._set_spotify_error("timed_out")
    with patch.object(s, "_authenticate_spotify") as login, patch.object(s, "_open_wizard") as wizard:
        s._on_try_again()
    login.assert_called_once()
    wizard.assert_not_called()
    assert s._pending_client_id == "a" * 32


def test_try_again_after_a_wrong_id_does_not_reuse_it(monkeypatch):
    from src.utils import user_config
    monkeypatch.setattr(user_config, "get_spotify_client_id", lambda: None)
    s = _welcome()
    s._last_attempted_client_id = "0" * 32
    s._set_spotify_error("invalid_client")
    with patch.object(s, "_authenticate_spotify") as login, patch.object(s, "_open_wizard") as wizard:
        s._on_try_again()
    login.assert_not_called()
    wizard.assert_called_once()


@pytest.mark.parametrize("message,level", [
    ("Spotify authentication failed: Spotify login cancelled", logging.INFO),
    ("Spotify authentication failed: Spotify login timed out after 300 seconds", logging.INFO),
    ("Spotify authentication failed: invalid_client", logging.INFO),
    ("Spotify authentication failed: something broke", logging.ERROR),
])
def test_the_users_own_outcomes_are_not_logged_as_errors(message, level, caplog):
    s = _welcome()
    s.token_manager = Mock()
    s.token_manager.authenticate_spotify.side_effect = RuntimeError(message)
    s._spotify_cancel = threading.Event()
    with patch.object(s, "_initialize_token_manager", return_value=True), \
         caplog.at_level(logging.INFO, logger="src.ui.screens.welcome_screen"):
        s._spotify_login_worker()
    records = [r for r in caplog.records if "Spotify" in r.getMessage() and r.name.endswith("welcome_screen")
               and ("ended" in r.getMessage() or "failed" in r.getMessage())]
    assert records and records[-1].levelno == level


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_a_late_agree_click_gets_a_page_not_a_browser_error():
    """Agree clicked after the timeout showed ERR_CONNECTION_REFUSED."""
    from src.auth import spotify_auth as sa
    port = _free_port()
    with pytest.raises(sa.SpotifyLoginTimeout):
        with sa.LoopbackCallback(port) as cb:
            cb.wait("state", timeout=0)
    try:
        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=x&state=y",
                                      timeout=5).read().decode()
        assert "This sign-in timed out" in body and "Try again" in body
        assert "—" not in body
        # The next login takes the address back at once.
        with sa.LoopbackCallback(port):
            pass
    finally:
        sa._stop_late_page()


def test_a_successful_login_leaves_nothing_listening():
    from src.auth import spotify_auth as sa
    port = _free_port()
    with sa.LoopbackCallback(port):
        pass
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))      # free again
