"""File-system helpers that behave the same as the plain ``os`` calls on POSIX and cope with Windows.
No Qt in this module.

On POSIX every function here is an exact pass-through to the call it replaces. On Windows they handle what the
plain calls get wrong: a junction (or another link-like reparse point) is not seen as a link by ``os.walk`` or
``os.path.islink``, a read-only file cannot be removed, and a file another program holds open for a moment
refuses to be removed or renamed.
"""

from __future__ import annotations

import errno
import os
import stat
import time

WINDOWS = os.name == "nt"
O_BINARY = getattr(os, "O_BINARY", 0)

_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_NAME_SURROGATE = 0x20000000  # bit 29 of a reparse tag: the point names another file or folder (a link)
_RETRIES = 5
_PAUSE = 0.1
_SHARING = (5, 32)  # winerror: access denied, sharing violation


def _surrogate(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
        and getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE
    )


def is_link(path: str | os.PathLike) -> bool:
    """A symlink; on Windows also a junction or any other name-surrogate reparse point. A cloud placeholder
    (OneDrive) is a reparse point but not a link. A missing path is not a link."""
    if not WINDOWS:
        try:
            return stat.S_ISLNK(os.lstat(path).st_mode)
        except OSError as exc:  # as ``Path.is_symlink``: only "not there" is "not a link"
            if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP):
                raise
            return False
        except ValueError:
            return False
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISLNK(info.st_mode) or _surrogate(info)


def islink_quiet(path: str | os.PathLike) -> bool:
    """``is_link`` that answers False when the test cannot be made (what ``os.path.islink`` did on POSIX)."""
    try:
        return is_link(path)
    except OSError:
        return False


def is_link_entry(entry: os.DirEntry) -> bool:
    """``is_link`` for a ``os.scandir`` entry."""
    if not WINDOWS:
        return entry.is_symlink()
    try:
        if entry.is_symlink():
            return True
        junction = getattr(entry, "is_junction", None)
        if junction is not None and junction():
            return True
        return _surrogate(entry.stat(follow_symlinks=False))
    except OSError:
        return False


def walk(top, topdown: bool = True, onerror=None):
    """``os.walk`` that never descends into a link. A link to a folder is listed in ``dirs`` only."""
    if not WINDOWS:
        yield from os.walk(top, topdown=topdown, onerror=onerror, followlinks=False)
        return
    top = os.fspath(top)
    try:
        entries = list(os.scandir(top))
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return
    dirs: list[str] = []
    files: list[str] = []
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            is_dir = False
        (dirs if is_dir else files).append(entry.name)
    if topdown:
        yield top, dirs, files
    for name in (dirs if topdown else list(dirs)):
        full = os.path.join(top, name)
        if is_link(full):
            continue
        yield from walk(full, topdown, onerror)
    if not topdown:
        yield top, dirs, files


def _retrying(call, path, *, clear_readonly: bool = False):
    last: OSError | None = None
    was: int | None = None  # the mode of a read-only file made writable, put back if the call still fails
    for attempt in range(_RETRIES + 1):
        try:
            return call()
        except PermissionError as exc:
            last = exc
            if clear_readonly and attempt == 0:
                try:
                    if not is_link(path):
                        was = os.stat(path).st_mode
                        os.chmod(path, stat.S_IWRITE)
                except OSError:
                    pass
                continue
        except OSError as exc:
            if getattr(exc, "winerror", None) not in _SHARING:
                raise
            last = exc
        if attempt < _RETRIES:
            time.sleep(_PAUSE)
    assert last is not None
    if was is not None and not was & stat.S_IWRITE:
        try:
            os.chmod(path, was & 0o777)  # still there (in use): it stays read-only as the owner had it
        except OSError:
            pass
    raise last


def remove_file(path, *, dir_fd: int | None = None) -> None:
    """``os.unlink``. Windows: a read-only file is made writable first; a link to a folder is removed with
    ``rmdir`` (which removes only the link); a sharing violation is retried."""
    if not WINDOWS:
        os.unlink(path, dir_fd=dir_fd)
        return

    def call():
        try:
            os.unlink(path)
        except PermissionError:
            if is_link(path) and os.path.isdir(path):
                os.rmdir(path)  # a junction: only the link goes
                return
            raise

    _retrying(call, path, clear_readonly=True)


def remove_dir(path, *, dir_fd: int | None = None) -> None:
    """``os.rmdir``; Windows: a sharing violation is retried."""
    if not WINDOWS:
        os.rmdir(path, dir_fd=dir_fd)
        return
    _retrying(lambda: os.rmdir(path), path)


def rename(src, dst) -> None:
    """``os.rename``; Windows: a sharing violation is retried."""
    if not WINDOWS:
        os.rename(src, dst)
        return
    _retrying(lambda: os.rename(src, dst), src)


def replace(src, dst) -> None:
    """``os.replace``; Windows: a sharing violation is retried."""
    if not WINDOWS:
        os.replace(src, dst)
        return
    _retrying(lambda: os.replace(src, dst), src)


__all__ = ["O_BINARY", "WINDOWS", "is_link", "is_link_entry", "remove_dir", "remove_file", "rename", "replace", "walk"]
