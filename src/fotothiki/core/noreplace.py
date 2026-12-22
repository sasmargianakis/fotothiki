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
so that what is put there cannot land outside the root through a linked folder. ``folder`` wraps that in one
object that works on every platform (on Windows every folder on the way is held open while the object lives, so
that none can be swapped for a junction after it was checked).

- Windows: ``os.rename``, which refuses a name that is taken, atomically.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import stat
import sys
import time
from pathlib import Path

from . import fsutil, winnames

def respell_folder(old: Path, new: Path) -> bool:
    """If both spellings already name one directory, change just its last component, deepest folders first."""
    # The spellings as text: on Windows two paths that differ only by case compare equal as paths.
    if os.fspath(old) == os.fspath(new) or str(old).casefold() != str(new).casefold():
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
    if os.name != "posix":
        return None  # Windows: no libc to load, and CDLL(None) raises TypeError there
    try:
        return ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    except (OSError, TypeError):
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
    if fsutil.WINDOWS and src_dir_fd is None and dst_dir_fd is None:
        return _move_new_windows(src, dst)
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


def _move_new_windows(src: str, dst: str) -> bool:
    """``os.rename`` refuses an existing name on Windows, atomically (files and folders alike)."""
    for attempt in range(6):
        try:
            os.rename(src, dst)
            return True
        except FileExistsError:
            return False
        except PermissionError:
            if os.path.lexists(dst):
                return False  # a taken name can show up as "access denied" too
            if attempt == 5:
                raise
        except OSError as exc:
            if getattr(exc, "winerror", None) != 32 or attempt == 5:
                raise
        time.sleep(0.1)  # a sharing violation: someone holds the file for a moment
    return False  # not reached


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


class Folder:
    """A folder below a trusted root, reached without following a link, with the few operations the library needs
    in it. Use as a context manager. Names are plain names inside the folder, never paths."""

    def __init__(self, root, parts, create: bool) -> None:
        self._fd: int | None = None
        self._path = ""
        self._pins: list[int] = []
        if fsutil.WINDOWS:
            self._open_windows(os.fspath(root), list(parts), create)
        else:
            self._fd = open_folder(root, parts, create=create)

    # -- Windows -----------------------------------------------------------------------------
    def _open_windows(self, root: str, parts: list[str], create: bool) -> None:
        if any(p in ("", ".", "..") or any(c in p for c in '/\\:') for p in parts):
            raise ValueError(f"{'/'.join(parts)!r} is not a path inside a folder")
        for part in parts:
            if winnames.part_rewritten(part):  # Windows would make another folder of it ("a." becomes "a")
                raise ValueError(f"{part!r} is not a name Windows keeps as it is")
        path = root
        try:
            for part in parts:
                path = os.path.join(path, part)
                try:
                    self._pins.append(_pin(path))
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(path)
                    except FileExistsError:
                        pass  # made just now by someone else: it is checked like any other
                    self._pins.append(_pin(path))
        except BaseException:
            self.close()
            raise
        self._path = path

    def _name(self, name: str) -> str:
        if name in ("", ".", "..") or any(c in name for c in "/\\:"):
            raise ValueError(f"{name!r} is not a name inside a folder")
        if winnames.part_rewritten(name):
            raise ValueError(f"{name!r} is not a name Windows keeps as it is")
        return os.path.join(self._path, name)

    # -- the operations ----------------------------------------------------------------------
    def create_new(self, name: str):
        """A new binary file for writing; ``FileExistsError`` when the name is taken (even by a link)."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | fsutil.O_BINARY | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        if self._fd is not None:
            return open(os.open(name, flags, 0o666, dir_fd=self._fd), "wb")
        return open(os.open(self._name(name), flags, 0o666), "wb")

    def move_within(self, old: str, new: str) -> bool:
        """Rename ``old`` to ``new`` in this folder only when ``new`` is free."""
        if self._fd is not None:
            return move_new(old, new, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        return move_new(self._name(old), self._name(new))

    def move_in(self, src_path, name: str) -> bool:
        """Move ``src_path`` (anywhere on the same file system) in as ``name`` only when ``name`` is free."""
        if self._fd is not None:
            return move_new(src_path, name, dst_dir_fd=self._fd)
        return move_new(src_path, self._name(name))

    def unlink(self, name: str) -> None:
        if self._fd is not None:
            os.unlink(name, dir_fd=self._fd)
        else:
            fsutil.remove_file(self._name(name))

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
        pins, self._pins = self._pins, []
        for handle in reversed(pins):
            _unpin(handle)

    def __enter__(self) -> "Folder":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def folder(root: str | os.PathLike, parts: list[str] | tuple[str, ...], *, create: bool = False) -> Folder:
    """``Folder`` for ``root/<parts...>``; ``Blocked`` when a link or a file is on the way (see ``open_folder``)."""
    return Folder(root, parts, create)


# -- Windows: holding a folder open so that it cannot be renamed or removed meanwhile ----------------
def _pin(path: str) -> int:
    """Open the folder at ``path`` itself (not what a link there points to) without share-delete, and require a
    real directory. The returned handle keeps it in place until ``_unpin``."""
    import ctypes.wintypes as wt

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE)
    k32.CreateFileW.restype = wt.HANDLE
    k32.CloseHandle.argtypes = (wt.HANDLE,)

    class Info(ctypes.Structure):
        _fields_ = [("dwFileAttributes", wt.DWORD), ("ftCreationTime", wt.FILETIME), ("ftLastAccessTime", wt.FILETIME),
                    ("ftLastWriteTime", wt.FILETIME), ("dwVolumeSerialNumber", wt.DWORD),
                    ("nFileSizeHigh", wt.DWORD), ("nFileSizeLow", wt.DWORD), ("nNumberOfLinks", wt.DWORD),
                    ("nFileIndexHigh", wt.DWORD), ("nFileIndexLow", wt.DWORD)]  # fmt: skip

    k32.GetFileInformationByHandle.argtypes = (wt.HANDLE, ctypes.POINTER(Info))
    k32.GetFileInformationByHandle.restype = wt.BOOL
    full = os.path.abspath(path)
    if full.startswith("\\\\?\\"):
        pass
    elif full.startswith("\\\\"):
        full = "\\\\?\\UNC\\" + full[2:]
    else:
        full = "\\\\?\\" + full
    invalid = ctypes.c_void_p(-1).value
    for attempt in range(6):
        # FILE_LIST_DIRECTORY, share read+write (not delete), OPEN_EXISTING, BACKUP_SEMANTICS|OPEN_REPARSE_POINT
        handle = k32.CreateFileW(full, 0x1, 0x1 | 0x2, None, 3, 0x02000000 | 0x00200000, None)
        if handle is not None and handle != invalid:
            break
        code = ctypes.get_last_error()
        if code != 32 or attempt == 5:
            raise ctypes.WinError(code)
        time.sleep(0.1)
    info = Info()
    ok = k32.GetFileInformationByHandle(handle, ctypes.byref(info))
    attrs = info.dwFileAttributes
    # A reparse point that is not a name surrogate (a OneDrive or other cloud placeholder folder) is a real
    # folder; a symlink, a junction or any other name surrogate is refused (``fsutil.is_link`` tells them apart).
    if not ok or not attrs & 0x10 or fsutil.is_link(path):
        k32.CloseHandle(handle)
        raise Blocked(errno.ENOTDIR, "not a folder", path)
    return handle


def _unpin(handle: int) -> None:
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))


def make_folders(root: str | os.PathLike, rel: str | Path) -> None:
    """``mkdir -p root/rel`` that never follows a link below ``root`` (``Blocked`` when one is on the way)."""
    parts = [p for p in Path(rel).as_posix().split("/") if p not in ("", ".")]
    if fsutil.WINDOWS:
        folder(root, parts, create=True).close()
        return
    os.close(open_folder(root, parts, create=True))


__all__ = ["Blocked", "Folder", "folder", "make_folders", "move_new", "open_folder"]
