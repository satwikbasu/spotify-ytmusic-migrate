"""Track matching module for Spotify to YouTube Music migration.

This module implements fuzzy matching algorithms to find the best YouTube Music
track match for a given Spotify track, using weighted similarity scores for
title, artist, album, and duration validation.
"""

import re
from typing import List, Optional, Tuple, Dict, Any
from rapidfuzz import fuzz

from src.utils.string_utils import (
    normalize_string,
    sanitize_for_search,
    extract_featured_artists,
    remove_noise_words,
    strip_version_tags
)


# Bump whenever matching changes what counts as the same song. Matches cached
# by an older version are thrown away (CacheManager), because the cache is
# consulted before any search: a release run found earlier versions had
# matched covers ('The Rock Heroes'), fan uploads and even a different song
# ('Shameless' for 'Timeless'), and those would otherwise be reused forever.
MATCHER_VERSION = 3


class TrackMatcher:
    """Matches Spotify tracks to YouTube Music tracks using fuzzy matching.
    
    Implements a weighted scoring algorithm that considers:
    - Title similarity (60% weight)
    - Artist similarity (30% weight)
    - Album similarity (5% weight)
    - Duration validation (5% weight + bonus multiplier)
    
    Attributes:
        threshold: Minimum confidence score (0-100) required for a match.
                  Recommended range: 60-85 (higher = stricter matching)
    """
    
    # Scoring weights
    TITLE_WEIGHT = 0.60
    ARTIST_WEIGHT = 0.30
    ALBUM_WEIGHT = 0.05
    DURATION_WEIGHT = 0.05
    
    # Duration thresholds (in seconds)
    DURATION_EXCELLENT = 2    # <= 2s diff: 1.3x multiplier
    DURATION_GOOD = 5         # <= 5s diff: 1.15x multiplier
    DURATION_ACCEPTABLE = 10  # <= 10s diff: 1.05x multiplier
    DURATION_REJECT = 30      # > 30s diff: auto-reject
    # Video results (searched last) must match title and artist each on their own.
    VIDEO_MIN_TITLE = 85
    VIDEO_MIN_ARTIST = 70
    # Song results: a clearly different artist is a cover, even with the same
    # title and length (a release test matched 'Flashing Lights' to another band).
    SONG_MIN_ARTIST = 40
    # Song results: the title must match strongly on its own. 'I miss you, I'm
    # sorry' (77) passed for 'I love you, I'm sorry' on artist + length.
    SONG_MIN_TITLE = 85
    # Song results: the candidate's artist must match one of Spotify's artists
    # (ratio, so an extra word like "Tribute Band" or a near name like "Xplay"
    # vs "Coldplay" fails). Credits as a set still pass: "Kanye West, Dwele".
    SONG_MIN_ARTIST_RATIO = 85
    # A lyrics upload by someone else is accepted only on a strong match, and
    # only when the songs catalogue had nothing (see match_track).
    FAN_UPLOAD_MIN = 90
    
    def __init__(self, threshold: int = 75):
        """Initialize the track matcher.
        
        Args:
            threshold: Minimum confidence score (0-100) for a valid match.
                      Default 75 provides balanced precision/recall.
                      - 60-70: More matches, lower precision
                      - 75-80: Balanced (recommended)
                      - 85-95: Fewer matches, higher precision
        
        Raises:
            ValueError: If threshold is not between 0 and 100.
        """
        if not 0 <= threshold <= 100:
            raise ValueError(f"Threshold must be between 0 and 100, got {threshold}")
        
        self.threshold = threshold
    
    def calculate_similarity(
        self,
        spotify_track: Dict[str, Any],
        youtube_track: Dict[str, Any],
        allow_fan_uploads: bool = False
    ) -> float:
        """Calculate similarity score between Spotify and YouTube tracks.
        
        Implements weighted scoring algorithm:
        1. Normalize track data from both sources
        2. Calculate title similarity (60% weight) using token_sort_ratio
        3. Calculate artist similarity (30% weight) using ratio
        4. Calculate album similarity (5% weight) if available
        5. Calculate duration bonus (5% weight) and multiplier
        6. Combine scores with duration multiplier
        7. Cap final score at 100
        
        Args:
            spotify_track: Spotify track dict with keys:
                - name: Track name (str)
                - artists: List of artist names (List[str])
                - album: Album name (str)
                - duration_ms: Duration in milliseconds (int)
            youtube_track: YouTube Music track dict with keys:
                - videoId: YouTube video ID (str)
                - title: Video title (str)
                - artists: List of artist dicts with 'name' key (List[dict])
                - album: Optional dict with 'name' key (dict or None)
                - duration_seconds: Optional duration in seconds (int or None)
        
        Returns:
            Similarity score from 0.0 to 100.0. Returns 0.0 if duration
            difference exceeds DURATION_REJECT threshold.
        
        Example:
            >>> matcher = TrackMatcher(threshold=75)
            >>> spotify = {
            ...     'name': 'Blinding Lights',
            ...     'artists': ['The Weeknd'],
            ...     'album': 'After Hours',
            ...     'duration_ms': 200040
            ... }
            >>> youtube = {
            ...     'videoId': 'abc123',
            ...     'title': 'The Weeknd - Blinding Lights',
            ...     'artists': [{'name': 'The Weeknd'}],
            ...     'album': {'name': 'After Hours'},
            ...     'duration_seconds': 200
            ... }
            >>> score = matcher.calculate_similarity(spotify, youtube)
            >>> score > 90  # Should be very high match
            True
        """
        return self._score_parts(spotify_track, youtube_track, allow_fan_uploads)['score']
    
    def _score_parts(
        self,
        spotify_track: Dict[str, Any],
        youtube_track: Dict[str, Any],
        allow_fan_uploads: bool = False
    ) -> Dict[str, Any]:
        """Score one candidate and keep the sub-scores (title, artist,
        duration difference in seconds or None) so a miss can be explained."""
        # Normalize track data
        norm_spotify = self.normalize_track_data(spotify_track, "spotify")
        norm_youtube = self.normalize_track_data(youtube_track, "youtube")
        
        # 1. Title similarity (60% weight) - token_sort_ratio handles word order
        title_score = fuzz.token_sort_ratio(
            norm_spotify['title'],
            norm_youtube['title']
        )
        
        # 2. Artist similarity (30% weight) - compare primary artist
        # Join all artists for comprehensive comparison
        spotify_artists = ' '.join(norm_spotify['artists'])
        youtube_artists = ' '.join(norm_youtube['artists'])
        artist_score = fuzz.ratio(spotify_artists, youtube_artists)
        
        # Tribute acts, karaoke and cover versions are never the song.
        if self._is_impersonator(spotify_track, youtube_track):
            return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                    'duration_diff': None}

        # 3. Album similarity (5% weight) - only if both have albums
        album_score = 0.0
        if norm_spotify['album'] and norm_youtube['album']:
            album_score = fuzz.ratio(
                norm_spotify['album'],
                norm_youtube['album']
            )
        
        # 4. Duration validation and scoring (5% weight + multiplier)
        duration_diff = None
        duration_multiplier = 1.0
        duration_bonus = 0.0
        
        spotify_duration_sec = norm_spotify['duration_ms'] / 1000
        youtube_duration_sec = norm_youtube.get('duration_seconds', 0)
        
        if youtube_duration_sec > 0:
            duration_diff = abs(spotify_duration_sec - youtube_duration_sec)
            
            # Auto-reject if duration difference too large
            if duration_diff > self.DURATION_REJECT:
                return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                        'duration_diff': duration_diff}
            
            # Calculate duration bonus and multiplier based on accuracy
            if duration_diff <= self.DURATION_EXCELLENT:
                duration_multiplier = 1.3  # 30% bonus for near-perfect match
                duration_bonus = 100.0
            elif duration_diff <= self.DURATION_GOOD:
                duration_multiplier = 1.15  # 15% bonus for good match
                duration_bonus = 80.0
            elif duration_diff <= self.DURATION_ACCEPTABLE:
                duration_multiplier = 1.05  # 5% bonus for acceptable match
                duration_bonus = 60.0
            else:
                # No multiplier, but give partial credit
                duration_bonus = 40.0
        
        # Video results: the artist is usually in the title ("Artist - Song
        # (Official Video)") and the "artist" is the uploading channel
        # ("ArtistVEVO", "Artist - Topic"). Score the best consistent reading.
        if self._is_video(youtube_track):
            title_score, artist_score = self._video_scores(
                norm_spotify, youtube_track, title_score, artist_score)
            if self._is_fan_upload(norm_spotify, youtube_track) and not (
                    allow_fan_uploads
                    and title_score >= self.FAN_UPLOAD_MIN
                    and artist_score >= self.FAN_UPLOAD_MIN):
                return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                        'duration_diff': duration_diff}
            # Videos include covers, reuploads and other songs from the same
            # channel; a strong artist plus exact duration must not carry a
            # weak title (or the reverse). Each has to match on its own.
            if title_score < self.VIDEO_MIN_TITLE or artist_score < self.VIDEO_MIN_ARTIST:
                return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                        'duration_diff': duration_diff}
        elif self._same_recording(norm_spotify, norm_youtube, duration_diff):
            # Same artists, same length to the second, near-identical first
            # word: the catalogue just titles it differently ('Sajna Barse' is
            # 'Sajnaa' on YouTube Music). Judged as a match on title.
            title_score = max(title_score, self.SONG_MIN_TITLE)
            artist_score = max(artist_score, 90.0)
        elif title_score < self.SONG_MIN_TITLE and \
                self._title_without_artist(norm_spotify, youtube_track) < self.SONG_MIN_TITLE:
            return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                    'duration_diff': duration_diff}
        elif youtube_artists and re.search(r"[a-z]", youtube_artists):
            # Credits compare as a set ('Kanye West' vs 'Kanye West, Bon Iver').
            # Artists listed only in another script can't be judged this way.
            credit = max(artist_score, fuzz.token_set_ratio(spotify_artists, youtube_artists))
            if credit < self.SONG_MIN_ARTIST or not self._artist_listed(
                    norm_spotify['artists'], norm_youtube['artists']):
                return {'score': 0.0, 'title': title_score, 'artist': artist_score,
                        'duration_diff': duration_diff}

        # 5. Combine weighted scores
        combined_score = (
            title_score * self.TITLE_WEIGHT +
            artist_score * self.ARTIST_WEIGHT +
            album_score * self.ALBUM_WEIGHT +
            duration_bonus * self.DURATION_WEIGHT
        ) * duration_multiplier
        
        return {'score': min(combined_score, 100.0), 'title': title_score,
                'artist': artist_score, 'duration_diff': duration_diff}

    # A tribute act, karaoke or cover version. Word-boundary match on the
    # candidate's title and artist names; a term the Spotify title or artist
    # also contains (a song really called "Tribute") does not count.
    _IMPERSONATOR = re.compile(
        r"\b(?:tribute|salute\s+to|in\s+the\s+style\s+of|made\s+famous|originally\s+performed"
        r"|as\s+performed\s+by|karaoke|covers?|rendition|sound[\s-]?alikes?|re-?recorded\s+by"
        r"|piano\s+version|lullab(?:y|ies)|8[\s-]?bit|instrumental\s+version)\b",
        re.IGNORECASE)
    _HEROES_SALUTE = re.compile(r"(?=.*\bheroes\b)(?=.*\bsalute\b)", re.IGNORECASE | re.DOTALL)
    # A lyrics upload: only trusted from the artist's own channel.
    _LYRICS_UPLOAD = re.compile(r"\b(?:lyrics?|lyrical|lyric\s+video)\b", re.IGNORECASE)

    @classmethod
    def _impersonator_terms(cls, *texts: str) -> set:
        found = set()
        for text in texts:
            text = text or ''
            found.update(re.sub(r"[\s-]+", " ", m.group(0).lower())
                         for m in cls._IMPERSONATOR.finditer(text))
            if cls._HEROES_SALUTE.search(text):
                found.add('heroes salute')
        return found

    def _is_impersonator(self, spotify_track: Dict[str, Any], youtube_track: Dict[str, Any]) -> bool:
        """True when the candidate's title or artist signals a tribute / cover
        act that the Spotify track itself does not."""
        candidate_names = [a.get('name', '') for a in youtube_track.get('artists') or []
                           if isinstance(a, dict)]
        found = self._impersonator_terms(youtube_track.get('title', ''), *candidate_names)
        if not found:
            return False
        own = self._impersonator_terms(spotify_track.get('name', ''),
                                       *[str(a) for a in spotify_track.get('artists') or []])
        return bool(found - own)

    _HONORIFICS = {"the", "ustad", "ustaad", "pandit", "pt", "shri", "sri", "smt", "dr", "sir"}

    def _same_recording(self, norm_spotify: Dict[str, Any], norm_youtube: Dict[str, Any],
                        duration_diff: Optional[float]) -> bool:
        """A catalogue song that is clearly the same recording under another
        title ('Sajna Barse' is 'Sajnaa'): within 2 s, every credited artist
        is one of Spotify's, and every word of the shorter title closely
        matches a word of the longer one (with at least one real word, so
        'I miss you, I'm sorry' is never 'I love you, I'm sorry')."""
        if duration_diff is None or duration_diff > 2:
            return False
        # Same album as well ('Bapi Bari Jaa' for 'Sajnaa'): a different song
        # by the same artist, of the same length, is far less likely on it.
        if not norm_spotify.get('album') or not norm_youtube.get('album') or \
                fuzz.token_set_ratio(norm_spotify['album'], norm_youtube['album']) < 80:
            return False
        a, b = norm_spotify['title'].split(), norm_youtube['title'].split()
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        if not short or not any(len(w) >= 4 for w in short):
            return False
        if not all(any(fuzz.ratio(w, x) >= 85 for x in long_) for w in short):
            return False
        names = [n for n in norm_youtube['artists'] if n]
        # the separate names, not the joined credit they came from
        singles = [n for n in names if not any(o != n and o in n for o in names)]
        return bool(singles) and all(self._artist_listed(norm_spotify['artists'], [n]) for n in singles)

    def _artist_listed(self, spotify_artists: List[str], candidate_artists: List[str]) -> bool:
        """Some candidate artist is (nearly) one of Spotify's artists. Compared
        name by name with fuzz.ratio, so credits in any order or number pass,
        but an extra word ("... tribute band") or a lookalike name ("xplay"
        for "coldplay") does not."""
        names = []
        for name in candidate_artists:
            names.append(name)
            names.extend(part.strip() for part in name.split(',') if part.strip())
        def bare(name: str) -> str:
            # "the weeknd" is "weeknd"; "ustad rashid khan" is "rashid khan"
            # (the studio 'Aaoge Jab Tum' lost to a live video over this).
            words = name.split()
            while words and words[0] in self._HONORIFICS:
                words = words[1:]
            return " ".join(words) or name

        def short_form(sp: str, c: str) -> bool:
            # The same person under a shorter name: "pranjal" for "pranjal
            # bakshi" (a real, correct match the strict rule lost). The
            # candidate must start the Spotify name, so "the beatles tribute
            # band" (extra words) and "michael" for "george michael" fail.
            sp_t, c_t = bare(sp).split(), bare(c).split()
            return bool(c_t) and len(c_t) < len(sp_t) and sp_t[:len(c_t)] == c_t \
                and len(c_t[0]) >= 4

        return any(fuzz.ratio(bare(sp), bare(c)) >= self.SONG_MIN_ARTIST_RATIO or short_form(sp, c)
                   for sp in spotify_artists for c in names)

    def _is_official_channel(self, norm_spotify: Dict[str, Any], youtube_track: Dict[str, Any]) -> bool:
        """The video's uploader is the artist: the name, "<Artist> - Topic" or "<Artist>VEVO"."""
        for a in youtube_track.get('artists') or []:
            name = normalize_string(self._CHANNEL_NOISE.sub('', a.get('name', '') if isinstance(a, dict) else ''))
            if name and any(fuzz.ratio(sp, name) >= self.SONG_MIN_ARTIST_RATIO
                            for sp in norm_spotify['artists']):
                return True
        return False

    def _is_fan_upload(self, norm_spotify: Dict[str, Any], youtube_track: Dict[str, Any]) -> bool:
        """An upload by someone other than the artist: YouTube marks user
        uploads MUSIC_VIDEO_TYPE_UGC (a fan copy of Whirr's 'Leave' was taken
        although the official song exists; it had no 'lyrics' in its title),
        and lyrics uploads by a channel that is not the artist's."""
        title = youtube_track.get('title', '') or ''
        if youtube_track.get('videoType') == 'MUSIC_VIDEO_TYPE_UGC':
            return not self._is_official_channel(norm_spotify, youtube_track)
        if not self._LYRICS_UPLOAD.search(title):
            return False
        if self._LYRICS_UPLOAD.search(norm_spotify.get('raw_title', '') or ''):
            return False
        return not self._is_official_channel(norm_spotify, youtube_track)

    _VIDEO_NOISE = re.compile(
        r"[\(\[][^\)\]]*\b(?:official|lyrics?|visuali[sz]er|audio|video|hd|hq|4k|mv)\b[^\)\]]*[\)\]]",
        re.IGNORECASE)
    # "Artist - Song", "Song | Artist", "Artist – Song", "Artist — Song"
    # Pipes and the Indic danda split however they are spaced ("Season 7| Chaap
    # Tilak| Abida Parveen" missed a real match); dashes need spaces around
    # them, since they also appear inside names.
    _VIDEO_SEPARATOR = re.compile(r"\s*[|\u0964]\s*|\s+[-\u2013\u2014]\s+")
    _CHANNEL_NOISE = re.compile(r"\s*(?:-\s*topic|vevo|official|music|tv|records)\s*$", re.IGNORECASE)

    def _title_without_artist(self, norm_spotify: Dict[str, Any], youtube_track: Dict[str, Any]) -> float:
        """Title similarity once the Spotify artist's name, video words and
        separators are taken out ('Adele - Someone Like You (Official Video)'
        is the title 'Someone Like You'). Used only by the song title floor."""
        raw = self._VIDEO_NOISE.sub('', youtube_track.get('title', '') or '')
        raw = strip_version_tags(remove_noise_words(raw))
        best = 0.0
        for part in [raw] + self._VIDEO_SEPARATOR.split(raw):
            text = normalize_string(extract_featured_artists(part)[0])
            for artist in norm_spotify['artists']:
                if artist:
                    text = re.sub(rf"\b{re.escape(artist)}\b", " ", text)
            text = re.sub(r"\b(?:feat|ft|featuring)\b", " ", text)
            text = " ".join(text.split())
            if text:
                best = max(best, fuzz.token_sort_ratio(norm_spotify['title'], text))
        return best

    @staticmethod
    def _is_video(youtube_track: Dict[str, Any]) -> bool:
        return str(youtube_track.get('resultType', '')).lower() == 'video'

    # Bracketed text with no Latin letters: a transliteration ("(বিষণ্ণ সুন্দর)").
    _NON_LATIN_GROUP = re.compile(r"[\(\[][^\)\]A-Za-z]*[\)\]]")
    # Trailing "Official Lyrics Video", "Full Audio Song", "Music Video", ...
    _TRAILING_VIDEO_WORDS = re.compile(
        r"(?:\s+(?:official|lyrics?|lyrical|music|full|video|audio|song|visuali[sz]er|hd|4k|mv))+\s*$",
        re.IGNORECASE)
    # A video that is not the original recording, unless Spotify's title says so too.
    _NOT_ORIGINAL = re.compile(
        r"\b(?:cover|karaoke|instrumental|unofficial|reaction|nightcore|slowed|reverb|8d|sped\s*up|tutorial|lesson)\b",
        re.IGNORECASE)

    def _video_segment(self, text: str) -> str:
        text = self._NON_LATIN_GROUP.sub(' ', text)
        stripped = self._TRAILING_VIDEO_WORDS.sub('', text).strip()
        return stripped or text.strip()

    def _video_scores(self, norm_spotify: Dict[str, Any], youtube_track: Dict[str, Any],
                      title_score: float, artist_score: float) -> Tuple[float, float]:
        """Best (title, artist) pair for a video result; never worse than the
        plain reading. Pairs are kept together so a title from one reading is
        never combined with an artist from another. Titles like
        "Song | Artist A, Artist B | Film 1968 Songs" are split on every
        separator and each part is tried as the title, the others (and the
        channel) as the artist."""
        sp_title = norm_spotify['title']
        sp_artists = ' '.join(norm_spotify['artists'])
        sp_primary = norm_spotify['artists'][0] if norm_spotify['artists'] else ''

        def artist_vs(name: str) -> float:
            name = normalize_string(name)
            if not name:
                return 0.0
            # Credits are listed in any order and often partly: compare names as a set.
            return max(fuzz.token_set_ratio(sp_artists, name), fuzz.ratio(sp_primary, name))

        original = youtube_track.get('title', '') or ''
        if self._NOT_ORIGINAL.search(original) and not self._NOT_ORIGINAL.search(
                norm_spotify.get('raw_title', '') or sp_title):
            return 0.0, 0.0

        raw = self._VIDEO_NOISE.sub('', original)
        raw = strip_version_tags(remove_noise_words(raw)).strip()
        channels = [a.get('name', '') for a in youtube_track.get('artists') or []
                    if isinstance(a, dict)]
        channel = max((artist_vs(self._CHANNEL_NOISE.sub('', c)) for c in channels), default=0.0)

        def title_vs(text: str) -> float:
            song, _ = extract_featured_artists(self._video_segment(text))
            return fuzz.token_sort_ratio(sp_title, normalize_string(strip_version_tags(song)))

        pairs = [(title_score, artist_score), (title_vs(raw), channel)]
        segments = [seg.strip() for seg in self._VIDEO_SEPARATOR.split(raw) if seg.strip()]
        if len(segments) > 1:
            for i, seg in enumerate(segments):
                others = [artist_vs(self._video_segment(o)) for k, o in enumerate(segments) if k != i]
                pairs.append((title_vs(seg), max(others + [channel])))
        return max(pairs, key=lambda p: p[0] * self.TITLE_WEIGHT + p[1] * self.ARTIST_WEIGHT)

    def explain_candidates(
        self,
        spotify_track: Dict[str, Any],
        youtube_results: List[Dict[str, Any]],
        top: int = 3
    ) -> List[Dict[str, Any]]:
        """Best ``top`` candidates with their sub-scores, for logging a miss.

        Uses the same scoring as match_track, so what is logged is exactly what
        was compared. Each row: video_id, title, artist, duration_seconds,
        score, title_score, artist_score, duration_diff (seconds, None when the
        candidate has no duration).
        """
        rows = []
        for yt in youtube_results or []:
            parts = self._score_parts(spotify_track, yt)
            rows.append({
                'video_id': yt.get('videoId'),
                'title': yt.get('title'),
                'artist': ', '.join(a.get('name', '') for a in (yt.get('artists') or [])
                                    if isinstance(a, dict)),
                'duration_seconds': yt.get('duration_seconds'),
                'score': parts['score'],
                'title_score': parts['title'],
                'artist_score': parts['artist'],
                'duration_diff': parts['duration_diff'],
            })
        rows.sort(key=lambda r: r['score'], reverse=True)
        return rows[:top]

    def match_track(
        self,
        spotify_track: Dict[str, Any],
        youtube_results: List[Dict[str, Any]],
        allow_fan_uploads: bool = False
    ) -> Tuple[Optional[str], float]:
        """Find the best matching YouTube track for a Spotify track.
        
        Iterates through all YouTube search results, calculates similarity
        scores, and returns the best match that exceeds the threshold.
        
        Args:
            spotify_track: Spotify track dict (see calculate_similarity for format)
            youtube_results: List of YouTube Music track dicts from search results
        
        Returns:
            Tuple of (video_id, confidence_score):
            - If match found: (video_id: str, score: float)
            - If no match: (None, 0.0)
        
        Example:
            >>> matcher = TrackMatcher(threshold=75)
            >>> spotify_track = {
            ...     'name': 'Shape of You',
            ...     'artists': ['Ed Sheeran'],
            ...     'album': '÷',
            ...     'duration_ms': 233713
            ... }
            >>> youtube_results = [
            ...     {
            ...         'videoId': 'JGwWNGJdvx8',
            ...         'title': 'Ed Sheeran - Shape of You',
            ...         'artists': [{'name': 'Ed Sheeran'}],
            ...         'duration_seconds': 234
            ...     },
            ...     {
            ...         'videoId': 'xyz456',
            ...         'title': 'Shape of You Cover',
            ...         'artists': [{'name': 'Random Artist'}],
            ...         'duration_seconds': 210
            ...     }
            ... ]
            >>> video_id, score = matcher.match_track(spotify_track, youtube_results)
            >>> video_id
            'JGwWNGJdvx8'
            >>> score > 90
            True
        """
        if not youtube_results:
            return None, 0.0
        
        # An official source (a songs-catalogue result, or a video from the
        # artist's own channel) beats a fan upload that scores a little higher.
        norm_spotify = self.normalize_track_data(spotify_track, "spotify")
        best = {True: (None, 0.0), False: (None, 0.0)}
        for youtube_track in youtube_results:
            score = self._score_parts(spotify_track, youtube_track, allow_fan_uploads)['score']
            official = (not self._is_video(youtube_track)
                        or self._is_official_channel(norm_spotify, youtube_track))
            if score > best[official][1]:
                best[official] = (youtube_track.get('videoId'), score)

        # Return match only if it exceeds threshold
        for official in (True, False):
            video_id, score = best[official]
            if score >= self.threshold:
                return video_id, score
        return None, 0.0
    
    def normalize_track_data(
        self,
        track: Dict[str, Any],
        source: str
    ) -> Dict[str, Any]:
        """Normalize track data for consistent comparison.
        
        Applies string normalization (lowercase, accent removal, etc.) to
        track metadata from either Spotify or YouTube Music sources.
        
        Args:
            track: Track dict from Spotify or YouTube Music
            source: Either "spotify" or "youtube" to indicate data format
        
        Returns:
            Normalized track dict with keys:
            - title: Normalized track name (str)
            - artists: List of normalized artist names (List[str])
            - album: Normalized album name or empty string (str)
            - duration_ms: Duration in milliseconds (int)
            - duration_seconds: Duration in seconds (int, YouTube only)
        
        Raises:
            ValueError: If source is not "spotify" or "youtube"
        
        Example:
            >>> matcher = TrackMatcher()
            >>> spotify_track = {
            ...     'name': 'Café Society',
            ...     'artists': ['José González'],
            ...     'album': 'Veneer',
            ...     'duration_ms': 240000
            ... }
            >>> normalized = matcher.normalize_track_data(spotify_track, 'spotify')
            >>> normalized['title']
            'cafe society'
            >>> normalized['artists']
            ['jose gonzalez']
        """
        if source not in ("spotify", "youtube"):
            raise ValueError(f"Source must be 'spotify' or 'youtube', got '{source}'")
        
        normalized = {}
        
        if source == "spotify":
            # Extract and normalize Spotify track data
            track_name = track.get('name', '')
            
            # Extract featured artists from track name
            # Release tags (Remastered 1996, Album Version (Edited)) say nothing
            # about which song it is; compare titles without them.
            clean_name, featured = extract_featured_artists(strip_version_tags(track_name))
            
            # Normalize track title
            normalized['title'] = normalize_string(clean_name)
            normalized['raw_title'] = track_name  # for 'cover'/'karaoke' checks on videos
            
            # Normalize artist names (combine main + featured)
            artists = track.get('artists', [])
            all_artists = list(artists) + featured
            normalized['artists'] = [
                normalize_string(artist) for artist in all_artists if artist
            ]
            
            # Normalize album name
            album = track.get('album', '')
            normalized['album'] = normalize_string(album) if album else ''
            
            # Duration (keep original ms)
            normalized['duration_ms'] = track.get('duration_ms', 0)
        
        else:  # source == "youtube"
            # Extract and normalize YouTube Music track data
            title = track.get('title', '')
            
            # Extract featured artists from title
            clean_title, featured = extract_featured_artists(strip_version_tags(title))
            
            # Normalize title
            normalized['title'] = normalize_string(clean_title)
            
            # Normalize artist names from YouTube format
            artists_data = track.get('artists', [])
            artist_names = [
                artist.get('name', '') for artist in artists_data
                if isinstance(artist, dict)
            ]
            # "Chet Dixon,Devu Khan Manganiyar" is two artists: split before
            # normalising, which drops the comma and glued them into one name
            # ('Dum-A-Dum' was missed). The full credit is kept too.
            split_names = []
            for name in artist_names:
                parts = [p.strip() for p in re.split(r"\s*[,&]\s*", name) if p.strip()]
                split_names.extend(parts if len(parts) > 1 else [])
            all_artists = artist_names + split_names + featured
            normalized['artists'] = [
                normalize_string(artist) for artist in all_artists if artist
            ]
            
            # Normalize album name (YouTube albums are optional dicts)
            album_data = track.get('album')
            if album_data and isinstance(album_data, dict):
                album_name = album_data.get('name', '')
                normalized['album'] = normalize_string(album_name) if album_name else ''
            else:
                normalized['album'] = ''
            
            # Duration (convert to ms for consistency, keep seconds for calculation)
            duration_sec = track.get('duration_seconds', 0)
            normalized['duration_seconds'] = duration_sec
            normalized['duration_ms'] = duration_sec * 1000
        
        return normalized
