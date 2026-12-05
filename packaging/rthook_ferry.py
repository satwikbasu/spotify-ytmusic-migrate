"""PyInstaller runtime hook for the packaged Ferry app (runs before main.py).

Kept stdlib-only and tiny: it also runs when the browser starts the app as a
native-messaging host, which has to answer quickly.
"""

import os
import sys

if getattr(sys, "frozen", False):
    _app_dir = os.path.dirname(os.path.abspath(sys.executable))

    # Fixed working directory: the install folder. Flet looks for a client in
    # "<cwd>/build/<os>/" before its own, and python-dotenv reads "<cwd>/.env";
    # neither should depend on where the user happened to start the app from.
    try:
        os.chdir(_app_dir)
    except OSError:
        pass

    # Linux: the window client is unpacked inside the bundle at build time.
    # Point Flet at it so nothing is unpacked into ~/.flet on first start.
    if sys.platform.startswith("linux"):
        # PyInstaller's bootloader points LD_LIBRARY_PATH at the bundle for this
        # process. Child processes (the window client, xdg-open, the browser)
        # must use the system's libraries, or a bundled libstdc++ / libz from
        # the build machine can break the user's GTK and GL drivers. This
        # process already has its libraries mapped, so it is not affected.
        _orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        if _orig:
            os.environ["LD_LIBRARY_PATH"] = _orig
        else:
            os.environ.pop("LD_LIBRARY_PATH", None)

        _client = os.path.join(getattr(sys, "_MEIPASS", _app_dir), "flet_desktop", "app", "flet")
        if os.path.isfile(os.path.join(_client, "flet")):
            os.environ["FLET_VIEW_PATH"] = _client
