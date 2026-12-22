"""A stand-in command line program for tests, in the form each platform can run.

On Linux and macOS the tests write a ``#!/bin/sh`` script. Windows cannot run one, and a ``.cmd`` file would
leave its Python child running when the test kills it (the child keeps the pipes open). So on Windows the
program is an ``.exe``: the console launcher that pip ships (``pip/_vendor/distlib/t64.exe``), followed by a
``#!`` line with the Python to use and a zip holding ``__main__.py``. This is how pip itself builds
``pip.exe``. The launcher puts its child in a job object, so killing the launcher ends the child too.
"""

from __future__ import annotations

import io
import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

WINDOWS = sys.platform == "win32"


def _launcher() -> bytes:
    try:
        import pip
    except ImportError:
        pytest.skip("pip is not installed, so no launcher for a fake program can be made")
    name = "t64-arm.exe" if "ARM" in sys.version.upper() else "t64.exe"
    if struct.calcsize("P") == 4:
        name = "t32.exe"
    path = Path(pip.__file__).parent / "_vendor" / "distlib" / name
    if not path.is_file():
        pytest.skip("pip has no launcher for a fake program")
    return path.read_bytes()


def exe_from_python(path: Path, source: str) -> Path:
    """``path`` with ``.exe``: a program that runs ``source`` with the interpreter of the test run."""
    path = path.with_suffix(".exe")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("__main__.py", source)
    python = getattr(sys, "_base_executable", sys.executable)  # not a venv's redirector: one process less
    shebang = b"#!" + os.fsencode(python) + b"\n"
    path.write_bytes(_launcher() + shebang + archive.getvalue())
    return path


def fake_program(path: Path, *, sh: str, py: str) -> Path:
    """Make a program for this platform and return its path (``.exe`` is added on Windows).

    ``sh`` is the whole text of the shell script (with its ``#!/bin/sh`` line) and ``py`` the Python source
    that keeps the same promise on Windows."""
    if WINDOWS:
        return exe_from_python(path, py)
    path.write_text(sh)
    path.chmod(0o755)
    return path
