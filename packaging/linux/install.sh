#!/usr/bin/env bash
# Install Fotothiki for the current user on Linux, straight from this checkout.
# Nothing is written outside ~/.local. Run again to update; run with --uninstall to remove.
# Photos, edits (.fotothiki folders), settings and libraries are never touched.
# With --dev the installed app runs the code in this checkout (an editable install), so changes
# take effect the next time the app starts. Run it again only when dependencies change.
set -euo pipefail

DEV=0
UNINSTALL=0
for arg in "$@"; do
    case "$arg" in
        --dev) DEV=1 ;;
        --uninstall) UNINSTALL=1 ;;
        *) echo "Usage: $0 [--dev | --uninstall]" >&2; exit 2 ;;
    esac
done

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$PREFIX/fotothiki"
BIN_DIR="$HOME/.local/bin"
DESKTOP="$PREFIX/applications/fotothiki.desktop"
ICONS="$PREFIX/icons/hicolor"
ICON_SIZES="16 24 32 48 64 128 256 512"

if (( UNINSTALL )); then
    rm -rf "$APP_DIR" "$BIN_DIR/fotothiki" "$DESKTOP"
    for n in $ICON_SIZES; do rm -f "$ICONS/${n}x${n}/apps/fotothiki.png"; done
    echo "Fotothiki removed. Your photos, edits (.fotothiki folders) and settings were left alone."
    exit 0
fi

command -v python3 >/dev/null || { echo "python3 is required (3.13 or newer)." >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)' \
    || { echo "Python 3.13 or newer is required." >&2; exit 1; }
python3 -c 'import venv, ensurepip' 2>/dev/null \
    || { echo "The Python venv module is missing. On Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }

mkdir -p "$APP_DIR" "$BIN_DIR" "$(dirname "$DESKTOP")"
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
if (( DEV )); then
    "$APP_DIR/venv/bin/pip" install --quiet --upgrade --editable "$REPO"
else
    # --force-reinstall --no-deps: replace an earlier --dev install even when the version is the same
    "$APP_DIR/venv/bin/pip" install --quiet --upgrade "$REPO"
    "$APP_DIR/venv/bin/pip" install --quiet --force-reinstall --no-deps "$REPO"
fi

cat > "$BIN_DIR/fotothiki" <<EOF
#!/usr/bin/env bash
exec "$APP_DIR/venv/bin/python" -m fotothiki "\$@"
EOF
chmod +x "$BIN_DIR/fotothiki"

# The face models (for People) are not in the package: download them once into the user's cache folder.
# The app works without them, so a failure here (no network) only gets a note.
"$APP_DIR/venv/bin/python" -m fotothiki --fetch-models \
    || echo "  Note: the face models could not be downloaded. Run  $BIN_DIR/fotothiki --fetch-models  later to use People." >&2

# Every size, so menus and panels get a sharp icon. KDE Plasma keeps its own icon cache: drop it so the
# new icon shows without logging out (it is rebuilt on its own).
for n in $ICON_SIZES; do
    mkdir -p "$ICONS/${n}x${n}/apps"
    cp "$REPO/src/fotothiki/data/icon-$n.png" "$ICONS/${n}x${n}/apps/fotothiki.png"
done
touch "$ICONS"
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$ICONS" >/dev/null 2>&1 || true
rm -f "${XDG_CACHE_HOME:-$HOME/.cache}/icon-cache.kcache"
for tool in kbuildsycoca6 kbuildsycoca5; do
    if command -v "$tool" >/dev/null; then "$tool" >/dev/null 2>&1 || true; break; fi
done

cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Fotothiki
Comment=Edit RAW photos, organise folders, back up and share galleries
Exec=$BIN_DIR/fotothiki %f
Icon=fotothiki
GenericName=Photo editor
Keywords=photo;RAW;photography;editor;Lightroom;backup;gallery;
Terminal=false
Categories=Graphics;Photography;
MimeType=inode/directory;
StartupWMClass=fotothiki
EOF

command -v update-desktop-database >/dev/null && update-desktop-database "$(dirname "$DESKTOP")" >/dev/null 2>&1 || true

if (( DEV )); then
    echo "Fotothiki installed in development mode: it runs the code in $REPO."
    echo "  Restart the app to pick up changes. Run this again only if dependencies change."
else
    echo "Fotothiki installed."
fi
echo "  Start it from your applications menu, or run: $BIN_DIR/fotothiki"
if ! "$APP_DIR/venv/bin/python" -c 'import ctypes.util, sys; sys.exit(0 if ctypes.util.find_library("xcb-cursor") else 1)'; then
    echo "  Note: on X11 Qt needs libxcb-cursor0. On Debian/Ubuntu: sudo apt install libxcb-cursor0"
fi
