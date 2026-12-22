# Changelog

## 2.4.0 (2026-12-22)

### Windows

- **Fotothiki for Windows** (Windows 10 and 11, 64-bit): an installer that needs no administrator rights,
  with everything the Linux and macOS apps have, including storage sync, Backup, and Sync between computers
  and to a drive. restic and Unison come with the installer. The installer is not signed, so Windows shows
  "Windows protected your PC" the first time: choose "More info", then "Run anyway".
- Files on the storage whose names Windows cannot hold (a `:` or `?`, a name that ends in a dot, two names
  that differ only in capital letters) stay on the storage untouched. The sync says how many.
- A sync between computers is started from the Windows computer; another computer cannot start one towards it.

### Desktop

- A computer that keeps previews only no longer fills its disk with the originals it brings from the storage
  to show or export a photo. It keeps the most recently used 4 GB of them in the cache and removes older ones.
- The warning under an S3 address that starts with `http://` now says what is exposed: your photos, not the login.

### Android

- **Camera uploads** keep running when the screen turns off. Before, a manual upload stopped after one or
  two photos with "Waiting for a connection".
- **Camera uploads** you start yourself now show the file they are on, its speed and the time left. **Stop**
  answers at once and says that the current file is finished first.

## 2.3.0 (2026-12-18)

### Android

- **Tags and People**: two new tabs beside Folders list the library's tags and the people named on a
  computer. Tap one to see its photos from every folder. Both work offline.
- **Export sizes**: the desktop's social media sizes, crop to fill or a border, JPEG or WebP, for one photo
  or a selection. Cached previews can be exported without a connection.
- **Camera uploads**: send photos from the phone's camera folder to the library, one way. Start a scan
  yourself, choose photos, or turn on the automatic scan (off by default, with Wi-Fi only on). Nothing is
  ever deleted from the phone.
- The app shows its version at the bottom of Storage & cache and of Connect to storage.

### Desktop

- Storage sync makes and sends the copies for phones several photos at a time, which shortens the first
  upload of a large library. **Copies for the phone** in the Storage sync settings switches between Quickly
  and Gently.
- Share can hand a new gallery to your own web app, when you run one. Photos must already be on the storage.

### Web app (optional)

- A private web app that you host yourself: browse folders, tags and people in any browser, edit Light and
  Crop, export, and publish or revoke shared galleries. It reads the same storage as the other devices and
  never changes or deletes originals. See `web-app/OPERATIONS.md`.

## 2.2.0 (2026-12-17)

> **Before upgrading Android from 2.1.0** — The new app requires connected storage.
> It cannot open your old phone-only library or upload pending changes from it.
> Stay on 2.1.0 until you have finished syncing and verified a backup of local photos and edits.
> An update leaves local files in place. Uninstalling or clearing app data deletes private copies.

### Browse a large library on Android

- Browse the folders on your storage without downloading the whole library. Thumbnails load
  as you scroll. Open a photo to see a WebP copy up to 2048 pixels on the long side.
- Swipe between photos, pinch to zoom and long-press to share, export or save a selection offline.
- Set a cache limit in Storage (25 GB by default). Albums saved offline use separate space.
  Clearing temporary files or removing offline copies leaves the catalogue and originals intact.

### Edit and share

- Each session starts read-only. Enable editing in Storage to sync tags and photo adjustments.
- Adjust Light with six sliders or Auto. Hold to see the original, straighten, rotate or crop
  using the same social media shapes as on desktop. Share the result before saving.
- Editing a JPEG fetches the original. RAW editing uses a smaller PNG when available.
  Full-size export uses the original. Interrupted saves stay on the phone for retry in Storage.

### Upgrading

- Update a desktop with the originals and choose **Sync now** to prepare missing viewing copies.
  Originals stay on storage. Older clients that request editing previews for every photo can
  still trigger those uploads. Existing previews are preserved.

## 2.1.0 (2026-12-16)

Storage sync and the first Android app.

### Storage sync

- **A new way to keep a library the same on several devices**, through a storage you choose: S3, WebDAV or
  SFTP. Each device sends its changes there and picks up the others'. The devices need not be on at the
  same time, and there is no account. It is off until you turn it on on the Sync page; until then no storage
  is contacted. Guide: `docs/guide/storage-sync.md`.
- Set-up tests the connection before anything is sent. A computer that joins sees a summary of what will
  happen and starts it itself. The first upload can be paused and carries on where it stopped; the storage
  card shows its progress, also of large files, with the size, the number of files and the time left.
- Sync runs by itself a minute after changes stop, when the app opens and every few minutes, or only on
  **Sync now** if you prefer.
- Edits made to the same photo on two devices are combined part by part. When that is not possible the app
  asks, one question at a time, and shows both versions. A photo moved on one device, even more than once,
  is moved on the others too, and edits made meanwhile elsewhere go with it.
- **Big deletions ask first.** When more photos than a limit (50 by default) are gone from a device, or the
  edits and tags of that many photos are gone while the photos are still there, the sync asks before it
  passes that on to the other devices. Missing edits and tags can be brought back from there. The rest of
  the sync carries on meanwhile.
- What a sync deletes or replaces is kept for 30 days, in a holding folder on the device and on the storage,
  with Restore and Empty now.
- **What this computer keeps:** everything, chosen folders, or previews only. A photo kept as a preview can be
  viewed, edited and tagged; its original is fetched for full size, export and sharing.
- **Check the storage** compares the storage with its records.
- A photo that is on the storage only cannot be moved, renamed or deleted; a sentence says where to change
  what the computer keeps.
- SFTP set-up shows the server's key fingerprint before a password is sent and can make the library's folder
  when only that one is missing. A plain `http://` storage needs a ticked box under the warning.

### Android app

- **Fotothiki for Android** (Android 10 and newer, 64-bit ARM), as an APK on the release page. It uses the
  same code as the desktop for RAW and JPEG, the Light sliders and Auto, so a photo looks the same on both.
- Add photos from the camera, folders, tags, export and share, and Delete with a 30-day holding folder.
- The library is `Pictures/Fotothiki`, so other gallery apps see it and it stays when the app is removed.
  This needs Android's "All files access". It can live inside the app instead.
- Storage sync with the same storages as the desktop (S3 and SFTP were tested), **Previews only** by default,
  **Keep on this phone** for a photo or a folder, **Free up space**, and Wi-Fi only. The storage login is kept
  in the Android Keystore.

### Safety fixes

- **Moves, imports and duplicate clean-up** check the drive and the file again just before acting, keep an
  original and its edits together, and do not overwrite a file that appeared or changed meanwhile.
- **The Sync between computers** does not overwrite a change made on a computer while a sync was running.
  Storage sync does the same on the device and on the storage (local folders, S3 and SFTP).
- **Export** does not replace a file it did not make: the new file gets a number.
- **Gallery server:** a gallery's edition is checked again just before it is published or expired.

### Other changes

- Export and Share bring the originals they need from the storage first.
- Edited photos show their edits in the phone's grid, drawn by the same code as the desktop's thumbnails.
- The phone app lists the open-source software it carries, with the licence texts, under Settings › About and
  licences. In the desktop's Help, Guru-host is a link.
- A step-by-step user guide with screenshots, in `docs/guide/`.
- The SFTP storage uses Paramiko, a new dependency for pip installs.

## 2.0.0 (2026-12-11)

First public release.

### Licence and documentation

- Released under the GNU General Public License, version 3 or later. Third-party notices are in
  `THIRD-PARTY-NOTICES.md` and `licenses/`.
- New documentation: install, data and privacy, backup and sync, contributing and security.

### Safety fixes

- **Moving a folder to another drive** uses its own staging folder, reports errors found while reading,
  keeps symbolic links, and removes from the source only the files that were copied and are unchanged.
- **Card import** compares a file with the same name and size by content, keeps a content fingerprint in the
  import ledger, and refuses a destination that appeared during the copy.
- **Moving photos** moves a photo and its edits together or not at all. What could not be reunited is
  reported, and Undo matches what really moved.
- **Gallery upload keys** are saved per server address. The key that was checked is the one saved, and a
  redirect to another address is refused, so a key is never sent to a different host.
- **SSH:** the first time a server or computer is used, its key fingerprint is shown ("Is this your
  server?", "Is this your other computer?") and must be confirmed before a password is sent. A changed key
  stops the connection and shows both fingerprints.
- **Gallery server:** deleting or expiring a gallery keeps a record until its files are really gone and
  retries on every sweep and after a restart. The server uses `PUBLIC_BASE_URL` for the links it makes and
  trusts proxy headers only from the addresses in `TRUSTED_PROXY_IPS`.

### Other changes

- The face models are no longer in the wheel. pip installs fetch them once with `fotothiki --fetch-models`
  (38 MB, checked against a SHA-256 value); the AppImage and the macOS app carry them.
- Build tools are pinned: Python packages for the app bundles in `packaging/constraints.txt`, and the
  AppImage tools by release and checksum.
- Python 3.13 and 3.14 are supported. The macOS build is for Apple Silicon and is not signed.
