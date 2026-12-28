# Storage sync

[User guide](README.md) › Storage sync

Work on a photo on Studio PC, then pick up where you left off on Laptop. Each computer sends its
changes to storage you choose and picks up changes from there. The computers can be on at different
times. Your phone can open the same library, see [Your phone](#your-phone). You don't need a Fotothiki account.

**Anyone who can read the storage can see your photos.** Fotothiki keeps them as plain files in the
same folders, without encrypting them. Choose storage only you can reach.

**Keep a separate [backup](backup.md).** Delete a photo on one computer and it disappears from the
others as they sync. What sync removes or replaces stays in holding folders for 30 days by default.
After that it can be gone for good.

[Sync between computers](sync.md) works directly with another computer or a drive. You start it by
hand and see a preview first. Storage sync can run by itself, without a preview each time.

## What you need

Choose an S3 bucket (or a folder in it), a folder on an SFTP server or a WebDAV folder. It must be
empty or already hold **this library** set up by Fotothiki. If it holds other files, make a new empty
folder. You'll need permission to read, write and remove files.

Allow room on the storage for the whole library and for held files. Each computer needs room for
the folders it keeps and its own held files. One library folder syncs, including its subfolders,
edits, tags, faces, videos and other files. Other folders you browse in Fotothiki stay out of it.

## Set up Storage sync

Press **Sync** on the left rail, choose **Storage** and press **Set up…**. Storage sync is off
by default. The connection test contacts the storage before you turn sync on.

![Storage sync before set-up](../images/guide/storage-off.jpg)

### 1. The storage

- **S3**. Enter the server address, bucket, optional folder in the bucket, access key and secret key.
  Open **More** if your provider specifies a region or address style.
- **SFTP**. Enter the server, port, user and folder on the server. Give the password once to install
  the app's key. When asked, compare the server's key with the one your provider shows. Only press
  **It matches, continue** if they match.
- **WebDAV**. Enter the address of the folder, user and password.

Use an address starting with `https://` for S3 or WebDAV. Over `http://`, anyone who can read the
traffic can see your photos and sync records. S3 signs requests without sending your secret key.
WebDAV also exposes your password, so Fotothiki asks you to accept that risk before connecting.

![S3 setup warns that an HTTP address exposes photos and recommends HTTPS](../images/guide/storage-s3-http.png)

Press **Test connection**. Read the result from the top down.

1. **The server answers** and accepts your login. This alone doesn't mean you can save photos there.
2. **A test file** can be written, read back and removed in the folder you chose.
3. **Two devices writing the same name**. A tick means the server protects the first file. An orange
   warning means Fotothiki looks first, but two computers adding the same name at the same instant
   could still get through. Give different photos different names before adding them.
4. **A large upload** can continue part-way through a file on some servers. If the line says it starts
   again, only the unfinished file needs to start over.

An orange warning lets you go on. If a line fails, check the address, login and permission to use the
folder, then test again. Press **Next** when the test passes.

![A WebDAV connection that passed, with a warning](../images/guide/storage-webdav-tested.jpg)

### 2. This computer

Give this computer a name you'll recognise on the others, such as **Studio PC**. Check **Library
folder**. If needed, press **Choose…** and pick the folder that holds your photos, for example
`~/Pictures/Photos`. Check the file count and size before you go on.

![The computer name, library folder and empty storage](../images/guide/storage-step2-empty.jpg)

## The first upload

If the storage is empty, press **Turn on and start the upload**. You can keep working. New photos
and edits are picked up when Fotothiki next looks for changes.

![The first upload and Pause](../images/guide/storage-first-upload.jpg)

Press **Pause** to leave the rest until you press **Resume**. You can also quit or shut down during
the upload. Open Fotothiki again and it carries on where it stopped. Finished files stay on the
storage. You don't have to set it up again.

## Add a second computer

On Laptop, go through the same two steps. Use the **same place on the storage**, name this computer
**Laptop** and choose its own library folder. It can be empty or already have photos.

Press **Turn on and compare**. Reading every file here the first time can take a while. Nothing is
copied until you see the summary and press **Start**.

![What joining will copy and what needs an answer](../images/guide/storage-join.jpg)

Matching files need no copy. Files only here go up. Files only on the storage come down
for the folders you keep. Check the
size of the download. Differences come up one at a time, and photos deleted elsewhere come up as
one question. **Joining never deletes or replaces anything on this computer.** Press **Not now**
to leave the decision until later.

If the download won't fit, the window shows how much room you have and how much you need.
**Start** is unavailable. Press **Choose folders…** to pick what to keep here.

![Joining with 18 GB free and 26 GB to download](../images/guide/storage-join-too-big.jpg)

## Your phone

The [Android app](phone.md) opens the same library to browse it by folder, tag or person, share and
export photos, and, once you turn on editing, to add tags and change Light and Crop. It doesn't join as a
device. It reads the storage and loads photos as you look at them. Its
[camera uploads](phone.md#camera-uploads) add the photos you take with the phone to day folders in
`Mobile`, and your computers download them at their next sync.

For the phone, each computer that keeps originals puts copies of its photos on the storage as it
syncs: a thumbnail, a viewing copy in WebP format, and for RAW files an editing preview. The status
shows **Syncing · previews** while it does. **Sync now** also checks for copies that are missing. A
computer with **Previews only** has no originals and makes none.

## What this computer keeps

Under **Devices**, press **Change…** on this computer's row. Choose **Everything** for the whole
library, **Chosen folders** to keep just the folders you tick, or **Previews only** to keep no photo
originals in the library folder on this computer. Check the size and press **Apply**.

With **Previews only**, every photo still shows in the grid and the viewer from its preview, marked
with a cloud (☁). Edits, tags and faces stay here for every photo. You can't move, rename or delete
a photo until its original is back in the library folder.

When you open, export or share a photo marked with a cloud, Fotothiki downloads a copy
to a separate cache. It keeps the most recently used 4 GB between sessions. Copies in use are
protected, so the cache can temporarily grow larger. Clearing older copies leaves the originals
on storage. You need a connection to fetch a copy again. Viewing a cached photo preserves its
modification date, which Fotothiki uses if the date taken is missing.

![Photos shown from their previews, each with a cloud](../images/guide/storage-previews-only.jpg)

![Choosing folders to keep on this computer](../images/guide/storage-keep-chosen.jpg)

Unticking a folder leaves it on the storage and your other devices. Before each photo leaves this
computer, Fotothiki checks that the same version is on the storage. Photos that aren't there yet
stay here until the next sync sends them up and checks them. A photo you add to an unticked folder
still goes up. Tick the folder again and press **Apply** to bring it back.

If you untick every subfolder, the parent folder becomes unticked too. Watch for the note about
photos lying directly in that folder. They leave this computer too.

If you also use **Sync between computers** for this library, you have to keep **Everything**.
That sync would take missing folders for deletions and remove them on the other computer.
The same goes for **Previews only**.

## Everyday use

With **Sync automatically**, Fotothiki syncs shortly after it opens, about a minute after you stop
making changes and every few minutes while it's open. With **Only when I press Sync**, press
**Sync now** to send and receive changes. You can also press it to get an automatic sync going sooner.

![Changes waiting, the storage and the devices](../images/guide/storage-waiting.jpg)

Look at **Sync** on the left rail. No dot normally means you're up to date. A white dot means work
is waiting or under way, or the storage is out of reach. An orange dot needs your attention.
Point at the button for a short message.
Open **Storage** for the top card with the last sync, changes waiting, progress or what to do next.
Below it you can see which computers have caught up.

### What happens after the last file?

**Connected** means Fotothiki has reached and verified your library. The file count, for example
**23 of 23**, covers the transfers. Leave Fotothiki open while it finishes the remaining steps.

- **Checking thumbnails**, **checking viewing copies** and **checking previews** show which copies
  Fotothiki is looking for. A count such as **1,200 checked** counts copies in that step.
- **Syncing · previews** shows progress while Fotothiki makes or downloads copies.
- **Finishing sync** includes updating this computer's sync record and any cleanup that is due.
  When the card says **Everything is in sync**, the run is complete.

| Checking viewing copies | Finishing sync |
|---|---|
| ![Storage is connected while Fotothiki checks viewing copies after the transfers](../images/guide/storage-checking.png) | ![Finishing sync with no filename or transfer count](../images/guide/storage-finishing.png) |

Automatic syncs reuse recent checks. On SFTP, Fotothiki checks several folders at once and saves
progress in batches. If interrupted, the next check can pick up from a saved batch. If a viewing
copy is missing on your phone, press **Sync now** on a computer that keeps the original. Let it
finish, then refresh the library on the phone.

### Connection problems and quitting

If **The storage can't be reached**, keep working. Changes wait here. With automatic sync on,
Fotothiki tries again every few minutes. In manual mode the card says “Press **Try now** when it
is back.”

When you quit with changes waiting, choose **Send them, then quit** if you need them on another
computer, or **Quit, send them next time** to leave them here. **Cancel** keeps Fotothiki open.
The first upload and **Only when I press Sync** skip this question.

## Questions

Press **Answer…**. You see one question at a time. **Later** leaves it open while other photos sync.
Your answers reach the other devices as they sync.

**Edited on two devices.** Compare the pictures and choose whose edits to keep. The other version
goes to the holding folder. Tags added on both sides combine, as do edits on one and tags on the other.

![Choosing between two edits](../images/guide/storage-q-edits.jpg)

**Deleted on one, edited on the other.** The photo stays until you choose **Keep the photo** or
**Delete it everywhere**.

**Moved to two places.** Pick the folder to keep it in. If one computer moved the photo and the
other edited it, you get both changes without a question.

**One face, two names.** Pick the name that belongs to that face. Names added to different faces
can go together.

**A big deletion.** The default limit is 50. If one sync would delete more, check the examples before
agreeing. Videos and other files count too. **No, put them back** restores them where they were
deleted.

**Edits and tags are missing.** The small files with your edits, tags and names are gone for more photos
than the limit, but the photos are still there. This can happen when hidden folders are cleaned up or a
disk is restored. **Bring them back** gets them from the storage. If you reset those photos yourself, choose
**Remove them everywhere**. When it happened on another device, the title is **Edits and tags removed** and
you choose **Keep them** or **Remove them here too**.

**This library looks restored from an older copy.** The same limit applies to older files.
Choose **Get the newer ones back** to bring down
the storage's versions. **Send the older ones** replaces newer work on the other computers too.

For these three questions, your answer covers only the exact files in that question.
If the group changes, Fotothiki asks again, even if the count stays the same.

**Deleted on another device.** While joining, you may have photos that someone already deleted
elsewhere. **Put them back** returns them to every device. **Remove them here too** moves them to
this computer's holding folder.

**Another kind of file changed on both.** Compare the dates and sizes and choose which copy to keep.

## When it stops

A missing or empty folder doesn't tell Fotothiki to delete everything. Read the top card before trying again.

| Message | What to do |
|---|---|
| The library folder is not there | Check the path shown. Reconnect its drive or put the renamed folder back, then press **Check again**. |
| The library folder is empty, but it had files at the last sync | The folder is there but its contents are missing. Check that the right drive is connected and the photos are visible before you press **Check again**. |
| The storage does not hold this library any more | The folder there is empty or was replaced. Check what happened to the storage copy. Once the right folder is back, press **Check again**. |
| The storage holds another library than this one | Compare the address and folder in **Settings…** with those on a working computer. If you chose the wrong place, turn off Storage sync here and set it up with the right one. |
| The storage did not accept the login | A key or password may have changed. Press **Log in again…** and enter the current details. |
| The server is not the one this app knows | The server's identity changed. No login was sent. Have your provider verify the change first. Use **Log in again…** to review the key. If you cannot verify it, stop. |
| The storage is full | Changes are waiting. Make room on the storage or increase its allowance, then press **Try now**. |
| This computer's sync data is older than what it already sent | Its records may have been restored or copied. Press **Join again…**, check the comparison and press **Start**. |
| The library on the storage was written by a newer Fotothiki | This version can't read that library. Update Fotothiki on this computer before syncing again. |

## The holding folders

Under **Devices**, press **View** beside this computer for what sync removed or replaced here.
Under **Storage**, press **View** for what it removed or replaced there. Both keep files for 30 days
by default. Check **Goes on** for the date a file is due to go.

![Files held on the storage and their dates](../images/guide/storage-held.jpg)

Select the files and press **Restore**. Restoring from the storage copies them back to this computer
without writing over a file that's already here. The next sync sends them up again.
**Empty now** asks first, then removes everything in that holding folder for good, even recent files.

## Settings

Open **Sync**, choose **Storage** and press **Settings**. Choose when to sync, how fast this computer
makes copies for the phone, how many photos a sync can delete before asking, how long the storage
keeps held files and the name of this computer. Press **Done**.

Under **Copies for the phone**, **Quickly** makes the copies of several photos at a time. **Gently**
makes them one photo at a time: slower, but the computer stays free for other work. The change
applies straight away, even during a sync. A computer with **Previews only** makes no copies and
doesn't show this choice.

![Storage sync settings](../images/guide/storage-settings.jpg)

- **Check the storage…** compares what's there with what Fotothiki recorded. It can put missing
  files back from this computer or the storage's holding folder. Check the list of anything still
  missing and look on another computer or in a backup. The check never deletes files.
- **Change the login…** lets you enter new keys or a password for the same storage. Press **Log in**.
  **Test connection** checks access again.
- **Turn off storage sync…** asks you to confirm with **Turn off**. Nothing is deleted here or on
  the storage. Fotothiki forgets the login here. Other computers carry on syncing. Photos this
  computer doesn't keep stay on the storage and aren't brought down. To have them here, choose
  **Everything** and let it sync first.

## Limits to know

- **On Windows**, files whose names Windows cannot hold (a `:` or `?` in the name, a name that ends in a
  dot, two names that differ only in capital letters) stay on the storage untouched. The sync says how many.
- **WebDAV** starts an interrupted file again. If another computer adds a file just as an empty
  folder is removed, its new file can go missing on the storage. Run **Check the storage…** on the
  computer that added it. Some servers also allow two new files of the same name through at once.
- Unfinished S3 uploads and temporary WebDAV files can take up space. Fotothiki leaves them alone
  because another computer may still be using them.
- **SFTP** may report a full disk as a general failure. On some servers a broken connection can leave
  an old copy of one of Fotothiki's own records under a temporary name. The photos aren't renamed
  by that step. Only give trusted people write access. Someone with access could swap a file for
  a link between the time Fotothiki checks it and opens it.
- SFTP and some WebDAV servers can miss a change if two versions have the same size and arrive
  within one second. Replaced files still go to the holding folder.
- Turning sync off leaves the device's records on the storage. There is no way yet to forget a device.
