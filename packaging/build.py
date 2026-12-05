"""Build the Ferry desktop bundle (PyInstaller onedir) for the current OS.

Usage (from the repo root, inside a venv with requirements.txt and
packaging/requirements-build.txt installed):

    python packaging/build.py            # -> dist/Ferry/
    python packaging/build.py --zip      # also dist/Ferry-<ver>-<os>-<arch>.zip (Windows)

This is what ``flet pack`` does for Flet 0.28, done explicitly so every step is
visible and controllable:

* PyInstaller runs in this process with Flet's own hook (``flet_cli.__pyinstaller``),
  like ``flet pack``. The window client is copied in after PyInstaller instead
  of through that hook (see the note in ``main()``), to the same place
  (``_internal/flet_desktop/app/flet``) where flet_desktop looks for it.
* Windows: the Flet client (``flet.exe``, the process that owns the window) gets
  Ferry's icon and version strings, using the same resource helpers that
  ``flet pack --icon --product-name`` uses. Without this the taskbar, Alt-Tab and
  Task Manager would show Flet's icon and name.
* Linux: the client archive is unpacked at build time (Flet would otherwise
  unpack it into ``~/.flet`` on first start) and its binary is renamed so the
  window's WM_CLASS is ``ferry``, matching ``StartupWMClass`` in ferry.desktop.
* macOS: not built yet. The structure is ready (``flet_cli`` has the matching
  ``macos_utils`` helpers); see docs/BUILDING.md.

The extension folder is copied next to the executable (``dist/Ferry/extension``)
so the installed app can point the browser's "Load unpacked" at a stable path.
"""

import argparse
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"

PRODUCT_NAME = "Ferry"
EXE_NAME = "Ferry"
COMPANY = "Satwik Basu"
COPYRIGHT = "Copyright (c) 2026 Satwik Basu. MIT License."
DESCRIPTION = "Ferry"  # Windows shows FileDescription as the process/taskbar name

# Linux: the client binary is renamed to this. GTK derives WM_CLASS from it
# ("ferry", "Ferry"), which must match StartupWMClass in packaging/linux/ferry.desktop.
LINUX_CLIENT_BINARY = "ferry"

# PyInstaller 6 puts everything except the executable in this folder.
CONTENTS_DIR = "_internal"

# Files under extension/ that are development-only and not shipped.
EXTENSION_EXCLUDE = {"build.sh", "dist", "node_modules", ".DS_Store"}


def read_app_version() -> str:
    """APP_VERSION from config/app_config.py (the single source of truth)."""
    text = (ROOT / "config" / "app_config.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', text, re.M)
    if not m:
        raise SystemExit("APP_VERSION not found in config/app_config.py "
                         "(pass --version to override)")
    return m.group(1)


def os_tag() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def arch_tag() -> str:
    m = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)


def numeric_version(version: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", version)[:3]]
    return tuple(nums + [0] * (4 - len(nums)))


# --- Windows ---------------------------------------------------------------

def windows_version_file(version: str, out: Path) -> Path:
    """VSVersionInfo for Ferry.exe (PyInstaller --version-file format)."""
    v = numeric_version(version)
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', {COMPANY!r}),
      StringStruct('FileDescription', {DESCRIPTION!r}),
      StringStruct('FileVersion', {version!r}),
      StringStruct('InternalName', {EXE_NAME!r}),
      StringStruct('LegalCopyright', {COPYRIGHT!r}),
      StringStruct('OriginalFilename', {EXE_NAME + '.exe'!r}),
      StringStruct('ProductName', {PRODUCT_NAME!r}),
      StringStruct('ProductVersion', {version!r})])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    out.write_text(text, encoding="utf-8")
    return out


def set_client_version_info(exe: Path, version: str) -> None:
    """Rewrite flet.exe's version resource with Ferry's strings and numbers.

    Same approach as flet_cli's ``update_flet_view_version_info`` (which `flet
    pack` uses), but it also replaces InternalName and the fixed product
    version, which that helper leaves as "Flet" / 0.28.3.
    """
    import pefile
    from PyInstaller.compat import win32api
    from PyInstaller.utils.win32 import versioninfo

    vs = versioninfo.read_version_info_from_executable(str(exe))
    major, minor, micro, build = numeric_version(version)
    vs.ffi.fileVersionMS = vs.ffi.productVersionMS = (major << 16) | minor
    vs.ffi.fileVersionLS = vs.ffi.productVersionLS = (micro << 16) | build
    strings = {
        "CompanyName": COMPANY, "FileDescription": DESCRIPTION,
        "FileVersion": version, "InternalName": PRODUCT_NAME,
        "LegalCopyright": COPYRIGHT, "ProductName": PRODUCT_NAME,
        "ProductVersion": version,
    }
    for table in vs.kids[0].kids:
        for entry in table.kids:
            if entry.name in strings:
                entry.val = strings[entry.name]

    pe = pefile.PE(str(exe), fast_load=True)
    overlay = pe.get_overlay()
    pe.close()
    handle = win32api.BeginUpdateResource(str(exe), 0)
    win32api.UpdateResource(handle, pefile.RESOURCE_TYPE["RT_VERSION"], 1, vs.toRaw(), 1033)
    win32api.EndUpdateResource(handle, 0)
    if overlay:
        pe = pefile.PE(str(exe), fast_load=True)
        lost = not pe.get_overlay()
        pe.close()
        if lost:
            with open(exe, "ab") as fh:
                fh.write(overlay)


def verify_windows_client(exe: Path, icon: Path) -> None:
    """Fail the build unless flet.exe carries only Ferry's icon and name."""
    import hashlib
    import struct

    import pefile
    ico = icon.read_bytes()
    count = struct.unpack_from("<H", ico, 4)[0]
    wanted = set()
    for i in range(count):
        size, offset = struct.unpack_from("<II", ico, 6 + 16 * i + 8)
        wanted.add(hashlib.sha256(ico[offset:offset + size]).hexdigest())

    pe = pefile.PE(str(exe))
    groups, images = [], {}
    for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        for res in entry.directory.entries:
            for lang in res.directory.entries:
                data = pe.get_data(lang.data.struct.OffsetToData, lang.data.struct.Size)
                if entry.id == pefile.RESOURCE_TYPE["RT_GROUP_ICON"]:
                    groups.append(data)
                elif entry.id == pefile.RESOURCE_TYPE["RT_ICON"]:
                    images[res.id] = data
    strings = {}
    for info in getattr(pe, "FileInfo", []):
        for item in info:
            for table in getattr(item, "StringTable", []):
                strings.update({k.decode(): v.decode() for k, v in table.entries.items()})
    pe.close()

    problems = []
    if len(groups) != 1:
        problems.append(f"{len(groups)} icon groups (expected 1)")
    for group in groups:
        n = struct.unpack_from("<H", group, 4)[0]
        used = {hashlib.sha256(images.get(struct.unpack_from("<H", group, 6 + 14 * i + 12)[0], b""))
                .hexdigest() for i in range(n)}
        if used != wanted:
            problems.append("icon images differ from ferry.ico")
    for key in ("FileDescription", "ProductName", "InternalName"):
        if strings.get(key) != PRODUCT_NAME:
            problems.append(f"{key}={strings.get(key)!r}")
    if problems:
        raise SystemExit(f"{exe} still shows Flet branding: " + "; ".join(problems))
    print(f"Verified window client branding: {exe}")


def prepare_windows_client(bin_dir: Path, icon: Path, version: str) -> None:
    """Give flet.exe (the process that owns the window) Ferry's icon and name.

    Windows takes the taskbar / Alt-Tab icon from the exe's icon resource and the
    Task Manager name from its FileDescription.
    """
    from flet_cli.__pyinstaller.win_utils import update_flet_view_icon
    exe = bin_dir / "flet" / "flet.exe"
    if not exe.exists():
        raise SystemExit(f"Flet client not found at {exe}; is flet-desktop installed?")
    update_flet_view_icon(str(exe), str(icon))  # replaces icon group 101 (the only one)
    set_client_version_info(exe, version)


# --- Linux -----------------------------------------------------------------

LINUX_WRAPPER = """#!/bin/sh
# Flet starts the window client as "<dir>/flet"; run the renamed binary so the
# window's WM_CLASS is "{name}" and the desktop entry's icon is used.
exec "$(dirname "$0")/{name}" "$@"
"""

# The Flet 0.28.3 Linux client binary (a 24 KB Flutter runner) hard-codes the
# GTK application id "com.appveyor.flet" and the start-up window title "flet".
# On Wayland the application id becomes the window's app_id, which docks match
# against desktop entries, so a Ferry window would get a generic icon there.
# These patches (checked against the exact original bytes) make the runner pass
# a NULL application id, which GTK allows for a NON_UNIQUE application; GTK then
# uses the program name ("ferry") as app_id on Wayland and WM_CLASS on X11. The
# freed bytes hold "Ferry" for the start-up title. After a Flet upgrade, derive
# new offsets with `objdump -d` (see docs/BUILDING.md) or the build stops here.
LINUX_CLIENT_SHA256 = "6c2016646c33a0516c86824db265f2812eeefb6fa583b171c8dbe81ad96511c2"
LINUX_CLIENT_PATCHES = [
    # (file offset, original bytes, new bytes)
    # g_object_new(..., "application-id", "com.appveyor.flet", ...) -> NULL id
    (0x25B9, b"\xba\x13\x30\x40\x00", b"\xba\x00\x00\x00\x00"),
    # rodata 0x403013: application id string -> "Ferry"
    (0x3013, b"com.appveyor.flet\x00", b"Ferry".ljust(18, b"\x00")),
    # gtk_window_set_title / gtk_header_bar_set_title: "flet" (0x403020) -> "Ferry" (0x403013)
    (0x27B2, b"\xbe\x20\x30\x40\x00", b"\xbe\x13\x30\x40\x00"),
    (0x27F7, b"\xbe\x20\x30\x40\x00", b"\xbe\x13\x30\x40\x00"),
]


def patch_linux_client(binary: Path) -> None:
    import hashlib
    data = bytearray(binary.read_bytes())
    digest = hashlib.sha256(data).hexdigest()
    if digest != LINUX_CLIENT_SHA256:
        raise SystemExit(f"Unexpected Flet Linux client ({digest}); update LINUX_CLIENT_PATCHES "
                         "for this Flet version (see docs/BUILDING.md).")
    for offset, old, new in LINUX_CLIENT_PATCHES:
        assert len(old) == len(new) and data[offset:offset + len(old)] == old, hex(offset)
        data[offset:offset + len(new)] = new
    binary.write_bytes(bytes(data))


def prepare_linux_client(bin_dir: Path) -> None:
    """Unpack the client archive; patch and rename the binary, keep a `flet` launcher."""
    archives = list(bin_dir.glob("flet-linux-*.tar.gz"))
    if not archives:
        raise SystemExit(f"No flet-linux-*.tar.gz in {bin_dir}; is flet-desktop installed?")
    with tarfile.open(archives[0], "r:gz") as tar:
        try:
            tar.extractall(bin_dir, filter="data")
        except TypeError:  # Python without tarfile filters
            tar.extractall(bin_dir)  # noqa: S202 - archive from the pinned flet-desktop wheel
    for a in archives:
        a.unlink()
    client_dir = bin_dir / "flet"
    real = client_dir / LINUX_CLIENT_BINARY
    (client_dir / "flet").rename(real)
    patch_linux_client(real)
    real.chmod(0o755)
    wrapper = client_dir / "flet"
    wrapper.write_text(LINUX_WRAPPER.format(name=LINUX_CLIENT_BINARY), encoding="utf-8")
    wrapper.chmod(0o755)


# --- common ----------------------------------------------------------------

def copy_extension(dest: Path) -> None:
    src = ROOT / "extension"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=lambda d, names: [n for n in names if n in EXTENSION_EXCLUDE])


def make_zip(folder: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(folder.rglob("*")):
            zf.write(p, Path(folder.name) / p.relative_to(folder))


def source_data_files() -> list:
    """Non-Python files the app reads next to its modules (e.g. design_tokens.json)."""
    found = []
    for pkg in ("src", "config"):
        for p in sorted((ROOT / pkg).rglob("*")):
            if (p.is_file() and p.suffix not in (".py", ".pyc", ".md")
                    and "__pycache__" not in p.parts):
                found.append((p, p.parent.relative_to(ROOT)))
    return found


def pyinstaller_args(version: str, work: Path, dist: Path) -> list:
    sep = os.pathsep
    icon = ROOT / "assets" / "brand" / ("ferry.icns" if os_tag() == "macos" else "ferry.ico")
    args = [
        str(ROOT / "main.py"),
        "--noconfirm", "--clean", "--onedir", "--windowed",
        "--contents-directory", CONTENTS_DIR,
        "--name", EXE_NAME,
        "--icon", str(icon),
        "--distpath", str(dist),
        "--workpath", str(work / "pyi-build"),
        "--specpath", str(work),
        "--add-data", f"{ROOT / 'assets'}{sep}assets",
        "--collect-data", "ytmusicapi",
        "--runtime-hook", str(PACKAGING / "rthook_ferry.py"),
        # plyer picks its backend with a dynamic import.
        "--hidden-import", "plyer.platforms.win.notification",
        "--hidden-import", "plyer.platforms.linux.notification",
        "--hidden-import", "plyer.platforms.macosx.notification",
        # Not used at runtime; keeps the bundle small.
        "--exclude-module", "pytest",
        "--exclude-module", "_pytest",
        "--exclude-module", "pytest_cov",
        "--exclude-module", "coverage",
        "--exclude-module", "tkinter",
        "--exclude-module", "flet_web",
        "--exclude-module", "IPython",
    ]
    for src, dest in source_data_files():
        args += ["--add-data", f"{src}{sep}{dest.as_posix()}"]
    if os_tag() == "windows":
        args += ["--version-file", str(windows_version_file(version, work / "version_info.txt"))]
    return args


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", help="override APP_VERSION from config/app_config.py")
    ap.add_argument("--dist", default=str(ROOT / "dist"), help="output folder (default: dist)")
    ap.add_argument("--zip", action="store_true", help="also write a portable zip")
    ap.add_argument("--print-version", action="store_true",
                    help="print APP_VERSION and exit (used by the release workflow)")
    opts = ap.parse_args()

    version = opts.version or read_app_version()
    if opts.print_version:
        print(version)
        return 0
    dist = Path(opts.dist).resolve()
    if os_tag() == "macos":
        raise SystemExit("macOS packaging is not set up yet (see docs/BUILDING.md).")

    import PyInstaller.__main__
    import flet_cli.__pyinstaller.config as hook_config
    from flet_desktop import get_package_bin_dir

    work = Path(tempfile.mkdtemp(prefix="ferry-build-"))
    try:
        bin_dir = work / "flet-bin"
        shutil.copytree(get_package_bin_dir(), bin_dir)
        for name in ("fletd", "fletd.exe"):  # dev server, not used by desktop apps
            (bin_dir / name).unlink(missing_ok=True)
        if os_tag() == "windows":
            prepare_windows_client(bin_dir, ROOT / "assets" / "brand" / "ferry.ico", version)
        else:
            prepare_linux_client(bin_dir)

        # Flet's hook-flet.py adds hook_config.temp_bin_dir as data. Hand it a
        # folder holding only a note, and copy the client in after PyInstaller:
        # given the client itself, PyInstaller treats its .so/.dll files as
        # binaries and pulls the build machine's GTK, libstdc++ etc. into the
        # bundle, which then clash with the user's system libraries.
        placeholder = work / "flet-placeholder"
        placeholder.mkdir()
        (placeholder / "README.txt").write_text(
            "The Flet window client in this folder is added by packaging/build.py.\n",
            encoding="utf-8")
        hook_config.temp_bin_dir = str(placeholder)

        print(f"Building {PRODUCT_NAME} {version} for {os_tag()}-{arch_tag()}")
        PyInstaller.__main__.run(pyinstaller_args(version, work, dist))

        app_dir = dist / EXE_NAME
        client_dest = app_dir / CONTENTS_DIR / "flet_desktop" / "app" / "flet"
        shutil.copytree(bin_dir / "flet", client_dest, symlinks=True)
        if os_tag() == "windows":
            verify_windows_client(client_dest / "flet.exe", ROOT / "assets" / "brand" / "ferry.ico")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    copy_extension(app_dir / "extension")
    shutil.copy2(ROOT / "LICENSE", app_dir / "LICENSE.txt")
    (app_dir / "VERSION").write_text(version + "\n", encoding="utf-8")
    print(f"Bundle ready: {app_dir}")

    if opts.zip:
        out = dist / f"{PRODUCT_NAME}-{version}-{os_tag()}-{arch_tag()}.zip"
        make_zip(app_dir, out)
        print(f"Portable zip: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
