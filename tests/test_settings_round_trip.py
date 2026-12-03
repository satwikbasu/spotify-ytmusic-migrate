"""Back from Settings returns to the screen the gear was pressed on.

Each screen was rebuilt separately; they must all open Settings through
SettingsScreen.open_from so the origin is recorded (otherwise Back always
landed on Connect)."""

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["welcome_screen", "playlist_selection_screen", "results_screen"])
def test_gear_opens_settings_with_its_origin(name):
    src = (REPO / "src/ui/screens" / f"{name}.py").read_text(encoding="utf-8")
    assert "SettingsScreen.open_from(self)" in src
    assert "navigate_to(SettingsScreen" not in src
