"""Regression tests from the real-user audit: live matched counter, search
retry on a transient miss (and the log line that explains a final miss),
failure-record retention across re-runs, and "already moved" detection."""

import logging
import threading
import time
from unittest.mock import Mock

import pytest

from src.matchers.track_matcher import TrackMatcher
from src.migrators.playlist_migrator import PlaylistMigrator
from src.utils.background_worker import BackgroundWorker
from src.utils.cache_manager import CacheManager


def _tracks(n):
    return [
        {'id': f't{i}', 'name': f'Song {i}', 'artists': [f'Artist {i}'],
         'album': f'Album {i}', 'duration_ms': 200000}
        for i in range(1, n + 1)
    ]


def _yt(track, title=None, artist=None, seconds=200, vid=None):
    return {
        'videoId': vid or f"v-{track['id']}",
        'title': title or track['name'],
        'artists': [{'name': artist or track['artists'][0]}],
        'album': {'name': track['album']},
        'duration_seconds': seconds,
    }


class CountingLimiter:
    """Stands in for RateLimiter: counts how many requests were gated."""

    def __init__(self):
        self.checks = 0
        self.recorded = 0

    def check_limit(self):
        self.checks += 1

    def record_request(self):
        self.recorded += 1

    def handle_429(self, *a, **k):
        pass


class FakeSearcher:
    """Searcher whose every call goes through the limiter, like the real one."""

    def __init__(self, limiter, responder):
        self.limiter = limiter
        self.responder = responder  # (track_name, attempt_no) -> results
        self.calls = {}

    def search_track(self, name, artists, filter_type="songs"):  # same signature as the real one
        self.limiter.check_limit()
        n = self.calls[name] = self.calls.get(name, 0) + 1
        results = self.responder(name, n)
        self.limiter.record_request()
        return results


def _client():
    c = Mock()
    c.create_playlist.return_value = 'PL1'
    c.add_playlist_items.return_value = {'status': 'STATUS_SUCCEEDED'}  # ytmusicapi's success shape
    return c


@pytest.fixture
def cache(tmp_path):
    c = CacheManager(str(tmp_path / 'cache.db'))
    yield c
    c.close()


def _migrator(cache, limiter, responder, tracks):
    by_name = {t['name']: t for t in tracks}
    searcher = FakeSearcher(limiter, lambda name, n: responder(by_name[name], n))
    m = PlaylistMigrator(_client(), searcher, TrackMatcher(threshold=75), cache, limiter)
    m.BATCH_DELAY = 0
    return m, searcher


# --------------------------------------------------------------------------
# 1. live matched counter
# --------------------------------------------------------------------------

def _run_job(cache, migrator, tracks, on_progress):
    worker = BackgroundWorker(cache)
    worker.start()
    done = threading.Event()
    result = {}
    try:
        def cb(current, total, name, matched=0, failed=0):
            on_progress(worker, result.get('job'), current, matched, failed)
            if current == total:
                done.set()
        result['job'] = job = worker.add_job(
            'P', 'sp1', tracks, migrator.migrate_playlist, progress_callback=cb)
        assert done.wait(10)
        deadline = time.time() + 10
        while worker.get_job_status(job)['status'] != 'completed' and time.time() < deadline:
            time.sleep(0.05)
        return worker, job
    finally:
        worker.stop()


def test_progress_callback_receives_increasing_matched_ending_at_total(cache):
    tracks = _tracks(41)
    limiter = CountingLimiter()
    migrator, _ = _migrator(cache, limiter, lambda t, n: [_yt(t)], tracks)
    seen = []
    _run_job(cache, migrator, tracks,
             lambda w, job, cur, matched, failed: seen.append((cur, matched, failed)))
    matched = [m for _, m, _ in seen]
    assert matched == sorted(matched)
    assert matched[0] == 1 and matched[-1] == 41
    assert all(f == 0 for _, _, f in seen)


def test_job_row_shows_live_matched_before_the_first_flush(cache):
    """The progress screen polls the job row, not the callback. With fewer
    matches than FLUSH_SIZE nothing is flushed until the end, so the row must
    still carry the running counts."""
    tracks = _tracks(41)
    assert len(tracks) < PlaylistMigrator.FLUSH_SIZE
    limiter = CountingLimiter()
    migrator, _ = _migrator(cache, limiter, lambda t, n: [_yt(t)], tracks)
    polled = []

    def on_progress(worker, job, cur, matched, failed):
        if job:
            polled.append((cur, worker.get_job_status(job)['matched_tracks']))

    worker, job = _run_job(cache, migrator, tracks, on_progress)
    assert polled, "poll never ran"
    mid = [m for cur, m in polled if cur == 20]
    assert mid == [20]
    assert worker.get_job_status(job)['matched_tracks'] == 41


def test_live_counters_do_not_corrupt_resume_state(cache):
    """Resume re-processes unflushed tracks, so the durable counter used for
    resuming must not include matches that are still pending."""
    tracks = _tracks(5)
    limiter = CountingLimiter()
    migrator, _ = _migrator(cache, limiter, lambda t, n: [_yt(t)], tracks)
    worker = BackgroundWorker(cache)
    job = worker.add_job('P', 'sp1', tracks, migrator.migrate_playlist)
    worker._update_job_progress(job, 3, 5, live_matched=3, live_failed=0)
    row = cache.connection.execute(
        "SELECT matched_tracks, last_added_index FROM migrations WHERE job_id=?", (job,)
    ).fetchone()
    assert row['matched_tracks'] == 0 and row['last_added_index'] == 0
    assert worker.get_job_status(job)['matched_tracks'] == 3


# --------------------------------------------------------------------------
# 2. retry on a transient miss + explain final misses
# --------------------------------------------------------------------------

def test_transient_miss_is_retried_and_matches(cache):
    tracks = _tracks(1)
    limiter = CountingLimiter()
    wrong = lambda t: [_yt(t, title='Totally Different Thing', artist='Someone Else')]
    migrator, searcher = _migrator(
        cache, limiter, lambda t, n: wrong(t) if n == 1 else [_yt(t)], tracks)
    report = migrator.migrate_playlist('P', tracks, playlist_id='sp1')
    assert report['matched_tracks'] == 1
    assert report['failed_tracks'] == []
    assert searcher.calls['Song 1'] == 2
    # every search attempt was gated by the limiter and recorded
    assert limiter.checks == limiter.recorded
    assert limiter.recorded >= 2


def test_empty_result_is_also_retried(cache):
    tracks = _tracks(1)
    limiter = CountingLimiter()
    migrator, searcher = _migrator(
        cache, limiter, lambda t, n: [] if n < 3 else [_yt(t)], tracks)
    report = migrator.migrate_playlist('P', tracks, playlist_id='sp1')
    assert report['matched_tracks'] == 1
    assert searcher.calls['Song 1'] == 3


def test_matched_track_costs_a_single_search(cache):
    tracks = _tracks(3)
    limiter = CountingLimiter()
    migrator, searcher = _migrator(cache, limiter, lambda t, n: [_yt(t)], tracks)
    migrator.migrate_playlist('P', tracks, playlist_id='sp1')
    assert list(searcher.calls.values()) == [1, 1, 1]


def test_persistent_miss_fails_after_exactly_three_attempts_and_logs_candidates(cache, caplog):
    tracks = _tracks(1)
    limiter = CountingLimiter()
    bad = lambda t, n: [
        _yt(t, title='Another Tune', artist='Nobody', seconds=201, vid='a'),
        _yt(t, title=t['name'], artist=t['artists'][0], seconds=400, vid='b'),  # >30s off
        _yt(t, title='Song 1 (Live)', artist='Other Band', seconds=210, vid='c'),
        _yt(t, title='Fourth', artist='Z', vid='d'),
    ]
    migrator, searcher = _migrator(cache, limiter, bad, tracks)
    with caplog.at_level(logging.INFO):
        report = migrator.migrate_playlist('P', tracks, playlist_id='sp1')
    assert searcher.calls['Song 1'] == 3
    assert report['matched_tracks'] == 0
    # Same title and artist but 3+ minutes longer: not added, but offered on
    # Done as the closest result (was: 'not in the catalogue').
    assert report['failed_tracks'][0]['reason'] == 'No close-enough match'
    assert report['failed_tracks'][0]['candidate']['video_id'] == 'b'
    lines = [r.getMessage() for r in caplog.records
             if 'candidate' in r.getMessage().lower() and 'Song 1' in r.getMessage()]
    assert len(lines) == 1, lines
    line = lines[0]
    assert 'Another Tune' in line and 'Nobody' in line
    assert 'title=' in line and 'artist=' in line and 'duration' in line
    assert line.count('title=') == 3  # top 3 only, not the fourth


def test_matcher_explain_does_not_change_scoring():
    m = TrackMatcher(threshold=75)
    t = _tracks(1)[0]
    yt = _yt(t, title='Song 1 live', artist='Artist 1', seconds=207)
    rows = m.explain_candidates(t, [yt])
    assert rows[0]['score'] == m.calculate_similarity(t, yt)
    assert rows[0]['duration_diff'] == pytest.approx(7, abs=0.01)
    far = m.explain_candidates(t, [_yt(t, seconds=300)])
    assert far[0]['score'] == 0.0 and far[0]['duration_diff'] == pytest.approx(100, abs=0.01)


def test_threshold_and_duration_reject_unchanged():
    m = TrackMatcher()
    assert m.threshold == 75
    assert m.DURATION_REJECT == 30


def test_cached_hit_does_not_search(cache):
    tracks = _tracks(1)
    limiter = CountingLimiter()
    cache.cache_match('t1', 'cachedvid', 0.9)
    migrator, searcher = _migrator(cache, limiter, lambda t, n: [], tracks)
    report = migrator.migrate_playlist('P', tracks, playlist_id='sp1')
    assert report['matched_tracks'] == 1 and searcher.calls == {}


# --------------------------------------------------------------------------
# 2b. failure detail survives a re-run
# --------------------------------------------------------------------------

def test_rerun_keeps_failure_history_but_hides_resolved(cache):
    tracks = _tracks(2)
    limiter = CountingLimiter()
    miss_t2 = lambda t, n: [] if t['id'] == 't2' else [_yt(t)]
    m1, _ = _migrator(cache, limiter, miss_t2, tracks)
    m1.migrate_playlist('P', tracks, playlist_id='sp1')
    assert [r['spotify_id'] for r in cache.get_failed_tracks('sp1')] == ['t2']

    # second run: t2 now matches. Its failure record must still exist as history.
    m2, _ = _migrator(cache, limiter, lambda t, n: [_yt(t)], tracks)
    m2.migrate_playlist('P', tracks, playlist_id='sp1')
    assert cache.get_failed_tracks('sp1') == []                     # nothing outstanding
    history = cache.get_failed_tracks('sp1', include_resolved=True)
    assert [r['spotify_id'] for r in history] == ['t2']
    assert history[0]['reason'] == 'No match found above threshold'
    assert history[0]['resolved_at']


def test_rerun_that_still_fails_keeps_it_outstanding(cache):
    tracks = _tracks(1)
    limiter = CountingLimiter()
    for _ in range(2):
        m, _ = _migrator(cache, limiter, lambda t, n: [], tracks)
        m.migrate_playlist('P', tracks, playlist_id='sp1')
    assert len(cache.get_failed_tracks('sp1')) == 1


def test_failed_tracks_table_upgrades_in_place(tmp_path):
    path = str(tmp_path / 'old.db')
    c = CacheManager(path)
    c.connection.execute("DROP TABLE failed_tracks")
    c.connection.execute("""CREATE TABLE failed_tracks (
        playlist_id TEXT NOT NULL, spotify_id TEXT NOT NULL, name TEXT NOT NULL,
        artists TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL,
        position INTEGER DEFAULT 0, failed_at TIMESTAMP NOT NULL,
        PRIMARY KEY (playlist_id, spotify_id))""")
    c.connection.execute(
        "INSERT INTO failed_tracks VALUES ('p','a','N','[]','why',1,'2024-01-01')")
    c.connection.commit()
    c.close()
    c = CacheManager(path)
    assert [r['spotify_id'] for r in c.get_failed_tracks('p')] == ['a']
    c.close()


# --------------------------------------------------------------------------
# 3. "Already moved" detection
# --------------------------------------------------------------------------

def _insert_job(cache, job_id, playlist_id, status, completed_at, yt_ids='[]'):
    BackgroundWorker(cache)  # make sure the table exists
    cache.connection.execute(
        """INSERT INTO migrations (job_id, playlist_name, playlist_id, status,
           total_tracks, created_at, completed_at, youtube_playlist_ids)
           VALUES (?, 'n', ?, ?, 10, '2025-01-01 00:00:00', ?, ?)""",
        (job_id, playlist_id, status, completed_at, yt_ids))
    cache.connection.commit()


def test_completed_migrations_lookup(cache):
    _insert_job(cache, 'j1', 'sp_done', 'completed', '2025-03-01 10:00:00', '["PLa"]')
    _insert_job(cache, 'j2', 'sp_done', 'completed', '2025-04-01 10:00:00', '["PLb","PLc"]')
    _insert_job(cache, 'j3', 'sp_failed', 'failed', '2025-04-02 10:00:00', '["PLx"]')
    _insert_job(cache, 'j4', 'sp_paused', 'paused_auth', None, '["PLy"]')
    worker = BackgroundWorker(cache)
    res = worker.get_completed_migrations(['sp_done', 'sp_failed', 'sp_paused', 'sp_never'])
    assert res['sp_done']['completed'] is True
    assert res['sp_done']['completed_at'] == '2025-04-01 10:00:00'      # latest
    assert res['sp_done']['youtube_playlist_ids'] == ['PLb', 'PLc']
    assert res['sp_done']['run_count'] == 2
    assert res['sp_done']['all_youtube_playlist_ids'] == ['PLa', 'PLb', 'PLc']
    for pid in ('sp_failed', 'sp_paused', 'sp_never'):
        assert res[pid] == {'completed': False, 'partial': False, 'completed_at': None,
                            'youtube_playlist_ids': [], 'run_count': 0,
                            'all_youtube_playlist_ids': []}


def test_completed_migrations_empty_input(cache):
    worker = BackgroundWorker(cache)
    assert worker.get_completed_migrations([]) == {}


def test_manager_exposes_already_moved(cache):
    from src.migrators.migration_manager import MigrationManager
    _insert_job(cache, 'j1', 'sp1', 'completed', '2025-03-01 10:00:00', '["PLa"]')
    mgr = MigrationManager.__new__(MigrationManager)
    mgr.background_worker = BackgroundWorker(cache)
    res = mgr.get_already_migrated(['sp1', 'sp2'])
    assert res['sp1']['completed'] and res['sp1']['youtube_playlist_ids'] == ['PLa']
    assert not res['sp2']['completed']


def test_retries_are_recorded_by_the_real_rate_limiter_and_searcher(cache):
    """Real YouTubeSearcher + real RateLimiter over a fake ytmusic client:
    the first search returns junk, the second the right song."""
    from src.searchers.youtube_searcher import YouTubeSearcher
    from src.utils.rate_limiter import RateLimiter

    track = _tracks(1)[0]
    limiter = RateLimiter(daily_limit=None, per_minute_limit=1000, min_interval=0, jitter=0)
    client = _client()
    calls = []

    def search(query, filter=None, limit=None, **kw):
        calls.append(query)
        if len(calls) == 1:
            return [{'videoId': 'bad', 'resultType': 'song', 'title': 'Unrelated',
                     'artists': [{'name': 'Nobody'}], 'duration': '3:20',
                     'duration_seconds': 200}]
        return [dict(_yt(track), resultType='song', duration='3:20')]

    client.search.side_effect = search
    searcher = YouTubeSearcher(client, limiter)
    migrator = PlaylistMigrator(client, searcher, TrackMatcher(75), cache, limiter)
    migrator.BATCH_DELAY = 0
    before = limiter.get_current_stats()['daily_operations']
    report = migrator.migrate_playlist('P', [track], playlist_id='sp1')
    assert report['matched_tracks'] == 1
    assert len(calls) == 2
    # create_playlist + 2 searches + 1 add
    assert limiter.get_current_stats()['daily_operations'] - before == 4
