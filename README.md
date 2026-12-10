# Fotothiki

Fotothiki (Greek Φωτοθήκη, "photo library") is a small photo browser and light editor for Linux and macOS.
Your photos stay as ordinary files in ordinary folders. The app does not import them into a catalogue
database and it never changes an original file.

It is for people who want to browse, sort, lightly correct and share photos from plain folders, and who
would rather keep the folders than a catalogue. It reads RAW files (Sony ARW, Canon CR2/CR3, Nikon NEF,
Adobe DNG and several others) and JPEG, PNG, TIFF and WebP.

Editing is deliberately limited. There are no colour grading tools, no tone curves, no camera or colour
profiles, no catalogue database, no cloud service and no video. If you need those, use a full
raw developer. Fotothiki is meant to sit next to the folders, not replace a complete workflow.

## What it does

- **Browse:** map any local folder, walk its subfolders in a tree, star favourites, search by file name,
  sort, and choose a thumbnail size. Right-click a folder and choose *Refresh* to pick up changes made
  outside the app.
- **Edit:** Exposure, Contrast, Highlights, Shadows, Whites and Blacks, or *Auto*. An Effects panel adds
  Texture, Dehaze, Vignette, Grain, Glow and Denoise. A lens correction straightens the curved lines of
  fisheye action-camera photos. Edits are saved automatically beside the photos (see
  [where your data lives](#where-your-data-lives)).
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
- **Large panoramas:** stitched DNG panoramas that are too big for the RAW library to open in one piece
  (for example 300 megapixels) are opened in bands and shown reduced.
- **Shared galleries:** upload JPEGs of selected photos to a gallery server that you run yourself and send
  clients a link. See [Backup, Sync and Shared galleries](#backup-sync-and-shared-galleries).
- **Backup:** an encrypted copy of folders you choose, on a server you reach over SFTP, made with restic.
- **Sync:** keeps this computer's library, another computer's library and an external drive the same,
  made with Unison.

Press F1 in the app for the list of keyboard shortcuts.

## Supported platforms

| Platform | Status |
|---|---|
| Linux, x86_64 | Primary target. AppImage, or install with pip/pipx. |
| macOS, Apple Silicon | Supported. The released build needs macOS 27 or newer and is **not signed**. |
| Windows | Not supported yet. |

Python 3.13 and 3.14 are supported for pip installs. The AppImage and the macOS app carry their own
Python.

restic, Unison, OpenSSH and `secret-tool` are optional tools that the app does not ship. Each feature that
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

Release files are listed on `https://github.com/sasmargianakis/fotothiki/releases`. Each release has a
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
  Sync or Shared galleries, or run `fotothiki --fetch-models`.

The full list of places, what each holds, and what leaves the computer is in
[docs/data-and-privacy.md](docs/data-and-privacy.md).

## Backup, Sync and Shared galleries

These three are optional and need set-up on your side. Details are in
[docs/backup-and-sync.md](docs/backup-and-sync.md).

- **Backup** copies folders you choose to an SFTP server, encrypted on this computer first, using
  [restic](https://restic.net). The app is built and used with a Hetzner Storage Box. Other SFTP servers
  should work but have not been tried. The port is 22 unless you add `:port` to the server address.
- **Sync** makes this computer's library match another computer's library or an external drive, using
  [Unison](https://www.cis.upenn.edu/~bcpierce/unison/). It shows a preview before anything changes.
  Files it would delete or replace go to a holding folder for 30 days.
- **Shared galleries** upload JPEG renders to a small web server that you host. Anyone with the link can
  view and download the photos until the gallery expires. The server and its set-up are described in
  [gallery-server/README.md](gallery-server/README.md).

## Upgrading from LR Light

Fotothiki was called LR Light in its private 1.x versions. The first start of 2.0 converts your settings,
caches, saved passwords and hidden folders to the new names, and keeps everything it does not need to
change. Read [docs/upgrading-from-lr-light.md](docs/upgrading-from-lr-light.md) before you start 2.0 if
you use Sync with more than one computer.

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

## Design choices that are fixed on purpose

- **Plain folders.** There is no catalogue. Moving, renaming and deleting happen in real folders.
- **Day folders on import.** Imported photos go to `dd-mm-YYYY` folders, such as `03-12-2026 Harbour walk`
  (the name after the date is optional), either alone or inside a year folder (`2026/03-12-2026 Harbour walk`).
- **Photos only.** Videos are ignored on import and are not listed.
- **Buttons before keyboard shortcuts.** The app is built around buttons and menus. Shortcuts exist for
  common actions but are meant as extras.
- **Delete goes to the Trash.** The app never deletes a photo for good by itself. The only exception is
  the Sync holding folder after its days are over, or when you press *Empty now*.
- **Sync is for your own computers.** It works between this computer and one other computer, and between
  this computer and one external drive. It is not a multi-user or cloud sync.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately as described in
[SECURITY.md](SECURITY.md). Changes between versions are in [CHANGELOG.md](CHANGELOG.md).

## Licence

Fotothiki is free software under the GNU General Public License, version 3 or (at your option) any later
version. Copyright (C) 2026 Stylianos Asmargianakis, Guru-host. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
The licences of the libraries, models and fonts the app uses or ships are listed in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md); their texts are in [licenses/](licenses/).
