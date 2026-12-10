# Changelog

Versions 1.x were private and are not listed here.

## 2.0.0 (unreleased)

First public release.

### Name and licence

- Renamed from LR Light to **Fotothiki**: the package, the command (`fotothiki`; `lrlight` still works),
  the hidden folders (`.fotothiki`, `.fotothiki-held`), the settings and cache folders, and the saved
  password entries.
- An existing installation is converted automatically and nothing is deleted or overwritten. Settings, cache,
  Qt settings, saved passwords, each photo folder's `.lrlight`, the library's `.lrlight-held` and Unison's
  `~/.lrlight-sync` are all handled. An existing backup keeps its repository folder (`lrlight-backup`) and its
  old snapshot tag. `FOTOTHIKI_NO_MIGRATE=1` turns the conversion off. **Update every computer that shares a
  library before the next Sync.** See [docs/upgrading-from-lr-light.md](docs/upgrading-from-lr-light.md).
- Released under the GNU General Public License, version 3 or later. Third-party notices are in
  `THIRD-PARTY-NOTICES.md` and `licenses/`.
- New documentation: install, data and privacy, upgrading, backup and sync, contributing and security.

### Safety fixes

- **Moving a folder to another drive** uses its own staging folder, reports errors found while reading,
  keeps symbolic links, and removes from the source only the files that were copied and are unchanged.
- **Card import** compares a file with the same name and size by content, keeps a content fingerprint in the
  import ledger, and refuses a destination that appeared during the copy.
- **Moving photos** moves a photo and its edits together or not at all. What could not be reunited is
  reported, and Undo matches what really moved.
- **Gallery upload keys** are saved per server address. The key that was checked is the one saved, and a
  redirect to another address is refused, so a key is never sent to a different host.
- **SSH:** the first time a server or computer is used, its key fingerprint is shown ("Is this your
  server?", "Is this your other computer?") and must be confirmed before a password is sent. A changed key
  stops the connection and shows both fingerprints.
- **Gallery server:** deleting or expiring a gallery keeps a record until its files are really gone and
  retries on every sweep and after a restart. The server uses `PUBLIC_BASE_URL` for the links it makes and
  trusts proxy headers only from the addresses in `TRUSTED_PROXY_IPS`.

### Other changes

- The face models are no longer in the wheel. pip installs fetch them once with `fotothiki --fetch-models`
  (38 MB, checked against a SHA-256 value); the AppImage and the macOS app carry them.
- Build tools are pinned: Python packages for the app bundles in `packaging/constraints.txt`, and the
  AppImage tools by release and checksum.
- Python 3.13 and 3.14 are supported. The macOS build is for Apple Silicon and is not signed.
