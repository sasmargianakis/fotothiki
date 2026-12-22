"""Looking at the library folder: what is there, under which name, and what a file's content is.
No Qt in this module. It only reads.

``walk`` goes through the library once and yields what it finds (``docs/design/storage-sync.md``, section 5):

- ``Found``: a file or a folder, with its name as the records spell it (NFC) and as this file system spells it;
- ``Problem``: something the sync must leave alone this time. A folder that cannot be read is **unknown, not
  empty**; a second name that differs from another only by case or by the form of its accents cannot exist
  next to it on every device; a name the storage cannot hold. Everything at or inside a problem path counts as
  unknown: it is never taken for deleted.

Links are neither followed nor synced. The names in ``core/neversync.py`` are passed over.

``Reader`` reads a file for uploading and works out its fingerprint on the way; it refuses, at the last byte,
a file that changed while it was read, so a half-old half-new file never reaches the storage whole.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat as stat_module
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .. import fsutil, neversync, protected
from ..storage.base import CHUNK, BadPath, clean_path
from . import layout

UNREADABLE = "unreadable"  # could not be listed or looked at: unknown this time
CLASH = "clash"  # differs from another name only by case or accent form
BAD_NAME = "bad_name"  # a name the storage cannot hold
# Windows only: a path from the storage that Windows cannot hold stays on the storage, as a problem the walk
# never reports (it is not a local path). The code carries the detail after a colon: the reason in words for
# WINDOWS_NAME, the spelling that is kept here for WINDOWS_CASE.
WINDOWS_NAME = "windows_name"
WINDOWS_CASE = "windows_case"

RACY_NS = 3_000_000_000  # a file changed this close to the moment it was checked is checked again next time


class Busy(Exception):
    """The file changed while it was being read. It is left for the next sync."""


@dataclass(frozen=True)
class Found:
    path: str  # relative to the library, NFC, ``/`` between parts: the name in the records
    is_dir: bool
    size: int
    mtime_ns: int
    local: str  # the same path as this file system spells it
    ctime_ns: int = 0  # when the file system last saw the file change (0: not known); see ``same_change``


@dataclass(frozen=True)
class Problem:
    path: str
    code: str
    is_dir: bool = False


def stays_on_storage(code: str) -> bool:
    """Whether a problem's code says "left on the storage because Windows cannot hold it"."""
    return code.split(":", 1)[0] in (WINDOWS_NAME, WINDOWS_CASE)


def why_stays(path: str, code: str) -> str:
    """The reason a path stays on the storage, in a plain sentence (``code`` as ``stays_on_storage`` knows it)."""
    kind, _, detail = code.partition(":")
    if kind == WINDOWS_CASE:
        return f'it differs only by upper and lower case from "{detail}", and Windows takes both for one name'
    return detail[:1].upper() + detail[1:] if detail else "Windows cannot hold this name"


def fold(path: str) -> str:
    """``path`` with case and accent form taken out: two paths with the same fold cannot both exist on every
    device."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def is_synced(path: str) -> bool:
    """False for a path the storage sync never touches: one of the never-synced names anywhere in it."""
    return not any(neversync.is_never_synced(part, storage=True) for part in path.split("/"))


def _key(name: str) -> tuple[str, str]:
    return unicodedata.normalize("NFC", name), name


def walk(root: Path | str, *, skip: Iterable[Path | str] = ()) -> Iterator[Found | Problem]:
    """Everything in the library folder, a folder before what is in it, names in a fixed order.

    ``skip``: folders inside the library that are not part of it (the app's cache, when it was put there).
    """
    root = Path(root)
    skipped = {os.path.abspath(p) for p in skip} | set(protected.inside(root))  # never the app's own records
    pending: list[tuple[str, str]] = [("", "")]  # (path in the records, path on disk), both relative
    while pending:
        rel, local = pending.pop()
        folder = root / local if local else root
        try:
            with os.scandir(folder) as listing:
                names = sorted((entry.name for entry in listing), key=_key)
        except OSError:
            yield Problem(rel, UNREADABLE, True)
            continue
        seen: dict[str, str] = {}
        inside: list[tuple[str, str]] = []
        for name in names:
            if neversync.is_never_synced(name, storage=True):
                continue
            child_local = f"{local}/{name}" if local else name
            full = root / child_local
            if os.path.abspath(full) in skipped:
                continue
            try:
                info = os.lstat(full)
            except OSError:
                info = None
            if fsutil.WINDOWS and info is not None and fsutil.is_link(full):
                continue  # a junction or link (lstat shows a junction as a folder): not a photo, never followed
            # What cannot be looked at may be a folder: everything inside it is unknown too, never deleted.
            is_dir = info is None or stat_module.S_ISDIR(info.st_mode)
            try:
                clean = clean_path(name)
                if "/" in clean or layout.is_ours(clean):
                    raise BadPath("not a name")
            except BadPath:
                yield Problem(f"{rel}/{name}" if rel else name, BAD_NAME, is_dir)
                continue
            child = f"{rel}/{clean}" if rel else clean
            if info is None:
                yield Problem(child, UNREADABLE, True)
                continue
            if not is_dir and not stat_module.S_ISREG(info.st_mode):
                continue  # a link, a pipe, a device: not a photo and not synced
            key = fold(clean)
            if key in seen:
                yield Problem(child, CLASH, is_dir)
                continue
            seen[key] = name
            yield Found(
                child, is_dir, 0 if is_dir else info.st_size, info.st_mtime_ns, child_local,
                0 if is_dir else change_time(info),
            )  # fmt: skip
            if is_dir:
                inside.append((child, child_local))
        pending.extend(reversed(inside))


def is_racy(mtime_ns: int, checked_ns: int) -> bool:
    """True when the file's date is so close to the moment it was looked at that a later change could carry the
    same date (some drives keep dates only to two seconds)."""
    return abs(checked_ns - mtime_ns) < RACY_NS


def change_time(info: os.stat_result) -> int:
    """The change time to remember for a file (see ``same_change``). Windows has none to offer: ``st_ctime`` is
    the creation time there, which a write does not move, and ``fstat`` and ``lstat`` do not even agree on it.
    0 means "not known", so on Windows size and date (checked again when close to the check) are what is left."""
    return 0 if fsutil.WINDOWS else info.st_ctime_ns


def same_change(before: int, now: int) -> bool:
    """Whether two change times of one file (``st_ctime_ns``) say "not touched in between". The file system
    moves that time whenever the content or the date of a file is written, and a program cannot set it back,
    so it catches a file that was changed and then given its old date again. 0 is "not known" (a row written
    before this was kept) and never counts as a change."""
    return before == 0 or now == 0 or before == now


class Reader:
    """A file opened for reading its whole content, for an upload or just for its fingerprint.

    ``read`` gives the bytes; once the last one has been asked for, ``hash`` holds the fingerprint. The last
    ``read`` raises ``Busy`` instead of returning when the file is not what it was at the start (its size or
    date moved, or it has other content than ``expect``), so whoever is uploading it stops before the upload
    can count as whole.
    """

    def __init__(self, path: Path | str, *, expect: str = ""):
        flags = os.O_RDONLY | fsutil.O_BINARY | getattr(os, "O_NOFOLLOW", 0)
        if fsutil.WINDOWS and fsutil.is_link(path):  # O_NOFOLLOW does not exist here: refuse as ELOOP would
            raise OSError(errno.ELOOP, "A link is not followed.", str(path))
        self._fd = os.open(path, flags)
        if fsutil.WINDOWS:
            try:
                opened, listed = os.fstat(self._fd), os.lstat(path)
                if (opened.st_ino, opened.st_dev) != (listed.st_ino, listed.st_dev):
                    raise OSError(errno.ELOOP, "The file changed while it was opened.", str(path))
            except BaseException:
                os.close(self._fd)
                raise
        try:
            info = os.fstat(self._fd)
            if not stat_module.S_ISREG(info.st_mode):
                raise Busy("not a file")
        except BaseException:
            os.close(self._fd)
            raise
        self.size = info.st_size
        self.mtime_ns = info.st_mtime_ns
        self._expect = expect
        self._sum = hashlib.sha256()
        self._done = 0
        self.hash = ""

    def __enter__(self) -> "Reader":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def tell(self) -> int:
        return self._done

    def read(self, n: int = -1) -> bytes:
        if self._done >= self.size:
            self._finish()
            return b""
        want = self.size - self._done if n is None or n < 0 else min(n, self.size - self._done)
        pieces = []
        while want > 0:
            piece = os.read(self._fd, min(want, CHUNK))
            if not piece:
                raise Busy("the file got shorter while it was read")
            pieces.append(piece)
            want -= len(piece)
        data = b"".join(pieces)
        self._sum.update(data)
        self._done += len(data)
        if self._done >= self.size:
            self._finish()
        return data

    def skip(self, count: int) -> None:
        """Read ``count`` bytes without handing them out (the part of an upload that is already there)."""
        while count > 0:
            piece = self.read(min(count, CHUNK))
            if not piece:
                raise Busy("the file got shorter while it was read")
            count -= len(piece)

    def _finish(self) -> None:
        if self.hash:
            return
        info = os.fstat(self._fd)
        if info.st_size != self.size or info.st_mtime_ns != self.mtime_ns or os.read(self._fd, 1):
            raise Busy("the file changed while it was read")
        digest = self._sum.hexdigest()
        if self._expect and digest != self._expect:
            raise Busy("the file is not the one that was planned")
        self.hash = digest


def fingerprint(path: Path | str) -> tuple[str, int, int]:
    """The file's fingerprint, size and date. ``Busy`` when it changed while it was read; ``OSError`` when it
    cannot be read."""
    with Reader(path) as reader:
        while reader.read(CHUNK):
            pass
        reader.read(0)  # an empty file is finished by the first look
        return reader.hash, reader.size, reader.mtime_ns


__all__ = [
    "BAD_NAME",
    "Busy",
    "CLASH",
    "Found",
    "Problem",
    "WINDOWS_CASE",
    "WINDOWS_NAME",
    "change_time",
    "RACY_NS",
    "Reader",
    "UNREADABLE",
    "fingerprint",
    "fold",
    "is_racy",
    "is_synced",
    "same_change",
    "stays_on_storage",
    "walk",
    "why_stays",
]
