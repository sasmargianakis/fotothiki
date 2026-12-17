# Android app

[User guide](README.md) › Android app

The Android app opens the library your computers keep in step with [Storage sync](storage-sync.md). It
reads the list of folders and photos from the storage and loads pictures as you scroll, so a phone with
little free space can browse a large library. The app starts read-only. Turn on editing when you want to
add tags or change Light and Crop.

The phone never changes or uploads an original, and it can't delete, move or rename photos. It doesn't
add photos from the phone's camera; add them on a computer. Videos and other files aren't shown.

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
| ![The SFTP fields of Connect to storage](../images/guide/phone-setup.jpg) | ![Your albums, read only](../images/guide/phone-library.jpg) |

## Browse

**Your albums** lists the top folders of the library with the number of photos in each, subfolders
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
- **Export** downloads the originals it needs and saves full-size JPEGs to `Pictures/Exports`. They are
  drawn with the same code as an export on a computer, so edits made there, such as Effects and Remove,
  are in them.
- **Original** downloads the original file unchanged. Android then asks where to save it.

Both kinds of JPEG include the photo's edits. They are independent copies: clearing the cache or
removing offline copies leaves them alone.

**To act on several photos**, long-press one to select it, then tap more. The bar at the bottom offers
**Share**, **Export** and **Offline**, and **Tags** with editing on. **×** with the number selected
clears the selection. A batch shows its progress and can stop after the current photo. Copies that were
finished are kept if something fails.

## Keep photos for offline use

- **Offline** on a photo or a selection keeps its thumbnail and viewing copy on the phone.
- **Offline** at the top of a folder, then **Download**, keeps every photo in the folder and its
  subfolders.
- **Download all thumbnails** in **Storage** keeps a thumbnail of every photo in the library.

These downloads run on Wi-Fi only, unless you turn off **Wi-Fi only for bulk downloads** in **Storage**.
Browsing and viewing work on any connection. You can stop a long download at any time. The finished part
is kept; start it again to complete it.

Offline copies are kept apart from the cache, and the cache limit doesn't count them. **Manage offline
copies** in **Storage** removes them again. Uninstalling the app removes them too.

## Storage and the cache

Press **Storage** on **Your albums**.

- The top line shows how much of the cache is in use, for example *3.2 GB of 25 GB*, split into
  thumbnails, viewing copies and editing files. When the cache is full, the copies you looked at longest
  ago go first.
- **Cache limit** is 25 GB to start with. Choose 1, 5, 10, 25 or 50 GB, or **Custom…** for another
  whole number of gigabytes.
- **Clear cache** removes the temporary copies. Android may also clear them when the phone runs short of
  space. Either way the catalogue, offline copies, pending changes and the library on the storage stay as
  they are.
- **Offline** shows the room offline copies take, with **Wi-Fi only for bulk downloads**, **Download all
  thumbnails** and **Manage offline copies**.
- **Enable editing** or **Return to read only**, and any tags or edits waiting to be sent.
- **About and licences** shows the app's version and licences.

| Storage & cache | Cache limit |
|---|---|
| ![Storage & cache: the cache, offline copies and editing](../images/guide/phone-storage.jpg) | ![The cache limit choices](../images/guide/phone-cache.jpg) |

## Turn on editing

In **Storage**, press **Enable editing**, then **Enable**. Tags and edits you save are then sent to the
storage, and your computers pick them up at their next sync. Originals stay unchanged. Editing lasts
until you press **Return to read only** or the app restarts, so the phone always starts read-only.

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

The phone changes only Light and Crop. Edits made on a computer, such as Effects, Remove or lens
correction, are kept.

**When a computer changed the same photo first**, the phone doesn't overwrite it or merge the two. The
phone's tags or edit stay under pending changes, and the computer's version is the one shown. While they
wait, that photo can't be tagged or edited on the phone. Make the change on a computer instead.

**Don't uninstall the app or clear its data while tags or edits are pending.** They are only on the
phone until they are sent.

## Upgrading from 2.1.0

Fotothiki 2.2.0 for Android works only with a library on storage. It doesn't open the phone-only library
of 2.1.0 or run its two-way phone sync. Before you install 2.2.0 over 2.1.0:

1. Let 2.1.0 finish syncing, so that no changes are waiting on the phone.
2. Copy off any photos, edits and tags that exist only on the phone, or bring them to a computer.

After the upgrade:

- The first time it opens on a phone that had a 2.1.0 library, the app says **Fotothiki now requires
  storage**. Press **Understood**. It doesn't ask again.
- A library in `Pictures/Fotothiki` stays there as ordinary files. Your gallery and file manager still
  see them.
- A library kept inside the app stays in the app's private storage, where 2.2.0 doesn't show it.
  Uninstalling the app or clearing its data deletes it. Android doesn't install an older version over a
  newer one, so going back to 2.1.0 means uninstalling first.
- **Use previous storage connection** opens the library 2.1.0 synced with, if storage sync was on.
- A phone that kept **Previews only** in 2.1.0 is still listed under **Devices** on your computers, and
  they keep making its large previews of every photo. There is no way yet to forget a device.
