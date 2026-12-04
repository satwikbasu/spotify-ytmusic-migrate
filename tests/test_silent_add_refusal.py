"""Songs that exist on YouTube Music but never reached the playlist.

ytmusicapi's add_playlist_items RETURNS YouTube's refusal instead of raising,
and with its default (duplicates=False) YouTube refuses the WHOLE batch when any
song is already in the playlist: a resumed run re-adding, or two Spotify tracks
that match one video. The response was ignored, so every song in a refused
batch was counted as matched while missing from the playlist.

A second, related gap: a search that kept erroring returned [] and was recorded
as "not in YouTube Music's catalogue", though the song may well be there.
"""

from unittest.mock import Mock, patch

import pytest
from ytmusicapi.exceptions import YTMusicServerError

from src.migrators.playlist_migrator import PlaylistMigrator
from src.searchers.youtube_searcher import YouTubeSearcher
from src.ui.screens import results_screen as rs

OK = {'status': 'STATUS_SUCCEEDED', 'playlistEditResults': []}
# What YouTube sends back for a refused edit (no 'SUCCEEDED' status).
REFUSED = {'status': 'STATUS_FAILED', 'actions': [{'confirmDialogEndpoint': {}}]}


def _tracks(n):
    return [{'id': f's{i}', 'name': f'Song {i}', 'artists': ['A'], 'duration_ms': 200000}
            for i in range(1, n + 1)]


@pytest.fixture(autouse=True)
def no_sleep():
    with patch('src.migrators.playlist_migrator.time.sleep'), \
         patch('src.searchers.youtube_searcher.time.sleep'):
        yield


def _migrator(client, searcher=None):
    if searcher is None:
        searcher = Mock()
        searcher.search_track.side_effect = lambda name, artists: [{'videoId': 'v_' + name}]
    matcher = Mock()
    matcher.match_track.side_effect = lambda t, r: (r[0]['videoId'], 90.0)
    cache = Mock()
    cache.get_cached_match.return_value = None
    return PlaylistMigrator(client, searcher, matcher, cache, Mock()), cache


def _client(add):
    c = Mock()
    c.create_playlist.return_value = 'PL1'
    c.add_playlist_items.side_effect = add
    return c


# ------------------------------------------------------------ the refusal

def test_a_refused_batch_is_not_counted_as_added():
    """The bug: a returned refusal used to count all its songs as matched."""
    client = _client(lambda playlistId, videoIds, **kw: REFUSED)
    m, _ = _migrator(client)
    report = m.migrate_playlist('P', _tracks(3))
    assert report['matched_tracks'] == 0
    assert [f['reason'] for f in report['failed_tracks']] == [PlaylistMigrator.REASON_ADD_REFUSED] * 3


def test_one_bad_song_no_longer_keeps_the_rest_of_the_batch_out():
    """A refused batch is retried song by song; only the refused song fails."""
    def add(playlistId, videoIds, **kw):
        if len(videoIds) > 1:
            return REFUSED                                   # whole batch refused
        return REFUSED if videoIds == ['v_Song 2'] else OK   # one song really can't go in
    client = _client(add)
    m, _ = _migrator(client)
    report = m.migrate_playlist('P', _tracks(4))
    assert report['matched_tracks'] == 3
    assert [f['spotify_track']['id'] for f in report['failed_tracks']] == ['s2']


def test_adds_never_ask_youtube_to_add_duplicates():
    """ytmusicapi's duplicates=True sets DEDUPE_OPTION_SKIP, which skips the
    duplicate CHECK and adds every song again: a top-up on a real account
    doubled a whole playlist. This test used to assert True (it encoded the
    misreading); duplicates must stay False."""
    client = _client(lambda playlistId, videoIds, **kw: OK)
    m, _ = _migrator(client)
    m.migrate_playlist('P', _tracks(2))
    for call in client.add_playlist_items.call_args_list:
        assert call.kwargs['duplicates'] is False


def test_two_tracks_matching_one_video_are_both_counted_once_it_is_in():
    def add(playlistId, videoIds, **kw):
        return REFUSED if len(videoIds) > 1 else OK
    searcher = Mock()
    searcher.search_track.return_value = [{'videoId': 'same'}]
    client = _client(add)
    m, _ = _migrator(client, searcher)
    report = m.migrate_playlist('P', _tracks(2))
    assert report['matched_tracks'] == 2
    # added once, not once per track
    singles = [c for c in client.add_playlist_items.call_args_list if c.kwargs['videoIds'] == ['same']]
    assert len(singles) == 1


def test_an_auth_failure_while_adding_one_by_one_still_pauses_the_job():
    from src.utils.errors import YouTubeAuthError

    def add(playlistId, videoIds, **kw):
        if len(videoIds) > 1:
            return REFUSED
        raise YTMusicServerError("Server returned HTTP 401: Unauthorized")
    m, _ = _migrator(_client(add))
    with pytest.raises(YouTubeAuthError):
        m.migrate_playlist('P', _tracks(2))


# ------------------------------------------------------------ search errors

def _searcher(client):
    limiter = Mock()
    limiter.check_limit.return_value = True
    return YouTubeSearcher(client, limiter)


def test_searcher_flags_a_result_that_is_really_an_error():
    yt = Mock()
    yt.search.side_effect = ConnectionError("reset")
    s = _searcher(yt)
    assert s.search_track('Song', ['A']) == []
    assert s.last_search_errored is True


def test_searcher_does_not_flag_a_real_empty_result():
    yt = Mock()
    yt.search.side_effect = [ConnectionError("reset"), []]
    s = _searcher(yt)
    with patch.object(s, '_note_search_outcome'):
        assert s.search_track('Song', ['A']) == []
    assert s.last_search_errored is False


def test_a_search_that_kept_erroring_is_not_recorded_as_not_on_youtube_music():
    yt = Mock()
    yt.search.side_effect = ConnectionError("reset")
    yt.create_playlist.return_value = 'PL1'
    m, _ = _migrator(yt, _searcher(yt))
    report = m.migrate_playlist('P', _tracks(1))
    assert report['failed_tracks'][0]['reason'] == PlaylistMigrator.REASON_SEARCH_ERROR


def test_a_real_miss_is_still_a_miss():
    yt = Mock()
    yt.search.return_value = []
    yt.create_playlist.return_value = 'PL1'
    searcher = _searcher(yt)
    with patch.object(searcher, '_note_search_outcome'):
        m, _ = _migrator(yt, searcher)
        report = m.migrate_playlist('P', _tracks(1))
    assert report['failed_tracks'][0]['reason'] == PlaylistMigrator.REASON_NO_MATCH


# ------------------------------------------------------------ what Done says

@pytest.mark.parametrize("raw,shown", [
    (PlaylistMigrator.REASON_NO_MATCH, rs.REASON_CATALOGUE),
    (PlaylistMigrator.REASON_SEARCH_ERROR, rs.REASON_NO_RESPONSE),
    (PlaylistMigrator.REASON_ADD_REFUSED, rs.REASON_REFUSED),
    (None, rs.REASON_CATALOGUE),
])
def test_done_screen_says_why_in_plain_words(raw, shown):
    assert rs.song_reason(raw) == shown


# ------------------------------------------------------------ closest candidate

def test_a_miss_records_the_closest_candidate_and_says_so(tmp_path):
    """Release test: 'Not in YouTube Music's catalogue' was shown for songs whose
    close versions the search had found. Done now shows the closest one."""
    from src.utils.cache_manager import CacheManager
    from src.matchers.track_matcher import TrackMatcher
    cache = CacheManager(db_path=str(tmp_path / 'c.db'))
    try:
        searcher = Mock()
        searcher.search_track.return_value = [
            {'videoId': 'near', 'title': 'Taray Taray Jhilmil Raat', 'resultType': 'song',
             'artists': [{'name': 'Anindya Upal'}], 'duration_seconds': 280}]
        searcher.last_search_errored = False
        m = PlaylistMigrator(_client(lambda **k: OK), searcher, TrackMatcher(75), cache, Mock())
        m.migrate_playlist('P', [{'id': 's1', 'name': 'Jhilmil Raat',
                                  'artists': ['Anindya Chatterjee'], 'duration_ms': 284000,
                                  'playlist_id': 'sp'}])
        row = cache.get_failed_tracks('sp')[0]
        assert row['reason'] == PlaylistMigrator.REASON_NO_CLOSE_MATCH
        assert row['candidate'] == {'video_id': 'near', 'title': 'Taray Taray Jhilmil Raat',
                                    'artist': 'Anindya Upal'}
        assert rs.song_reason(row['reason']) == rs.REASON_NO_CLOSE
    finally:
        cache.close()


def test_with_nothing_alike_it_is_still_not_in_the_catalogue(tmp_path):
    from src.utils.cache_manager import CacheManager
    from src.matchers.track_matcher import TrackMatcher
    cache = CacheManager(db_path=str(tmp_path / 'c.db'))
    try:
        searcher = Mock()
        searcher.search_track.return_value = [
            {'videoId': 'x', 'title': 'Completely Different', 'resultType': 'song',
             'artists': [{'name': 'Someone'}], 'duration_seconds': 100}]
        searcher.last_search_errored = False
        m = PlaylistMigrator(_client(lambda **k: OK), searcher, TrackMatcher(75), cache, Mock())
        m.migrate_playlist('P', [{'id': 's1', 'name': 'Jhilmil Raat', 'artists': ['A'],
                                  'duration_ms': 284000, 'playlist_id': 'sp'}])
        row = cache.get_failed_tracks('sp')[0]
        assert row['reason'] == PlaylistMigrator.REASON_NO_MATCH and row['candidate'] is None
    finally:
        cache.close()
