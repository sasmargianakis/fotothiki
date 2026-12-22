"""Finding what an installation made before the app was renamed (LR Light -> Fotothiki). No Qt in this module.

Every old name lives here as a constant, next to the helpers that turn old data into new data. Nothing in this
module deletes or overwrites user data: it only renames, and where both an old and a new thing exist it keeps
both (the only removal is a legacy sidecar file whose bytes are identical to the one already in the new folder).

What is converted, and where it is called from:

- the settings and cache folders (``paths.config_dir`` / ``cache_dir``), once per process;
- the Qt settings (``__main__``, through :func:`migrate_qsettings`);
- the keychain service (``secrets``): a lookup under the old service name, see ``secrets.get_secret``;
- the per-folder ``.lrlight`` sidecar folders (``sidecar``, ``tagindex`` ...): :func:`migrate_folder` converts
  one folder when it is first used, :func:`migrate_library` a whole library at once (at start, before a Sync and
  before a Backup);
- the library's ``.lrlight-held`` folder (:func:`migrate_held`, also called by ``held``);
- Unison's own state folder (``unison.state_dir``, :func:`migrate_sync_state`), and the other computer's
  (:func:`remote_script`).

``FOTOTHIKI_NO_MIGRATE=1`` turns every automatic conversion off.
"""

from __future__ import annotations

import filecmp
import os
import shlex
import stat
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

KILL_SWITCH = "FOTOTHIKI_NO_MIGRATE"

# ---- new names -----------------------------------------------------------------------------
SIDECAR_DIR = ".fotothiki"
HELD_DIR = ".fotothiki-held"
SYNC_STATE_DIR = ".fotothiki-sync"
SERVICE = "fotothiki"
BASE_TAG = "fotothiki"
REPO_DIR = "fotothiki-backup"
APP_FOLDER = "fotothiki"
QSETTINGS_ORG = "fotothiki"

# ---- old names -----------------------------------------------------------------------------
OLD_SIDECAR_DIR = ".lrlight"
OLD_HELD_DIR = ".lrlight-held"
OLD_SYNC_STATE_DIR = ".lrlight-sync"
OLD_SERVICE = "lrlight"
OLD_TAG = "lrlight"
OLD_REPO_DIR = "lrlight-backup"
OLD_APP_FOLDER = "lrlight"
OLD_QSETTINGS_ORG = "lrlight"
OLD_PART_SUFFIX = ".lrlight-part"
OLD_RENAME_SUFFIX = ".lrlight-rename"
OLD_CACHE_ENV = "LRLIGHT_CACHE_DIR"
OLD_CONF_FILE = "lrlight.conf"  # Linux Qt settings, inside the old settings folder
NEW_CONF_FILE = "fotothiki.conf"

#: Names the sync must leave alone besides the current ones (see ``unison.IGNORE_NAMES``).
OLD_IGNORE_NAMES = (OLD_HELD_DIR, "*" + OLD_PART_SUFFIX, "*" + OLD_RENAME_SUFFIX)

_lock = threading.RLock()
_done: set[str] = set()  # folders looked at (converted, or nothing to convert)
_leftover: set[str] = set()  # folders where a ``.lrlight`` is still there after the attempt
_errors: dict[str, str] = {}
_held_done: set[str] = set()
_user_done: set[str] = set()
_sync_done: set[str] = set()
_library_locks: dict[str, threading.Lock] = {}


def disabled() -> bool:
    """True when ``FOTOTHIKI_NO_MIGRATE`` is set to anything but empty or 0, and always on Windows (no
    LR Light version ever ran there, so there is nothing to convert; the pure name helpers still work)."""
    if sys.platform == "win32":
        return True
    return os.environ.get(KILL_SWITCH, "").strip() not in ("", "0")


def reset() -> None:
    """Forget what was looked at (tests)."""
    with _lock:
        for memo in (_done, _leftover, _held_done, _user_done, _sync_done):
            memo.clear()
        _errors.clear()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _is_real_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _exists(path: str) -> bool:
    return os.path.lexists(path)


def _is_empty_dir(path: str) -> bool:
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is None
    except OSError:
        return False


def _same_bytes(a: str, b: str) -> bool:
    try:
        if not (stat.S_ISREG(os.lstat(a).st_mode) and stat.S_ISREG(os.lstat(b).st_mode)):
            return False
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def modernise_rel(rel: str) -> str:
    """``Trip/.lrlight/A.ARW.json`` -> ``Trip/.fotothiki/A.ARW.json`` (a path relative to a library)."""
    return "/".join(SIDECAR_DIR if part == OLD_SIDECAR_DIR else part for part in rel.split("/"))


# ---------------------------------------------------------------------------
# The settings and cache folders
# ---------------------------------------------------------------------------
def old_counterpart(new: Path) -> Path:
    """Where the old app kept what is now in ``new``: the same place under the old folder name."""
    return new.with_name(OLD_APP_FOLDER)


def migrate_user_folder(
    new: Path, old: Path | None = None, *, rename_files: dict[str, str] | None = None, merge_depth: int = 0
) -> bool:
    """Make the old settings (or cache) folder the new one. True when it was moved.

    When the new folder is missing (or empty) the old one is renamed. When both hold something, every entry of
    the old one that the new one lacks is moved across (nothing is overwritten) and what remains stays. ``rename_files`` renames files inside the moved
    folder when their new name is free (the Linux Qt settings file)."""
    new = Path(new)
    old = Path(old) if old is not None else old_counterpart(new)
    key = str(new)
    if disabled():
        return False
    with _lock:
        if key in _user_done:
            return False
        _user_done.add(key)
        try:
            if not os.path.isdir(old):
                return False
            if _exists(str(new)):
                if not _is_real_dir(str(new)):
                    return False
                if _is_empty_dir(str(new)):
                    os.rmdir(new)
                else:
                    moved = merge_missing(old, new, depth=merge_depth)
                    _rename_files(new, rename_files)
                    return moved
            new.parent.mkdir(parents=True, exist_ok=True)
            os.rename(old, new)
        except OSError:
            return False
        _rename_files(new, rename_files)
        return True


def _rename_files(folder: Path, rename_files: dict[str, str] | None) -> None:
    for before, after in (rename_files or {}).items():
        src, dst = folder / before, folder / after
        try:
            if src.is_file() and not _exists(str(dst)):
                os.rename(src, dst)
        except OSError:
            pass


def merge_missing(old: Path | str, new: Path | str, depth: int = 0) -> bool:
    """Move every entry of ``old`` that ``new`` does not have into ``new``; never overwrite. With ``depth`` > 0 a
    folder present on both sides is merged the same way one level down. ``old`` is removed when nothing is left
    in it. True when something was moved."""
    moved = False
    try:
        with os.scandir(old) as entries:
            names = [e.name for e in entries]
    except OSError:
        return False
    for name in names:
        src, dst = os.path.join(old, name), os.path.join(new, name)
        try:
            if not _exists(dst):
                os.rename(src, dst)
                moved = True
            elif depth > 0 and _is_real_dir(src) and _is_real_dir(dst):
                moved = merge_missing(src, dst, depth - 1) or moved
        except OSError:
            continue
    try:
        os.rmdir(old)
    except OSError:
        pass
    return moved


def migrate_config_folder(new: Path) -> bool:
    files = None if sys.platform == "darwin" or sys.platform.startswith("win") else {OLD_CONF_FILE: NEW_CONF_FILE}
    return migrate_user_folder(new, rename_files=files)


def migrate_cache_folder(new: Path) -> bool:
    return migrate_user_folder(new)


# ---------------------------------------------------------------------------
# Qt settings
# ---------------------------------------------------------------------------
def migrate_qsettings(new, old) -> int:
    """Copy every key of the ``old`` QSettings into ``new`` when ``new`` has none. The old ones stay as they are.
    Returns how many keys were copied. Both are QSettings-like (``allKeys``, ``value``, ``setValue``, ``sync``)."""
    if disabled():
        return 0
    # On macOS a QSettings also shows the system-wide defaults ("fallbacks"), so a brand-new one is never
    # empty and an old one lists keys that are not the app's. Look at the app's own keys only.
    restore = []
    for settings in (new, old):
        if hasattr(settings, "setFallbacksEnabled"):
            restore.append((settings, settings.fallbacksEnabled()))
            settings.setFallbacksEnabled(False)
    try:
        if new.allKeys():
            return 0
        keys = list(old.allKeys())
        if not keys:
            return 0
        for key in keys:
            new.setValue(key, old.value(key))
        new.sync()
        return len(keys)
    finally:
        for settings, enabled in restore:
            settings.setFallbacksEnabled(enabled)


# ---------------------------------------------------------------------------
# One folder's sidecar folder
# ---------------------------------------------------------------------------
OK, NONE, RENAMED, MERGED, LEFTOVER, ERROR = "ok", "none", "renamed", "merged", "leftover", "error"


def _convert(folder: str) -> str:
    """Turn ``<folder>/.lrlight`` into ``<folder>/.fotothiki``. Returns what happened."""
    old = os.path.join(folder, OLD_SIDECAR_DIR)
    if not _is_real_dir(old):  # absent, a file, or a link: not ours to touch
        return NONE
    new = os.path.join(folder, SIDECAR_DIR)
    if not _exists(new):
        try:
            os.rename(old, new)
            return RENAMED
        except OSError as exc:
            if _exists(new):  # it appeared in the meantime: merge below
                pass
            else:
                _errors[folder] = exc.strerror or str(exc)
                return ERROR
    if not _is_real_dir(new):
        return LEFTOVER  # a file or a link where the folder should be: keep both
    left = False
    try:
        with os.scandir(old) as entries:
            names = [e.name for e in entries]
    except OSError as exc:
        _errors[folder] = exc.strerror or str(exc)
        return ERROR
    for name in names:
        src, dst = os.path.join(old, name), os.path.join(new, name)
        try:
            if not _exists(dst):
                os.rename(src, dst)
            elif _same_bytes(src, dst):
                os.unlink(src)  # the same bytes are already in the new folder
            else:
                left = True  # different: both stay
        except OSError as exc:
            _errors[folder] = exc.strerror or str(exc)
            left = True
    try:
        os.rmdir(old)
    except OSError:
        left = True
    return LEFTOVER if left else MERGED


def migrate_folder(folder: Path | str, force: bool = False) -> str:
    """Convert ``<folder>/.lrlight`` once per process (cheap after the first call). Never raises.

    Returns "none", "renamed", "merged", "leftover" (some legacy files stayed: different from the new ones, or
    not movable), "error", or "ok" for a folder that was already looked at."""
    key = os.fspath(folder)
    if not force and key in _done:
        return OK
    if disabled():
        return NONE
    with _lock:
        if not force and key in _done:
            return OK
        _leftover.discard(key)
        _errors.pop(key, None)
        try:
            result = _convert(key)
        except OSError as exc:  # anything unforeseen: swallowed and remembered
            _errors[key] = exc.strerror or str(exc)
            result = ERROR
        if result in (LEFTOVER, ERROR):
            _leftover.add(key)
        _done.add(key)
        return result


def has_leftovers(folder: Path | str) -> bool:
    return os.fspath(folder) in _leftover


def readable_sidecar(photo: Path) -> Path:
    """The file to read ``photo``'s sidecar from: the new one, or - when its folder could not be converted
    (read-only media) and the new one is missing - the old one. Writes always use the new path."""
    photo = Path(photo)
    folder = os.fspath(photo.parent)
    migrate_folder(folder)
    new = photo.parent / SIDECAR_DIR / f"{photo.name}.json"
    if folder in _leftover and not _exists(str(new)):
        old = photo.parent / OLD_SIDECAR_DIR / f"{photo.name}.json"
        if old.is_file():
            return old
    return new


# ---------------------------------------------------------------------------
# A library's holding folder
# ---------------------------------------------------------------------------
def migrate_held(root: Path | str, force: bool = False) -> str:
    """``<root>/.lrlight-held`` -> ``<root>/.fotothiki-held``: renamed, or (when both exist) what is not in the new
    one yet is moved over and the rest stays. Once per process per root. Never raises."""
    root = os.fspath(root)
    if not force and root in _held_done:
        return OK
    if disabled():
        return NONE
    with _lock:
        if not force and root in _held_done:
            return OK
        _held_done.add(root)
        old, new = os.path.join(root, OLD_HELD_DIR), os.path.join(root, HELD_DIR)
        if not _is_real_dir(old):
            return NONE
        try:
            if not _exists(new):
                os.rename(old, new)
                return RENAMED
            if not _is_real_dir(new):
                return LEFTOVER
            left = False
            with os.scandir(old) as entries:
                names = [e.name for e in entries]
            for name in names:
                src, dst = os.path.join(old, name), os.path.join(new, name)
                try:
                    if not _exists(dst):
                        os.rename(src, dst)
                    else:
                        left = True
                except OSError:
                    left = True
            try:
                os.rmdir(old)
            except OSError:
                left = True
            return LEFTOVER if left else MERGED
        except OSError:
            return ERROR


# ---------------------------------------------------------------------------
# A whole library
# ---------------------------------------------------------------------------
@dataclass
class Report:
    folders: int = 0  # sidecar folders converted (renamed or merged)
    scanned: int = 0  # folders looked at
    held: str = ""  # what happened to the root's holding folder
    leftovers: list[str] = field(default_factory=list)  # folders where legacy sidecar files stayed
    errors: list[str] = field(default_factory=list)  # "<folder>: reason"
    cancelled: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.folders) or self.held in (RENAMED, MERGED)


def _library_lock(root: str) -> threading.Lock:
    with _lock:
        return _library_locks.setdefault(root, threading.Lock())


def migrate_library(root: Path | str, cancelled: Callable[[], bool] | None = None) -> Report:
    """Convert every sidecar folder below ``root`` and ``root``'s holding folder. Symbolic links are not followed
    and holding folders are not entered. Two calls for the same root run one after the other. Never raises."""
    report = Report()
    root = os.fspath(root)
    if disabled():
        return report
    with _library_lock(root):
        try:
            report.held = migrate_held(root, force=True)
        except Exception as exc:  # pragma: no cover - migrate_held does not raise
            report.errors.append(f"{root}: {exc}")
        stack = [root]
        while stack:
            if cancelled is not None and cancelled():
                report.cancelled = True
                break
            folder = stack.pop()
            try:
                with os.scandir(folder) as entries:
                    listing = list(entries)
            except OSError:
                continue
            report.scanned += 1
            has_old = False
            for entry in listing:
                name = entry.name
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if name == OLD_SIDECAR_DIR:
                    has_old = True
                elif name in (SIDECAR_DIR, HELD_DIR, OLD_HELD_DIR):
                    continue
                else:
                    stack.append(entry.path)
            if has_old:
                result = migrate_folder(folder, force=True)
                if result in (RENAMED, MERGED):
                    report.folders += 1
                if result in (LEFTOVER, ERROR):
                    report.leftovers.append(folder)
                if folder in _errors:
                    report.errors.append(f"{folder}: {_errors[folder]}")
            else:
                with _lock:
                    _done.add(folder)
    return report


# ---------------------------------------------------------------------------
# Unison's state folder
# ---------------------------------------------------------------------------
def migrate_sync_state(home: Path | str) -> bool:
    """``<home>/.lrlight-sync`` -> ``<home>/.fotothiki-sync`` when the new one is missing, so the archives of
    a pair that was synchronised before are found again. Once per process. True when it was renamed."""
    if disabled():
        return False
    home = os.fspath(home)
    new, old = os.path.join(home, SYNC_STATE_DIR), os.path.join(home, OLD_SYNC_STATE_DIR)
    with _lock:
        if new in _sync_done:
            return False
        _sync_done.add(new)
        try:
            if not os.path.isdir(old):
                return False
            if _exists(new):  # archives are single files one level down in unison/: merge there too
                return _is_real_dir(new) and merge_missing(old, new, depth=1)
            os.rename(old, new)
            return True
        except OSError:
            return False


def remote_script(root: str, home: str = "") -> str:
    """A POSIX sh script for the other computer: rename its ``~/.lrlight-sync`` and convert its library the way
    :func:`migrate_sync_state` and :func:`migrate_library` do, never overwriting anything. Prints
    ``LRL_MIGRATE_FAIL <what>`` for each thing that could not be moved; always exits 0."""
    h = shlex.quote(home) if home else '"$HOME"'
    return f"""LRL_ROOT={shlex.quote(root)}
LRL_HOME={h}
if [ ! -e "$LRL_HOME/{SYNC_STATE_DIR}" ] && [ ! -L "$LRL_HOME/{SYNC_STATE_DIR}" ] && [ -d "$LRL_HOME/{OLD_SYNC_STATE_DIR}" ]; then
  mv -- "$LRL_HOME/{OLD_SYNC_STATE_DIR}" "$LRL_HOME/{SYNC_STATE_DIR}" 2>/dev/null || echo "LRL_MIGRATE_FAIL state"
fi
cd "$LRL_ROOT" 2>/dev/null || exit 0
if [ -d {OLD_HELD_DIR} ] && [ ! -L {OLD_HELD_DIR} ] && [ ! -e {HELD_DIR} ] && [ ! -L {HELD_DIR} ]; then
  mv -- {OLD_HELD_DIR} {HELD_DIR} 2>/dev/null || echo "LRL_MIGRATE_FAIL held"
fi
find . \\( -name {HELD_DIR} -o -name {OLD_HELD_DIR} \\) -prune -o -type d -name {OLD_SIDECAR_DIR} -exec sh -c '
  for d; do
    n="${{d%/{OLD_SIDECAR_DIR}}}/{SIDECAR_DIR}"
    if [ ! -e "$n" ] && [ ! -L "$n" ]; then
      mv -- "$d" "$n" 2>/dev/null || echo "LRL_MIGRATE_FAIL $d"
    fi
  done' sh {{}} + 2>/dev/null
exit 0
"""
