# Changelog

## 2.6.0 (2026-12-31)

White balance, sharpening and lens profiles. Update every device before you use them: 2.5.1 and older do not know these
edits, and drop or shorten them when they save such a photo.

- **White balance** on the Edit panel, for RAW and JPEG: **Temperature** and **Tint** sliders, **As shot** to put both
  back, and **Pick a neutral**, which sets them from a click on something that should be grey or white. A preset that
  shifts the white balance moves the same sliders. **Copy edit settings** and **Paste** carry it.
  The sliders go from -300 to +300, enough for warm lamps. 2.5.1 and older read a value beyond 100 as 100, so update
  every device before you use one.
  [#34](https://github.com/sasmargianakis/fotothiki/issues/34)
- **Android and web app:** the two sliders and **As shot** in the photo editor, under the Light sliders.
- **Remove preset** keeps a white balance you set yourself.
- **Reset** on the Edit panel can now also be pressed when only a preset's colours are left to take off.
- **Sharpening** on the Effects panel, for RAW and JPEG: **Sharpen**, and **Protect smooth areas**, which keeps skies,
  skin and noise from getting grainy. They sit with Denoise in the section **Detail**, which was called Noise reduction.
  **Copy edit settings** and **Paste** carry both. The phone and the web app show a sharpened photo, without sliders for
  it. 2.5.1 and older ignore the sharpening and drop it when they save the photo, so update every device before you use it.
  [#35](https://github.com/sasmargianakis/fotothiki/issues/35)
- **Use lens profile** in the section **Lens correction**, for Sony RAW files (`.ARW`): straightens lines, makes colour
  fringes weaker and brightens dark corners with the numbers the camera stored in the file, each with its own tick. It is off
  until you tick it. **Copy edit settings** and **Paste** carry the ticks; each photo uses its own numbers. The phone and
  the web app show the corrected photo, without a tick for it. 2.5.1 and older ignore the profile and drop it when
  they save the photo, so update every device before you use it.
  [#36](https://github.com/sasmargianakis/fotothiki/issues/36)
- **Lens profiles for more cameras:** when a RAW photo has no profile of its own, **Use lens profile** uses the measurements
  of the [Lensfun](https://lensfun.github.io/) database for supported lenses (Canon, Nikon, Fujifilm, Sony, Sigma, Tamron and
  others). The app never guesses: when more than one lens fits or none does, **Choose lens…** lets you pick it, and can
  remember it for that camera and lens. A part that nobody measured says so. The database comes with the app, nothing is
  downloaded. Lens data by the Lensfun contributors, CC BY-SA 3.0.
  [#37](https://github.com/sasmargianakis/fotothiki/issues/37)

## 2.5.1 (2026-12-30)

A maintenance release: newer libraries, no new features. Settings, libraries and edits stay as they are.

- **Android:** NumPy 2.6.0 (was 1.26.2, no longer supported) and Pillow 13.0.0 (was 11.0.0), built for the app with
  the upstream fix for [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
- **Web app:** Gunicorn 27.0.1 and a newer Python base image. The Pillow fix above was already in it.
- **Gallery server:** Starlette 1.11.2, Uvicorn 0.58.0 and idna 3.22.
- **Linux, macOS and Windows:** the same app as 2.5.0, built with newer build tools, so that every device
  can run the same version.

## 2.5.0 (2026-12-28)

### Desktop

- **Presets**: a new button on the right rail. Import Lightroom develop presets (`.lrtemplate` and `.xmp`)
  straight from a `.zip`, `.rar`, `.7z` or `.tar` file, a folder, or by dropping them on the panel. They are
  kept in the groups of the pack, with a search. Rest the pointer on a preset to see it on the photo; click
  to apply it. A `.rar` or `.7z` file needs an unpacker on the computer (unar, 7-Zip or unrar).
- **Apply preset…** on the right-click menu of the selected photos, and **Apply preset to folder…** on a
  folder, put one preset on many photos, with a before and after picture, progress, Cancel and Undo.
- **Export** gives back the original preset files in a zip, for Fotothiki on another computer or for
  Lightroom. **Delete** removes a preset with Undo; photos that use it keep their look.
- A preset brings what the sliders cannot do: tone curves, the colour mixer, black and white, split toning
  and a white balance shift. The looks are close to Lightroom's, not identical. Sharpening, graduated and
  radial filters, brushes, camera calibration and lens profiles are not carried over; a note under the
  preset says so.
- **Copy edit settings** and **Paste** carry a preset's look. **Reset** on the Edit panel also takes a
  preset's colours off. [#30](https://github.com/sasmargianakis/fotothiki/issues/30)
- **Panorama:** select two or more overlapping photos in the grid, right-click and choose **Merge into a
  panorama…**. A window shows the joined picture first. **Auto crop** cuts the uneven edges away. The
  panorama is saved as a new JPEG next to the first photo (`IMG_1234-Pano.jpg`) with that photo's Light and
  Effects sliders and its preset, and Fotothiki then asks whether to keep the single photos or move them to the Trash.
  Photos that do not overlap with the others are named and left out.
  [#27](https://github.com/sasmargianakis/fotothiki/issues/27)
- **Storage sync** now shows when it is checking previews, thumbnails and viewing copies or finishing
  the sync. Previously, the progress bar could stay full with the last photo's name on screen for several
  minutes. Storage now shows **Connected** as soon as Fotothiki verifies the library.
- Automatic syncs reuse recent checks for viewing copies. Over SFTP, Fotothiki checks several folders
  at once and saves progress so it can resume an interrupted check. **Sync now** still checks for and
  repairs missing viewing copies. [#29](https://github.com/sasmargianakis/fotothiki/issues/29)

### Windows

The Windows installer now has Presets and Panorama like the other systems, and two fixes already available
in the updated 2.4.0 builds for macOS and Linux.

- In **Previews only** mode, Fotothiki keeps up to 4 GB of recently used originals downloaded for viewing
  or export. It clears older cached copies first and protects files in use during the session. Viewing a
  photo preserves its modification time, which Fotothiki uses when the date taken is missing.
  [#32](https://github.com/sasmargianakis/fotothiki/issues/32)
- When you enter an S3 address starting with `http://`, the warning explains that your photos travel
  unencrypted and recommends HTTPS. [#33](https://github.com/sasmargianakis/fotothiki/issues/33)

### Android

- **Phone** in Your albums shows local photos by day, upload status and sizes, even offline.
  Choose which folders to upload. **Free up space** checks stored originals against local files
  before showing how much space you could recover. Long-press a thumbnail to select multiple files and choose **Delete from phone**. Android 11 and newer ask once per selection. Library copies stay intact. [#28](https://github.com/sasmargianakis/fotothiki/issues/28)
- **Download all thumbnails** and a folder's **Offline** download keep running when the screen turns off
  or you switch apps. You can stop the download from the notification. The download page shows the
  percentage complete, how many photos are left and when Fotothiki is waiting for Wi-Fi.
  This fix was also included in the updated 2.4.0 APK. [#31](https://github.com/sasmargianakis/fotothiki/issues/31)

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
- **Download all thumbnails** and a folder's **Offline** download keep running when the screen turns off or
  you switch apps, with a notification. Before, they stopped with "Download paused". The page now shows a
  progress bar, the photo it is on of how many, and how many are left, and says so when it is waiting for
  Wi-Fi. (In the 2.4.0 APK from 2026-12-24.)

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
