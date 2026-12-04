"""Pause, Stop and multi-playlist runs, with real worker threads.

A three-playlist run on a real machine showed:
- "Migration could not start": queueing called Notifier.notify_progress_milestone
  with an argument it doesn't take, after the jobs were queued, so they ran
  while the screen showed an error. Mocked notifiers accept anything, so the
  call is checked against the real signature here.
- Pause only set a flag nobody read; the next playlist started anyway.
- Stop cleared the queue but the playlist in progress ran to the end, and
  stop() timed out after 30 s; every further Stop click raised
  "MigrationManager is not started".
- Queued playlists cleared by Stop stayed 'queued' in the database, so the
  next launch would have resumed them.
"""

import threading
import time
from unittest.mock import Mock, create_autospec, patch

import pytest

from src.migrators.migration_manager import MigrationManager
from src.migrators.playlist_migrator import PlaylistMigrator
from src.utils.background_worker import BackgroundWorker
from src.utils.cache_manager import CacheManager
from src.utils.notifier import Notifier

from tests.test_top_up_real_semantics import FakeYTMusic


@pytest.fixture
def cache(tmp_path):
    c = CacheManager(db_path=str(tmp_path / 'c.db'))
    yield c
    c.close()


@pytest.fixture
def worker(cache):
    w = BackgroundWorker(cache)
    w.notifier = create_autospec(Notifier, instance=True)  # real signatures
    w.start()
    yield w
    w.request_stop()
    w.stop(timeout=10)


def _tracks(n, prefix='t'):
    return [{'id': f'{prefix}{i}', 'name': f'{prefix} song {i}', 'artists': ['A'], 'duration_ms': 1}
            for i in range(1, n + 1)]


def _migrator(yt, delay=0.02):
    """A real PlaylistMigrator whose searches take a little time."""
    def search(name, artists, filter_type='songs'):
        time.sleep(delay)
        return [{'videoId': 'v_' + name}]
    searcher = Mock()
    searcher.search_track.side_effect = search
    matcher = Mock()
    matcher.match_track.side_effect = lambda t, r: (r[0]['videoId'], 90.0)
    m = PlaylistMigrator(yt, searcher, matcher, Mock(get_cached_match=Mock(return_value=None)),
                         Mock())
    m.BATCH_DELAY = 0
    return m


def _status(cache, job_id):
    return cache.connection.execute(
        "SELECT status FROM migrations WHERE job_id = ?", (job_id,)).fetchone()[0]


def _wait(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------ start

def test_queueing_several_playlists_does_not_crash_on_the_notifier():
    with patch('src.migrators.migration_manager.BackgroundWorker') as W, \
         patch('src.migrators.migration_manager.PlaylistMigrator'), \
         patch('src.migrators.migration_manager.YouTubeSearcher'), \
         patch('src.migrators.migration_manager.TrackMatcher'), \
         patch('src.migrators.migration_manager.SpotifyFetcher'), \
         patch('src.migrators.migration_manager.Notifier', create_autospec(Notifier)), \
         patch('src.migrators.migration_manager.RateLimiter'):
        W.return_value.is_running.is_set.return_value = True
        W.return_value.add_job.side_effect = ['j1', 'j2', 'j3']
        m = MigrationManager(Mock(), Mock(), Mock())
        ids = m.migrate_playlists([{'id': f'p{i}', 'name': f'P{i}', 'tracks': _tracks(1)}
                                   for i in range(3)])
    assert ids == ['j1', 'j2', 'j3']


# ------------------------------------------------------------ pause

def test_pause_lets_the_current_playlist_finish_and_starts_no_other(cache, worker):
    yt = FakeYTMusic()
    m = _migrator(yt)
    first = worker.add_job('A', 'pa', _tracks(10, 'a'), m.migrate_playlist)
    second = worker.add_job('B', 'pb', _tracks(3, 'b'), m.migrate_playlist)
    assert _wait(lambda: _status(cache, first) == 'in_progress')
    worker.pause_requested.set()
    assert _wait(lambda: _status(cache, first) == 'completed')
    time.sleep(0.5)
    assert _status(cache, second) == 'queued'            # did not start
    worker.pause_requested.clear()
    assert _wait(lambda: _status(cache, second) == 'completed')


# ------------------------------------------------------------ stop

def test_stop_ends_the_playlist_in_progress_quickly_and_keeps_its_songs(cache, worker, caplog):
    yt = FakeYTMusic()
    m = _migrator(yt, delay=0.05)
    first = worker.add_job('A', 'pa', _tracks(200, 'a'), m.migrate_playlist)   # ~10 s of work
    second = worker.add_job('B', 'pb', _tracks(3, 'b'), m.migrate_playlist)
    assert _wait(lambda: m.youtube_searcher.search_track.call_count >= 5)

    started = time.time()
    assert worker.request_stop() == 2
    assert time.time() - started < 1.0                   # never blocks the UI
    # Ends after the song in hand; the bound is generous for a loaded test machine
    # (the UI never waits on this: request_stop above returned in under 1 s).
    assert _wait(lambda: worker.current_job is None, timeout=10.0)

    assert _status(cache, first) == 'cancelled'
    assert _status(cache, second) == 'cancelled'
    assert 'PL2' not in yt.playlists                     # B never started
    # Real machine: Stop logged "task_done() called too many times" (the
    # queue's counter was zeroed while a playlist was still in progress).
    assert "Unexpected error in worker loop" not in caplog.text
    worker.job_queue.join()                              # counter consistent: returns
    written = yt.songs('PL1')
    assert 5 <= len(written) < 200                       # matched songs were saved
    assert len(written) == len(set(written))


def test_a_stopped_playlist_is_offered_for_top_up_not_resumed_at_launch(cache, worker):
    yt = FakeYTMusic()
    m = _migrator(yt, delay=0.05)
    job = worker.add_job('A', 'pa', _tracks(200, 'a'), m.migrate_playlist)
    assert _wait(lambda: m.youtube_searcher.search_track.call_count >= 3)
    worker.request_stop()
    assert _wait(lambda: worker.current_job is None, timeout=10.0)

    found = worker.get_completed_migrations(['pa'])['pa']
    assert found['partial'] is True and found['completed'] is False
    assert found['youtube_playlist_ids'] == ['PL1']      # the half-finished playlist

    fresh = BackgroundWorker(cache)                      # next launch
    fresh.notifier = Mock()
    assert fresh.resume_incomplete_migrations(m.migrate_playlist) == []


def test_stop_twice_and_after_the_engine_stopped_is_harmless(cache):
    w = BackgroundWorker(cache)
    w.notifier = Mock()
    with patch('src.migrators.migration_manager.BackgroundWorker', return_value=w), \
         patch('src.migrators.migration_manager.PlaylistMigrator'), \
         patch('src.migrators.migration_manager.YouTubeSearcher'), \
         patch('src.migrators.migration_manager.TrackMatcher'), \
         patch('src.migrators.migration_manager.SpotifyFetcher'), \
         patch('src.migrators.migration_manager.Notifier'), \
         patch('src.migrators.migration_manager.RateLimiter'):
        m = MigrationManager(Mock(), Mock(), cache)
    m.start()
    m.cancel_all(force=True)
    m.stop()
    m.cancel_all(force=True)       # second Stop click
    m.stop()
    m.pause_migrations()
    m.resume_migrations()
