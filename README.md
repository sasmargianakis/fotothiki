# Fotothiki

<img src="src/fotothiki/data/icon-256.png" width="104" height="104" align="left" hspace="12" alt="Fotothiki icon">

Fotothiki (Greek Φωτοθήκη, "photo library") is a free, open-source Lightroom alternative for Linux, macOS and Windows.
It gives you the tools most photographers use every day in one app: browse and organise, develop RAW and JPEG,
crop and straighten, remove spots, tag photos and people, export, share galleries with clients, back up to your
own storage, and keep your computers in sync.

**[Website](https://fotothiki.com/)** · **[Download](https://fotothiki.com/download/)** ·
[User guide](docs/guide/README.md) · [Switching from Lightroom](docs/switching-from-lightroom.md) ·
[Compared with other programs](https://fotothiki.com/docs/compare/) · [Questions](https://fotothiki.com/docs/faq/)

<br clear="left">

It covers a whole photo workflow, from the camera card to the delivered gallery. It is made by someone with 30 years
of Linux experience and used that way every day in a professional photography business.

- **Your photos stay yours.** They remain ordinary files in ordinary folders. Nothing is imported into a
  catalogue, and an original file is never changed.
- **The editing tools people use most.** Exposure, contrast, highlights, shadows, whites and blacks,
  effects, crop, straighten and retouching, with one-click *Auto*.
- **Backup to your own storage.** Encrypted backups of the folders you choose to any SFTP storage, such
  as a Hetzner Storage Box, with restore from inside the app.
- **Sync between your computers.** Keep the library on a second computer or an external drive the same,
  with a preview before anything changes.
- **Sync through your own storage, and a phone app.** Several computers share one library through an S3,
  WebDAV or SFTP storage you choose. The Android app opens that library and loads photos as you scroll,
  so a phone with little space can browse a large library, and it uploads the photos you take.
- **Client galleries.** Send a link to a gallery on a server you host yourself.
- **Private.** No account, no subscription, no cloud service. Face recognition runs on your computer.

It reads RAW files (Sony ARW, Canon CR2/CR3, Nikon NEF, Adobe DNG and several others) and JPEG, PNG, TIFF
and WebP. See [which files open](docs/guide/edit.md#which-files-open) for the full list and what has been tested, and
[what the editor does not do](docs/guide/edit.md#what-the-editor-does-not-do) before you decide.

## Screenshots

![Browsing a folder of photos](docs/images/browse.jpg)

| Edit | Crop and straighten |
|---|---|
| ![The Edit panel with light sliders](docs/images/edit.jpg) | ![The Crop tool with social-media shapes](docs/images/crop.jpg) |

![Sync preview between two computers](docs/images/sync.jpg)

![Storage sync: changes waiting, the storage and the devices](docs/images/storage.jpg)

![The Android app: an album, the Light sliders and Crop with Instagram Portrait 4 : 5](docs/images/phone.jpg)

![The optional web app in a browser: the photos of a folder](docs/images/web-app.jpg)

## New in 2.6

- [White balance](docs/guide/edit.md#white-balance) for RAW and JPEG: Temperature, Tint, and Pick a neutral. Also on the phone and in the web app.
- [Sharpening](docs/guide/edit.md#effects) that leaves skies, skin and noise alone.
- [Lens profiles](docs/guide/edit.md#lens-correction) for RAW: the one stored in a Sony file, or one from the Lensfun database for many other cameras and lenses.

Update every device before you use these three: 2.5.1 and older do not know them.

[All changes](CHANGELOG.md) · [Installation and upgrades](docs/install.md) · [Illustrated user guide](docs/guide/README.md)

## What it does

- **Browse:** map any local folder, walk its subfolders in a tree, mark favourite folders, search by file name,
  sort, and choose a thumbnail size. Right-click a folder and choose *Refresh* to pick up changes made
  outside the app.
- **Edit:** Exposure, Contrast, Highlights, Shadows, Whites and Blacks, or *Auto*, and white balance. An Effects panel adds
  Texture, Dehaze, Vignette, Grain, Glow, Sharpen and Denoise. A lens correction straightens the curved lines of
  fisheye action-camera photos, or uses a lens profile: the one stored in a Sony RAW file, or one from the
  [Lensfun](https://lensfun.github.io/) database for the other cameras and lenses in it. Edits are saved automatically beside the photos (see
  [where your data lives](#where-your-data-lives)).
- Use **[Presets](docs/guide/presets.md)** to import Lightroom develop presets, preview a look and
  apply it to a photo, a selection or a folder. Export a pack to use it on another computer.
- **Crop and straighten:** free crop, original shape, or social-media shapes; straighten, rotate in
  quarter turns, flip. *Auto straighten* measures the tilt from the sea horizon or from long upright
  lines and sets only the Straighten angle. A photo where it is not sure is left alone.
- **Remove:** three brushes. *Remove* fills a painted area from its surroundings, *Heal* copies from a
  source you can move and matches colour and light, *Clone* copies the source as it is. This uses no AI
  and sends nothing anywhere.
- **Tags and names:** give photos free-text tags and search by them. Rename photos (F2); the edits file
  is renamed with them.
- **People:** name a face in the People tool and the app suggests the same person in other photos. It
  uses two small open models (YuNet and SFace, run with ONNX Runtime) on this computer only. No photo is
  sent anywhere. See [Data and privacy](docs/data-and-privacy.md) for what is stored.
- **Move and organise folders:** drag photos onto a folder, or Cut and Paste. A photo takes its edits,
  its rendered `_edited.jpg` copy (the kind Adobe Lightroom writes) and a RAW + JPEG partner with it.
  A name that is taken gets `-2`; nothing is overwritten. A bar offers *Undo*. Folders can be created,
  renamed and moved the same way.
- **Find duplicates:** looks for identical files, edited copies (`name_edited.jpg`) and repeated shots
  within a folder, and lets you keep one or both.
- **Export:** one photo, the selection or a whole folder, to one or more sizes at once, as JPEG or WebP.
  Size presets are an editable file. Optionally your tags are written into the exported files as XMP
  keywords.
- **Import from a camera card:** put the card in and a bar offers to import it. Photos are copied, never
  moved, into one folder per day. Photos imported before are skipped. Videos are ignored.
- **[Panorama](docs/guide/panorama.md)** joins overlapping photos into one wide picture. Fotothiki
  lines up the photos, balances their brightness and blends the joins. *Auto crop* cuts away uneven
  edges. After saving a new JPEG beside the first photo, you can keep the source photos or move
  them to the Trash.
- **Large panoramas:** stitched DNG panoramas that are too big for the RAW library to open in one piece
  (for example 300 megapixels) are opened in bands and shown reduced.
- **Backup to your storage:** an encrypted copy of the folders you choose on a server you reach over SFTP,
  made with restic. Set it up once in the app, then back up with one button, see earlier backups and
  restore photos from them.
- **Sync:** keeps this computer's library, another computer's library and an external drive the same,
  made with Unison. You see what will change first, and anything it replaces is kept for 30 days.
- **Storage sync:** keeps the library the same on several devices through a storage you choose (S3, WebDAV
  or SFTP). It can run by itself, asks when two devices changed the same photo, and keeps what it replaces
  for 30 days. A device can keep everything, chosen folders or previews only. See the
  [Storage sync guide](docs/guide/storage-sync.md).
- **Android app:** opens the library your computers keep with Storage sync. Browse it by folder, tag or
  person, view photos as WebP copies made for the phone, and keep albums offline. Album and thumbnail
  downloads continue with the screen off. The adjustable cache
  starts at 25 GB. Offline albums use separate space. Share, save an original, or export with the
  computer's size presets as JPEG or WebP, cropped to the shape or with a border, from the original or,
  without a connection, from the copy on the phone. **Camera uploads** send the phone's photos into a
  folder per day in the library. Choose which folders to upload in the [Phone tab](docs/guide/phone.md#phone-gallery).
  Check stored originals before removing local copies with **Delete from phone**. The app starts read-only. Turn on editing to add tags and change Light (the same six
  sliders and Auto) and Crop (with the same social-media shapes), and the changes reach your computers.
  Faces are found and named on a computer; the phone shows the people named there. See the
  [Android app guide](docs/guide/phone.md).
- **Web app (optional):** run it on your own server to open the same library in any browser, also on an iPhone or
  iPad: browse folders, tags and people, edit Light and Crop, export and share galleries. See the
  [Web app guide](docs/guide/web-app.md).
- **Shared galleries:** upload JPEGs of selected photos to a gallery server that you run yourself and send
  clients a link. See [Backup, Sync and Shared galleries](#backup-sync-and-shared-galleries).

The [user guide](docs/guide/README.md) shows every feature step by step, with screenshots. Press F1 in the
app for the list of keyboard shortcuts.

## Supported platforms

| Platform | Status |
|---|---|
| Linux, x86_64 | Primary target. AppImage, or install with pip/pipx. |
| macOS, Apple Silicon | Supported. The released build needs macOS 27 or newer and is ad hoc signed without Apple notarization. |
| Android 10 or newer, 64-bit ARM | Supported. An APK on the release page, not on Google Play. |
| Windows 10 and 11, x64 | Supported since 2.4.0. An installer that needs no administrator rights; it is **not signed**. |

Python 3.13 and 3.14 are supported for pip installs. The AppImage, the macOS app and the Windows installer
carry their own Python.

restic, Unison, OpenSSH and `secret-tool` are optional tools that the app does not ship, except on Windows,
where restic and Unison come with the installer. Each feature that
needs one is unavailable until you install it. See [docs/install.md](docs/install.md).

## Install

Short version. [docs/install.md](docs/install.md) has the details, including the system libraries, the
macOS first-start steps and uninstalling.

Linux AppImage:

```bash
chmod +x Fotothiki-<version>-x86_64.AppImage
./Fotothiki-<version>-x86_64.AppImage
```

pip or pipx, from a release wheel or a source checkout (Python 3.13 or newer):

```bash
pipx install ./fotothiki-<version>-py3-none-any.whl     # or: pipx install .   in a checkout
fotothiki --fetch-models                                # once, for People (38 MB download)
fotothiki
```

macOS: unzip `Fotothiki-<version>-macOS-arm64.zip`, move `Fotothiki.app` to Applications, then follow the
first-start steps for an unsigned app in [docs/install.md](docs/install.md#macos).

Windows: run `Fotothiki-<version>-windows-x64-setup.exe`. It is not signed, so see
[docs/install.md](docs/install.md#windows) for the first start.

Android: download `Fotothiki-<version>-android-arm64.apk` on the phone and open it. See
[docs/install.md](docs/install.md#android).

Release files are on the [download page](https://fotothiki.com/download/) and under
[Releases](https://github.com/sasmargianakis/fotothiki/releases). Each release has a
`SHA256SUMS` file to check them against.

## First steps

1. Start the app and map a folder that holds photos. Its subfolders appear in the tree.
2. Click a photo to open it. Use the panel on the right to edit. Edits are saved as you go.
3. Optional: press **Import** to copy photos from a camera card into day folders.
4. Optional: open Backup, Sync or Shared galleries from the left rail. Each asks you to set up its server
   or other computer first. None of them runs until you do.

## Where your data lives

- Your photos stay in your folders. Originals are never modified.
- Edits, tags and face names are saved in a hidden `.fotothiki` folder next to the photos.
- Settings and caches are in your user folders. Nothing is sent over the network unless you use Backup,
  Sync, Storage sync or Shared galleries, or run `fotothiki --fetch-models`.

The full list of places, what each holds, and what leaves the computer is in
[docs/data-and-privacy.md](docs/data-and-privacy.md).

## Backup, Sync and Shared galleries

Set each one up once from the left rail. Details are in
[docs/backup-and-sync.md](docs/backup-and-sync.md).

- **Backup** copies folders you choose to an SFTP server, encrypted on this computer first, using
  [restic](https://restic.net). It is used every day with a Hetzner Storage Box and is made to work with
  any SFTP server. The port is 22 unless you add `:port` to the server address. You can list the
  backups and restore photos from the app.
- **Sync** makes this computer's library match another computer's library or an external drive, using
  [Unison](https://www.cis.upenn.edu/~bcpierce/unison/). It shows a preview before anything changes.
  Files it would delete or replace go to a holding folder for 30 days.
- **Shared galleries** upload JPEG renders to a small web server that you host. Anyone with the link can
  view and download the photos until the gallery expires. The server and its set-up are described in
  [gallery-server/README.md](gallery-server/README.md).

## Build from source and run the tests

```bash
git clone https://github.com/sasmargianakis/fotothiki.git
cd fotothiki
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python scripts/fetch_models.py      # the two face models, 38 MB; not in the repository
.venv/bin/python -m fotothiki                 # run the app
.venv/bin/python -m pytest                    # test the app
```

You can also run `.venv/bin/fotothiki --fetch-models`; it downloads into your cache folder instead of the
source tree. Tests that need a real RAW file run only if `FOTOTHIKI_TEST_RAW=/path/to/a.ARW` is set.
Tests that need restic or Unison are skipped when those are not installed.

The gallery server has its own tests (see [gallery-server/README.md](gallery-server/README.md)):

```bash
cd gallery-server
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Building the AppImage and the macOS app is described in `packaging/RELEASING.md`.

## How it works

- **Plain folders.** There is no catalogue. Moving, renaming and deleting happen in real folders.
- **Day folders on import.** Imported photos go to `dd-mm-YYYY` folders, such as `03-12-2026 Harbour walk`
  (the name after the date is optional), either alone or inside a year folder (`2026/03-12-2026 Harbour walk`).
- **Made for photos.** The app lists and imports photos; videos on a card are left where they are.
- **Buttons first.** Everything has a button or a menu entry, and the common actions also have keyboard
  shortcuts.
- **Desktop Delete goes to the Trash.** The app never deletes a photo for good by itself. The only exception is
  the Sync holding folder after its days are over, or when you press *Empty now*.
- **Sync is for your own computers.** It works between this computer and one other computer, and between
  this computer and one external drive, with no cloud service in between.

## Support and custom work

Bugs and ideas go to [GitHub Issues](https://github.com/sasmargianakis/fotothiki/issues), where everyone can see
and discuss them. For a custom version, a feature on your own timeline, or help setting Fotothiki up for a
studio or business, [Guru-host](https://guru-host.co.uk/services/fotothiki/) takes on paid work. Everything
built that way stays under GPL-3.0-or-later.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately as described in
[SECURITY.md](SECURITY.md). Changes between versions are in [CHANGELOG.md](CHANGELOG.md).

## Licence

Fotothiki is free software under the GNU General Public License, version 3 or (at your option) any later
version. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
The licences of the libraries, models and fonts the app uses or ships are listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); their texts are in [licenses/](licenses/).
The lens profiles come from the [Lensfun](https://lensfun.github.io/) database, by the Lensfun contributors, under
[CC BY-SA 3.0](licenses/CC-BY-SA-3.0.txt).
