# Android app

[User guide](README.md) › Android app

The Android app opens the library your computers keep in step with [Storage sync](storage-sync.md). It
reads the list of folders and photos from the storage and loads pictures as you scroll, so a phone with
little free space can browse a large library by folder, tag or person. Editing starts off. Turn on editing
when you want to add tags or change Light and Crop.

The phone can't delete, move or rename library photos. It adds photos to the library only with
[Camera uploads](#camera-uploads). The [Phone tab](#phone-gallery) shows local files separately.
**Delete from phone** removes local files only. Videos do not appear in the library photo grid.

## Before you start

- **Storage sync is set up on a computer.** The phone opens an existing library. It can't create one.
- **A computer with the originals runs Fotothiki 2.2.0 or newer.** As it syncs, it makes the copies the
  phone shows: a thumbnail, 500 pixels on the long side, and a viewing copy in WebP format, up to 2048
  pixels on the long side, with the photo's edits. For RAW files it also makes an editing preview, a
  PNG 2000 pixels on the long side. Only a computer that keeps a photo's original can make these
  copies. The Sync page shows **Syncing · previews** while it works. The first pass over a large
  library can take a while. **Sync now** also checks for copies that are missing.
- **The storage has room for these copies.** A viewing copy is usually a few hundred kilobytes. A RAW
  editing preview is about 5 MB.
- **An S3 or WebDAV storage uses HTTPS.** **An SFTP server accepts a password** for the user.

Until a photo's copies are on the storage, the phone shows **Unavailable** in the grid or **Preview
unavailable** in the photo.

## Connect

Install the app ([how](../install.md#android)) and open it.

- **Use previous storage connection** opens the library that Fotothiki 2.1.0 synced with on this phone,
  using the saved login.
- Otherwise choose **S3**, **SFTP** or **WebDAV** and enter the same storage as on your computers:
  - **S3**: Endpoint (`https://…`), Bucket, Region, Library folder, Access key and Secret key.
  - **SFTP**: Host, Port, Trusted server fingerprint, Library folder, User and Password.
  - **WebDAV**: Library URL (`https://…`), User and Password.

Press **Open library**. The phone reads the library's catalogue. It doesn't download photos at this
stage. The login is kept encrypted with a key in the Android Keystore, and the next time the app opens
straight to your albums.

**The SFTP fingerprint** is the server's key in the form `SHA256:…`. The phone checks it before it sends
the password and doesn't install an SSH key. Your provider may list it. On a computer you trust you can
also run `ssh-keyscan -p <port> <host> | ssh-keygen -lf -` and use the ED25519 line if there is one.

The phone stays with the first library it opens. **Storage connection** (in **Storage**) changes the
address or login of that library. A different library is refused.

| Connect to storage | Your albums |
|---|---|
| ![The SFTP fields of Connect to storage](../images/guide/phone-setup.jpg) | ![Your albums with the Folders, Tags, People and Phone tabs](../images/guide/phone-library.jpg) |

## Browse

**Your albums** has four tabs: **Folders**, **Tags**, **People** and [**Phone**](#phone-gallery).

**Folders** lists the top folders of the library with the number of photos in each, subfolders
included. Tap a folder to open it. Subfolders come first, then the photos in a grid. Back goes up one
folder.

- **Search this folder** filters the open folder by name.
- The sort button switches between **Name ↑** and **Date ↓**. Date uses the files' dates, newest
  first. A folder sorts by its newest photo.
- Pinch the grid for bigger or smaller thumbnails, from 2 to 7 in a row.
- Thumbnails load for what is on screen and the next two rows.
- **Refresh** gets changes from the storage. Without a connection the app shows **Offline · saved
  catalogue** and the folders as they were last read.
- A photo marked **Conflict** has different versions on two devices. Resolve it on a computer.

### Tags and People

**Tags** lists every tag in the library with its number of photos. Tags you added on the phone are
included, even while they are still waiting to be sent. **People** lists the people named on your
computers.

Tap a tag or a person to see their photos from every folder in one grid. **Search tags** and **Search
people** filter the lists by name. In a tag's or a person's photos, **Search photos** filters them by file
name, and the sort button works as in a folder. Tap a photo to open it, or long-press to select several,
as in a folder. Back returns to the list.

People shows the names you gave or confirmed on a computer. Probable matches still to check there, and
faces you hid, aren't listed. Faces are found and named only on a computer: see [People](people.md).

Both lists come from the saved catalogue, so they work offline. **Refresh** picks up new tags and names
after your computers have synced.

| Tags | Photos tagged *favourite*, from three folders |
|---|---|
| ![The Tags tab: each tag with its number of photos](../images/guide/phone-tags.jpg) | ![The photos with the tag favourite, from several folders](../images/guide/phone-tag.jpg) |

| People | A person's photos |
|---|---|
| ![The People tab: the names from the computers](../images/guide/phone-people.jpg) | ![The photos of one person](../images/guide/phone-person.jpg) |

## View a photo

Tap a photo. The thumbnail shows at once, then the viewing copy. Swipe left or right for the next or
previous photo; the photos next to it load ahead. Pinch to zoom up to 8 times, or double-tap. Drag a
zoomed photo to look around. Tap once to hide or show the buttons.

The buttons are **Original**, **Share**, **Export** and **Offline**. With editing on there are also
**Edit** and **Tags**.

| An album | A photo |
|---|---|
| ![An album's photos in a grid](../images/guide/phone-album.jpg) | ![A photo with Original, Share, Export and Offline](../images/guide/phone-photo.jpg) |

## Share, export and save the original

- **Share** saves JPEG copies at viewing size to `Pictures/Exports` and opens Android's share menu.
- **Export** saves edited copies at the size you choose to `Pictures/Exports`. See below.
- **Original** downloads the original file unchanged. Android then asks where to save it.

Shared and exported copies include the photo's edits. They carry no metadata: no location, camera data or
date. They are independent copies: clearing the cache or removing offline copies leaves them alone.

**To act on several photos**, long-press one to select it, then tap more. The bar at the bottom offers
**Share**, **Export** and **Offline**, and **Tags** with editing on. **×** with the number selected
clears the selection. A batch shows its progress and can stop after the current photo. Copies that were
finished are kept if something fails.

### Export

**Export** opens a page with four choices. Press **Export** at the bottom of it to save the copies.

- **Size**: **Full size**, or one of the export sizes a computer offers: Facebook Feed photo (2048 pixels
  on the long side), Facebook Story, Instagram Square, Portrait, Landscape and Story or reel, and TikTok
  Vertical (exact sizes, such as 1080 × 1350 for Instagram Portrait). Sizes you added to the presets file
  on a computer aren't on the phone.
- **Fit** appears for an exact size. When the photo's shape is different, **Crop to fill** cuts the photo
  to the size's shape, from the middle, and **Black border** keeps the whole photo and fills the rest with
  black.
- **Format**: **JPEG** (quality 95) or **WebP** (quality 75).
- **Source**:
  - **Original** downloads the originals that aren't on the phone and draws each photo at full quality
    with the same code as an export on a computer, so edits made there, such as Effects, Remove and lens
    correction, are in it.
  - **Cached preview** uses only the viewing copies already on the phone, of photos you have looked at or
    kept offline, and needs no connection. A viewing copy is at most 2048 pixels on the long side, so
    **Full size** becomes **Preview size**, and a bigger size is enlarged from it, not sharper. If a photo's
    viewing copy isn't on the phone, the export stops at that photo without downloading anything. The
    copies already made are kept.

| Export | Export size |
|---|---|
| ![Export: Instagram Portrait with a black border, WebP, from cached previews](../images/guide/phone-export.jpg) | ![The export sizes](../images/guide/phone-export-size.jpg) |

## Phone gallery

In **Your albums**, tap **Phone** to see local files by day. Photos stay visible even when uploads
are off for their folder. Videos appear if **Include videos** is on. Tap a thumbnail for its folder,
status and time, or to open or share the local file.

- **All** includes files with a previous upload or duplicate record (≈). A record alone does not
  prove the original is still there.
- **Not uploaded** shows waiting (•), failed (!) and excluded (–) files. Tap a failure for details.
- **Verified** shows saved matches (✓), including while offline. A past check can go out of date.
- **Folders** controls manual scans and automatic uploads. Camera is enabled by default, including
  its subfolders. Turn on Screenshots, Downloads or other folders individually.
- **Upload missing** scans all enabled folders, regardless of the visible filter. Identical contents
  count as duplicates even when names differ. Previously imported files stay skipped if you later
  remove the library copy.

| Phone | Photo details | Upload folders |
|---|---|---|
| ![Local photos by day with status counts, filters and upload controls](../images/guide/phone-guide-gallery.jpg) | ![Actions for one local file, including Open and Share](../images/guide/phone-guide-detail.jpg) | ![Camera enabled and Screenshots excluded from uploads](../images/guide/phone-guide-folders.jpg) |

### Review space before removing local copies

Choose **Free up space**, then 7, 30 or 90 days or a custom date. This checks all visible folders,
including those with uploads off. Reading originals back over the network can use a lot of data.
The check compares each local original with the stored file using SHA-256. It never uploads or deletes.

Tap **Review checked photos**. Only files matched during this check count towards the estimated
space. Interrupted, missing and different copies do not count. Check again if storage has changed.
The screenshots below use sample photos and example check results.

| Choose an age | Check originals | Review matches |
|---|---|---|
| ![Free up space offers three age ranges and a custom date](../images/guide/phone-guide-ages.jpg) | ![Confirmation shows the file count and estimated data use](../images/guide/phone-guide-check.jpg) | ![Two examples matched during this check](../images/guide/phone-guide-review.jpg) |

### Delete from phone

**Deletion can permanently remove files from all gallery apps on the phone.** An excluded file
may be your only copy. Check your cloud photo service’s deletion settings before you continue.
Your Fotothiki library copies stay intact.

1. For one file, tap its thumbnail and choose **Delete from phone…**. For several, long-press the
   first thumbnail, then tap others to select or deselect them.
2. Check the count, then tap **Delete from phone** to continue or **Cancel** to clear the selection.
3. Confirm only if you intend to remove those files. Android 11 and newer ask once per selection
   of up to 2,000 files. Android 10 may ask for access to individual files. Stopping partway
   through leaves earlier deletions in place.

| Review the selection | Android 10 confirmation |
|---|---|
| ![Two checked thumbnails and the Delete from phone (2) button](../images/guide/phone-guide-selected.jpg) | ![Warning that the two selected files may be the only copies, with Cancel and Delete](../images/guide/phone-guide-confirm.jpg) |

## Camera uploads

Camera uploads send photos taken with the phone into the library on the storage, one way. Your computers
download them at their next sync. They work with editing on or off.

Open **Storage**, then **Camera uploads**. Tap **Phone folders** to choose which folders to scan.

- **Scan and upload** checks every photo in enabled phone folders, of every
  date, and uploads the ones that aren't in the library yet.
- **Choose photos** opens Android's file picker, so you can pick the photos to upload yourself.
- **Automatic scan** is **Off** until you turn it on. See [Automatic uploads](#automatic-uploads).

So you can take 100 photos, delete the 20 you don't want in your gallery, then press **Scan and upload** to
send the other 80.

While an upload you started is running, the page shows **Uploading 12 of 412**, a bar for the whole upload,
the number verified, duplicates and failed, and, after a few files have been sent, the time left (such as
**About 5 minutes left**). Below are the current file, its step (**Preparing**, **Sending** or **Checking the
upload**) and the speed. A notification shows the same count and speed. You can turn off the screen or leave
Fotothiki; the upload keeps running.

**Stop after current file** changes at once to **Stopping after this file…** and **No new file will be
started**. The file in hand is still finished and checked, and the rest stays on the phone for the next upload.

The first time, Android asks for access to your photos (and videos, if you include them). Allow access to
all of them: with access to selected photos only, a scan can't run. Fotothiki uploads each file exactly as
the camera wrote it, including the GPS location if your camera app records one. If you don't want locations
on the storage, turn off location tags in your camera app.

| Camera uploads | Automatic scan | After an upload |
|---|---|---|
| ![Camera uploads: Scan and upload, Choose photos and the settings](../images/guide/phone-camera.jpg) | ![Automatic scan: From now on, All existing and new, Choose start date](../images/guide/phone-camera-auto.jpg) | ![The result: 5 verified, 1 duplicate, 1 excluded](../images/guide/phone-camera-report.jpg) |

### What is uploaded, and where

- **Photos** in the formats Fotothiki reads: JPEG, PNG, TIFF, WebP and, with **Include RAW / DNG** on,
  RAW files (DNG, ARW, CR2, CR3, NEF, RAF, ORF, RW2, PEF, SRW). Other formats, such as HEIC, aren't
  supported and are counted as failed: set the camera app to JPEG.
- **Videos** (MP4, MOV, M4V, WebM, 3GP, MKV) only with **Include videos** on. They are uploaded as files
  and don't appear in the app's grid.
- Each original goes to a folder for its day, `Mobile/dd-mm-YYYY`, as the computer's
  [card import](import.md) names its folders. The day is the date the photo was taken; when the phone
  doesn't know it, the date in the photo's own data, then the day it was added to the phone, then the day
  of the upload.
- A different file with a name that is already taken gets a short code added to its name. Nothing on the
  storage is replaced.
- The phone makes the photo's thumbnail and viewing copy, and for a RAW file its editing preview, so the
  photo can be seen on phones at once. Press **Refresh** in **Your albums** to see it.

| A day folder in Mobile | Scanning again |
|---|---|
| ![The photos of 15-12-2026 in the Mobile folder](../images/guide/phone-camera-album.jpg) | ![A second scan: 0 verified, 5 duplicates](../images/guide/phone-camera-rescan.jpg) |

### The settings

**Wi-Fi only** starts on. **Charging only**, **Include RAW / DNG** and **Include videos** start off. They
apply to manual and automatic uploads. A scan that can't start says why, for example **Waiting for Wi-Fi.**,
and one that loses Wi-Fi or charging on the way pauses before the next file.

### Automatic uploads

Press **Automatic scan · Off** and choose which photos it may upload:

- **From now on**: photos taken from this moment on.
- **All existing and new**: everything in enabled folders.
- **Choose start date…**: photos taken from that day on.

Android then checks about every 15 minutes, or later when it saves battery, also after the phone restarts,
and only on Wi-Fi or while charging if those settings are on. The app doesn't have to be open. Press
**Automatic scan · On** to turn it off again; Android then runs no more checks. A file being sent at that
moment can still finish.

**Scan and upload** with automatic uploads on still checks every date, after asking **Scan all camera
dates?**. Turning on **Include videos** may need a new permission; automatic uploads are then turned off
until you turn them on again.

### The result

**Last upload** keeps the result of the last scan:

- **verified**: new originals uploaded, then read back from the storage and found identical to the photo on
  the phone (SHA-256). This downloads each new file once more, so it uses as much data again.
- **duplicates**: skipped, because this phone uploaded them before or the same file is already somewhere in
  the library, for example from a card import on a computer. Files are compared by content, not by name.
- **failed**: not uploaded. Run the scan again, or choose them again.
- **excluded**: left out by the settings: RAW files or videos. (An automatic scan doesn't count photos
  taken before its start date at all.)
- **remaining**: not reached, because the scan was stopped or lost Wi-Fi or charging.

### What it never does

- Uploading leaves the phone gallery unchanged. Deleting a photo from the gallery never
  deletes its upload.
- It never replaces or deletes anything in the library.
- A photo you delete from the library on a computer isn't uploaded again from this phone. The phone keeps
  a record of what it has uploaded; clearing the cache doesn't touch it, but clearing the app's data or
  uninstalling the app removes it, and a later scan would upload those photos again.

Before you free up space on the phone, check that the photos are in the library, and keep a separate
[backup](backup.md).

## Keep photos for offline use

- **Offline** on a photo or a selection keeps its thumbnail and viewing copy on the phone.
- **Offline** at the top of a folder, then **Download**, keeps every photo in the folder and its
  subfolders.
- **Download all thumbnails** in **Storage** keeps a thumbnail of every photo in the library.

For a folder or **Download all thumbnails**, you can switch apps or turn the screen off. The download
continues. The progress page shows the current photo, percentage complete and photos left. Press
**Stop** on the page or in the Android notification to stop after the current photo. Stop the download
if you want to keep browsing in Fotothiki. Completed copies stay on the phone.

| Download progress | Android notification |
|---|---|
| ![All thumbnails with the photo count, percentage, photos left and Stop](../images/guide/phone-guide-bulk.jpg) | ![The Fotothiki notification shows the current photo and a Stop action](../images/guide/phone-guide-notification.jpg) |

- **Waiting for Wi-Fi** means bulk downloads are set to use Wi-Fi only. Connect to Wi-Fi or turn off
  **Wi-Fi only for bulk downloads** in **Storage** to allow mobile data. Browsing and viewing work
  on either connection.
- **Reconnecting** shows the time until the next attempt. If you see **Download paused**, follow
  the message to check your connection, storage login or free space.
- **Some previews are unavailable** means the app skipped missing, incomplete or unresolved copies.
  Run [Storage sync](storage-sync.md#what-happens-after-the-last-file) on a computer that keeps the
  originals and resolve any conflicts there.

Press **Retry** after resolving a pause. If you pressed **Stop**, start the same download again.

| Reconnecting | Waiting for Wi-Fi | Missing previews |
|---|---|---|
| ![The countdown shows when Fotothiki will try to reconnect](../images/guide/phone-guide-reconnect.jpg) | ![Save album offline waiting for Wi-Fi with Retry](../images/guide/phone-guide-wifi.jpg) | ![Three unavailable previews skipped and completed copies kept](../images/guide/phone-guide-partial.jpg) |

Offline copies are kept apart from the cache, and the cache limit doesn't count them. **Manage offline
copies** in **Storage** removes them again. Uninstalling the app removes them too. With offline copies,
**Export** with **Cached preview** works without a connection.

## Storage and the cache

Press **Storage** on **Your albums**.

- **Camera uploads** opens the [camera uploads](#camera-uploads) page.
- **Enable editing** or **Return to read only**, and any tags or edits waiting to be sent.
- The line below shows how much of the cache is in use, for example *3.2 GB of 25 GB*, split into
  thumbnails, viewing copies and editing files. When the cache is full, the copies you looked at longest
  ago go first.
- **Cache limit** is 25 GB to start with. Choose 1, 5, 10, 25 or 50 GB, or **Custom…** for another
  whole number of gigabytes.
- **Clear cache** removes the temporary copies. Android may also clear them when the phone runs short of
  space. Either way the catalogue, offline copies, pending changes, the camera upload records and the
  library on the storage stay as they are.
- **Offline** shows the room offline copies take, with **Wi-Fi only for bulk downloads**, **Download all
  thumbnails** and **Manage offline copies**.
- **Storage connection** changes the address or login of the library.
- **About and licences** shows the licences. The app's version is on the line under it, and at the bottom
  of **Connect to storage**.

| Storage & cache | Cache limit | The version |
|---|---|---|
| ![Storage & cache: Camera uploads, editing, the cache and offline copies](../images/guide/phone-storage.jpg) | ![The cache limit choices](../images/guide/phone-cache.jpg) | ![The bottom of Storage & cache, with the version under About and licences](../images/guide/phone-version.jpg) |

## Turn on editing

In **Storage**, press **Enable editing**, then **Enable**. Tags and edits you save are then sent to the
storage, and your computers pick them up at their next sync. Originals stay unchanged. Editing lasts
until you press **Return to read only** or the app restarts, so the phone always starts read-only.
Camera uploads don't need editing on.

## Tags

Press **Tags** on a photo or on a selection. The photos' tags are listed. Tap a tag to remove it, and tap
it again to undo that. With several photos selected, a new tag goes on all of them and a removed tag
leaves all of them. Type a tag and press **Add**, then **Done**.

The tags are saved on the phone and sent at once. If they can't be sent, for example without a
connection, they wait under **Pending tags** in **Storage**. With editing on, press **Retry tag sync**
there.

## Edit

Press **Edit** on a photo. For a JPEG the phone uses the original and downloads it if needed. For a RAW
file it uses the editing preview made by a computer and says **RAW preview**. If that preview is missing,
**Download RAW original** fetches the whole RAW file instead.

**Light** has the same six sliders as on a computer: Exposure, Contrast, Highlights, Shadows, Whites and
Blacks. **Auto** sets them for the photo, and **Reset Light** puts them back to zero. Hold your finger on
the photo to see it without edits.

Under the Light sliders, **White balance** has [Temperature and Tint](edit.md#white-balance). **As shot** puts both back
to zero. Picking a neutral is on the computer only.

**Crop** opens the frame:

- Drag a corner to resize the frame or its middle to move it.
- The shape button shows the current shape, **Original** at first. It opens **Crop shape**, with the
  same shapes as on a computer: Free, Original, and the Facebook, Instagram and TikTok shapes, such as
  Instagram Portrait 4 : 5 or a 9 : 16 story.
- **Straighten** turns the photo by up to 45 degrees either way.
- **Rotate left** and **Rotate right** turn it by a quarter. **Reset** undoes the crop, straightening
  and rotation.
- **Apply** goes back to Light. Back leaves Crop without keeping the changes.

| Light | Crop | Crop shape |
|---|---|---|
| ![Light after Auto](../images/guide/phone-edit.jpg) | ![Crop with Instagram Portrait 4 : 5](../images/guide/phone-crop.jpg) | ![The crop shapes](../images/guide/phone-shapes.jpg) |

**Share** in the editor sends a JPEG of the photo as it looks now, up to 2048 pixels on the long side,
without saving the edit or waiting for a sync. The copy is also saved in `Pictures/Exports`.

**Done** saves the edit on the phone, then sends it with a new thumbnail and viewing copy. If it can't be
sent, it waits under **Pending edits** in **Storage**. With editing on, press **Retry edit sync** there.

The phone changes only Light, White balance and Crop. Edits made on a computer, such as Effects, Remove or lens
correction, are kept.

**When a computer changed the same photo first**, the phone doesn't overwrite it or merge the two. The
phone's tags or edit stay under pending changes, and the computer's version is the one shown. While they
wait, that photo can't be tagged or edited on the phone. Make the change on a computer instead.

**Don't uninstall the app or clear its data while tags or edits are pending.** They are only on the
phone until they are sent.

## Upgrading from 2.1.0

Fotothiki 2.2.0 and later for Android work only with a library on storage. They don't open the phone-only
library of 2.1.0 or run its two-way phone sync. Before you install a newer version over 2.1.0:

1. Let 2.1.0 finish syncing, so that no changes are waiting on the phone.
2. Copy off any photos, edits and tags that exist only on the phone, or bring them to a computer.

After the upgrade:

- The first time it opens on a phone that had a 2.1.0 library, the app says **Fotothiki now requires
  storage**. Press **Understood**. It doesn't ask again.
- A library in `Pictures/Fotothiki` stays there as ordinary files. Your gallery and file manager still
  see them.
- A library kept inside the app stays in the app's private storage, where the new version doesn't show it.
  Uninstalling the app or clearing its data deletes it. Android doesn't install an older version over a
  newer one, so going back to 2.1.0 means uninstalling first.
- **Use previous storage connection** opens the library 2.1.0 synced with, if storage sync was on.
- A phone that kept **Previews only** in 2.1.0 is still listed under **Devices** on your computers, and
  they keep making its large previews of every photo. There is no way yet to forget a device.
