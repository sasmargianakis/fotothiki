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

Normal startup opens an existing desktop storage library. The viewer stays read-only
until you enable editing in **Storage**. It does not join the old two-way folder sync,
scan a phone folder for changes or register a device that needs a PNG for every photo.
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
   **Original** saves a verified copy through Android's file picker. **Export** uses
   the original to render a full-size edited JPEG. **Share** saves a viewing-size
   JPEG in Pictures/Exports and opens Android's share sheet. Long-press for a batch.
4. **Offline** saves thumbnails and viewing copies outside the automatic cache.
   Keep the default 25 GB cache budget or change it in **Storage**. Wi-Fi only
   applies to bulk offline downloads. Android can also shrink the cache.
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

Run `.venv/bin/python mobile/app/check_phone.py` from the checkout for the generated-photo adapter
test. It uses a temporary library and checks exports with and without GPS, collision handling,
sidecar compatibility, the holding folder and unchanged camera bytes. For an emulator use an
explicit emulator serial for every adb command. Do not target a connected phone.
