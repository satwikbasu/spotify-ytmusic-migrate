#!/bin/sh
# Ferry installer for Linux.
#
#   curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh
#
# Installs the latest Ferry AppImage for the current user only (no sudo):
#   ~/.local/share/ferry/Ferry.AppImage     the app
#   ~/.local/bin/ferry                      command to start it
#   ~/.local/share/applications/ferry.desktop and icons (app menu entry)
#
# Options (pass after "sh -s --" when piping, e.g. ... | sh -s -- --uninstall):
#   --uninstall   remove Ferry, keep your Ferry data (~/.ferry)
#   --purge       remove Ferry and your Ferry data
#   --help        show this help
# Environment:
#   FERRY_VERSION=X.Y.Z   install that version instead of the newest one
#
# Safe to run again: it updates an existing install in place.

set -eu

REPO="satwikbasu/ferry"
HOST_NAME="io.github.satwikbasu.ferry"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="$DATA_HOME/ferry"
APPIMAGE="$INSTALL_DIR/Ferry.AppImage"
BIN_DIR="$HOME/.local/bin"
LINK="$BIN_DIR/ferry"
DESKTOP_DIR="$DATA_HOME/applications"
DESKTOP_FILE="$DESKTOP_DIR/ferry.desktop"
ICON_ROOT="$DATA_HOME/icons/hicolor"
USER_DATA="$HOME/.ferry"
ICON_SIZES="16 24 32 48 64 128 256 512"

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
die() { printf '\nError: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Ferry installer for Linux (current user only, no sudo needed).

  curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh                 install or update
  curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh -s -- --uninstall
                                                remove Ferry, keep your data (~/.ferry)
  ... | sh -s -- --purge                        remove Ferry and your data

Set FERRY_VERSION=X.Y.Z to install a specific version.
EOF
}

# --- helpers ---------------------------------------------------------------

have() { command -v "$1" >/dev/null 2>&1; }

download() { # url dest
    if have curl; then
        curl -fsSL --retry 3 --proto '=https' -o "$2" "$1"
    elif have wget; then
        wget -q -O "$2" "$1"
    else
        die "Neither curl nor wget is installed. Install one of them and try again."
    fi
}

sha256_of() {
    if have sha256sum; then
        sha256sum "$1" | cut -d' ' -f1
    elif have shasum; then
        shasum -a 256 "$1" | cut -d' ' -f1
    else
        die "Cannot check the download (no sha256sum or shasum found)."
    fi
}

package_manager() {
    for pm in apt-get dnf pacman zypper; do
        if have "$pm"; then echo "$pm"; return; fi
    done
    echo ""
}

install_command() { # missing parts: gtk fuse
    pm="$(package_manager)"
    pkgs=""
    for part in "$@"; do
        case "$pm:$part" in
            apt-get:gtk) pkgs="$pkgs libgtk-3-0 libepoxy0 libegl1" ;;
            dnf:gtk) pkgs="$pkgs gtk3 libepoxy libglvnd-egl" ;;
            pacman:gtk) pkgs="$pkgs gtk3 libepoxy libglvnd" ;;
            zypper:gtk) pkgs="$pkgs libgtk-3-0 libepoxy0 libEGL1" ;;
            *:fuse) pkgs="$pkgs fuse3" ;;
        esac
    done
    case "$pm" in
        apt-get) echo "sudo apt install$pkgs" ;;
        dnf) echo "sudo dnf install$pkgs" ;;
        pacman) echo "sudo pacman -S --needed$pkgs" ;;
        zypper) echo "sudo zypper install$pkgs" ;;
        *) echo "" ;;
    esac
}

has_library() {
    ldconfig_bin=""
    for c in ldconfig /sbin/ldconfig /usr/sbin/ldconfig; do
        if have "$c"; then ldconfig_bin="$c"; break; fi
    done
    [ -n "$ldconfig_bin" ] || return 0  # cannot tell; do not complain
    "$ldconfig_bin" -p 2>/dev/null | grep -q "$1"
}

check_requirements() {
    missing=""
    if ! has_library 'libgtk-3\.so\.0' || ! has_library 'libepoxy\.so\.0' \
            || ! has_library 'libEGL\.so\.1'; then
        missing="$missing gtk"
    fi
    if ! have fusermount3 && ! have fusermount; then
        missing="$missing fuse"
    fi
    [ -z "$missing" ] && return 0
    step "One more thing: Ferry needs a few system parts that are not installed yet"
    for part in $missing; do
        case "$part" in
            gtk) say "  - GTK 3 and EGL (draw Ferry's window)" ;;
            fuse) say "  - FUSE (lets the system open the Ferry.AppImage file)" ;;
        esac
    done
    # shellcheck disable=SC2086 # word splitting of the parts list is intended
    cmd="$(install_command $missing)"
    if [ -n "$cmd" ]; then
        say ""
        say "Install them with this command (it asks for your password):"
        say ""
        say "    $cmd"
    else
        say "Install them with your system's package manager."
    fi
    say ""
    say "Ferry is installed; it will start once these are in place."
}

# --- uninstall ---------------------------------------------------------------

remove_native_hosts() {
    for d in \
        "$HOME/.config/google-chrome" "$HOME/.config/google-chrome-beta" \
        "$HOME/.config/google-chrome-unstable" "$HOME/.config/chromium" \
        "$HOME/.config/microsoft-edge" "$HOME/.config/BraveSoftware/Brave-Browser" \
        "$HOME/.config/vivaldi"; do
        rm -f "$d/NativeMessagingHosts/$HOST_NAME.json"
    done
    rm -f "$HOME/.mozilla/native-messaging-hosts/$HOST_NAME.json"
    rm -rf "$USER_DATA/native_hosts"
}

uninstall() {
    purge="$1"
    if have pgrep && pgrep -f "$APPIMAGE" >/dev/null 2>&1; then
        say "Ferry is running. Quit it first (tray icon > Quit), then run this again."
        exit 1
    fi
    step "Removing Ferry"
    if [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$APPIMAGE" ]; then
        rm -f "$LINK"
    fi
    rm -f "$DESKTOP_FILE"
    for size in $ICON_SIZES; do
        rm -f "$ICON_ROOT/${size}x${size}/apps/ferry.png"
    done
    rm -rf "$INSTALL_DIR"
    remove_native_hosts
    refresh_desktop
    if [ "$purge" = "yes" ]; then
        rm -rf "$USER_DATA"
        say "Ferry and its data have been removed."
    else
        say "Ferry has been removed."
        if [ -d "$USER_DATA" ]; then
            say "Your Ferry data (settings and move history) is still in $USER_DATA."
            say "To delete it too:  rm -rf \"$USER_DATA\""
        fi
    fi
    say "If you added the Ferry extension to your browser, remove it from the browser's extensions page."
}

# --- install -----------------------------------------------------------------

refresh_desktop() {
    if have update-desktop-database; then
        update-desktop-database -q "$DESKTOP_DIR" 2>/dev/null || true
    fi
    if have gtk-update-icon-cache && [ -f "$ICON_ROOT/index.theme" ]; then
        gtk-update-icon-cache -q -t "$ICON_ROOT" 2>/dev/null || true
    fi
}

# Each release carries Ferry-x86_64.AppImage (a copy of the versioned file) and
# SHA256SUMS listing both, so the newest one needs no GitHub API call.
release_base_url() {
    if [ -n "${FERRY_VERSION:-}" ]; then
        echo "https://github.com/$REPO/releases/download/v${FERRY_VERSION#v}"
    else
        echo "https://github.com/$REPO/releases/latest/download"
    fi
}

install_app() {
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64|Linux-amd64) ;;
        Linux-*) die "Ferry is available for 64-bit Intel/AMD PCs (x86_64) only for now; this is $(uname -m)." ;;
        *) die "This installer is for Linux. For Windows, download Ferry from https://satwikbasu.github.io/ferry" ;;
    esac
    if [ "$(id -u)" = "0" ]; then
        say "Note: you are running this as root, so Ferry is installed for root only."
        say "For your own account, run it again without sudo."
    fi

    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT INT TERM

    base="$(release_base_url)"
    name="Ferry-x86_64.AppImage"
    url="$base/$name"

    step "Checking the newest Ferry release"
    if ! download "$base/SHA256SUMS" "$tmp/SHA256SUMS"; then
        if [ -n "${FERRY_VERSION:-}" ]; then
            die "Could not get Ferry $FERRY_VERSION. Check the version at https://github.com/$REPO/releases"
        fi
        die "Could not reach GitHub. Check your internet connection and try again (or see https://github.com/$REPO/releases)."
    fi
    expected="$(grep " \*\{0,1\}$name\$" "$tmp/SHA256SUMS" | cut -d' ' -f1 | head -n 1)"
    [ -n "$expected" ] || die "The release has no Linux download. See https://github.com/$REPO/releases"
    version="$(grep ' \*\{0,1\}Ferry-[0-9][^ ]*-x86_64\.AppImage$' "$tmp/SHA256SUMS" \
        | sed 's/.*Ferry-\(.*\)-x86_64\.AppImage$/\1/' | head -n 1)"
    say "Newest version: ${version:-unknown}"

    step "Downloading"

    if [ -f "$APPIMAGE" ] && [ "$(sha256_of "$APPIMAGE")" = "$expected" ]; then
        say "You already have this version."
    else
        mkdir -p "$INSTALL_DIR"
        download "$url" "$INSTALL_DIR/.Ferry.AppImage.part" || die "The download failed. Please try again."
        actual="$(sha256_of "$INSTALL_DIR/.Ferry.AppImage.part")"
        if [ "$actual" != "$expected" ]; then
            rm -f "$INSTALL_DIR/.Ferry.AppImage.part"
            die "The download is damaged (checksum mismatch). Please try again."
        fi
        chmod 755 "$INSTALL_DIR/.Ferry.AppImage.part"
        mv -f "$INSTALL_DIR/.Ferry.AppImage.part" "$APPIMAGE"
        say "Downloaded and checked."
    fi

    step "Adding Ferry to your apps menu"
    mkdir -p "$BIN_DIR" "$DESKTOP_DIR"
    ln -sf "$APPIMAGE" "$LINK"
    # Desktop entry and icons come from inside the AppImage (extracting needs no FUSE).
    (cd "$tmp" && "$APPIMAGE" --appimage-extract 'usr/share/*' >/dev/null 2>&1) || true
    share="$tmp/squashfs-root/usr/share"
    if [ -f "$share/applications/ferry.desktop" ]; then
        sed "s|^Exec=.*|Exec=\"$APPIMAGE\"|" "$share/applications/ferry.desktop" > "$DESKTOP_FILE"
        for size in $ICON_SIZES; do
            src="$share/icons/hicolor/${size}x${size}/apps/ferry.png"
            if [ -f "$src" ]; then
                mkdir -p "$ICON_ROOT/${size}x${size}/apps"
                cp "$src" "$ICON_ROOT/${size}x${size}/apps/ferry.png"
            fi
        done
    else
        say "(Could not add the menu entry; you can still start Ferry with the command below.)"
    fi
    chmod 644 "$DESKTOP_FILE" 2>/dev/null || true
    refresh_desktop

    check_requirements

    step "Done"
    say "Start Ferry from your apps menu, or run:"
    case ":$PATH:" in
        *":$BIN_DIR:"*) say "    ferry" ;;
        *) say "    $LINK" ;;
    esac
    say ""
    say "To remove Ferry later:"
    say "    curl -fsSL https://satwikbasu.github.io/ferry/install.sh | sh -s -- --uninstall"
}

case "${1:-}" in
    --uninstall) uninstall no ;;
    --purge) uninstall yes ;;
    --help|-h) usage ;;
    "") install_app ;;
    *) die "Unknown option: $1 (try --help)" ;;
esac
