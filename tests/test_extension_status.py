"""background.js status logic (app_status + sign-in cookie check), run in Node
with a stubbed browser API. Skipped when Node is not installed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@pytest.fixture(scope="module")
def states():
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "background_status.js"),
         str(ROOT / "extension" / "background.js")],
        capture_output=True, text=True, timeout=30, check=True).stdout
    return {s["name"]: s["status"] for s in json.loads(out)}


def test_app_connected_and_signed_in_shows_account(states):
    s = states["app_connected_signed_in"]
    assert s["account"] == "Ann" and s["signedOut"] is False


def test_signed_out_wins_over_app_connected(states):
    s = states["app_connected_signed_out"]
    assert s["signedOut"] is True and s["account"] is None


def test_app_not_connected_is_ready_to_connect(states):
    s = states["app_not_connected_signed_in"]
    assert s["state"] == "connected" and s["account"] is None and s["signedOut"] is False


def test_disconnect_push_clears_account(states):
    assert states["disconnect_push_clears"]["account"] is None


def test_app_not_running(states):
    assert states["app_not_running"]["state"] == "app_not_running"


def test_background_never_reads_cookie_values():
    src = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    start = src.index("async function hasSignInCookie")
    body = src[start:src.index("async function currentStatus")]
    assert ".value" not in body and "console" not in body
