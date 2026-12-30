#!/usr/bin/env bash
# Build the offline phone app. Run mobile/app/build.sh for debug APKs, or
# mobile/app/build.sh -Pabis=arm64-v8a assembleRelease for a signed release for phones.
#
# Needs: the Android SDK (ANDROID_HOME, default ~/Android/Sdk) with the NDK the wheel script names, Java 17+,
# python3.13, cmake, make, curl. Gradle (pinned, checked) and its downloads live under ~/Android, never in the
# repository; there is no Gradle wrapper here, so the repository holds no binary files.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$HOME/Android/gradle-home}"
GRADLE_VERSION=9.9.4
GRADLE_SHA=b2e9488498a2495d12f499d55c9a16fc48b1961ef051d384e13276e333de9f9b
GRADLE_DIR="${FOTOTHIKI_GRADLE_DIR:-$HOME/Android/gradle-dist}"

if [ ! -x "$GRADLE_DIR/gradle-$GRADLE_VERSION/bin/gradle" ]; then
  mkdir -p "$GRADLE_DIR"
  ZIP="$GRADLE_DIR/gradle-$GRADLE_VERSION-bin.zip"
  curl -fsSL -o "$ZIP" "https://services.gradle.org/distributions/gradle-$GRADLE_VERSION-bin.zip"
  echo "$GRADLE_SHA  $ZIP" | sha256sum -c --status || { echo "Gradle download checksum mismatch" >&2; exit 1; }
  unzip -q -o "$ZIP" -d "$GRADLE_DIR"
fi

if ! ls "$HERE"/wheels/dist/rawpy-*-android_24_arm64_v8a.whl "$HERE"/wheels/dist/rawpy-*-android_24_x86_64.whl >/dev/null 2>&1; then
  mkdir -p "$HERE/wheels"
  cp "$HERE"/../testbuild/wheels/{build_rawpy.sh,make_wheel.py} "$HERE/wheels/"
  "$HERE/wheels/build_rawpy.sh"
fi
for abi in arm64_v8a x86_64; do
  wheel="$HERE/wheels/dist/pillow-13.0.0+fotothiki.1-cp313-cp313-android_24_$abi.whl"
  if [[ ! -s "$wheel" || "$HERE/build_pillow.py" -nt "$wheel" || "$HERE/../../web-app/pillow-imagemath.patch" -nt "$wheel" ]]; then
    python3.13 "$HERE/build_pillow.py"
    break
  fi
done
# A release build is signed with the key named in this file (outside the repository), when it is there.
RELEASE_ENV="${FOTOTHIKI_RELEASE_ENV:-$HOME/.android/fotothiki-release.env}"
if [ -r "$RELEASE_ENV" ]; then
  # shellcheck disable=SC1090
  . "$RELEASE_ENV"
fi
cd "$HERE/android"
"$GRADLE_DIR/gradle-$GRADLE_VERSION/bin/gradle" --console=plain -q "${@:-assembleDebug}"
ls -la app/build/outputs/apk/*/*.apk
