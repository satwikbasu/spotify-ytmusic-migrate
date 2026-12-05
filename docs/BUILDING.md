# Building and releasing Ferry

This page is for contributors. It covers building the desktop app on Windows
and Linux, what the GitHub workflows do, and how to cut a release.

## What gets built

| Platform | Files | Built on |
|---|---|---|
| Windows 10/11 x64 | `Ferry-Setup-<ver>-x64.exe` (Inno Setup installer), `Ferry-<ver>-windows-x64.zip` (portable) | `windows-latest` |
| Linux x86_64 | `Ferry-<ver>-x86_64.AppImage` | `ubuntu-22.04` |
| All | `SHA256SUMS`, `install.sh` | |
| Stable links | `Ferry-Setup-x64.exe`, `Ferry-x86_64.AppImage` (copies of the versioned files) | |

macOS is not built yet; see [macOS later](#macos-later).

## How the bundle is put together

`packaging/build.py` runs PyInstaller in **onedir** mode (a folder, not a single
exe). Onedir starts quickly and does not unpack itself on every start, which
matters because the browser starts `Ferry --native-host` each time the extension
connects.

We call PyInstaller directly from `build.py` instead of using `flet pack`. For
Flet 0.28 `flet pack` is a thin wrapper around PyInstaller that does three
things: runs Flet's PyInstaller hook, patches the icon and version resource of
the Flet window client on Windows, and passes the arguments on. `build.py` does
the same steps in the same process (it reuses Flet's own icon helper from
`flet_cli`), and adds what `flet pack` cannot:

- Onedir output with the browser extension next to the executable
  (`Ferry/extension`), where the installed app can point "Load unpacked" at it.
- The Flet window client is copied in after PyInstaller rather than through
  Flet's hook. Through the hook, PyInstaller treats the client's `.so`/`.dll`
  files as Python binaries and copies the build machine's GTK, libstdc++ and
  friends into the bundle, where they clash with the user's system libraries.
- Linux: the client is unpacked at build time (Flet would otherwise unpack it
  into `~/.flet` on first start) and branded (below).
- A check that fails the Windows build if the client still carries any Flet
  icon or name.

`packaging/rthook_ferry.py` runs inside the packaged app before `main.py`. It
sets the working folder to the install folder, points Flet at the bundled Linux
client (`FLET_VIEW_PATH`), and on Linux gives child processes (the window client,
the browser, `xdg-open`) the system's `LD_LIBRARY_PATH` back.

### The Flet window client and its branding

Flet draws the window in a separate process (the "client"). On Windows that is
`flet.exe`; the taskbar, Alt-Tab and Task Manager show *its* icon and name, not
`Ferry.exe`'s.

- **Windows**: `build.py` replaces the client's only icon group (id 101) with
  `assets/brand/ferry.ico` and rewrites its version resource (FileDescription,
  ProductName and InternalName "Ferry", company "Satwik Basu", version). Task
  Manager shows the FileDescription. The file keeps the name `flet.exe` because
  `flet_desktop` looks for that exact name.
- **Linux**: docks match a window to its `.desktop` entry by WM_CLASS (X11) or
  app_id (Wayland). The stock client reports `flet` / `com.appveyor.flet`. The
  build renames the binary to `ferry` (with a small `flet` launcher script in
  front, since Flet starts `<dir>/flet`) and patches the 24 KB runner so it
  passes no GTK application id; GTK then uses the program name. Result: WM_CLASS
  `ferry`/`Ferry` and Wayland app_id `ferry`, matching `StartupWMClass=ferry` in
  `packaging/linux/ferry.desktop`. The start-up title "flet" becomes "Ferry".
  The patch is checked against the exact bytes of the Flet 0.28.3 client
  (`LINUX_CLIENT_SHA256` in `build.py`); a different client stops the build.

After a Flet upgrade, re-derive the Linux patch: unpack
`flet_desktop/app/flet-linux-amd64.tar.gz`, run `objdump -d flet`, find the
`g_object_new` call that passes the application id and the two
`gtk_*_set_title` calls that use its tail, and update `LINUX_CLIENT_PATCHES`
and `LINUX_CLIENT_SHA256`. Then check with `xprop WM_CLASS` under Xvfb and
`WAYLAND_DEBUG=client` under a headless Weston (`set_app_id("ferry")`).

## Build on Windows

Needs Python 3.12 (3.13 works too) and, for the installer,
[Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
py -3.12 -m venv .venv-build
.venv-build\Scripts\activate
pip install -r requirements.txt -r packaging\requirements-build.txt
python packaging\build.py --zip
# -> dist\Ferry\  and  dist\Ferry-<ver>-windows-x64.zip

python packaging\smoke_native_host.py dist\Ferry\Ferry.exe --native-host

& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" /DAppVersion=0.9.0 packaging\windows\ferry.iss
# -> dist\Ferry-Setup-0.9.0-x64.exe
```

The installer (`packaging/windows/ferry.iss`):

- installs per user without administrator rights to
  `%LOCALAPPDATA%\Programs\Ferry`, with a Start menu entry and an optional desktop
  shortcut, and offers "Launch Ferry" at the end;
- closes a running Ferry first (it asks; only processes started from the install
  folder are stopped, so other Flet apps are left alone). A move in progress
  resumes on the next start;
- on uninstall removes the browser registration
  (`HKCU\Software\<browser>\NativeMessagingHosts\io.github.satwikbasu.ferry` for
  Chrome, Edge, Brave, Chromium, Vivaldi and Firefox) and the launcher files in
  `%USERPROFILE%\.ferry\native_hosts`, then asks whether to delete the user's
  data in `%USERPROFILE%\.ferry` (default: keep).

Keep `AppId` in `ferry.iss` unchanged forever; Windows uses it to find the
existing install on upgrade.

## Build on Linux

Build on the oldest distribution you want to support (CI uses Ubuntu 22.04):
the bundle needs a glibc at least as new as the build machine's.

```sh
python3.12 -m venv .venv-build && . .venv-build/bin/activate
pip install -r requirements.txt -r packaging/requirements-build.txt
python packaging/build.py                 # -> dist/Ferry/
sh packaging/linux/build_appimage.sh      # -> dist/Ferry-<ver>-x86_64.AppImage
APPIMAGE_EXTRACT_AND_RUN=1 python packaging/smoke_native_host.py dist/Ferry-*-x86_64.AppImage --native-host
```

`build_appimage.sh` downloads pinned, checksummed copies of `appimagetool` and the
AppImage runtime into `build/appimage/tools/`. The runtime is the static
"type2" one, so users need FUSE 3 (`fusermount3`) but not the old `libfuse2`.

Inside the AppImage:

- `AppRun` copies the browser extension to `~/.local/share/ferry/extension` (once
  per version) and passes that path in `FERRY_EXTENSION_DIR`, because the
  AppImage's own mount path changes every run and the browser remembers the
  folder it loaded.
- The app registers its native-messaging host with the path of the `.AppImage`
  file (`$APPIMAGE`), not the temporary mount (`host_command()` in
  `src/capture/registry.py`).

### Linux runtime requirements

The window client is Flet's "light" Linux client (no audio/video, so no libmpv
or GStreamer). Besides glibc 2.31 or newer it needs:

| Library | Debian/Ubuntu | Fedora | Arch | openSUSE |
|---|---|---|---|---|
| GTK 3 (`libgtk-3.so.0`) | `libgtk-3-0` | `gtk3` | `gtk3` | `libgtk-3-0` |
| libepoxy (`libepoxy.so.0`) | `libepoxy0` | `libepoxy` | `libepoxy` | `libepoxy0` |
| EGL (`libEGL.so.1`) | `libegl1` | `libglvnd-egl` | `libglvnd` | `libEGL1` |
| FUSE 3, to open the AppImage | `fuse3` | `fuse3` | `fuse3` | `fuse3` |

All of these come with any desktop installation. A fresh `ubuntu:22.04`
container needed exactly `libgtk-3-0 libepoxy0 libegl1` (plus FUSE, or
`APPIMAGE_EXTRACT_AND_RUN=1`). Optional: `xdg-utils` (open links and folders),
a Secret Service keyring such as GNOME Keyring or KWallet (otherwise the
encryption key is kept in a private file), and a tray (AppIndicator or an X11
tray) for "keep running in the background".

`install.sh` checks for these and prints the exact `apt`/`dnf`/`pacman`/`zypper`
command when something is missing.

## One-line install (`scripts/install.sh`)

```sh
curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh
curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh -s -- --uninstall
```

It downloads `releases/latest/download/SHA256SUMS` and
`releases/latest/download/Ferry-x86_64.AppImage` (no GitHub API call; with
`FERRY_VERSION=X.Y.Z` it uses that tag instead), checks the AppImage against
`SHA256SUMS`, installs it to `~/.local/share/ferry/Ferry.AppImage`, links
`~/.local/bin/ferry`, and adds the menu entry and icons under `~/.local/share`.
No sudo. Running it again updates in place. `--uninstall` also removes the
browser registrations and keeps `~/.ferry`; `--purge` removes that too.

**Publishing it:** the Pages site (`docs/site/`, deployed by `pages.yml`)
serves `docs/site/install.sh` at its root. That file is a copy of
`scripts/install.sh`; edit `scripts/install.sh` and copy it over
(`tests/test_packaging.py` fails while they differ). The release workflow also
attaches it to each release.

Check it with `shellcheck -s sh scripts/install.sh` (CI does).

## Continuous integration

- `.github/workflows/ci.yml`, on pushes and pull requests to `main`: the test
  suite on Ubuntu and Windows (Python 3.12, `python -m pytest tests/ -q -p
  no:warnings`; the tests need no network), plus shellcheck and
  `desktop-file-validate` for the Linux packaging files.
- `.github/workflows/release.yml`, on a pushed tag `v*`:
  1. checks the tag equals `APP_VERSION` (a test-build tag such as `v0.9.1-rc1` builds `0.9.1`) and that `CHANGELOG.md` has a section
     for it;
  2. builds the Windows bundle, zip and installer on `windows-latest`, and the
     AppImage on `ubuntu-22.04`, and smoke-tests each in native-host mode;
  3. adds unversioned copies `Ferry-Setup-x64.exe` and `Ferry-x86_64.AppImage`,
     writes `SHA256SUMS` over everything, and publishes a GitHub Release marked
     "latest" with the changelog section as notes.

  The site links `https://github.com/satwikbasu/ferry/releases/latest/download/Ferry-Setup-x64.exe`
  and `install.sh` uses the same `latest/download` path. GitHub never resolves
  `latest` to a pre-release, so 0.x betas are published as normal releases with
  "(beta)" in the title; only suffixed tags such as `v0.9.1-rc1` become
  pre-releases (and are then not picked up by those links).

## Cutting a release

1. Set `APP_VERSION` in `config/app_config.py` (for example `0.9.1`).
2. Add a `## [0.9.1] - YYYY-MM-DD` section at the top of `CHANGELOG.md`, in
   plain words for users.
3. Commit, then tag and push the tag:

   ```sh
   git tag v0.9.1
   git push origin v0.9.1
   ```

4. Watch the Release workflow. When it is green, the release page has the
   installer, zip, AppImage, `install.sh` and `SHA256SUMS`, and `install.sh`
   picks up the new version.

If the workflow fails before publishing, fix the problem, delete the tag
(`git push --delete origin v0.9.1 && git tag -d v0.9.1`) and tag again.

## macOS later

The structure is ready for it: `build.py` stops early on macOS, Flet's
`flet_cli.__pyinstaller.macos_utils` has the helpers to rebrand the client
`.app` bundle (icon from `assets/brand/ferry.icns`, bundle name and id), and the
registry code already knows the macOS native-messaging locations. Still to do: an
`.app`/`.dmg` step, code signing and notarisation, and a `macos-latest` job in
`release.yml`.
