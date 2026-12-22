"""Paths that hold the app's own secrets or records, or the owner's keys: they are never part of a library and
never synced. No Qt in this module.

Two uses: a library folder that overlaps one of them is refused when it is chosen (``check_library_root``), and
the scan leaves them out even if a folder that contains them was chosen anyway (``inside``).
"""

from __future__ import annotations

import os
from pathlib import Path

from .paths import default_cache_dir, default_config_dir


def paths() -> list[str]:
    """Real paths of what must never be synced. Nothing is created."""
    config = os.environ.get("FOTOTHIKI_CONFIG_DIR")
    cache = os.environ.get("FOTOTHIKI_CACHE_DIR")
    home = Path.home()
    found = [
        Path(config) if config else default_config_dir(),
        Path(cache) if cache else default_cache_dir(),
        default_config_dir(),
        default_cache_dir(),
        home / ".ssh",
        home / ".gnupg",
    ]
    secrets_file = os.environ.get("FOTOTHIKI_SECRETS_FILE")
    if secrets_file:
        found.append(Path(secrets_file))
    out: list[str] = []
    for path in found:
        real = os.path.realpath(path)
        if os.path.normcase(real) not in (os.path.normcase(seen) for seen in out):  # no-op case fold on POSIX
            out.append(real)
    return out


def _within(inner: str, outer: str) -> bool:
    inner, outer = os.path.normcase(inner), os.path.normcase(outer)
    return inner == outer or inner.startswith(outer.rstrip(os.sep) + os.sep)


def overlap(root: Path | str) -> str | None:
    """The protected path that ``root`` is, lies inside or contains; None when there is none."""
    real = os.path.realpath(root)
    for path in paths():
        if _within(real, path) or _within(path, real):
            return path
    return None


def inside(root: Path | str) -> list[str]:
    """The protected paths below ``root``, spelled as ``root`` spells them (for the scan to skip)."""
    real = os.path.realpath(root)
    found = []
    for path in paths():
        if os.path.normcase(path) != os.path.normcase(real) and _within(path, real):
            found.append(os.path.abspath(os.path.join(root, os.path.relpath(path, real))))
    return found


def check_library_root(root: Path | str) -> None:
    """Raise ValueError (a plain sentence) when ``root`` may not be a library folder."""
    if overlap(root) is not None:
        raise ValueError(
            "That folder holds the app's own settings, its cache or your SSH keys, which must never be synced. "
            "Choose a folder just for your photos."
        )
