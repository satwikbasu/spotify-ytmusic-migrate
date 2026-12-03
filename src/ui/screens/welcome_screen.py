"""Welcome Screen - Authentication interface for Spotify and YouTube Music.

This module implements the first screen of the application where users
authenticate with both Spotify and YouTube Music services.
"""

import flet as ft
import logging
import threading
import webbrowser
from typing import Optional, Tuple

from src.ui.base_screen import BaseScreen
from src.ui.components import AppButton, AppTextField
from src.auth.token_manager import TokenManager
from src.auth.spotify_auth import (REDIRECT_PORT, REDIRECT_URI, SpotifyLoginCancelled,
                                   SpotifyLoginTimeout)
from src.utils import user_config
from config import app_config
from src.capture.constants import CHROME_WEB_STORE_ID, EDGE_ADDONS_ID


logger = logging.getLogger(__name__)


def _start_thread(fn) -> threading.Thread:
    """Run slow work (the browser login) off the UI thread."""
    thread = threading.Thread(target=fn, daemon=True, name="spotify-login")
    thread.start()
    return thread


# Indirection so tests can run background work inline (tests/conftest.py).
run_in_background = _start_thread

DASHBOARD_URL = "https://developer.spotify.com/dashboard"

PREMIUM_REQUIRED_MESSAGE = (
    "Spotify Premium required right now \u2014 Free support is coming in a future update."
)

# Plain-language Spotify connect problems (docs/UX_FLOW.md section 7, E1-E6, E18).
# kind -> (message, [remedy button ids])
SPOTIFY_ERRORS = {
    "premium": (
        "This Spotify account is on the Free plan. " + PREMIUM_REQUIRED_MESSAGE,
        ["different_account"],
    ),
    "redirect": (
        "Spotify didn't accept the redirect address. In your app's Settings on the "
        "Spotify dashboard, the Redirect URI must be exactly " + REDIRECT_URI,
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
        "Spotify says this account isn't allowed to use the app yet. Open your app's "
        "User Management page and add the email of the Spotify account you're logging into.",
        ["open_dashboard", "try_again"],
    ),
    "timed_out": (
        "Spotify didn't finish the login. If Spotify showed an error page, the "
        "Client ID is probably wrong \u2014 check it and try again.",
        ["fix_client_id", "try_again"],
    ),
    "cancelled": (
        "Spotify login was cancelled. Click Connect to try again.",
        ["try_again"],
    ),
    "port_busy": (
        f"Another program on this computer is using the address the Spotify login "
        f"needs (port {REDIRECT_PORT}). Close other apps and try again \u2014 "
        f"restarting the computer also clears it.",
        ["try_again"],
    ),
    "network": (
        "Can't reach the internet right now. Nothing is lost \u2014 check your "
        "connection and try again.",
        ["try_again"],
    ),
    "generic": (
        "Something went wrong while connecting to Spotify. Please try again.",
        ["try_again"],
    ),
}

CLIENT_ID_INVALID_HELP = (
    "That doesn't look like a Client ID \u2014 it should be exactly 32 letters and "
    "numbers. Make sure you copied Client ID, not the app name or the secret."
)


# YouTube Music extension install links (ids are PLACEHOLDERS until the stores
# list the extension; see src/capture/constants.py).
CHROME_STORE_URL = "https://chromewebstore.google.com/detail/" + CHROME_WEB_STORE_ID
EDGE_STORE_URL = "https://microsoftedge.microsoft.com/addons/detail/" + EDGE_ADDONS_ID
FIREFOX_STORE_URL = "https://addons.mozilla.org/firefox/addon/playlist-migrator-capture/"  # PLACEHOLDER
YOUTUBE_MUSIC_URL = "https://music.youtube.com"

# Plain-language YouTube Music connect problems (docs/UX_FLOW.md section 7, E7-E10).
# code (CaptureResult.code, plus "no_helper") -> (message, [remedy ids])
YOUTUBE_ERRORS = {
    "no_extension": (
        "To connect YouTube Music you need our small browser extension \u2014 "
        "a one-minute, one-click install. This page updates by itself once it's added.",
        ["add_chrome", "add_edge", "add_firefox", "check_again"],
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
    """Welcome screen for service authentication.
    
    This screen allows users to connect their Spotify and YouTube Music accounts
    via OAuth authentication. It displays two authentication cards with connection
    status and enables navigation to playlist selection once both services are
    authenticated.
    
    Layout (Screen 1):
        - Progress indicator: "Connect Your Accounts [1/5]"
        - Spotify authentication card:
            * Spotify icon
            * Status: "Not connected" / "✅ Connected"
            * Button: "Connect" / "Disconnect"
        - YouTube Music authentication card:
            * YouTube icon
            * Status: "Not connected" / "✅ Connected"
            * Button: "Connect" / "Disconnect"
        - Continue button (disabled until both connected, pulsing when enabled)
    
    Attributes:
        spotify_authenticated (bool): Whether Spotify is connected.
        youtube_authenticated (bool): Whether YouTube Music is connected.
        token_manager (Optional[TokenManager]): Token manager instance.
        spotify_client: Authenticated Spotify client (if connected).
        youtube_client: Authenticated YouTube Music client (if connected).
    """
    
    def __init__(self, page: ft.Page, app_state: dict):
        """Initialize the welcome screen.
        
        Args:
            page (ft.Page): Flet page object.
            app_state (dict): Shared application state.
        """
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
        self.client_id_field: Optional[AppTextField] = None
        self.client_id_valid: bool = False
        self.client_id_helper: Optional[ft.Text] = None
        self.wizard_connect_button: Optional[ft.Control] = None
        self.spotify_error_text: Optional[ft.Text] = None
        self.spotify_error_row: Optional[ft.Row] = None

        # YouTube Music connect state (extension bridge)
        self.youtube_name: Optional[str] = None
        self.youtube_error_kind: Optional[str] = None
        self.youtube_error_text: Optional[ft.Text] = None
        self.youtube_error_row: Optional[ft.Row] = None
        self._yt_unsubscribe = None
        
        # UI component references (will be set in build())
        self.spotify_status_text: Optional[ft.Text] = None
        self.spotify_button: Optional[AppButton] = None
        self.youtube_status_text: Optional[ft.Text] = None
        self.youtube_button: Optional[AppButton] = None
        self.continue_button: Optional[AppButton] = None
        
        logger.debug("WelcomeScreen initialized")
    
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

    def build(self) -> ft.Control:
        """Build the welcome screen UI.
        
        Returns:
            ft.Control: The welcome screen content.
        """
        # Title
        title = ft.Text(
            "Connect your two accounts",
            size=app_config.HEADING_SIZE_LARGE,
            weight=ft.FontWeight.BOLD,
            color=app_config.TEXT_COLOR_DARK,
            text_align=ft.TextAlign.CENTER
        )
        
        # Subtitle
        subtitle = ft.Text(
            "Spotify is where your music is now. YouTube Music is where it's going. Nothing leaves this computer.",
            size=app_config.BODY_SIZE,
            color=app_config.TEXT_COLOR_DARK,
            opacity=0.7,
            text_align=ft.TextAlign.CENTER
        )
        
        # Spotify authentication card
        spotify_card = self._build_auth_card(
            service_name="Spotify",
            icon=ft.Icons.MUSIC_NOTE,
            icon_color=app_config.SPOTIFY_GREEN,
            is_spotify=True
        )
        
        # YouTube Music authentication card
        youtube_card = self._build_auth_card(
            service_name="YouTube Music",
            icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
            icon_color=app_config.YOUTUBE_RED,
            is_spotify=False
        )
        
        # Continue button
        self.continue_button = AppButton(
            text="Continue to Playlist Selection",
            primary=True,
            gradient=True,
            on_click=self.on_continue_click,
            disabled=True,
            expand=False
        )
        
        # Main content layout
        content = ft.Container(
            content=ft.Column(
                controls=[
                    title,
                    ft.Container(height=8),
                    subtitle,
                    ft.Container(height=40),
                    spotify_card,
                    ft.Container(height=20),
                    youtube_card,
                    ft.Container(height=40),
                    ft.Row(
                        controls=[self.continue_button],
                        alignment=ft.MainAxisAlignment.CENTER
                    )
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=0
            ),
            padding=40,
            alignment=ft.alignment.center,
            expand=True
        )
        
        return content
    
    def _build_auth_card(
        self,
        service_name: str,
        icon: str,
        icon_color: str,
        is_spotify: bool
    ) -> ft.Card:
        """Build an authentication card for a service.
        
        Args:
            service_name (str): Name of the service ("Spotify" or "YouTube Music").
            icon (str): Flet icon to display.
            icon_color (str): Color for the icon.
            is_spotify (bool): Whether this is the Spotify card.
        
        Returns:
            ft.Card: Authentication card control.
        """
        # Status text
        status_text = ft.Text(
            value="Not connected",
            size=app_config.BODY_SIZE,
            color=app_config.TEXT_COLOR_DARK,
            opacity=0.6,
            weight=ft.FontWeight.W_400
        )
        
        # Connect/Disconnect button
        button = AppButton(
            text="Connect",
            primary=True,
            on_click=self.on_spotify_connect_click if is_spotify else self.on_youtube_connect_click,
            expand=False
        )
        
        # Store references
        if is_spotify:
            self.spotify_status_text = status_text
            self.spotify_button = button
        else:
            self.youtube_status_text = status_text
            self.youtube_button = button
        
        # Card content
        card_content = ft.Container(
            content=ft.Row(
                controls=[
                    # Icon
                    ft.Container(
                        content=ft.Icon(
                            name=icon,
                            size=48,
                            color=icon_color
                        ),
                        width=80,
                        height=80,
                        border_radius=8,
                        bgcolor=f"{icon_color}15",  # 15 = ~8% opacity in hex
                        alignment=ft.alignment.center
                    ),
                    
                    # Spacer
                    ft.Container(width=20),
                    
                    # Service info
                    ft.Column(
                        controls=[
                            ft.Text(
                                value=service_name,
                                size=app_config.HEADING_SIZE_SMALL,
                                weight=ft.FontWeight.BOLD,
                                color=app_config.TEXT_COLOR_DARK
                            ),
                            ft.Container(height=4),
                            status_text
                        ] + (self._build_spotify_error_controls() if is_spotify
                             else self._build_youtube_error_controls()),
                        spacing=0,
                        expand=True
                    ),
                    
                    # Spacer
                    ft.Container(width=20),
                    
                    # Button
                    button
                ],
                alignment=ft.MainAxisAlignment.START,
                vertical_alignment=ft.CrossAxisAlignment.CENTER
            ),
            padding=24,
            border_radius=12
        )
        
        return ft.Card(
            content=card_content,
            elevation=2,
            width=600
        )
    
    def _safe_update(self) -> None:
        """page.update() that tolerates a page that is not mounted yet."""
        try:
            self.page.update()
        except AssertionError:
            logger.debug("UI not ready for update, skipping")

    def _update_card_state(
        self, is_spotify: bool, authenticated: bool, name: Optional[str] = None
    ) -> None:
        """Update the UI state of an authentication card.

        Args:
            is_spotify (bool): Whether to update Spotify (True) or YouTube (False).
            authenticated (bool): Whether the service is authenticated.
            name (Optional[str]): Account name to show ("connected as <name>").
        """
        status = self.spotify_status_text if is_spotify else self.youtube_status_text
        button = self.spotify_button if is_spotify else self.youtube_button

        if authenticated:
            status.value = f"\u2705 Connected as {name}" if name else "\u2705 Connected"
            status.color = app_config.SUCCESS_COLOR
            status.opacity = 1.0
            button.text = "Disconnect"
            button.primary = False
        else:
            status.value = "Not connected"
            status.color = app_config.TEXT_COLOR_DARK
            status.opacity = 0.6
            button.text = "Connect"
            button.primary = True

        if is_spotify and authenticated:
            self._set_spotify_error(None)

        # Update continue button state
        self._update_continue_button()
        self._safe_update()

    # ------------------------------------------------------------------
    # Spotify: error panel
    # ------------------------------------------------------------------

    def _build_spotify_error_controls(self) -> list:
        self.spotify_error_text = ft.Text(
            value="", size=app_config.CAPTION_SIZE, color=app_config.ERROR_COLOR,
            visible=False,
        )
        self.spotify_error_row = ft.Row(controls=[], wrap=True, spacing=8, visible=False)
        return [self.spotify_error_text, self.spotify_error_row]

    def _remedy_button(self, key: str) -> ft.Control:
        labels = {
            "try_again": ("Try again", self._on_try_again),
            "different_account": ("Try a different account", self._on_try_again),
            "fix_client_id": ("Fix Client ID", self._on_fix_client_id),
            "copy_address": ("Copy address again", self._on_copy_redirect),
            "open_dashboard": ("Open my app settings", self._on_open_dashboard),
        }
        text, handler = labels[key]
        return ft.TextButton(text=text, on_click=handler)

    def _set_spotify_error(self, kind: Optional[str]) -> None:
        """Show (or clear, with None) a plain-language Spotify problem on the card."""
        self.spotify_error_kind = kind
        if self.spotify_error_text is None:
            return
        if kind is None:
            self.spotify_error_text.value = ""
            self.spotify_error_text.visible = False
            self.spotify_error_row.controls = []
            self.spotify_error_row.visible = False
        else:
            message, remedies = SPOTIFY_ERRORS[kind]
            self.spotify_error_text.value = message
            self.spotify_error_text.visible = True
            self.spotify_error_row.controls = [self._remedy_button(k) for k in remedies]
            self.spotify_error_row.visible = True
        self._safe_update()

    def _on_try_again(self, e=None) -> None:
        self._set_spotify_error(None)
        self._start_spotify_connect()

    def _on_fix_client_id(self, e=None) -> None:
        self._set_spotify_error(None)
        self._open_wizard("A2")

    def _on_copy_redirect(self, e=None) -> None:
        try:
            self.page.set_clipboard(REDIRECT_URI)
        except Exception as ex:  # clipboard is a convenience only
            logger.debug(f"Clipboard unavailable: {ex}")

    def _on_open_dashboard(self, e=None) -> None:
        self._open_url(DASHBOARD_URL)

    @staticmethod
    def _open_url(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as ex:
            logger.debug(f"Could not open browser: {ex}")

    def _update_continue_button(self) -> None:
        """Update the continue button state based on authentication status."""
        both_authenticated = self.spotify_authenticated and self.youtube_authenticated
        
        self.continue_button.disabled = not both_authenticated
        
        # Add pulsing animation when enabled
        if both_authenticated:
            # Enable with animation (opacity pulse)
            self.continue_button.animate_opacity = 1000  # 1 second pulse
        else:
            # Disable animation
            self.continue_button.animate_opacity = None
    
    def on_spotify_connect_click(self, e) -> None:
        """Handle Spotify connect/disconnect button click.

        Args:
            e: Flet event object.
        """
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
        """Handle YouTube Music connect/disconnect button click.
        
        Args:
            e: Flet event object.
        """
        if self.youtube_authenticated:
            # Disconnect
            self._handle_disconnect(is_spotify=False)
        else:
            # Connect
            self._handle_connect(is_spotify=False)
    
    def _handle_connect(self, is_spotify: bool) -> None:
        """Handle service connection.

        Args:
            is_spotify (bool): Whether connecting Spotify (True) or YouTube (False).
        """
        if is_spotify:
            self._start_spotify_connect()
            return

        self._start_youtube_connect()

    # ------------------------------------------------------------------
    # YouTube Music: extension bridge (CaptureHub)
    # ------------------------------------------------------------------

    def _build_youtube_error_controls(self) -> list:
        self.youtube_error_text = ft.Text(
            value="", size=app_config.CAPTION_SIZE, color=app_config.ERROR_COLOR,
            visible=False,
        )
        self.youtube_error_row = ft.Row(controls=[], wrap=True, spacing=8, visible=False)
        return [self.youtube_error_text, self.youtube_error_row]

    def _youtube_remedy_button(self, key: str) -> ft.Control:
        labels = {
            "add_chrome": ("Add to Chrome", lambda e=None: self._open_url(CHROME_STORE_URL)),
            "add_edge": ("Add to Edge", lambda e=None: self._open_url(EDGE_STORE_URL)),
            "add_firefox": ("Add to Firefox", lambda e=None: self._open_url(FIREFOX_STORE_URL)),
            "check_again": ("Check again", self._on_youtube_try_again),
            "open_youtube": ("Open YouTube Music", lambda e=None: self._open_url(YOUTUBE_MUSIC_URL)),
            "try_again_yt": ("Try again", self._on_youtube_try_again),
        }
        text, handler = labels[key]
        return ft.TextButton(text=text, on_click=handler)

    def _set_youtube_error(self, kind: Optional[str]) -> None:
        """Show (or clear, with None) a plain-language YouTube Music problem."""
        self.youtube_error_kind = kind
        if self.youtube_error_text is None:
            return
        if kind is None:
            self.youtube_error_text.value = ""
            self.youtube_error_text.visible = False
            self.youtube_error_row.controls = []
            self.youtube_error_row.visible = False
        else:
            message, remedies = YOUTUBE_ERRORS.get(kind, YOUTUBE_ERRORS["rejected"])
            self.youtube_error_text.value = message
            self.youtube_error_text.visible = True
            self.youtube_error_row.controls = [self._youtube_remedy_button(k) for k in remedies]
            self.youtube_error_row.visible = True
        self._safe_update()

    def _on_youtube_try_again(self, e=None) -> None:
        self._set_youtube_error(None)
        self._start_youtube_connect()

    def _stop_waiting_for_extension(self) -> None:
        unsub, self._yt_unsubscribe = self._yt_unsubscribe, None
        if unsub is not None:
            try:
                unsub()
            except Exception as ex:
                logger.debug(f"Could not unsubscribe from capture hub: {ex}")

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
        self.show_loading(True, "Connecting to YouTube Music...")
        try:
            hub.connect_youtube(self._on_youtube_result)
        except Exception as e:
            logger.error(f"YouTube Music connect could not start: {type(e).__name__}")
            self.show_loading(False)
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
        self.show_loading(False)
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
        self.youtube_client = client
        self.youtube_authenticated = True
        self.youtube_name = name
        self.app_state['youtube_client'] = client
        if self.token_manager is not None:
            self.app_state['token_manager'] = self.token_manager
        self._set_youtube_error(None)
        self._update_card_state(False, True, name=name)
        logger.info("YouTube Music connected")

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
            client = self.token_manager.authenticate_spotify(cancel_event=self._spotify_cancel)
            if self._pending_client_id:
                # Only now is this Client ID known to work; save it.
                user_config.set_spotify_client_id(self._pending_client_id)
            self._complete_spotify(client)
        except Exception as e:
            logger.error(f"Spotify connect failed: {e}")
            self._set_spotify_error(classify_spotify_error(e))
        finally:
            self._pending_client_id = None
            self._set_spotify_connecting(False)
            self._close_wizard()

    def _set_spotify_connecting(self, connecting: bool) -> None:
        """Show the card's waiting state (with Cancel), or restore its normal state."""
        self.spotify_connecting = connecting
        if self.spotify_status_text is None or self.spotify_button is None:
            return
        if connecting:
            self.spotify_status_text.value = (
                "Waiting for you in your browser\u2026 If Spotify shows an error page, "
                "click Cancel and check your Client ID."
            )
            self.spotify_status_text.opacity = 1.0
            self.spotify_button.text = "Cancel"
            self.spotify_button.primary = False
            self._safe_update()
        else:
            self._update_card_state(True, self.spotify_authenticated, name=self.spotify_name)

    def _diagnose_me(self, client) -> Tuple[str, Optional[str]]:
        """Call /me once and return ("ok"|"premium", display name).

        Raises whatever the client raises; callers classify it.
        """
        me = client.current_user() or {}
        name = me.get("display_name") or me.get("id") or "your Spotify account"
        product = me.get("product")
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
        self.app_state['token_manager'] = self.token_manager
        self._update_card_state(True, True, name=name)
        logger.info("Spotify connected")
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
            if tm.is_spotify_authenticated():
                client = tm.get_spotify_client()
                if client is not None:
                    self._complete_spotify(client)
            if tm.is_youtube_authenticated():
                yt = tm.get_youtube_client()
                if yt is not None:
                    name = None
                    try:
                        loaded = tm.youtube_session_store.load()
                        name = (loaded[1] or None) if loaded else None
                    except Exception:
                        name = None
                    self._complete_youtube(yt, name)
        except Exception as e:
            logger.warning(f"Could not restore previous session: {e}")

    def show(self, show_back: bool = False, progress_text: Optional[str] = None) -> None:
        """Show the screen, then silently restore any saved connections."""
        super().show(show_back=show_back, progress_text=progress_text)
        self.restore_session()

    # ------------------------------------------------------------------
    # Spotify: Client ID wizard (Option A)
    # ------------------------------------------------------------------

    def _open_wizard(self, step: str = "A0") -> None:
        if self.wizard_dialog is None:
            self.wizard_dialog = ft.AlertDialog(modal=True)
            self.page.overlay.append(self.wizard_dialog)
        self.wizard_dialog.open = True
        self._wizard_go(step)

    def _close_wizard(self, e=None) -> None:
        if self.wizard_dialog is not None and self.wizard_dialog.open:
            self.wizard_dialog.open = False
            self._safe_update()

    def _wizard_text(self, value: str, bold: bool = False, mono: bool = False) -> ft.Text:
        return ft.Text(
            value=value,
            size=app_config.BODY_SIZE,
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.BOLD if bold else None,
            font_family="monospace" if mono else None,
            selectable=True,
        )

    def _wizard_go(self, step: str) -> None:
        """Render wizard step A0-A3 into the dialog."""
        self.wizard_step = step
        self.wizard_connect_button = None
        cancel = ft.TextButton(text="Cancel", on_click=self._close_wizard)

        if step == "A0":
            title = "One-time setup (about 2 minutes)"
            body = [self._wizard_text(
                "Spotify only lets apps talk to a handful of people each \u2014 so "
                "instead of sharing one app with everyone, you'll create your own "
                "private one. It's free, and nobody else can use it. "
                "You'll need Spotify Premium."
            )]
            actions = [
                cancel,
                ft.TextButton(text="I don't have Premium", on_click=self._on_no_premium),
                AppButton(text="Let's do it", primary=True,
                          on_click=lambda e: self._wizard_go("A1")),
            ]
        elif step == "A1":
            title = "1. Create your app on Spotify"
            self._open_url(DASHBOARD_URL)
            self._on_copy_redirect()
            body = [
                self._wizard_text("Spotify's dashboard just opened in your browser. "
                                  "Click Create app and fill in:"),
                self._wizard_text("\u2022 App name \u2014 anything, e.g. My Playlist Mover"),
                self._wizard_text("\u2022 Redirect URI \u2014 paste this exactly "
                                  "(already copied to your clipboard):"),
                ft.Row(controls=[
                    self._wizard_text(REDIRECT_URI, bold=True, mono=True),
                    ft.IconButton(icon=ft.Icons.CONTENT_COPY, tooltip="Copy",
                                  on_click=self._on_copy_redirect),
                ]),
                self._wizard_text("\u2022 Which API/SDKs \u2014 tick Web API"),
                self._wizard_text("\u2022 Agree to the terms, then click Save"),
            ]
            actions = [
                cancel,
                ft.TextButton(text="Open it again", on_click=self._on_open_dashboard),
                AppButton(text="Done \u2014 I created it", primary=True,
                          on_click=lambda e: self._wizard_go("A2")),
            ]
        elif step == "A2":
            title = "2. Paste your Client ID"
            saved = (user_config.get_spotify_client_id()
                     or self._last_attempted_client_id or "")
            self.client_id_field = AppTextField(
                label="Client ID", value=saved, on_change=self._on_client_id_change,
                autofocus=True, text_style=ft.TextStyle(font_family="monospace"),
            )
            self.client_id_helper = ft.Text(value="", size=app_config.CAPTION_SIZE)
            self.wizard_connect_button = AppButton(
                text="Connect", primary=True, disabled=True,
                on_click=self._on_wizard_connect,
            )
            body = [
                self._wizard_text(
                    "On your new app's page, click Settings. Copy the Client ID "
                    "(a 32-character code) and paste it here. You do NOT need the "
                    "Client Secret."
                ),
                self.client_id_field,
                self.client_id_helper,
            ]
            actions = [cancel, self.wizard_connect_button]
            self._validate_client_id_field()
        else:  # A3
            title = "3. Log in on Spotify"
            body = [
                ft.ProgressRing(width=32, height=32),
                self._wizard_text(
                    "Spotify opened in your browser. Log in and click Agree. "
                    "We'll finish here automatically."
                ),
                self._wizard_text(
                    "If Spotify shows an error page instead, click Cancel and check "
                    "your Client ID."
                ),
            ]
            actions = [ft.TextButton(text="Cancel", on_click=self.cancel_spotify_login)]

        self.wizard_dialog.title = ft.Text(
            value=title, size=app_config.HEADING_SIZE_SMALL,
            weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE,
        )
        self.wizard_dialog.content = ft.Column(controls=body, tight=True, spacing=10, width=460)
        self.wizard_dialog.actions = actions
        self._safe_update()

    def _on_no_premium(self, e=None) -> None:
        self._close_wizard()
        self._set_spotify_error("premium")

    def _validate_client_id_field(self) -> bool:
        """Validate the pasted Client ID (trimmed) and update helper + button."""
        value = user_config.clean_client_id(self.client_id_field.value)
        if not value:
            self.client_id_valid = False
            self.client_id_helper.value = ""
        elif user_config.is_valid_client_id(value):
            self.client_id_valid = True
            self.client_id_helper.value = "\u2713 Looks right"
            self.client_id_helper.color = app_config.SUCCESS_COLOR
        else:
            self.client_id_valid = False
            self.client_id_helper.value = CLIENT_ID_INVALID_HELP
            self.client_id_helper.color = app_config.ERROR_COLOR
        if self.wizard_connect_button is not None:
            self.wizard_connect_button.disabled = not self.client_id_valid
        return self.client_id_valid

    def _on_client_id_change(self, e=None) -> None:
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

    def _handle_disconnect(self, is_spotify: bool) -> None:
        """Handle service disconnection.
        
        Args:
            is_spotify (bool): Whether disconnecting Spotify (True) or YouTube (False).
        """
        service_name = "Spotify" if is_spotify else "YouTube Music"
        
        def do_disconnect():
            logger.info(f"Disconnecting {service_name}")
            
            if is_spotify:
                self.spotify_client = None
                self.spotify_authenticated = False
                self.spotify_name = None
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
                if self.token_manager is not None:
                    try:
                        self.token_manager.clear_youtube_token()
                    except Exception as ex:
                        logger.warning(f"Could not clear YouTube session: {ex}")
            
            # Update UI
            self._update_card_state(is_spotify, False)
            
            logger.info(f"{service_name} disconnected")
        
        # Confirm disconnection
        self.show_confirmation(
            f"Are you sure you want to disconnect from {service_name}?",
            title=f"Disconnect {service_name}",
            on_confirm=do_disconnect,
            confirm_text="Disconnect",
            cancel_text="Cancel"
        )
    
    def on_continue_click(self, e) -> None:
        """Handle continue button click.
        
        Navigates to playlist selection screen if both services are authenticated.
        
        Args:
            e: Flet event object.
        """
        if not (self.spotify_authenticated and self.youtube_authenticated):
            self.show_error(
                "Please connect both Spotify and YouTube Music to continue.",
                title="Authentication Required"
            )
            return
        
        logger.info("Both services authenticated, proceeding to playlist selection")
        
        # Store clients in app state
        self.app_state['spotify_client'] = self.spotify_client
        self.app_state['youtube_client'] = self.youtube_client
        self.app_state['token_manager'] = self.token_manager
        
        # Navigate to PlaylistSelectionScreen
        from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
        self.navigate_to(PlaylistSelectionScreen, show_back=True, progress_text="Step 2 of 5")
