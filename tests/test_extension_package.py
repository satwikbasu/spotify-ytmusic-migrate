"""The extension folder loads as-is with Load unpacked (no build step)."""

import json
import re
from pathlib import Path

from src.capture import constants

EXT = Path(__file__).resolve().parent.parent / "extension"


def test_manifest_keeps_the_pinned_id_and_points_at_real_icons():
    m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert m["key"] == constants.DEV_CHROMIUM_EXTENSION_KEY
    for path in list(m["icons"].values()) + list(m["action"]["default_icon"].values()):
        assert (EXT / path).is_file(), path


def test_popup_has_no_inline_script_or_remote_resources():
    """MV3's CSP blocks inline scripts; a remote font/script would also leak usage."""
    html = (EXT / "popup.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    for text in (html, (EXT / "popup.css").read_text(encoding="utf-8")):
        assert "http://" not in text and "https://" not in text
    for rel in re.findall(r'(?:src|href)="([^"]+)"', html):
        assert (EXT / rel).is_file(), rel


def test_popup_never_puts_the_account_name_into_html():
    """The account name comes from a web page: it must go in as text only.
    The single innerHTML use carries the popup's own constant icon markup."""
    js = (EXT / "popup.js").read_text(encoding="utf-8")
    uses = [line for line in js.splitlines() if "innerHTML" in line]
    assert len(uses) == 1 and "ICONS[d.icon]" in uses[0]
    assert "textContent = p.strong" in js
