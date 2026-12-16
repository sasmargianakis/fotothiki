"""The one interface the storage sync uses to talk to a storage. No Qt in this module.

A storage is a place that holds files and nothing more: a folder on this computer, an S3 bucket, an SFTP or
WebDAV server. Every backend implements ``Storage`` below and behaves the same, so the sync code is written
and tested once (``docs/design/storage-sync.md``, section 13).

Paths are POSIX, relative to the library's folder on the storage, in Unicode NFC, without a leading or
trailing slash; ``""`` is the library's top folder. ``clean_path`` makes and checks them.

What every backend promises:

- **All or nothing.** After ``write`` the file is under its name complete, or not there at all (or, when it
  replaced one, the old one is still there complete). A partial file never has the real name.
- **Refusing.** ``only_if_absent``, ``only_if_stamp`` and ``overwrite=False`` are honoured by every backend.
  ``abilities`` says whether the storage itself does the refusing in one step, or the backend has to look
  first and then act, which leaves a short gap in which another device can get in.
- **Threads.** One ``Storage`` may be used from several threads at once.
- **Errors.** Every failure is a ``StorageError`` with one of the codes below and a plain sentence. A backend
  writes its own sentences: it never passes on a library's raw error text, a URL, a header or a login.

This module deletes nothing by itself and knows nothing about photos. Which paths the sync may delete or
write over is decided by the wrappers the sync engine is given (``core/storagesync/steps.py``), and the
storage's holding folder is emptied only by ``core/held.py``.
"""

from __future__ import annotations

import secrets
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

AREA = ".fotothiki-storage"  # everything of ours on the storage that is not the library itself
HELD = f"{AREA}/held"  # the storage's holding folder
CHUNK = 1024 * 1024  # bytes handed over at a time by ``read`` and taken at a time by ``write``

# Error codes
AUTH = "auth"  # the login was refused
NOT_FOUND = "not_found"
EXISTS = "exists"  # the name is taken and the caller asked not to write over it
CHANGED = "changed"  # the file is not the version the caller expected
NO_SPACE = "no_space"
OFFLINE = "offline"  # the connection failed or dropped; trying again later may work
DENIED = "denied"  # the storage does not allow this
BAD_PATH = "bad_path"
FAILED = "failed"  # anything else


class StorageError(Exception):
    """A failed storage call. ``code`` is one of the constants above, ``message`` a sentence for the user."""

    code = FAILED

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class WrongLogin(StorageError):
    code = AUTH


class NotFound(StorageError):
    code = NOT_FOUND


class AlreadyThere(StorageError):
    code = EXISTS


class ChangedMeanwhile(StorageError):
    code = CHANGED


class NoSpace(StorageError):
    code = NO_SPACE


class Offline(StorageError):
    code = OFFLINE


class NotAllowed(StorageError):
    code = DENIED


class BadPath(StorageError):
    code = BAD_PATH


@dataclass(frozen=True)
class Stamp:
    """What the storage itself says about one file: enough to tell "still the same file" from "changed".

    ``tag`` is whatever the storage offers (an ETag, or the date it keeps for the file, as text). A stamp is
    only ever compared with an earlier stamp of the same path on the same storage, never with a device's own
    idea of the file and never across storages.
    """

    size: int
    tag: str = ""


@dataclass(frozen=True)
class Entry:
    """One file or folder on the storage."""

    path: str
    is_dir: bool = False
    size: int = 0
    stamp: Stamp | None = None  # None for a folder
    modified: float | None = None  # the storage's own date for the file, seconds since 1970 UTC; None if not given

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Abilities:
    """What this storage does in one step, as found out by the backend (and checked by Test connection)."""

    refuses_existing_write: bool = False  # write(only_if_absent=True) cannot be beaten by another device
    refuses_changed_write: bool = False  # write(only_if_stamp=...) cannot be beaten by another device
    refuses_existing_move: bool = False  # move(overwrite=False) cannot be beaten by another device
    one_step_move: bool = False  # a move is one step (False where it is a copy and then a delete)
    real_folders: bool = True  # False where folders exist only as part of file names (S3)
    resumes_uploads: bool = False  # an interrupted write with the same resume_key continues
    date_step: float = 1.0  # the storage's dates are this many seconds apart at best


Progress = Callable[[int], None]  # called with the number of bytes moved so far


def clean_path(path: str) -> str:
    """``path`` as the storage sees it: NFC, ``/`` between parts, no empty, ``.`` or ``..`` part.

    Raises ``BadPath`` for anything that could point outside the library's folder, and for a name no file
    system can hold (a NUL character). ``""`` (the top folder) is allowed.
    """
    if not isinstance(path, str):
        raise BadPath("That is not a path.")
    if "\x00" in path:
        raise BadPath("A name cannot contain a NUL character.")
    if path.startswith("/") or "\\" in path:
        raise BadPath("A path on the storage is relative and uses / between its parts.")
    text = unicodedata.normalize("NFC", path)
    if text == "":
        return ""
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BadPath("A path on the storage cannot have an empty, . or .. part.")
    return "/".join(parts)


def parent_of(path: str) -> str:
    """The folder ``path`` is in (``""`` for something in the top folder)."""
    return path.rsplit("/", 1)[0] if "/" in path else ""


def is_inside(path: str, folder: str) -> bool:
    """True when ``path`` is strictly inside ``folder`` (both already clean). Nothing is inside itself."""
    if folder == "":
        return path != ""
    return path.startswith(folder + "/")


class Storage(ABC):
    """A place that holds files. See the module text for what every backend promises."""

    abilities: Abilities = Abilities()

    @abstractmethod
    def stat(self, path: str) -> Entry | None:
        """The file at ``path``, or None when there is none. A folder gives an ``Entry`` with ``is_dir`` where
        the storage has real folders, and None where it has not."""

    @abstractmethod
    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        """What is in ``folder``: its files and (where the storage has real folders) its folders, in no
        particular order. With ``recursive`` everything below it as well. A folder that is not there gives
        nothing. Unfinished uploads are never listed. A storage without real folders (S3) still gives the
        folder-like starts of names as ``is_dir`` entries in a listing that is not recursive."""

    @abstractmethod
    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        """The file's bytes from ``start`` up to (not including) ``end``, in pieces of at most ``CHUNK``.
        ``NotFound`` when there is no such file. The error may come with the first piece asked for."""

    @abstractmethod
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
        """Store exactly ``size`` bytes read from ``source`` (from where it stands) as ``path``; all or nothing.

        Folders on the way are made. With neither condition, a file that is there is replaced.
        ``only_if_absent``: ``AlreadyThere`` when the name is taken. ``only_if_stamp``: ``ChangedMeanwhile``
        when the file there now does not have that stamp, or is gone. A ``source`` that ends early is
        ``StorageError`` and nothing is stored. ``resume_key`` names this upload, so that a later call with the
        same key, path and size may continue an interrupted one where the storage can (``abilities``); the
        caller promises the content is the same, asks ``resume_offset`` first and hands over a ``source`` that
        stands at that offset. Asking for both conditions at once is a mistake (``ValueError``). Returns the
        stamp of the stored file.
        """

    def resume_offset(self, resume_key: str, path: str, size: int) -> int:
        """How many bytes of an interrupted ``write`` with this key, path and size the storage still has
        (0 when none, and always 0 where uploads cannot be continued)."""
        return 0

    @abstractmethod
    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        """Give the file ``src`` the name ``dst`` (folders on the way are made). ``NotFound`` when ``src`` is
        not there; ``AlreadyThere`` when ``dst`` is taken and ``overwrite`` is False. Files only.

        A move that fails part-way can leave the file under both names, never under neither."""

    @abstractmethod
    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        """A second copy of ``src`` as ``dst``, made inside the storage where it can. Errors as for ``move``.
        Returns the stamp of the copy."""

    @abstractmethod
    def delete(self, path: str) -> bool:
        """Remove the file for good. True when it was there, False when it was not. Never removes a folder.

        The sync engine cannot reach this for library files or held files: see the module text.
        """

    def delete_if(self, path: str, expected: Stamp) -> bool:
        """Remove the file only while it is still the version ``expected``: ``ChangedMeanwhile`` when it is
        another one by now (it stays). False when it is not there. For the source of a move that had to be
        made as a copy: a version another device wrote after the copy must not go with it.

        Here: a look and then the removal, which leaves the time between the two. A backend whose storage
        can be asked to compare for itself does better (S3: ``If-Match``)."""
        entry = self.stat(path)
        if entry is None:
            return False
        if entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")
        return self.delete(path)

    def _delete_if_aside(self, path: str, expected: Stamp, aside_folder: str) -> bool:
        """``delete_if`` for a storage that renames in one step but cannot be asked to compare (SFTP, a folder):
        the file is first renamed to a fresh name of its own in ``aside_folder``, where no other device writes,
        then looked at there, and removed only when it is the version ``expected``. A version another device put
        in its place between the look and the rename is renamed back (``ChangedMeanwhile``); it is never removed.
        A rename keeps a file's size and date, so the stamp still tells the two apart."""
        entry = self.stat(path)
        if entry is None:
            return False
        if entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")
        aside = f"{aside_folder}/{secrets.token_hex(8)}.aside"
        try:
            self.move(path, aside)
        except NotFound:
            return False
        moved = self.stat(aside)
        if moved is not None and not moved.is_dir and moved.stamp == expected:
            self.delete(aside)
            return True
        try:
            self.move(aside, path)
        except AlreadyThere:
            raise StorageError(
                f"'{path}' changed twice while it was being removed; one version is kept as '{aside}'."
            ) from None
        raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")

    @abstractmethod
    def make_folder(self, path: str) -> None:
        """Make the folder and the ones on the way. Nothing to do where folders are not real, or it is there."""

    def respell_folder(self, old: str, new: str) -> bool:
        """Change the case of one directory entry if both paths already name it. False for distinct folders."""
        return False

    @abstractmethod
    def remove_folder(self, path: str) -> bool:
        """Remove the folder if it is empty. True when it is gone afterwards (also when it never was there, or
        folders are not real); False when something is still in it."""

    def abort_unfinished(self, folder: str = "") -> int:
        """Drop interrupted uploads below ``folder`` that were never given their real name. Returns how many."""
        return 0

    def close(self) -> None:
        """Let go of connections. The object is not used afterwards."""


__all__ = [
    "AREA",
    "AUTH",
    "Abilities",
    "AlreadyThere",
    "BAD_PATH",
    "BadPath",
    "CHANGED",
    "CHUNK",
    "ChangedMeanwhile",
    "DENIED",
    "EXISTS",
    "Entry",
    "FAILED",
    "HELD",
    "NOT_FOUND",
    "NO_SPACE",
    "NoSpace",
    "NotAllowed",
    "NotFound",
    "OFFLINE",
    "Offline",
    "Progress",
    "Stamp",
    "Storage",
    "StorageError",
    "WrongLogin",
    "clean_path",
    "is_inside",
    "parent_of",
]
