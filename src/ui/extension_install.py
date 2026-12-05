"""Install guide for the capture extension while it is not in the stores.

Store buttons pointed at placeholder listings (the audit's "Add to Chrome opens
a page that doesn't exist"). Until ``EXTENSION_PUBLISHED`` is True, Connect and
Settings open this guide instead: it opens the bundled extension folder and
walks through Chrome/Edge's Load unpacked. The app notices the extension by
itself afterwards (Connect's existing wait), so there is no "done" bookkeeping.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from src.ui import kit, theme
from src.ui.theme import RADIUS

logger = logging.getLogger(__name__)

# The source folder, not extension/dist (gitignored build output, absent on a
# fresh clone). Its manifest carries the same "key", so Load unpacked gives the
# same pinned extension ID either way.
#
# Packaged app: the folder must stay at one path across runs, since the browser
# remembers it. The Windows installer puts it next to Ferry.exe; the AppImage
# launcher (AppRun) copies it to ~/.local/share/ferry/extension and names that
# copy in FERRY_EXTENSION_DIR, because the AppImage mount path changes each run.
def _extension_dir() -> Path:
    override = os.environ.get("FERRY_EXTENSION_DIR")
    if override and os.path.isdir(override):
        return Path(override)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "extension"
    return Path(__file__).resolve().parents[2] / "extension"


EXTENSION_DIR = _extension_dir()

# browser key -> (name, address of its extensions page)
BROWSERS = {
    "chrome": ("Chrome", "chrome://extensions"),
    "edge": ("Edge", "edge://extensions"),
}


def open_extension_folder(path: Path = EXTENSION_DIR) -> bool:
    """Show the unpacked extension in the OS file manager. False if it can't."""
    if not path.is_dir():
        logger.error("Extension folder missing: %s", path)
        return False
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # noqa: S606 - a folder we ship
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not open the extension folder: %s", e)
        return False


def steps(browser: str) -> list:
    name, address = BROWSERS[browser]
    return [
        f"In {name}, open {address} (paste it into the address bar).",
        "Turn on Developer mode, top right.",
        "Click Load unpacked and choose the folder we just opened.",
    ]


def open_install_guide(page: ft.Page, browser: str = "chrome",
                       on_close: Optional[Callable[[], None]] = None) -> ft.AlertDialog:
    """Show the guide and open the folder. ``on_close`` runs when it is dismissed."""
    name, address = BROWSERS[browser]
    c = lambda role: theme.role_color(page, role)  # noqa: E731
    folder_opened = open_extension_folder()

    copy_label = ft.Text("Copy", style=theme.text_style("labelLarge"), color=c("primary"))

    def copy(_=None):
        try:
            page.set_clipboard(address)
            copy_label.value = "Copied ✓"
            page.update()
        except Exception as e:  # noqa: BLE001 - clipboard is a convenience
            logger.debug("Clipboard unavailable: %s", e)

    def close(_=None):
        dialog.open = False
        try:
            page.update()
        except Exception:  # noqa: BLE001
            pass
        if on_close:
            on_close()

    rows = []
    for i, line in enumerate(steps(browser), 1):
        rows.append(ft.Row([
            ft.Container(kit.text(str(i), page, "labelLarge", "onPrimaryContainer"),
                         width=28, height=28, border_radius=RADIUS["full"],
                         bgcolor=c("primaryContainer"), alignment=ft.alignment.center),
            ft.Container(kit.text(line, page, "bodyLarge"), expand=True),
        ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.START))
    address_row = ft.Container(ft.Row([
        ft.Text(address, style=theme.text_style("mono"), color=c("onSurface"), expand=True,
                selectable=True),
        ft.TextButton(content=copy_label, on_click=copy, data="copy_address"),
    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=c("surfaceContainerHighest"), border_radius=RADIUS["md"],
        padding=ft.padding.only(left=14, right=4, top=2, bottom=2))
    notes = [kit.text("We'll notice it as soon as it's added. No need to come back and click anything.",
                      page, "bodyMedium", "onSurfaceVariant")]
    if not folder_opened:
        notes.insert(0, kit.banner(page, "warning",
                                   f"Couldn't open the folder. It's here: {EXTENSION_DIR}"))

    dialog = ft.AlertDialog(
        modal=True, bgcolor=c("surfaceContainerHigh"),
        shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
        title=kit.text(f"Add the extension to {name}", page, "headlineSmall"),
        content=ft.Container(ft.Column(
            [kit.text("It isn't in the store yet, so it's added by hand once. Three steps:",
                      page, "bodyLarge", "onSurfaceVariant"),
             rows[0], address_row, *rows[1:], *notes],
            spacing=14, tight=True), width=440),
        actions=[kit.outlined_button(page, "Open the folder again",
                                     on_click=lambda e: open_extension_folder()),
                 kit.primary_button(page, "Done", on_click=close, large=False)],
        actions_alignment=ft.MainAxisAlignment.END, data=f"install-guide:{browser}")
    dialog.copy_label = copy_label
    try:
        page.open(dialog)
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not open dialog: %s", e)
    return dialog
