# Releasing Fotothiki

The repository is `https://github.com/sasmargianakis/fotothiki`. Steps marked **[owner]** need the owner's own credentials and are never done by a script in this repository.
There is no hosted CI: run the tests on your own Mac and Linux machines before a release.

## 1. Prepare

1. Work on a clean checkout of the commit to release: `git status` shows nothing.
2. Set the version in `src/fotothiki/__init__.py` (the build scripts and the PyInstaller spec read it), in
   `pyproject.toml` (a test checks they agree) and as `versionName` and `versionCode` in
   `mobile/app/android/app/build.gradle.kts`. Update `CHANGELOG.md`.
3. Run the tests: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q` (the face-model tests are
   skipped unless the models are present: run `.venv/bin/python scripts/fetch_models.py` first to include them).
4. Commit, tag: `git tag -s v<version>` (or `-a`), push the tag **[owner]**.

## 2. Build everything

Artifacts and their names:

| Artifact | Built by | Where |
|---|---|---|
| `fotothiki-<version>-py3-none-any.whl`, `fotothiki-<version>.tar.gz` | `python -m build` | any machine |
| `Fotothiki-<version>-x86_64.AppImage` | `packaging/linux/build_appimage.sh` | Linux x86_64, old glibc (below) |
| `Fotothiki-<version>-macOS-arm64.zip` (contains `Fotothiki.app`) | `packaging/macos/build_app.sh` | a Mac with Apple Silicon |
| `Fotothiki-<version>-windows-x64-setup.exe` | `packaging\windows\build.ps1` | Windows 10/11 x64 |
| `Fotothiki-<version>-android-arm64.apk` | `mobile/app/build.sh -Pabis=arm64-v8a assembleRelease`, then copy `app-arm64-v8a-release.apk` under this name | the Linux machine that holds the signing key |
| `SHA256SUMS` | each build script adds only its own lines | next to the artifacts |

Python packages in the app bundles are pinned in `packaging/constraints.txt` (all build scripts install with
`-c packaging/constraints.txt`). Change them on purpose, together with a test run.

### Wheel and sdist

```
python3 -m venv /tmp/rel && /tmp/rel/bin/pip install build twine
/tmp/rel/bin/python -m build            # dist/fotothiki-<version>*.whl and .tar.gz
/tmp/rel/bin/twine check dist/fotothiki-<version>*
(cd dist && sha256sum fotothiki-<version>* >> SHA256SUMS)
```

The wheel carries the code, the icons and `export_presets.json`. It does **not** carry the face models
(38 MB): people who install the wheel with pip run `fotothiki --fetch-models` once (downloads into their cache
folder, SHA-256 checked, pinned in `src/fotothiki/core/models.py`). The sdist is an allow-list
(`MANIFEST.in`): no mockups, notes, docs, gallery-server or build output. Check:
`tar tzf dist/fotothiki-<version>.tar.gz | less`.

### AppImage (Linux x86_64)

An AppImage runs on the glibc it was built against and newer, so **build on the oldest system you want to
support, never on the newest.** The owner's PC runs Debian 13 ("trixie", glibc 2.41); an AppImage built there
would refuse to start on Debian 12, Ubuntu 22.04/24.04 and most other current distributions. So do not
release an AppImage built directly on that PC. Build in an Ubuntu 22.04 container (glibc 2.35) with
`packaging/linux/build_in_container.sh`, which installs everything it needs; that works on the PC too.

```
packaging/linux/build_appimage.sh       # dist/Fotothiki-<version>-x86_64.AppImage + dist/SHA256SUMS line
```

The script downloads `appimagetool` 1.9.1 and the type2 runtime 20251108 at pinned tags, checks their SHA-256
and refuses to run them otherwise. To update them, download the new files, compute the hashes yourself and
change the tag and hashes in the script together. Test the result on a second, newer machine (the Debian PC),
and start it once with `--appimage-extract-and-run` if FUSE 2 is missing there.

### macOS app (Apple Silicon)

```
packaging/macos/build_app.sh            # dist/Fotothiki.app, dist/Fotothiki-<version>-macOS-arm64.zip, SHA256SUMS line
```

The result is ad-hoc signed only. The minimum macOS version is taken from the Python that builds it (a
Homebrew Python is built for one macOS version and will not load on an older one), so build on the oldest
macOS you want to support. Without the steps below, users must open the app once and then use
System Settings > Privacy & Security > Open Anyway (or `xattr -dr com.apple.quarantine Fotothiki.app`).

### Windows installer (x64)

Needs Python 3.13 and Inno Setup 6 (`winget install JRSoftware.InnoSetup`; `ISCC.exe` is found in PATH, in
`%LOCALAPPDATA%\Programs\Inno Setup 6` or in `Program Files (x86)\Inno Setup 6`).

```
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1   # dist\Fotothiki-<version>-windows-x64-setup.exe + dist\SHA256SUMS line
```

The script makes a venv in `build\windows\venv` (pinned packages), fetches the face models, runs PyInstaller
with `packaging/fotothiki.spec` (a folder with `fotothiki.exe`, icon, version resource, long-path manifest) and then
Inno Setup on `packaging/windows/fotothiki.iss`. Backup and Sync between computers need restic and Unison,
which come with the installer: `build.ps1` downloads the official builds (the versions and
SHA-256 checksums are written in the script), checks them and puts `restic.exe` and `unison.exe` next to
`fotothiki.exe`, with `THIRD-PARTY.txt` and Unison's licence. A new version of either means a new checksum in
the script. Sync over ssh uses the OpenSSH client that comes with Windows.

The installer is per-user (no administrator rights, `%LOCALAPPDATA%\Programs\Fotothiki`), with a Start menu
entry, an optional desktop shortcut and an uninstaller. Uninstalling removes only the installed files: settings
(`%APPDATA%\Fotothiki`), the cache and every photo library stay. Silent install:
`Fotothiki-<version>-windows-x64-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART`.

The Visual C++ runtime is not installed by the installer: PyInstaller puts `vcruntime140.dll` and the other
DLLs Python and PySide6 need next to `fotothiki.exe`, and `build.ps1` fails if `vcruntime140.dll` is missing.

The installer is not signed. SmartScreen shows "Windows protected your PC" on first run: click
"More info", then "Run anyway". To check a download, compare the hash with `SHA256SUMS`:
`(Get-FileHash Fotothiki-<version>-windows-x64-setup.exe).Hash` must equal the line's hash (case aside).
Test on a copy of some photos, never a real library.

## 3. Sign and notarize the macOS app **[owner]**

Needs an Apple Developer Program membership (paid), a "Developer ID Application" certificate in the login
keychain, and an app-specific password (or an App Store Connect API key) for notarytool. Nothing here is
done by the repository.

```
# once: store the notarization credentials in the keychain
xcrun notarytool store-credentials "fotothiki-notary" \
    --apple-id "APPLE_ID_EMAIL" --team-id "TEAMID" --password "APP_SPECIFIC_PASSWORD"

APP="dist/Fotothiki.app"
IDENTITY="Developer ID Application: NAME (TEAMID)"

# sign every Mach-O inside first, then the bundle, with the hardened runtime
find "$APP" -type f \( -name "*.dylib" -o -name "*.so" -o -perm +111 \) -print0 |
    xargs -0 -n1 codesign --force --timestamp --options runtime --sign "$IDENTITY"
codesign --force --timestamp --options runtime --sign "$IDENTITY" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

# notarize a zip, wait for the verdict, staple the ticket to the app
ditto -c -k --keepParent "$APP" dist/notarize.zip
xcrun notarytool submit dist/notarize.zip --keychain-profile "fotothiki-notary" --wait
xcrun stapler staple "$APP"
spctl --assess --type execute --verbose "$APP"      # expect: accepted, source=Notarized Developer ID

# the file users download, replacing the unsigned zip, and its checksum
rm dist/notarize.zip "dist/Fotothiki-<version>-macOS-arm64.zip"
ditto -c -k --keepParent "$APP" "dist/Fotothiki-<version>-macOS-arm64.zip"
(cd dist && grep -v macOS-arm64 SHA256SUMS > S.tmp; shasum -a 256 "Fotothiki-<version>-macOS-arm64.zip" >> S.tmp; mv S.tmp SHA256SUMS)
```

A PyInstaller bundle may need entitlements for the hardened runtime
(`com.apple.security.cs.allow-unsigned-executable-memory` and `com.apple.security.cs.disable-library-validation`);
if the signed app fails to start, add `--entitlements entitlements.plist` to the `codesign` calls and look at
`log show --last 2m --predicate 'process == "fotothiki"'`. Check the signed app launches before uploading.

## 4. Publish **[owner]**

Verify the downloaded files against `SHA256SUMS` first, on a different machine if possible.

GitHub release (the repository at `https://github.com/sasmargianakis/fotothiki`):

```
git push origin main v<version>
gh release create v<version> --repo sasmargianakis/fotothiki --title "Fotothiki <version>" --notes-file NOTES.md \
    dist/Fotothiki-<version>-x86_64.AppImage dist/Fotothiki-<version>-macOS-arm64.zip \
    dist/Fotothiki-<version>-windows-x64-setup.exe dist/Fotothiki-<version>-android-arm64.apk \
    dist/fotothiki-<version>-py3-none-any.whl dist/fotothiki-<version>.tar.gz dist/SHA256SUMS
```

## 5. After

- On a clean machine: `pipx install ./fotothiki-<version>-py3-none-any.whl` (the file from the release), `fotothiki --version`, `fotothiki --fetch-models`.
- Install the AppImage on the Debian PC and the app on the Mac from the downloaded files and open a
  small test folder.
- Install the APK from the release on an Android phone, over the previous version, and open the library.
- The website, [fotothiki.com](https://fotothiki.com/) (its own repository): put the version, the date, the file names and
  the sizes in `data/release.yaml`. Then run `scripts/check-release.py` there, which compares that file with the
  published release, and `scripts/check-docs.py`, which lists the guides that differ from `docs/` here. Titles,
  download links, structured data and `llms.txt` follow from `data/release.yaml`.
- Record the release in `CHANGELOG.md` before the build: the version list in the Linux app description
  (`packaging/linux/make_metainfo.py`) is made from it.

## Building the Linux AppImage by hand

`packaging/linux/build_in_container.sh` builds the AppImage in an Ubuntu 22.04 container with Docker and writes the list of bundled system libraries and their copyright files to
`dist/linux-system/`. If that list changes, update `licenses/linux-system/` from it.

## Source archives for the LGPL parts

Attach `qt-everywhere-src-<version>.tar.xz`, `pyside-setup-everywhere-src-<version>.tar.xz` and
`LibRaw-<version>.tar.gz` (the versions in `THIRD-PARTY-NOTICES.md`) to every release, next to the app bundles.
With the APK also `paramiko-<version>.tar.gz` (LGPL), and check the "Android app" table of
`THIRD-PARTY-NOTICES.md` against `mobile/app/android/app/build/python/pip/release/common/*.dist-info`.

### Desktop dependency review

Keep PySide6-Essentials and shiboken6 together at 6.12.1. Qualify the next
supported pair before April 2027, separately from a desktop NumPy update.
Run preview, thumbnail and face tests, then freeze and launch each desktop
bundle. Verify Qt platform plugins, image loading and model inference.
Before June 2027, compare the Ubuntu 22.04 builder with a supported successor.
Inspect bundled ELF version requirements with readelf --version-info and
launch on clean glibc 2.35 and current systems. Keep the 2.35 floor unless a
support change is approved. Build x86_64 AppImages on native x86_64 Linux.
