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
