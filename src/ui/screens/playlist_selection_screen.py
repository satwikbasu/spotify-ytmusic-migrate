"""S2 Choose: pick what to move (docs/design/S2 Choose.dc.html, UX_FLOW section 3).

One list with a big "Everything" switch on top. Everything ON means the whole
library (private playlists and Liked Songs included, contract 4.3) and the list
below is dimmed and locked; OFF lets the user pick, with live search.

Colours come from ``theme.role_color`` and text from ``theme.text_style`` /
``kit.text`` only. The ``app_state`` contract with S3 is unchanged:
``app_state['selected_playlists']`` is the list of chosen playlist dicts.
"""

import asyncio
from datetime import datetime
import logging
import math
from typing import Any, Dict, List, Optional, Set

import flet as ft

from src.ui import kit, theme
from src.ui.base_screen import BaseScreen
from src.ui.theme import RADIUS, SPACE
from src.fetchers.spotify_fetcher import SpotifyFetcher
from src.utils import user_config
from src.utils.cache_manager import CacheManager
from src.utils.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

YT_PLAYLIST_CAP = 5000          # YouTube Music playlist limit; bigger ones are split
SECONDS_PER_TRACK = 2           # jittered budget, contract 4.3
BIG_RUN_SONGS = 10_000          # confirm sheet threshold (UX_FLOW 3.3)
BIG_RUN_PLAYLISTS = 50
ROW_HEIGHT = 56

# Library load states. "ready" shows the list; the rest replace it (design frames).
LOADING, READY, EMPTY_LIBRARY, ALL_EMPTY, NETWORK, ERROR = (
    "loading", "ready", "empty-library", "all-empty", "network", "error")

_MESSAGES = {
    # state: (icon, text, button label)
    EMPTY_LIBRARY: (ft.Icons.LIBRARY_MUSIC_OUTLINED,
                    "Your Spotify library looks empty: no playlists or liked songs. "
                    "Add some music on Spotify, then come back.", "Refresh"),
    ALL_EMPTY: (ft.Icons.QUEUE_MUSIC_ROUNDED,
                "All your playlists are empty, so there's nothing to move yet.", "Refresh"),
    NETWORK: (ft.Icons.WIFI_OFF_ROUNDED,
              "Can't reach the internet right now. We'll keep trying, and nothing is lost.",
              "Try again"),
    ERROR: (ft.Icons.ERROR_OUTLINE_ROUNDED,
            "Something went wrong reading your Spotify library. Please try again.", "Try again"),
}
_NETWORK_WORDS = ("connection", "network", "name resolution", "max retries", "unreachable",
                  "timed out", "timeout", "getaddrinfo")


COVER_CACHE_KEY = '_cover_controls'

# The fetched library is kept in app_state so Back, Settings and Start do not
# re-fetch it every time S2 is rebuilt. It belongs to one Spotify connection and
# one Liked Songs preference; Refresh, a new connection or a changed preference
# fetches fresh.
LIBRARY_KEY = "spotify_library"
# On disk too (CacheManager.library_snapshots), so a restart skips the fetch.
# A saved list older than this is fetched fresh.
SNAPSHOT_MAX_AGE_DAYS = 7
# Picks survive a trip to Settings (Back to Connect still clears them).
SELECTION_KEY = "s2_selection"
# The Everything switch starts OFF with nothing picked; once the user turns it
# on it stays on for the rest of the session (never across restarts, where a
# forgotten switch could start a whole-library run).
EVERYTHING_KEY = "s2_everything"
# Playlist ids in the user's YouTube Music library, read once per session so a
# playlist deleted there stops showing "Already moved". Cleared when a
# migration starts (it creates playlists) and on Refresh.
YT_LIBRARY_KEY = "yt_library_playlist_ids"


def cached_library(app_state: dict, spotify_client, include_liked: bool) -> Optional[Dict[str, Any]]:
    """This session's copy: ``{"items", "fetched_at", ...}`` or None."""
    entry = app_state.get(LIBRARY_KEY)
    if (entry and spotify_client is not None and entry.get("client") is spotify_client
            and entry.get("include_liked") == include_liked):
        return entry
    return None


def fetched_ago(fetched_at: Optional[datetime], now: Optional[datetime] = None) -> str:
    """'just now' / '5 minutes ago' / '3 hours ago' / '2 days ago'."""
    if fetched_at is None:
        return "just now"
    seconds = max(0, ((now or datetime.now()) - fetched_at).total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    return "just now"


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def estimate_text(songs: int) -> str:
    """UX_FLOW 3.3: < 1 h -> minutes, < 24 h -> hours, else days (+ background note)."""
    seconds = max(0, songs) * SECONDS_PER_TRACK
    if seconds < 3600:
        m = max(1, _round_half_up(seconds / 60))
        return f"{m} minute{'' if m == 1 else 's'}"
    if seconds < 86400:
        h = _round_half_up(seconds / 3600)
        return f"{h} hour{'' if h == 1 else 's'}"
    d = _round_half_up(seconds / 86400)
    return (f"{d} day{'' if d == 1 else 's'}. "
            "It runs in the background and resumes if interrupted")


def split_count(tracks_count: int) -> int:
    """K destination playlists for a source of this size (0 when no split is needed)."""
    return math.ceil(tracks_count / YT_PLAYLIST_CAP) if tracks_count > YT_PLAYLIST_CAP else 0


def _songs(n: int) -> str:
    return f"{n:,} song{'' if n == 1 else 's'}"


class PlaylistSelectionScreen(BaseScreen):
    """S2 Choose.

    Attributes:
        playlists: every playlist from Spotify, Liked Songs first, de-duplicated.
        filtered_playlists: playlists matching the search (all when search is empty).
        selected_playlists: ids picked while Everything is OFF.
        everything: the Everything switch (default ON for a first run).
        already_moved: ``{playlist_id: info}`` for playlists with a completed job.
    """

    FULL_SCREEN = True

    def __init__(self, page: ft.Page, app_state: dict):
        super().__init__(page, app_state)
        self.playlists: List[Dict[str, Any]] = []
        self.filtered_playlists: List[Dict[str, Any]] = []
        self.selected_playlists: Set[str] = set()
        self.already_moved: Dict[str, Dict[str, Any]] = {}
        self.fetcher: Optional[SpotifyFetcher] = None
        self.search_query: str = ""
        self.everything: bool = False
        self.lib_state: str = LOADING
        self.include_liked_songs: bool = True
        self.library_fetched_at: Optional[datetime] = None
        self.big_run_dialog: Optional[ft.AlertDialog] = None
        self.repeats_dialog: Optional[ft.AlertDialog] = None

        self.search_field: Optional[ft.TextField] = None
        self.playlist_list: Optional[ft.Column] = None
        self.selection_summary: Optional[ft.Text] = None
        self.summary_note: Optional[ft.Text] = None
        self.start_button: Optional[ft.FilledButton] = None
        self.start_helper: Optional[ft.Text] = None

        self._status_host: Optional[ft.Column] = None
        self._everything_host: Optional[ft.Container] = None
        self._toolbar: Optional[ft.Row] = None
        self._nomatch_host: Optional[ft.Column] = None
        self._list_host: Optional[ft.Container] = None
        self._clear_search_btn: Optional[ft.IconButton] = None
        self._built = False

    # ------------------------------------------------------------ derived data

    @staticmethod
    def _is_liked(p: Dict[str, Any]) -> bool:
        return p.get('id') == SpotifyFetcher.LIKED_SONGS_PLAYLIST_ID

    @staticmethod
    def _is_unreadable(p: Dict[str, Any]) -> bool:
        return bool(p.get('unreadable'))

    def _is_selectable(self, p: Dict[str, Any]) -> bool:
        return (bool(p.get('id')) and not self._is_unreadable(p)
                and (p.get('tracks_count') or 0) > 0)

    def _selectable(self) -> List[Dict[str, Any]]:
        return [p for p in self.playlists if self._is_selectable(p)]

    def chosen_playlists(self) -> List[Dict[str, Any]]:
        """What Start would move: everything selectable, or the explicit picks."""
        if self.everything:
            return self._selectable()
        return [p for p in self._selectable() if p.get('id') in self.selected_playlists]

    def _totals(self):
        chosen = self.chosen_playlists()
        return len(chosen), sum(p.get('tracks_count') or 0 for p in chosen)

    def _is_checked(self, p: Dict[str, Any]) -> bool:
        if not self._is_selectable(p):
            return False
        return self.everything or p.get('id') in self.selected_playlists

    # ------------------------------------------------------------ colour helper

    def _c(self, role: str) -> str:
        return theme.role_color(self.page, role)

    def _t(self, value: str, role: str = "bodyMedium", color: str = "onSurface", **kw) -> ft.Text:
        return kit.text(value, self.page, role, color, **kw)

    # ------------------------------------------------------------ build

    def build(self) -> ft.Control:
        page = self.page
        self.include_liked_songs = user_config.get_include_liked_songs()
        self.everything = bool(self.app_state.get(EVERYTHING_KEY, False))
        saved = self.app_state.pop(SELECTION_KEY, None)
        if saved is not None:
            self.everything, self.selected_playlists = saved[0], set(saved[1])

        self._status_host = ft.Column(spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self._everything_host = ft.Container()
        self._nomatch_host = ft.Column(spacing=0, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.search_field = ft.TextField(
            hint_text="Search playlists", on_change=self.on_search_change,
            border=ft.InputBorder.NONE, filled=False, expand=True, height=40,
            content_padding=ft.padding.only(left=0, right=0, top=0, bottom=12),
            text_style=theme.text_style("bodyLarge"), hint_style=theme.text_style(
                "bodyLarge", color=self._c("onSurfaceVariant")),
            color=self._c("onSurface"), cursor_color=self._c("primary"),
            data="search",
        )
        self._clear_search_btn = ft.IconButton(
            icon=ft.Icons.CLOSE_ROUNDED, icon_size=20, icon_color=self._c("onSurfaceVariant"),
            on_click=self.on_clear_search, visible=False, tooltip="Clear search",
            width=36, height=36, data="clear-search")
        search_pill = ft.Container(
            ft.Row([ft.Icon(ft.Icons.SEARCH_ROUNDED, size=22, color=self._c("onSurfaceVariant")),
                    self.search_field, self._clear_search_btn],
                   spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=40, expand=True, padding=ft.padding.only(left=14, right=4),
            bgcolor=self._c("surfaceContainerHigh"), border_radius=RADIUS["full"])
        self._toolbar = ft.Row(
            [search_pill,
             kit.text_button(page, "Select all", on_click=self.on_select_all_click),
             kit.text_button(page, "Select none", on_click=self.on_deselect_all_click)],
            spacing=8, visible=False, vertical_alignment=ft.CrossAxisAlignment.CENTER,
            data="toolbar")

        self.playlist_list = ft.Column(spacing=1)
        self._list_host = ft.Container(
            self.playlist_list, bgcolor=self._c("outlineVariant"), border_radius=RADIUS["lg"],
            border=ft.border.all(1, self._c("outlineVariant")),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS, visible=False,
            animate_opacity=theme.motion("standard"), data="list")

        self.selection_summary = self._t("", "titleSmall")
        self.summary_note = self._t("You can close the window; we'll keep going.", "bodySmall",
                                    "onSurfaceVariant")
        self.start_button = kit.primary_button(page, "Start moving", on_click=self.on_start_migration_click,
                                               disabled=True)
        self.start_button.style.bgcolor = {ft.ControlState.DISABLED: self._c("disabledContainer"),
                                           ft.ControlState.DEFAULT: self._c("primary")}
        self.start_button.style.color = {ft.ControlState.DISABLED: self._c("onDisabled"),
                                         ft.ControlState.DEFAULT: self._c("onPrimary")}
        self.start_button.data = "start"
        self.start_helper = self._t("Pick at least one playlist", "bodySmall", "onSurfaceVariant",
                                    visible=False)

        left = ft.Column([self.selection_summary, self.summary_note], spacing=2, tight=True,
                         expand=True, data="summary")
        right = ft.Column([self.start_button, self.start_helper], spacing=4, tight=True,
                          horizontal_alignment=ft.CrossAxisAlignment.END)
        back = kit.text_button(page, "Back", on_click=self._handle_back)
        back.data = "back"
        footer_bar = kit.footer(page, [back, right], left=left)

        title = self._t("What should we move?", "headlineMedium")
        content = kit.body(page, [title, self._status_host, self._everything_host,
                                  self._toolbar, self._nomatch_host, self._list_host], spacing=12)
        self._built = True
        self._render()

        page.run_task(self.load_playlists)
        return kit.screen(page, content, step=1, footer_bar=footer_bar,
                          on_settings=self._open_settings)

    # ------------------------------------------------------------ loading

    async def load_playlists(self, use_cache: bool = True) -> None:
        """Fetch the library (off the UI thread) and show it, or an E15/E16/E18 state."""
        await asyncio.sleep(0.1)  # let the screen mount first
        self.include_liked_songs = user_config.get_include_liked_songs()
        spotify_client = self.app_state.get('spotify_client')
        cached = cached_library(self.app_state, spotify_client,
                                self.include_liked_songs) if use_cache else None
        if cached is None and use_cache and spotify_client is not None:
            snap = await asyncio.get_running_loop().run_in_executor(None, self._disk_snapshot)
            if snap is not None:
                logger.info("Showing the library saved %s", fetched_ago(snap["fetched_at"]))
                cached = self._remember(spotify_client, snap["items"], snap["fetched_at"])
        if cached is not None:
            # "Already moved" is a local lookup, refreshed every time because a
            # migration may just have ended.
            items = cached["items"]
            moved = await asyncio.get_running_loop().run_in_executor(
                None, self._lookup_already_moved, items)
            self.library_fetched_at = cached.get("fetched_at")
            self.set_playlists(items, moved)
            await self._forget_deleted_playlists()
            return

        logger.info("Loading playlists from Spotify")
        self.lib_state = LOADING
        self._render()

        try:
            if not spotify_client:
                raise ValueError("Spotify client not found in app state")
            if self.fetcher is None:
                cache_manager = self.app_state.get('cache_manager')
                if not cache_manager:
                    cache_manager = CacheManager()
                    self.app_state['cache_manager'] = cache_manager
                rate_limiter = self.app_state.get('rate_limiter')
                if not rate_limiter:
                    rate_limiter = RateLimiter(per_minute_limit=60, daily_limit=10000)
                    self.app_state['rate_limiter'] = rate_limiter
                self.fetcher = SpotifyFetcher(spotify_client=spotify_client,
                                              rate_limiter=rate_limiter, cache_manager=cache_manager)
            def work():
                items = self.fetcher.get_user_playlists(
                    use_cache=use_cache, include_liked_songs=self.include_liked_songs)
                return items, self._lookup_already_moved(items)

            items, moved = await asyncio.get_running_loop().run_in_executor(None, work)
            entry = self._remember(spotify_client, items, datetime.now())
            await asyncio.get_running_loop().run_in_executor(None, self._save_snapshot, items)
            self.library_fetched_at = entry["fetched_at"]
            self.set_playlists(items, moved)
            await self._forget_deleted_playlists()
        except ValueError as e:
            logger.error(f"Configuration error: {e}")
            self.lib_state = ERROR
            self._render()
        except Exception as e:  # noqa: BLE001 - anything from the network/API layer
            logger.error(f"Failed to load playlists: {e}")
            text = f"{type(e).__name__} {e}".lower()
            self.lib_state = NETWORK if (isinstance(e, (ConnectionError, TimeoutError))
                                         or any(w in text for w in _NETWORK_WORDS)) else ERROR
            self._render()

    async def _forget_deleted_playlists(self) -> None:
        """Drop "Already moved" for playlists whose YouTube Music copy was
        deleted, after the list is already on screen. Never blocks it."""
        if not self.already_moved:
            return
        try:
            kept = await asyncio.get_running_loop().run_in_executor(
                None, self._without_deleted, dict(self.already_moved))
        except Exception as e:  # noqa: BLE001 - badges just stay as they are
            logger.debug(f"Library check skipped: {e}")
            return
        if kept != self.already_moved:
            self.already_moved = kept
            self._render()

    def _without_deleted(self, moved: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        ids = self._youtube_library_ids()
        if ids is None:
            return moved
        kept = {}
        for pid, info in moved.items():
            made = [i for i in (info.get('youtube_playlist_ids') or []) if i]
            if not made or any(i in ids for i in made):
                kept[pid] = info
            else:
                logger.info(f"YouTube Music copy of {pid} is no longer in the library; "
                            f"treating it as not moved")
        return kept

    def _youtube_library_ids(self) -> Optional[Set[str]]:
        """Playlist ids in the YouTube Music library, or None when unknown.
        One get_library_playlists call per session (ytmusicapi pages it
        internally, ~25 per request), through the shared YouTube limiter."""
        if YT_LIBRARY_KEY in self.app_state:
            return self.app_state[YT_LIBRARY_KEY]
        yt = self.app_state.get('youtube_client')
        if yt is None:
            return None
        from src.capture.verify import _get_fallback_limiter
        limiter = _get_fallback_limiter()
        try:
            limiter.check_limit()
            lists = yt.get_library_playlists(limit=None) or []
            for _ in range(max(1, -(-len(lists) // 25))):
                limiter.record_request()
        except Exception as e:  # noqa: BLE001 - unknown, keep every badge
            logger.info(f"Could not read the YouTube Music library: {e}")
            return None
        ids = {str(p.get('playlistId'))[2:] if str(p.get('playlistId', '')).startswith('VL')
               else p.get('playlistId') for p in lists if p.get('playlistId')}
        if not ids:
            # A signed-out session also answers with an empty library: unknown.
            return None
        self.app_state[YT_LIBRARY_KEY] = ids
        return ids

    def _remember(self, client, items, fetched_at) -> Dict[str, Any]:
        entry = {"client": client, "items": items, "fetched_at": fetched_at,
                 "include_liked": self.include_liked_songs}
        self.app_state[LIBRARY_KEY] = entry
        return entry

    def _snapshot_owner(self):
        user_id = self.app_state.get('spotify_user_id')
        cache = self.app_state.get('cache_manager')
        if not user_id or cache is None or not hasattr(cache, "get_library_snapshot"):
            return None, None
        return user_id, cache

    def _disk_snapshot(self) -> Optional[Dict[str, Any]]:
        user_id, cache = self._snapshot_owner()
        if cache is None:
            return None
        try:
            return cache.get_library_snapshot(user_id, self.include_liked_songs,
                                              max_age_days=SNAPSHOT_MAX_AGE_DAYS)
        except Exception as e:  # noqa: BLE001 - a bad snapshot just means a fresh fetch
            logger.warning(f"Could not read the saved library: {e}")
            return None

    def _save_snapshot(self, items: List[Dict[str, Any]]) -> None:
        user_id, cache = self._snapshot_owner()
        if cache is None:
            return
        try:
            cache.save_library_snapshot(user_id, self.include_liked_songs, items)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not save the library: {e}")

    def set_playlists(self, items: List[Dict[str, Any]],
                      already_moved: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        """Install a fetched library: de-duplicate, pin Liked Songs, pick the view state."""
        seen: Set[str] = set()
        clean: List[Dict[str, Any]] = []
        refused = self._refused_playlists()
        for p in items or []:
            if p.get('id') in refused and not p.get('unreadable'):
                # Spotify refused its songs on an earlier attempt.
                p = dict(p, unreadable=True, unreadable_reason=refused[p['id']])
            pid = p.get('id')
            if pid is not None:
                if pid in seen:
                    continue  # never show the same playlist (or a second Liked Songs) twice
                seen.add(pid)
            clean.append(p)
        clean.sort(key=lambda p: 0 if self._is_liked(p) else 1)  # stable: Liked Songs pinned first
        self.playlists = clean
        self.already_moved = already_moved or {}
        self.selected_playlists &= {p.get('id') for p in clean}
        self.filtered_playlists = self._filter(self.search_query)
        if not clean:
            self.lib_state = EMPTY_LIBRARY
        elif not self._selectable() and not any(self._is_unreadable(p) for p in clean):
            self.lib_state = ALL_EMPTY
        else:
            self.lib_state = READY
        self._render()

    def _lookup_already_moved(self, items: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """Completed-job history for the "Already moved" badge (never blocks selection)."""
        ids = [p.get('id') for p in items if p.get('id')]
        if not ids:
            return {}
        try:
            manager = self.app_state.get('migration_manager')
            if manager is not None and hasattr(manager, 'get_already_migrated'):
                found = manager.get_already_migrated(ids)
            else:
                from src.utils.background_worker import BackgroundWorker
                worker = self.app_state.get('background_worker')
                if worker is None:
                    cache = self.app_state.get('cache_manager') or CacheManager()
                    worker = BackgroundWorker(cache)
                found = worker.get_completed_migrations(ids)
            return {pid: info for pid, info in (found or {}).items()
                    if info.get('completed') or info.get('partial')}
        except Exception as e:  # noqa: BLE001 - a missing badge must never block choosing
            logger.warning(f"Could not read migration history: {e}")
            return {}

    # ------------------------------------------------------------ rendering

    def _update(self) -> None:
        if not self._built:
            return
        try:
            self.page.update()
        except Exception:  # noqa: BLE001 - page not mounted yet (tests, first build)
            logger.debug("UI not ready for update, skipping")

    def _render(self, update: bool = True) -> None:
        """Re-draw everything that depends on state. The search field is never rebuilt,
        so typing keeps focus."""
        if not self._built:
            return
        state = self.lib_state
        ready = state == READY
        self._status_host.controls = self._status_controls(state)
        self._everything_host.content = self._everything_row() if ready else None
        self._everything_host.visible = ready
        self._toolbar.visible = ready and not self.everything
        self._clear_search_btn.visible = bool(self.search_query)
        self._render_list()
        self._render_footer()
        if update:
            self._update()

    def _status_controls(self, state: str) -> List[ft.Control]:
        if state == LOADING:
            sk = lambda w: kit.skeleton(self.page, w, 14, 6)  # noqa: E731
            rows = []
            for w in (0.62, 0.48, 0.7, 0.4, 0.56, 0.44):
                rows.append(ft.Container(
                    ft.Row([ft.Container(width=18, height=18, border_radius=3,
                                         bgcolor=self._c("surfaceContainerHighest")),
                            ft.Container(width=40, height=40, border_radius=8,
                                         bgcolor=self._c("surfaceContainerHigh")),
                            ft.Column([ft.Container(width=int(w * 300), height=14, border_radius=6,
                                                    bgcolor=self._c("surfaceContainerHighest")),
                                       ft.Container(width=64, height=10, border_radius=5,
                                                    bgcolor=self._c("surfaceContainerHigh"))],
                                      spacing=8, tight=True)],
                           spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    height=ROW_HEIGHT, padding=ft.padding.symmetric(horizontal=16),
                    bgcolor=self._c("surfaceContainerLow"), data="skeleton-row"))
            top_card = kit.card(self.page, ft.Row(
                [ft.Column([sk(120), kit.skeleton(self.page, 260, 12, 6)], spacing=10, expand=True),
                 kit.skeleton(self.page, 52, 32, 16)],
                vertical_alignment=ft.CrossAxisAlignment.CENTER), padding=20, data="skeleton-card")
            return [
                ft.Row([ft.ProgressRing(width=16, height=16, stroke_width=2,
                                        color=self._c("primary")),
                        self._t("Reading your Spotify library…", "bodyMedium", "onSurfaceVariant")],
                       spacing=10, data="loading"),
                top_card,
                ft.Container(ft.Column(rows, spacing=1), bgcolor=self._c("outlineVariant"),
                             border=ft.border.all(1, self._c("outlineVariant")),
                             border_radius=RADIUS["lg"], clip_behavior=ft.ClipBehavior.ANTI_ALIAS),
            ]
        if state in _MESSAGES:
            icon, message, label = _MESSAGES[state]
            bad = state in (NETWORK, ERROR)
            badge = ft.Container(
                ft.Icon(icon, size=26, color=self._c("onErrorContainer" if bad else "onSurfaceVariant")),
                width=48, height=48, border_radius=RADIUS["full"], alignment=ft.alignment.center,
                bgcolor=self._c("errorContainer" if bad else "surfaceContainerHighest"))
            buttons: List[ft.Control] = []
            if state == EMPTY_LIBRARY:
                buttons.append(kit.outlined_button(self.page, "Open Spotify", icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
                                                   on_click=self.on_open_spotify))
            buttons.append(kit.primary_button(self.page, label, on_click=self.on_refresh, large=False))
            return [kit.card(self.page, ft.Column(
                [badge, self._t(message, "titleMedium", "onSurface", weight=ft.FontWeight.W_500),
                 ft.Row(buttons, spacing=8, wrap=True)], spacing=16, tight=True),
                padding=24, data=f"message:{state}")]
        if state == READY:
            # Says where the list came from, so a saved copy is never mistaken
            # for live data, and offers the way to re-read it.
            return [ft.Row([
                self._t(f"Your Spotify library as of {fetched_ago(self.library_fetched_at)}",
                        "bodySmall", "onSurfaceVariant"),
                ft.TextButton("Refresh", icon=ft.Icons.REFRESH_ROUNDED, on_click=self.on_refresh,
                              style=ft.ButtonStyle(color=self._c("primary"),
                                                   padding=ft.padding.symmetric(horizontal=8)),
                              data="refresh"),
            ], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER, data="library_age")]
        return []

    def _everything_row(self) -> ft.Control:
        n_lists = len([p for p in self._selectable() if not self._is_liked(p)])
        liked = next((p for p in self._selectable() if self._is_liked(p)), None)
        total = sum(p.get('tracks_count') or 0 for p in self._selectable())
        noun = "playlist" if n_lists == 1 else "playlists"
        sub = f"All {n_lists} {noun}, including private ones"
        sub += (f", plus your Liked Songs ({_songs(liked.get('tracks_count', 0) or 0)}). "
                if liked else ". ")
        sub += f"Total: {_songs(total)}."
        switch = theme.switch(self.page, self.everything, self.on_everything_toggle,
                            "everything_switch")
        return ft.Container(
            ft.Row([ft.Column([self._t("Everything", "titleMedium"),
                               self._t(sub, "bodyMedium", "onSurfaceVariant")], spacing=2, expand=True),
                    switch], spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.only(left=20, right=16, top=14, bottom=14),
            bgcolor=self._c("surfaceContainerLow"), border=ft.border.all(1, self._c("outlineVariant")),
            border_radius=RADIUS["lg"], on_click=self.on_everything_toggle, data="everything")

    def _render_list(self) -> None:
        ready = self.lib_state == READY
        rows: List[ft.Control] = []
        if ready:
            visible = self.playlists if self.everything else self.filtered_playlists
            rows = [self._row(p) for p in visible]
        self.playlist_list.controls = rows
        no_match = ready and not self.everything and not rows
        self._list_host.visible = ready and bool(rows)
        self._list_host.opacity = 0.64 if self.everything else 1.0
        self._list_host.ignore_interactions = self.everything
        self._nomatch_host.controls = [self._no_match_card()] if no_match else []

    def _no_match_card(self) -> ft.Control:
        return ft.Container(
            ft.Column([ft.Icon(ft.Icons.SEARCH_OFF_ROUNDED, size=32, color=self._c("onSurfaceVariant")),
                       self._t(f"No playlists match '{self.search_query}'.", "titleMedium",
                               weight=ft.FontWeight.W_500),
                       kit.outlined_button(self.page, "Clear search", on_click=self.on_clear_search)],
                      spacing=12, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.symmetric(horizontal=24, vertical=40), alignment=ft.alignment.center,
            border=ft.border.all(1, self._c("outlineVariant")), border_radius=RADIUS["lg"],
            data="no-match")

    # -- rows

    def _checkbox(self, checked: bool, disabled: bool, pid: Optional[str] = None) -> ft.Control:
        """A real ft.Checkbox so Tab reaches it and Space toggles it."""
        locked = disabled or self.everything
        return ft.Checkbox(
            value=checked, disabled=locked, width=24, height=24,
            active_color=self._c("primary"), check_color=self._c("onPrimary"),
            border_side=ft.BorderSide(2, self._c("outlineVariant" if locked else "onSurfaceVariant")),
            on_change=None if locked else (lambda e, i=pid: self.on_playlist_toggle(i)),
            data="checked" if checked else "unchecked")

    def _cover(self, p: Dict[str, Any]) -> ft.Control:
        if self._is_liked(p):
            return ft.Container(ft.Icon(ft.Icons.FAVORITE_ROUNDED, size=22, color=self._c("onPrimaryContainer")),
                                width=40, height=40, border_radius=8, bgcolor=self._c("primaryContainer"),
                                alignment=ft.alignment.center, data="cover:liked")
        placeholder = ft.Container(
            ft.Icon(ft.Icons.MUSIC_NOTE_ROUNDED, size=18, color=self._c("onSurfaceVariant")),
            width=40, height=40, border_radius=8, bgcolor=self._c("surfaceContainerHighest"),
            border=ft.border.all(1, self._c("outlineVariant")), alignment=ft.alignment.center,
            data="cover:placeholder")
        url = p.get('image_url')
        if url:
            # Reused per (playlist, url) across screen rebuilds (a Settings round
            # trip) so the cover is not torn down and re-fetched.
            cache = self.app_state.setdefault(COVER_CACHE_KEY, {})
            key = (p.get('id'), url)
            if key in cache:
                return cache[key]
            # The image sits on the placeholder: while it loads (or if the CDN is
            # slow) the row shows the note, never a blank square.
            image = ft.Image(src=url, width=40, height=40, border_radius=8, fit=ft.ImageFit.COVER,
                             error_content=ft.Container(), data="cover:image",
                             gapless_playback=True)
            stack = ft.Stack([placeholder, image], width=40, height=40, data="cover:image-stack")
            cache[key] = stack
            return stack
        return placeholder

    def _badge(self, label: str, bg: str, fg: str, icon=None, tooltip: Optional[str] = None,
               outlined: bool = False, kind: str = "") -> ft.Control:
        parts: List[ft.Control] = []
        if icon:
            parts.append(ft.Icon(icon, size=14, color=self._c(fg)))
        parts.append(ft.Text(label, style=theme.text_style("labelMedium"), color=self._c(fg)))
        return ft.Container(
            ft.Row(parts, spacing=4, tight=True), height=20, border_radius=6, tooltip=tooltip,
            padding=ft.padding.only(left=4 if icon else 6, right=6),
            bgcolor=None if outlined else self._c(bg),
            border=ft.border.all(1, self._c("outlineVariant")) if outlined else None,
            alignment=ft.alignment.center_left, data=f"badge:{kind}")

    def _badges(self, p: Dict[str, Any]) -> List[ft.Control]:
        out: List[ft.Control] = []
        n = p.get('tracks_count') or 0
        if not self._is_liked(p):
            if p.get('public') is False:
                out.append(self._badge("Private", "surfaceContainerHighest", "onSurfaceVariant",
                                       ft.Icons.LOCK_OUTLINE_ROUNDED, kind="private"))
            if p.get('collaborative'):
                out.append(self._badge("Collaborative", "surfaceContainerHighest", "onSurfaceVariant",
                                       ft.Icons.GROUP_OUTLINED, kind="collaborative"))
        k = split_count(n)
        if k:
            name = p.get('name') or 'Playlist'
            out.append(self._badge(
                f"Will be split into {k} playlists", "warningContainer", "onWarningContainer",
                ft.Icons.INFO_OUTLINE_ROUNDED, kind="split",
                tooltip=(f"YouTube Music playlists hold at most 5,000 songs, so this one becomes "
                         f"'{name} (1)', '{name} (2)', …")))
        if p.get('id') in self.already_moved:
            partly = not self.already_moved[p['id']].get('completed', True)
            out.append(self._badge("Partly moved" if partly else "Already moved",
                                   "successContainer", "onSuccessContainer",
                                   ft.Icons.CHECK_ROUNDED, kind="already-moved",
                                   tooltip="Moved before. Starting it again lets you top it up with any missing songs."))
        if n == 0 and not self._is_unreadable(p):
            out.append(self._badge("Empty", "", "onSurfaceVariant", outlined=True, kind="empty"))
        return out

    def _sub(self, p: Dict[str, Any]) -> str:
        n = p.get('tracks_count') or 0
        if self._is_unreadable(p):
            if p.get('unreadable_reason'):
                from src.ui import unreadable
                return unreadable.row_note(p['unreadable_reason'])
            return "Spotify won't let us read this playlist. Skipped."
        if self._is_liked(p):
            return f"{_songs(n)} · becomes a playlist called 'Liked Songs' on YouTube Music"
        return _songs(n)

    def _row(self, p: Dict[str, Any]) -> ft.Control:
        selectable = self._is_selectable(p)
        checked = self._is_checked(p)
        pid = p.get('id')
        info = ft.Column(
            [ft.Text(p.get('name') or 'Untitled playlist', style=theme.text_style("titleSmall"),
                     color=self._c("onSurface"), max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
             ft.Row([ft.Text(self._sub(p), style=theme.text_style("bodySmall"),
                             color=self._c("onSurfaceVariant"), max_lines=1,
                             overflow=ft.TextOverflow.ELLIPSIS)] + self._badges(p),
                    spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)],
            spacing=0, expand=True, tight=True)
        on_click = None if (self.everything or not selectable) else (lambda e, i=pid: self.on_playlist_toggle(i))
        return ft.Container(
            ft.Row([self._checkbox(checked, not selectable, pid), self._cover(p), info],
                   spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=ROW_HEIGHT, padding=ft.padding.symmetric(horizontal=16, vertical=8),
            bgcolor=self._c("surfaceContainerLow"), on_click=on_click, data=f"row:{pid}")

    # -- footer

    def _render_footer(self) -> None:
        ready = self.lib_state == READY
        count, songs = self._totals() if ready else (0, 0)
        can_start = ready and count > 0
        self.selection_summary.value = (
            f"{count} playlist{'' if count == 1 else 's'} · {_songs(songs)} · "
            f"about {estimate_text(songs)}")
        self.selection_summary.visible = self.summary_note.visible = can_start
        self.start_button.disabled = not can_start
        if self.everything and can_start:
            self.start_button.text = "Start moving everything"
        elif can_start:
            self.start_button.text = f"Start moving {count} playlist{'' if count == 1 else 's'}"
        else:
            self.start_button.text = "Start moving"
        self.start_helper.visible = ready and count == 0

    # ------------------------------------------------------------ filtering

    def _filter(self, query: str) -> List[Dict[str, Any]]:
        q = (query or "").strip().lower()
        if not q:
            return list(self.playlists)
        return [p for p in self.playlists if p.get('name') and q in p['name'].lower()]

    # ------------------------------------------------------------ events

    def on_everything_toggle(self, e=None) -> None:
        if self.lib_state != READY:
            return
        self.everything = not self.everything
        self.app_state[EVERYTHING_KEY] = self.everything
        self._render()

    def on_playlist_toggle(self, playlist_id: str) -> None:
        if playlist_id in self.selected_playlists:
            self.selected_playlists.remove(playlist_id)
        else:
            self.selected_playlists.add(playlist_id)
        self._render()

    def on_select_all_click(self, e=None) -> None:
        """Select every selectable playlist in the current (filtered) view."""
        for p in self.filtered_playlists:
            if self._is_selectable(p):
                self.selected_playlists.add(p['id'])
        self._render()

    def on_deselect_all_click(self, e=None) -> None:
        """Deselect the playlists in the current (filtered) view."""
        for p in self.filtered_playlists:
            self.selected_playlists.discard(p.get('id'))
        self._render()

    def on_search_change(self, e) -> None:
        """Filter as you type (matches by name, case-insensitive)."""
        value = e.control.value if getattr(e, 'control', None) is not None else ""
        self.search_query = (value or "").strip().lower()
        self.filtered_playlists = self._filter(self.search_query)
        self._render()

    def on_clear_search(self, e=None) -> None:
        if self.search_field is not None:
            self.search_field.value = ""
        self.search_query = ""
        self.filtered_playlists = self._filter("")
        self._render()

    def on_refresh(self, e=None) -> None:
        self.page.run_task(self._reload_fresh)

    def _refused_playlists(self) -> Dict[str, str]:
        cache = self.app_state.get('cache_manager')
        try:
            return dict(cache.get_unreadable_playlists()) if cache is not None else {}
        except Exception:  # noqa: BLE001
            return {}

    async def _reload_fresh(self) -> None:
        # Refresh tries refused playlists again (the owner may have shared it).
        cache = self.app_state.get('cache_manager')
        if cache is not None and hasattr(cache, 'clear_unreadable_playlists'):
            try:
                cache.clear_unreadable_playlists()
            except Exception:  # noqa: BLE001
                pass
        self.app_state.pop(YT_LIBRARY_KEY, None)
        await self.load_playlists(use_cache=False)

    def on_open_spotify(self, e=None) -> None:
        try:
            self.page.launch_url("https://open.spotify.com")
        except Exception as ex:  # noqa: BLE001
            logger.warning(f"Could not open Spotify: {ex}")

    def on_liked_songs_toggle(self, e) -> None:
        """Remember the Include Liked Songs preference and reload the list.

        The switch itself lives in Settings; this keeps the S2 side of it working
        (drops Liked Songs from picks when turned off, then re-fetches)."""
        self.include_liked_songs = bool(e.control.value)
        user_config.set_include_liked_songs(self.include_liked_songs)
        if not self.include_liked_songs:
            self.selected_playlists.discard(SpotifyFetcher.LIKED_SONGS_PLAYLIST_ID)
        self.page.run_task(self.load_playlists)

    # ------------------------------------------------------------ start

    def on_start_migration_click(self, e=None) -> None:
        self.app_state.pop('skipped_playlists', None)  # only this run's skips show on Done
        chosen = self.chosen_playlists()
        if not chosen:
            self.show_error("Pick at least one playlist", title="Nothing selected")
            return
        repeats = [p for p in chosen if p.get('id') in self.already_moved]
        if repeats:
            # The audit re-ran a playlist and silently got a second copy.
            self._confirm_repeats(chosen, repeats)
        else:
            self._proceed(chosen)

    def _proceed(self, playlists: List[Dict[str, Any]]) -> None:
        """Big-library check on what will actually run, then start."""
        songs = sum(p.get('tracks_count') or 0 for p in playlists)
        if songs > BIG_RUN_SONGS or len(playlists) > BIG_RUN_PLAYLISTS:
            self._confirm_big_run(songs, playlists)
        else:
            self._start_migration(playlists)

    def _open_dialog(self, dialog: ft.AlertDialog) -> None:
        try:
            self.page.open(dialog)
        except Exception as ex:  # noqa: BLE001
            logger.debug(f"Could not open dialog: {ex}")

    def _top_up_ids(self, p: Dict[str, Any]) -> List[str]:
        """The YouTube Music playlist(s) the last completed run made for ``p``."""
        info = self.already_moved.get(p.get('id')) or {}
        return [i for i in (info.get('youtube_playlist_ids') or []) if i]

    def _confirm_repeats(self, chosen: List[Dict[str, Any]],
                         repeats: List[Dict[str, Any]]) -> ft.AlertDialog:
        """Some picks were moved before. Top up (default) adds only the songs
        missing from the playlist already on YouTube Music; a new copy makes a
        second playlist; skip leaves them out."""
        repeat_ids = {p.get('id') for p in repeats}
        rest = [p for p in chosen if p.get('id') not in repeat_ids]
        one = len(repeats) == 1

        def close(_=None):
            dialog.open = False
            self._update()

        def top_up(_=None):
            close()
            self._proceed([dict(p, top_up_into=self._top_up_ids(p))
                           if p.get('id') in repeat_ids and self._top_up_ids(p) else p
                           for p in chosen])

        def new_copy(_=None):
            close()
            self._proceed(chosen)

        def skip(_=None):
            close()
            self.app_state['skipped_playlists'] = [p.get('name') for p in repeats]
            self._proceed(rest)

        name = repeats[0].get('name') or 'this playlist'
        partly = one and not (self.already_moved.get(repeats[0].get('id')) or {}).get('completed', True)
        title = (f"You started moving \u201c{name}\u201d before" if partly
                 else f"You've already moved \u201c{name}\u201d" if one
                 else f"You've already moved {len(repeats)} of these")
        body = ("Top up adds only the songs that are missing from "
                + ("it" if one else "them") + " on YouTube Music, so nothing gets doubled. "
                "Or make a second copy" + (", or skip " + ("it" if one else "them")
                                          + " and move the rest." if rest else "."))
        actions: List[ft.Control] = [
            kit.text_button(self.page, "Cancel", on_click=close),
            kit.text_button(self.page, "New copy" if one else "New copies", on_click=new_copy),
        ]
        if rest:
            actions.append(kit.text_button(self.page, "Skip " + ("it" if one else "those"),
                                               on_click=skip))
        actions.append(kit.primary_button(self.page, "Top up", on_click=top_up, large=False))
        dialog = ft.AlertDialog(
            modal=True, bgcolor=self._c("surfaceContainerHigh"),
            shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
            title=ft.Column([
                ft.Container(ft.Icon(ft.Icons.PLAYLIST_ADD_CHECK_ROUNDED, size=24,
                                     color=self._c("onPrimaryContainer")),
                             width=48, height=48, border_radius=RADIUS["full"],
                             bgcolor=self._c("primaryContainer"), alignment=ft.alignment.center),
                self._t(title, "headlineSmall")], spacing=16, tight=True),
            content=ft.Container(self._t(body, "bodyLarge", "onSurfaceVariant"), width=440),
            actions=actions, actions_alignment=ft.MainAxisAlignment.END, data="repeats")
        self.repeats_dialog = dialog
        self._open_dialog(dialog)
        return dialog

    def _confirm_big_run(self, songs: int,
                         playlists: Optional[List[Dict[str, Any]]] = None) -> ft.AlertDialog:
        """Friendly big-library sheet (not a warning): Start primary, Not yet text."""
        def close(_=None):
            dialog.open = False
            self._update()

        def go(_=None):
            close()
            self._start_migration(playlists)

        dialog = ft.AlertDialog(
            modal=True, bgcolor=self._c("surfaceContainerHigh"),
            shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
            title=ft.Column([
                ft.Container(ft.Icon(ft.Icons.LIBRARY_MUSIC_OUTLINED, size=26,
                                     color=self._c("onPrimaryContainer")),
                             width=48, height=48, border_radius=RADIUS["full"],
                             bgcolor=self._c("primaryContainer"), alignment=ft.alignment.center),
                self._t(f"This is a big library: roughly {estimate_text(songs)}.", "headlineSmall")],
                spacing=16, tight=True),
            content=ft.Container(self._t(
                "The app keeps working in the background and picks up where it left off if your "
                "computer restarts. Ready?", "bodyLarge", "onSurfaceVariant"), width=412),
            actions=[kit.text_button(self.page, "Not yet", on_click=close),
                     kit.primary_button(self.page, "Start", on_click=go, large=False)],
            actions_alignment=ft.MainAxisAlignment.END, data="big-run")
        self.big_run_dialog = dialog
        self._open_dialog(dialog)
        return dialog

    def _start_migration(self, playlists: Optional[List[Dict[str, Any]]] = None) -> None:
        """Hand the chosen playlist dicts to S3 via app_state and navigate."""
        chosen = self.chosen_playlists() if playlists is None else playlists
        self.app_state.pop(YT_LIBRARY_KEY, None)  # this run creates playlists
        self.app_state['selected_playlists'] = chosen
        logger.info(f"Stored {len(chosen)} playlists in app state")
        from src.ui.screens.migration_progress_screen import MigrationProgressScreen
        self.navigate_to(MigrationProgressScreen, show_back=False, progress_text="Step 3 of 5")

    # ------------------------------------------------------------ navigation

    def _handle_back(self, e=None) -> None:
        self.selected_playlists.clear()
        from src.ui.screens.welcome_screen import WelcomeScreen
        self.navigate_to(WelcomeScreen, progress_text="Step 1 of 5")

    def _open_settings(self, e=None) -> None:
        from src.ui.screens.settings_screen import SettingsScreen
        self.app_state[SELECTION_KEY] = (self.everything, sorted(self.selected_playlists))
        SettingsScreen.open_from(self)
