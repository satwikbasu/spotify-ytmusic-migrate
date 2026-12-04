"""Spotify OAuth 2.0 Authentication Module.

This module authenticates against the Spotify Web API using the
Authorization Code flow **with PKCE** (RFC 7636). PKCE is a public-client
flow: it needs only a Client ID, never a client secret, so the user can bring
their own Spotify app (CONTEXT_CONTRACT.md §4.2, Option A) without ever
handling a secret.

Redirect URI handling (CONTEXT_CONTRACT.md §4.2):
    The user registers the fixed loopback URI ``http://127.0.0.1:29317/callback``
    in the Spotify dashboard and the app always listens on that port. A
    port-less URI cannot be used: Spotify's docs allow it, but the dashboard
    refuses to save it ("not secure"). ``localhost`` is forbidden by Spotify
    (Nov 2025); only the IP literal is used.
"""

import os
import secrets
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Optional
from urllib.parse import urlsplit

import spotipy
from spotipy.oauth2 import RequestHandler, SpotifyOauthError, SpotifyPKCE
import requests.exceptions
import logging

logger = logging.getLogger(__name__)


LOOPBACK_HOST = "127.0.0.1"
# Below every OS ephemeral range (Windows/macOS 49152+, Linux 32768+), so another
# program is unlikely to hold it. Changing it means every user re-registers.
REDIRECT_PORT = 29317
REDIRECT_URI = f"http://{LOOPBACK_HOST}:{REDIRECT_PORT}/callback"

# How long to wait for the browser login before giving up (UX_FLOW §2.2, A3).
# Spotify shows its own error page for a wrong Client ID and never redirects
# back, so without a limit the app would wait forever.
# Signing in to Spotify (password, e-mailed code) can take a while.
LOGIN_TIMEOUT_SECONDS = 300
# After a login ends by timeout or Cancel, a late click on Spotify's Agree
# lands on this address; answer it with a page instead of a browser error.
LATE_PAGE_SECONDS = 600
_POLL_SECONDS = 0.25

# Windows only. There, SO_REUSEADDR lets a SECOND process bind a port that is
# already in use, so a stale instance could receive the redirect. Exclusive use
# makes a busy port fail loudly instead.
_EXCLUSIVE_ADDR_USE = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)


TOKEN_URL = "https://accounts.spotify.com/api/token"


def client_id_exists(client_id: str, redirect_uri: str, timeout: float = 8.0) -> Optional[bool]:
    """Ask Spotify whether ``client_id`` is a real app, before the browser opens.

    A wrong ID is otherwise only reported on Spotify's own page after sign-in,
    so the app waited the whole login timeout (a release test hit 3 minutes).
    Redeeming a dummy code answers ``invalid_client`` for an unknown app and
    ``invalid_grant`` for a real one; no account, secret or user data is
    involved. Returns True/False, or None when the answer is unclear (offline,
    timeout, anything unexpected): then the normal login simply proceeds.
    """
    try:
        import requests
        resp = requests.post(TOKEN_URL, timeout=timeout, data={
            "grant_type": "authorization_code", "code": "client-id-check",
            "redirect_uri": redirect_uri, "client_id": client_id,
            "code_verifier": "c" * 43,
        })
        error = (resp.json() or {}).get("error")
    except Exception as e:  # noqa: BLE001 - never block a login on the check
        logger.debug(f"Client ID check skipped: {type(e).__name__}")
        return None
    if error == "invalid_client":
        return False
    if error in ("invalid_grant", "invalid_request"):
        return True
    return None


class SpotifyLoginCancelled(Exception):
    """The user clicked Cancel while the browser login was pending."""


class SpotifyLoginTimeout(Exception):
    """The browser login did not complete in time (often a wrong Client ID)."""


class SpotifyLoginStateError(Exception):
    """The redirect carried a state that this login did not issue."""


class SpotifyReauthRequired(Exception):
    """The saved login is missing or no longer valid; the user must click Connect."""


def _refuse_interactive_login(*args, **kwargs):
    """Stand-in for spotipy's interactive login, installed on every auth manager.

    Without it, any API call made with an invalid saved token makes spotipy start
    its own login: a surprise browser pop-up with a listener that never closes
    (open_browser=True), or a terminal input() prompt that freezes the GUI
    (open_browser=False). Only an explicit Connect click may start a login, via
    SpotifyAuthenticator._browser_login().
    """
    raise SpotifyReauthRequired(
        "Spotify needs you to log in again: the saved login is missing or no longer valid"
    )


class _CallbackServer(HTTPServer):
    allow_reuse_address = False  # set per-OS in server_bind

    def server_bind(self):
        if _EXCLUSIVE_ADDR_USE is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, _EXCLUSIVE_ADDR_USE, 1)
        else:
            # POSIX: only skips TIME_WAIT left by the previous login's requests;
            # two live sockets can still never share the port.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()


LATE_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Playlist Migrator</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#FCF8F4;color:#1E1B18;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
@media (prefers-color-scheme:dark){body{background:#151311;color:#E9E1DA}}
main{max-width:420px;padding:32px;text-align:center}h1{font-size:22px;margin:0 0 8px}
p{margin:0;opacity:.8}</style></head><body><main>
<h1>This sign-in timed out</h1>
<p>Go back to Playlist Migrator and click Try again. You can close this tab.</p>
</main></body></html>"""


class _LatePageHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        body = LATE_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep app.log free of request lines
        pass


_late_lock = threading.Lock()
_late_server: Optional[HTTPServer] = None


def _start_late_page(port: int) -> None:
    """Answer the login address with LATE_PAGE for LATE_PAGE_SECONDS."""
    global _late_server
    with _late_lock:
        if _late_server is not None:
            return
        try:
            server = HTTPServer((LOOPBACK_HOST, port), _LatePageHandler)
        except OSError:
            return  # port taken: nothing to do
        _late_server = server
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5},
                     name="spotify-late-page", daemon=True).start()
    timer = threading.Timer(LATE_PAGE_SECONDS, _stop_late_page)
    timer.daemon = True
    timer.start()


def _stop_late_page() -> None:
    """Free the login address (a new login is about to bind it)."""
    global _late_server
    with _late_lock:
        server, _late_server = _late_server, None
    if server is not None:
        try:
            server.shutdown()
            server.server_close()
        except Exception:  # noqa: BLE001
            pass


class LoopbackCallback:
    """Listen on 127.0.0.1 for Spotify's OAuth redirect, with timeout and cancel.

    Replaces spotipy's listener, which handled exactly one request with no
    timeout (a favicon fetch could consume it) and never closed its socket.
    Binding happens in the constructor, so a busy port fails before the browser
    opens. Use as a context manager so the socket is always released.
    """

    def __init__(self, port: int):
        _stop_late_page()  # a previous login's late page holds the port
        self._server = _CallbackServer((LOOPBACK_HOST, port), RequestHandler)
        self._server.timeout = _POLL_SECONDS
        self._server.auth_code = None
        self._server.error = None
        self._server.state = None
        self._server.auth_token_form = None
        self.port = self._server.server_address[1]

    def wait(self, state: str, timeout: float = LOGIN_TIMEOUT_SECONDS,
             cancel_event: Optional[threading.Event] = None) -> str:
        """Return the authorization code, or raise on timeout/cancel/error."""
        deadline = time.monotonic() + timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SpotifyLoginCancelled("Spotify login cancelled")
            if time.monotonic() >= deadline:
                raise SpotifyLoginTimeout(f"Spotify login timed out after {int(timeout)} seconds")
            self._server.handle_request()  # returns after _POLL_SECONDS if idle
            if self._server.error is not None:
                raise SpotifyOauthError(f"Received error from OAuth server: {self._server.error}")
            if self._server.auth_code:
                if self._server.state != state:
                    raise SpotifyLoginStateError("Spotify login rejected: unexpected state")
                return self._server.auth_code
            # Anything else (favicon, prefetch) is ignored; keep listening.

    def close(self) -> None:
        self._server.server_close()

    def __enter__(self) -> "LoopbackCallback":
        return self

    def __exit__(self, exc_type, *exc) -> None:
        self.close()
        if exc_type is not None and issubclass(exc_type, (SpotifyLoginTimeout, SpotifyLoginCancelled)):
            _start_late_page(self.port)


class SpotifyAuthenticator:
    """Handles Spotify Authorization Code + PKCE authentication and token caching.

    Attributes:
        client_id (str): Spotify application client ID (the only credential).
        client_secret (Optional[str]): Accepted for backward compatibility and
            ignored - PKCE never sends a secret.
        registered_redirect_uri (str): The URI registered in the dashboard;
            ``REDIRECT_URI`` (fixed port 29317) by default.
        redirect_uri (str): The URI handed to the OAuth manager (identical to
            ``registered_redirect_uri``).
        scope (str): Comma-separated list of Spotify API scopes.
        cache_path (str): Path to the plaintext token cache. TokenManager
            encrypts this file at rest immediately after authentication.
    """

    # spotipy splits a scope string on commas (normalize_scope); keep that form.
    # user-read-private is what makes /me include `product` (Premium check);
    # without it every paying user looks like a Free account.
    REQUIRED_SCOPES = ("playlist-read-private,playlist-read-collaborative,"
                       "user-library-read,user-read-private")
    DEFAULT_REDIRECT_URI = REDIRECT_URI
    MAX_RETRIES = 4

    def __init__(
        self,
        client_id: str,
        client_secret: Optional[str] = None,
        redirect_uri: Optional[str] = None,
    ):
        """Initialize the Spotify authenticator.

        Args:
            client_id (str): Spotify application client ID from the user's own
                app in the Spotify Developer Dashboard.
            client_secret (Optional[str]): Ignored. Kept so existing callers
                that still pass it keep working; PKCE does not use a secret.
            redirect_uri (Optional[str]): Registered redirect URI, which must
                include a port. Defaults to ``REDIRECT_URI``.

        Raises:
            ValueError: If client_id is empty or None.
        """
        if not client_id or not str(client_id).strip():
            raise ValueError("Spotify Client ID is required")

        self.client_id = str(client_id).strip()
        self.client_secret = client_secret  # unused with PKCE
        self.registered_redirect_uri = redirect_uri or self.DEFAULT_REDIRECT_URI
        self.redirect_uri: str = self.registered_redirect_uri
        self.scope = self.REQUIRED_SCOPES
        self.cache_path = os.path.expanduser("~/.spotify_cache")
        # When set (TokenManager does), the token lives only in this encrypted
        # store and cache_path is unused.
        self.cache_handler = None

        self._sp_oauth: Optional[SpotifyPKCE] = None

    def _get_oauth_manager(self) -> SpotifyPKCE:
        """Get or create the SpotifyPKCE manager instance.

        Returns:
            SpotifyPKCE: Configured PKCE auth manager.
        """
        if self._sp_oauth is None:
            storage = ({"cache_handler": self.cache_handler} if self.cache_handler is not None
                       else {"cache_path": self.cache_path})
            self._sp_oauth = SpotifyPKCE(
                client_id=self.client_id,
                redirect_uri=self.redirect_uri,
                scope=self.scope,
                open_browser=False,  # we open it ourselves (_browser_login)
                **storage,
            )
            # API calls must never start a login (see _refuse_interactive_login).
            self._sp_oauth._get_auth_response = _refuse_interactive_login
        return self._sp_oauth

    def _browser_login(self, oauth_manager: SpotifyPKCE,
                       cancel_event: Optional[threading.Event],
                       timeout: float) -> str:
        """Open Spotify's login page and wait for the redirect's code.

        The listener binds before the browser opens, so a busy port fails at
        once and the redirect can never arrive before we are listening.
        """
        port = urlsplit(self.redirect_uri).port or REDIRECT_PORT
        state = secrets.token_urlsafe(16)
        with LoopbackCallback(port) as callback:
            webbrowser.open(oauth_manager.get_authorize_url(state=state))
            return callback.wait(state=state, timeout=timeout, cancel_event=cancel_event)

    def authenticate(self, cancel_event: Optional[threading.Event] = None,
                     timeout: float = LOGIN_TIMEOUT_SECONDS) -> spotipy.Spotify:
        """Authenticate with Spotify and return an authenticated client.

        Uses a cached token when one exists, otherwise opens the user's browser
        for the PKCE authorization flow and receives the code on the loopback
        callback server. Network failures are retried with exponential backoff
        (1s, 2s, 4s, 8s; max 4 attempts); the browser login itself is never
        repeated by a retry.

        Args:
            cancel_event: Set it to abandon a pending browser login.
            timeout: Seconds to wait for the browser login before giving up.

        Returns:
            spotipy.Spotify: An authenticated Spotify client instance.

        Raises:
            spotipy.SpotifyException: If the user denies authorization or the
                Client ID / redirect URI is rejected.
            RuntimeError: If authentication fails after maximum retry attempts
                or an unexpected error occurs.
        """
        retry_count = 0
        last_exception = None
        code: Optional[str] = None

        while retry_count < self.MAX_RETRIES:
            try:
                oauth_manager = self._get_oauth_manager()

                token_info = oauth_manager.get_cached_token()

                if not token_info:
                    # No cached token: browser login once, then exchange the code.
                    if code is None:
                        code = self._browser_login(oauth_manager, cancel_event, timeout)
                    token_info = oauth_manager.get_access_token(code=code, check_cache=False)

                if not token_info:
                    raise spotipy.SpotifyException(
                        http_status=401,
                        code=-1,
                        msg="User denied authorization or authentication failed"
                    )

                sp = spotipy.Spotify(auth_manager=oauth_manager)

                # Verify authentication by making a test API call
                sp.current_user()

                return sp

            except spotipy.SpotifyException as e:
                # Don't retry on authorization errors (user denied, bad client id)
                if e.http_status in [401, 403]:
                    raise spotipy.SpotifyException(
                        http_status=e.http_status,
                        code=e.code,
                        msg=f"Spotify authentication failed: {e.msg}. "
                            f"Check the Client ID and that {self.registered_redirect_uri} "
                            f"is registered as a redirect URI, then grant authorization."
                    ) from e

                last_exception = e
                retry_count += 1

            except requests.exceptions.RequestException as e:
                last_exception = e
                retry_count += 1

            except (SpotifyLoginCancelled, SpotifyLoginTimeout, SpotifyLoginStateError,
                    SpotifyReauthRequired):
                raise  # the user's answer, not a transient failure: never retry

            except Exception as e:
                raise RuntimeError(f"Unexpected error during Spotify authentication: {str(e)}") from e

            if retry_count < self.MAX_RETRIES:
                delay = 2 ** (retry_count - 1)
                print(f"Authentication attempt {retry_count} failed. Retrying in {delay}s...")
                time.sleep(delay)

        raise RuntimeError(
            f"Spotify authentication failed after {self.MAX_RETRIES} attempts. "
            f"Last error: {str(last_exception)}"
        ) from last_exception

    def is_authenticated(self) -> bool:
        """Check if a valid cached authentication token exists.

        Returns:
            bool: True if a valid cached token exists, False otherwise.
        """
        try:
            oauth_manager = self._get_oauth_manager()
            token_info = oauth_manager.get_cached_token()

            if token_info is None:
                return False

            # validate_token refreshes an expired token when a refresh token
            # is available and returns None when it cannot.
            return oauth_manager.validate_token(token_info) is not None

        except Exception:
            return False

    def clear_cache(self) -> None:
        """Remove cached Spotify credentials from disk.

        Note:
            This method does not raise an error if the cache file doesn't exist.
        """
        try:
            if os.path.exists(self.cache_path):
                os.remove(self.cache_path)
                print(f"Spotify cache cleared: {self.cache_path}")
            else:
                print("No Spotify cache found to clear")
        except OSError as e:
            print(f"Warning: Failed to clear Spotify cache: {str(e)}")

        # Reset the auth manager so the next use re-resolves the port too
        self._sp_oauth = None
