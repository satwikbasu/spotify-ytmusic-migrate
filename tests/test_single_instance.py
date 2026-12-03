"""Single-instance guard: one running copy, the second asks the first to show."""

import os
import subprocess
import sys
import threading
import types
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.capture import protocol
from src.capture.hub import CaptureHub
from src.capture.session_store import SessionStore
from src.utils import single_instance
from src.utils.single_instance import InstanceLock, ask_running_instance_to_show

REPO = Path(__file__).resolve().parent.parent
posix_only = pytest.mark.skipif(sys.platform.startswith("win"), reason="AF_UNIX / flock path")


class TestInstanceLock:
    def test_second_copy_cannot_take_the_lock(self, tmp_path):
        first, second = InstanceLock(str(tmp_path)), InstanceLock(str(tmp_path))
        assert first.acquire() is True
        assert second.acquire() is False
        first.release()

    def test_lock_is_free_again_after_release(self, tmp_path):
        first = InstanceLock(str(tmp_path))
        assert first.acquire()
        first.release()
        again = InstanceLock(str(tmp_path))
        assert again.acquire() is True
        again.release()

    def test_acquire_is_idempotent_for_the_holder(self, tmp_path):
        lock = InstanceLock(str(tmp_path))
        assert lock.acquire() and lock.acquire()
        lock.release()
        lock.release()  # safe twice

    def test_lock_dies_with_the_process(self, tmp_path):
        """A crashed copy must not leave the app locked out: the OS drops the lock."""
        code = (
            "import sys; from src.utils.single_instance import InstanceLock;"
            "l = InstanceLock(sys.argv[1]); assert l.acquire(); import os; os._exit(0)"
        )
        subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=REPO, check=True)
        lock = InstanceLock(str(tmp_path))
        assert lock.acquire() is True
        lock.release()

    def test_windows_branch_uses_msvcrt_nonblocking_lock(self, tmp_path, monkeypatch):
        calls = []

        def locking(fd, mode, nbytes):
            calls.append((mode, nbytes))
            if len(calls) == 2:  # the second copy's attempt
                raise OSError(13, "locked")

        fake = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
        monkeypatch.setitem(sys.modules, "msvcrt", fake)
        monkeypatch.setattr(single_instance.sys, "platform", "win32")
        a, b = InstanceLock(str(tmp_path)), InstanceLock(str(tmp_path))
        assert a.acquire() is True
        assert b.acquire() is False
        a.release()
        assert (fake.LK_NBLCK, 1) in calls and (fake.LK_UNLCK, 1) in calls


@posix_only
class TestAskRunningInstance:
    def _hub(self, tmp_path):
        run = str(tmp_path / "run")
        hub = CaptureHub(run_dir=run, store=SessionStore.__new__(SessionStore),
                         address=os.path.join(run, "s.sock"))
        return hub, run

    def test_running_copy_is_asked_to_show_its_window(self, tmp_path):
        hub, run = self._hub(tmp_path)
        shown = threading.Event()
        hub.on_show_request = shown.set
        hub.start()
        try:
            assert ask_running_instance_to_show(run) is True
            assert shown.wait(2)
            assert hub.ports() == []  # the request is not a browser port
        finally:
            hub.stop()

    def test_no_running_copy_returns_false(self, tmp_path):
        assert ask_running_instance_to_show(str(tmp_path)) is False

    def test_hub_without_callback_still_answers(self, tmp_path):
        hub, run = self._hub(tmp_path)
        hub.start()
        try:
            assert ask_running_instance_to_show(run) is True
        finally:
            hub.stop()


class TestClaimSingleInstance:
    def test_first_copy_gets_the_lock_and_does_not_ask(self, tmp_path):
        import main
        ask = Mock()
        lock = main.claim_single_instance(run_dir=str(tmp_path), ask=ask)
        assert lock is not None
        ask.assert_not_called()
        lock.release()

    def test_second_copy_asks_the_first_then_defers(self, tmp_path):
        import main
        holder = InstanceLock(str(tmp_path))
        assert holder.acquire()
        ask = Mock(return_value=True)
        assert main.claim_single_instance(run_dir=str(tmp_path), ask=ask) is None
        ask.assert_called_once_with(str(tmp_path))
        holder.release()

    def test_second_copy_defers_even_when_the_first_cannot_be_reached(self, tmp_path):
        import main
        holder = InstanceLock(str(tmp_path))
        assert holder.acquire()
        ask = Mock(side_effect=OSError("boom"))
        assert main.claim_single_instance(run_dir=str(tmp_path), ask=ask) is None
        holder.release()


class TestNativeHostModeStaysPassive:
    """The browser spawns `main.py --native-host` as a short-lived stdio relay. It must
    never take the instance lock, start a tray, import the GUI, or print to stdout
    anything but native-messaging frames."""

    def _run(self, tmp_path, script):
        env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
        env.pop("PLAYLIST_MIGRATOR_NO_HUB", None)
        return subprocess.run([sys.executable, "-c", script], cwd=REPO, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=60)

    def test_native_host_takes_no_lock_and_prints_only_frames(self, tmp_path):
        script = ("import runpy, sys; sys.argv = ['main.py', '--native-host'];"
                  "runpy.run_path('main.py', run_name='__main__')")
        proc = self._run(tmp_path, script)
        stream = BytesIO(proc.stdout)
        frames = 0
        while protocol.read_frame(stream) is not None:
            frames += 1
        assert stream.read() == b""  # nothing but whole frames
        assert not (tmp_path / ".playlist_migrator" / "run" / "app.lock").exists()

    def test_native_host_never_imports_gui_or_tray(self, tmp_path):
        script = (
            "import runpy, sys; sys.argv = ['main.py', '--native-host']\n"
            "try:\n    runpy.run_path('main.py', run_name='__main__')\n"
            "except SystemExit:\n    pass\n"
            "bad = [m for m in ('flet', 'pystray', 'src.utils.single_instance') if m in sys.modules]\n"
            "sys.stderr.write('LEAKED:' + ','.join(bad))\n"
        )
        proc = self._run(tmp_path, script)
        assert b"LEAKED:" in proc.stderr, proc.stderr  # the probe itself ran
        assert proc.stderr.split(b"LEAKED:")[-1].strip() == b""
