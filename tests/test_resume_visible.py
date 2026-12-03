"""Interrupted work resumes visibly.

Real machine: two playlists left unfinished in an earlier session were resumed
by the engine when the user started a new three-playlist run. They ran first,
but the Move screen only followed the three new jobs, so it sat at "1 song"
while the log showed other playlists being migrated. Nothing ever offered the
designed "Welcome back" resume at launch either.
"""

import asyncio
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui.screens.migration_progress_screen import MigrationProgressScreen
from src.ui.screens.welcome_screen import WelcomeScreen
from src.utils.background_worker import BackgroundWorker
from src.utils.cache_manager import CacheManager


def _page():
    page = Mock(spec=ft.Page)
    page.controls, page.overlay = Mock(), []
    page.update, page.add = Mock(), Mock()
    page.run_task = Mock(return_value=None)
    return page


def _start(screen, manager):
    screen.build()
    screen.show_error = Mock()
    screen._schedule_poll = Mock()
    with patch('src.ui.screens.migration_progress_screen.MigrationManager', return_value=manager):
        asyncio.run(screen.start_migration())


def _state(**extra):
    state = {'spotify_client': Mock(), 'youtube_client': Mock(), 'cache_manager': Mock(),
             'selected_playlists': [{'id': 'n', 'name': 'NOV', 'track_count': 5}]}
    state.update(extra)
    return state


def test_move_follows_interrupted_jobs_resumed_alongside_the_new_ones():
    manager = Mock()
    manager.migrate_playlists.return_value = ['new1', 'new2']
    manager.get_active_job_ids.return_value = ['old_apr', 'old_mar', 'new1', 'new2']
    screen = MigrationProgressScreen(_page(), _state())
    _start(screen, manager)
    assert screen.job_ids == ['old_apr', 'old_mar', 'new1', 'new2']


def test_a_resume_is_consumed_once():
    """Otherwise the next run from Choose would be mistaken for a resume."""
    manager = Mock()
    manager.get_active_job_ids.return_value = ['old']
    state = _state(resume_job_ids=['old'])
    screen = MigrationProgressScreen(_page(), state)
    _start(screen, manager)
    assert screen.job_ids == ['old']
    manager.migrate_playlists.assert_not_called()
    assert 'resume_job_ids' not in state


@pytest.fixture
def cache(tmp_path):
    c = CacheManager(db_path=str(tmp_path / 'c.db'))
    yield c
    c.close()


def _connected(state):
    s = WelcomeScreen(_page(), state)
    s.build()
    s.spotify_authenticated = s.youtube_authenticated = True
    s.spotify_client, s.youtube_client, s.token_manager = Mock(), Mock(), Mock()
    return s


def test_launch_with_interrupted_work_opens_move_in_resume_mode(cache):
    job = BackgroundWorker(cache).add_job('APR', 'sp_apr', [{'id': 't'}], migrator_func=lambda *a, **k: {})
    state = {'cache_manager': cache}
    s = _connected(state)
    with patch.object(s, 'navigate_to') as nav:
        s.on_continue_click(None)
    assert nav.call_args.args[0] is MigrationProgressScreen
    assert state['resume_job_ids'] == [job]


def test_launch_without_interrupted_work_goes_to_choose(cache):
    state = {'cache_manager': cache}
    s = _connected(state)
    with patch.object(s, 'navigate_to') as nav:
        s.on_continue_click(None)
    assert nav.call_args.args[0].__name__ == 'PlaylistSelectionScreen'
    assert 'resume_job_ids' not in state


def test_stopped_work_is_not_resumed(cache):
    w = BackgroundWorker(cache)
    w.add_job('APR', 'sp_apr', [{'id': 't'}], migrator_func=lambda *a, **k: {})
    w.request_stop()
    s = _connected({'cache_manager': cache})
    with patch.object(s, 'navigate_to') as nav:
        s.on_continue_click(None)
    assert nav.call_args.args[0].__name__ == 'PlaylistSelectionScreen'


def test_a_run_live_in_this_session_is_not_treated_as_interrupted(cache):
    BackgroundWorker(cache).add_job('APR', 'sp_apr', [{'id': 't'}], migrator_func=lambda *a, **k: {})
    s = _connected({'cache_manager': cache, 'migration_manager': Mock()})
    with patch.object(s, 'navigate_to') as nav:
        s.on_continue_click(None)
    assert nav.call_args.args[0].__name__ == 'PlaylistSelectionScreen'
