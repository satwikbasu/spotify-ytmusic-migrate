"""The UI theme is generated from the design tokens, in both modes.

The old UI hard-coded colours (black text, fixed dark greys) while following the
OS theme, so dark mode rendered black on near-black. Every colour now comes from
tokens.json via ft.Theme, and contrast is checked here so a bad token can never
bring that back.
"""

import json
from pathlib import Path

import flet as ft
import pytest

from src.ui import theme

REPO = Path(__file__).resolve().parent.parent
MODES = ("light", "dark")


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")[-6:]
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_runtime_tokens_match_the_design_export():
    """src/ui/design_tokens.json ships with the app; docs/design/tokens.json is the
    designer's file. They must never drift apart."""
    shipped = json.loads((REPO / "src/ui/design_tokens.json").read_text(encoding="utf-8"))
    design = json.loads((REPO / "docs/design/tokens.json").read_text(encoding="utf-8"))
    assert shipped == design


@pytest.mark.parametrize("mode", MODES)
def test_every_token_colour_reaches_the_theme(mode):
    """Each token role is either a ColorScheme field or an extra; none is dropped."""
    scheme = theme.color_scheme(mode)
    extras = theme.extras(mode)
    for role, value in theme.TOKENS["color"][mode].items():
        field = theme.snake(role)
        if field in theme.SCHEME_FIELDS:
            assert getattr(scheme, field) == value, role
        else:
            assert extras[role] == value, role


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("fg,bg", [
    ("onSurface", "surface"),
    ("onSurfaceVariant", "surface"),
    ("onSurface", "surfaceContainerLow"),
    ("onSurfaceVariant", "surfaceContainerLow"),
    ("onPrimary", "primary"),
    ("onPrimaryContainer", "primaryContainer"),
    ("onError", "error"),
    ("onErrorContainer", "errorContainer"),
    ("onSuccessContainer", "successContainer"),
    ("onWarningContainer", "warningContainer"),
    ("onInfoContainer", "infoContainer"),
])
def test_text_colours_meet_wcag_aa(mode, fg, bg):
    c = theme.TOKENS["color"][mode]
    assert contrast(c[fg], c[bg]) >= 4.5, f"{mode}: {fg} on {bg} = {contrast(c[fg], c[bg]):.2f}"


def test_both_themes_are_material3_with_the_brand_font():
    for mode in MODES:
        t = theme.build_theme(mode)
        assert t.use_material3 is True
        assert t.color_scheme.primary == theme.TOKENS["color"][mode]["primary"]
        assert t.font_family == "Figtree"


def test_text_theme_follows_the_type_scale():
    tt = theme.text_theme()
    styles = theme.TOKENS["typography"]["styles"]
    m3_roles = [r for r in styles if theme.snake(r) in theme._TEXT_THEME_FIELDS]
    assert len(m3_roles) >= 12  # the full Material 3 scale, not a silent subset
    for role in m3_roles:
        spec = styles[role]
        style = getattr(tt, theme.snake(role))
        assert style.size == spec["size"], role
        assert style.letter_spacing == spec["letterSpacing"], role
        assert style.height == pytest.approx(spec["lineHeight"] / spec["size"]), role
        assert style.font_family == theme.family_for(spec["weight"], spec["family"]), role


@pytest.mark.parametrize("weight,expected", [
    (400, "Figtree"), (500, "Figtree Medium"), (600, "Figtree SemiBold"), (700, "Figtree Bold"),
])
def test_each_weight_has_its_own_bundled_family(weight, expected):
    """Flet registers one file per family, so weights are separate families;
    otherwise Flutter would fake bold from the regular file."""
    assert theme.family_for(weight) == expected
    assert expected in theme.FONTS


def test_registered_font_files_exist():
    for family, rel in theme.FONTS.items():
        assert (REPO / "assets" / rel).is_file(), f"{family}: assets/{rel} missing"


def test_apply_sets_both_themes_fonts_and_mode():
    class FakePage:
        pass
    page = FakePage()
    theme.apply(page, mode="system")
    assert page.fonts == theme.FONTS
    assert page.theme.color_scheme.surface == theme.TOKENS["color"]["light"]["surface"]
    assert page.dark_theme.color_scheme.surface == theme.TOKENS["color"]["dark"]["surface"]
    assert page.theme_mode == ft.ThemeMode.SYSTEM


def test_non_material_styles_are_still_available():
    """'mono' (the Client ID field) is not a TextTheme role but must be usable."""
    mono = theme.text_style("mono")
    assert mono.font_family.startswith("JetBrains Mono")


class _Page:
    theme_mode = ft.ThemeMode.DARK


def test_role_colours_follow_the_theme_by_name_where_flet_can():
    """Measured by rendering in Flet 0.28: 'primary' etc. resolve by NAME against
    the active theme, so they switch Light/Dark by themselves."""
    assert theme.role_color(_Page(), "primary") == ft.Colors.PRIMARY
    assert theme.role_color(_Page(), "outlineVariant") == ft.Colors.OUTLINE_VARIANT


@pytest.mark.parametrize("role", ["surfaceContainerLowest", "surfaceContainerLow",
                                  "surfaceContainer", "surfaceContainerHigh",
                                  "surfaceContainerHighest", "success", "warningContainer"])
def test_roles_flet_cannot_resolve_by_name_come_from_the_tokens(role):
    """Also measured: by name, surfaceContainerLow rendered BLACK, and
    surfaceContainerHighest rendered Flutter's default instead of our token. Cards
    and panels use these, so they must be the token hex for the rendered mode."""
    assert theme.role_color(_Page(), role) == theme.TOKENS["color"]["dark"][role]


@pytest.mark.parametrize("mode", MODES)
def test_brand_accent_is_visible_as_a_control_colour(mode):
    """Coral (Ferry's spark) marks progress, steps, switches and checkboxes:
    WCAG 1.4.11 asks 3:1 for controls against the surface, and the check or
    thumb drawn on it needs 3:1 too."""
    c = theme.TOKENS["color"][mode]
    assert contrast(c["accent"], c["surface"]) >= 3
    assert contrast(c["accent"], c["surfaceContainerLow"]) >= 3
    assert contrast(c["onAccent"], c["accent"]) >= 3
