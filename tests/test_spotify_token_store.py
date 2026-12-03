"""The Spotify token must survive its whole lifecycle, encrypted at rest.

First real-machine run after the login-hang fix: login succeeded, then
"Spotify needs you to log in again". TokenManager encrypted the plaintext token
file and DELETED it (after login), or decrypted it to a temp file that it deleted
(on launch), while the returned client still read from that file. Every later API
call found no token. Before the reauth guard, spotipy silently re-ran its own
browser login instead: the "sign-in pops up on every launch" and the stray
listeners on port 29317, plus a plaintext token left at ~/.spotify_cache.

These tests use the REAL spotipy auth manager and REAL encryption; only the
network (token endpoint, /me) and the browser are faked.
"""

import json
import os
import time
from unittest.mock import Mock, patch

import pytest
import spotipy

from src.auth.spotify_auth import SpotifyAuthenticator
from src.auth.token_manager import TokenManager
from src.utils.encryption import decrypt_json_file, generate_key

SCOPES = " ".join(SpotifyAuthenticator.REQUIRED_SCOPES.split(","))
CLIENT_ID = "0123456789abcdef0123456789abcdef"


def _token_response(access="ACCESS", refresh="REFRESH"):
    resp = Mock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"access_token": access, "token_type": "Bearer",
                              "expires_in": 3600, "refresh_token": refresh, "scope": SCOPES}
    return resp


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home: tokens dir + the legacy plaintext path, never the real one."""
    monkeypatch.setattr(TokenManager, "TOKENS_DIR", str(tmp_path / "tokens"))
    monkeypatch.setattr(TokenManager, "LEGACY_SPOTIFY_CACHE", str(tmp_path / ".spotify_cache"),
                        raising=False)
    return tmp_path


def _manager(home, key):
    with patch("src.auth.token_manager.ensure_master_key", return_value=key):
        tm = TokenManager(spotify_client_id=CLIENT_ID)
    tm.spotify_auth.cache_path = str(home / "plain_cache_must_not_be_used")
    return tm


def _login(tm):
    with patch.object(SpotifyAuthenticator, "_browser_login", return_value="CODE"), \
         patch("requests.Session.post", return_value=_token_response()), \
         patch.object(spotipy.Spotify, "current_user", return_value={"id": "u"}):
        return tm.authenticate_spotify()


def test_client_from_login_keeps_working_after_login(home):
    """What every later API call does: ask the auth manager for the token."""
    tm = _manager(home, generate_key())
    client = _login(tm)
    assert client.auth_manager.get_access_token() == "ACCESS"


def test_client_restored_on_relaunch_keeps_working(home):
    key = generate_key()
    _login(_manager(home, key))

    relaunched = _manager(home, key)  # same key, same encrypted store
    with patch.object(spotipy.Spotify, "current_user", return_value={"id": "u"}):
        client = relaunched.get_spotify_client()
    assert client is not None
    assert client.auth_manager.get_access_token() == "ACCESS"


def test_token_is_never_written_to_disk_in_plaintext(home):
    key = generate_key()
    _login(_manager(home, key))

    for path in home.rglob("*"):
        if path.is_file():
            assert b"ACCESS" not in path.read_bytes(), f"plaintext token in {path}"
    enc = home / "tokens" / ".spotify_cache.enc"
    assert decrypt_json_file(str(enc), key)["access_token"] == "ACCESS"


def test_refreshed_token_is_saved_encrypted(home):
    """An hours-long migration outlives the 1-hour token; the refresh must persist."""
    key = generate_key()
    tm = _manager(home, key)
    client = _login(tm)
    enc = home / "tokens" / ".spotify_cache.enc"
    expired = decrypt_json_file(str(enc), key)
    expired["expires_at"] = int(time.time()) - 10
    tm.spotify_auth.cache_handler.save_token_to_cache(expired)

    with patch("requests.Session.post", return_value=_token_response(access="ACCESS2")):
        assert client.auth_manager.get_access_token() == "ACCESS2"
    assert decrypt_json_file(str(enc), key)["access_token"] == "ACCESS2"


def test_unreadable_saved_token_reads_as_signed_out(home):
    """A corrupt file or a changed key means 'log in again', never a crash."""
    tm = _manager(home, generate_key())
    enc = home / "tokens" / ".spotify_cache.enc"
    enc.parent.mkdir(parents=True, exist_ok=True)
    enc.write_bytes(b"not a fernet token")
    assert tm.spotify_auth.cache_handler.get_cached_token() is None


def test_legacy_plaintext_token_is_imported_then_deleted(home):
    """Earlier builds left a plaintext token at ~/.spotify_cache."""
    key = generate_key()
    legacy = home / ".spotify_cache"
    legacy.write_text(json.dumps({"access_token": "OLD", "token_type": "Bearer",
                                  "expires_in": 3600, "refresh_token": "R",
                                  "scope": SCOPES, "expires_at": int(time.time()) + 3600}))
    tm = _manager(home, key)
    assert not legacy.exists()
    assert tm.spotify_auth.cache_handler.get_cached_token()["access_token"] == "OLD"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_encrypted_token_file_is_private(home):
    _login(_manager(home, generate_key()))
    enc = home / "tokens" / ".spotify_cache.enc"
    assert (enc.stat().st_mode & 0o777) == 0o600


def _me_response():
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"id": "u1", "display_name": "Sam", "product": "premium"}
    resp.headers = {}
    resp.text = "{}"
    return resp


def test_connect_then_relaunch_through_the_real_ui_and_token_manager(home, monkeypatch):
    """The exact path that failed on Windows, with nothing in between mocked:
    WelcomeScreen -> real TokenManager -> real spotipy client -> /me. Then a
    relaunch: a fresh screen must restore the connection silently."""
    import flet as ft
    from config import app_config
    from src.ui.screens.welcome_screen import WelcomeScreen
    from src.utils import user_config

    monkeypatch.setattr(app_config, "APP_DATA_DIR", str(home))
    key = generate_key()

    def new_screen():
        page = Mock(spec=ft.Page)
        page.overlay = []
        page.controls = Mock()
        screen = WelcomeScreen(page, {})
        screen.build()
        return screen

    user_config.set_spotify_client_id(CLIENT_ID)
    with patch("src.auth.token_manager.ensure_master_key", return_value=key), \
         patch.object(SpotifyAuthenticator, "_browser_login", return_value="CODE"), \
         patch("requests.Session.post", return_value=_token_response()), \
         patch("requests.Session.request", return_value=_me_response()):
        first = new_screen()
        first.on_spotify_connect_click(None)
        assert first.spotify_error_kind is None, first.spotify_error_kind
        assert first.spotify_authenticated is True
        assert first.spotify_name == "Sam"

        relaunched = new_screen()
        relaunched.restore_session()
        assert relaunched.spotify_authenticated is True
