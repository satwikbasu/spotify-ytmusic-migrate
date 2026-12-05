"""Ferry (Spotify to YouTube Music) - Main Entry Point.

This is the main application entry point that initializes the Flet UI,
sets up logging, configures the application window, and manages the
application lifecycle.

Features:
- Comprehensive logging to file
- Graceful shutdown and cleanup
- Global exception handling
- Application state management
- Window event handling

Example:
    Run the application:
    
    $ python main.py
"""

import sys



def launched_as_native_host(argv) -> bool:
    """True when a browser started this process as its native-messaging host.

    Our registered launcher passes ``--native-host``. A browser that runs the
    executable directly (e.g. a packaged build whose host manifest points at
    the .exe) passes the caller's origin instead: ``chrome-extension://<id>/``
    for Chrome/Edge/Brave. Same answer from source and from a frozen build.
    """
    args = list(argv[1:])
    return "--native-host" in args or any(str(a).startswith("chrome-extension://") for a in args)


# Native-messaging host mode. Dispatch BEFORE importing flet (or anything heavy)
# so the host starts in well under 1 s.
if launched_as_native_host(sys.argv):
    from src.capture.host import main as _native_host_main
    sys.exit(_native_host_main())

import flet as ft
import logging
import os
from logging.handlers import RotatingFileHandler
import threading
import time
from pathlib import Path
from typing import Optional

# Load environment variables from .env file. Do NOT log here: logging is not
# configured yet, and a root-logger call at this point makes Python install its
# default console-only config (see setup_logging). Report the outcome later.
try:
    from dotenv import load_dotenv
    _DOTENV_NOTE = (".env loaded" if load_dotenv() else "no .env file found")
except ImportError:
    _DOTENV_NOTE = "python-dotenv not installed - .env file not loaded"

# Import application modules
from config import app_config
from src.ui import theme
from src.utils import user_config
from src.ui.screens.welcome_screen import WelcomeScreen
from src.utils.cache_manager import CacheManager
from src.utils import power
from src.utils.single_instance import InstanceLock, ask_running_instance_to_show


# ============================================================================
# Logging Configuration
# ============================================================================

def setup_logging() -> None:
    """Configure application logging: a rotating app.log plus the console.

    The root logger's handlers are replaced rather than added to with
    ``basicConfig()``. If anything logged before this ran, Python had already
    installed its default console-only config, ``basicConfig()`` silently did
    nothing, and app.log stayed empty. Safe to call more than once.
    """
    app_config.ensure_app_directories()
    log_file = Path(app_config.LOG_FILE_PATH)
    log_file.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        if getattr(handler, "_ferry", False):
            handler.close()

    formatter = logging.Formatter(app_config.LOG_FORMAT)
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=app_config.LOG_MAX_BYTES,
        backupCount=app_config.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    # stderr, not stdout: stdout is for program output (and is the
    # native-messaging channel in host mode).
    console_handler = logging.StreamHandler(sys.stderr)
    for handler in (file_handler, console_handler):
        handler.setFormatter(formatter)
        handler._ferry = True
        root.addHandler(handler)
    root.setLevel(getattr(logging, str(app_config.LOG_LEVEL).upper(), logging.INFO))

    # Set specific log levels for noisy libraries
    logging.getLogger('urllib3').setLevel(logging.WARNING)
    logging.getLogger('spotipy').setLevel(logging.WARNING)
    logging.getLogger('ytmusicapi').setLevel(logging.WARNING)

    logger = logging.getLogger(__name__)
    logger.info("=" * 70)
    logger.info(f"{app_config.APP_NAME} {app_config.APP_VERSION}")
    logger.info("=" * 70)
    logger.info(f"Log file: {log_file}")
    logger.info(f"Python version: {sys.version}")
    logger.info(_DOTENV_NOTE)


# ============================================================================
# Application State Management
# ============================================================================

def initialize_app_state() -> dict:
    """Initialize the shared application state dictionary.
    
    The app_state dictionary is passed to all screens and contains
    shared data and services used throughout the application lifecycle.
    
    Returns:
        dict: Initialized application state dictionary with keys:
            - spotify_client: Authenticated Spotify client (None initially)
            - youtube_client: Authenticated YouTube Music client (None initially)
            - token_manager: OAuth token manager (None initially)
            - cache_manager: Cache and database manager
            - rate_limiter: API rate limiter (None initially)
            - selected_playlists: List of playlists selected for migration
            - migration_results: Overall migration statistics
            - playlist_results: Detailed per-playlist results
            - migration_manager: Migration orchestrator (None initially)
            - migration_job_ids: List of background job IDs
    """
    logger = logging.getLogger(__name__)
    logger.info("Initializing application state...")
    
    # Initialize cache manager
    try:
        cache_manager = CacheManager(db_path=app_config.CACHE_DB_PATH)
        logger.info(f"Cache manager initialized: {app_config.CACHE_DB_PATH}")
    except Exception as e:
        logger.error(f"Failed to initialize cache manager: {e}")
        cache_manager = None
    
    app_state = {
        # Authentication clients
        'spotify_client': None,
        'youtube_client': None,
        'token_manager': None,
        
        # Services
        'cache_manager': cache_manager,
        'rate_limiter': None,
        'migration_manager': None,
        
        # User selections and results
        'selected_playlists': [],
        'migration_results': {},
        'playlist_results': [],
        'migration_job_ids': [],
        'capture_hub': None,
    }

    # Capture hub: lets the browser extension (via the native host) hand over
    # the YouTube Music session. Failure must never block the app.
    if not os.environ.get("FERRY_NO_HUB"):
        try:
            from src.capture.hub import CaptureHub
            hub = CaptureHub(app_version=app_config.APP_VERSION)
            hub.start()
            app_state['capture_hub'] = hub
        except Exception as e:
            logger.warning(f"Capture hub unavailable: {e}")
    
    logger.info("Application state initialized successfully")
    return app_state


# ============================================================================
# Application Lifecycle Management
# ============================================================================

# How long shutdown waits for the migration worker to finish its current step.
# The job is persisted and resumes on the next launch, so quitting must not hang
# on it (the old 30 s default left the database open until interpreter exit).
SHUTDOWN_STOP_TIMEOUT_SECONDS = 5.0
# If the process is still alive this long after the window was destroyed, it is
# ended anyway (Flet's own teardown has been seen to hang around for ~16 s).
# Everything is saved before this; a migration resumes on the next launch.
EXIT_GRACE_SECONDS = 1.5


def cleanup_app_state(app_state: dict) -> None:
    """Clean up application resources on shutdown. Runs once; every step is
    independent, so one failing (or timing out) never skips the others.

    Args:
        app_state (dict): Application state dictionary containing services.
    """
    logger = logging.getLogger(__name__)
    if app_state.get('_cleaned_up'):
        return
    app_state['_cleaned_up'] = True
    logger.info("Cleaning up application resources...")

    def step(name, fn):
        try:
            fn()
        except Exception as e:
            logger.warning(f"Cleanup step '{name}' failed: {e}")

    guard = app_state.get('sleep_guard')
    if guard is not None:
        step("sleep guard", guard.stop)

    hub = app_state.get('capture_hub')
    if hub is not None:
        step("capture hub", hub.stop)

    manager = app_state.get('migration_manager')
    if manager is not None and hasattr(manager, 'stop'):
        logger.info("Stopping migration manager...")
        step("migration manager",
             lambda: manager.stop(timeout=SHUTDOWN_STOP_TIMEOUT_SECONDS))

    cache = app_state.get('cache_manager')
    if cache is not None and hasattr(cache, 'close'):
        logger.info("Closing cache manager...")
        step("cache manager", cache.close)

    logger.info("Cleanup completed")


def arm_exit_watchdog(exit_fn, grace_seconds: float = EXIT_GRACE_SECONDS) -> threading.Thread:
    """End the process if it is still alive ``grace_seconds`` after quitting.

    A daemon thread, so it never keeps a healthy exit waiting. The migration is
    already persisted by this point and resumes on the next launch.
    """
    def run():
        time.sleep(grace_seconds)
        # Expected on every close: Flet's own teardown never returns by itself.
        # Everything is saved by now, so this is not a fault (it was a WARNING
        # on every normal close in a release test).
        logging.getLogger(__name__).info("Shutdown complete; ending the process")
        finalize_exit(0, exit_fn=exit_fn)

    thread = threading.Thread(target=run, name="exit-watchdog", daemon=True)
    thread.start()
    return thread


def finalize_exit(code: int = 0, lock=None, exit_fn=os._exit) -> None:
    """Release the instance lock, flush logs, and end the process now.

    ``os._exit`` skips interpreter teardown, which is where Flet's asyncio loop
    printed ``RuntimeError: Event loop is closed`` on every exit.
    """
    if lock is not None:
        try:
            lock.release()
        except Exception:
            pass
    try:
        logging.shutdown()
    except Exception:
        pass
    exit_fn(code)


def screen_work_area() -> Optional[tuple]:
    """Usable desktop size (screen minus taskbar) in the logical pixels Flet
    uses, or None where it can't be read (non-Windows, errors)."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return None                                   # SPI_GETWORKAREA failed
        try:
            scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:  # older Windows: assume 100%
            scale = 1.0
        return ((rect.right - rect.left) / scale, (rect.bottom - rect.top) / scale)
    except Exception:
        return None


# Title bar and borders Windows adds around the window's content size.
WINDOW_FRAME_ALLOWANCE = 40


def fit_window_to_screen(width: float, height: float, work_area=None) -> tuple:
    """The default window size, shrunk to fit the screen (a 1366x768 laptop
    cut the footer off), never below the minimum size."""
    area = work_area if work_area is not None else screen_work_area()
    if not area:
        return width, height
    w = min(width, area[0] - WINDOW_FRAME_ALLOWANCE)
    h = min(height, area[1] - WINDOW_FRAME_ALLOWANCE)
    return (max(app_config.WINDOW_MIN_WIDTH, w), max(app_config.WINDOW_MIN_HEIGHT, h))


def claim_single_instance(run_dir: Optional[str] = None, ask=ask_running_instance_to_show):
    """Become the one running copy, or hand over to the one already running.

    Returns the held :class:`InstanceLock`, or ``None`` if another copy runs
    (after asking it to bring its window to the front, best effort).
    """
    logger = logging.getLogger(__name__)
    lock = InstanceLock(run_dir)
    if lock.acquire():
        return lock
    try:
        shown = ask(lock.run_dir)
    except Exception as e:
        logger.debug(f"Could not reach the running copy: {e}")
        shown = False
    logger.info(f"{app_config.APP_NAME} is already running; "
                + ("asked it to show its window." if shown else
                   "could not reach its window (look for its tray icon or taskbar entry)."))
    return None


# ============================================================================
# Background survival (CONTEXT_CONTRACT §4.3)
#
# The user clicks Start and walks away. Closing the window with an active job
# must NOT kill the job: the window hides to a tray icon (or minimizes when no
# tray is available) and the migration keeps running. The OS is also asked not
# to sleep while a job is active. Nothing here edits MigrationManager; it only
# reads its existing get_migration_status() and calls stop().
# ============================================================================

# Tray art: the designer's mono mark, rasterised from assets/brand/tray-*.svg into
# assets/icons/tray-{idle|migrating}-on-{light|dark}-{16|24|32|48}.png. "on-dark" is the
# light-ink variant for a dark taskbar. Migrating adds the dot top-right.
# Absolute, so fonts and icons load however the app is launched (Flet resolves a
# relative assets_dir against the running script, not this file), and from a
# frozen build (config.app_config.resource_path uses sys._MEIPASS there).
ASSETS_DIR = Path(app_config.assets_dir())
TRAY_ICON_DIR = ASSETS_DIR / "icons"
TRAY_ICON_PATH = TRAY_ICON_DIR / "tray-idle-on-dark-32.png"   # default / fallback
TRAY_ICON_SIZES = (16, 24, 32, 48)


def _windows_taskbar_is_dark() -> bool:
    """True unless Windows is set to a light taskbar (dark is the default and the
    safe guess elsewhere)."""
    if sys.platform != "win32":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 0
    except Exception:
        return True


def _tray_icon_size() -> int:
    """Nearest shipped size to the small-icon size Windows asks for (else 32)."""
    want = 32
    if sys.platform == "win32":
        try:
            import ctypes
            want = ctypes.windll.user32.GetSystemMetrics(49) or 32  # SM_CXSMICON
        except Exception:
            want = 32
    return min(TRAY_ICON_SIZES, key=lambda s: abs(s - want))


def tray_icon_file(migrating: bool = False, dark_taskbar: Optional[bool] = None,
                   size: Optional[int] = None) -> Path:
    dark = _windows_taskbar_is_dark() if dark_taskbar is None else dark_taskbar
    px = size or _tray_icon_size()
    return TRAY_ICON_DIR / f"tray-{'migrating' if migrating else 'idle'}-on-{'dark' if dark else 'light'}-{px}.png"

SLEEP_GUARD_INTERVAL_SECONDS = 5.0
SLEEP_REASON = f"{app_config.APP_NAME} is moving playlists to YouTube Music"


def is_migration_active(app_state: dict) -> bool:
    """Return True if a migration job is running or queued.

    Reads ``MigrationManager.get_migration_status()`` (its existing public API).
    A job counts as active when the worker is running AND there is a current
    job, an in-progress job, or anything still queued. Any error (manager
    missing, stopped, or misbehaving) is treated as "not active" so that a
    broken manager can never trap the user in a window that refuses to close.

    Note: this relies on the progress screen publishing its manager under
    ``app_state['migration_manager']``.
    """
    manager = app_state.get('migration_manager') if app_state else None
    if manager is None:
        return False
    try:
        status = manager.get_migration_status()
        if not status.get('is_running', False):
            return False
        return bool(
            status.get('current_job')
            or status.get('in_progress_jobs', 0) > 0
            or status.get('queued_jobs', 0) > 0
            or status.get('queue_size', 0) > 0
        )
    except Exception as e:
        logging.getLogger(__name__).debug(f"Could not read migration status: {e}")
        return False


class SleepGuard:
    """Keep the OS awake while a migration is active.

    A small daemon thread polls :func:`is_migration_active` and acquires or
    releases an OS sleep inhibition (``src.utils.power``) to match. The same
    thread does both, which Windows' ``SetThreadExecutionState`` requires.
    """

    def __init__(self, app_state: dict, interval: float = SLEEP_GUARD_INTERVAL_SECONDS):
        self.app_state = app_state
        self.interval = interval
        self.handle: Optional[power.SleepInhibitor] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._logger = logging.getLogger(__name__)

    @property
    def inhibiting(self) -> bool:
        return self.handle is not None and self.handle.active

    def tick(self) -> None:
        """One poll: reconcile the inhibition with the migration state."""
        try:
            active = is_migration_active(self.app_state)
            if active and self.handle is None:
                self.handle = power.inhibit_sleep(SLEEP_REASON)
                self._logger.info(f"Sleep guard engaged ({self.handle.backend})")
            elif not active and self.handle is not None:
                self.release()
            tray = self.app_state.get('tray_icon')
            if tray is not None:
                tray.set_migrating(active)  # idle mark once the job is over
        except Exception as e:
            self._logger.warning(f"Sleep guard tick failed: {e}")

    def release(self) -> None:
        if self.handle is not None:
            power.release_sleep(self.handle)
            self.handle = None
            self._logger.info("Sleep guard released")

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.tick()
        self.release()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="sleep-guard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=self.interval + 2)
        # If the thread never ran (or is gone), release from here.
        self.release()


class TrayIcon:
    """Optional system-tray / menubar icon shown while the window is hidden.

    Uses ``pystray`` + ``Pillow`` if they are installed and a display exists.
    Both are optional: :meth:`start` returns False (and the caller falls back
    to minimizing) whenever the tray cannot be created. Never raises.

    Threading: ``run_detached()`` runs the tray's message loop on its own
    thread on Windows (Win32) and Linux (appindicator / Xorg), so it never
    blocks Flet. On macOS, pystray's Cocoa backend wants the process's main
    thread, which Flet owns; creating the icon from the worker thread that
    delivers the close event may fail, in which case this returns False and the
    window is minimized to the Dock instead. Not verified on a Mac.
    """

    def __init__(self, on_show, on_quit, title: str = app_config.APP_NAME, migrating: bool = True):
        self.migrating = migrating
        self.on_show = on_show
        self.on_quit = on_quit
        self.title = title
        self._icon = None
        self._logger = logging.getLogger(__name__)

    @staticmethod
    def _make_image(migrating: bool = False):
        from PIL import Image, ImageDraw  # optional dependency
        for path in (tray_icon_file(migrating), TRAY_ICON_PATH, TRAY_ICON_DIR / "app-icon-32.png"):
            try:
                return Image.open(path).convert("RGBA")
            except Exception:
                continue  # missing/corrupt art: try the default, then draw a stand-in
        size = 64
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((4, 4, size - 4, size - 4), fill=(29, 185, 84, 255))
        draw.polygon([(24, 18), (24, 46), (46, 32)], fill=(255, 255, 255, 255))
        return image

    def _build_menu(self, pystray):
        return pystray.Menu(
            pystray.MenuItem("Show", lambda icon, item: self.on_show(), default=True),
            pystray.MenuItem("Quit (stops migration)", lambda icon, item: self.on_quit()),
        )

    def start(self) -> bool:
        try:
            import pystray  # importing can itself fail headless (no $DISPLAY)
            self._icon = pystray.Icon(
                app_config.APP_ID, self._make_image(self.migrating), self.title, self._build_menu(pystray)
            )
            self._icon.run_detached()
            self._logger.info("Tray icon shown; migration continues in background")
            return True
        except Exception as e:
            self._icon = None
            self._logger.info(f"System tray unavailable ({e}); falling back to minimize")
            return False

    def set_migrating(self, migrating: bool) -> None:
        """Swap between the idle mark and the migrating mark (dot top-right)."""
        if migrating == self.migrating:
            return
        self.migrating = migrating
        if self._icon is not None:
            try:
                self._icon.icon = self._make_image(migrating)
            except Exception as e:
                self._logger.debug(f"Tray icon swap failed: {e}")

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception as e:
                self._logger.debug(f"Tray stop failed: {e}")


def _set_window_hidden(page, hidden: bool) -> None:
    """Hide/show the Flet window without destroying it. Never raises."""
    try:
        window = page.window
        if hidden:
            window.skip_task_bar = True
            window.visible = False
        else:
            window.skip_task_bar = False
            window.visible = True
            window.minimized = False
        page.update()
        if not hidden:
            try:
                window.to_front()
            except Exception:
                pass
    except Exception as e:
        logging.getLogger(__name__).debug(f"Window visibility change failed: {e}")


def show_window(page, app_state: dict) -> None:
    """Restore the window from the tray (tray menu 'Show')."""
    tray = app_state.pop('tray_icon', None)
    if tray is not None:
        tray.stop()
    _set_window_hidden(page, False)


def quit_application(page, app_state: dict) -> None:
    """Really quit: stop the migration, release resources, destroy the window."""
    logger = logging.getLogger(__name__)
    logger.info("Quitting application")
    # Hide the window at once: the close click otherwise looked like it did
    # nothing for up to 30 s while the window waited to be torn down.
    if page is not None:
        _set_window_hidden(page, True)
    tray = app_state.pop('tray_icon', None)
    if tray is not None:
        tray.stop()
    cleanup_app_state(app_state)
    if page is not None:
        try:
            page.window.destroy()
        except Exception as e:
            logger.debug(f"Window destroy failed: {e}")
    logger.info("Application shutdown complete")
    exit_fn = app_state.get('exit_fn')
    if exit_fn is not None:
        arm_exit_watchdog(exit_fn, app_state.get('exit_grace_seconds', EXIT_GRACE_SECONDS))


def hide_to_background(page, app_state: dict) -> str:
    """Keep the job running and get the window out of the way.

    Returns ``'tray'`` if a tray icon exists, else ``'minimized'``. Calls
    ``app_state['on_hidden_to_background'](mode)`` if set: the hook for the
    first-close "Still running in the background" toast (UI redesign).
    """
    logger = logging.getLogger(__name__)
    logger.info("Migration active; hiding window instead of exiting")
    mode = 'minimized'
    if app_state.get('tray_icon') is not None:
        mode = 'tray'  # already in the tray; never stack a second icon
        _set_window_hidden(page, True)
    else:
        tray = TrayIcon(
            on_show=lambda: show_window(page, app_state),
            on_quit=lambda: quit_application(page, app_state),
        )
        if tray.start():
            app_state['tray_icon'] = tray
            _set_window_hidden(page, True)
            mode = 'tray'
        else:
            # No tray: minimize and keep running (never crash, never kill the job).
            try:
                page.window.minimized = True
                page.update()
            except Exception as e:
                logger.debug(f"Minimize failed: {e}")
    # The in-app toast can't be seen once the window is hidden: say it on the
    # desktop too, once per session.
    if not app_state.get('_told_running_in_background'):
        app_state['_told_running_in_background'] = True
        notifier = app_state.get('notifier')
        if notifier is None:
            try:
                from src.utils.notifier import Notifier
                notifier = Notifier(app_name=app_config.APP_NAME)
            except Exception:  # noqa: BLE001
                notifier = None
        if notifier is not None:
            try:
                notifier.notify_running_in_background(in_tray=(mode == 'tray'))
            except Exception as e:
                logger.debug(f"Background notification failed: {e}")
    hook = app_state.get('on_hidden_to_background')
    if hook is not None:
        try:
            hook(mode)
        except Exception as e:
            logger.debug(f"on_hidden_to_background hook failed: {e}")
    return mode


def handle_window_event(e: ft.ControlEvent, app_state: dict, page=None,
                        sleep_guard: Optional["SleepGuard"] = None) -> None:
    """Handle window events (close, minimize, etc.).

    On close: if a migration is active, hide to tray / minimize and keep the
    job alive; otherwise clean up and exit as before.

    Args:
        e (ft.ControlEvent): Window event.
        app_state (dict): Application state dictionary.
        page (ft.Page, optional): Page whose window is being closed. Needed to
            hide the window or to destroy it when ``prevent_close`` is set.
        sleep_guard (SleepGuard, optional): Guard to stop on a real exit.
    """
    logger = logging.getLogger(__name__)

    if e.data == "close":
        logger.info("Window close event received")
        if page is not None and is_migration_active(app_state):
            hide_to_background(page, app_state)
            return
        if sleep_guard is not None:
            sleep_guard.stop()
        quit_application(page, app_state)


# ============================================================================
# Global Exception Handler
# ============================================================================

def show_error_dialog(page: ft.Page, error_message: str) -> None:
    """Show a user-friendly error dialog.
    
    Args:
        page (ft.Page): Flet page instance.
        error_message (str): Error message to display.
    """
    logger = logging.getLogger(__name__)
    logger.error(f"Showing error dialog: {error_message}")
    
    dialog = ft.AlertDialog(
        title=ft.Text("Application Error"),
        content=ft.Text(
            value=error_message,
            size=14
        ),
        actions=[
            ft.TextButton(
                text="Close",
                on_click=lambda e: close_dialog(dialog, page)
            )
        ],
        actions_alignment=ft.MainAxisAlignment.END
    )
    
    page.overlay.append(dialog)
    dialog.open = True
    page.update()


def close_dialog(dialog: ft.AlertDialog, page: ft.Page) -> None:
    """Close an error dialog.
    
    Args:
        dialog (ft.AlertDialog): Dialog to close.
        page (ft.Page): Flet page instance.
    """
    dialog.open = False
    page.update()


def handle_exception(page: ft.Page, exception: Exception) -> None:
    """Handle unhandled exceptions gracefully.
    
    Logs the exception and shows a user-friendly error dialog.
    
    Args:
        page (ft.Page): Flet page instance.
        exception (Exception): The unhandled exception.
    """
    logger = logging.getLogger(__name__)
    logger.error("Unhandled exception occurred", exc_info=exception)
    
    error_message = (
        f"An unexpected error occurred:\n\n"
        f"{type(exception).__name__}: {str(exception)}\n\n"
        f"Please check the log file for details."
    )
    
    show_error_dialog(page, error_message)


# ============================================================================
# Main Application Entry Point
# ============================================================================

# Set by the real entry point only; tests and embedders never get a forced exit.
_FORCE_EXIT_FN = None
_APP_STATE: Optional[dict] = None


def main(page: ft.Page) -> None:
    """Main application entry point.
    
    Initializes the Flet application, configures the window, sets up
    application state, and displays the welcome screen.
    
    Args:
        page (ft.Page): Flet page instance provided by the framework.
    """
    logger = logging.getLogger(__name__)
    
    try:
        logger.info("Starting application initialization...")
        
        # Configure page properties
        page.title = app_config.WINDOW_TITLE
        # page.window.* (Flet 0.28); the old page.window_width etc. are ignored,
        # which is why the window never had the configured size.
        width, height = fit_window_to_screen(app_config.WINDOW_WIDTH, app_config.WINDOW_HEIGHT)
        page.window.width = width
        page.window.height = height
        page.window.min_width = app_config.WINDOW_MIN_WIDTH
        page.window.min_height = app_config.WINDOW_MIN_HEIGHT
        page.window.resizable = app_config.WINDOW_RESIZABLE
        # Our icon on the window and taskbar, never Flet's default. Flet passes
        # the path to the native window: .ico on Windows, PNG elsewhere.
        icon_path = app_config.app_icon_path()
        if os.path.isfile(icon_path):
            page.window.icon = icon_path
        # Fonts + Light/Dark themes from the design tokens; mode from Settings.
        theme.apply(page, mode=user_config.get(user_config.APPEARANCE_KEY, "system"))
        page.bgcolor = ft.Colors.SURFACE
        page.padding = 0
        
        logger.info(f"Window configured: {page.window.width}x{page.window.height}")
        
        # Initialize application state
        app_state = initialize_app_state()

        # Set up window event handler for cleanup / background survival.
        # prevent_close makes the OS close button raise a "close" event instead
        # of exiting, so an active migration can hide to the tray; when idle the
        # handler destroys the window itself.
        # Keep the OS awake while a job is active (CONTEXT_CONTRACT §4.3)
        sleep_guard = SleepGuard(app_state)
        sleep_guard.start()
        app_state['sleep_guard'] = sleep_guard  # cleanup (tray Quit) releases it
        if _FORCE_EXIT_FN is not None:
            app_state.setdefault('exit_fn', _FORCE_EXIT_FN)
        global _APP_STATE
        _APP_STATE = app_state

        # A second copy of the app asks us (over the capture-hub IPC) to show up.
        hub = app_state.get('capture_hub')
        if hub is not None:
            hub.on_show_request = lambda: show_window(page, app_state)

        handler = lambda e: handle_window_event(e, app_state, page, sleep_guard)
        page.on_window_event = handler  # legacy attribute (kept for compatibility)
        try:
            page.window.prevent_close = True
            page.window.on_event = handler
        except Exception as e:
            logger.warning(f"Could not configure window close handling: {e}")
        else:
            page.update()  # window attributes only reach the client on update()

        # Show welcome screen (first screen in the flow)
        logger.info("Creating WelcomeScreen...")
        welcome_screen = WelcomeScreen(page, app_state)
        welcome_screen.show(show_back=False, progress_text="Step 1 of 5")
        
        logger.info("Application initialized successfully")
        logger.info("Ready for user interaction")
    
    except Exception as e:
        logger.error("Failed to initialize application", exc_info=e)
        handle_exception(page, e)


# ============================================================================
# Application Entry Point
# ============================================================================

def run_reset(assume_yes: bool = False, ask=input) -> int:
    """``python main.py --reset [--yes]``: back to a first launch (see
    src/utils/reset.py). Refuses while the app is running."""
    lock = InstanceLock()
    if not lock.acquire():
        print(f"{app_config.APP_NAME} is running. Quit it first (tray icon > Quit), then run --reset again.")
        return 1
    try:
        print("This signs out of Spotify and YouTube Music in the app and deletes its\n"
              "history, cache and settings. Your playlists on Spotify and YouTube Music\n"
              "are not touched. Browser cookies and the extension are left as they are.")
        if not assume_yes and ask("Type RESET to continue: ").strip() != "RESET":
            print("Nothing changed.")
            return 1
        from src.utils.reset import reset_to_first_run
        for line in reset_to_first_run():
            print(" - " + line)
        print("Done. The next launch is a first launch.")
        return 0
    finally:
        lock.release()


def set_windows_app_id() -> None:
    """Name this process "Ferry" for Windows (taskbar grouping, tray, toasts)."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            app_config.WINDOWS_APP_USER_MODEL_ID)
    except Exception:
        pass


if __name__ == "__main__":
    # Carry an earlier install (~/.playlist_migrator) over to ~/.ferry FIRST:
    # before the log, the instance lock, the cache or the keystore is opened.
    from src.utils.carry_over import carry_over
    _carry = carry_over()

    setup_logging()

    logger = logging.getLogger(__name__)
    _carry.log_to(logger)
    set_windows_app_id()

    if "--reset" in sys.argv[1:]:
        sys.exit(run_reset("--yes" in sys.argv[1:]))

    # One running copy only. A second launch asks the first to show its window
    # and exits; the lock is held (and the OS drops it on any exit or crash).
    instance_lock = claim_single_instance()
    if instance_lock is None:
        sys.exit(0)

    try:
        # Ensure application directories exist
        logger.info("Ensuring application directories exist...")
        app_config.ensure_app_directories()

        # Re-register the native-messaging host for every detected browser
        # (a browser may have been installed after the app). Never fatal.
        try:
            from src.capture.registry import register_all
            register_all()
        except Exception as e:
            logger.warning(f"Native host registration skipped: {e}")
        
        # Start the Flet application
        logger.info("Starting Flet application...")
        _FORCE_EXIT_FN = os._exit
        ft.app(target=main, assets_dir=str(ASSETS_DIR))

        # The window is gone. Make sure resources are released, then end the
        # process directly instead of waiting on Flet's teardown threads.
        if _APP_STATE is not None:
            cleanup_app_state(_APP_STATE)
        logger.info("Exiting")
        finalize_exit(0, lock=instance_lock)

    except KeyboardInterrupt:
        logger.info("Application interrupted by user")
        sys.exit(0)
    
    except Exception as e:
        logger.critical("Critical error during application startup", exc_info=e)
        print(f"\nCritical Error: {e}", file=sys.stderr)
        print("Check the log file for details.", file=sys.stderr)
        sys.exit(1)
