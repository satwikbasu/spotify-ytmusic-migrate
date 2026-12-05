"""Suite-wide guards."""

import atexit
import os
import shutil
import tempfile

# Never touch the real home: point HOME (USERPROFILE on Windows) at a throwaway
# folder BEFORE any app module is imported, because config.app_config and
# friends resolve ~/.ferry, ~/.spotify_cache etc. at import time. Tests that
# need a specific home still pass their own (tmp_path) explicitly.
_TEST_HOME = tempfile.mkdtemp(prefix="ferry-test-home-")
os.environ["HOME"] = _TEST_HOME
os.environ["USERPROFILE"] = _TEST_HOME
atexit.register(shutil.rmtree, _TEST_HOME, True)

# initialize_app_state() starts the capture hub; tests must never open an IPC
# listener or write run/ files under the real home directory.
os.environ.setdefault("FERRY_NO_HUB", "1")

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
def _connectivity_probe_never_uses_the_network(monkeypatch):
    """The connectivity probe is a real socket connect. Tests never open one:
    the default answer is "online"; offline tests patch it themselves."""
    import src.utils.network as network
    monkeypatch.setattr(network, "internet_reachable", lambda timeout=3.0: True)


@pytest.fixture(autouse=True)
def _never_touch_the_real_legacy_spotify_token(tmp_path, monkeypatch):
    """TokenManager imports-then-deletes ~/.spotify_cache on construction; tests
    must never reach the real one."""
    from src.auth.token_manager import TokenManager
    monkeypatch.setattr(TokenManager, "LEGACY_SPOTIFY_CACHE",
                        str(tmp_path / "legacy_spotify_cache_isolated"))


# --- Keep every test away from the real OS keyring ---

import keyring
import keyring.backend
import pytest


class InMemoryKeyring(keyring.backend.KeyringBackend):
    """Dictionary-backed keyring used in place of the OS keystore."""

    priority = 1

    def __init__(self):
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


@pytest.fixture(autouse=True)
def fake_keyring():
    """Install an in-memory keyring for every test, restore afterwards."""
    previous = keyring.get_keyring()
    backend = InMemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def no_spotify_client_id_check(monkeypatch):
    """The pre-login Client ID check is a network call: off in tests unless a
    test asks for it (None = 'unclear', so the login proceeds as before)."""
    import src.auth.spotify_auth as spotify_auth
    monkeypatch.setattr(spotify_auth, "client_id_exists", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def no_anonymous_search_client(monkeypatch):
    """The signed-out search client talks to YouTube Music: off in tests (the
    signed-in mock is used instead) unless a test asks for it."""
    import src.searchers.youtube_searcher as ys
    import src.migrators.migration_manager as mm
    monkeypatch.setattr(ys, "anonymous_search_client", lambda: None)
    monkeypatch.setattr(mm, "anonymous_search_client", lambda: None)
