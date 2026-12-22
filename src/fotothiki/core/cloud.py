"""Photos this computer shows from a preview because their original is on the storage only (#23, storage sync).

Such a photo keeps its library path although no file is there. Storage sync tells this module which paths it
shows from which preview (``set_shown``) and, once an original was brought for use, where that copy is
(``set_fetched``). Everything that reads a photo goes through ``decode.load_source`` (and the thumbnails through
``thumbnails.render_thumbnail``), which ask ``source_of``: the fetched original when there is one, else the
preview. A file that is really at the path always wins.

No Qt here. Any thread may ask; storage sync's own thread (the GUI thread) sets.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from . import fsutil

PREVIEW_INDEX = "previews.json"  # in ``previews_dir``: library path -> fingerprint of every photo shown from a preview
_lock = threading.Lock()
_root: Path | None = None
_shown: dict[Path, Path] = {}  # library path (absolute) -> preview file
_folders: set[Path] = set()  # every folder that holds such a photo, up to the library's top folder
_fetched: dict[Path, Path] = {}  # library path -> original brought from the storage for use


def shown_from_previews(previews_dir: Path | str) -> dict[str, str]:
    """Library path -> preview file, from the index the last sync wrote in ``previews_dir``. Reads that file only,
    so any thread may ask; a preview that is not there (any more) is left out."""
    folder = Path(previews_dir)
    try:
        index = json.loads((folder / PREVIEW_INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(index, dict):
        return {}
    shown = {}
    for path, content in index.items():
        if isinstance(path, str) and isinstance(content, str) and re.fullmatch(r"[0-9a-f]{64}", content):
            shown[path] = str(folder / content[:2] / f"{content}.png")
    return shown


def _key(path: Path | str) -> Path:
    return Path(os.path.abspath(path))


def set_shown(root: Path | str | None, shown: dict[str, str]) -> bool:
    """The library's top folder and {library path (relative, "/") -> preview file}; ``root`` None (or an empty
    dict) when nothing is shown from previews. True when something changed."""
    global _root, _shown, _folders
    top = _key(root) if root is not None else None
    new: dict[Path, Path] = {}
    folders: set[Path] = set()
    if top is not None:
        for rel, file in shown.items():
            parts = [p for p in str(rel).split("/") if p]
            if not parts or any(p in (".", "..") or p.startswith(".") for p in parts):
                continue  # never anything outside the library, never a hidden folder
            path = top.joinpath(*parts)
            new[path] = Path(file)
            for parent in path.parents:
                if parent == top or top not in parent.parents:
                    break
                folders.add(parent)
    with _lock:
        changed = new != _shown or top != _root
        _fetched_now = {p: f for p, f in _fetched.items() if p in new and new[p] == _shown.get(p)}
        _root, _shown, _folders = top, new, folders
        _fetched.clear()
        _fetched.update(_fetched_now)
    return changed


def root() -> Path | None:
    """The library's top folder the shown photos are under (None when nothing is shown from previews)."""
    with _lock:
        return _root


def set_fetched(path: Path | str, original: Path | str | None) -> None:
    """The original of a photo shown from its preview was brought to ``original`` (None: forget it)."""
    with _lock:
        if original is None:
            _fetched.pop(_key(path), None)
        else:
            _fetched[_key(path)] = Path(original)


def fetched_files() -> set[Path]:
    """Every brought original that is in use now (the cache never removes one of these)."""
    with _lock:
        return set(_fetched.values())


def is_cloud(path: Path | str) -> bool:
    """True for a photo shown from its preview: its original is not at its path on this computer."""
    key = _key(path)
    with _lock:
        if key not in _shown:
            return False
    return not os.path.lexists(key)


def preview_of(path: Path | str) -> Path | None:
    key = _key(path)
    with _lock:
        found = _shown.get(key)
    return found if found is not None and not os.path.lexists(key) else None


def fetched(path: Path | str) -> Path | None:
    """The original brought from the storage for this photo, while it is still there."""
    key = _key(path)
    with _lock:
        found = _fetched.get(key)
    return found if found is not None and found.is_file() else None


def source_of(path: Path | str) -> tuple[str, Path] | None:
    """For a photo that is not at its path: ("original", copy) when its original was brought, ("preview", file)
    when it is shown from a preview; None for any other path (read the path itself)."""
    key = _key(path)
    if os.path.lexists(key):
        return None
    copy = fetched(key)
    if copy is not None:
        return "original", copy
    preview = preview_of(key)
    return ("preview", preview) if preview is not None else None


def original_path(path: Path) -> Path:
    """The actual file for reading the original and its metadata. Never substitute a preview."""
    return (fetched(path) or path) if is_cloud(path) else path


def photos_in(folder: Path | str, recursive: bool = False) -> list[tuple[Path, Path]]:
    """(library path, preview file) of the photos shown from previews directly in ``folder`` (or below it)."""
    top = _key(folder)
    with _lock:
        items = list(_shown.items())
    found = []
    for path, preview in items:
        if path.parent == top or (recursive and top in path.parents):
            if not os.path.lexists(path):
                found.append((path, preview))
    return sorted(found)


def subfolders(folder: Path | str) -> list[Path]:
    """The folders directly in ``folder`` that hold photos shown from previews (they may not exist here)."""
    top = _key(folder)
    with _lock:
        return sorted(f for f in _folders if f.parent == top)


def only_here_as_previews(folder: Path | str) -> bool:
    """True for a folder that holds photos shown from previews and none whose original is on this computer: the
    folder lists mark it with a cloud. Stops at the first original it finds."""
    if not is_cloud_folder(folder):
        return False
    from .library import is_image

    for current, dirs, files in fsutil.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if any(is_image(Path(name)) for name in files if not name.startswith(".")):
            return False
    return True


KEEP_FIRST = "Keep it on this computer first, in Sync \u203a What this computer keeps, then try again."


def refusal(paths, verb: str, into: Path | str | None = None) -> tuple[str, str]:
    """(text, more) saying why photos or folders cannot be ``verb`` ("moved to the Trash", "moved", "renamed")
    here: a photo shown from its preview, or a folder that holds such photos, is not on this computer, and doing
    it to what is here (its settings files) would undo its edits on every device. ("", "") when nothing stands
    in the way. ``into``: the folder they would go into, refused when nothing of it is here."""
    items = [Path(p) for p in paths]
    photos = [p for p in items if is_cloud(p)]
    folders = [p for p in items if p not in photos and is_cloud_folder(p)]
    if photos:
        if len(photos) == 1:
            text = f"{photos[0].name} is on the storage only, so it cannot be {verb} here."
        else:
            text = f"{len(photos)} of these photos are on the storage only, so they cannot be {verb} here."
        return text, "Keep their folder on this computer first, in Sync \u203a What this computer keeps, then try again."
    if folders:
        return (f"\u201c{folders[0].name}\u201d holds photos that are on the storage only, so it cannot be {verb} "
                "here."), KEEP_FIRST
    if into is not None and is_cloud_folder(into) and not os.path.isdir(into):
        return f"\u201c{Path(into).name}\u201d is on the storage only, so nothing can be {verb} into it here.", KEEP_FIRST
    return "", ""


def is_cloud_folder(folder: Path | str) -> bool:
    """True for a folder that holds photos shown from previews (it may exist here too)."""
    with _lock:
        return _key(folder) in _folders


__all__ = [
    "fetched", "fetched_files", "is_cloud", "refusal", "is_cloud_folder", "only_here_as_previews", "original_path", "photos_in", "preview_of", "root", "set_fetched", "set_shown", "source_of",
    "subfolders",
]  # fmt: skip
