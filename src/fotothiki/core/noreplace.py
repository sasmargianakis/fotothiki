"""Giving a file its name without ever writing over another, and reaching a folder without following a link.
No Qt in this module.

``os.rename`` replaces whatever is at the new name. A check just before it ("is the name free?") leaves a gap
in which another writer (the phone copying a large photo, a sync) can put a file there, and the rename then
removes that file for good. ``move_new`` closes the gap:

- Linux: ``renameat2`` with ``RENAME_NOREPLACE``;
- macOS: ``renamex_np`` with ``RENAME_EXCL``;
- elsewhere, or where the file system does not offer that (some network and FAT drives): a hard link to the
  new name, which fails when the name is taken, then the old name is removed;
- where the file system has no hard links either: a last look and a plain rename. Only this last way leaves
  a gap, the width of two system calls.

``open_folder`` reaches a folder below a trusted root one name at a time, refusing a link or a file on the way,
so that what is put there cannot land outside the root through a linked folder.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import stat
import sys
from pathlib import Path

def respell_folder(old: Path, new: Path) -> bool:
    """If both spellings already name one directory, change just its last component, deepest folders first."""
    if old == new or str(old).casefold() != str(new).casefold():
        return False
    try:
        before, after = old.lstat(), new.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(before.st_mode) or not os.path.samestat(before, after):
        return False
    if old.name != new.name:
        os.rename(old, new)
    return True  # even an empty directory must not be removed through the old alias


_AT_FDCWD = -100  # Linux
_RENAME_NOREPLACE = 1  # Linux
_RENAME_EXCL = 0x00000004  # macOS
# The file system (or the system) cannot do a no-replace rename: try the next way.
_UNSUPPORTED = {errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM}
# The file system cannot make a hard link there.
_NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EACCES, errno.EISDIR}


class Blocked(OSError):
    """A part of the way to a folder is a file or a link, not a folder."""


def _libc():
    try:
        return ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    except OSError:
        return None


_LIBC = _libc()


def _native(src: str, dst: str, src_dir_fd: int | None, dst_dir_fd: int | None) -> bool | None:
    """True: renamed. False: the name is taken. None: no native way here; nothing was done."""
    if _LIBC is None:
        return None
    if sys.platform.startswith("linux") or sys.platform == "android":
        call = getattr(_LIBC, "renameat2", None)
        if call is None:
            return None
        call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        call.restype = ctypes.c_int
        args = (
            _AT_FDCWD if src_dir_fd is None else src_dir_fd, os.fsencode(src),
            _AT_FDCWD if dst_dir_fd is None else dst_dir_fd, os.fsencode(dst), _RENAME_NOREPLACE,
        )  # fmt: skip
    elif sys.platform == "darwin":
        if src_dir_fd is not None or dst_dir_fd is not None:
            call = getattr(_LIBC, "renameatx_np", None)
            if call is None:
                return None
            call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            args = (
                -2 if src_dir_fd is None else src_dir_fd, os.fsencode(src),  # -2: AT_FDCWD on macOS
                -2 if dst_dir_fd is None else dst_dir_fd, os.fsencode(dst), _RENAME_EXCL,
            )  # fmt: skip
        else:
            call = getattr(_LIBC, "renamex_np", None)
            if call is None:
                return None
            call.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            args = (os.fsencode(src), os.fsencode(dst), _RENAME_EXCL)
        call.restype = ctypes.c_int
    else:
        return None
    if call(*args) == 0:
        return True
    code = ctypes.get_errno()
    if code == errno.EEXIST:
        return False
    if code in _UNSUPPORTED:
        return None
    raise OSError(code, os.strerror(code), dst)


def move_new(src: str | os.PathLike, dst: str | os.PathLike, *, src_dir_fd: int | None = None,
             dst_dir_fd: int | None = None) -> bool:
    """Rename ``src`` to ``dst`` only when ``dst`` is free. Returns False (and ``src`` stays) when it is taken.

    Both must be on the same file system, like for ``os.rename``. ``src_dir_fd``/``dst_dir_fd``: an open folder
    the name is relative to (as for ``os.rename``). Other errors are raised.
    """
    src, dst = os.fspath(src), os.fspath(dst)
    done = _native(src, dst, src_dir_fd, dst_dir_fd)
    if done is not None:
        return done
    try:
        if os.link in os.supports_follow_symlinks:
            os.link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)
        else:
            os.link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
    except FileExistsError:
        return False
    except OSError as exc:
        if exc.errno not in _NO_LINKS:
            raise
        # No hard links here (or ``src`` is a folder): the last way, with its small gap.
        if _lexists(dst, dst_dir_fd):
            return False
        os.rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        return True
    try:
        os.unlink(src, dir_fd=src_dir_fd)
    except OSError:
        pass  # the file has its new name; the old one left behind is a second name of the same file
    return True


def _lexists(path: str, dir_fd: int | None) -> bool:
    try:
        os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def _open_one(name: str, dir_fd: int) -> int:
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise Blocked(exc.errno, "not a folder", name) from None
        raise
    # Where O_NOFOLLOW or O_DIRECTORY are missing, look again at what was opened.
    info = os.fstat(fd)
    there = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or (there.st_dev, there.st_ino) != (info.st_dev, info.st_ino):
        os.close(fd)
        raise Blocked(errno.ENOTDIR, "not a folder", name)
    return fd


def open_folder(root: str | os.PathLike, parts: list[str] | tuple[str, ...], *, create: bool = False) -> int:
    """An open file descriptor of the folder ``root/<parts...>``; close it with ``os.close``.

    ``root`` itself is trusted (it may be reached through a link). Every part below it must be a real folder:
    a link or a file anywhere on the way raises ``Blocked``. ``create``: missing folders are made, one by one,
    each checked the same way. ``FileNotFoundError`` when one is missing and ``create`` is not set.
    """
    if any(p in ("", ".", "..") or "/" in p for p in parts):
        raise ValueError(f"{'/'.join(parts)!r} is not a path inside a folder")
    fd = os.open(os.fspath(root), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        for part in parts:
            try:
                nxt = _open_one(part, fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass  # made just now by someone else: it is checked like any other
                nxt = _open_one(part, fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def make_folders(root: str | os.PathLike, rel: str | Path) -> None:
    """``mkdir -p root/rel`` that never follows a link below ``root`` (``Blocked`` when one is on the way)."""
    parts = [p for p in Path(rel).as_posix().split("/") if p not in ("", ".")]
    os.close(open_folder(root, parts, create=True))


__all__ = ["Blocked", "make_folders", "move_new", "open_folder"]
