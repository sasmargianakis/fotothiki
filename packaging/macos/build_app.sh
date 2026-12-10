#!/usr/bin/env bash
# Build "Fotothiki.app" and Fotothiki-<version>-macOS-arm64.zip on macOS (Apple Silicon), plus the zip's line
# in SHA256SUMS. Needs a Python environment: the project's .venv (see README), or any venv named in
# FOTOTHIKI_BUILD_VENV (created for you if it does not exist, from FOTOTHIKI_BUILD_PYTHON or python3).
# Packages are installed at the exact versions in packaging/constraints.txt. Output goes to dist/, or to
# FOTOTHIKI_DIST / FOTOTHIKI_WORK when those are set (the CI job and test builds use that).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"
[[ "$(uname -s)" == "Darwin" ]] || { echo "This script builds the macOS app and must run on a Mac." >&2; exit 1; }
[[ "$(uname -m)" == "arm64" ]] || { echo "Release builds are for Apple Silicon (arm64); this Mac reports $(uname -m)." >&2; exit 1; }
ARCH="arm64"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/fotothiki/__init__.py)"
[[ -n "$VERSION" ]] || { echo "Could not read the version from src/fotothiki/__init__.py" >&2; exit 1; }

VENV="${FOTOTHIKI_BUILD_VENV:-$REPO/.venv}"
DIST="${FOTOTHIKI_DIST:-$REPO/dist}"
WORK="${FOTOTHIKI_WORK:-$REPO/build/macos}"
if [[ ! -x "$VENV/bin/python" ]]; then
    if [[ -n "${FOTOTHIKI_BUILD_VENV:-}" ]]; then
        "${FOTOTHIKI_BUILD_PYTHON:-python3}" -m venv "$VENV"
    else
        echo "Create the environment first: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
        exit 1
    fi
fi

"$VENV/bin/python" scripts/fetch_models.py   # the face models are not in the repository; the app carries them
"$VENV/bin/pip" install --quiet -c packaging/constraints.txt -e .   # picks up dependencies added since the environment was made
"$VENV/bin/pip" install --quiet -c packaging/constraints.txt pyinstaller
"$VENV/bin/pyinstaller" --noconfirm --distpath "$DIST" --workpath "$WORK" packaging/fotothiki.spec
rm -rf "$DIST/fotothiki"   # the loose folder; the .app is the deliverable

NAME="Fotothiki-$VERSION-macOS-$ARCH.zip"
rm -f "$DIST/$NAME"
ditto -c -k --keepParent "$DIST/Fotothiki.app" "$DIST/$NAME"

# SHA256SUMS next to the artifact: this build's line is replaced, other lines are kept
SUMS="$DIST/SHA256SUMS"
touch "$SUMS"
grep -v -F "  $NAME" "$SUMS" > "$SUMS.tmp" || true
(cd "$DIST" && shasum -a 256 "$NAME") >> "$SUMS.tmp"
mv "$SUMS.tmp" "$SUMS"

echo "Built $DIST/Fotothiki.app"
echo "Zipped $DIST/$NAME (checksum in $SUMS)"
echo
echo "The app is not signed with a Developer ID, so macOS blocks it the first time it is opened from a download:"
echo "  1. Open Fotothiki once (double-click). macOS says it cannot verify it; click Done."
echo "  2. System Settings > Privacy & Security, scroll to Security: click \"Open Anyway\" for Fotothiki and confirm."
echo "  Or, in Terminal, once:  xattr -dr com.apple.quarantine /Applications/Fotothiki.app"
echo "Signing and notarizing it (no warning at all) is described in packaging/RELEASING.md."
