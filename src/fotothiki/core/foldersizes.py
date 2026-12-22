"""Total size of every folder under a root, and how it is shown and kept. No Qt in this module.

One pass over a root (``count_tree``) gives the recursive total of every folder under it. Everything is counted
like Finder does: hidden files and ``.fotothiki`` sidecar folders included. Symbolic links are never followed and
not counted, a folder that cannot be read counts as empty, and a ``stop`` flag is checked per folder so a pass
can be cancelled quickly.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from . import fsutil

_UNITS = ("KB", "MB", "GB", "TB")


def count_tree(root: Path | str, stop: threading.Event | None = None) -> dict[str, int] | None:
    """``{folder path: total bytes}`` for ``root`` and every folder below it, or None if ``stop`` was set."""
    root = str(root)
    own: dict[str, int] = {}
    parent: dict[str, str | None] = {root: None}
    order: list[str] = []
    todo = [root]
    while todo:
        if stop is not None and stop.is_set():
            return None
        folder = todo.pop()
        order.append(folder)
        total = 0
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if fsutil.is_link_entry(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            parent[entry.path] = folder
                            todo.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            pass
        own[folder] = total
    for folder in reversed(order):  # children come after their parent in ``order``, so this adds them upward
        up = parent[folder]
        if up is not None:
            own[up] += own[folder]
    return own


def format_size(n: int) -> str:
    """Decimal units like Finder: ``"543 GB"``, ``"6.4 GB"``, ``"42 MB"``, ``"0 KB"``."""
    value = max(0, int(n)) / 1000
    unit = 0
    while True:
        shown = round(value, 1) if value < 10 else round(value)
        if shown < 1000 or unit == len(_UNITS) - 1:
            break
        value /= 1000
        unit += 1
    text = f"{shown:.1f}" if shown < 10 else f"{int(shown)}"
    if text.endswith(".0"):
        text = text[:-2]
    return f"{text} {_UNITS[unit]}"


def load_sizes(path: Path) -> dict[str, int]:
    """The saved sizes; an empty dict when the file is missing or damaged."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        sizes = data["sizes"]
        return {str(k): int(v) for k, v in sizes.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_sizes(path: Path, sizes: dict[str, int]) -> None:
    """Write the sizes atomically (temporary file, then replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "sizes": sizes}), encoding="utf-8", newline="\n")
    fsutil.replace(tmp, path)


def is_under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
