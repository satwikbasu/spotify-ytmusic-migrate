"""Matching cases from release run 5 and the owner's library (real data)."""

import pytest

from src.matchers.track_matcher import TrackMatcher
from src.utils.string_utils import strip_version_tags


def song(title, artists, secs, album=None, rt='song', vt=None):
    d = {'videoId': 'x', 'resultType': rt, 'title': title,
         'artists': [{'name': a} for a in artists], 'duration_seconds': secs}
    if album:
        d['album'] = {'name': album}
    if vt:
        d['videoType'] = vt
    return d


def sp(name, artists, secs, album=''):
    return {'name': name, 'artists': artists, 'duration_ms': secs * 1000, 'album': album}


@pytest.mark.parametrize("track,candidate", [
    # credits glued by a comma without a space ('Dum-A-Dum' was missed)
    (sp('Dum-A-Dum', ['Tapas Relia', 'Chet Dixon', 'Devu Khan Manganiyar'], 281),
     song('Dum-A-Dum', ['Chet Dixon,Devu Khan Manganiyar'], 281)),
    # a take number is a release tag ('Gaarva - Version 1' is 'Gaarva')
    (sp('Gaarva - Version 1', ['Milind Ingle'], 279), song('Gaarva', ['Milind Ingle'], 279)),
    # an honorific doesn't make another artist (studio track lost to a live video)
    (sp('Aaoge Jab Tum', ['Rashid Khan'], 356),
     song('Aaoge Jab Tum (From "Jab We Met")', ['Ustad Rashid Khan'], 356)),
    # same recording, titled differently, same album ('Sajna Barse' is 'Sajnaa')
    (sp('Sajna Barse', ['Rashid Khan', 'Arpita Chatterjee', 'Jeet Gannguli'], 264, 'Bapi Bari Jaa'),
     song('Sajnaa', ['Ustad Rashid Khan, Arpita Chatterjee'], 265,
          'Bapi Bari Jaa (Original Motion Picture Soundtrack)')),
])
def test_real_songs_that_were_missed_now_match(track, candidate):
    assert TrackMatcher(75).calculate_similarity(track, candidate) >= 75


@pytest.mark.parametrize("track,candidate", [
    # one word different, same artist and length
    (sp("I Love You, I'm Sorry", ['Gracie Abrams'], 157, 'Good Riddance'),
     song("I miss you, I'm sorry", ['Gracie Abrams'], 158, 'Good Riddance')),
    # same artist, same length, shares a word, other album
    (sp('Blue', ['Whirr'], 210, 'Pipe Dreams'), song('Blue Moon', ['Whirr'], 210, 'Distressor')),
    # the different-title rule needs the album on both sides
    (sp('Sajna Barse', ['Rashid Khan', 'Arpita Chatterjee'], 264),
     song('Sajnaa', ['Ustad Rashid Khan, Arpita Chatterjee'], 265, 'Bapi Bari Jaa')),
    # same artist, same length, a different song
    (sp('Sajna Barse', ['Rashid Khan'], 264, 'Bapi Bari Jaa'),
     song('Yaad Piya Ki Aaye', ['Ustad Rashid Khan'], 265, 'Bapi Bari Jaa')),
])
def test_traps_stay_rejected(track, candidate):
    assert TrackMatcher(75).calculate_similarity(track, candidate) < 75


def test_a_user_upload_is_a_fan_upload_even_without_lyrics_in_its_title():
    """Whirr 'Leave' went to 'Whirr - Leave' by 'Lover Skulls Music Archive'
    (MUSIC_VIDEO_TYPE_UGC) although the official song exists."""
    m = TrackMatcher(75)
    t = sp('Leave', ['Whirr'], 253)
    fan = song('Whirr - Leave', ['Lover Skulls Music Archive'], 254, rt='video',
               vt='MUSIC_VIDEO_TYPE_UGC')
    assert m._is_fan_upload(m.normalize_track_data(t, 'spotify'), fan) is True
    assert m.calculate_similarity(t, fan) < 75                       # not by default
    official = song('Leave', ['Whirr'], 254, rt='video', vt='MUSIC_VIDEO_TYPE_OMV')
    assert m._is_fan_upload(m.normalize_track_data(t, 'spotify'), official) is False


@pytest.mark.parametrize("raw,clean", [
    ("Gaarva - Version 1", "Gaarva"), ("Song (Version 2)", "Song"),
    ("Song - Version", "Song - Version"), ("Version 2", "Version 2"),
])
def test_numbered_versions(raw, clean):
    assert strip_version_tags(raw) == clean
