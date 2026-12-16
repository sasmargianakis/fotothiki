# Android test build of the image code (issue #12)

**Result: go with changes.** Fotothiki's own image code (`src/fotothiki/core/`) runs unchanged on Android, RAW
files included, and gives the desktop's picture. The phone app should be built with **Chaquopy** (Python inside
a native Android app). Measured in the Android emulator on a desktop computer and on a real phone (a recent
high-end model, 8 cores, Android 17), where the ARM build runs and gives the desktop's picture.

The test app and how to build it: `mobile/testbuild/` (one command: `mobile/testbuild/build.sh`).

## What was built

- **rawpy and LibRaw for Android.** No package index has a rawpy for Android and Python 3.13 (Chaquopy's own is
  rawpy 0.16 for Python 3.8; Flet's has none). `mobile/testbuild/wheels/build_rawpy.sh` cross-builds the same
  versions the desktop uses, rawpy 0.28.0 with LibRaw 0.22.2, for phones (arm64-v8a) and the emulator (x86_64). It includes
  the codecs for compressed DNG files (zlib and libjpeg-turbo) and OpenMP, as on the Linux desktop. It is compiled
without "fused multiply-add" (see "Is the picture the same?"), so the phone's RAW pictures match the desktop's. Left out,
  because nothing in `core/` uses them: colour profiles (LCMS) and RED cinema files (Jasper). Every download is
  pinned by version and checksum. It takes about 20 seconds per ABI on an ordinary desktop. It is compiled
  against NumPy 2 headers, as rawpy's own build is, so it runs with NumPy 1.26 and 2.x alike (both tested).
- **A test app** (`mobile/testbuild/android/`): Chaquopy 17.2, Python 3.13.16, NumPy 1.26.2, Pillow 11.0,
  rawpy 0.28.0, paramiko and asyncssh. A plain Android screen shows the photo with an Exposure and a Shadows
  slider; the image work is the desktop's `core/` code, packed into the app as it is (only
  `fotothiki/__init__.py` and `fotothiki/core/`).
- **The test** (`fotobench.py`, the same file on the phone and on the desktop): a 24-megapixel Sony RAW file and
  a JPEG through `core.decode.load_source` and `core.develop.render_full` with all six Light sliders moved, and
  a preview-sized picture (2000 px on the long side, linear 16-bit, what #16 edits without the original). Every
  output is saved and compared with the desktop's pixel by pixel (`compare.py`).
- **Storage checks** (`devicechecks.py`): HTTPS, SFTP, file fingerprints and a safe place for a login.

No change to `src/fotothiki/` was needed.

## Is the picture the same?

The same RAW file and slider values on the desktop (NumPy 2.5, Python 3.13) and in the Android app, in the
emulator and on the phone alike:

| Output | Largest difference | Values that differ |
|---|---|---|
| RAW developed to linear 16-bit, full size and half size | **0** (identical) | none |
| RAW with the six sliders, full size and half size (8-bit) | 1 step out of 255 | about 5 in a million |
| JPEG with the six sliders | 1 step out of 255 | about 5 in a million |
| Preview with the six sliders, screen size and 2000 px | 1 step out of 255 | about 4 to 6 in a million |

LibRaw's development is bit for bit the same. The one-step differences are rounding on values that sit exactly
between two steps: Android's maths library rounds the last digit of a few results differently. (NumPy is not the
cause: the desktop gives the same pixels with NumPy 1.26 and 2.5, and so does the app.) They cannot be seen.
**RAW files look the same on the phone as on the computer.** The fallback the issue names (the phone's own RAW
decoder, which would make RAW files look different) is not needed, so it was not measured.

**One thing the phone found that the emulator could not.** The first phone build differed on 294 scattered pixels
of the 24 million at full size, some by a lot (up to 4929 of 65535 in linear values, 28 of 255 in the finished
picture). Phone processors can do "a × b + c" in one step with one rounding instead of two, and the compiler
uses that by default; the desktop and the emulator do not. Where LibRaw's full-size demosaic weighs two nearly
equal directions, that last-digit difference tipped the choice. Building LibRaw with that turned off
(`-ffp-contract=off` in `build_rawpy.sh`) made the phone's RAW output identical to the desktop's, full and half
size. Any other native library built for the phone later should be built the same way.

## Toolkits

Both candidates were built and run in the emulator with the project's own code. The figures are the emulator's.

| | Chaquopy (chosen) | Flet |
|---|---|---|
| What it is | Python inside a native Android app | Python apps with a Flutter screen, screens written in Python |
| Python | 3.13.16 (3.10 to 3.15 offered) | 3.13.18 (3.12 and 3.14 offered) |
| NumPy / Pillow for Android | 1.26.2 / 11.0, ready-made | 2.5.4 / 13.0, ready-made |
| rawpy | our build installs as an ordinary package; tested | our build can be added the same way (tested with a stand-in package, not with rawpy itself) |
| Same pixels as the desktop | yes (at most 1 step in a few values per million) | yes (the same) |
| App size, phones only | **40 MB** (with rawpy and both SFTP libraries) | **74 MB** (NumPy, Pillow and secure storage only) |
| Build, after the first | **14 s** | 2 min |
| First build, downloads included | about 2 min | about 17 min; Flutter and Gradle take 7.6 GB |
| One slider move on screen (1080 × 720) | **53 to 60 ms** to the picture | about 84 ms until the picture is handed to Flutter (JPEG); the painting after that could not be timed |
| Preview open | 255 ms | 202 ms |
| Storage login | Android Keystore, called from Python (tested) | `flet-secure-storage`, Keystore-based (tested) |
| Phone features: share sheet (#17), phone camera photos (#18), sync in the background (#8) | everything Android offers, directly | what Flet's plugins offer; anything else needs our own Flutter code in Dart (not checked plugin by plugin) |
| 16 KB memory pages (see below) | one library needs fixing | ready |

**Why Chaquopy.** The app is about half the size, builds in seconds, gets a new picture to the screen faster, and
reaches every part of Android directly: the share sheet, the phone's own photos, the Keystore, and running a
sync in the background, which a sync app needs. With Flet each of these depends on a Flet plugin existing for it,
or on writing it ourselves in Dart, a third language. The price of Chaquopy is that the phone's screens are
written in Kotlin rather than Python. The image and sync work stays in `core/`, in Python, shared with the desktop;
the Kotlin part is the screens only. Flet's advantages, screens in Python and newer NumPy and Pillow, do not
outweigh that: the screens are the smaller part of the work, and the pixels already match.

NumPy 2.5 from Flet's package index also runs inside the Chaquopy app (tried): the pixels are the same as with
NumPy 1.26, so the one-step differences come from Android's maths library, not from NumPy. Mixing the two package
indexes also pulled in a `cryptography` build that broke SFTP, so the test app keeps Chaquopy's own packages.

BeeWare (Briefcase) uses Chaquopy underneath for Android, so it would run the same Python packages; it adds its
own widget toolkit (Toga), which has less to offer for a photo editor's gestures and image views than Android's
own. Qt for Python's Android build was not tried: it needs PySide6 built for Android from source, and none of
the image work needs Qt.

**Python version.** The project needs 3.13, and Chaquopy ships 3.13 with NumPy and Pillow ready for it, so this
is not a problem. For the record: nothing in `core/` actually needs 3.13. Every `core/` module compiles and
imports on Python 3.12, and the image test on 3.12 gives exactly the desktop's pixels. Running on 3.12 would mean
only lowering `requires-python` for the phone build, no code changes. Chaquopy has no NumPy or Pillow for 3.14
yet; moving to 3.14 there would mean building them ourselves, as was done for rawpy.

## Measurements

The emulator runs on the desktop's processor with 4 cores. The phone is a recent high-end model; a mid-range
phone will be slower. Phone figures are the range over two runs. Times in
milliseconds.

| Step | Desktop | Emulator | Phone |
|---|---|---|---|
| App start: Python, then `core/`, NumPy, Pillow, rawpy imported | | 310 + 230 (1350 + 560 on the first start after installing) | 170 to 240 + 140 to 190 |
| **Preview** (2000 px, 16 MB): load | 9 | 28 | 9 to 11 (55 to 64 compressed) |
| Preview: fit to the screen and analyse (local brightness map) | 72 | 184 | 136 to 171 |
| Preview: first render | 15 | 44 | 46 to 57 |
| **Preview: time to open, all together** | **96** | **255** | **191 to 240** |
| **One slider move, screen size (1080 × 720)** | **12** | **40 to 44** (53 to 60 with the Android picture update) | **44 to 48** (54 to 56 with the Android picture update) |
| One slider move at the preview's 2000 px | 67 | 81 | 145 to 162 |
| RAW, 24 MP: open full size | 480 | 720 to 1450 | 731 to 754 |
| RAW: the six sliders on the full size | 774 | 1660 to 2630 | 2700 to 2800 |
| RAW: open half size (as the desktop's edited thumbnails) | 156 | 190 to 300 | 151 to 163 |
| JPEG, 24 MP: open | 287 | 650 to 760 | 958 to 996 |
| Memory: preview editing, whole app | 227 MB | 387 MB | 387 to 418 MB |
| Memory: after a full-size RAW file | 682 MB | 841 MB | 774 to 805 MB |
| SHA-256 of a 25 MB file | | 83 | 88 to 104 |
| BLAKE2b of a 25 MB file | | 24 | 24 to 26 |

On the phone a slider move reaches the screen in about 55 ms, under the 100 ms at which a delay starts to be
noticed, so editing a preview feels immediate. Full-size work (2.7 to 2.8 s for a 24 MP RAW with the sliders) is
for export and saving, not for live editing, as on the desktop.

Size: the phone-only release APK is 40 MB, including both SFTP libraries (only one will be needed). Installed,
the app takes about 54 MB plus 51 MB of unpacked Python files.

## Storage libraries

| Check | Emulator and phone |
|---|---|
| Standard-library HTTPS request (`urllib`, as an S3 or WebDAV client makes), certificates checked | works (OpenSSL 3.5, Chaquopy's own certificate list) |
| The same to a server with a self-signed certificate | refused, as it should be |
| SFTP with **paramiko 5.1** (needs the compiled `cryptography`, `bcrypt`, `PyNaCl`): host key checked, 4 MB written to a temporary name, renamed, read back, compared, removed | works |
| SFTP with **asyncssh 2.23** (needs the compiled `cryptography`), the same steps | works |
| SHA-256 and BLAKE2b | work; BLAKE2b is about 3.5 times faster |

Chaquopy has ready-made Android builds of `cryptography` 42, `bcrypt`, `PyNaCl` and `cffi` for Python 3.13, so
SFTP is not the problem it was feared to be. Both libraries work; the sync design can pick either. The SFTP
server was a throwaway container on the desktop, reached from the device through adb, never a real storage.
Over that cable link the phone wrote 4 MB in 260 ms and read it back in 400 ms with paramiko; these say only that
it works, not how fast a real network is.

## Keeping a storage login on the phone

`core/secrets.py` knows the macOS Keychain, the Linux Secret Service and a private file. On Android the safe
place is the **Android Keystore**: an encryption key that is made inside the phone's secure hardware and can
never be read out, used to encrypt the login, with only the encrypted bytes stored in the app's private folder.
The test did exactly that from Python, through Chaquopy's access to Android's own classes: key made, login
encrypted, decrypted, compared. In the emulator the key is kept in software; **on the phone it is kept in the
secure hardware** (the processor's protected area, which Android reports as "trusted environment"). `core/secrets.py` needs a fourth backend, "android", behind its
existing functions: a few dozen lines. (Android's former EncryptedSharedPreferences library is deprecated, so the
Keystore is used directly.)

## What does not work, and the changes the phone app needs

1. **rawpy has to be built by us** (`build_rawpy.sh`). It is a small, repeatable script, but every rawpy or
   LibRaw update means running it again, and the wheels have to be kept with the release build.
2. **NumPy on the phone is 1.26**, the newest Chaquopy builds; the desktop has 2.x. `core/` works with both
   (it asks for 1.26 or newer) and the pixels match, but new `core/` code must not use NumPy 2-only functions,
   or the phone build has to get a NumPy 2 of its own. Running this test app on the emulator before each phone
   release catches it (NumPy 1.26 has no build for Python 3.13 on the desktop, so the desktop tests cannot).
3. **16 KB memory pages.** Newer Android phones may use 16 KB memory pages, and Google Play requires apps for
   Android 15 and later to support them. The libraries built here are ready for it, and so are Chaquopy's
   Python, NumPy and OpenBLAS for phones. One is not: the FreeType library that comes with Chaquopy's Pillow.
   `core/` never draws text, so it would never be loaded, but the release (#20) has to rebuild or leave out that
   file to pass Google Play's check. (Flet's libraries are all ready.)
4. **The app is a native Android app with Python inside**, not one Python program: the screens are written in
   Kotlin or Java, and they call `core/` for the image work. The desktop's Qt screens are not reused (they never
   could have been on a phone).
5. The phone gets a preview to edit as linear 16-bit data: 16 MB as a plain NumPy file for 2000 × 1336 pixels,
   15 MB compressed (the compression saves little on this kind of data and costs 60 to 100 ms to unpack). This
   is the size the sync design should plan for per photo kept as a preview.

## What a preview is (#23), measured 2026-12-13

A preview is what a phone keeps of a photo it does not keep in full ("Previews only"), and what it edits. The edit
made on it has to look like the same edit on the desktop. Measured with `mobile/testbuild/preview_formats.py` on the
test material below: the same sliders on the stored preview and on the exact linear 16-bit one (which the table
above puts within 1 step of the desktop), at screen size and at the preview's 2000 px.

| Stored preview, 24 MP photo at 2000 px | Size | Screen size: largest difference | At 2000 px |
|---|---|---|---|
| Exact linear 16-bit (what #12 used) | 15 to 16 MB | 0 | 0 |
| **Gamma 3 curve, 8-bit PNG, lossless** (RAW and JPEG alike) | **4.8 to 5.2 MB** | **1 step** | **2 steps** (on 0.5 % of values) |
| Same pixels as lossless WebP (Android can read it; the phone's Pillow cannot) | 4.0 to 4.1 MB | 1 | 2 |
| sRGB JPEG, quality 98, no colour subsampling | 2.6 to 2.8 MB | 4 to 7 | 14 to 22 |
| sRGB JPEG, quality 95 (the design's "smaller JPEG") | 1.2 to 1.4 MB | 24 to 36 | 52 to 60 |
| sRGB JPEG, quality 90 | 1.0 MB | 41 | 67 to 75 |

Differences are in steps of 255 on any colour value, for the worst of three edits (the six sliders; Exposure +2
with Shadows +100; Exposure −2 with Highlights −100). With the gamma 3 curve no value is more than 2 steps off
anywhere; with a JPEG a fifth to half of all values are more than 2 steps off once the photo is edited, because
the sliders bring out what the compression changed. The curve is undone before editing (`x ** 3`), so the editor
reads ordinary linear 16-bit data and `core/develop.py` needs no change. Encoding takes about half a second on the
desktop; reading it back takes 35 to 50 ms.

So "the same" can be had without the original, at about 5 MB per photo instead of 16 MB, for RAW and JPEG
originals alike. A smaller JPEG would save 3.5 MB a photo but does not look the same once edited. The owner chose
the gamma 3 curve in a lossless PNG on 2026-12-13.

## Not verified yet

- **A mid-range or older phone.** Only one phone was tested, a recent high-end one. The test is one command
  (`mobile/testbuild/run_on_device.sh <samples>`) for any other phone.
- **A phone with 16 KB memory pages.** The tested phone uses 4 KB pages; see point 3 above.
- The emulator was not run again after the "fused multiply-add" change. That change does not affect the
  emulator's processor type (it had matched the desktop before), and the phone run covers the build that ships.
- The app's behaviour when Android stops it in the background, and with very large files (the 300-megapixel
  panoramas of phase 19 would need the reduced-size path on a phone, as on the desktop, and more memory than many
  phones give an app). Only a 24-megapixel file was tested.
- rawpy inside the Flet app (Flet was not chosen; adding it is the same kind of step as for Chaquopy).
- iPhone (#22): not part of this test. Chaquopy is Android only; the image code would need another route there.

## Test material

The RAW sample is "Sony - ILCE-7M3 - 14bit 14bit compressed (3:2).ARW" from raw.pixls.us, published there under
CC0 (public domain), SHA-256 `250784580ea527442c09004417bb0eead484f2bf3ee8f9121a776ac65bb50d0f`. It is kept
outside the repository. The JPEG and the preview are made from it by `compare.py prepare`.
