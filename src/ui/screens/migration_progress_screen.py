"""S3 Move: live progress while a migration runs (docs/design "S3 Move", UX_FLOW §4).

Two update sources feed the screen:

1. Per-track progress callbacks from the worker (``on_progress_update``) give
   the live "Right now" line. They are per playlist and cannot say whether the
   whole batch is done.
2. A 1 s poll of ``MigrationManager.get_batch_progress(job_ids)`` /
   ``get_migration_status()`` drives the overall bar, the matched / couldn't-find
   counters, the per-playlist list, the wait banners and the completion
   decision. The persisted job rows are the source of truth, so this is correct
   for 1 or 50 playlists and for jobs resumed after a restart.

Layout (top to bottom): title, one wait banner (priority auth > throttle >
paused > "reconnected"), a progress card (bar, right-now, counters, ETA), the
collapsible playlist list, and a footer with the background note and
Stop / Pause / Resume. The settings gear is disabled while a job runs.
"""

import asyncio
import logging
import math
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import flet as ft

from src.migrators.migration_manager import MigrationManager
from src.ui import kit, theme
from src.ui.base_screen import BaseScreen
from src.ui.theme import RADIUS, SPACE

logger = logging.getLogger(__name__)

# Status chip kinds (design: Done / Moving / Waiting / Needs reconnect / Stopped).
CHIP_DONE, CHIP_MOVING, CHIP_WAITING, CHIP_RECONNECT, CHIP_STOPPED = (
    "done", "moving", "waiting", "reconnect", "stopped")

# View modes of the whole screen.
MODE_STARTING, MODE_RUNNING, MODE_PAUSING, MODE_PAUSED, MODE_COMPLETE = (
    "starting", "running", "pausing", "paused", "complete")

# Banner kinds, in priority order (first match wins).
BANNER_AUTH, BANNER_OFFLINE, BANNER_THROTTLE, BANNER_PAUSED, BANNER_RECONNECTED = (
    "auth", "offline", "throttle", "paused", "reconnected")
OFFLINE_TEXT = "Can't reach the internet. Waiting for it to come back; nothing is lost."


def _fmt(n: int) -> str:
    return f"{int(n):,}"


def _c(page, role: str) -> str:
    return theme.role_color(page, role)


class MigrationProgressScreen(BaseScreen):
    """Monitors a running migration and hands off to Results when it is done."""

    FULL_SCREEN = True

    # Cadence of the status poll (and of per-track UI refreshes).
    POLL_INTERVAL_SECONDS = 1.0
    # Hold the 100% state this long before going to Results.
    COMPLETION_DELAY_SECONDS = 2.0
    # The ETA needs this many songs moved in this session to be meaningful.
    ETA_MIN_TRACKS = 50
    # A small run gets an estimate sooner (a 25-song playlist never reached 50).
    ETA_MIN_TRACKS_FLOOR = 5
    ETA_MIN_SECONDS = 20
    # "Reconnected automatically." stays visible this long.
    RECONNECTED_HOLD_SECONDS = 5.0
    # Auto-collapse the playlist list above this many playlists.
    COLLAPSE_ABOVE = 10
    # YouTube Music playlists hold at most this many songs.
    SHARD_SIZE = 5000

    TITLE = "Moving your music"
    TITLE_RESUMED = "Welcome back. Picking up where you left off"
    STOP_TITLE = "Stop moving music?"
    STOP_BODY = ("Playlists already finished stay on YouTube Music. Anything half-finished "
                 "stays half-finished. You can run it again later and the finished songs "
                 "won't be duplicated.")
    BACKGROUND_NOTE = ("You can close this window. The migration keeps running in the "
                       "background and we'll notify you when it's done.")
    TOAST_TRAY = "Still running in the background. Find me in the system tray."
    TOAST_MINIMIZED = "Still running in the background."
    CATALOGUE_TIP = "Usually these simply aren't in YouTube Music's catalogue."

    AUTH_TEXT = {
        "youtube": "YouTube Music signed you out. Click Reconnect to continue. Nothing is lost.",
        "spotify": "Spotify signed you out. Click Reconnect to continue. Nothing is lost.",
    }
    AUTH_BUTTON = {"youtube": "Reconnect YouTube Music", "spotify": "Reconnect Spotify"}
    # Kept for callers/tests that referenced the old constant.
    AUTH_BANNER_TEXT = AUTH_TEXT["youtube"]

    RECONNECT_MESSAGES = {
        "no_extension": "We can't see the browser extension. Open your browser, then try again.",
        "signed_out": "You're not signed in to YouTube Music in your browser. Sign in there, then try again.",
        "network": "We couldn't reach YouTube Music. Check your internet and try again.",
        "rate_limited": "YouTube Music asked us to slow down. Wait a minute, then try again.",
    }

    def __init__(self, page: ft.Page, app_state: Dict[str, Any]):
        super().__init__(page, app_state)

        # Migration state
        self.migration_manager: Optional[MigrationManager] = None
        self.job_ids: List[str] = []
        self.current_playlist_index = 0
        self.current_playlist_name = ""
        self.current_track_index = 0
        self.current_playlist_total = 0
        self.current_track_name = ""
        self.total_playlists = 0
        self.total_tracks = 0
        self.processed_tracks = 0
        self.matched_count = 0
        self.failed_count = 0
        self.start_time: Optional[float] = None
        self.is_paused = False          # the user (or engine) asked to pause
        self.is_cancelled = False
        self.is_complete = False
        self.last_batch: Optional[Dict[str, Any]] = None
        self.last_status: Dict[str, Any] = {}
        self.resumed = bool(app_state.get('resume_job_ids'))
        self.mode = MODE_STARTING

        # ETA measurement: songs moved in THIS session over time spent actually moving.
        self._baseline_processed: Optional[int] = None
        self._active_seconds = 0.0
        self._last_tick: Optional[float] = None

        # UI update throttling
        self.last_update_time = 0.0
        self.update_lock = threading.RLock()
        self._poll_timer: Optional[threading.Timer] = None

        # Banner / list state
        self.wait_banner_kind: Optional[str] = None
        self._banner_signature: Any = None
        self._was_auth = False
        self._reconnected_until = 0.0
        self.list_open: Optional[bool] = None   # decided on the first batch

        # UI references (built in build())
        self.title_text: Optional[ft.Text] = None
        self.bar_label: Optional[ft.Text] = None
        self.progress_bar: Optional[ft.ProgressBar] = None
        self.jobs_label: Optional[ft.Text] = None
        self.now_block: Optional[ft.Column] = None
        self.now_line: Optional[ft.Text] = None
        self.now_index: Optional[ft.Text] = None
        self.matched_text: Optional[ft.Text] = None
        self.failed_text: Optional[ft.Text] = None
        self.time_text: Optional[ft.Text] = None
        self.banner_holder: Optional[ft.Column] = None
        self.reconnect_button: Optional[ft.Control] = None
        self.reconnect_status: Optional[ft.Text] = None
        self.list_header_count: Optional[ft.Text] = None
        self.list_container: Optional[ft.Container] = None
        self.list_chevron: Optional[ft.Icon] = None
        self.list_rows: Optional[ft.Column] = None
        self.actions_row: Optional[ft.Row] = None
        self.stop_dialog: Optional[ft.AlertDialog] = None

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def build(self) -> ft.Control:
        p = self.page
        self.title_text = kit.text(self.TITLE_RESUMED if self.resumed else self.TITLE, p,
                                   "headlineMedium", "onSurface")

        self.banner_holder = ft.Column([], spacing=SPACE["sm"], visible=False)

        # --- progress card
        self.bar_label = ft.Text("", style=theme.text_style("titleLarge", font_family=theme.family_for(600)),
                                 color=_c(p, "onSurface"))
        self.progress_bar = ft.ProgressBar(value=0.0, bar_height=8, color=_c(p, "primary"),
                                           bgcolor=_c(p, "surfaceContainerHighest"),
                                           border_radius=4, data="bar")
        self.jobs_label = kit.text("", p, "bodyMedium", "onSurfaceVariant")
        bar_block = ft.Column([self.bar_label, self.progress_bar, self.jobs_label], spacing=10)

        self.now_line = ft.Text("", style=theme.text_style("titleMedium"), color=_c(p, "onSurface"),
                                max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, spans=[])
        self.now_index = kit.text("", p, "bodyMedium", "onSurfaceVariant")
        self.now_block = ft.Column(
            [kit.text("Right now", p, "labelMedium", "onSurfaceVariant"), self.now_line, self.now_index],
            spacing=2, visible=False)

        self.matched_text = ft.Text("Matched 0", style=theme.text_style("labelLarge"),
                                    color=_c(p, "success"))
        self.failed_text = ft.Text("Couldn't find 0", style=theme.text_style("bodyMedium"),
                                   color=_c(p, "onSurfaceVariant"))
        self.time_text = ft.Text("", style=theme.text_style("bodyMedium"), color=_c(p, "onSurface"),
                                 expand=True)
        counters = ft.Row([
            ft.Row([ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=18, color=_c(p, "success")),
                    self.matched_text], spacing=6, tight=True),
            ft.Container(ft.Row([ft.Icon(ft.Icons.SEARCH_OFF_ROUNDED, size=18, color=_c(p, "onSurfaceVariant")),
                                 self.failed_text], spacing=6, tight=True), tooltip=self.CATALOGUE_TIP),
            ft.Container(ft.Row([ft.Icon(ft.Icons.SCHEDULE_ROUNDED, size=18, color=_c(p, "onSurfaceVariant")),
                                 self.time_text], spacing=6, alignment=ft.MainAxisAlignment.END,
                                vertical_alignment=ft.CrossAxisAlignment.START), expand=True),
        ], spacing=24, vertical_alignment=ft.CrossAxisAlignment.START)

        card = kit.card(p, ft.Column([
            bar_block,
            self._rule(),
            self.now_block,
            counters,
        ], spacing=SPACE["lg"]), padding=24, data="progress-card")

        # --- playlist list
        self.list_header_count = kit.text("", p, "bodyMedium", "onSurfaceVariant")
        self.list_chevron = ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=24, color=_c(p, "onSurfaceVariant"))
        self.list_rows = ft.Column([], spacing=1, visible=False)
        header = ft.Container(
            ft.Row([ft.Text("Playlists", style=theme.text_style("titleMedium"), color=_c(p, "onSurface"),
                            expand=True),
                    self.list_header_count,
                    ft.Container(self.list_chevron, width=40, height=40, alignment=ft.alignment.center)],
                   spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=56, padding=ft.padding.only(left=20, right=12), bgcolor=_c(p, "surfaceContainerLow"),
            on_click=self._toggle_list, ink=True, data="list-toggle")
        self.list_container = ft.Container(
            ft.Column([header, ft.Container(self.list_rows, bgcolor=_c(p, "outlineVariant"))], spacing=0),
            border=ft.border.all(1, _c(p, "outlineVariant")), border_radius=RADIUS["lg"],
            clip_behavior=ft.ClipBehavior.HARD_EDGE, data="playlist-list")

        # --- footer
        self.actions_row = ft.Row([], spacing=SPACE["sm"], tight=True)
        note = ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=18, color=_c(p, "onSurfaceVariant")),
                       ft.Text(self.BACKGROUND_NOTE, style=theme.text_style("bodySmall", size=13, height=18 / 13),
                               color=_c(p, "onSurfaceVariant"), expand=True)],
                      spacing=SPACE["sm"], vertical_alignment=ft.CrossAxisAlignment.START, expand=True)
        footer = kit.footer(p, [self.actions_row], left=ft.Container(note, expand=True,
                                                                     padding=ft.padding.only(right=SPACE["lg"])))

        body = kit.body(p, [self.title_text, self.banner_holder, card, self.list_container], spacing=16)
        self._render_actions()
        self._render_header_defaults()

        # First-close toast: main.py calls this when the window hides to the tray.
        self.app_state['on_hidden_to_background'] = self._on_hidden_to_background

        # Start migration after the UI is built
        if hasattr(self.page, 'run_task'):
            self.page.run_task(self.start_migration)

        screen = kit.screen(p, body, step=2, footer_bar=footer, settings_enabled=False)
        self._dim_disabled_gear(screen)
        return screen

    @staticmethod
    def _dim_disabled_gear(root: ft.Control) -> None:
        """kit.header gives the gear an explicit icon colour, which Flet keeps even
        when disabled; the design dims it to 38%."""
        stack = [root]
        while stack:
            c = stack.pop()
            if getattr(c, "data", None) == "settings":
                c.opacity = 0.38
                return
            for attr in ("controls",):
                stack.extend(getattr(c, attr, None) or [])
            inner = getattr(c, "content", None)
            if inner is not None:
                stack.append(inner)

    def _rule(self) -> ft.Container:
        return ft.Container(height=1, bgcolor=_c(self.page, "outlineVariant"))

    def _render_header_defaults(self) -> None:
        """First paint (before any poll): totals from the selection, 'starting' state."""
        selected = self.app_state.get('selected_playlists') or []
        total = sum(int(p.get('tracks_count', p.get('track_count', 0)) or 0) for p in selected)
        if not self.total_tracks:
            self.total_tracks = total
            self.total_playlists = len(selected)
        self._update_ui(push=False)

    # ------------------------------------------------------------------
    # Start
    # ------------------------------------------------------------------

    async def start_migration(self) -> None:
        """Create/attach the manager, queue the playlists, start polling."""
        try:
            # Consumed once: a later run from Choose must not look like a resume.
            resume_ids = list(self.app_state.pop('resume_job_ids', None) or [])
            for key, message in (
                ('spotify_client', "Spotify client not initialized"),
                ('youtube_client', "YouTube Music client not initialized"),
                ('cache_manager', "Cache manager not initialized"),
            ):
                if key not in self.app_state:
                    self._fail_start(message)
                    return

            selected_playlists = self.app_state.get('selected_playlists')
            if not resume_ids:
                if selected_playlists is None:
                    self._fail_start("No playlists selected for migration")
                    return
                if not selected_playlists:
                    self._fail_start("No playlists selected")
                    return
                self.total_playlists = len(selected_playlists)
                self.total_tracks = sum(
                    int(p.get('tracks_count', p.get('track_count', 0)) or 0) for p in selected_playlists)
            self.start_time = time.time()

            existing = self.app_state.get('migration_manager') if resume_ids else None
            self.migration_manager = existing or MigrationManager(
                spotify_client=self.app_state['spotify_client'],
                ytmusic_client=self.app_state['youtube_client'],
                cache_manager=self.app_state['cache_manager'],
            )

            # Publish the manager so app-level services (background survival and
            # sleep inhibition in main.py) see an active migration (contract §4.3).
            self.app_state['migration_manager'] = self.migration_manager

            # Wire auth-pause -> silent re-capture through the extension bridge.
            hub = self.app_state.get('capture_hub')
            if hub is not None:
                try:
                    hub.attach_engine(self.migration_manager)
                except Exception as e:
                    logger.warning(f"Could not attach capture hub: {e}")

            if existing is None:
                self.migration_manager.start()

            if resume_ids:
                job_ids = resume_ids
            else:
                # Off the UI thread: queueing fetches every playlist's songs from
                # Spotify (and checks a top-up's playlist still exists), which
                # froze the window on a big selection.
                job_ids = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: self.migration_manager.migrate_playlists(
                        playlists=selected_playlists, progress_callback=self.on_progress_update))

            # Starting the engine resumes interrupted jobs from an earlier session
            # (they run first). Follow every active job, not only the ones just
            # picked: otherwise the screen waits on its own queued playlists
            # while the log shows others being migrated.
            try:
                active = list(self.migration_manager.get_active_job_ids() or [])
            except Exception as ex:  # noqa: BLE001 - fall back to this run's jobs
                logger.debug(f"Could not list active jobs: {ex}")
                active = []
            self.job_ids = list(dict.fromkeys(active + list(job_ids or [])))
            if len(self.job_ids) > len(job_ids or []):
                logger.info(f"Following {len(self.job_ids) - len(job_ids or [])} interrupted "
                            f"migration(s) resumed alongside this run")
            self.app_state['migration_job_ids'] = self.job_ids
            self.total_playlists = len(self.job_ids) or self.total_playlists

            # Playlists Spotify refused (e.g. someone else's): say so, by name.
            # This read as "nothing selected" before.
            try:
                refused = list(self.migration_manager.get_last_unreadable() or [])
            except Exception:  # noqa: BLE001
                refused = []
            from src.ui import unreadable
            self.app_state['unreadable_skipped'] = refused
            if not self.job_ids:
                self._fail_start(unreadable.full(refused) if refused else
                                 "Nothing to migrate: the selected playlists have no songs.")
                return
            if refused:
                kit.toast(self.page, unreadable.summary(refused) + " The others are moving.", "info")

            self._schedule_poll(delay=0.0)

        except Exception as e:
            logger.error(f"Failed to start migration: {e}", exc_info=True)
            self._fail_start(f"Failed to start migration: {e}")

    def _fail_start(self, message: str) -> None:
        """Show a start-up problem as an error banner with a way back to S2."""
        logger.error(f"Migration could not start: {message}")
        self._set_banner_content(error=message)

    # ------------------------------------------------------------------
    # Status poll (batch progress, completion, auth/throttle visibility)
    # ------------------------------------------------------------------

    def _schedule_poll(self, delay: Optional[float] = None) -> None:
        if self.is_cancelled or self.is_complete:
            return
        interval = self.POLL_INTERVAL_SECONDS if delay is None else delay
        timer = threading.Timer(interval, self._poll_status)
        timer.daemon = True
        self._poll_timer = timer
        timer.start()

    def _cancel_poll(self) -> None:
        timer = self._poll_timer
        self._poll_timer = None
        if timer is not None:
            timer.cancel()

    def _poll_status(self) -> None:
        try:
            done = self.refresh_from_manager()
        except Exception:
            logger.debug("Status refresh failed", exc_info=True)
            done = False
        if self.is_cancelled:
            return
        if done:
            self._finish(self.last_batch)
        else:
            self._schedule_poll()

    def refresh_from_manager(self) -> bool:
        """Pull batch progress and status from the engine and update the UI.

        Returns True when every job of this run is completed/failed. A
        ``paused_auth`` job or a throttled wait returns False: waiting, not done.
        """
        if not self.migration_manager or not self.job_ids:
            return False

        batch = self.migration_manager.get_batch_progress(self.job_ids)
        status: Dict[str, Any] = {}
        try:
            status = self.migration_manager.get_migration_status() or {}
        except Exception:
            status = {}

        with self.update_lock:
            self.last_status = status
            self._apply_batch(batch)
            self._apply_wait_state(batch, status)
            self._track_rate(batch)
            self.last_batch = batch
            self.last_update_time = time.time()
            self._update_ui()

        return bool(batch.get('all_done')) and not self.is_cancelled

    def _apply_batch(self, batch: Dict[str, Any]) -> None:
        """Copy aggregate numbers from a batch-progress dict into screen state."""
        jobs = batch.get('jobs') or []
        if jobs:
            self.total_playlists = len(jobs)
        if batch.get('total_tracks'):
            self.total_tracks = int(batch['total_tracks'])
        self.processed_tracks = int(batch.get('processed_tracks') or 0)
        self.matched_count = int(batch.get('matched_tracks') or 0)
        self.failed_count = int(batch.get('failed_tracks') or 0)
        if self.list_open is None:
            self.list_open = len(jobs) <= self.COLLAPSE_ABOVE

        running = [i for i, j in enumerate(jobs) if j.get('status') == 'in_progress']
        waiting = [i for i, j in enumerate(jobs)
                   if j.get('status') in ('queued', MigrationManager.PAUSED_AUTH_STATUS)]
        if running:
            idx = running[0]
        elif waiting:
            idx = waiting[0]
        elif jobs:
            idx = len(jobs) - 1
        else:
            idx = 0
        self.current_playlist_index = idx
        if jobs:
            job = jobs[idx]
            self.current_playlist_name = job.get('playlist_name') or self.current_playlist_name
            self.current_playlist_total = int(job.get('total_tracks') or 0)
            if job.get('status') in ('completed', 'failed', 'cancelled'):
                self.current_track_index = self.current_playlist_total

    # ---- wait state / banners ------------------------------------------------

    def _auth_service(self, batch: Dict[str, Any], status: Dict[str, Any]) -> str:
        service = str(batch.get('auth_service') or status.get('auth_service') or 'youtube').lower()
        return 'spotify' if service == 'spotify' else 'youtube'

    def _apply_wait_state(self, batch: Dict[str, Any], status: Dict[str, Any]) -> None:
        """Decide the view mode and which (if any) banner shows.

        Priority: auth > offline > throttle > paused > "reconnected automatically".
        """
        auth_required = bool(batch.get('auth_required') or status.get('auth_required'))
        throttle = status.get('throttle') or batch.get('throttle') or {}
        if 'is_paused' in status:
            self.is_paused = bool(status['is_paused'])
        working = int(batch.get('in_progress_jobs') or 0) > 0

        if batch.get('all_done'):
            self.mode = MODE_COMPLETE
        elif self.is_paused and not auth_required:
            self.mode = MODE_PAUSING if working else MODE_PAUSED
        else:
            self.mode = MODE_RUNNING

        now = time.time()
        if self._was_auth and not auth_required:
            self._reconnected_until = now + self.RECONNECTED_HOLD_SECONDS
        self._was_auth = auth_required

        if auth_required:
            service = self._auth_service(batch, status)
            kind, signature = BANNER_AUTH, (BANNER_AUTH, service)
        elif status.get('offline') or batch.get('offline'):
            kind, signature = BANNER_OFFLINE, (BANNER_OFFLINE,)
        elif throttle.get('throttled'):
            kind = BANNER_THROTTLE
            signature = (BANNER_THROTTLE, throttle.get('reason'), throttle.get('until'))
        elif self.mode == MODE_PAUSED:
            kind, signature = BANNER_PAUSED, (BANNER_PAUSED,)
        elif now < self._reconnected_until and self.mode != MODE_COMPLETE:
            kind, signature = BANNER_RECONNECTED, (BANNER_RECONNECTED,)
        else:
            kind, signature = None, None
        self._set_wait_banner(kind, signature, batch, status, throttle)

    @staticmethod
    def _hhmm(until: Any) -> str:
        if not until:
            return ""
        try:
            return datetime.fromtimestamp(float(until)).strftime('%H:%M')
        except (TypeError, ValueError, OSError, OverflowError):
            return ""

    @classmethod
    def _throttle_parts(cls, throttle: Dict[str, Any]):
        """(icon, before, bold, after) for the throttle banner."""
        when = cls._hhmm(throttle.get('until'))
        if throttle.get('reason') == 'quota':
            if when:
                return (ft.Icons.BEDTIME_OUTLINED, "Daily limit reached. Continuing at ", when,
                        ". You don't need to do anything.")
            return (ft.Icons.BEDTIME_OUTLINED,
                    "Daily limit reached. Continuing later; you don't need to do anything.", "", "")
        if when:
            return (ft.Icons.COFFEE_OUTLINED, "Taking a short break until ", when,
                    ". YouTube Music asked us to slow down. This is normal.")
        return (ft.Icons.COFFEE_OUTLINED,
                "Taking a short break. YouTube Music asked us to slow down. This is normal.", "", "")

    @classmethod
    def _throttle_message(cls, throttle: Dict[str, Any]) -> str:
        """Plain-text throttle banner copy (what the banner reads like)."""
        _icon, pre, bold, post = cls._throttle_parts(throttle)
        return f"{pre}{bold}{post}"

    def _set_wait_banner(self, kind: Optional[str], signature: Any, batch: Dict[str, Any],
                         status: Dict[str, Any], throttle: Dict[str, Any]) -> None:
        """Show/hide the banner. Rebuilds the controls only when it changes."""
        if signature == self._banner_signature and kind == self.wait_banner_kind:
            return
        self.wait_banner_kind = kind
        self._banner_signature = signature
        if kind == BANNER_AUTH:
            self._set_banner_content(auth_service=self._auth_service(batch, status))
        elif kind == BANNER_OFFLINE:
            self._set_banner_content(offline=True)
        elif kind == BANNER_THROTTLE:
            self._set_banner_content(throttle=throttle)
        elif kind == BANNER_PAUSED:
            self._set_banner_content(paused=True)
        elif kind == BANNER_RECONNECTED:
            self._set_banner_content(reconnected=True)
        else:
            self._set_banner_content()

    def _banner_shell(self, kind: str, icon: str, children: List[ft.Control],
                      action: Optional[ft.Control] = None, filled_icon: bool = False) -> ft.Container:
        """A banner shaped like the design: icon, copy (with a bold time), optional action."""
        p = self.page
        bg, fg = {
            "error": ("errorContainer", "onErrorContainer"),
            "warning": ("warningContainer", "onWarningContainer"),
            "info": ("infoContainer", "onInfoContainer"),
            "success": ("successContainer", "onSuccessContainer"),
        }[kind]
        message = ft.Text(spans=children, style=theme.text_style("bodyMedium", weight=ft.FontWeight.W_500),
                          color=_c(p, fg), expand=True)
        row: List[ft.Control] = [ft.Icon(icon, size=22, color=_c(p, fg)), message]
        if action is not None:
            row.append(action)
        return ft.Container(
            ft.Row(row, spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=_c(p, bg), border_radius=RADIUS["md"],
            padding=ft.padding.only(left=16, right=12 if action is not None else 16, top=12, bottom=12),
            data=f"banner:{kind}")

    @staticmethod
    def _span(text: str, bold: bool = False) -> ft.TextSpan:
        return ft.TextSpan(text, style=ft.TextStyle(weight=ft.FontWeight.W_700) if bold else None)

    def _set_banner_content(self, auth_service: Optional[str] = None, throttle: Optional[dict] = None,
                            paused: bool = False, reconnected: bool = False, offline: bool = False,
                            error: Optional[str] = None) -> None:
        holder = self.banner_holder
        if holder is None:
            return
        p = self.page
        controls: List[ft.Control] = []
        if auth_service:
            error = _c(p, "error")
            self.reconnect_button = ft.FilledButton(
                text=self.AUTH_BUTTON[auth_service], on_click=self._on_reconnect_click, height=40,
                style=ft.ButtonStyle(shape=ft.StadiumBorder(), bgcolor=error, color=_c(p, "onError"),
                                     padding=ft.padding.symmetric(horizontal=20),
                                     text_style=theme.text_style("labelLarge")),
                data=f"reconnect:{auth_service}")
            self.reconnect_status = kit.text("", p, "bodySmall", "onSurfaceVariant")
            self.reconnect_status.visible = False
            controls = [self._banner_shell("error", ft.Icons.LINK_OFF_ROUNDED,
                                           [self._span(self.AUTH_TEXT[auth_service])], self.reconnect_button),
                        self.reconnect_status]
        elif offline:
            controls = [self._banner_shell("warning", ft.Icons.WIFI_OFF_ROUNDED,
                                           [self._span(OFFLINE_TEXT)])]
        elif throttle is not None:
            icon, pre, bold, post = self._throttle_parts(throttle)
            spans = [self._span(pre)] + ([self._span(bold, True)] if bold else []) + \
                    ([self._span(post)] if post else [])
            controls = [self._banner_shell("warning", icon, spans)]
        elif paused:
            controls = [self._banner_shell("info", ft.Icons.PAUSE_CIRCLE_OUTLINE_ROUNDED,
                                           [self._span("Paused. Click Resume when you're ready.")])]
        elif reconnected:
            controls = [self._banner_shell("success", ft.Icons.CHECK_CIRCLE_ROUNDED,
                                           [self._span("Reconnected automatically.")])]
        elif error:
            back = ft.FilledButton(
                text="Choose playlists", on_click=self._go_back_to_selection, height=40,
                style=ft.ButtonStyle(shape=ft.StadiumBorder(), bgcolor=_c(p, "error"), color=_c(p, "onError"),
                                     padding=ft.padding.symmetric(horizontal=20),
                                     text_style=theme.text_style("labelLarge")))
            controls = [self._banner_shell("error", ft.Icons.ERROR_OUTLINE_ROUNDED,
                                           [self._span(error)], back)]
            self.wait_banner_kind = "error"
        holder.controls = controls
        holder.visible = bool(controls)
        if not auth_service:
            self.reconnect_button = None
            self.reconnect_status = None
        if error:
            self._safe_update()

    # ---- reconnect -----------------------------------------------------------

    def _on_reconnect_click(self, e=None) -> None:
        """Manual Reconnect on the auth banner: ask the extension for a fresh sign-in."""
        service = 'youtube'
        batch = self.last_batch or {}
        if self._auth_service(batch, self.last_status) == 'spotify':
            service = 'spotify'
        if service == 'spotify':
            callback = self.app_state.get('reconnect_spotify')
            if callable(callback):
                threading.Thread(target=callback, name="sp-reconnect", daemon=True).start()
            else:
                self._set_reconnect_status("Spotify can't be reconnected from here yet. "
                                           "Restart the app and sign in again. Nothing is lost.")
            return
        hub = self.app_state.get('capture_hub')
        if hub is None:
            self._set_reconnect_status("The connection helper isn't running. Please restart the app.")
            return
        self._set_reconnect_status("Reconnecting...")
        if self.reconnect_button is not None:
            self.reconnect_button.disabled = True

        def work():
            try:
                res = hub.request_capture("reauth")
            except Exception as ex:
                logger.error(f"Reconnect failed: {type(ex).__name__}")
                res = None
            self._on_reconnect_result(res)

        threading.Thread(target=work, name="yt-reconnect", daemon=True).start()

    def _on_reconnect_result(self, res) -> None:
        if self.reconnect_button is not None:
            self.reconnect_button.disabled = False
        if res is not None and getattr(res, "ok", False):
            self.app_state['youtube_client'] = res.client
            self._set_reconnect_status("Reconnected.")
            # The engine swaps the client and re-queues parked jobs; the next
            # poll clears the banner once auth_required is no longer set.
        else:
            code = getattr(res, "code", None)
            self._set_reconnect_status(self.RECONNECT_MESSAGES.get(
                code, "We couldn't reconnect. Make sure you're signed in to YouTube Music, then try again."))

    def _set_reconnect_status(self, text: str) -> None:
        if self.reconnect_status is not None:
            self.reconnect_status.value = text
            self.reconnect_status.visible = bool(text)
        self._safe_update()

    def _finish(self, batch: Optional[Dict[str, Any]]) -> None:
        """Hold the 100% state a moment, then move to Results."""
        if self.is_complete or self.is_cancelled:
            return
        self.is_complete = True
        self._cancel_poll()
        timer = threading.Timer(self.COMPLETION_DELAY_SECONDS, self.on_migration_complete,
                                kwargs={'batch': batch})
        timer.daemon = True
        timer.start()

    # ------------------------------------------------------------------
    # Per-track progress (live "Right now" line)
    # ------------------------------------------------------------------

    def on_progress_update(self, playlist_name: str, current: int, total: int, track_name: str,
                           matched: int = 0, failed: int = 0) -> None:
        """Per-track callback from the worker. Never decides completion."""
        with self.update_lock:
            self.current_playlist_name = playlist_name
            self.current_track_index = current
            self.current_playlist_total = total
            self.current_track_name = track_name

            # Before the first poll result arrives, the per-playlist counters
            # are the best numbers we have. After it, the batch owns them.
            if self.last_batch is None:
                self.matched_count = matched
                self.failed_count = failed
                self.processed_tracks = current

            current_time = time.time()
            if current_time - self.last_update_time >= self.POLL_INTERVAL_SECONDS:
                self.last_update_time = current_time
                self._update_ui()

    # ------------------------------------------------------------------
    # ETA
    # ------------------------------------------------------------------

    def _track_rate(self, batch: Dict[str, Any]) -> None:
        """Accumulate time spent actually moving (not paused / waiting)."""
        now = time.time()
        if self._baseline_processed is None:
            self._baseline_processed = self.processed_tracks
        moving = (self.mode == MODE_RUNNING and not batch.get('auth_required')
                  and not (batch.get('offline') or self.last_status.get('offline'))
                  and not (batch.get('throttle') or {}).get('throttled')
                  and not (self.last_status.get('throttle') or {}).get('throttled'))
        if self._last_tick is not None and moving:
            self._active_seconds += min(now - self._last_tick, 5 * self.POLL_INTERVAL_SECONDS)
        self._last_tick = now

    @staticmethod
    def format_eta(remaining_seconds: float) -> str:
        """UX_FLOW §4.1 wording for a remaining time in seconds."""
        s = max(0.0, float(remaining_seconds))
        if s < 3600:
            m = max(1, round(s / 60))
            return f"About {m} minute{'s' if m != 1 else ''} left"
        hours = round(s / 3600)
        if s <= 12 * 3600:
            return f"About {hours} hour{'s' if hours != 1 else ''} left"
        if s <= 48 * 3600:
            return f"About {hours} hours. It keeps running overnight and resumes if interrupted."
        days = round(s / 86400)
        return (f"About {days} days. It's safe to leave this running or restart your "
                "computer; it resumes by itself.")

    def calculate_estimated_time(self) -> str:
        """ETA from the measured rate. It waits for 15% of the run's songs (at
        least 5, at most 50) and 20 s of measured work; before that it says it
        is still working it out."""
        baseline = self._baseline_processed or 0
        moved = max(0, self.processed_tracks - baseline)
        to_do = max(0, (self.total_tracks or 0) - baseline)
        needed = min(self.ETA_MIN_TRACKS, max(self.ETA_MIN_TRACKS_FLOOR, -(-to_do * 15 // 100)))
        if (moved < needed or self._active_seconds < self.ETA_MIN_SECONDS
                or not self.total_tracks):
            return "Working out how long this will take…"
        rate = moved / self._active_seconds                # songs per second
        remaining = max(0, self.total_tracks - self.processed_tracks)
        return self.format_eta(remaining / rate)

    def _eta_line(self) -> str:
        if self.mode == MODE_COMPLETE:
            return "All done. Opening your results…"
        if self.wait_banner_kind == BANNER_AUTH:
            return "Waiting for you to reconnect"
        if self.mode in (MODE_PAUSED,):
            return "Paused"
        if self.wait_banner_kind == BANNER_OFFLINE:
            return "Waiting for the internet"
        throttle = (self.last_status.get('throttle') or (self.last_batch or {}).get('throttle') or {})
        if throttle.get('throttled'):
            when = self._hhmm(throttle.get('until'))
            return f"Resuming at {when}" if when else "Taking a short break"
        eta = self.calculate_estimated_time()
        baseline = self._baseline_processed or 0
        if self.resumed and baseline > 0:
            return f"Resumed: {_fmt(baseline)} songs were already moved · {eta}"
        return eta

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _safe_update(self) -> None:
        try:
            self.page.update()
        except Exception:
            pass

    def _update_ui(self, push: bool = True) -> None:
        """Write the current state into the controls (called from worker threads)."""
        if not self.page or self.bar_label is None:
            return

        total = self.total_tracks
        done = min(self.processed_tracks, total) if total else self.processed_tracks
        frac = max(0.0, min(1.0, done / total)) if total else 0.0
        pct = int(math.floor(frac * 100))
        self.bar_label.value = f"{_fmt(done)} of {_fmt(total)} songs · {pct}%"
        self.progress_bar.value = frac
        completed = (self.last_batch or {}).get('completed_jobs', 0)
        n = self.total_playlists
        self.jobs_label.value = f"{completed} of {n} playlists finished"

        show_now = self.mode in (MODE_STARTING, MODE_RUNNING, MODE_PAUSING) and bool(
            self.current_playlist_name)
        self.now_block.visible = show_now
        if show_now:
            self.now_line.value = f"{self.current_playlist_name}"
            track = self.current_track_name
            self.now_line.spans = ([ft.TextSpan(": "), ft.TextSpan(
                track, style=ft.TextStyle(italic=True, weight=ft.FontWeight.W_400))] if track else [])
            self.now_index.value = (f"Playlist {min(self.current_playlist_index + 1, n)} of {n}"
                                    if n > 1 else "")
            self.now_index.visible = n > 1

        self.matched_text.value = f"Matched {_fmt(self.matched_count)}"
        self.failed_text.value = f"Couldn't find {_fmt(self.failed_count)}"
        self.time_text.value = self._eta_line()

        self._render_list()
        self._render_actions()
        if self.title_text is not None:
            self.title_text.value = self.TITLE_RESUMED if self.resumed else self.TITLE

        if push:
            self._safe_update()

    # ---- playlist list ---------------------------------------------------------

    def _toggle_list(self, e=None) -> None:
        self.list_open = not bool(self.list_open)
        self._render_list()
        self._safe_update()

    def _job_chip_kind(self, job: Dict[str, Any], index: int) -> str:
        status = job.get('status')
        if status == 'completed':
            return CHIP_DONE
        if status in ('failed', 'cancelled'):
            return CHIP_STOPPED
        if status == MigrationManager.PAUSED_AUTH_STATUS:
            return CHIP_RECONNECT
        if status == 'in_progress':
            return CHIP_MOVING if self.mode != MODE_PAUSED else CHIP_WAITING
        return CHIP_WAITING

    def _chip(self, kind: str) -> ft.Container:
        p = self.page
        label_style = theme.text_style("labelMedium", letter_spacing=0.3)
        if kind == CHIP_STOPPED:
            fg = _c(p, "onSurfaceVariant")
            return ft.Container(
                ft.Row([ft.Icon(ft.Icons.BLOCK_ROUNDED, size=14, color=fg),
                        ft.Text("Stopped", style=label_style, color=fg)], spacing=4, tight=True),
                border=ft.border.all(1, _c(p, "outline")), border_radius=8, height=24,
                padding=ft.padding.only(left=6, right=8), data="chip:stopped")
        bg, fg, icon, label = {
            CHIP_DONE: ("successContainer", "onSuccessContainer", ft.Icons.CHECK_ROUNDED, "Done"),
            CHIP_MOVING: ("primaryContainer", "onPrimaryContainer", None, "Moving"),
            CHIP_WAITING: ("surfaceContainerHighest", "onSurfaceVariant", ft.Icons.SCHEDULE_ROUNDED, "Waiting"),
            CHIP_RECONNECT: ("errorContainer", "onErrorContainer", ft.Icons.LINK_OFF_ROUNDED, "Needs reconnect"),
        }[kind]
        lead: ft.Control
        if icon is None:
            lead = ft.ProgressRing(width=12, height=12, stroke_width=2, color=_c(p, fg))
        else:
            lead = ft.Icon(icon, size=14, color=_c(p, fg))
        return ft.Container(
            ft.Row([lead, ft.Text(label, style=label_style, color=_c(p, fg))],
                   spacing=6 if icon is None else 4, tight=True),
            bgcolor=_c(p, bg), border_radius=8, height=24,
            padding=ft.padding.only(left=6, right=8), data=f"chip:{kind}")

    def _shard_note(self, job: Dict[str, Any], kind: str) -> str:
        if kind == CHIP_STOPPED:
            return ("Stopped early: YouTube Music wouldn't finish this playlist. "
                    "You can retry it from the results page.")
        if kind == CHIP_WAITING:
            return ""
        total = int(job.get('total_tracks') or 0)
        parts = max(len(job.get('youtube_playlist_ids') or []),
                    math.ceil(total / self.SHARD_SIZE) if total > self.SHARD_SIZE else 0)
        return f"split into {parts}" if parts > 1 else ""

    def _job_row(self, job: Dict[str, Any], index: int) -> ft.Container:
        p = self.page
        kind = self._job_chip_kind(job, index)
        note = self._shard_note(job, kind)
        name_col: List[ft.Control] = [ft.Text(job.get('playlist_name') or "Playlist",
                                              style=theme.text_style("titleSmall", weight=ft.FontWeight.W_500),
                                              color=_c(p, "onSurface"), max_lines=1,
                                              overflow=ft.TextOverflow.ELLIPSIS)]
        if note:
            name_col.append(kit.text(note, p, "bodySmall", "onSurfaceVariant"))
        # A finished playlist shows how many songs it moved (as Done does); one
        # still going shows how far it got, like the headline above it. Mixing
        # the two made a row read 23/30 under a headline of 24 of 30.
        done_so_far = (job.get('matched_tracks') if job.get('status') == 'completed'
                       else job.get('processed_tracks'))
        count = f"{_fmt(done_so_far or 0)}/{_fmt(job.get('total_tracks') or 0)}"
        return ft.Container(
            ft.Row([ft.Container(self._chip(kind), width=148, alignment=ft.alignment.center_left),
                    ft.Column(name_col, spacing=2, expand=True),
                    ft.Text(count, style=theme.text_style("labelLarge"), color=_c(p, "onSurfaceVariant"))],
                   spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=_c(p, "surfaceContainerLow"), padding=ft.padding.symmetric(horizontal=20, vertical=10 if note else 18), data=f"job:{index}")

    def _render_list(self) -> None:
        if self.list_rows is None:
            return
        jobs = (self.last_batch or {}).get('jobs') or []
        completed = (self.last_batch or {}).get('completed_jobs', 0)
        n = len(jobs) or self.total_playlists
        self.list_header_count.value = f"{completed} of {n} finished"
        is_open = bool(self.list_open) if self.list_open is not None else n <= self.COLLAPSE_ABOVE
        self.list_chevron.name = ft.Icons.EXPAND_LESS_ROUNDED if is_open else ft.Icons.EXPAND_MORE_ROUNDED
        self.list_rows.visible = is_open and bool(jobs)
        if is_open:
            self.list_rows.controls = [self._job_row(j, i) for i, j in enumerate(jobs)]

    # ---- footer actions ----------------------------------------------------------

    PAUSE_SLOT_WIDTH = 132      # Pause / Pausing / Resume share it so the footer never reflows

    def _can_pause(self) -> bool:
        """Pause works between playlists, so it needs one more waiting."""
        if self.last_batch is not None:
            return int(self.last_batch.get('queued_jobs') or 0) > 0
        return self.total_playlists > 1

    def _outlined_pause(self) -> ft.OutlinedButton:
        p = self.page
        return ft.OutlinedButton(
            text="Pause", icon=ft.Icons.PAUSE_ROUNDED, on_click=self.on_pause_click, height=40,
            width=self.PAUSE_SLOT_WIDTH, tooltip="Pause after the current playlist",
            style=ft.ButtonStyle(shape=ft.StadiumBorder(), padding=ft.padding.only(left=16, right=20),
                                 text_style=theme.text_style("labelLarge"),
                                 side=ft.BorderSide(1, _c(p, "outline"))),
            data="pause")

    def _render_actions(self) -> None:
        if self.actions_row is None:
            return
        p = self.page
        if self.mode == MODE_COMPLETE:
            self.actions_row.controls = []
            return
        stop = kit.text_button(p, "Stop", on_click=self.on_cancel_click, danger=True)
        stop.data = "stop"
        controls: List[ft.Control] = [stop]
        if self.mode == MODE_PAUSED:
            resume = kit.primary_button(p, "Resume", on_click=self.on_resume_click,
                                        icon=ft.Icons.PLAY_ARROW_ROUNDED, large=False)
            resume.data = "resume"
            resume.width = self.PAUSE_SLOT_WIDTH
            controls.append(resume)
        elif self.mode == MODE_PAUSING:
            fg = _c(p, "onSurfaceVariant")
            controls.append(ft.Container(
                ft.Row([ft.ProgressRing(width=16, height=16, stroke_width=2, color=fg),
                        ft.Text("Pausing…", style=theme.text_style("labelLarge"), color=fg)],
                       spacing=SPACE["sm"], tight=True, alignment=ft.MainAxisAlignment.CENTER),
                height=40, width=self.PAUSE_SLOT_WIDTH, alignment=ft.alignment.center,
                tooltip="Pausing after this playlist", border_radius=RADIUS["full"],
                border=ft.border.all(1, _c(p, "outlineVariant")), data="pausing"))
        elif self._can_pause():
            controls.append(self._outlined_pause())
        self.actions_row.controls = controls

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------

    def on_pause_click(self, e=None) -> None:
        """Pause after the current playlist (engine soft-pause)."""
        if not self.migration_manager:
            return
        try:
            self.migration_manager.pause_migrations()
            self.is_paused = True
            working = int(((self.last_batch or {}).get('in_progress_jobs')) or 0) > 0
            self.mode = MODE_PAUSING if working or self.last_batch is None else MODE_PAUSED
            self._render_actions()
            self._safe_update()
        except Exception as ex:
            logger.error(f"Pause failed: {ex}")
            self._set_banner_content(error=f"Couldn't pause: {ex}")

    def on_resume_click(self, e=None) -> None:
        if not self.migration_manager:
            return
        try:
            self.migration_manager.resume_migrations()
            self.is_paused = False
            self.mode = MODE_RUNNING
            self._banner_signature = None
            self.wait_banner_kind = None
            self._set_banner_content()
            self._render_actions()
            self._safe_update()
        except Exception as ex:
            logger.error(f"Resume failed: {ex}")
            self._set_banner_content(error=f"Couldn't resume: {ex}")

    def on_cancel_click(self, e=None) -> None:
        """Stop: ask first (never claims progress is lost; it isn't)."""
        if self.is_cancelled or self.stop_dialog is not None:
            # A double click opened a second modal dialog that stayed on top of
            # everything and froze the window (release test blocker).
            return
        p = self.page
        keep = kit.text_button(p, "Keep going", on_click=self._close_stop_dialog)
        keep.data = "keep-going"
        stop = kit.danger_button(p, "Stop", self._handle_cancel_confirmed, data="confirm-stop")
        self.stop_dialog = ft.AlertDialog(
            modal=True, bgcolor=_c(p, "surfaceContainerHigh"),
            shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
            title=ft.Text(self.STOP_TITLE, style=theme.text_style("headlineSmall"), color=_c(p, "onSurface")),
            content=ft.Container(ft.Text(self.STOP_BODY, style=theme.text_style("bodyLarge"),
                                         color=_c(p, "onSurfaceVariant")), width=412),
            actions=[keep, stop], actions_alignment=ft.MainAxisAlignment.END,
            on_dismiss=lambda e: None)
        try:
            # page.open/page.close manage the modal barrier. Adding to the
            # overlay by hand (and later removing it) left a near-opaque
            # barrier over the next screen that blocked every click.
            p.open(self.stop_dialog)
        except Exception:
            logger.debug("Could not show the stop dialog", exc_info=True)

    def _close_stop_dialog(self, e=None) -> None:
        dialog, self.stop_dialog = self.stop_dialog, None
        if dialog is None:
            return
        try:
            self.page.close(dialog)       # closes it and its barrier, animated
        except Exception:  # noqa: BLE001 - pages without a client (tests)
            dialog.open = False
            self._safe_update()

    def _handle_cancel_confirmed(self, e=None) -> None:
        """Stop for good: cancel every job, stop the engine, back to Choose."""
        self._close_stop_dialog()
        if self.is_cancelled:
            return  # a second click while leaving: already stopping
        self.is_cancelled = True
        self._cancel_poll()
        manager = self.migration_manager
        if manager is not None:
            try:
                # Returns at once: queued playlists are dropped, the one in
                # progress ends after the song in hand with its matches saved.
                manager.cancel_all(force=True)
            except Exception as ex:  # noqa: BLE001 - leaving must still work
                logger.error(f"Stop failed: {ex}", exc_info=True)
            # Let the engine wind down off the UI thread (it can take a few
            # seconds to finish the song in hand); never freeze the window.
            threading.Thread(target=self._finish_stopping, args=(manager,),
                             name="stop-migration", daemon=True).start()
        self.app_state['migration_manager'] = None
        self._go_back_to_selection()

    @staticmethod
    def _finish_stopping(manager) -> None:
        try:
            manager.stop(timeout=120.0)
        except Exception as ex:  # noqa: BLE001
            logger.warning(f"Engine still winding down: {ex}")

    def _go_back_to_selection(self, e=None) -> None:
        self._release_background_hook()
        from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
        self.navigate_to(PlaylistSelectionScreen)

    # ------------------------------------------------------------------
    # First-close toast
    # ------------------------------------------------------------------

    def _on_hidden_to_background(self, mode: str = 'tray') -> None:
        """main.py hook: the window just hid. Say so once."""
        if self.app_state.get('background_toast_shown'):
            return
        self.app_state['background_toast_shown'] = True
        kit.toast(self.page, self.TOAST_TRAY if mode == 'tray' else self.TOAST_MINIMIZED)

    def _release_background_hook(self) -> None:
        if self.app_state.get('on_hidden_to_background') == self._on_hidden_to_background:
            self.app_state['on_hidden_to_background'] = None

    # ------------------------------------------------------------------
    # Completion -> Results
    # ------------------------------------------------------------------

    def build_results(self, batch: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Aggregate results for the Results screen (same keys S4 reads)."""
        duration = time.time() - self.start_time if self.start_time else 0
        if not batch:
            return {
                'migration_results': {
                    'total_playlists': self.total_playlists,
                    'total_tracks': self.total_tracks,
                    'matched_count': self.matched_count,
                    'failed_count': self.failed_count,
                    'playlists_created': 0,
                    'failed_playlists': 0,
                    'duration': duration,
                },
                'playlist_results': [],
            }

        jobs = batch.get('jobs') or []
        per_playlist = []
        for job in jobs:
            ids = list(job.get('youtube_playlist_ids') or [])
            per_playlist.append({
                'name': job.get('playlist_name') or 'Playlist',
                # Done needs it to list each moved song in the report (the
                # report held only failures without it).
                'playlist_id': job.get('playlist_id'),
                'status': job.get('status'),
                'total_tracks': int(job.get('total_tracks') or 0),
                'matched_tracks': int(job.get('matched_tracks') or 0),
                'failed_count': int(job.get('failed_tracks') or 0),
                'failed_tracks': [],  # per-track detail is read from the DB by S4
                'youtube_playlist_ids': ids,
                'youtube_playlist_url': (
                    f"https://music.youtube.com/playlist?list={ids[0]}" if ids else ''),
                'shard_count': len(ids),
                'error_message': job.get('error_message'),
            })

        return {
            'migration_results': {
                'total_playlists': int(batch.get('total_jobs') or len(jobs)),
                'total_tracks': int(batch.get('total_tracks') or 0),
                'matched_count': int(batch.get('matched_tracks') or 0),
                'failed_count': int(batch.get('failed_tracks') or 0),
                'playlists_created': int(batch.get('playlists_created') or 0),
                'failed_playlists': int(batch.get('failed_jobs') or 0),
                'duration': duration,
            },
            'playlist_results': per_playlist,
        }

    def on_migration_complete(self, batch: Optional[Dict[str, Any]] = None) -> None:
        """Store the aggregate results and go to Results (S4)."""
        if self.is_cancelled:
            return
        self.is_complete = True
        self._cancel_poll()

        results = self.build_results(batch if batch is not None else self.last_batch)
        self.app_state['migration_results'] = results['migration_results']
        self.app_state['playlist_results'] = results['playlist_results']

        self._release_background_hook()
        from src.ui.screens.results_screen import ResultsScreen
        self.navigate_to(ResultsScreen)

    def _handle_back(self, e):
        """No back navigation while a migration runs."""
        pass
