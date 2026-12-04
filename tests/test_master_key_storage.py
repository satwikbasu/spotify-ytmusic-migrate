"""Master key storage: OS keystore first, owner-only file as fallback."""

import logging
import os
import stat
import sys

import keyring
import keyring.backends.fail
import keyring.errors
import pytest

from src.utils import encryption
from src.utils.encryption import (
    decrypt_json_file,
    encrypt_json_file,
    ensure_master_key,
    generate_key,
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")


@pytest.fixture(autouse=True)
def reset_warning_flag():
    encryption._fallback_warned = False
    yield
    encryption._fallback_warned = False


@pytest.fixture
def key_path(tmp_path):
    return str(tmp_path / "master.key")


@pytest.fixture
def no_backend():
    previous = keyring.get_keyring()
    keyring.set_keyring(keyring.backends.fail.Keyring())
    yield
    keyring.set_keyring(previous)


def stored(fake_keyring):
    assert len(fake_keyring.store) <= 1
    return next(iter(fake_keyring.store.values()), None)


def warnings_of(caplog):
    return [r for r in caplog.records if r.levelno == logging.WARNING]


def test_new_user_key_goes_to_keystore_not_disk(fake_keyring, key_path):
    key = ensure_master_key(key_path)

    assert stored(fake_keyring).encode() == key
    assert not os.path.exists(key_path)


def test_existing_keystore_key_is_reused(fake_keyring, key_path):
    first = ensure_master_key(key_path)
    second = ensure_master_key(key_path)

    assert first == second
    assert not os.path.exists(key_path)


def test_plaintext_key_is_migrated_with_same_bytes(fake_keyring, key_path):
    old = generate_key()
    with open(key_path, "wb") as f:
        f.write(old)

    key = ensure_master_key(key_path)

    assert key == old
    assert stored(fake_keyring).encode() == old
    assert not os.path.exists(key_path)


def test_data_encrypted_before_migration_still_decrypts(tmp_path, key_path):
    old = generate_key()
    with open(key_path, "wb") as f:
        f.write(old)
    src = tmp_path / "creds.json"
    src.write_text('{"token": "abc"}')
    encrypt_json_file(str(src), old)

    key = ensure_master_key(key_path)

    assert decrypt_json_file(str(src) + ".enc", key) == {"token": "abc"}


def test_keystore_key_wins_over_stale_file(fake_keyring, key_path):
    ks_key = ensure_master_key(key_path)
    with open(key_path, "wb") as f:
        f.write(generate_key())

    assert ensure_master_key(key_path) == ks_key


@posix_only
def test_no_backend_falls_back_to_0600_file_and_warns(no_backend, key_path, caplog):
    with caplog.at_level(logging.WARNING, logger="src.utils.encryption"):
        key = ensure_master_key(key_path)

    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    with open(key_path, "rb") as f:
        assert f.read() == key
    warnings = warnings_of(caplog)
    assert len(warnings) == 1
    assert "keystore" in warnings[0].getMessage().lower()


@posix_only
def test_fallback_tightens_permissions_of_existing_file(no_backend, key_path):
    with open(key_path, "wb") as f:
        f.write(generate_key())
    os.chmod(key_path, 0o644)

    ensure_master_key(key_path)

    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600


def test_fallback_reuses_existing_file_key(no_backend, key_path):
    old = generate_key()
    with open(key_path, "wb") as f:
        f.write(old)

    assert ensure_master_key(key_path) == old


def test_fallback_warns_only_once_per_process(no_backend, key_path, caplog):
    with caplog.at_level(logging.WARNING, logger="src.utils.encryption"):
        ensure_master_key(key_path)
        ensure_master_key(key_path)

    assert len(warnings_of(caplog)) == 1


def test_keystore_write_failure_falls_back_instead_of_crashing(
    fake_keyring, key_path, monkeypatch
):
    def boom(*args):
        raise keyring.errors.KeyringError("locked")

    monkeypatch.setattr(fake_keyring, "set_password", boom)

    key = ensure_master_key(key_path)

    with open(key_path, "rb") as f:
        assert f.read() == key


def test_failed_migration_keeps_plaintext_file(fake_keyring, key_path, monkeypatch):
    old = generate_key()
    with open(key_path, "wb") as f:
        f.write(old)

    def boom(*args):
        raise keyring.errors.KeyringError("locked")

    monkeypatch.setattr(fake_keyring, "set_password", boom)

    assert ensure_master_key(key_path) == old
    assert os.path.exists(key_path)


def test_routine_messages_are_logged_not_printed(key_path, capsys):
    ensure_master_key(key_path)
    assert capsys.readouterr().out == ""


def test_a_missing_keyring_package_is_named_as_the_cause(key_path, caplog, monkeypatch):
    """Real Windows machine: the venv predated the keyring requirement, and the
    warning told the user to install Windows Credential Manager (which every
    Windows has). It must name the missing package and the fix instead."""
    monkeypatch.setattr(encryption, "keyring", None)
    with caplog.at_level(logging.WARNING, logger="src.utils.encryption"):
        ensure_master_key(key_path)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'keyring' package is not installed" in text
    assert "pip install -r requirements.txt" in text
    assert "Credential Manager" not in text


def test_a_real_missing_backend_still_points_at_the_keystore(no_backend, key_path, caplog):
    with caplog.at_level(logging.WARNING, logger="src.utils.encryption"):
        ensure_master_key(key_path)
    assert "No usable OS keystore found" in " ".join(r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- one key, everywhere

def test_the_youtube_session_uses_the_keystore_key_not_a_file_of_its_own(fake_keyring, tmp_path):
    """Real machine: after the key moved into Credential Manager, saving the
    YouTube session still read master.key directly; finding none, it wrote a
    SECOND, different key there in plaintext. Next launch the keystore key won
    and the session was unreadable (InvalidToken)."""
    from src.capture.session_store import SessionStore
    key_path = str(tmp_path / "master.key")
    app_key = ensure_master_key(key_path)                    # TokenManager, first
    store = SessionStore(path=str(tmp_path / "s.enc"), key_path=key_path)
    store.save({"cookie": "c", "authorization": "SAPISIDHASH x"}, "Sam")
    assert not os.path.exists(key_path)                      # no plaintext key appeared
    again = SessionStore(path=str(tmp_path / "s.enc"), key_path=key_path)
    assert again.load() == ({"cookie": "c", "authorization": "SAPISIDHASH x"}, "Sam")
    assert ensure_master_key(key_path) == app_key


def test_a_stray_key_file_that_differs_from_the_keystore_is_removed(fake_keyring, key_path, caplog):
    keystore_key = ensure_master_key(key_path)
    with open(key_path, "wb") as fh:
        fh.write(generate_key())                             # what the old bug left behind
    with caplog.at_level(logging.WARNING, logger="src.utils.encryption"):
        assert ensure_master_key(key_path) == keystore_key
    assert not os.path.exists(key_path)
    assert "Removed a stray master key file" in caplog.text
