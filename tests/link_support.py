"""Links and locks for tests, in a form that works on Windows as well as on Linux and macOS.

On Windows a symbolic link needs a privilege most people do not have, so a link to a folder is made as a
junction (which the app treats as a link everywhere), and "a file nobody may read" is a file another handle
holds open without sharing. On Linux and macOS these are the plain calls the tests always used.
"""
import contextlib
import os
import sys

from fotothiki.core import fsutil

WINDOWS = sys.platform == "win32"


def link_dir(link, target) -> None:
    """Make `link` a link to the folder `target`: a symlink, or a junction on Windows (absolute target)."""
    if WINDOWS:
        import _winapi
        _winapi.CreateJunction(os.path.abspath(os.fspath(target)), os.fspath(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def is_link(path) -> bool:
    """A symlink, or a junction on Windows."""
    return fsutil.is_link(path)


@contextlib.contextmanager
def unreadable(path):
    """`path` (a file, or on POSIX a folder too) cannot be opened or read while inside the block."""
    if not WINDOWS:
        path = os.fspath(path)
        os.chmod(path, 0)
        try:
            yield
        finally:
            os.chmod(path, 0o755)
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    handle = k32.CreateFileW(os.fspath(path), 0x80000000 | 0x40000000, 0, None, 3, 0x02000000, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        k32.CloseHandle(handle)


def link_file(link, target) -> None:
    """Make `link` a symlink to the file `target`. On Windows that needs a privilege (Developer Mode or an
    administrator); a computer without it skips the test, as a junction can only point at a folder."""
    try:
        os.symlink(target, link)
    except OSError as exc:
        if not WINDOWS:
            raise
        import pytest
        pytest.skip(f"A symbolic link to a file needs a privilege this Windows account does not have ({exc})")

