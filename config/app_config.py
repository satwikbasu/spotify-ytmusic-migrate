"""Application configuration constants.

Defines all configuration constants for Ferry (Spotify to YouTube Music):
- Product identity (name, version, links): the ONE place they are defined
- Window dimensions and appearance
- Color scheme (Material Design + Spotify/YouTube branding)
- Typography settings
- API credentials (to be set by user)
- File paths and directories

Example:
    >>> from config.app_config import ensure_app_directories
    >>> ensure_app_directories()  # Create necessary directories
    >>> print(CACHE_DB_PATH)
"""

import os
import sys


# ============================================================================
# Product identity (the single source of truth: never hard-code these)
# ============================================================================

APP_NAME = "Ferry"
"""Product name shown to the user (window, tray, notifications, About)."""

APP_ID = "ferry"
"""Machine identifier: keystore service, tray id, log/lock names."""

APP_VERSION = "0.9.0"

APP_TAGLINE = "Moves your Spotify playlists to YouTube Music, on your own computer."

DATA_DIR_NAME = ".ferry"
"""Folder under the user's home that holds all runtime state."""

LEGACY_DATA_DIR_NAME = ".playlist_migrator"
"""Folder used before the rename to Ferry; carried over once on startup
(src/utils/carry_over.py)."""

LEGACY_APP_ID = "playlist_migrator"
"""Keystore service used before the rename to Ferry."""

REPO_URL = "https://github.com/satwikbasu/ferry"
GUIDE_URL = "https://satwikbasu.github.io/ferry"
ISSUES_URL = REPO_URL + "/issues"
CONTACT_EMAIL = "satwikbasu001@gmail.com"
LICENSE_NAME = "MIT"

WINDOWS_APP_USER_MODEL_ID = "io.github.satwikbasu.ferry"
"""Windows AppUserModelID: groups the taskbar button and names toasts."""


# ============================================================================
# Bundled resources (works from a source checkout and from a frozen build)
# ============================================================================

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_frozen() -> bool:
    """True when running from a PyInstaller / flet pack bundle."""
    return bool(getattr(sys, "frozen", False))


def resource_path(*parts: str) -> str:
    """Absolute path of a file or folder shipped WITH the app (read-only data).

    Contract (packaging relies on this):

    * Source checkout: ``<repo root>/<parts...>``.
    * Frozen (``sys.frozen``): ``sys._MEIPASS/<parts...>``, i.e. the bundle's
      data root. Packaging must add the folders with the same relative names
      they have in the repo, e.g. ``--add-data assets:assets`` and
      ``--add-data extension:extension``.
    * Never resolves against the current working directory, so the app works
      however it is launched (shortcut, browser native host, terminal).
    * Only builds a path; it does not check that it exists.

    Use :func:`assets_dir` and :func:`extension_dir` for the two folders the
    app needs; call this directly only for other bundled files.
    """
    base = getattr(sys, "_MEIPASS", None) if is_frozen() else None
    return os.path.join(base or REPO_ROOT, *parts)


def assets_dir() -> str:
    """The Flet ``assets_dir`` (fonts, brand marks, icons): ``resource_path("assets")``."""
    return resource_path("assets")


def extension_dir() -> str:
    """Folder the user picks in the browser's "Load unpacked".

    Frozen: ``<folder of the executable>/extension`` when it exists (an
    installer should put it there: a stable path the browser can keep loading
    from after updates, unlike a onefile build's temporary ``_MEIPASS``),
    otherwise ``resource_path("extension")``. Source checkout: the repo's
    ``extension/`` folder (not ``extension/dist``).

    ``FERRY_EXTENSION_DIR`` wins when it names a folder: the AppImage launcher
    (packaging/linux/AppRun) copies the extension to ~/.local/share/ferry/extension
    and sets it, since the AppImage's own mount path changes on every run.
    """
    override = os.environ.get("FERRY_EXTENSION_DIR")
    if override and os.path.isdir(override):
        return override
    if is_frozen():
        beside = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "extension")
        if os.path.isdir(beside):
            return beside
    return resource_path("extension")


def app_icon_path() -> str:
    """Window icon: the .ico on Windows, a PNG elsewhere."""
    if sys.platform.startswith("win"):
        return resource_path("assets", "brand", "ferry.ico")
    return resource_path("assets", "icons", "app-icon-256.png")


# ============================================================================
# Window Configuration
# ============================================================================

WINDOW_WIDTH = 1100
"""Main window width in pixels."""

WINDOW_HEIGHT = 760
"""Main window height in pixels."""

WINDOW_RESIZABLE = True
"""Whether the main window can be resized by the user."""

WINDOW_MIN_WIDTH = 860
"""Smallest window the design supports (docs/design, 860 x 600)."""

WINDOW_MIN_HEIGHT = 600

WINDOW_TITLE = APP_NAME
"""Application window title."""


# ============================================================================
# Color Scheme (Material Design + Platform Branding)
# ============================================================================

PRIMARY_COLOR = "#2196F3"
"""Primary UI color - Material Blue."""

SPOTIFY_GREEN = "#1DB954"
"""Spotify brand color - used for Spotify-related UI elements."""

YOUTUBE_RED = "#FF0000"
"""YouTube brand color - used for YouTube-related UI elements."""

SUCCESS_COLOR = "#4CAF50"
"""Success/completion color - Material Green."""

WARNING_COLOR = "#FF9800"
"""Warning/attention color - Material Orange."""

ERROR_COLOR = "#F44336"
"""Error/failure color - Material Red."""

TEXT_COLOR_LIGHT = "#FFFFFF"
"""Light text color for dark backgrounds."""

TEXT_COLOR_DARK = "#000000"
"""Dark text color for light backgrounds."""

BACKGROUND_LIGHT = "#FFFFFF"
"""Light background color."""

BACKGROUND_DARK = "#121212"
"""Dark background color (Material Dark Theme)."""


# ============================================================================
# Typography
# ============================================================================

HEADING_SIZE_LARGE = 32
"""Large heading font size (px) - Main titles."""

HEADING_SIZE_MEDIUM = 24
"""Medium heading font size (px) - Section titles."""

HEADING_SIZE_SMALL = 20
"""Small heading font size (px) - Subsection titles."""

BODY_SIZE = 16
"""Body text font size (px) - Default text."""

CAPTION_SIZE = 14
"""Caption text font size (px) - Secondary text, labels."""


# ============================================================================
# API Credentials
# ============================================================================
# The ONLY required credential is the user's own Spotify Client ID
# (docs/CONTEXT_CONTRACT.md §4.2: BYO Client ID + Authorization Code with PKCE).
# PKCE is a public-client flow, so no Spotify client secret is needed.
# YouTube Music is authenticated with captured browser cookies; Google OAuth
# credentials are NOT required and cannot work against YT Music (HANDOFF.md).

SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
"""Spotify API client ID. Set via SPOTIFY_CLIENT_ID environment variable."""

SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
"""Deprecated and unused: PKCE never sends a client secret. Kept only so an
old .env does not break anything."""

SPOTIFY_REDIRECT_URI = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:29317/callback")
"""Spotify OAuth redirect URI as registered in the Spotify dashboard.

Defaults to the fixed loopback URI ``http://127.0.0.1:29317/callback`` (the
source of truth is ``src.auth.spotify_auth.REDIRECT_URI``). The dashboard
refuses a port-less URI, so the port is explicit (CONTEXT_CONTRACT.md §4.2).
'localhost' is forbidden by Spotify (Nov 2025)."""

# YouTube / Google OAuth is a settled dead end (HANDOFF.md): YouTube Music's
# internal API rejects tokens from custom Google Cloud clients. These two values
# are optional leftovers; nothing requires them (CONTEXT_CONTRACT.md §4.2).

YOUTUBE_CLIENT_ID = os.environ.get("YOUTUBE_CLIENT_ID", "")
"""Optional, unused: Google OAuth cannot authenticate against YouTube Music."""

YOUTUBE_CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
"""Optional, unused: Google OAuth cannot authenticate against YouTube Music."""


# ============================================================================
# File Paths and Directories
# ============================================================================

APP_DATA_DIR = os.path.join(os.path.expanduser("~"), DATA_DIR_NAME)
"""Application data directory in user's home folder (``~/.ferry``)."""

LEGACY_APP_DATA_DIR = os.path.join(os.path.expanduser("~"), LEGACY_DATA_DIR_NAME)
"""Where the app kept its data before the rename; see src/utils/carry_over.py."""

CACHE_DB_PATH = os.path.join(APP_DATA_DIR, "cache.db")
"""SQLite database path for caching playlists and track matches."""

LOG_FILE_PATH = os.path.join(APP_DATA_DIR, "app.log")
"""Application log file path."""

CREDENTIALS_DIR = os.path.join(APP_DATA_DIR, "credentials")
"""Directory for storing OAuth tokens and credentials."""

SPOTIFY_TOKEN_PATH = os.path.join(CREDENTIALS_DIR, "spotify_token.json")
"""Spotify OAuth token cache path."""

YOUTUBE_TOKEN_PATH = os.path.join(CREDENTIALS_DIR, "youtube_token.json")
"""YouTube OAuth token cache path."""


# ============================================================================
# Migration Settings
# ============================================================================

DEFAULT_MATCH_THRESHOLD = 75
"""Default fuzzy matching threshold (0-100). Higher = stricter matching."""

MAX_CONCURRENT_MIGRATIONS = 1
"""Maximum number of playlists to migrate simultaneously."""

ENABLE_DESKTOP_NOTIFICATIONS = True
"""Whether to show desktop notifications for migration events."""

AUTO_RESUME_INCOMPLETE = True
"""Whether to automatically resume incomplete migrations on startup."""

YOUTUBE_PLAYLIST_MAX_ITEMS = 5000
"""Hard cap on items in a single YouTube Music playlist.

A source playlist whose matched tracks exceed this is written to several
destination playlists ("shards") named "<name> (1)", "<name> (2)", ...
"""

INCREMENTAL_FLUSH_SIZE = 50
"""Matched tracks are written to YouTube Music as soon as this many have
accumulated during the search loop, so a crash leaves a partially filled,
resumable playlist instead of nothing."""


# ============================================================================
# Rate Limiting
# ============================================================================

YOUTUBE_DAILY_QUOTA = 10000
"""YouTube API daily quota limit (default for free tier)."""

YOUTUBE_REQUESTS_PER_MINUTE = 100
"""YouTube API requests per minute limit."""

SEARCH_DELAY_SECONDS = 1.0
"""Delay between search requests to avoid rate limiting (seconds)."""


# ============================================================================
# Cache Settings
# ============================================================================

CACHE_EXPIRY_DAYS = 30
"""Number of days before cached data expires."""

CLEAR_OLD_JOBS_DAYS = 30
"""Number of days before old migration jobs are cleared."""


# ============================================================================
# Logging
# ============================================================================

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
"""Logging level. Can be DEBUG, INFO, WARNING, ERROR, CRITICAL."""

LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
"""Log message format."""

LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
"""Maximum log file size before rotation."""

LOG_BACKUP_COUNT = 5
"""Number of rotated log files to keep."""


# ============================================================================
# Helper Functions
# ============================================================================

def ensure_app_directories() -> None:
    """Create necessary application directories if they don't exist.
    
    Creates:
    - APP_DATA_DIR: Main application data directory
    - CREDENTIALS_DIR: Directory for OAuth tokens
    
    This should be called on application startup before any file I/O.
    
    Example:
        >>> from config.app_config import ensure_app_directories
        >>> ensure_app_directories()
    """
    directories = [
        APP_DATA_DIR,
        CREDENTIALS_DIR
    ]
    
    for directory in directories:
        os.makedirs(directory, exist_ok=True)


def validate_credentials() -> dict:
    """Validate that required API credentials are set.

    Per docs/CONTEXT_CONTRACT.md §4.2 the only required credential is the
    Spotify Client ID (PKCE needs no secret). YouTube Music uses browser-cookie
    auth and needs no client credentials at all, so ``youtube_valid`` is always
    True and never blocks launch.

    Returns:
        dict: Validation result with keys:
            - 'spotify_valid' (bool): Whether the Spotify Client ID is set
            - 'youtube_valid' (bool): Always True (no credentials required)
            - 'all_valid' (bool): Whether everything required is set
            - 'missing' (list): List of missing credential names

    Example:
        >>> result = validate_credentials()
        >>> if not result['all_valid']:
        ...     print(f"Missing: {', '.join(result['missing'])}")
    """
    missing = []

    if not SPOTIFY_CLIENT_ID:
        missing.append("SPOTIFY_CLIENT_ID")

    return {
        'spotify_valid': bool(SPOTIFY_CLIENT_ID),
        'youtube_valid': True,
        'all_valid': len(missing) == 0,
        'missing': missing
    }


def get_config_summary() -> dict:
    """Get a summary of current configuration.
    
    Returns:
        dict: Configuration summary with all settings
    
    Example:
        >>> summary = get_config_summary()
        >>> print(f"Cache DB: {summary['paths']['cache_db']}")
    """
    return {
        'window': {
            'width': WINDOW_WIDTH,
            'height': WINDOW_HEIGHT,
            'resizable': WINDOW_RESIZABLE,
            'title': WINDOW_TITLE
        },
        'colors': {
            'primary': PRIMARY_COLOR,
            'spotify': SPOTIFY_GREEN,
            'youtube': YOUTUBE_RED,
            'success': SUCCESS_COLOR,
            'warning': WARNING_COLOR,
            'error': ERROR_COLOR
        },
        'typography': {
            'heading_large': HEADING_SIZE_LARGE,
            'heading_medium': HEADING_SIZE_MEDIUM,
            'heading_small': HEADING_SIZE_SMALL,
            'body': BODY_SIZE,
            'caption': CAPTION_SIZE
        },
        'paths': {
            'app_data_dir': APP_DATA_DIR,
            'cache_db': CACHE_DB_PATH,
            'log_file': LOG_FILE_PATH,
            'credentials_dir': CREDENTIALS_DIR
        },
        'migration': {
            'match_threshold': DEFAULT_MATCH_THRESHOLD,
            'max_concurrent': MAX_CONCURRENT_MIGRATIONS,
            'notifications': ENABLE_DESKTOP_NOTIFICATIONS,
            'auto_resume': AUTO_RESUME_INCOMPLETE
        },
        'rate_limiting': {
            'youtube_daily_quota': YOUTUBE_DAILY_QUOTA,
            'youtube_per_minute': YOUTUBE_REQUESTS_PER_MINUTE,
            'search_delay': SEARCH_DELAY_SECONDS
        },
        'cache': {
            'expiry_days': CACHE_EXPIRY_DAYS,
            'clear_old_jobs_days': CLEAR_OLD_JOBS_DAYS
        },
        'logging': {
            'level': LOG_LEVEL,
            'max_bytes': LOG_MAX_BYTES,
            'backup_count': LOG_BACKUP_COUNT
        }
    }
