# Backup and Sync

Backup and Sync are optional. They need extra tools (restic, Unison and OpenSSH; see
[docs/install.md](install.md#optional-tools)) and a server or computer of your own. On Windows, restic and
Unison come with the installer and OpenSSH is part of Windows. Both can run for a long
time; the app keeps the computer awake while they run.

Step-by-step screenshots are in the user guide: [Backup](guide/backup.md), [Sync](guide/sync.md) and
[Storage sync](guide/storage-sync.md).

Before you use either, read what each one sends and stores in [Data and privacy](data-and-privacy.md).

- **Backup** makes an encrypted copy of chosen folders on a server, so you have a copy away from home.
- **Sync** makes two libraries the same, so you can work on either computer. A sync is not a backup:
  if you delete a photo on one side, Sync deletes it on the other (after a preview, and with a 30-day holding
  folder). Keep a backup as well.
- **Storage sync** keeps several computers and an Android phone on one library through storage you choose. It has
  its own guide: [Storage sync](guide/storage-sync.md).

## Which one do I need?

| | Backup | Sync | Storage sync |
|---|---|---|---|
| **Use it to** | Get photos back after a mistake, a broken disk or a theft | Work on two computers, or carry the library on a drive | Share one library between several computers and a phone |
| **Where the copy is** | Your server, over SFTP | The other computer, or an external drive | Your S3, WebDAV or SFTP storage |
| **Can the server read the photos?** | No. They are encrypted on your computer first | There is no server in between | Yes. They are ordinary files there |
| **You delete a photo** | Earlier backups still have it | It is deleted on the other side after a preview, and held for 30 days | It is deleted on every device, and held for 30 days |
| **It runs** | When you press *Back up now* | When you press *Sync now* | By itself, or only on *Sync now* |
| **It needs** | restic and OpenSSH | Unison and OpenSSH | Nothing extra |

Most people who sync want a backup too. A sync copies your mistakes to every device; a backup is the copy from
before the mistake.

## Backup

### What you need

- [restic](https://restic.net) 0.17 or newer.
- OpenSSH (`ssh`, `ssh-keygen`, `ssh-keyscan`, `sftp`).
- A server you can reach over SFTP with a user name and password, and where you may add an SSH key. The
  backup is stored in a folder called `fotothiki-backup` in the login folder.

**What it was tested with.** Fotothiki is built and used with a Hetzner Storage Box. Any SFTP server with a
user account should work in principle, but no other provider has been tried. Please do not assume it works
with a particular provider until you have tried a backup and a restore.

**Assumptions that come from that provider:**

- **The port.** A new set-up uses the usual SSH port, 22. If your server uses another port, add it to the
  Server field after a colon, for example `storage.example.com:23`, or `[2001:db8::1]:23` for an IPv6
  address. A Hetzner Storage Box uses 23. A connection saved by an earlier version keeps its port; a saved
  connection that has no port recorded keeps 23. Ports other than 22 and 23 have not been tested.
- To install the app's key, the app logs in once with your password through `sftp` and edits
  `.ssh/authorized_keys` in the login folder. This works on a Storage Box. A server that does not allow
  password login, or whose SFTP folder is not your home folder, may not work.
- On a Hetzner Storage Box you must switch on **SSH support** and **external reachability** for the box
  (or the sub-account) in Hetzner's console first.

### Connecting

1. Open Backup (the cloud button in the left rail), then *Connect*.
2. Enter the Server (for example `storage.example.com`, with `:port` if it is not 22), your User name and,
   once for this computer, your Password. The password is not saved.
3. **"Is this your server?"** The first time, the app does not send your password. It shows the server's
   ED25519 key fingerprint. Compare it, letter for letter, with the ED25519 key your storage provider shows for this server
   (their website or your account page). If it matches, confirm. The app then saves the key and uses your password once to
   install its own SSH key on the server. After that it logs in with the key only. The password is not
   kept. If the key later changes, the app stops, sends nothing and shows both fingerprints.
4. If the server has no backup yet, you choose a **backup password**. If it has one, you enter its
   password.

**The backup password.** restic encrypts everything with it. Every computer that uses the same backup needs
it. It is kept in the macOS Keychain, the Linux system keyring or, without them, an unencrypted file in
the settings folder; on Windows, in a file protected for your Windows account (see [Credentials](data-and-privacy.md#credentials)). **It cannot be recovered.** If you
lose it, the backup cannot be read by anyone. Keep a copy in a password manager or on paper.

### What gets backed up

- Right-click a folder in the tree: *Include in backup*. Inside an included folder you can choose
  *Exclude from backup* for a subfolder.
- Everything in an included folder is backed up, including the hidden `.fotothiki` folders (your edits,
  tags and face names).
- `.DS_Store` files and the Sync holding folder `.fotothiki-held` are always left out.
- Press *Back up now*. The first run uploads everything. Later runs upload only what changed.
- Each included folder is a separate snapshot. A folder on an external drive is remembered by the
  drive, not by its path. While the drive is unplugged, the folder shows as "Not connected" and a backup
  skips it. What was stored from it earlier stays.
- Cancelling is safe. The next run continues.

### Restoring

Open the list of backup runs, choose one and press *Restore…*. Restored photos always go into a new or empty folder; your own photo
folders are never written to by a restore. Copy what you need from there. To restore on a new computer,
install the app and restic, connect to the same server and enter the same backup password.

Test a restore of a small folder once while everything is fine. A backup you have never restored is a hope.

### Disconnecting

*Disconnect* forgets the server and the password on this computer. It deletes nothing on the server. To
delete the backup, delete the `fotothiki-backup` folder on the server yourself. Remove this computer's key
from `.ssh/authorized_keys` there too if you stop using it.

## Sync

### What it does

Sync uses [Unison](https://www.cis.upenn.edu/~bcpierce/unison/) to make a library folder on this computer
match another copy of it. It supports two pairs, both starting from this computer's library:

1. **This computer and one other computer**, reached over SSH.
2. **This computer and an external drive** that holds a copy of the library.

It does not sync the other computer with the drive directly, and it is not meant for more than these. Each
pair is synced on its own, when you press the button.

Unison looks at both sides, works out what changed since the last sync, and copies new and changed files in
the right direction. If a file was deleted on one side, it is deleted on the other.

### Setting up the other computer

You need on the other computer: an SSH server that you can log in to, Unison 2.52 or newer, and the library
folder. It can be a Linux or macOS computer. This computer needs Unison 2.52 or newer as well.

If one of the two is a Windows computer, set up and start the sync there: a sync is started from the Windows
computer, and another computer cannot start one towards it.

1. Open Sync (the arrows button in the left rail). In Settings, choose this computer's library folder.
2. Choose *The other computer*. Enter its name or address (anything `ssh` can reach: a local name, a
   VPN name or an internet address), your user name there, the library folder there, and a name to show.
   Enter its login password once. The library folder there has no default: type the path of the library on
   that computer (the field shows `~/Pictures` as an example).
3. **"Is this your other computer?"** The first time, the app shows that computer's key fingerprint and
   asks you to compare it. On the other computer, run
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` and compare the result. Confirm if it matches.
   Your login password is sent only after that, once, to install the app's SSH key. It is not saved.
4. The app looks at the other computer and tells you if Unison is missing or too old there, or if the
   library folder is not found.

The SSH port is fixed at 22; there is no field for another port.

For the external drive: in Settings, choose the library folder on the drive. It must be on a removable
volume. The app remembers it by the drive, so it is found again wherever it is mounted. An exFAT drive
works (the app allows for the missing permissions, the coarse timestamps and case-insensitive names).

### The first sync

The first time you sync a pair, the app asks **which side is right**. Choose the side whose library is
the one you trust today. **The other side is made to match it.** On that first run, anything the other side
has extra, or has in a different version, is moved to its holding folder for the hold time, not removed at
once. Photos that are the same on both sides are not copied, even if their dates differ. Every file is read
once on each side to compare, so this first look takes a while. You see the full list before anything
happens. From the second sync on, changes go both ways, because Unison can then tell a new photo from a
deleted one.

### Preview, then apply

Pressing a pair's button first makes a **preview**: a list of what would be copied, replaced or deleted,
in which direction, with sizes. Nothing changes until you have reviewed it and confirmed. You can cancel
at any time. Read the preview, especially the deletions, the first time.

### Conflicts

A conflict is a file that changed on both sides, or was edited on one side and deleted on the other. Unison
cannot know which you want. The preview lists conflicts in a card; you open it and choose, file by file,
which side wins. A conflict you do not choose is skipped, and everything else can still be synced. The next
preview shows it again.

Edits live in the small sidecar files in `.fotothiki`, so two computers that edited the same photo
conflict on that sidecar file. The one you pick wins as a whole; edits are not merged.

### The holding folder

Anything a sync deletes or replaces is not removed straight away. It is moved to the `.fotothiki-held`
folder at the top of that library, on the side where the file was. It stays there **30 days** by default
(you can set 1 to 365 in Settings). It is listed in the app in batches named by the time of the sync.

- *Restore* puts files back. It works for the libraries on this computer and on the drive. For the other
  computer, you can see its holding folder over SSH, but you restore and empty it on that computer.
- After its days are over, a batch is deleted for good. *Empty now* deletes everything the holding
  folder keeps, after you confirm.
- The holding folder is never synced and never backed up.

The holding folder uses disk space until it expires. A big sync can fill it.

### Other computer's face scan

After setting up Sync, People may offer to take over the other computer's face scan. See
[Data and privacy](data-and-privacy.md#the-other-computers-scan).

### Things to know

- Run Sync from the app, not Unison by hand, on the same library. The app keeps Unison's state in
  `~/.fotothiki-sync` (on Windows `%APPDATA%\Fotothiki\sync`), not `~/.unison`.
