# Fotothiki: licence and third-party notices

Fotothiki
Copyright (C) 2026 Stylianos Asmargianakis, Guru-host (guru-host.co.uk)

Fotothiki is free software: you can redistribute it and/or modify it under the terms of the GNU General
Public License as published by the Free Software Foundation, either version 3 of the License, or (at your
option) any later version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General
Public License (file `LICENSE`) for more details. SPDX identifier: `GPL-3.0-or-later`. The same short notice is
in the file `NOTICE`.

## What this file covers

This file lists the third-party software that is shipped in, or installed together with, the Fotothiki 2.0.0
release artifacts, the licence each one is under, and what the release does to comply. Texts of the licences
are in the `licenses/` directory (each distinct text once; where a text carries a project's own copyright
line it is kept as that project's file). Where this file says "see upstream" the copyright line could not
be found in a licence file shipped with the component.

The release artifacts covered:

- the macOS app bundle `Fotothiki.app` (PyInstaller, Python 3.14, Apple silicon);
- the Linux AppImage (PyInstaller, Python 3.13 in the build that was inspected);
- the Python wheel/sdist of Fotothiki itself (pure Python plus icons and data; its runtime dependencies are
  installed by `pip` from PyPI and are not part of the wheel);
- the gallery server container image built from `gallery-server/Dockerfile`;
- from 2.1.0, the Android APK, in its own section near the end ("Android app").

Versions below are those of the 2.0.0 bundles, built with `packaging/constraints.txt`. How this list was
made: the macOS list from walking a built bundle (the PyInstaller archive, the `Frameworks` tree, the
`otool -L` links of its libraries); the Linux list from reading the file list of a built AppImage (without
running it) and from the metadata and licence files of the Linux wheels of the same versions; the gallery
server list from `gallery-server/requirements.txt`, the Dockerfile and the installed packages' metadata.
Items marked "not verified" were not checked against the actual 2.0.0 artifact.

## Desktop app bundles

### Python packages bundled (macOS and Linux)

| Component | Version | Licence (SPDX) | Copyright line | Licence text in `licenses/` | Upstream |
|---|---|---|---|---|---|
| Fotothiki (this project) | 2.6.0 | GPL-3.0-or-later | Copyright (C) 2026 Stylianos Asmargianakis, Guru-host | `LICENSE` (top level) | this repository |
| PySide6-Essentials (Qt for Python) and shiboken6 | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (also offered commercially) | Copyright (C) The Qt Company Ltd. | `LGPL-3.0.txt`, `../LICENSE` (GPL-3.0) | https://code.qt.io/cgit/pyside/pyside-setup.git (tag v6.12.1) |
| Qt (the shared libraries inside PySide6: Core, DBus, Gui, Network, OpenGL, OpenGLWidgets, Svg, Widgets, plus plugins) | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (also offered commercially) | Copyright (C) The Qt Company Ltd. and others | `LGPL-3.0.txt`, `../LICENSE` | https://download.qt.io/official_releases/qt/6.12/6.12.1/ |
| numpy (with OpenBLAS, LAPACK, pocketfft, Highway, x86-simd-sort, SVML, libdivide and others) | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Copyright (c) 2005-2025, NumPy Developers; others in the files | `numpy/` (all of the wheel's licence files, same layout) | https://numpy.org |
| Pillow (with the libraries listed in the next table) | 13.0.0 | MIT-CMU | Copyright (C) 1997-2011 Secret Labs AB; (C) 1995-2011 Fredrik Lundh and contributors; (C) 2010 Jeffrey 'Alex' Clark and contributors | `python/Pillow-LICENSE.txt` (also holds the texts of the libraries Pillow bundles) | https://python-pillow.github.io |
| rawpy | 0.28.0 | MIT | Copyright (c) 2014 Maik Riechert | `python/rawpy-LICENSE.txt` | https://github.com/letmaik/rawpy |
| LibRaw (inside rawpy) | 0.22.2 | LGPL-2.1 (chosen from "LGPL-2.1 or CDDL-1.0") | Copyright (C) 2008-2025 LibRaw LLC | `LGPL-2.1.txt`, `native/LibRaw-COPYRIGHT.txt` | https://www.libraw.org |
| onnxruntime | 1.32.0 | MIT (plus the third-party components of its notices file) | Copyright (c) Microsoft Corporation | `python/onnxruntime-LICENSE.txt`, `python/onnxruntime-ThirdPartyNotices.txt` | https://onnxruntime.ai |
| opencv-python-headless (OpenCV, with the libraries listed under "Python-level components") | 5.1.0.95 | Apache-2.0 (OpenCV); MIT (the Python packaging); the licences of the libraries it carries, among them LGPL-2.1-or-later (FFmpeg) | Copyright (C) 2000-2026, OpenCV Foundation, Intel Corporation and others; Copyright (c) Olli-Pekka Heinisuo (packaging) | `python/opencv-python-headless-LICENSE.txt`, `python/opencv-python-headless-LICENSE-3RD-PARTY.txt`, `Apache-2.0.txt`, `LGPL-2.1.txt` | https://github.com/opencv/opencv-python |
| QtAwesome | 1.4.2 | MIT | Copyright (c) 2015 The Spyder development team | `python/QtAwesome-LICENSE.txt` | https://github.com/spyder-ide/qtawesome |
| QtPy | 2.4.3 | MIT | Copyright (c) 2011- QtPy contributors and others | `python/QtPy-LICENSE.txt`, `python/QtPy-AUTHORS.md` | https://github.com/spyder-ide/qtpy |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | Copyright (c) Donald Stufft and individual contributors | `python/packaging-LICENSE.txt`, `python/packaging-LICENSE.BSD.txt`, `Apache-2.0.txt` | https://github.com/pypa/packaging |
| CPython runtime and standard library | 3.14.11 (macOS); 3.13.x (Linux, not verified for 2.0.0) | PSF-2.0 | Python Software Foundation | `python/CPython-LICENSE.txt` | https://www.python.org |
| PyInstaller bootloader and runtime hooks | 6.22.3 | GPL-2.0-or-later WITH Bootloader-exception; run-time hooks Apache-2.0 | Copyright (c) 2010-2023 PyInstaller Development Team; (c) 2005-2009 Giovanni Bajo | `python/PyInstaller-COPYING.txt` | https://pyinstaller.org |

Installed by `pip` next to the app but not inside the bundles (checked in the macOS bundle: no module of
them is in the PyInstaller archive): flatbuffers 26.12.11 (Apache-2.0), protobuf 7.37.1 (BSD-3-Clause), as
dependencies of onnxruntime. Build tools that are not shipped: pyinstaller-hooks-contrib, altgraph, macholib,
setuptools.

### Native libraries inside the macOS bundle (`Fotothiki.app/Contents/Frameworks`)

| Library | Version | Where it comes from | Licence (SPDX) | Text |
|---|---|---|---|---|
| Qt 6 frameworks: QtCore, QtDBus, QtGui, QtNetwork, QtOpenGL, QtOpenGLWidgets, QtSvg, QtWidgets, and plugins (cocoa, offscreen, minimal, imageformats, iconengines, styles, tls, networkinformation) | 6.12.1 | PySide6 wheel | LGPL-3.0-only (option taken, see below) | `LGPL-3.0.txt` |
| libpyside6, libshiboken6 | 6.12.1 | PySide6 / shiboken6 wheels | LGPL-3.0-only | `LGPL-3.0.txt` |
| libraw_r.25 | 0.22.2 | rawpy wheel | LGPL-2.1 | `LGPL-2.1.txt` |
| libjasper.7 (JasPer, for RedCine R3D files in LibRaw) | 4.2.5 (from the library's version string) | rawpy wheel | JasPer-2.0 | `native/JasPer-LICENSE.txt` |
| libjpeg.8 (libjpeg-turbo) and libjpeg.62 | 3.x | rawpy wheel / Pillow wheel | IJG AND BSD-3-Clause | section LIBJPEG of `python/Pillow-LICENSE.txt` |
| liblcms2.2 (Little CMS) | 2.x | rawpy wheel / Pillow wheel | MIT | section LCMS2 of `python/Pillow-LICENSE.txt` |
| libavif (with AOM, dav1d), libsharpyuv, libwebp, libwebpdemux, libwebpmux, libtiff, libopenjp2, liblzma, libz (zlib-ng 2.3.3), libxcb, libXau | as in the Pillow wheel: libavif 1.4.2, libwebp 1.6.0, libtiff 4.7.2, OpenJPEG 2.5.4, xz 5.8.4, libxcb 1.17.0 | Pillow wheel | BSD-2-Clause, BSD-3-Clause, libtiff, Zlib, 0BSD/public domain, X11 | `python/Pillow-LICENSE.txt` (sections AOM, DAV1D, LIBAVIF, LIBWEBP, LIBTIFF, OPENJPEG, LIBLZMA, ZLIB, XCB) |
| libcrypto, libssl (OpenSSL) | 4.1.1 | Python build (Homebrew) | Apache-2.0 | `Apache-2.0.txt` |
| libmpdec (mpdecimal) | 4.0.1 | Python build | BSD-2-Clause; see upstream | see upstream (https://www.bytereef.org/mpdecimal) |
| libzstd | from the Python build | Python build | BSD-3-Clause OR GPL-2.0-only (BSD option taken); text in section ZSTD of `python/Pillow-LICENSE.txt` | `python/Pillow-LICENSE.txt` |
| libsqlite3 | not verified | Python build | public domain | none required |
| Apple Accelerate (numpy's linear algebra on macOS; a system framework, not shipped) and, on Linux only, OpenBLAS in `numpy.libs` | per numpy | numpy wheel | BSD-3-Clause (OpenBLAS) | `numpy/LICENSE.txt` |

Qt on macOS also uses Apple system frameworks (not shipped).

### Linux AppImage (2.0.0, built in an Ubuntu 22.04 container)

The AppImage contains the same Python packages as above (Python 3.13), the Qt libraries and plugins of the
Linux PySide6 wheel (with ICU), the vendored libraries of the Pillow, rawpy and numpy Linux wheels
(`pillow.libs`, `rawpy.libs` with libgomp, JasPer, libjpeg and lcms2; `numpy.libs` with scipy-openblas), and
system libraries that PyInstaller copies from the build system. Those were listed from the 2.0.0 build by
comparing every library in the bundle with the files of the installed Ubuntu packages:
`licenses/linux-system/PACKAGES.md` names each package, its version and its source package, and each package's
copyright file is in `licenses/linux-system/`. GTK is not in this build.

| Group | Licence | Text |
|---|---|---|
| Qt 6.12.1 and PySide6 6.12.1 Linux wheel contents | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | `LGPL-3.0.txt` |
| ICU (inside the PySide6 wheel) | Unicode-3.0 / ICU licence | `native/ICU-73.2-LICENSE.txt` |
| libgomp (in `rawpy.libs`), libstdc++ (GCC runtime) | GPL-3.0-or-later WITH GCC-exception-3.1 | `../LICENSE`, `GCC-Runtime-Library-Exception-3.1.txt` |
| Ubuntu system libraries (GLib, systemd, util-linux, libgcrypt, OpenSSL, Kerberos, X11/XCB, Mesa gbm, FreeType, Fontconfig, libpng, SQLite, and the rest) | as stated in each package's copyright file | `linux-system/<package>.txt` |
| Python 3.13 | PSF-2.0 | `python/CPython-LICENSE.txt`, `linux-system/libpython3.13.txt` |

## Python-level components and what they ship

- **Pillow**: wheels vendor libraries whose texts are all in `licenses/python/Pillow-LICENSE.txt` (AOM, Brotli,
  bzip2, dav1d, FreeType, HarfBuzz, Little CMS 2, libavif, libjpeg(-turbo), liblzma, libpng, libtiff, libwebp,
  OpenJPEG, Raqm, XCB, zlib, zstd). Pillow's SBOM also lists libimagequant (GPL-3.0-or-later) and FriBiDi
  (LGPL-2.1-or-later); libimagequant is not in the macOS bundle, nor in the Linux wheel's `pillow.libs`, and
  Pillow reports it as not installed in the build checked. FriBiDi is the host's shared library on Linux.
- **numpy** ships its own licence files (BSD-3-Clause; bundled OpenBLAS, LAPACK, Highway, SVML and others, and
  the GCC runtime library libgfortran under GPL-3.0-or-later with the GCC runtime exception): all copied to
  `licenses/numpy/`.
- **onnxruntime** ships `ThirdPartyNotices.txt` (copied unchanged to `licenses/python/`). It contains one
  copyleft component, Eigen, under MPL-2.0 (file-level copyleft; the library is used unmodified; its source is
  at https://gitlab.com/libeigen/eigen and Microsoft states that source of its third-party components is
  offered at http://3rdpartysource.microsoft.com). Everything else in that file is permissive.
- **opencv-python-headless** (panoramas; from 2.5.0): the wheel carries OpenCV (Apache-2.0) and
  the libraries OpenCV is built with. Their texts are in `licenses/python/opencv-python-headless-LICENSE-3RD-PARTY.txt`,
  copied unchanged from the wheel: FFmpeg (LGPL-2.1-or-later, linked as shared libraries `libavcodec`, `libavformat`,
  `libavutil`, `libswscale`, `libswresample`, which can be replaced; source at https://ffmpeg.org), libvpx, libaom,
  dav1d, libavif, libpng, libjpeg-turbo, libwebp, libtiff, OpenJPEG, zlib, OpenBLAS and the GCC runtime libraries
  libgfortran and libquadmath (GPL-3.0-or-later with the GCC runtime exception). The libraries are those of the Linux x86_64
  wheel. The macOS arm64 and Windows x64 wheels of 5.1.0.95 carry the same two licence files (the Windows ones
  differ in line ends only); the libraries inside those two wheels have not been listed one by one. Fotothiki uses OpenCV's feature matching, camera
  estimation, projection and seam finding and none of its video code.
- **PyInstaller**: the bootloader (the `fotothiki` executable stub) is GPL-2.0-or-later with the "Bootloader
  Exception": the authors give unlimited permission to link or embed the compiled bootloader and related files
  in combinations with other programs and to distribute those combinations without any restriction from the use
  of those files. Fotothiki is therefore free to use its own licence (GPL-3.0-or-later) for the bundle. The text
  is in `licenses/python/PyInstaller-COPYING.txt`.

## Fonts (QtAwesome icon fonts)

The app uses one icon family, Phosphor (`src/fotothiki/ui/icons.py` builds every icon as `ph.<name>`), and the
desktop bundles ship only that font from QtAwesome 1.4.2 (`packaging/fotothiki.spec` leaves the others out).

| Font files | Version | Licence | Copyright line | Text |
|---|---|---|---|---|
| Phosphor Icons: phosphor | 1.3.0 | MIT | Copyright (c) 2020 Phosphor Icons | `fonts/Phosphor-LICENSE.txt` |

A pip installation gets QtAwesome itself from PyPI, with all the font families that package ships under their
own licences; Fotothiki does not distribute those.

## Face models

Fetched by `scripts/fetch_models.py` (not stored in the repository) and packaged in `fotothiki/data/models/`
of every bundle. Both come from the OpenCV model zoo, https://github.com/opencv/opencv_zoo, at commit
`48b10fa505aeb51fbd127fc60a5c660040e823b7`. The downloads are checked against these SHA-256 values; the files
in the working tree matched them when this list was written.

| File | Model | Source URL | SHA-256 | Licence | Copyright | Text |
|---|---|---|---|---|---|---|
| `face_detection_yunet_2023mar.onnx` (232589 bytes) | YuNet face detection | https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet/face_detection_yunet_2023mar.onnx | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` | MIT | Copyright (c) 2020 Shiqi Yu | `models/YuNet-MIT.txt` |
| `face_recognition_sface_2021dec.onnx` (38696353 bytes) | SFace face recognition | https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface/face_recognition_sface_2021dec.onnx | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` | Apache-2.0 | see upstream (the licence file in the zoo is the unfilled Apache-2.0 template) | `models/SFace-Apache-2.0.txt` (identical to `Apache-2.0.txt`) |

The licence files are the ones in the same directories of the zoo at that commit (`LICENSE` of
`models/face_detection_yunet/` and `models/face_recognition_sface/`). Face data computed with these models
stays on the user's computer.

## Lens profiles (Lensfun)

Every desktop bundle and installer, the wheel, the sdist and the web app's image carry a compact index of the Lensfun
database in `fotothiki/data/lensfun/`, with its own `README.md` (source, commit, what was changed) and licence text beside
it. The Android app carries the code but not the index.

| What | Version | Licence (SPDX) | Copyright line | Text | Upstream |
|---|---|---|---|---|---|
| `data/lensfun/index.jsonl`, adapted from Lensfun's database (`data/db`) by `scripts/build_lensfun_index.py` | commit `87f8212fb2378b23f40b02cb9c826894970ebb3a`, 2026-12-27 | CC-BY-SA-3.0 | the Lensfun contributors (the files name no others) | `CC-BY-SA-3.0.txt` | https://github.com/lensfun/lensfun |
| The formulas in `core/lensfun.py`, written anew in Python after Lensfun's library (`libs/lensfun`) | the same commit | LGPL-3.0-only | Copyright (C) 2007 by Andrew Zabolotny, and the Lensfun contributors | `LGPL-3.0.txt` | the same |

The index is data in a file of its own, read by the program: it stays under CC BY-SA 3.0, and Fotothiki's code stays under
GPL-3.0-or-later. No code of Lensfun is linked or shipped.

## Gallery server container image

Built from `gallery-server/Dockerfile` (`FROM python:3.12-slim`, `pip install -r requirements.txt`). The image
installs no Debian packages of its own. Python packages (versions as installed in `gallery-server/.venv`;
transitive packages are not pinned in `requirements.txt`, so the image takes the versions current at build time):

| Package | Version | Licence (SPDX) | Copyright line | Text |
|---|---|---|---|---|
| starlette | 1.10.0 | BSD-3-Clause | Copyright (c) 2018, Encode OSS Ltd. | `gallery-server/Starlette-LICENSE.md` |
| uvicorn | 0.55.0 | BSD-3-Clause | Copyright (c) 2017-present, Encode OSS Ltd. | `gallery-server/uvicorn-LICENSE.md` |
| zipstream-ng | 1.9.3 | LGPL-3.0-only | see upstream (the licence file is the plain LGPL-3.0 text) | `gallery-server/zipstream-ng-LICENSE.txt`, `LGPL-3.0.txt` |
| anyio | 4.16.0 | MIT | Copyright (c) 2018 Alex Gronholm | `gallery-server/anyio-LICENSE.txt` |
| idna | 3.21 | BSD-3-Clause | Copyright (c) 2013-2026, Kim Davies and contributors | `gallery-server/idna-LICENSE.md` |
| click | 8.5.1 | BSD-3-Clause | Copyright 2014 Pallets | `gallery-server/click-LICENSE.txt` |
| h11 | 0.16.0 | MIT | Copyright (c) 2016 Nathaniel J. Smith and other contributors | `gallery-server/h11-LICENSE.txt` |
| typing_extensions | resolved at build time (needed by starlette and anyio on Python 3.12) | PSF-2.0 | Python Software Foundation and contributors | `gallery-server/typing_extensions-LICENSE.txt` |

The base image `python:3.12-slim` is the official Docker image of Python on Debian: the Python runtime is
PSF-2.0 and the Debian packages in it carry their own licences, in `/usr/share/doc/<package>/copyright`
inside the image (the sources are Debian's source packages and python.org). The image uses `setpriv` (from
util-linux, GPL-2.0-or-later), `sh` and standard Debian tools from that base.

zipstream-ng is LGPL-3.0-only. It is used unmodified, installed by `pip` as a separate Python package in
`site-packages`, and imported by the server code; the user can replace it with another version of the same
package (for example by rebuilding the image with a different pinned version, or `pip install` inside it). The
combination with this GPL-3.0-or-later project is allowed by LGPL-3.0 and GPL-3.0. Its source is
https://github.com/pR0Ps/zipstream-ng (the release matching the version). The LGPL-3.0 text is `licenses/LGPL-3.0.txt`
and the GPL-3.0 text is `LICENSE`. The server's own code is GPL-3.0-or-later.

## Source code for LGPL, GPL and MPL components

Fotothiki's own source is in this repository, at the tag of each release.

For the copyleft components shipped in the binary bundles (Qt 6.12.1, PySide6/shiboken6 6.12.1, LibRaw 0.22.2,
the GCC runtime libraries, and the system libraries of the Linux AppImage), this file uses the "same place"
option of GPL-3.0 section 6(d), as incorporated in LGPL-3.0, and LGPL-2.1 section 6(a)/(c) for LibRaw:

- The libraries are unmodified binaries as published upstream, shipped as separate shared libraries inside the
  bundle (`Qt*.framework`, `libQt6*.so.6`, `libraw_r.*`), loaded dynamically, so a user can replace them with
  their own build of the same library and run the app against it. The bundles are folders, not signed with a
  seal that would prevent that on Linux; on macOS the user must re-sign the modified app (ad-hoc signing is
  enough for their own use).
- Corresponding source of the exact versions is at these places, which this file gives next to the binaries:
  - Qt 6.12.1: https://download.qt.io/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz
    (submodules, for example qtbase: `.../submodules/qtbase-everywhere-src-6.12.1.tar.xz`);
    git tag `v6.12.1` at https://code.qt.io/cgit/qt/qtbase.git and the other Qt repositories.
  - PySide6 and shiboken6 6.12.1: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz
    (git: https://code.qt.io/cgit/pyside/pyside-setup.git, tag `v6.12.1`).
  - LibRaw 0.22.2: https://www.libraw.org/data/LibRaw-0.22.2.tar.gz (git tag `0.22.2` at
    https://github.com/LibRaw/LibRaw); the rawpy 0.28.0 source distribution, which holds the build recipe, is on
    PyPI (`rawpy-0.28.0.tar.gz`).
  - The Linux system libraries: the Ubuntu 22.04 source packages at the versions in
    `licenses/linux-system/PACKAGES.md`.
- LibRaw option: LGPL-2.1 is taken (not CDDL-1.0). The check of the rawpy build (`rawpy.flags`) shows the GPL
  demosaic packs are not compiled in (`DEMOSAIC_PACK_GPL2` and `DEMOSAIC_PACK_GPL3` are False; RawSpeed is also
  False), so LibRaw is not under GPL terms in this build.
- Qt option: the Qt libraries are used under LGPL-3.0-only; since Fotothiki is itself under GPL-3.0-or-later,
  the GPL-3.0-only option is equally open to this combination. All Qt modules in the bundles are from the
  PySide6 "Essentials" package and offer the LGPL option. Qt Wayland client plugins in the Linux build are under
  the same option; Qt Wayland Compositor (GPL-3.0-only, no LGPL) is not in the bundle.
- To make the "same place" option dependable the project keeps copies of the source archives above for each
  release it distributes and attaches them to that release page, for as long as the release is available (and
  at least three years). A recipient can also ask for them through the project's issue tracker.

Third-party code inside Qt (taken from `qt_attribution.json` in the qtbase 6.12.1 sources; which of it is
compiled into the PySide6 wheel binaries was not verified) includes FreeType, HarfBuzz, libpng, libjpeg-turbo,
zlib, PCRE2, double-conversion, MD4C, Pixman, SQLite, TinyCBOR, and others under BSD, MIT, zlib, FTL or
public-domain terms. The PySide6 wheel does not ship their licence texts. They are published in the Qt sources
named above and at https://doc.qt.io/qt-6/licenses-used-in-qt.html.

## Added after 2.0.0: SFTP storage for the storage sync

Not part of the 2.0.0 artifacts. The storage sync talks to an SFTP server through paramiko, which the wheel
lists as a dependency and which the 2.1.0 bundles carry. Versions are those of `packaging/constraints.txt`,
which both bundles are built with; paramiko 5.1.0, cryptography 51.0.1 and invoke 3.0.3 were seen in the
2.1.0 macOS bundle's package metadata. The rest of what the 2.1.0 bundles hold was **not verified** against
the tables of the 2.0.0 bundles above; the Ubuntu system libraries of the 2.1.0 AppImage are the same packages
as listed in `licenses/linux-system/`.

| Component | Version | Licence (SPDX) | Copyright line | Licence text in `licenses/` | Upstream |
|---|---|---|---|---|---|
| paramiko | 5.1.0 | LGPL-2.1-or-later | Copyright (C) 2003-2011 Robey Pointer and contributors | `LGPL-2.1.txt` | https://github.com/paramiko/paramiko |
| cryptography (with OpenSSL and Rust crates compiled in) | 51.0.1 | Apache-2.0 OR BSD-3-Clause; OpenSSL: Apache-2.0 | Copyright (c) Individual contributors | `python/cryptography-LICENSE.txt`, `python/cryptography-LICENSE.BSD.txt`, `Apache-2.0.txt` | https://github.com/pyca/cryptography |
| bcrypt (Rust crates compiled in) | 5.1.0 | Apache-2.0 | see upstream | `Apache-2.0.txt` | https://github.com/pyca/bcrypt |
| PyNaCl (with libsodium compiled in) | 1.6.2 | Apache-2.0; libsodium: ISC | libsodium: Copyright (c) 2013-2026 Frank Denis | `Apache-2.0.txt`, `python/PyNaCl-LICENSE.libsodium.txt` | https://github.com/pyca/pynacl |
| invoke | 3.0.3 | BSD-2-Clause | Copyright (c) 2020 Jeff Forcier | `python/invoke-LICENSE.txt` | https://github.com/pyinvoke/invoke |
| cffi | 2.1.1 | MIT-0 | see upstream | `python/cffi-LICENSE.txt` | https://github.com/python-cffi/cffi |
| pycparser | 3.12 | BSD-3-Clause | Copyright (c) 2008-2027, Eli Bendersky | `python/pycparser-LICENSE.txt` | https://github.com/eliben/pycparser |

Licence check against GPL-3.0-or-later: all of these may be combined with and shipped inside a GPL-3.0-or-later
program. paramiko's source files say "either version 2.1 of the License, or (at your option) any later
version"; it is used unmodified, as plain Python files a user can replace, and its source at the exact version
is the `paramiko-5.1.0.tar.gz` on PyPI (git tag `5.1.0`).

### Native libraries and Rust crates inside the SFTP wheels

The installed Linux cryptography wheel lists OpenSSL in `sboms/sbom.json` and its Rust dependencies in
`sboms/cryptography-rust.cyclonedx.json`. The bcrypt wheel has no such list. Its rows use the 5.1.0 source
distribution's `src/_bcrypt/Cargo.lock` and the licence declarations in the matching crates, checked against
the lockfile checksums. These lists include build tools and platform-specific dependencies. Their presence
in the final binaries is **not verified**. No OpenSSL dependency was found in bcrypt's lockfile.
For a choice including Apache-2.0 the Apache option is taken. The OpenSSL licence comes from
[upstream](https://github.com/openssl/openssl/blob/openssl-4.1.1/LICENSE.txt).

| Library | Version | Where it comes from | Licence (SPDX) | Text |
|---|---|---|---|---|
| OpenSSL | 4.1.1 | cryptography wheel | Apache-2.0 | `Apache-2.0.txt` |
| libsodium | 1.0.20 (PyNaCl 1.6.2 source distribution, binary version not verified) | PyNaCl wheel | ISC | `python/PyNaCl-LICENSE.libsodium.txt` |
| bcrypt-rust | 0.1.0 | bcrypt wheel | Apache-2.0 | `Apache-2.0.txt` |
| asn1 | 0.25.1 | cryptography wheel | BSD-3-Clause | below |
| asn1_derive | 0.25.1 | cryptography wheel | BSD-3-Clause | below |
| base64 | 0.23.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| bcrypt | 0.19.3 | bcrypt wheel | MIT | below |
| bcrypt-pbkdf | 0.11.0 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| bitflags | 2.13.2 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| block-buffer | 0.12.1 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| blowfish | 0.10.0 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| byteorder | 1.5.0 | bcrypt wheel | Unlicense OR MIT | below (MIT option) |
| cc | 1.12.0 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| cfg-if | 1.0.5 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| cipher | 0.5.2 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| cmov | 0.5.4 | bcrypt wheel | Apache-2.0 OR MIT | `Apache-2.0.txt` |
| cpufeatures | 0.3.1 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| crypto-common | 0.2.2 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| cryptography-cffi | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-crypto | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-keepalive | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-key-parsing | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-openssl | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-x509 | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| cryptography-x509-verification | 0.51.1 | cryptography wheel | Apache-2.0 OR BSD-3-Clause | `Apache-2.0.txt` |
| ctutils | 0.4.2 | bcrypt wheel | Apache-2.0 OR MIT | `Apache-2.0.txt` |
| digest | 0.11.3 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| find-msvc-tools | 0.1.16 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| foreign-types | 0.3.2 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| foreign-types-shared | 0.1.1 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| getrandom | 0.4.3 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| heck | 0.5.0 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| hybrid-array | 0.4.15 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| inout | 0.2.5 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| itoa | 1.0.19 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| libc | 0.2.191 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| once_cell | 1.21.4 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| openssl | 0.10.82 | cryptography wheel | Apache-2.0 | `Apache-2.0.txt` |
| openssl-macros | 0.1.1 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| openssl-sys | 0.9.118 | cryptography wheel | MIT | below |
| pbkdf2 | 0.13.0 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pem | 4.0.0 | cryptography wheel | MIT | below |
| pkg-config | 0.3.34 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| portable-atomic | 1.15.0 | cryptography / bcrypt wheel | Apache-2.0 OR MIT | `Apache-2.0.txt` |
| proc-macro2 | 1.0.107 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pyo3 | 0.30.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pyo3-build-config | 0.30.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pyo3-ffi | 0.30.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pyo3-macros | 0.30.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| pyo3-macros-backend | 0.30.1 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| quote | 1.0.47 | cryptography / bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| r-efi | 6.0.0 | bcrypt wheel | MIT OR Apache-2.0 OR LGPL-2.1-or-later | `Apache-2.0.txt` |
| self_cell | 1.3.0 | cryptography wheel | Apache-2.0 OR GPL-2.0-only | `Apache-2.0.txt` |
| sha2 | 0.11.0 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| shlex | 2.0.1 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| subtle | 2.6.1 | bcrypt wheel | BSD-3-Clause | below |
| syn | 2.0.119 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| syn | 3.0.10 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| syn | 3.0.9 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| target-lexicon | 0.13.5 | bcrypt wheel | Apache-2.0 WITH LLVM-exception | `Apache-2.0.txt`, below |
| target-lexicon | 0.13.6 | cryptography wheel | Apache-2.0 WITH LLVM-exception | `Apache-2.0.txt`, below |
| typenum | 1.20.1 | bcrypt wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| unicode-ident | 1.0.27 | cryptography / bcrypt wheel | (MIT OR Apache-2.0) AND Unicode-3.0 | `Apache-2.0.txt`, below |
| vcpkg | 0.2.15 | cryptography wheel | MIT OR Apache-2.0 | `Apache-2.0.txt` |
| zeroize | 1.9.1 | bcrypt wheel | Apache-2.0 OR MIT | `Apache-2.0.txt` |

**asn1 0.25.1, asn1_derive 0.25.1**

```
Copyright (c) Alex Gaynor and individual contributors.
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

    1. Redistributions of source code must retain the above copyright notice,
       this list of conditions and the following disclaimer.

    2. Redistributions in binary form must reproduce the above copyright
       notice, this list of conditions and the following disclaimer in the
       documentation and/or other materials provided with the distribution.

    3. Neither the name of rust-asn1 nor the names of its contributors may be used
       to endorse or promote products derived from this software without
       specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

**bcrypt 0.19.3**

```
The MIT License (MIT)

Copyright (c) 2020 Vincent Prouillet

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

**byteorder 1.5.0**

```
The MIT License (MIT)

Copyright (c) 2015 Andrew Gallant

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

**openssl-sys 0.9.118**

```
Copyright (c) 2014 Alex Crichton

Permission is hereby granted, free of charge, to any
person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the
Software without restriction, including without
limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software
is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice
shall be included in all copies or substantial portions
of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF
ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED
TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT
SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR
IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE.
```

**pem 4.0.0**

```
The MIT License (MIT)

Copyright (c) 2016 Jonathan Creekmore

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

**subtle 2.6.1**

```
Copyright (c) 2016-2017 Isis Agora Lovecruft, Henry de Valence. All rights reserved.
Copyright (c) 2016-2024 Isis Agora Lovecruft. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

1. Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
contributors may be used to endorse or promote products derived from
this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS
IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED
TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

**target-lexicon 0.13.5, target-lexicon 0.13.6**

```
--- LLVM Exceptions to the Apache 2.0 License ----

As an exception, if, as a result of your compiling your source code, portions
of this Software are embedded into an Object form of such source code, you
may redistribute such embedded portions in such Object form without complying
with the conditions of Sections 4(a), 4(b) and 4(d) of the License.

In addition, if you combine or link compiled forms of this Software with
software that is licensed under the GPLv2 ("Combined Software") and if a
court of competent jurisdiction determines that the patent provision (Section
3), the indemnity provision (Section 9) or other Section of the License
conflicts with the conditions of the GPLv2, you may retroactively and
prospectively choose to deem waived or otherwise exclude such Section(s) of
the License, but only in their entirety and only with respect to the Combined
Software.
```

**unicode-ident 1.0.27**

```
UNICODE LICENSE V3

COPYRIGHT AND PERMISSION NOTICE

Copyright © 1991-2023 Unicode, Inc.

NOTICE TO USER: Carefully read the following legal agreement. BY
DOWNLOADING, INSTALLING, COPYING OR OTHERWISE USING DATA FILES, AND/OR
SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO BE BOUND BY, ALL OF THE
TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT
DOWNLOAD, INSTALL, COPY, DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.

Permission is hereby granted, free of charge, to any person obtaining a
copy of data files and any associated documentation (the "Data Files") or
software and any associated documentation (the "Software") to deal in the
Data Files or Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, and/or sell
copies of the Data Files or Software, and to permit persons to whom the
Data Files or Software are furnished to do so, provided that either (a)
this copyright and permission notice appear with all copies of the Data
Files or Software, or (b) this copyright and permission notice appear in
associated Documentation.

THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY
KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF
THIRD PARTY RIGHTS.

IN NO EVENT SHALL THE COPYRIGHT HOLDER OR HOLDERS INCLUDED IN THIS NOTICE
BE LIABLE FOR ANY CLAIM, OR ANY SPECIAL INDIRECT OR CONSEQUENTIAL DAMAGES,
OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION,
ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THE DATA
FILES OR SOFTWARE.

Except as contained in this notice, the name of a copyright holder shall
not be used in advertising or otherwise to promote the sale, use or other
dealings in these Data Files or Software without prior written
authorization of the copyright holder.
```

## Programs Fotothiki runs but does not ship

These are not part of any artifact, except that the Windows installer carries restic and Unison (see the next
section); they are started from the user's system if present. Nothing else in this file covers them.

- restic (backup tool) and the Hetzner Storage Box it may write to
- Unison (file synchronisation) and the SSH transport it uses
- OpenSSH (`ssh`, `sftp`, `ssh-keygen`)
- secret-tool (libsecret) for storing a password in the desktop keyring
- udisksctl (udisks2) and gio (GLib) for mounting and ejecting drives
- the operating system's file manager, Trash and keyring services

## Windows installer (from 2.4.0)

`Fotothiki-<version>-windows-x64-setup.exe` is built by `packaging/windows/build.ps1` with PyInstaller from the
Python packages pinned in `packaging/constraints.txt` (the same set as the macOS and Linux bundles, in their
Windows builds). The native libraries inside those Windows wheels have **not** been listed one by one here
yet. Next to `fotothiki.exe` it also carries two separate programs, unchanged, as their projects publish them;
Fotothiki starts them as programs of their own. The installed folder holds `THIRD-PARTY.txt` naming both.

| Program | Version | Licence | Copyright | Licence text | Source |
|---|---|---|---|---|---|
| restic (`restic.exe`) | 0.20.0 | BSD-2-Clause | Copyright (c) 2014, Alexander Neumann and the restic authors | https://github.com/restic/restic/blob/v0.20.0/LICENSE | https://github.com/restic/restic/tree/v0.20.0 |
| Unison (`unison.exe`) | 2.54.0 | GPL-3.0-or-later | Copyright Benjamin C. Pierce and the Unison authors | `unison-LICENSE.txt` in the installed folder | https://github.com/bcpierce00/unison/tree/v2.54.0 |

## Android app (2.6.0)

The APK `Fotothiki-2.6.0-android-arm64.apk` is built with Chaquopy from `mobile/app/` and carries Fotothiki's
own `core/` code, a Python runtime and the packages below. The versions are those the 2.6.0 release build
installed (read from its package metadata). The licences are those the upstream projects state; the
licence files inside the Android wheels were **not verified**, and the texts are those in `licenses/`
where the same licence is already there, otherwise "see upstream". The app shows the components and the
licence texts it carries under Storage › About and licences (`About.kt`; keep that list in step with
this table).

| Component | Version | Licence (SPDX) | Upstream |
|---|---|---|---|
| Fotothiki (`core/`, the storage sync manager, the phone's own code) | 2.6.0 | GPL-3.0-or-later | this repository |
| Chaquopy (Gradle plugin and runtime) | 17.2.0 | MIT | https://github.com/chaquo/chaquopy |
| CPython runtime and standard library (with OpenSSL and SQLite as built by Chaquopy; versions not verified) | 3.13 | PSF-2.0; OpenSSL: Apache-2.0; SQLite: public domain | https://www.python.org |
| numpy (the Android wheel from PyPI, with OpenBLAS 0.3.34, the GCC runtime library and LLVM libc++ inside) | 2.6.0 | BSD-3-Clause; OpenBLAS: BSD-3-Clause; GCC runtime library: GPL-3.0-or-later WITH GCC-exception-3.1; libc++: Apache-2.0 WITH LLVM-exception | https://numpy.org |
| Pillow (our own Android build, `mobile/app/build_pillow.py`, with upstream's ImageMath fix f1d7ae17; libjpeg-turbo 3.2.1 inside, zlib from Android) | 13.0.0+fotothiki.1 | MIT-CMU; libjpeg-turbo: IJG AND BSD-3-Clause | https://python-pillow.org |
| rawpy (our own Android build, `mobile/testbuild/wheels/build_rawpy.sh`) | 0.28.0 | MIT | https://github.com/letmaik/rawpy |
| LibRaw (inside rawpy; with zlib from the NDK and libjpeg-turbo) | the one rawpy 0.28.0 carries; libjpeg-turbo 3.2.1 | LGPL-2.1 (chosen from "LGPL-2.1 or CDDL-1.0") | https://www.libraw.org |
| `chaquopy_libffi` | 3.3 | MIT | https://github.com/libffi/libffi |
| Lensfun's formulas in `core/lensfun.py` (not the database, see "Lens profiles") | see there | LGPL-3.0-only | https://github.com/lensfun/lensfun |
| paramiko | 5.1.0 | LGPL-2.1-or-later | https://github.com/paramiko/paramiko |
| cryptography (with OpenSSL and Rust crates compiled in) | 42.0.8 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| bcrypt | 3.2.2 | Apache-2.0 | https://github.com/pyca/bcrypt |
| PyNaCl (with libsodium compiled in) | 1.5.0 | Apache-2.0; libsodium: ISC | https://github.com/pyca/pynacl |
| invoke | 3.0.4 | BSD-2-Clause | https://github.com/pyinvoke/invoke |
| cffi | 1.17.1 | MIT | https://github.com/python-cffi/cffi |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| Kotlin standard library and the Android Gradle plugin's runtime parts | not verified | Apache-2.0 | https://kotlinlang.org, https://developer.android.com |

The versions of cryptography, bcrypt, PyNaCl and cffi are older than the desktop's because they are the
newest ones Chaquopy offers for Android. Source for the LGPL parts: LibRaw's and paramiko's source archives
at these versions are attached to the release (see "Source code" above); the script that builds LibRaw for
Android is in this repository.

## Not found / not verified

- The licence texts of Qt's third-party code are not copied (see above).
