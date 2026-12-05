"""Spotify Data Fetcher Module.

This module provides functionality to fetch playlists and tracks from Spotify API
with proper pagination, rate limiting, and metadata extraction.
"""

import time
import re
import logging
from typing import List, Dict, Any, Optional

import spotipy
from spotipy.exceptions import SpotifyException

from ..utils.rate_limiter import RateLimiter
from ..utils.cache_manager import CacheManager


# Configure logging
logger = logging.getLogger(__name__)


class SpotifyFetcher:
    """Fetch playlists and tracks from Spotify API.
    
    This class handles fetching user playlists and their tracks from Spotify,
    with proper pagination, rate limiting, metadata extraction, and error handling.
    
    Features:
    - Fetches ALL of the user's playlists (public, private and collaborative)
      with pagination -- "Select All" must mean the whole library
    - Surfaces the user's saved tracks as a synthetic "Liked Songs" playlist
    - Fetches all tracks from playlists with pagination
    - Extracts comprehensive metadata
    - Tolerates the Feb-2026 playlist-object rename (``tracks`` -> ``items``)
    - Handles null/missing fields gracefully
    - Rate limiting with configurable delays
    - Input validation and sanitization
    - SQLite caching for performance
    
    Attributes:
        spotify_client (spotipy.Spotify): Authenticated Spotify client.
        rate_limiter (RateLimiter): Rate limiter for API requests.
        cache_manager (CacheManager): Cache manager for storing fetched data.
    """
    
    # Pagination constants
    PLAYLIST_PAGE_SIZE = 50
    TRACKS_PAGE_SIZE = 100
    # GET /me/tracks accepts limit 1-50 (Spotify Web API reference); asking
    # for more is rejected with HTTP 400, so saved tracks page at 50.
    SAVED_TRACKS_PAGE_SIZE = 50

    # Synthetic playlist exposing the user's saved tracks ("Liked Songs").
    # Spotify has no playlist object for these; they live behind
    # /me/tracks. The id is deliberately not a valid Spotify playlist id so it
    # can never collide with a real one, and it is stable across runs so the
    # cache / migrations tables can key on it like any other playlist.
    UNREADABLE_NOT_SHARED = "not_shared"
    UNREADABLE_GONE = "gone"
    UNTITLED_PLAYLIST_NAME = "Untitled playlist"
    LIKED_SONGS_PLAYLIST_ID = 'liked_songs'
    LIKED_SONGS_PLAYLIST_NAME = 'Liked Songs'

    # Spotify dev-mode quota exhaustion comes back as a 429 with this reason.
    QUOTA_EXCEEDED_REASON = 'QUOTA_EXCEEDED'

    # Rate limiting
    REQUEST_DELAY_SECONDS = 0.1  # 100ms between requests
    
    # Track validation
    MIN_TRACK_DURATION_MS = 1  # Minimum 1ms
    MAX_TRACK_DURATION_MS = 3600000  # Maximum 1 hour (60 * 60 * 1000)
    
    # Regex for emoji removal
    # Emoji only. The old last range (U+24C2..U+1F251) spanned almost all of
    # Unicode above it, so Chinese, Japanese and Korean titles were erased
    # ('봄날' became nothing and the track was skipped).
    EMOJI_PATTERN = re.compile(
        "["
        "\U0001F300-\U0001F5FF"  # symbols & pictographs
        "\U0001F600-\U0001F64F"  # emoticons
        "\U0001F680-\U0001F6FF"  # transport & map symbols
        "\U0001F900-\U0001F9FF"  # supplemental symbols & pictographs
        "\U0001FA70-\U0001FAFF"  # symbols & pictographs extended-A
        "\U0001F1E6-\U0001F1FF"  # regional indicators (flags)
        "\U00002700-\U000027BF"  # dingbats
        "\uFE0F\u200D"           # emoji presentation selector, zero-width joiner
        "]+",
        flags=re.UNICODE
    )
    
    def __init__(self, spotify_client: spotipy.Spotify, rate_limiter: RateLimiter, cache_manager: CacheManager):
        """Initialize the Spotify fetcher.
        
        Args:
            spotify_client (spotipy.Spotify): Authenticated Spotify API client.
            rate_limiter (RateLimiter): Rate limiter instance for API throttling.
            cache_manager (CacheManager): Cache manager for storing fetched data.
            
        Raises:
            ValueError: If spotify_client, rate_limiter, or cache_manager is None.
        """
        if spotify_client is None:
            raise ValueError("Spotify client is required")
        if rate_limiter is None:
            raise ValueError("Rate limiter is required")
        if cache_manager is None:
            raise ValueError("Cache manager is required")
        
        self.spotify_client = spotify_client
        self.rate_limiter = rate_limiter
        self.cache_manager = cache_manager
        
        logger.info("SpotifyFetcher initialized with caching enabled")
    
    def _sanitize_string(self, text: Optional[str]) -> Optional[str]:
        """Remove emojis and special characters from text.
        
        Args:
            text (Optional[str]): Text to sanitize.
            
        Returns:
            Optional[str]: Sanitized text with emojis removed, or None if input is None.
        """
        if text is None:
            return None
        
        # Remove emojis
        sanitized = self.EMOJI_PATTERN.sub('', text)
        
        # Strip leading/trailing whitespace
        sanitized = sanitized.strip()
        
        return sanitized if sanitized else None
    
    def _validate_track_duration(self, duration_ms: Optional[int]) -> bool:
        """Validate track duration is within acceptable range.
        
        Args:
            duration_ms (Optional[int]): Track duration in milliseconds.
            
        Returns:
            bool: True if duration is valid, False otherwise.
        """
        if duration_ms is None:
            return False
        
        if duration_ms <= 0:
            logger.debug(f"Rejecting track with zero or negative duration: {duration_ms}ms")
            return False
        
        if duration_ms > self.MAX_TRACK_DURATION_MS:
            logger.debug(f"Rejecting track with excessive duration: {duration_ms}ms")
            return False
        
        return True

    @staticmethod
    def _playlist_track_total(playlist: Dict[str, Any]) -> int:
        """Return the track count of a raw playlist object.

        Spotify's Feb-2026 API migration renamed the playlist ``tracks`` field
        to ``items``. Accept either spelling (dict with ``total``, or a plain
        list) so the fetcher works against both old and new responses.
        """
        for key in ('tracks', 'items'):
            value = playlist.get(key)
            if isinstance(value, dict):
                total = value.get('total')
                if isinstance(total, int):
                    return total
            elif isinstance(value, list):
                return len(value)
        return 0

    def _handle_429(self, error: SpotifyException) -> None:
        """Route a Spotify 429 through the rate limiter, honouring Retry-After.

        A dev-mode quota 429 carries ``reason: QUOTA_EXCEEDED``; it is logged
        distinctly so the throttle cause is visible, but it is backed off the
        same way (the limiter owns all waiting -- never sleep around it).
        """
        headers = getattr(error, 'headers', None) or {}
        retry_after = headers.get('Retry-After')
        try:
            retry_after = int(retry_after) if retry_after is not None else None
        except (TypeError, ValueError):
            retry_after = None

        if getattr(error, 'reason', None) == self.QUOTA_EXCEEDED_REASON:
            logger.warning(
                f"Spotify quota exceeded (reason={self.QUOTA_EXCEEDED_REASON}); "
                f"backing off (Retry-After={retry_after})"
            )
        else:
            logger.warning(f"Spotify rate limited (HTTP 429); backing off (Retry-After={retry_after})")

        self.rate_limiter.handle_429(retry_after)

    def _liked_songs_playlist(self) -> Optional[Dict[str, Any]]:
        """Build the synthetic "Liked Songs" playlist entry.

        Probes ``/me/tracks`` with ``limit=1`` purely to learn the total. Goes
        through the rate limiter like every other call. Returns None when the
        user has no saved tracks or the library cannot be read (e.g. the token
        lacks ``user-library-read``) -- the real playlists are still returned.
        """
        while True:
            try:
                self.rate_limiter.check_limit()
                response = self.spotify_client.current_user_saved_tracks(limit=1, offset=0)
                self.rate_limiter.record_request()
                self.rate_limiter.reset_backoff()
                break
            except SpotifyException as e:
                if e.http_status == 429:
                    self._handle_429(e)
                    continue
                logger.warning(
                    f"Could not read saved tracks (HTTP {e.http_status}); "
                    f"Liked Songs will not be offered: {str(e)}"
                )
                return None
            except Exception as e:
                logger.warning(f"Could not read saved tracks; Liked Songs will not be offered: {str(e)}")
                return None

        total = response.get('total') if isinstance(response, dict) else None
        if not isinstance(total, int) or total <= 0:
            logger.info("User has no saved tracks; skipping synthetic Liked Songs playlist")
            return None

        image_url = None
        try:
            first = (response.get('items') or [{}])[0].get('track') or {}
            images = (first.get('album') or {}).get('images') or []
            if images:
                image_url = images[0].get('url')
        except Exception:
            image_url = None

        return {
            'id': self.LIKED_SONGS_PLAYLIST_ID,
            'name': self.LIKED_SONGS_PLAYLIST_NAME,
            'tracks_count': total,
            'image_url': image_url,
            'public': False,
            'collaborative': False,
            'synthetic': True,
        }

    def is_liked_songs(self, playlist_id: Optional[str]) -> bool:
        """Return True if ``playlist_id`` is the synthetic Liked Songs playlist."""
        return playlist_id == self.LIKED_SONGS_PLAYLIST_ID

    def extract_playlist_metadata(self, playlist: Dict[str, Any]) -> Dict[str, Any]:
        """Extract relevant metadata from a playlist object.
        
        Args:
            playlist (Dict[str, Any]): Raw playlist object from Spotify API.
            
        Returns:
            Dict[str, Any]: Dictionary containing:
                - id: Spotify playlist ID
                - name: Playlist name (sanitized)
                - tracks_count: Number of tracks in playlist (from ``tracks``
                  or the post-Feb-2026 ``items`` field)
                - image_url: URL of playlist cover image (or None)
                - public: Spotify's public flag (False for private)
                - collaborative: Spotify's collaborative flag
                - synthetic: always False for real playlists
        """
        try:
            playlist_data = {
                'id': playlist.get('id'),
                'name': self._sanitize_string(playlist.get('name', 'Untitled Playlist')),
                'tracks_count': self._playlist_track_total(playlist),
                'image_url': None,
                'public': bool(playlist.get('public', False)),
                'collaborative': bool(playlist.get('collaborative', False)),
                'synthetic': False,
            }
            
            # Extract image URL (use first/largest image if available)
            images = playlist.get('images', [])
            if images and len(images) > 0:
                playlist_data['image_url'] = images[0].get('url')
            
            return playlist_data
            
        except Exception as e:
            logger.error(f"Error extracting playlist metadata: {str(e)}")
            # Return minimal valid data
            return {
                'id': playlist.get('id', 'unknown'),
                'name': 'Unknown Playlist',
                'tracks_count': 0,
                'image_url': None,
                'public': False,
                'collaborative': False,
                'synthetic': False,
            }
    
    def extract_track_metadata(self, track: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Extract relevant metadata from a track object.
        
        Args:
            track (Dict[str, Any]): Raw track object from Spotify API.
            
        Returns:
            Optional[Dict[str, Any]]: Dictionary containing:
                - id: Spotify track ID
                - name: Track name (sanitized)
                - artists: List of artist names
                - album: Album name (sanitized)
                - duration_ms: Track duration in milliseconds
                - isrc: International Standard Recording Code (or None)
            Returns None if track is invalid or missing required fields.
        """
        try:
            # Validate required fields
            if not track or not track.get('id'):
                logger.debug("Skipping track with missing ID")
                return None
            
            # Extract and validate duration
            duration_ms = track.get('duration_ms')
            if not self._validate_track_duration(duration_ms):
                logger.debug(f"Skipping track '{track.get('name')}' with invalid duration")
                return None
            
            # Extract artists
            artists_list = []
            artists = track.get('artists', [])
            for artist in artists:
                artist_name = self._sanitize_string(artist.get('name'))
                if artist_name:
                    artists_list.append(artist_name)
            
            # If no valid artists, skip track
            if not artists_list:
                logger.debug(f"Skipping track '{track.get('name')}' with no valid artists")
                return None
            
            # Extract album name
            album_data = track.get('album', {})
            album_name = self._sanitize_string(album_data.get('name', 'Unknown Album'))
            
            # Extract ISRC
            external_ids = track.get('external_ids', {})
            isrc = external_ids.get('isrc')
            
            track_data = {
                'id': track.get('id'),
                'name': self._sanitize_string(track.get('name', 'Unknown Track')),
                'artists': artists_list,
                'album': album_name,
                'duration_ms': duration_ms,
                'isrc': isrc
            }
            
            return track_data
            
        except Exception as e:
            logger.error(f"Error extracting track metadata: {str(e)}")
            return None
    
    def get_user_playlists(self, use_cache: bool = True,
                           include_liked_songs: bool = True) -> List[Dict[str, Any]]:
        """Fetch every playlist in the current user's library.

        Returns public, private AND collaborative playlists (the auth layer
        requests ``playlist-read-private`` / ``playlist-read-collaborative``),
        plus a synthetic "Liked Songs" entry for the user's saved tracks. For a
        non-technical user "Select All" must mean the whole library, so nothing
        is filtered on visibility.

        Algorithm:
        1. Check cache for existing playlists (if use_cache=True)
        2. If cached and not expired, return cached playlists
        3. Otherwise, start with offset=0
        4. Fetch playlists with limit=50
        5. Extract metadata for each playlist (dropping nameless/duplicate records)
        6. If more pages exist (next != None), increment offset and repeat
        7. Apply rate limiting between requests
        8. Prepend the synthetic Liked Songs playlist (if the user has any)
        9. Cache all fetched playlists

        Args:
            use_cache (bool): Whether to use cached data. Defaults to True.
            include_liked_songs (bool): Whether to prepend the synthetic
                Liked Songs playlist. Defaults to True.
        
        Returns:
            List[Dict[str, Any]]: List of playlist metadata dictionaries.
            
        Raises:
            SpotifyException: If API request fails after retries.
            RuntimeError: If unexpected error occurs.
        """
        logger.info("Fetching user playlists")
        playlists = []
        offset = 0
        total_fetched = 0
        seen_ids = set()
        
        # Try to get from cache first (if enabled)
        if use_cache:
            try:
                # Get current user to use as cache key (we'll cache all playlists together)
                user_info = self.spotify_client.current_user()
                user_id = user_info.get('id', 'default_user')
                
                # Try to get cached playlists
                cached_playlist = self.cache_manager.get_cached_playlist(f"all_playlists_{user_id}", max_age_hours=24)
                
                if cached_playlist:
                    # Get all playlists from cache
                    logger.info("Using cached playlists")
                    # We need to query individual playlists since we cached them separately
                    # Get cache stats to know how many playlists we have
                    stats = self.cache_manager.get_cache_stats()
                    if stats['playlists_count'] > 1:  # More than just the marker playlist
                        # We have cached playlists, but need a better approach
                        # For now, fall through to API fetch
                        logger.debug("Cache structure needs all playlists - fetching fresh")
                        use_cache = False
                
            except Exception as e:
                logger.warning(f"Failed to check cache: {str(e)}. Fetching from API.")
                use_cache = False
        
        logger.info("Fetching fresh playlists from Spotify API")
        
        try:
            while True:
                try:
                    # Check rate limits before request
                    self.rate_limiter.check_limit()
                    
                    # Fetch playlist page
                    logger.debug(f"Fetching playlists: offset={offset}, limit={self.PLAYLIST_PAGE_SIZE}")
                    response = self.spotify_client.current_user_playlists(
                        limit=self.PLAYLIST_PAGE_SIZE,
                        offset=offset
                    )
                    
                    # Record successful request
                    self.rate_limiter.record_request()
                    self.rate_limiter.reset_backoff()
                    
                    # Process playlists
                    items = response.get('items', [])
                    if not items:
                        logger.info("No more playlists found")
                        break
                    
                    for playlist in items:
                        total_fetched += 1

                        # Spotify occasionally returns records with no id or no name
                        # (deleted or otherwise unavailable; the audit's had 136 tracks
                        # and owner=None). They cannot be migrated, but are listed as
                        # unreadable (never selectable) so they don't vanish silently.
                        if not playlist or not playlist.get('id'):
                            logger.warning("Skipping a playlist record with no id")
                            continue
                        if not playlist.get('name'):
                            logger.warning(
                                f"Unreadable playlist (no name): id={playlist.get('id')!r} "
                                f"tracks={self._playlist_track_total(playlist)}"
                            )
                            if playlist['id'] not in seen_ids:
                                seen_ids.add(playlist['id'])
                                playlists.append({
                                    'id': playlist['id'], 'name': self.UNTITLED_PLAYLIST_NAME,
                                    'tracks_count': self._playlist_track_total(playlist),
                                    'image_url': None, 'unreadable': True,
                                })
                            continue
                        
                        # Spotify's offset paging can hand back the same playlist on
                        # more than one page, so drop IDs we have already seen.
                        playlist_id = playlist.get('id')
                        if playlist_id in seen_ids:
                            logger.debug(f"Skipping duplicate playlist: {playlist.get('name')}")
                            continue
                        seen_ids.add(playlist_id)
                        
                        # Extract and store metadata
                        playlist_data = self.extract_playlist_metadata(playlist)
                        playlists.append(playlist_data)
                        visibility = 'public' if playlist_data.get('public') else 'private'
                        logger.debug(f"Added {visibility} playlist: {playlist_data.get('name')}")

                    # Check if more pages exist
                    if response.get('next') is None:
                        logger.info(f"Reached end of playlists. Total fetched: {total_fetched}")
                        break

                    # Increment offset for next page
                    offset += self.PLAYLIST_PAGE_SIZE

                    # Rate limiting delay
                    time.sleep(self.REQUEST_DELAY_SECONDS)

                except SpotifyException as e:
                    if e.http_status == 429:
                        self._handle_429(e)
                        # Retry the same offset
                        continue
                    elif e.http_status == 401:
                        logger.error("Authentication error. Token may be expired.")
                        raise
                    elif e.http_status == 403:
                        logger.error("Permission denied. Check API scopes.")
                        raise
                    else:
                        logger.error(f"Spotify API error (HTTP {e.http_status}): {str(e)}")
                        raise
                
                except Exception as e:
                    logger.error(f"Unexpected error fetching playlists: {str(e)}")
                    raise RuntimeError(f"Failed to fetch playlists: {str(e)}") from e
            
            private_count = sum(1 for p in playlists if not p.get('public'))
            logger.info(
                f"Successfully fetched {len(playlists)} playlists "
                f"({private_count} private/collaborative) from {total_fetched} records"
            )

            # Liked Songs is not a playlist on Spotify; surface it as one so the
            # selection and migration flow can treat it like any other.
            if include_liked_songs:
                liked = self._liked_songs_playlist()
                if liked:
                    playlists.insert(0, liked)
                    logger.info(f"Added synthetic Liked Songs playlist ({liked['tracks_count']} tracks)")

            # Cache all fetched playlists. Each record is cached independently so
            # that one malformed playlist cannot abort caching for the rest.
            cached_count = 0
            for playlist in (p for p in playlists if not p.get("unreadable")):
                try:
                    self.cache_manager.cache_playlist(playlist)
                    cached_count += 1
                except Exception as e:
                    logger.warning(
                        f"Skipped caching playlist {playlist.get('id')!r} "
                        f"({playlist.get('name')!r}): {str(e)}"
                    )
            logger.debug(f"Cached {cached_count} of {len(playlists)} playlists")
            
            return playlists
            
        except Exception as e:
            logger.error(f"Fatal error in get_user_playlists: {str(e)}")
            raise
    
    def get_playlist_tracks(self, playlist_id: str, use_cache: bool = True) -> List[Dict[str, Any]]:
        """Fetch all tracks from a specific playlist.
        
        Implements pagination to fetch all tracks from the playlist.
        Uses cache when available.
        
        Algorithm:
        1. Check cache for existing tracks (if use_cache=True)
        2. If cached and not empty, return cached tracks
        3. Otherwise, start with offset=0
        4. Fetch tracks with limit=100
        5. Extract metadata for each valid track
        6. If more pages exist (next != None), increment offset and repeat
        7. Apply rate limiting between requests
        8. Cache all fetched tracks
        
        Args:
            playlist_id (str): Spotify playlist ID.
            use_cache (bool): Whether to use cached data. Defaults to True.
            
        Returns:
            List[Dict[str, Any]]: List of track metadata dictionaries.
            
        Raises:
            ValueError: If playlist_id is empty or None.
            SpotifyException: If API request fails.
            RuntimeError: If unexpected error occurs.
        """
        # Why the last call returned nothing, when Spotify refused it (403: not
        # shared with this app, e.g. someone else's playlist; 404: gone).
        self.last_unreadable = None
        if not playlist_id:
            raise ValueError("Playlist ID is required")
        
        logger.info(f"Fetching tracks for playlist: {playlist_id}")
        
        # Try to get from cache first (if enabled)
        if use_cache:
            try:
                cached_tracks = self.cache_manager.get_cached_tracks(playlist_id)
                if cached_tracks:
                    logger.info(f"Using cached tracks for playlist {playlist_id} ({len(cached_tracks)} tracks)")
                    return cached_tracks
                else:
                    logger.debug(f"No cached tracks found for playlist {playlist_id}")
            except Exception as e:
                logger.warning(f"Failed to retrieve cached tracks: {str(e)}. Fetching from API.")
        
        logger.info(f"Fetching fresh tracks from Spotify API for playlist: {playlist_id}")

        if self.is_liked_songs(playlist_id):
            # Saved tracks live behind /me/tracks, not a playlist endpoint.
            def fetch_page(offset: int) -> Dict[str, Any]:
                return self.spotify_client.current_user_saved_tracks(
                    limit=self.SAVED_TRACKS_PAGE_SIZE,
                    offset=offset
                )
            page_size = self.SAVED_TRACKS_PAGE_SIZE
        else:
            # /playlists/{id}/items is the current endpoint; the old /tracks
            # alias is deprecated. Response item shape is identical.
            def fetch_page(offset: int) -> Dict[str, Any]:
                return self.spotify_client.playlist_items(
                    playlist_id,
                    limit=self.TRACKS_PAGE_SIZE,
                    offset=offset,
                    additional_types=('track',)
                )
            page_size = self.TRACKS_PAGE_SIZE

        try:
            tracks = self._fetch_track_pages(playlist_id, fetch_page, page_size)

            # Cache all fetched tracks
            if tracks:
                try:
                    self.cache_manager.cache_tracks(tracks, playlist_id)
                    logger.debug(f"Cached {len(tracks)} tracks for playlist {playlist_id}")
                except Exception as e:
                    logger.warning(f"Failed to cache tracks: {str(e)}")

            return tracks

        except Exception as e:
            logger.error(f"Fatal error in get_playlist_tracks: {str(e)}")
            raise

    def _fetch_track_pages(self, playlist_id: str, fetch_page, page_size: int) -> List[Dict[str, Any]]:
        """Page through a track-list endpoint and extract valid track metadata.

        Shared by real playlists (``playlist_items``) and the synthetic Liked
        Songs playlist (``current_user_saved_tracks``); both return pages of
        ``{'items': [{'track': {...}}, ...], 'next': ...}``.

        Args:
            playlist_id: Id used for logging and error handling.
            fetch_page: Callable ``offset -> response dict`` performing the call.
            page_size: Items per page; drives the offset increment.
        """
        tracks: List[Dict[str, Any]] = []
        offset = 0
        total_fetched = 0

        while True:
            try:
                # Check rate limits before request
                self.rate_limiter.check_limit()

                logger.debug(f"Fetching tracks: playlist={playlist_id}, offset={offset}, limit={page_size}")
                response = fetch_page(offset)

                # Record successful request
                self.rate_limiter.record_request()
                self.rate_limiter.reset_backoff()

                # Process tracks
                items = response.get('items', [])
                if not items:
                    logger.info(f"No more tracks found for playlist {playlist_id}")
                    break

                for item in items:
                    total_fetched += 1

                    # Check if track exists (can be None for deleted tracks).
                    # Accept the post-Feb-2026 'item' spelling as well.
                    track = item.get('track') or item.get('item')
                    if not track:
                        logger.debug("Skipping null track (may be deleted)")
                        continue

                    # Extract and validate metadata
                    track_data = self.extract_track_metadata(track)
                    if track_data:
                        tracks.append(track_data)
                        logger.debug(f"Added track: {track_data.get('name')} by {', '.join(track_data.get('artists', []))}")
                    else:
                        logger.debug("Skipped invalid track")

                # Check if more pages exist
                if response.get('next') is None:
                    logger.info(f"Reached end of tracks for playlist {playlist_id}. Total fetched: {total_fetched}")
                    break

                # Increment offset for next page
                offset += page_size

                # Rate limiting delay
                time.sleep(self.REQUEST_DELAY_SECONDS)

            except SpotifyException as e:
                if e.http_status == 429:
                    self._handle_429(e)
                    # Retry the same offset
                    continue
                elif e.http_status == 404:
                    logger.warning(f"Playlist {playlist_id} not found (may be deleted)")
                    self.last_unreadable = self.UNREADABLE_GONE
                    break  # Exit gracefully for deleted playlists
                elif e.http_status == 401:
                    logger.error("Authentication error. Token may be expired.")
                    raise
                elif e.http_status == 403:
                    logger.warning(f"Access denied for playlist {playlist_id} (missing scope or not shared with user)")
                    self.last_unreadable = self.UNREADABLE_NOT_SHARED
                    break  # Exit gracefully for inaccessible playlists
                else:
                    logger.error(f"Spotify API error (HTTP {e.http_status}): {str(e)}")
                    raise

            except Exception as e:
                logger.error(f"Unexpected error fetching tracks: {str(e)}")
                raise RuntimeError(f"Failed to fetch tracks for playlist {playlist_id}: {str(e)}") from e

        logger.info(f"Successfully fetched {len(tracks)} valid tracks (from {total_fetched} total) for playlist {playlist_id}")
        return tracks

    def get_all_playlists_with_tracks(self) -> List[Dict[str, Any]]:
        """Fetch all playlists and their tracks in one operation.
        
        Convenience method that fetches all playlists and then fetches
        tracks for each playlist.
        
        Returns:
            List[Dict[str, Any]]: List of playlists with 'tracks' field added,
                containing the list of track metadata.
        """
        logger.info("Fetching all playlists with tracks")
        
        # Fetch all playlists
        playlists = [p for p in self.get_user_playlists() if not p.get('unreadable')]
        
        # Fetch tracks for each playlist
        for i, playlist in enumerate(playlists, 1):
            playlist_id = playlist.get('id')
            playlist_name = playlist.get('name', 'Unknown')
            
            logger.info(f"Fetching tracks for playlist {i}/{len(playlists)}: {playlist_name}")
            
            try:
                tracks = self.get_playlist_tracks(playlist_id)
                playlist['tracks'] = tracks
            except Exception as e:
                logger.error(f"Failed to fetch tracks for playlist {playlist_name}: {str(e)}")
                playlist['tracks'] = []  # Set empty list on error
        
        logger.info(f"Completed fetching all playlists with tracks")
        return playlists
    
    def refresh_playlists(self) -> List[Dict[str, Any]]:
        """Force a fresh fetch of all playlists from Spotify API.
        
        Clears the playlist cache and fetches fresh data from Spotify,
        then updates the cache with the new data.
        
        This method is useful when you need to ensure you have the most
        up-to-date playlist information, bypassing any cached data.
        
        Returns:
            List[Dict[str, Any]]: List of freshly fetched playlist metadata.
            
        Raises:
            SpotifyException: If API request fails.
            RuntimeError: If unexpected error occurs.
        """
        logger.info("Refreshing playlists - clearing cache and fetching fresh data")
        
        try:
            # Clear existing playlist cache
            # Note: We clear all playlists since we don't have individual IDs yet
            try:
                # Get current user to construct cache keys
                user_info = self.spotify_client.current_user()
                user_id = user_info.get('id', 'default_user')
                
                # We'll need to clear cache after we know which playlists exist
                # For now, just note that we're doing a fresh fetch
                logger.debug("Forcing fresh fetch from Spotify API")
                
            except Exception as e:
                logger.warning(f"Failed to check user info for cache clearing: {str(e)}")
            
            # Fetch fresh playlists (use_cache=False forces API fetch)
            playlists = self.get_user_playlists(use_cache=False)
            
            logger.info(f"Successfully refreshed {len(playlists)} playlists")
            return playlists
            
        except Exception as e:
            logger.error(f"Failed to refresh playlists: {str(e)}")
            raise
    
    def refresh_playlist_tracks(self, playlist_id: str) -> List[Dict[str, Any]]:
        """Force a fresh fetch of tracks for a specific playlist.
        
        Clears the track cache for the playlist and fetches fresh data,
        then updates the cache.
        
        Args:
            playlist_id (str): Spotify playlist ID.
            
        Returns:
            List[Dict[str, Any]]: List of freshly fetched track metadata.
            
        Raises:
            ValueError: If playlist_id is empty or None.
            SpotifyException: If API request fails.
            RuntimeError: If unexpected error occurs.
        """
        if not playlist_id:
            raise ValueError("Playlist ID is required")
        
        logger.info(f"Refreshing tracks for playlist {playlist_id}")
        
        try:
            # Clear existing track cache for this playlist
            try:
                self.cache_manager.clear_playlist_cache(playlist_id)
                logger.debug(f"Cleared cache for playlist {playlist_id}")
            except Exception as e:
                logger.warning(f"Failed to clear playlist cache: {str(e)}")
            
            # Fetch fresh tracks (use_cache=False forces API fetch)
            tracks = self.get_playlist_tracks(playlist_id, use_cache=False)
            
            logger.info(f"Successfully refreshed {len(tracks)} tracks for playlist {playlist_id}")
            return tracks
            
        except Exception as e:
            logger.error(f"Failed to refresh tracks for playlist {playlist_id}: {str(e)}")
            raise
