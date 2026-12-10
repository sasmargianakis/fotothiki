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
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import legacy

HELD_DIR = legacy.HELD_DIR
INCOMING = "incoming"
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


def incoming_dir(root: Path | str) -> Path:
    return held_dir(root) / INCOMING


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
        if held.is_symlink() or not held.is_dir():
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
        if path.is_symlink() or path.is_file():
            return 1, path.lstat().st_size
    except OSError:
        return 0, 0
    for folder, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
                count += 1
            except OSError:
                continue
        for name in _dirs:  # a link to a folder is listed here and is not descended into
            full = os.path.join(folder, name)
            if os.path.islink(full):
                count += 1
    return count, size


def _remove_tree(root: Path, target: Path) -> tuple[int, int]:
    """Delete ``target`` for good. Returns (files, bytes) removed. Refuses anything outside the holding folder."""
    if not _is_inside_held(root, target):
        raise HeldError(f"Refusing to remove {target}: it is not inside the holding folder.")
    count, size = _count_tree(target)
    if target.is_symlink() or not target.is_dir():
        target.unlink()
        return count, size
    for folder, dirs, files in os.walk(target, topdown=False, followlinks=False):
        for name in files:
            os.unlink(os.path.join(folder, name))
        for name in dirs:
            full = os.path.join(folder, name)
            if os.path.islink(full):
                os.unlink(full)
            else:
                os.rmdir(full)
    os.rmdir(target)
    return count, size


def _prune_empty(root: Path, start: Path, stop: Path) -> None:
    """rmdir ``start`` and its parents while they are empty, up to (not including) ``stop``. Never removes files."""
    current = start
    while current != stop and stop in current.parents and _is_inside_held(root, current):
        try:
            current.rmdir()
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
    if path.is_symlink():
        raise HeldError(f"{path} is a link; remove it so the sync can keep its holding folder there.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _has_content(path: Path) -> bool:
    for folder, dirs, files in os.walk(path, followlinks=False):
        if files or any(os.path.islink(os.path.join(folder, d)) for d in dirs):
            return True
    return False


def seal(root: Path | str, now: datetime) -> str | None:
    """Turn ``incoming`` into a batch named after ``now``. An ``incoming`` without files is just removed."""
    root = Path(root)
    legacy.migrate_held(root)
    incoming = incoming_dir(root)
    if incoming.is_symlink() or not incoming.is_dir() or not _is_inside_held(root, incoming):
        return None
    if not _has_content(incoming):
        _remove_tree(root, incoming)  # only empty folders in it
        return None
    base = stamp(_naive(now))
    name, n = base, 1
    while os.path.lexists(held_dir(root) / name):
        n += 1
        name = f"{base}-{n}"
    os.rename(incoming, held_dir(root) / name)
    return name


def _batch_folders(root: Path) -> list[tuple[str, datetime, Path]]:
    folder = held_dir(root)
    found = []
    if folder.is_symlink():  # a link in place of the folder: never look through it
        return found
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    for entry in entries:
        when = batch_time(entry.name)
        try:
            real_dir = when is not None and entry.is_dir(follow_symlinks=False)
        except OSError:
            real_dir = False
        if real_dir:
            found.append((entry.name, when, Path(entry.path)))
    found.sort(key=lambda t: (t[1], t[0]), reverse=True)
    return found


def _files_in(folder: Path) -> list[HeldFile]:
    files = []
    for current, dirs, names in os.walk(folder, followlinks=False):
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
    incoming = incoming_dir(root)
    if not held_dir(root).is_symlink() and incoming.is_dir() and not incoming.is_symlink():
        paths.append(incoming)
    for path in paths:
        c, s = _count_tree(path)
        count += c
        size += s
    return count, size


def expire(root: Path | str, days: int, now: datetime) -> tuple[int, int]:
    """Remove the batches held for ``days`` days or more. Returns (files, bytes) removed for good.

    A leftover ``incoming`` (a sync that never finished) is sealed first, so it gets its full time like any other
    batch. This must not run while a sync is running. Folders in ``.fotothiki-held`` that are not batches are
    left alone.
    """
    root = Path(root)
    legacy.migrate_held(root)
    now = _naive(now)
    days = max(1, int(days))
    seal(root, now)
    count = size = 0
    for _name, when, path in _batch_folders(root):
        if when + timedelta(days=days) <= now:
            c, s = _remove_tree(root, path)
            count += c
            size += s
    return count, size


def empty(root: Path | str) -> tuple[int, int]:
    """Remove everything held: every batch and ``incoming``. Returns (files, bytes) removed for good."""
    root = Path(root)
    legacy.migrate_held(root)
    count = size = 0
    targets = [path for _n, _w, path in _batch_folders(root)]
    incoming = incoming_dir(root)
    if not held_dir(root).is_symlink() and os.path.lexists(incoming):
        targets.append(incoming)
    for path in targets:
        c, s = _remove_tree(root, path)
        count += c
        size += s
    return count, size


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
    if not _is_inside_held(root, batch_dir) or batch_dir.is_symlink() or not batch_dir.is_dir():
        raise HeldError("That batch is not in the holding folder any more.")
    if not os.path.lexists(source) or (rel and not _is_inside_held(root, source)):
        raise HeldError("That file is not in the holding folder any more.")

    result = Restored()
    wanted: list[Path] = []
    if source.is_dir() and not source.is_symlink():
        for current, dirs, names in os.walk(source, followlinks=False):
            dirs.sort()
            wanted += [Path(current) / n for n in sorted(names)]
            wanted += [Path(current) / d for d in sorted(dirs) if os.path.islink(os.path.join(current, d))]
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
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(path, target)
        except OSError as exc:
            result.failed.append((target_rel, exc.strerror or str(exc)))
            continue
        result.restored.append(target_rel)

    # Tidy up: only empty folders go, and the batch with them once nothing is left in it.
    start = source if source.is_dir() and not source.is_symlink() else source.parent
    for current, _dirs, _files in os.walk(start, topdown=False, followlinks=False):
        _prune_empty(root, Path(current), batch_dir.parent)
    if start.exists():
        _prune_empty(root, start, batch_dir.parent)
    return result


def _blocked_by_file(root: Path, folder: Path) -> bool:
    """True when a part of ``folder`` that should be a folder is a file (or a link) in the library."""
    current = folder
    while current != root and root in current.parents:
        if os.path.lexists(current):
            return not current.is_dir() or current.is_symlink()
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
