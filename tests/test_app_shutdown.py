"""Prompt, quiet shutdown: cleanup survives a stuck worker, runs once, releases
the sleep inhibitor, and a watchdog guarantees the process really ends."""

import logging
import threading
import time
from unittest.mock import MagicMock, Mock, patch

import main


def _app_state(**extra):
    state = {'migration_manager': Mock(), 'cache_manager': Mock(),
             'capture_hub': Mock(), 'sleep_guard': Mock()}
    state.update(extra)
    return state


class TestCleanup:
    def test_stuck_worker_does_not_skip_closing_the_database(self):
        """The old code let manager.stop()'s TimeoutError abort cleanup, so the
        database was only closed much later by __del__ at interpreter exit."""
        state = _app_state()
        state['migration_manager'].stop.side_effect = TimeoutError("worker stuck")
        main.cleanup_app_state(state)
        state['cache_manager'].close.assert_called_once()
        state['capture_hub'].stop.assert_called_once()

    def test_stop_wait_is_bounded_and_short(self):
        state = _app_state()
        main.cleanup_app_state(state)
        timeout = state['migration_manager'].stop.call_args.kwargs['timeout']
        assert 0 < timeout <= 10

    def test_a_failing_step_does_not_block_the_next(self):
        state = _app_state()
        state['capture_hub'].stop.side_effect = RuntimeError("socket gone")
        main.cleanup_app_state(state)
        state['migration_manager'].stop.assert_called_once()
        state['cache_manager'].close.assert_called_once()

    def test_sleep_inhibitor_is_released_on_quit(self):
        state = _app_state()
        main.cleanup_app_state(state)
        state['sleep_guard'].stop.assert_called_once()

    def test_cleanup_runs_once_even_if_called_twice(self):
        state = _app_state()
        main.cleanup_app_state(state)
        main.cleanup_app_state(state)
        state['migration_manager'].stop.assert_called_once()
        state['cache_manager'].close.assert_called_once()

    def test_tray_quit_releases_sleep_inhibitor(self):
        """Tray 'Quit' has no handle on the guard except through app_state."""
        state = _app_state()
        main.quit_application(MagicMock(), state)
        state['sleep_guard'].stop.assert_called_once()


class TestExitWatchdog:
    def test_quit_arms_watchdog_that_forces_exit_if_process_lingers(self):
        exits = []
        state = _app_state(exit_fn=exits.append, exit_grace_seconds=0.05)
        main.quit_application(MagicMock(), state)
        deadline = time.time() + 2
        while not exits and time.time() < deadline:
            time.sleep(0.01)
        assert exits == [0]

    def test_without_an_exit_function_nothing_is_armed(self):
        """Tests and embedders never get a surprise os._exit."""
        before = threading.active_count()
        main.quit_application(MagicMock(), _app_state())
        assert threading.active_count() <= before

    def test_watchdog_thread_is_daemon(self):
        thread = main.arm_exit_watchdog(Mock(), grace_seconds=60)
        assert thread.daemon is True


class TestFinalizeExit:
    def test_flushes_logs_releases_lock_then_exits(self):
        order = []
        lock = Mock(release=lambda: order.append("lock"))
        with patch.object(logging, "shutdown", lambda: order.append("logs")):
            main.finalize_exit(0, lock=lock, exit_fn=lambda code: order.append(("exit", code)))
        assert order == ["lock", "logs", ("exit", 0)]

    def test_lock_release_failure_still_exits(self):
        lock = Mock(release=Mock(side_effect=OSError))
        codes = []
        main.finalize_exit(3, lock=lock, exit_fn=codes.append)
        assert codes == [3]
