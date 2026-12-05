"""Shared UI kit: measured design specs, theme-correct colours, no literals."""

import re
from pathlib import Path

import flet as ft
import pytest

from src.ui import kit, theme

REPO = Path(__file__).resolve().parent.parent


class LightPage:
    theme_mode = ft.ThemeMode.LIGHT


class DarkPage:
    theme_mode = ft.ThemeMode.DARK


def _find(control, pred):
    """Depth-first search through a control tree."""
    stack = [control]
    while stack:
        c = stack.pop()
        if c is None:
            continue
        if pred(c):
            return c
        for attr in ("content", "controls", "actions"):
            v = getattr(c, attr, None)
            if isinstance(v, list):
                stack.extend(v)
            elif isinstance(v, ft.Control):
                stack.append(v)
    return None


def test_kit_source_has_no_literal_colours():
    """The old UI's black-on-black came from hard-coded colours. Never again."""
    src = (REPO / "src/ui/kit.py").read_text(encoding="utf-8")
    assert not re.search(r"#[0-9A-Fa-f]{6}\b", src)
    assert "Colors.BLACK" not in src and "Colors.WHITE" not in src


def test_header_matches_the_design():
    h = kit.header(LightPage(), step=1)
    assert h.height == 64
    assert h.border.bottom.width == 1
    assert _find(h, lambda c: getattr(c, "data", None) == "stepper") is not None


def test_header_without_step_has_no_stepper():
    """S4 Done and Settings show no stepper."""
    assert _find(kit.header(LightPage()), lambda c: getattr(c, "data", None) == "stepper") is None


def test_settings_gear_can_be_disabled_with_a_reason():
    h = kit.header(LightPage(), step=2, settings_enabled=False)
    gear = _find(h, lambda c: getattr(c, "data", None) == "settings")
    assert gear.disabled is True
    assert gear.tooltip == "Finish or stop the migration first"


def test_stepper_marks_done_current_and_upcoming():
    s = kit.stepper(LightPage(), step=1)
    icons = [c for c in s.controls if isinstance(c, ft.Row)
             for c in c.controls if isinstance(c, ft.Icon)]
    assert [i.name for i in icons] == [ft.Icons.CHECK_CIRCLE_ROUNDED]  # only Connect is done
    connectors = [c for c in s.controls if isinstance(c, ft.Container) and c.height == 1]
    assert [c.bgcolor for c in connectors] == [theme.TOKENS["color"]["light"]["accent"],
                                               ft.Colors.OUTLINE_VARIANT]


def test_primary_button_is_the_48px_pill():
    b = kit.primary_button(LightPage(), "Choose what to move →")
    assert b.height == 48
    shape = b.style.shape  # Flet stores it per state: {ControlState.DEFAULT: ...}
    shape = shape.get(ft.ControlState.DEFAULT) if isinstance(shape, dict) else shape
    assert isinstance(shape, ft.StadiumBorder)


@pytest.mark.parametrize("page,mode", [(LightPage(), "light"), (DarkPage(), "dark")])
def test_card_surface_uses_the_token_for_the_rendered_mode(page, mode):
    """surfaceContainerLow renders BLACK by name in Flet 0.28 (measured)."""
    c = kit.card(page, ft.Text("x"))
    assert c.bgcolor == theme.TOKENS["color"][mode]["surfaceContainerLow"]
    assert c.border_radius == theme.RADIUS["lg"]


def _contrast(a, b):
    def lum(h):
        h = h.lstrip("#")[-6:]
        rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("kind", sorted(kit._CHIPS) + [f"banner:{k}" for k in sorted(kit._BANNERS)])
def test_every_chip_and_banner_is_readable(mode, kind):
    table, key = (kit._BANNERS, kind.split(":")[1]) if kind.startswith("banner:") else (kit._CHIPS, kind)
    bg, fg = table[key][0], table[key][1]
    c = theme.TOKENS["color"][mode]
    assert _contrast(c[fg], c[bg]) >= 4.5, f"{mode} {kind}: {fg} on {bg}"


def test_screen_is_header_body_footer():
    page = LightPage()
    s = kit.screen(page, kit.body(page, [ft.Text("hello")]), step=0,
                   footer_bar=kit.footer(page, [kit.primary_button(page, "Go")]))
    assert [c.data for c in s.controls] == ["header", "body", "footer"]
    assert s.expand is True


def test_body_is_a_centred_640px_scrolling_column():
    b = kit.body(LightPage(), [ft.Text("x")])
    column = _find(b, lambda c: isinstance(c, ft.Column) and c.scroll == ft.ScrollMode.AUTO)
    assert column is not None
    assert _find(b, lambda c: isinstance(c, ft.Container) and c.width == kit.CONTENT_WIDTH) is not None


def test_footer_actions_share_one_48px_row():
    """Release test: Back sat ~9 px below the primary button's centre."""
    page = LightPage()
    f = kit.footer(page, [kit.text_button(page, "Back"), kit.primary_button(page, "Go")])
    slots = _find(f, lambda c: isinstance(c, ft.Row) and c.vertical_alignment == ft.CrossAxisAlignment.START)
    assert slots is not None
    assert all(getattr(s, "height", None) == kit.FOOTER_ACTION_HEIGHT for s in slots.controls)


def test_toasts_float_above_the_footer():
    """Release test: the 'report saved' toast covered the footer buttons."""
    bar = kit.toast(LightPage(), "Saved")
    assert bar.margin.bottom >= kit.FOOTER_ACTION_HEIGHT + 2 * theme.SPACE["lg"]


def test_a_disabled_gear_still_explains_itself():
    h = kit.header(LightPage(), step=2, settings_enabled=False)
    wrapper = _find(h, lambda c: getattr(c, "data", None) == "settings_disabled")
    assert wrapper.tooltip == "Finish or stop the migration first"
