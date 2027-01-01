#!/usr/bin/env bash
# Build a single-file AppImage on Linux. Result: dist/Fotothiki-<version>-<arch>.AppImage, and its line in
# dist/SHA256SUMS. Needs: python3 (3.13+) with venv, binutils, file, curl.
# Build on the oldest distribution you want to support (an AppImage runs on that glibc version and newer);
# see packaging/RELEASING.md. Python packages are installed at the exact versions in packaging/constraints.txt.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"
ARCH="$(uname -m)"
BUILD="$REPO/build/appimage"
APPDIR="$BUILD/Fotothiki.AppDir"
TOOL="$BUILD/appimagetool-$ARCH.AppImage"
RUNTIME="$BUILD/runtime-$ARCH"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/fotothiki/__init__.py)"
[[ -n "$VERSION" ]] || { echo "Could not read the version from src/fotothiki/__init__.py" >&2; exit 1; }

# The build tools are pinned: a fixed release of each, and the SHA-256 of the file we expect. Nothing that
# is downloaded is run before its hash has been checked. To move to a newer release: download the file,
# compute its hash yourself (sha256sum), and change the tag and the hash here together.
APPIMAGETOOL_TAG="1.9.1"          # https://github.com/AppImage/appimagetool/releases/tag/1.9.1
RUNTIME_TAG="20251108"            # https://github.com/AppImage/type2-runtime/releases/tag/20251108
case "$ARCH" in
    x86_64)
        TOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
        RUNTIME_SHA256="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d" ;;
    aarch64)
        TOOL_SHA256="f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"
        RUNTIME_SHA256="00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444" ;;
    *) echo "No pinned appimagetool for $ARCH (supported: x86_64, aarch64)." >&2; exit 1 ;;
esac

sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
download_checked() {   # url file sha256: download, then refuse (and delete) anything that is not the expected file
    curl -fsSL -o "$2" "$1"
    local got
    got="$(sha256_of "$2")"
    if [[ "$got" != "$3" ]]; then
        rm -f "$2"
        echo "REFUSING to use $1" >&2
        echo "  expected SHA-256 $3" >&2
        echo "  got      SHA-256 $got" >&2
        exit 1
    fi
}

rm -rf "$BUILD"
mkdir -p "$BUILD"

python3 scripts/fetch_models.py   # the face models are not in the repository; the bundle carries them
python3 -m venv "$BUILD/venv"
"$BUILD/venv/bin/pip" install --quiet --upgrade pip
"$BUILD/venv/bin/pip" install --quiet -c packaging/constraints.txt "$REPO" pyinstaller
"$BUILD/venv/bin/pyinstaller" --noconfirm --distpath "$BUILD/dist" --workpath "$BUILD/work" packaging/fotothiki.spec

mkdir -p "$APPDIR/usr/lib"
cp -a "$BUILD/dist/fotothiki" "$APPDIR/usr/lib/fotothiki"
cp "$REPO/src/fotothiki/data/icon-256.png" "$APPDIR/fotothiki.png"
cat > "$APPDIR/fotothiki.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Fotothiki
Comment=Edit RAW photos, organise folders, back up and share galleries
Exec=fotothiki %f
Icon=fotothiki
GenericName=Photo editor
Keywords=photo;RAW;photography;editor;Lightroom;backup;gallery;
Terminal=false
Categories=Graphics;Photography;
EOF
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/lib/fotothiki/fotothiki" "$@"
EOF
chmod +x "$APPDIR/AppRun"
# What software catalogues show about the app (AppStream). Checked by tests/test_linux_metainfo.py, not by
# appimagetool, which needs appstreamcli and the network: that is why --no-appstream stays below.
mkdir -p "$APPDIR/usr/share/metainfo"
python3 packaging/linux/make_metainfo.py "$APPDIR/usr/share/metainfo/com.fotothiki.Fotothiki.metainfo.xml"

download_checked "https://github.com/AppImage/appimagetool/releases/download/$APPIMAGETOOL_TAG/appimagetool-$ARCH.AppImage" "$TOOL" "$TOOL_SHA256"
download_checked "https://github.com/AppImage/type2-runtime/releases/download/$RUNTIME_TAG/runtime-$ARCH" "$RUNTIME" "$RUNTIME_SHA256"
chmod +x "$TOOL"
mkdir -p "$REPO/dist"
NAME="Fotothiki-$VERSION-$ARCH.AppImage"
OUT="$REPO/dist/$NAME"
ARCH="$ARCH" "$TOOL" --appimage-extract-and-run --no-appstream --runtime-file "$RUNTIME" "$APPDIR" "$OUT"

# SHA256SUMS next to the artifact: this build's line is replaced, other lines are kept
SUMS="$REPO/dist/SHA256SUMS"
touch "$SUMS"
grep -v -F "  $NAME" "$SUMS" > "$SUMS.tmp" || true
(cd "$REPO/dist" && if command -v sha256sum >/dev/null; then sha256sum "$NAME"; else shasum -a 256 "$NAME"; fi) >> "$SUMS.tmp"
mv "$SUMS.tmp" "$SUMS"
echo "Built $OUT"
echo "Checksum recorded in $SUMS"
