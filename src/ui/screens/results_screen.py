"""S4 Done: the results screen and its "Songs we couldn't find" view.

Built from the design frames (docs/design, S4 Done / S4Frame) with the shared
kit (src/ui/kit.py) and tokens (src/ui/theme.py); no literal colours or text
styles live here.

Two views share one screen object:

- results: title, summary card, per-playlist list, footer actions
- not found: the persisted per-song failures (CacheManager.get_failed_tracks),
  searchable and filterable by playlist, with a fixed header and footer and a
  scrolling list so hundreds of rows stay usable

Data comes from what the progress screen leaves in ``app_state``:
``migration_results`` (totals) and ``playlist_results`` (one dict per job).
Per-song failures are read from the database through the MigrationManager
(or the CacheManager in ``app_state``), never from the result dicts.
"""

import csv
import logging
import webbrowser
from typing import Any, Dict, List, Optional

import flet as ft

from src.ui import kit, theme
from src.ui.base_screen import BaseScreen
from src.ui.theme import RADIUS, SPACE

logger = logging.getLogger(__name__)

YT_MUSIC_LIBRARY_URL = "https://music.youtube.com/library/playlists"
YT_MUSIC_PLAYLIST_URL = "https://music.youtube.com/playlist?list={}"

REASON_CATALOGUE = "Not in YouTube Music's catalogue"
REASON_STOPPED = "Playlist stopped early"
REASON_NO_RESPONSE = "No response. Try again later"
CATALOGUE_TIP = "Usually these simply aren't in YouTube Music's catalogue."
NO_RESPONSE_TIP = ("Some songs couldn't be checked because YouTube Music didn't respond. "
                   "Top up this playlist later to try them again.")
REASON_REFUSED = "YouTube Music wouldn't add it"
REASON_NO_CLOSE = "No close-enough match"
YT_MUSIC_WATCH_URL = "https://music.youtube.com/watch?v={}"


def song_reason(raw: Optional[str]) -> str:
    """The engine's failure reason in plain words. Only a real search miss is
    "not in the catalogue"; a search that errored or an add YouTube refused is
    said as such, because those songs may well be on YouTube Music."""
    from src.migrators.playlist_migrator import PlaylistMigrator as PM
    if raw == PM.REASON_SEARCH_ERROR:
        return REASON_NO_RESPONSE
    if raw == PM.REASON_ADD_REFUSED:
        return REASON_REFUSED
    if raw == PM.REASON_NO_CLOSE_MATCH:
        return REASON_NO_CLOSE
    return REASON_CATALOGUE
DEFAULT_STOP_ERROR = "YouTube Music wouldn't create this playlist"

ALL_PLAYLISTS = "all"
NF_WIDTH = 960


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def plain_error(message: Optional[str]) -> str:
    """A short, non-technical reason for a playlist that stopped early."""
    text = (message or "").lower()
    if any(w in text for w in ("sign-in", "sign in", "401", "403", "auth", "cookie", "expired")):
        return "your YouTube Music sign-in expired"
    if any(w in text for w in ("429", "quota", "rate limit", "too many", "slow down")):
        return "YouTube Music asked us to slow down"
    return DEFAULT_STOP_ERROR


class ResultsScreen(BaseScreen):
    """The "all done" screen: what moved, what didn't, and what to do next."""

    FULL_SCREEN = True

    def __init__(self, page: ft.Page, app_state: Dict[str, Any]):
        super().__init__(page, app_state)

        migration_results = self.app_state.get('migration_results', {}) or {}
        self.total_playlists = migration_results.get('total_playlists', 0)
        self.total_tracks = migration_results.get('total_tracks', 0)
        self.matched_count = migration_results.get('matched_count', 0)
        self.failed_count = migration_results.get('failed_count', 0)
        self.duration = migration_results.get('duration', 0)
        # Destination playlists actually created (incl. 5k shards); 0 = unknown
        self.playlists_created = migration_results.get('playlists_created', 0)
        self.failed_playlists = migration_results.get('failed_playlists', 0)
        self.sessions = migration_results.get('sessions', 1) or 1

        self.success_rate = (self.matched_count / self.total_tracks) if self.total_tracks > 0 else 0.0
        self.results: List[Dict[str, Any]] = self.app_state.get('playlist_results', []) or []

        self._apply_persisted_duration()
        self._names_by_id: Dict[str, str] = self._playlist_names()
        self.failures: List[Dict[str, Any]] = self._load_failures()

        self.file_picker: Optional[ft.FilePicker] = None
        self.view = 'results'
        self.nf_query = ''
        self.nf_playlist = ALL_PLAYLISTS
        self._root = ft.Column(expand=True, spacing=0)
        self._nf_list: Optional[ft.ListView] = None
        self._nf_count: Optional[ft.Text] = None
        self._nf_clear: Optional[ft.Control] = None
        self._nf_pl_label: Optional[ft.Text] = None

    # ------------------------------------------------------------------ data

    def _manager(self) -> Optional[Any]:
        return self.app_state.get('migration_manager')

    def _apply_persisted_duration(self) -> None:
        """Use the persisted job span (survives restarts) for "Took ..."."""
        manager = self._manager()
        job_ids = self.app_state.get('migration_job_ids')
        if manager is None or not job_ids:
            return
        try:
            seconds = manager.get_batch_progress(list(job_ids)).get('duration_seconds')
        except Exception as e:
            logger.warning(f"Could not read persisted duration: {e}")
            return
        if isinstance(seconds, (int, float)) and seconds >= 0:
            self.duration = seconds

    def _playlist_names(self) -> Dict[str, str]:
        """Spotify playlist id -> name, from whatever the app already knows."""
        names: Dict[str, str] = {}
        for p in self.app_state.get('selected_playlists', []) or []:
            if p.get('id') and p.get('name'):
                names[p['id']] = p['name']
        for r in self.results:
            if r.get('playlist_id') and r.get('name'):
                names.setdefault(r['playlist_id'], r['name'])
        manager = self._manager()
        if manager is not None:
            try:
                for job in manager.get_all_jobs(limit=1000):
                    if job.get('playlist_id') and job.get('playlist_name'):
                        names.setdefault(job['playlist_id'], job['playlist_name'])
            except Exception as e:
                logger.warning(f"Could not resolve playlist names: {e}")
        return names

    def _stopped_names(self) -> set:
        return {r.get('name') for r in self.results if r.get('status') == 'failed'}

    def _load_failures(self) -> List[Dict[str, Any]]:
        """Outstanding per-song failures as ``{song, artist, playlist, stopped, reason}``.

        Reads the database (manager first, then a bare CacheManager). Result
        dicts that still carry their own ``failed_tracks`` list are used only
        when the database has nothing.
        """
        raw: List[Dict[str, Any]] = []
        manager = self._manager()
        cache = self.app_state.get('cache_manager')
        try:
            if manager is not None:
                raw = list(manager.get_failed_tracks(
                    job_ids=list(self.app_state.get('migration_job_ids') or []) or None))
            elif cache is not None:
                raw = list(cache.get_failed_tracks())
        except Exception as e:
            logger.warning(f"Could not load failed tracks: {e}")
            raw = []

        stopped = self._stopped_names()
        rows: List[Dict[str, Any]] = []
        for item in raw:
            name = (item.get('playlist_name') or self._names_by_id.get(item.get('playlist_id'))
                    or 'Unknown playlist')
            rows.append({
                'song': item.get('name') or 'Unknown',
                'artist': item.get('artist') or 'Unknown',
                'playlist': name,
                'stopped': name in stopped,
                'reason': item.get('reason') or '',
                'spotify_id': item.get('spotify_id') or '',
                'candidate': item.get('candidate'),
            })
        if not rows:
            for r in self.results:
                for t in r.get('failed_tracks') or []:
                    rows.append({
                        'song': t.get('name') or 'Unknown',
                        'artist': t.get('artist') or 'Unknown',
                        'playlist': r.get('name') or 'Unknown playlist',
                        'stopped': r.get('name') in stopped,
                        'reason': t.get('failure_reason') or '',
                        'spotify_id': t.get('spotify_id') or t.get('id') or '',
                    })
        rows.sort(key=lambda x: x['song'].casefold())
        return rows

    # ------------------------------------------------------------------ derived numbers

    @property
    def stopped_results(self) -> List[Dict[str, Any]]:
        return [r for r in self.results if r.get('status') == 'failed']

    @property
    def stopped_count(self) -> int:
        return len(self.stopped_results) or int(self.failed_playlists or 0)

    @property
    def missing_tip(self) -> str:
        """The line under "N songs couldn't be found". The catalogue wording is
        only true when every failure is a genuine miss; a search that got no
        answer (internet drop, server error) says so and points to Top up."""
        from src.migrators.playlist_migrator import PlaylistMigrator as PM
        if any((row.get('reason') or '') == PM.REASON_SEARCH_ERROR
               for row in self.failures if not row.get('stopped')):
            return NO_RESPONSE_TIP
        return CATALOGUE_TIP

    @property
    def missing_count(self) -> int:
        return int(self.failed_count or 0)

    @property
    def moved_count(self) -> int:
        return max(int(self.total_playlists or 0) - self.stopped_count, 0)

    @property
    def title(self) -> str:
        k = self.stopped_count
        if k > 0:
            return f"Finished, but {k} {_plural(k, 'playlist', 'playlists')} stopped early"
        if self.missing_count > 0:
            return "Done, with a few gaps"
        return "Done!"

    @property
    def headline(self) -> str:
        pct = int(self.success_rate * 100)
        n = self.moved_count
        return (f"{n} {_plural(n, 'playlist', 'playlists')} moved · "
                f"{self.matched_count:,} of {self.total_tracks:,} songs ({pct}%)")

    @property
    def refused_text(self) -> str:
        items = [i for i in (self.app_state.get('unreadable_skipped') or []) if i]
        if not items:
            return ""
        from src.ui import unreadable
        return unreadable.summary(items) + (" It wasn't moved." if len(items) == 1 else " They weren't moved.")

    @property
    def skipped_text(self) -> str:
        """Playlists the user chose to skip on Choose (already moved). Without
        this line a skip looked like the playlist had vanished."""
        names = [n for n in (self.app_state.get('skipped_playlists') or []) if n]
        if not names:
            return ""
        shown = ", ".join(f"\u201c{n}\u201d" for n in names[:3])
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        k = len(names)
        return (f"Skipped {k} {_plural(k, 'playlist', 'playlists')} you'd already moved: "
                f"{shown}{more}")

    @property
    def took_text(self) -> str:
        text = f"Took {self._format_duration(self.duration)}"
        if self.sessions > 1:
            text += f" across {self.sessions} sessions"
        return text

    def _format_duration(self, seconds: float) -> str:
        if seconds < 60:
            n = max(1, int(seconds))
            return f"{n} second{'s' if n != 1 else ''}"
        if seconds < 3600:
            minutes = int(seconds / 60)
            return f"{minutes} minute{'s' if minutes != 1 else ''}"
        hours = int(seconds / 3600)
        minutes = int((seconds % 3600) / 60)
        out = f"{hours} hour{'s' if hours != 1 else ''}"
        if minutes:
            out += f" {minutes} minute{'s' if minutes != 1 else ''}"
        return out

    # ------------------------------------------------------------------ small widgets

    def _t(self, value: str, role: str = "bodyMedium", color: str = "onSurface", **style) -> ft.Text:
        return ft.Text(value, style=theme.text_style(role, **style),
                       color=theme.role_color(self.page, color))

    def _c(self, role: str) -> str:
        return theme.role_color(self.page, role)

    def _safe_update(self, control: Optional[ft.Control]) -> None:
        if control is None:
            return
        try:
            control.update()
        except Exception:
            pass  # not mounted yet (tests) - the next build picks the state up

    # ------------------------------------------------------------------ build

    def build(self) -> ft.Control:
        self.file_picker = ft.FilePicker(on_result=self._handle_file_picker_result)
        try:
            self.page.overlay.append(self.file_picker)
        except Exception:
            pass
        self._mount_current_view()
        return self._root

    def _mount_current_view(self) -> None:
        if self.view == 'notfound':
            self._root.controls = self._build_not_found().controls
        else:
            self._root.controls = self._build_results_view().controls
        self._safe_update(self._root)

    # -- results view

    def _build_results_view(self) -> ft.Column:
        hero_bg, hero_fg, hero_icon = (
            ("tertiaryContainer", "onTertiaryContainer", ft.Icons.FLAG_ROUNDED)
            if self.stopped_count > 0 else
            ("successContainer", "onSuccessContainer", ft.Icons.CHECK_CIRCLE_ROUNDED)
        )
        hero = ft.Row([
            ft.Container(ft.Icon(hero_icon, size=30, color=self._c(hero_fg)), width=56, height=56,
                         border_radius=RADIUS["full"], bgcolor=self._c(hero_bg), alignment=ft.alignment.center,
                         data="hero"),
            ft.Container(self._t(self.title, "headlineMedium", size=32, height=40 / 32), expand=True, data="title"),
        ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        body = kit.body(self.page, [
            ft.Container(hero, padding=ft.padding.only(bottom=SPACE["sm"])),
            self._build_summary_card(),
            self._build_playlist_list(),
        ], spacing=SPACE["lg"])
        return kit.screen(self.page, body, step=None, footer_bar=self._build_footer(),
                          on_settings=self._on_settings_click)

    def _summary_row(self, icon: str, main: ft.Control, sub: Optional[str] = None,
                     actions: Optional[List[ft.Control]] = None, data: str = "row") -> ft.Container:
        text_col: List[ft.Control] = [main]
        if sub:
            text_col.append(self._t(sub, "labelSmall", "onSurfaceVariant"))
        row = [ft.Icon(icon, size=20, color=self._c("onSurfaceVariant")),
               ft.Column(text_col, spacing=2, expand=True, tight=True)]
        row.extend(actions or [])
        return ft.Container(
            ft.Row(row, spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.only(left=24, right=16, top=12, bottom=12),
            border=ft.border.only(top=ft.BorderSide(1, self._c("outlineVariant"))), data=data)

    def _build_summary_card(self) -> ft.Control:
        parts: List[ft.Control] = [ft.Container(
            ft.Column([
                self._t(self.headline, "titleLarge"),
                ft.Row([ft.Icon(ft.Icons.SCHEDULE_ROUNDED, size=18, color=self._c("onSurfaceVariant")),
                        self._t(self.took_text, "bodyMedium", "onSurfaceVariant")],
                       spacing=6, tight=True),
                *([ft.Row([ft.Icon(ft.Icons.BLOCK_ROUNDED, size=18, color=self._c("onSurfaceVariant")),
                           ft.Container(self._t(self.refused_text, "bodyMedium", "onSurfaceVariant"),
                                        expand=True)],
                          spacing=6, data="refused")] if self.refused_text else []),
                *([ft.Row([ft.Icon(ft.Icons.SKIP_NEXT_ROUNDED, size=18, color=self._c("onSurfaceVariant")),
                           ft.Container(self._t(self.skipped_text, "bodyMedium", "onSurfaceVariant"),
                                        expand=True)],
                          spacing=6, data="skipped")] if self.skipped_text else []),
            ], spacing=6),
            padding=ft.padding.symmetric(horizontal=24, vertical=20), data="headline")]

        if self.playlists_created and self.playlists_created != self.total_playlists:
            parts.append(ft.Container(
                ft.Row([ft.Icon(ft.Icons.CALL_SPLIT_ROUNDED, size=20, color=self._c("onSurfaceVariant")),
                        ft.Container(self._t(
                            f"Created {self.playlists_created} YouTube Music playlists. Large playlists "
                            f"were split into parts of up to 5,000 songs."), expand=True)],
                       spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.START),
                padding=ft.padding.symmetric(horizontal=24, vertical=16),
                border=ft.border.only(top=ft.BorderSide(1, self._c("outlineVariant"))), data="split-note"))

        k = self.stopped_count
        if k > 0:
            parts.append(self._summary_row(
                ft.Icons.BLOCK_ROUNDED,
                self._t(f"{k} {_plural(k, 'playlist', 'playlists')} stopped early", "titleSmall"),
                "Songs already added won't be added twice.",
                [kit.tonal_button(self.page, f"Retry the {k} that stopped early",
                                  on_click=self.on_retry_click, icon=ft.Icons.REPLAY_ROUNDED)],
                data="retry-row"))

        if self.missing_count > 0:
            parts.append(self._summary_row(
                ft.Icons.SEARCH_OFF_ROUNDED,
                self._t(f"{self.missing_count:,} {_plural(self.missing_count, 'song', 'songs')} "
                        f"couldn't be found on YouTube Music", "titleSmall"),
                self.missing_tip,
                [kit.text_button(self.page, "View", on_click=self.on_view_not_found_click,
                                 icon=ft.Icons.LIST_ROUNDED),
                 kit.text_button(self.page, "Save a report", on_click=self.on_export_report_click,
                                 icon=ft.Icons.DOWNLOAD_ROUNDED)],
                data="missing-row"))

        return ft.Container(ft.Column(parts, spacing=0), bgcolor=self._c("surfaceContainerLow"),
                            border=ft.border.all(1, self._c("outlineVariant")),
                            border_radius=RADIUS["lg"], data="summary")

    def _build_playlist_list(self) -> ft.Control:
        rows = [self._build_playlist_row(r) for r in self.results]
        if not rows:
            return ft.Container(height=0, data="playlist-list")
        divided: List[ft.Control] = []
        for i, row in enumerate(rows):
            if i:
                divided.append(ft.Divider(height=1, thickness=1, color=self._c("outlineVariant")))
            divided.append(row)
        return ft.Container(ft.Column(divided, spacing=0), bgcolor=self._c("surfaceContainerLow"),
                            border=ft.border.all(1, self._c("outlineVariant")),
                            border_radius=RADIUS["lg"], clip_behavior=ft.ClipBehavior.HARD_EDGE,
                            data="playlist-list")

    def _playlist_url(self, result: Dict[str, Any], index: int = 0) -> str:
        ids = result.get('youtube_playlist_ids') or []
        if ids and index < len(ids):
            return YT_MUSIC_PLAYLIST_URL.format(ids[index])
        if index == 0 and result.get('youtube_playlist_url'):
            return result['youtube_playlist_url']
        return YT_MUSIC_LIBRARY_URL

    def _build_playlist_row(self, result: Dict[str, Any]) -> ft.Control:
        stopped = result.get('status') == 'failed'
        total = int(result.get('total_tracks') or 0)
        got = int(result.get('matched_tracks') or 0)
        ids = result.get('youtube_playlist_ids') or []
        k = len(ids) if len(ids) > 1 else int(result.get('shard_count') or 0)
        k = k if k > 1 else 0

        icon = (ft.Icon(ft.Icons.BLOCK_ROUNDED, size=22, color=self._c("onSurfaceVariant")) if stopped
                else ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=22, color=self._c("success")))
        meta: List[ft.Control] = [self._t(f"{got:,}/{total:,}", "labelMedium", "onSurfaceVariant")]
        if k:
            meta.append(self._t(f"· split into {k}", "bodySmall", "onSurfaceVariant", size=13))
        if stopped:
            meta.append(self._t(f"· stopped early: {plain_error(result.get('error_message'))}",
                                "bodySmall", "onSurfaceVariant", size=13))
        name = ft.Text(result.get('name') or 'Playlist', style=theme.text_style("titleSmall"),
                       color=self._c("onSurface"), max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        actions: List[ft.Control] = []
        if k:
            for i in range(k):
                actions.append(kit.text_button(
                    self.page, f"({i + 1})",
                    on_click=lambda e, u=self._playlist_url(result, i): self.on_open_playlist_click(u)))
        actions.append(kit.text_button(
            self.page, "Open", icon=ft.Icons.OPEN_IN_NEW_ROUNDED,
            on_click=lambda e, u=self._playlist_url(result): self.on_open_playlist_click(u)))
        return ft.Container(
            ft.Row([icon,
                    ft.Column([name, ft.Row(meta, spacing=8, wrap=True, run_spacing=4)],
                              spacing=2, expand=True, tight=True),
                    ft.Row(actions, spacing=2, tight=True)],
                   spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.only(left=20, right=12, top=13, bottom=13),
            data=f"playlist:{result.get('name')}")

    def _build_footer(self) -> ft.Control:
        actions: List[ft.Control] = []
        if self.missing_count == 0:
            actions.append(kit.outlined_button(self.page, "Save a report", on_click=self.on_export_report_click,
                                               icon=ft.Icons.DOWNLOAD_ROUNDED))
        actions.append(kit.primary_button(self.page, "Open YouTube Music",
                                          on_click=lambda e: self.on_open_youtube_music_click(),
                                          icon=ft.Icons.OPEN_IN_NEW_ROUNDED))
        return kit.footer(self.page, actions,
                          left=kit.text_button(self.page, "Migrate more playlists",
                                               on_click=self.on_migrate_more_click))

    # -- not-found view

    def _filtered_failures(self) -> List[Dict[str, Any]]:
        q = self.nf_query.strip().casefold()
        rows = self.failures
        if self.nf_playlist != ALL_PLAYLISTS:
            rows = [r for r in rows if r['playlist'] == self.nf_playlist]
        if q:
            rows = [r for r in rows if q in f"{r['song']} {r['artist']}".casefold()]
        return rows

    def _nf_count_text(self, shown: int) -> str:
        total = len(self.failures)
        if total == 0:
            return ""
        if shown == total:
            return f"{total:,} {_plural(total, 'song', 'songs')}"
        return f"Showing {shown:,} of {total:,} {_plural(total, 'song', 'songs')}"

    def _playlist_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for r in self.failures:
            counts[r['playlist']] = counts.get(r['playlist'], 0) + 1
        return counts

    def _nf_row(self, row: Dict[str, Any]) -> ft.Control:
        def cell(value, role_color):
            return ft.Text(value, style=theme.text_style("bodyMedium"), color=self._c(role_color),
                           max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        if row['stopped']:
            reason: ft.Control = ft.Container(
                ft.Row([ft.Icon(ft.Icons.BLOCK_ROUNDED, size=14, color=self._c("onSurfaceVariant")),
                        self._t(REASON_STOPPED, "labelMedium", "onSurfaceVariant")], spacing=4, tight=True),
                border=ft.border.all(1, self._c("outline")), border_radius=6,
                padding=ft.padding.only(left=4, right=6, top=2, bottom=2), data="reason:stopped")
        else:
            reason = ft.Text(song_reason(row.get('reason')), style=theme.text_style("bodySmall", size=13),
                             color=self._c("onSurfaceVariant"), max_lines=1,
                             overflow=ft.TextOverflow.ELLIPSIS)
            candidate = row.get('candidate') or {}
            if candidate.get('video_id'):
                # The closest result the search saw: one click to judge it.
                label = candidate.get('title') or 'the closest result'
                if candidate.get('artist'):
                    label += f" \u00b7 {candidate['artist']}"
                link = ft.Container(
                    ft.Row([ft.Icon(ft.Icons.OPEN_IN_NEW_ROUNDED, size=13, color=self._c("primary")),
                            ft.Text(f"Closest: {label}", style=theme.text_style("labelMedium"),
                                    color=self._c("primary"), max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS, expand=True)],
                           spacing=4, tight=True),
                    on_click=lambda e, vid=candidate['video_id']: self._open_url(
                        YT_MUSIC_WATCH_URL.format(vid)),
                    tooltip=f"Open \u201c{label}\u201d on YouTube Music", data="nf-candidate")
                reason = ft.Column([reason, link], spacing=2, tight=True)
        return ft.Container(
            ft.Row([
                ft.Container(ft.Text(row['song'], style=theme.text_style(
                    "bodyMedium", font_family=theme.family_for(500)), color=self._c("onSurface"),
                    max_lines=1, overflow=ft.TextOverflow.ELLIPSIS), expand=20),
                ft.Container(cell(row['artist'], "onSurfaceVariant"), expand=14),
                ft.Container(cell(row['playlist'], "onSurfaceVariant"), expand=14),
                ft.Container(reason, expand=16, alignment=ft.alignment.center_left),
            ], spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=58 if (row.get('candidate') or {}).get('video_id') else 44,
            padding=ft.padding.symmetric(horizontal=16),
            border=ft.border.only(bottom=ft.BorderSide(1, self._c("outlineVariant"))), data="nf-row")

    def _nf_body_rows(self) -> List[ft.Control]:
        if not self.failures:
            return [ft.Container(
                ft.Column([
                    ft.Container(ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=30,
                                         color=self._c("onSuccessContainer")),
                                 width=56, height=56, border_radius=RADIUS["full"],
                                 bgcolor=self._c("successContainer"), alignment=ft.alignment.center),
                    ft.Text("Every song was found on YouTube Music.",
                            style=theme.text_style("titleMedium", size=18, font_family=theme.family_for(500)),
                            color=self._c("onSurface"), text_align=ft.TextAlign.CENTER),
                ], spacing=SPACE["lg"], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.padding.symmetric(vertical=64, horizontal=24), alignment=ft.alignment.center,
                data="nf-empty")]
        rows = self._filtered_failures()
        if not rows:
            q = self.nf_query.strip()
            pl = '' if self.nf_playlist == ALL_PLAYLISTS else self.nf_playlist
            text = (f"No songs match '{q}'{' in ' + pl if pl else ''}." if q else "No songs in this playlist.")
            return [ft.Container(
                ft.Column([
                    ft.Icon(ft.Icons.SEARCH_OFF_ROUNDED, size=32, color=self._c("onSurfaceVariant")),
                    ft.Text(text, style=theme.text_style("titleMedium", font_family=theme.family_for(500)),
                            color=self._c("onSurface"), text_align=ft.TextAlign.CENTER),
                    kit.outlined_button(self.page, "Clear search", on_click=self._on_nf_clear_all),
                ], spacing=SPACE["md"], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.padding.symmetric(vertical=48, horizontal=24), alignment=ft.alignment.center,
                data="nf-no-match")]
        return [self._nf_row(r) for r in rows]

    def _pl_menu(self) -> ft.Control:
        counts = self._playlist_counts()
        label = ("All playlists" if self.nf_playlist == ALL_PLAYLISTS else self.nf_playlist)
        n = len(self.failures) if self.nf_playlist == ALL_PLAYLISTS else counts.get(self.nf_playlist, 0)
        self._nf_pl_label = ft.Text(f"{label} ({n:,})", style=theme.text_style("labelLarge"),
                                    color=self._c("onSurface"), max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
                                    expand=True)
        items = [ft.PopupMenuItem(text=f"All playlists ({len(self.failures):,})",
                                  on_click=lambda e: self._on_nf_playlist(ALL_PLAYLISTS))]
        for name, c in counts.items():
            items.append(ft.PopupMenuItem(text=f"{name} ({c:,})",
                                          on_click=lambda e, nm=name: self._on_nf_playlist(nm)))
        pill = ft.Container(
            ft.Row([ft.Icon(ft.Icons.FILTER_LIST_ROUNDED, size=20, color=self._c("onSurfaceVariant")),
                    self._nf_pl_label,
                    ft.Icon(ft.Icons.EXPAND_MORE_ROUNDED, size=20, color=self._c("onSurfaceVariant"))],
                   spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=40, width=260, padding=ft.padding.symmetric(horizontal=14),
            border=ft.border.all(1, self._c("outline")), border_radius=RADIUS["full"], data="pl-filter")
        # UNDER: the menu opens directly below its pill (it opened offset to
        # the side, over the button), with the theme surface.
        return ft.PopupMenuButton(content=pill, items=items, tooltip="Filter by playlist", data="pl-menu",
                                  menu_position=ft.PopupMenuPosition.UNDER,
                                  bgcolor=self._c("surfaceContainerHigh"))

    def _nf_width(self) -> int:
        """960 px column, narrowed to fit windows smaller than that (860 min)."""
        w = getattr(self.page, 'width', None)
        if isinstance(w, (int, float)) and w > 0:
            return int(min(NF_WIDTH, w - 48))
        return NF_WIDTH

    def _build_not_found(self) -> ft.Column:
        back = ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, icon_color=self._c("onSurface"), icon_size=24,
                             tooltip="Back to results", on_click=self._on_back_to_results, data="back")
        app_bar = ft.Container(
            ft.Row([back, ft.Container(ft.Text("Songs we couldn't find", style=theme.text_style("titleLarge"),
                                               color=self._c("onSurface"), max_lines=1,
                                               overflow=ft.TextOverflow.ELLIPSIS), expand=True)],
                   spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=kit.HEADER_HEIGHT, padding=ft.padding.only(left=8, right=20),
            bgcolor=self._c("surface"),
            border=ft.border.only(bottom=ft.BorderSide(1, self._c("outlineVariant"))), data="app-bar")

        controls: List[ft.Control] = []
        if self.failures:
            field = ft.TextField(value=self.nf_query, hint_text="Search songs or artists", border=ft.InputBorder.NONE,
                                 text_style=theme.text_style("bodyLarge"), hint_style=theme.text_style(
                                     "bodyLarge", color=self._c("onSurfaceVariant")),
                                 color=self._c("onSurface"), cursor_color=self._c("primary"),
                                 content_padding=ft.padding.only(top=0, bottom=0), expand=True, height=40,
                                 on_change=self._on_nf_query, data="search")
            self._nf_clear = ft.IconButton(ft.Icons.CLOSE_ROUNDED, icon_size=20,
                                           icon_color=self._c("onSurfaceVariant"), tooltip="Clear search",
                                           on_click=self._on_nf_clear_query, visible=bool(self.nf_query))
            search = ft.Container(
                ft.Row([ft.Icon(ft.Icons.SEARCH_ROUNDED, size=22, color=self._c("onSurfaceVariant")),
                        field, self._nf_clear], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                height=40, expand=True, padding=ft.padding.only(left=14, right=4),
                bgcolor=self._c("surfaceContainerHigh"), border_radius=RADIUS["full"], data="search-box")
            heads = ft.Container(
                ft.Row([ft.Container(self._t(h, "labelMedium", "onSurfaceVariant"), expand=e)
                        for h, e in (("Song", 20), ("Artist", 14), ("Playlist", 14), ("Reason", 16))],
                       spacing=16),
                padding=ft.padding.symmetric(horizontal=16, vertical=8),
                border=ft.border.only(bottom=ft.BorderSide(1, self._c("outlineVariant"))), data="nf-head")
            controls = [ft.Row([search, self._pl_menu()], spacing=8), heads]
        toolbar = ft.Container(
            ft.Row([ft.Container(ft.Column(controls, spacing=SPACE["md"]), width=self._nf_width())],
                   alignment=ft.MainAxisAlignment.CENTER),
            padding=ft.padding.only(left=24, right=24, top=16), bgcolor=self._c("surface"),
            data="nf-toolbar")

        self._nf_list = ft.ListView(self._nf_body_rows(), spacing=0, expand=True)
        listing = ft.Container(
            ft.Row([ft.Container(self._nf_list, width=self._nf_width())], alignment=ft.MainAxisAlignment.CENTER,
                   expand=True),
            padding=ft.padding.symmetric(horizontal=24), expand=True, bgcolor=self._c("surface"),
            data="nf-list")

        self._nf_count = ft.Text(self._nf_count_text(len(self._filtered_failures())),
                                 style=theme.text_style("bodyMedium"), color=self._c("onSurfaceVariant"))
        right: List[ft.Control] = [kit.text_button(self.page, "Back to results", on_click=self._on_back_to_results)]
        if self.failures:
            right.append(kit.primary_button(self.page, "Save a report", on_click=self.on_export_report_click,
                                            icon=ft.Icons.DOWNLOAD_ROUNDED))
        footer = ft.Container(
            ft.Row([ft.Container(ft.Row([ft.Container(self._nf_count, expand=True),
                                         ft.Row(right, spacing=8, tight=True)],
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER), width=self._nf_width())],
                   alignment=ft.MainAxisAlignment.CENTER),
            padding=ft.padding.symmetric(vertical=SPACE["lg"], horizontal=SPACE["xl"]),
            bgcolor=self._c("surface"),
            border=ft.border.only(top=ft.BorderSide(1, self._c("outlineVariant"))), data="nf-footer")
        return ft.Column([app_bar, toolbar, listing, footer], spacing=0, expand=True)

    # ------------------------------------------------------------------ not-found handlers

    def _refresh_not_found(self) -> None:
        rows = self._filtered_failures()
        if self._nf_list is not None:
            self._nf_list.controls = self._nf_body_rows()
            self._safe_update(self._nf_list)
        if self._nf_count is not None:
            self._nf_count.value = self._nf_count_text(len(rows))
            self._safe_update(self._nf_count)
        if self._nf_clear is not None:
            self._nf_clear.visible = bool(self.nf_query)
            self._safe_update(self._nf_clear)
        if self._nf_pl_label is not None:
            counts = self._playlist_counts()
            if self.nf_playlist == ALL_PLAYLISTS:
                self._nf_pl_label.value = f"All playlists ({len(self.failures):,})"
            else:
                self._nf_pl_label.value = f"{self.nf_playlist} ({counts.get(self.nf_playlist, 0):,})"
            self._safe_update(self._nf_pl_label)

    def _on_nf_query(self, e) -> None:
        self.nf_query = (getattr(e, 'data', None) if getattr(e, 'data', None) is not None
                         else getattr(getattr(e, 'control', None), 'value', '')) or ''
        self._refresh_not_found()

    def _on_nf_clear_query(self, e=None) -> None:
        self.nf_query = ''
        self._rebuild_search_field()

    def _on_nf_clear_all(self, e=None) -> None:
        self.nf_query = ''
        self.nf_playlist = ALL_PLAYLISTS
        self._rebuild_search_field()

    def _rebuild_search_field(self) -> None:
        # The TextField holds its own text, so rebuild the view to clear it.
        self._mount_current_view()

    def _on_nf_playlist(self, name: str) -> None:
        self.nf_playlist = name
        self._refresh_not_found()

    def on_view_not_found_click(self, e=None) -> None:
        self.view = 'notfound'
        self.nf_query = ''
        self.nf_playlist = ALL_PLAYLISTS
        self._mount_current_view()

    def _on_back_to_results(self, e=None) -> None:
        self.view = 'results'
        self._mount_current_view()

    # ------------------------------------------------------------------ actions

    def _on_settings_click(self, e=None) -> None:
        from src.ui.screens.settings_screen import SettingsScreen
        SettingsScreen.open_from(self)

    def on_open_playlist_click(self, playlist_url: str) -> None:
        try:
            webbrowser.open(playlist_url)
        except Exception as e:
            self.show_error(f"Failed to open playlist: {str(e)}")

    def _open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not open {url}: {e}")

    def on_open_youtube_music_click(self) -> None:
        try:
            webbrowser.open(YT_MUSIC_LIBRARY_URL)
        except Exception as e:
            self.show_error(f"Failed to open YouTube Music: {str(e)}")

    def on_export_report_click(self, e=None) -> None:
        if not self.file_picker:
            self.show_error("File picker not initialized")
            return
        self.file_picker.save_file(dialog_title="Save a report", file_name="migration_report.csv",
                                   allowed_extensions=["csv"])

    def _handle_file_picker_result(self, e: ft.FilePickerResultEvent) -> None:
        if not e.path:
            return
        try:
            self._export_csv_report(e.path)
            kit.toast(self.page, f"Report saved to {e.path}", "success")
        except Exception as ex:
            kit.toast(self.page, f"Couldn't save the report: {ex}", "error")

    def _matched_rows_from_cache(self, result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """One row per song of ``result`` that reached YouTube Music, from the
        database (the playlist's songs and their matches). The run results carry
        no per-song detail, so the report used to hold only its header after a
        clean run."""
        pid = result.get('playlist_id')
        manager = self._manager()
        cache = self.app_state.get('cache_manager') or getattr(manager, 'cache_manager', None)
        if not pid or cache is None:
            return []
        failed = {r.get('spotify_id') for r in self.failures
                  if r.get('playlist') == result.get('name')}
        rows: List[Dict[str, Any]] = []
        try:
            for track in cache.get_cached_tracks(pid) or []:
                sid = track.get('id')
                if not sid or sid in failed:
                    continue
                match = cache.get_cached_match(sid, max_age_days=3650)
                if not match:
                    continue
                rows.append({'name': track.get('name', ''),
                             'artist': ', '.join(track.get('artists') or []),
                             'spotify_id': sid,
                             'youtube_video_id': match.get('youtube_video_id', ''),
                             'confidence': round(float(match.get('confidence') or 0) * 100, 1)})
        except Exception as e:  # noqa: BLE001 - the report still lists failures
            logger.warning(f"Could not list matched songs for the report: {e}")
            return []
        return rows

    def _export_csv_report(self, file_path: str) -> None:
        """Write the report: matched songs when known, every outstanding failed
        song with its reason, and one line per playlist that stopped early."""
        with open(file_path, 'w', newline='', encoding='utf-8') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(['Playlist Name', 'Track Name', 'Artist', 'Spotify ID',
                             'YouTube Video ID', 'Confidence', 'Status', 'Reason'])
            for result in self.results:
                rows = (self._matched_rows_from_cache(result)
                        or result.get('matched_tracks_details', []) or [])
                for track in rows:
                    writer.writerow([result.get('name', 'Unknown'), track.get('name', ''),
                                     track.get('artist', ''), track.get('spotify_id', ''),
                                     track.get('youtube_video_id', ''), track.get('confidence', 100.0),
                                     'Success', ''])
            for row in self.failures:
                reason = REASON_STOPPED if row['stopped'] else song_reason(row.get('reason'))
                writer.writerow([row['playlist'], row['song'], row['artist'], row.get('spotify_id', ''),
                                 '', 0.0, 'Failed', reason])
            for result in self.stopped_results:
                writer.writerow([result.get('name', 'Unknown'), '', '', '', '', '', 'Stopped early',
                                 plain_error(result.get('error_message'))])

    def _clear_results_state(self) -> None:
        for key in ('migration_results', 'playlist_results', 'migration_job_ids', 'skipped_playlists',
                    'unreadable_skipped'):
            self.app_state.pop(key, None)

    def on_migrate_more_click(self, e=None) -> None:
        """Back to the playlist chooser with a clean selection."""
        self.app_state['selected_playlists'] = []
        self._clear_results_state()
        from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
        self.navigate_to(PlaylistSelectionScreen, progress_text="Step 2 of 5")

    def _playlist_for_retry(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The selection dict S3 needs for a playlist that stopped early."""
        name = result.get('name')
        pid = result.get('playlist_id')
        for p in self.app_state.get('selected_playlists', []) or []:
            if (pid and p.get('id') == pid) or (not pid and p.get('name') == name):
                return p
        if not pid:
            pid = next((i for i, n in self._names_by_id.items() if n == name), None)
        if not pid:
            return None
        return {'id': pid, 'name': name, 'tracks_count': int(result.get('total_tracks') or 0)}

    def on_retry_click(self, e=None) -> None:
        """Re-run only the playlists that stopped early (S3 skips songs already added)."""
        picks = [p for p in (self._playlist_for_retry(r) for r in self.stopped_results) if p]
        if not picks:
            kit.toast(self.page, "Couldn't find those playlists to retry. Choose them again.", "error")
            return
        self.app_state['selected_playlists'] = picks
        self._clear_results_state()
        from src.ui.screens.migration_progress_screen import MigrationProgressScreen
        self.navigate_to(MigrationProgressScreen)

    def _handle_back(self, e):
        # Results has no back; the not-found view has its own Back.
        pass
