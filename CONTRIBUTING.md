# Contributing to Fotothiki

Thank you for taking an interest. This page says how to set up, what the code rules are, and what kinds of
change fit the project.

## Scope

Fotothiki is a small, local, folder-based photo browser with deliberately limited editing. Changes that
fit:

- bug fixes, especially anything that could lose or damage a photo or an edit;
- support for more camera files or platforms, with a fallback where something is platform-specific;
- performance, accessibility, translations of wording, clearer messages and documentation;
- tests.

Changes that do not fit, and will probably be declined: colour grading, tone curves, camera or colour
profiles, video, a catalogue database, cloud services, accounts, telemetry or update checks. If you are
unsure, open an issue and ask before you write code.

Linux (x86_64) is the primary target, macOS (Apple Silicon) the second, and Windows 10 and 11 (x64) are supported
since 2.4.0. Nothing platform-specific without a fallback.

A new screen or a notable change to the look of the UI should be discussed first in an issue, ideally with
a sketch or a screenshot, before you build it.

## Set up

You need Python 3.13 or 3.14.

```bash
git clone https://github.com/sasmargianakis/fotothiki.git
cd fotothiki
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python scripts/fetch_models.py     # the two face models, 38 MB, not in the repository
.venv/bin/python -m fotothiki                # run the app
```

On a minimal Linux system you may need Qt's system libraries; see [docs/install.md](docs/install.md).

## Tests

```bash
.venv/bin/python -m pytest
```

The tests run without a display (`QT_QPA_PLATFORM=offscreen` is set for you). Before they import the app,
the test setup points every user-level location (settings, cache, Unison state, secrets file) at a scratch
folder, so a test run does not touch your real settings or keychain. Keep it that way.

- Tests that need restic or Unison are skipped if those tools are not installed.
- Tests that need a real RAW file run only if `FOTOTHIKI_TEST_RAW=/path/to/a.ARW` is set.
- The face-model tests are skipped unless the models are present.

The gallery server has its own tests and its own environment:

```bash
cd gallery-server
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Run both suites before you open a pull request, and add a test for what you changed.

## Conventions

- **`src/fotothiki/core/` has no Qt imports.** It can be tested without a display. Put logic there, and
  keep the widgets thin.
- **Widgets do not reference each other.** They call methods on `AppState` (or the manager for their
  area) and connect to its signals.
- **Colours and sizes come from `src/fotothiki/theme.py`.** No hex colour literals in widget code.
- **Originals are never modified.** The exceptions are the user's own Delete, which moves a file and its
  sidecar to the system Trash and never deletes for good, and a Sync the user started, which copies,
  replaces and deletes files to make libraries match, putting what it deletes or replaces in the library's
  holding folder (`.fotothiki-held`) for 30 days. Files leave the holding folder for good only when their days
  are over or when the user chooses *Empty now*. That code is `core/held.py`, and it is the only code that
  deletes photos. Everything else the app writes goes to sidecars (`.fotothiki/`), the cache or an export
  folder. If your change needs to delete or overwrite a photo, talk to us first.
- **Never use a real photo library, backup server or sync partner in tests or screenshots.** Use temporary
  folders. Never run `scripts/screenshot.py --backup-connected`, or a sync, against a real photo folder.
- Messages shown to people are plain sentences. Say what happened and what to do.
- Keep code comments and docstrings short and about *why*.

## Checking UI work

`scripts/screenshot.py` renders the main window or one screen to a PNG without showing it. Look at the PNG.
It takes the output file and a folder of photos to show:

```bash
.venv/bin/python scripts/screenshot.py /tmp/browse.png --folder /path/to/test/photos
.venv/bin/python scripts/screenshot.py /tmp/single.png --folder /path/to/test/photos --single A.ARW --crop
```

`--help` lists the options. They cover the single-photo view and its tools (`--crop`, `--remove`,
`--effects`), the export dialog, card import (`--import-card DIR`, with a folder standing in for a card),
sharing (`--share-dialog`, `--galleries-page`, against a made-up server), Backup and Sync screens
(`--backup-page`, `--sync-page`, with fake data). Use a copy or a small test folder, not your real library.
Include a screenshot in the pull request if you changed what people see.

## Licence of contributions

Fotothiki is licensed GPL-3.0-or-later. By submitting a contribution you agree that it is licensed under
the same terms. There is no contributor licence agreement and no copyright assignment: you keep the
copyright to your work. Do not submit code you did not write or that has an incompatible licence. A new
dependency must have a licence compatible with GPL-3.0-or-later, and must be added to
`THIRD-PARTY-NOTICES.md`.

## Reporting bugs

Open an issue at `https://github.com/sasmargianakis/fotothiki/issues`. Please include:

- the version (Help, F1, shows it; or `fotothiki --version`);
- your system: Linux distribution and desktop, macOS, Windows or Android version; AppImage, pip, installer or app;
- what you did, what you expected and what happened;
- the file type involved (for example "Sony ARW"), and the camera if it seems related;
- any message the app showed, word for word.

**Never attach private photos, your settings folder or any password, key or server address you do not want
public.** If a photo is needed, we will ask for a small test file; make one with a harmless picture. If
the problem could put someone's data or credentials at risk, do not open a public issue. Follow
[SECURITY.md](SECURITY.md).
