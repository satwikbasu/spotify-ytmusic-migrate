"""Top-up: add only the songs missing from a playlist moved earlier."""

import json
from unittest.mock import Mock, patch

import pytest

from src.migrators.playlist_migrator import PlaylistMigrator
from src.utils.background_worker import BackgroundWorker
from src.utils.cache_manager import CacheManager

OK = {'status': 'STATUS_SUCCEEDED'}


def _tracks(n):
    return [{'id': f's{i}', 'name': f'Song {i}', 'artists': ['A'], 'duration_ms': 1}
            for i in range(1, n + 1)]


@pytest.fixture(autouse=True)
def no_sleep():
    with patch('src.migrators.playlist_migrator.time.sleep'):
        yield


def test_migrator_tops_up_the_existing_playlist_without_creating_one():
    client = Mock()
    client.add_playlist_items.return_value = OK
    searcher = Mock()
    searcher.search_track.side_effect = lambda n, a: [{'videoId': 'v_' + n}]
    matcher = Mock()
    matcher.match_track.side_effect = lambda t, r: (r[0]['videoId'], 90.0)
    cache = Mock()
    cache.get_cached_match.return_value = None
    m = PlaylistMigrator(client, searcher, matcher, cache, Mock())

    report = m.migrate_playlist('NOV', _tracks(3),
                                resume_state={'youtube_playlist_ids': ['PL_OLD']})

    client.create_playlist.assert_not_called()
    call = client.add_playlist_items.call_args
    assert call.kwargs['playlistId'] == 'PL_OLD'
    assert call.kwargs['videoIds'] == ['v_Song 1', 'v_Song 2', 'v_Song 3']   # every song checked
    assert call.kwargs['duplicates'] is True                                 # ones already there skipped
    assert report['playlist_ids'] == ['PL_OLD']
    assert report['resumed_from'] == 0
    assert report['matched_tracks'] == 3


def test_songs_matched_before_are_not_searched_again():
    """A top-up reuses earlier matches from the cache: no new searches."""
    client = Mock()
    client.add_playlist_items.return_value = OK
    searcher = Mock()
    cache = Mock()
    cache.get_cached_match.return_value = {'youtube_id': 'v_cached', 'confidence': 0.9}
    m = PlaylistMigrator(client, searcher, Mock(), cache, Mock())
    m.migrate_playlist('NOV', _tracks(2), resume_state={'youtube_playlist_ids': ['PL_OLD']})
    searcher.search_track.assert_not_called()


def test_a_top_up_job_records_its_destination_before_any_write(tmp_path):
    """A crash before the first write must resume into the same playlist,
    not create a second one."""
    cache = CacheManager(db_path=str(tmp_path / 'c.db'))
    try:
        worker = BackgroundWorker(cache)
        job_id = worker.add_job('NOV', 'sp1', _tracks(1), migrator_func=lambda *a, **k: {},
                                resume_state={'youtube_playlist_ids': ['PL_OLD']})
        row = cache.connection.execute(
            "SELECT youtube_playlist_ids FROM migrations WHERE job_id = ?", (job_id,)).fetchone()
        assert json.loads(row[0]) == ['PL_OLD']
    finally:
        cache.close()


def test_a_normal_job_records_no_destination_up_front(tmp_path):
    cache = CacheManager(db_path=str(tmp_path / 'c.db'))
    try:
        worker = BackgroundWorker(cache)
        job_id = worker.add_job('NOV', 'sp1', _tracks(1), migrator_func=lambda *a, **k: {})
        row = cache.connection.execute(
            "SELECT youtube_playlist_ids FROM migrations WHERE job_id = ?", (job_id,)).fetchone()
        assert row[0] in (None, '', '[]')
    finally:
        cache.close()
