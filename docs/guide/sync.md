# Sync

[User guide](README.md) › Sync

Sync keeps your library the same on this computer, one other computer and one external drive, without a
cloud service in between. It needs [Unison](https://www.cis.upenn.edu/~bcpierce/unison/) and OpenSSH
(on Windows, Unison comes with the installer and OpenSSH is part of Windows). A sync with a Windows
computer is started from that computer. The details are in [Backup and Sync](../backup-and-sync.md). A sync is not a backup: a photo deleted on one
side is deleted on the other too (after you see the preview, and kept 30 days). Keep a [backup](backup.md)
as well.

## The Sync page

Press **Sync** on the left rail (the two arrows) and choose **Computers and drive** for Sync between
computers or **Storage** for [Storage sync](storage-sync.md). The page lists the places (this computer, the other
computer, the drive), whether each is connected and what each holds for 30 days, and a **Sync now** button
for each pair.

![The Sync page](../images/guide/sync-page.jpg)

**Settings** sets the library folder on this computer and on the drive, how many days deleted and replaced
files are kept, and the other computer.

![Sync settings](../images/guide/sync-settings.jpg)

## The first sync

The first time two libraries are synced, Fotothiki cannot yet tell whether a photo that is on one side only
is new there or was deleted on the other. So it asks which side is right today; the other side is made to
match it. Anything that side has extra, or in another version, goes to the holding folder for 30 days, not
away for good. You see the full list before anything happens.

![First sync: which side is right?](../images/guide/sync-first.jpg)

## Sync, step by step

### 1. Press Sync now: the preview

Nothing changes yet. The preview shows what would go each way: new files, changed edits and deletions,
with the full list of files and the total size and time.

![The preview of a sync](../images/guide/sync-preview.jpg)

### 2. Files changed on both sides

If the same file was changed on both computers, you choose which version to keep, or skip it for now.
Everything else can be synced without waiting for that choice. The version you don't pick goes to the
holding folder.

![Choosing between two changed versions](../images/guide/sync-conflicts.jpg)

### 3. Sync

Press **Sync**. Cancel is safe: what was copied stays, and the rest comes up again next time.

![A sync running](../images/guide/sync-progress.jpg)

### 4. Done

The page says what was copied, deleted (held 30 days) and skipped.

![After a sync](../images/guide/sync-done.jpg)

## The holding folder

**View** next to a place opens what it holds: each group of files, where it was, since when, and when it
goes. **Restore** puts the selected files back. **Empty now…** removes them for good, after asking.

![The holding folder](../images/guide/sync-held.jpg)
