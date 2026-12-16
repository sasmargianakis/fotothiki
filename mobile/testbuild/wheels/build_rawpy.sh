#!/usr/bin/env bash
# Cross-builds rawpy (with LibRaw and libjpeg-turbo built in) for Android, as wheels Chaquopy installs.
#
#   mobile/testbuild/wheels/build_rawpy.sh            # arm64-v8a (phones) and x86_64 (emulator)
#   ABIS="arm64-v8a" mobile/testbuild/wheels/build_rawpy.sh
#
# Needs: the Android NDK (NDK_VERSION below, `sdkmanager "ndk;27.3.13750724"`), cmake, make, python3.13, curl.
# Downloads and build files go to $FOTOTHIKI_ANDROID_BUILD (default ~/Android/fotothiki-build), never into the
# repository. The wheels land in mobile/testbuild/wheels/dist/ (ignored by git).
#
# Every download is pinned by version and SHA-256. What is built is the same LibRaw (0.22.2) that rawpy 0.28.0
# bundles on the desktop, with the DNG deflate (zlib, from the NDK) and DNG lossy (libjpeg-turbo) codecs, and
# OpenMP like the Linux desktop build. Left out, as nothing in core/ uses them: LCMS (only for ICC profiles) and
# Jasper (RED cinema files).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${FOTOTHIKI_ANDROID_BUILD:-$HOME/Android/fotothiki-build}"
SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
NDK_VERSION=27.3.13750724
NDK="$SDK/ndk/$NDK_VERSION"
API=24                     # Chaquopy 17's minimum
ABIS="${ABIS:-arm64-v8a x86_64}"
JOBS="$(nproc 2>/dev/null || echo 4)"

RAWPY_VERSION=0.28.0
RAWPY_URL=https://files.pythonhosted.org/packages/84/17/d9b34cdf64b1377e4f9d070375674276a5f68954741849592eda81c67557/rawpy-0.28.0.tar.gz
RAWPY_SHA=3176c865b786dfec4e54251759f98e5a00733035f1f256e8c09909c59b5353d2
JPEG_VERSION=3.2.1
JPEG_URL=https://github.com/libjpeg-turbo/libjpeg-turbo/releases/download/3.2.1/libjpeg-turbo-3.2.1.tar.gz
JPEG_SHA=c27ad72a68da151177929aa969ae773a2da5ac2af9ce946079314fdac8cece7f
PY_TARGET=3.13.16-0        # Chaquopy's Python for Android: headers and libpython to link against
CYTHON_VERSION=3.3.2
# rawpy is compiled against NumPy 2 headers, as rawpy's own build does: the module then runs with NumPy 1.26
# (Chaquopy's) and with NumPy 2.x alike. NumPy's headers are the same on every 64-bit Linux and Android.
NUMPY_HEADERS_VERSION=2.5.5
declare -A TARGET_SHA=(
  [arm64-v8a]=fae8cfd4d3910b6f978b22279fe820c0c6ba49d0ea20f7b106aa6130f1c8f355
  [x86_64]=77a6a3325aff0a171c36c11c8c3b2204a53783a3d42c29cff10a5ddecee5bfb6
)
declare -A TRIPLE=([arm64-v8a]=aarch64-linux-android [x86_64]=x86_64-linux-android)

[ -d "$NDK" ] || { echo "No NDK $NDK_VERSION in $SDK/ndk. Install it: sdkmanager \"ndk;$NDK_VERSION\"" >&2; exit 1; }
mkdir -p "$WORK/dl" "$HERE/dist"

fetch() {  # url sha256 -> path of the checked download
  local url="$1" sha="$2" out="$WORK/dl/$(basename "$1")"
  if [ ! -f "$out" ] || ! echo "$sha  $out" | sha256sum -c --status; then
    curl -fsSL -o "$out.part" "$url"
    echo "$sha  $out.part" | sha256sum -c --status || { echo "checksum mismatch: $url" >&2; exit 1; }
    mv "$out.part" "$out"
  fi
  echo "$out"
}

# --- host tools: Cython, to turn _rawpy.pyx into C++ once for every ABI, and NumPy's headers ----------------
if [ ! -x "$WORK/hostenv/bin/cython" ]; then
  python3.13 -m venv "$WORK/hostenv"
fi
"$WORK/hostenv/bin/pip" install -q "Cython==$CYTHON_VERSION" "numpy==$NUMPY_HEADERS_VERSION"
NUMPY_INCLUDE="$("$WORK/hostenv/bin/python" -c 'import numpy; print(numpy.get_include())')"

# --- sources ----------------------------------------------------------------------------------------------
SRC="$WORK/src"
rm -rf "$SRC" && mkdir -p "$SRC"
tar xzf "$(fetch "$RAWPY_URL" "$RAWPY_SHA")" -C "$SRC"
tar xzf "$(fetch "$JPEG_URL" "$JPEG_SHA")" -C "$SRC"
RAWPY_SRC="$SRC/rawpy-$RAWPY_VERSION"
"$WORK/hostenv/bin/cython" -3 --cplus -o "$RAWPY_SRC/rawpy/_rawpy.cpp" "$RAWPY_SRC/rawpy/_rawpy.pyx"

# No fused multiply-add: ARM compilers fuse a*b+c into one instruction by default, which rounds once instead of
# twice. The desktop builds do not, and the small difference was enough to flip LibRaw's demosaic choice on a few
# hundred pixels per photo on a phone (some off by thousands of steps). With this off, the phone matches the desktop.
FPFLAGS="-ffp-contract=off"

for ABI in $ABIS; do
  echo "=== $ABI ==="
  B="$WORK/build-$ABI"
  rm -rf "$B" && mkdir -p "$B"
  CM=(cmake -DCMAKE_TOOLCHAIN_FILE="$NDK/build/cmake/android.toolchain.cmake" -DANDROID_ABI="$ABI"
      -DANDROID_PLATFORM="android-$API" -DCMAKE_BUILD_TYPE=Release -DCMAKE_POSITION_INDEPENDENT_CODE=ON
      -DBUILD_SHARED_LIBS=OFF -DCMAKE_INSTALL_PREFIX="$B/prefix" -DCMAKE_INSTALL_LIBDIR=lib
      -DCMAKE_C_FLAGS="$FPFLAGS" -DCMAKE_CXX_FLAGS="$FPFLAGS")

  # libjpeg-turbo, static (for lossy DNG). Its SIMD code needs NASM on x86_64; the emulator build goes without.
  "${CM[@]}" -S "$SRC/libjpeg-turbo-$JPEG_VERSION" -B "$B/jpeg" -DENABLE_SHARED=OFF -DENABLE_STATIC=ON \
      -DWITH_JPEG8=ON -DWITH_TURBOJPEG=OFF -DWITH_TOOLS=OFF -DWITH_TESTS=OFF \
      $([ "$ABI" = x86_64 ] && echo -DWITH_SIMD=OFF) >"$B/jpeg.log" 2>&1
  cmake --build "$B/jpeg" -j "$JOBS" --target install >>"$B/jpeg.log" 2>&1

  # LibRaw, static, the options rawpy's own setup.py uses on Linux
  "${CM[@]}" -S "$RAWPY_SRC/external/LibRaw-cmake" -B "$B/libraw" -DLIBRAW_PATH="$RAWPY_SRC/external/LibRaw" \
      -DENABLE_X3FTOOLS=ON -DENABLE_6BY9RPI=ON -DENABLE_OPENMP=ON -DENABLE_EXAMPLES=OFF -DENABLE_RAWSPEED=OFF \
      -DENABLE_LCMS=OFF -DENABLE_JASPER=OFF \
      -DJPEG_INCLUDE_DIR="$B/prefix/include" -DJPEG_LIBRARY="$B/prefix/lib/libjpeg.a" \
      -DCMAKE_DISABLE_FIND_PACKAGE_LCMS2=ON -DCMAKE_DISABLE_FIND_PACKAGE_LCMS=ON >"$B/libraw.log" 2>&1
  cmake --build "$B/libraw" -j "$JOBS" --target install >>"$B/libraw.log" 2>&1
  for want in "LIBRAW_USE_DNGDEFLATECODEC 1" "LIBRAW_USE_DNGLOSSYCODEC 1" "LIBRAW_USE_OPENMP 1"; do
    grep -q "#define $want" "$B/prefix/include/libraw/libraw_config.h" || { echo "LibRaw built without $want" >&2; exit 1; }
  done

  # Python headers and libpython for Android
  unzip -q "$(fetch "https://repo1.maven.org/maven2/com/chaquo/python/target/$PY_TARGET/target-$PY_TARGET-$ABI.zip" "${TARGET_SHA[$ABI]}")" \
      'include/*' "jniLibs/$ABI/libpython3.13.so" -d "$B/python"
  NP_TAG="${ABI/-/_}"

  # the extension module
  CXX="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/clang++ --target=${TRIPLE[$ABI]}$API"
  EXT="_rawpy.cpython-313-${TRIPLE[$ABI]}.so"
  # LibRaw's OpenMP runtime is linked in statically. Its thread-local data needs __emutls_get_address below
  # API 29; libpython3.13.so exports that function, so it is resolved from there when the module loads.
  LIBOMP="$("${CXX% *}" --target=${TRIPLE[$ABI]}$API -print-resource-dir)/lib/linux/${TRIPLE[$ABI]%%-*}/libomp.a"
  $CXX -O2 $FPFLAGS -fPIC -shared -std=c++17 -static-libstdc++ \
      -DNPY_NO_DEPRECATED_API=NPY_1_7_API_VERSION -D_HAS_LIBRAW_CONFIG_H=1 \
      -I"$B/python/include/python3.13" -I"$NUMPY_INCLUDE" -I"$B/prefix/include/libraw" \
      -I"$B/prefix/include" -I"$RAWPY_SRC/rawpy" \
      "$RAWPY_SRC/rawpy/_rawpy.cpp" -o "$B/$EXT" \
      "$B/prefix/lib/libraw_r.a" "$B/prefix/lib/libjpeg.a" "$LIBOMP" -lz -lm -llog \
      "$B/python/jniLibs/$ABI/libpython3.13.so" -Wl,-z,max-page-size=16384 -Wl,--gc-sections -s

  # the wheel
  "$WORK/hostenv/bin/python" "$HERE/make_wheel.py" --src "$RAWPY_SRC" --ext "$B/$EXT" \
      --tag "cp313-cp313-android_${API}_$NP_TAG" --out "$HERE/dist"
done
ls -la "$HERE/dist"
