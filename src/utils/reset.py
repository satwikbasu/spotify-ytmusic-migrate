"""``python main.py --reset``: put this computer back to a first launch.

For testing the first-time experience (and for support). Same guarded wipe as
Settings > Delete everything, plus what an in-app delete can't reach: the OS
keystore entry, and files older versions left outside the app folder (moved
aside with a .bak-reset suffix, never deleted). Browser state (the extension,
cookies) is the browser's and is left alone.
"""

import os
from pathlib import Path
from typing import List, Optional

from config import app_config

LEGACY_HOME_FILES = (".spotify_cache", ".spotify_cache.enc", "youtube_oauth.json")
LEGACY_REPO_FILES = ("headers.json", "browser.json")
BACKUP_SUFFIX = ".bak-reset"


def _move_aside(path: Path, done: List[str]) -> None:
    if not path.exists() or path.is_symlink() and not path.resolve().exists():
        return
    target = path.with_name(path.name + BACKUP_SUFFIX)
    n = 1
    while target.exists():
        n += 1
        target = path.with_name(f"{path.name}{BACKUP_SUFFIX}{n}")
    path.rename(target)
    done.append(f"moved {path} -> {target.name}")


def reset_to_first_run(app_dir: Optional[Path] = None, home: Optional[Path] = None,
                       repo_root: Optional[Path] = None) -> List[str]:
    """Wipe saved logins, history, cache and settings. Returns what was done."""
    from src.ui.screens.settings_screen import wipe_app_data
    from src.utils.encryption import delete_master_key

    app_dir = Path(app_dir or app_config.APP_DATA_DIR)
    home = Path(home or os.path.expanduser("~"))
    repo_root = Path(repo_root or Path(__file__).resolve().parents[2])
    done: List[str] = []

    delete_master_key(str(app_dir / "master.key"))
    done.append("removed the master key (OS keystore entry and file)")

    if app_dir.is_dir():
        failed = wipe_app_data(app_dir)
        done.append(f"cleared {app_dir} (kept run/, native_hosts/ and app.log*)")
        if failed:
            done.append("could not remove: " + ", ".join(failed))

    for name in LEGACY_HOME_FILES:
        _move_aside(home / name, done)
    for name in LEGACY_REPO_FILES:
        _move_aside(repo_root / name, done)
    return done
