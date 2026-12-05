"""Ferry identity: one source of truth, brand assets wired in, frozen runtime paths."""

import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from config import app_config
from src.capture import constants

REPO = Path(__file__).resolve().parent.parent
EXT = REPO / "extension"


# ---------------------------------------------------------------- identity

def test_identity_constants():
    assert app_config.APP_NAME == "Ferry" and app_config.WINDOW_TITLE == "Ferry"
    assert app_config.APP_ID == "ferry" and app_config.APP_VERSION == "0.9.0"
    assert app_config.DATA_DIR_NAME == ".ferry"
    assert app_config.LEGACY_DATA_DIR_NAME == ".playlist_migrator"
    assert app_config.APP_DATA_DIR == os.path.join(os.path.expanduser("~"), ".ferry")
    assert app_config.REPO_URL == "https://github.com/satwikbasu/ferry"
    assert app_config.GUIDE_URL == "https://satwikbasu.github.io/ferry"
    assert app_config.ISSUES_URL.startswith(app_config.REPO_URL)
    assert app_config.LICENSE_NAME == "MIT"


def test_every_data_path_derives_from_the_central_folder():
    from src.auth.token_manager import TokenManager
    from src.capture import paths
    from src.utils import encryption
    from src.utils.cache_manager import CacheManager
    base = app_config.APP_DATA_DIR
    assert paths.app_dir() == base
    assert paths.app_dir("/h") == os.path.join("/h", ".ferry")
    assert encryption.DEFAULT_KEY_DIR == base
    assert encryption.KEYRING_SERVICE == "ferry"
    assert CacheManager.DEFAULT_DB_PATH == app_config.CACHE_DB_PATH
    assert TokenManager.MASTER_KEY_PATH == os.path.join(base, "master.key")


def test_native_host_name_follows_chromes_rules():
    name = constants.HOST_NAME
    assert name == "io.github.satwikbasu.ferry"
    assert re.fullmatch(r"[a-z0-9_.]+", name)
    assert not name.startswith(".") and not name.endswith(".") and ".." not in name
    assert "Ferry" in constants.HOST_DESCRIPTION


VISIBLE_SOURCES = [p for p in list((REPO / "src").rglob("*.py")) + [REPO / "main.py"]
                   + [EXT / n for n in ("popup.html", "popup.js", "background.js",
                                        "manifest.json", "manifest.firefox.json")]]


@pytest.mark.parametrize("path", VISIBLE_SOURCES, ids=lambda p: str(p.relative_to(REPO)))
def test_the_old_product_name_is_gone(path):
    """User-visible text says Ferry. (The class PlaylistMigrator is code, not product.)"""
    text = path.read_text(encoding="utf-8")
    assert "Playlist Migrator" not in text
    assert "Spotify to YouTube Music Migrator" not in text
    assert "com.playlist_migrator" not in text or path.name in ("constants.py", "carry_over.py")


# ---------------------------------------------------------------- resource paths

def test_resource_path_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert app_config.resource_path("assets") == str(REPO / "assets")
    assert Path(app_config.assets_dir(), "brand", "app-icon.svg").is_file()
    assert Path(app_config.extension_dir(), "manifest.json").is_file()


def test_resource_path_when_frozen_uses_meipass(monkeypatch, tmp_path):
    bundle = tmp_path / "_internal"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Ferry.exe"))
    assert app_config.resource_path("assets", "icons") == os.path.join(str(bundle), "assets", "icons")
    assert app_config.assets_dir() == os.path.join(str(bundle), "assets")
    # No extension folder next to the executable: the bundled copy.
    assert app_config.extension_dir() == os.path.join(str(bundle), "extension")
    # An installed copy next to the executable wins (a stable path for Load unpacked).
    (tmp_path / "extension").mkdir()
    assert app_config.extension_dir() == str(tmp_path / "extension")


def test_app_icon_is_ico_on_windows_png_elsewhere(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert app_config.app_icon_path().endswith(os.path.join("brand", "ferry.ico"))
    monkeypatch.setattr(sys, "platform", "linux")
    assert app_config.app_icon_path().endswith(".png")
    assert Path(app_config.app_icon_path()).is_file()


# ---------------------------------------------------------------- native host launch

def test_native_host_mode_is_recognised_however_the_browser_starts_it():
    import main
    assert main.launched_as_native_host(["Ferry.exe", "--native-host", "chrome-extension://x/"])
    # A packaged build registered directly: Chrome passes only the origin.
    assert main.launched_as_native_host(
        ["Ferry.exe", f"chrome-extension://{constants.UNPACKED_EXTENSION_ID}/", "--parent-window=0"])
    assert not main.launched_as_native_host(["Ferry.exe"])
    assert not main.launched_as_native_host(["Ferry.exe", "--reset"])


# ---------------------------------------------------------------- window, tray, toasts

def test_window_gets_the_ferry_icon_and_title():
    import main
    page = Mock()
    page.window = Mock()
    with patch.object(main, "initialize_app_state", return_value={}), \
         patch.object(main, "WelcomeScreen"), patch.object(main, "SleepGuard"):
        main.main(page)
    assert page.title == "Ferry"
    assert page.window.icon == app_config.app_icon_path()


def test_tray_uses_the_kit_art_and_is_named_ferry():
    import main
    tray = main.TrayIcon(on_show=Mock(), on_quit=Mock())
    assert tray.title == "Ferry"
    for migrating in (False, True):
        for dark in (False, True):
            path = main.tray_icon_file(migrating, dark, 32)
            assert path.is_file()
            assert path.name == (f"tray-{'migrating' if migrating else 'idle'}-on-"
                                 f"{'dark' if dark else 'light'}-32.png")
    assert not (REPO / "assets" / "icons" / "tray.png").exists()  # old placeholder gone


def test_notifications_carry_the_app_name_and_icon():
    from src.utils import notifier as mod
    n = mod.Notifier()
    assert n.app_name == "Ferry"
    with patch.object(mod, "plyer_notification") as plyer, \
         patch.object(mod.user_config, "get_notifications_enabled", return_value=True):
        n.enabled = True
        n._send_notification("t", "m")
    kwargs = plyer.notify.call_args.kwargs
    assert kwargs["app_name"] == "Ferry" and kwargs["app_icon"] == app_config.app_icon_path()


def test_header_and_about_use_the_brand_kit():
    import flet as ft
    from src.ui import kit
    page = Mock()
    page.theme_mode = ft.ThemeMode.LIGHT
    assert kit.brand_mark_src(page) == "brand/mark-on-light.svg"
    page.theme_mode = ft.ThemeMode.DARK
    assert kit.brand_mark_src(page) == "brand/mark-on-dark.svg"
    for src in ("brand/mark-on-light.svg", "brand/mark-on-dark.svg", kit.APP_ICON_SRC):
        assert (REPO / "assets" / src).is_file()


# ---------------------------------------------------------------- extension

def test_extension_is_the_ferry_connector_with_the_pinned_new_id():
    m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert m["name"] == "Ferry Connector" and m["action"]["default_title"] == "Ferry Connector"
    assert "Ferry" in m["description"]
    der = base64.b64decode(m["key"])
    derived = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])
    assert derived == constants.UNPACKED_EXTENSION_ID
    assert constants.CHROMIUM_ALLOWED_EXTENSION_IDS == (constants.UNPACKED_EXTENSION_ID,)
    ff = json.loads((EXT / "manifest.firefox.json").read_text(encoding="utf-8"))
    assert ff["browser_specific_settings"]["gecko"]["id"] == "connector@ferry.satwikbasu"
    assert "PRIVATE KEY" not in "".join(p.read_text(errors="ignore") for p in EXT.rglob("*")
                                        if p.is_file() and p.suffix in (".json", ".js", ".pem", ".md"))


@pytest.mark.parametrize("size", [16, 32, 48, 128])
def test_extension_icons_are_the_app_icon(size):
    ours = (EXT / "icons" / f"icon-{size}.png").read_bytes()
    assert ours == (REPO / "assets" / "icons" / f"app-icon-{size}.png").read_bytes()


def test_install_guide_offers_exactly_chrome_edge_and_brave():
    from src.ui import extension_install as ei
    assert list(ei.BROWSERS) == ["chrome", "edge", "brave"]
    assert ei.BROWSERS["brave"][1] == "brave://extensions"
    page = Mock()
    page.theme_mode = None
    with patch.object(ei, "open_extension_folder", return_value=True):
        d = ei.open_install_guide(page, "chrome")
    assert d.title.value == "Add the extension to Chrome"
    d.choose("edge")
    assert d.title.value == "Add the extension to Edge" and d.data == "install-guide:edge"
    assert "on the left" in ei.steps("edge")[1]
    d.choose("brave")
    copy = d.content.content.controls[3].content.controls[1]
    copy.on_click(None)
    page.set_clipboard.assert_called_with("brave://extensions")
