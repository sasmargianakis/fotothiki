"""A storage that is a folder on this computer (a local disk, a drive, or a NAS mounted as a folder). No Qt.

Every path goes through ``clean_path`` and is joined under the root folder; a path whose real location is outside
the root (a symbolic link planted in the way) is ``BadPath``. Symbolic links inside the folder are not listed,
and ``stat`` gives None for them, so the sync never sees or follows them.

A file is written to a temporary name in the folder it is going to (``<random>.fotothiki-part``), flushed to the
disk, and only then given its real name, so the real name never holds a partial file. When the name must not be
taken, the last step is a hard link, which the file system refuses if the name exists; where the file system has
no hard links the backend looks first and then renames, and says so in ``abilities`` (found out once, in
``__init__``). Nothing here is shared between threads apart from what the file system provides.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat as stat_module
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from .. import fsutil, noreplace
from .base import (
    AREA,
    CHUNK,
    Abilities,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    Entry,
    NoSpace,
    NotAllowed,
    NotFound,
    Progress,
    Stamp,
    Storage,
    StorageError,
    clean_path,
)

PART_SUFFIX = ".fotothiki-part"  # an unfinished file; never listed, never a real name

_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _open_read(path: Path) -> int:
    """Open ``path`` for reading bytes, refusing a link with ELOOP (O_NOFOLLOW does not exist on Windows)."""
    flags = os.O_RDONLY | fsutil.O_BINARY | _NO_FOLLOW
    if not fsutil.WINDOWS:
        return os.open(path, flags)
    if fsutil.is_link(path):
        raise OSError(errno.ELOOP, "A link is not followed.", str(path))
    descriptor = os.open(path, flags)
    try:
        opened, listed = os.fstat(descriptor), os.lstat(path)
        if (opened.st_ino, opened.st_dev) != (listed.st_ino, listed.st_dev):
            raise OSError(errno.ELOOP, "The file changed while it was opened.", str(path))
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _where(path: str) -> str:
    return f"'{path}'" if path else "the top folder of the library"


def _problem(exc: OSError, path: str) -> StorageError:
    """Our own sentence for a file system error. Never the system's text, and never the root's real location."""
    where = _where(path)
    code = exc.errno
    if code in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return NoSpace(f"There is no room left on the storage for {where}.")
    if code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return NotAllowed(f"The storage does not allow this for {where}.")
    if code == errno.ENOENT:
        return NotFound(f"{where} is not on the storage.")
    return StorageError(f"The storage could not finish this for {where}.")


@contextlib.contextmanager
def _mapped(path: str):
    try:
        yield
    except StorageError:
        raise
    except OSError as exc:
        raise _problem(exc, path) from None


def _stamp(st: os.stat_result) -> Stamp:
    return Stamp(st.st_size, str(st.st_mtime_ns))


def _discard(path: Path | None) -> None:
    if path is not None:
        with contextlib.suppress(OSError):
            fsutil.remove_file(path)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if fsutil.WINDOWS and fsutil.is_link(path):
        return None  # a junction looks like a folder to lstat; like a symbolic link, it is not there for us
    return st


def _real(path) -> str:
    """``os.path.realpath``; on Windows its answer for a folder that is being made at that moment may come with the
    ``\\\\?\\`` prefix, which would make a path inside the storage look as if it led out of it."""
    real = os.path.realpath(path)
    if fsutil.WINDOWS and real.startswith("\\\\?\\") and real[4:7] != "UNC":
        return real[4:]
    return real


def _links_work(root: Path) -> bool:
    """True when a hard link can be made inside ``root`` (tried once, with scratch names that are removed)."""
    token = uuid.uuid4().hex
    first = root / f".fotothiki-probe-{token}-a{PART_SUFFIX}"
    second = root / f".fotothiki-probe-{token}-b{PART_SUFFIX}"
    try:
        with open(first, "xb") as handle:
            handle.write(b"x")
        os.link(first, second)
        return True
    except OSError:
        return False
    finally:
        _discard(second)
        _discard(first)


class FolderStorage(Storage):
    """A storage that is the folder ``root`` (which must exist). See the module text."""

    def __init__(self, root: Path):
        if not os.path.isdir(root):
            raise NotFound("The storage folder is not there.")
        real = _real(root)
        self._root = Path(real)
        self._prefix = real.rstrip(os.sep) + os.sep
        links = _links_work(self._root)
        self.abilities = Abilities(
            refuses_existing_write=links,
            refuses_changed_write=False,  # look, then replace
            refuses_existing_move=links,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=False,
            date_step=1.0,
        )

    # Paths

    def _resolve(self, path: str) -> tuple[str, Path]:
        clean = clean_path(path)
        if clean == "":
            return clean, self._root
        target = self._root.joinpath(*clean.split("/"))
        parent = _real(target.parent)
        if parent != self._root.as_posix() and not (parent + os.sep).startswith(self._prefix):
            raise BadPath(f"{_where(clean)} leads out of the storage folder.")
        return clean, target

    def _file_target(self, path: str) -> tuple[str, Path]:
        clean, target = self._resolve(path)
        if clean.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean, target

    def _new_name(self, path: str) -> tuple[str, Path]:
        clean, target = self._file_target(path)
        if clean == "":
            raise BadPath("A file needs a name.")
        return clean, target

    def _stamp_of(self, target: Path) -> Stamp | None:
        st = _lstat(target)
        if st is None or not stat_module.S_ISREG(st.st_mode):
            return None
        return _stamp(st)

    def _regular(self, clean: str, target: Path) -> os.stat_result:
        """The file's status; ``NotFound`` when it is not a file (a link or a folder is not a file here)."""
        st = _lstat(target)
        if st is None or not stat_module.S_ISREG(st.st_mode):
            raise NotFound(f"{_where(clean)} is not on the storage.")
        return st

    def _entry(self, clean: str, st: os.stat_result) -> Entry:
        return Entry(clean, size=st.st_size, stamp=_stamp(st), modified=st.st_mtime)

    # Looking

    def stat(self, path: str) -> Entry | None:
        clean, target = self._file_target(path)
        with _mapped(clean):
            st = _lstat(target)
        if st is None:
            return None
        if stat_module.S_ISDIR(st.st_mode):
            return Entry(clean, is_dir=True)
        if stat_module.S_ISREG(st.st_mode):
            return self._entry(clean, st)
        return None

    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        clean, target = self._resolve(folder)
        return self._walk(clean, target, recursive)

    def _walk(self, clean: str, target: Path, recursive: bool) -> Iterator[Entry]:
        if fsutil.islink_quiet(target):
            return
        stack = [(clean, target)]
        while stack:
            rel, here = stack.pop()
            try:
                scan = os.scandir(here)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                raise _problem(exc, rel) from None
            with scan:
                for item in scan:
                    if fsutil.WINDOWS and fsutil.is_link_entry(item):
                        continue
                    try:
                        st = item.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise _problem(exc, rel) from None
                    path = f"{rel}/{item.name}" if rel else item.name
                    if stat_module.S_ISDIR(st.st_mode):
                        yield Entry(path, is_dir=True)
                        if recursive:
                            stack.append((path, Path(item.path)))
                    elif stat_module.S_ISREG(st.st_mode) and not item.name.endswith(PART_SUFFIX):
                        yield self._entry(path, st)

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        clean, target = self._file_target(path)
        with _mapped(clean):
            self._regular(clean, target)
        return self._pieces(clean, target, max(0, start), end)

    def _pieces(self, clean: str, target: Path, start: int, end: int | None) -> Iterator[bytes]:
        with _mapped(clean):
            try:
                descriptor = _open_read(target)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise NotFound(f"{_where(clean)} is not on the storage.") from None
                raise
            handle = os.fdopen(descriptor, "rb")
        with handle:
            if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise NotFound(f"{_where(clean)} is not on the storage.")
            if end is not None and end <= start:
                return
            with _mapped(clean):
                handle.seek(start)
            left = None if end is None else end - start
            while left is None or left > 0:
                with _mapped(clean):
                    piece = handle.read(CHUNK if left is None else min(CHUNK, left))
                if not piece:
                    return
                if left is not None:
                    left -= len(piece)
                yield piece

    # Writing

    def write(
        self,
        path: str,
        source: BinaryIO,
        size: int,
        *,
        only_if_absent: bool = False,
        only_if_stamp: Stamp | None = None,
        resume_key: str | None = None,
        progress: Progress | None = None,
    ) -> Stamp:
        if only_if_absent and only_if_stamp is not None:
            raise ValueError("only_if_absent and only_if_stamp cannot be asked together")
        clean, target = self._new_name(path)
        tmp: Path | None = None
        try:
            with _mapped(clean):
                os.makedirs(target.parent, exist_ok=True)
                tmp = target.parent / f"{uuid.uuid4().hex}{PART_SUFFIX}"
                stamp = self._receive(tmp, source, size, progress, clean)
                self._publish(
                    tmp,
                    target,
                    clean,
                    absent=only_if_absent,
                    stamp=only_if_stamp,
                    linked=self.abilities.refuses_existing_write,
                )
                tmp = None
                return stamp
        finally:
            _discard(tmp)

    def _receive(self, tmp: Path, source: BinaryIO, size: int, progress: Progress | None, clean: str) -> Stamp:
        """Stream exactly ``size`` bytes from ``source`` into ``tmp`` and flush them to the disk."""
        done = 0
        with open(tmp, "xb") as out:
            while done < size:
                piece = source.read(min(CHUNK, size - done))
                if not piece:
                    raise StorageError(f"The data for {_where(clean)} ended after {done} of {size} bytes.")
                piece = piece[: size - done]
                out.write(piece)
                done += len(piece)
                if progress is not None:
                    progress(done)
            out.flush()
            os.fsync(out.fileno())
            return _stamp(os.fstat(out.fileno()))

    def _publish(
        self,
        tmp: Path,
        target: Path,
        clean: str,
        *,
        absent: bool,
        stamp: Stamp | None,
        linked: bool,
    ) -> None:
        """Give the finished temp file its real name, as the conditions say. The temp name is gone afterwards
        when this returns."""
        if absent:
            self._place_new(tmp, target, clean, linked)
            return
        if stamp is not None and self._stamp_of(target) != stamp:
            raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
        fsutil.replace(tmp, target)

    def _place_new(self, src: Path, dst: Path, clean: str, linked: bool, *, src_is_temp: bool = True) -> None:
        """Give ``src`` the name ``dst``, which must be free; ``src`` is gone afterwards.

        A temp file that cannot be removed after its link was made is left for ``abort_unfinished``: the file
        is stored. A moved file that cannot be removed from its old name is an error: it is under both names.
        """
        if linked:
            try:
                os.link(src, dst)
            except FileExistsError:
                raise AlreadyThere(f"{_where(clean)} is already on the storage.") from None
            except OSError:
                # No hard links here after all (a part of the folder on another file system): look first, then
                # rename, and stop promising what this storage cannot do.
                self.abilities = replace(self.abilities, refuses_existing_write=False, refuses_existing_move=False)
            else:
                if src_is_temp:
                    with contextlib.suppress(OSError):
                        fsutil.remove_file(src)
                else:
                    fsutil.remove_file(src)
                return
        if os.path.lexists(dst):
            raise AlreadyThere(f"{_where(clean)} is already on the storage.")
        fsutil.rename(src, dst)

    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        source, from_path = self._file_target(src)
        target, to_path = self._new_name(dst)
        with _mapped(source):
            st = _lstat(from_path) if source else None
            if st is None and source:
                raise NotFound(f"{_where(source)} is not on the storage.")
            if source == "" or stat_module.S_ISDIR(st.st_mode):
                raise StorageError("Moving a folder is not supported.")
            if not stat_module.S_ISREG(st.st_mode):
                raise NotFound(f"{_where(source)} is not on the storage.")
        with _mapped(target):
            os.makedirs(to_path.parent, exist_ok=True)
            # A case-insensitive volume resolves both spellings to the same entry.
            # A single rename changes the spelling atomically. Two distinct directory
            # entries (even two hard links) must still count as a collision.
            if (not overwrite and source != target and source.casefold() == target.casefold()
                    and os.path.samefile(from_path.parent, to_path.parent)):
                other = _lstat(to_path)
                if other is not None and os.path.samestat(st, other):
                    if from_path.name == to_path.name:
                        return  # only a parent changes spelling, once its children have moved
                    names = os.listdir(from_path.parent)
                    if from_path.name not in names and to_path.name in names:
                        return  # retry after the rename, before its record was written
                    if from_path.name in names and to_path.name not in names:
                        fsutil.rename(from_path, to_path)
                        return
            if overwrite:
                fsutil.replace(from_path, to_path)
            else:
                self._place_new(
                    from_path, to_path, target, self.abilities.refuses_existing_move, src_is_temp=False
                )

    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        source, from_path = self._file_target(src)
        target, to_path = self._new_name(dst)
        tmp: Path | None = None
        try:
            with _mapped(source):
                st = _lstat(from_path) if source else None
                if st is not None and stat_module.S_ISDIR(st.st_mode):
                    raise StorageError("Copying a folder is not supported.")
                if source == "" or st is None or not stat_module.S_ISREG(st.st_mode):
                    raise NotFound(f"{_where(source)} is not on the storage.")
            with _mapped(target):
                os.makedirs(to_path.parent, exist_ok=True)
                tmp = to_path.parent / f"{uuid.uuid4().hex}{PART_SUFFIX}"
                with open(from_path, "rb") as reader:
                    stamp = self._receive(tmp, reader, st.st_size, None, target)
                self._publish(
                    tmp,
                    to_path,
                    target,
                    absent=not overwrite,
                    stamp=None,
                    linked=self.abilities.refuses_existing_write,
                )
                tmp = None
                return stamp
        finally:
            _discard(tmp)

    def delete(self, path: str) -> bool:
        clean, target = self._file_target(path)
        if clean == "":
            raise StorageError("A folder is not deleted this way.")
        with _mapped(clean):
            st = _lstat(target)
            if st is None or stat_module.S_ISLNK(st.st_mode):
                return False
            if stat_module.S_ISDIR(st.st_mode):
                raise StorageError(f"{_where(clean)} is a folder, not a file.")
            try:
                fsutil.remove_file(target)
            except FileNotFoundError:
                return False
            return True

    def delete_if(self, path: str, expected: Stamp) -> bool:
        # Renamed aside first, then compared (#9): no gap in which another device's version goes with it.
        return self._delete_if_aside(path, expected, f"{AREA}/scratch")

    def make_folder(self, path: str) -> None:
        clean, target = self._resolve(path)
        with _mapped(clean):
            os.makedirs(target, exist_ok=True)

    def respell_folder(self, old: str, new: str) -> bool:
        source, before = self._resolve(old)
        _, after = self._resolve(new)
        with _mapped(source):
            return noreplace.respell_folder(before, after)

    def remove_folder(self, path: str) -> bool:
        clean, target = self._resolve(path)
        if clean == "":
            return False
        if fsutil.WINDOWS and fsutil.is_link(target):
            return True  # a junction would be removed by rmdir; like a symbolic link it is not a folder for the storage
        try:
            fsutil.remove_dir(target)
        except (FileNotFoundError, NotADirectoryError):
            return True  # never there, or not a folder as far as the storage is concerned
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                return False
            raise _problem(exc, clean) from None
        return True

    def abort_unfinished(self, folder: str = "") -> int:
        clean, target = self._resolve(folder)
        if fsutil.islink_quiet(target):
            return 0
        removed = 0
        stack = [(clean, target)]
        while stack:
            rel, here = stack.pop()
            try:
                scan = os.scandir(here)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                raise _problem(exc, rel) from None
            with scan:
                for item in scan:
                    if fsutil.WINDOWS and fsutil.is_link_entry(item):
                        continue
                    try:
                        if item.is_dir(follow_symlinks=False):
                            stack.append((f"{rel}/{item.name}" if rel else item.name, Path(item.path)))
                        elif item.name.endswith(PART_SUFFIX) and item.is_file(follow_symlinks=False):
                            fsutil.remove_file(item.path)
                            removed += 1
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        raise _problem(exc, rel) from None
        return removed
