"""S1 Connect: log in to Spotify and YouTube Music.

The look follows docs/design (S1 Connect). The login behaviour is unchanged from
the version that survived real-machine testing: background Spotify login with
Cancel, the Client ID saved only after a successful login, the Premium gate, the
silent session restore and the YouTube Music capture-hub flow.
"""

import flet as ft
import logging
import threading
import webbrowser
from typing import Optional, Tuple

from src.ui import kit, theme
from src.ui.base_screen import BaseScreen
from src.auth.token_manager import TokenManager
from src.auth.spotify_auth import (REDIRECT_PORT, REDIRECT_URI, SpotifyLoginCancelled,
                                   SpotifyLoginTimeout)
from src.utils import user_config
from config import app_config
from src.capture import constants as capture_constants
from src.capture.constants import CHROME_WEB_STORE_ID, EDGE_ADDONS_ID


logger = logging.getLogger(__name__)


def _start_thread(fn) -> threading.Thread:
    """Run slow work (the browser login) off the UI thread."""
    thread = threading.Thread(target=fn, daemon=True, name="spotify-login")
    thread.start()
    return thread


# Indirection so tests can run background work inline (tests/conftest.py).
run_in_background = _start_thread

# Straight to "Create app" (UX_FLOW A1); the audit found the bare dashboard
# left the user hunting for the button.
DASHBOARD_URL = "https://developer.spotify.com/dashboard/create"

PREMIUM_REQUIRED_MESSAGE = (
    "Spotify Premium is required for now. Free support is coming in a future update."
)

# Plain-language Spotify connect problems (docs/UX_FLOW.md section 7, E1-E6, E18).
# kind -> (message, [remedy button ids])
SPOTIFY_ERRORS = {
    "premium": (
        "This Spotify account is on the Free plan. Spotify only lets Premium accounts "
        "use personal apps. " + PREMIUM_REQUIRED_MESSAGE,
        ["different_account"],
    ),
    "redirect": (
        "Spotify didn't accept the redirect address. In your app's Settings it must be "
        "exactly " + REDIRECT_URI + ".",
        ["copy_address", "open_dashboard", "try_again"],
    ),
    "auth_rejected": (
        "Spotify didn't accept the login. Check that the Client ID is right and that "
        "the Redirect URI in your app's Settings is exactly " + REDIRECT_URI,
        ["fix_client_id", "copy_address", "open_dashboard", "try_again"],
    ),
    "invalid_client": (
        "Spotify doesn't recognise that Client ID. Check you copied the whole code "
        "from your app's Settings page.",
        ["fix_client_id"],
    ),
    "not_allowed": (
        "Spotify says this account isn't allowed to use the app yet. Add this "
        "account's email on your app's User Management page.",
        ["open_user_management", "try_again"],
    ),
    "timed_out": (
        "Spotify didn't finish the login. If Spotify showed an error page, the "
        "Client ID is probably wrong. Check it and try again.",
        ["fix_client_id", "try_again"],
    ),
    "cancelled": (
        "Spotify login was cancelled. Click Connect to try again.",
        ["try_again"],
    ),
    "port_busy": (
        f"Another program on this computer is using the address the Spotify login "
        f"needs (port {REDIRECT_PORT}). Close other apps and try again; "
        f"restarting the computer also clears it.",
        ["try_again"],
    ),
    "network": (
        "Can't reach the internet right now. We'll keep trying, and nothing is lost.",
        ["try_again"],
    ),
    "generic": (
        "Something went wrong while connecting to Spotify. Please try again.",
        ["try_again"],
    ),
}

CLIENT_ID_INVALID_HELP = (
    "That doesn't look like a Client ID. It should be exactly 32 letters and "
    "numbers. Make sure you copied Client ID, not the app name or the secret."
)


# YouTube Music extension install links (ids are PLACEHOLDERS until the stores
# list the extension; see src/capture/constants.py).
CHROME_STORE_URL = "https://chromewebstore.google.com/detail/" + CHROME_WEB_STORE_ID
EDGE_STORE_URL = "https://microsoftedge.microsoft.com/addons/detail/" + EDGE_ADDONS_ID
YOUTUBE_MUSIC_URL = "https://music.youtube.com"
EXTENSION_WAIT_SECONDS = 120  # then "Still waiting for the extension..."
EXTENSION_WAIT_SECONDS_BY_HAND = 300  # Load unpacked, until the store listing exists
SPOTIFY_APP_NAME_HINT = app_config.APP_NAME

# Plain-language YouTube Music connect problems (docs/UX_FLOW.md section 7, E7-E10).
# code (CaptureResult.code, plus "no_helper") -> (message, [remedy ids])
YOUTUBE_ERRORS = {
    "no_extension": (
        "YouTube Music doesn't offer a login for apps like this one, so we use a small "
        "browser extension to borrow the login you already have. It only reads your "
        "YouTube Music sign-in (nothing else) and sends it straight to this "
        "app on your computer.",
        ["add_chrome", "add_edge", "add_brave", "check_again"],
    ),
    "signed_out": (
        "You're not signed in to YouTube Music in your browser. "
        "Sign in there, then click Connect.",
        ["open_youtube", "try_again_yt"],
    ),
    "rejected": (
        "YouTube Music didn't accept the sign-in from your browser. "
        "Make sure you're signed in there, then try again.",
        ["open_youtube", "try_again_yt"],
    ),
    "network": (
        "We couldn't reach YouTube Music. Check your internet connection and try again.",
        ["try_again_yt"],
    ),
    "rate_limited": (
        "YouTube Music asked us to slow down. Wait a minute, then try again.",
        ["try_again_yt"],
    ),
    "timeout": (
        "The extension can't reach this app. Restarting the app usually fixes it.",
        ["try_again_yt"],
    ),
    "no_helper": (
        "The connection helper isn't running. Please restart the app and try again.",
        [],
    ),
}


def classify_spotify_error(exc: BaseException) -> str:
    """Map a connect/test failure to a key of ``SPOTIFY_ERRORS`` (no jargon leaks out)."""
    parts = []
    chain = []
    cur: Optional[BaseException] = exc
    while cur is not None and len(parts) < 4:
        parts.append(str(cur).lower())
        chain.append(cur)
        cur = cur.__cause__
    text = " ".join(parts)

    if any(isinstance(c, SpotifyLoginTimeout) for c in chain):
        return "timed_out"
    if any(isinstance(c, SpotifyLoginCancelled) for c in chain):
        return "cancelled"

    if "invalid redirect" in text:
        return "redirect"
    # Must run before the network check: Windows reports a busy port as "Only one
    # usage of each socket address (protocol/network address/port)".
    if any(w in text for w in ("address already in use", "only one usage of each socket",
                               "winerror 10048", "errno 98", "errno 48")):
        return "port_busy"
    if "invalid_client" in text or "invalid client" in text:
        return "invalid_client"
    if "not registered" in text or "user management" in text:
        return "not_allowed"
    if any(w in text for w in ("denied", "cancel", "timed out", "timeout")):
        return "cancelled"
    if any(w in text for w in ("connection", "network", "name resolution", "max retries", "unreachable")):
        return "network"
    if "spotify authentication failed" in text:
        return "auth_rejected"
    if getattr(exc, "http_status", None) == 403:
        return "not_allowed"
    return "generic"


def is_premium(product: Optional[str]) -> bool:
    """Spotify reports ``premium`` (or ``premium_*``) for paying accounts."""
    return isinstance(product, str) and product.lower().startswith("premium")


class WelcomeScreen(BaseScreen):
    """S1 Connect: two service cards, a footer button to move on.

    Cards (Spotify, YouTube Music) are each a pure view of a few state fields
    (authenticated / connecting / error kind), re-rendered by ``_render_spotify``
    and ``_render_youtube``. "Choose what to move" is enabled only when both are
    connected.

    Attributes kept for the login logic and its tests:
        spotify_authenticated / youtube_authenticated, spotify_client /
        youtube_client, token_manager, spotify_error_kind / youtube_error_kind,
        spotify_connecting, wizard_step / wizard_dialog / client_id_field.
    """

    FULL_SCREEN = True

    def __init__(self, page: ft.Page, app_state: dict):
        super().__init__(page, app_state)

        # Authentication state
        self.spotify_authenticated = False
        self.youtube_authenticated = False

        # Client references
        self.spotify_client = None
        self.youtube_client = None
        self.token_manager: Optional[TokenManager] = None
        self._token_manager_client_id: Optional[str] = None
        self.spotify_name: Optional[str] = None
        self.spotify_product: Optional[str] = None
        self.spotify_error_kind: Optional[str] = None
        # Browser login in flight: cancellable, and the Client ID being tried is
        # only saved once it has actually worked.
        self.spotify_connecting: bool = False
        self._spotify_cancel = threading.Event()
        self._pending_client_id: Optional[str] = None
        self._last_attempted_client_id: Optional[str] = None

        # Wizard state (Option A: A0 why, A1 create app, A2 paste ID, A3 log in)
        self.wizard_step: Optional[str] = None
        self.wizard_dialog: Optional[ft.AlertDialog] = None
        self.client_id_field: Optional[ft.TextField] = None
        self.client_id_valid: bool = False
        self.client_id_helper: Optional[ft.Text] = None
        self.wizard_connect_button: Optional[ft.Control] = None
        self._client_id_prefilled: bool = False
        self._copied_app_name: bool = False
        self._resume_checked: bool = False
        # What the wizard last put on the clipboard ("redirect" | "app_name"):
        # only that one shows "Copied" (both used to stay lit).
        self._clipboard: Optional[str] = None

        # YouTube Music connect state (extension bridge)
        self.youtube_name: Optional[str] = None
        self.youtube_connecting: bool = False
        self.youtube_error_kind: Optional[str] = None
        self._yt_unsubscribe = None
        self._yt_cancelled: bool = False
        self._yt_ext_waiting: bool = False
        self._yt_ext_timed_out: bool = False
        self._yt_ext_timer: Optional[threading.Timer] = None

        # UI references (set in build())
        self.spotify_status_text: Optional[ft.Text] = None
        self.spotify_button: Optional[ft.FilledButton] = None
        self.spotify_error_text: Optional[ft.Text] = None
        self.spotify_error_row: Optional[ft.Row] = None
        self.youtube_status_text: Optional[ft.Text] = None
        self.youtube_button: Optional[ft.FilledButton] = None
        self.youtube_error_text: Optional[ft.Text] = None
        self.youtube_error_row: Optional[ft.Row] = None
        self.continue_button: Optional[ft.FilledButton] = None

        logger.debug("WelcomeScreen initialized")

    # ------------------------------------------------------------------
    # Small styling helpers (kit/theme only; no literal colours)
    # ------------------------------------------------------------------

    def _c(self, role: str) -> str:
        return theme.role_color(self.page, role)

    def _t(self, value: str, role: str = "bodyMedium", color: str = "onSurface", **kw) -> ft.Text:
        return kit.text(value, self.page, role, color, **kw)

    def _rich(self, parts, role: str = "bodyMedium", color: str = "onSurfaceVariant",
              strong: str = "onSurface") -> ft.Text:
        """Text with bold runs. ``parts`` = [str | (str, True)]."""
        spans = []
        for part in parts:
            if isinstance(part, tuple):
                spans.append(ft.TextSpan(part[0], theme.text_style(
                    "titleSmall" if role == "bodyMedium" else "titleMedium", color=self._c(strong))))
            else:
                spans.append(ft.TextSpan(part))
        return ft.Text(spans=spans, style=theme.text_style(role), color=self._c(color))

    def _spinner(self, size: int = 16, stroke: float = 2) -> ft.ProgressRing:
        return ft.ProgressRing(width=size, height=size, stroke_width=stroke, color=self._c("accent"))

    def _style(self, kind: str, pad: int = 20) -> ft.ButtonStyle:
        """Pill button looks from the design: primary / tonal / text / outlined / danger."""
        disabled_bg = {ft.ControlState.DISABLED: self._c("disabledContainer")}
        fg_disabled = {ft.ControlState.DISABLED: self._c("onDisabled")}
        base = dict(shape=ft.StadiumBorder(), elevation=0,
                    padding=ft.padding.symmetric(horizontal=pad),
                    text_style=theme.text_style("labelLarge"))
        if kind == "primary":
            bg, fg = self._c("primary"), self._c("onPrimary")
        elif kind == "tonal":
            bg, fg = self._c("secondaryContainer"), self._c("onSecondaryContainer")
        elif kind == "danger":
            bg, fg = self._c("error"), self._c("onError")
        else:  # text / outlined
            bg, fg = ft.Colors.TRANSPARENT, self._c("primary")
            if kind == "outlined":
                base["side"] = ft.BorderSide(1, self._c("outline"))
        return ft.ButtonStyle(
            bgcolor={ft.ControlState.DEFAULT: bg, **disabled_bg},
            color={ft.ControlState.DEFAULT: fg, **fg_disabled},
            **base)

    def _button(self, kind: str, label: str, on_click=None, disabled: bool = False,
                icon=None) -> ft.FilledButton:
        pad = {"text": 12, "primary": 24}.get(kind, 20)
        btn = ft.FilledButton(text=label, on_click=on_click, disabled=disabled, icon=icon,
                              height=40, style=self._style(kind, pad))
        btn.primary = kind == "primary"
        return btn

    def _restyle(self, btn: ft.FilledButton, kind: str) -> None:
        btn.style = self._style(kind, {"text": 12}.get(kind, 20))
        btn.primary = kind == "primary"

    def _safe_update(self) -> None:
        """page.update() that tolerates a page that is not mounted yet."""
        try:
            self.page.update()
        except AssertionError:
            logger.debug("UI not ready for update, skipping")

    # ------------------------------------------------------------------
    # Token manager
    # ------------------------------------------------------------------

    def _initialize_token_manager(self) -> bool:
        """Create the TokenManager from the saved Spotify Client ID.

        Only the Spotify Client ID is needed. No Google/YouTube credentials are
        required (YouTube Music uses captured browser sign-in, not OAuth).

        Returns:
            bool: True if a TokenManager is ready. False when no Client ID is
            saved yet (the caller opens the setup wizard) or setup failed.
        """
        client_id = self._pending_client_id or user_config.get_spotify_client_id()
        if not client_id:
            return False

        if self.token_manager is not None and self._token_manager_client_id == client_id:
            return True

        try:
            self.token_manager = TokenManager(spotify_client_id=client_id)
            self._token_manager_client_id = client_id
            logger.info("TokenManager initialized successfully")
            return True
        except Exception as e:
            logger.error(f"Failed to initialize TokenManager: {e}")
            self.show_error(
                "We couldn't prepare the sign-in on this computer. "
                "Please restart the app and try again.",
                title="Something went wrong"
            )
            return False

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def build(self) -> ft.Control:
        """Header + stepper, the two cards, and the footer button."""
        self._restore_from_app_state()

        title = ft.Column([
            self._t("Connect your two accounts", "headlineMedium"),
            self._t("Spotify is where your music is now. YouTube Music is where it's going. "
                    "Nothing leaves this computer.", "bodyLarge", "onSurfaceVariant"),
        ], spacing=theme.SPACE["sm"])

        spotify_card = self._build_spotify_card()
        youtube_card = self._build_youtube_card()

        self.continue_button = kit.primary_button(
            self.page, "Choose what to move →", on_click=self.on_continue_click, disabled=True)

        self._render_spotify(update=False)
        self._render_youtube(update=False)
        self._update_continue_button()

        return kit.screen(
            self.page,
            kit.body(self.page, [title, spotify_card, youtube_card], spacing=theme.SPACE["lg"]),
            step=0,
            footer_bar=kit.footer(self.page, [self.continue_button]),
            on_settings=self._on_settings_click,
        )

    def _service_header(self, service: str, title: ft.Text, status_row: ft.Row,
                        error_line: ft.Row, button: ft.Control) -> ft.Row:
        return ft.Row(
            [kit.service_mark(self.page, service),
             ft.Column([title, status_row, error_line], spacing=2, expand=True),
             button],
            spacing=theme.SPACE["lg"],
            vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _build_spotify_card(self) -> ft.Container:
        self.spotify_status_text = self._t("Not connected", "bodyMedium", "onSurfaceVariant")
        self._sp_status_icon = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=18, visible=False)
        self._sp_spinner = self._spinner()
        self._sp_spinner.visible = False
        self._sp_pill = ft.Container(
            self._t("Premium", "labelMedium", "onSecondaryContainer"),
            bgcolor=self._c("secondaryContainer"), border_radius=theme.RADIUS["full"],
            padding=ft.padding.symmetric(horizontal=10, vertical=2), visible=False)
        self._sp_status_row = ft.Row(
            [self._sp_status_icon, self._sp_spinner, self.spotify_status_text, self._sp_pill],
            spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

        self.spotify_error_text = self._t("", "bodyMedium", "onSurface", visible=False, expand=True)
        self._sp_error_icon = ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=18, visible=False)
        self._sp_error_line = ft.Row([self._sp_error_icon, self.spotify_error_text], spacing=8,
                                     vertical_alignment=ft.CrossAxisAlignment.START, visible=False)
        self.spotify_error_row = ft.Row([], wrap=True, spacing=8, visible=False,
                                        alignment=ft.MainAxisAlignment.END)

        self.spotify_button = self._button("primary", "Connect Spotify", self.on_spotify_connect_click)
        header = self._service_header("spotify", self._t("Spotify", "titleMedium"),
                                      self._sp_status_row, self._sp_error_line, self.spotify_button)
        return kit.card(self.page, ft.Column([header, self.spotify_error_row], spacing=16),
                        data="card:spotify")

    def _build_youtube_card(self) -> ft.Container:
        self._yt_title = self._t("YouTube Music", "titleMedium")
        self.youtube_status_text = self._t("Not connected", "bodyMedium", "onSurfaceVariant")
        self._yt_status_icon = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=18, visible=False)
        self._yt_spinner = self._spinner()
        self._yt_spinner.visible = False
        self._yt_status_row = ft.Row(
            [self._yt_status_icon, self._yt_spinner, self.youtube_status_text],
            spacing=8, vertical_alignment=ft.CrossAxisAlignment.START)

        self.youtube_error_text = self._t("", "bodyMedium", "onSurface", visible=False, expand=True)
        self._yt_error_icon = ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=18, visible=False)
        self._yt_error_line = ft.Row([self._yt_error_icon, self.youtube_error_text], spacing=8,
                                     vertical_alignment=ft.CrossAxisAlignment.START, visible=False)
        self.youtube_error_row = ft.Row([], wrap=True, spacing=8, visible=False)

        self._yt_waiting_box = ft.Container(
            ft.Row([self._spinner(),
                    (self._rich(["Click ", ("Add", True), " in the store, then come back here. "
                                 "We'll notice automatically."], color="onSurface")
                     if capture_constants.EXTENSION_PUBLISHED else
                     self._rich(["Follow the steps to add it to your browser. "
                                 "We'll notice automatically."], color="onSurface"))],
                   spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=self._c("surfaceContainerHigh"), border_radius=theme.RADIUS["md"],
            padding=ft.padding.symmetric(horizontal=14, vertical=12), visible=False)
        self._yt_timeout_box = ft.Container(
            ft.Row([ft.Icon(ft.Icons.HOURGLASS_EMPTY_ROUNDED, size=20, color=self._c("onSurfaceVariant")),
                    self._t("Still waiting for the extension…", "bodyMedium", "onSurface")],
                   spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            bgcolor=self._c("surfaceContainerHigh"), border_radius=theme.RADIUS["md"],
            padding=ft.padding.symmetric(horizontal=14, vertical=12), visible=False)

        self.youtube_button = self._button("tonal", "Connect YouTube Music", self.on_youtube_connect_click)
        # The error line sits beside the logo for errors, but full width below the
        # header for the first-run explanation (as in the design); see _render_youtube.
        self._yt_slot_inline = ft.Container(self._yt_error_line)
        self._yt_slot_below = ft.Container()
        header = self._service_header("youtube_music", self._yt_title, self._yt_status_row,
                                      self._yt_slot_inline, self.youtube_button)
        return kit.card(self.page, ft.Column(
            [header, self._yt_slot_below, self.youtube_error_row, self._yt_waiting_box,
             self._yt_timeout_box], spacing=16),
            data="card:youtube")

    # ------------------------------------------------------------------
    # Rendering: cards are a function of state
    # ------------------------------------------------------------------

    def _render_spotify(self, update: bool = True) -> None:
        if self.spotify_status_text is None:
            return
        connected, connecting = self.spotify_authenticated, self.spotify_connecting
        kind = None if (connected or connecting) else self.spotify_error_kind
        cancelled = kind == "cancelled"
        has_error = kind is not None

        # status line (hidden while an error/cancel message replaces it)
        self._sp_status_row.visible = not has_error
        self._sp_spinner.visible = connecting
        self._sp_status_icon.visible = connected
        self._sp_status_icon.color = self._c("success")
        self._sp_pill.visible = connected and is_premium(self.spotify_product)
        if connecting:
            self.spotify_status_text.value = "Waiting for you in your browser…"
        elif connected:
            self.spotify_status_text.value = (
                f"Connected as {self.spotify_name}" if self.spotify_name else "Connected")
        else:
            self.spotify_status_text.value = "Not connected"
        self.spotify_status_text.color = self._c("onSurfaceVariant")

        # error / cancelled line
        self._sp_error_line.visible = has_error
        self.spotify_error_text.visible = has_error
        self._sp_error_icon.visible = has_error
        self._sp_error_icon.name = ft.Icons.INFO_OUTLINE_ROUNDED if cancelled else ft.Icons.ERROR_OUTLINE_ROUNDED
        self._sp_error_icon.color = self._c("onSurfaceVariant" if cancelled else "error")
        self.spotify_error_text.color = self._c("onSurfaceVariant" if cancelled else "onSurface")
        self.spotify_error_row.visible = has_error and not cancelled

        # the card's button
        if connecting:
            self.spotify_button.text = "Cancel"
            self._restyle(self.spotify_button, "text")
        elif connected:
            self.spotify_button.text = "Disconnect"
            self._restyle(self.spotify_button, "text")
        else:
            self.spotify_button.text = "Connect Spotify"
            self._restyle(self.spotify_button, "primary")
        self.spotify_button.visible = not (has_error and not cancelled)
        self._refresh_youtube_button_kind()
        if update:
            self._safe_update()

    def _refresh_youtube_button_kind(self) -> None:
        """The filled button always sits on the next thing to do."""
        if self.youtube_button is None or self.youtube_authenticated or self.youtube_connecting:
            return
        self._restyle(self.youtube_button, "primary" if self.spotify_authenticated else "tonal")

    def _render_youtube(self, update: bool = True) -> None:
        if self.youtube_status_text is None:
            return
        connected, connecting = self.youtube_authenticated, self.youtube_connecting
        kind = None if (connected or connecting) else self.youtube_error_kind
        first_run = kind == "no_extension"
        has_error = kind is not None

        self._yt_title.value = ("YouTube Music: one-time setup (1 minute)" if first_run
                                else "YouTube Music")
        self._yt_status_row.visible = not has_error
        self._yt_spinner.visible = connecting
        self._yt_status_icon.visible = connected
        self._yt_status_icon.color = self._c("success")
        if connecting:
            self.youtube_status_text.value = (
                "Waiting for you in your browser… If you're already signed in to "
                "YouTube Music, this takes a second.")
        elif connected:
            self.youtube_status_text.value = (
                f"Connected as {self.youtube_name}" if self.youtube_name else "Connected")
        else:
            self.youtube_status_text.value = "Not connected"
        self.youtube_status_text.color = self._c("onSurfaceVariant")
        self.youtube_status_text.expand = True

        self._yt_error_line.visible = has_error
        self._yt_slot_inline.content = None if first_run else self._yt_error_line
        self._yt_slot_below.content = self._yt_error_line if first_run else None
        self._yt_slot_below.visible = first_run
        self.youtube_error_text.visible = has_error
        self._yt_error_icon.visible = has_error and not first_run
        self._yt_error_icon.color = self._c("error")
        self.youtube_error_text.color = self._c("onSurfaceVariant" if first_run else "onSurface")
        self.youtube_error_row.visible = has_error
        self.youtube_error_row.alignment = (ft.MainAxisAlignment.START if first_run
                                            else ft.MainAxisAlignment.END)
        timed_out = first_run and self._yt_ext_timed_out
        self._yt_waiting_box.visible = first_run and self._yt_ext_waiting and not timed_out
        self._yt_timeout_box.visible = timed_out
        for ctl in self.youtube_error_row.controls:
            if getattr(ctl, "data", None) == "check_again":
                ctl.visible = timed_out

        if connecting:
            self.youtube_button.text = "Cancel"
            self._restyle(self.youtube_button, "text")
        elif connected:
            self.youtube_button.text = "Disconnect"
            self._restyle(self.youtube_button, "text")
        else:
            self.youtube_button.text = "Connect YouTube Music"
            self._restyle(self.youtube_button, "primary" if self.spotify_authenticated else "tonal")
        self.youtube_button.visible = not has_error
        if update:
            self._safe_update()

    def _update_card_state(
        self, is_spotify: bool, authenticated: bool, name: Optional[str] = None
    ) -> None:
        """Re-render one card for the given connection state.

        Args:
            is_spotify: Spotify (True) or YouTube Music (False).
            authenticated: whether the service is connected.
            name: account name to show ("Connected as <name>").
        """
        if is_spotify:
            self.spotify_authenticated = authenticated
            self.spotify_name = name if authenticated else None
            if authenticated:
                self.spotify_error_kind = None
                self._apply_spotify_error_controls(None)
            self._render_spotify(update=False)
            if self.youtube_status_text is not None:
                self._render_youtube(update=False)
        else:
            self.youtube_authenticated = authenticated
            self.youtube_name = name if authenticated else None
            self._render_youtube(update=False)
            self._render_spotify(update=False)
        self._update_continue_button()
        self._safe_update()

    def _update_continue_button(self) -> None:
        """'Choose what to move' is enabled only when both cards are connected."""
        if self.continue_button is not None:
            self.continue_button.disabled = not (self.spotify_authenticated and self.youtube_authenticated)

    def _restore_from_app_state(self) -> None:
        """Back from S2 builds a fresh screen: show what was already connected."""
        st = self.app_state
        if st.get('spotify_client') is not None and not self.spotify_authenticated:
            self.spotify_client = st['spotify_client']
            self.spotify_authenticated = True
            self.spotify_name = st.get('spotify_name')
            self.spotify_product = st.get('spotify_product')
        if st.get('youtube_client') is not None and not self.youtube_authenticated:
            self.youtube_client = st['youtube_client']
            self.youtube_authenticated = True
            self.youtube_name = st.get('youtube_name')
        if self.token_manager is None and st.get('token_manager') is not None:
            self.token_manager = st['token_manager']

    # ------------------------------------------------------------------
    # Settings / continue
    # ------------------------------------------------------------------

    def _on_settings_click(self, e=None) -> None:
        from src.ui.screens.settings_screen import SettingsScreen
        SettingsScreen.open_from(self)

    def on_continue_click(self, e) -> None:
        """Navigate to playlist selection once both services are connected."""
        if not (self.spotify_authenticated and self.youtube_authenticated):
            self.show_error(
                "Please connect both Spotify and YouTube Music to continue.",
                title="Authentication Required"
            )
            return

        self.app_state['spotify_client'] = self.spotify_client
        self.app_state['youtube_client'] = self.youtube_client
        self.app_state['token_manager'] = self.token_manager

        # Work interrupted last time (the app quit or crashed mid-run) picks up
        # where it left off, visibly: Move in its "Welcome back" state, with
        # Pause and Stop, instead of resuming unseen when the next run starts.
        interrupted = self._interrupted_job_ids()
        if interrupted:
            logger.info(f"Resuming {len(interrupted)} interrupted migration(s)")
            self.app_state['resume_job_ids'] = interrupted
            from src.ui.screens.migration_progress_screen import MigrationProgressScreen
            self.navigate_to(MigrationProgressScreen)
            return

        logger.info("Both services authenticated, proceeding to playlist selection")

        from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
        self.navigate_to(PlaylistSelectionScreen, show_back=True, progress_text="Step 2 of 5")

    # ------------------------------------------------------------------
    # Spotify: error panel
    # ------------------------------------------------------------------

    _SPOTIFY_REMEDIES = {
        "try_again": "Try again",
        "different_account": "Try a different account",
        "fix_client_id": "Fix Client ID",
        "copy_address": "Copy address",
        "open_dashboard": "Open my app settings",
        "open_user_management": "Open User Management",
    }

    def _spotify_remedy_handler(self, key: str):
        return {
            "try_again": self._on_try_again,
            "different_account": self._on_try_again,
            "fix_client_id": self._on_fix_client_id,
            "copy_address": self._on_copy_redirect,
            "open_dashboard": self._on_open_dashboard,
            "open_user_management": self._on_open_dashboard,
        }[key]

    def _remedy_button(self, key: str, filled: bool = False) -> ft.Control:
        return self._button("primary" if filled else "outlined", self._SPOTIFY_REMEDIES[key],
                            self._spotify_remedy_handler(key))

    def _apply_spotify_error_controls(self, kind: Optional[str]) -> None:
        if self.spotify_error_text is None:
            return
        if kind is None:
            self.spotify_error_text.value = ""
            self.spotify_error_row.controls = []
        else:
            message, remedies = SPOTIFY_ERRORS[kind]
            self.spotify_error_text.value = message
            # last (the thing to do next) is filled, the others outlined
            self.spotify_error_row.controls = [
                self._remedy_button(k, filled=(i == len(remedies) - 1))
                for i, k in enumerate(remedies)]

    def _set_spotify_error(self, kind: Optional[str]) -> None:
        """Show (or clear, with None) a plain-language Spotify problem on the card."""
        self.spotify_error_kind = kind
        self._apply_spotify_error_controls(kind)
        self._render_spotify(update=False)
        self._safe_update()

    def _on_try_again(self, e=None) -> None:
        previous = self.spotify_error_kind
        self._set_spotify_error(None)
        # A first-time Client ID is only saved after a login succeeds, so after
        # a timeout nothing is saved yet and Try again restarted the whole
        # wizard. Retry the ID just entered instead: a timeout usually means
        # the consent page wasn't approved in time, not a wrong ID.
        if not user_config.get_spotify_client_id() and self._last_attempted_client_id \
                and previous != "invalid_client":
            self._pending_client_id = self._last_attempted_client_id
            self._authenticate_spotify()
            return
        self._start_spotify_connect()

    def _on_fix_client_id(self, e=None) -> None:
        self._set_spotify_error(None)
        self._open_wizard("A2")

    def _on_copy_redirect(self, e=None) -> None:
        try:
            self.page.set_clipboard(REDIRECT_URI)
        except Exception as ex:  # clipboard is a convenience only
            logger.debug(f"Clipboard unavailable: {ex}")
        changed = self._clipboard != "redirect"
        self._clipboard = "redirect"
        self._copied_app_name = False
        if changed and e is not None and getattr(self, 'wizard_step', None) == "A1":
            self._wizard_go("A1", fresh=False)

    def _on_open_dashboard(self, e=None) -> None:
        self._open_url(DASHBOARD_URL)

    @staticmethod
    def _open_url(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as ex:
            logger.debug(f"Could not open browser: {ex}")

    def on_spotify_connect_click(self, e) -> None:
        """Connect / Cancel (while waiting) / Disconnect."""
        if self.spotify_connecting:
            self.cancel_spotify_login()
        elif self.spotify_authenticated:
            self._handle_disconnect(is_spotify=True)
        else:
            self._start_spotify_connect()

    def cancel_spotify_login(self, e=None) -> None:
        """Abandon a pending browser login (wizard A3 or the card's Cancel)."""
        self._spotify_cancel.set()

    def _start_spotify_connect(self) -> None:
        """One click if a Client ID is saved; otherwise run the setup wizard."""
        if user_config.get_spotify_client_id():
            self._authenticate_spotify()
        else:
            self._open_wizard("A0")

    def on_youtube_connect_click(self, e) -> None:
        """Connect / Cancel (while waiting) / Disconnect."""
        if self.youtube_connecting:
            self._cancel_youtube_connect()
        elif self.youtube_authenticated:
            self._handle_disconnect(is_spotify=False)
        else:
            self._handle_connect(is_spotify=False)

    def _handle_connect(self, is_spotify: bool) -> None:
        if is_spotify:
            self._start_spotify_connect()
            return
        self._start_youtube_connect()

    def _resume_interrupted_if_ready(self) -> None:
        """Once both accounts are connected, pick up work an earlier session
        left unfinished, without waiting for a click (after a hard kill the
        'Welcome back' screen only came after pressing Choose). Checked once
        per screen, so Back from Choose never bounces the user away."""
        if self._resume_checked or not (self.spotify_authenticated and self.youtube_authenticated):
            return
        self._resume_checked = True
        if self._interrupted_job_ids():
            self.on_continue_click(None)

    def _interrupted_job_ids(self) -> list:
        """Jobs left unfinished by an earlier session (queued, in progress or
        waiting for a reconnect), oldest first. None while a run is live in
        this session: those belong to the screen already following them."""
        manager = self.app_state.get('migration_manager')
        if manager is not None:
            return []
        cache = self.app_state.get('cache_manager')
        if cache is None:
            return []
        try:
            from src.utils.background_worker import BackgroundWorker
            return list(BackgroundWorker(cache).get_active_job_ids())
        except Exception as e:  # noqa: BLE001 - never block reaching Choose
            logger.warning(f"Could not check for interrupted migrations: {e}")
            return []

    # ------------------------------------------------------------------
    # YouTube Music: extension bridge (CaptureHub)
    # ------------------------------------------------------------------

    @staticmethod
    def _available_remedies(remedies):
        """The supported browsers are Chrome, Edge and Brave (Firefox is
        deferred), so only their buttons are ever offered."""
        return list(remedies)

    def _youtube_remedy_button(self, key: str) -> ft.Control:
        def add(browser, url):
            if not capture_constants.EXTENSION_PUBLISHED:
                return lambda e=None: self._on_install_guide(browser)
            return lambda e=None: self._on_add_browser(url)
        browsers = {
            "add_chrome": ("Add to Chrome", add("chrome", CHROME_STORE_URL)),
            "add_edge": ("Add to Edge", add("edge", EDGE_STORE_URL)),
            # Brave installs from the Chrome Web Store.
            "add_brave": ("Add to Brave", add("brave", CHROME_STORE_URL)),
        }
        if key in browsers:
            label, handler = browsers[key]
            btn = ft.FilledButton(text=label, on_click=handler, height=40,
                                  icon=ft.Icons.PUBLIC_ROUNDED,
                                  style=self._style("tonal", 16))
            btn.primary = False
            return btn
        others = {
            "check_again": ("text", "Check again", self._on_check_again),
            "open_youtube": ("outlined", "Open YouTube Music",
                             lambda e=None: self._open_url(YOUTUBE_MUSIC_URL)),
            "try_again_yt": ("primary", "Try again", self._on_youtube_try_again),
        }
        style, label, handler = others[key]
        btn = self._button(style, label, handler)
        btn.data = key
        return btn

    def _set_youtube_error(self, kind: Optional[str]) -> None:
        """Show (or clear, with None) a plain-language YouTube Music problem."""
        self.youtube_error_kind = kind
        if self.youtube_error_text is None:
            return
        if kind is None:
            self.youtube_error_text.value = ""
            self.youtube_error_row.controls = []
        else:
            message, remedies = YOUTUBE_ERRORS.get(kind, YOUTUBE_ERRORS["rejected"])
            self.youtube_error_text.value = message
            self.youtube_error_row.controls = [self._youtube_remedy_button(k)
                                               for k in self._available_remedies(remedies)]
        self._render_youtube(update=False)
        self._safe_update()

    def _on_youtube_try_again(self, e=None) -> None:
        self._set_youtube_error(None)
        self._start_youtube_connect()

    def _on_check_again(self, e=None) -> None:
        self._set_youtube_error(None)
        self._start_youtube_connect()
        if self.youtube_error_kind == "no_extension":
            self._begin_extension_wait()

    def _on_add_browser(self, url: str) -> None:
        self._open_url(url)
        self._begin_extension_wait()

    def _on_install_guide(self, browser: str) -> None:
        """Unpublished extension: guide a Load unpacked install, then wait for it
        exactly as after a store visit (the app notices it by itself)."""
        from src.ui.extension_install import open_install_guide
        self.install_guide = open_install_guide(self.page, browser)
        self._begin_extension_wait()

    def _begin_extension_wait(self) -> None:
        """After the store page opens: 'Click Add ... we'll notice automatically'."""
        self._yt_ext_waiting = True
        self._yt_ext_timed_out = False
        self._cancel_ext_timer()
        # A store click takes seconds; the by-hand install takes a few minutes.
        wait = (EXTENSION_WAIT_SECONDS if capture_constants.EXTENSION_PUBLISHED
                else EXTENSION_WAIT_SECONDS_BY_HAND)
        timer = threading.Timer(wait, self._on_extension_timeout)
        timer.daemon = True
        timer.start()
        self._yt_ext_timer = timer
        self._render_youtube()

    def _on_extension_timeout(self) -> None:
        if self.youtube_error_kind == "no_extension" and not self.youtube_authenticated:
            self._yt_ext_timed_out = True
            self._render_youtube()

    def _cancel_ext_timer(self) -> None:
        timer, self._yt_ext_timer = self._yt_ext_timer, None
        if timer is not None:
            timer.cancel()

    def _stop_waiting_for_extension(self) -> None:
        unsub, self._yt_unsubscribe = self._yt_unsubscribe, None
        self._cancel_ext_timer()
        self._yt_ext_waiting = False
        self._yt_ext_timed_out = False
        if unsub is not None:
            try:
                unsub()
            except Exception as ex:
                logger.debug(f"Could not unsubscribe from capture hub: {ex}")

    def _set_youtube_connecting(self, connecting: bool) -> None:
        self.youtube_connecting = connecting
        self._render_youtube()

    def _cancel_youtube_connect(self) -> None:
        """Stop waiting; a late result from the hub is ignored."""
        self._yt_cancelled = True
        self._set_youtube_connecting(False)

    def _start_youtube_connect(self) -> None:
        """Connect YouTube Music through the extension bridge (no tokens, no typing)."""
        logger.info("Attempting to connect YouTube Music")
        self._set_youtube_error(None)
        hub = self.app_state.get('capture_hub')
        if hub is None:
            self._set_youtube_error("no_helper")
            return

        try:
            has_port = bool(hub.ports())
        except Exception:
            has_port = False
        if not has_port:
            # First run: show the install state and advance by itself once the
            # extension's first hello arrives.
            self._set_youtube_error("no_extension")
            self._wait_for_extension(hub)
            return

        self._stop_waiting_for_extension()
        self._yt_cancelled = False
        # Card shows "Waiting for you in your browser..." with Cancel; no overlay.
        self._set_youtube_connecting(True)
        try:
            hub.connect_youtube(self._on_youtube_result)
        except Exception as e:
            logger.error(f"YouTube Music connect could not start: {type(e).__name__}")
            self._set_youtube_connecting(False)
            self._set_youtube_error("timeout")

    def _wait_for_extension(self, hub) -> None:
        if self._yt_unsubscribe is not None:
            return

        def on_event(event: str, data: dict) -> None:
            if event == "hello" and not self.youtube_authenticated:
                self._stop_waiting_for_extension()
                self._set_youtube_error(None)
                self._start_youtube_connect()

        try:
            self._yt_unsubscribe = hub.subscribe(on_event)
        except Exception as e:
            logger.debug(f"Could not subscribe to capture hub: {e}")

    def _on_youtube_result(self, result) -> None:
        """Called by the hub (on its own thread) with the verified capture result."""
        if self._yt_cancelled:
            logger.info("Ignoring YouTube Music result after Cancel")
            return
        self._set_youtube_connecting(False)
        if getattr(result, "ok", False):
            self._complete_youtube(result.client, getattr(result, "account_name", "") or None)
        else:
            code = getattr(result, "code", None) or "rejected"
            logger.info(f"YouTube Music connect failed: {code}")
            self._set_youtube_error(code)
            if code == "no_extension":
                hub = self.app_state.get('capture_hub')
                if hub is not None:
                    self._wait_for_extension(hub)

    def _complete_youtube(self, client, name: Optional[str]) -> None:
        self._stop_waiting_for_extension()
        # The install guide has done its job: close it so the connected card
        # shows (a release test found it left covering the card).
        guide = getattr(self, 'install_guide', None)
        if guide is not None and getattr(guide, 'open', False):
            guide.open = False
            self.install_guide = None
        self.youtube_client = client
        self.youtube_authenticated = True
        self.youtube_connecting = False
        self.youtube_name = name
        self.app_state['youtube_client'] = client
        self.app_state['youtube_name'] = name
        if self.token_manager is not None:
            self.app_state['token_manager'] = self.token_manager
        self._set_youtube_error(None)
        self._update_card_state(False, True, name=name)
        logger.info("YouTube Music connected")
        self._resume_interrupted_if_ready()

    # ------------------------------------------------------------------
    # Spotify: authenticate + /me diagnosis
    # ------------------------------------------------------------------

    def _authenticate_spotify(self) -> None:
        """Start the browser login (PKCE) in the background; the window stays usable.

        No full-screen overlay: the card shows "Waiting..." with a Cancel button,
        and the login gives up on its own after LOGIN_TIMEOUT_SECONDS.
        """
        self._set_spotify_error(None)
        self._spotify_cancel = threading.Event()
        self._set_spotify_connecting(True)
        run_in_background(self._spotify_login_worker)

    def _spotify_login_worker(self) -> None:
        try:
            if not self._initialize_token_manager():
                return
            # A made-up or mistyped Client ID is only reported on Spotify's own
            # page after sign-in, so the app used to wait the whole timeout.
            # Ask first; an unclear answer just lets the login go ahead.
            from src.auth.spotify_auth import REDIRECT_URI as _REDIRECT, client_id_exists
            if client_id_exists(self._token_manager_client_id or "", _REDIRECT) is False:
                raise RuntimeError("Spotify authentication failed: invalid_client "
                                   "(Spotify doesn't know this Client ID)")
            client = self.token_manager.authenticate_spotify(cancel_event=self._spotify_cancel)
            if self._pending_client_id:
                # Only now is this Client ID known to work; save it.
                user_config.set_spotify_client_id(self._pending_client_id)
            if self._complete_spotify(client):
                kit.toast(self.page, "Spotify connected. Next time this is one click.", "success")
        except Exception as e:
            kind = classify_spotify_error(e)
            # The user's own outcomes (Cancel, the timeout, a wrong Client ID)
            # are not faults: INFO keeps ERROR lines meaningful in app.log.
            if kind in ("cancelled", "timed_out", "invalid_client"):
                logger.info(f"Spotify sign-in ended ({kind}): {e}")
            else:
                logger.error(f"Spotify connect failed: {e}")
            self._set_spotify_error(kind)
        finally:
            self._pending_client_id = None
            self._set_spotify_connecting(False)
            self._close_wizard()

    def _set_spotify_connecting(self, connecting: bool) -> None:
        """Show the card's waiting state (with Cancel), or restore its normal state."""
        self.spotify_connecting = connecting
        self._render_spotify()

    def _diagnose_me(self, client) -> Tuple[str, Optional[str]]:
        """Call /me once and return ("ok"|"premium", display name).

        Raises whatever the client raises; callers classify it.
        """
        me = client.current_user() or {}
        name = me.get("display_name") or me.get("id") or "your Spotify account"
        product = me.get("product")
        self.spotify_product = product
        self.spotify_user_id = me.get("id")
        if product is None:
            # Absent unless user-read-private was granted. Unknown is not Free:
            # never block a possibly paying user on a missing field.
            logger.warning("Spotify /me returned no 'product'; skipping the Premium check")
            return "ok", name
        if not is_premium(product):
            return "premium", name
        return "ok", name

    def _complete_spotify(self, client) -> bool:
        """Apply the /me result: connected, or Premium-required (does NOT proceed)."""
        verdict, name = self._diagnose_me(client)
        if verdict == "premium":
            logger.info("Spotify account is not Premium; not proceeding")
            try:
                self.token_manager.clear_spotify_token()
            except Exception as ex:
                logger.debug(f"Could not clear token: {ex}")
            self.spotify_client = None
            self.spotify_authenticated = False
            self.spotify_name = None
            self._update_card_state(True, False)
            self._set_spotify_error("premium")
            return False

        self.spotify_client = client
        self.spotify_authenticated = True
        self.spotify_name = name
        self.app_state['spotify_client'] = client
        self.app_state['spotify_name'] = name
        self.app_state['spotify_product'] = self.spotify_product
        # Keys the saved library snapshot Choose shows instead of re-fetching.
        self.app_state['spotify_user_id'] = getattr(self, 'spotify_user_id', None)
        self.app_state['token_manager'] = self.token_manager
        self._update_card_state(True, True, name=name)
        logger.info("Spotify connected")
        self._resume_interrupted_if_ready()
        return True

    def restore_session(self) -> None:
        """Returning user: reuse the saved Client ID and cached token silently.

        Never raises or shows a dialog; anything that fails just leaves the card
        on "Not connected" so the user can click Connect.
        """
        try:
            if not user_config.get_spotify_client_id():
                return
            if not self._initialize_token_manager():
                return
            tm = self.token_manager
            if not self.spotify_authenticated:
                if tm.is_spotify_authenticated():
                    client = tm.get_spotify_client()
                    if client is not None:
                        self._complete_spotify(client)
                else:
                    # A Client ID is only saved after a successful login, so the
                    # session itself went missing (E21): say so gently, no dialog.
                    kit.toast(self.page, "Please connect Spotify again.", "info")
            if not self.youtube_authenticated and tm.is_youtube_authenticated():
                yt = tm.get_youtube_client()
                if yt is not None:
                    name = None
                    try:
                        loaded = tm.youtube_session_store.load()
                        name = (loaded[1] or None) if loaded else None
                    except Exception:
                        name = None
                    self._complete_youtube(yt, name)
                else:
                    self._refresh_expired_youtube_session()
        except Exception as e:
            logger.warning(f"Could not restore previous session: {e}")

    def _refresh_expired_youtube_session(self) -> None:
        """The saved YouTube Music session expired (sign-in cookies rotate).
        If the extension is already linked, fetch a fresh one now, so the user
        doesn't have to click Connect on every launch. Otherwise the card
        simply shows Connect, as before."""
        hub = self.app_state.get('capture_hub')
        try:
            linked = bool(hub is not None and hub.ports())
        except Exception:  # noqa: BLE001
            linked = False
        if linked:
            logger.info("Saved YouTube Music session expired; refreshing it through the extension")
            self._start_youtube_connect()

    def show(self, show_back: bool = False, progress_text: Optional[str] = None) -> None:
        """Show the screen, then silently restore any saved connections."""
        super().show(show_back=show_back, progress_text=progress_text)
        self.restore_session()

    # ------------------------------------------------------------------
    # Themed dialogs (replace the legacy white-text base dialogs)
    # ------------------------------------------------------------------

    def _dialog(self, **kw) -> ft.AlertDialog:
        dialog = ft.AlertDialog(
            modal=True, bgcolor=self._c("surfaceContainerHigh"),
            shape=ft.RoundedRectangleBorder(radius=theme.RADIUS["xl"]),
            barrier_color=ft.Colors.with_opacity(0.4, theme.color(self.page, "scrim")),
            inset_padding=ft.padding.all(24), **kw)
        return dialog

    def show_error(self, message: str, title: str = "Error") -> None:
        logger.error(f"Showing error dialog: {message}")
        dialog = self._dialog(
            title=self._t(title, "headlineSmall"),
            content=self._t(message, "bodyLarge", "onSurfaceVariant"),
            title_padding=ft.padding.only(left=24, right=24, top=24, bottom=8),
            content_padding=ft.padding.symmetric(horizontal=24),
            actions_padding=ft.padding.all(24))

        def close(e=None):
            dialog.open = False
            self._safe_update()
        dialog.actions = [self._button("primary", "OK", close)]
        self.page.overlay.append(dialog)
        dialog.open = True
        self._safe_update()

    def show_confirmation(self, message: str, title: Optional[str] = None, on_confirm=None,
                          on_cancel=None, confirm_text: str = "Confirm",
                          cancel_text: str = "Cancel", body: Optional[str] = None) -> None:
        """Headline = ``message`` (e.g. "Disconnect Spotify?"), optional ``body``; the
        confirm button is the error colour (Disconnect is destructive)."""
        dialog = self._dialog(
            title=self._t(message, "headlineSmall"),
            content=self._t(body, "bodyMedium", "onSurfaceVariant") if body else None,
            title_padding=ft.padding.only(left=24, right=24, top=24, bottom=8),
            content_padding=ft.padding.symmetric(horizontal=24),
            actions_padding=ft.padding.all(24))

        def close_and(cb):
            def handler(e=None):
                dialog.open = False
                self._safe_update()
                if cb:
                    cb()
            return handler
        dialog.actions = [
            self._button("text", cancel_text, close_and(on_cancel)),
            self._button("danger", confirm_text, close_and(on_confirm)),
        ]
        self.page.overlay.append(dialog)
        dialog.open = True
        self._safe_update()

    # ------------------------------------------------------------------
    # Spotify: Client ID wizard (Option A)
    # ------------------------------------------------------------------

    def _open_wizard(self, step: str = "A0") -> None:
        if self.wizard_dialog is None:
            self.wizard_dialog = self._dialog()
            self.page.overlay.append(self.wizard_dialog)
        self.wizard_dialog.open = True
        self._wizard_go(step)

    def _close_wizard(self, e=None) -> None:
        if self.wizard_dialog is not None and self.wizard_dialog.open:
            self.wizard_dialog.open = False
            self._safe_update()

    def _code_chip(self, value: str, size: int = 13) -> ft.Container:
        return ft.Container(
            ft.Text(value, style=theme.text_style("mono", size=size), color=self._c("onSurface"),
                    selectable=True),
            bgcolor=self._c("surfaceContainerHigh"), border_radius=6,
            padding=ft.padding.symmetric(horizontal=6, vertical=1))

    def _badge(self, n: int) -> ft.Container:
        return ft.Container(
            self._t(str(n), "labelMedium", "onPrimaryContainer", text_align=ft.TextAlign.CENTER),
            width=24, height=24, border_radius=theme.RADIUS["full"],
            bgcolor=self._c("primaryContainer"), alignment=ft.alignment.center)

    def _copied_pill(self) -> ft.Container:
        return ft.Container(
            ft.Row([ft.Icon(ft.Icons.CHECK_ROUNDED, size=18, color=self._c("onSuccessContainer")),
                    self._t("Copied", "labelLarge", "onSuccessContainer")],
                   spacing=6, tight=True),
            bgcolor=self._c("successContainer"), border_radius=theme.RADIUS["full"],
            padding=ft.padding.only(left=10, right=14), height=36, alignment=ft.alignment.center)

    def _on_copy_app_name(self, e=None) -> None:
        try:
            self.page.set_clipboard(SPOTIFY_APP_NAME_HINT)
        except Exception as ex:
            logger.debug(f"Clipboard unavailable: {ex}")
        self._copied_app_name = True
        self._clipboard = "app_name"
        self._wizard_go("A1", fresh=False)

    def _a1_checklist(self) -> ft.Container:
        divider = lambda: ft.Divider(height=1, thickness=1, color=self._c("outlineVariant"))  # noqa: E731
        name_trailing = (self._copied_pill() if self._copied_app_name else
                         ft.OutlinedButton(
                             text="Copy", icon=ft.Icons.CONTENT_COPY_ROUNDED, height=36,
                             on_click=self._on_copy_app_name,
                             style=self._style("outlined", 14)))
        row1 = ft.Container(ft.Column([
            ft.Row([
                self._badge(1),
                ft.Row([self._t("App name:", "bodyMedium"),
                        self._code_chip(SPOTIFY_APP_NAME_HINT)], spacing=6, wrap=True, expand=True),
                name_trailing], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            # Spotify's form won't save without a description.
            ft.Container(self._t("App description: anything, for example \"My playlists\"",
                                 "bodySmall", "onSurfaceVariant"),
                         padding=ft.padding.only(left=36)),
        ], spacing=4), padding=ft.padding.only(left=16, right=12, top=12, bottom=12))
        row2 = ft.Container(ft.Column([
            ft.Row([self._badge(2), self._rich(["Redirect URI: paste this exactly, then click ", ("Add", True)], color="onSurface")],
                   spacing=12),
            ft.Container(ft.Row([
                ft.Container(ft.Text(REDIRECT_URI, style=theme.text_style("mono"),
                                     color=self._c("onSurface"), selectable=True),
                             bgcolor=self._c("surfaceContainerHigh"), border_radius=theme.RADIUS["sm"],
                             padding=ft.padding.symmetric(horizontal=12, vertical=8), expand=True),
                (ft.GestureDetector(self._copied_pill(), on_tap=self._on_copy_redirect)
                 if self._clipboard == "redirect" else
                 ft.OutlinedButton(text="Copy", icon=ft.Icons.CONTENT_COPY_ROUNDED, height=36,
                                   on_click=self._on_copy_redirect,
                                   style=self._style("outlined", 14)))],
                spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.padding.only(left=36)),
            ft.Container(self._t("Copied to clipboard. Just paste it", "bodySmall", "success"),
                         padding=ft.padding.only(left=36), visible=self._clipboard == "redirect"),
        ], spacing=10), padding=ft.padding.only(left=16, right=12, top=12, bottom=14))
        row3 = ft.Container(ft.Row([
            self._badge(3), self._rich(["Which API/SDKs: tick ", ("Web API", True)], color="onSurface")],
            spacing=12), padding=ft.padding.symmetric(horizontal=16, vertical=12))
        row4 = ft.Container(ft.Row([
            self._badge(4), self._rich(["Agree to the terms, click ", ("Save", True)], color="onSurface")],
            spacing=12), padding=ft.padding.symmetric(horizontal=16, vertical=12))
        return ft.Container(
            ft.Column([row1, divider(), row2, divider(), row3, divider(), row4], spacing=0),
            bgcolor=self._c("surfaceContainerLowest"), border_radius=theme.RADIUS["lg"],
            border=ft.border.all(1, self._c("outlineVariant")), clip_behavior=ft.ClipBehavior.HARD_EDGE)

    def _wizard_bars(self, step: int) -> ft.Row:
        return ft.Row([ft.Container(width=24, height=4, border_radius=2,
                                    bgcolor=self._c("primary" if i <= step else "outlineVariant"))
                       for i in (1, 2, 3)], spacing=4, tight=True)

    def _wizard_go(self, step: str, fresh: bool = True) -> None:
        """Render wizard step A0-A3 into the dialog (``fresh`` False = no side effects)."""
        self.wizard_step = step
        self.wizard_connect_button = None
        bar_step = {"A1": 1, "A2": 2, "A3": 3}.get(step, 0)
        close_handler = self.cancel_spotify_login if step == "A3" else self._close_wizard
        actions: list
        body: list

        if step == "A0":
            body = [self._t("One-time setup (about 2 minutes)", "headlineSmall"),
                    self._t("Spotify only lets apps talk to a handful of people each, so "
                            "instead of sharing one app with everyone, you'll create your own "
                            "private one. It's free, and nobody else can use it. "
                            "You'll need Spotify Premium.", "bodyLarge", "onSurfaceVariant")]
            actions = [
                self._button("text", "Cancel", self._close_wizard),
                self._button("text", "I don't have Premium", self._on_no_premium),
                self._button("primary", "Let's do it", lambda e: self._wizard_go("A1"), ),
            ]
        elif step == "A1":
            if fresh:
                self._copied_app_name = False
                self._open_url(DASHBOARD_URL)
                self._on_copy_redirect()
            body = [self._t("1. Create your app on Spotify", "headlineSmall"), self._a1_checklist()]
            actions = [ft.Container(ft.Row([
                self._button("text", "Open it again", self._on_open_dashboard,
                             icon=ft.Icons.OPEN_IN_NEW_ROUNDED),
                self._button("primary", "Done, I created it →", lambda e: self._wizard_go("A2")),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN), width=532)]
        elif step == "A2":
            if fresh:
                saved = user_config.get_spotify_client_id()
                tried = self._last_attempted_client_id
                value = saved or tried or ""
                self._client_id_prefilled = bool(value) and value == tried and not saved
            else:
                value = self.client_id_field.value if self.client_id_field else ""
            self.client_id_field = ft.TextField(
                value=value, on_change=self._on_client_id_change, autofocus=True,
                label="Client ID", label_style=theme.text_style("labelMedium", color=self._c("onSurfaceVariant")),
                hint_text="Paste the 32-character Client ID",
                hint_style=theme.text_style("bodyLarge", color=self._c("onSurfaceVariant")),
                text_style=theme.text_style("mono"), color=self._c("onSurface"), filled=True,
                fill_color=self._c("surfaceContainerLowest"), border_radius=theme.RADIUS["md"],
                border_color=self._c("outline"), cursor_color=self._c("primary"),
                content_padding=ft.padding.symmetric(horizontal=16, vertical=16),
            )
            self.client_id_helper = ft.Text(value="", style=theme.text_style("bodySmall"))
            self.wizard_connect_button = self._button("primary", "Connect →", self._on_wizard_connect,
                                                      disabled=True)
            body = [
                self._t("2. Paste your Client ID", "headlineSmall"),
                self._rich(["On your new app's page, click ", ("Settings", True), ". Copy the ",
                            ("Client ID", True), " (a 32-character code) and paste it here. "
                            "You do NOT need the Client Secret."], role="bodyLarge"),
                self.client_id_field,
                ft.Container(self.client_id_helper, padding=ft.padding.symmetric(horizontal=16)),
            ]
            actions = [ft.Container(ft.Row([
                self._button("text", "Back", lambda e: self._wizard_go("A1", fresh=False)),
                self.wizard_connect_button], alignment=ft.MainAxisAlignment.SPACE_BETWEEN), width=532)]
            self._validate_client_id_field()
        else:  # A3
            body = [ft.Container(ft.Column([
                self._spinner(40, 4),
                self._t("Spotify opened in your browser. Log in and click Agree. "
                        "We'll finish here automatically.", "bodyLarge", "onSurface",
                        text_align=ft.TextAlign.CENTER),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=20),
                padding=ft.padding.symmetric(horizontal=8, vertical=16))]
            actions = [self._button("outlined", "Cancel", self.cancel_spotify_login)]

        header_items = [self._t("Connect Spotify", "titleSmall", "onSurfaceVariant", expand=True)]
        if bar_step:
            header_items.append(self._wizard_bars(bar_step))
        header_items.append(ft.IconButton(icon=ft.Icons.CLOSE_ROUNDED, icon_size=22, tooltip="Close",
                                          icon_color=self._c("onSurfaceVariant"), on_click=close_handler))
        d = self.wizard_dialog
        d.title = ft.Row(header_items, spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        d.title_padding = ft.padding.only(left=24, right=16, top=20, bottom=4)
        d.content = ft.Container(ft.Column(body, spacing=16, tight=True, scroll=ft.ScrollMode.AUTO),
                                 width=532)
        d.content_padding = ft.padding.only(left=24, right=24, top=4, bottom=8)
        d.actions = actions
        d.actions_padding = ft.padding.only(left=24, right=24, top=16, bottom=24)
        d.actions_alignment = ft.MainAxisAlignment.END
        self._safe_update()

    def _on_no_premium(self, e=None) -> None:
        self._close_wizard()
        self._set_spotify_error("premium")

    def _validate_client_id_field(self) -> bool:
        """Validate the pasted Client ID (trimmed) and update helper, outline and button."""
        value = user_config.clean_client_id(self.client_id_field.value)
        field = self.client_id_field
        if not value:
            self.client_id_valid = False
            self.client_id_helper.value = ""
            field.border_color, field.border_width, field.suffix = self._c("outline"), 1, None
        elif user_config.is_valid_client_id(value):
            self.client_id_valid = True
            if self._client_id_prefilled:
                # The ID that just failed: don't congratulate it with a green check.
                self.client_id_helper.value = (
                    "This is the ID you just tried. Compare it with the Client ID on your "
                    "app's Settings page.")
                self.client_id_helper.color = self._c("onSurfaceVariant")
                field.border_color, field.border_width, field.suffix = self._c("outline"), 1, None
            else:
                self.client_id_helper.value = "Looks right"
                self.client_id_helper.color = self._c("success")
                field.border_color, field.border_width = self._c("success"), 2
                field.suffix = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=22, color=self._c("success"))
        else:
            self.client_id_valid = False
            self.client_id_helper.value = CLIENT_ID_INVALID_HELP
            self.client_id_helper.color = self._c("error")
            field.border_color, field.border_width = self._c("error"), 2
            field.suffix = ft.Icon(ft.Icons.ERROR_OUTLINE_ROUNDED, size=22, color=self._c("error"))
        if self.wizard_connect_button is not None:
            self.wizard_connect_button.disabled = not self.client_id_valid
        return self.client_id_valid

    def _on_client_id_change(self, e=None) -> None:
        self._client_id_prefilled = False
        self._validate_client_id_field()
        self._safe_update()

    def _on_wizard_connect(self, e=None) -> None:
        """Save the validated Client ID, then log in (A3)."""
        if not self._validate_client_id_field():
            self._safe_update()
            return
        # Not saved yet: a wrong ID must not be reused on every launch.
        self._pending_client_id = user_config.clean_client_id(self.client_id_field.value)
        self._last_attempted_client_id = self._pending_client_id
        self._wizard_go("A3")
        self._authenticate_spotify()

    # ------------------------------------------------------------------
    # Disconnect
    # ------------------------------------------------------------------

    def _handle_disconnect(self, is_spotify: bool) -> None:
        """Confirm, then forget the stored session for one service."""
        service_name = "Spotify" if is_spotify else "YouTube Music"

        def do_disconnect():
            logger.info(f"Disconnecting {service_name}")

            if is_spotify:
                self.spotify_client = None
                self.spotify_authenticated = False
                self.spotify_name = None
                self.spotify_product = None
                for key in ('spotify_client', 'spotify_name', 'spotify_product'):
                    self.app_state.pop(key, None)
                if self.token_manager is not None:
                    try:
                        self.token_manager.clear_spotify_token()
                    except Exception as ex:
                        logger.warning(f"Could not clear Spotify token: {ex}")
            else:
                self.youtube_client = None
                self.youtube_authenticated = False
                self.youtube_name = None
                self.app_state['youtube_client'] = None
                self.app_state.pop('youtube_name', None)
                if self.token_manager is not None:
                    try:
                        self.token_manager.clear_youtube_token()
                    except Exception as ex:
                        logger.warning(f"Could not clear YouTube session: {ex}")

            self._update_card_state(is_spotify, False)
            logger.info(f"{service_name} disconnected")

        self.show_confirmation(
            f"Disconnect {service_name}?",
            body="Your migration history stays.",
            on_confirm=do_disconnect,
            confirm_text="Disconnect",
            cancel_text="Cancel",
        )
