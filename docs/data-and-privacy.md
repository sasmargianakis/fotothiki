# Data and privacy

This page lists what Fotothiki stores, where, and what can leave your computer. It was written from the
source code of version 2.0.0; the section on [the Android app](#the-android-app) from version 2.3.0; and
[Storage sync](#storage-sync), sharing through your web server and the Windows details from 2.4.0. If you
find a difference, please report it (see [SECURITY.md](../SECURITY.md) for anything that affects safety).

In short: the app does not collect usage data, has no telemetry and does not check for updates. It makes
network connections only for features you use: Backup, Sync, Storage sync, Shared galleries, and the
one-time model download. [Storage sync](#storage-sync) is off until you set it up; once on, it can run by
itself.

The network code in the desktop source is: the model download (`core/models.py`), the gallery client
(`core/galleryclient.py`), sharing through your web server (`core/web_share.py`), the storage connectors of
Storage sync (`core/storage/`, which talk to S3, SFTP or WebDAV inside the app, with no helper program) and
the SSH set-up (`core/sshsetup.py`). Backup and Sync run the programs `ssh`, `sftp`, `restic` and `unison`.
Setting up an SSH server or computer also uses `ssh-keyscan` and `sftp` (on Windows the app does this itself).

## Where things are stored

### Your photos and their hidden folders

| What | Where | Notes |
|---|---|---|
| Original photos | Your folders | Never modified. See the exceptions below. |
| Edits, including the applied preset look, crop, Remove spots, tags and face names | `<photo folder>/.fotothiki/<file name>.json` | One small JSON file per photo, in a hidden folder next to it. Deleting the `.fotothiki` folder removes the edits, tags and face names of those photos. |
| Panoramas | A new `-Pano.jpg` beside the first photo | Merged locally. The source photos stay unless you choose **Move to Trash**. Photos left out of the merge stay in place. |
| Sync holding folder | `<library root>/.fotothiki-held/` | Only where you used Sync or Storage sync. Also on a sync drive. |
| Exports | `<photo folder>/export/<size>/`, or the folder you choose | |
| Face names | In the same sidecar file, under `"faces"` | They move and sync with the photo. |

**The exceptions to "originals are never modified":**

1. **Delete.** When you delete photos or a folder, the app moves them (and their `.fotothiki` sidecar
   files) to the system Trash. It does not delete for good. If the Trash cannot take a file, for example
   on a drive with no trash folder, the move fails and the file stays where it is.
2. **Sync.** A Sync that you start copies, replaces and deletes files so that the two libraries match. What
   it deletes or replaces is first moved to the `.fotothiki-held` folder of that library and stays there for
   30 days (you can set 1 to 365). Files leave the holding folder for good only when their days are over
   or when you choose *Empty now*.
3. **Storage sync**, once you have turned it on, adds, moves, replaces and removes files here and on the
   storage (see [Storage sync](#storage-sync)).
4. **Moving and renaming** in the app change a file's folder or name but never its contents.

The code that deletes photos for good is all in one file, `core/held.py`.

Everything else the app writes goes to the hidden sidecar folders, the cache, the settings folder or an
export folder.

### Settings

Settings folder (override with the environment variable `FOTOTHIKI_CONFIG_DIR`):

| Platform | Path |
|---|---|
| Linux | `$XDG_CONFIG_HOME/fotothiki`, normally `~/.config/fotothiki` |
| macOS | `~/Library/Application Support/fotothiki` |
| Windows | `%APPDATA%\Fotothiki` |

It holds:

| File or folder | Content |
|---|---|
| `backup.json` | Backup server address, user name, port, the folders you marked and excluded |
| `sync.json` | The other computer's address and user name, the library folders, the hold time, when each pair last synced |
| `galleries.json` | The gallery server address and your default expiry and size |
| `shared_galleries.json` | The galleries you made: title, link, which photo became which uploaded name |
| `export_presets.json` | Your export size presets |
| `develop-presets/` | The Lightroom presets you imported, as the files they were, one folder per group. The preset library stays on this computer. The applied look travels with the photo’s edits. |
| `lens-choices.json` | Only if you used **Choose lens…** with **Use for every photo taken with this camera and lens**: the camera, the lens name in the photo and the lens you chose |
| `import_ledger.json` | What was imported from cards before, so the same card can be imported again safely |
| `ssh/` | The app's own SSH key (`id_ed25519`, without passphrase), its public key and `known_hosts` (see below) |
| `secrets.json` | Only on Linux or macOS, if no system keyring is used (see [Credentials](#credentials)) |
| `secrets.dpapi` (Windows) | Saved passwords and keys, protected for your Windows account |
| `storage.json` | Storage sync: the kind of storage and its address, bucket or folder and user name, the library folder, this computer's name, the folders not kept here, your limits and the last result. No password or key. |
| `storage-sync/state.sqlite` | Storage sync's memory: the paths, sizes, dates and fingerprints of the library's files, the contents of the settings files (edits, face names, tags), open questions, names of remote viewing copies and progress on interrupted inventory checks (a `.lock` file sits beside it) |
| `storage-sync/previews/` | Only on a computer that shows photos from previews: their previews, thumbnails and an index of them |
| `web-requests.sqlite` | Only if you shared through your web server: a digest and a random number for a request the server has not yet accepted |
| `fotothiki.conf` (Linux), `settings.ini` (Windows) | Window settings, mapped folders, favourites |
| `sync/unison/` (Windows) | Unison's state (see [Other places](#other-places)) |

On macOS the window settings, mapped folders and favourites are in a preferences file under
`~/Library/Preferences` instead.

### Cache

Cache folder (override with `FOTOTHIKI_CACHE_DIR`): Linux `$XDG_CACHE_HOME/fotothiki`, normally
`~/.cache/fotothiki`; macOS `~/Library/Caches/fotothiki`; Windows `%LOCALAPPDATA%\Fotothiki\Cache`.
Everything here can be recreated, so it is safe to delete, with the exceptions noted.

| File or folder | Content |
|---|---|
| `thumbs/` | Thumbnails of your photos |
| `faces.sqlite` | The face index, described below |
| `tags.sqlite` | Which photos have which tags, read from the sidecars |
| `duplicates.sqlite` | Fingerprints used by Find duplicates |
| `folder_sizes.json` | Folder sizes shown in the app |
| `models/` | The face models, if you ran `--fetch-models`. Deleting them means running it again. |
| `restic/` | restic's own cache |
| `other-scan/` | A copy of the other computer's face index, while you take it over |
| `fetched/` | Originals that Storage sync brought from the storage to show or export a photo not kept here. The app removes the least recently used copies first to stay within 4 GB. Files in use can temporarily take it over that limit. The originals on storage are unaffected. |

**The face index (`faces.sqlite`).** For each photo the app has looked at, it stores the photo's path,
size and date, and for each face it found: the frame around the face, a detection score, the name you gave
(or refused or hid), and an *embedding*. An embedding is a list of numbers that describes how a face looks,
so the app can tell whether two faces are probably the same person. The index also keeps one small JPEG of
one face per named person for the People list. The embeddings are not photos and cannot be turned back
into one, but they are personal data. They are kept only on this computer, in your cache folder. They are
not uploaded, not put in the sidecars, not backed up by the app and not included in a Shared gallery. They
are copied to another computer only if you use the *other computer's scan* feature below. Deleting the cache
removes them. The names you typed stay in the sidecars.

### Other places

| What | Where |
|---|---|
| Unison's state (archives of past syncs) | `~/.fotothiki-sync/unison`; on Windows `%APPDATA%\Fotothiki\sync\unison`. The app never uses `~/.unison`. |
| The app's SSH key and trusted server keys | `<settings folder>/ssh/`. The app never reads or changes `~/.ssh`. |
| Passwords and keys | See below. |

## Credentials

| Secret | Name in the store | Used for |
|---|---|---|
| Backup repository password | `repository-password` | Opening your restic backup |
| Gallery upload key, one per server | `gallery-upload-key@https://<server>` | Uploading to that gallery server |
| S3 access key and secret key | `storage-s3-access-key`, `storage-s3-secret-key` | Storage sync with S3 |
| WebDAV password | `storage-webdav-password` | Storage sync with WebDAV |
| Web server connection (address, library folder, access client ID and secret, share key) | `private-web-share` | Sharing through your web server |

The password of the backup server, of an SFTP storage and the login password of the other computer are
typed once to install the app's SSH key. They are not saved. Storage sync on SFTP logs in with that key and
saves no secret of its own.

Where the secrets go:

1. **macOS:** the Keychain, under the service name `fotothiki`.
2. **Linux:** the Secret Service (GNOME Keyring, KDE Wallet and others) through the `secret-tool` program,
   if it is installed and a keyring is running.
3. **Windows:** the file `secrets.dpapi` in the settings folder. Each value is protected with Windows' data
   protection (DPAPI), so only your Windows account can read it.
4. **Otherwise, on Linux and macOS:** a JSON file `secrets.json` in the settings folder. The app creates it so that only your
   user account can read it (permissions 0600). **It is not encrypted.** It can be read by your user
   account and by any program that runs as you, and it will be in any backup of your home folder.
   If you cannot accept that on a shared or unsafe computer, install `secret-tool` and a keyring, or do not
   use Backup, Storage sync and Shared galleries on it.

If the system store fails (for example no keyring is running), the app falls back to the file. The backup
dialog says where the backup password is kept ("the macOS Keychain", "the system keyring", "Windows'
protection for your account" or "a private file in the settings folder"). The gallery upload key goes to the same place.

Passwords are not put on command lines. They go to the helper programs through their input or environment.

## What leaves the computer, and when

Nothing leaves by default. There is no telemetry and no update check.

| Action | What is sent | To whom |
|---|---|---|
| `fotothiki --fetch-models`, or the installer or build scripts that call it | Two downloads of model files, from a fixed address on `github.com`. Each file is checked against a SHA-256 value built into the app. | GitHub |
| Shared galleries | See below. | Your gallery server |
| Backup | See below. | Your SFTP server |
| Sync | See below. | Your other computer |
| [Storage sync](#storage-sync) | Your library folder, and records about it | Your S3, SFTP or WebDAV storage |
| Share with **Send from: Web server** | The gallery title, expiry and size, and each photo's path in the library, fingerprint and a code of its edits, with your access client ID, secret and share key. Not the photo files. HTTPS only, no redirects. | Your web server |
| Take over the other computer's scan | See below. | Your other computer |
| The Android app | See [The Android app](#the-android-app). | Your storage |

### Shared galleries

When you share photos, the app renders each one with your edits and crop applied, and uploads three JPEG
files per photo to the gallery server you entered:

| File | Long edge | Quality |
|---|---|---|
| Download | 3840 px, or the full size if you chose Full size | 90 |
| View | 2048 px | 85 |
| Thumbnail | 640 px | 80 |

Smaller photos are not enlarged. Each JPEG carries an sRGB colour profile and the date the photo was taken
(so phones sort the pictures). **No other metadata is kept**: no GPS position, no camera or lens data, no
tags, no face names. The server also receives the gallery title, its date range, its expiry date and the
photo names (derived from the original file names without the extension), and your upload key.

The app accepts only `https://` addresses (plain `http://` only for `localhost` and `127.0.0.1`, for
testing). It does not follow a redirect to another address, so the key never goes anywhere else.

**Anyone who has the link to a gallery can view and download its photos.** There are no passwords for
viewers. The link contains a long random part that cannot be guessed, but anyone you send it to can pass
it on. Send links only to the people who should see the photos and use a short expiry. Each gallery is
deleted by the server after the expiry date, and you can delete it earlier from the Shared galleries page.
You are responsible for the server, its HTTPS certificate and its storage. See
[gallery-server/README.md](../gallery-server/README.md).

### Export

JPEG and WebP files exported on a computer carry an sRGB colour profile and **no camera data**: no GPS position,
no camera or lens, no date. They do carry one EXIF field that Fotothiki writes itself, *Software*, with the text
`Fotothiki export` and a 16-character code. The code is worked out from the photo's path, so that a later export
of the same photo replaces the earlier file and never one that is not an export. The path itself is not in the
file, but anyone who has two exports of the same photo can see that they belong together.

If you switch on *Write tags as keywords*, your tags for each photo are written into the file as XMP keywords
(`dc:subject`), and nothing else is added. This is off by default. Anyone who receives the file can read
those keywords.

### Backup

Backup is made by restic. restic encrypts and splits the data **on this computer** before anything is
uploaded, so the server sees only encrypted blocks. The server also sees how much you store and when.

- It backs up the folders you mark with *Include in backup*, with their contents. This includes the hidden
  `.fotothiki` folders inside them, so your edits, tags and face names are in the backup too. You can
  exclude subfolders.
- It always leaves out `.DS_Store` files and the `.fotothiki-held` holding folder.
- Snapshots are tagged `fotothiki` and `run-<id>`, and carry this computer's short host name.
- **The backup password cannot be recovered.** If you lose it, nobody can read the backup, including the
  author of this software. Keep a copy somewhere safe.
- Forgetting the backup in the app removes only the settings and password on this computer. It does not
  delete anything on the server.

### Sync

Sync copies files between your own computers or a drive, over SSH, using Unison. The files travel
encrypted by SSH. Face names, tags and edits go with the photos because they are in the sidecar files in
the same folders. Face embeddings do not (they are in the cache, not the library).

Sync does not send anything to a third party. Both ends are computers you control. Unison's own state is
kept in `~/.fotothiki-sync` on each computer.

### The other computer's scan

If the other computer (the one you set up for Sync) has already looked at the photos for faces, People
offers to take over its scan so this computer does not have to start again. If you accept, the app:

1. asks the other computer over SSH for the location of its cache folder and its `faces.sqlite`
   (checking `~/.cache/fotothiki` or `~/Library/Caches/fotothiki`);
2. copies that file to `other-scan/` in this computer's cache folder, and checks it;
3. compares its photos with the files here, and copies the face records of the photos that are the same
   files into this computer's own index. This includes the embeddings.
4. Names are not copied; they are read from the sidecars here.

It writes nothing on the other computer and nothing into your library. It refuses if the other computer
runs a different version of Fotothiki, or if it is busy scanning.

### Storage sync

Storage sync keeps one library folder the same on your computers through storage you choose. It is off
until you turn it on. Before that, the storage is contacted only by the set-up you run yourself (**Test
connection**, which writes a test file and removes it, and the steps after it; for SFTP also installing the
app's key). With **Sync automatically** it then syncs shortly after the app opens, after you make changes and
every few minutes while the app is open; with **Only when I press Sync** it does not sync by itself.

**What the storage holds.** **The app does not encrypt it: anyone who can read the storage can see your
photos.**

| Where on the storage | What |
|---|---|
| The library folder | Everything in your library folder as plain files in the same folders: originals, videos, other files and the hidden `.fotothiki` settings files (edits, face names, tags). Left out: holding folders, links, unfinished files and system files such as `.DS_Store` and `Thumbs.db`. |
| `.fotothiki-storage/format.json` | A format number, a random library id and the date it was set up |
| `.fotothiki-storage/devices/<device id>/` | For each computer: its name as you typed it (at first its short host name), when it last synced, how far it has read, and whether it keeps previews. The id is random. |
| `.fotothiki-storage/log/`, `index/` | Records of changes: paths, sizes, dates, fingerprints (SHA-256) and the contents of the settings files, so also face names and tags, including earlier versions for a while |
| `.fotothiki-storage/thumbs/`, `display/`, `previews/` | Smaller copies of your photos for the phone and for computers that do not keep originals: thumbnails and viewing copies with your edits, and previews without edits (RAW files; all photos once a computer keeps previews) |
| `.fotothiki-storage/held/` | The storage's holding folder |
| `.fotothiki-storage/staging/`, `scratch/` | Unfinished uploads and test files. Some can stay behind after an interruption. |

The face embeddings in `faces.sqlite` are not sent.

**What a sync changes.** It copies new and changed files both ways, and applies moves, renames and
deletions made on another device.

- What it replaces or deletes on this computer goes to `.fotothiki-held` in the library, for the holding
  time set for Sync (30 days by default).
- What it replaces or deletes on the storage goes to `.fotothiki-storage/held`, for the holding time set for
  Storage sync (30 days by default, 1 to 365).
- If one sync would remove more than 50 photos or other files (you can change the number), it holds those
  removals back and asks first.
- **What this computer keeps** (chosen folders or previews only) removes files here **without** a holding
  copy, after checking that the storage holds exactly the same content.
- The app also removes its own old records and unused smaller copies from the storage.

**Turn off storage sync** deletes no files here or on the storage. It forgets the S3 keys or WebDAV
password. The address, this computer's sync data and the SSH key stay.

**In transit.** S3 and WebDAV over `https://` check the server's certificate and follow no redirects.
`http://` is allowed: for WebDAV only after you tick that you accept it, for S3 with a warning. Then your
photos and records travel unprotected, and with WebDAV your password too. SFTP is encrypted by SSH and
checks the server's key, as below.

### SSH and the first connection

Backup, Sync and Storage sync on SFTP talk to a server or computer through the app's own SSH key and its
own `known_hosts` file
in the settings folder. The app never reads or changes `~/.ssh`.

The first time you connect to a server, the app does **not** send your password. It fetches the server's
ED25519 key, shows you its fingerprint ("Is this your server?" or "Is this your other computer?") and
asks you to compare it with the fingerprint your provider shows or with the one on the other computer
(`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`). Only after you confirm does it save the key and use
your password, once, to install the app's public key into `.ssh/authorized_keys` on that server. From then
on every connection checks that key (`StrictHostKeyChecking=yes`, or the same check inside the app). If the key changes later, the app stops
and sends nothing, and shows the saved and the new fingerprints. Stop there unless you know the server was
reinstalled.

The app's key has no passphrase, so anyone who can read your settings folder can use it to log in to the
servers it was installed on. Remove the key from the server's `authorized_keys` if you stop using it.

## The Android app

The phone app connects only to the storage you enter when you press **Open library**, and to the same
storage later to refresh, load photos, send your tags and edits and upload camera photos. It has no
telemetry and no update check.

**What it reads from the storage:** the library's records (the list of folders, photos, tags and edits),
thumbnails, viewing copies, RAW editing previews and, when you edit a JPEG, export or save one, an original.

**What it writes to the storage:**

- With editing on, when you press **Done** or retry: the photo's settings file with your tags or edits,
  its new thumbnail and viewing copy, and a record of the change. It never changes an original.
- With **Camera uploads**, when you press **Scan and upload** or **Upload missing**, choose photos,
  or enable automatic scans, Fotothiki sends each new original unchanged, with all its metadata
  (including the GPS location, if the camera app recorded one), its thumbnail and viewing copy (and, for
  a RAW file, its editing preview), its day folder and a record of the change. Each original is then read
  back from the storage and compared with the phone's file (SHA-256), which downloads it once more.

It only adds files. It never replaces or deletes anything on the storage.

**What it reads on the phone.** The [Phone tab](guide/phone.md#phone-gallery) lists photos and,
if enabled, videos that Android makes available through its media store. The gallery can show files
from folders excluded from uploads. Camera is the only upload folder enabled by default. You can
enable other folders or pick files individually. Uploads use a temporary private copy of each file.

**Free up space** reads stored originals to compare them with local files by SHA-256. It includes
visible folders with uploads off. The check itself never uploads or deletes files. Saved matches
can go out of date. **Delete from phone** asks for confirmation and can permanently remove selected
files from the phone, even if they have no verified copy. It leaves Fotothiki library copies intact.

**Android permissions:** network access (`INTERNET`, and `ACCESS_NETWORK_STATE` for the Wi-Fi only
settings). For the Phone tab and camera uploads, the app requests access to photos and videos
(`READ_MEDIA_IMAGES` and `READ_MEDIA_VIDEO`, or `READ_EXTERNAL_STORAGE` before Android 13) and to their
location data (`ACCESS_MEDIA_LOCATION`, so that Android hands over the original file unchanged). And
`RECEIVE_BOOT_COMPLETED`, so that automatic uploads you turned on continue after the phone restarts.
Manual camera uploads, folder downloads and **Download all thumbnails** use foreground services
and a wake lock so transfers can continue with the screen off
(`FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_DATA_SYNC`, `WAKE_LOCK`). With notifications enabled
(`POST_NOTIFICATIONS` on Android 13 or newer), the download notification shows progress and can
include the folder name. Your Android notification settings control what appears on the lock screen.
`MANAGE_EXTERNAL_STORAGE` and `WRITE_EXTERNAL_STORAGE` belong to the 2.1.0 phone library, which the app no
longer opens; it doesn't ask for them.

**What it keeps on the phone**, in the app's private storage: the catalogue, the login (encrypted with a key
in the Android Keystore), offline copies, tags or edits not yet sent, the camera upload settings and the
upload and verification records (file identifiers, upload hashes and saved check results). The cache is in Android's cache folder, which Android may clear
when space is short. Android's own app backup is turned off for Fotothiki, so none of this goes into a phone
backup. Uninstalling the app removes all of it.

**What it puts in shared storage:** the JPEG copies from **Share** and the JPEG or WebP copies from
**Export**, in `Pictures/Exports`, where other apps can see them. They carry no metadata: no location, camera data or date. An original saved with
**Original** goes where you choose and is the unchanged file.

## Removing your data

- Edits, tags and face names: delete the `.fotothiki` folders.
- Cache: delete the cache folder.
- Settings, SSH key, saved server keys: delete the settings folder.
- Saved passwords: turn Storage sync off first, which forgets its login; for the others see
  [Uninstalling](install.md#uninstalling).
- Face index: delete `faces.sqlite` in the cache folder.
- Shared galleries: delete them from the Shared galleries page, or let them expire.
- Backups: delete the repository folder on the server (`fotothiki-backup`).
- Storage sync: delete the library folder on the storage yourself (it holds your photos too, so check that
  you have them elsewhere). On this computer, holding folders are `.fotothiki-held` in the library.
