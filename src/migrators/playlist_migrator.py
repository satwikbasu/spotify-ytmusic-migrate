"""Playlist migration engine for Spotify to YouTube Music migration.

This module implements the core migration logic, orchestrating search, matching,
caching, and batch addition of tracks to YouTube Music playlists.
"""

import time
import logging
from typing import List, Dict, Optional, Callable, Any, Generator

from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicServerError, YTMusicUserError

from src.utils import network
from src.utils.errors import MigrationStopped, YouTubeAuthError, is_auth_error
from src.searchers.youtube_searcher import YouTubeSearcher
from src.matchers.track_matcher import TrackMatcher
from src.utils.cache_manager import CacheManager
from src.utils.rate_limiter import RateLimiter
from config.app_config import YOUTUBE_PLAYLIST_MAX_ITEMS, INCREMENTAL_FLUSH_SIZE


# Configure logging
logger = logging.getLogger(__name__)


class PlaylistMigrator:
    """Orchestrates migration of Spotify playlists to YouTube Music.

    Implements the complete migration pipeline:
    1. Create (or reuse) the destination YouTube Music playlist(s)
    2. Search and match tracks (with caching)
    3. Flush matched tracks to YouTube as they accumulate (incremental writes)
    4. Spill into a new destination playlist ("shard") every 5,000 items
    5. Generate migration report

    Resume support: every successful write is reported through
    ``state_callback`` (destination playlist ids, total items added, and the
    index of the last source track whose outcome is final). A caller can hand
    that state back in as ``resume_state`` and the migrator continues from the
    next unprocessed track without creating a second playlist.

    Attributes:
        ytmusic_client: Authenticated YTMusic API client
        youtube_searcher: YouTube Music search service
        track_matcher: Fuzzy matching engine
        cache_manager: SQLite cache for matched tracks
        rate_limiter: Rate limiting service
    """

    # Batch configuration
    BATCH_SIZE = 100  # YouTube Music allows 100 tracks per request
    BATCH_DELAY = 0.5  # 500ms delay between batch additions

    # Incremental write / sharding configuration (see config/app_config.py)
    FLUSH_SIZE = INCREMENTAL_FLUSH_SIZE
    SHARD_SIZE = YOUTUBE_PLAYLIST_MAX_ITEMS
    # Searches per track before a miss is recorded (1 try + 2 retries).
    MAX_SEARCH_ATTEMPTS = 3
    # Failure reasons (kept in failed_tracks; S4 turns them into plain words).
    REASON_NO_MATCH = 'No match found above threshold'
    # A close-ish result existed (shown on Done), but not close enough to add.
    REASON_NO_CLOSE_MATCH = 'No close-enough match'
    # A candidate's title must be at least this similar to be offered as 'closest'.
    CANDIDATE_MIN_TITLE = 40
    REASON_SEARCH_ERROR = 'Search failed: YouTube Music did not respond'
    REASON_ADD_REFUSED = 'Failed to add to YouTube Music playlist'

    # Waiting for the internet to come back (a dropped connection is never a
    # "not found"): first wait, growth, cap per wait, and the give-up time.
    OFFLINE_FIRST_DELAY = 5.0
    OFFLINE_MAX_DELAY = 60.0
    OFFLINE_GIVE_UP_SECONDS = 30 * 60.0
    OFFLINE_POLL_SLICE = 0.5   # how often a wait checks for Stop

    # YouTube Music URL template
    PLAYLIST_URL_TEMPLATE = "https://music.youtube.com/playlist?list={}"
    
    def __init__(
        self,
        ytmusic_client: YTMusic,
        youtube_searcher: YouTubeSearcher,
        track_matcher: TrackMatcher,
        cache_manager: CacheManager,
        rate_limiter: RateLimiter
    ):
        """Initialize the playlist migrator.
        
        Args:
            ytmusic_client: Authenticated YTMusic client
            youtube_searcher: YouTube Music search service
            track_matcher: Track matching service
            cache_manager: Cache manager for match results
            rate_limiter: Rate limiter for API requests
        
        Raises:
            ValueError: If any required dependency is None
        """
        if ytmusic_client is None:
            raise ValueError("ytmusic_client cannot be None")
        if youtube_searcher is None:
            raise ValueError("youtube_searcher cannot be None")
        if track_matcher is None:
            raise ValueError("track_matcher cannot be None")
        if cache_manager is None:
            raise ValueError("cache_manager cannot be None")
        if rate_limiter is None:
            raise ValueError("rate_limiter cannot be None")
        
        self.ytmusic_client = ytmusic_client
        self.youtube_searcher = youtube_searcher
        self.track_matcher = track_matcher
        self.cache_manager = cache_manager
        self.rate_limiter = rate_limiter

        # Offline state: True while waiting for the internet to come back. The
        # manager attaches on_offline_change to show the Move-screen banner.
        self.offline = False
        self.on_offline_change: Optional[Callable[[bool], None]] = None
        self._should_stop: Optional[Callable[[], bool]] = None

        logger.info("PlaylistMigrator initialized")

    def set_client(self, ytmusic_client: YTMusic) -> None:
        """Swap in a refreshed ytmusicapi client (and hand it to the searcher).

        Client-swap seam for the auth-failure flow (contract §4.3): after a
        ``YouTubeAuthError`` paused the job, the §4.1 extension re-capture
        yields a fresh client and ``MigrationManager.reauthenticate_youtube()``
        calls this before the paused job is re-queued. The migrator itself is
        not rebuilt, so cache, matcher and rate limiter are untouched.

        Raises:
            ValueError: If ytmusic_client is None
        """
        if ytmusic_client is None:
            raise ValueError("ytmusic_client cannot be None")
        self.ytmusic_client = ytmusic_client
        setter = getattr(self.youtube_searcher, 'set_client', None)
        if callable(setter):
            setter(ytmusic_client)
        logger.info("PlaylistMigrator client replaced")

    def migrate_playlist(
        self,
        playlist_name: str,
        tracks: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        resume_state: Optional[Dict[str, Any]] = None,
        state_callback: Optional[Callable[..., None]] = None,
        playlist_id: Optional[str] = None,
        should_stop: Optional[Callable[[], bool]] = None
    ) -> Dict[str, Any]:
        """Migrate a Spotify playlist to YouTube Music.
        
        Pipeline:
        1. Reuse the destination playlist(s) from ``resume_state`` or create
           the first one lazily when the first match needs writing
        2. For each Spotify track past the resume point:
           - Check cache for previous match, else search + fuzzy match
           - Cache successful match, queue the video id for writing
           - Report progress
           - Once FLUSH_SIZE matches are queued, write them to YouTube
             (spilling into a new shard at SHARD_SIZE items) and report the
             new durable state through ``state_callback``
        3. Flush whatever is left, then build the report
        
        Args:
            playlist_name: Name for the YouTube Music playlist. Playlists with
                more than SHARD_SIZE source tracks are written to several
                destination playlists named "<name> (1)", "<name> (2)", ...
            tracks: List of Spotify track dicts with keys:
                - name: Track name (str)
                - artists: Artist names (List[str])
                - album: Album name (str)
                - duration_ms: Duration in milliseconds (int)
                - id: Spotify track ID (str)
            progress_callback: Optional callback called after each track is
                processed: callback(current, total, track_name, matched, failed)
                (a 3-argument callback is also accepted).
            resume_state: Optional dict previously emitted via state_callback:
                - youtube_playlist_ids (List[str]): shard ids already created
                - added_tracks (int): items already written across all shards
                - last_added_index (int): number of leading source tracks whose
                  outcome is already final (they are skipped)
                - matched_tracks / failed_tracks (int): prior counters
            state_callback: Optional callback invoked with keyword arguments
                (youtube_playlist_ids, added_tracks, last_added_index,
                matched_tracks, failed_tracks) after every durable write.
            playlist_id: Optional Spotify source playlist id. Failed tracks are
                persisted under it (``failed_tracks`` table) so they can be
                listed after a restart. Falls back to the ``playlist_id`` the
                cached tracks carry; without either nothing is persisted.
        
        Returns:
            Migration report dict with keys:
            - playlist_name: str
            - playlist_url: str (URL of the first destination playlist)
            - playlist_urls: List[str] (one per shard)
            - playlist_ids: List[str] (one per shard)
            - shard_count: int
            - total_tracks: int (whole job, including resumed-over tracks)
            - matched_tracks: int (whole job)
            - failed_tracks: List[dict] with {spotify_track, reason} (this run)
            - failed_count: int (whole job)
            - resumed_from: int (0 when not a resume)
            - success_rate: float (percentage)
            - match_scores: List[float] (confidence scores, this run)
            - duration_seconds: float (time taken)
        
        Raises:
            ValueError: If playlist_name is empty or tracks list is empty
            RuntimeError: If the destination playlist cannot be created
            YouTubeAuthError: The YouTube Music session became invalid (search,
                playlist creation or add). Propagated, not recorded as failed
                tracks, so the worker can pause the job and resume it later
                from the last state reported via ``state_callback``.
        """
        # Validation
        if not playlist_name:
            raise ValueError("playlist_name cannot be empty")
        if not tracks:
            raise ValueError("tracks list cannot be empty")
        
        start_time = time.time()
        total_tracks = len(tracks)
        
        # Durable state (seeded from a previous run when resuming)
        resume_state = resume_state or {}
        shard_ids: List[str] = list(resume_state.get('youtube_playlist_ids') or [])
        added_total = int(resume_state.get('added_tracks') or 0)
        start_index = int(resume_state.get('last_added_index') or 0)
        prior_matched = int(resume_state.get('matched_tracks') or 0)
        prior_failed = int(resume_state.get('failed_tracks') or 0)
        
        if start_index < 0:
            start_index = 0
        if start_index > total_tracks:
            start_index = total_tracks
        
        if start_index:
            logger.info(
                f"Resuming migration for playlist: {playlist_name} "
                f"({start_index}/{total_tracks} tracks already final, "
                f"{added_total} items already on YouTube in {len(shard_ids)} playlist(s))"
            )
        else:
            logger.info(f"Starting migration for playlist: {playlist_name} ({total_tracks} tracks)")
        
        # Where failed-track detail is persisted (None = not persisted)
        failure_playlist_id = playlist_id or next(
            (t.get('playlist_id') for t in tracks if t.get('playlist_id')), None
        )
        # Failure records from an earlier run are NOT cleared: they are the
        # persisted detail (contract 4.6). A track this run matches is marked
        # resolved (kept as history); one that fails again is rewritten.
        self._should_stop = should_stop

        def resolve_failure(track: Dict[str, Any]) -> None:
            if not failure_playlist_id or not track.get('id'):
                return
            try:
                self.cache_manager.resolve_failed_track(failure_playlist_id, track['id'])
            except Exception as e:
                logger.error(f"Could not update failed-track record: {e}")
        
        def record_failure(track: Dict[str, Any], reason: str, source_index: int,
                           candidate: Optional[Dict[str, Any]] = None) -> None:
            """Add to this run's report and persist the detail immediately."""
            failed_tracks.append({'spotify_track': track, 'reason': reason,
                                  'candidate': candidate})
            if not failure_playlist_id:
                return
            try:
                if candidate:
                    self.cache_manager.record_failed_track(
                        failure_playlist_id, track, reason, source_index, candidate=candidate)
                else:
                    self.cache_manager.record_failed_track(
                        failure_playlist_id, track, reason, source_index
                    )
            except Exception as e:  # never fail the migration over bookkeeping
                logger.error(f"Could not persist failed track '{track.get('name')}': {e}")
        
        # Per-run report data
        match_scores: List[float] = []
        failed_tracks: List[Dict[str, Any]] = []
        matched_count = 0
        
        # Matches waiting to be written: list of {'track', 'video_id', 'confidence'}
        pending: List[Dict[str, Any]] = []
        # Songs already in each destination playlist: {playlist_id: {videoId}}.
        present: Dict[str, set] = {}
        # Source index up to which every track's outcome is durable on YouTube
        final_index = start_index
        
        def emit_state(last_index: int) -> None:
            if not state_callback:
                return
            try:
                state_callback(
                    youtube_playlist_ids=list(shard_ids),
                    added_tracks=added_total,
                    last_added_index=last_index,
                    matched_tracks=prior_matched + matched_count,
                    failed_tracks=prior_failed + len(failed_tracks)
                )
            except Exception as e:
                logger.error(f"State callback error: {e}", exc_info=True)
        
        def ensure_shard(shard_index: int) -> str:
            """Return the destination playlist id for shard_index, creating
            any missing shards (and recording them) on the way."""
            nonlocal shard_ids
            while len(shard_ids) <= shard_index:
                name = self._shard_name(playlist_name, len(shard_ids), total_tracks)
                try:
                    new_id = self._create_youtube_playlist(name)
                except YouTubeAuthError:
                    raise
                except Exception as e:
                    logger.error(f"Failed to create YouTube Music playlist: {e}", exc_info=True)
                    raise RuntimeError(f"Failed to create playlist: {e}") from e
                shard_ids.append(new_id)
                logger.info(f"Created YouTube Music playlist '{name}': {new_id}")
                # Persist the id immediately so a crash between create and the
                # first add does not produce a duplicate playlist on resume.
                emit_state(final_index)
            return shard_ids[shard_index]
        
        def flush(upto_index: int) -> None:
            """Write every pending match to YouTube, spilling across shards,
            then record that all source tracks up to upto_index are final."""
            nonlocal added_total, matched_count, final_index
            while pending:
                shard_index = added_total // self.SHARD_SIZE
                room = self.SHARD_SIZE - (added_total % self.SHARD_SIZE)
                chunk = pending[:min(room, len(pending), self.BATCH_SIZE)]
                del pending[:len(chunk)]
                
                shard_id = ensure_shard(shard_index)
                have = present.setdefault(shard_id, set())
                # Only songs not already in the playlist, each once (two source
                # tracks may match one video). A song already there is done.
                to_send = list(dict.fromkeys(
                    item['video_id'] for item in chunk if item['video_id'] not in have))
                if to_send:
                    have.update(self.add_tracks_batch(shard_id, to_send))
                
                for item in chunk:
                    if item['video_id'] in have:
                        matched_count += 1
                        match_scores.append(item['confidence'])
                        added_total += 1
                    else:
                        record_failure(item['track'], self.REASON_ADD_REFUSED, item['index'])
            
            final_index = upto_index
            emit_state(final_index)
        
        # Make sure the first destination playlist exists up front (matches the
        # previous behaviour and surfaces auth problems before any searching).
        if not shard_ids:
            ensure_shard(0)
        else:
            # Playlists from an earlier run (resume or top-up): read what they
            # hold so no song is sent twice. A top-up also removes extra
            # copies of a song (repairs playlists a past bug doubled).
            for sid in shard_ids:
                present[sid] = self._read_playlist_videos(
                    sid, remove_extra_copies=bool(resume_state.get('top_up')))
        
        # Process each track past the resume point
        for idx in range(start_index + 1, total_tracks + 1):
            if should_stop is not None and should_stop():
                # Stop: write what is already matched, record the resume point,
                # then end this playlist. Nothing is lost or duplicated later.
                flush(idx - 1)
                logger.info(f"Stopped '{playlist_name}' at track {idx - 1}/{total_tracks}")
                raise MigrationStopped(f"Stopped at {idx - 1} of {total_tracks}")
            spotify_track = tracks[idx - 1]
            track_name = spotify_track.get('name', 'Unknown Track')
            
            try:
                video_id, confidence = self._process_track(spotify_track)
                logger.debug(f"[{idx}/{total_tracks}] _process_track returned: video_id={video_id}, confidence={confidence}")
                
                if video_id:
                    resolve_failure(spotify_track)
                    pending.append({'track': spotify_track, 'video_id': video_id,
                                    'confidence': confidence, 'index': idx})
                    logger.info(
                        f"[{idx}/{total_tracks}] Matched: {track_name} "
                        f"(confidence: {confidence:.1f}%)"
                    )
                else:
                    # A search that kept erroring is not "not on YouTube Music".
                    errored = getattr(self, '_last_miss_errored', False)
                    closest = None if errored else getattr(self, '_last_miss_candidate', None)
                    reason = (self.REASON_SEARCH_ERROR if errored
                              else self.REASON_NO_CLOSE_MATCH if closest
                              else self.REASON_NO_MATCH)
                    record_failure(spotify_track, reason, idx, candidate=closest)
                    logger.warning(f"[{idx}/{total_tracks}] No match: {track_name}")

            except MigrationStopped:
                # Stop pressed while waiting for the internet: write what is
                # matched, keep the resume point, and end this playlist.
                flush(idx - 1)
                logger.info(f"Stopped '{playlist_name}' at track {idx - 1}/{total_tracks}")
                raise

            except YouTubeAuthError:
                # Session expired mid-job. Do NOT record this (or any later)
                # track as unmatched: propagate so BackgroundWorker parks the
                # job as paused_auth. Durable state was emitted at the last
                # flush; the pending matches are in match_cache and will be
                # re-queued for writing on resume without another search.
                logger.error(
                    f"[{idx}/{total_tracks}] YouTube Music session expired while processing "
                    f"{track_name}; pausing (resume point: track {final_index})"
                )
                raise

            except Exception as e:
                record_failure(spotify_track, f'Error: {str(e)}', idx)
                logger.error(
                    f"[{idx}/{total_tracks}] EXCEPTION processing {track_name}: {type(e).__name__}: {e}",
                    exc_info=True
                )
            
            # Report progress with whole-job match/fail counts
            if progress_callback:
                try:
                    matched_so_far = prior_matched + matched_count + len(pending)
                    failed_so_far = prior_failed + len(failed_tracks)
                    progress_callback(idx, total_tracks, track_name, matched_so_far, failed_so_far)
                except TypeError:
                    # Fallback for old callback signature (3 params)
                    try:
                        progress_callback(idx, total_tracks, track_name)
                    except Exception as e:
                        logger.error(f"Progress callback error: {e}", exc_info=True)
                except Exception as e:
                    logger.error(f"Progress callback error: {e}", exc_info=True)
            
            # Incremental write: flush as soon as enough matches have accumulated
            if len(pending) >= self.FLUSH_SIZE:
                logger.info(f"Flushing {len(pending)} matched tracks to YouTube Music...")
                flush(idx)
        
        # Final flush of whatever is left
        if pending:
            logger.info(f"Adding final {len(pending)} matched tracks to YouTube Music...")
        flush(total_tracks)
        
        # Statistics for the whole job (prior runs + this run)
        job_matched = prior_matched + matched_count
        job_failed = prior_failed + len(failed_tracks)
        success_rate = (job_matched / total_tracks * 100) if total_tracks > 0 else 0
        duration = time.time() - start_time
        
        report = {
            'playlist_name': playlist_name,
            'playlist_url': self.PLAYLIST_URL_TEMPLATE.format(shard_ids[0]) if shard_ids else '',
            'playlist_urls': [self.PLAYLIST_URL_TEMPLATE.format(pid) for pid in shard_ids],
            'playlist_ids': list(shard_ids),
            'shard_count': len(shard_ids),
            'total_tracks': total_tracks,
            'matched_tracks': job_matched,
            'failed_tracks': failed_tracks,
            'failed_count': job_failed,
            'resumed_from': start_index,
            'success_rate': success_rate,
            'match_scores': match_scores,
            'duration_seconds': duration
        }
        
        logger.info(
            f"Migration complete: {job_matched}/{total_tracks} tracks "
            f"({success_rate:.1f}%) across {len(shard_ids)} playlist(s) in {duration:.1f}s"
        )
        
        return report
    
    def _shard_name(self, playlist_name: str, shard_index: int, total_tracks: int) -> str:
        """Name for destination shard ``shard_index`` (0-based).
        
        A playlist that fits in one YouTube playlist keeps its own name. One
        that cannot gets numbered shards from the start, so the names are
        stable across a resume regardless of how many matches succeed.
        """
        if total_tracks <= self.SHARD_SIZE and shard_index == 0:
            return playlist_name
        return f"{playlist_name} ({shard_index + 1})"
    
    def _create_youtube_playlist(self, playlist_name: str) -> str:
        """Create a new YouTube Music playlist.
        
        Args:
            playlist_name: Name for the playlist
        
        Returns:
            YouTube Music playlist ID
        
        Raises:
            Exception: If playlist creation fails
        """
        description = f"Migrated from Spotify by spotify-yt-migrate"
        
        try:
            # Check rate limiter (blocks if necessary)
            self.rate_limiter.check_limit()
            
            # Create playlist
            playlist_id = self.ytmusic_client.create_playlist(
                title=playlist_name,
                description=description
            )
            
            # Record request
            self.rate_limiter.record_request()

            return playlist_id

        except Exception as e:
            logger.error(f"Failed to create playlist '{playlist_name}': {e}")
            if is_auth_error(e):
                raise YouTubeAuthError(
                    f"YouTube Music rejected the session while creating a playlist: {e}", cause=e
                ) from e
            raise
    
    def _process_track(
        self,
        spotify_track: Dict[str, Any]
    ) -> tuple[Optional[str], float]:
        """Process a single track: search, match, and cache.
        
        Pipeline:
        1. Check cache for previous match
        2. If not cached:
           a. Try ISRC search (if available)
           b. If no ISRC or ISRC fails, fuzzy search
           c. Match best result
           d. Cache successful match
        3. Return video ID and confidence score
        
        Args:
            spotify_track: Spotify track dict
        
        Returns:
            Tuple of (video_id, confidence_score)
            Returns (None, 0.0) if no match found
        """
        spotify_id = spotify_track.get('id', '')
        track_name = spotify_track.get('name', 'Unknown')
        artists = spotify_track.get('artists', [])
        isrc = spotify_track.get('isrc')
        
        # STEP 1: Check cache first
        cached_match = self.cache_manager.get_cached_match(spotify_id)
        if cached_match:
            logger.debug(f"Cache hit for: {track_name}")
            # Convert confidence back to percentage (0-100) to match search results
            confidence_percentage = cached_match['confidence'] * 100.0
            return cached_match['youtube_video_id'], confidence_percentage
        
        logger.debug(f"Cache miss for: {track_name}, searching YouTube Music...")
        
        # STEP 2+3: Search YouTube Music and match. YouTube Music search is not
        # deterministic: the same query sometimes returns a poor result set and
        # matches on a second try. So a miss is searched again (up to
        # MAX_SEARCH_ATTEMPTS in all) before it is recorded as a failure. Every
        # attempt goes through the searcher, which gates it on the RateLimiter.
        # ISRC lookup is deliberately not attempted: YouTube Music has no isrc:
        # search operator -- the query is treated as literal text and matched
        # nothing for any of the 12 tracks in a real playlist, while doubling the
        # request count. Title and artist search is the only path that works.
        video_id, confidence = None, 0.0
        youtube_results: List[Dict[str, Any]] = []
        self._last_miss_errored = False
        catalogue_had_results = False
        for attempt in range(1, self.MAX_SEARCH_ATTEMPTS + 1):
            logger.debug(f"Fuzzy searching for: {track_name} (attempt {attempt})")
            # Attempt 2 searches the title alone: the artist words can crowd
            # the song out of the results. Attempt 3 searches VIDEOS: some
            # tracks exist on YouTube only as an uploaded video, never in the
            # songs catalogue (two niche tracks were the first video result).
            # The matcher still checks artist and duration on every result.
            query_artists = [] if attempt == 2 else artists
            filter_type = 'videos' if attempt == 3 else 'songs'
            gave_up_offline = False
            while True:
                if filter_type == 'videos':
                    youtube_results = self.youtube_searcher.search_track(
                        track_name, query_artists, filter_type='videos')
                else:
                    youtube_results = self.youtube_searcher.search_track(track_name, query_artists)
                if getattr(self.youtube_searcher, 'last_search_offline', False) is not True:
                    break
                # The internet is down: wait for it, then search the SAME
                # song again. This attempt does not count.
                if not self._wait_for_network():
                    gave_up_offline = True
                    break
            if gave_up_offline:
                # Waited the whole cap: record it as "YouTube did not respond"
                # (Top up tries it again) and carry on with the next song.
                logger.warning(f"Gave up waiting for the internet on '{track_name}'")
                self._last_miss_errored = True
                self._last_miss_candidate = None
                return None, 0.0
            # Only the final attempt decides the reason: an error on attempt 1
            # followed by a real empty result on attempt 3 is a genuine miss.
            self._last_miss_errored = getattr(self.youtube_searcher, 'last_search_errored', False) is True
            if attempt < 3 and youtube_results and not catalogue_had_results:
                # The song is in the catalogue if some result there carries its
                # title. Then a fan upload must never stand in for it (Pink
                # Floyd's 'Learning To Fly' matched a lyrics upload). Results
                # that merely exist (20 unrelated songs) don't count: some
                # tracks are on YouTube only as a lyrics video.
                catalogue_had_results = self._catalogue_has_title(spotify_track, youtube_results)
            if youtube_results:
                if attempt == 3 and not catalogue_had_results:
                    # The songs catalogue offered nothing at all: a lyrics
                    # upload by someone else may be accepted, if it matches
                    # title and artist strongly. Otherwise official sources only.
                    video_id, confidence = self.track_matcher.match_track(
                        spotify_track, youtube_results, allow_fan_uploads=True)
                else:
                    video_id, confidence = self.track_matcher.match_track(
                        spotify_track, youtube_results
                    )
                if video_id:
                    if attempt > 1:
                        logger.info(
                            f"Matched '{track_name}' on search attempt {attempt} "
                            f"(earlier attempts found nothing at or above the threshold)"
                        )
                    break
            else:
                logger.warning(f"No YouTube results found for: {track_name} (attempt {attempt})")
        
        if not video_id:
            self._last_miss_candidate = self._log_final_miss(spotify_track, youtube_results)
            return None, 0.0
        

        # STEP 4: Cache successful match
        if video_id:
            try:
                # Convert confidence from percentage (0-100) to decimal (0.0-1.0)
                confidence_decimal = confidence / 100.0
                self.cache_manager.cache_match(
                    spotify_id=spotify_id,
                    youtube_id=video_id,
                    confidence=confidence_decimal
                )
                logger.debug(f"Cached match for: {track_name}")
            except Exception as e:
                logger.error(f"Failed to cache match for {track_name}: {e}")
                # Don't fail the migration for cache errors
        
        return video_id, confidence
    
    CATALOGUE_TITLE_MATCH = 85

    def _catalogue_has_title(self, spotify_track: Dict[str, Any],
                             results: List[Dict[str, Any]]) -> bool:
        try:
            rows = self.track_matcher.explain_candidates(spotify_track, results, top=len(results))
            return any((r.get('title_score') or 0) >= self.CATALOGUE_TITLE_MATCH for r in rows)
        except Exception:  # noqa: BLE001 - unsure: keep fan uploads out
            return True

    # ---- waiting for the internet ------------------------------------------

    def _set_offline(self, offline: bool) -> None:
        if self.offline == offline:
            return
        self.offline = offline
        callback = self.on_offline_change
        if callback is not None:
            try:
                callback(offline)
            except Exception as e:  # noqa: BLE001 - UI callback must not break a run
                logger.warning(f"Offline callback error: {e}")

    def _offline_sleep(self, seconds: float) -> None:
        """Sleep in short slices so Stop is noticed within half a second."""
        slices = max(1, int(-(-seconds // self.OFFLINE_POLL_SLICE)))
        for _ in range(slices):
            if self._should_stop is not None and self._should_stop():
                raise MigrationStopped("Stopped while waiting for the internet")
            time.sleep(self.OFFLINE_POLL_SLICE)

    def _wait_for_network(self) -> bool:
        """Block until the internet is back. Returns True when it is, False
        after OFFLINE_GIVE_UP_SECONDS. Backoff 5 s rising to 60 s; the wait
        checks Stop. The connectivity check is a plain socket connect (not an
        API request), so it does not use the RateLimiter.

        Raises MigrationStopped if the user presses Stop while waiting.
        """
        logger.warning("Internet is unreachable; waiting for it to come back")
        self._set_offline(True)
        waited, delay = 0.0, self.OFFLINE_FIRST_DELAY
        try:
            while True:
                self._offline_sleep(delay)
                waited += delay
                if network.internet_reachable():
                    logger.info(f"Internet is back after about {waited:.0f}s")
                    return True
                if waited >= self.OFFLINE_GIVE_UP_SECONDS:
                    logger.warning(f"Internet still down after {waited:.0f}s; giving up on this song")
                    return False
                delay = min(delay * 2, self.OFFLINE_MAX_DELAY)
        finally:
            self._set_offline(False)

    def _log_final_miss(
        self,
        spotify_track: Dict[str, Any],
        youtube_results: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Say in app.log why a track missed: the top 3 candidates of the last
        search with title, artist, duration and the sub-scores. Returns the
        closest candidate (``video_id``, ``title``, ``artist``) when its title
        is at least CANDIDATE_MIN_TITLE similar, else None."""
        name = spotify_track.get('name', 'Unknown')
        artists = ', '.join(spotify_track.get('artists') or [])
        header = (
            f"No match for '{name}' by {artists} "
            f"(duration {(spotify_track.get('duration_ms') or 0) / 1000:.0f}s) "
            f"after {self.MAX_SEARCH_ATTEMPTS} searches; top candidates"
        )
        self._last_miss_candidate = None
        if not youtube_results:
            logger.warning(f"{header}: none (search returned no results)")
            return None
        rows: List[Dict[str, Any]] = []
        try:
            rows = self.track_matcher.explain_candidates(spotify_track, youtube_results, top=3)
            parts = []
            for r in rows:
                diff = r['duration_diff']
                diff_text = 'n/a' if diff is None else f'{diff:.0f}s'
                parts.append(
                    f"[title={r['title']!r} artist={r['artist']!r} "
                    f"duration={r['duration_seconds']}s score={r['score']:.1f} "
                    f"title_score={r['title_score']:.0f} artist_score={r['artist_score']:.0f} "
                    f"duration_diff={diff_text}]"
                )
        except Exception as e:  # logging must never break a migration
            logger.warning(f"{header}: could not score candidates ({e})")
            return None
        logger.warning(f"{header}: " + ' '.join(parts))
        # Every candidate scored below the threshold; offer the one whose
        # title is most alike, so Done can show it instead of claiming the
        # song isn't on YouTube Music at all.
        try:
            every = self.track_matcher.explain_candidates(
                spotify_track, youtube_results, top=len(youtube_results))
        except Exception:  # noqa: BLE001
            every = rows
        plausible = [r for r in every if r.get('video_id')
                     and (r.get('title_score') or 0) >= self.CANDIDATE_MIN_TITLE]
        if not plausible:
            return None
        best = max(plausible, key=lambda r: r['title_score'])
        return {'video_id': best['video_id'], 'title': best.get('title') or '',
                'artist': best.get('artist') or ''}

    def add_tracks_batch(
        self,
        playlist_id: str,
        video_ids: List[str]
    ) -> List[str]:
        """Add tracks to YouTube Music playlist in batches.
        
        Implements batching to avoid request size limits and rate limiting:
        - Maximum 100 tracks per batch (YouTube Music API limit)
        - 500ms delay between batches
        - Retry on 429 rate limit errors
        - Continue with next batch on other errors
        
        Args:
            playlist_id: YouTube Music playlist ID
            video_ids: List of YouTube video IDs to add
        
        Returns:
            The video IDs that were actually written (a batch that exhausted
            its retries is left out), so callers can record durable progress.
        
        Raises:
            ValueError: If playlist_id is empty or video_ids is empty
            YouTubeAuthError: The session is no longer valid (401/403 or
                "provide authentication"). Raised immediately — an auth failure
                is never counted as a failed batch.
        """
        if not playlist_id:
            raise ValueError("playlist_id cannot be empty")
        if not video_ids:
            raise ValueError("video_ids list cannot be empty")
        
        logger.info(f"Adding {len(video_ids)} tracks in batches of {self.BATCH_SIZE}")
        
        # Split into batches
        batches = list(self.chunks(video_ids, self.BATCH_SIZE))
        added: List[str] = []
        
        for batch_idx, batch in enumerate(batches, start=1):
            batch_size = len(batch)
            logger.info(f"Processing batch {batch_idx}/{len(batches)} ({batch_size} tracks)")
            
            # Retry logic for this batch
            max_retries = 3
            attempt = -1
            while True:
                attempt += 1
                if attempt >= max_retries:
                    break
                try:
                    # Check rate limiter (blocks if necessary)
                    self.rate_limiter.check_limit()
                    
                    # duplicates=False (ytmusicapi's default): YouTube refuses an
                    # add that would duplicate a song. NOT True: that sets
                    # DEDUPE_OPTION_SKIP, which skips the duplicate CHECK and
                    # adds every song again (a top-up doubled a whole playlist).
                    # Callers send only songs not already in the playlist.
                    response = self.ytmusic_client.add_playlist_items(
                        playlistId=playlist_id,
                        videoIds=batch,
                        duplicates=False
                    )
                    self.rate_limiter.record_request()

                    # ytmusicapi RETURNS a refusal instead of raising. It used to
                    # be ignored, so a refused batch counted as added: songs
                    # that exist on YouTube Music silently missing.
                    if not self._add_succeeded(response):
                        logger.warning(
                            f"YouTube Music refused batch {batch_idx} "
                            f"({self._add_status(response)}); adding its songs one by one"
                        )
                        added.extend(self._add_individually(playlist_id, batch))
                        break

                    added.extend(batch)
                    
                    logger.info(f"Batch {batch_idx} added successfully")
                    
                    # Delay between batches (except for last batch)
                    if batch_idx < len(batches):
                        time.sleep(self.BATCH_DELAY)
                    
                    # Success - break retry loop
                    break
                
                except YouTubeAuthError:
                    raise

                except (YTMusicServerError, YTMusicUserError) as e:
                    if is_auth_error(e):
                        logger.error(f"YouTube Music auth failure on batch {batch_idx}: {e}")
                        raise YouTubeAuthError(
                            f"YouTube Music rejected the session while adding tracks: {e}",
                            cause=e
                        ) from e

                    # Handle 429 rate limit errors
                    if '429' in str(e) or 'rate limit' in str(e).lower():
                        logger.warning(
                            f"429 rate limit on batch {batch_idx}, attempt {attempt + 1}"
                        )
                        self.rate_limiter.handle_429()
                        
                        if attempt < max_retries - 1:
                            logger.info("Retrying batch after rate limit...")
                            continue
                        else:
                            logger.error(f"Max retries exceeded for batch {batch_idx}")
                            # Continue with next batch
                    else:
                        # Other server errors
                        logger.error(
                            f"Server error on batch {batch_idx}: {e}",
                            exc_info=True
                        )
                        if attempt < max_retries - 1:
                            time.sleep(2 ** attempt)  # Exponential backoff
                            continue
                        else:
                            logger.error(f"Skipping batch {batch_idx} after errors")
                
                except Exception as e:
                    if network.is_network_error(e):
                        # An outage must never count songs as refused: wait for
                        # the internet, then send this same batch again.
                        logger.warning(
                            f"Network error on batch {batch_idx}: {type(e).__name__}")
                        if not network.internet_reachable():
                            if self._wait_for_network():
                                attempt -= 1   # the outage does not use up a retry
                                continue
                            logger.warning(f"Skipping batch {batch_idx}: internet stayed down")
                            break
                        if attempt < max_retries - 1:
                            time.sleep(2 ** attempt)
                            continue
                        logger.warning(f"Skipping batch {batch_idx} after network errors")
                        break
                    # Unexpected errors
                    logger.error(
                        f"Unexpected error on batch {batch_idx}: {e}",
                        exc_info=True
                    )
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)
                        continue
                    else:
                        logger.error(f"Skipping batch {batch_idx} after unexpected errors")
                        break
        
        return added
    
    def _read_playlist_videos(self, playlist_id: str,
                              remove_extra_copies: bool = False) -> set:
        """The videoIds already in ``playlist_id``. With ``remove_extra_copies``
        every song is left once (its first occurrence). If the playlist can't
        be read, returns an empty set: adds still refuse duplicates."""
        try:
            self.rate_limiter.check_limit()
            data = self.ytmusic_client.get_playlist(playlist_id, limit=None)
            # ytmusicapi pages internally, 100 items per request
            items = list((data or {}).get('tracks') or [])
            for _ in range(max(1, -(-len(items) // 100))):
                self.rate_limiter.record_request()
        except YouTubeAuthError:
            raise
        except (YTMusicServerError, YTMusicUserError) as e:
            if is_auth_error(e):
                raise YouTubeAuthError(
                    f"YouTube Music rejected the session while reading a playlist: {e}",
                    cause=e) from e
            logger.warning(f"Could not read playlist {playlist_id}: {e}")
            return set()
        except Exception as e:  # noqa: BLE001 - reading is an optimisation
            logger.warning(f"Could not read playlist {playlist_id}: {e}")
            return set()

        seen: set = set()
        extras: List[Dict[str, Any]] = []
        for item in items:
            vid = item.get('videoId')
            if not vid:
                continue
            if vid in seen:
                if item.get('setVideoId'):
                    extras.append({'videoId': vid, 'setVideoId': item['setVideoId']})
            seen.add(vid)
        logger.info(f"Playlist {playlist_id} already holds {len(seen)} songs"
                    + (f" ({len(extras)} extra copies)" if extras else ""))

        if remove_extra_copies and extras:
            try:
                self.rate_limiter.check_limit()
                response = self.ytmusic_client.remove_playlist_items(playlist_id, extras)
                self.rate_limiter.record_request()
                if self._add_succeeded(response):
                    logger.info(f"Removed {len(extras)} extra copies from {playlist_id}")
                else:
                    logger.warning(f"YouTube Music refused to remove extra copies "
                                   f"({self._add_status(response)})")
            except YouTubeAuthError:
                raise
            except Exception as e:  # noqa: BLE001 - tidying must not stop the top-up
                if is_auth_error(e):
                    raise YouTubeAuthError(f"YouTube Music rejected the session: {e}",
                                           cause=e) from e
                logger.warning(f"Could not remove extra copies from {playlist_id}: {e}")
        return seen

    @staticmethod
    def _add_status(response: Any) -> str:
        if isinstance(response, dict):
            return str(response.get("status") or "no status")
        return str(response)

    @classmethod
    def _add_succeeded(cls, response: Any) -> bool:
        """Only an explicit SUCCEEDED status means the songs are in the playlist."""
        return "SUCCEEDED" in cls._add_status(response)

    def _add_individually(self, playlist_id: str, batch: List[str]) -> List[str]:
        """After a refused batch: one song at a time, so a single unplayable or
        region-blocked video cannot keep the other 99 out. Returns what was
        written; the rest is recorded as failed by the caller."""
        written: List[str] = []
        for video_id in dict.fromkeys(batch):  # once per video; repeats follow it
            try:
                self.rate_limiter.check_limit()
                response = self.ytmusic_client.add_playlist_items(
                    playlistId=playlist_id, videoIds=[video_id], duplicates=False)
                self.rate_limiter.record_request()
            except YouTubeAuthError:
                raise
            except (YTMusicServerError, YTMusicUserError) as e:
                if is_auth_error(e):
                    raise YouTubeAuthError(
                        f"YouTube Music rejected the session while adding tracks: {e}",
                        cause=e) from e
                logger.warning(f"Could not add video {video_id}: {e}")
                continue
            except Exception as e:  # noqa: BLE001 - one song must not stop the rest
                logger.warning(f"Could not add video {video_id}: {e}")
                continue
            if self._add_succeeded(response):
                written.extend(v for v in batch if v == video_id)
            else:
                logger.warning(f"YouTube Music refused video {video_id} "
                               f"({self._add_status(response)})")
            time.sleep(self.BATCH_DELAY)
        return written

    @staticmethod
    def chunks(lst: List[Any], n: int) -> Generator[List[Any], None, None]:
        """Yield successive n-sized chunks from list.
        
        Args:
            lst: List to chunk
            n: Chunk size
        
        Yields:
            Lists of size n (last chunk may be smaller)
        
        Example:
            >>> list(PlaylistMigrator.chunks([1, 2, 3, 4, 5], 2))
            [[1, 2], [3, 4], [5]]
        """
        for i in range(0, len(lst), n):
            yield lst[i:i + n]
