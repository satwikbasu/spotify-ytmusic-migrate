"""Spotify browser login must never hang: timeout, cancel, robust loopback.

First real-machine audit: a wrong Client ID left the app "waiting for you in your
browser" forever. Spotify shows its own error page and never redirects back, and
spotipy's listener handled exactly one request with no timeout. The bad ID was
also saved before it worked, so every relaunch hung again.
"""

import socket
import threading
import time
import urllib.request
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.auth import spotify_auth
from src.auth.spotify_auth import (LoopbackCallback, SpotifyAuthenticator,
                                   SpotifyLoginCancelled, SpotifyLoginTimeout)
from src.ui.screens import welcome_screen as ws
from src.ui.screens.welcome_screen import WelcomeScreen, classify_spotify_error
from src.utils import user_config

GOOD_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def temp_home(tmp_path, monkeypatch):
    """Never touch the real ~/.playlist_migrator (user_config writes there)."""
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", str(tmp_path))
    return tmp_path


def _get_later(port, path, delay=0.1):
    """Simulate the browser hitting the loopback callback."""
    def go():
        time.sleep(delay)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5).read()
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


# ---------------------------------------------------------------- loopback

def test_wait_times_out_instead_of_hanging():
    with LoopbackCallback(0) as cb:
        started = time.monotonic()
        with pytest.raises(SpotifyLoginTimeout):
            cb.wait(state="s", timeout=0.4)
        assert time.monotonic() - started < 3


def test_wait_can_be_cancelled():
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    with LoopbackCallback(0) as cb:
        with pytest.raises(SpotifyLoginCancelled):
            cb.wait(state="s", timeout=30, cancel_event=cancel)


def test_stray_request_does_not_consume_the_login():
    """spotipy handled exactly one request; a favicon fetch used it up."""
    with LoopbackCallback(0) as cb:
        _get_later(cb.port, "/favicon.ico", delay=0.05)
        _get_later(cb.port, "/callback?code=THE_CODE&state=s1", delay=0.3)
        assert cb.wait(state="s1", timeout=5) == "THE_CODE"


def test_forged_state_is_rejected():
    with LoopbackCallback(0) as cb:
        _get_later(cb.port, "/callback?code=X&state=attacker")
        with pytest.raises(Exception, match="(?i)state"):
            cb.wait(state="mine", timeout=5)


def test_user_denying_access_is_reported():
    with LoopbackCallback(0) as cb:
        _get_later(cb.port, "/callback?error=access_denied&state=s")
        with pytest.raises(Exception, match="access_denied"):
            cb.wait(state="s", timeout=5)


def test_port_is_released_after_wait():
    """spotipy never closed its socket: stale processes kept port 29317."""
    with LoopbackCallback(0) as cb:
        port = cb.port
        with pytest.raises(SpotifyLoginTimeout):
            cb.wait(state="s", timeout=0.2)
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))  # must not raise


def test_busy_port_fails_fast():
    with socket.socket() as hog:
        hog.bind(("127.0.0.1", 0))
        hog.listen()
        with pytest.raises(OSError):
            LoopbackCallback(hog.getsockname()[1])


# ---------------------------------------------------------- authenticator

def test_authenticate_uses_own_listener_and_exchanges_the_code(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    auth = SpotifyAuthenticator(client_id="abc", redirect_uri=f"http://127.0.0.1:{port}/callback")
    auth.cache_path = str(tmp_path / ".spotify_cache")

    def fake_browser(url):
        state = url.split("state=")[1]
        _get_later(port, f"/callback?code=REAL_CODE&state={state}")
        return True

    with patch.object(spotify_auth, "SpotifyPKCE") as pkce_cls, \
         patch.object(spotify_auth.webbrowser, "open", side_effect=fake_browser), \
         patch.object(spotify_auth.spotipy, "Spotify") as sp_cls:
        pkce = pkce_cls.return_value
        pkce.get_cached_token.return_value = None
        pkce.get_authorize_url.side_effect = lambda state=None: f"https://accounts/authorize?state={state}"
        pkce.get_access_token.return_value = "token"
        sp_cls.return_value.current_user.return_value = {"id": "u"}
        auth.authenticate(timeout=5)

    pkce.get_access_token.assert_called_once_with(code="REAL_CODE", check_cache=False)


def test_authenticate_timeout_is_not_retried(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    auth = SpotifyAuthenticator(client_id="abc", redirect_uri=f"http://127.0.0.1:{port}/callback")
    auth.cache_path = str(tmp_path / ".spotify_cache")
    with patch.object(spotify_auth, "SpotifyPKCE") as pkce_cls, \
         patch.object(spotify_auth.webbrowser, "open", return_value=True) as browser:
        pkce_cls.return_value.get_cached_token.return_value = None
        pkce_cls.return_value.get_authorize_url.return_value = "https://accounts/authorize"
        with pytest.raises(SpotifyLoginTimeout):
            auth.authenticate(timeout=0.3)
    browser.assert_called_once()  # one browser tab, not one per retry


# ------------------------------------------------------------------- UI

@pytest.fixture
def screen():
    page = Mock(spec=ft.Page)
    page.overlay = []
    page.controls = Mock()
    s = WelcomeScreen(page, {})
    s.build()
    return s


def _me(product="premium"):
    c = Mock()
    c.current_user.return_value = {"display_name": "Sam", "id": "u1", "product": product}
    return c


@patch.object(ws, "TokenManager")
def test_wizard_does_not_save_client_id_when_login_fails(tm_cls, screen):
    tm_cls.return_value.authenticate_spotify.side_effect = SpotifyLoginTimeout("Spotify login timed out")
    screen._open_wizard("A2")
    screen.client_id_field.value = GOOD_ID
    screen._on_wizard_connect()
    assert user_config.get_spotify_client_id() is None


@patch.object(ws, "TokenManager")
def test_wizard_saves_client_id_after_successful_login(tm_cls, screen):
    tm_cls.return_value.authenticate_spotify.return_value = _me()
    screen._open_wizard("A2")
    screen.client_id_field.value = GOOD_ID
    screen._on_wizard_connect()
    assert user_config.get_spotify_client_id() == GOOD_ID
    assert tm_cls.call_args.kwargs.get("spotify_client_id") == GOOD_ID


def test_waiting_step_offers_cancel(screen):
    screen._open_wizard("A3")
    labels = [getattr(a, "text", None) for a in screen.wizard_dialog.actions]
    assert "Cancel" in labels
    cancel = next(a for a in screen.wizard_dialog.actions if getattr(a, "text", None) == "Cancel")
    cancel.on_click(None)
    assert screen._spotify_cancel.is_set()


@patch.object(ws, "TokenManager")
def test_login_does_not_cover_the_screen_with_a_blocking_overlay(tm_cls, screen):
    """The full-screen 'waiting' overlay hid the cards and had no way out."""
    tm_cls.return_value.authenticate_spotify.return_value = _me()
    user_config.set_spotify_client_id(GOOD_ID)
    with patch.object(screen, "show_loading") as loading:
        screen.on_spotify_connect_click(None)
    assert not any(c.args and c.args[0] is True for c in loading.call_args_list)


@patch.object(ws, "TokenManager")
def test_login_passes_a_cancel_event_to_the_engine(tm_cls, screen):
    tm_cls.return_value.authenticate_spotify.return_value = _me()
    user_config.set_spotify_client_id(GOOD_ID)
    screen.on_spotify_connect_click(None)
    kwargs = tm_cls.return_value.authenticate_spotify.call_args.kwargs
    assert isinstance(kwargs.get("cancel_event"), threading.Event)


def test_timeout_message_points_at_the_client_id():
    assert classify_spotify_error(SpotifyLoginTimeout("Spotify login timed out")) == "timed_out"
    msg, remedies = ws.SPOTIFY_ERRORS["timed_out"]
    assert "Client ID" in msg and "fix_client_id" in remedies


def test_cancel_is_classified_as_cancelled():
    assert classify_spotify_error(SpotifyLoginCancelled("Spotify login cancelled")) == "cancelled"


def test_background_runner_uses_a_daemon_thread():
    done = threading.Event()
    t = ws._start_thread(done.set)
    assert t.daemon
    assert done.wait(2)


def test_windows_binds_the_port_exclusively(monkeypatch):
    """On Windows, SO_REUSEADDR lets a second process bind the same port, so a
    stale instance could steal the redirect. Use SO_EXCLUSIVEADDRUSE there."""
    monkeypatch.setattr(spotify_auth, "_EXCLUSIVE_ADDR_USE", 99)
    fake = object.__new__(spotify_auth._CallbackServer)  # real type, no socket bound
    fake.socket = Mock()
    with patch.object(spotify_auth.HTTPServer, "server_bind"):
        spotify_auth._CallbackServer.server_bind(fake)
    fake.socket.setsockopt.assert_called_once_with(socket.SOL_SOCKET, 99, 1)
    assert spotify_auth._CallbackServer.allow_reuse_address is False


def test_api_calls_never_start_an_interactive_login(tmp_path):
    """Only the Connect click may start a login.

    With no valid saved token, an ordinary API call makes spotipy start its own
    login: a browser pop-up when open_browser=True (seen on every launch in the
    audit, holding port 29317), or an input() prompt on the terminal when it is
    False, which would freeze a GUI app. Either way it must raise instead.
    """
    from src.auth.spotify_auth import SpotifyReauthRequired
    auth = SpotifyAuthenticator(client_id="abc")
    auth.cache_path = str(tmp_path / ".spotify_cache")  # no saved token
    manager = auth._get_oauth_manager()  # the REAL spotipy SpotifyPKCE
    with patch.object(spotify_auth.webbrowser, "open") as browser, \
         patch("builtins.input") as prompt, \
         patch("spotipy.oauth2.webbrowser.open") as spotipy_browser:
        with pytest.raises(SpotifyReauthRequired):
            manager.get_access_token()
    browser.assert_not_called()
    spotipy_browser.assert_not_called()
    prompt.assert_not_called()


def test_restoring_a_stale_session_stays_silent(screen, tmp_path):
    """A returning user's invalid token leaves the card 'Not connected' quietly."""
    from src.auth.spotify_auth import SpotifyReauthRequired
    user_config.set_spotify_client_id(GOOD_ID)
    with patch.object(ws, "TokenManager") as tm_cls:
        tm = tm_cls.return_value
        tm.is_spotify_authenticated.return_value = True
        tm.get_spotify_client.return_value.current_user.side_effect = SpotifyReauthRequired("x")
        tm.is_youtube_authenticated.return_value = False
        screen.restore_session()
    assert screen.spotify_authenticated is False


@patch.object(ws, "TokenManager")
def test_cancel_from_the_card_while_login_runs_in_a_real_thread(tm_cls, screen, monkeypatch):
    """End to end with real concurrency: the login waits on a worker thread, the
    user clicks the card's Cancel on the UI thread, and the card recovers."""
    monkeypatch.setattr(ws, "run_in_background", ws._start_thread)  # undo the inline runner
    started = threading.Event()

    def blocking_login(cancel_event=None):
        started.set()
        if cancel_event.wait(5):
            raise SpotifyLoginCancelled("Spotify login cancelled")
        raise AssertionError("cancel never arrived")

    tm_cls.return_value.authenticate_spotify.side_effect = blocking_login
    user_config.set_spotify_client_id(GOOD_ID)

    screen.on_spotify_connect_click(None)          # starts the worker
    assert started.wait(2)
    assert screen.spotify_connecting is True
    assert screen.spotify_button.text == "Cancel"

    screen.on_spotify_connect_click(None)          # the card's button is now Cancel
    deadline = time.monotonic() + 3
    while screen.spotify_connecting and time.monotonic() < deadline:
        time.sleep(0.02)
    assert screen.spotify_connecting is False
    assert screen.spotify_error_kind == "cancelled"
    assert screen.spotify_authenticated is False
