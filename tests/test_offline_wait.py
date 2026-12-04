"""An internet drop is never a "not found" song.

Real run: Wi-Fi went off for ~30 s, three songs were recorded as failed and
stayed in "Songs we couldn't find". Now a network failure makes the migrator
wait for connectivity and search the same song again.
"""

import logging
from unittest.mock import Mock, patch

import pytest
import requests
from ytmusicapi.exceptions import YTMusicServerError

import src.utils.network as network
from src.matchers.track_matcher import TrackMatcher
from src.migrators.playlist_migrator import PlaylistMigrator
from src.searchers.youtube_searcher import YouTubeSearcher
from src.ui.screens import results_screen as rs
from src.utils.errors import MigrationStopped

OK = {'status': 'STATUS_SUCCEEDED', 'playlistEditResults': []}


def _down():
    return requests.exceptions.ConnectionError("NameResolutionError: Failed to resolve")


def _tracks(n=1):
    return [{'id': f's{i}', 'name': f'Song {i}', 'artists': ['A'], 'duration_ms': 200000}
            for i in range(1, n + 1)]


def _hit(name='Song 1'):
    return [{'videoId': 'v1', 'title': name, 'artists': [{'name': 'A'}],
             'duration_seconds': 200, 'resultType': 'song'}]


@pytest.fixture
def net(monkeypatch):
    """Scripted connectivity: net.online is what the probe answers."""
    class Net:
        online = True
        probes = 0
    n = Net()

    def probe(timeout=3.0):
        n.probes += 1
        return n.online
    monkeypatch.setattr(network, 'internet_reachable', probe)
    return n


@pytest.fixture(autouse=True)
def no_sleep():
    with patch('src.migrators.playlist_migrator.time.sleep'), \
         patch('src.searchers.youtube_searcher.time.sleep'):
        yield


def _build(yt, tracks_cache=None):
    limiter = Mock()
    limiter.check_limit.return_value = True
    searcher = YouTubeSearcher(yt, limiter)
    searcher._note_search_outcome = lambda results: None
    cache = Mock()
    cache.get_cached_match.return_value = None
    migrator = PlaylistMigrator(yt, searcher, TrackMatcher(75), cache, limiter)
    return migrator, searcher


def _client(search):
    yt = Mock()
    yt.create_playlist.return_value = 'PL1'
    yt.search.side_effect = search
    yt.add_playlist_items.return_value = OK
    return yt


# ------------------------------------------------------------ search path

def test_songs_found_after_the_internet_comes_back(net):
    """N connection errors, then results: matched, never failed."""
    net.online = False
    calls = {'n': 0}

    def search(**kw):
        calls['n'] += 1
        if calls['n'] <= 4:
            raise _down()
        return _hit()
    yt = _client(search)
    m, _ = _build(yt)

    seen = []
    m.on_offline_change = seen.append

    # the probe says "back" on its second check
    answers = iter([False, False, True])
    net.online = False

    def probe(timeout=3.0):
        return next(answers, True)
    with patch.object(network, 'internet_reachable', probe):
        report = m.migrate_playlist('P', _tracks(1))

    assert report['matched_tracks'] == 1
    assert report['failed_tracks'] == []
    assert seen == [True, False]          # offline went on, then off
    assert m.offline is False


def test_stop_interrupts_the_wait(net):
    net.online = False
    yt = _client(lambda **kw: (_ for _ in ()).throw(_down()))
    m, _ = _build(yt)
    stop = {'flag': False}

    def sleeper(seconds):
        stop['flag'] = True            # the user presses Stop during the wait
    with patch('src.migrators.playlist_migrator.time.sleep', sleeper):
        with pytest.raises(MigrationStopped):
            m.migrate_playlist('P', _tracks(1), should_stop=lambda: stop['flag'])
    assert m.offline is False          # the flag is cleared even on Stop


def test_giving_up_after_the_cap_records_a_search_error_and_carries_on(net):
    net.online = False
    m, _ = _build(_client(lambda **kw: (_ for _ in ()).throw(_down())))
    m.OFFLINE_GIVE_UP_SECONDS = 20.0
    report = m.migrate_playlist('P', _tracks(2))
    reasons = [t['reason'] for t in report['failed_tracks']]
    assert reasons == [PlaylistMigrator.REASON_SEARCH_ERROR] * 2   # run went on to song 2
    assert report['matched_tracks'] == 0


def test_backoff_rises_to_the_cap_and_never_records_a_failure_while_waiting(net):
    net.online = False
    m, _ = _build(_client(lambda **kw: (_ for _ in ()).throw(_down())))
    m.OFFLINE_GIVE_UP_SECONDS = 300.0
    waits = []
    with patch.object(m, '_offline_sleep', waits.append):
        m.migrate_playlist('P', _tracks(1))
    assert waits[:5] == [5.0, 10.0, 20.0, 40.0, 60.0]
    assert max(waits) == 60.0


def test_a_failure_while_the_internet_is_up_keeps_the_old_retry_behaviour(net):
    net.online = True
    calls = {'n': 0}

    def search(**kw):
        calls['n'] += 1
        raise ConnectionError("reset")
    m, searcher = _build(_client(search))
    report = m.migrate_playlist('P', _tracks(1))
    assert report['failed_tracks'][0]['reason'] == PlaylistMigrator.REASON_SEARCH_ERROR
    assert m.offline is False


def test_network_retries_log_warnings_without_tracebacks(net, caplog):
    net.online = False
    calls = {'n': 0}

    def search(**kw):
        calls['n'] += 1
        if calls['n'] == 1:
            raise _down()
        return _hit()
    m, _ = _build(_client(search))
    answers = iter([False, True])      # down when the search failed, back at the next check
    with caplog.at_level(logging.DEBUG), \
            patch.object(network, 'internet_reachable', lambda timeout=3.0: next(answers, True)):
        report = m.migrate_playlist('P', _tracks(1))
    assert report['matched_tracks'] == 1
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == []
    warnings = [r for r in caplog.records
                if r.levelno == logging.WARNING and 'etwork' in r.getMessage()]
    assert warnings and all(r.exc_info is None for r in warnings)


def test_unknown_errors_still_log_at_error_with_a_traceback(net, caplog):
    yt = _client(lambda **kw: (_ for _ in ()).throw(ValueError("boom")))
    m, _ = _build(yt)
    with caplog.at_level(logging.DEBUG):
        m.migrate_playlist('P', _tracks(1))
    errs = [r for r in caplog.records if r.levelno == logging.ERROR and 'Unexpected' in r.getMessage()]
    assert errs and errs[0].exc_info


# ------------------------------------------------------------ add path

def test_a_batch_is_retried_after_an_outage_not_counted_as_refused(net):
    calls = {'n': 0}

    def add(**kw):
        calls['n'] += 1
        if calls['n'] <= 2:
            net.online = False
            raise _down()
        return OK
    yt = _client(lambda **kw: _hit())
    yt.add_playlist_items.side_effect = add
    m, _ = _build(yt)

    with patch.object(network, 'internet_reachable', lambda timeout=3.0: net.online):
        with patch.object(m, '_wait_for_network', side_effect=lambda: (setattr(net, 'online', True) or True)):
            report = m.migrate_playlist('P', _tracks(1))
    assert calls['n'] == 3
    assert report['matched_tracks'] == 1
    assert report['failed_tracks'] == []


# ------------------------------------------------------------ manager + UI

def test_manager_status_exposes_offline(tmp_path):
    from src.migrators.migration_manager import MigrationManager
    from src.utils.cache_manager import CacheManager
    cache = CacheManager(str(tmp_path / 'c.db'))
    mgr = MigrationManager(Mock(), Mock(), cache)
    try:
        assert mgr.get_migration_status()['offline'] is False
        mgr.playlist_migrator._set_offline(True)
        assert mgr.get_migration_status()['offline'] is True
        mgr.playlist_migrator._set_offline(False)
        assert mgr.get_migration_status()['offline'] is False
    finally:
        try:
            mgr.shutdown()
        except Exception:
            pass


# ------------------------------------------------------------ Done tip

@pytest.mark.parametrize("reasons,tip", [
    ([PlaylistMigrator.REASON_NO_MATCH], rs.CATALOGUE_TIP),
    ([PlaylistMigrator.REASON_NO_MATCH, PlaylistMigrator.REASON_NO_CLOSE_MATCH], rs.CATALOGUE_TIP),
    ([PlaylistMigrator.REASON_SEARCH_ERROR], rs.NO_RESPONSE_TIP),
    ([PlaylistMigrator.REASON_NO_MATCH, PlaylistMigrator.REASON_SEARCH_ERROR], rs.NO_RESPONSE_TIP),
])
def test_done_tip_depends_on_the_real_reasons(reasons, tip):
    screen = rs.ResultsScreen.__new__(rs.ResultsScreen)
    screen.failures = [{'reason': r, 'stopped': False} for r in reasons]
    assert screen.missing_tip == tip
    assert "Top up" in rs.NO_RESPONSE_TIP and "\u2014" not in rs.NO_RESPONSE_TIP


def test_the_no_response_reason_fits_one_line():
    assert len(rs.REASON_NO_RESPONSE) <= 30
