# Storage sync: design

Status: design, written before the code (2026-12-12). Nothing here is built yet. Issues #2 to #9 and #11.

Storage sync keeps one photo library the same on several devices through online storage the user controls (S3,
SFTP or WebDAV). Devices never talk to each other; each one syncs only with the storage. It is off until the
user turns it on, and it is an addition to the computer-to-computer Sync, not a replacement.

This page says how it works and why it cannot lose photos. Section 16 lists every safety rule with the place
that enforces it and the test that proves it.

## 1. The ideas everything rests on

1. **The storage has no brain.** It only stores files. All decisions are made on the devices, so the design may
   use nothing but what plain storage offers: read, write, list, move, delete.
2. **Each device writes only its own records.** What changed is written down in small record files, and every
   record file has exactly one writer: the device that made the change. Two devices can therefore never damage
   each other's records, with no locks and no clocks. (A lock on plain storage is only as good as the clocks and
   the timing, and a laptop that goes to sleep in the middle of a sync breaks both.)
3. **Every change says what it replaced.** A record names the version it was made from. If two records name the
   same version, the two changes were made without knowing of each other: that is a conflict, and it is visible
   to every device, whenever it looks, in whatever order the records arrive.
4. **Nothing is destroyed on the storage, only moved.** A sync never deletes a library file there and never
   writes over one. What is deleted or replaced is first moved into the storage's holding folder. So even when two
   devices do collide in the same instant, both versions still exist.
5. **Only a record can delete.** A device removes a file because a record says another device deleted it, never
   because the file happens to be missing on the storage. On the device itself a missing file does mean the owner
   deleted it, and that is guarded twice (section 9).
6. **Data first, record second.** A device changes the files on the storage and only then writes the record. Other
   devices act only on records, so they never see half a change.
7. **Every step can be repeated.** Each step is checked before and after, and written in a journal on the device,
   so a sync that is killed anywhere is picked up by the next one.

## 2. What is on the storage (#4)

```
<library folder on the storage>/
  2024/Crete/IMG_0412.ARW               the photos and every other file, as on the disk
  2024/Crete/.fotothiki/IMG_0412.ARW.json   the settings files (edits, faces, tags), as on the disk
  .fotothiki-storage/
    format.json                         format version and the library's identity; written once
    devices/<device id>/device.json     name, last sync, what it has read, whether it keeps previews
    log/<device id>/00000042.jsonl.gz   that device's change records, in numbered files that never change
    index/<device id>/<name>.jsonl.gz   the whole library's state at one moment, for joining quickly
    previews/<ab>/<fingerprint>.png     a phone-sized picture of each photo, without edits
    thumbs/<ab>/<fingerprint>[.<edits>].jpg   a small picture of each photo as it looks with its edits
    held/<time>_<device id>/...         the storage's holding folder, one batch per sync that removed something
    staging/<device id>/...             uploads in progress (SFTP and WebDAV)
```

- The area is called `.fotothiki-storage`, not `.fotothiki`: a photo that sits directly in the library's top
  folder already has its settings file in `<library>/.fotothiki/`, and the two must not mix.
- Everything outside `.fotothiki-storage` is the library as plain files, readable with any tool.
- Names are stored in one form (Unicode NFC), whatever the device that sent them uses.
- `format.json` holds `{"format": 1, "library_id": "<random>", "created": "<UTC>"}`. An app that finds a higher
  format number than it knows stops and says the app must be updated. It writes nothing.
- Folders: SFTP and WebDAV have real folders. S3 has none, so folders exist there only in the records; that is
  how an empty folder still reaches the other devices.

### Change records

A record file is a list of entries, one per line, compressed. Its first line says who wrote it, its number, and
which record files of the other devices the writer had read. Each entry:

| Field | Meaning |
|---|---|
| `id` | device id, file number, line number: unique for ever |
| `path` | the file or folder, relative to the library |
| `kind` | `file`, `folder`, or `gone` (deleted or moved away) |
| `hash`, `size`, `mtime` | the content's fingerprint (SHA-256), its size, the file's own date |
| `prev` | the ids of the versions this one replaces (empty for something new) |
| `from` / `to` | for a move: where it came from, on the new entry; where it went, on the `gone` entry |
| `stamp` | what the storage itself reported for the file right after it was written (size and its ETag or date) |
| `inline` | for a settings file: its content, so no device has to fetch thousands of tiny files |

The **current version** of a path is every entry for it that no other entry names in `prev`. Normally that is
one entry. Two or more means a conflict (section 8), unless they have the same fingerprint, which counts as
agreement. This holds in whatever order the record files are read.

An entry is taken into account only once the reader has every record file its writer had read (the first line
says which), or an index file that covers them. This keeps an entry from being read before what it was built on.

### The index

Reading every record since the beginning would take too long for a new device, so now and then a device writes
an **index file**: the current version of every path (settings content included) at that moment, with the list of
record files it covers. A device that joins, or that was away for long, starts from the newest index and reads
only the records after it. An index file is written by one device and never changed.

This is what lets a device see what changed without listing folders: one small listing of `log/` per sync.

When: at the end of a sync that ended well, once the device has read or written 20 record files (all devices
counted) since its last index, and only when none of its own changes are still waiting to be written. Index files
are numbered per device like record files (`index/<device id>/00000003.jsonl.gz`); the number is kept before the
file is written, so a sync killed in between leaves a gap, never a file the device does not remember.

Cleaning up: a device removes its **own** record files up to the lowest of: what its own newest index covers; and,
for every other device that synced in the last 90 days (by the storage's date of its `device.json`), what that
device has read (`device.json` says, under `read`) and what that device's newest index covers. Its newest record
file always stays. Its index files except the newest two go. So the newest index of any device that synced
lately is always a good start: every record file after it is still there. A device that joins starts from the
index that covers the most among those after which nothing is missing; with none, from the first record files.

A device that was away for more than 90 days may find that the record files after what it read are gone (the
next one is missing but later ones are there). It stops with `outdated` and joins again: it compares its library
with the storage, which deletes and replaces nothing, so nothing it changed while away is lost. Entries of the
`gone` kind stay in the index for a year, so that a device joining with an old copy of the library can tell
"deleted elsewhere" from "new here".

### Previews and thumbnails

- Both are named by the **fingerprint of the original file**, so a photo that is moved or renamed keeps them,
  and two devices that make the same one write the same name.
- A **preview** is the photo without edits, about 2000 px on the long side: its linear data through a gamma 3
  curve in an 8-bit lossless PNG, for RAW and JPEG originals alike (owner, 2026-12-13; measured in
  docs/design/android-test-build.md: edits within 1 to 2 steps of 255, about 5 MB for 24 MP).
- A **thumbnail** shows the photo with its edits, about 500 px. Its name carries a short code of the edits, so a
  new edit makes a new thumbnail instead of changing an old one. The device that makes the edit uploads it.
- They are made by the device that adds the photo and rebuilt by any device that finds one missing (#4). Old
  thumbnails that no current version uses are removed by any device; they can always be made again.
- Videos and other files have none.

**RAW files and editing on the phone.** The desktop develops a RAW file to linear 16-bit data and applies the
edits to that. An ordinary 8-bit JPEG has already lost what the Highlights and Exposure sliders need, so editing it
would not look the same. The preview of a RAW file therefore stores the developed, unedited picture in a fixed
encoding that keeps the full range (a known curve, undone before editing). The exact encoding, its size and how
close the result is to the desktop's are measured in the Android test build (#12) before this part is fixed.
Full-size export and 100 % zoom always use the original.

## 3. Who is who

- **The library** has a random id, made when the first device turns sync on and kept in `format.json`. Each device
  remembers the id of the library it joined. A storage with another id, or with none, is not this library.
- **A device** has a random id made when it joins, plus a name for people ("Studio PC"). The host name is not
  used: two computers can have the same one and a phone has none.
- A library on an external drive is synced by the computer it is plugged into, as that computer's library. The
  drive itself stays the business of the computer-to-computer Sync.

## 4. What each device remembers

A small database outside the library, in the app's settings folder
(`storage-sync/state.sqlite`). It is never inside the library folder, so neither the
computer-to-computer Sync nor Backup can copy it to another device.

| Table | Holds |
|---|---|
| `base` | for every path: the version this device and the storage agreed on at the last sync (entry id, fingerprint, size), how the file looked on disk then (size, date), whether the device keeps the file, and for a settings file its content |
| `remote` | the current version(s) of every path according to the records read so far |
| `cursors` | how far each device's records have been read |
| `outbox` | changes this device made on the storage whose records are not written yet, each with what `base` becomes once its record is |
| `journal` | local steps that take more than one move (a file being brought down, a replace on a drive without hard links), so the next sync can finish them |
| `questions` | open conflicts and held-back deletions |

One sync of a device runs at a time. A sync, Check storage and joining each hold a lock on a small file next
to the database for as long as they run; a second one (the app opened twice) stops at once with "A sync is
already running on this device" and changes nothing. The lock goes away by itself when the process dies.

`base` moves only together with a written record file (one database transaction), so a sync that is killed
anywhere finds either both or neither. Steps on the storage are not written down beforehand: each can simply be
repeated (section 11), and the plan heals the rest, because comparing again finds "both sides already agree".

Trusting it (invariant 12), checked at the start of every sync, before anything is changed:
- The device's own `log/` folder on the storage shows the number of its last record file. If the storage has a
  higher number than the device's own database, the database is older than reality (a restored backup), or
  another copy of this device has been syncing (a cloned disk).
- If the device goes to write record file number N and one with that number is already there with other content,
  a copy of this device is syncing at this very moment.
- In both cases the device stops using the database, takes a new device id and joins again by comparing (section
  10). Nothing is deleted on either side by a join. What the device remembered is dropped only in the same
  change that records its new id, after the storage's library was read; a "join again" that fails before that
  leaves a mark, and every sync stops with "has to join again" until one gets through.

## 5. Finding what changed on the device

One walk over the library folder per sync, comparing each file with `base`:

1. Same size, date and change time (`st_ctime`) as last time: unchanged, not read. The change time is what the
   file system itself sets whenever a file's content or date is written, and a program cannot put it back, so a
   file that was changed and given its old date again is still read. A change time that moved alone (a `chmod`,
   a tag in the Finder) costs one read of that file. Not covered: a file system that keeps no change time of
   its own, and rows written before the change time was kept, which take it over at the next walk without a
   read (reading the whole library again on every sync, or once after an update, is not affordable).
2. Otherwise the file is read and fingerprinted. Same fingerprint: only the date changed; nothing to send.
3. A file whose date is within a few seconds of the moment it was last checked is fingerprinted again next time.
   Some drives keep dates only to 2 seconds, so a change made right after a check could otherwise hide.
4. Dates are only ever compared with what the same file system reported earlier for the same file, never between
   devices or with the storage. Clocks may be wrong; it does not matter.

Rules for the walk:
- **A folder that cannot be read is "unknown", not "empty".** Its files are left out of this sync entirely.
  The same goes for a name that cannot even be looked at: it may be a folder, so everything under it is unknown.
- Never synced: `.fotothiki-held`, `.fotothiki-storage`, the app's cache, temporary files of this app and of
  Unison, and system junk (`.DS_Store`, `Thumbs.db`, `._*`, Trash folders): the list the computer-to-computer Sync
  already uses, in one shared place. Links are not followed and not synced.
- Settings files inside `.fotothiki/` always sync.
- Names: every name is turned into NFC for the records. For telling files apart, names are also compared without
  regard to case and accents-form. Two paths that differ only that way cannot both exist on a Mac; when such a
  pair turns up, neither is overwritten and the second is reported as a name clash for the owner to rename.
  A name the local file system cannot hold (certain characters on exFAT and Windows) is reported the same way.
  A rename that changes only the case of a name is a move like any other: where the file system takes both
  spellings for one name, the old name counts as gone when the folder no longer lists it, and on the receiving
  device the file is renamed in one step.
- Memory stays flat: the walk and the comparison go through the database row by row, never a whole list in memory.

Between walks the app also knows its own changes (an edit saved, a photo moved) and can count them for the
"changes waiting" status without a walk. The walk is still what the sync trusts.

## 6. One sync, step by step (#6)

1. **Checks.** Sync is on. The library folder is there, is a folder and is not empty while `base` has files (else
   stop: section 9). Connect. Read `format.json`: right format, right library id (else stop).
2. **Read the records.** List `log/` and `index/`, fetch the new record files, update `remote`.
3. **Walk the library** (section 5) and finish anything a killed sync left in the journal (section 11).
4. **Plan.** For every path compare three things: `base`, the file on disk, and `remote`.

   | On this device | On the storage | What happens |
   |---|---|---|
   | unchanged | unchanged | nothing |
   | changed, new or deleted | unchanged | send it up |
   | unchanged | changed, new or deleted | bring it down |
   | changed | changed, same content | nothing to move; note that both agree |
   | changed | changed, different | settings file: combine or ask (section 8); other file: ask |
   | deleted | changed (or the other way round) | ask; keep the photo meanwhile |

   Moves are found before this table is applied (section 7). A photo, the files that belong to it and their
   settings files are planned as one group where the rules need it (deleted on one device, edited on the other).
5. **Guards.** Count the photos this plan would remove, here or on the storage. Above the limit, those removals
   become one question and are left out (section 9).
6. **Carry out the plan**, small files first, several transfers at a time. Each step: check that the file is still
   what the plan saw, write the intent in the journal, do it, check the result, mark it done.
7. **Write the records** for what was sent up, every few hundred files or every minute, so a long upload can be
   interrupted without losing its place. After each record file, `base` is updated for those paths.
8. **Finish.** Update `device.json`. Turn this sync's holding folders into batches (on the device and on the
   storage). Empty expired batches. Write an index file if enough records have piled up.

Offline: nothing special. Changes simply stay different from `base` until a sync gets through; that difference
is the queue, and its size is the "changes waiting" number.

When a sync starts (a minute after changes stop, when the app opens, every few minutes, or on Sync now, #8) is
decided outside `core/`. The engine only offers "sync once" and "how many changes are waiting".

Folders: a new folder is made on the other devices even when it is empty. A folder deleted elsewhere is removed
here only once it is empty; a folder that still holds files this device has not synced stays. What the
system itself dropped into the folder (`.DS_Store`, `Thumbs.db`, `._*` files) does not keep it: when nothing
else is left, those files go to the device's holding folder and the folder is removed.

An upload that is refused because the name is already there, with no record for it (a file some killed sync
left behind, or one put there with another tool): the device compares it with its own file. Same content: it
writes the record for it. Different content: a conflict by the rules of section 8.

While it runs the owner can keep working, and the other computer may start a Unison sync at any time. That is
why step 6 checks each file again right before touching it: a file that changed since the plan is skipped and
planned again next time.

### The steps on the storage

| Step | How | Safe because |
|---|---|---|
| Add a new file | upload, refusing to write if the name exists | two devices adding the same name cannot overwrite each other; the second one sees it and plans again |
| Replace a file | check its stamp is the version being replaced; move the old one to `held/`; put the new one | the old version is in the holding folder before the new one appears |
| Delete a file | check its stamp; move it to `held/` | nothing is ever deleted outright |
| Move a file | check its stamp; move it, refusing if the target exists | the content never leaves the storage |

"Refusing to write if the name exists" is: on S3 a conditional upload (`If-None-Match`), on SFTP uploading to
`staging/` and a rename that fails when the name is taken, on WebDAV a move with `Overwrite: F`. On S3, "move"
is a copy inside the storage followed by removing the source, and "replace" needs no gap: the old version is
copied to `held/`, then the new upload takes its place in one step.

Where a storage cannot refuse (some S3 providers do not support conditional uploads), the device checks first
and then writes. A collision in that short gap is still not a loss: both devices write their records, every
device sees two current versions, and the version that was written over is still on the device that sent it.
The test-connection step (#3) finds out what the storage supports and says so.

### The steps on the device

| Step | How |
|---|---|
| New file from the storage | download to a temporary name in the same folder, check size and fingerprint, rename into place; never over an existing file |
| Changed file | download and check as above; move the current file to the device's holding folder; rename the new one into place |
| Deleted elsewhere | move the file to the device's holding folder |
| Moved elsewhere | rename it here (no download) |

The file's own date is set to the one in the record, so photos keep their dates on every device.

## 7. Moves and renames

- **Found by content.** A path that is gone and a new path with the same fingerprint are one move. This covers a
  photo moved with the files that belong to it and their settings files, a renamed photo, and a moved or renamed
  folder (every file in it is a move). When several candidates have the same content, they are paired in name
  order; any pairing is right, since the content is the same.
- **Sent as a move.** The storage moves the file itself (S3: a copy inside the storage). A 25 MB RAW file is not
  uploaded again. Files over 5 GB on S3 are copied in parts.
- **Applied as a move.** The other devices rename their own copy.
- **Moved here, edited there.** The edit is to a settings file, the move changes its path. The device that sees
  both renames its file first and then treats the content as usual at the new path, so both apply (#7).
- **Moved to two different places on two devices.** No content is at risk, but the name is the owner's choice:
  asked (section 8).
- A folder move that is interrupted has moved some files and not others. Each file is its own step, so the next
  sync simply continues.
- **What is written down is what arrived.** Another device may replace the file in the instant between this
  device's look at it and the move. So after a move the device checks what is at the new place: a renamed
  file must still carry the stamp that was expected, otherwise it is read and written down as the content it
  really is. A storage that moves by copying makes the copy first and removes the source only when the source
  is still the expected version after the copy was made; a copy that cannot be trusted goes to the holding
  folder. A file of the same size at the new place is never taken for the moved one without comparing content.

## 8. Conflicts (#7)

Nothing is decided silently. A conflict is found when the plan sees a change on both sides, or when the records
show two current versions of one path.

| What happened | What the sync does |
|---|---|
| Different photos changed | Both go through. |
| Both sides ended with the same content | Nothing to do. |
| Settings file changed on both | Compared part by part against the last synced content (below). |
| Edits changed on both | **Asks**: the two versions side by side. |
| Photo deleted on one, its settings changed on the other | **Asks**. The photo and its files stay until answered. |
| Moved on one, edited on the other | Both apply. |
| Moved to two places | **Asks** which place. |
| Moved on one, deleted on the other | The photo is kept, at its new place, and the sync's summary says so. |
| Another kind of file changed on both | **Asks** which to keep. |

**Settings files part by part.** A settings file holds edits, faces and tags. Each part is compared with the
content from the last sync (`base` keeps it):
- a part changed on one side only: that side's part is taken;
- **tags** changed on both: tags added on either side are kept, tags removed on either side are removed;
- **faces** changed on both: combined the same way, face by face; the same face given two different names asks;
- **edits** changed on both, differently: asks;
- "the file was removed" means all three parts became empty (that is how the app resets a photo), so it is
  handled by the same rules and is not a deletion question.

The combined result is the same whichever device works it out, so two devices doing it at once agree.

**While a question is open** the photo keeps its own version on each device, the storage keeps the version it
has, and nothing about that photo syncs. Everything else carries on. The question shows both versions with the
device name and the time of the change. The answer is itself a change record that replaces both versions, so it
reaches every device; the version not kept goes to the holding folder of each place that had it. If the same
conflict is answered on another device first, the question here goes away.

When the records hold several versions and what this device has is one of them, "theirs" means the others. If
those do not agree with each other either, it means the version that is in place on the storage (known by its
stamp, else by its content; an empty place means "deleted" when one of the versions says so). A device that
cannot tell which one is meant leaves the path for now and changes nothing.

## 9. Deletions, holding folders and the two guards

**On a device.** What a sync removes or replaces moves to `<library>/.fotothiki-held/incoming-storage/` and
becomes a normal batch when the sync ends. It shows in the existing holding-folder window with restore, and is
emptied after 30 days by `core/held.py`. Storage sync uses its own folder there so that it never seals or
disturbs a batch the computer-to-computer Sync is filling.

**On the storage.** What a sync removes or replaces moves to `.fotothiki-storage/held/<UTC time>_<device id>/`
with its path. Each sync has its own batch, so two devices never write into the same one. A batch gets a small
marker file (`.closed`) when it is closed; a library file of that name at the top is held as
`.closed.2.fotothiki-held`, so the marker never takes the place of a held file.
- Emptying: any device, at the end of a sync, removes batches older than the set days. The age is taken from the
  storage's own clock: the date the storage gave the batch's marker, against the date it gives a file written
  just now. A device with a wrong clock therefore cannot empty a batch early. Each device looks at most once a
  day. The marker holds the days the closing device promised; a batch is kept for the longer of that and the
  emptying device's own setting (30 when the marker holds none), so a device set to fewer days never shortens
  what another was promised.
- "Empty now" removes only the batches the owner was shown, and only after checking again, on the storage
  opened for it, that its `format.json` names this device's library.
- A batch whose sync never closed it (its device was lost in the middle) has no marker and is never emptied as
  it is: the dates of the files in it are their own, and a photo from 2019 keeps its date when it is moved
  there. When the batch's name says it was begun more than a day ago, the device that looks gives it its marker,
  and its days start then. If the batch's own sync was only slow and puts more into it, it writes the marker
  anew when it ends, so everything in the batch gets its full days.
- This removal is the only place files leave the storage for good. It lives in `core/held.py` next to the
  existing code, and refuses any path outside `.fotothiki-storage/held/`.
- The connector handed to the sync engine cannot delete library files at all (section 13).

**Guard 1: a missing or empty side is not a deletion (invariant 10).** The sync stops with a message, changing
nothing, when:
- the library folder is not there, is not a folder, or its drive is away;
- the library folder is empty although the last sync knew files in it;
- `format.json` is missing on the storage, or names another library.

A folder inside the library that cannot be read counts as unknown, never as deleted (section 5). A file that is
missing on the storage although the records say it exists is never a reason to delete it anywhere; it is
reported, and a device that has it sends it again.

**Guard 2: big deletions ask (invariant 11).** If one sync would remove more than the limit of photos (50 by
default, a setting), in either direction, those removals are held back as one question ("320 photos in
2024/Crete were deleted on Laptop. Delete them here too?"). Everything else in the sync carries on. Videos and
other files count like photos; settings files do not count (they have a question of their own, below).
Removals made here that leave the device without a single photo are asked about however few they are: folders
(or settings files) alone are not a library.

**Guard 2 for settings files: many photos that lose only their settings.** A settings file that is gone while its
photo stays looks like a reset photo. When one sync would remove those of more photos than the same limit, in
either direction, they are held back as a question of their own (`lost_settings`); everything else carries on.
"No" returns them from the side that still has them to every device, and to the new place of a photo that was
moved meanwhile. Settings files that go together with their photos belong to the big deletion, and an answer to
one of the two questions is never taken for the other. Not asked: a photo that has other settings at its new
place. Up to the limit it is a reset, as before.

**Guard 3: a library that went back in time.** If many files changed and their dates are *older* than at the last
sync, the library was probably restored from a backup. Sending that up would replace newer edits everywhere.
Above the same limit, those changes are held back as one question. Settings files count here, a photo and its
settings file as one: an older settings file sent up replaces newer edits.

**Freeing space and turning sync off (invariant 7).**
- "Don't keep on this device" removes a local file only after the storage's content was shown, just then, to
  be the local file's: a matching stamp is not enough, because this is the one removal that leaves no holding
  copy. The proof is the storage's own tag when it is the MD5 of the content and equals the MD5 of the local
  file (S3 and the like, for a file sent in one piece); otherwise the storage's file is read back whole and
  fingerprinted; a file for which neither works stays. The removal is a function in `core/held.py` that takes
  the stamp read with that proof, asks the storage for it once more, and nothing else.
- Turning sync off deletes nothing, here or on the storage. Removing the storage copy is a separate action that
  asks first and also lives in `core/held.py`.

## 10. First upload and joining (#5)

**Empty storage.** The device writes `format.json` (refusing if one appears meanwhile), then uploads folder by
folder as a normal sync in which everything is "new here". Records are written every few hundred files, so
pause, quit, power loss or a dropped connection continue where they stopped. A finished file is never sent
again: on S3 an upload in parts continues from the last finished part; on SFTP from the bytes already there.
Changes made meanwhile are picked up by the next walk.

**Continuing a large upload.** A file of 16 MB or more whose upload was interrupted continues from what the
storage still has of it (S3 and SFTP; a WebDAV upload starts again). The bytes that are already there are only
worth as much as the promise that they came from this very file, so three things guard it:

- The storage keeps an unfinished upload under a name made from the device, the file's fingerprint and the
  file's date. Other content, or the same photo saved again, never continues an older upload. For that the
  file is fingerprinted before it is sent, not while.
- When an upload ends because the file changed while it was read, no unfinished upload of that device is
  continued any more (the name gets a new part).
- An upload that was continued is read back from the storage and compared with the file before it counts. If
  it is not the file, it goes to the storage's holding folder and the file is sent again from its start.

**Storage already has the library.** The device has no `base`, so it compares:

| Here | On the storage | Result |
|---|---|---|
| file | same content | recorded as agreed; nothing transferred |
| file | not there | uploaded (if the records say it was deleted elsewhere within the last year: asked, in one question). Only once every record file on the storage has been read: while one cannot be, the file waits and the device stays "joining", because the unread file may hold its deletion |
| not there | file | downloaded, if this device keeps that folder |
| file | different content | conflict, by the rules of section 8, with nothing as "last synced content" |

Nothing on the device is deleted or replaced by a join.

## 11. A sync that is killed (invariant 4)

A change on the storage and the record that describes it cannot be made in one go, so the order is fixed: the
step on the storage first, then (in one database transaction) the note of what its record will say, then the
record file, then `base`. A sync that is killed anywhere starts again by writing the records still waiting,
finishing local steps the journal names, and comparing everything anew: where the storage and the device already
agree, it only writes that down. Where the table below says "the journal says so", that comparison is how.

| Killed during | Left behind | The next sync |
|---|---|---|
| reading records | nothing changed | reads again |
| the walk or the plan | nothing changed | starts over |
| an upload (S3) | an unfinished upload in parts, invisible | continues it, or cancels it when the file changed; old ones are cancelled at the end of each sync |
| an upload (SFTP, WebDAV) | a partial file in `staging/` | continues or removes it; it never had the real name |
| after an upload, before its record | the file is on the storage, no record | the journal says so: checks the file, writes the record |
| replacing: old moved to `held/`, new not yet put | the path is empty for a moment | the journal says so: puts the new one. Other devices that ask meanwhile find nothing and try again later |
| a move on S3: copied, source not yet removed | the file is in both places | removes the source after checking the copy |
| a download | a temporary file next to the target | removed or continued; it never had the real name |
| replacing here: old moved to holding, new not yet renamed | the path is empty; the new file is complete under its temporary name | renames it into place |
| writing a record file | the upload is all-or-nothing, so the file is there or not | writes it again under the same number if it is not |
| after the record, before `base` | record written, database behind | sees its own record and updates `base` |

If the device is lost for good in the middle (journal and all), the storage may hold a file without a record,
a replaced file whose record still names the old version, or a path that is empty while its old version sits in
`held/`. None of this loses content. **Check storage** (a full listing compared with the records, also offered
as a button) finds each case: a file without a record is adopted as new; a path whose content does not match
its record is recorded as that content, replacing the recorded version; an empty path whose version is in
`held/` is put back. Any device that downloads always checks the fingerprint, so a mismatch is never copied
onward as if it were the recorded version.

How the check is built (`check.py`): it lists the whole storage once and reads a file only when its stamp is
not the one in its record. It never deletes, replaces or moves anything on the storage and changes nothing in
the library folder; what it finds goes out as ordinary records. A file is put back only out of a holding batch
whose sync has ended, or one begun more than a day ago, because an open batch may belong to a sync that is
removing that very file right now. When the holding folder does not have the file but the checking device
still has exactly that version, the device uploads it again. Otherwise the path is reported as missing, and no
device takes a missing file for a deleted one. A sync itself never repairs these cases; it leaves the path and
says why. One case the check cannot see without reading every file: a file whose stamp matches its record but
whose content does not (a storage that damaged it silently).

## 12. Two devices at the same moment (invariant 6)

- Records and index files: one writer each, so nothing to collide. A device never changes another device's files.
- The same new name: the second upload is refused; that device reads the new record and plans again.
- The same file replaced by both: each checks the stamp before moving the old version away. The slower one
  finds a stamp it did not expect, stops that step, reads the records and plans again: now a conflict found
  before anything was written. If both get through the check in the same instant, each moves aside whatever it
  finds, so the storage ends with one version in place and the others in `held/`; both write records naming the
  same `prev`; every device sees two current versions and the rules of section 8 apply. Nothing is gone.
- One moves a file while the other replaces it: the same check; the worst outcome is again two records for one
  path, with every content still in place or in `held/`.
- A device asleep in the middle of a sync wakes up and carries on. Each step it takes checks first, so
  it cannot push through a plan that is out of date.

## 13. The connector (#3)

One small interface, in `core/`, no Qt:

```
stat(path) -> size, stamp, date | None
list(folder) -> names with size, stamp, date        (one level; S3 can also list everything under a prefix)
read(path, start=0, end=None) -> bytes in pieces
write(path, source, size, only_if_absent=False, only_if_stamp=None, resume=None) -> stamp
move(src, dst, overwrite=False)
copy(src, dst)                                       (inside the storage; used for holding copies on S3)
delete(path)
abort_unfinished(prefix)                             (S3 uploads in parts)
abilities -> what this storage can refuse, whether its moves are one step, how it reports dates
```

- Errors are a small fixed set with plain sentences: wrong login, not found, already there, changed meanwhile, no
  space, connection lost, not allowed. A connector builds its own messages; it never passes on the library's raw
  error text, a URL or a header (invariant 9).
- Large files go in parts and continue after a dropped connection: S3 uploads in parts (16 MB), SFTP continues
  from the bytes already written, downloads everywhere continue from where they stopped. Plain WebDAV cannot
  continue an upload, so a dropped WebDAV upload of a large file starts again.
- Dropped connections and "slow down" answers are retried with growing pauses; a transfer that keeps failing is
  left for the next sync.
- **Test connection** checks the login, that the folder can be written, and what the storage can do: refuse an
  upload when the name exists, refuse a move onto an existing name, what it reports as a file's date. It works in
  a scratch folder under `.fotothiki-storage/` and cleans up after itself.
- **SFTP set-up, approved by the owner on 2026-12-14 and built.** [Desktop and phone mockup](../../mockups/sftp-folder.html).
  After the server identity and login checks, if Test connection finds the library folder missing and its
  parent exists, offer “Make the folder ‘library’ on the server” using the last name in the path. Only that
  click creates the one folder. Recheck the parent and path first, never replace an existing entry, and
  repeat Test connection before enabling Next. Editing the connection details clears the offer. If the
  parent is missing, ask the owner to choose an existing parent or create it first. Other errors, including
  access denied, keep their usual messages. The connector and automatic sync never create the library folder.
- **The sync engine never gets the raw connector.** It gets a wrapper whose `delete` works only inside
  `.fotothiki-storage/` and never inside `held/`, and whose `write` and `move` never overwrite a library file.
  Emptying `held/` is done by `core/held.py` with its own wrapper that works only inside `held/`.

Backends:

| Backend | Built on | Notes |
|---|---|---|
| Folder on this computer | the standard library | first; the test double for everything, and useful for a NAS mounted as a folder |
| In memory | nothing | tests only: can drop the connection after N bytes, refuse a write, give a stale listing, round dates to 2 s, fail at the Nth call |
| S3 | a small client of our own over Python's built-in HTTP library | request signing, listing, uploads in parts, conditional uploads; no SDK and no extra library, so it also fits in the phone app |
| WebDAV | the same built-in HTTP library | `PROPFIND`, `PUT`, `MOVE` with `Overwrite: F` |
| SFTP | `paramiko` | uses the app's own SSH key and host-key check (`core/sshsetup.py`); needs compiled cryptography code, so it is the one to prove on Android (#12) |

Each new library gets a licence check against GPL-3.0-or-later, an entry in `THIRD-PARTY-NOTICES.md` and a
place in the packaged builds. Logins are kept by `core/secrets.py` under new names and are handed to a
connector in memory only.

Two rules of the connector's own (review #29, #32). A folder that holds, lies inside or is the app's own settings
folder, cache, the owner's `~/.ssh` or `~/.gnupg`, or the secrets file is refused as a library
(`core/protected.py`, checked in `library_folder`), and the scan leaves those paths out even if such a folder was
chosen before. A WebDAV address that starts with `http://` is refused, "Test connection" included, until the owner
has accepted that the login travels unprotected (`WebDavAddress.plain_http_ok`; a storage saved before this setting
keeps working). Redirects are never followed, so a login is never sent to another host or from https down to http.

## 14. What each device keeps (#9)

- `base` marks every path as kept here or not. The walk ignores files that are not kept, so their absence is
  never read as a deletion.
- Settings files are kept for the whole library on every device (they are small and arrive inside the records),
  so tags, faces and edits can be seen and changed for photos whose originals are not here.
- A photo that is not kept shows from its thumbnail and preview and is downloaded when opened at full size,
  zoomed to 100 % or exported.
- Freeing a folder follows section 9.

**One limit.** A computer that does not keep everything must not also run the computer-to-computer Sync on that
library: Unison would see the missing originals as deleted and remove them from the other computer (into its
holding folder, but still). So on a computer that uses the computer-to-computer Sync for this library, "Keep
chosen folders" and "Previews only" are not offered, and the app says why; and a computer that keeps only part
of the library cannot set up the computer-to-computer Sync for it. Computers that keep everything can use both.
(Decided by the owner, 2026-12-12.) "Only part" means folders not kept, "Previews only" (also with no folder
unticked) or photos shown from previews, and it stays so after storage sync is turned off, which brings nothing
back. The rule covers the same folder, a folder inside or around it, and the drive's library; both managers check
it, and the computer-to-computer Sync checks it again right before it changes anything.

## 15. Living next to the computer-to-computer Sync (invariant 13)

Someone may sync two computers directly at home and use storage for the phone. Both work on the same folder.

- **A change that arrives twice is one change.** A photo edited on computer A reaches computer B through Unison
  and again through the storage. B's storage sync finds its file already has the content the record names:
  "both changed, same content", nothing to do. Unison compares content too, so the reverse is also quiet.
- **Deletions agree.** Whichever sync removes a file first puts it in that computer's holding folder; the other
  sync then finds it already gone on both sides.
- **One list of what never syncs,** shared by both, so neither carries the other's working files.
- **The device's database is outside the library,** so Unison cannot copy one computer's sync memory to another.
- **Running at the same time.** In the app the two never run together: one waits for the other. But the other
  computer can start Unison here without this app knowing. So storage sync checks every file again right before
  it changes it, hashes a file while uploading it and drops the upload if the content changed underneath, and
  uses its own `incoming-storage` holding folder.
- **A conflict open in one is visible to the other.** If the owner answers it on the Sync page, the storage sync
  sees the chosen content and the question goes away, and the other way round.
- **Not possible together:** a computer that keeps only part of the library (section 14).

## 16. The safety rules, where each is enforced and how it is tested

| # | Rule | Enforced by | Test |
|---|---|---|---|
| 1 | Originals are never modified in place | Files are only ever written under a temporary name and renamed in; a changed file is a new version, the old one moves to a holding folder | Every test run fingerprints every original before and after; a changed fingerprint without a holding copy fails |
| 2 | Nothing disappears without a 30-day holding copy; only `core/held.py` deletes for good | The engine's connector wrapper cannot delete or overwrite library files; local removals go through one "move to holding" function | **Content conservation**: after every step of every simulated run, each content that existed before still exists on a device, on the storage or in a holding folder. Plus: the wrapper raises on a forbidden delete; a search of the sync code for delete calls outside `held.py` |
| 3 | Nothing is overwritten silently | Three-way plan; `prev` in every record; stamp check before every replace | Two and three devices changing the same file in every order: always a question or a documented combination, never one version quietly gone |
| 4 | A killed sync leaves everything consistent | Journal; every step repeatable | Kill tests: fail at the Nth storage call and the Nth local file step, for every N, then sync again and compare with an unbroken run |
| 5 | A partial file is never taken for a complete one | Temporary names; uploads in parts; size and fingerprint check before a file counts | Drop the connection after every possible byte count; no partial file ever appears under a real name |
| 6 | Two devices at once never lose changes or the index | One writer per record file; `prev`; refusing writes | Interleave two devices' storage calls in every order for small scenarios, and randomly for large ones |
| 7 | Sync off, or freeing a folder, never removes the only copy | Freeing needs a fresh proof from the storage; off deletes nothing | Free a folder with a storage that lies, is stale or drops out: nothing is removed. Turn off: both sides unchanged |
| 8 | Sync off: no storage code runs, no connection | No timer, worker or connection exists until sync is turned on. The app does import the manager and the sync core (the pages use their names), but no connector and no network library; the settings file is read to know sync is off. The one exception is the owner's own "Test connection" in set-up | With sync off, the manager has no timers and opens neither a storage nor its database (`test_off_contacts_nothing`, `test_off_makes_no_timers_until_turned_on`) |
| 9 | Logins never appear in a command line, log, error or snapshot | Connectors make their own messages; logins live in `core/secrets.py` | A marker login is used in every test; afterwards every log line, error text and file written is searched for it |
| 10 | A missing or empty side is not a deletion | Guard 1 | Sync with the folder gone, emptied, its drive away, an unreadable subfolder, a wiped storage, another library's storage: nothing is removed anywhere |
| 11 | A big deletion asks | Guard 2 (and 3) | Delete 51 photos: held back and asked; 50: goes through. The settings files of 51 photos gone, the photos not: asked (`tests/test_storagesync_lost_settings.py`). Restore an old copy: asked |
| 12 | A device's database is not trusted after a restore or clone | Number check and refused record write (section 4) | Copy a device's database to a second device; roll one back: both end up joining again, nothing lost |
| 13 | Both kinds of sync on one library stay safe | Section 15 | Real Unison and storage sync on the same folders in every order, and Unison started in the middle of a storage sync |

## 17. Test plan

All of it in `core/`, without a display.

1. **The fake storage** (in memory) with every fault it can be told to make, and the folder backend. One set of
   connector tests runs against every backend, the real ones in throwaway containers (MinIO, an SFTP server, a
   WebDAV server). Never against real storage.
2. **A device simulator**: two and three devices, each with its own library folder and database, one shared
   storage. Scripted cases: edits on both; rename on one and edit on the other; delete on one and edit on the
   other; the same face named twice; offline for a long time; clocks hours apart; dates rounded to 2 s; names
   that differ only in case or accent form, with a simulated case-blind device.
3. **Kill tests** (rule 4) and **byte-drop tests** (rule 5), for every N.
4. **Random runs** with `hypothesis`: random sequences of device actions (add, edit, tag, move, rename, delete,
   restore from backup), syncs, kills and answers to questions. After each step: content conservation and the
   other rules. At the end, after everyone has synced and every question is answered: all devices that keep
   everything hold the same files with the same content, and so does the storage.
5. **Interleaving tests** (rule 6): the storage calls of two syncing devices in every order for small cases.
6. **With Unison** (rule 13).
7. **Size**: a made-up library of 100,000 small files; the time of a sync with nothing to do, and memory, are
   measured and kept in the test as limits.

## 18. Where the code goes

```
core/storage/           connectors: base.py (interface, errors), folder.py, memory.py (tests), web.py (small HTTP client),
                        s3.py, webdav.py, sftp.py
core/storagesync/       layout.py (names, format), records.py (entries, current versions, index files), state.py (the database),
                        scan.py (the walk, fingerprints), merge.py (settings files part by part),
                        steps.py (the safe steps of sections 6 and 9: the only way the engine reaches a storage),
                        engine.py (one sync: checks, plan, guards, carrying out, joining), check.py (Check storage)
core/neversync.py       the names no sync copies, shared with the computer-to-computer Sync
core/storage_config.py  the per-device settings (which storage, what is kept, the limits), like sync_config.py
core/held.py            gains: a named incoming folder, emptying the storage's holding folder, freeing a local copy with proof
storagesync.py          the Qt manager, following sync.py's relay pattern: the only thing the screens talk to
ui/storage_page.py      the Storage view of the Sync page; ui/storage_format.py its words
ui/storage_setup.py     set-up, "Log in again", the summary before a join
ui/storage_dialogs.py   questions, the storage's holding folder, settings, Check the storage, the confirmations
```

## 19. Open points

Decided by the owner (2026-12-12): plain files without encryption; one library folder per device; everything in
that folder syncs; big deletions ask (guard 2); a library that went back in time asks (guard 3); faces combine
and only one face with two names asks; a photo moved to two places asks; keeping only part of the library is
not offered on a computer that uses the computer-to-computer Sync (section 14).

Still for the owner:
- How the app names two features that are both "Sync" (with the desktop mockups).
- How the new questions look: a big deletion, a library that went back in time, a move to two places, one face
  with two names (with the desktop mockups).

Left for later:
- Continuing an interrupted WebDAV upload of a large file (Nextcloud has its own way).
- Cancelling unfinished uploads (S3 parts, WebDAV staging files) at the end of a sync needs their age first:
  without it, one device would cancel an upload another device is in the middle of. Not done until then.
- WebDAV cannot make "remove this folder only if it is empty" one step: a file another device puts into the
  folder in the few milliseconds between the look and the removal would go with it. The device that uploaded
  it still has it and "Check storage" sends it again. The removal is refused whenever the server names
  anything at all inside the folder, also a name the app cannot use.
- A WebDAV server may let two writers of one new name both through (Apache does when they arrive together).
  The connector finds that out in Test connection and looks first; the gap that remains is the one section 12
  already accepts.
- SFTP, on a server without OpenSSH's `posix-rename`: replacing one of the app's own small files is three
  steps (old one aside, new one in, old one removed). A connection lost in the middle leaves the name empty and
  the old file under a `.fotothiki-old` name in the staging folder, which no clean-up removes. Library files
  are not touched by this: a sync never writes over one (section 12).
- SFTP cannot open a file "without following a link": the connector looks first and then opens. Someone who
  can already write on the server could swap a file for a link in between; that person can read the files
  anyway.
- SFTP servers do not say "the disk is full" in a way a program can rely on; the connector guesses it from the
  server's answer and otherwise reports a plain failure.
- SFTP dates are whole seconds, so two versions of the same size stored within one second look alike to the
  "still the same file?" check, as on WebDAV servers with weak tags. What such a check lets through goes to
  the holding folder, not away.
- "Forget this device": removing the records of a device that will never sync again. Until then they stay; they
  are small and an index covers them.
- Encrypting the storage copy: decided against for now; `format.json` leaves room for another layout.


## 20. Where the code stands (2026-12-12)

Built and tested, without any screen yet:

- The connector interface, the folder storage, the in-memory test storage with its faults, S3, WebDAV and
  SFTP (each tested against a real server in a throwaway container: MinIO, Apache, OpenSSH).
- Layout, change records and the rule of current versions; settings files combined part by part.
- The safe steps on the storage, and the wrapper that is the engine's only way to a storage.
- The device database, the walk, and one whole sync: checks, reading records, the plan, the guards (missing or
  empty side, big deletions, a library that went back in time), carrying out, records, the end of a sync.
- Joining (empty storage, or a storage that already has the library), and joining again after the device's own
  data turned out to be older than, or a copy of, what the storage has seen.
- Conflicts as questions with answers that reach every device; one question for photos deleted elsewhere.
- Moves made on one device applied as moves on the storage and on the other devices.
- Moved on one device and edited on the other: both apply. Moved to two places: asks which place.
- Holding folders on the device and on the storage; the storage's is emptied at the end of a sync, 30 days
  counted by the storage's own clock.
- "Check storage" (the function; its button comes with the screens).
- The per-device settings file (`core/storage_config.py`): which storage, the library folder, the limits; the
  logins go to the system keyring through `core/secrets.py`, never into the file. A folder storage that is the
  library folder, inside it or around it is refused.
- One sync of a device at a time.
- A large upload that was interrupted continues where it stopped (section 10).

How it is tested: every step and a whole busy sync are stopped dead at every storage call and at every change
to the library folder, on a storage that renames and on one that copies and deletes like S3; three made-up
devices do random things, sync in random order, are killed, and sync in the middle of each other's sync. After
every single sync nothing that existed may be gone, and at the end all devices and the storage must hold the
same library. In one more test the other device runs a whole sync between every two storage calls of the first.
Two devices also sync a day's changes, a conflict and a removed folder through the real S3, WebDAV and SFTP
test servers, where a 40 MB upload is also killed and continued. Two computers that sync with each other
through the real Unison and each with a storage run the two kinds of sync in every order, with a conflict
answered in either of them, and with Unison started at every point of a storage sync, also when it brings
newer work than the storage has (section 15). Breaking a safety rule in the code on purpose must make a test fail.

For the screens (2026-12-12):
- **A look that changes nothing** (`Engine.look`): everything a sync does up to its plan, and then the numbers
  instead of the work. A computer that joins a library shows them and waits for "Start". The fingerprints a
  look takes are kept, so the sync that follows, or a comparison that was interrupted, does not read the files
  again: a fingerprint holds for a file that was already old when it was taken and has the same size and date.
- **Changes waiting** (`Engine.look_here`): a look at the library folder only; the storage is not asked.
- **Progress**: what a sync is doing, how many files and bytes are done, and which file is on its way.
- **Moved more than once.** The records of each move are followed to the place where the file is now: the file
  is moved there in one step, and settings edited elsewhere follow the photo there. When the photo is gone at
  the end of its moves, its settings are treated like those of any deleted photo.
- **"No" to the two big questions.** A big deletion can be answered "No, put them back": what one side deleted
  returns from the other, the photos' settings files with them. A library that went back in time can be
  answered "Get the newer ones back": the storage's versions come down and the older ones go to the holding
  folder. An answer counts only for the very set of files it was given for.
- **A folder on the storage that holds other files is not joined** (`Stopped`, `not_empty`), so the sync never
  takes in or touches files that are not its own.
- **Restore from the storage's holding folder** (`held.restore_storage`): the held file is copied back to this
  device, never over a file that is there, and the storage is not changed. The next sync sends it up as new.

- **Index files and cleaning up record files** (#index, 2026-12-13; `tests/test_storagesync_index.py`): written
  every 20 record files, a joining device starts from one, a device away for more than 90 days joins again, and
  a kill at every storage call while writing or cleaning up loses nothing and leaves a library a new device
  can start from.

- **Removing previews no photo uses any more** (2026-12-13): once a day, after a sync that read every record
  file there is, a device removes from the storage a preview that it has seen no current version use for 30 days
  (or the holding days, if longer) and whose file is that old by the storage's clock. So an original held when
  its preview fell out of use has left the holding folder first, and a preview made for a photo this device has
  not read about yet stays. Only paths `layout.preview_fingerprint` recognises can be removed
  (`EngineStorage.drop_preview`). A preview needed again is made again from the original.

- **Several transfers at a time** (2026-12-13; `Engine(transfers=4)`, `tests/test_storagesync_parallel.py`):
  each upload and download is split in three. Getting ready (checks, the journal note, the temporary name) and
  finishing (the real name, the database, the record) stay on the sync's own thread, one step at a time; only
  the bytes move on up to four workers. No worker touches the database (SQLite refuses it anyway) or gives a
  file its real name. An upload that may continue an interrupted one is done whole on the sync's thread, as it
  needs the database while it moves. Pause lets running transfers end and finishes them as usual; an error or
  a kill waits for them and finishes none. Four at a time ends exactly where one at a time does (random
  libraries), and a kill at every storage call loses nothing. Every connector may be used from several threads
  (`storage/base.py`); the test storage runs its hooks outside its lock so a hook can run another device's sync.

- **Desktop inventory and progress** (#29). Once the library ID matches, the desktop reports
  **Connected**. After file transfers it reports checks for previews, thumbnails and viewing copies,
  then **Finishing sync**. A minute without a progress update logs the phase and count, without a path.
  An automatic run can skip the inventory when the record cursors match a completed pass. When it
  does check, it can reuse listings less than a day old and check missing names individually.
  A new **Sync now** pass checks storage again to repair missing copies. An interrupted pass can
  reuse completed trees with the same inventory ID. SFTP lists up to four two-digit hash folders
  concurrently and saves a checkpoint every 32 completed folders. The sync thread owns the SQLite
  metadata. These listings only guide creation of browsing copies and never authorize deletion.
  See `Engine._viewer_inventory`, `Engine._list_viewer_shards` and `tests/test_storagesync_backfill.py`.

- **Browsing copies several photos at a time** (2026-12-17, issue #25; `Engine._backfill_together`,
  `tests/test_storagesync_backfill_parallel.py`): the desktop renders the thumbnails, WebP display copies and RAW
  PNGs of up to `preview_workers` photos at once (half the cores, at most four, one per 4 GB of memory: a 24 MP
  photo takes about 450 MB while it renders) while earlier ones go up on `preview_uploads` workers (eight on the
  desktop: the copies are small, and at 52 ms a request eight go twice as fast as four; the engine's own default is
  as many as `transfers`). Each photo takes the same steps as one at a
  time, in the same order: the paths of one fingerprint one after the other (they share names, so nothing is
  rendered twice), the copies of one path one after the other, each looked at again on the sync's thread right
  before its create-only upload starts on a free worker. Workers only render (no database, no storage) or upload;
  the checks, the summary and what is known to be there stay on the sync's thread. At most eight rendered
  photos (twice the uploads, if more) and about 64 MB of their copies wait for an upload. Measured on a 256-photo
  synthetic library over SFTP with a 52 ms round trip: 1,914 photos an hour one at a time, 16,799 with four
  renders and eight uploads (`PHASES-25.md`). Pause and errors start
  nothing new: running uploads end and count, running renders end and are dropped, and the next sync sends only
  what is missing. One worker and one upload is the old loop on the sync's thread; `FOTOTHIKI_PREVIEW_WORKERS=1`
  asks for that on the desktop. The result is the same files, byte for byte, and the same counts as one at a time.
  The owner's choice in Storage sync settings, "Copies for the phone: Quickly · up to N photos at a time / Gently ·
  one photo at a time" (`gentle_previews` in this computer's `storage.json`, approved from
  `mockups/preview-speed.html`), lowers the renders to one through `Engine.preview_limit`. That is read before
  each render starts, so a change applies during a sync. Uploads stay at eight: they cost the network, not the
  processor (7,061 photos an hour at 52 ms, about one core and 600 MB). The choice is not shown on "Previews
  only", which makes no copies, or where N is 1.

- **A folder moved to two places asks once** (2026-12-13): the photos of one folder that two devices moved to
  the same two places are one question ("12 photos moved to two places", on the same card, "Keep them in …");
  its answer is given to each photo (`storagesync._one_per_folder`). The engine still keeps one question per
  photo, so a photo moved differently from the rest of its folder is asked about on its own.

- **Photos shown from previews on a computer, and "Previews only" there** (section 14, approved mockup
  storage-sync.html section 9; 2026-12-13). A computer that keeps chosen folders or previews only keeps previews
  (`keep_previews`). `core/cloud.py` holds which library paths show from which preview; the folder scan, the
  folder tree, `decode.load_source` and the thumbnails ask it, so the grid, the viewer and the editor work on
  such a photo unchanged (a file really at the path always wins). Folders with none of their photos here and
  the tiles of such photos carry a cloud. Opening one brings its original into the cache
  (`StorageSync.fetch_original`) and the viewer reads it again from that. Export and Share bring missing
  originals into the same cache, one at a time, before rendering. The cache uses the preview's fingerprint
  and the library path so a different photo with the same name cannot reuse the old copy. The progress line
  shows which original is on its way. Cancel stops further requests. If sync is off or a fetch fails, the
  app uses the available originals and names the photos it left out and why. It never substitutes a preview.
  `originals.trim_fetched` removes the least recently accessed cached originals first above 4 GiB,
  skipping files in use. Access updates preserve the modification time used as a fallback photo date.
  Tests cover both actions in `tests/test_storage_desktop_previews.py` and cache trimming in `tests/test_cloud.py`.
  "What this computer keeps" offers "Previews only" (greyed with "Chosen folders" where
  the Sync between computers is used), with an estimate of about 5 MB a photo. Tests: `tests/test_cloud.py`.
  When a device that keeps previews joins a different library, the settings files of photos it does not have
  go to the holding folder first: they were the old library's, and sent on they would land on whatever photo of
  the new library has the same path. The same library on a copied storage keeps them.
  Built on the phone first: `core/preview.py` makes a preview; the engine makes the missing ones for originals
  it has, but only while some device's `device.json` says it keeps previews, and brings them to a device with a
  previews folder (outside the library), which also keeps every settings file; `Engine.fetch_original` brings
  an original when it is needed in full.

- **Thumbnails with edits** (`thumbs/`, 2026-12-13). Made and brought only while some device keeps previews,
  in the same step as the previews. For every photo, its current settings file gives an edits code
  (`thumbnails.edits_code`, the token this computer's own thumbnails use); a device that has the original, or
  its preview, makes the missing `thumbs/<ab>/<fingerprint>[.<code>].jpg` (500 px, `storage_thumb`), so a
  phone that edits from a preview uploads the new one itself. A device that keeps previews brings those of the
  photos it shows from previews into `<previews>/thumbs/` and removes the ones no photo there uses. The phone's
  grid shows one when its code is the photo's current one, and draws from the preview otherwise. Thumbnails
  no photo shows any more leave the storage as unused previews do (30 days, and the file that old), removed
  only by a device that keeps previews, as it alone has every settings file. Tests:
  `tests/test_storagesync_thumbs.py`, `mobile/app/check_phone.py`.

Not built yet:

- The plan of one sync is held in memory as a short list per changed path, not in the database.
- On a computer, a photo that shows from its preview (or a folder holding one) cannot be moved, renamed or moved
  to the Trash: the app says so and points to "What this computer keeps" (`cloud.refusal`). It stays that way:
  no deletion or move is recorded for a file this device does not have (owner, 2026-12-13).
- A "Why" column in the storage's holding folder: a held file does not record whether it was deleted or replaced.
- The device a file comes from in the progress line, and an estimate of the upload time during set-up.

Keeping chosen folders (2026-12-13). A device has a list of library folders it does not keep
(`StorageConfig.skip_folders`, `Engine(away=...)`). The rule is one line in the plan: a path inside such a folder
that is not on this device needs nothing, whatever the storage or the last sync says about it. So nothing comes
down, and a file that is not here is never a deletion, also when the owner removed it by hand. A file that *is*
here inside such a folder syncs as any other, so a photo added there still goes up.
- Freeing (`Engine.free`, `held.free_local`): a file leaves the device only when it is exactly the version this
  device and the storage agreed on and the storage's content, checked just then (section 9), is that file. `free_local` checks the
  storage and reads the file's fingerprint again by itself, refuses links, paths outside the library and the
  holding folder, and is the only place a photo leaves a device without going to a holding folder. What cannot be
  shown to be safe stays, with the reason, and goes after the next sync.
- The manager frees after a sync, so what was only here is on the storage first.
- A computer that joins sees the free room on its disk next to what would come down, and is sent to choose
  folders when it does not fit.
- The limit of section 14 holds both ways: with the computer-to-computer Sync on this library the choice is not
  offered, and with folders not kept that Sync does not start.
- An answer to a big deletion or to a library that went back in time counts for the very files it was asked
  about (a fingerprint of the set), not for their number.

The desktop (2026-12-12): the manager runs a sync by itself a minute after changes stop, shortly after the app
opens and every few minutes, or only on "Sync now". It opens the database on the worker thread that uses it, and
loads the SFTP code only when SFTP is used, so with storage sync off nothing of it runs. A join, also "Join again"
and one that was interrupted, never copies before the owner has seen the summary and pressed Start. This
device's holding folder is cleared of what was held long enough once a day, before a sync and never while the
computer-to-computer Sync is at work. One test drives the real set-up window, the real manager and the real sync
through a first upload, a second device joining, and a question (`tests/test_storage_end_to_end.py`).
