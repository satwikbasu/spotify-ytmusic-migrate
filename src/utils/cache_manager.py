"""SQLite Cache Manager Module.

This module provides SQLite-based caching for playlists, tracks, and match results
to minimize API calls and improve performance.
"""

import os
import json
import sqlite3
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta

from config import app_config


# Configure logging
logger = logging.getLogger(__name__)


def _json_or_none(text: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(text) if text else None
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class CacheManager:
    """SQLite-based cache manager for playlist and track data.
    
    This class manages a SQLite database cache for:
    - Playlists with metadata and fetch timestamps
    - Tracks with full metadata and JSON-encoded artists
    - Match results linking Spotify tracks to YouTube videos
    
    The cache supports expiration policies for both playlists (hours) and
    matches (days) to ensure data freshness while reducing API calls.
    
    Schema:
        playlists:
            - id (TEXT PRIMARY KEY): Spotify playlist ID
            - name (TEXT): Playlist name
            - tracks_count (INTEGER): Number of tracks
            - image_url (TEXT): Cover image URL
            - last_fetched (TIMESTAMP): When playlist was last cached
            
        tracks (primary key: spotify_id + playlist_id):
            - spotify_id (TEXT): Spotify track ID
            - playlist_id (TEXT): Associated playlist ID
            - position (INTEGER): Index of the track in its source playlist
            - name (TEXT): Track name
            - artists (TEXT): JSON-encoded list of artist names
            - album (TEXT): Album name
            - duration_ms (INTEGER): Track duration in milliseconds
            - isrc (TEXT): International Standard Recording Code
            
        match_cache:
            - spotify_id (TEXT PRIMARY KEY): Spotify track ID
            - youtube_video_id (TEXT): Matched YouTube video ID
            - confidence (REAL): Match confidence score (0.0-1.0)
            - matched_at (TIMESTAMP): When match was cached

        failed_tracks (primary key: playlist_id + spotify_id):
            - playlist_id (TEXT): Source Spotify playlist ID
            - spotify_id (TEXT): Spotify track ID (``name:<title>`` if the
              track had no id)
            - name (TEXT): Track name
            - artists (TEXT): JSON-encoded list of artist names
            - reason (TEXT): Why the track could not be migrated
            - position (INTEGER): 1-based index in the source playlist (0 = unknown)
            - failed_at (TIMESTAMP): When the failure was recorded
    
    Attributes:
        db_path (str): Path to the SQLite database file.
        connection (sqlite3.Connection): Database connection.
    """
    
    DEFAULT_DB_PATH = app_config.CACHE_DB_PATH
    
    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        """Initialize the cache manager and create tables.
        
        Args:
            db_path (str): Path to SQLite database file. Supports ~ for home directory.
                Defaults to ~/.ferry/cache.db.
                
        Raises:
            sqlite3.Error: If database connection or table creation fails.
        """
        # Expand user home directory
        self.db_path = os.path.expanduser(db_path)
        
        # Create parent directory if it doesn't exist
        db_dir = os.path.dirname(self.db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir, mode=0o700)
            logger.info(f"Created cache directory: {db_dir}")
        
        try:
            # Create database connection with thread safety enabled
            self.connection = sqlite3.connect(self.db_path, check_same_thread=False)
            self.connection.row_factory = sqlite3.Row  # Enable column access by name
            
            logger.info(f"Connected to cache database: {self.db_path}")
            
            # Create tables
            self.create_tables()
            
        except sqlite3.Error as e:
            logger.error(f"Failed to initialize cache database: {str(e)}")
            raise
    
    def create_tables(self) -> None:
        """Create database tables and indexes if they don't exist.
        
        Creates three tables: playlists, tracks, and match_cache.
        Also creates indexes on frequently queried columns for performance.
        
        Raises:
            sqlite3.Error: If table or index creation fails.
        """
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                # Create playlists table
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS playlists (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        tracks_count INTEGER DEFAULT 0,
                        image_url TEXT,
                        last_fetched TIMESTAMP NOT NULL
                    )
                """)
                
                # Create tracks table. The key is (spotify_id, playlist_id) so a
                # track that appears in several playlists is kept for each of
                # them, and `position` preserves source order so a resumed job
                # walks the playlist in the same order it was first fetched.
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS tracks (
                        spotify_id TEXT NOT NULL,
                        playlist_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        artists TEXT NOT NULL,
                        album TEXT,
                        duration_ms INTEGER,
                        isrc TEXT,
                        position INTEGER DEFAULT 0,
                        PRIMARY KEY (spotify_id, playlist_id),
                        FOREIGN KEY (playlist_id) REFERENCES playlists(id)
                    )
                """)
                self._migrate_tracks_table(cursor)

                # Create match_cache table
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS match_cache (
                        spotify_id TEXT PRIMARY KEY,
                        youtube_video_id TEXT NOT NULL,
                        confidence REAL NOT NULL,
                        matched_at TIMESTAMP NOT NULL
                    )
                """)
                
                # Per-track failure detail (owner decision, contract 4.6). Kept
                # in its own table so it survives restarts/resumes and so the
                # tracks-table key migration above is not disturbed.
                self._ensure_failed_tracks_table(cursor)
                self._ensure_library_snapshot_table(cursor)
                self._expire_matches_from_older_matchers(cursor)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS unreadable_playlists (
                        playlist_id TEXT PRIMARY KEY,
                        reason TEXT NOT NULL,
                        seen_at TIMESTAMP NOT NULL
                    )
                """)

                # Create indexes for performance
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tracks_spotify_id 
                    ON tracks(spotify_id)
                """)
                
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tracks_playlist_id 
                    ON tracks(playlist_id)
                """)
                
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_match_cache_spotify_id 
                    ON match_cache(spotify_id)
                """)
                
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_playlists_last_fetched 
                    ON playlists(last_fetched)
                """)
                
                logger.info("Database tables and indexes created successfully")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to create tables: {str(e)}")
            raise

    @staticmethod
    def _migrate_tracks_table(cursor: sqlite3.Cursor) -> None:
        """Upgrade a pre-existing `tracks` table in place, keeping its rows.

        Older databases keyed `tracks` on spotify_id alone (so a track in two
        playlists overwrote itself) and had no `position` column. Detect that
        shape and rebuild the table with the new key, copying every row. A
        database already on the new shape is left untouched.
        """
        cursor.execute("PRAGMA table_info(tracks)")
        info = cursor.fetchall()
        columns = {row[1] for row in info}
        pk_columns = {row[1] for row in info if row[5]}  # row[5] = pk ordinal

        if 'position' in columns and pk_columns == {'spotify_id', 'playlist_id'}:
            return

        logger.info("Upgrading tracks table to composite key with position column")
        cursor.execute("ALTER TABLE tracks RENAME TO tracks_legacy")
        cursor.execute("""
            CREATE TABLE tracks (
                spotify_id TEXT NOT NULL,
                playlist_id TEXT NOT NULL,
                name TEXT NOT NULL,
                artists TEXT NOT NULL,
                album TEXT,
                duration_ms INTEGER,
                isrc TEXT,
                position INTEGER DEFAULT 0,
                PRIMARY KEY (spotify_id, playlist_id),
                FOREIGN KEY (playlist_id) REFERENCES playlists(id)
            )
        """)
        position_expr = "position" if 'position' in columns else "rowid"
        cursor.execute(f"""
            INSERT OR IGNORE INTO tracks
                (spotify_id, playlist_id, name, artists, album, duration_ms, isrc, position)
            SELECT spotify_id, playlist_id, name, artists, album, duration_ms, isrc, {position_expr}
            FROM tracks_legacy
        """)
        cursor.execute("DROP TABLE tracks_legacy")

    @staticmethod
    def _expire_matches_from_older_matchers(cursor: sqlite3.Cursor) -> None:
        """Clear match_cache when TrackMatcher.MATCHER_VERSION changed (see
        there). History, failures and the library list are kept."""
        from src.matchers.track_matcher import MATCHER_VERSION
        cursor.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        row = cursor.execute("SELECT value FROM meta WHERE key = 'matcher_version'").fetchone()
        if row is None or row[0] != str(MATCHER_VERSION):
            cursor.execute("DELETE FROM match_cache")
            cursor.execute("INSERT OR REPLACE INTO meta VALUES ('matcher_version', ?)",
                           (str(MATCHER_VERSION),))
            logger.info(f"Song matching changed (version {MATCHER_VERSION}): earlier matches "
                        f"will be searched again")

    @staticmethod
    def _ensure_library_snapshot_table(cursor: sqlite3.Cursor) -> None:
        """The playlist list Choose shows, so a restart does not re-read the
        whole Spotify library. One row per Spotify account and Liked Songs
        preference (the two lists differ). New table; nothing else changes."""
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS library_snapshots (
                user_id TEXT NOT NULL,
                include_liked INTEGER NOT NULL,
                items TEXT NOT NULL,
                fetched_at TIMESTAMP NOT NULL,
                PRIMARY KEY (user_id, include_liked)
            )
        """)

    def save_library_snapshot(self, user_id: str, include_liked: bool,
                              items: List[Dict[str, Any]]) -> None:
        """Remember a freshly fetched playlist list for ``user_id``."""
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT OR REPLACE INTO library_snapshots VALUES (?, ?, ?, ?)",
                    (user_id, int(bool(include_liked)), json.dumps(items),
                     datetime.now().isoformat()))
        except (sqlite3.Error, TypeError, ValueError) as e:
            logger.warning(f"Could not save the library snapshot: {e}")

    def get_library_snapshot(self, user_id: str, include_liked: bool,
                             max_age_days: float = 7) -> Optional[Dict[str, Any]]:
        """``{"items": [...], "fetched_at": datetime}`` or None when missing,
        older than ``max_age_days`` or unreadable."""
        try:
            row = self.connection.execute(
                "SELECT items, fetched_at FROM library_snapshots "
                "WHERE user_id = ? AND include_liked = ?",
                (user_id, int(bool(include_liked)))).fetchone()
            if row is None:
                return None
            fetched_at = datetime.fromisoformat(row["fetched_at"])
            if datetime.now() - fetched_at > timedelta(days=max_age_days):
                return None
            items = json.loads(row["items"])
            if not isinstance(items, list):
                return None
            return {"items": items, "fetched_at": fetched_at}
        except (sqlite3.Error, ValueError, TypeError) as e:
            logger.warning(f"Could not read the library snapshot: {e}")
            return None

    def mark_playlist_unreadable(self, playlist_id: str, reason: str) -> None:
        """Spotify refused this playlist's songs (see SpotifyFetcher.last_unreadable)."""
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT OR REPLACE INTO unreadable_playlists VALUES (?, ?, ?)",
                    (playlist_id, reason, datetime.now().isoformat()))
        except sqlite3.Error as e:
            logger.warning(f"Could not remember an unreadable playlist: {e}")

    def get_unreadable_playlists(self) -> Dict[str, str]:
        try:
            return {r[0]: r[1] for r in self.connection.execute(
                "SELECT playlist_id, reason FROM unreadable_playlists")}
        except sqlite3.Error:
            return {}

    def clear_unreadable_playlists(self) -> None:
        try:
            with self.connection:
                self.connection.execute("DELETE FROM unreadable_playlists")
        except sqlite3.Error as e:
            logger.warning(f"Could not clear unreadable playlists: {e}")

    def clear_library_snapshots(self) -> None:
        try:
            with self.connection:
                self.connection.execute("DELETE FROM library_snapshots")
        except sqlite3.Error as e:
            logger.warning(f"Could not clear library snapshots: {e}")

    @staticmethod
    def _ensure_failed_tracks_table(cursor: sqlite3.Cursor) -> None:
        """Create the ``failed_tracks`` table if missing (idempotent).

        A brand-new table, so there is nothing to convert on older databases:
        every existing table and row is left untouched.
        """
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS failed_tracks (
                playlist_id TEXT NOT NULL,
                spotify_id TEXT NOT NULL,
                name TEXT NOT NULL,
                artists TEXT NOT NULL DEFAULT '[]',
                reason TEXT NOT NULL,
                position INTEGER DEFAULT 0,
                failed_at TIMESTAMP NOT NULL,
                PRIMARY KEY (playlist_id, spotify_id)
            )
        """)
        # resolved_at: set when a later run matched the track. The row is kept
        # as history instead of being deleted. Added in place for older files.
        cursor.execute("PRAGMA table_info(failed_tracks)")
        columns = {row[1] for row in cursor.fetchall()}
        if 'resolved_at' not in columns:
            cursor.execute("ALTER TABLE failed_tracks ADD COLUMN resolved_at TIMESTAMP")
        # candidate: the closest YouTube result a miss saw (JSON), shown on
        # Done so the user can judge it. Added in place for older files.
        if 'candidate' not in columns:
            cursor.execute("ALTER TABLE failed_tracks ADD COLUMN candidate TEXT")
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_failed_tracks_playlist_id
            ON failed_tracks(playlist_id)
        """)

    def record_failed_track(
        self,
        playlist_id: str,
        track: Dict[str, Any],
        reason: str,
        position: int = 0,
        candidate: Optional[Dict[str, Any]] = None
    ) -> None:
        """Persist one failed track (upsert, so a re-run of the same track
        after a resume replaces its row instead of duplicating it).

        Args:
            playlist_id: Source Spotify playlist ID.
            track: Spotify track dict (``id``, ``name``, ``artists``).
            reason: Human-readable failure reason.
            position: 1-based index in the source playlist (0 if unknown).
            candidate: The closest YouTube result seen (``video_id``, ``title``,
                ``artist``), or None.

        Raises:
            ValueError: If playlist_id is empty.
            sqlite3.Error: If the database write fails.
        """
        if not playlist_id:
            raise ValueError("Playlist ID is required")
        name = track.get('name') or 'Unknown'
        spotify_id = track.get('id') or f"name:{name}"
        try:
            with self.connection:
                self.connection.execute("""
                    INSERT INTO failed_tracks
                        (playlist_id, spotify_id, name, artists, reason, position, failed_at,
                         candidate)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(playlist_id, spotify_id) DO UPDATE SET
                        name = excluded.name,
                        artists = excluded.artists,
                        reason = excluded.reason,
                        position = excluded.position,
                        failed_at = excluded.failed_at,
                        candidate = excluded.candidate,
                        resolved_at = NULL
                """, (
                    playlist_id, spotify_id, name,
                    json.dumps(track.get('artists') or []),
                    reason or 'Unknown error', int(position or 0), datetime.now(),
                    json.dumps(candidate) if candidate else None
                ))
        except sqlite3.Error as e:
            logger.error(f"Failed to record failed track: {str(e)}")
            raise

    def resolve_failed_track(self, playlist_id: str, spotify_id: str) -> None:
        """Mark a recorded failure as resolved (a later run matched the track).

        The row is kept as history; ``get_failed_tracks`` stops listing it.
        No-op when there is no such row.
        """
        if not playlist_id or not spotify_id:
            return
        try:
            with self.connection:
                self.connection.execute(
                    "UPDATE failed_tracks SET resolved_at = ? "
                    "WHERE playlist_id = ? AND spotify_id = ? AND resolved_at IS NULL",
                    (datetime.now(), playlist_id, spotify_id)
                )
        except sqlite3.Error as e:
            logger.error(f"Failed to resolve failed track: {str(e)}")
            raise

    def get_failed_tracks(
        self,
        playlist_id: Optional[str] = None,
        include_resolved: bool = False
    ) -> List[Dict[str, Any]]:
        """Failed tracks for one playlist (or all playlists when None).

        By default only outstanding failures; ``include_resolved=True`` also
        returns earlier failures a later run fixed (with ``resolved_at`` set).

        Returns:
            List of dicts: ``playlist_id``, ``spotify_id``, ``name``,
            ``artists`` (list), ``artist`` (comma-joined), ``reason``,
            ``position``, ``failed_at``; ordered by playlist then source position.
        """
        try:
            cursor = self.connection.cursor()
            sql = (
                "SELECT playlist_id, spotify_id, name, artists, reason, position, "
                "failed_at, resolved_at, candidate FROM failed_tracks"
            )
            where: List[str] = []
            params: tuple = ()
            if playlist_id:
                where.append("playlist_id = ?")
                params = (playlist_id,)
            if not include_resolved:
                where.append("resolved_at IS NULL")
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY playlist_id, position ASC, rowid ASC"
            cursor.execute(sql, params)
            result = []
            for row in cursor.fetchall():
                try:
                    artists = json.loads(row['artists'])
                except (TypeError, ValueError):
                    artists = []
                result.append({
                    'playlist_id': row['playlist_id'],
                    'spotify_id': row['spotify_id'],
                    'name': row['name'],
                    'artists': artists,
                    'artist': ', '.join(str(a) for a in artists),
                    'reason': row['reason'],
                    'position': row['position'],
                    'failed_at': row['failed_at'],
                    'resolved_at': row['resolved_at'],
                    'candidate': _json_or_none(row['candidate']),
                })
            return result
        except sqlite3.Error as e:
            logger.error(f"Failed to read failed tracks: {str(e)}")
            raise

    def clear_failed_tracks(self, playlist_id: str) -> None:
        """Delete every recorded failure for a playlist (explicit reset only;
        a new migration run does not call this, it keeps the history)."""
        if not playlist_id:
            return
        try:
            with self.connection:
                self.connection.execute(
                    "DELETE FROM failed_tracks WHERE playlist_id = ?", (playlist_id,)
                )
        except sqlite3.Error as e:
            logger.error(f"Failed to clear failed tracks: {str(e)}")
            raise

    def cache_playlist(self, playlist: Dict[str, Any]) -> None:
        """Cache playlist metadata.
        
        Inserts or updates playlist information in the cache with current timestamp.
        
        Args:
            playlist (Dict[str, Any]): Playlist dictionary containing:
                - id: Spotify playlist ID
                - name: Playlist name
                - tracks_count: Number of tracks
                - image_url: Cover image URL (optional)
                
        Raises:
            ValueError: If required fields are missing.
            sqlite3.Error: If database operation fails.
        """
        if not playlist.get('id'):
            raise ValueError("Playlist ID is required")
        if not playlist.get('name'):
            raise ValueError("Playlist name is required")
        
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                cursor.execute("""
                    INSERT OR REPLACE INTO playlists 
                    (id, name, tracks_count, image_url, last_fetched)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    playlist.get('id'),
                    playlist.get('name'),
                    playlist.get('tracks_count', 0),
                    playlist.get('image_url'),
                    datetime.now()
                ))
                
                logger.debug(f"Cached playlist: {playlist.get('name')} ({playlist.get('id')})")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to cache playlist: {str(e)}")
            raise
    
    def cache_tracks(self, tracks: List[Dict[str, Any]], playlist_id: str) -> None:
        """Cache multiple tracks for a playlist.
        
        Bulk inserts or updates track metadata using executemany for efficiency.
        Artists list is converted to JSON string for storage.
        
        Args:
            tracks (List[Dict[str, Any]]): List of track dictionaries containing:
                - id: Spotify track ID
                - name: Track name
                - artists: List of artist names
                - album: Album name
                - duration_ms: Duration in milliseconds
                - isrc: ISRC code (optional)
            playlist_id (str): Spotify playlist ID these tracks belong to.
            
        Raises:
            ValueError: If playlist_id is empty or tracks list is invalid.
            sqlite3.Error: If database operation fails.
        """
        if not playlist_id:
            raise ValueError("Playlist ID is required")
        
        if not tracks:
            logger.debug("No tracks to cache")
            return
        
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                # Prepare track data for bulk insert. `position` records the
                # track's place in the source playlist so get_cached_tracks()
                # can hand it back in the same order (resume depends on this).
                # If this playlist already has rows, new rows continue after them.
                cursor.execute(
                    "SELECT COALESCE(MAX(position), -1) FROM tracks WHERE playlist_id = ?",
                    (playlist_id,)
                )
                next_position = cursor.fetchone()[0] + 1

                track_data = []
                for track in tracks:
                    if not track.get('id'):
                        logger.warning(f"Skipping track without ID: {track.get('name')}")
                        continue

                    # Convert artists list to JSON string
                    artists_json = json.dumps(track.get('artists', []))

                    track_data.append((
                        track.get('id'),
                        playlist_id,
                        track.get('name', 'Unknown'),
                        artists_json,
                        track.get('album'),
                        track.get('duration_ms'),
                        track.get('isrc'),
                        next_position
                    ))
                    next_position += 1

                # Bulk insert tracks. A re-cache of a track already in this
                # playlist keeps its original position (ON CONFLICT ... DO UPDATE
                # does not touch `position`), so order is stable across re-fetches.
                cursor.executemany("""
                    INSERT INTO tracks
                    (spotify_id, playlist_id, name, artists, album, duration_ms, isrc, position)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(spotify_id, playlist_id) DO UPDATE SET
                        name = excluded.name,
                        artists = excluded.artists,
                        album = excluded.album,
                        duration_ms = excluded.duration_ms,
                        isrc = excluded.isrc
                """, track_data)
                
                logger.info(f"Cached {len(track_data)} tracks for playlist {playlist_id}")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to cache tracks: {str(e)}")
            raise
        except json.JSONEncodeError as e:
            logger.error(f"Failed to encode artists to JSON: {str(e)}")
            raise ValueError(f"Invalid artists data: {str(e)}") from e
    
    def get_cached_playlist(self, playlist_id: str, max_age_hours: int = 24) -> Optional[Dict[str, Any]]:
        """Retrieve cached playlist if not expired.
        
        Args:
            playlist_id (str): Spotify playlist ID.
            max_age_hours (int): Maximum age in hours for cache validity.
                Defaults to 24 hours.
                
        Returns:
            Optional[Dict[str, Any]]: Playlist dictionary if cached and not expired,
                None otherwise.
                
        Raises:
            sqlite3.Error: If database query fails.
        """
        if not playlist_id:
            return None
        
        try:
            cursor = self.connection.cursor()
            
            # Calculate cutoff timestamp
            cutoff_time = datetime.now() - timedelta(hours=max_age_hours)
            
            cursor.execute("""
                SELECT id, name, tracks_count, image_url, last_fetched
                FROM playlists
                WHERE id = ? AND last_fetched > ?
            """, (playlist_id, cutoff_time))
            
            row = cursor.fetchone()
            
            if row:
                playlist = {
                    'id': row['id'],
                    'name': row['name'],
                    'tracks_count': row['tracks_count'],
                    'image_url': row['image_url'],
                    'last_fetched': row['last_fetched']
                }
                logger.debug(f"Cache hit for playlist: {playlist_id}")
                return playlist
            else:
                logger.debug(f"Cache miss for playlist: {playlist_id}")
                return None
                
        except sqlite3.Error as e:
            logger.error(f"Failed to retrieve cached playlist: {str(e)}")
            raise
    
    def get_cached_tracks(self, playlist_id: str) -> List[Dict[str, Any]]:
        """Retrieve all cached tracks for a playlist.
        
        Args:
            playlist_id (str): Spotify playlist ID.
            
        Returns:
            List[Dict[str, Any]]: List of track dictionaries. Returns empty list
                if no tracks found.
                
        Raises:
            sqlite3.Error: If database query fails.
        """
        if not playlist_id:
            return []
        
        try:
            cursor = self.connection.cursor()
            
            cursor.execute("""
                SELECT spotify_id, playlist_id, name, artists, album, duration_ms, isrc
                FROM tracks
                WHERE playlist_id = ?
                ORDER BY position ASC, rowid ASC
            """, (playlist_id,))
            
            rows = cursor.fetchall()
            
            tracks = []
            for row in rows:
                try:
                    # Convert JSON artists back to list
                    artists_list = json.loads(row['artists'])
                    
                    track = {
                        'id': row['spotify_id'],
                        'playlist_id': row['playlist_id'],
                        'name': row['name'],
                        'artists': artists_list,
                        'album': row['album'],
                        'duration_ms': row['duration_ms'],
                        'isrc': row['isrc']
                    }
                    tracks.append(track)
                    
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to decode artists JSON for track {row['spotify_id']}: {str(e)}")
                    continue
            
            logger.debug(f"Retrieved {len(tracks)} cached tracks for playlist {playlist_id}")
            return tracks
            
        except sqlite3.Error as e:
            logger.error(f"Failed to retrieve cached tracks: {str(e)}")
            raise
    
    def cache_match(self, spotify_id: str, youtube_id: str, confidence: float) -> None:
        """Cache a Spotify-to-YouTube track match.
        
        Args:
            spotify_id (str): Spotify track ID.
            youtube_id (str): YouTube video ID.
            confidence (float): Match confidence score (0.0-1.0).
            
        Raises:
            ValueError: If required fields are missing or confidence out of range.
            sqlite3.Error: If database operation fails.
        """
        if not spotify_id:
            raise ValueError("Spotify ID is required")
        if not youtube_id:
            raise ValueError("YouTube ID is required")
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("Confidence must be between 0.0 and 1.0")
        
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                cursor.execute("""
                    INSERT OR REPLACE INTO match_cache 
                    (spotify_id, youtube_video_id, confidence, matched_at)
                    VALUES (?, ?, ?, ?)
                """, (
                    spotify_id,
                    youtube_id,
                    confidence,
                    datetime.now()
                ))
                
                logger.debug(f"Cached match: {spotify_id} -> {youtube_id} (confidence: {confidence:.2f})")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to cache match: {str(e)}")
            raise
    
    def get_cached_match(self, spotify_id: str, max_age_days: int = 30) -> Optional[Dict[str, Any]]:
        """Retrieve cached YouTube match for a Spotify track.
        
        Args:
            spotify_id (str): Spotify track ID.
            max_age_days (int): Maximum age in days for cache validity.
                Defaults to 30 days.
                
        Returns:
            Optional[Dict[str, Any]]: Match dictionary containing youtube_video_id
                and confidence if cached and not expired, None otherwise.
                
        Raises:
            sqlite3.Error: If database query fails.
        """
        if not spotify_id:
            return None
        
        try:
            cursor = self.connection.cursor()
            
            # Calculate cutoff timestamp
            cutoff_time = datetime.now() - timedelta(days=max_age_days)
            
            cursor.execute("""
                SELECT youtube_video_id, confidence, matched_at
                FROM match_cache
                WHERE spotify_id = ? AND matched_at > ?
            """, (spotify_id, cutoff_time))
            
            row = cursor.fetchone()
            
            if row:
                match = {
                    'youtube_video_id': row['youtube_video_id'],
                    'confidence': row['confidence'],
                    'matched_at': row['matched_at']
                }
                logger.debug(f"Cache hit for match: {spotify_id} -> {match['youtube_video_id']}")
                return match
            else:
                logger.debug(f"Cache miss for match: {spotify_id}")
                return None
                
        except sqlite3.Error as e:
            logger.error(f"Failed to retrieve cached match: {str(e)}")
            raise
    
    def clear_cache(self) -> None:
        """Clear all cached data from all tables.
        
        Warning:
            This permanently deletes all cached playlists, tracks, and matches.
            
        Raises:
            sqlite3.Error: If database operation fails.
        """
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                cursor.execute("DELETE FROM match_cache")
                cursor.execute("DELETE FROM failed_tracks")
                cursor.execute("DELETE FROM tracks")
                cursor.execute("DELETE FROM playlists")
                
                logger.info("All cache data cleared")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to clear cache: {str(e)}")
            raise
    
    def clear_match_cache(self) -> None:
        """Forget cached song matches only (Settings > Clear cache).

        Migration history (playlists, tracks, failed_tracks, migration jobs) is
        left alone. The file is compacted afterwards so the size shown drops.
        """
        try:
            with self.connection:
                self.connection.execute("DELETE FROM match_cache")
            logger.info("Match cache cleared")
        except sqlite3.Error as e:
            logger.error(f"Failed to clear match cache: {str(e)}")
            raise
        try:
            self.connection.execute("VACUUM")
        except sqlite3.Error as e:
            logger.debug(f"Could not compact cache database: {e}")

    def clear_playlist_cache(self, playlist_id: str) -> None:
        """Clear cached data for a specific playlist.
        
        Removes the playlist and all its associated tracks from cache.
        
        Args:
            playlist_id (str): Spotify playlist ID.
            
        Raises:
            sqlite3.Error: If database operation fails.
        """
        if not playlist_id:
            return
        
        try:
            with self.connection:
                cursor = self.connection.cursor()
                
                cursor.execute("DELETE FROM tracks WHERE playlist_id = ?", (playlist_id,))
                cursor.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
                
                logger.info(f"Cleared cache for playlist: {playlist_id}")
                
        except sqlite3.Error as e:
            logger.error(f"Failed to clear playlist cache: {str(e)}")
            raise
    
    def get_cache_stats(self) -> Dict[str, int]:
        """Get statistics about cached data.
        
        Returns:
            Dict[str, int]: Dictionary containing:
                - playlists_count: Number of cached playlists
                - tracks_count: Number of cached tracks
                - matches_count: Number of cached matches
        """
        try:
            cursor = self.connection.cursor()
            
            cursor.execute("SELECT COUNT(*) as count FROM playlists")
            playlists_count = cursor.fetchone()['count']
            
            cursor.execute("SELECT COUNT(*) as count FROM tracks")
            tracks_count = cursor.fetchone()['count']
            
            cursor.execute("SELECT COUNT(*) as count FROM match_cache")
            matches_count = cursor.fetchone()['count']
            
            return {
                'playlists_count': playlists_count,
                'tracks_count': tracks_count,
                'matches_count': matches_count
            }
            
        except sqlite3.Error as e:
            logger.error(f"Failed to get cache stats: {str(e)}")
            return {'playlists_count': 0, 'tracks_count': 0, 'matches_count': 0}
    
    def close(self) -> None:
        """Close the database connection.
        
        Should be called when finished using the cache manager.
        Safe to call multiple times.
        """
        if self.connection:
            try:
                self.connection.close()
                logger.info("Cache database connection closed")
            except sqlite3.Error as e:
                logger.error(f"Error closing database connection: {str(e)}")
    
    def __enter__(self):
        """Context manager entry."""
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit - ensures connection is closed."""
        self.close()
    
    def __del__(self):
        """Destructor - ensures connection is closed."""
        self.close()
