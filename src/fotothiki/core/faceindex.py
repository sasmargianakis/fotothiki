"""What was found when each photo was looked at for faces: this computer's own record. No Qt in this module.

One SQLite file in the cache folder (``faces.sqlite``). It can be thrown away: the names a person gave are
in the photos' sidecars (``facetags``) and are read back when a photo is looked at again; only the looking
itself has to be redone. A photo is known by its path, size and date; one that was moved or renamed
outside the app is recognised by its name, size and date and keeps its record.

Every method may be called from any thread.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import facetags
from .faces import EMBED_DIM, Box, Engine, Face, load_image
from .facetags import FaceTag
from .library import PhotoInfo

SCHEMA = 1
OK, UNREADABLE = 1, 2

_CREATE = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, state INTEGER NOT NULL, tags_ns INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS photos_file ON photos (name, size, mtime_ns);
CREATE TABLE IF NOT EXISTS faces (
    id INTEGER PRIMARY KEY, photo_id INTEGER NOT NULL REFERENCES photos (id) ON DELETE CASCADE,
    x REAL, y REAL, w REAL, h REAL, score REAL, manual INTEGER NOT NULL DEFAULT 0, embedding BLOB NOT NULL,
    name TEXT NOT NULL DEFAULT '', rejected TEXT NOT NULL DEFAULT '', hidden INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS faces_photo ON faces (photo_id);
CREATE INDEX IF NOT EXISTS faces_name ON faces (name);
CREATE TABLE IF NOT EXISTS avatars (name TEXT PRIMARY KEY, face_id INTEGER, jpeg BLOB);
"""


@dataclass(frozen=True)
class FaceRow:
    """One face of a photo as the record has it."""

    id: int
    photo: Path
    box: Box
    score: float
    manual: bool
    name: str
    rejected: tuple[str, ...]
    hidden: bool

    def tag(self) -> FaceTag:
        return FaceTag(self.box, self.name, self.rejected, self.hidden, self.manual)


@dataclass(frozen=True)
class Snapshot:
    """Every face that is not hidden, as arrays in step with each other, for comparing."""

    version: int
    ids: np.ndarray  # (n,) face ids
    photo_ids: np.ndarray  # (n,)
    names: tuple[str, ...]  # "" for a face without a name
    rejected: tuple[tuple[str, ...], ...]
    embeddings: np.ndarray  # (n, EMBED_DIM) float32, unit length
    paths: dict[int, Path]  # photo id -> where it is


def _rejected(text: str) -> tuple[str, ...]:
    if not text:
        return ()
    try:
        return tuple(str(n) for n in json.loads(text))
    except ValueError:
        return ()


def _row(r) -> FaceRow:
    return FaceRow(id=r[0], photo=Path(r[1]), box=(r[2], r[3], r[4], r[5]), score=r[6] or 0.0, manual=bool(r[7]),
                   name=r[8], rejected=_rejected(r[9]), hidden=bool(r[10]))


_FACE_COLUMNS = ("faces.id, photos.path, faces.x, faces.y, faces.w, faces.h, faces.score, faces.manual, "
                 "faces.name, faces.rejected, faces.hidden")


class FaceIndex:
    def __init__(self, file: Path):
        self._file = Path(file)
        self._lock = threading.RLock()
        self._version = 0
        self._snapshot: Snapshot | None = None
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
                    Path(str(self._file) + suffix).unlink(missing_ok=True)
        raise AssertionError("unreachable")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _changed(self) -> None:
        self._version += 1
        self._snapshot = None

    @property
    def version(self) -> int:
        """Goes up whenever a face or a name changes."""
        return self._version

    # ---- photos ----------------------------------------------------------------------------
    def known(self, path: Path, size: int, mtime_ns: int) -> bool:
        """True when this very file (same place, size and date) was already looked at."""
        with self._lock:
            row = self._db.execute("SELECT size, mtime_ns FROM photos WHERE path = ?", (str(path),)).fetchone()
        return row is not None and row[0] == size and row[1] == mtime_ns

    def adopt(self, path: Path, size: int, mtime_ns: int) -> bool:
        """A photo that is not known at ``path`` but was looked at under another path that is gone (it was
        moved or renamed outside the app): its record moves to ``path``. True when that happened."""
        path = Path(path)
        with self._lock:
            rows = self._db.execute("SELECT id, path FROM photos WHERE size = ? AND mtime_ns = ? AND name = ?",
                                    (size, mtime_ns, path.name)).fetchall()
            if not rows:  # renamed: the name differs, size and date still tell
                rows = self._db.execute("SELECT id, path FROM photos WHERE size = ? AND mtime_ns = ?",
                                        (size, mtime_ns)).fetchall()
            for photo_id, old in rows:
                if old != str(path) and not Path(old).exists():
                    self._db.execute("DELETE FROM photos WHERE path = ?", (str(path),))
                    self._db.execute("UPDATE photos SET path = ?, name = ? WHERE id = ?",
                                     (str(path), path.name, photo_id))
                    self._db.commit()
                    self._changed()
                    return True
        return False

    def tags_stamp(self, path: Path) -> int | None:
        """The sidecar date the record was last brought in step with; None for a photo not looked at."""
        with self._lock:
            row = self._db.execute("SELECT tags_ns FROM photos WHERE path = ?", (str(path),)).fetchone()
        return None if row is None else row[0]

    def set_tags_stamp(self, path: Path, tags_ns: int) -> None:
        with self._lock:
            self._db.execute("UPDATE photos SET tags_ns = ? WHERE path = ?", (tags_ns, str(path)))
            self._db.commit()

    def files(self) -> dict[str, tuple[int, int, int]]:
        """path -> (size, date, sidecar date) for every photo looked at."""
        with self._lock:
            return {p: (size, mtime, tags) for p, size, mtime, tags in
                    self._db.execute("SELECT path, size, mtime_ns, tags_ns FROM photos").fetchall()}

    def put(self, photo: PhotoInfo, faces: list[tuple[Face, FaceTag | None]], tags_ns: int,
            readable: bool = True) -> None:
        """Record what was found in ``photo`` (replacing what was there): each face with the tag that
        belongs to it, if any; a face with a tag marked ``manual`` is one the person drew."""
        with self._lock:
            self._db.execute("DELETE FROM photos WHERE path = ?", (str(photo.path),))
            cursor = self._db.execute(
                "INSERT INTO photos (path, name, size, mtime_ns, state, tags_ns) VALUES (?, ?, ?, ?, ?, ?)",
                (str(photo.path), photo.path.name, photo.size, photo.mtime_ns, OK if readable else UNREADABLE,
                 tags_ns))
            photo_id = cursor.lastrowid
            for face, tag in faces:
                self._insert_face(photo_id, face, tag)
            self._db.commit()
            self._changed()

    def _insert_face(self, photo_id: int, face: Face, tag: FaceTag | None) -> int:
        tag = tag or FaceTag(face.box)
        cursor = self._db.execute(
            "INSERT INTO faces (photo_id, x, y, w, h, score, manual, embedding, name, rejected, hidden) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (photo_id, *face.box, face.score, int(tag.manual),
             np.asarray(face.embedding, dtype=np.float32).tobytes(), tag.name,
             json.dumps(list(tag.rejected)) if tag.rejected else "", int(tag.hidden)))
        return int(cursor.lastrowid)

    def retag(self, path: Path, tags: list[FaceTag], tags_ns: int) -> bool:
        """Bring the names of an already looked-at photo in step with its sidecar. False when a tag has no
        face in the record (a frame drawn on another computer): the photo has to be looked at again."""
        with self._lock:
            rows = self.faces(path, hidden=True)
            pairs = facetags.match(tags, [r.box for r in rows])
            if len(pairs) < len(tags):
                return False
            by_row = {rows[b].id: tags[t] for t, b in pairs.items()}
            for row in rows:
                tag = by_row.get(row.id) or FaceTag(row.box, manual=row.manual)
                if row.manual and row.id not in by_row:
                    self._db.execute("DELETE FROM faces WHERE id = ?", (row.id,))  # the drawn frame was taken away
                else:
                    self._set(row.id, tag.name, tag.rejected, tag.hidden)
            self._db.execute("UPDATE photos SET tags_ns = ? WHERE path = ?", (tags_ns, str(path)))
            self._db.commit()
            self._changed()
        return True

    def relink(self, pairs: list[tuple[Path, Path]]) -> None:
        """Photos were moved or renamed by the app: (where it was, where it is now)."""
        with self._lock:
            for old, new in pairs:
                self._db.execute("DELETE FROM photos WHERE path = ?", (str(new),))
                self._db.execute("UPDATE photos SET path = ?, name = ? WHERE path = ?",
                                 (str(new), Path(new).name, str(old)))
            self._db.commit()
            self._changed()

    def relink_folder(self, old: Path, new: Path) -> None:
        """A folder was renamed or moved: every photo below it follows."""
        prefix = str(old).rstrip(os.sep) + os.sep
        with self._lock:
            rows = self._db.execute("SELECT path FROM photos WHERE substr(path, 1, ?) = ?",
                                    (len(prefix), prefix)).fetchall()
        self.relink([(Path(p), Path(new) / p[len(prefix):]) for (p,) in rows])

    def forget(self, paths) -> None:
        with self._lock:
            self._db.executemany("DELETE FROM photos WHERE path = ?", [(str(p),) for p in paths])
            self._db.commit()
            self._changed()

    def prune(self, present: set[str], roots: list[Path]) -> int:
        """Drop the photos below ``roots`` that are not in ``present`` (they are gone from the disk)."""
        prefixes = [str(r).rstrip(os.sep) + os.sep for r in roots]
        with self._lock:
            paths = [p for (p,) in self._db.execute("SELECT path FROM photos").fetchall()]
        gone = [p for p in paths if p not in present and any(p.startswith(pre) for pre in prefixes)]
        if gone:
            self.forget(gone)
        return len(gone)

    def adopt_from(self, file: Path, items: Sequence[tuple[int, PhotoInfo, int]]) -> list[Path]:
        """Take over what another record (``file``, the same schema) found in photos that are the same files here.
        ``items``: (photo id in ``file``, the same photo here, the sidecar stamp to store). Only gaps are filled:
        a photo that already has a record for this very file is skipped. Names, rejections and hidden marks are
        not copied (they come from the sidecars), nor are drawn frames or avatars. Returns the paths that got a
        record."""
        taken: list[Path] = []
        with self._lock:
            self._db.commit()  # ATTACH must happen outside a transaction
            self._db.execute("ATTACH DATABASE ? AS other", (str(file),))
            try:
                for other_id, photo, stamp in items:
                    row = self._db.execute("SELECT size, mtime_ns FROM photos WHERE path = ?",
                                           (str(photo.path),)).fetchone()
                    if row is not None and row[0] == photo.size and row[1] == photo.mtime_ns:
                        continue
                    self._db.execute("DELETE FROM photos WHERE path = ?", (str(photo.path),))
                    cursor = self._db.execute(
                        "INSERT INTO photos (path, name, size, mtime_ns, state, tags_ns) VALUES (?, ?, ?, ?, ?, ?)",
                        (str(photo.path), photo.path.name, photo.size, photo.mtime_ns, OK, stamp))
                    self._db.execute(
                        "INSERT INTO faces (photo_id, x, y, w, h, score, manual, embedding, name, rejected, hidden) "
                        "SELECT ?, x, y, w, h, score, 0, embedding, '', '', 0 FROM other.faces "
                        "WHERE photo_id = ? AND manual = 0 ORDER BY id", (cursor.lastrowid, other_id))
                    taken.append(photo.path)
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
            finally:
                self._db.execute("DETACH DATABASE other")
            self._changed()
        return taken

    def photo_count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM photos").fetchone()[0])

    # ---- faces -----------------------------------------------------------------------------
    def faces(self, path: Path, hidden: bool = False) -> list[FaceRow]:
        """The faces of a photo, biggest first; the hidden ones too when asked."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_FACE_COLUMNS} FROM faces JOIN photos ON photos.id = faces.photo_id "
                "WHERE photos.path = ? ORDER BY faces.w * faces.h DESC, faces.id", (str(path),)).fetchall()
        return [f for f in map(_row, rows) if hidden or not f.hidden]

    def face(self, face_id: int) -> FaceRow | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_FACE_COLUMNS} FROM faces JOIN photos ON photos.id = faces.photo_id WHERE faces.id = ?",
                (face_id,)).fetchone()
        return _row(row) if row else None

    def _set(self, face_id: int, name: str, rejected: tuple[str, ...], hidden: bool) -> None:
        self._db.execute("UPDATE faces SET name = ?, rejected = ?, hidden = ? WHERE id = ?",
                         (name, json.dumps(list(rejected)) if rejected else "", int(hidden), face_id))

    def set_face(self, face_id: int, name: str, rejected: tuple[str, ...], hidden: bool) -> None:
        with self._lock:
            self._set(face_id, name, rejected, hidden)
            self._db.commit()
            self._changed()

    def add_face(self, path: Path, face: Face, tag: FaceTag) -> int | None:
        """A face the person drew in a photo that was looked at; its id, or None for a photo that was not."""
        with self._lock:
            row = self._db.execute("SELECT id FROM photos WHERE path = ?", (str(path),)).fetchone()
            if row is None:
                return None
            face_id = self._insert_face(row[0], face, tag)
            self._db.commit()
            self._changed()
            return face_id

    def remove_face(self, face_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM faces WHERE id = ?", (face_id,))
            self._db.commit()
            self._changed()

    def tags(self, path: Path) -> list[FaceTag]:
        """What the photo's sidecar should hold now."""
        return [t for t in (row.tag() for row in self.faces(path, hidden=True)) if not t.empty]

    # ---- people ----------------------------------------------------------------------------
    def people(self) -> dict[str, int]:
        """name -> the number of photos with a face of that name."""
        with self._lock:
            rows = self._db.execute("SELECT name, COUNT(DISTINCT photo_id) FROM faces WHERE name != '' "
                                    "GROUP BY name").fetchall()
        return dict(rows)

    def photos_named(self, name: str) -> list[Path]:
        with self._lock:
            rows = self._db.execute("SELECT DISTINCT photos.path FROM faces JOIN photos ON photos.id = "
                                    "faces.photo_id WHERE faces.name = ?", (name,)).fetchall()
        return [Path(p) for (p,) in rows]

    def rename_person(self, old: str, new: str) -> list[Path]:
        """Call every face of ``old`` ``new`` (merging the two when ``new`` exists). The photos whose
        sidecars now need writing."""
        with self._lock:
            touched = self._db.execute(
                "SELECT DISTINCT photos.path FROM faces JOIN photos ON photos.id = faces.photo_id "
                "WHERE faces.name = ? OR faces.rejected LIKE ?", (old, f"%{json.dumps(old)}%")).fetchall()
            for (path,) in touched:
                rows = self.faces(Path(path), hidden=True)
                for row, tag in zip(rows, facetags.renamed([r.tag() for r in rows], old, new)):
                    self._set(row.id, tag.name, tag.rejected, tag.hidden)
            self._db.execute("DELETE FROM avatars WHERE name = ?", (old,))
            self._db.commit()
            self._changed()
        return [Path(p) for (p,) in touched]

    def avatar(self, name: str) -> bytes | None:
        with self._lock:
            row = self._db.execute("SELECT jpeg FROM avatars WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_avatar(self, name: str, face_id: int, jpeg: bytes) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO avatars (name, face_id, jpeg) VALUES (?, ?, ?)",
                             (name, face_id, jpeg))
            self._db.commit()

    def best_face(self, name: str) -> FaceRow | None:
        """The face to show for a person: a found (not drawn) one, the surest, then the biggest."""
        with self._lock:
            row = self._db.execute(
                f"SELECT {_FACE_COLUMNS} FROM faces JOIN photos ON photos.id = faces.photo_id "
                "WHERE faces.name = ? ORDER BY faces.manual, faces.score >= 0.9 DESC, faces.w * faces.h DESC "
                "LIMIT 1", (name,)).fetchone()
        return _row(row) if row else None

    # ---- comparing -------------------------------------------------------------------------
    def snapshot(self) -> Snapshot:
        """Every face that is not hidden (kept until something changes)."""
        with self._lock:
            if self._snapshot is not None:
                return self._snapshot
            rows = self._db.execute(
                "SELECT faces.id, faces.photo_id, faces.name, faces.rejected, faces.embedding FROM faces "
                "WHERE faces.hidden = 0 ORDER BY faces.id").fetchall()
            paths = {i: Path(p) for i, p in self._db.execute("SELECT id, path FROM photos").fetchall()}
            count = len(rows)
            embeddings = np.zeros((count, EMBED_DIM), dtype=np.float32)
            for i, row in enumerate(rows):
                vector = np.frombuffer(row[4], dtype=np.float32)
                if vector.shape[0] == EMBED_DIM:
                    embeddings[i] = vector
            self._snapshot = Snapshot(
                version=self._version, ids=np.array([r[0] for r in rows], dtype=np.int64),
                photo_ids=np.array([r[1] for r in rows], dtype=np.int64), names=tuple(r[2] for r in rows),
                rejected=tuple(_rejected(r[3]) for r in rows), embeddings=embeddings, paths=paths)
            return self._snapshot


# ---------------------------------------------------------------------------
# looking at one photo
# ---------------------------------------------------------------------------
def look(index: FaceIndex, engine: Engine, photo: PhotoInfo) -> bool:
    """Find the faces of ``photo``, join them with the names in its sidecar and record the lot. False for
    a photo that cannot be read (recorded too, so it is not tried again until the file changes)."""
    tags_ns = facetags.tags_mtime_ns(photo.path)
    try:
        image = load_image(photo.path)
    except Exception:  # unreadable, truncated, a format LibRaw does not know
        index.put(photo, [], tags_ns, readable=False)
        return False
    found = engine.analyse(image)
    tags = facetags.load(photo.path)
    pairs = facetags.match(tags, [f.box for f in found])
    by_face = {b: tags[t] for t, b in pairs.items()}
    faces: list[tuple[Face, FaceTag | None]] = [(face, by_face.get(i)) for i, face in enumerate(found)]
    for t, tag in enumerate(tags):
        if t not in pairs and (tag.manual or tag.name):  # a drawn frame, or a named face not found this time
            drawn = FaceTag(tag.box, tag.name, tag.rejected, tag.hidden, manual=True)
            faces.append((engine.face_at(image, tag.box), drawn))
    index.put(photo, faces, tags_ns)
    return True
