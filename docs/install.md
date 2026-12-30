# Installing Fotothiki

Supported: Linux on x86_64 (primary), macOS on Apple Silicon, Windows 10 and 11 on 64-bit (x64) computers,
and Android 10 or newer on 64-bit ARM phones.
Release files are on `https://github.com/sasmargianakis/fotothiki/releases`. Each release has a `SHA256SUMS` file;
check your download against it:

```bash
sha256sum -c --ignore-missing SHA256SUMS      # Linux
shasum -a 256 -c --ignore-missing SHA256SUMS  # macOS
```

On Windows, in PowerShell, `(Get-FileHash Fotothiki-<version>-windows-x64-setup.exe).Hash` must equal the
file's line in `SHA256SUMS` (capital or small letters do not matter).

## If you use version 2.4.0

The [2.4.0 downloads](https://github.com/sasmargianakis/fotothiki/releases/tag/v2.4.0) were updated
at different times. The updated Mac and Linux builds include the [4 GB cache limit](guide/storage-sync.md#what-this-computer-keeps)
and the corrected S3 warning. The Windows 2.4.0 installer lacks both changes. Use HTTPS for S3
even if the older warning only mentions your login.

The updated Android APK keeps [album and thumbnail downloads](guide/phone.md#keep-photos-for-offline-use)
running with the screen off. It also includes the [Phone tab](guide/phone.md#phone-gallery)
and selection of multiple files for local deletion. If your copy lacks these features, compare
its checksum with the current `SHA256SUMS` to see whether you have the updated file.

Version 2.5.0 and later have all of this on every system, so updating to it is the simple way out.

## Linux

### AppImage

An AppImage is one file that carries the app, its own Python and the face models. Nothing is installed.

```bash
chmod +x Fotothiki-<version>-x86_64.AppImage
./Fotothiki-<version>-x86_64.AppImage
```

An AppImage needs a glibc at least as new as the system it was built on. The release build is meant to run
on distributions as new as Ubuntu 22.04 and newer; this has not been tested on every distribution. If it
does not start because FUSE is missing, run it with
`./Fotothiki-<version>-x86_64.AppImage --appimage-extract-and-run`.

To remove it, delete the file. See [Uninstalling](#uninstalling) for what stays behind.

### pip or pipx

You need Python 3.13 or 3.14, with the `venv` module. On Debian and Ubuntu:

```bash
sudo apt install python3-venv pipx
```

Install from a release wheel, or from a source checkout:

```bash
pipx install ./fotothiki-<version>-py3-none-any.whl
# or, in a checkout of the repository:
pipx install .
```

Or with a virtual environment of your own:

```bash
python3 -m venv ~/fotothiki-venv
~/fotothiki-venv/bin/pip install ./fotothiki-<version>-py3-none-any.whl
~/fotothiki-venv/bin/fotothiki
```

The command is `fotothiki`.

**System libraries.** Qt needs some libraries that a minimal system may not have. On a desktop system they
are usually there already. The test setup of this project installs the following on a minimal Ubuntu
image, which is a good starting point on Debian and Ubuntu:

```bash
sudo apt install libegl1 libgl1 libglib2.0-0 libxkbcommon0 libdbus-1-3 libfontconfig1 libxcb-cursor0
```

On X11, `libxcb-cursor0` is the one most often missing. Other distributions have packages with similar
names; search your package manager for `xcb-cursor`, `libxkbcommon` and `libEGL`. Whether the app runs
natively on Wayland has not been tested here.

### Face models (People)

The People feature needs two small models, 38 MB in all (YuNet for finding faces, SFace for telling
them apart).

- The AppImage, the macOS app and the Windows installer already contain them.
- With pip or pipx, run once:

  ```bash
  fotothiki --fetch-models
  ```

  This downloads the two files from a fixed commit of the OpenCV model collection on GitHub, checks each
  against a SHA-256 value built into the app, and refuses a file that does not match. They are stored in
  `models/` inside the cache folder (see [Data and privacy](data-and-privacy.md)). This is the only time
  the app downloads anything. After that, People works offline.

Without the models, People reports "The face models are not installed (run: fotothiki --fetch-models)."
and nothing else in the app is affected.

### Optional installer for a source checkout

`packaging/linux/install.sh` installs the app for the current user from a checkout of the repository,
adds a menu entry and a `fotothiki` command. You do not need it if you use the AppImage or pipx.

```bash
./packaging/linux/install.sh
```

What it does:

1. Checks for Python 3.13 or newer with the `venv` module.
2. Creates a virtual environment in `~/.local/share/fotothiki/venv` (or under `$XDG_DATA_HOME`) and
   installs the app and its dependencies from the checkout, using `pip`, so it needs network access.
3. Writes a small launcher script `~/.local/bin/fotothiki`.
4. Runs `fotothiki --fetch-models` to download the face models. If that fails, it prints a note and goes on.
5. Copies the icons to `~/.local/share/icons/hicolor/` and writes `~/.local/share/applications/fotothiki.desktop`.

Nothing is written outside `~/.local`, except that it deletes KDE's icon cache file `icon-cache.kcache`
in your cache folder so the new icon shows. `./packaging/linux/install.sh --dev` installs in editable mode, so the menu entry runs the code in the
checkout; this is for developers.

To remove what it installed:

```bash
./packaging/linux/install.sh --uninstall
```

This deletes the program folder, the launcher, the menu entry and the icons. It does not touch your photos,
edits or settings.

## macOS

The released build is for Apple Silicon and needs macOS 27 or newer. It is **not signed or notarized**, so
macOS blocks it the first time you open it.

1. Unzip `Fotothiki-<version>-macOS-arm64.zip` and move `Fotothiki.app` to the Applications folder.
2. Double-click it. macOS says it cannot verify the app. Close that message.
3. Open System Settings, then Privacy & Security. Scroll to the Security section. You should see a
   message about Fotothiki and an **Open Anyway** button. Click it and confirm.

Or do the same in one step from Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/Fotothiki.app
```

The wording and place of these dialogs change between macOS versions. If yours differs, look for the
"Open Anyway" option for Fotothiki in Privacy & Security. You only need to do this once.

To install with pip on a Mac instead, use a Python 3.13 or 3.14 that you installed yourself (for example
from python.org or Homebrew), then follow the pipx steps above and run `fotothiki --fetch-models`.

## Windows

`Fotothiki-<version>-windows-x64-setup.exe` is an installer for Windows 10 and 11 (64-bit). It needs no
administrator rights: it installs for your user only, into `%LOCALAPPDATA%\Programs\Fotothiki`, with a Start
menu entry and, if you tick it, a desktop shortcut.

The installer is **not signed**. The first time, Windows shows "Windows protected your PC": choose
**More info**, then **Run anyway**. Check the download against `SHA256SUMS` first (see the top of this page).

Everything the Linux and macOS apps have is there, including storage sync, Backup, and Sync between
computers and to a drive. restic and Unison come with the installer; Sync over ssh uses the OpenSSH client
that is part of Windows. Two things differ:

- A sync between computers is started from the Windows computer. Another computer cannot start one towards it.
- Files on the storage whose names Windows cannot hold (a `:` or `?` in the name, a name that ends in a dot,
  two names that differ only in capital letters) stay on the storage untouched. The sync says how many.

To remove the app, use **Installed apps** in Windows Settings.
See [Uninstalling](#uninstalling) for what stays behind.

## Android

The phone app is an APK file on the release page. It is not on Google Play. It needs Android 10 or newer and
a 64-bit ARM phone (nearly every phone sold since 2017).

The app opens a library that your computers keep with [Storage sync](guide/storage-sync.md), so set that up
on a computer first. The [Android app guide](guide/phone.md) explains the rest.

1. On the phone, download `Fotothiki-<version>-android-arm64.apk` from the release page.
2. Open the downloaded file. Android asks once whether your browser or file manager may install apps; allow
   it for this install, then choose **Install**.
3. Open Fotothiki and connect to the storage your computers use.

To check the file before installing, compare it with `SHA256SUMS`, or check its signature with Android's
`apksigner verify --print-certs`. The certificate's SHA-256 fingerprint is
`01:F1:58:A1:FA:CE:E0:6A:0E:3D:E6:61:0A:0D:85:6B:E7:E0:00:BB:54:E3:6E:EF:44:88:85:3E:C7:6C:13:F9`.

A newer version installs over the older one and keeps the connection, offline copies, pending changes and
the camera upload settings and records.

**Upgrading from 2.1.0:** version 2.2.0 no longer opens the phone-only library or runs the old phone sync.
Let 2.1.0 finish syncing and copy off photos that exist only on the phone before you upgrade. See
[Upgrading from 2.1.0](guide/phone.md#upgrading-from-210).

To remove the app, uninstall it in Android's settings. That removes the saved login, the cache, offline
copies, any tags or edits not yet sent and the record of camera uploads. Copies in `Pictures/Exports`, the
phone's camera photos and the library on the storage stay.

## Optional tools

With the AppImage, pip and the macOS app, none of these ships with Fotothiki; the Windows installer
brings restic and Unison. Without one, the feature that needs it is unavailable and the rest of the app
works as usual.

| Tool | Needed for | What the app says without it |
|---|---|---|
| [restic](https://restic.net), 0.17 or newer | Backup | "restic is not installed." or "restic 0.x is too old; 0.17.0 or newer is needed." |
| [Unison](https://www.cis.upenn.edu/~bcpierce/unison/), 2.52 or newer | Sync | "Sync needs Unison, which is not installed here." |
| OpenSSH (`ssh`, `ssh-keygen`, `ssh-keyscan`, `sftp`) | Backup and Sync | "OpenSSH is not installed (ssh not found)." |
| `secret-tool` (Linux only) | Keeping passwords in the system keyring | Nothing is reported. Passwords are kept in a file in the settings folder instead; the backup dialog says where the backup password is kept. See [Data and privacy](data-and-privacy.md#credentials). |

Install commands:

```bash
# Debian, Ubuntu
sudo apt install restic unison openssh-client libsecret-tools

# Arch
sudo pacman -S restic unison openssh libsecret

# Fedora (the package that provides secret-tool is libsecret; Unison is packaged under
# version-specific names, so check "dnf search unison")
sudo dnf install restic openssh-clients libsecret

# macOS with Homebrew (OpenSSH and the Keychain come with macOS)
brew install restic unison
```

Package names on other systems differ; the tool names above are what the app looks for.

**Versions.** The version of restic packaged by your distribution may be older than 0.17. Check with
`restic version`. If it is too old, download the official binary from
<https://github.com/restic/restic/releases> and put it at `~/.local/bin/restic`; the app looks there.
The app also finds `restic` and `unison` in `/usr/bin`, `/usr/local/bin` and `/opt/homebrew/bin`.

**Unison on both computers.** Sync needs Unison on this computer and on the other computer. Every Unison
from 2.52 on can talk to every other one from 2.52 on, so the two do not have to be identical, but both
must be 2.52 or newer. The app checks both and tells you which one is missing or too old. It also checks the
version of Fotothiki itself before it takes over the other computer's face scan, and asks you to update
both if they differ.

## Uninstalling

Remove the program first (delete the AppImage, delete `Fotothiki.app`, `pipx uninstall fotothiki`, run
the installer with `--uninstall`, or on Windows uninstall it from Installed apps). The following is **left behind**, because it is your data or can be
useful if you come back:

| What | Where |
|---|---|
| Edits, tags, face names | `.fotothiki` folders inside your photo folders |
| Sync holding folder | `.fotothiki-held` in the library root (and on a sync drive) |
| Settings | Linux: `~/.config/fotothiki/`. macOS: `~/Library/Application Support/fotothiki/`. Windows: `%APPDATA%\Fotothiki` |
| Cache (thumbnails, indexes, face models, restic cache) | Linux: `~/.cache/fotothiki/`. macOS: `~/Library/Caches/fotothiki/`. Windows: `%LOCALAPPDATA%\Fotothiki\Cache` |
| Unison state | `~/.fotothiki-sync`. Windows: `%APPDATA%\Fotothiki\sync` |
| Saved passwords | macOS Keychain or the Linux system keyring, service name `fotothiki`; or `secrets.json` in the settings folder. On Windows: `secrets.dpapi` in the settings folder, protected for your Windows account |
| macOS preferences | a file under `~/Library/Preferences` |

You can delete the settings, cache and Unison state folders safely. Deleting the settings folder also
removes the app's own SSH key and the saved server keys, the list of folders you marked for backup, and the
Sync and gallery settings. It does not remove your backups on the server.

On Windows, deleting the settings folder removes the saved passwords. To remove saved passwords from a
keyring on macOS or Linux, the account names are `repository-password`,
`gallery-upload-key@https://<your server>` and, if you used them, the
[Storage sync and web server names](data-and-privacy.md#credentials):

```bash
# macOS
security delete-generic-password -s fotothiki -a repository-password
# Linux
secret-tool clear service fotothiki account repository-password
```

Your hidden `.fotothiki` folders hold your edits. Keep them unless you want to lose the edits, tags and
face names.
