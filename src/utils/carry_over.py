"""Carry an earlier install's data over to Ferry (runs on every start, cheap).

Before the rename the app kept everything in ``~/.playlist_migrator`` and its
master key in the OS keystore under the service ``playlist_migrator``. Ferry
uses ``~/.ferry`` and the service ``ferry``. :func:`carry_over` runs first thing
in ``main.py``, before anything opens a file, a lock, the log or the keystore:

1. **Folder.** If ``~/.ferry`` is missing (or holds only what a start creates:
   ``run/``, ``native_hosts/``, ``app.log*``) and ``~/.playlist_migrator``
   exists, the old folder is renamed. If the old app is still running (its
   instance lock is held) or the rename fails (a file is locked on Windows),
   it is copied instead: into a temporary sibling first, then renamed into
   place, so ``~/.ferry`` is either complete or absent. SQLite files are copied
   with SQLite's backup API (consistent even while the old app writes). The old
   folder is left untouched when copying. On any failure nothing is lost: the
   old folder stays, the partial copy is removed, and the next start tries again.
2. **Keystore.** Only for a folder that came from a carry-over (a marker file
   says so): the master key is copied from service ``playlist_migrator`` to
   ``ferry``, read back, and the old entry is deleted only once the old folder
   is gone (after a copy the old install still needs it). If the keystore
   write fails, the key is written as the owner-only ``master.key`` file, which
   ``ensure_master_key`` moves into the keystore on the next successful start,
   so saved logins always stay readable.
3. **Settings.** String values in ``user_config.json`` that point inside the
   old folder are re-pointed at the new one.
4. **Browser registration.** The native-messaging host the old build
   registered (``com.playlist_migrator.capture``) is removed for every browser;
   ``main.py`` registers Ferry's own host right after.

Never raises: a failure is reported in the returned notes and the app starts.
"""

import json
import logging
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from config import app_config

logger = logging.getLogger(__name__)

MARKER_FILE = "carried_over.json"
"""Written into ~/.ferry when its contents came from the old folder."""

# Created by any start of the app before user data exists; a ~/.ferry holding
# only these is treated as empty (e.g. left by a start whose carry-over failed).
_TRANSIENT_NAMES = ("run", "native_hosts")
_TRANSIENT_PREFIXES = ("app.log",)
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_LOCK_FILE = "app.lock"


@dataclass
class CarryOverResult:
    """What happened. ``notes`` are (level, message) for the log, which is not
    set up yet when this runs."""
    folder: str = "none"        # none | moved | copied | failed | skipped_running
    keystore: str = "none"      # none | copied | already | moved | conflict | file_fallback | failed
    hosts_removed: List[str] = field(default_factory=list)
    notes: List[Tuple[int, str]] = field(default_factory=list)

    def note(self, level: int, message: str) -> None:
        self.notes.append((level, message))

    def log_to(self, log: logging.Logger) -> None:
        for level, message in self.notes:
            log.log(level, message)


# ---------------------------------------------------------------- helpers

def _paths(home: str) -> Tuple[str, str]:
    return (os.path.join(home, app_config.LEGACY_DATA_DIR_NAME),
            os.path.join(home, app_config.DATA_DIR_NAME))


def _lock_held_by_other(run_dir: str) -> bool:
    """True if a running copy holds ``<run_dir>/app.lock``. Never creates the
    folder or the file (so a missing ~/.ferry stays missing)."""
    if not os.path.isfile(os.path.join(run_dir, _LOCK_FILE)):
        return False
    try:
        from src.utils.single_instance import InstanceLock
        lock = InstanceLock(run_dir)
        if lock.acquire():
            lock.release()
            return False
        return True
    except Exception:  # noqa: BLE001 - can't tell: assume running, be careful
        return True


def _effectively_empty(directory: str) -> bool:
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return all(n in _TRANSIENT_NAMES or n.startswith(_TRANSIENT_PREFIXES) for n in names)


def _copy_file(src: str, dst: str) -> str:
    """copytree's copy function: SQLite databases via the backup API."""
    if src.endswith(".db"):
        source = sqlite3.connect(Path(os.path.abspath(src)).as_uri() + "?mode=ro", uri=True)
        try:
            target = sqlite3.connect(dst)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        shutil.copystat(src, dst)
        return dst
    return shutil.copy2(src, dst)


def _ignore_for_copy(directory: str, names: List[str]) -> List[str]:
    skip = []
    for n in names:
        if n == "run":
            skip.append(n)  # live lock/socket of the running old app: transient
        elif any(n.endswith(".db" + s) for s in _SQLITE_SIDECARS):
            skip.append(n)  # folded into the .db by the backup API
    return skip


def _copy_tree_atomically(old: str, new: str) -> None:
    """Copy ``old`` to a temporary sibling, then rename it to ``new``."""
    tmp = f"{new}.carry-over-tmp"
    if os.path.lexists(tmp):
        shutil.rmtree(tmp, ignore_errors=True)  # a copy an earlier start left behind
    try:
        shutil.copytree(old, tmp, ignore=_ignore_for_copy, copy_function=_copy_file)
        os.rename(tmp, new)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _write_marker(new: str, mode: str, old: str) -> None:
    path = os.path.join(new, MARKER_FILE)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"from": old, "mode": mode, "at": int(time.time())}, fh)


def _rewrite_settings(old: str, new: str, result: CarryOverResult) -> None:
    """Point absolute paths inside user_config.json at the new folder."""
    path = os.path.join(new, "user_config.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    old_norm = os.path.normcase(os.path.abspath(old))

    def fix(value):
        if isinstance(value, str):
            norm = os.path.normcase(value)
            if norm == old_norm or norm.startswith(old_norm + os.sep):
                return new + value[len(old):]
            return value
        if isinstance(value, list):
            return [fix(v) for v in value]
        if isinstance(value, dict):
            return {k: fix(v) for k, v in value.items()}
        return value

    fixed = fix(data)
    if fixed != data:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(fixed, fh, indent=2)
        os.replace(tmp, path)
        result.note(logging.INFO, "Updated saved settings to the new folder")


# ---------------------------------------------------------------- steps

def _carry_folder(old: str, new: str, result: CarryOverResult) -> None:
    if not os.path.isdir(old):
        return
    if os.path.lexists(new):
        if not (os.path.isdir(new) and _effectively_empty(new)):
            return  # Ferry already has its own data: never merge or overwrite
        # Left by a start whose carry-over failed (only logs / run files).
        shutil.rmtree(new)
    old_running = _lock_held_by_other(os.path.join(old, "run"))
    if not old_running:
        try:
            os.rename(old, new)
        except OSError as e:
            result.note(logging.WARNING,
                        f"Could not move {old} to {new} ({type(e).__name__}: {e}); copying instead")
        else:
            # run/ held the old app's lock and IPC files; Ferry makes its own.
            shutil.rmtree(os.path.join(new, "run"), ignore_errors=True)
            _write_marker(new, "moved", old)
            result.folder = "moved"
            result.note(logging.INFO, f"Moved the earlier install's data from {old} to {new}")
            return
    else:
        result.note(logging.INFO, "The earlier version is still running; copying its data "
                                  "and leaving the original in place")
    try:
        _copy_tree_atomically(old, new)
        _write_marker(new, "copied", old)
    except Exception as e:  # noqa: BLE001
        result.folder = "failed"
        result.note(logging.ERROR,
                    f"Could not copy {old} to {new} ({type(e).__name__}: {e}). Nothing was "
                    f"changed in {old}; Ferry tries again on its next start.")
        return
    result.folder = "copied"
    result.note(logging.INFO, f"Copied the earlier install's data from {old} to {new} "
                              f"(the original is left as it was)")


def _carry_keystore(old: str, new: str, result: CarryOverResult) -> None:
    """Copy the master key from the old keystore service to Ferry's."""
    if not os.path.isfile(os.path.join(new, MARKER_FILE)):
        return  # ~/.ferry did not come from the old folder: its key is its own
    from src.utils import encryption
    if not encryption._keystore_available():
        return  # file-fallback installs carried master.key along with the folder
    kr = encryption.keyring
    old_service, new_service = encryption.LEGACY_KEYRING_SERVICE, encryption.KEYRING_SERVICE
    old_account = encryption.KEYRING_ACCOUNT  # the old build's default key path
    new_key_path = os.path.join(new, "master.key")
    new_account = encryption._keyring_account(new_key_path)
    try:
        old_key = kr.get_password(old_service, old_account)
    except Exception as e:  # noqa: BLE001
        result.keystore = "failed"
        result.note(logging.WARNING, f"Could not read the earlier master key ({type(e).__name__})")
        return
    if not old_key:
        return
    try:
        current = kr.get_password(new_service, new_account)
        if current is None:
            kr.set_password(new_service, new_account, old_key)
            if kr.get_password(new_service, new_account) != old_key:
                raise RuntimeError("keystore read-back mismatch")
            result.keystore = "copied"
            result.note(logging.INFO, "Copied the master key to Ferry's keystore entry")
        elif current == old_key:
            result.keystore = "already"
        else:
            # Ferry made its own key at some point; keep both, lose nothing.
            result.keystore = "conflict"
            result.note(logging.WARNING, "Ferry's keystore already has a different master key; "
                                         "the earlier one is kept as it was")
            return
    except Exception as e:  # noqa: BLE001
        # Keep saved logins readable: hand the key over as the owner-only file,
        # which ensure_master_key moves into the keystore on a later start.
        try:
            if not os.path.exists(new_key_path):
                encryption.save_key(old_key.encode(), new_key_path)
                encryption._restrict_permissions(new_key_path)
            result.keystore = "file_fallback"
            result.note(logging.WARNING, f"Could not write the master key to the keystore "
                                         f"({type(e).__name__}); kept it in {new_key_path} for now")
        except Exception as e2:  # noqa: BLE001
            result.keystore = "failed"
            result.note(logging.ERROR, f"Could not carry the master key over ({type(e2).__name__})")
        return
    if not os.path.exists(old):
        try:
            kr.delete_password(old_service, old_account)
            result.keystore = "moved"
            result.note(logging.INFO, "Removed the earlier keystore entry")
        except Exception as e:  # noqa: BLE001
            result.note(logging.DEBUG, f"Earlier keystore entry not removed ({type(e).__name__})")


def _remove_legacy_hosts(home: str, os_: Optional[str], winreg, result: CarryOverResult) -> None:
    from src.capture.constants import LEGACY_HOST_NAMES
    from src.capture.registry import unregister_host
    for name in LEGACY_HOST_NAMES:
        try:
            removed = unregister_host(name, home=home, os_=os_, winreg=winreg)
        except Exception as e:  # noqa: BLE001
            result.note(logging.WARNING, f"Could not remove the old browser registration {name}: {e}")
            continue
        if removed:
            result.hosts_removed.extend(removed)
            result.note(logging.INFO, f"Removed the old browser registration {name} "
                                      f"({len(removed)} place(s))")


def carry_over(home: Optional[str] = None, os_: Optional[str] = None,
               winreg=None) -> CarryOverResult:
    """Run every carry-over step; idempotent and safe on every start.

    ``home``/``os_``/``winreg`` are injectable for tests (never the real home).
    """
    result = CarryOverResult()
    home = home or os.path.expanduser("~")
    old, new = _paths(home)
    try:
        if _lock_held_by_other(os.path.join(new, "run")):
            result.folder = "skipped_running"
            return result  # Ferry itself is running; this copy will hand over and exit
        _carry_folder(old, new, result)
        if result.folder in ("moved", "copied"):
            _rewrite_settings(old, new, result)
        _carry_keystore(old, new, result)
        _remove_legacy_hosts(home, os_, winreg, result)
    except Exception as e:  # noqa: BLE001 - never block the app from starting
        result.note(logging.ERROR, f"Carry-over from the earlier version stopped: "
                                   f"{type(e).__name__}: {e}")
    return result
