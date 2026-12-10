# Upgrading from LR Light (1.x)

Fotothiki 2.0 is the new name of LR Light, which was a private program. If you used LR Light 1.x, this page
tells you what the new version converts, what it does not touch, and what you must do first if you use
Sync with more than one computer.

## Before you start

1. **Update every computer that shares a library, before the next Sync.** See
   [Sync between computers](#sync-between-computers).
2. **Make a precaution copy.** The conversion renames things and does not delete anything, but it is a
   change to your data. Before the first start of 2.0:
   - copy your settings folder (Linux: `~/.config/lrlight`; macOS: `~/Library/Application Support/lrlight`)
     to a safe place;
   - if you use Backup, run a last backup with the old version, or make sure a recent one exists;
   - for the photo libraries themselves, your normal backup is enough. The app renames only hidden folders
     inside them, not photos.

## What is converted, and when

The conversion is automatic. Nothing is deleted or overwritten. Where an old and a new thing both exist,
**both are kept** and the new one is used.

| What | Old name | New name | When |
|---|---|---|---|
| Settings folder | `~/.config/lrlight` (Linux), `~/Library/Application Support/lrlight` (macOS) | `fotothiki` in the same place | At start, before anything else |
| Cache folder | `~/.cache/lrlight`, `~/Library/Caches/lrlight` | `fotothiki` in the same place | At start |
| Window settings, mapped folders, favourites | Qt settings of `lrlight` | Qt settings of `fotothiki` | At start. The values are copied and the old ones stay. This happens only when the new settings are still empty. On Linux the file `lrlight.conf` in the settings folder becomes `fotothiki.conf`. |
| Saved passwords and keys | Keychain or keyring service `lrlight` | service `fotothiki` | The first time a password is needed. It is copied and the old entry stays. |
| Edits, tags, face names | `<photo folder>/.lrlight/` | `<photo folder>/.fotothiki/` | When the folder is first used, and in the background for every mapped folder that is connected, before a Backup and before a Sync. |
| Sync holding folder | `.lrlight-held` | `.fotothiki-held` | Together with the library |
| Unison state | `~/.lrlight-sync` | `~/.fotothiki-sync` | Before the first Sync |
| Backup repository folder on the server | `lrlight-backup` | stays `lrlight-backup` | Never renamed |
| Backup snapshot tag | `lrlight` | old snapshots keep it; new ones get `fotothiki` | Both are listed |
| Gallery upload key | one key for the server in your settings | a key per server address | The old key is still used for the address saved in `galleries.json`, and for no other server |

How the conversion handles clashes:

- If a new folder is missing or empty, the old one is renamed.
- If both exist and hold things, every file the new one lacks is moved across. A file that exists in both
  with identical contents is removed from the old folder. A file that exists in both with different
  contents stays in both places, and the new one is used.
- If a folder cannot be renamed (for example a read-only card), the app still reads its edits from the old
  place and writes new ones to the new place when it can.
- Symbolic links are not followed.

Environment variables that began with `LRLIGHT_` are no longer read. Use `FOTOTHIKI_` instead, for example
`FOTOTHIKI_CONFIG_DIR` and `FOTOTHIKI_CACHE_DIR`.

The command `lrlight` still works and starts Fotothiki, so existing launchers keep working. The Linux
installer replaces the old LR Light menu entry (see [install.md](install.md)). An old AppImage or app that
you installed yourself is not removed; delete it by hand.

### Turning the conversion off

Set `FOTOTHIKI_NO_MIGRATE=1` in the environment of the program to switch off every automatic conversion:
settings, cache, passwords, hidden folders and the Sync state. Use it if you want to look at things first,
or to run 2.0 against copies. With it set, 2.0 starts as a new installation and will not find your old
edits.

## Sync between computers

**Update every computer that shares a library before the next Sync.**

The old and the new version use different names for the hidden folders (`.lrlight` and `.fotothiki`,
`.lrlight-held` and `.fotothiki-held`) and for Unison's state folder. When 2.0 runs a Sync, it also
renames these folders on the *other* computer, over SSH, so that both libraries use the same names. If
the other computer is still running 1.x, then after that:

- the old program there no longer finds its edits, because they are in `.fotothiki` now;
- the old program does not know `.fotothiki-held` and, from its list of names to leave alone, would not
  skip it. That could make a later Sync started from the old computer copy the contents of the holding
  folder instead of leaving them alone. This follows from the names in the code and has not been tested.
- the other computer's face scan cannot be taken over, because the two versions differ.

So install 2.0 on every computer first, one after the other, and start the app once on each so it converts
its own folders. Then run Sync. A pair that was synchronised by 1.x is not treated as a first sync by 2.0;
Unison's archives are found again under the new state folder name.

If you sync with an external drive, plug it in and let the app start with it connected so its library
folders are converted. The drive's `.lrlight-held` is converted along with it.

## You cannot simply go back

Version 1.x cannot read the new folders. If you start an old version after the conversion, it will not see
your edits, tags or face names, and it will start to write new `.lrlight` folders beside the converted
ones. To go back, rename the folders back first, or restore from your copy. In a library folder, this
renames every `.fotothiki` folder to `.lrlight` and never overwrites an existing one (not tested on every
system, so try it on a copy first):

```bash
find . -type d -name .fotothiki -execdir mv -n .fotothiki .lrlight \;
```

Rename `.fotothiki-held` back by hand and `~/.fotothiki-sync` to `~/.lrlight-sync` as well. Restore the old
settings folder from your copy if you made changes in 2.0 that you want to drop.

## How to check that it worked

- Start 2.0 and open a folder you edited before. The edits show on the photos, and the sliders have your
  old values.
- In a photo folder, `.fotothiki` exists and `.lrlight` is gone. If `.lrlight` is still there, it holds
  files that differ from the new ones; look at them before you delete it.
- The People tab lists the people you named. The thumbnails and the face index come across with the
  cache folder. If the cache was lost, they are rebuilt from your files, which can take a while.
- Backup: the page shows the connection and your earlier snapshots. The backup password is found without
  asking again.
- Sync: the Sync page shows your other computer and the last sync. Do the preview first and read what it
  would change before you press anything.
- Shared galleries: the page lists your galleries. Upload one small test gallery if you want to be sure
  the key works.
- Help (F1) shows the version number, the licence and the copyright line.

If something is missing, do not delete the old folders. Everything the old version made is still there
unless you removed it yourself. Report the problem (see [CONTRIBUTING.md](../CONTRIBUTING.md)) without
attaching private photos.
