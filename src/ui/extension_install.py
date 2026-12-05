"""Install guide for the capture extension while it is not in the stores.

Store buttons pointed at placeholder listings (the audit's "Add to Chrome opens
a page that doesn't exist"). Until ``EXTENSION_PUBLISHED`` is True, Connect and
Settings open this guide instead: it opens the bundled extension folder and
walks through Load unpacked in Chrome, Edge or Brave (the supported browsers).
The app notices the extension by itself afterwards (Connect's existing wait), so
there is no "done" bookkeeping.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from config import app_config
from src.ui import kit, theme
from src.ui.theme import RADIUS

logger = logging.getLogger(__name__)

# The source folder (not extension/dist, gitignored build output), or the
# installed app's copy when frozen; see app_config.extension_dir(). Its manifest
# carries the "key", so Load unpacked gives the pinned extension ID.
EXTENSION_DIR = Path(app_config.extension_dir())

# The supported browsers, in the order offered.
# browser key -> (name, address of its extensions page)
BROWSERS = {
    "chrome": ("Chrome", "chrome://extensions"),
    "edge": ("Edge", "edge://extensions"),
    "brave": ("Brave", "brave://extensions"),
}
# Where each browser puts its Developer mode switch.
_DEV_MODE_WHERE = {"chrome": "top right", "edge": "on the left", "brave": "top right"}


def open_extension_folder(path: Optional[Path] = None) -> bool:
    """Show the unpacked extension in the OS file manager. False if it can't."""
    path = path or EXTENSION_DIR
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
        f"Turn on Developer mode, {_DEV_MODE_WHERE[browser]}.",
        "Click Load unpacked. Paste the folder location below into the bar at the top "
        f"of the window that opens, press Enter, then click {_PICK_BUTTON}.",
    ]


# The folder picker's confirm button ("Select Folder" on Windows).
_PICK_BUTTON = "Select Folder" if sys.platform == "win32" else "Select"


def open_install_guide(page: ft.Page, browser: str = "chrome",
                       on_close: Optional[Callable[[], None]] = None) -> ft.AlertDialog:
    """Show the guide and open the folder. ``on_close`` runs when it is dismissed.

    The guide opens on ``browser`` and has a Chrome / Edge / Brave switch, so
    whoever uses another of the three can follow it too.
    """
    if browser not in BROWSERS:
        browser = "chrome"
    c = lambda role: theme.role_color(page, role)  # noqa: E731
    folder_opened = open_extension_folder()
    state = {"browser": browser}

    copy_label = ft.Text("Copy", style=theme.text_style("labelLarge"), color=c("primary"))
    folder_copy_label = ft.Text("Copy", style=theme.text_style("labelLarge"), color=c("primary"))
    title = kit.text("", page, "headlineSmall")
    address_text = ft.Text("", style=theme.text_style("mono"), color=c("onSurface"), expand=True,
                           selectable=True)
    step_texts = [kit.text("", page, "bodyLarge") for _ in steps(browser)]
    chooser = ft.Row(spacing=0)

    def copy(_=None):
        try:
            page.set_clipboard(BROWSERS[state["browser"]][1])
            copy_label.value = "Copied"
            folder_copy_label.value = "Copy"
            page.update()
        except Exception as e:  # noqa: BLE001 - clipboard is a convenience
            logger.debug("Clipboard unavailable: %s", e)

    def copy_folder(_=None):
        try:
            page.set_clipboard(str(EXTENSION_DIR))
            folder_copy_label.value = "Copied"
            copy_label.value = "Copy"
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

    def choose(key):
        state["browser"] = key
        render()
        try:
            page.update()
        except Exception:  # noqa: BLE001
            pass

    def render():
        key = state["browser"]
        name, address = BROWSERS[key]
        title.value = f"Add the extension to {name}"
        address_text.value = address
        copy_label.value = "Copy"
        for text_control, line in zip(step_texts, steps(key)):
            text_control.value = line
        segments = []
        for i, (k, (label, _address)) in enumerate(BROWSERS.items()):
            selected = k == key
            segments.append(ft.Container(
                ft.Text(label, style=theme.text_style("labelLarge"),
                        color=c("onSecondaryContainer" if selected else "onSurface")),
                expand=1, height=36, alignment=ft.alignment.center,
                bgcolor=c("secondaryContainer") if selected else None,
                border=ft.border.only(left=ft.BorderSide(1, c("outline"))) if i else None,
                on_click=lambda e, k=k: choose(k), data=f"browser:{k}"))
        chooser.controls = segments
        dialog.data = f"install-guide:{key}"

    rows = []
    for i, text_control in enumerate(step_texts, 1):
        rows.append(ft.Row([
            ft.Container(kit.text(str(i), page, "labelLarge", "onPrimaryContainer"),
                         width=28, height=28, border_radius=RADIUS["full"],
                         bgcolor=c("primaryContainer"), alignment=ft.alignment.center),
            ft.Container(text_control, expand=True),
        ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.START))
    address_row = ft.Container(ft.Row([
        address_text,
        ft.TextButton(content=copy_label, on_click=copy, data="copy_address"),
    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=c("surfaceContainerHighest"), border_radius=RADIUS["md"],
        padding=ft.padding.only(left=14, right=4, top=2, bottom=2))
    folder_row = ft.Container(ft.Row([
        ft.Text(str(EXTENSION_DIR), style=theme.text_style("mono"), color=c("onSurface"),
                expand=True, selectable=True),
        ft.TextButton(content=folder_copy_label, on_click=copy_folder, data="copy_folder"),
    ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=c("surfaceContainerHighest"), border_radius=RADIUS["md"],
        padding=ft.padding.only(left=14, right=4, top=2, bottom=2), data="folder_row")
    chooser_box = ft.Container(chooser, height=38, padding=1, border=ft.border.all(1, c("outline")),
                               border_radius=RADIUS["full"], clip_behavior=ft.ClipBehavior.HARD_EDGE,
                               data="browser-chooser")
    notes = [kit.text("We'll notice it as soon as it's added. No need to come back and click anything.",
                      page, "bodyMedium", "onSurfaceVariant")]
    if not folder_opened:
        notes.insert(0, kit.banner(page, "warning",
                                   f"Couldn't open the folder. It's here: {EXTENSION_DIR}"))

    dialog = ft.AlertDialog(
        modal=True, bgcolor=c("surfaceContainerHigh"),
        shape=ft.RoundedRectangleBorder(radius=RADIUS["xl"]),
        title=title,
        content=ft.Container(ft.Column(
            [chooser_box,
             kit.text("It isn't in the store yet, so it's added by hand once. Three steps:",
                      page, "bodyLarge", "onSurfaceVariant"),
             rows[0], address_row, *rows[1:], folder_row, *notes],
            spacing=14, tight=True), width=440),
        actions=[kit.outlined_button(page, "Open the folder again",
                                     on_click=lambda e: open_extension_folder()),
                 kit.primary_button(page, "Done", on_click=close, large=False)],
        actions_alignment=ft.MainAxisAlignment.END)
    render()
    dialog.copy_label = copy_label
    dialog.folder_copy_label = folder_copy_label
    dialog.choose = choose
    try:
        page.open(dialog)
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not open dialog: %s", e)
    return dialog
