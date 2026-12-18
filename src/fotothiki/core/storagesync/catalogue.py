"""Offline viewer catalogue. One private SQLite file, outside all photo and cache folders.

The only input is the library's immutable records. A refresh is one transaction, so
a lost connection, a gap in history or a stopped process leaves the previous view intact.
The catalogue never scans local files, registers a device or produces sync records.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from ..legacy import SIDECAR_DIR
from ..library import folder_sort_key, is_image
from . import layout, records as rec
from .viewer import ViewerReader


@dataclass(frozen=True)
class Album:
    path: str
    photos: int  # includes subfolders


@dataclass(frozen=True)
class Photo:
    path: str
    fingerprint: str
    size: int
    mtime: float | None
    conflict: bool
    settings_hash: str
    settings: bytes | None  # absent or too large to travel inline

    @property
    def edits(self) -> str | None:
        """None means wait for conflict resolution or retrieve the referenced sidecar."""
        if self.conflict or (self.settings_hash and self.settings is None):
            return None
        if not self.settings:
            return ""
        from ..thumbnails import edits_code

        return edits_code(self.settings)


def _inventory(reader: ViewerReader, indexes: bool) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    folder = layout.INDEX if indexes else layout.LOG
    for entry in reader.records(indexes=indexes):
        parts = entry.path.split("/")
        if len(parts) != 4 or "/".join(parts[:2]) != folder or not layout.is_device_id(parts[2]):
            continue
        number = layout.log_number(parts[3])
        if number:
            found.setdefault(parts[2], set()).add(number)
    return found


class Catalogue:
    """Open in the app's persistent files directory. Use one connection per thread."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(directory / "viewer-v1.sqlite")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS checkpoint (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), library TEXT, cursors TEXT, indexes TEXT
            );
            CREATE TABLE IF NOT EXISTS versions (
                path TEXT, id TEXT, kind TEXT, parent TEXT, content TEXT, size INTEGER,
                mtime REAL, settings TEXT, photo INTEGER, PRIMARY KEY(path, id)
            );
            CREATE INDEX IF NOT EXISTS by_parent ON versions(parent, path);
            CREATE INDEX IF NOT EXISTS albums ON versions(parent, path) WHERE photo=1;
            CREATE INDEX IF NOT EXISTS folders ON versions(path) WHERE kind='folder';
        """)

    def close(self) -> None:
        self._db.close()

    @property
    def library_id(self) -> str | None:
        row = self._db.execute("SELECT library FROM checkpoint").fetchone()
        return row[0] if row else None

    def _apply(self, record: rec.Record) -> None:
        # Keep concurrent versions. A tombstone supersedes only the records named in prev.
        path = record.path
        self._db.executemany("DELETE FROM versions WHERE path=? AND id=?",
                             ((path, earlier) for earlier in record.prev))
        photo = record.kind == rec.FILE and is_image(Path(path)) and not any(
            part.startswith(".") for part in path.split("/")
        )
        self._db.execute("INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?)", (
            path, record.id, record.kind, path.rpartition("/")[0], record.hash,
            record.size, record.mtime, record.inline, photo,
        ))

    def refresh(self, reader: ViewerReader) -> None:
        """Read only new history. Never commit a partial record file or a different library."""
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT library, cursors, indexes FROM checkpoint").fetchone()
            if row and row[0] != reader.library_id:
                raise layout.LayoutError("The catalogue belongs to a different library.")
            cursors = json.loads(row[1]) if row else {}
            indexes = json.loads(row[2]) if row else {}
            logs = _inventory(reader, False)
            required = dict(cursors)
            for device, numbers in logs.items():
                required[device] = max(required.get(device, 0), max(numbers))
            indexes_there = _inventory(reader, True)
            for device, numbers in indexes_there.items():
                number = max(numbers)
                if number <= indexes.get(device, 0):
                    continue
                items = rec.iter_decode(reader.read(layout.index_file(device, number)))
                header = next(items)
                if header.kind != rec.INDEX or header.device != device:
                    raise rec.BadRecords("Unexpected viewer index header.")
                for other, count in header.seen.items():
                    required[other] = max(required.get(other, 0), count)
                # Compaction may have removed logs. Never replace a newer catalogue
                # with an index that would lose a device's changes.
                # A writer may have compacted its own logs without seeing a different
                # writer's latest log. Allow a rebuild only if that tail can be replayed.
                use = not rec.covers(cursors, header.seen) and all(
                    count <= header.seen.get(other, 0) or
                    sum(header.seen.get(other, 0) < n <= count for n in logs.get(other, ()))
                    == count - header.seen.get(other, 0)
                    for other, count in required.items()
                )
                if use:
                    self._db.execute("DELETE FROM versions")
                for record in items:
                    writer, sequence, _ = rec.parse_id(record.id)
                    if sequence > header.seen.get(writer, 0):
                        raise rec.BadRecords("An index contains a version outside its history.")
                    if use:
                        self._apply(record)
                if use:
                    cursors = dict(header.seen)
                indexes[device] = number
            self._replay(reader, logs, cursors)
            if not rec.covers(cursors, required):
                raise rec.BadRecords("Incomplete storage history. Try refreshing again.")
            self._db.execute("INSERT OR REPLACE INTO checkpoint VALUES (1,?,?,?)",
                             (reader.library_id, json.dumps(cursors), json.dumps(indexes)))

    def _replay(self, reader, logs, cursors):
        waiting = {}
        while True:
            advanced = False
            for device, numbers in logs.items():
                number = cursors.get(device, 0) + 1
                while number in numbers:
                    if device not in waiting:
                        path = layout.log_file(device, number)
                        waiting[device] = rec.decode(b"".join(reader.read(path)))
                    header, changes = waiting[device]
                    if header.kind != rec.LOG or header.device != device or header.number != number:
                        raise rec.BadRecords("Unexpected viewer log header.")
                    if not rec.ready(header, cursors):
                        break
                    for change in changes:
                        self._apply(change)
                    del waiting[device]
                    cursors[device] = number
                    advanced = True
                    number += 1
            if not advanced:
                return

    def albums(self, parent: str = "", *, by_date: bool = False) -> list[Album]:
        """Direct children with recursive photo counts, including explicit empty folders."""
        counts = Counter()
        newest = {}
        prefix = parent + "/" if parent else ""
        # Group in SQLite. A visit to the root should not materialise 56,000 paths.
        for path, count, date in self._db.execute(
            "SELECT parent, count(DISTINCT path), max(mtime) FROM versions WHERE photo=1 GROUP BY parent"
        ):
            if path != parent and path.startswith(prefix):
                child = prefix + path[len(prefix):].split("/", 1)[0]
                counts[child] += count
                if date is not None:
                    newest[child] = max(date, newest.get(child, date))
        for (path,) in self._db.execute("SELECT DISTINCT path FROM versions WHERE kind='folder'"):
            if path != parent and path.startswith(prefix) and not any(p.startswith(".") for p in path.split("/")):
                counts[prefix + path[len(prefix):].split("/", 1)[0]] += 0
        paths = sorted(counts, key=lambda p: folder_sort_key(p[len(prefix):]))
        if by_date:
            paths.sort(key=lambda p: (p not in newest, -newest.get(p, 0)))
        return [Album(path, counts[path]) for path in paths]

    @property
    def revision(self) -> tuple[int, int]:
        """Invalidate derived lists after writes on this catalogue connection."""
        return self._db.total_changes, self._db.execute("PRAGMA data_version").fetchone()[0]

    def subtree(self, folder: str = "") -> Iterator[Photo]:
        """One album at a time for offline downloads, including photos at the root."""
        prefix = folder + "/" if folder else ""
        for (parent,) in self._db.execute("SELECT DISTINCT parent FROM versions WHERE photo=1 ORDER BY parent"):
            if parent == folder or parent.startswith(prefix):
                yield from self.photos(parent)

    def photos(self, folder: str, *, by_date: bool = False) -> list[Photo]:
        """Show one entry per photo even in a conflict. Never silently pick a conflicting original."""
        rows = self._db.execute(
            "SELECT path, kind, content, size, mtime FROM versions WHERE parent=? ORDER BY path, id", (folder,)
        )
        result = []
        for path, group in groupby(rows, key=lambda row: row[0]):
            if not is_image(Path(path)) or any(part.startswith(".") for part in path.split("/")):
                continue
            versions = list(group)
            files = [row for row in versions if row[1] == rec.FILE]
            if not files:
                continue
            conflict = len({row[1:4] for row in versions}) > 1
            _, _, content, size, mtime = files[0]
            sidecar = "/".join(filter(None, (folder, SIDECAR_DIR, Path(path).name + ".json")))
            edits = self._db.execute(
                "SELECT kind, content, settings FROM versions WHERE path=? ORDER BY settings IS NULL", (sidecar,)
            ).fetchall()
            settings_hash, data = "", None
            if len({row[:2] for row in edits}) > 1:
                conflict = True
            elif edits and edits[0][0] == rec.FILE:
                _, settings_hash, data = edits[0]
            result.append(Photo(path, "" if conflict else content, size, mtime, conflict, settings_hash,
                                data.encode() if data is not None else None))
        result.sort(key=lambda photo: photo.path.casefold())
        if by_date:
            result.sort(key=lambda photo: (photo.mtime is None, -(photo.mtime or 0)))
        return result

    def import_inventory(self):
        """Include non-images, conflicts and tombstones when reserving new names."""
        yield from self._db.execute("SELECT path, kind, content FROM versions")

    def history(self, path: str) -> tuple[dict[str, int], tuple[str, ...]]:
        """Causal dependencies and live predecessors, including a previous tombstone."""
        cursors, = self._db.execute("SELECT cursors FROM checkpoint").fetchone()
        ids = self._db.execute("SELECT id FROM versions WHERE path=? ORDER BY id", (path,))
        return json.loads(cursors), tuple(row[0] for row in ids)
