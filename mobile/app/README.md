# Fotothiki for Android

Build from the checkout with `mobile/app/build.sh`. This uses the test build's pinned Gradle,
Chaquopy and rawpy build scripts. Install Java 21, Python 3.13 with venv, CMake, make, curl, unzip,
Android SDK 36, its build tools and NDK 27.3.13750724. The SDK defaults to `~/Android/Sdk`.
The first build needs access to dependency repositories. The debug APKs are in
`mobile/app/android/app/build/outputs/apk/debug/`. The app uses the network only for the storage library it
opens (`INTERNET`, and `ACCESS_NETWORK_STATE` for **Wi-Fi only for bulk downloads**). Android 10 is the minimum
for publishing JPEGs via MediaStore without broad file access.

For an isolated test alongside an installed release, run
`mobile/app/build.sh -PsideBySide=true assembleDebug`. This makes **Fotothiki Dev**
(`org.fotothiki.dev`) in the same debug output directory. It has separate app data,
cache and logins. Set up a new connection to a test library. The normal app's saved
connection is inaccessible to this build. A shared storage library still receives any
edits you explicitly sync. The two apps also share the public Pictures/Exports destination.
Verify the APK's application ID before installing. An ordinary debug build has the
same ID as the release and a different signing key.

A signed release for phones: `mobile/app/build.sh -Pabis=arm64-v8a assembleRelease`, into
`mobile/app/android/app/build/outputs/apk/release/`. The key and its password stay outside the repository,
in `~/.android/fotothiki-release.jks` and `~/.android/fotothiki-release.env` (`FOTOTHIKI_RELEASE_ENV` names
another file). Without them the release is left unsigned. Keep a copy of both somewhere safe: an installed
app only takes updates signed with the same key.

## How the app works

The user's side is in `docs/guide/phone.md`.

Normal startup opens an existing desktop storage library. Editing starts disabled.
**Storage → Camera uploads** is an independent one-way importer. Automatic scanning is opt-in.
It does not join the old two-way sync or request a PNG for every photo.
The previous local library, credentials and pending legacy sync work stay on the phone.
Resolve any outstanding legacy work with the previous version before upgrading.

1. On an updated desktop use **Sync now** with the existing connection. Keep the originals
   on storage. Sync checks for missing thumbnails, display WebPs and RAW editing previews.
   The first pass can take time. Until it finishes, some previews may be unavailable.
2. On the phone choose **Use previous storage connection**, or enter the same library's
   connection details. Use HTTPS for S3 and WebDAV. For a new SFTP connection supply
   the trusted host fingerprint separately. Browse folders and use **Refresh** to
   retrieve changes. The catalogue uses file dates.
3. Tap a photo, swipe between photos, pinch to zoom or tap to hide the controls.
   **Original** saves a verified copy through Android's file picker. **Export** offers
   the desktop's shipped presets (`core/presets.default_presets`), crop to fill or a
   black border for exact sizes, JPEG 95 or WebP 75, and a source: the original,
   rendered with `core/export.render_photo`, or **Cached preview**, the display WebP
   already on the phone, with no network access (`phone_viewer.Session.export`).
   **Share** saves a viewing-size JPEG in Pictures/Exports and opens Android's share
   sheet. Long-press for a batch. **Folders**, **Tags** and **People** on the albums
   page read the saved catalogue (`phone_tags.Tags.groups`); People lists named,
   not hidden, faces from desktop sidecars. Nothing detects or names faces here.
4. **Offline** saves thumbnails and viewing copies outside the automatic cache.
   **Download all thumbnails** and folder downloads run in `BulkService` with the screen off
   or another app in front. Stop from the progress page or notification. Completed copies stay.
   If **Waiting for Wi-Fi** appears, connect to Wi-Fi or change **Wi-Fi only for bulk downloads**
   in **Storage**, then press **Retry**. The separate cache defaults to 25 GB. You can change
   that limit in **Storage**, and Android can also shrink the cache.
   Clearing the cache or removing an offline selection leaves the catalogue, pending
   edits, independent exports and storage library intact.
5. For this session, choose **Storage → Enable editing**. Use **Tags** on one or
   several photos. **Edit** opens a JPEG original or a smaller RAW editing PNG.
   If a RAW preview is missing, you can request the original. Hold the photo for
   the unedited view. Use Light, Auto or Crop and drag the frame to move or resize it.
   **Apply** returns to Light. **Share** in the editor uses the open adjustments
   without saving or waiting for sync. **Done** saves on the phone and attempts sync.
6. If offline, keep the app data. Enable editing again after a restart. In **Storage**
   retry tags first, then edits. A moved or changed photo may need review on the desktop.
   A conflict keeps a local pending copy. There is no automatic conflict resolution.
   Never uninstall or clear app data while changes are pending. Uninstalling removes
   private offline copies, drafts and any legacy private library.

7. **Storage → Camera uploads** (`CameraPage.kt`, `CameraUploads.kt`, `CameraJob.kt`,
   `phone_camera.py`) imports enabled folders (Camera by default) or picked files one way into
   `Mobile/dd-mm-YYYY`. Writes are create-only (`only_if_absent`); every original and
   its record are read back and checked by SHA-256. Receipts in the private viewer
   database skip known MediaStore rows and content already imported or in the library.
   Automatic scanning is a persisted `JobScheduler` job (id 1801, 15 minutes, Wi-Fi
   and charging constraints), off until the user enables it. Uploads leave local files in place.
   The separate [Phone tab](../../docs/guide/phone.md#phone-gallery) lets the user check stored
   originals and explicitly delete selected local files without removing library copies. HEIC and other formats the library doesn't read count as
   failed.

Legacy preview consumers can still request full PNG backfill. Check those registrations
and storage capacity before any large library rollout. Do not remove legacy previews
during the upgrade.

## Retained 2.1.0 code

The 2.1.0 phone-only library and its two-way storage sync are still in the source (`Library.kt`, `Place.kt`,
`Setup.kt`, `SyncScreens.kt`, `SyncSettings.kt`, `RealSync.kt`, `phone_place.py`, `phone_sync.py` and the
library half of `phone.py`). A release build never runs them: `MainActivity` opens the viewer before any of
their setup, and no screen leads there. The old library, its settings and its pending sync work stay on the
phone untouched.
`check_phone.py` still tests the library adapter, and debug builds can show the sync screens with the fake
below. Where the old library lived is weighed in `STORAGE.md`.

## Made-up sync screens (debug builds)

A debug build started with `adb shell am start -n org.fotothiki/.MainActivity --ez fake true` uses
[SyncBridge.kt](android/app/src/main/java/org/fotothiki/SyncBridge.kt)'s fake instead of the real sync, to look at
every sync screen without a storage. **Sync** then opens an index of examples, including both deletion directions
and the stopped states. **Set up…** enters the made-up flow: S3 and SFTP lead to a comparison, WebDAV to a warning
and the first upload. It accepts no login and contacts no storage; connections, progress, questions, checks,
devices and remote actions are simulations, and nothing persists. A release build ignores the switch.

## Checks
After the first build run `mobile/app/check_bridge.sh` to check exclusions, join space and the fake freeing result on the JVM.
`mobile/app/build.sh lintDebug` writes Android lint's report to
`android/app/build/reports/lint-results-debug.txt`.

Run `.venv/bin/python mobile/app/check_phone.py` from the checkout for the generated-photo adapter
test. It uses a temporary library and checks exports with and without GPS, collision handling,
sidecar compatibility, the holding folder and unchanged camera bytes. For an emulator use an
explicit emulator serial for every adb command. Do not target a connected phone.

### Image wheels

Python 3.13 uses NumPy 2.6.0 from PyPI on arm64-v8a and x86_64. Keep rawpy
built with NumPy 2 headers. The Chaquopy index alone still offers 1.26.2.
Run the build from the full repository with patch, CMake and the NDK on PATH
or configure ANDROID_HOME for the NDK. build_pillow.py verifies the source
archives and builds Pillow 13.0.0+fotothiki.1 with the same ImageMath patch
as the web image. It uses static libjpeg-turbo (with NEON on arm64-v8a) and Android zlib. Optional
FreeType and Tk extensions are omitted. The phone uses native Android text. WebP, AVIF, TIFF
compression and ImageCms were not in Chaquopy's Pillow 11 either: the phone writes WebP with
Android's own encoder. The same sources give a byte-identical wheel.
Rebuild both wheels after changing the patch. Bump the local version in the
builder, build.sh and Gradle when changing the wheel contents to avoid cache reuse.
Before release, check JPEG, PNG, RAW preview and SSH sync on a test library.

Check the native modules on a phone or emulator with `check_android_wheels.py`; its first lines say how. It
runs in **Fotothiki Dev** (`-PsideBySide=true`), which has its own data, and compares with the desktop: formats,
the RAW and JPEG pictures, thumbnails, WebP, both ImageMath edge cases and SFTP on a throwaway server. Remove
Fotothiki Dev afterwards. Keep this check out of distributed APKs.
