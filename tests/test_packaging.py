"""Packaging files stay consistent with the app (no build tools needed)."""

import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest

from config import app_config
from src.capture import registry
from src.capture.constants import HOST_NAME

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"


def _load_build():
    spec = importlib.util.spec_from_file_location("ferry_build", PACKAGING / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = _load_build()


def test_build_reads_app_version():
    assert build.read_app_version() == app_config.APP_VERSION


def test_changelog_has_a_section_for_app_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## \[{re.escape(app_config.APP_VERSION)}\]", text, re.M)


def test_windows_version_file_is_valid(tmp_path):
    text = build.windows_version_file("0.9.0", tmp_path / "v.txt").read_text(encoding="utf-8")
    assert "filevers=(0, 9, 0, 0)" in text
    assert "StringStruct('ProductName', 'Ferry')" in text
    assert "StringStruct('FileDescription', 'Ferry')" in text


def test_linux_client_patches_keep_sizes():
    for offset, old, new in build.LINUX_CLIENT_PATCHES:
        assert len(old) == len(new), hex(offset)


def test_desktop_entry_matches_client_wm_class():
    entry = dict(line.split("=", 1) for line in
                 (PACKAGING / "linux" / "ferry.desktop").read_text(encoding="utf-8").splitlines()
                 if "=" in line)
    assert entry["Name"] == "Ferry"
    assert entry["Icon"] == "ferry"
    assert entry["StartupWMClass"] == build.LINUX_CLIENT_BINARY
    assert entry["Categories"] == "AudioVideo;Audio;Utility;"


def test_icons_the_appimage_needs_exist():
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        assert (ROOT / "assets" / "icons" / f"app-icon-{size}.png").is_file()
    assert (ROOT / "assets" / "brand" / "ferry.ico").is_file()


def test_installer_and_install_script_use_the_app_identity():
    iss = (PACKAGING / "windows" / "ferry.iss").read_text(encoding="utf-8")
    assert f'#define HostName "{HOST_NAME}"' in iss
    assert f'#define DataDirName "{app_config.DATA_DIR_NAME}"' in iss
    assert "AppId={{281C7DE7-4475-4446-AD6A-8372AAAEC01F}" in iss  # never change
    assert "PrivilegesRequired=lowest" in iss
    for browser in ("Google\\Chrome", "Microsoft\\Edge", "BraveSoftware\\Brave-Browser",
                    "Chromium", "Vivaldi"):
        assert browser in iss
    script = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert f'HOST_NAME="{HOST_NAME}"' in script
    assert 'USER_DATA="$HOME/' + app_config.DATA_DIR_NAME + '"' in script


def test_host_command_prefers_the_appimage_file(monkeypatch, tmp_path):
    appimage = tmp_path / "Ferry.AppImage"
    appimage.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("APPIMAGE", str(appimage))
    assert registry.host_command() == [str(appimage)]
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "missing.AppImage"))
    assert registry.host_command() == [sys.executable]


def test_host_command_ignores_appimage_when_not_frozen(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("APPIMAGE", str(tmp_path))
    assert registry.host_command()[0] == sys.executable
    assert registry.host_command()[1].endswith("main.py")


def test_extension_dir_override(monkeypatch, tmp_path):
    monkeypatch.setenv("FERRY_EXTENSION_DIR", str(tmp_path))
    assert app_config.extension_dir() == str(tmp_path)
    monkeypatch.setenv("FERRY_EXTENSION_DIR", str(tmp_path / "missing"))
    assert app_config.extension_dir() != str(tmp_path / "missing")


def test_site_install_script_matches_the_repo_copy():
    """The Pages site serves docs/site/install.sh; keep it identical to scripts/install.sh."""
    assert (ROOT / "docs" / "site" / "install.sh").read_bytes() == \
        (ROOT / "scripts" / "install.sh").read_bytes()


def test_release_publishes_the_unversioned_names_install_sh_uses():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    script = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'name="Ferry-x86_64.AppImage"' in script
    assert "release/Ferry-x86_64.AppImage" in workflow
    assert "release/Ferry-Setup-x64.exe" in workflow


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")
def test_install_script_parses():
    import subprocess
    assert subprocess.run(["sh", "-n", str(ROOT / "scripts" / "install.sh")]).returncode == 0
