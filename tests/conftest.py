"""Suite-wide guards."""

import os

# initialize_app_state() starts the capture hub; tests must never open an IPC
# listener or write run/ files under the real home directory.
os.environ.setdefault("PLAYLIST_MIGRATOR_NO_HUB", "1")

import pytest


@pytest.fixture(autouse=True)
def _ui_background_work_runs_inline(monkeypatch):
    """Screens hand slow work (e.g. the Spotify browser login) to
    welcome_screen.run_in_background(). Run it inline in tests so assertions see
    the finished state; test_spotify_login checks the real thread separately."""
    import src.ui.screens.welcome_screen as ws
    if hasattr(ws, "run_in_background"):
        monkeypatch.setattr(ws, "run_in_background", lambda fn: fn())


@pytest.fixture(autouse=True)
def _never_touch_the_real_legacy_spotify_token(tmp_path, monkeypatch):
    """TokenManager imports-then-deletes ~/.spotify_cache on construction; tests
    must never reach the real one."""
    from src.auth.token_manager import TokenManager
    monkeypatch.setattr(TokenManager, "LEGACY_SPOTIFY_CACHE",
                        str(tmp_path / "legacy_spotify_cache_isolated"))
