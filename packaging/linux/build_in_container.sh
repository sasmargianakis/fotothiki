#!/usr/bin/env bash
# Build the release AppImage inside an Ubuntu 22.04 container (Docker), so it runs on glibc 2.35 and newer,
# whatever the machine in front of you runs. Also lists the system libraries the bundle carries
# (dist/linux-system/syslibs.tsv) and copies their package copyright files (dist/linux-system/copyright/),
# which is what licenses/linux-system/ is made from.
# Result: dist/Fotothiki-<version>-x86_64.AppImage and dist/SHA256SUMS.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
mkdir -p "$REPO/dist/linux-system"
docker run --rm -i -e HOST_UID="$(id -u)" -v "$REPO":/src:ro -v "$REPO/dist/linux-system":/out ubuntu:22.04 bash -s <<'INNER'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# The image on this computer may be old, and its libraries (OpenSSL, Kerberos) go into the bundle.
apt-get upgrade -y -qq >/dev/null
apt-get install -y -qq --no-install-recommends software-properties-common gpg-agent ca-certificates >/dev/null
add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3.13 python3.13-venv libpython3.13 binutils file curl libegl1 libgl1 libglib2.0-0 libxkbcommon0 libdbus-1-3 libfontconfig1 libxcb-cursor0 >/dev/null
mkdir -p /pybin && ln -s /usr/bin/python3.13 /pybin/python3 && export PATH=/pybin:$PATH
python3 --version; ldd --version | sed -n 1p  # not head: it closes the pipe early, and pipefail then ends the build
mkdir /work && cd /src && tar cf - --exclude=./.git --exclude=./.venv --exclude=./build --exclude=./dist --exclude=./mobile . | tar xf - -C /work && cd /work
bash packaging/linux/build_appimage.sh > /out/build.log 2>&1 || { tail -30 /out/build.log; exit 1; }
cp dist/Fotothiki-*.AppImage dist/SHA256SUMS /out/
I=build/appimage/Fotothiki.AppDir/usr/lib/fotothiki/_internal
# system libraries: files in the bundle that match a file installed by a distribution package
: > /out/syslibs.tsv
find "$I" -type f \( -name "*.so" -o -name "*.so.*" \) | while read -r f; do
  b=$(basename "$f")
  for cand in $(find /usr/lib /lib -name "$b" 2>/dev/null | head -3); do
    if cmp -s "$f" "$cand"; then
      real=$(readlink -f "$cand")
      pkg=$(dpkg -S "$real" 2>/dev/null | head -1 | cut -d: -f1) || true
      [ -n "$pkg" ] || pkg=$(dpkg -S "$cand" 2>/dev/null | head -1 | cut -d: -f1) || true
      if [ -n "$pkg" ]; then printf '%s\t%s\t%s\n' "${f#$I/}" "$pkg" "$(dpkg-query -W -f='${Version}\t${source:Package}' "$pkg")" >> /out/syslibs.tsv; fi
      break
    fi
  done
done
mkdir -p /out/copyright
cut -f2 /out/syslibs.tsv | sort -u | while read -r p; do cp "/usr/share/doc/$p/copyright" "/out/copyright/$p.txt" 2>/dev/null || echo "no copyright file: $p" >> /out/missing.txt; done
chown -R "$HOST_UID" /out
INNER
mv "$REPO/dist/linux-system"/Fotothiki-*.AppImage "$REPO/dist/"
mv "$REPO/dist/linux-system/SHA256SUMS" "$REPO/dist/SHA256SUMS"
echo "Built $(ls "$REPO"/dist/Fotothiki-*.AppImage)"
