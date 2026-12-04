"""python main.py --reset: back to a first launch, for first-time testing."""

from pathlib import Path
from unittest.mock import patch

import pytest

from src.utils.reset import reset_to_first_run


@pytest.fixture
def layout(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    app = home / ".playlist_migrator"
    for d in (app / "run", app / "native_hosts", app / "credentials", repo):
        d.mkdir(parents=True)
    for f in (app / "cache.db", app / "user_config.json", app / "credentials" / "s.enc",
              app / "app.log", app / "run" / "app.lock", app / "native_hosts" / "h.json",
              home / ".spotify_cache.enc", repo / "headers.json", home / "keep-me.txt"):
        f.write_text("x")
    return app, home, repo


def test_reset_wipes_logins_history_and_settings_but_keeps_what_the_app_needs(layout):
    app, home, repo = layout
    with patch("src.utils.encryption.delete_master_key") as key:
        reset_to_first_run(app, home, repo)
    key.assert_called_once()
    assert sorted(p.name for p in app.iterdir()) == ["app.log", "native_hosts", "run"]
    assert (app / "native_hosts" / "h.json").exists()       # browser link stays registered


def test_older_leftovers_are_moved_aside_never_deleted(layout):
    app, home, repo = layout
    with patch("src.utils.encryption.delete_master_key"):
        reset_to_first_run(app, home, repo)
    assert not (home / ".spotify_cache.enc").exists()
    assert (home / ".spotify_cache.enc.bak-reset").exists()
    assert (repo / "headers.json.bak-reset").exists()
    assert (home / "keep-me.txt").exists()                  # nothing else touched


def test_reset_refuses_while_the_app_runs(monkeypatch, capsys):
    import main
    class Held:
        def acquire(self): return False
        def release(self): pass
    monkeypatch.setattr(main, "InstanceLock", Held)
    assert main.run_reset(assume_yes=True) == 1
    assert "Quit it first" in capsys.readouterr().out


def test_reset_needs_the_word_reset(monkeypatch):
    import main
    class Free:
        def acquire(self): return True
        def release(self): pass
    monkeypatch.setattr(main, "InstanceLock", Free)
    with patch("src.utils.reset.reset_to_first_run") as reset:
        assert main.run_reset(ask=lambda _: "yes") == 1
        reset.assert_not_called()
        reset.return_value = ["did it"]
        assert main.run_reset(ask=lambda _: "RESET") == 0
        reset.assert_called_once()
