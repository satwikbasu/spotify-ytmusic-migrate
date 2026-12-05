"""App theme generated from the design tokens (docs/design/tokens.json).

Every colour, text style, radius, shadow and animation timing in the UI comes
from here. The old UI hard-coded colours (black text, fixed dark greys) while
following the OS theme, which made dark mode unreadable; nothing in a screen
should use a literal colour again. Use ``color(page, role)`` /
``text_style(role)`` / ``SPACE`` / ``RADIUS`` / ``shadow(level, mode)`` /
``motion(name)`` instead.
"""

import inspect
import json
import re
from pathlib import Path
from typing import Any, Dict, List

import flet as ft

TOKENS: Dict[str, Any] = json.loads(
    (Path(__file__).resolve().parent / "design_tokens.json").read_text(encoding="utf-8")
)

# Fonts live in <repo>/assets/fonts (flet serves assets/ as the asset root).
# Flet registers ONE file per family, so each weight gets its own family name;
# otherwise Flutter fakes bold from the regular file.
FONTS: Dict[str, str] = {
    "Figtree": "fonts/Figtree-Regular.ttf",
    "Figtree Medium": "fonts/Figtree-Medium.ttf",
    "Figtree SemiBold": "fonts/Figtree-SemiBold.ttf",
    "Figtree Bold": "fonts/Figtree-Bold.ttf",
    "JetBrains Mono": "fonts/JetBrainsMono-Regular.ttf",
    "JetBrains Mono Medium": "fonts/JetBrainsMono-Medium.ttf",
}
_WEIGHT_SUFFIX = {400: "", 500: " Medium", 600: " SemiBold", 700: " Bold"}

# ColorScheme fields available in Flet 0.28 (surfaceContainerHighest is not one;
# it is served through extras like success/warning/info).
SCHEME_FIELDS = {
    "primary", "on_primary", "primary_container", "on_primary_container",
    "secondary", "on_secondary", "secondary_container", "on_secondary_container",
    "tertiary", "on_tertiary", "tertiary_container", "on_tertiary_container",
    "error", "on_error", "error_container", "on_error_container",
    "surface", "on_surface", "on_surface_variant",
    "surface_container_lowest", "surface_container_low", "surface_container",
    "surface_container_high",
    "outline", "outline_variant", "inverse_surface", "on_inverse_surface",
    "inverse_primary", "shadow", "scrim",
}

SPACE: Dict[str, int] = TOKENS["spacing"]
RADIUS: Dict[str, int] = TOKENS["radius"]


def snake(name: str) -> str:
    """camelCase token role -> snake_case Flet field (surfaceContainerLow -> surface_container_low)."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def family_for(weight: int, family: str = "Figtree") -> str:
    """Bundled family name for a token family + weight (unknown weights -> nearest)."""
    nearest = min(_WEIGHT_SUFFIX, key=lambda w: abs(w - int(weight)))
    if family.startswith("JetBrains"):
        return "JetBrains Mono Medium" if nearest >= 500 else "JetBrains Mono"
    return f"Figtree{_WEIGHT_SUFFIX[nearest]}"


def color_scheme(mode: str) -> ft.ColorScheme:
    roles = TOKENS["color"][mode]
    return ft.ColorScheme(**{snake(k): v for k, v in roles.items() if snake(k) in SCHEME_FIELDS})


def extras(mode: str) -> Dict[str, str]:
    """Token colours Flet's ColorScheme cannot hold (success, warning, info, ...)."""
    return {k: v for k, v in TOKENS["color"][mode].items() if snake(k) not in SCHEME_FIELDS}


def text_style(role: str, **overrides) -> ft.TextStyle:
    """A text style from the type scale, e.g. text_style("titleMedium")."""
    spec = TOKENS["typography"]["styles"][role]
    style = dict(
        size=spec["size"],
        font_family=family_for(spec["weight"], spec["family"]),
        height=spec["lineHeight"] / spec["size"],
        letter_spacing=spec["letterSpacing"],
    )
    style.update(overrides)
    return ft.TextStyle(**style)


# Material 3 text-theme roles Flet accepts. Other token styles (e.g. "mono" for the
# Client ID) are used directly via text_style(role).
_TEXT_THEME_FIELDS = set(inspect.signature(ft.TextTheme.__init__).parameters) - {"self"}


def text_theme() -> ft.TextTheme:
    return ft.TextTheme(**{snake(role): text_style(role)
                           for role in TOKENS["typography"]["styles"]
                           if snake(role) in _TEXT_THEME_FIELDS})


def build_theme(mode: str) -> ft.Theme:
    return ft.Theme(
        color_scheme=color_scheme(mode),
        text_theme=text_theme(),
        font_family="Figtree",
        use_material3=True,
    )


def shadow(level: str, mode: str) -> List[ft.BoxShadow]:
    """Elevation shadows (level0..level3) with the mode's opacity."""
    base = TOKENS["color"][mode]["shadow"]
    key = "opacityDark" if mode == "dark" else "opacityLight"
    return [
        ft.BoxShadow(
            offset=ft.Offset(s["x"], s["y"]), blur_radius=s["blur"], spread_radius=s["spread"],
            color=ft.Colors.with_opacity(s[key], base),
        )
        for s in TOKENS["elevation"][level]
    ]


_CURVES = {
    "easeOut": ft.AnimationCurve.EASE_OUT,
    "easeIn": ft.AnimationCurve.EASE_IN,
    "easeInOut": ft.AnimationCurve.EASE_IN_OUT,
    "easeOutCubic": ft.AnimationCurve.EASE_OUT_CUBIC,
    "easeInCubic": ft.AnimationCurve.EASE_IN_CUBIC,
    "easeInOutCubic": ft.AnimationCurve.EASE_IN_OUT_CUBIC,
}


def motion(name: str) -> ft.Animation:
    """A token animation, e.g. motion("standard") -> 240 ms easeInOutCubic."""
    spec = TOKENS["motion"][name]
    return ft.Animation(spec["ms"], _CURVES.get(spec["curve"] or "easeInOut", ft.AnimationCurve.EASE_IN_OUT))


def current_mode(page) -> str:
    """'light' or 'dark' as actually rendered (resolves SYSTEM via the platform)."""
    mode = getattr(page, "theme_mode", ft.ThemeMode.SYSTEM)
    if mode == ft.ThemeMode.DARK:
        return "dark"
    if mode == ft.ThemeMode.LIGHT:
        return "light"
    brightness = getattr(page, "platform_brightness", None)
    return "dark" if brightness == ft.Brightness.DARK else "light"


def color(page, role: str) -> str:
    """A token colour for whatever mode the page is showing (incl. extras)."""
    return TOKENS["color"][current_mode(page)][role]


# Role names Flet 0.28 resolves against the ACTIVE theme at render time, so they
# follow Light/Dark by themselves. Verified by rendering: surfaceContainer*
# roles do not resolve by name (surfaceContainerLow rendered black;
# surfaceContainerHighest rendered Flutter's default, not our token), and extras
# like success have no name at all. Those come from the tokens as hex for the
# rendered mode, so screens must re-apply them when the theme mode changes.
NAME_RESOLVABLE = {
    role for role in TOKENS["color"]["light"]
    if snake(role) in SCHEME_FIELDS and hasattr(ft.Colors, snake(role).upper())
}


def role_color(page, role: str) -> str:
    """The colour to use for a token role: its theme NAME where Flet resolves it
    (auto Light/Dark), otherwise the token hex for the page's rendered mode."""
    if role in NAME_RESOLVABLE:
        return getattr(ft.Colors, snake(role).upper())
    return color(page, role)


_MODES = {"light": ft.ThemeMode.LIGHT, "dark": ft.ThemeMode.DARK, "system": ft.ThemeMode.SYSTEM}


def apply(page, mode: str = "system") -> None:
    """Install fonts and both themes on the page; mode = light | dark | system."""
    page.fonts = FONTS
    page.theme = build_theme("light")
    page.dark_theme = build_theme("dark")
    page.theme_mode = _MODES[mode]


def switch(page, value: bool, on_change, data: str = "") -> ft.Switch:
    """The app's switch. OFF is a visible knob (onSurfaceVariant) on a raised
    track with an outline, readable in Light and Dark; ON is the brand accent."""
    return ft.Switch(
        value=value, on_change=on_change, data=data,
        active_track_color=role_color(page, "accent"), thumb_color={ft.ControlState.SELECTED: role_color(page, "onAccent"),
                     ft.ControlState.DEFAULT: role_color(page, "onSurfaceVariant")},
        inactive_track_color=role_color(page, "surfaceContainerHighest"),
        track_outline_color=role_color(page, "accent" if value else "outline"),
        thumb_icon={ft.ControlState.SELECTED: ft.Icons.CHECK_ROUNDED})
