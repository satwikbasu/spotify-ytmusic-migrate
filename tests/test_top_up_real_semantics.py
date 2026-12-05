"""Top-up and resume against a fake YouTube Music that follows ytmusicapi's
real behaviour (read from ytmusicapi/mixins/playlists.py):

- add_playlist_items(duplicates=False): if any song is already in the playlist,
  YouTube refuses the WHOLE edit and ytmusicapi RETURNS (not raises) the
  response without a SUCCEEDED status.
- add_playlist_items(duplicates=True): sends DEDUPE_OPTION_SKIP, i.e. skips the
  duplicate check, and every song is added again.
- get_playlist(limit=None) lists items with videoId and setVideoId;
  remove_playlist_items needs both.

The previous top-up passed its mock-based tests yet doubled a real playlist,
because the mocks shared the misreading. These tests use the real semantics.
"""

import itertools
from unittest.mock import Mock, patch

import pytest

from src.capture.verify import verify_identity
from src.matchers.track_matcher import TrackMatcher
from src.migrators.playlist_migrator import PlaylistMigrator
from src.utils.string_utils import sanitize_for_search, strip_version_tags


class FakeYTMusic:
    def __init__(self, playlists=None):
        self._ids = itertools.count(1)
        self.playlists = {pid: [self._item(v) for v in vids]
                          for pid, vids in (playlists or {}).items()}
        self.add_calls = []

    def _item(self, vid):
        return {'videoId': vid, 'setVideoId': f'set{next(self._ids)}'}

    def songs(self, pid):
        return [i['videoId'] for i in self.playlists[pid]]

    def create_playlist(self, title, description='', privacy_status='PRIVATE'):
        pid = f'PL{len(self.playlists) + 1}'
        self.playlists[pid] = []
        return pid

    def get_playlist(self, playlistId, limit=100, **kw):
        return {'id': playlistId, 'tracks': [dict(i) for i in self.playlists[playlistId]]}

    def add_playlist_items(self, playlistId, videoIds=None, source_playlist=None, duplicates=False):
        self.add_calls.append(list(videoIds))
        have = set(self.songs(playlistId))
        if not duplicates and (have & set(videoIds) or len(set(videoIds)) < len(videoIds)):
            return {'actions': [{'confirmDialogEndpoint': {}}]}   # refused, returned
        self.playlists[playlistId] += [self._item(v) for v in videoIds]
        return {'status': 'STATUS_SUCCEEDED', 'playlistEditResults': []}

    def remove_playlist_items(self, playlistId, videos):
        gone = {v['setVideoId'] for v in videos}
        self.playlists[playlistId] = [i for i in self.playlists[playlistId]
                                      if i['setVideoId'] not in gone]
        return 'STATUS_SUCCEEDED'


@pytest.fixture(autouse=True)
def no_sleep():
    with patch('src.migrators.playlist_migrator.time.sleep'):
        yield


def _tracks(names):
    return [{'id': f's_{n}', 'name': n, 'artists': ['A'], 'duration_ms': 1} for n in names]


def _migrator(yt, video_for=lambda name: 'v_' + name):
    searcher = Mock()
    searcher.search_track.side_effect = lambda name, artists: [{'videoId': video_for(name)}]
    matcher = Mock()
    matcher.match_track.side_effect = lambda t, r: (r[0]['videoId'], 90.0)
    cache = Mock()
    cache.get_cached_match.return_value = None
    return PlaylistMigrator(yt, searcher, matcher, cache, Mock())


TOP_UP = {'youtube_playlist_ids': ['PL_OLD'], 'top_up': True}


def test_top_up_of_a_complete_playlist_adds_nothing():
    yt = FakeYTMusic({'PL_OLD': ['v_a', 'v_b', 'v_c']})
    report = _migrator(yt).migrate_playlist('P', _tracks('abc'), resume_state=dict(TOP_UP))
    assert yt.songs('PL_OLD') == ['v_a', 'v_b', 'v_c']      # not doubled (the reported bug)
    assert yt.add_calls == []
    assert report['matched_tracks'] == 3


def test_top_up_adds_only_the_missing_songs():
    yt = FakeYTMusic({'PL_OLD': ['v_a', 'v_c']})
    report = _migrator(yt).migrate_playlist('P', _tracks('abcd'), resume_state=dict(TOP_UP))
    assert yt.add_calls == [['v_b', 'v_d']]
    assert sorted(yt.songs('PL_OLD')) == ['v_a', 'v_b', 'v_c', 'v_d']
    assert report['matched_tracks'] == 4


def test_top_up_repairs_a_playlist_the_old_bug_doubled():
    yt = FakeYTMusic({'PL_OLD': ['v_a', 'v_b', 'v_a', 'v_b']})
    _migrator(yt).migrate_playlist('P', _tracks('ab'), resume_state=dict(TOP_UP))
    assert yt.songs('PL_OLD') == ['v_a', 'v_b']


def test_a_plain_resume_reads_the_playlist_but_never_removes_anything():
    yt = FakeYTMusic({'PL_OLD': ['v_a', 'v_a']})
    _migrator(yt).migrate_playlist('P', _tracks('ab'),
                                   resume_state={'youtube_playlist_ids': ['PL_OLD']})
    assert yt.songs('PL_OLD') == ['v_a', 'v_a', 'v_b']


def test_two_source_tracks_matching_one_video_add_it_once_and_both_count():
    yt = FakeYTMusic()
    report = _migrator(yt, video_for=lambda name: 'same').migrate_playlist('P', _tracks('ab'))
    assert yt.songs('PL1') == ['same']
    assert report['matched_tracks'] == 2


def test_a_fresh_migration_writes_each_song_once():
    yt = FakeYTMusic()
    report = _migrator(yt).migrate_playlist('P', _tracks('abc'))
    assert yt.songs('PL1') == ['v_a', 'v_b', 'v_c']
    assert report['matched_tracks'] == 3


# ------------------------------------------------------------ version tags

@pytest.mark.parametrize("raw,clean", [
    ("Lost In The World - Album Version (Edited)", "Lost In The World"),   # missed on a real run
    ("Brothers In Arms - Remastered 1996", "Brothers In Arms"),           # missed in the audit
    ("Brothers In Arms (Remastered 1996)", "Brothers In Arms"),
    ('Tum Ho - From "Babloo Bachelor"', "Tum Ho"),
    ("Song - 2011 Remaster", "Song"),
    ("Song - Radio Edit", "Song"),
    ("Song [Explicit]", "Song"),
    ("Song (feat. X) - Remastered", "Song (feat. X)"),
    # a different recording, or part of the real title: kept
    ("Song - Live", "Song - Live"),
    ("Song - Live at Wembley", "Song - Live at Wembley"),
    ("Song (Remix)", "Song (Remix)"),
    ("Song - Acoustic", "Song - Acoustic"),
    ("Song (Taylor's Version)", "Song (Taylor's Version)"),
    ("From Eden", "From Eden"),
    ("Edit the World", "Edit the World"),
    ("Clean Bandit Song", "Clean Bandit Song"),
])
def test_strip_version_tags(raw, clean):
    assert strip_version_tags(raw) == clean


def test_the_search_query_no_longer_carries_release_tags():
    assert sanitize_for_search("Lost In The World - Album Version (Edited)",
                               ["Kanye West", "Bon Iver"]) == "kanye west lost in the world"


def test_the_matcher_accepts_the_plain_title_for_a_tagged_spotify_name():
    spotify = {'name': 'Lost In The World - Album Version (Edited)',
               'artists': ['Kanye West', 'Bon Iver'], 'duration_ms': 257000}
    candidate = {'videoId': 'right', 'title': 'Lost In The World',
                 'artists': [{'name': 'Kanye West'}], 'duration_seconds': 257}
    video, score = TrackMatcher(threshold=75).match_track(spotify, [candidate])
    assert video == 'right' and score >= 75


def test_the_second_search_tries_the_title_alone():
    yt = FakeYTMusic()
    searcher = Mock()
    searcher.search_track.return_value = []
    searcher.last_search_errored = False
    m = PlaylistMigrator(yt, searcher, Mock(), Mock(get_cached_match=Mock(return_value=None)), Mock())
    m.migrate_playlist('P', _tracks(['x']))
    assert [c.args[1] for c in searcher.search_track.call_args_list] == [['A'], [], ['A']]


# ------------------------------------------------------------ expired session

def test_a_signed_out_account_menu_is_a_sign_out_not_a_mystery():
    """Seen on a real machine: get_account_info found no account header."""
    client = Mock()
    client.get_account_info.side_effect = KeyError(
        "Unable to find 'header' using path ['actions', 0, 'openPopupAction', 'popup', "
        "'multiPageMenuRenderer', 'header', 'activeAccountHeaderRenderer', 'accountName']")
    result = verify_identity(client, rate_limiter=Mock())
    assert result.ok is False and result.code == "signed_out"


@pytest.mark.parametrize("raw,clean", [
    ("Paranoid - 2012 - Remaster", "Paranoid"),                 # missed on a real run
    ("Song - 2015 Remastered Version", "Song"),
    ("Song - 2002 Digital Remaster", "Song"),
    ("Song - 1999 Remastered Version", "Song"),
    ("Song - 40th Anniversary Edition", "Song"),
    ("Song - Single Version", "Song"),
    ("Song - Mono / Remastered 2011", "Song"),
    # not release tags: kept
    ("Song - 1999", "Song - 1999"),
    ("Song - Live 1975", "Song - Live 1975"),
    ("1999", "1999"),
    ("Radio", "Radio"),
    ("Single Ladies", "Single Ladies"),
    ("The Edit", "The Edit"),
    ("Deluxe", "Deluxe"),
])
def test_release_tags_in_any_order(raw, clean):
    assert strip_version_tags(raw) == clean


def test_paranoid_matches_its_remaster_upload():
    """'Paranoid - 2012 - Remaster' kept '2012' after stripping and fell under
    the song title floor; Black Sabbath's catalogue copy is 'Paranoid (2009 Remaster)'."""
    sp = {'name': 'Paranoid - 2012 - Remaster', 'artists': ['Black Sabbath'], 'duration_ms': 168000}
    c = {'videoId': 'p', 'resultType': 'song', 'title': 'Paranoid (2009 Remaster)',
         'artists': [{'name': 'Black Sabbath'}], 'duration_seconds': 168}
    assert TrackMatcher(75).calculate_similarity(sp, c) >= 75
