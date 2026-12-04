"""Covers, tribute acts and fan lyric uploads are not the song.

Real matches from a release run's app.log:
  Times Like These (Foo Fighters)    -> "The Rock Heroes, A Salute to Foo Fighters" 81.6
  Here Comes The Sun (The Beatles)   -> "The Beatles Tribute Band" 97.5
  Adventure of a Lifetime (Coldplay) -> a version by "Xplay" 87.3
  the third-attempt video search accepted fan lyric uploads (MrOLMOBE, riot wav, Emisslint)
"""

import pytest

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

    def run(first_results):
        searcher = Mock()
        searcher.last_search_errored = False
        searcher.last_search_offline = False
        searcher.search_track.side_effect = [first_results, [], [{'videoId': 'x'}]]
        matcher = Mock()
        matcher.match_track.return_value = (None, 0.0)
        cache = Mock(get_cached_match=Mock(return_value=None))
        m = PlaylistMigrator(Mock(), searcher, matcher, cache, Mock())
        with patch('src.migrators.playlist_migrator.time.sleep'):
            m._process_track({'id': 's', 'name': 'N', 'artists': ['A'], 'duration_ms': 1})
        return matcher.match_track.call_args_list[-1]

    assert run([])[1].get('allow_fan_uploads') is True
    assert 'allow_fan_uploads' not in run([{'videoId': 'y'}])[1]
