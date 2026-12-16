"""Renaming, creating and moving folders. No Qt in this module.

Like moving photos (``core/move.py``), these change where things are, never what is in a file, and never
overwrite: a name that is taken is refused (rename, new folder) or gets ``-2`` (a moved folder). A folder moved
to another drive is copied into a temporary folder this call creates next to its new place (a folder that is
already there is never touched), every file checked by size, the temporary folder renamed into place, and only
then is the old copy removed, and only what was copied and has not changed since: a file added or edited
meanwhile, or anything that cannot be deleted, stays (``left_behind``). A linked root cannot move across drives.
Links inside the folder are copied as links and empty folders are preserved. An unreadable folder, an
unsupported link, a fifo, socket or device makes the move fail. Failure or cancellation removes the temporary
folder and leaves the old folder untouched. The ``.fotothiki`` sidecar folders go along like any other folder.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

NEW_FOLDER_NAME = "New folder"
PART_SUFFIX = ".fotothiki-part"
# Not allowed in a name on the external drives (exFAT) or on Windows; refused everywhere so a library can
# move between machines and drives.
BAD_CHARS = frozenset('<>:"/\\|?*')  # exFAT and Windows refuse these in names
MAX_NAME = 255


def name_problem(name: str) -> str:
    """Why ``name`` cannot be a folder name, or "" when it can."""
    if not name.strip():
        return "Type a name."
    if name != name.strip():
        return "A name cannot start or end with a space."
    if name in (".", "..") or name.startswith("."):
        return "A name cannot start with a dot (the folder would be hidden)."
    if name.endswith("."):
        return "A name cannot end with a dot."
    bad = sorted(set(name) & BAD_CHARS)
    if bad or any(ord(c) < 32 for c in name):
        shown = " ".join(bad) if bad else "control characters"
        return f"A name cannot contain {shown}"
    if len(name.encode("utf-8")) > MAX_NAME:
        return "The name is too long."
    return ""


def _taken(folder: Path, name: str, ignore: str | None = None) -> bool:
    """True when ``folder`` already holds an entry called ``name`` (case ignored: exFAT and macOS do)."""
    lowered = name.lower()
    try:
        with os.scandir(folder) as entries:
            return any(e.name.lower() == lowered and e.name != ignore for e in entries)
    except OSError:
        return False


def rename_problem(folder: Path, new_name: str) -> str:
    """Why ``folder`` cannot be renamed to ``new_name``, or ""."""
    problem = name_problem(new_name)
    if problem:
        return problem
    if new_name == folder.name:
        return ""
    if _taken(folder.parent, new_name, ignore=folder.name):
        return f"There is already something called {new_name} here."
    return ""


def rename_folder(folder: Path, new_name: str) -> Path:
    """Rename ``folder`` in place; returns the new path. Raises ValueError for a bad or taken name."""
    folder = Path(folder)
    problem = rename_problem(folder, new_name)
    if problem:
        raise ValueError(problem)
    target = folder.parent / new_name
    if target == folder:
        return folder
    os.rename(folder, target)
    return target


def free_name(parent: Path, name: str, sep: str = " ") -> str:
    """``name``, or ``name 2``, ``name 3``, … (with ``sep`` between), the first not taken in ``parent``."""
    candidate, n = name, 1
    while _taken(parent, candidate):
        n += 1
        candidate = f"{name}{sep}{n}"
    return candidate


def new_problem(parent: Path, name: str) -> str:
    """Why a new folder cannot be called ``name`` in ``parent``, or ""."""
    problem = name_problem(name)
    if problem:
        return problem
    return f"There is already something called {name} here." if _taken(Path(parent), name) else ""


def new_folder(parent: Path, name: str = "") -> Path:
    """Create a folder in ``parent``: ``name`` (refused when bad or taken) or the first free "New folder"."""
    parent = Path(parent)
    if name:
        problem = new_problem(parent, name)
        if problem:
            raise ValueError(problem)
    else:
        name = free_name(parent, NEW_FOLDER_NAME)
    target = parent / name
    target.mkdir()
    return target


# ---- moving --------------------------------------------------------------------------------------------
def move_problem(folder: Path, destination: Path) -> str:
    """Why ``folder`` cannot be moved into ``destination``, or ""."""
    folder, destination = Path(folder), Path(destination)
    if destination == folder.parent:
        return "It is already there."
    if destination == folder or folder in destination.parents:
        return "A folder cannot go inside itself."
    return ""


def move_target(folder: Path, destination: Path) -> Path:
    """Where ``folder`` lands in ``destination``: its own name, or ``name-2``, ``-3``, … when taken."""
    return Path(destination) / free_name(Path(destination), Path(folder).name, sep="-")


def same_drive(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


@dataclass
class FolderMoveResult:
    source: Path
    target: Path | None = None  # where it is now; None when it did not move
    error: str = ""
    cancelled: bool = False
    left_behind: bool = False  # moved to another drive, but some of the old copy could not be removed

    @property
    def moved(self) -> bool:
        return self.target is not None


def count_files(folder: Path) -> int:
    # os.walk follows a link passed as its starting directory even with followlinks=False.
    if folder.is_symlink():
        return 0
    total = 0
    for _dir, _subdirs, files in os.walk(folder):
        total += len(files)
    return total


def move_folder(folder: Path, target: Path, cancelled: Callable[[], bool] | None = None,
                progress: Callable[[int, int], None] | None = None) -> FolderMoveResult:
    """Move ``folder`` to the full path ``target`` (see ``move_target``). Never overwrites."""
    folder, target = Path(folder), Path(target)
    result = FolderMoveResult(folder)
    if target.exists():
        result.error = "Something with that name is already there."
        return result
    try:
        os.rename(folder, target)
        result.target = target
        return result
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            result.error = exc.strerror or str(exc)
            return result
    part: Path | None = None
    try:
        root = folder.lstat()
        if stat.S_ISLNK(root.st_mode):
            raise OSError(errno.ELOOP, "A symbolic link to a folder cannot be moved across drives.", str(folder))
        # A staging folder only this call knows about: a folder that was already there is never touched.
        part = Path(tempfile.mkdtemp(dir=target.parent, prefix=target.name + ".", suffix=PART_SUFFIX))
        manifest = _copy_tree(folder, part, cancelled, progress)
        if manifest is None:
            result.cancelled = True
            shutil.rmtree(part, ignore_errors=True)
            return result
        if not os.path.samestat(root, folder.lstat()):
            raise OSError(errno.EBUSY, "The source folder changed while it was being copied.", str(folder))
        if target.exists():
            raise FileExistsError(errno.EEXIST, "Something with that name is already there.", str(target))
        os.rename(part, target)
    except OSError as exc:
        if part is not None:
            shutil.rmtree(part, ignore_errors=True)
        result.error = exc.strerror or str(exc)
        return result
    result.target = target
    # Everything is safely in its new place; only now does what was copied go from the old place.
    result.left_behind = not _remove_copied(folder, root, target, manifest)
    return result


@dataclass
class _Manifest:
    """What ``_copy_tree`` copied, by path relative to the source."""
    files: dict[str, os.stat_result]  # identity and timestamps at the start of the copy
    links: list[str]
    dirs: list[str]  # "." is the folder itself


def _raise(exc: OSError) -> None:
    raise exc


def _make_dir(path: Path) -> None:
    """Make a new folder; FileExistsError when the drive counts the name as one that is there already."""
    path.mkdir()


def _create_new(path: Path):
    """Open a new file for writing; FileExistsError when the drive counts the name as one that is there already
    (a case-insensitive drive such as exFAT, or one that treats equal accents as one name)."""
    return open(path, "xb")


def _collision(name: str, dst: Path) -> OSError:
    return OSError(errno.EEXIST, f"{name} would have the same name as another file or folder on the new drive "
                   "(it does not tell capital and small letters, or some accents, apart).", str(dst))


def _verify_one_to_one(part: Path, manifest: _Manifest) -> None:
    """The copy holds one entry for every entry of the source, and each is there with its size: no two names
    were folded into one, nothing is missing. Raises OSError, and the source is then left whole."""
    expected = len(manifest.files) + len(manifest.links) + len(manifest.dirs) - 1  # "." is the folder itself
    found = 0
    for _dirpath, subdirs, files in os.walk(part, onerror=_raise):
        found += len(subdirs) + len(files)
    if found != expected:
        raise OSError(errno.EIO, f"The copy holds {found} items where the folder has {expected}.", str(part))
    for rel, before in manifest.files.items():
        try:
            ok = os.lstat(part / rel).st_size == before.st_size
        except OSError:
            ok = False
        if not ok:
            raise OSError(errno.EIO, f"The copy of {Path(rel).name} is missing or not complete.", str(part / rel))
    for rel in manifest.links:
        if not (part / rel).is_symlink():
            raise OSError(errno.EIO, f"The copy of {Path(rel).name} is missing.", str(part / rel))
    for rel in manifest.dirs:
        if not (part / rel).is_dir():
            raise OSError(errno.EIO, f"The copy of the folder {Path(rel).name} is missing.", str(part / rel))


def _unchanged(before: os.stat_result, now: os.stat_result) -> bool:
    return (stat.S_ISREG(now.st_mode) and os.path.samestat(before, now)
            and before.st_size == now.st_size and before.st_mtime_ns == now.st_mtime_ns
            and before.st_ctime_ns == now.st_ctime_ns)


def _copy_tree(source: Path, part: Path, cancelled, progress) -> _Manifest | None:
    """Copy ``source`` into the existing empty folder ``part``, checking each file's size. None when
    cancelled. Raises OSError for anything that cannot be copied faithfully (unreadable folder, a symlink the
    destination cannot hold, a fifo, socket or device)."""
    total = count_files(source)
    done = 0
    manifest = _Manifest({}, [], [])
    for dirpath, subdirs, files in os.walk(source, onerror=_raise):
        here = Path(dirpath)
        rel_here = here.relative_to(source)
        into = part / rel_here
        if rel_here != Path("."):
            try:
                _make_dir(into)  # never "exist_ok": a folder already there is one this walk made under a look-alike name
            except FileExistsError:
                raise _collision(rel_here.name, into) from None
        manifest.dirs.append(str(rel_here))
        counted = set(files)
        for name in subdirs + files:
            if cancelled is not None and cancelled():
                return None
            src = here / name
            dst = into / name
            rel = str(rel_here / name)
            st = os.lstat(src)
            if stat.S_ISLNK(st.st_mode):
                try:
                    os.symlink(os.readlink(src), dst, target_is_directory=src.is_dir())
                except FileExistsError:
                    raise _collision(name, dst) from None
                except OSError as exc:
                    raise OSError(errno.EPERM, f"The new place cannot hold the shortcut (symbolic link) "
                                  f"{name}.", str(dst)) from exc
                manifest.links.append(rel)
            elif stat.S_ISDIR(st.st_mode):
                continue  # made when the walk gets to it
            elif stat.S_ISREG(st.st_mode):
                try:
                    _create_new(dst).close()  # reserved first: never over another name's copy
                except FileExistsError:
                    raise _collision(name, dst) from None
                shutil.copy2(src, dst)  # into our own empty reservation
                after = os.lstat(src)
                if not _unchanged(st, after):
                    raise OSError(errno.EBUSY, f"{name} changed while it was being copied.", str(src))
                if dst.stat().st_size != st.st_size:
                    raise OSError(errno.EIO, f"The copy of {name} is not complete.", str(dst))
                manifest.files[rel] = st
            else:
                raise OSError(errno.EPERM, f"{name} is not an ordinary file or folder and cannot be copied.",
                              str(src))
            if name in counted:
                done += 1
                if progress is not None:
                    progress(done, total)
    _verify_one_to_one(part, manifest)
    for rel in manifest.dirs:  # folder dates and permissions, now that nothing more goes into them
        try:
            shutil.copystat(source / rel, part / rel)
        except OSError:
            pass
    return manifest


def _remove_copied(folder: Path, root: os.stat_result, target: Path, manifest: _Manifest) -> bool:
    """Remove from the old place what was copied and is unchanged. True when the old folder is gone."""
    # Anchor every removal to the original directory, even if its path becomes a link during cleanup.
    if not hasattr(os, "fwalk") or os.unlink not in os.supports_dir_fd or os.rmdir not in os.supports_dir_fd:
        return False
    try:
        fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            if not os.path.samestat(root, os.fstat(fd)) or not os.path.samestat(root, folder.lstat()):
                return False
            _remove_contents(fd, target, manifest)
        finally:
            os.close(fd)
        if not os.path.samestat(root, folder.lstat()):
            return False
        os.rmdir(folder)
    except OSError:
        return False
    return True


def _matches_copy(parent: int, name: str, before: os.stat_result, copy: Path) -> bool:
    """Even a change time can repeat on a coarse clock. Compare the bytes and recheck both names."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as src, os.fdopen(os.open(copy, flags), "rb") as dst:
        saved = os.fstat(dst.fileno())
        if not _unchanged(before, os.fstat(src.fileno())) or not stat.S_ISREG(saved.st_mode):
            return False
        if saved.st_size != before.st_size:
            return False
        while chunk := src.read(1024 * 1024):
            if dst.read(len(chunk)) != chunk:
                return False
        return (not dst.read(1) and _unchanged(saved, copy.lstat())
                and _unchanged(before, os.stat(name, dir_fd=parent, follow_symlinks=False)))


def _remove_contents(fd: int, target: Path, manifest: _Manifest) -> None:
    # Only use a single name relative to its open parent. A multi-part path could follow a new link.
    links, dirs = set(manifest.links), set(manifest.dirs)
    for here, subdirs, files, parent in os.fwalk(".", topdown=False, follow_symlinks=False, dir_fd=fd):
        for name in files + subdirs:
            rel = str(Path(here) / name)
            try:
                st = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if rel in manifest.files:
                    before = manifest.files[rel]
                    if _unchanged(before, st) and _matches_copy(parent, name, before, target / rel):
                        os.unlink(name, dir_fd=parent)
                elif stat.S_ISLNK(st.st_mode) and rel in links:
                    os.unlink(name, dir_fd=parent)
                elif stat.S_ISDIR(st.st_mode) and rel in dirs:
                    os.rmdir(name, dir_fd=parent)  # only when empty
            except OSError:
                pass


def remap(path: Path, old: Path, new: Path) -> Path | None:
    """``path`` after ``old`` became ``new``: the same place under the new name, or None when it is not
    ``old`` or inside it."""
    path = Path(path)
    if path == old:
        return Path(new)
    if old in path.parents:
        return Path(new) / path.relative_to(old)
    return None
