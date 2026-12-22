"""Which photos have which tags: this computer's own record. No Qt in this module.

One SQLite file in the cache folder (``tags.sqlite``) next to the faces'. It can be thrown away: the tags are
in the photos' sidecars (``sidecar.load_tags``) and :func:`refresh` reads them back. The record knows every
sidecar it has seen by the sidecar's date and size, so a refresh reads only the ones that changed.

Every method may be called from any thread.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from . import legacy, sidecar, tagnames
from . import fsutil

SCHEMA = 1

_CREATE = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sidecars (
    path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL REFERENCES sidecars (path) ON DELETE CASCADE ON UPDATE CASCADE,
    key TEXT NOT NULL, name TEXT NOT NULL, pos INTEGER NOT NULL, UNIQUE (path, key));
CREATE INDEX IF NOT EXISTS tags_key ON tags (key);
"""

Stamp = tuple[int, int]  # a sidecar's (date in ns, size)
_CHUNK = 400


def sidecar_stamp(photo: Path) -> Stamp | None:
    """The date and size of the photo's sidecar; None when it has none."""
    try:
        st = os.stat(sidecar.read_path(photo))
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


class TagIndex:
    def __init__(self, file: Path):
        self._file = Path(file)
        self._lock = threading.RLock()
        self._version = 0
        self._summary: list[tuple[str, int]] | None = None
        self._db = self._open()

    def _open(self) -> sqlite3.Connection:
        for attempt in (0, 1):
            db = None
            try:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(str(self._file), check_same_thread=False)
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(_CREATE)
                row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
                if row is None:
                    db.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
                    db.commit()
                elif row[0] != str(SCHEMA):
                    raise sqlite3.DatabaseError("another version's record")
                return db
            except sqlite3.DatabaseError:
                if db is not None:
                    db.close()
                if attempt:
                    raise
                for suffix in ("", "-wal", "-shm"):  # a record that cannot be read is made anew
                    try:
                        fsutil.remove_file(str(self._file) + suffix)
                    except FileNotFoundError:
                        pass
        raise AssertionError("unreachable")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _changed(self) -> None:
        self._version += 1
        self._summary = None

    @property
    def version(self) -> int:
        """Goes up whenever a tag, a count or which photos have them changes."""
        return self._version

    # ---- one photo ---------------------------------------------------------------------------
    def _put(self, path: str, names: list[str], stamp: Stamp) -> None:
        self._db.execute("DELETE FROM sidecars WHERE path = ?", (path,))
        self._db.execute("INSERT INTO sidecars (path, mtime_ns, size) VALUES (?, ?, ?)", (path, *stamp))
        self._db.executemany("INSERT INTO tags (path, key, name, pos) VALUES (?, ?, ?, ?)",
                             [(path, n.casefold(), n, i) for i, n in enumerate(names)])

    def _names(self, path: str) -> list[str]:
        return [n for (n,) in self._db.execute("SELECT name FROM tags WHERE path = ? ORDER BY pos", (path,))]

    def set_tags(self, photo: Path, names: Iterable[str], stamp: Stamp | None = None) -> bool:
        """Record the tags of ``photo`` (replacing what was there), as its sidecar now holds them. ``stamp``
        is the sidecar's date and size after it was written (looked up when not given). True when something
        changed."""
        path = str(photo)
        names = tagnames.unique(names)
        if stamp is None:
            stamp = sidecar_stamp(Path(photo))
        with self._lock:
            row = self._db.execute("SELECT mtime_ns, size FROM sidecars WHERE path = ?", (path,)).fetchone()
            if row is not None and tuple(row) == stamp and self._names(path) == names:
                return False
            if stamp is None:  # no sidecar: nothing to know about this photo
                if row is None:
                    return False
                self._db.execute("DELETE FROM sidecars WHERE path = ?", (path,))
            else:
                before = self._names(path)
                self._put(path, names, stamp)
                if before == names:  # only the sidecar's date moved
                    self._db.commit()
                    return False
            self._db.commit()
            self._changed()
        return True

    def tags(self, photo: Path) -> list[str]:
        """The tags of ``photo`` in the order they were added."""
        with self._lock:
            return self._names(str(photo))

    def tags_of(self, paths: Iterable[Path]) -> dict[Path, list[str]]:
        """``tags`` for several photos at once (photos without tags are not in the answer)."""
        paths = [str(p) for p in paths]
        found: dict[str, list[str]] = {}
        with self._lock:
            for i in range(0, len(paths), _CHUNK):
                part = paths[i:i + _CHUNK]
                marks = ",".join("?" * len(part))
                for path, name in self._db.execute(
                        f"SELECT path, name FROM tags WHERE path IN ({marks}) ORDER BY path, pos", part):
                    found.setdefault(path, []).append(name)
        return {Path(p): names for p, names in found.items()}

    # ---- the tags ----------------------------------------------------------------------------
    def summary(self) -> list[tuple[str, int]]:
        """(name, photos) for every tag, with one spelling each: the most used, the first seen among equals."""
        with self._lock:
            if self._summary is not None:
                return list(self._summary)
            best: dict[str, tuple[int, int, str]] = {}  # key -> (uses of the spelling, -first id, name)
            total: dict[str, int] = {}
            for k, name, uses, first in self._db.execute(
                    "SELECT key, name, COUNT(*), MIN(id) FROM tags GROUP BY key, name"):
                total[k] = total.get(k, 0) + uses
                candidate = (uses, -first, name)
                if k not in best or candidate > best[k]:
                    best[k] = candidate
            self._summary = [(best[k][2], total[k]) for k in best]
            return list(self._summary)

    def count(self, key: str) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM tags WHERE key = ?", (key.casefold(),)).fetchone()[0])

    def photos(self, keys: Iterable[str]) -> list[Path]:
        """The photos that have all of the tags with these keys."""
        keys = list(dict.fromkeys(k.casefold() for k in keys))
        if not keys:
            return []
        marks = ",".join("?" * len(keys))
        with self._lock:
            rows = self._db.execute(
                f"SELECT path FROM tags WHERE key IN ({marks}) GROUP BY path HAVING COUNT(*) = ?",
                (*keys, len(keys))).fetchall()
        return [Path(p) for (p,) in rows]

    # ---- files that moved or went ------------------------------------------------------------
    def relink(self, pairs: Iterable[tuple[Path, Path]]) -> bool:
        """Photos were moved or renamed by the app: (where it was, where it is now). True when a record moved."""
        moved = False
        with self._lock:
            for old, new in pairs:
                if str(old) == str(new):
                    continue
                if self._db.execute("SELECT 1 FROM sidecars WHERE path = ?", (str(old),)).fetchone() is None:
                    continue
                self._db.execute("DELETE FROM sidecars WHERE path = ?", (str(new),))
                self._db.execute("UPDATE sidecars SET path = ? WHERE path = ?", (str(new), str(old)))
                moved = True
            self._db.commit()
            if moved:
                self._changed()
        return moved

    def relink_folder(self, old: Path, new: Path) -> bool:
        """A folder was renamed or moved: every photo below it follows."""
        prefix = str(old).rstrip(os.sep) + os.sep
        with self._lock:
            rows = self._db.execute("SELECT path FROM sidecars WHERE substr(path, 1, ?) = ?",
                                    (len(prefix), prefix)).fetchall()
        return self.relink([(Path(p), Path(new) / p[len(prefix):]) for (p,) in rows])

    def forget(self, paths: Iterable[Path]) -> bool:
        with self._lock:
            before = self._db.total_changes
            self._db.executemany("DELETE FROM sidecars WHERE path = ?", [(str(p),) for p in paths])
            self._db.commit()
            changed = self._db.total_changes != before
            if changed:
                self._changed()
        return changed

    # ---- reading back what the sidecars hold -------------------------------------------------
    def stamps(self) -> dict[str, Stamp]:
        """photo path -> the sidecar date and size the record was last brought in step with."""
        with self._lock:
            return {p: (m, s) for p, m, s in self._db.execute("SELECT path, mtime_ns, size FROM sidecars")}

    def apply_scan(self, expected: dict[str, Stamp], updates: list[tuple[str, Stamp, list[str]]],
                   drops: list[str]) -> bool:
        """What a refresh found: new records and records to drop. A photo whose record changed since
        ``expected`` was taken (the app wrote its tags meanwhile) is left as it is."""
        changed = False
        with self._lock:
            def current(path: str) -> Stamp | None:
                row = self._db.execute("SELECT mtime_ns, size FROM sidecars WHERE path = ?", (path,)).fetchone()
                return None if row is None else (row[0], row[1])

            for path, stamp, names in updates:
                if current(path) != expected.get(path):
                    continue
                before = self._names(path)
                self._put(path, names, stamp)
                changed = changed or before != names
            for path in drops:
                if current(path) != expected.get(path):
                    continue
                if self._names(path):
                    changed = True
                self._db.execute("DELETE FROM sidecars WHERE path = ?", (path,))
            self._db.commit()
            if changed:
                self._changed()
        return changed


def _sidecar_names(path: str) -> list[str]:
    """The tags a sidecar file holds, cleaned; [] when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    return tagnames.unique(sidecar.tags_of(data)) if isinstance(data, dict) else []


def refresh(index: TagIndex, roots: Iterable[Path], cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Bring ``index`` in step with the sidecars below ``roots`` (which must be available): read the ones that
    are new or whose date or size changed, drop the records of sidecars that are gone and of photos whose
    folder is gone. Nothing is read that did not change and no photo is opened. Records below other roots
    (a drive that is away) are left alone. True when the record changed."""
    known = index.stamps()
    seen: set[str] = set()  # photos whose sidecar was found
    walked: set[str] = set()  # folders that were listed
    updates: list[tuple[str, Stamp, list[str]]] = []
    prefixes: list[str] = []

    for root in roots:
        root = str(Path(root))
        stack = [root]
        listed_root = False
        while stack:
            if cancelled():
                return False
            folder = stack.pop()
            try:
                with os.scandir(folder) as entries:
                    listing = list(entries)
            except OSError:
                continue
            if folder == root:
                listed_root = True
            walked.add(folder)
            names: set[str] = set()
            side = None
            old_side = None
            for entry in listing:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if entry.name == sidecar.SIDECAR_DIR:
                        side = entry.path
                    elif entry.name == legacy.OLD_SIDECAR_DIR:
                        old_side = entry.path
                    elif not entry.name.startswith("."):
                        stack.append(entry.path)
                else:
                    names.add(entry.name)
            if old_side is not None:  # an old ".lrlight" folder: convert it, then read what is there now
                legacy.migrate_folder(folder, force=True)
                fresh = os.path.join(folder, sidecar.SIDECAR_DIR)
                side = fresh if os.path.isdir(fresh) else (side or old_side)
            if side is None:
                continue
            try:
                with os.scandir(side) as entries:
                    jsons = [e for e in entries if e.name.endswith(".json")]
            except OSError:
                continue
            for entry in jsons:
                photo = entry.name[:-5]
                if photo not in names:
                    continue  # a sidecar without its photo: nothing is known about it
                path = os.path.join(folder, photo)
                try:
                    st = entry.stat()
                except OSError:
                    continue
                stamp = (st.st_mtime_ns, st.st_size)
                seen.add(path)
                if known.get(path) != stamp:
                    updates.append((path, stamp, _sidecar_names(entry.path)))
        if listed_root:
            prefixes.append(root.rstrip(os.sep) + os.sep)

    drops: list[str] = []
    folder_exists: dict[str, bool] = {}
    for path in known:
        if path in seen or not any(path.startswith(p) for p in prefixes):
            continue
        parent = os.path.dirname(path)
        if parent in walked:
            drops.append(path)  # its folder was listed and the sidecar was not there
        else:
            if parent not in folder_exists:
                folder_exists[parent] = os.path.isdir(parent)
            if not folder_exists[parent]:
                drops.append(path)
    if cancelled():
        return False
    return index.apply_scan(known, updates, drops)
