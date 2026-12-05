"""Shared building blocks for the redesigned screens (docs/design, tokens.json).

Every screen is header + scrollable body (a centred 640 px column) + footer, as in
the design frames. Components take ``page`` so colours resolve for the rendered
mode via theme.role_color(); never put a literal colour in a screen. Measurements
below come from the design frame markup (S1Frame/S2Frame .dc.html).
"""

from typing import Callable, List, Optional

import flet as ft

from config import app_config
from src.ui import theme
from src.ui.theme import RADIUS, SPACE

CONTENT_WIDTH = 640
HEADER_HEIGHT = 64
STEPS = ("Connect", "Choose", "Move")


def _c(page, role: str) -> str:
    return theme.role_color(page, role)


def text(value: str, page, role: str = "bodyMedium", color: str = "onSurface", **kw) -> ft.Text:
    """Text in a type-scale role and a token colour."""
    return ft.Text(value, style=theme.text_style(role), color=_c(page, color), **kw)


# ---------------------------------------------------------------- brand

# The brand kit in assets/brand (Flet serves assets/ as the asset root).
APP_ICON_SRC = "brand/app-icon.svg"   # the tile: About, anywhere the app is "an app"


def brand_mark_src(page) -> str:
    """The Ferry mark drawn for the page's rendered mode (ink + spark)."""
    return f"brand/mark-on-{'dark' if theme.current_mode(page) == 'dark' else 'light'}.svg"


def brand_mark(page, size: int = 28) -> ft.Image:
    return ft.Image(src=brand_mark_src(page), width=size, height=size,
                    fit=ft.ImageFit.CONTAIN, data="brand-mark")


def app_icon(size: int = 40) -> ft.Image:
    return ft.Image(src=APP_ICON_SRC, width=size, height=size, fit=ft.ImageFit.CONTAIN,
                    data="app-icon")


# ---------------------------------------------------------------- header / stepper

def stepper(page, step: Optional[int]) -> ft.Row:
    """Connect · Choose · Move. step = index of the current step (0-2)."""
    items: List[ft.Control] = []
    for i, label in enumerate(STEPS):
        if i:
            items.append(ft.Container(width=24, height=1,
                                      bgcolor=_c(page, "primary" if i <= step else "outlineVariant")))
        if i < step:
            dot = ft.Icon(ft.Icons.CHECK_CIRCLE_ROUNDED, size=14, color=_c(page, "primary"))
        elif i == step:
            dot = ft.Container(width=10, height=10, border_radius=RADIUS["full"],
                               bgcolor=_c(page, "primary"))
        else:
            dot = ft.Container(width=10, height=10, border_radius=RADIUS["full"],
                               border=ft.border.all(2, _c(page, "outline")))
        label_style = theme.text_style("titleSmall" if i == step else "bodyMedium")
        items.append(ft.Row([dot, ft.Text(label, style=label_style,
                                          color=_c(page, "onSurface" if i <= step else "onSurfaceVariant"))],
                            spacing=6, tight=True))
    return ft.Row(items, spacing=8, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER,
                  data="stepper")


def header(page, step: Optional[int] = None, on_settings: Optional[Callable] = None,
           settings_enabled: bool = True,
           settings_disabled_reason: str = "Finish or stop the migration first") -> ft.Container:
    brand = ft.Row([
        brand_mark(page, 28),
        ft.Text(app_config.APP_NAME, style=theme.text_style("titleMedium", letter_spacing=-0.1,
                                                             font_family=theme.family_for(700)),
                color=_c(page, "onSurface")),
    ], spacing=10, tight=True)
    gear = ft.IconButton(
        icon=ft.Icons.SETTINGS_OUTLINED, icon_color=_c(page, "onSurfaceVariant"),
        on_click=on_settings, disabled=not settings_enabled,
        tooltip="Settings" if settings_enabled else settings_disabled_reason,
        data="settings",
    )
    if not settings_enabled:
        # Flutter shows no tooltip on a disabled button, so hovering the dimmed
        # gear explained nothing (a tester read Windows' own "Close" tooltip
        # instead). The wrapper carries the reason.
        gear = ft.Container(content=gear, tooltip=settings_disabled_reason,
                            data="settings_disabled")
    middle = stepper(page, step) if step is not None else ft.Container()
    return ft.Container(
        content=ft.Row([ft.Container(brand, expand=1), middle,
                        ft.Container(ft.Row([gear], alignment=ft.MainAxisAlignment.END), expand=1)],
                       vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=SPACE["lg"]),
        height=HEADER_HEIGHT, padding=ft.padding.only(left=20, right=12),
        bgcolor=_c(page, "surface"),
        border=ft.border.only(bottom=ft.BorderSide(1, _c(page, "outlineVariant"))),
        data="header",
    )


# ---------------------------------------------------------------- body / footer

def body(page, controls: List[ft.Control], spacing: int = SPACE["xl"]) -> ft.Container:
    """The scrollable middle: a centred column, max 640 px wide."""
    column = ft.Column(controls, spacing=spacing, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return ft.Container(
        content=ft.Column([ft.Row([ft.Container(column, width=CONTENT_WIDTH,
                                                padding=ft.padding.only(top=40, bottom=SPACE["2xl"]))],
                                  alignment=ft.MainAxisAlignment.CENTER)],
                          scroll=ft.ScrollMode.AUTO, expand=True),
        expand=True, bgcolor=_c(page, "surface"), padding=ft.padding.symmetric(horizontal=SPACE["xl"]),
        data="body",
    )


FOOTER_ACTION_HEIGHT = 48


def _footer_slot(action: ft.Control) -> ft.Control:
    """Every footer action gets the primary button's 48 px row, aligned to the
    top: a text button (40 px) then centres on the primary button even when
    the primary carries a helper line beneath it (Back sat ~9 px low)."""
    if isinstance(action, ft.Column):
        return action
    return ft.Container(content=action, height=FOOTER_ACTION_HEIGHT, alignment=ft.alignment.center)


def footer(page, actions: List[ft.Control], left: Optional[ft.Control] = None) -> ft.Container:
    row = ft.Row([left or ft.Container(),
                  ft.Row([_footer_slot(a) for a in actions], spacing=SPACE["md"], tight=True,
                         vertical_alignment=ft.CrossAxisAlignment.START)],
                 alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                 vertical_alignment=ft.CrossAxisAlignment.CENTER)
    return ft.Container(
        content=ft.Row([ft.Container(row, width=CONTENT_WIDTH)], alignment=ft.MainAxisAlignment.CENTER),
        padding=ft.padding.symmetric(vertical=SPACE["lg"], horizontal=SPACE["xl"]),
        bgcolor=_c(page, "surface"),
        border=ft.border.only(top=ft.BorderSide(1, _c(page, "outlineVariant"))),
        data="footer",
    )


def screen(page, content: ft.Control, step: Optional[int] = None, footer_bar: Optional[ft.Control] = None,
           on_settings: Optional[Callable] = None, settings_enabled: bool = True) -> ft.Column:
    """Assemble header + body + footer into a full-window screen."""
    parts = [header(page, step, on_settings, settings_enabled), content]
    if footer_bar is not None:
        parts.append(footer_bar)
    return ft.Column(parts, spacing=0, expand=True)


# ---------------------------------------------------------------- buttons

def _pill(page, height: int, pad: int, label_role: str) -> dict:
    return dict(shape=ft.StadiumBorder(), padding=ft.padding.symmetric(horizontal=pad),
                text_style=theme.text_style(label_role))


def primary_button(page, label: str, on_click=None, disabled: bool = False, icon=None,
                   large: bool = True) -> ft.FilledButton:
    """The one primary action per view: a 48 px pill (40 px when not large)."""
    h = 48 if large else 40
    return ft.FilledButton(
        text=label, icon=icon, on_click=on_click, disabled=disabled, height=h,
        style=ft.ButtonStyle(**_pill(page, h, 24, "titleMedium" if large else "labelLarge")),
    )


def tonal_button(page, label: str, on_click=None, disabled: bool = False, icon=None) -> ft.FilledTonalButton:
    return ft.FilledTonalButton(text=label, icon=icon, on_click=on_click, disabled=disabled, height=40,
                                style=ft.ButtonStyle(**_pill(page, 40, 16, "labelLarge")))


def danger_button(page, label: str, on_click=None, data: Optional[str] = None) -> ft.FilledButton:
    """Filled button for a destructive choice (Stop, Delete everything).

    Dark uses the deep errorContainer with light text: the Dark error token is
    a pale pink that read washed out with dark red text. Light keeps error red
    with white text."""
    dark = theme.current_mode(page) == "dark"
    bg = _c(page, "errorContainer" if dark else "error")
    fg = _c(page, "onErrorContainer" if dark else "onError")
    return ft.FilledButton(
        text=label, on_click=on_click, height=40, data=data,
        style=ft.ButtonStyle(shape=ft.StadiumBorder(), bgcolor=bg, color=fg,
                             padding=ft.padding.symmetric(horizontal=SPACE["xl"]),
                             text_style=theme.text_style("labelLarge")))


def outlined_button(page, label: str, on_click=None, disabled: bool = False, icon=None) -> ft.OutlinedButton:
    return ft.OutlinedButton(text=label, icon=icon, on_click=on_click, disabled=disabled, height=48,
                             style=ft.ButtonStyle(**_pill(page, 48, 20, "labelLarge")))


def text_button(page, label: str, on_click=None, disabled: bool = False, icon=None,
                danger: bool = False) -> ft.TextButton:
    style = ft.ButtonStyle(**_pill(page, 40, 12, "labelLarge"))
    if danger:
        style.color = _c(page, "error")
    return ft.TextButton(text=label, icon=icon, on_click=on_click, disabled=disabled, height=40, style=style)


# ---------------------------------------------------------------- surfaces

def card(page, content: ft.Control, padding: int = 20, data: Optional[str] = None) -> ft.Container:
    """Outlined card on surfaceContainerLow, radius lg (16)."""
    return ft.Container(
        content=content, padding=padding, bgcolor=_c(page, "surfaceContainerLow"),
        border=ft.border.all(1, _c(page, "outlineVariant")), border_radius=RADIUS["lg"],
        data=data or "card",
    )


_CHIPS = {
    # kind: (container role, on-container role, icon)
    "done": ("successContainer", "onSuccessContainer", ft.Icons.CHECK_ROUNDED),
    "moving": ("primaryContainer", "onPrimaryContainer", ft.Icons.AUTORENEW_ROUNDED),
    "waiting": ("surfaceContainerHigh", "onSurfaceVariant", ft.Icons.SCHEDULE_ROUNDED),
    "reconnect": ("errorContainer", "onErrorContainer", ft.Icons.LINK_OFF_ROUNDED),
    "stopped": ("warningContainer", "onWarningContainer", ft.Icons.STOP_CIRCLE_OUTLINED),
    "info": ("secondaryContainer", "onSecondaryContainer", None),
    "private": ("surfaceContainerHigh", "onSurfaceVariant", ft.Icons.LOCK_OUTLINE_ROUNDED),
    "split": ("warningContainer", "onWarningContainer", ft.Icons.INFO_OUTLINE_ROUNDED),
    "already": ("successContainer", "onSuccessContainer", ft.Icons.CHECK_ROUNDED),
}


def chip(page, kind: str, label: str, tooltip: Optional[str] = None) -> ft.Container:
    """Small status pill (Done, Moving, Private, Will be split..., Already moved)."""
    bg, fg, icon = _CHIPS[kind]
    parts: List[ft.Control] = []
    if icon:
        parts.append(ft.Icon(icon, size=14, color=_c(page, fg)))
    parts.append(ft.Text(label, style=theme.text_style("labelMedium"), color=_c(page, fg)))
    return ft.Container(ft.Row(parts, spacing=4, tight=True), bgcolor=_c(page, bg),
                        border_radius=RADIUS["full"], padding=ft.padding.symmetric(horizontal=8, vertical=2),
                        tooltip=tooltip, data=f"chip:{kind}")


_BANNERS = {
    "error": ("errorContainer", "onErrorContainer", ft.Icons.ERROR_OUTLINE_ROUNDED),
    "warning": ("warningContainer", "onWarningContainer", ft.Icons.HOURGLASS_TOP_ROUNDED),
    "info": ("infoContainer", "onInfoContainer", ft.Icons.INFO_OUTLINE_ROUNDED),
    "success": ("successContainer", "onSuccessContainer", ft.Icons.CHECK_CIRCLE_ROUNDED),
}


def banner(page, kind: str, message: str, action: Optional[ft.Control] = None) -> ft.Container:
    """Inline wait/attention banner (S3): one sentence + optional action."""
    bg, fg, icon = _BANNERS[kind]
    row: List[ft.Control] = [ft.Icon(icon, size=20, color=_c(page, fg)),
                             ft.Text(message, style=theme.text_style("bodyMedium"), color=_c(page, fg),
                                     expand=True)]
    if action is not None:
        row.append(action)
    return ft.Container(ft.Row(row, spacing=SPACE["md"], vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        bgcolor=_c(page, bg), border_radius=RADIUS["md"],
                        padding=ft.padding.symmetric(horizontal=SPACE["lg"], vertical=SPACE["md"]),
                        data=f"banner:{kind}")


def toast(page, message: str, kind: str = "info") -> ft.SnackBar:
    """Show a toast (inverse surface, 5 s per the motion tokens) and return it."""
    icon = {"success": ft.Icons.CHECK_CIRCLE_ROUNDED, "error": ft.Icons.ERROR_OUTLINE_ROUNDED}.get(
        kind, ft.Icons.INFO_OUTLINE_ROUNDED)
    bar = ft.SnackBar(
        content=ft.Row([ft.Icon(icon, size=20, color=_c(page, "onInverseSurface")),
                        ft.Text(message, style=theme.text_style("bodyMedium"),
                                color=_c(page, "onInverseSurface"))], spacing=SPACE["md"]),
        bgcolor=_c(page, "inverseSurface"), duration=theme.TOKENS["motion"]["toastHold"]["ms"],
        behavior=ft.SnackBarBehavior.FLOATING, shape=ft.RoundedRectangleBorder(radius=RADIUS["sm"]),
        # Float above the footer (48 px buttons + padding + border); it used to
        # cover the footer's buttons.
        margin=ft.margin.only(left=SPACE["xl"], right=SPACE["xl"],
                              bottom=FOOTER_ACTION_HEIGHT + 2 * SPACE["lg"] + 12),
    )
    try:
        page.open(bar)
    except Exception:
        pass  # pages without an event loop (tests) just get the control back
    return bar


def skeleton(page, width: Optional[int] = None, height: int = 16, radius: int = RADIUS["sm"]) -> ft.Container:
    """Placeholder block for loading states (pulses via animate_opacity)."""
    return ft.Container(width=width, height=height, border_radius=radius,
                        bgcolor=_c(page, "surfaceContainerHigh"), opacity=1.0,
                        animate_opacity=theme.motion("skeletonPulse"), data="skeleton")


# Placeholder marks in assets/brand/ (vector, so sharp at any size and DPI); swap
# in the official assets there without touching any screen.
SERVICE_MARKS = {
    "spotify": "brand/service-spotify.svg",
    "youtube": "brand/service-youtube-music.svg",
    "youtube_music": "brand/service-youtube-music.svg",
}


def service_mark(page, service: str, size: int = 40) -> ft.Container:
    """Logo for Spotify / YouTube Music; unknown services get the neutral circle."""
    src = SERVICE_MARKS.get(service)
    if src is None:
        return ft.Container(width=size, height=size, border_radius=RADIUS["full"],
                            bgcolor=_c(page, "surfaceContainerHighest"),
                            border=ft.border.all(1, _c(page, "outlineVariant")),
                            data=f"mark:{service}")
    return ft.Container(ft.Image(src=src, width=size, height=size, fit=ft.ImageFit.CONTAIN),
                        width=size, height=size, data=f"mark:{service}")
