"""What one device remembers between syncs (``docs/design/storage-sync.md``, section 4). No Qt in this module.

A small SQLite database, kept outside the library folder so that neither the computer-to-computer Sync nor a
backup can carry it to another device.

- ``base``: for every path, the version this device and the storage agreed on at the last sync, and how the
  file looked on disk then.
- ``remote``: the current version(s) of every path according to the records read so far. It follows the one
  rule of ``records.supersede``; the tests compare it with ``records.Versions``.
- ``cursors``: how far each device's record files have been read.
- ``disk`` and ``problems``: what the last walk over the library folder found.
- ``outbox``: changes this device made on the storage whose records are not written yet, each with what
  ``base`` becomes once its record is. ``base`` moves only together with a written record file, so a sync
  that is killed anywhere finds either both or neither.
- ``journal``: local steps that cannot be done in one go, so the next sync can finish them.
- ``questions``: what waits for the owner's answer.
- ``deleted``: photos the owner deleted with the app on a device that does not keep them (a phone that shows
  previews). There a file that is not here is normally just "not kept"; these are meant as deletions.

Everything goes through this class: the engine never writes SQL.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from . import records as rec
from .records import FILE, FOLDER, GONE, Header, Record
from .scan import Found, Problem, fold, stays_on_storage

SCHEMA = 2  # 2: the change time of a file (``disk_ctime_ns``, ``ctime_ns``) is kept next to its size and date
LOG_BATCH = 2000  # at most this many records in one record file

_TABLES = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE base (
    path TEXT PRIMARY KEY, fold TEXT NOT NULL, kind TEXT NOT NULL, entry TEXT NOT NULL,
    hash TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
    disk_size INTEGER NOT NULL DEFAULT 0, disk_mtime_ns INTEGER NOT NULL DEFAULT 0,
    racy INTEGER NOT NULL DEFAULT 0, local TEXT NOT NULL DEFAULT '', content BLOB,
    disk_ctime_ns INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX base_hash ON base (hash);
CREATE INDEX base_fold ON base (fold);
CREATE TABLE remote (
    path TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, hash TEXT NOT NULL, record TEXT NOT NULL,
    PRIMARY KEY (path, id)
);
CREATE INDEX remote_hash ON remote (hash);
CREATE TABLE cursors (device TEXT PRIMARY KEY, number INTEGER NOT NULL);
CREATE TABLE disk (
    path TEXT PRIMARY KEY, fold TEXT NOT NULL, is_dir INTEGER NOT NULL, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, hash TEXT, local TEXT NOT NULL, ctime_ns INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX disk_fold ON disk (fold);
CREATE INDEX disk_size ON disk (size);
CREATE TABLE problems (path TEXT PRIMARY KEY, code TEXT NOT NULL, is_dir INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS seen (
    path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, hash TEXT NOT NULL,
    ctime_ns INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS previews (hash TEXT PRIMARY KEY, known TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS thumbs (name TEXT PRIMARY KEY, known TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deleted (path TEXT PRIMARY KEY, walk INTEGER NOT NULL DEFAULT 0);
CREATE TABLE outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, record TEXT NOT NULL, base TEXT NOT NULL, content BLOB
);
CREATE TABLE journal (seq INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, path TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE questions (
    kind TEXT NOT NULL, path TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL, answer TEXT,
    PRIMARY KEY (kind, path)
);
"""


_SEEN = next(part for part in _TABLES.split(";") if "TABLE IF NOT EXISTS seen" in part)
_PREVIEWS = next(part for part in _TABLES.split(";") if "TABLE IF NOT EXISTS previews" in part)
_THUMBS = next(part for part in _TABLES.split(";") if "TABLE IF NOT EXISTS thumbs" in part)
_DELETED = next(part for part in _TABLES.split(";") if "TABLE IF NOT EXISTS deleted" in part)
PREVIEW_THERE, PREVIEW_BAD = "there", "bad"  # on the storage; could not be made from the original here
PREVIEW_UNUSED = "unused@"  # + the storage's time when this device first saw no photo use it


_ANY_DEVICE = "0" * 16  # stands in for the device id where a record is only checked


class StateError(Exception):
    """The device's database cannot be used (damaged, or written by a newer version of the app)."""


class Running(StateError):
    """Another sync of this device is running."""


@dataclass(frozen=True)
class Base:
    """The version of one path this device and the storage agreed on, and how the file looked on disk then."""

    path: str
    kind: str  # FILE or FOLDER
    entry: str  # the id of the record agreed on
    hash: str = ""
    size: int = 0
    disk_size: int = 0
    disk_mtime_ns: int = 0
    racy: bool = False  # looked at so soon after it changed that it is read again next time
    local: str = ""  # the path as this device's file system spells it, where that differs
    content: bytes | None = None  # a settings file's content
    disk_ctime_ns: int = 0  # the file's change time then (0: not known); see ``scan.same_change``

    def to_json(self) -> dict:
        data = {k: v for k, v in self.__dict__.items() if k != "content"}
        return data

    @classmethod
    def from_json(cls, data: dict, content: bytes | None = None) -> "Base":
        return cls(content=content, **data)


@dataclass(frozen=True)
class Disk:
    """One file or folder the last walk found. ``hash`` is None for a file that has not been read."""

    path: str
    is_dir: bool
    size: int
    mtime_ns: int
    hash: str | None
    local: str
    ctime_ns: int = 0


@dataclass(frozen=True)
class Question:
    kind: str
    path: str
    data: dict
    created: float
    answer: str | None = None


def _record_row(record: Record) -> tuple[str, str, str, str, str]:
    return record.path, record.id, record.kind, record.hash, json.dumps(record.to_json(), ensure_ascii=False)


class State:
    """The device's database. One connection, used from one thread."""

    def __init__(self, file: Path | str, *, wait: float = 5.0):
        self._file = str(file)
        self._db = sqlite3.connect(self._file, isolation_level=None, timeout=wait)
        self._depth = 0
        try:
            if self._file != ":memory:":
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.execute("PRAGMA synchronous = NORMAL")
            have = self._db.execute("SELECT name FROM sqlite_master WHERE name = 'meta'").fetchone()
            if not have:
                with self:
                    for statement in _TABLES.split(";"):
                        if statement.strip():
                            self._db.execute(statement)
                    self._db.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
            elif int(self.get("schema", "0")) > SCHEMA:
                self._db.close()
                raise StateError("This device's sync data was written by a newer version of the app.")
            else:
                self._db.execute(_SEEN)  # a database made before these tables existed
                self._db.execute(_PREVIEWS)
                self._db.execute(_THUMBS)
                self._db.execute(_DELETED)
                with self:
                    for table, column in (("base", "disk_ctime_ns"), ("disk", "ctime_ns"), ("seen", "ctime_ns")):
                        have = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
                        if column not in have:
                            self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
                    self._db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
        except sqlite3.DatabaseError as exc:
            self._db.close()
            raise StateError("This device's sync data cannot be read.") from exc

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def alone(self, *, wait: float = 0) -> Iterator[None]:
        """Hold this device's sync for the length of the block: ``Running`` when another sync of the same
        device holds it already (the app opened twice, or two of its parts at once).

        The hold is a lock on a small file next to the database, kept by the database library itself, so it
        works the same on every system and goes away by itself when the process dies.
        """
        if self._file == ":memory:":
            yield
            return
        lock = sqlite3.connect(self._file + ".lock", timeout=wait, isolation_level=None)
        try:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise Running("A sync is already running on this device.") from None
            yield
        finally:
            try:
                lock.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            lock.close()

    # -- one change, whole or not at all ----------------------------------------------------------

    def __enter__(self) -> "State":
        if self._depth == 0:
            self._db.execute("BEGIN IMMEDIATE")
        self._depth += 1
        return self

    def __exit__(self, kind, _value, _trace) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._db.execute("ROLLBACK" if kind is not None else "COMMIT")

    # -- small values -----------------------------------------------------------------------------

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, key: str, value: str | None) -> None:
        with self:
            if value is None:
                self._db.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                self._db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def forget(self) -> None:
        """Drop everything this device remembered (it joins again as a new device). Files are not touched."""
        with self:
            for table in (
                "base", "remote", "cursors", "disk", "seen", "problems", "outbox", "journal", "questions", "previews",
                "thumbs", "deleted",
            ):  # fmt: skip
                self._db.execute(f"DELETE FROM {table}")
            self._db.execute("DELETE FROM meta WHERE key != 'schema'")

    @property
    def device(self) -> str:
        return self.get("device") or ""

    @property
    def library(self) -> str:
        return self.get("library") or ""

    # -- records read from the storage ------------------------------------------------------------

    def cursors(self) -> dict[str, int]:
        return dict(self._db.execute("SELECT device, number FROM cursors"))

    def current(self, path: str) -> list[Record]:
        """The current versions of ``path`` according to the records read so far, in a fixed order."""
        rows = self._db.execute("SELECT record FROM remote WHERE path = ?", (path,)).fetchall()
        return sorted((Record.from_json(json.loads(row[0])) for row in rows), key=lambda r: rec.parse_id(r.id))

    def _supersede(self, record: Record) -> None:
        if self._db.execute("SELECT 1 FROM remote WHERE path = ? AND id = ?", (record.path, record.id)).fetchone():
            return
        for earlier in record.prev:
            self._db.execute("DELETE FROM remote WHERE path = ? AND id = ?", (record.path, earlier))
        self._db.execute("INSERT INTO remote VALUES (?, ?, ?, ?, ?)", _record_row(record))

    def apply(self, header: Header, records: Iterable[Record]) -> bool:
        """Take one record file in. False (and nothing changes) when it is not ready yet or was taken in
        before. The same rule as ``records.Versions.apply``."""
        cursors = self.cursors()
        if header.kind != rec.LOG:
            raise ValueError("apply takes a record file")
        if header.number <= cursors.get(header.device, 0) or not rec.ready(header, cursors):
            return False
        with self:
            for record in records:
                self._supersede(record)
            self._db.execute("INSERT OR REPLACE INTO cursors VALUES (?, ?)", (header.device, header.number))
        return True

    def remote_paths(self) -> Iterator[str]:
        for (path,) in self._db.execute("SELECT DISTINCT path FROM remote ORDER BY path"):
            yield path

    def remote_with_hash(self, content: str) -> list[Record]:
        rows = self._db.execute("SELECT record FROM remote WHERE hash = ? ORDER BY path, id", (content,)).fetchall()
        return [Record.from_json(json.loads(row[0])) for row in rows]

    def remote_records(self) -> Iterator[Record]:
        """Every current version according to the records read so far, by path (for an index file)."""
        rows = self._db.execute("SELECT record FROM remote ORDER BY path").fetchall()
        for (text,) in rows:
            yield Record.from_json(json.loads(text))

    def load_index(self, header: Header, records: Iterable[Record]) -> None:
        """Start from an index file instead of reading every record file from the first (#index). Only for a
        device that has read nothing yet: what it knows is then exactly what the index holds."""
        if header.kind != rec.INDEX:
            raise ValueError("load_index takes an index file")
        if self.cursors():
            raise ValueError("an index is loaded only by a device that has read nothing yet")
        with self:
            self._db.execute("DELETE FROM remote")
            for record in records:
                self._supersede(record)
            self._db.executemany("INSERT INTO cursors VALUES (?, ?)", sorted(header.seen.items()))

    def remote_files(self) -> Iterator[tuple[str, str]]:
        """``(path, fingerprint)`` of every current file version according to the records read so far."""
        yield from self._db.execute("SELECT path, hash FROM remote WHERE kind = ? ORDER BY path, id", (FILE,))

    # -- previews (#23) ---------------------------------------------------------------------------

    def previews_known(self) -> dict[str, str]:
        """Fingerprint -> ``PREVIEW_THERE`` or ``PREVIEW_BAD``, for the previews this device knows about."""
        return dict(self._db.execute("SELECT hash, known FROM previews"))

    def know_previews(self, fingerprints: Iterable[str], known: str) -> None:
        with self:
            self._db.executemany("INSERT OR REPLACE INTO previews VALUES (?, ?)", ((h, known) for h in fingerprints))

    def forget_previews(self, fingerprints: Iterable[str]) -> None:
        with self:
            self._db.executemany("DELETE FROM previews WHERE hash = ?", ((h,) for h in fingerprints))

    # -- thumbnails with edits (#4) ---------------------------------------------------------------
    # Named "<fingerprint>.<edits code>" ("<fingerprint>." without edits); known as the previews are.

    def thumbs_known(self) -> dict[str, str]:
        return dict(self._db.execute("SELECT name, known FROM thumbs"))

    def know_thumbs(self, names: Iterable[str], known: str) -> None:
        with self:
            self._db.executemany("INSERT OR REPLACE INTO thumbs VALUES (?, ?)", ((n, known) for n in names))

    def forget_thumbs(self, names: Iterable[str]) -> None:
        with self:
            self._db.executemany("DELETE FROM thumbs WHERE name = ?", ((n,) for n in names))

    def bases_with_hash(self, content: str) -> list[Base]:
        """The files this device and the storage agreed on that have that content."""
        rows = self._db.execute("SELECT path FROM base WHERE hash = ? AND kind = ? ORDER BY path", (content, FILE))
        return [base for (path,) in rows.fetchall() if (base := self.base(path)) is not None]

    # -- the last agreed versions -----------------------------------------------------------------

    def base(self, path: str) -> Base | None:
        row = self._db.execute(
            "SELECT path, kind, entry, hash, size, disk_size, disk_mtime_ns, racy, local, content, disk_ctime_ns"
            " FROM base WHERE path = ?",
            (path,),
        ).fetchone()
        return self._base_of(row) if row else None

    @staticmethod
    def _base_of(row) -> Base:
        return Base(row[0], row[1], row[2], row[3], row[4], row[5], row[6], bool(row[7]), row[8], row[9], row[10])

    def set_base(self, base: Base) -> None:
        with self:
            self._db.execute(
                "INSERT OR REPLACE INTO base (path, fold, kind, entry, hash, size, disk_size, disk_mtime_ns, racy,"
                " local, content, disk_ctime_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    base.path,
                    fold(base.path),
                    base.kind,
                    base.entry,
                    base.hash,
                    base.size,
                    base.disk_size,
                    base.disk_mtime_ns,
                    int(base.racy),
                    base.local,
                    base.content,
                    base.disk_ctime_ns,
                ),
            )

    def drop_base(self, path: str) -> None:
        with self:
            self._db.execute("DELETE FROM base WHERE path = ?", (path,))

    def base_count(self, kind: str = FILE) -> int:
        return self._db.execute("SELECT COUNT(*) FROM base WHERE kind = ?", (kind,)).fetchone()[0]

    def base_inside(self, folder: str) -> int:
        """How many paths this device knows inside ``folder``."""
        low, high = folder + "/", folder + "0"  # "0" is the character after "/"
        return self._db.execute("SELECT COUNT(*) FROM base WHERE path >= ? AND path < ?", (low, high)).fetchone()[0]

    def gone_from_disk(self, size: int) -> list[Base]:
        """Files of that size the last sync knew and the last walk did not find: where a moved file may have
        come from."""
        rows = self._db.execute(
            "SELECT b.path, b.kind, b.entry, b.hash, b.size, b.disk_size, b.disk_mtime_ns, b.racy, b.local, b.content,"
            " b.disk_ctime_ns"
            " FROM base b LEFT JOIN disk d ON d.path = b.path"
            " WHERE b.kind = 'file' AND b.size = ? AND d.path IS NULL ORDER BY b.path",
            (size,),
        ).fetchall()
        return [self._base_of(row) for row in rows]

    # -- photos the owner deleted on a device that does not keep them ------------------------------

    def note_owner_deleted(self, paths: Iterable[str]) -> None:
        """The owner is deleting these library files with the app (photo and settings file as one). Written
        before the files are moved away, so a sync never sees them missing without this. Each mark remembers
        how many looks at the library there had been, so a look that began earlier does not judge it."""
        with self:
            walk = int(self.get("walks", "0") or 0)
            self._db.executemany("INSERT OR REPLACE INTO deleted VALUES (?, ?)", ((path, walk) for path in paths))

    def owner_deleted(self, path: str) -> bool:
        return self._db.execute("SELECT 1 FROM deleted WHERE path = ?", (path,)).fetchone() is not None

    def owner_deletions(self) -> list[str]:
        """The marked paths the last look at the library can judge: marked before that look began."""
        walk = int(self.get("walks", "0") or 0)
        rows = self._db.execute("SELECT path FROM deleted WHERE walk < ? ORDER BY path", (walk,)).fetchall()
        return [row[0] for row in rows]

    def forget_owner_deleted(self, paths: Iterable[str]) -> None:
        with self:
            self._db.executemany("DELETE FROM deleted WHERE path = ?", ((path,) for path in paths))

    # -- the last walk ----------------------------------------------------------------------------

    def start_walk(self, now_ns: int = 0) -> int:
        """Begin a new look at the library. The fingerprints the last look took are put aside (``seen``), so
        that a file which is still exactly as it was need not be read again: comparing a large library with
        the storage reads every file once, also when it is interrupted or shown first and carried out later.
        Returns when the last look began (0: never), for the caller to judge those fingerprints by."""
        with self:
            before = int(self.get("walked_ns", "0") or 0)
            self.put("walks", str(int(self.get("walks", "0") or 0) + 1))
            self._db.execute("DELETE FROM seen")
            self._db.execute(
                "INSERT INTO seen (path, size, mtime_ns, hash, ctime_ns)"
                " SELECT path, size, mtime_ns, hash, ctime_ns FROM disk WHERE is_dir = 0 AND hash IS NOT NULL"
            )
            self._db.execute("DELETE FROM disk")
            self._db.execute("DELETE FROM problems")
            self.put("walked_ns", str(now_ns))
        return before

    def seen(self, path: str) -> tuple[int, int, str, int] | None:
        """(size, date, fingerprint, change time) of ``path`` at the look before this one, when it was
        fingerprinted then."""
        return self._db.execute("SELECT size, mtime_ns, hash, ctime_ns FROM seen WHERE path = ?", (path,)).fetchone()

    def remote_totals(self) -> tuple[int, int]:
        """(files, bytes) of the library on the storage, by the records read so far. A path with several
        current versions counts once, with its largest."""
        sizes: dict[str, int] = {}
        for path, record in self._db.execute("SELECT path, record FROM remote WHERE kind = 'file'"):
            try:
                size = int(json.loads(record).get("size") or 0)
            except (ValueError, TypeError, AttributeError):
                size = 0
            sizes[path] = max(sizes.get(path, 0), size)
        return len(sizes), sum(sizes.values())

    def add_found(self, found: Found, content: str | None) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO disk (path, fold, is_dir, size, mtime_ns, hash, local, ctime_ns)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                found.path, fold(found.path), int(found.is_dir), found.size, found.mtime_ns, content, found.local,
                found.ctime_ns,
            ),  # fmt: skip
        )

    def add_problem(self, problem: Problem) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO problems VALUES (?, ?, ?)", (problem.path, problem.code, int(problem.is_dir))
        )

    def disk(self, path: str) -> Disk | None:
        row = self._db.execute(
            "SELECT path, is_dir, size, mtime_ns, hash, local, ctime_ns FROM disk WHERE path = ?", (path,)
        ).fetchone()
        return Disk(row[0], bool(row[1]), row[2], row[3], row[4], row[5], row[6]) if row else None

    def set_disk_hash(self, path: str, content: str) -> None:
        self._db.execute("UPDATE disk SET hash = ? WHERE path = ?", (content, path))

    def invalidate_fingerprint(self, path: str) -> None:
        """A concurrent save was detected. Neither timestamp shortcut is safe on the next walk."""
        with self:
            self._db.execute("UPDATE base SET racy = 1 WHERE path = ?", (path,))
            self._db.execute("UPDATE disk SET hash = NULL WHERE path = ?", (path,))

    def drop_disk(self, path: str) -> None:
        self._db.execute("DELETE FROM disk WHERE path = ?", (path,))

    def disk_with_fold(self, path: str) -> list[str]:
        """Paths the walk found that differ from ``path`` only by case or accent form (``path`` itself left
        out)."""
        rows = self._db.execute("SELECT path FROM disk WHERE fold = ? AND path != ?", (fold(path), path)).fetchall()
        return [row[0] for row in rows]

    def disk_inside(self, folder: str) -> int:
        low, high = folder + "/", folder + "0"
        return self._db.execute("SELECT COUNT(*) FROM disk WHERE path >= ? AND path < ?", (low, high)).fetchone()[0]

    def disk_files_under(self, folder: str) -> list[Disk]:
        """The files the last walk found inside ``folder``, deepest names last."""
        low, high = folder + "/", folder + "0"  # "0" is the character after "/"
        rows = self._db.execute(
            "SELECT path, is_dir, size, mtime_ns, hash, local, ctime_ns FROM disk"
            " WHERE path >= ? AND path < ? AND is_dir = 0 ORDER BY path",
            (low, high),
        ).fetchall()
        return [Disk(row[0], bool(row[1]), row[2], row[3], row[4], row[5], row[6]) for row in rows]

    def remote_folders(self) -> dict[str, tuple[int, int]]:
        """Every folder of the library on the storage with (files, bytes) of all that is inside it, by the
        records read so far. For choosing which folders a device keeps."""
        sizes: dict[str, int] = {}
        for path, record in self._db.execute("SELECT path, record FROM remote WHERE kind = 'file'"):
            try:
                size = int(json.loads(record).get("size") or 0)
            except (ValueError, TypeError, AttributeError):
                size = 0
            sizes[path] = max(sizes.get(path, 0), size)
        folders: dict[str, list[int]] = {}
        for path, size in sizes.items():
            parts = path.split("/")[:-1]
            for depth in range(1, len(parts) + 1):
                entry = folders.setdefault("/".join(parts[:depth]), [0, 0])
                entry[0] += 1
                entry[1] += size
        return {folder: (count, size) for folder, (count, size) in folders.items()}

    def disk_totals(self) -> tuple[int, int]:
        """(files, bytes) of the library on this device, as the last look at the folder found it."""
        row = self._db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM disk WHERE is_dir = 0").fetchone()
        return int(row[0]), int(row[1])

    def disk_has_file_but(self, pattern: str) -> bool:
        """Whether the last walk found any file whose path does not end in ``pattern`` (as SQL's LIKE reads
        it) at the top or in any folder. For "is a photo left?": every file but the settings files."""
        row = self._db.execute(
            "SELECT 1 FROM disk WHERE is_dir = 0 AND path NOT LIKE ? AND path NOT LIKE ? LIMIT 1",
            (pattern, "%/" + pattern),
        ).fetchone()
        return row is not None

    def disk_count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM disk").fetchone()[0]

    def problems(self) -> list[Problem]:
        rows = self._db.execute("SELECT path, code, is_dir FROM problems ORDER BY path").fetchall()
        return [Problem(row[0], row[1], bool(row[2])) for row in rows]

    def stays_on_storage(self) -> list[tuple[str, str]]:
        """(path, code) of what the last look left on the storage because this system cannot hold it (Windows:
        names it cannot use, or that differ only by case from another; see ``scan.stays_on_storage``)."""
        rows = self._db.execute("SELECT path, code FROM problems ORDER BY path").fetchall()
        return [(path, code) for path, code in rows if stays_on_storage(code)]

    def remote_live_paths(self) -> Iterator[str]:
        """Every path some record on the storage says is there (a file or a folder), once, in name order."""
        cursor = self._db.cursor()
        cursor.execute("SELECT DISTINCT path FROM remote WHERE kind != ? ORDER BY path", (GONE,))
        while True:
            rows = cursor.fetchmany(1000)
            if not rows:
                return
            for (path,) in rows:
                yield path

    def remote_case_groups(self, skip: Callable[[str], bool]) -> list[list[tuple[str, bool]]]:
        """Groups of paths on the storage that differ only by case or accent form, as (path, is a folder): the
        paths themselves and every folder they lie in, except what ``skip`` says is out. Only groups of two or
        more are returned. Goes through a scratch table, so a large library does not sit in memory."""
        with self:
            db = self._db
            db.execute("CREATE TEMP TABLE IF NOT EXISTS rfold (path TEXT PRIMARY KEY, fold TEXT NOT NULL, dir INTEGER NOT NULL)")
            db.execute("DELETE FROM rfold")
            upsert = (
                "INSERT INTO rfold (path, fold, dir) VALUES (?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET dir = MAX(dir, excluded.dir)"
            )
            try:
                batch: list[tuple[str, str, int]] = []
                for path in self.remote_live_paths():
                    if skip(path):
                        continue
                    parts = path.split("/")
                    for number in range(1, len(parts)):
                        folder = "/".join(parts[:number])
                        batch.append((folder, fold(folder), 1))
                    batch.append((path, fold(path), 0))
                    if len(batch) >= 2000:
                        db.executemany(upsert, batch)
                        batch.clear()
                db.executemany(upsert, batch)
                db.execute("CREATE INDEX IF NOT EXISTS rfold_fold ON rfold (fold)")
                groups = []
                for (key,) in db.execute("SELECT fold FROM rfold GROUP BY fold HAVING COUNT(*) > 1 ORDER BY fold").fetchall():
                    groups.append([(p, bool(d)) for p, d in db.execute(
                        "SELECT path, dir FROM rfold WHERE fold = ? ORDER BY path", (key,)
                    ).fetchall()])
                return groups
            finally:
                db.execute("DROP INDEX IF EXISTS rfold_fold")
                db.execute("DELETE FROM rfold")

    def is_kept_on_storage(self, path: str) -> bool:
        """True when ``path`` is, or lies inside, something the last look left on the storage because this
        system cannot hold it (``stays_on_storage``)."""
        parts = path.split("/")
        names = ["/".join(parts[: n + 1]) for n in range(len(parts))]
        marks = ",".join("?" * len(names))
        rows = self._db.execute(
            f"SELECT code FROM problems WHERE path IN ({marks}) AND (is_dir = 1 OR path = ?)", (*names, path)
        ).fetchall()
        return any(stays_on_storage(code) for (code,) in rows)

    def is_unknown(self, path: str) -> bool:
        """True when the last walk could not see ``path``: it is, or is inside, something that had a problem.
        Such a path is never taken for deleted."""
        parts = path.split("/")
        names = ["/".join(parts[: n + 1]) for n in range(len(parts))] + [""]
        marks = ",".join("?" * len(names))
        row = self._db.execute(
            f"SELECT 1 FROM problems WHERE path IN ({marks}) AND (is_dir = 1 OR path = ?) LIMIT 1", (*names, path)
        ).fetchone()
        return row is not None

    def changed_paths(self) -> Iterator[str]:
        """Every path where the disk, the storage's records or both differ from the last agreed version, in
        name order. Paths where nothing happened are never looked at."""
        query = """
            SELECT d.path FROM disk d LEFT JOIN base b ON b.path = d.path
             WHERE b.path IS NULL OR d.is_dir != (b.kind = 'folder')
                OR (d.is_dir = 0 AND (d.hash IS NULL OR d.hash != b.hash))
            UNION
            SELECT b.path FROM base b LEFT JOIN disk d ON d.path = b.path WHERE d.path IS NULL
            UNION
            SELECT r.path FROM remote r LEFT JOIN base b ON b.path = r.path LEFT JOIN disk d ON d.path = r.path
             GROUP BY r.path
            HAVING NOT (COUNT(*) = 1 AND b.entry IS NOT NULL AND MAX(r.id) = b.entry)
               AND NOT (COUNT(*) = 1 AND MAX(r.kind) = 'gone' AND b.path IS NULL AND d.path IS NULL)
            ORDER BY 1
        """
        cursor = self._db.cursor()
        cursor.execute(query)
        while True:
            rows = cursor.fetchmany(500)
            if not rows:
                return
            for (path,) in rows:
                yield path

    # -- changes made on the storage whose records are not written yet ----------------------------

    def queue(self, record: dict, base: Base | None, *, agree: bool = True) -> None:
        """Remember a change this device made on the storage. ``record``: the fields of its record, without an
        id. ``base``: what this device's agreed version of the record's path becomes when the record is
        written (None: the path is forgotten). ``agree`` False: ``base`` keeps the ``entry`` it carries (the
        storage now holds something else than this device's file, and the next plan sees that)."""
        # Checked before it is kept: a record that could never be written would stop every later sync.
        Record.from_json({**record, "id": rec.make_id(_ANY_DEVICE, 1, 1)})
        note = {"path": record["path"], "agree": agree, "base": base.to_json() if base is not None else None}
        with self:
            self._db.execute(
                "INSERT INTO outbox (record, base, content) VALUES (?, ?, ?)",
                (json.dumps(record, ensure_ascii=False), json.dumps(note), base.content if base is not None else None),
            )

    def waiting(self) -> int:
        """How many changes wait for their record to be written."""
        return self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def next_log(self, now: float) -> tuple[int, bytes] | None:
        """The next record file to write: its number and its bytes. None when nothing waits.

        The file is fixed here and kept until ``log_written``, so a sync that is killed in between writes the
        very same bytes under the very same number the next time.
        """
        kept = self.get("log")
        if kept is not None:
            data = json.loads(kept)
            return data["number"], base64.b64decode(data["bytes"])
        device = self.device
        rows = self._db.execute("SELECT seq, record FROM outbox ORDER BY seq LIMIT ?", (LOG_BATCH,)).fetchall()
        # A waiting change that is no record (kept by an older version of the app, which did not check) can
        # never be written. It is dropped: ``base`` did not move for it, so the next plan compares that path
        # with the storage again and writes down what it finds there.
        bad = []
        for seq, text in rows:
            try:
                Record.from_json({**json.loads(text), "id": rec.make_id(_ANY_DEVICE, 1, 1)})
            except (rec.BadRecords, ValueError, TypeError):
                bad.append(seq)
        if bad:
            with self:
                self._db.executemany("DELETE FROM outbox WHERE seq = ?", ((seq,) for seq in bad))
            rows = [row for row in rows if row[0] not in bad]
        if not rows:
            return None
        cursors = self.cursors()
        number = cursors.pop(device, 0) + 1
        header = Header(device, number, cursors, now)
        made: list[Record] = []
        latest: dict[str, str] = {}  # path -> the id of this file's record for it so far
        for line, (_seq, text) in enumerate(rows, start=1):
            fields = json.loads(text)
            record = Record.from_json({**fields, "id": rec.make_id(device, number, line)})
            if record.path in latest:  # changed twice before any record was written: the later replaces the earlier
                record = replace(record, prev=(latest[record.path],))
            latest[record.path] = record.id
            made.append(record)
        raw = rec.encode(header, made)
        self.put("log", json.dumps({"number": number, "last": rows[-1][0], "bytes": base64.b64encode(raw).decode()}))
        return number, raw

    def log_written(self) -> list[Record]:
        """The record file from ``next_log`` is on the storage: take it in, move ``base`` along and forget the
        waiting changes it covers. All at once."""
        kept = self.get("log")
        if kept is None:
            return []
        data = json.loads(kept)
        header, made = rec.decode(base64.b64decode(data["bytes"]))
        rows = self._db.execute(
            "SELECT base, content FROM outbox WHERE seq <= ? ORDER BY seq", (data["last"],)
        ).fetchall()
        if len(rows) != len(made):
            raise StateError("This device's sync data does not match the record file it prepared.")
        with self:
            for record, (text, content) in zip(made, rows):
                self._supersede(record)
                note = json.loads(text)
                if note["base"] is None:
                    self._db.execute("DELETE FROM base WHERE path = ?", (note["path"],))
                else:
                    base = Base.from_json(note["base"], content)
                    self.set_base(replace(base, entry=record.id) if note["agree"] else base)
            self._db.execute("INSERT OR REPLACE INTO cursors VALUES (?, ?)", (header.device, header.number))
            self._db.execute("DELETE FROM outbox WHERE seq <= ?", (data["last"],))
            self._db.execute("DELETE FROM meta WHERE key = 'log'")
        return made

    # -- local steps that take more than one move -------------------------------------------------

    def note(self, action: str, path: str, data: dict) -> int:
        with self:
            return self._db.execute(
                "INSERT INTO journal (action, path, data) VALUES (?, ?, ?)", (action, path, json.dumps(data))
            ).lastrowid

    def noted(self) -> list[tuple[int, str, str, dict]]:
        rows = self._db.execute("SELECT seq, action, path, data FROM journal ORDER BY seq").fetchall()
        return [(row[0], row[1], row[2], json.loads(row[3])) for row in rows]

    def done(self, seq: int) -> None:
        with self:
            self._db.execute("DELETE FROM journal WHERE seq = ?", (seq,))

    # -- questions for the owner ------------------------------------------------------------------

    def ask(self, kind: str, path: str, data: dict, now: float) -> None:
        """Put a question, or refresh one that is already open (its answer, if given, stays)."""
        with self:
            self._db.execute(
                "INSERT INTO questions (kind, path, data, created) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (kind, path) DO UPDATE SET data = excluded.data",
                (kind, path, json.dumps(data, ensure_ascii=False), now),
            )

    def questions(self) -> list[Question]:
        rows = self._db.execute("SELECT kind, path, data, created, answer FROM questions ORDER BY path, kind").fetchall()
        return [Question(row[0], row[1], json.loads(row[2]), row[3], row[4]) for row in rows]

    def question(self, kind: str, path: str) -> Question | None:
        row = self._db.execute(
            "SELECT kind, path, data, created, answer FROM questions WHERE kind = ? AND path = ?", (kind, path)
        ).fetchone()
        return Question(row[0], row[1], json.loads(row[2]), row[3], row[4]) if row else None

    def answer(self, kind: str, path: str, answer: str | None, *, seen: str | None = None) -> bool:
        """Write the owner's answer down. ``seen``: what the question the owner looked at was about (its
        ``data["seen"]``); when the question is about something else by now, the answer is not taken (False).
        The plan checks the same once more before it acts on an answer (``Engine._answer``)."""
        with self:
            if seen is not None:
                question = self.question(kind, path)
                if question is None or question.data.get("seen") != seen:
                    return False
            done = self._db.execute(
                "UPDATE questions SET answer = ? WHERE kind = ? AND path = ?", (answer, kind, path)
            ).rowcount
        return bool(done)

    def close_question(self, kind: str, path: str) -> None:
        with self:
            self._db.execute("DELETE FROM questions WHERE kind = ? AND path = ?", (kind, path))

    def close_questions_except(self, keep: set[tuple[str, str]]) -> None:
        """Drop the questions that no longer apply (answered elsewhere, or the files moved on)."""
        with self:
            for question in self.questions():
                if (question.kind, question.path) not in keep:
                    self._db.execute(
                        "DELETE FROM questions WHERE kind = ? AND path = ?", (question.kind, question.path)
                    )


def note_owner_deleted(file: Path | str, paths: Iterable[str], *, wait: float = 30.0) -> None:
    """From any thread, with its own short connection: the owner is deleting these library files with the app
    (``State.note_owner_deleted``). Does nothing when this device has no sync data. ``StateError`` when it could
    not be written down (a sync held the database for longer than ``wait``): then the files must stay."""
    if not Path(file).is_file():
        return
    try:
        state = State(file, wait=wait)
    except sqlite3.Error as exc:
        raise StateError("This device's sync data is busy.") from exc
    try:
        state.note_owner_deleted(list(paths))
    except sqlite3.Error as exc:
        raise StateError("This device's sync data is busy.") from exc
    finally:
        state.close()


__all__ = [
    "Base", "Disk", "FILE", "FOLDER", "GONE", "LOG_BATCH", "Question", "Running", "State", "StateError",
    "note_owner_deleted",
]  # fmt: skip
