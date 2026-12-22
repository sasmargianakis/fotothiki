"""Where the app keeps its derived data. No Qt in this module."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import legacy


def cache_dir() -> Path:
    """Cache root: ``$FOTOTHIKI_CACHE_DIR``, else the platform's user cache folder. Created on demand."""
    override = os.environ.get("FOTOTHIKI_CACHE_DIR")
    if override:
        path = Path(override)
    else:
        path = default_cache_dir()
        legacy.migrate_cache_folder(path)  # a cache made as "lrlight" becomes this one, once
    path.mkdir(parents=True, exist_ok=True)
    return path


def _windows_base(variable: str, *fallback: str) -> Path:
    value = os.environ.get(variable)
    return Path(value) if value else Path.home().joinpath(*fallback)


def default_cache_dir() -> Path:
    """The platform's cache folder for this app (nothing is created)."""
    if sys.platform == "win32":
        path = _windows_base("LOCALAPPDATA", "AppData", "Local") / "Fotothiki" / "Cache"
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Caches" / "fotothiki"
    else:
        base = os.environ.get("XDG_CACHE_HOME")
        path = (Path(base) if base else Path.home() / ".cache") / "fotothiki"
    return path


def config_dir() -> Path:
    """User settings root: ``$FOTOTHIKI_CONFIG_DIR``, else the platform's user config folder. Created on demand."""
    override = os.environ.get("FOTOTHIKI_CONFIG_DIR")
    if override:
        path = Path(override)
    else:
        path = default_config_dir()
        legacy.migrate_config_folder(path)  # settings made as "lrlight" become this folder, once
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_config_dir() -> Path:
    """The platform's settings folder for this app (nothing is created)."""
    if sys.platform == "win32":
        path = _windows_base("APPDATA", "AppData", "Roaming") / "Fotothiki"
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "fotothiki"
    else:
        base = os.environ.get("XDG_CONFIG_HOME")
        path = (Path(base) if base else Path.home() / ".config") / "fotothiki"
    return path


def settings_ini() -> Path:
    """The Qt settings file used on Windows (an ini file instead of the registry)."""
    return config_dir() / "settings.ini"
