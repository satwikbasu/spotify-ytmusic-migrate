#!/bin/sh
# Wraps the PyInstaller bundle (dist/Ferry, from packaging/build.py) into
# dist/Ferry-<version>-x86_64.AppImage.
#
# usage: packaging/linux/build_appimage.sh [version]
#   version defaults to the VERSION file written by packaging/build.py.
# env:   APPIMAGETOOL  path to an appimagetool binary (downloaded if unset)
#        DIST          bundle/output folder (default: <repo>/dist)
set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DIST="${DIST:-$ROOT/dist}"
BUNDLE="$DIST/Ferry"
WORK="$ROOT/build/appimage"
APPDIR="$WORK/Ferry.AppDir"

# Pinned tools. Bump both the version and the checksum together.
APPIMAGETOOL_VERSION="1.9.1"
APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
RUNTIME_VERSION="20251108"
RUNTIME_SHA256="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"

[ -x "$BUNDLE/Ferry" ] || { echo "No bundle at $BUNDLE; run packaging/build.py first." >&2; exit 1; }
VERSION="${1:-$(cat "$BUNDLE/VERSION")}"
OUT="$DIST/Ferry-$VERSION-x86_64.AppImage"

fetch() { # url sha256 dest
    if [ ! -f "$3" ] || ! echo "$2  $3" | sha256sum -c - >/dev/null 2>&1; then
        curl -fsSL --retry 3 -o "$3" "$1"
    fi
    echo "$2  $3" | sha256sum -c - >/dev/null || { echo "Checksum mismatch for $1" >&2; exit 1; }
}

mkdir -p "$WORK/tools"
RUNTIME="$WORK/tools/runtime-x86_64-$RUNTIME_VERSION"
fetch "https://github.com/AppImage/type2-runtime/releases/download/$RUNTIME_VERSION/runtime-x86_64" \
    "$RUNTIME_SHA256" "$RUNTIME"
if [ -z "${APPIMAGETOOL:-}" ]; then
    APPIMAGETOOL="$WORK/tools/appimagetool-$APPIMAGETOOL_VERSION-x86_64.AppImage"
    fetch "https://github.com/AppImage/appimagetool/releases/download/$APPIMAGETOOL_VERSION/appimagetool-x86_64.AppImage" \
        "$APPIMAGETOOL_SHA256" "$APPIMAGETOOL"
    chmod +x "$APPIMAGETOOL"
fi

echo "Assembling $APPDIR"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications"
cp -a "$BUNDLE" "$APPDIR/usr/lib/ferry"
install -m 755 "$ROOT/packaging/linux/AppRun" "$APPDIR/AppRun"
install -m 644 "$ROOT/packaging/linux/ferry.desktop" "$APPDIR/ferry.desktop"
install -m 644 "$ROOT/packaging/linux/ferry.desktop" "$APPDIR/usr/share/applications/ferry.desktop"
for size in 16 24 32 48 64 128 256 512; do
    dir="$APPDIR/usr/share/icons/hicolor/${size}x${size}/apps"
    mkdir -p "$dir"
    install -m 644 "$ROOT/assets/icons/app-icon-$size.png" "$dir/ferry.png"
done
install -m 644 "$ROOT/assets/icons/app-icon-256.png" "$APPDIR/ferry.png"
ln -s ferry.png "$APPDIR/.DirIcon"

echo "Building $OUT"
rm -f "$OUT"
# appimagetool is itself an AppImage; extract-and-run works without FUSE (CI, containers).
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$APPIMAGETOOL" --no-appstream \
    --runtime-file "$RUNTIME" "$APPDIR" "$OUT"
chmod +x "$OUT"
ls -l "$OUT"
