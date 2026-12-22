"""Environment for the system programs the app starts (ssh, sftp, restic, diskutil, secret-tool)."""

from __future__ import annotations

import os
import sys

# A packaged build (PyInstaller, also inside the AppImage) points these at its own bundled libraries.
# A system program started with them can load the wrong libssl or libz and fail, so they are put back.
_LIBRARY_VARS = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH")


def system_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the environment as it was before a packaged build changed it, plus ``extra``."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for name in _LIBRARY_VARS:
            original = env.pop(f"{name}_ORIG", None)  # PyInstaller keeps the user's value here
            if original:
                env[name] = original
            else:
                env.pop(name, None)
    if extra:
        env.update(extra)
    return env


def hidden_window() -> dict:
    """``subprocess`` keyword arguments that keep a console program from opening a window on Windows.

    Empty elsewhere, so a call written ``subprocess.run(..., **hidden_window())`` is the same call on Linux
    and macOS."""
    if sys.platform != "win32":
        return {}
    import subprocess

    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": info}
