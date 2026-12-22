"""Filesystem listing: which folders and photos exist. No Qt in this module."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from . import fsutil

RAW_EXTENSIONS = frozenset(
    {".arw", ".cr2", ".cr3", ".nef", ".dng", ".raf", ".orf", ".rw2", ".pef", ".srw"}
)
RASTER_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"})
IMAGE_EXTENSIONS = RAW_EXTENSIONS | RASTER_EXTENSIONS

# macOS bundles that look like folders but are not meant to be browsed.
_PACKAGE_SUFFIXES = (".photoslibrary", ".lrlibrary", ".app", ".lrdata")


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def is_raw(path: Path) -> bool:
    return path.suffix.lower() in RAW_EXTENSIONS


def _browsable_dir(entry: os.DirEntry, *, follow_symlinks: bool = True) -> bool:
    name = entry.name
    if name.startswith(".") or name.lower().endswith(_PACKAGE_SUFFIXES):
        return False
    try:
        if not entry.is_dir(follow_symlinks=follow_symlinks):
            return False
        # A junction is a folder to ``is_dir`` even when links are not followed; it is a link all the same.
        return follow_symlinks or not fsutil.WINDOWS or not fsutil.is_link_entry(entry)
    except OSError:
        return False


_DAY_PREFIX = re.compile(r"^(\d{2})-(\d{2})-(\d{4})(?!\d)")


def folder_sort_key(name: str) -> str:
    """Sort key for a folder name: case-insensitive, and a leading ``dd-mm-YYYY`` counts as ``YYYY-mm-dd``.

    The card import names day folders ``03-12-2026 Harbour walk``; read as plain text they would sort by
    day of the month, so the date is turned around for the sort only. Other names sort as they always did.
    """
    match = _DAY_PREFIX.match(name)
    if match:
        day, month, year = match.groups()
        if 1 <= int(month) <= 12 and 1 <= int(day) <= 31:
            name = f"{year}-{month}-{day}{name[match.end():]}"
    return name.lower()


def list_subfolders(folder: Path, *, follow_symlinks: bool = True,
                    cancelled: Callable[[], bool] | None = None) -> list[Path]:
    """Direct child folders, hidden ones excluded, sorted case-insensitively (day folders by their date).
    Folders whose photos are all on the storage only (shown from previews) are listed although they may not
    exist here."""
    from . import cloud

    try:
        with os.scandir(folder) as it:
            dirs = []
            for entry in it:
                if cancelled is not None and cancelled():
                    return []
                if _browsable_dir(entry, follow_symlinks=follow_symlinks):
                    dirs.append(Path(entry.path))
    except OSError:
        dirs = []
    seen = {d.name for d in dirs}
    dirs += [d for d in cloud.subfolders(folder) if d.name not in seen and (follow_symlinks or not fsutil.is_link(d))]
    return sorted(dirs, key=lambda p: folder_sort_key(p.name))


def has_subfolders(folder: Path) -> bool:
    from . import cloud

    if cloud.subfolders(folder):
        return True
    try:
        with os.scandir(folder) as it:
            return any(_browsable_dir(e) for e in it)
    except OSError:
        return False


@dataclass(frozen=True)
class PhotoInfo:
    path: Path
    stem: str
    format: str  # upper-case extension without the dot; JPEG is shown as JPG
    mtime_ns: int
    size: int

    @property
    def name(self) -> str:
        return self.path.name


def format_label(path: Path) -> str:
    ext = path.suffix.lstrip(".").upper()
    return "JPG" if ext == "JPEG" else ext


def scan_photos(folder: Path, recursive: bool = False, *, follow_file_symlinks: bool = True,
                cancelled: Callable[[], bool] | None = None) -> list[PhotoInfo]:
    """Photos sorted by name. Recursive walks never descend into directory symlinks."""
    found: list[PhotoInfo] = []
    stack = [Path(folder)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if cancelled is not None and cancelled():
                        return []
                    if entry.name.startswith("."):
                        continue
                    path = Path(entry.path)
                    try:
                        if recursive and _browsable_dir(entry, follow_symlinks=False):
                            stack.append(path)
                        elif is_image(path) and entry.is_file(follow_symlinks=follow_file_symlinks):
                            st = entry.stat(follow_symlinks=follow_file_symlinks)
                            found.append(PhotoInfo(path, path.stem, format_label(path),
                                                   st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        except OSError:
            continue
    from . import cloud

    for path, preview in cloud.photos_in(folder, recursive):  # on the storage only: shown from previews
        if cancelled is not None and cancelled():
            return []
        try:
            st = os.stat(preview)
        except OSError:
            continue
        found.append(PhotoInfo(path, path.stem, format_label(path), st.st_mtime_ns, 0))
    return sort_photos(found, "name", False)


def filter_photos(photos: list[PhotoInfo], text: str) -> list[PhotoInfo]:
    """Photos whose file name contains ``text``, ignoring case. Blank text keeps everything."""
    needle = text.strip().lower()
    if not needle:
        return list(photos)
    return [p for p in photos if needle in p.name.lower()]


def _name_key(p: PhotoInfo) -> tuple[str, str]:
    return (p.name.lower(), str(p.path))


def sort_photos(photos: list[PhotoInfo], key: str, descending: bool = False) -> list[PhotoInfo]:
    """Sort by ``"name"``, ``"date"`` (mtime) or ``"type"`` (format); ties fall back to the name (ascending)."""
    if key == "name":
        return sorted(photos, key=_name_key, reverse=descending)
    if key not in ("date", "type"):
        raise ValueError(f"unknown sort key {key!r}")
    by_name = sorted(photos, key=_name_key)  # stable base order for ties
    primary = (lambda p: p.mtime_ns) if key == "date" else (lambda p: p.format)
    return sorted(by_name, key=primary, reverse=descending)
