"""A storage that lives in memory, for tests, with faults a test can switch on. No Qt in this module.

It behaves like ``FolderStorage`` in everything ``base.py`` promises (the same connector tests run against both),
and adds what a real storage does badly and a test needs on purpose: a connection that drops after N bytes, a
refused write, a listing that is out of date, dates rounded to whole steps, and a hook that runs at every call,
which a test uses to fail or to kill the program at the Nth call.

Everything happens under one lock. Where ``abilities`` says the storage cannot refuse in one step (a flag passed
as False), the storage does what such a backend does: it checks, calls ``gap(name, path)``, and then acts without
checking again, so a test can let a second device in between the look and the act.

With ``resume_key`` and ``abilities.resumes_uploads``, the bytes received before a failure are kept under
``(resume_key, path, size)``. The caller must first ask ``resume_offset(resume_key, path, size)`` and seek its
``source`` there; ``write`` then reads only the remaining bytes. Kept bytes are never listed and never seen by
``stat`` or ``read``.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

from .base import (
    CHUNK,
    Abilities,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    Entry,
    NotFound,
    Offline,
    Progress,
    Stamp,
    Storage,
    StorageError,
    clean_path,
    is_inside,
    parent_of,
)
from .folder import PART_SUFFIX

START_TIME = 1_700_000_000.0


class Killed(BaseException):
    """Raised by a test hook to stand for the program being killed. Nothing here catches it and goes on."""


@dataclass(frozen=True)
class _File:
    data: bytes
    modified: float
    tag: str


@dataclass
class Faults:
    """What a test can switch on. All off by default."""

    on_call: Callable[[int, str, tuple], None] | None = None  # (call number, method, path arguments); may raise
    after_call: Callable[[int, str, tuple], None] | None = None  # the same, after the work is done
    drop_write_after: int | None = None  # the next write raises Offline after taking this many bytes
    drop_read_after: int | None = None  # the next read raises Offline after yielding this many bytes
    refuse_writes: StorageError | None = None  # raised by write, copy, move and make_folder
    stale_listing: bool = False  # list keeps answering with what it held at its first call after the switch
    date_step: float = 0.0  # when > 0, reported dates are rounded down to a multiple of it


def _where(path: str) -> str:
    return f"'{path}'" if path else "the top folder of the library"


def _public(*names: str):
    """Number and record the call, run the hooks around it, all under the lock."""

    def decorate(method):
        def wrapper(self, *args, **kwargs):
            values = tuple(args[i] if i < len(args) else kwargs.get(name) for i, name in enumerate(names))
            with self._lock:
                self._call_number += 1
                number = self._call_number
                self.calls.append((method.__name__, values))
                if self.faults.on_call is not None:
                    self.faults.on_call(number, method.__name__, values)
                result = method(self, *args, **kwargs)
                if self.faults.after_call is not None:
                    self.faults.after_call(number, method.__name__, values)
                return result

        wrapper.__name__ = method.__name__
        wrapper.__doc__ = method.__doc__
        return wrapper

    return decorate


class MemoryStorage(Storage):
    """An in-memory storage; see the module text."""

    def __init__(self, *, abilities: Abilities | None = None, clock: Callable[[], float] | None = None):
        self.abilities = abilities or Abilities(
            refuses_existing_write=True,
            refuses_changed_write=True,
            refuses_existing_move=True,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=True,
            date_step=1.0,
        )
        self.faults = Faults()
        self.calls: list[tuple[str, tuple]] = []
        self._lock = threading.RLock()
        self._files: dict[str, _File] = {}
        self._folders: set[str] = set()
        self._kept: dict[tuple[str, str, int], bytes] = {}
        self._call_number = 0
        self._pending = b""  # bytes of the upload in progress, for ``resume_key``
        self._tag_number = 0
        self._stale: tuple[dict[str, _File], set[str]] | None = None
        if clock is None:
            ticks = iter(range(10**9))
            clock = lambda: START_TIME + float(next(ticks))  # noqa: E731
        self._clock = clock

    # For tests

    def gap(self, name: str, path: str) -> None:
        """Called between the look and the act of a call the storage cannot refuse in one step. Does nothing;
        a test replaces it."""

    def snapshot(self) -> dict[str, bytes]:
        """Every file's content by path."""
        with self._lock:
            return {path: item.data for path, item in self._files.items()}

    def folders(self) -> set[str]:
        with self._lock:
            return set(self._folders)

    def resume_offset(self, resume_key: str, path: str, size: int) -> int:
        """How many bytes of this upload are kept (0 when none). The caller seeks its ``source`` there."""
        with self._lock:
            return len(self._kept.get((resume_key, clean_path(path), size), b""))

    # Helpers

    def _store(self, path: str, data: bytes) -> _File:
        self._tag_number += 1
        item = _File(bytes(data), self._clock(), str(self._tag_number))
        self._files[path] = item
        self._make_folders(parent_of(path))
        return item

    def _make_folders(self, folder: str) -> None:
        while folder:
            self._folders.add(folder)
            folder = parent_of(folder)

    def _check_room(self, path: str) -> None:
        """A file cannot go where a part of its path is a file."""
        folder = parent_of(path)
        while folder:
            if folder in self._files:
                raise StorageError(f"The storage could not finish this for {_where(path)}.")
            folder = parent_of(folder)

    def _file_name(self, path: str, *, needs_name: bool = True) -> str:
        clean = clean_path(path)
        if clean.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        if needs_name and clean == "":
            raise BadPath("A file needs a name.")
        return clean

    def _stamp(self, item: _File) -> Stamp:
        return Stamp(len(item.data), item.tag)

    def _shown(self, modified: float) -> float:
        step = self.faults.date_step
        if step > 0:
            return math.floor(modified / step) * step
        return modified

    def _entry(self, path: str, item: _File) -> Entry:
        return Entry(path, size=len(item.data), stamp=self._stamp(item), modified=self._shown(item.modified))

    def _refuse_writes(self) -> None:
        if self.faults.refuse_writes is not None:
            raise self.faults.refuse_writes

    def _take(self, source: BinaryIO, size: int, kept: bytes, drop: int | None, progress: Progress | None) -> bytes:
        """The whole content: ``kept`` plus the rest of ``size`` bytes from ``source``. On a failure the bytes
        got so far are put in ``self._pending`` for the caller to keep."""
        data = bytearray(kept)
        taken = 0
        self._pending = bytes(data)
        while len(data) < size:
            if drop is not None and taken >= drop:
                raise Offline("The connection to the storage was lost.")
            want = min(CHUNK, size - len(data))
            if drop is not None:
                want = min(want, drop - taken)
            piece = source.read(want)
            if not piece:
                raise StorageError("The data ended before its full size was read.")
            piece = piece[:want]
            data += piece
            taken += len(piece)
            self._pending = bytes(data)
            if progress is not None:
                progress(len(data))
        if drop is not None and taken >= drop:
            raise Offline("The connection to the storage was lost.")
        return bytes(data)

    def _fits(self, path: str, *, absent: bool) -> None:
        """Checks that need no condition: what stands at ``path`` and above it."""
        self._check_room(path)
        if path in self._folders:
            if absent:
                raise AlreadyThere(f"{_where(path)} is already on the storage.")
            raise StorageError(f"The storage could not finish this for {_where(path)}.")

    def _act_on_conditions(
        self,
        name: str,
        path: str,
        *,
        absent: bool,
        stamp: Stamp | None,
        one_step: bool,
    ) -> None:
        """Check ``absent`` or ``stamp`` for ``path``. A storage that refuses in one step checks and the caller
        acts under the same lock. One that does not checks, lets ``gap`` run, and the caller acts unchecked."""
        self._fits(path, absent=absent)
        if absent and path in self._files:
            raise AlreadyThere(f"{_where(path)} is already on the storage.")
        if stamp is not None:
            current = self._files.get(path)
            if current is None or self._stamp(current) != stamp:
                raise ChangedMeanwhile(f"{_where(path)} is not the version that was expected.")
        if (absent or stamp is not None) and not one_step:
            self.gap(name, path)

    # Looking

    @_public("path")
    def stat(self, path: str) -> Entry | None:
        clean = self._file_name(path, needs_name=False)
        if clean == "" or clean in self._folders:
            return Entry(clean, is_dir=True)
        item = self._files.get(clean)
        return None if item is None else self._entry(clean, item)

    @_public("folder")
    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        clean = clean_path(folder)
        if self.faults.stale_listing:
            if self._stale is None:
                self._stale = (dict(self._files), set(self._folders))
            files, folders = self._stale
        else:
            self._stale = None
            files, folders = self._files, self._folders
        if clean != "" and clean not in folders:
            return iter(())
        found: list[Entry] = []
        for path in folders:
            if self._wanted(path, clean, recursive):
                found.append(Entry(path, is_dir=True))
        for path, item in files.items():
            if self._wanted(path, clean, recursive):
                found.append(self._entry(path, item))
        return iter(found)

    @staticmethod
    def _wanted(path: str, folder: str, recursive: bool) -> bool:
        if not is_inside(path, folder):
            return False
        return recursive or parent_of(path) == folder

    @_public("path")
    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        clean = self._file_name(path, needs_name=False)
        item = self._files.get(clean)
        if item is None:
            raise NotFound(f"{_where(clean)} is not on the storage.")
        drop = self.faults.drop_read_after
        self.faults.drop_read_after = None
        return self._pieces(item.data, max(0, start), end, drop)

    @staticmethod
    def _pieces(data: bytes, start: int, end: int | None, drop: int | None) -> Iterator[bytes]:
        stop = len(data) if end is None else min(end, len(data))
        position = start
        sent = 0
        while position < stop:
            if drop is not None and sent >= drop:
                raise Offline("The connection to the storage was lost.")
            want = min(CHUNK, stop - position)
            if drop is not None:
                want = min(want, drop - sent)
            piece = data[position : position + want]
            position += want
            sent += want
            yield piece
        if drop is not None and sent >= drop:
            raise Offline("The connection to the storage was lost.")

    # Writing

    @_public("path")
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
        self._refuse_writes()
        clean = self._file_name(path)
        drop = self.faults.drop_write_after
        self.faults.drop_write_after = None
        key = (resume_key, clean, size) if resume_key is not None and self.abilities.resumes_uploads else None
        kept = self._kept.get(key, b"") if key else b""
        try:
            data = self._take(source, size, kept, drop, progress)
        except BaseException:
            if key:
                self._kept[key] = self._pending
            raise
        self._act_on_conditions(
            "write",
            clean,
            absent=only_if_absent,
            stamp=only_if_stamp,
            one_step=self._one_step_write(only_if_absent, only_if_stamp),
        )
        item = self._store(clean, data)
        if key:
            self._kept.pop(key, None)
        return self._stamp(item)

    def _one_step_write(self, absent: bool, stamp: Stamp | None) -> bool:
        if absent:
            return self.abilities.refuses_existing_write
        if stamp is not None:
            return self.abilities.refuses_changed_write
        return True

    @_public("src", "dst")
    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        self._refuse_writes()
        source = self._file_name(src, needs_name=False)
        target = self._file_name(dst)
        if source == "" or source in self._folders:
            raise StorageError("Moving a folder is not supported.")
        if source not in self._files:
            raise NotFound(f"{_where(source)} is not on the storage.")
        self._act_on_conditions(
            "move",
            target,
            absent=not overwrite,
            stamp=None,
            one_step=self.abilities.refuses_existing_move,
        )
        if source == target:
            return
        item = self._files.pop(source, None)
        if item is None:  # a second device moved it away between the look and the act
            raise NotFound(f"{_where(source)} is not on the storage.")
        self._files[target] = item
        self._make_folders(parent_of(target))

    @_public("src", "dst")
    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        self._refuse_writes()
        source = self._file_name(src, needs_name=False)
        target = self._file_name(dst)
        if source in self._folders:
            raise StorageError("Copying a folder is not supported.")
        item = self._files.get(source)
        if item is None:
            raise NotFound(f"{_where(source)} is not on the storage.")
        self._act_on_conditions(
            "copy",
            target,
            absent=not overwrite,
            stamp=None,
            one_step=self.abilities.refuses_existing_write,
        )
        return self._stamp(self._store(target, item.data))

    @_public("path")
    def delete(self, path: str) -> bool:
        clean = self._file_name(path, needs_name=False)
        if clean == "" or clean in self._folders:
            raise StorageError("A folder is not deleted this way.")
        return self._files.pop(clean, None) is not None

    @_public("path", "expected")
    def delete_if(self, path: str, expected: Stamp) -> bool:
        """In one step, as a storage that compares for itself does it."""
        clean = self._file_name(path, needs_name=False)
        if clean == "" or clean in self._folders:
            raise StorageError("A folder is not deleted this way.")
        item = self._files.get(clean)
        if item is None:
            return False
        if self._stamp(item) != expected:
            raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
        del self._files[clean]
        return True

    @_public("path")
    def make_folder(self, path: str) -> None:
        self._refuse_writes()
        clean = clean_path(path)
        if clean == "":
            return
        self._check_room(clean)
        if clean in self._files:
            raise StorageError(f"The storage could not finish this for {_where(clean)}.")
        self._folders.add(clean)
        self._make_folders(clean)

    @_public("path")
    def remove_folder(self, path: str) -> bool:
        clean = clean_path(path)
        if clean == "":
            return False
        if clean not in self._folders:
            return True  # never there, or a file, which is not a folder
        if any(is_inside(other, clean) for other in self._files) or any(
            is_inside(other, clean) for other in self._folders
        ):
            return False
        self._folders.discard(clean)
        return True

    @_public("folder")
    def abort_unfinished(self, folder: str = "") -> int:
        clean = clean_path(folder)
        gone = [key for key in self._kept if is_inside(key[1], clean)]
        for key in gone:
            del self._kept[key]
        return len(gone)
