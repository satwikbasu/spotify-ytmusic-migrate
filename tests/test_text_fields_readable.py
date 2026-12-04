"""Every text field sets its typed-text colour from the theme.

A release test found typed text invisible (Client ID, Light) and very pale (song
search, Light): without an explicit colour Flet falls back to a default that
doesn't follow our tokens on these surfaces."""

import ast
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "src" / "ui"


def test_every_text_field_sets_its_text_colour():
    missing = []
    for f in sorted(UI.rglob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "TextField":
                if not any(k.arg == "color" for k in node.keywords):
                    missing.append(f"{f.relative_to(UI)}:{node.lineno}")
    assert missing == []


def test_every_text_field_has_a_readable_placeholder_or_caption():
    """Every field says what goes in it, in a theme colour (an empty white box
    read as broken in a release test)."""
    missing = []
    for f in sorted(UI.rglob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "TextField":
                kw = {k.arg for k in node.keywords}
                if "hint_text" not in kw or "hint_style" not in kw:
                    missing.append(f"{f.relative_to(UI)}:{node.lineno}")
    assert missing == []
