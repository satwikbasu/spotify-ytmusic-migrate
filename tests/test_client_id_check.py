"""A wrong Client ID is reported at once, not after the 3-minute login timeout.

Measured against Spotify: redeeming a dummy code answers invalid_client for an
unknown app and invalid_grant for a real one."""

from unittest.mock import Mock, patch

import pytest

import src.auth.spotify_auth as spotify_auth

# Captured at import, before the autouse conftest fixture stubs it per test.
REAL_CHECK = spotify_auth.client_id_exists


def _answer(payload=None, exc=None):
    resp = Mock()
    resp.json.return_value = payload
    return patch("requests.post", side_effect=exc) if exc else patch("requests.post", return_value=resp)


@pytest.fixture
def check():
    return REAL_CHECK


@pytest.mark.parametrize("payload,expected", [
    ({"error": "invalid_client", "error_description": "Failed to get client"}, False),
    ({"error": "invalid_grant", "error_description": "Invalid authorization code"}, True),
    ({"error": "something_new"}, None),
])
def test_spotify_answers(check, payload, expected):
    with _answer(payload):
        assert check("0" * 32, "http://127.0.0.1:29317/callback") is expected


def test_offline_never_blocks_the_login(check):
    import requests
    with _answer(exc=requests.exceptions.ConnectionError("offline")):
        assert check("0" * 32, "http://127.0.0.1:29317/callback") is None


def test_a_wrong_id_fails_fast_without_opening_the_browser(monkeypatch):
    from src.ui.screens.welcome_screen import WelcomeScreen
    import flet as ft
    page = Mock(spec=ft.Page)
    page.controls, page.overlay = Mock(), []
    s = WelcomeScreen(page, {})
    s.build()
    monkeypatch.setattr(spotify_auth, "client_id_exists", lambda *a, **k: False)
    s.token_manager = Mock()
    s._token_manager_client_id = "0" * 32
    s._spotify_cancel = Mock()
    with patch.object(s, "_initialize_token_manager", return_value=True):
        s._spotify_login_worker()
    s.token_manager.authenticate_spotify.assert_not_called()
    assert s.spotify_error_kind == "invalid_client"
