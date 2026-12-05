"""Settings screen (S5): accounts, matching, notifications, appearance, storage, about.

A full screen reached from the gear on S1, S2 and S4 (disabled on S3). It has a
Back arrow that returns to where the user came from and no stepper. Settings
apply the moment they change; there is no Save button (docs/UX_FLOW.md section 6).

Where the user came from
    Callers open it with ``SettingsScreen.open_from(self)``, which remembers the
    calling screen's class in ``app_state["settings_origin"]``; Back returns to
    it (Welcome if nothing was recorded).

All colours and type come from ``theme`` / ``kit``; this file has no literals.
"""

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import flet as ft

from config import app_config
from src.auth.token_manager import TokenManager
from src.capture.constants import CHROME_WEB_STORE_ID
from src.capture.session_store import SessionStore
from src.ui import kit, theme
from src.ui.base_screen import BaseScreen
from src.ui.theme import RADIUS, SPACE
from src.utils import user_config
from src.utils.encryption import delete_master_key

logger = logging.getLogger(__name__)

CHROME_STORE_URL = "https://chromewebstore.google.com/detail/" + CHROME_WEB_STORE_ID
DASHBOARD_CREATE_URL = "https://developer.spotify.com/dashboard/create"

# Kept when "Delete everything" runs: the live capture socket (the browser
# extension's channel to this running app), the extension registration, and the
# log files (open in this process). None of them holds a login or user data.
WIPE_KEEP_NAMES = ("run", "native_hosts")
WIPE_KEEP_PREFIXES = ("app.log",)

APPEARANCE_OPTIONS = (("light", "Light"), ("dark", "Dark"), ("system", "Match system"))
BROWSER_NAMES = {"chrome": "Chrome", "edge": "Edge", "firefox": "Firefox", "brave": "Brave"}

DELETE_BODY = ("This removes your saved logins, history and settings from this computer. "
               "Your playlists on Spotify and YouTube Music are not touched.")
PRIVACY_LINE = ("Everything runs on this computer. Nothing is sent anywhere except "
                "Spotify and YouTube Music.")
DISCLAIMER = ("Ferry is not affiliated with Spotify or YouTube. It uses YouTube Music's "
              "unofficial web interface, so use it at your own risk.")
HELPER_TEXT = "Stricter means fewer wrong songs but more gaps. 75 is right for almost everyone."
BAD_CLIENT_ID = ("That doesn't look like a Client ID. It should be exactly 32 letters and "
                 "numbers. Make sure you copied Client ID, not the app name or the secret.")


def _start_thread(fn: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=fn, daemon=True, name="settings-identity")
    thread.start()
    return thread


# Indirection so tests can run background work inline.
run_in_background = _start_thread


# ---------------------------------------------------------------- storage helpers

def app_data_dir() -> Path:
    """The app's data folder, resolved on every call (tests redirect it)."""
    return Path(app_config.APP_DATA_DIR)


def folder_size(path: Path) -> int:
    """Total bytes of the regular files under ``path`` (symlinks not followed)."""
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                full = os.path.join(root, name)
                if not os.path.islink(full):
                    total += os.path.getsize(full)
            except OSError:
                pass
    return total


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / 1024 ** 2:.1f} MB"
    return f"{num_bytes / 1024 ** 3:.1f} GB"


def _safe_to_wipe(path: Path) -> bool:
    """Never wipe the home folder, a drive root, or anything shallower than a
    dedicated app folder."""
    try:
        resolved = path.resolve()
        home = Path(os.path.expanduser("~")).resolve()
    except OSError:
        return False
    return resolved != home and resolved != Path(resolved.anchor) and len(resolved.parts) > 2


def wipe_app_data(directory: Path) -> List[str]:
    """Delete everything inside the app folder except WIPE_KEEP_*; the folder is
    the only thing touched. Returns the names that could not be removed."""
    failed: List[str] = []
    if not directory.is_dir() or not _safe_to_wipe(directory):
        return failed
    for entry in directory.iterdir():
        if entry.name in WIPE_KEEP_NAMES or entry.name.startswith(WIPE_KEEP_PREFIXES):
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as e:
            logger.warning("Could not remove %s: %s", entry.name, type(e).__name__)
            failed.append(entry.name)
    return failed


def empty_database(db: Path) -> bool:
    """Delete every row of every table in ``db`` (used when Windows won't let
    the file itself be deleted). True when it worked."""
    import sqlite3
    try:
        conn = sqlite3.connect(str(db), timeout=5)
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            with conn:
                for name in tables:
                    conn.execute(f'DELETE FROM "{name}"')
            conn.execute("VACUUM")
        finally:
            conn.close()
        logger.info("cache.db could not be removed; emptied %d tables instead", len(tables))
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not empty cache.db: %s", type(e).__name__)
        return False


def open_in_file_manager(path: Path) -> None:
    """Show a folder in the OS file manager."""
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # noqa: S606 - opens a folder we own
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# ---------------------------------------------------------------- screen

class SettingsScreen(BaseScreen):
    """S5 Settings. Every control persists on change."""

    FULL_SCREEN = True

    def __init__(self, page: ft.Page, app_state: Dict[str, Any]):
        super().__init__(page, app_state)
        self.spotify_name: Optional[str] = None
        self.spotify_premium: bool = False
        self.youtube_name: Optional[str] = None
        self._identity_loaded = False
        self.threshold: int = user_config.get_match_threshold()
        self.client_id_dialog: Optional[ft.AlertDialog] = None
        self._open_dialog: Optional[ft.AlertDialog] = None
        self._client_id_field: Optional[ft.TextField] = None
        self._client_id_note: Optional[ft.Text] = None
        self._client_id_connect: Optional[ft.Control] = None
        self._client_id_value = ""

    # ------------------------------------------------------------ entry / exit

    @classmethod
    def open_from(cls, screen: BaseScreen) -> None:
        """Open Settings from ``screen`` so Back returns to it."""
        screen.app_state["settings_origin"] = type(screen)
        screen.navigate_to(cls)

    def show(self, show_back: bool = False, progress_text: Optional[str] = None) -> None:
        super().show(show_back=show_back, progress_text=progress_text)
        if not self._identity_loaded:
            self._identity_loaded = True
            run_in_background(self._load_identity)

    def _origin(self):
        origin = self.app_state.get("settings_origin")
        if origin is None:
            from src.ui.screens.welcome_screen import WelcomeScreen
            origin = WelcomeScreen
        return origin

    def _on_back(self, e=None) -> None:
        self.navigate_to(self._origin())

    def _rerender(self) -> None:
        """Rebuild this screen in place (theme or connection state changed),
        keeping the scroll position."""
        offset = getattr(self, "_scroll_offset", 0.0) or 0.0
        self.show()
        self._restore_scroll(offset)

    def _on_body_scroll(self, e) -> None:
        try:
            self._scroll_offset = float(getattr(e, "pixels", 0.0) or 0.0)
        except (TypeError, ValueError):
            pass

    def _restore_scroll(self, offset: float) -> None:
        col = getattr(self, "_scroll_column", None)
        if col is None or offset <= 0:
            return
        self._scroll_offset = offset
        try:
            col.scroll_to(offset=offset, duration=0)
        except Exception as ex:
            logger.debug("Could not restore the scroll position: %s", type(ex).__name__)

    # ------------------------------------------------------------ accounts: state

    def _token_manager(self) -> Optional[TokenManager]:
        tm = self.app_state.get("token_manager")
        if tm is not None:
            return tm
        client_id = user_config.get_spotify_client_id()
        if not client_id:
            return None
        try:
            tm = TokenManager(spotify_client_id=client_id)
        except Exception as e:
            logger.warning("Could not open the credential store: %s", type(e).__name__)
            return None
        self.app_state["token_manager"] = tm
        return tm

    def _youtube_store(self) -> SessionStore:
        tm = self.app_state.get("token_manager")
        if tm is not None:
            return tm.youtube_session_store
        base = app_data_dir()
        return SessionStore(path=str(base / "credentials" / "youtube_session.enc"),
                            key_path=str(base / "master.key"))

    def spotify_connected(self) -> bool:
        tm = self._token_manager()
        return bool(tm is not None and tm.is_spotify_authenticated())

    def youtube_connected(self) -> bool:
        try:
            return self._youtube_store().exists()
        except Exception:
            return False

    def extension_browsers(self) -> List[str]:
        """Browsers whose extension has said hello to the capture hub."""
        hub = self.app_state.get("capture_hub")
        if hub is None:
            return []
        try:
            ports = hub.ports()
        except Exception:
            return []
        names: List[str] = []
        for port in ports:
            raw = str(port.get("browser") or "").lower()
            if not raw or raw == "unknown":
                continue
            pretty = BROWSER_NAMES.get(raw, raw.title())
            if pretty not in names:
                names.append(pretty)
        return names

    def _load_identity(self) -> None:
        """Fetch the account names once (off the UI thread) and redraw if found."""
        changed = False
        try:
            if self.spotify_connected():
                client = self.app_state.get("spotify_client")
                if client is None:
                    tm = self._token_manager()
                    client = tm.get_spotify_client() if tm else None
                if client is not None:
                    me = client.current_user() or {}
                    self.spotify_name = me.get("display_name") or me.get("id")
                    self.spotify_premium = str(me.get("product") or "").lower() == "premium"
                    changed = True
        except Exception as e:
            logger.debug("Spotify name unavailable: %s", type(e).__name__)
        try:
            loaded = self._youtube_store().load() if self.youtube_connected() else None
            if loaded and loaded[1]:
                self.youtube_name = loaded[1]
                changed = True
        except Exception as e:
            logger.debug("YouTube name unavailable: %s", type(e).__name__)
        if changed:
            self._rerender()

    # ------------------------------------------------------------ accounts: actions

    def disconnect_spotify(self) -> None:
        """Delete the encrypted Spotify token (history stays)."""
        tm = self._token_manager()
        if tm is not None:
            try:
                tm.clear_spotify_token()
            except Exception as e:
                logger.warning("Could not clear the Spotify token: %s", type(e).__name__)
        self.app_state["spotify_client"] = None
        self.spotify_name, self.spotify_premium = None, False
        self._rerender()

    def disconnect_youtube(self) -> None:
        """Delete the encrypted captured YouTube Music session (history stays)."""
        try:
            self._youtube_store().clear()
        except Exception as e:
            logger.warning("Could not clear the YouTube session: %s", type(e).__name__)
        self.app_state["youtube_client"] = None
        self.youtube_name = None
        self._rerender()

    def reconnect_youtube(self, e=None) -> None:
        """Run the extension capture flow again (same hub call as the Welcome screen)."""
        hub = self.app_state.get("capture_hub")
        try:
            has_port = bool(hub is not None and hub.ports())
        except Exception:
            has_port = False
        if not has_port:
            kit.toast(self.page, "Install the browser extension first, then click Reconnect.", "error")
            return
        try:
            hub.connect_youtube(self._on_youtube_result)
        except Exception as ex:
            logger.error("YouTube Music reconnect could not start: %s", type(ex).__name__)
            kit.toast(self.page, "Couldn't reconnect YouTube Music. Try again.", "error")

    def _on_youtube_result(self, result) -> None:
        if getattr(result, "ok", False):
            self.app_state["youtube_client"] = result.client
            self.youtube_name = getattr(result, "account_name", "") or None
            self._rerender()
        else:
            kit.toast(self.page, "You're not signed in to YouTube Music in your browser. "
                                 "Sign in there, then click Reconnect.", "error")

    def connect_spotify(self, e=None) -> None:
        """Hand over to the Welcome screen's login (the one place that runs it)."""
        from src.ui.screens.welcome_screen import WelcomeScreen
        screen = WelcomeScreen(self.page, self.app_state)
        screen.show()
        start = getattr(screen, "_start_spotify_connect", None)
        if user_config.get_spotify_client_id() and callable(start):
            try:
                start()
            except Exception as ex:
                logger.debug("Could not start the Spotify login: %s", type(ex).__name__)

    def apply_client_id(self, value: str) -> bool:
        """Switch to a different Spotify app. The old token belongs to the old
        app, so it is deleted. Returns False if the ID is not valid."""
        if not user_config.is_valid_client_id(value):
            return False
        new_id = user_config.clean_client_id(value)
        if new_id == user_config.get_spotify_client_id():
            return True
        tm = self._token_manager()  # built on the OLD id, which owns the token
        if tm is not None:
            try:
                tm.clear_spotify_token()
            except Exception as e:
                logger.warning("Could not clear the old Spotify token: %s", type(e).__name__)
        user_config.set_spotify_client_id(new_id)
        for key in ("spotify_client", "token_manager"):
            self.app_state[key] = None
        self.spotify_name, self.spotify_premium = None, False
        return True

    # ------------------------------------------------------------ matching / switches

    def set_threshold(self, value: float) -> int:
        self.threshold = user_config.set_match_threshold(value)
        return self.threshold

    def reset_threshold(self, e=None) -> None:
        self.set_threshold(app_config.DEFAULT_MATCH_THRESHOLD)
        self._rerender()

    def set_include_liked_songs(self, enabled: bool) -> None:
        """Choose shows Liked Songs as a playlist when on. The library cached for
        Choose was fetched with the old preference, so it is fetched fresh next time."""
        user_config.set_include_liked_songs(enabled)

    def set_notifications(self, enabled: bool) -> None:
        user_config.set_notifications_enabled(enabled)

    def set_appearance(self, mode: str) -> None:
        if mode not in user_config.APPEARANCE_CHOICES:
            return
        user_config.set(user_config.APPEARANCE_KEY, mode)
        theme.apply(self.page, mode=mode)
        try:
            self.page.update()
        except Exception:
            pass
        self._rerender()

    # ------------------------------------------------------------ storage / about

    def storage_text(self) -> str:
        return f"History and cache: {format_size(folder_size(app_data_dir()))}"

    def clear_cache(self, e=None) -> None:
        """Song matches and the saved Spotify library list; migration history is kept."""
        cache = self.app_state.get("cache_manager")
        try:
            if cache is not None:
                cache.clear_match_cache()
                cache.clear_library_snapshots()
            else:
                db = app_data_dir() / "cache.db"
                if db.exists():
                    from src.utils.cache_manager import CacheManager
                    tmp = CacheManager(db_path=str(db))
                    try:
                        tmp.clear_match_cache()
                        tmp.clear_library_snapshots()
                    finally:
                        tmp.close()
        except Exception as ex:
            logger.error("Could not clear the cache: %s", type(ex).__name__)
            kit.toast(self.page, "Couldn't clear the cache. Try again.", "error")
            return
        self.app_state.pop("spotify_library", None)  # Choose's in-memory copy too
        self._rerender()
        kit.toast(self.page, "Cache cleared.", "success")

    def delete_everything(self) -> None:
        """Credentials, history, cache and settings; nothing outside the app folder."""
        directory = app_data_dir()
        # Stop the engine first: its worker keeps its own connection to
        # cache.db open after a run, and Windows refuses to delete an open
        # file (a release test found the history left behind).
        manager = self.app_state.get("migration_manager")
        if manager is not None and hasattr(manager, "stop"):
            try:
                manager.stop(timeout=10.0)
            except Exception as ex:  # noqa: BLE001
                logger.warning("Could not stop the engine before deleting: %s", type(ex).__name__)
        cache = self.app_state.get("cache_manager")
        if cache is not None:
            try:
                cache.close()
            except Exception:
                pass
        import gc
        gc.collect()  # drop any connection objects nobody references any more
        tm = self.app_state.get("token_manager")
        if tm is not None:
            try:
                tm.clear_all_tokens()
            except Exception:
                pass
        # The master key lives in the OS keystore, not in the folder.
        delete_master_key(str(directory / "master.key"))
        left = wipe_app_data(directory)
        if "cache.db" in left:
            # Still held open somewhere: empty it instead, so the history and
            # cache are gone even though the file stays until the next launch.
            empty_database(directory / "cache.db")
        for key in ("spotify_client", "youtube_client", "token_manager", "migration_manager",
                    "rate_limiter"):
            if key in self.app_state:
                self.app_state[key] = None
        self.app_state["selected_playlists"] = []
        self.app_state["migration_results"] = {}
        self.app_state["playlist_results"] = []
        self.app_state["migration_job_ids"] = []
        self.app_state.pop("settings_origin", None)
        if cache is not None:
            try:
                from src.utils.cache_manager import CacheManager
                self.app_state["cache_manager"] = CacheManager(db_path=str(directory / "cache.db"))
            except Exception as ex:
                logger.warning("Could not recreate the cache: %s", type(ex).__name__)
                self.app_state["cache_manager"] = None
        theme.apply(self.page, mode="system")
        from src.ui.screens.welcome_screen import WelcomeScreen
        self.navigate_to(WelcomeScreen)

    def open_log_folder(self, e=None) -> None:
        try:
            open_in_file_manager(app_data_dir())
        except Exception as ex:
            logger.warning("Could not open the folder: %s", type(ex).__name__)
            kit.toast(self.page, "Couldn't open the folder.", "error")

    def _open_url(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as ex:
            logger.debug("Could not open the browser: %s", type(ex).__name__)

    # ------------------------------------------------------------ dialogs

    def _c(self, role: str) -> str:
        return theme.role_color(self.page, role)

    def _show_dialog(self, title: str, body: Optional[str], actions: List[ft.Control],
                     icon: Optional[str] = None, content: Optional[ft.Control] = None,
                     width: Optional[int] = None) -> ft.AlertDialog:
        self._close_dialog(update=False)
        parts: List[ft.Control] = []
        if icon:
            parts.append(ft.Container(
                ft.Icon(icon, size=24, color=self._c("error")), width=48, height=48,
                border_radius=RADIUS["full"], bgcolor=self._c("errorContainer"),
                alignment=ft.alignment.center))
        parts.append(ft.Text(title, style=theme.text_style("titleLarge"), color=self._c("onSurface")))
        if body:
            parts.append(kit.text(body, self.page, "bodyMedium", "onSurfaceVariant"))
        if content is not None:
            parts.append(content)
        dialog = ft.AlertDialog(
            modal=True, bgcolor=self._c("surfaceContainerHigh"),
            shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
            content=ft.Container(ft.Column(parts, spacing=SPACE["lg"], tight=True, width=width),
                                 padding=ft.padding.only(top=SPACE["sm"])),
            actions=actions, actions_alignment=ft.MainAxisAlignment.END,
            content_padding=ft.padding.symmetric(horizontal=24, vertical=16),
        )
        self._open_dialog = dialog
        try:
            self.page.open(dialog)
        except Exception:
            self.page.overlay.append(dialog)
            dialog.open = True
            self.page.update()
        return dialog

    def _close_dialog(self, e=None, update: bool = True) -> None:
        dialog, self._open_dialog = self._open_dialog, None
        if dialog is None:
            return
        try:
            self.page.close(dialog)
        except Exception:
            dialog.open = False
            if update:
                try:
                    self.page.update()
                except Exception:
                    pass

    def _confirm_disconnect(self, service: str, action: Callable[[], None]) -> None:
        def go(e=None):
            self._close_dialog()
            action()
        self._show_dialog(
            f"Disconnect {service}?", "Your migration history stays.",
            [kit.text_button(self.page, "Cancel", self._close_dialog),
             kit.text_button(self.page, "Disconnect", go, danger=True)])

    def _delete_step_one(self, e=None) -> None:
        self._show_dialog(
            "Delete everything and start over?", DELETE_BODY,
            [kit.text_button(self.page, "Cancel", self._close_dialog),
             self._danger_outline("Continue", self._delete_step_two)],
            icon=ft.Icons.DELETE_FOREVER_OUTLINED, width=420)

    def _delete_step_two(self, e=None) -> None:
        def go(ev=None):
            self._close_dialog()
            self.delete_everything()
        self._show_dialog(
            "Are you sure?", "This can't be undone.",
            [kit.text_button(self.page, "Keep everything", self._close_dialog),
             self._danger_filled("Delete everything", go)], width=420)

    def _danger_outline(self, label: str, on_click) -> ft.OutlinedButton:
        return ft.OutlinedButton(
            text=label, on_click=on_click, height=40,
            style=ft.ButtonStyle(shape=ft.StadiumBorder(), color=self._c("error"),
                                 side=ft.BorderSide(1, self._c("error")),
                                 text_style=theme.text_style("labelLarge")))

    def _danger_filled(self, label: str, on_click) -> ft.FilledButton:
        return kit.danger_button(self.page, label, on_click)

    # ------------------------------------------------------------ client id dialog

    def open_client_id_dialog(self, e=None) -> None:
        current = user_config.get_spotify_client_id() or ""
        self._client_id_value = ""
        copy_label = ft.Text("Copy", style=theme.text_style("labelLarge"), color=self._c("primary"))
        copy_icon = ft.Icon(ft.Icons.CONTENT_COPY_ROUNDED, size=16, color=self._c("primary"))

        def copy(ev=None):
            try:
                self.page.set_clipboard(current)
            except Exception:
                pass
            copy_label.value = "Copied ✓"
            copy_icon.name = ft.Icons.CHECK_ROUNDED
            try:
                self.page.update()
            except Exception:
                pass

        current_text = (ft.Text(current, style=theme.text_style("mono"), color=self._c("onSurface"),
                                selectable=True) if current else
                        ft.Text("None saved yet", style=theme.text_style("bodyMedium"),
                                color=self._c("onSurfaceVariant")))
        current_row = ft.Row([
            ft.Container(current_text,
                         expand=True, padding=ft.padding.symmetric(horizontal=14, vertical=12),
                         bgcolor=self._c("surfaceContainerHighest"), border_radius=RADIUS["md"]),
            ft.Container(ft.Row([copy_icon, copy_label], spacing=6, tight=True), on_click=copy,
                         padding=ft.padding.symmetric(horizontal=14, vertical=10),
                         border=ft.border.all(1, self._c("outline")), border_radius=RADIUS["full"],
                         visible=bool(current)),
        ], spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER)

        self._client_id_note = ft.Text("", style=theme.text_style("labelMedium"),
                                       color=self._c("success"), visible=False)
        self._client_id_field = ft.TextField(
            value="", text_style=theme.text_style("mono"), color=self._c("onSurface"),
            hint_text="Paste the 32-character Client ID",
            hint_style=theme.text_style("bodyLarge", color=self._c("onSurfaceVariant")),
            bgcolor=self._c("surfaceContainerLowest"), border_radius=RADIUS["md"],
            border_color=self._c("outline"), focused_border_color=self._c("primary"),
            cursor_color=self._c("primary"), on_change=self._on_client_id_change,
            content_padding=ft.padding.symmetric(horizontal=14, vertical=14),
            suffix_icon=None, data="client_id_field")
        self._client_id_connect = kit.primary_button(self.page, "Connect →",
                                                     self._on_client_id_connect, disabled=True,
                                                     large=False)
        steps = ft.Column([
            kit.text(t, self.page, "bodySmall", "onSurfaceVariant") for t in (
                "1. Open developer.spotify.com/dashboard/create and create an app (any name).",
                "2. Redirect URI, pasted exactly: http://127.0.0.1:29317/callback",
                "3. Tick Web API, agree to the terms and Save.",
                "4. Open the app's Settings and copy the Client ID.")], spacing=4, visible=False)

        def toggle_steps(ev=None):
            steps.visible = not steps.visible
            try:
                self.page.update()
            except Exception:
                pass

        steps_link = ft.Container(
            ft.Row([ft.Icon(ft.Icons.LIST_ALT_ROUNDED, size=18, color=self._c("primary")),
                    ft.Text("Show the setup steps", style=theme.text_style("labelLarge"),
                            color=self._c("primary"))], spacing=8, tight=True),
            on_click=toggle_steps)
        content = ft.Column([
            kit.text("Current Client ID", self.page, "labelMedium", "onSurfaceVariant"),
            current_row,
            kit.text("New Client ID", self.page, "labelMedium", "onSurfaceVariant"),
            self._client_id_field, self._client_id_note, steps,
            ft.Row([steps_link, ft.Row([kit.text_button(self.page, "Cancel", self._close_dialog),
                                        self._client_id_connect], spacing=SPACE["sm"], tight=True)],
                   alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=SPACE["sm"], tight=True)
        header = ft.Row([
            kit.text("Spotify", self.page, "labelLarge", "onSurfaceVariant"),
            ft.IconButton(ft.Icons.CLOSE_ROUNDED, icon_color=self._c("onSurfaceVariant"),
                          on_click=self._close_dialog)],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
        self.client_id_dialog = self._show_dialog(
            "Use a different Spotify app", None, [], content=ft.Column([content], tight=True),
            width=480)
        self.client_id_dialog.content.content.controls.insert(0, header)
        try:
            self.page.update()
        except Exception:
            pass

    def _on_client_id_change(self, e=None) -> None:
        raw = self._client_id_field.value if self._client_id_field is not None else ""
        self._client_id_value = user_config.clean_client_id(raw)
        valid = user_config.is_valid_client_id(raw)
        field, note, button = self._client_id_field, self._client_id_note, self._client_id_connect
        if not self._client_id_value:
            note.visible, field.border_color = False, self._c("outline")
        elif valid:
            note.value, note.color, note.visible = "Looks right", self._c("success"), True
            field.border_color = self._c("success")
        else:
            note.value, note.color, note.visible = BAD_CLIENT_ID, self._c("error"), True
            field.border_color = self._c("error")
        button.disabled = not valid
        try:
            self.page.update()
        except Exception:
            pass

    def _on_client_id_connect(self, e=None) -> None:
        if not self.apply_client_id(self._client_id_value):
            return
        self._close_dialog()
        self.connect_spotify()

    # ------------------------------------------------------------ building blocks

    def _section(self, title: str, content: ft.Control) -> ft.Column:
        return ft.Column([
            ft.Container(kit.text(title, self.page, "titleSmall", "primary"),
                         padding=ft.padding.only(left=4)),
            content], spacing=SPACE["sm"], data=f"section:{title}")

    def _divider(self) -> ft.Container:
        return ft.Container(height=1, bgcolor=self._c("outlineVariant"))

    def _link(self, label: str, icon: Optional[str], on_click, danger: bool = False,
              data: Optional[str] = None) -> ft.Container:
        color = self._c("error" if danger else "primary")
        parts: List[ft.Control] = []
        if icon:
            parts.append(ft.Icon(icon, size=18, color=color))
        parts.append(ft.Text(label, style=theme.text_style("labelLarge"), color=color))
        return ft.Container(ft.Row(parts, spacing=8, tight=True), on_click=on_click, data=data,
                            padding=ft.padding.symmetric(vertical=4))

    def _status_row(self, name: Optional[str], premium: bool) -> ft.Row:
        label = ft.Row([
            ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=16, color=self._c("success")),
            ft.Text(spans=[
                ft.TextSpan("Connected as " if name else "Connected",
                            ft.TextStyle(color=self._c("onSurfaceVariant"))),
                ft.TextSpan(name or "", ft.TextStyle(
                    color=self._c("onSurface"), font_family=theme.family_for(700)))],
                style=theme.text_style("bodyMedium")),
        ], spacing=8, tight=True)
        row: List[ft.Control] = [label]
        if premium:
            row.append(kit.chip(self.page, "info", "Premium"))
        return ft.Row(row, spacing=SPACE["sm"], vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _spotify_row(self) -> ft.Control:
        mark = kit.service_mark(self.page, "spotify")
        if not self.spotify_connected():
            return ft.Row([
                mark,
                ft.Column([kit.text("Spotify", self.page, "titleSmall"),
                           kit.text("Not connected", self.page, "bodyMedium", "onSurfaceVariant")],
                          spacing=2, expand=True),
                kit.primary_button(self.page, "Connect Spotify", self.connect_spotify, large=False),
            ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.CENTER,
                data="spotify_row:disconnected")
        info = ft.Column([
            kit.text("Spotify", self.page, "titleSmall"),
            self._status_row(self.spotify_name, self.spotify_premium),
            self._link("Use a different Spotify app…", ft.Icons.SWAP_HORIZ_ROUNDED,
                       self.open_client_id_dialog, data="use_different_app"),
        ], spacing=4, expand=True)
        return ft.Row([
            mark, info,
            kit.text_button(self.page, "Disconnect", lambda e: self._confirm_disconnect(
                "Spotify", self.disconnect_spotify)),
        ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.START,
            data="spotify_row:connected")

    def _on_install_extension(self, e=None) -> None:
        from src.capture import constants as capture_constants
        if capture_constants.EXTENSION_PUBLISHED:
            self._open_url(CHROME_STORE_URL)
            return
        from src.ui.extension_install import open_install_guide
        self.install_guide = open_install_guide(self.page, "chrome")

    def _extension_line(self) -> ft.Control:
        browsers = self.extension_browsers()
        if browsers:
            return ft.Row([ft.Icon(ft.Icons.EXTENSION_OUTLINED, size=18,
                                   color=self._c("onSurfaceVariant")),
                           kit.text("Extension: connected in " + ", ".join(browsers), self.page,
                                    "bodyMedium", "onSurfaceVariant")],
                          spacing=8, tight=True, data="extension:connected")
        install = ft.FilledButton(
            text="Install", height=32, on_click=self._on_install_extension,
            style=ft.ButtonStyle(shape=ft.StadiumBorder(), bgcolor=self._c("onWarningContainer"),
                                 color=self._c("warningContainer"),
                                 text_style=theme.text_style("labelLarge")))
        return ft.Container(
            ft.Row([ft.Icon(ft.Icons.EXTENSION_OFF_OUTLINED, size=18,
                            color=self._c("onWarningContainer")),
                    ft.Text("Extension: not detected", style=theme.text_style("bodyMedium"),
                            color=self._c("onWarningContainer"), expand=True),
                    install], spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=self._c("warningContainer"), border_radius=RADIUS["md"],
            padding=ft.padding.only(left=12, right=8, top=6, bottom=6), data="extension:missing")

    def _youtube_row(self) -> ft.Control:
        mark = kit.service_mark(self.page, "youtube")
        if not self.youtube_connected():
            return ft.Row([
                mark,
                ft.Column([kit.text("YouTube Music", self.page, "titleSmall"),
                           kit.text("Not connected", self.page, "bodyMedium", "onSurfaceVariant"),
                           self._extension_line()], spacing=4, expand=True),
                kit.primary_button(self.page, "Connect YouTube Music", self.reconnect_youtube,
                                   large=False),
            ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.START,
                data="youtube_row:disconnected")
        info = ft.Column([
            kit.text("YouTube Music", self.page, "titleSmall"),
            self._status_row(self.youtube_name, False),
            self._extension_line(),
        ], spacing=6, expand=True)
        return ft.Row([
            mark, info,
            ft.Row([kit.text_button(self.page, "Reconnect", self.reconnect_youtube),
                    kit.text_button(self.page, "Disconnect", lambda e: self._confirm_disconnect(
                        "YouTube Music", self.disconnect_youtube))], spacing=0, tight=True),
        ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.START,
            data="youtube_row:connected")

    def _accounts(self) -> ft.Control:
        return kit.card(self.page, ft.Column([
            self._spotify_row(), self._divider(), self._youtube_row(),
        ], spacing=SPACE["lg"]), data="accounts")

    def _matching(self) -> ft.Control:
        value_text = ft.Text(str(self.threshold), style=theme.text_style("titleSmall"),
                             color=self._c("onPrimaryContainer"))
        badge = ft.Container(value_text, bgcolor=self._c("primaryContainer"),
                             border_radius=RADIUS["md"],
                             padding=ft.padding.symmetric(horizontal=12, vertical=6),
                             data="threshold_value")
        reset = self._link("Reset", None, self.reset_threshold, data="threshold_reset")
        reset.visible = self.threshold != app_config.DEFAULT_MATCH_THRESHOLD

        def moved(e):
            value = int(round(e.control.value))
            value_text.value = str(value)
            reset.visible = value != app_config.DEFAULT_MATCH_THRESHOLD
            self.threshold = value
            try:
                self.page.update()
            except Exception:
                pass

        def released(e):
            self.set_threshold(e.control.value)

        slider = ft.Slider(
            min=user_config.MATCH_THRESHOLD_MIN, max=user_config.MATCH_THRESHOLD_MAX,
            value=self.threshold, on_change=moved, on_change_end=released,
            active_color=self._c("primary"), thumb_color=self._c("primary"),
            inactive_color=self._c("surfaceContainerHighest"), data="threshold_slider")
        self.threshold_slider = slider
        return kit.card(self.page, ft.Column([
            ft.Row([kit.text("How strict should song matching be?", self.page, "titleSmall"),
                    ft.Row([reset, badge], spacing=SPACE["md"], tight=True,
                           vertical_alignment=ft.CrossAxisAlignment.CENTER)],
                   alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
            slider,
            ft.Row([kit.text("Looser", self.page, "labelMedium", "onSurfaceVariant"),
                    kit.text("Stricter", self.page, "labelMedium", "onSurfaceVariant")],
                   alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            kit.text(HELPER_TEXT, self.page, "bodyMedium", "onSurfaceVariant"),
        ], spacing=SPACE["sm"]), data="matching")

    def _switch(self, value: bool, on_change, data: str) -> ft.Switch:
        return theme.switch(self.page, value, on_change, data)

    def _library(self) -> ft.Control:
        switch = self._switch(user_config.get_include_liked_songs(),
                              lambda e: self.set_include_liked_songs(bool(e.control.value)),
                              "liked_songs_switch")
        self.liked_songs_switch = switch
        return kit.card(self.page, ft.Row([
            ft.Column([
                kit.text("Include Liked Songs", self.page, "bodyLarge"),
                kit.text("Songs you’ve liked on Spotify show up as a playlist you can move.",
                         self.page, "bodyMedium", "onSurfaceVariant"),
            ], spacing=2, expand=True),
            switch], alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER), padding=14, data="library")

    def _notifications(self) -> ft.Control:
        enabled = user_config.get_notifications_enabled()
        switch = theme.switch(self.page, enabled, lambda e: self.set_notifications(bool(e.control.value)),
                              "notifications_switch")
        self.notifications_switch = switch
        return kit.card(self.page, ft.Row([
            kit.text("Tell me when a migration finishes or needs me", self.page, "bodyLarge"),
            switch], alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER), padding=14, data="notifications")

    def _appearance(self) -> ft.Control:
        current = user_config.get_appearance()
        segments: List[ft.Control] = []
        for i, (mode, label) in enumerate(APPEARANCE_OPTIONS):
            selected = mode == current
            parts: List[ft.Control] = []
            if selected:
                parts.append(ft.Icon(ft.Icons.CHECK_ROUNDED, size=16,
                                     color=self._c("onSecondaryContainer")))
            parts.append(ft.Text(label, style=theme.text_style("labelLarge"),
                                 color=self._c("onSecondaryContainer" if selected else "onSurface")))
            segments.append(ft.Container(
                ft.Row(parts, spacing=6, alignment=ft.MainAxisAlignment.CENTER),
                expand=1, height=40, alignment=ft.alignment.center,
                bgcolor=self._c("secondaryContainer") if selected else None,
                border=ft.border.only(left=ft.BorderSide(1, self._c("outline"))) if i else None,
                on_click=lambda e, m=mode: self.set_appearance(m), data=f"appearance:{mode}"))
        return ft.Container(ft.Row(segments, spacing=0), height=40,
                            border=ft.border.all(1, self._c("outline")),
                            border_radius=RADIUS["full"], clip_behavior=ft.ClipBehavior.HARD_EDGE,
                            data="appearance")

    def _storage(self) -> ft.Control:
        top = ft.Row([
            ft.Icon(ft.Icons.STORAGE_ROUNDED, size=22, color=self._c("onSurfaceVariant")),
            ft.Column([kit.text(self.storage_text(), self.page, "bodyLarge"),
                       kit.text("Clearing the cache keeps your migration history.", self.page,
                                "labelMedium", "onSurfaceVariant")], spacing=2, expand=True),
            kit.outlined_button(self.page, "Clear cache", self.clear_cache),
        ], spacing=SPACE["lg"], vertical_alignment=ft.CrossAxisAlignment.CENTER)
        return kit.card(self.page, ft.Column([
            top, self._divider(),
            self._link("Delete everything and start over", ft.Icons.DELETE_FOREVER_OUTLINED,
                       self._delete_step_one, danger=True, data="delete_everything"),
        ], spacing=SPACE["md"]), data="storage")

    def _about(self) -> ft.Control:
        muted = lambda value, role="bodyMedium": kit.text(value, self.page, role, "onSurfaceVariant")  # noqa: E731
        links = ft.Row([
            self._link("GitHub", ft.Icons.CODE_ROUNDED,
                       lambda e: self._open_url(app_config.REPO_URL), data="about:repo"),
            self._link("Install guide", ft.Icons.MENU_BOOK_OUTLINED,
                       lambda e: self._open_url(app_config.GUIDE_URL), data="about:guide"),
            self._link("Report a problem", ft.Icons.BUG_REPORT_OUTLINED,
                       lambda e: self._open_url(app_config.ISSUES_URL), data="about:issues"),
        ], spacing=SPACE["xl"], wrap=True, run_spacing=SPACE["xs"])
        contact = ft.Row([
            ft.Icon(ft.Icons.MAIL_OUTLINE_ROUNDED, size=18, color=self._c("onSurfaceVariant")),
            ft.Text(app_config.CONTACT_EMAIL, style=theme.text_style("bodyMedium"),
                    color=self._c("onSurfaceVariant"), selectable=True, data="about:email"),
        ], spacing=8, tight=True)
        return kit.card(self.page, ft.Column([
            ft.Row([kit.app_icon(40),
                    ft.Column([kit.text(app_config.APP_NAME, self.page, "titleSmall"),
                               ft.Text(f"Version {app_config.APP_VERSION}",
                                       style=theme.text_style("mono", size=12),
                                       color=self._c("onSurfaceVariant"))], spacing=2)],
                   spacing=SPACE["md"]),
            kit.text(app_config.APP_TAGLINE, self.page, "bodyMedium"),
            kit.text(PRIVACY_LINE, self.page, "bodyMedium", "onSurfaceVariant"),
            links,
            contact,
            self._divider(),
            muted(DISCLAIMER, "labelMedium"),
            muted(f"{app_config.LICENSE_NAME} License", "labelMedium"),
            self._link("Open log folder", ft.Icons.FOLDER_OPEN_ROUNDED, self.open_log_folder,
                       data="open_log_folder"),
        ], spacing=SPACE["md"]), data="about")

    def _header(self) -> ft.Control:
        return ft.Container(
            ft.Row([ft.IconButton(ft.Icons.ARROW_BACK_ROUNDED, icon_color=self._c("onSurface"),
                                  on_click=self._on_back, tooltip="Back", data="back"),
                    ft.Text("Settings", style=theme.text_style("titleLarge"),
                            color=self._c("onSurface"))],
                   spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=kit.HEADER_HEIGHT, padding=ft.padding.only(left=12, right=20),
            bgcolor=self._c("surface"),
            border=ft.border.only(bottom=ft.BorderSide(1, self._c("outlineVariant"))),
            data="header")

    # ------------------------------------------------------------ build

    def build(self) -> ft.Control:
        sections = [
            self._section("Accounts", self._accounts()),
            self._section("Library", self._library()),
            self._section("Matching", self._matching()),
            self._section("Notifications", self._notifications()),
            self._section("Appearance", self._appearance()),
            self._section("Storage", self._storage()),
            self._section("About", self._about()),
        ]
        body = kit.body(self.page, sections)
        self._scroll_column = body.content          # the AUTO-scroll column kit.body makes
        self._scroll_column.on_scroll = self._on_body_scroll
        self._scroll_column.scroll_interval = 50
        return ft.Column([self._header(), body], spacing=0, expand=True)
