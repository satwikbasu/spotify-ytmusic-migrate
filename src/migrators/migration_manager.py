"""Migration Manager for orchestrating Spotify to YouTube Music migrations.

This module provides the high-level controller that ties together all migration
components: BackgroundWorker, PlaylistMigrator, Notifier, and dependencies.
Manages the complete migration lifecycle from start to finish.

Example:
    >>> manager = MigrationManager(spotify_client, ytmusic_client, cache_manager)
    >>> manager.start()
    >>> manager.migrate_playlists(playlists, progress_callback)
    >>> status = manager.get_migration_status()
    >>> manager.stop()
"""

import logging
import threading
from datetime import datetime
from typing import List, Dict, Any, Optional, Callable

from spotipy import Spotify
from ytmusicapi import YTMusic

from src.utils.cache_manager import CacheManager
from src.utils.rate_limiter import RateLimiter
from src.utils.background_worker import BackgroundWorker
from src.utils.notifier import Notifier
from src.utils import user_config
from src.searchers.youtube_searcher import YouTubeSearcher
from src.matchers.track_matcher import TrackMatcher
from src.migrators.playlist_migrator import PlaylistMigrator
from src.fetchers.spotify_fetcher import SpotifyFetcher


logger = logging.getLogger(__name__)


class MigrationManager:
    """High-level orchestrator for playlist migrations.
    
    Coordinates all migration components and provides a simple API for:
    - Starting/stopping background processing
    - Queueing multiple playlists for migration
    - Monitoring overall migration status
    - Pausing/resuming migrations
    - Error aggregation and reporting
    
    This class acts as the facade for the entire migration system, hiding
    the complexity of individual components from the UI layer.
    
    Attributes:
        spotify_client (Spotify): Authenticated Spotify client.
        ytmusic_client (YTMusic): Authenticated YouTube Music client.
        cache_manager (CacheManager): Cache and database manager.
        rate_limiter (RateLimiter): API rate limiter.
        youtube_searcher (YouTubeSearcher): YouTube Music search service.
        track_matcher (TrackMatcher): Fuzzy track matching engine.
        playlist_migrator (PlaylistMigrator): Playlist migration engine.
        background_worker (BackgroundWorker): Background job processor.
        notifier (Notifier): Desktop notification service.
        spotify_fetcher (SpotifyFetcher): Spotify playlist/track fetcher.
        _paused (bool): Whether migrations are paused.
        _paused_lock (threading.Lock): Thread-safe pause state management.
        _error_log (List[Dict]): Aggregated errors from all migrations.
        _error_lock (threading.Lock): Thread-safe error log access.
    
    Example:
        >>> manager = MigrationManager(spotify, ytmusic, cache)
        >>> manager.start()
        >>> manager.migrate_playlists(
        ...     playlists=[{'id': 'sp_123', 'name': 'My Playlist'}],
        ...     progress_callback=update_ui
        ... )
        >>> print(manager.get_migration_status())
        >>> manager.stop()
    """

    # Sustained-rate policy for the internal web API (see RateLimiter docstring).
    RATE_MIN_INTERVAL_SECONDS = 1.0
    RATE_JITTER_SECONDS = 0.5
    RATE_PER_MINUTE_LIMIT = 40

    # Job status reported while a YouTube Music reconnect is needed
    # (mirrors BackgroundWorker.PAUSED_AUTH_STATUS).
    PAUSED_AUTH_STATUS = BackgroundWorker.PAUSED_AUTH_STATUS

    def __init__(
        self,
        spotify_client: Spotify,
        ytmusic_client: YTMusic,
        cache_manager: CacheManager
    ):
        """Initialize the migration manager and all components.
        
        Creates instances of all required services and wires them together:
        - RateLimiter (for API throttling)
        - YouTubeSearcher (for track search)
        - TrackMatcher (for fuzzy matching)
        - PlaylistMigrator (for migration logic)
        - BackgroundWorker (for async processing)
        - Notifier (for desktop notifications)
        - SpotifyFetcher (for playlist/track retrieval)
        
        Args:
            spotify_client (Spotify): Authenticated Spotify client.
            ytmusic_client (YTMusic): Authenticated YouTube Music client.
            cache_manager (CacheManager): Cache and database manager.
        
        Raises:
            ValueError: If any required client is None.
        
        Example:
            >>> from spotipy import Spotify
            >>> from ytmusicapi import YTMusic
            >>> from src.utils.cache_manager import CacheManager
            >>> 
            >>> spotify = Spotify(auth="token")
            >>> ytmusic = YTMusic("headers_auth.json")
            >>> cache = CacheManager("migration.db")
            >>> 
            >>> manager = MigrationManager(spotify, ytmusic, cache)
        """
        if spotify_client is None:
            raise ValueError("spotify_client cannot be None")
        if ytmusic_client is None:
            raise ValueError("ytmusic_client cannot be None")
        if cache_manager is None:
            raise ValueError("cache_manager cannot be None")
        
        # Store clients
        self.spotify_client = spotify_client
        self.ytmusic_client = ytmusic_client
        self.cache_manager = cache_manager
        
        # Throttle visibility: the limiter reports state changes here; the UI/CLI
        # can read get_throttle_state() or attach set_throttle_callback().
        self._throttle_callback: Optional[Callable[[Dict[str, Any]], None]] = None
        self._throttle_state: Dict[str, Any] = {
            'throttled': False, 'reason': None, 'until': None, 'message': ''
        }
        self._throttle_lock = threading.Lock()

        # Initialize rate limiter with the sustained-rate policy for the
        # internal web API (paced min-interval + jitter, per-minute ceiling,
        # no Data-API-style daily cap). Counters persist in the app DB so a
        # restart does not reset them.
        self.rate_limiter = RateLimiter(
            daily_limit=None,
            per_minute_limit=self.RATE_PER_MINUTE_LIMIT,
            min_interval=self.RATE_MIN_INTERVAL_SECONDS,
            jitter=self.RATE_JITTER_SECONDS,
            db_path=getattr(cache_manager, 'db_path', None),
            on_throttle=self._on_throttle_state_change,
        )
        logger.info(
            f"Initialized RateLimiter: {self.RATE_MIN_INTERVAL_SECONDS}s "
            f"(+{self.RATE_JITTER_SECONDS}s jitter) between requests, "
            f"{self.RATE_PER_MINUTE_LIMIT}/min, persistent counters"
        )
        
        # Initialize YouTube searcher
        self.youtube_searcher = YouTubeSearcher(
            ytmusic_client=ytmusic_client,
            rate_limiter=self.rate_limiter
        )
        logger.info("Initialized YouTubeSearcher")
        
        # Track matcher: strictness comes from Settings > Matching (default 75),
        # read when a migration starts so a change applies to the next one.
        threshold = user_config.get_match_threshold()
        self.track_matcher = TrackMatcher(threshold=threshold)
        logger.info(f"Initialized TrackMatcher with {threshold}% threshold")
        
        # Initialize playlist migrator
        self.playlist_migrator = PlaylistMigrator(
            ytmusic_client=ytmusic_client,
            youtube_searcher=self.youtube_searcher,
            track_matcher=self.track_matcher,
            cache_manager=cache_manager,
            rate_limiter=self.rate_limiter
        )
        logger.info("Initialized PlaylistMigrator")
        
        # Initialize background worker. It gets the migrator so jobs interrupted
        # by a crash/restart can be re-queued and continued on start().
        self.background_worker = BackgroundWorker(cache_manager=cache_manager)
        self.background_worker.default_migrator_func = self.playlist_migrator.migrate_playlist
        logger.info("Initialized BackgroundWorker")
        
        # UI progress callback for jobs resumed on startup (set via
        # set_progress_callback(); the UI may attach after start()).
        self._resume_progress_callback: Optional[Callable] = None
        
        # Initialize notifier
        self.notifier = Notifier(app_name="Spotify to YouTube Music Migrator")
        logger.info("Initialized Notifier")
        
        # Initialize Spotify fetcher
        self.spotify_fetcher = SpotifyFetcher(
            spotify_client=spotify_client,
            rate_limiter=self.rate_limiter,
            cache_manager=cache_manager
        )
        logger.info("Initialized SpotifyFetcher")
        
        # State management
        self._paused = False
        self._paused_lock = threading.Lock()
        
        # Error aggregation
        self._error_log: List[Dict[str, Any]] = []
        self._error_lock = threading.Lock()

        # auth_required hook (silent re-capture before the user is bothered)
        self._auth_required_handler: Optional[Callable[[str], bool]] = None
        self._install_auth_notification_gate()
        
        logger.info("MigrationManager initialized successfully")
    
    def start(self) -> None:
        """Start the migration manager and background worker.
        
        This method:
        1. Starts the background worker thread
        2. Re-queues any migrations interrupted by a crash or restart so they
           continue from the last track written to YouTube (no duplicate
           playlists, already-added tracks skipped)
        3. Logs startup information
        
        Should be called before queueing any migration jobs.
        
        Raises:
            RuntimeError: If manager is already running.
        
        Example:
            >>> manager = MigrationManager(spotify, ytmusic, cache)
            >>> manager.start()  # Now ready to accept jobs
            >>> manager.migrate_playlists(playlists)
        """
        logger.info("Starting MigrationManager...")
        
        # Start background worker
        self.background_worker.start()
        logger.info("Background worker started")
        
        # Resume incomplete migrations (crash recovery): they continue where
        # they left off rather than being marked failed.
        resumed_jobs = self.background_worker.resume_incomplete_migrations(
            migrator_func=self.playlist_migrator.migrate_playlist,
            progress_callback=self._make_resume_progress_wrapper()
        )
        if resumed_jobs:
            logger.info(f"Re-queued {len(resumed_jobs)} interrupted migration(s) to continue")
        else:
            logger.info("No incomplete migrations to resume")
        
        logger.info("MigrationManager started successfully")
    
    def set_progress_callback(
        self,
        progress_callback: Optional[Callable[[str, int, int, str], None]]
    ) -> None:
        """Attach the UI progress callback used for jobs resumed on startup.
        
        Jobs queued through migrate_playlists() carry their own callback; this
        one covers jobs that were re-queued by start() before the UI existed.
        Signature: progress_callback(playlist_name, current, total, track_name,
        matched=0, failed=0).
        """
        self._resume_progress_callback = progress_callback
    
    def _on_throttle_state_change(self, state: Dict[str, Any]) -> None:
        """Receive throttle-state changes from the RateLimiter (worker thread)."""
        with self._throttle_lock:
            self._throttle_state = dict(state)
            callback = self._throttle_callback
        if state.get('throttled'):
            logger.warning(f"Throttled: {state.get('message')}")
        else:
            logger.info("Throttle cleared")
        if callback:
            try:
                callback(dict(state))
            except Exception as e:
                logger.error(f"Throttle callback error: {str(e)}")

    def set_throttle_callback(
        self,
        callback: Optional[Callable[[Dict[str, Any]], None]]
    ) -> None:
        """Attach a callback invoked whenever the throttle state changes.

        The callback receives ``{'throttled', 'reason', 'until', 'message'}``
        (see RateLimiter.get_throttle_state()). Called from the worker thread.
        """
        with self._throttle_lock:
            self._throttle_callback = callback

    def get_throttle_state(self) -> Dict[str, Any]:
        """Current throttle state: ``{'throttled': bool, 'reason': 'rate'|'quota'|None,
        'until': epoch seconds or None, 'message': str}``."""
        getter = getattr(self.rate_limiter, 'get_throttle_state', None)
        if callable(getter):
            state = getter()
            if isinstance(state, dict):
                return state
        with self._throttle_lock:
            return dict(self._throttle_state)

    def _make_resume_progress_wrapper(self) -> Callable:
        """Worker-style progress callback that forwards resumed jobs' progress
        to whatever UI callback is attached at call time."""
        def wrapper(current: int, total: int, track_name: str, matched: int = 0, failed: int = 0):
            callback = self._resume_progress_callback
            if not callback:
                return
            current_job = self.background_worker.get_current_job() or {}
            pname = current_job.get('playlist_name', '')
            try:
                callback(pname, current, total, track_name, matched, failed)
            except Exception as e:
                logger.error(f"Progress callback error for resumed job '{pname}': {str(e)}")
        return wrapper
    
    def stop(self, timeout: float = 30.0) -> None:
        """Stop the migration manager gracefully.
        
        Waits for the current migration job to complete before stopping.
        Does not cancel in-progress migrations - they will finish first.
        
        Args:
            timeout (float): Maximum seconds to wait for worker to stop.
                Defaults to 30 seconds.
        
        Raises:
            TimeoutError: If worker doesn't stop within timeout.
        
        Example:
            >>> manager.stop()  # Wait up to 30s for current job
            >>> manager.stop(timeout=60.0)  # Custom timeout
        """
        logger.info("Stopping MigrationManager...")
        
        # Stop background worker
        self.background_worker.stop(timeout=timeout)
        logger.info("Background worker stopped")

        # Flush persisted rate-limit counters.
        close = getattr(self.rate_limiter, 'close', None)
        if callable(close):
            try:
                close()
            except Exception as e:
                logger.warning(f"Could not close rate limiter cleanly: {str(e)}")
        
        # Log final statistics
        all_jobs = self.background_worker.get_all_jobs(limit=1000)
        completed = sum(1 for job in all_jobs if job['status'] == 'completed')
        failed = sum(1 for job in all_jobs if job['status'] == 'failed')
        
        logger.info(
            f"MigrationManager stopped. "
            f"Final stats: {completed} completed, {failed} failed"
        )
    
    def migrate_playlists(
        self,
        playlists: List[Dict[str, Any]],
        progress_callback: Optional[Callable[[str, int, int, str], None]] = None
    ) -> List[str]:
        """Queue multiple playlists for migration.
        
        For each playlist:
        1. Fetch tracks from Spotify (with caching)
        2. Create migration job
        3. Add to background worker queue
        
        Progress callback signature:
            progress_callback(playlist_name, current, total, track_name, matched=0, failed=0)
        
        Args:
            playlists (List[Dict[str, Any]]): List of playlist dictionaries.
                Each must contain:
                - 'id' (str): Spotify playlist ID
                - 'name' (str): Playlist name
                Optional:
                - 'tracks' (List[Dict]): Pre-fetched tracks (skips fetch)
                - 'top_up_into' (List[str]): YouTube Music playlist ids from an
                  earlier run. The songs go into those playlists instead of a
                  new one; songs already there are skipped (adds use
                  DEDUPE_OPTION_SKIP), so only missing ones are added. Falls
                  back to a new playlist when they no longer exist.
            progress_callback (Optional[Callable]): Progress update callback.
                Called for each track processed: (playlist_name, current, total, track_name)
        
        Returns:
            List[str]: List of job IDs for queued migrations.
        
        Raises:
            ValueError: If playlists list is empty or invalid.
            RuntimeError: If manager is not started or is paused.
        
        Example:
            >>> playlists = [
            ...     {'id': 'sp_123', 'name': 'Rock Classics'},
            ...     {'id': 'sp_456', 'name': 'Chill Vibes'}
            ... ]
            >>> 
            >>> def progress(playlist, current, total, track):
            ...     print(f"{playlist}: {current}/{total} - {track}")
            >>> 
            >>> job_ids = manager.migrate_playlists(playlists, progress)
            >>> print(f"Queued {len(job_ids)} migrations")
        """
        if not playlists:
            raise ValueError("playlists list cannot be empty")
        
        if not self.background_worker.is_running.is_set():
            raise RuntimeError("MigrationManager is not started. Call start() first.")
        
        with self._paused_lock:
            if self._paused:
                raise RuntimeError("Migrations are paused. Call resume_migrations() first.")
        
        logger.info(f"Queueing {len(playlists)} playlists for migration")
        
        job_ids = []
        
        for playlist in playlists:
            # Validate playlist structure
            if 'id' not in playlist or 'name' not in playlist:
                logger.error(f"Invalid playlist structure: {playlist}")
                continue
            
            playlist_id = playlist['id']
            playlist_name = playlist['name']
            
            try:
                # Fetch tracks if not already provided
                if 'tracks' in playlist and playlist['tracks']:
                    tracks = playlist['tracks']
                    logger.info(
                        f"Using pre-fetched tracks for '{playlist_name}': "
                        f"{len(tracks)} tracks"
                    )
                else:
                    logger.info(f"Fetching tracks for '{playlist_name}'...")
                    tracks = self.spotify_fetcher.get_playlist_tracks(playlist_id)
                    logger.info(f"Fetched {len(tracks)} tracks for '{playlist_name}'")
                
                if not tracks:
                    logger.warning(f"Playlist '{playlist_name}' has no tracks, skipping")
                    continue
                
                # Make sure the source tracks are in the tracks table: resume
                # after a restart reloads them from there. Fetched tracks are
                # already cached by SpotifyFetcher; pre-fetched ones are not.
                try:
                    self.cache_manager.cache_tracks(tracks, playlist_id)
                except Exception as e:
                    logger.warning(
                        f"Could not cache tracks for '{playlist_name}' "
                        f"(resume after restart will not be possible): {str(e)}"
                    )
                
                # Create progress wrapper that forwards to user callback
                def create_progress_wrapper(pname: str):
                    def wrapper(current: int, total: int, track_name: str, matched: int = 0, failed: int = 0):
                        if progress_callback:
                            try:
                                progress_callback(pname, current, total, track_name, matched, failed)
                            except Exception as e:
                                logger.error(
                                    f"Progress callback error for '{pname}': {str(e)}"
                                )
                    return wrapper
                
                # Top-up: write into the earlier run's playlists, from track 0.
                resume_state = None
                top_up = [i for i in (playlist.get('top_up_into') or []) if i]
                if top_up:
                    if self._playlists_exist(top_up):
                        resume_state = {'youtube_playlist_ids': top_up, 'top_up': True}
                        logger.info(f"Topping up '{playlist_name}' in {len(top_up)} "
                                    f"existing YouTube Music playlist(s)")
                    else:
                        logger.warning(f"The YouTube Music playlist for '{playlist_name}' is "
                                       f"gone; making a new one instead of topping up")

                # Add job to background worker
                job_id = self.background_worker.add_job(
                    playlist_name=playlist_name,
                    playlist_id=playlist_id,
                    tracks=tracks,
                    migrator_func=self.playlist_migrator.migrate_playlist,
                    progress_callback=create_progress_wrapper(playlist_name),
                    resume_state=resume_state
                )
                
                job_ids.append(job_id)
                logger.info(
                    f"Queued migration job {job_id} for '{playlist_name}' "
                    f"with {len(tracks)} tracks"
                )
            
            except Exception as e:
                error_msg = f"Failed to queue playlist '{playlist_name}': {str(e)}"
                logger.error(error_msg, exc_info=True)
                
                # Add to error log
                with self._error_lock:
                    self._error_log.append({
                        'playlist_id': playlist_id,
                        'playlist_name': playlist_name,
                        'error': str(e),
                        'stage': 'queueing'
                    })
        
        logger.info(f"Successfully queued {len(job_ids)} migration jobs")
        
        # Send notification for batch start
        if job_ids:
            total_playlists = len(job_ids)
            if total_playlists > 1:
                self.notifier.notify_progress_milestone(
                    current=0,
                    total=total_playlists,
                    milestone_type="batch_started"
                )
        
        return job_ids
    
    def get_migration_status(self) -> Dict[str, Any]:
        """Get overall migration status.
        
        Returns comprehensive status including:
        - Total jobs (all time)
        - Completed jobs
        - Failed jobs
        - Queued jobs
        - Current job details
        - Queue size
        - Pause state
        - Error summary
        
        Returns:
            Dict[str, Any]: Status dictionary with keys:
                - total_jobs (int): Total number of jobs created
                - completed_jobs (int): Number of completed jobs
                - failed_jobs (int): Number of failed jobs
                - queued_jobs (int): Number of queued jobs
                - in_progress_jobs (int): Number of jobs currently running
                - current_job (Optional[Dict]): Details of current job or None
                - queue_size (int): Number of jobs waiting in queue
                - is_paused (bool): Whether migrations are paused
                - error_count (int): Total number of errors logged
                - is_running (bool): Whether background worker is running
                - throttle (Dict): Rate-limiter throttle state
                  (throttled, reason, until, message)
                - paused_auth_jobs (int): Jobs waiting for a YouTube Music
                  reconnect (status 'paused_auth')
                - auth_required (bool): True when paused_auth_jobs > 0; the
                  UI/CLI should show "reconnect needed"

        Example:
            >>> status = manager.get_migration_status()
            >>> print(f"Progress: {status['completed_jobs']}/{status['total_jobs']}")
            >>> if status['current_job']:
            ...     print(f"Current: {status['current_job']['playlist_name']}")
        """
        # Get all jobs from database
        all_jobs = self.background_worker.get_all_jobs(limit=1000)
        
        # Count by status
        completed = sum(1 for job in all_jobs if job['status'] == 'completed')
        failed = sum(1 for job in all_jobs if job['status'] == 'failed')
        queued = sum(1 for job in all_jobs if job['status'] == 'queued')
        in_progress = sum(1 for job in all_jobs if job['status'] == 'in_progress')
        paused_auth = sum(1 for job in all_jobs if job['status'] == self.PAUSED_AUTH_STATUS)
        
        # Get current job
        current_job = self.background_worker.get_current_job()
        
        # Get queue size
        queue_size = self.background_worker.job_queue.qsize()
        
        # Get pause state
        with self._paused_lock:
            is_paused = self._paused
        
        # Get error count
        with self._error_lock:
            error_count = len(self._error_log)
        
        status = {
            'total_jobs': len(all_jobs),
            'completed_jobs': completed,
            'failed_jobs': failed,
            'queued_jobs': queued,
            'in_progress_jobs': in_progress,
            'current_job': current_job,
            'queue_size': queue_size,
            'is_paused': is_paused,
            'error_count': error_count,
            'is_running': self.background_worker.is_running.is_set(),
            'throttle': self.get_throttle_state(),
            # Reconnect-needed signal for the UI/CLI ("YouTube Music sign-in
            # expired — reconnect to resume"). Derived from the job table so it
            # is correct across restarts, not just for this process.
            'paused_auth_jobs': paused_auth,
            'auth_required': paused_auth > 0,
        }

        return status

    # Job statuses after which a job will never do more work.
    TERMINAL_STATUSES = ('completed', 'failed')

    # Text of the errors YouTube Music gives for a playlist that no longer exists.
    _GONE_MARKERS = ("404", "not found", "does not exist", "doesn't exist", "unavailable")

    def _playlists_exist(self, youtube_playlist_ids: List[str]) -> bool:
        """True unless YouTube Music clearly says one of them is gone (deleted
        by the user since). Any other problem counts as "exists": topping up
        an existing playlist is safer than silently making a duplicate, and an
        auth problem will pause the job on its first write anyway."""
        for pid in youtube_playlist_ids:
            try:
                self.rate_limiter.check_limit()
                self.ytmusic_client.get_playlist(pid, limit=1)
                self.rate_limiter.record_request()
            except Exception as e:  # noqa: BLE001 - classified below
                if any(m in str(e).lower() for m in self._GONE_MARKERS):
                    logger.info(f"YouTube Music playlist {pid} is gone: {e}")
                    return False
                logger.warning(f"Could not check YouTube Music playlist {pid} ({e}); "
                               f"assuming it still exists")
        return True

    def get_already_migrated(self, playlist_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """Which of these Spotify playlists were already migrated.

        Data for the "Already moved" badge. Migrating again is still allowed
        (it creates a new destination playlist); nothing here blocks it.

        Returns:
            ``{spotify_playlist_id: {completed, completed_at,
            youtube_playlist_ids, run_count, all_youtube_playlist_ids}}`` with
            one entry per requested id, read from completed rows of the job
            table. ``completed_at`` and ``youtube_playlist_ids`` describe the
            latest completed run.
        """
        return self.background_worker.get_completed_migrations(playlist_ids)

    def get_batch_progress(self, job_ids: List[str]) -> Dict[str, Any]:
        """Aggregate progress for one run's jobs (read-only, from the job rows).

        The UI queues N playlists and gets back N job ids; this sums their
        persisted ``processed_tracks``/``total_tracks``/``matched_tracks``/
        ``failed_tracks`` so a multi-playlist run has one progress bar and one
        "is the whole batch done?" answer (contract §4.3, multi-playlist
        completion). Per-track callbacks are per playlist and cannot answer
        that; the job table can, and it is also correct for jobs resumed after
        a restart.

        ``all_done`` is True only when every job is ``completed`` or
        ``failed``. A ``paused_auth`` job (reconnect needed) or a job that is
        ``in_progress`` while the rate limiter holds it back is NOT done; the
        ``auth_required`` and ``throttle`` keys say why the batch is waiting.

        Args:
            job_ids: Job ids returned by ``migrate_playlists()``. Unknown ids
                are skipped.

        Returns:
            Dict with keys: ``total_jobs``, ``completed_jobs``, ``failed_jobs``,
            ``in_progress_jobs``, ``queued_jobs``, ``paused_auth_jobs``,
            ``processed_tracks``, ``total_tracks``, ``matched_tracks``,
            ``failed_tracks``, ``playlists_created`` (destination playlists
            incl. shards), ``all_done``, ``auth_required``, ``throttle`` and
            ``jobs`` (per-job dicts: ``job_id``, ``playlist_name``, ``status``,
            ``processed_tracks``, ``total_tracks``, ``matched_tracks``,
            ``failed_tracks``, ``youtube_playlist_ids``, ``error_message``,
            plus ``playlist_id``, ``created_at``, ``started_at``,
            ``completed_at``), and ``started_at`` / ``finished_at`` /
            ``duration_seconds`` for the whole batch. These come from the
            persisted job rows (earliest ``created_at`` to latest
            ``completed_at``, or to now while still running), so a job
            resumed after a restart reports its true wall-clock span rather
            than only this process's time. ``duration_seconds`` is None when
            no job has a usable timestamp.
        """
        jobs: List[Dict[str, Any]] = []
        for job_id in job_ids or []:
            try:
                row = self.background_worker.get_job_status(job_id)
            except ValueError:
                logger.warning(f"Batch progress: job {job_id} not found, skipping")
                continue
            except Exception as e:
                logger.error(f"Batch progress: could not read job {job_id}: {str(e)}")
                continue
            jobs.append({
                'job_id': job_id,
                'playlist_id': row.get('playlist_id') or '',
                'created_at': row.get('created_at'),
                'started_at': row.get('started_at'),
                'completed_at': row.get('completed_at'),
                'playlist_name': row.get('playlist_name') or '',
                'status': row.get('status') or 'unknown',
                'processed_tracks': int(row.get('progress') or 0),
                'total_tracks': int(row.get('total') or 0),
                'matched_tracks': int(row.get('matched_tracks') or 0),
                'failed_tracks': int(row.get('failed_tracks') or 0),
                'youtube_playlist_ids': list(row.get('youtube_playlist_ids') or []),
                'error_message': row.get('error_message'),
            })

        def count(status: str) -> int:
            return sum(1 for j in jobs if j['status'] == status)

        completed = count('completed')
        failed = count('failed')
        terminal = completed + failed
        all_done = len(jobs) > 0 and terminal == len(jobs)
        paused_auth = count(self.PAUSED_AUTH_STATUS)

        started_at, finished_at, duration = self._batch_span(jobs, all_done)

        return {
            'started_at': started_at,
            'finished_at': finished_at,
            'duration_seconds': duration,
            'total_jobs': len(jobs),
            'completed_jobs': completed,
            'failed_jobs': failed,
            'in_progress_jobs': count('in_progress'),
            'queued_jobs': count('queued'),
            'paused_auth_jobs': paused_auth,
            # A completed job's processed count equals its total; a failed job
            # keeps whatever it reached. Both count towards "done" for the bar.
            'processed_tracks': sum(
                j['total_tracks'] if j['status'] == 'completed' else j['processed_tracks']
                for j in jobs
            ),
            'total_tracks': sum(j['total_tracks'] for j in jobs),
            'matched_tracks': sum(j['matched_tracks'] for j in jobs),
            'failed_tracks': sum(j['failed_tracks'] for j in jobs),
            'playlists_created': sum(len(j['youtube_playlist_ids']) for j in jobs),
            'all_done': all_done,
            'auth_required': paused_auth > 0,
            'throttle': self.get_throttle_state(),
            'jobs': jobs,
        }

    @staticmethod
    def _parse_ts(value: Any) -> Optional[datetime]:
        """Parse a job-row timestamp (sqlite stores datetimes as text)."""
        if isinstance(value, datetime):
            return value
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None

    @classmethod
    def _batch_span(cls, jobs: List[Dict[str, Any]], all_done: bool):
        """(started_at, finished_at, seconds) for a batch of job dicts."""
        starts = [t for t in (cls._parse_ts(j.get('created_at')) for j in jobs) if t]
        if not starts:
            return None, None, None
        start = min(starts)
        end = None
        if all_done:
            ends = [t for t in (cls._parse_ts(j.get('completed_at')) for j in jobs) if t]
            end = max(ends) if ends else None
        elapsed_to = end or datetime.now()
        return start, end, max(0.0, (elapsed_to - start).total_seconds())

    def get_active_job_ids(self) -> List[str]:
        """Job ids that still have work to do: queued, in_progress or
        paused_auth (read-only, from the job table).

        Lets the progress screen track jobs that were re-queued at launch by
        ``start()``, where no UI callback is attached.
        """
        return self.background_worker.get_active_job_ids()

    def get_failed_tracks(
        self,
        playlist_id: Optional[str] = None,
        job_ids: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """Persisted failed tracks (name + reason), surviving resumes/restarts.

        Args:
            playlist_id: Only this source playlist.
            job_ids: Only the playlists of these jobs. Ignored when
                ``playlist_id`` is given. With neither, every failure.

        Returns:
            Dicts from ``CacheManager.get_failed_tracks`` plus ``playlist_name``
            when it can be resolved from the job table.
        """
        names: Dict[str, str] = {}
        try:
            for job in self.background_worker.get_all_jobs(limit=1000):
                names.setdefault(job.get('playlist_id'), job.get('playlist_name'))
        except Exception as e:
            logger.warning(f"Could not resolve playlist names for failures: {str(e)}")

        if playlist_id:
            wanted = [playlist_id]
        elif job_ids:
            wanted = []
            for job_id in job_ids:
                try:
                    pid = self.background_worker.get_job_status(job_id).get('playlist_id')
                except Exception:
                    continue
                if pid and pid not in wanted:
                    wanted.append(pid)
        else:
            wanted = [None]

        result: List[Dict[str, Any]] = []
        for pid in wanted:
            for item in self.cache_manager.get_failed_tracks(pid):
                item['playlist_name'] = names.get(item['playlist_id']) or ''
                result.append(item)
        return result

    def set_auth_required_handler(self, handler: Optional[Callable[[str], bool]]) -> None:
        """Register ``handler(playlist_name) -> handled`` for ``auth_required``.

        Fired once per outage (when the worker parks the first job as
        ``paused_auth``), on its own daemon thread so the worker is never
        blocked. The handler attempts a silent re-capture; if it returns True
        the OS "reconnect" notification is suppressed, otherwise (False, or it
        raised) the notification fires as before. With no handler nothing
        changes. Pass None to clear.
        """
        self._auth_required_handler = handler

    def _install_auth_notification_gate(self) -> None:
        """Route the worker's per-outage notification through the handler.

        BackgroundWorker calls ``notifier.notify_auth_required`` exactly once
        per outage; wrapping it avoids editing the worker.
        """
        original = self.notifier.notify_auth_required

        def gated(*args, **kwargs):
            handler = self._auth_required_handler
            if handler is None:
                return original(*args, **kwargs)
            name = kwargs.get('playlist_name') or (args[0] if args else '')

            def run():
                try:
                    handled = bool(handler(name))
                except Exception:
                    logger.exception("auth_required handler failed")
                    handled = False
                if not handled:
                    try:
                        original(*args, **kwargs)
                    except Exception:
                        logger.exception("Auth-required notification failed")

            threading.Thread(target=run, name="auth-required", daemon=True).start()

        self.notifier.notify_auth_required = gated

    def accept_captured_client(self, new_client: YTMusic) -> List[str]:
        """Accept a freshly captured, already identity-verified client.

        If jobs are parked as ``paused_auth`` this is
        :meth:`reauthenticate_youtube` (swap + resume). Otherwise the client is
        only swapped in (no spurious resume) and ``[]`` returned.
        """
        if new_client is None:
            raise ValueError("new_client cannot be None")
        if self.background_worker.is_auth_required():
            return self.reauthenticate_youtube(new_client)
        self.ytmusic_client = new_client
        self.playlist_migrator.set_client(new_client)
        self.youtube_searcher.set_client(new_client)
        return []

    def reauthenticate_youtube(self, new_client: YTMusic) -> List[str]:
        """Swap in a refreshed YouTube Music client and resume auth-paused jobs.

        **This is the seam the Native-Messaging re-capture layer calls**
        (contract §4.1 / §4.3). When a job hits a 401/403 or a silent sign-out,
        the engine raises ``YouTubeAuthError`` → ``BackgroundWorker`` parks the
        job as ``paused_auth`` → ``Notifier`` tells the user. The capture
        extension (silently while the browser is open, otherwise after a
        one-click prompt) re-reads the music.youtube.com cookies, the bridge
        builds a fresh ``YTMusic`` client from them, and calls this method.
        Nothing else is required: the client is injected into the existing
        searcher and migrator (no reconstruction, cache/rate limiter intact)
        and every ``paused_auth`` job is re-queued through the regular resume
        path, continuing from the last track written to YouTube.

        Args:
            new_client (YTMusic): Authenticated client built from the
                re-captured session.

        Returns:
            List[str]: Job IDs that were resumed.

        Raises:
            ValueError: If new_client is None.

        Example:
            >>> fresh = YTMusic(auth=headers_from_extension)
            >>> resumed = manager.reauthenticate_youtube(fresh)
            >>> manager.get_migration_status()['auth_required']
            False
        """
        if new_client is None:
            raise ValueError("new_client cannot be None")

        logger.info("Re-authenticating YouTube Music: swapping client into searcher/migrator")
        self.ytmusic_client = new_client
        # The migrator forwards to its searcher; call the searcher too so the
        # swap holds even if the migrator was replaced with something simpler.
        self.playlist_migrator.set_client(new_client)
        self.youtube_searcher.set_client(new_client)

        resumed = self.background_worker.resume_auth_paused_jobs(
            migrator_func=self.playlist_migrator.migrate_playlist,
            progress_callback=self._make_resume_progress_wrapper()
        )
        if resumed:
            logger.info(f"Resumed {len(resumed)} auth-paused migration(s)")
        else:
            logger.info("No auth-paused migrations to resume")
        return list(resumed)

    def is_auth_required(self) -> bool:
        """True when at least one job is parked as ``paused_auth`` and a YouTube
        Music reconnect (``reauthenticate_youtube``) is needed to continue."""
        return self.get_migration_status()['auth_required']
    
    def pause_migrations(self) -> None:
        """Pause migrations after current job completes.
        
        Sets pause flag - no new jobs will start processing after the current
        job finishes. Does not interrupt the currently running job.
        
        Jobs remain in the queue and can be resumed with resume_migrations().
        
        Note: This is a soft pause - the background worker continues running
        but won't process new jobs from the queue.
        
        Raises:
            RuntimeError: If manager is not started.
        
        Example:
            >>> manager.pause_migrations()
            >>> # Current job finishes, then pauses
            >>> manager.resume_migrations()  # Continue processing
        """
        if not self.background_worker.is_running.is_set():
            raise RuntimeError("MigrationManager is not started")
        
        with self._paused_lock:
            if self._paused:
                logger.warning("Migrations are already paused")
                return
            
            self._paused = True
            logger.info("Migrations paused - current job will complete, then pause")
        
        # Note: Actual pause implementation would require modifying BackgroundWorker
        # to check a pause flag before processing next job. For now, this is a
        # state flag that can be checked by migrate_playlists().
        
        logger.warning(
            "Note: pause_migrations() sets flag but BackgroundWorker "
            "will continue processing queued jobs. To fully implement, "
            "modify BackgroundWorker._worker_loop to check pause flag."
        )
    
    def resume_migrations(self) -> None:
        """Resume migrations after being paused.
        
        Clears the pause flag, allowing background worker to process
        queued jobs again.
        
        Raises:
            RuntimeError: If manager is not started.
        
        Example:
            >>> manager.pause_migrations()
            >>> # ... later ...
            >>> manager.resume_migrations()  # Continue processing queue
        """
        if not self.background_worker.is_running.is_set():
            raise RuntimeError("MigrationManager is not started")
        
        with self._paused_lock:
            if not self._paused:
                logger.warning("Migrations are not paused")
                return
            
            self._paused = False
            logger.info("Migrations resumed - processing will continue")
    
    def cancel_all(self, force: bool = False) -> int:
        """Cancel all queued migrations and clear the queue.
        
        WARNING: This will discard all queued jobs. In-progress job will
        complete first, but all waiting jobs will be lost.
        
        Args:
            force (bool): If True, skip confirmation and force cancellation.
                Defaults to False (requires confirmation).
        
        Returns:
            int: Number of jobs cancelled.
        
        Raises:
            RuntimeError: If manager is not started.
            ValueError: If force=False (caller must confirm cancellation).
        
        Example:
            >>> # With confirmation
            >>> try:
            ...     count = manager.cancel_all(force=False)
            ... except ValueError:
            ...     if user_confirms("Cancel all migrations?"):
            ...         count = manager.cancel_all(force=True)
            >>> 
            >>> # Direct cancellation
            >>> count = manager.cancel_all(force=True)
            >>> print(f"Cancelled {count} jobs")
        """
        if not self.background_worker.is_running.is_set():
            raise RuntimeError("MigrationManager is not started")
        
        if not force:
            raise ValueError(
                "Cancellation requires confirmation. "
                "Call cancel_all(force=True) to proceed, or prompt user first."
            )
        
        # Count jobs in queue before clearing
        queue_size = self.background_worker.job_queue.qsize()
        
        if queue_size == 0:
            logger.info("No jobs to cancel - queue is empty")
            return 0
        
        logger.warning(f"Cancelling {queue_size} queued migrations...")
        
        # Clear the queue
        with self.background_worker.job_queue.mutex:
            self.background_worker.job_queue.queue.clear()
        
        logger.info(f"Cancelled {queue_size} migrations - queue cleared")
        
        return queue_size
    
    def get_error_log(self) -> List[Dict[str, Any]]:
        """Get aggregated error log from all migrations.
        
        Returns list of error dictionaries containing:
        - playlist_id: Spotify playlist ID
        - playlist_name: Playlist name
        - error: Error message
        - stage: Migration stage where error occurred
        
        Returns:
            List[Dict[str, Any]]: List of error records.
        
        Example:
            >>> errors = manager.get_error_log()
            >>> for error in errors:
            ...     print(f"{error['playlist_name']}: {error['error']}")
        """
        with self._error_lock:
            # Return copy to prevent external modification
            return self._error_log.copy()
    
    def clear_error_log(self) -> int:
        """Clear the error log.
        
        Returns:
            int: Number of errors cleared.
        
        Example:
            >>> count = manager.clear_error_log()
            >>> print(f"Cleared {count} errors")
        """
        with self._error_lock:
            count = len(self._error_log)
            self._error_log.clear()
            logger.info(f"Cleared {count} errors from error log")
            return count
    
    def get_all_jobs(
        self,
        status: Optional[str] = None,
        limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Get all migration jobs with optional filtering.
        
        Convenience wrapper around BackgroundWorker.get_all_jobs().
        
        Args:
            status (Optional[str]): Filter by status (queued, in_progress,
                completed, failed). If None, returns all jobs.
            limit (int): Maximum number of jobs to return. Defaults to 100.
        
        Returns:
            List[Dict[str, Any]]: List of job status dictionaries.
        
        Example:
            >>> # Get all completed jobs
            >>> completed = manager.get_all_jobs(status='completed')
            >>> 
            >>> # Get recent 50 jobs
            >>> recent = manager.get_all_jobs(limit=50)
        """
        return self.background_worker.get_all_jobs(status=status, limit=limit)
    
    def clear_old_jobs(self, days_old: int = 30) -> int:
        """Clear completed and failed jobs older than specified days.
        
        Convenience wrapper around BackgroundWorker.clear_completed_jobs().
        
        Args:
            days_old (int): Remove jobs older than this many days. Defaults to 30.
        
        Returns:
            int: Number of jobs removed.
        
        Example:
            >>> # Clear jobs older than 30 days
            >>> count = manager.clear_old_jobs()
            >>> 
            >>> # Clear jobs older than 7 days
            >>> count = manager.clear_old_jobs(days_old=7)
            >>> print(f"Cleared {count} old jobs")
        """
        count = self.background_worker.clear_completed_jobs(days_old=days_old)
        logger.info(f"Cleared {count} jobs older than {days_old} days")
        return count
