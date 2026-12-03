"""Tracks that exist on YouTube only as an uploaded video.

A real run left 8 niche songs unmatched; 2 were the first result of a plain
YouTube search, as videos. Searches were limited to the songs catalogue, so
no retry could find them. Attempt 3 now searches videos, and the matcher reads
video titles ("Artist - Song (Official Video)") with stricter rules, because
videos also include covers, lyric reuploads and other songs from the channel.
"""

from unittest.mock import Mock, patch

import pytest

from src.matchers.track_matcher import TrackMatcher
from src.migrators.playlist_migrator import PlaylistMigrator
from src.searchers.youtube_searcher import YouTubeSearcher

SPOTIFY = {'name': 'Naina Banjare', 'artists': ['Pinky Maidasani'], 'duration_ms': 215000}


def video(title, channel, seconds=215):
    return {'videoId': 'v', 'resultType': 'video', 'title': title,
            'artists': [{'name': channel}], 'duration_seconds': seconds}


@pytest.mark.parametrize("candidate", [
    video('Pinky Maidasani - Naina Banjare (Official Video)', 'PinkyMaidasaniVEVO', 221),
    video('Naina Banjare | Pinky Maidasani', 'Pinky Maidasani'),
    video('Pinky Maidasani – Naina Banjare', 'Some Label'),
    video('Naina Banjare', 'Pinky Maidasani - Topic'),
    video('Naina Banjare (Official Music Video)', 'Pinky Maidasani'),
])
def test_the_real_upload_is_accepted(candidate):
    assert TrackMatcher(75).calculate_similarity(SPOTIFY, candidate) >= 75


@pytest.mark.parametrize("candidate", [
    video('Naina Banjare (Cover) - Some Singer', 'Some Singer', 216),             # cover
    video('Pinky Maidasani - Another Song (Official Video)', 'PinkyMaidasaniVEVO', 214),  # other song
    video('Naina Banjare (Lyrics)', 'Some Lyrics Channel'),                       # unknown uploader
    video('Pinky Maidasani - Naina Banjare (Live)', 'Pinky Maidasani', 300),       # different length
])
def test_lookalikes_are_rejected(candidate):
    assert TrackMatcher(75).calculate_similarity(SPOTIFY, candidate) < 75


def test_songs_catalogue_results_are_scored_as_before():
    song = {'videoId': 's', 'resultType': 'song', 'title': 'Naina Banjare',
            'artists': [{'name': 'Pinky Maidasani'}], 'duration_seconds': 215}
    assert TrackMatcher(75).calculate_similarity(SPOTIFY, song) == 100.0


def test_the_third_search_looks_at_videos():
    searcher = Mock()
    searcher.search_track.return_value = []
    searcher.last_search_errored = False
    m = PlaylistMigrator(Mock(create_playlist=Mock(return_value='PL1')), searcher, Mock(),
                         Mock(get_cached_match=Mock(return_value=None)), Mock())
    with patch('src.migrators.playlist_migrator.time.sleep'):
        m.migrate_playlist('P', [{'id': 's1', 'name': 'Naina Banjare',
                                  'artists': ['Pinky Maidasani'], 'duration_ms': 1}])
    calls = searcher.search_track.call_args_list
    assert [c.kwargs.get('filter_type', 'songs') for c in calls] == ['songs', 'songs', 'videos']


def test_searcher_passes_the_filter_and_tags_video_results():
    yt = Mock()
    yt.search.return_value = [{'videoId': 'v', 'title': 'T', 'artists': []}]
    limiter = Mock()
    s = YouTubeSearcher(yt, limiter)
    with patch('src.searchers.youtube_searcher.time.sleep'), \
         patch.object(s, '_note_search_outcome'):
        out = s.search_track('Naina Banjare', ['Pinky Maidasani'], filter_type='videos')
    assert yt.search.call_args.kwargs['filter'] == 'videos'
    assert out[0]['resultType'] == 'video'


# ------------------------------------------------------------ cases from a real run

BISHONNO = {'name': 'Bishonno Shundor', 'artists': ['Popeye Bangladesh'], 'duration_ms': 355000}
YE_DIL = {'name': 'Ye Dil Tum Bin Lagta Nahin',
          'artists': ['Lata Mangeshkar', 'Mohammed Rafi', 'Laxmikant–Pyarelal'],
          'duration_ms': 352000}


def test_native_script_and_unbracketed_video_words_are_ignored():
    """Missed on a real run: title_score was 65."""
    c = video('Popeye (Bangladesh) - Bishonno Shundor (বিষণ্ণ '
              'সুন্দর) Official Lyrics Video',
              "Sazzadul Islam vlog's", 357)
    assert TrackMatcher(75).calculate_similarity(BISHONNO, c) >= 75


def test_every_separator_is_split_and_credits_compare_as_a_set():
    """Missed on a real run: the artist part was 'Rafi, Lata | Izzat 1968 Songs'."""
    c = video('Yeh Dil Tum Bin Kahin Lagta Nahin | Mohammed Rafi, Lata Mangeshkar | '
              'Izzat 1968 Songs', 'Goldmines Gaane Sune Ansune', 371)
    assert TrackMatcher(75).calculate_similarity(YE_DIL, c) >= 75


@pytest.mark.parametrize("spotify,candidate", [
    (BISHONNO, video('"TIKTO SHOTTO" | Popeye Bangladesh | OFFICIAL MUSIC VIDEO', 'Fahd Kabir', 208)),
    (YE_DIL, video('Ye Dil Tum Bin | The Amruta Kolatkar Studio -  Season 1', 'amruta kolatkar', 253)),
    (YE_DIL, video('Ye dil tum bin kahi lagta nahi hum kya kare (SONU NIGAM).', 'Satish Kumar Das', 233)),
    (YE_DIL, video('Yeh Dil Tum Bin Kahin Lagta Nahin | Cover | Mohammed Rafi, Lata Mangeshkar',
                   'Some Singer', 352)),
    (YE_DIL, video('Yeh Dil Tum Bin Kahin Lagta Nahin (Karaoke) | Mohammed Rafi, Lata Mangeshkar',
                   'Karaoke Hub', 352)),
])
def test_the_other_results_of_those_searches_stay_rejected(spotify, candidate):
    assert TrackMatcher(75).calculate_similarity(spotify, candidate) < 75


def test_a_spotify_cover_can_still_match_a_cover_video():
    sp = {'name': 'Hallelujah (Cover)', 'artists': ['Some Singer'], 'duration_ms': 240000}
    c = video('Some Singer - Hallelujah (Cover)', 'Some Singer', 240)
    assert TrackMatcher(75).calculate_similarity(sp, c) >= 75
