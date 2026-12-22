"""The holding folder: where a sync puts what it deletes or replaces, for 30 days. No Qt in this module.

Each library has a hidden ``.fotothiki-held`` folder at its top (on a drive it is on the drive, so it travels with
it). While Unison runs it drops the files it removes or overwrites into ``.fotothiki-held/incoming`` with their
original relative paths. When the run is over that folder is *sealed*: renamed to a batch named after the local
time (``2026-12-06_224105``), which is what the user sees, restores from and what expires.

This is the only code in the app that deletes photos for good (``expire`` and ``empty``). Every delete goes
through ``_remove_tree``, which refuses a target that is not strictly inside ``<root>/.fotothiki-held`` and never
follows a symbolic link, so a mistake elsewhere (a bad batch name, a link planted in the folder) cannot reach the
library itself. Restore and empty exist only for the computer that holds the files; the ``remote_*`` helpers
read and seal but never delete.

A storage sync has two more holding folders. On the device, what it removes or replaces goes to
``.fotothiki-held/incoming-storage`` and is sealed into an ordinary batch when the sync ends. On the storage,
it goes to ``.fotothiki-storage/held/<UTC time>_<device>/``; ``expire_storage`` and ``empty_storage`` are the
only code that removes files from a storage for good (``restore_storage`` only copies a held file back down
to this device, and leaves the storage as it is). They work through a ``HeldStorage``
(``core/storagesync/steps.py``), which refuses every path outside that folder, and they count a batch's age by
the storage's own clock, from the marker the batch got when its sync ended, so a device whose clock is wrong
cannot empty one early. A batch without that marker is never emptied by age: the dates of the files in it are
their own (a photo from 2019 keeps its date when it is moved there). The marker holds the days the device that
closed the batch promised; no device empties a batch sooner than that, whatever its own setting.

Nothing here ever trusts a look over a folder that could not be read (it counts as holding something), and a
file put back into the library is reached one folder at a time, never through a link, and gets its name only
while that name is free (``core/noreplace.py``).
"""

from __future__ import annotations

import hashlib
import json
import stat as stat_module
import os
import re
import secrets
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import fsutil, legacy, noreplace

HELD_DIR = legacy.HELD_DIR
INCOMING = "incoming"
INCOMING_STORAGE = "incoming-storage"  # the storage sync's own, so it never seals a batch Unison is filling
STAMP_FORMAT = "%Y-%m-%d_%H%M%S"

_BATCH_NAME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(\d{2})(?:-(\d+))?$")
# Unison keeps an older copy of a file it holds twice in one batch as "<name>.<n>.lrheld".
_VERSION_SUFFIX = re.compile(r"\.\d+\.lrheld$")


class HeldError(Exception):
    """A refused or failed operation, with a sentence for the user in ``message``."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class HeldFile:
    rel: str  # POSIX path inside the batch, as stored
    size: int

    @property
    def original(self) -> str:
        """The path the file had in the library (a ``.1.lrheld`` version suffix removed)."""
        return _VERSION_SUFFIX.sub("", self.rel)


@dataclass(frozen=True)
class Batch:
    name: str  # "2026-12-06_224105", or "...-2" when two syncs ended in the same second
    held_on: datetime  # naive, local time
    files: tuple[HeldFile, ...] = field(default=())

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


@dataclass(frozen=True)
class Restored:
    restored: list[str] = field(default_factory=list)  # library paths put back
    clashes: list[str] = field(default_factory=list)  # a file is there now: left in the holding folder
    failed: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)


def held_dir(root: Path | str) -> Path:
    return Path(root) / HELD_DIR


def incoming_dir(root: Path | str, name: str = INCOMING) -> Path:
    if name not in (INCOMING, INCOMING_STORAGE):
        raise HeldError("That is not a folder a sync fills.")
    return held_dir(root) / name


def batch_time(name: str) -> datetime | None:
    """The local time a batch folder name stands for, or None when the name is not one of ours."""
    match = _BATCH_NAME.match(name)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def stamp(now: datetime) -> str:
    return now.strftime(STAMP_FORMAT)


def _naive(now: datetime) -> datetime:
    return now.replace(tzinfo=None) if now.tzinfo else now


# ---------------------------------------------------------------------------
# Safety: every delete goes through here
# ---------------------------------------------------------------------------
def _is_inside_held(root: Path, target: Path) -> bool:
    """True only when ``target`` is strictly inside the real ``<root>/.fotothiki-held``.

    The folder itself must be a real directory, not a link, and the target's parent is resolved while the
    target's own name is not (a link is removed, never followed).
    """
    held = held_dir(root)
    try:
        if fsutil.is_link(held) or not held.is_dir():
            return False
        real_held = held.resolve(strict=True)
        probe = Path(os.path.abspath(target))
        real = probe.parent.resolve(strict=True) / probe.name
    except (OSError, RuntimeError):
        return False
    return real != real_held and real_held in real.parents


def _count_tree(path: Path) -> tuple[int, int]:
    """(files, bytes) under ``path`` without following links; a link counts as a file of its own size."""
    count = size = 0
    try:
        if fsutil.is_link(path) or path.is_file():
            return 1, path.lstat().st_size
    except OSError:
        return 0, 0
    for folder, _dirs, files in fsutil.walk(path):
        for name in files:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
                count += 1
            except OSError:
                continue
        for name in _dirs:  # a link to a folder is listed here and is not descended into
            full = os.path.join(folder, name)
            if fsutil.islink_quiet(full):
                count += 1
    return count, size


def _remove_tree(root: Path, target: Path) -> tuple[int, int]:
    """Delete ``target`` for good. Returns (files, bytes) removed. Refuses anything outside the holding folder."""
    if not _is_inside_held(root, target):
        raise HeldError(f"Refusing to remove {target}: it is not inside the holding folder.")
    count, size = _count_tree(target)
    if fsutil.is_link(target) or not target.is_dir():
        fsutil.remove_file(target)
        return count, size
    for folder, dirs, files in fsutil.walk(target, topdown=False):
        for name in files:
            fsutil.remove_file(os.path.join(folder, name))
        for name in dirs:
            full = os.path.join(folder, name)
            if fsutil.islink_quiet(full):
                fsutil.remove_file(full)
            else:
                fsutil.remove_dir(full)
    fsutil.remove_dir(target)
    return count, size


def _prune_empty(root: Path, start: Path, stop: Path) -> None:
    """rmdir ``start`` and its parents while they are empty, up to (not including) ``stop``. Never removes files."""
    current = start
    while current != stop and stop in current.parents and _is_inside_held(root, current):
        try:
            fsutil.remove_dir(current)
        except OSError:
            return
        current = current.parent


# ---------------------------------------------------------------------------
# This computer's holding folder
# ---------------------------------------------------------------------------
def ensure_held_local(root: Path | str) -> Path:
    """Create ``<root>/.fotothiki-held``: Unison dies with a fatal error when the parent of its backup folder is missing."""
    legacy.migrate_held(root)
    path = held_dir(root)
    if fsutil.is_link(path):
        raise HeldError(f"{path} is a link; remove it so the sync can keep its holding folder there.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _has_content(path: Path) -> bool:
    """True when anything but folders is in ``path``, and when a folder in it could not be read: what could not
    be seen counts as content, never as empty."""
    unreadable: list[OSError] = []
    for folder, dirs, files in fsutil.walk(path, onerror=unreadable.append):
        if files or any(fsutil.islink_quiet(os.path.join(folder, d)) for d in dirs):
            return True
    return bool(unreadable)


def _remove_empty_folders(root: Path, top: Path) -> None:
    """rmdir every folder in ``top`` and ``top`` itself, deepest first. A folder that holds anything, or that
    could not be read, stays (rmdir refuses it): nothing but empty folders is ever removed here."""
    if not _is_inside_held(root, top) or fsutil.is_link(top):
        return
    for folder, dirs, _files in fsutil.walk(top, topdown=False):
        for name in dirs:
            full = os.path.join(folder, name)
            if not fsutil.islink_quiet(full):
                try:
                    fsutil.remove_dir(full)
                except OSError:
                    pass
    try:
        fsutil.remove_dir(top)
    except OSError:
        pass


def seal(root: Path | str, now: datetime, incoming_name: str = INCOMING) -> str | None:
    """Turn ``incoming`` into a batch named after ``now``. An ``incoming`` without files is just removed.
    ``incoming_name``: ``INCOMING_STORAGE`` for what a storage sync put aside."""
    root = Path(root)
    legacy.migrate_held(root)
    incoming = incoming_dir(root, incoming_name)
    if fsutil.is_link(incoming) or not incoming.is_dir() or not _is_inside_held(root, incoming):
        return None
    if not _has_content(incoming):
        _remove_empty_folders(root, incoming)  # rmdir only: a file that arrived meanwhile stays where it is
        return None
    base = stamp(_naive(now))
    name, n = base, 1
    while os.path.lexists(held_dir(root) / name):
        n += 1
        name = f"{base}-{n}"
    fsutil.rename(incoming, held_dir(root) / name)
    return name


def _batch_folders(root: Path) -> list[tuple[str, datetime, Path]]:
    folder = held_dir(root)
    found = []
    if fsutil.is_link(folder):  # a link in place of the folder: never look through it
        return found
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    for entry in entries:
        when = batch_time(entry.name)
        try:
            # a junction is a folder to ``is_dir`` on Windows; it is a link all the same and is never looked through
            real_dir = (when is not None and entry.is_dir(follow_symlinks=False)
                        and not fsutil.is_link_entry(entry))
        except OSError:
            real_dir = False
        if real_dir:
            found.append((entry.name, when, Path(entry.path)))
    found.sort(key=lambda t: (t[1], t[0]), reverse=True)
    return found


def _files_in(folder: Path) -> list[HeldFile]:
    files = []
    for current, dirs, names in fsutil.walk(folder):
        dirs.sort()
        for name in sorted(names):
            full = Path(current) / name
            try:
                size = full.lstat().st_size
            except OSError:
                continue
            files.append(HeldFile(full.relative_to(folder).as_posix(), size))
    return files


def batches(root: Path | str) -> list[Batch]:
    """The sealed batches, newest first."""
    legacy.migrate_held(root)
    return [Batch(name, when, tuple(_files_in(path))) for name, when, path in _batch_folders(Path(root))]


def stats(root: Path | str) -> tuple[int, int]:
    """(files, bytes) held here, an unsealed ``incoming`` included."""
    root = Path(root)
    legacy.migrate_held(root)
    count = size = 0
    paths = [path for _n, _w, path in _batch_folders(root)]
    for name in (INCOMING, INCOMING_STORAGE):
        incoming = incoming_dir(root, name)
        if not fsutil.is_link(held_dir(root)) and incoming.is_dir() and not fsutil.is_link(incoming):
            paths.append(incoming)
    for path in paths:
        c, s = _count_tree(path)
        count += c
        size += s
    return count, size


def expire(root: Path | str, days: int, now: datetime, *, storage_incoming: bool = True) -> tuple[int, int]:
    """Remove the batches held for ``days`` days or more. Returns (files, bytes) removed for good.

    A leftover ``incoming`` (a sync that never finished) is sealed first, so it gets its full time like any other
    batch; so is a leftover ``incoming-storage``, unless ``storage_incoming`` is False (the computer-to-computer
    Sync: only the storage sync, holding its own lock, may seal that one, as its journal may still name files in
    it). This must not run while a sync is running. Folders in ``.fotothiki-held`` that are not batches are left
    alone.
    """
    root = Path(root)
    legacy.migrate_held(root)
    now = _naive(now)
    days = max(1, int(days))
    seal(root, now)
    if storage_incoming:
        seal(root, now, INCOMING_STORAGE)
    count = size = 0
    for _name, when, path in _batch_folders(root):
        if when + timedelta(days=days) <= now:
            try:
                c, s = _remove_tree(root, path)
            except OSError:
                if not fsutil.WINDOWS:
                    raise
                continue  # Windows: a file still in use; the batch stays and is tried again next time
            count += c
            size += s
    return count, size


def _names(batches) -> frozenset[str] | None:
    """The batch names a confirmation listed. One name alone is refused: it would be taken letter by letter."""
    if batches is None:
        return None
    if isinstance(batches, (str, bytes)):
        raise TypeError("batches: a list of batch names")
    return frozenset(batches)


def empty(root: Path | str, batches=None) -> tuple[int, int]:
    """Remove everything held: every batch and ``incoming``. Returns (files, bytes) removed for good.

    ``batches``: only the batches of these names (the ones the owner was shown); then a batch that came after
    that look, and an unsealed ``incoming``, stay."""
    batches = _names(batches)
    root = Path(root)
    legacy.migrate_held(root)
    count = size = 0
    targets = [path for name, _w, path in _batch_folders(root) if batches is None or name in batches]
    for name in (INCOMING, INCOMING_STORAGE) if batches is None else ():
        incoming = incoming_dir(root, name)
        if not fsutil.is_link(held_dir(root)) and os.path.lexists(incoming):
            targets.append(incoming)
    for path in targets:
        c, s = _remove_tree(root, path)
        count += c
        size += s
    return count, size


# ---------------------------------------------------------------------------
# The holding folder on a storage
# ---------------------------------------------------------------------------
STORAGE_CLOSED = ".closed"  # the marker a storage batch gets when its sync ends (``steps.CLOSED``)
DAY = 86400.0
ABANDONED = DAY  # an open batch begun this long ago is taken for a sync that will not come back
PROMISED = 30  # the days the design promises for the storage's holding folder (``DEFAULT_HOLD_DAYS``)
_MARKER_MAX = 4096


def marker_data(keep_days: int) -> bytes:
    """What a storage batch's marker holds: the days the device that closed it promised to keep it."""
    return (json.dumps({"keep_days": max(1, int(keep_days))}) + "\n").encode("utf-8")


def marker_days(store, path: str) -> int | None:
    """Recognize only markers we actually write. A nonempty legacy .closed
    may be a held file or a damaged promise. Neither can safely expire."""
    raw = b""
    for piece in store.read(path):
        raw += piece
        if len(raw) > _MARKER_MAX:
            return None
    if not raw:
        return PROMISED
    try:
        days = json.loads(raw.decode("utf-8"))["keep_days"]
    except (ValueError, KeyError, TypeError):
        return None
    if type(days) is int and 1 <= days <= 10**9 and raw == marker_data(days):
        return days
    return None


@dataclass(frozen=True)
class StorageBatch:
    name: str  # "20261212T101500Z_<device id>"
    closed: bool  # its sync ended; an open one is still being filled, or its sync was killed
    held_at: float | None  # the date the storage gave its marker; None while it is open, or without dates
    count: int
    size: int
    promised: int | None = field(default=None, compare=False)


def _storage_batch(store, name: str) -> tuple[StorageBatch, list]:
    """One batch and its files (the marker left out)."""
    files, marker = [], None
    for entry in store.list(name):
        if entry.is_dir:
            continue
        if entry.path.rsplit("/", 1)[-1] == STORAGE_CLOSED and entry.path.count("/") == 3:
            marker = entry
            continue
        files.append(entry)
    promised = None
    if marker is not None:
        promised = marker_days(store, marker.path) if marker.size else PROMISED
        if promised is None:
            files.append(marker)  # visible for restore or explicit Empty, never expired automatically
            marker = None
    held_at = marker.modified if marker is not None else None
    return StorageBatch(name, marker is not None, held_at, len(files), sum(f.size for f in files), promised), files


def storage_batches(store) -> list[StorageBatch]:
    """The batches in the storage's holding folder, oldest name first. ``store``: a ``HeldStorage``."""
    return [_storage_batch(store, name)[0] for name in store.batches()]


def _empty_storage_batch(store, name: str, *, expires: StorageBatch | None = None) -> tuple[int, int]:
    batch, files = _storage_batch(store, name)
    if expires is not None and (batch != expires or batch.promised != expires.promised):
        return 0, 0  # changed or re-sealed since the age check
    count = size = 0
    for entry in files:
        if store.delete(entry.path):
            count += 1
            size += entry.size
    marker = f"{_storage_held(store)}/{name}/{STORAGE_CLOSED}"
    if batch.closed:
        store.delete(marker)
    folders = sorted((e.path for e in store.list(name) if e.is_dir), key=lambda p: p.count("/"), reverse=True)
    for folder in [*folders, f"{_storage_held(store)}/{name}"]:
        store.remove_folder(folder)  # only ever an empty one
    return count, size


def _storage_held(store) -> str:
    return store.folder


def expire_storage(store, days: int, storage_now: float | None) -> tuple[int, int]:
    """Remove the storage's batches held long enough. Returns (files, bytes) removed for good.

    Every device shares these batches, so no device can shorten what another was promised: a batch is kept for
    the longer of ``days`` (this device's setting) and the days written in its marker by the device that closed
    it; a batch whose marker holds no days is kept for the longer of ``days`` and ``PROMISED`` (30).

    ``storage_now`` is the date the storage itself gave a file written just now. A batch's age is that against
    the date the storage gave the batch's marker. No device's own clock is asked. Where the storage gives no
    dates, nothing is removed.

    A batch whose sync never closed it (its device was lost in the middle) is not emptied. When its name says
    it was begun more than a day ago it gets its marker now, and its days start from there.
    """
    days = max(1, int(days))
    count = size = 0
    if storage_now is None:
        return count, size
    for batch in storage_batches(store):
        if not batch.closed:
            begun = store.begun(batch.name)
            if batch.count and begun is not None and begun + ABANDONED <= storage_now:
                store.close(batch.name)
            continue
        if batch.held_at is None or batch.held_at + days * DAY > storage_now:
            continue
        keep = max(days, batch.promised or PROMISED)
        if batch.held_at + keep * DAY <= storage_now:
            c, s = _empty_storage_batch(store, batch.name, expires=batch)
            count += c
            size += s
    return count, size


def empty_storage(store, batches=None, *, library_id: str | None = None) -> tuple[int, int]:
    """Remove the storage's holding folder for good (the owner's "Empty now"). Returns (files, bytes).

    What the owner was shown is what goes: ``batches``, the names of the batches the confirmation listed (a
    batch that came after that look stays; None: every batch), on the storage of ``library_id``, the library
    that was looked at. That is checked again on the storage opened now: another library there (another drive
    in the same place) raises ``HeldError`` and nothing is removed.
    """
    batches = _names(batches)
    if library_id is not None and store.library_id() != library_id:
        raise HeldError(
            "The storage holds another library than the one whose holding folder was shown. Nothing was removed."
        )
    names = [name for name in store.batches() if batches is None or name in batches]
    count = size = 0
    for name in names:
        c, s = _empty_storage_batch(store, name)
        count += c
        size += s
    return count, size


# A second file held under the same name in one batch on the storage is "<name>.<n>.fotothiki-held".
_STORAGE_VERSION = re.compile(r"\.\d+\.fotothiki-held$")
_PART = ".fotothiki-part"  # as neversync.PART_SUFFIX: a file that is still being written


def storage_files(store, batch: str) -> list[HeldFile]:
    """The files of one batch in the storage's holding folder, by name. ``store``: a ``HeldStorage``.
    ``rel`` is the path inside the batch; ``storage_original`` gives the library path it had."""
    start = len(f"{_storage_held(store)}/{batch}/")
    return sorted((HeldFile(entry.path[start:], entry.size) for entry in _storage_batch(store, batch)[1]), key=lambda f: f.rel)


def storage_original(rel: str) -> str:
    """The library path of a file held on the storage (a ``.2.fotothiki-held`` version suffix removed)."""
    return _STORAGE_VERSION.sub("", rel)


def restore_storage(store, root: Path | str, batch: str, rel: str) -> Restored:
    """Copy a file held on the storage, or everything held under a folder (``rel`` empty: the whole batch),
    back to where it was in the library on this device. ``store``: a ``HeldStorage``.

    Never overwrites: a file that is there now is a clash and is reported. A file arrives under a temporary
    name and gets its real one only when it is whole. Nothing on the storage is changed: the held copy stays
    until its days are over. The next sync sends the restored file up as a new one, for every device.
    """
    root = Path(root)
    rel = _clean_rel(rel)
    result = Restored()
    wanted = [f for f in storage_files(store, batch) if not rel or f.rel == rel or f.rel.startswith(rel + "/")]
    if not wanted:
        raise HeldError("That file is not in the storage's holding folder any more.")
    for held_file in wanted:
        target_rel = storage_original(held_file.rel)
        parts = target_rel.split("/")
        if parts[0] in (HELD_DIR, legacy.OLD_HELD_DIR) or any(p in ("", ".", "..") for p in parts):
            result.failed.append((target_rel, "That path cannot be restored."))
            continue
        target = root / target_rel
        if os.path.lexists(target) or _blocked_by_file(root, target.parent):
            result.clashes.append(target_rel)
            continue
        temp = f"{parts[-1]}.{secrets.token_hex(4)}{_PART}"
        folder = None
        try:
            # Reached one folder at a time, never through a link: a link on the way could lead out of the library.
            with noreplace.folder(root, parts[:-1], create=True) as folder:
                try:
                    size = 0
                    with folder.create_new(temp) as out:
                        for piece in store.read(f"{_storage_held(store)}/{batch}/{held_file.rel}"):
                            size += len(piece)
                            out.write(piece)
                        out.flush()
                        os.fsync(out.fileno())
                    if size != held_file.size:
                        raise OSError("The copy from the storage is not whole.")
                    if not folder.move_within(temp, parts[-1]):
                        result.clashes.append(target_rel)  # a file got there meanwhile: it stays as it is
                        continue
                finally:
                    try:
                        folder.unlink(temp)
                    except OSError:
                        pass
        except noreplace.Blocked:
            result.failed.append((target_rel, _THROUGH_A_LINK))
            continue
        except Exception as exc:  # the storage's own errors too: one file that fails does not stop the rest
            result.failed.append((target_rel, getattr(exc, "strerror", None) or str(exc)))
            continue
        result.restored.append(target_rel)
    return result


_THROUGH_A_LINK = "A folder on the way there is a link or a file; nothing was put there."


def _clean_rel(rel: str) -> str:
    rel = rel.strip("/")
    parts = [p for p in rel.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise HeldError(f"{rel!r} is not a path inside a batch.")
    return "/".join(parts)


def restore(root: Path | str, batch: str, rel: str) -> Restored:
    """Move a held file, or a held folder with what is in it, back to where it was in the library.

    Never overwrites: a file that is there now is a clash, stays held and is reported. Emptied folders and an
    emptied batch are removed (with rmdir: nothing else is ever deleted here).
    """
    root = Path(root)
    legacy.migrate_held(root)
    if batch_time(batch) is None:
        raise HeldError(f"{batch!r} is not a holding batch.")
    rel = _clean_rel(rel)
    batch_dir = held_dir(root) / batch
    source = batch_dir / rel if rel else batch_dir
    if not _is_inside_held(root, batch_dir) or fsutil.is_link(batch_dir) or not batch_dir.is_dir():
        raise HeldError("That batch is not in the holding folder any more.")
    if not os.path.lexists(source) or (rel and not _is_inside_held(root, source)):
        raise HeldError("That file is not in the holding folder any more.")

    result = Restored()
    wanted: list[Path] = []
    if source.is_dir() and not fsutil.is_link(source):
        for current, dirs, names in fsutil.walk(source):
            dirs.sort()
            wanted += [Path(current) / n for n in sorted(names)]
            wanted += [Path(current) / d for d in sorted(dirs) if fsutil.islink_quiet(os.path.join(current, d))]
    else:
        wanted.append(source)

    for path in wanted:
        held_rel = path.relative_to(batch_dir).as_posix()
        # a file held by an older version sits in ".lrlight"; it goes back into ".fotothiki"
        target_rel = legacy.modernise_rel(_VERSION_SUFFIX.sub("", held_rel))
        if target_rel.split("/", 1)[0] in (HELD_DIR, legacy.OLD_HELD_DIR):
            result.failed.append((target_rel, "That path is inside the holding folder."))
            continue
        target = root / target_rel
        if os.path.lexists(target) or _blocked_by_file(root, target.parent):
            result.clashes.append(target_rel)
            continue
        parts = target_rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            result.failed.append((target_rel, "That path cannot be restored."))
            continue
        try:
            # Reached one folder at a time, never through a link (it could lead out of the library), and given
            # its name only while that name is free: a file that got there after the look above stays as it is.
            with noreplace.folder(root, parts[:-1], create=True) as folder:
                moved = folder.move_in(path, parts[-1])
        except noreplace.Blocked:
            result.failed.append((target_rel, _THROUGH_A_LINK))
            continue
        except OSError as exc:
            result.failed.append((target_rel, exc.strerror or str(exc)))
            continue
        except ValueError as exc:  # a name this system does not keep as it is (Windows)
            result.failed.append((target_rel, str(exc)))
            continue
        if not moved:
            result.clashes.append(target_rel)
            continue
        result.restored.append(target_rel)

    # Tidy up: only empty folders go, and the batch with them once nothing is left in it.
    start = source if source.is_dir() and not fsutil.is_link(source) else source.parent
    for current, _dirs, _files in fsutil.walk(start, topdown=False):
        _prune_empty(root, Path(current), batch_dir.parent)
    if start.exists():
        _prune_empty(root, start, batch_dir.parent)
    return result


def _blocked_by_file(root: Path, folder: Path) -> bool:
    """True when a part of ``folder`` that should be a folder is a file (or a link) in the library."""
    current = folder
    while current != root and root in current.parents:
        if os.path.lexists(current):
            return not current.is_dir() or fsutil.is_link(current)
        current = current.parent
    return False


# ---------------------------------------------------------------------------
# Another computer's holding folder, through a shell: read and seal only
# ---------------------------------------------------------------------------
RunRemote = Callable[[str], str]


def _held_path(root: str | Path) -> str:
    return f"{str(root).rstrip('/')}/{HELD_DIR}"


def ensure_held(run: RunRemote, root: str | Path) -> None:
    """``mkdir -p`` the holding folder on the other computer (see ``ensure_held_local``)."""
    # The library folder itself is never created here: it must already exist (a missing one is a wrong path).
    run(f"cd {shlex.quote(str(root))} && mkdir -p -- {HELD_DIR}\n")


def remote_seal(run: RunRemote, root: str | Path, stamp_text: str) -> str | None:
    """The shell version of ``seal``. Only ever removes empty folders (rmdir) and renames."""
    script = f"""cd {shlex.quote(_held_path(root))} 2>/dev/null || exit 0
[ -d {INCOMING} ] && [ ! -L {INCOMING} ] || exit 0
if [ -n "$(find {INCOMING} ! -type d 2>/dev/null | head -n 1)" ]; then
  n={shlex.quote(stamp_text)}; i=1
  while [ -e "$n" ] || [ -L "$n" ]; do i=$((i+1)); n={shlex.quote(stamp_text)}-$i; done
  mv {INCOMING} "$n" && echo "$n"
else
  find {INCOMING} -depth -type d -exec rmdir {{}} + 2>/dev/null
fi
exit 0
"""
    name = run(script).strip().splitlines()
    return name[-1].strip() if name and name[-1].strip() else None


_WC_LINE = re.compile(r"^\s*(\d+) (.+)$")


def parse_wc(text: str) -> list[tuple[str, int]]:
    """``(path, bytes)`` from ``wc -c`` output. ``total`` lines (no folder in the name) are skipped; GNU and BSD agree."""
    found = []
    for line in text.splitlines():
        match = _WC_LINE.match(line)
        if not match:
            continue
        path = match.group(2)
        if path == "total":
            continue
        found.append((path.removeprefix("./"), int(match.group(1))))
    return found


def _list_script(root: str | Path) -> str:
    return f"""cd {shlex.quote(_held_path(root))} 2>/dev/null || exit 0
set --
for d in {INCOMING} [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]*; do
  [ -d "$d" ] && [ ! -L "$d" ] && set -- "$@" "$d"
done
[ $# -gt 0 ] || exit 0
find "$@" -type f -exec wc -c {{}} + 2>/dev/null
exit 0
"""


def remote_stats(run: RunRemote, root: str | Path) -> tuple[int, int]:
    """(files, bytes) held on the other computer, an unsealed ``incoming`` included."""
    files = parse_wc(run(_list_script(root)))
    return len(files), sum(size for _p, size in files)


def remote_batches(run: RunRemote, root: str | Path) -> list[Batch]:
    """The other computer's sealed batches, newest first."""
    grouped: dict[str, list[HeldFile]] = {}
    for path, size in parse_wc(run(_list_script(root))):
        name, _, rel = path.partition("/")
        if rel and batch_time(name) is not None:
            grouped.setdefault(name, []).append(HeldFile(rel, size))
    result = [Batch(name, batch_time(name), tuple(sorted(files, key=lambda f: f.rel))) for name, files in grouped.items()]
    result.sort(key=lambda b: (b.held_on, b.name), reverse=True)
    return result


__all__ = [
    "Batch",
    "HELD_DIR",
    "HeldError",
    "HeldFile",
    "INCOMING",
    "Restored",
    "batch_time",
    "batches",
    "empty",
    "ensure_held",
    "ensure_held_local",
    "expire",
    "held_dir",
    "incoming_dir",
    "parse_wc",
    "remote_batches",
    "remote_seal",
    "remote_stats",
    "restore",
    "seal",
    "stamp",
    "stats",
]


# ---------------------------------------------------------------------------------------------
# Freeing a copy on this device ("Don't keep on this device")
# ---------------------------------------------------------------------------------------------
def free_local(stat, root: Path | str, local: str, path: str, content_hash: str, size: int, stamp: object) -> int:
    """Remove the file ``local`` (a path inside the library ``root``) from this device, because the storage
    holds the very same content at ``path``. Returns the bytes freed.

    It checks by itself, just now, and removes nothing unless all of it holds:
    - the storage, asked through ``stat``, has a file at ``path`` of this ``size`` and this ``stamp`` (the
      stamp of the version whose fingerprint is ``content_hash``, as the sync recorded or read it);
    - the file here is a plain file inside the library, outside the holding folder, of this size, and its
      content, read now, has this fingerprint;
    - it did not change while it was read.
    Anything else raises ``HeldError`` and the file stays. This is the only place a photo leaves a device
    without going to a holding folder, and it never removes the only copy.
    """
    root = Path(root)
    target = root / local
    parts = Path(local).parts
    if not parts or Path(local).is_absolute() or ".." in parts or parts[0] == HELD_DIR:
        raise HeldError("That file is not a photo of this library.")
    try:
        if target.parent.resolve() != (root.resolve() / Path(*parts[:-1])):
            raise HeldError("That file is not inside the library folder.")
        before = os.lstat(target)
    except OSError as exc:
        raise HeldError("The file could not be looked at.") from exc
    if not stat_module.S_ISREG(before.st_mode) or before.st_size != size:
        raise HeldError("The file here is not the one the storage has.")
    there = stat(path)
    if there is None or there.is_dir or there.size != size or there.stamp != stamp:
        raise HeldError("The storage does not have this very file.")
    digest = hashlib.sha256()
    try:
        with open(target, "rb") as handle:
            for piece in iter(lambda: handle.read(1 << 20), b""):
                digest.update(piece)
        after = os.lstat(target)
    except OSError as exc:
        raise HeldError("The file could not be read.") from exc
    if digest.hexdigest() != content_hash:
        raise HeldError("The file here is not the one the storage has.")
    if (after.st_size, after.st_mtime_ns, after.st_ino) != (before.st_size, before.st_mtime_ns, before.st_ino):
        raise HeldError("The file changed while it was checked.")
    try:
        fsutil.remove_file(target)
    except OSError as exc:
        raise HeldError("The file could not be removed.") from exc
    return size
