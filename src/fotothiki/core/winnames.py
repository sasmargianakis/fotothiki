"""Names Windows cannot hold as they are. No Qt in this module, and pure: it looks at text only.

A storage path (``a/b/c.jpg``, ``/`` between parts) that another computer made may carry a name Windows would
refuse or quietly change: a device name (``aux``, ``NUL.txt``), a character it never allows, a name that ends in
a dot or a space (Windows drops those). Such a file is left on the storage and never renamed behind the owner's
back (``docs/design/storage-sync.md``, section 5).

The functions work on every platform; whether to use them is for the caller to decide (``sys.platform``).
"""

from __future__ import annotations

import functools
import sys
import unicodedata
from collections.abc import Iterable

# Never allowed in a Windows name. The backslash is a name character on Linux and macOS but a separator here.
_BAD_CHARS = frozenset('<>:"|?*\\')
_DEVICES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{base}{n}" for base in ("COM", "LPT") for n in "123456789\u00b9\u00b2\u00b3"]
)  # (the superscript digits too: Windows reserves those as well)


@functools.lru_cache(maxsize=1)
def _holds_device_names() -> bool:
    """Windows only: whether this Windows keeps a file called ``aux.jpg`` as it is (Windows 11 does, older
    ones take it for the device). Found out once, by making one in a temporary folder."""
    import os
    import tempfile

    try:
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "aux.tmp"), "wb"):
                pass
            return "aux.tmp" in os.listdir(folder)
    except OSError:
        return False


def _device(part: str) -> bool:
    """A reserved device name, with or without an extension (``aux``, ``AUX.jpg``, ``nul .txt``), on a system
    that cannot hold one."""
    name = part.split(".", 1)[0].rstrip(" ").upper()
    if sys.platform == "win32" and _holds_device_names():
        return part.upper() == "NUL"  # the one name that is still the device there, when it has no extension
    return name in _DEVICES


def part_rewritten(part: str) -> str | None:
    """Why Windows would not keep this one name as it is (it drops a trailing dot or space, and takes a device
    name for the device), or None."""
    if part.endswith((".", " ")) and part not in (".", ".."):
        return f'the name "{part}" ends in a dot or a space, which Windows removes'
    if _device(part):
        return f'"{part}" is a name Windows keeps for a device'
    return None


def part_reason(part: str) -> str | None:
    """Why Windows cannot hold this one name as it is, in a plain sentence, or None."""
    for char in part:
        if char in _BAD_CHARS:
            shown = "a backslash" if char == "\\" else f"the character {char}"
            return f'the name "{part}" has {shown}, which Windows does not allow in a name'
        if ord(char) < 32:
            return f'the name "{part}" has a control character, which Windows does not allow in a name'
    return part_rewritten(part)


def unsafe_part(rel_path: str) -> tuple[str, str] | None:
    """The shortest leading piece of ``rel_path`` whose last name Windows cannot hold, and why; or None.

    ``"x./y.jpg"`` gives ``("x.", "...")``: everything inside that folder is out of reach too."""
    parts = rel_path.split("/")
    for number, part in enumerate(parts):
        reason = part_reason(part)
        if reason is not None:
            return "/".join(parts[: number + 1]), reason
    return None


def unsafe_reason(rel_path: str) -> str | None:
    """Why a storage path cannot be held by Windows as it is (any of its parts), or None when it can."""
    found = unsafe_part(rel_path)
    return found[1] if found else None


def fold(path: str) -> str:
    """``path`` with case and the accent form taken out: what a Windows file system takes for one name."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def case_pairs(paths: Iterable[str]) -> list[list[str]]:
    """Groups of paths that differ only by case (after NFC): each group sorted, the first is the one to keep.
    Paths that are alone are left out."""
    groups: dict[str, set[str]] = {}
    for path in paths:
        groups.setdefault(fold(path), set()).add(path)
    return [sorted(group) for _key, group in sorted(groups.items()) if len(group) > 1]


__all__ = ["case_pairs", "fold", "part_reason", "part_rewritten", "unsafe_part", "unsafe_reason"]
