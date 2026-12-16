"""The names no sync ever copies. No Qt in this module.

One list for both syncs: the computer-to-computer Sync (``core/unison.py``) and the storage sync
(``core/storagesync``). Holding folders, this app's own unfinished files, and what operating systems leave lying
around in every folder.
"""

from __future__ import annotations

import fnmatch

from . import legacy

HELD_DIR = legacy.HELD_DIR
PART_SUFFIX = ".fotothiki-part"  # a file that is still being written; it gets its real name when it is whole
RENAME_SUFFIX = ".fotothiki-rename"

#: Patterns for one name (not a path), in the form ``fnmatch`` and Unison's ``ignore = Name`` both take.
NAMES = (
    ".DS_Store", "._*", HELD_DIR, ".Trash*", ".Trashes", "$RECYCLE.BIN", "System Volume Information",
    "*.sync-conflict*", "*" + PART_SUFFIX, "*" + RENAME_SUFFIX, ".fseventsd", ".Spotlight-V100", ".TemporaryItems",
    *legacy.OLD_IGNORE_NAMES,  # what an earlier version of the app called these: still never synced
    "*.lrimport-part",  # the card import's unfinished files, before it used PART_SUFFIX
)  # fmt: skip

#: More names the storage sync leaves alone. The computer-to-computer Sync keeps its list as it always was, so
#: that both computers of a pair agree on it whatever version each runs.
STORAGE_NAMES = (
    ".fotothiki-storage",  # the storage's own area, should a storage ever be a folder inside a library
    "Thumbs.db", "ehthumbs.db", "desktop.ini",  # Windows
    ".unison.*", "*.unison.tmp",  # the computer-to-computer Sync's own unfinished files
    "*.lrheld",
)  # fmt: skip


#: Files an operating system drops into any folder by itself. A folder that holds nothing else is empty as far
#: as its owner is concerned.
JUNK = (".DS_Store", "._*", "Thumbs.db", "ehthumbs.db", "desktop.ini")


def is_junk(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in JUNK)


def is_never_synced(name: str, *, storage: bool = False) -> bool:
    """True when a file or folder called ``name`` is never synced (``storage``: by the storage sync)."""
    patterns = NAMES + STORAGE_NAMES if storage else NAMES
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


__all__ = ["HELD_DIR", "JUNK", "NAMES", "PART_SUFFIX", "RENAME_SUFFIX", "STORAGE_NAMES", "is_junk", "is_never_synced"]
