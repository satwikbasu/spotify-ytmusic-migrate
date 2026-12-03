"""Only one running copy of the app, enforced with an OS file lock.

The lock lives in the app's run directory (``~/.playlist_migrator/run/app.lock``).
It is a byte-range lock on Windows (``msvcrt.locking``) and an advisory
``flock`` elsewhere. The OS drops it when the process dies, so a crashed copy
can never lock the user out, and no TCP port is involved.

A second copy that fails to get the lock asks the running one to bring its
window to the front, through the capture hub's IPC (same authenticated channel
the browser host uses), and then exits.

Stdlib only, and never imported by ``main.py --native-host`` mode: the browser's
short-lived host process must not take this lock.
"""

import logging
import os
import sys
from multiprocessing.connection import Client
from typing import Callable, Optional

from src.capture import protocol
from src.capture.constants import MAX_MESSAGE_BYTES
from src.capture.host import discover
from src.capture.paths import private_dir, run_dir as default_run_dir

logger = logging.getLogger(__name__)

LOCK_FILE_NAME = "app.lock"
SHOW_WINDOW = "show_window"
SHOW_WINDOW_ACK = "show_window_ack"
IPC_TIMEOUT_S = 3.0


class InstanceLock:
    """Exclusive, non-blocking, process-lifetime lock on ``<run_dir>/app.lock``."""

    def __init__(self, run_dir: Optional[str] = None):
        self.run_dir = run_dir or default_run_dir()
        self.path = os.path.join(self.run_dir, LOCK_FILE_NAME)
        self._fd: Optional[int] = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Try to become the one running copy. Never blocks."""
        if self._fd is not None:
            return True
        private_dir(self.run_dir)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if sys.platform.startswith("win"):
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if sys.platform.startswith("win"):
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            # POSIX: closing the descriptor drops the flock.
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass


def ask_running_instance_to_show(run_dir: Optional[str] = None,
                                 connect: Callable = Client) -> bool:
    """Ask the running copy (via its capture hub) to show its window.

    Returns True if the running copy acknowledged. False if it could not be
    reached (hub disabled or still starting); that is not an error.
    """
    run_dir = run_dir or default_run_dir()
    found = discover(run_dir)
    if not found:
        return False
    address, key, _ = found
    try:
        conn = connect(address, authkey=key)
    except Exception as exc:
        logger.info("Running copy not reachable over IPC: %s", type(exc).__name__)
        return False
    try:
        conn.send_bytes(protocol.dumps({"v": protocol.V, "type": SHOW_WINDOW}))
        if not conn.poll(IPC_TIMEOUT_S):
            return False
        reply = protocol.loads(conn.recv_bytes(MAX_MESSAGE_BYTES))
        return reply.get("type") == SHOW_WINDOW_ACK
    except (EOFError, OSError, protocol.ProtocolError):
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass
