"""YouTube Music search module for finding tracks.

This module implements YouTube Music search functionality with rate limiting,
error handling, and ISRC-based exact matching for high-accuracy results.
"""

import time
import logging
from typing import List, Optional, Dict, Any

from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError, YTMusicServerError, YTMusicUserError

from src.utils import network
from src.utils.errors import YouTubeAuthError, is_auth_error
from src.utils.rate_limiter import RateLimiter
from src.utils.string_utils import sanitize_for_search


# Configure logging
logger = logging.getLogger(__name__)


def anonymous_search_client() -> Optional[YTMusic]:
    """A signed-out YouTube Music client, used only to SEARCH.

    Root cause of songs that are plainly on YouTube Music going unmatched: a
    search made with the user's signed-in session is personalised. Measured on
    a real account, the songs search for 'gracie abrams i love you im sorry'
    did not contain the song in its top 20 (other songs by her instead), and
    the title-only retry offered 'I miss you, I'm sorry' (a different song).
    The same searches signed out return the song first. Searching needs no
    sign-in, so it is done signed out; writes still use the session. Every
    search still goes through the RateLimiter. None if it can't be created.
    """
    try:
        return YTMusic()
    except Exception as e:  # noqa: BLE001 - fall back to the signed-in client
        logger.warning(f"Could not create a signed-out search client ({type(e).__name__})")
        return None


class YouTubeSearcher:
    """Searches YouTube Music for tracks with rate limiting and error handling.
    
    Implements conservative search strategies to avoid rate limits while
    maximizing accuracy through ISRC matching and fuzzy text search.
    
    Attributes:
        ytmusic_client: Authenticated YTMusic API client
        rate_limiter: Rate limiter instance for request throttling
    """
    
    # Search configuration
    DEFAULT_LIMIT = 5  # Return top 5 results for fuzzy matching
    ISRC_LIMIT = 1     # ISRC searches only need 1 result (exact match)
    
    # Retry configuration
    MAX_RETRIES = 3
    RETRY_DELAYS = [1.0, 2.0, 4.0]  # Exponential backoff
    
    # Conservative delay between searches (1 second)
    SEARCH_DELAY = 1.0

    # Silent sign-out detection. A signed-out browser-cookie session does not
    # raise: searches keep answering (often with nothing useful) and library
    # calls return []. So identity is re-verified with get_account_info() on a
    # cadence, and sooner when results look wrong (a run of empty searches).
    IDENTITY_CHECK_INTERVAL = 50   # searches between routine identity checks
    EMPTY_STREAK_THRESHOLD = 5     # consecutive empty searches that force one

    def __init__(self, ytmusic_client: YTMusic, rate_limiter: RateLimiter,
                 search_client: Optional[YTMusic] = None):
        """Initialize the YouTube Music searcher.
        
        Args:
            ytmusic_client: Authenticated YTMusic client instance
            rate_limiter: Rate limiter for request throttling
            search_client: Client used for searching (see
                anonymous_search_client); the signed-in client when None.
                The signed-in client is still used for identity checks.
        
        Raises:
            ValueError: If ytmusic_client or rate_limiter is None
        """
        if ytmusic_client is None:
            raise ValueError("ytmusic_client cannot be None")
        if rate_limiter is None:
            raise ValueError("rate_limiter cannot be None")
        
        self.ytmusic_client = ytmusic_client
        self.search_client = search_client
        self.rate_limiter = rate_limiter
        self.last_search_errored = False
        # True when the last search failed because the internet is down (not
        # because YouTube said anything). The migrator waits, then retries.
        self.last_search_offline = False

        # Identity-check bookkeeping (see IDENTITY_CHECK_INTERVAL)
        self._searches_since_identity_check = 0
        self._empty_result_streak = 0

        logger.info("YouTubeSearcher initialized")

    def set_client(self, ytmusic_client: YTMusic) -> None:
        """Swap in a refreshed ytmusicapi client without rebuilding the searcher.

        This is the client-swap seam for the auth-failure flow (contract §4.3):
        after a ``YouTubeAuthError`` has paused the job, the extension's
        Native-Messaging re-capture (§4.1) produces a new client and
        ``MigrationManager.reauthenticate_youtube()`` injects it here before
        resuming. Identity-check counters are reset so the new session is
        verified early.

        Raises:
            ValueError: If ytmusic_client is None
        """
        if ytmusic_client is None:
            raise ValueError("ytmusic_client cannot be None")
        self.ytmusic_client = ytmusic_client
        self._searches_since_identity_check = 0
        self._empty_result_streak = 0
        logger.info("YouTubeSearcher client replaced")

    def verify_identity(self) -> Dict[str, Any]:
        """Confirm the session is still signed in via ``get_account_info()``.

        A signed-out cookie session fails silently (library calls return []),
        so this is the only reliable check. The call goes through the rate
        limiter like every other request.

        Returns:
            The account info dict (``accountName``, ``channelHandle``, ...).

        Raises:
            YouTubeAuthError: If the backend rejects the session (401/403 or
                "provide authentication") or answers without an account —
                i.e. we are signed out.
        """
        self._searches_since_identity_check = 0
        self._empty_result_streak = 0
        try:
            self.rate_limiter.check_limit()
            info = self.ytmusic_client.get_account_info()
            self.rate_limiter.record_request()
        except YouTubeAuthError:
            raise
        except ConnectionError as e:
            # Inconclusive: the network is down, not the session. Let the
            # regular search error handling deal with connectivity.
            logger.warning(f"Identity check inconclusive (connection error): {e}")
            return {}
        except Exception as e:
            if is_auth_error(e):
                raise YouTubeAuthError(
                    f"YouTube Music rejected the session during identity check: {e}", cause=e
                ) from e
            if isinstance(e, (YTMusicError, KeyError, IndexError, TypeError)):
                # ytmusicapi could not find the account header in the response:
                # the backend answered, but as an anonymous visitor.
                raise YouTubeAuthError(
                    "YouTube Music session appears signed out (no account in response)", cause=e
                ) from e
            logger.warning(f"Identity check inconclusive ({type(e).__name__}): {e}")
            return {}

        if not info or not isinstance(info, dict) or not (
            info.get('accountName') or info.get('channelHandle')
        ):
            raise YouTubeAuthError(
                "YouTube Music session appears signed out (get_account_info returned no account)"
            )
        logger.debug(f"Identity verified: {info.get('accountName') or info.get('channelHandle')}")
        return info

    def _note_search_outcome(self, results: List[Dict[str, Any]]) -> None:
        """Track search outcomes and re-verify identity when due.

        Called after every completed search. Raises YouTubeAuthError (instead
        of letting the caller record "no match") when the session turns out
        to be signed out.
        """
        self._searches_since_identity_check += 1
        if results:
            self._empty_result_streak = 0
        else:
            self._empty_result_streak += 1

        due = (
            self._searches_since_identity_check >= self.IDENTITY_CHECK_INTERVAL
            or self._empty_result_streak >= self.EMPTY_STREAK_THRESHOLD
        )
        if due:
            logger.info(
                "Verifying YouTube Music identity "
                f"({self._searches_since_identity_check} searches since last check, "
                f"{self._empty_result_streak} empty in a row)"
            )
            self.verify_identity()

    def search_track(
        self,
        track_name: str,
        artists: List[str],
        filter_type: str = 'songs'
    ) -> List[Dict[str, Any]]:
        """Search YouTube Music for a track using fuzzy text matching.
        
        Builds a search query from track name and artists, performs rate-limited
        search, and returns top results for fuzzy matching.
        
        Algorithm:
        1. Sanitize track name and artists into search query
        2. Check rate limiter before searching
        3. Perform YouTube Music search (filter='songs', limit=5)
        4. Record request with rate limiter
        5. Apply conservative 1-second delay
        6. Handle 429 rate limit errors with retry
        7. Handle network errors with exponential backoff
        
        Args:
            track_name: Name of the track to search for
            artists: List of artist names (primary artist should be first)
        
        Returns:
            List of YouTube Music track dicts, each containing:
            - videoId: YouTube video ID (str)
            - title: Track title (str)
            - artists: List of artist dicts with 'name' key (List[dict])
            - album: Album dict with 'name' key or None (dict or None)
            - duration: Duration string like "3:45" (str, optional)
            - duration_seconds: Duration in seconds (int, optional)
            
            Returns empty list if no results found or a non-auth error occurs.

        Raises:
            YouTubeAuthError: The session is no longer valid (401/403, or a
                silent sign-out detected by the periodic identity check).
                Never swallowed into an empty result.

        Example:
            >>> searcher = YouTubeSearcher(ytmusic_client, rate_limiter)
            >>> results = searcher.search_track("Blinding Lights", ["The Weeknd"])
            >>> len(results) <= 5
            True
            >>> results[0]['videoId']
            'abc123...'
        """
        self.last_search_errored = False
        self.last_search_offline = False
        if not track_name:
            logger.warning("Empty track name provided to search_track()")
            return []
        
        # Build search query using string utilities
        query = sanitize_for_search(track_name, artists)
        
        if not query:
            logger.warning(f"sanitize_for_search returned empty query for: {track_name}")
            return []
        
        logger.info(f"Searching YouTube Music: '{query}'")
        
        # Perform search with rate limiting and error handling
        # 'videos' finds tracks YouTube Music only has as an uploaded video
        # (common for niche releases), which the songs catalogue never returns.
        results = self._search_with_retry(
            query=query,
            filter_type=filter_type,
            limit=self.DEFAULT_LIMIT,
            search_type='track' if filter_type == 'songs' else f'track ({filter_type})'
        )
        for r in results:
            r.setdefault('resultType', 'song' if filter_type == 'songs' else 'video')
        return results
    
    def search_by_isrc(self, isrc: str) -> Optional[Dict[str, Any]]:
        """Search YouTube Music by ISRC for exact matching.
        
        ISRC (International Standard Recording Code) provides near 100% accuracy
        for track matching. This method should be tried before fuzzy matching.
        
        Args:
            isrc: ISRC code (e.g., "USRC17607839")
        
        Returns:
            YouTube Music track dict if found (see search_track for format),
            or None if not found or error occurs.
        
        Example:
            >>> searcher = YouTubeSearcher(ytmusic_client, rate_limiter)
            >>> result = searcher.search_by_isrc("USRC17607839")
            >>> result['videoId'] if result else None
            'xyz789...'
        """
        if not isrc:
            logger.warning("Empty ISRC provided to search_by_isrc()")
            return None
        
        # ISRC search query format
        query = f"isrc:{isrc}"
        
        logger.info(f"Searching YouTube Music by ISRC: {isrc}")
        
        # Perform search with rate limiting
        results = self._search_with_retry(
            query=query,
            filter_type='songs',
            limit=self.ISRC_LIMIT,
            search_type='isrc'
        )
        
        # Return first result or None
        if results:
            logger.info(f"ISRC match found for {isrc}: {results[0].get('title', 'Unknown')}")
            return results[0]
        
        logger.info(f"No ISRC match found for {isrc}")
        return None
    
    def _search_with_retry(
        self,
        query: str,
        filter_type: str,
        limit: int,
        search_type: str
    ) -> List[Dict[str, Any]]:
        """Perform YouTube Music search with retry logic and rate limiting.
        
        Internal method that handles:
        - Rate limit checking before request
        - Request execution
        - Rate limit recording after request
        - Conservative delay
        - 429 error handling with retry
        - Network error handling with exponential backoff
        
        Args:
            query: Search query string
            filter_type: YouTube Music filter ('songs', 'videos', etc.)
            limit: Maximum number of results to return
            search_type: Type of search for logging ('track', 'isrc')
        
        Returns:
            List of search results or empty list on error.
        """
        # True when this call gave up on errors (not "YouTube has no results"),
        # so the migrator does not record a temporary failure as "not found".
        self.last_search_errored = False
        self.last_search_offline = False
        for attempt in range(self.MAX_RETRIES):
            try:
                # Check rate limiter before making request (blocks if necessary)
                self.rate_limiter.check_limit()
                
                # Perform the search
                logger.debug(f"Executing YouTube Music search (attempt {attempt + 1}): {query}")
                results = (self.search_client or self.ytmusic_client).search(
                    query=query,
                    filter=filter_type,
                    limit=limit
                )
                
                # Record successful request with rate limiter
                self.rate_limiter.record_request()
                
                # Apply conservative delay between searches
                time.sleep(self.SEARCH_DELAY)
                
                # Process and validate results
                if not results:
                    logger.info(f"No results found for {search_type} search: {query}")
                    # Silent sign-out check: raises YouTubeAuthError rather
                    # than letting an empty result be recorded as "no match"
                    self._note_search_outcome([])
                    return []

                # Validate and normalize results
                validated_results = self._validate_results(results, query)
                self._note_search_outcome(validated_results)

                logger.info(
                    f"Found {len(validated_results)} results for {search_type} search: {query}"
                )
                return validated_results

            except YouTubeAuthError:
                # Session invalid: never retry, never swallow — the worker
                # pauses the job until a refreshed client is injected.
                logger.error(f"YouTube Music session invalid during {search_type} search: {query}")
                raise

            except (YTMusicServerError, YTMusicUserError) as e:
                if is_auth_error(e):
                    logger.error(f"YouTube Music auth failure on {search_type} search: {e}")
                    raise YouTubeAuthError(
                        f"YouTube Music rejected the session: {e}", cause=e
                    ) from e

                # Handle 429 rate limit errors
                if '429' in str(e) or 'rate limit' in str(e).lower():
                    logger.warning(f"429 rate limit error on attempt {attempt + 1}: {e}")
                    
                    # Let rate limiter handle the backoff
                    self.rate_limiter.handle_429()
                    
                    # Retry once after 429
                    if attempt < self.MAX_RETRIES - 1:
                        logger.info(f"Retrying {search_type} search after 429 error...")
                        continue
                    else:
                        logger.error(f"Max retries exceeded for 429 error: {query}")
                        self.last_search_errored = True
                        return []
                
                # Other server errors
                logger.error(f"YouTube Music server error on attempt {attempt + 1}: {e}")
                if attempt < self.MAX_RETRIES - 1:
                    delay = self.RETRY_DELAYS[attempt]
                    logger.info(f"Retrying in {delay}s...")
                    time.sleep(delay)
                    continue
                else:
                    logger.error(f"Max retries exceeded for server error: {query}")
                    self.last_search_errored = True
                    return []
            
            except Exception as e:
                if not network.is_network_error(e):
                    # Unexpected, non-network error: keep the traceback.
                    logger.error(
                        f"Unexpected error during {search_type} search (attempt {attempt + 1}): {e}",
                        exc_info=True
                    )
                    if attempt < self.MAX_RETRIES - 1:
                        delay = self.RETRY_DELAYS[attempt]
                        logger.info(f"Retrying in {delay}s due to unexpected error...")
                        time.sleep(delay)
                        continue
                    logger.error(f"Max retries exceeded for unexpected error: {query}")
                    self.last_search_errored = True
                    return []

                # Network trouble. One WARNING line, no traceback.
                logger.warning(
                    f"Network error on {search_type} search (attempt {attempt + 1}): "
                    f"{type(e).__name__}"
                )
                if not network.internet_reachable():
                    # The internet is down, not the song. Stop here: the
                    # migrator waits for it to come back and searches again.
                    self.last_search_errored = True
                    self.last_search_offline = True
                    return []
                if attempt < self.MAX_RETRIES - 1:
                    delay = self.RETRY_DELAYS[attempt]
                    time.sleep(delay)
                    continue
                logger.warning(f"Giving up on {search_type} search after network errors: {query}")
                self.last_search_errored = True
                return []
        
        # Should not reach here, but return empty list as fallback
        logger.error(f"Search failed after all retries: {query}")
        return []
    
    def _validate_results(
        self,
        results: List[Dict[str, Any]],
        query: str
    ) -> List[Dict[str, Any]]:
        """Validate and normalize search results.
        
        Ensures each result has required fields and converts duration strings
        to seconds for easier comparison.
        
        Args:
            results: Raw search results from YTMusic
            query: Original search query (for logging)
        
        Returns:
            List of validated and normalized results.
        """
        validated = []
        
        for idx, result in enumerate(results):
            try:
                # Check required fields
                if not isinstance(result, dict):
                    logger.warning(f"Result {idx} is not a dict, skipping: {type(result)}")
                    continue
                
                if 'videoId' not in result:
                    logger.warning(f"Result {idx} missing 'videoId', skipping")
                    continue
                
                if 'title' not in result:
                    logger.warning(f"Result {idx} missing 'title', skipping")
                    continue
                
                # Parse duration if available (format: "3:45")
                if 'duration' in result and result['duration']:
                    duration_seconds = self._parse_duration(result['duration'])
                    if duration_seconds:
                        result['duration_seconds'] = duration_seconds
                
                # Ensure artists is a list
                if 'artists' not in result or not isinstance(result['artists'], list):
                    result['artists'] = []
                
                validated.append(result)
            
            except Exception as e:
                logger.error(
                    f"Error validating result {idx} for query '{query}': {e}",
                    exc_info=True
                )
                continue
        
        return validated
    
    def _parse_duration(self, duration_str: str) -> Optional[int]:
        """Parse YouTube Music duration string to seconds.
        
        Args:
            duration_str: Duration string like "3:45" or "1:23:45"
        
        Returns:
            Duration in seconds or None if parsing fails.
        
        Example:
            >>> searcher._parse_duration("3:45")
            225
            >>> searcher._parse_duration("1:23:45")
            5025
        """
        try:
            parts = duration_str.split(':')
            
            if len(parts) == 2:
                # Format: "MM:SS"
                minutes, seconds = map(int, parts)
                return minutes * 60 + seconds
            
            elif len(parts) == 3:
                # Format: "HH:MM:SS"
                hours, minutes, seconds = map(int, parts)
                return hours * 3600 + minutes * 60 + seconds
            
            else:
                logger.warning(f"Unexpected duration format: {duration_str}")
                return None
        
        except (ValueError, AttributeError) as e:
            logger.warning(f"Failed to parse duration '{duration_str}': {e}")
            return None
