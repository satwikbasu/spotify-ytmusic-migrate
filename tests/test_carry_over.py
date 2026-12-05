"""Carry-over from the pre-Ferry install (~/.playlist_migrator -> ~/.ferry).

Every test uses a temporary home and the suite's in-memory keyring
(conftest.fake_keyring); nothing touches the real home, keystore or network.
"""

import json
import os
import sqlite3

import pytest

from src.capture.session_store import SessionStore
from src.utils import carry_over as co
from src.utils import encryption
from src.utils.single_instance import InstanceLock

OLD_SERVICE, NEW_SERVICE = "playlist_migrator", "ferry"
LEGACY_HOST = "com.playlist_migrator.capture"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    # The app's default key path, so its keystore account is the plain one.
    monkeypatch.setattr(encryption, "DEFAULT_KEY_PATH", str(h / ".ferry" / "master.key"))
    return h


def _old_install(home, key=None, fake_keyring=None):
    """A realistic ~/.playlist_migrator: cache.db with a playlist, settings,
    an encrypted YouTube session, a token, logs and a run/ folder."""
    old = home / ".playlist_migrator"
    (old / "credentials").mkdir(parents=True)
    (old / "tokens").mkdir()
    (old / "run").mkdir()
    (old / "run" / "capture.json").write_text("{}")
    (old / "app.log").write_text("old log\n")
    db = sqlite3.connect(old / "cache.db")
    db.execute("CREATE TABLE playlists (id TEXT, name TEXT)")
    db.execute("INSERT INTO playlists VALUES ('p1', 'Road trip')")
    db.commit()
    db.close()
    (old / "user_config.json").write_text(json.dumps(
        {"spotify_client_id": "3f9a1c27e84b4d06a5c2e1b97d40f8a3",
         "export_dir": str(old / "exports")}))
    key = key or encryption.generate_key()
    SessionStore(path=str(old / "credentials" / "youtube_session.enc"), key=key).save(
        {"cookie": "x"}, "Sam")
    (old / "tokens" / ".spotify_cache.enc").write_bytes(
        encryption.encrypt_data(json.dumps({"access_token": "t"}), key))
    if fake_keyring is not None:
        fake_keyring.set_password(OLD_SERVICE, "master_key", key.decode())
    return old, key


def _playlists(db_path):
    con = sqlite3.connect(db_path)
    try:
        return con.execute("SELECT id, name FROM playlists").fetchall()
    finally:
        con.close()


# ---------------------------------------------------------------- folder

def test_nothing_to_do_on_a_fresh_machine(home):
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "none" and r.keystore == "none"
    assert not (home / ".ferry").exists()


def test_moves_the_old_folder_and_everything_still_works(home, fake_keyring):
    old, key = _old_install(home, fake_keyring=fake_keyring)
    r = co.carry_over(home=str(home), os_="linux")
    new = home / ".ferry"
    assert r.folder == "moved" and not old.exists()
    assert _playlists(new / "cache.db") == [("p1", "Road trip")]
    assert not (new / "run").exists()                       # old live files dropped
    assert json.loads((new / co.MARKER_FILE).read_text())["mode"] == "moved"
    # Keystore: copied under Ferry's service, read back, old entry gone.
    assert r.keystore == "moved"
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == key.decode()
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") is None
    # The app's own key lookup finds the same key, so saved logins decrypt.
    got = encryption.ensure_master_key(str(new / "master.key"))
    assert got == key
    assert SessionStore(path=str(new / "credentials" / "youtube_session.enc"),
                        key=got).load() == ({"cookie": "x"}, "Sam")
    token = (new / "tokens" / ".spotify_cache.enc").read_bytes()
    assert json.loads(encryption.decrypt_data(token, got)) == {"access_token": "t"}
    # Absolute paths in settings point at the new folder.
    cfg = json.loads((new / "user_config.json").read_text())
    assert cfg["export_dir"] == str(new / "exports")
    assert cfg["spotify_client_id"] == "3f9a1c27e84b4d06a5c2e1b97d40f8a3"


def test_is_idempotent(home, fake_keyring):
    _old_install(home, fake_keyring=fake_keyring)
    co.carry_over(home=str(home), os_="linux")
    before = sorted(p.name for p in (home / ".ferry").iterdir())
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "none" and r.keystore == "none"
    assert sorted(p.name for p in (home / ".ferry").iterdir()) == before


def test_never_overwrites_ferry_data(home, fake_keyring):
    old, _ = _old_install(home, fake_keyring=fake_keyring)
    new = home / ".ferry"
    new.mkdir()
    (new / "cache.db").write_text("ferry's own")
    fake_keyring.set_password(NEW_SERVICE, "master_key", "ferry-key")
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "none" and r.keystore == "none"
    assert (new / "cache.db").read_text() == "ferry's own" and old.is_dir()
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == "ferry-key"
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") is not None


def test_a_ferry_folder_with_only_start_up_files_is_replaced(home):
    old, _ = _old_install(home)
    new = home / ".ferry"
    (new / "run").mkdir(parents=True)
    (new / "app.log").write_text("failed start\n")
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "moved" and _playlists(new / "cache.db") == [("p1", "Road trip")]


def test_copies_and_leaves_the_original_while_the_old_app_runs(home, fake_keyring):
    old, key = _old_install(home, fake_keyring=fake_keyring)
    running = InstanceLock(str(old / "run"))
    assert running.acquire()
    try:
        r = co.carry_over(home=str(home), os_="linux")
    finally:
        running.release()
    new = home / ".ferry"
    assert r.folder == "copied" and old.is_dir() and (old / "cache.db").is_file()
    assert _playlists(new / "cache.db") == [("p1", "Road trip")]
    assert not (new / "run").exists()
    assert not list(home.glob("*.carry-over-tmp"))
    # The old install still needs its key: copied, not moved.
    assert r.keystore == "copied"
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") == key.decode()
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == key.decode()
    # Once the old folder is gone, the next start retires the old entry.
    import shutil
    shutil.rmtree(old)
    r2 = co.carry_over(home=str(home), os_="linux")
    assert r2.keystore == "moved"
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") is None
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == key.decode()


def test_falls_back_to_copying_when_the_rename_fails(home, monkeypatch):
    old, _ = _old_install(home)
    real_rename = os.rename

    def rename(src, dst):
        if str(src) == str(old):
            raise PermissionError("in use")
        return real_rename(src, dst)

    monkeypatch.setattr(co.os, "rename", rename)
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "copied" and old.is_dir()
    assert _playlists(home / ".ferry" / "cache.db") == [("p1", "Road trip")]


def test_a_failed_copy_changes_nothing_and_is_retried(home, monkeypatch):
    old, _ = _old_install(home)
    monkeypatch.setattr(co.os, "rename", lambda *a: (_ for _ in ()).throw(PermissionError("x")))
    real_copy = co._copy_file
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk full")
        return real_copy(src, dst)

    monkeypatch.setattr(co, "_copy_file", flaky)
    r = co.carry_over(home=str(home), os_="linux")
    assert r.folder == "failed"
    assert any("disk full" in m for _lvl, m in r.notes)
    assert not (home / ".ferry").exists()                    # never half-migrated
    assert not list(home.glob("*.carry-over-tmp"))
    assert (old / "cache.db").is_file() and (old / "credentials").is_dir()
    # The app then starts and creates an (effectively empty) ~/.ferry; the next
    # start retries and succeeds.
    (home / ".ferry" / "run").mkdir(parents=True)
    monkeypatch.undo()
    r2 = co.carry_over(home=str(home), os_="linux")
    assert r2.folder == "moved"
    assert _playlists(home / ".ferry" / "cache.db") == [("p1", "Road trip")]


def test_skips_everything_while_ferry_itself_runs(home):
    old, _ = _old_install(home)
    run = home / ".ferry" / "run"
    lock = InstanceLock(str(run))
    assert lock.acquire()
    try:
        r = co.carry_over(home=str(home), os_="linux")
    finally:
        lock.release()
    assert r.folder == "skipped_running" and old.is_dir()


# ---------------------------------------------------------------- keystore

def test_keystore_conflict_keeps_both_keys(home, fake_keyring):
    _old_install(home, fake_keyring=fake_keyring)
    fake_keyring.set_password(NEW_SERVICE, "master_key", "something-else")
    r = co.carry_over(home=str(home), os_="linux")
    assert r.keystore == "conflict"
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") is not None
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == "something-else"


def test_keystore_write_failure_keeps_logins_readable_through_the_key_file(home, fake_keyring,
                                                                          monkeypatch):
    old, key = _old_install(home, fake_keyring=fake_keyring)

    def refuse(service, account, password):
        raise RuntimeError("locked keychain")

    monkeypatch.setattr(fake_keyring, "set_password", refuse)
    r = co.carry_over(home=str(home), os_="linux")
    new = home / ".ferry"
    assert r.keystore == "file_fallback"
    assert (new / "master.key").read_bytes().strip() == key
    assert fake_keyring.get_password(OLD_SERVICE, "master_key") == key.decode()  # not deleted
    monkeypatch.undo()
    monkeypatch.setattr(encryption, "DEFAULT_KEY_PATH", str(new / "master.key"))
    # Next start: the app's own lookup moves the file into the keystore.
    assert encryption.ensure_master_key(str(new / "master.key")) == key
    assert fake_keyring.get_password(NEW_SERVICE, "master_key") == key.decode()
    assert not (new / "master.key").exists()


def test_file_fallback_key_travels_with_the_folder(home, fake_keyring, monkeypatch):
    """No usable keystore: the key file is part of the folder, so it moves too."""
    monkeypatch.setattr(encryption, "_keystore_available", lambda: False)
    old, key = _old_install(home)
    encryption.save_key(key, str(old / "master.key"))
    co.carry_over(home=str(home), os_="linux")
    assert encryption.ensure_master_key(str(home / ".ferry" / "master.key")) == key


# ---------------------------------------------------------------- browser hosts

class FakeWinReg:
    def __init__(self, keys=None):
        self.keys = dict(keys or {})

    def get(self, k):
        return self.keys.get(k)

    def set(self, k, v):
        self.keys[k] = v

    def delete(self, k):
        self.keys.pop(k, None)


def test_removes_the_old_host_registrations_on_linux(home):
    old_files = [home / ".config/google-chrome/NativeMessagingHosts" / f"{LEGACY_HOST}.json",
                 home / ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts" / f"{LEGACY_HOST}.json",
                 home / ".mozilla/native-messaging-hosts" / f"{LEGACY_HOST}.json"]
    keep = home / ".config/google-chrome/NativeMessagingHosts" / "io.github.satwikbasu.ferry.json"
    for f in old_files + [keep]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}")
    r = co.carry_over(home=str(home), os_="linux")
    assert not any(f.exists() for f in old_files)
    assert keep.exists()
    assert len(r.hosts_removed) == 3


def test_removes_the_old_host_registrations_on_windows(home):
    from src.capture import registry
    old_keys = {registry._WIN_KEYS[b] + "\\" + LEGACY_HOST: "C:\\x.json"
                for b in ("chrome", "edge", "brave", "chromium", "vivaldi", "firefox")}
    new_key = registry._WIN_KEYS["chrome"] + "\\io.github.satwikbasu.ferry"
    reg = FakeWinReg({**old_keys, new_key: "C:\\y.json"})
    co.carry_over(home=str(home), os_="windows", winreg=reg)
    assert reg.keys == {new_key: "C:\\y.json"}


def test_old_manifest_copies_inside_the_moved_folder_are_removed(home):
    old, _ = _old_install(home)
    stale = old / "native_hosts" / "chrome" / f"{LEGACY_HOST}.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")
    co.carry_over(home=str(home), os_="linux")
    assert not (home / ".ferry" / "native_hosts" / "chrome" / f"{LEGACY_HOST}.json").exists()


def test_never_raises(home, monkeypatch):
    _old_install(home)
    monkeypatch.setattr(co, "_carry_folder", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    r = co.carry_over(home=str(home), os_="linux")
    assert any("boom" in m for _lvl, m in r.notes)
