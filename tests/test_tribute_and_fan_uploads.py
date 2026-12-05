"""Covers, tribute acts and fan lyric uploads are not the song.

Real matches from a release run's app.log:
  Times Like These (Foo Fighters)    -> "The Rock Heroes, A Salute to Foo Fighters" 81.6
  Here Comes The Sun (The Beatles)   -> "The Beatles Tribute Band" 97.5
  Adventure of a Lifetime (Coldplay) -> a version by "Xplay" 87.3
  the third-attempt video search accepted fan lyric uploads (MrOLMOBE, riot wav, Emisslint)
"""

import pytest
from unittest.mock import patch

from src.matchers.track_matcher import TrackMatcher

M = TrackMatcher(75)


def song(title, *artists, seconds=200):
    return {'videoId': 'v', 'resultType': 'song', 'title': title,
            'artists': [{'name': a} for a in artists], 'duration_seconds': seconds}


def video(title, channel, seconds=200):
    return {'videoId': 'v', 'resultType': 'video', 'title': title,
            'artists': [{'name': channel}], 'duration_seconds': seconds}


def sp(name, *artists, ms=200000):
    return {'name': name, 'artists': list(artists), 'duration_ms': ms}


# ------------------------------------------------------------ rejected (real cases)

@pytest.mark.parametrize("spotify,candidate", [
    (sp('Times Like These', 'Foo Fighters'),
     song('Times Like These', 'The Rock Heroes, A Salute to Foo Fighters')),
    (sp('Here Comes The Sun - Remastered 2009', 'The Beatles'),
     song('Here Comes The Sun', 'The Beatles Tribute Band')),
    (sp('Adventure of a Lifetime', 'Coldplay'),
     song('Adventure of a Lifetime', 'Xplay')),
    (sp('Learning To Fly', 'Pink Floyd'),
     video('Pink Floyd - Learning To Fly [Lyrics]', 'MrOLMOBE')),
    (sp('Iridescent', 'Linkin Park'),
     video('Linkin Park - Iridescent | Lyrics', 'riot wav')),
    (sp('All Apologies', 'Nirvana'),
     video('Nirvana - All Apologies (Unofficial Music video)', 'Emisslint')),
])
def test_real_bad_matches_are_rejected(spotify, candidate):
    assert M.calculate_similarity(spotify, candidate) == 0.0


@pytest.mark.parametrize("title,artist", [
    ('Yellow', 'Coldplay Tribute'),
    ('Yellow (Karaoke Version)', 'Coldplay'),
    ('Yellow (In the Style of Coldplay)', 'Studio Singers'),
    ('Yellow (Made Famous by Coldplay)', 'Coldplay'),
    ('Yellow (Originally Performed by Coldplay)', 'Coldplay'),
    ('Yellow (As Performed by Coldplay)', 'Coldplay'),
    ('Yellow (Cover)', 'Coldplay'),
    ('Yellow (Piano Version)', 'Coldplay'),
    ('Yellow (Lullaby Version)', 'Coldplay'),
    ('Yellow (8-Bit)', 'Coldplay'),
    ('Yellow (Instrumental Version)', 'Coldplay'),
    ('Yellow (Soundalike)', 'Coldplay'),
    ('Yellow (Re-recorded by Someone)', 'Coldplay'),
    ('Yellow', 'Rock Heroes Salute'),
    ('Yellow', 'Lullaby Baby Trio'),
])
def test_every_tribute_signal_scores_zero(title, artist):
    assert M.calculate_similarity(sp('Yellow', 'Coldplay'), song(title, artist)) == 0.0


def test_a_term_the_spotify_track_also_has_is_not_a_signal():
    assert M.calculate_similarity(sp('Tribute', 'Tenacious D'), song('Tribute', 'Tenacious D')) >= 75
    cover = sp('Hallelujah (Cover)', 'Some Singer')
    assert M.calculate_similarity(cover, song('Hallelujah (Cover)', 'Some Singer')) >= 75


def test_the_artist_must_match_one_of_spotifys_artists_not_just_contain_it():
    """token_set_ratio('the beatles tribute band', 'the beatles') is 100; the
    per-name ratio is what catches an extra word or a lookalike name."""
    assert M.calculate_similarity(sp('Song', 'The Beatles'), song('Song', 'The Beatles Band')) < 75
    assert M.calculate_similarity(sp('Adventure of a Lifetime', 'Coldplay'),
                                  song('Adventure of a Lifetime', 'Xplay')) < 75


# ------------------------------------------------------------ accepted

@pytest.mark.parametrize("spotify,candidate", [
    (sp('Times Like These', 'Foo Fighters'), song('Times Like These', 'Foo Fighters')),
    (sp('Here Comes The Sun - Remastered 2009', 'The Beatles'), song('Here Comes The Sun', 'The Beatles')),
    (sp('Adventure of a Lifetime', 'Coldplay'), song('Adventure of a Lifetime', 'Coldplay')),
    # credits as a set, either side, any order
    (sp('Power', 'Kanye West'), song('Power', 'Kanye West', 'Dwele')),
    (sp('Power', 'Kanye West', 'Dwele'), song('Power', 'Kanye West')),
    (sp('Song', 'Mark Ronson', 'Bruno Mars'), song('Song', 'Bruno Mars', 'Mark Ronson')),
    # a Bengali-script artist is not judged by the Latin-script comparison
    (sp('Amar Shonar Bangla', 'Rabindranath Tagore'),
     song('Amar Shonar Bangla', 'রবীন্দ্রনাথ ঠাকুর')),
    # official video channels: the artist, "<Artist> - Topic", "<Artist>VEVO"
    (sp('Naina', 'Pinky Maidasani'), video('Naina', 'Pinky Maidasani - Topic')),
    (sp('Naina', 'Pinky Maidasani'),
     video('Pinky Maidasani - Naina (Official Video)', 'PinkyMaidasaniVEVO')),
    (sp('Naina', 'Pinky Maidasani'), video('Naina (Official Lyrics Video)', 'Pinky Maidasani')),
])
def test_legitimate_matches_still_pass(spotify, candidate):
    assert M.calculate_similarity(spotify, candidate) >= 75


# ------------------------------------------------------------ fan uploads

def test_a_fan_lyrics_upload_needs_the_catalogue_to_have_nothing():
    spotify = sp('Learning To Fly', 'Pink Floyd')
    fan = video('Pink Floyd - Learning To Fly [Lyrics]', 'MrOLMOBE')
    assert M.calculate_similarity(spotify, fan) == 0.0
    assert M.calculate_similarity(spotify, fan, allow_fan_uploads=True) >= 75


def test_a_weak_fan_upload_is_never_allowed():
    weak = video('Learning To Fly Lyrics ft. someone', 'MrOLMOBE')
    assert M.calculate_similarity(sp('Learning To Fly', 'Pink Floyd'), weak,
                                  allow_fan_uploads=True) < 75


def test_unofficial_uploads_are_never_allowed():
    c = video('Nirvana - All Apologies (Unofficial Music video)', 'Emisslint')
    assert M.calculate_similarity(sp('All Apologies', 'Nirvana'), c, allow_fan_uploads=True) == 0.0


def test_an_official_candidate_beats_a_fan_upload():
    spotify = sp('Learning To Fly', 'Pink Floyd')
    fan = dict(video('Pink Floyd - Learning To Fly [Lyrics]', 'MrOLMOBE'), videoId='fan')
    topic = dict(video('Learning To Fly', 'Pink Floyd - Topic', 204), videoId='official')
    assert M.match_track(spotify, [fan, topic], allow_fan_uploads=True)[0] == 'official'
    assert M.match_track(spotify, [fan], allow_fan_uploads=True)[0] == 'fan'
    assert M.match_track(spotify, [fan])[0] is None


def test_the_migrator_allows_fan_uploads_only_when_the_catalogue_had_nothing():
    from unittest.mock import Mock, patch
    from src.migrators.playlist_migrator import PlaylistMigrator

    # Lead review: "the catalogue had nothing" means no result there carries
    # the song's title; 20 unrelated results don't count (see the tests below).
    def run(first_results, title_score=100):
        searcher = Mock()
        searcher.last_search_errored = False
        searcher.last_search_offline = False
        searcher.search_track.side_effect = [first_results, [], [{'videoId': 'x'}]]
        matcher = Mock()
        matcher.match_track.return_value = (None, 0.0)
        matcher.explain_candidates.return_value = [{'title_score': title_score}]
        cache = Mock(get_cached_match=Mock(return_value=None))
        m = PlaylistMigrator(Mock(), searcher, matcher, cache, Mock())
        with patch('src.migrators.playlist_migrator.time.sleep'):
            m._process_track({'id': 's', 'name': 'N', 'artists': ['A'], 'duration_ms': 1})
        return matcher.match_track.call_args_list[-1]

    assert run([])[1].get('allow_fan_uploads') is True
    assert 'allow_fan_uploads' not in run([{'videoId': 'y'}])[1]                       # title found
    assert run([{'videoId': 'y'}], title_score=30)[1].get('allow_fan_uploads') is True  # unrelated


# ---------------------------------------------------------------- lead review

def test_a_leading_the_does_not_split_one_artist():
    from src.matchers.track_matcher import TrackMatcher
    sp = {'name': 'Blinding Lights', 'artists': ['The Weeknd'], 'duration_ms': 200000}
    c = {'videoId': 'x', 'resultType': 'song', 'title': 'Blinding Lights',
         'artists': [{'name': 'Weeknd'}], 'duration_seconds': 200}
    assert TrackMatcher(75).calculate_similarity(sp, c) >= 75


def _migrator_with(results_by_attempt):
    from unittest.mock import Mock
    from src.migrators.playlist_migrator import PlaylistMigrator
    from src.matchers.track_matcher import TrackMatcher
    calls = iter(results_by_attempt)
    searcher = Mock()
    searcher.search_track.side_effect = lambda *a, **k: next(calls)
    searcher.last_search_errored = False
    searcher.last_search_offline = False
    matcher = TrackMatcher(75)
    m = PlaylistMigrator(Mock(), searcher, matcher, Mock(get_cached_match=Mock(return_value=None)), Mock())
    return m, matcher


def _song(title, artist, secs=355):
    return {'videoId': 's', 'resultType': 'song', 'title': title,
            'artists': [{'name': artist}], 'duration_seconds': secs}


FAN = {'videoId': 'fan', 'resultType': 'video',
       'title': 'Popeye (Bangladesh) - Bishonno Shundor Official Lyrics Video',
       'artists': [{'name': "Sazzadul Islam vlog's"}], 'duration_seconds': 357}
BISHONNO = {'id': 't', 'name': 'Bishonno Shundor', 'artists': ['Popeye Bangladesh'],
            'duration_ms': 355000}


def test_a_song_only_on_youtube_as_a_lyrics_video_is_still_found():
    """The catalogue returned 20 unrelated songs: that is not 'the song is in
    the catalogue', so the lyrics upload may stand in (it found this on a
    real run before the fan-upload rule)."""
    unrelated = [_song('Tikto Shotto', 'Popeye Bangladesh', 208)]
    m, _ = _migrator_with([unrelated, unrelated, [FAN]])
    video, _ = m._process_track(BISHONNO)
    assert video == 'fan'


def test_a_song_in_the_catalogue_is_never_replaced_by_a_fan_upload():
    in_catalogue = [_song('Bishonno Shundor', 'Popeye Bangladesh', 600)]   # title there, length off
    m, _ = _migrator_with([in_catalogue, in_catalogue, [FAN]])
    video, _ = m._process_track(BISHONNO)
    assert video is None


# ---------------------------------------------------------------- root cause of popular misses

def test_a_one_word_different_title_is_not_the_same_song():
    """Signed-in search offered 'I miss you, I'm sorry' (same artist, close
    length) for 'I Love You, I'm Sorry': it scored 78 and would have been added."""
    from src.matchers.track_matcher import TrackMatcher
    sp = {'name': "I Love You, I'm Sorry", 'artists': ['Gracie Abrams'], 'duration_ms': 157000}
    wrong = {'videoId': 'w', 'resultType': 'song', 'title': "I miss you, I’m sorry",
             'artists': [{'name': 'Gracie Abrams'}], 'duration_seconds': 168}
    right = {'videoId': 'r', 'resultType': 'song', 'title': "I Love You, I'm Sorry",
             'artists': [{'name': 'Gracie Abrams'}], 'duration_seconds': 158}
    m = TrackMatcher(75)
    assert m.calculate_similarity(sp, wrong) < 75
    assert m.match_track(sp, [wrong, right]) == ('r', 100.0)


def test_searches_use_the_signed_out_client_and_identity_checks_the_session():
    """Root cause: signed-in searches are personalised (the song wasn't in the
    top 20); signed out it is first. Writes and identity stay on the session."""
    from unittest.mock import Mock
    from src.searchers.youtube_searcher import YouTubeSearcher
    session, anon = Mock(), Mock()
    anon.search.return_value = [{'videoId': 'v', 'title': 'T', 'artists': []}]
    session.get_account_info.return_value = {'accountName': 'Sam'}
    s = YouTubeSearcher(session, Mock(), search_client=anon)
    with patch('src.searchers.youtube_searcher.time.sleep'):
        s.search_track('T', ['A'])
    anon.search.assert_called_once()
    session.search.assert_not_called()
    s.verify_identity()
    session.get_account_info.assert_called_once()


def test_the_engine_builds_its_searcher_signed_out(monkeypatch):
    from unittest.mock import Mock
    import src.migrators.migration_manager as mm
    anon = Mock(name="anon")
    monkeypatch.setattr(mm, "anonymous_search_client", lambda: anon)
    with patch.object(mm, 'BackgroundWorker'), patch.object(mm, 'Notifier'), \
         patch.object(mm, 'SpotifyFetcher'), patch.object(mm, 'RateLimiter'):
        m = mm.MigrationManager(Mock(), Mock(name="session"), Mock())
    assert m.youtube_searcher.search_client is anon


@pytest.mark.parametrize("artist,ok", [
    ("Pranjal", True),                         # real correct match (Pranjal Bakshi)
    ("Pranjal Bakshi", True),
    ("Bakshi", False),                         # surname only
    ("Pranjal Bakshi Tribute Band", False),    # extra words
])
def test_a_shorter_stage_name_still_counts(artist, ok):
    from src.matchers.track_matcher import TrackMatcher
    sp = {'name': 'Saptamir Bikel', 'artists': ['Pranjal Bakshi'], 'duration_ms': 216000}
    c = {'videoId': 'x', 'resultType': 'song', 'title': 'Madhurima - Saptomir Bikel',
         'artists': [{'name': artist}], 'duration_seconds': 216}
    assert (TrackMatcher(75).calculate_similarity(sp, c) >= 75) is ok


# ---------------------------------------------------------------- stale matches

def test_matches_cached_by_an_older_matcher_are_searched_again(tmp_path):
    """The cache is consulted before any search, so wrong matches made by an
    older matcher (covers, 'Shameless' for 'Timeless') would be reused forever."""
    import sqlite3
    from src.utils.cache_manager import CacheManager
    from src.matchers import track_matcher
    db = str(tmp_path / 'c.db')
    cm = CacheManager(db_path=db)
    cm.cache_match(spotify_id='timeless', youtube_id='shameless', confidence=0.8)
    cm.close()
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'matcher_version'")   # an old install
    conn.close()
    cm = CacheManager(db_path=db)
    try:
        assert cm.get_cached_match('timeless') is None
        cm.cache_match(spotify_id='timeless', youtube_id='right', confidence=1.0)
    finally:
        cm.close()
    cm = CacheManager(db_path=db)                                                    # same version: kept
    try:
        assert cm.get_cached_match('timeless')['youtube_video_id'] == 'right'
    finally:
        cm.close()
