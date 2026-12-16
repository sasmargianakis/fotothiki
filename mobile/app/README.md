# Fotothiki for Android

Build from the checkout with `mobile/app/build.sh`. This uses the test build's pinned Gradle,
Chaquopy and rawpy build scripts. Install Java 21, Python 3.13 with venv, CMake, make, curl, unzip,
Android SDK 36, its build tools and NDK 27.3.13750724. The SDK defaults to `~/Android/Sdk`.
The first build needs access to dependency repositories. The debug APKs are in
`mobile/app/android/app/build/outputs/apk/debug/`. The app uses the network only for storage sync, which is
off until it is set up (`INTERNET`, and `ACCESS_NETWORK_STATE` for **Wi-Fi only**). Android 10 is the minimum for
publishing JPEGs via MediaStore without broad file access.

A signed release for phones: `mobile/app/build.sh -Pabis=arm64-v8a assembleRelease`, into
`mobile/app/android/app/build/outputs/apk/release/`. The key and its password stay outside the repository,
in `~/.android/fotothiki-release.jks` and `~/.android/fotothiki-release.env` (`FOTOTHIKI_RELEASE_ENV` names
another file). Without them the release is left unsigned. Keep a copy of both somewhere safe: an installed
app only takes updates signed with the same key.

## Phone only

Choose **Use this phone only**, then **Add camera photos…**. Every Android version uses Android’s
file picker (documents UI) with local files only, so copies keep their camera names: from Android 13
the system photo picker gives the app a number instead of the name. Enter a folder
inside the library, for example `Trips/Coast`, or use **Change…** for an existing folder.
A second copy gets a numbered filename. Camera files and exported photos remain outside the library.

The library is the shared folder `Pictures/Fotothiki` (mockup 24, `Place.kt`, `phone_place.py`), so it stays
when the app is removed and the gallery shows its photos. The unchanged Python code needs real paths, atomic
sidecar writes and same-volume moves there, so the app asks once for All files access (Android 11 and later:
Android's switch; Android 10: the storage permission, with `requestLegacyExternalStorage`). The owner can keep
the library inside the app instead (`files/Pictures/Photos`); then **uninstalling or clearing the app removes
the library, including edits, tags and held copies.** A library already inside the app is moved: every file is
copied into a hidden `Pictures/.Fotothiki-moving-<id>` (a new name each time, written down in the app's own
folder, with a marker inside), read back and checked, the folder is renamed into place, storage sync's settings
are pointed at it, and only then is the private copy removed, file by file: only a file found in
`Pictures/Fotothiki` with the same size and SHA-256, read again then, goes; the rest stays. A folder that cannot
be read stops the move before anything is copied. Stop, a failure or a closed app leave the private library as it
was; a cut-short staging folder loses only the files its record lists, and a folder the app did not make is never
touched. Without access the app shows a pause screen and opens
nothing; a library found in `Pictures/Fotothiki` after a reinstall is offered as it is. Settings, sync records
and the cache stay private. Moved and added photos are handed to Android's media index (hidden folders are
not). Adding a photo copies it beside its folder and renames it, because the picker's copy is on another
volume. Android app backup is disabled. The library stores original bytes for supported photos.
Android may strip location before giving the picker result to Fotothiki. JPEG export includes GPS
only when requested and available to Pillow. Other source metadata is omitted. Exports go to
`Pictures/Exports`. **Share…** shares the exported MediaStore URI with read access. The exported picture is the
desktop's own (`core/export.render_photo`: lens, Remove spots, Light, crop and straighten, effects), so an edit
made on the desktop is never undone in what the phone sends out; if that cannot be drawn, nothing is exported.
An original fetched for one use is cached only when its SHA-256 is that of the version shown.

The phone adapter serialises image work and file changes on a worker. It uses the desktop
`sidecar.save_edits` and `sidecar.save_tags`. Delete stages the photo and its sidecar together in
`held.incoming_dir`, then calls `held.seal`. Settings opens the phone holding folder.
Restore puts back the chosen photo and its settings file only (`held.restore` per file), expiry at startup uses
`held.expire`, and Empty now counts every held file and removes only the batches it listed (`held.empty`).
The only edit on the phone is Light (the sliders and Auto); Crop is not there yet.

## Storage sync

**Set up…** (on the first screen, or under **Sync**) connects the phone to the storage the computers use (S3,
SFTP or WebDAV). The phone runs the desktop's own manager (`storagesync.py`) through `phone_sync.py` on
`core/eventloop.py`; [RealSync.kt](android/app/src/main/java/org/fotothiki/RealSync.kt) carries its signals to
the screens, and the storage login is kept with a key in the Android Keystore (`Logins.kt`). The phone starts with
**Previews only**: it shows, tags and edits every photo from its preview and fetches the original for **Full size**,
export and **Keep on this phone**; **Free up space…** gives that room back. It syncs while the app is open, about a
minute after a change and every few minutes; **Wi-Fi only** holds transfers on a metered network. The user's side
is in `docs/guide/storage-sync.md` ("Add your phone").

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
