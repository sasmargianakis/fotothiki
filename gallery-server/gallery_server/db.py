"""SQLite storage for galleries and photos (stdlib sqlite3, one connection per call)."""
from __future__ import annotations

import sqlite3
import stat
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .store import KINDS, photo_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS galleries (
    slug TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    date_from TEXT NOT NULL,
    date_to TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    created_at TEXT NOT NULL,
    views INTEGER NOT NULL DEFAULT 0,
    zip_downloads INTEGER NOT NULL DEFAULT 0,
    photo_downloads INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS photos (
    slug TEXT NOT NULL REFERENCES galleries(slug) ON DELETE CASCADE,
    name TEXT NOT NULL,
    taken_at TEXT,
    taken_ts REAL,
    full_bytes INTEGER,
    view_bytes INTEGER,
    thumb_bytes INTEGER,
    edition TEXT,
    PRIMARY KEY (slug, name)
);
CREATE TABLE IF NOT EXISTS staged (
    slug TEXT NOT NULL REFERENCES galleries(slug) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    edition TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    taken_at TEXT,
    taken_ts REAL,
    PRIMARY KEY (slug, name, kind)
);
"""

_COMPLETE = "(full_bytes IS NOT NULL AND view_bytes IS NOT NULL AND thumb_bytes IS NOT NULL)"
_ORDER = "(taken_ts IS NULL), taken_ts, name"
_TOTAL = "COALESCE(full_bytes,0)+COALESCE(view_bytes,0)+COALESCE(thumb_bytes,0)"


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            # migration: databases made before tombstones have no deleted_at column
            cols = {r["name"] for r in c.execute("PRAGMA table_info(galleries)")}
            if "deleted_at" not in cols:
                c.execute("ALTER TABLE galleries ADD COLUMN deleted_at TEXT")
            # databases made before editions: their photos' files have the plain names (edition NULL)
            if "edition" not in {r["name"] for r in c.execute("PRAGMA table_info(photos)")}:
                c.execute("ALTER TABLE photos ADD COLUMN edition TEXT")

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            with c:
                yield c
        finally:
            c.close()

    # galleries -------------------------------------------------------
    def create_gallery(self, slug, title, date_from, date_to, expires_on, created_at) -> bool:
        try:
            with self.conn() as c:
                c.execute(
                    "INSERT INTO galleries(slug,title,date_from,date_to,expires_on,created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (slug, title, date_from, date_to, expires_on, created_at),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def gallery(self, slug: str, today: str | None):
        """The gallery as a dict, or None if unknown, deleted (tombstoned) or (when `today`
        is given) expired."""
        with self.conn() as c:
            row = c.execute("SELECT * FROM galleries WHERE slug=? AND deleted_at IS NULL",
                            (slug,)).fetchone()
            if row is None or (today is not None and row["expires_on"] < today):
                return None
            return self._with_stats(c, row)

    def galleries(self, today: str):
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM galleries WHERE deleted_at IS NULL AND expires_on >= ? ORDER BY created_at DESC, rowid DESC",
                (today,),
            ).fetchall()
            return [self._with_stats(c, r) for r in rows]

    def _with_stats(self, c, row) -> dict:
        d = dict(row)
        s = c.execute(
            f"SELECT COALESCE(SUM({_COMPLETE}),0) n, COALESCE(SUM({_TOTAL}),0) b,"
            " COALESCE(SUM(CASE WHEN " + _COMPLETE + " THEN full_bytes ELSE 0 END),0) fb"
            " FROM photos WHERE slug=?",
            (row["slug"],),
        ).fetchone()
        d["photos_count"], d["bytes"], d["full_bytes"] = s["n"], s["b"], s["fb"]
        cover = c.execute(
            f"SELECT name FROM photos WHERE slug=? AND {_COMPLETE} ORDER BY {_ORDER} LIMIT 1",
            (row["slug"],),
        ).fetchone()
        d["cover"] = cover["name"] if cover else None
        return d

    def update_gallery(self, slug: str, fields: dict) -> None:
        if not fields:
            return
        cols = {"title", "date_from", "date_to", "expires_on"}
        assert set(fields) <= cols
        sets = ",".join(f"{k}=?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE galleries SET {sets} WHERE slug=?", (*fields.values(), slug))

    def delete_gallery(self, slug: str) -> bool:
        with self.conn() as c:
            return c.execute("DELETE FROM galleries WHERE slug=?", (slug,)).rowcount > 0

    def tombstone(self, slug: str, when: str) -> bool:
        """Mark a gallery deleted (keeps an earlier mark). False if there is no such row."""
        with self.conn() as c:
            return c.execute(
                "UPDATE galleries SET deleted_at=COALESCE(deleted_at, ?) WHERE slug=?",
                (when, slug)).rowcount > 0

    def expired_slugs(self, today: str) -> list[str]:
        with self.conn() as c:
            return [r["slug"] for r in c.execute(
                "SELECT slug FROM galleries WHERE expires_on < ?", (today,))]

    def cleanup_slugs(self, today: str) -> list[str]:
        """Galleries whose files must go: expired ones and tombstoned (deleted) ones."""
        with self.conn() as c:
            return [r["slug"] for r in c.execute(
                "SELECT slug FROM galleries WHERE deleted_at IS NOT NULL OR expires_on < ?"
                " ORDER BY rowid", (today,))]

    def count(self, slug: str, column: str) -> None:
        assert column in ("views", "zip_downloads", "photo_downloads")
        with self.conn() as c:
            c.execute(f"UPDATE galleries SET {column}={column}+1 WHERE slug=?", (slug,))

    # photos ----------------------------------------------------------
    def photos(self, slug: str, complete_only: bool = False):
        where = f" AND {_COMPLETE}" if complete_only else ""
        with self.conn() as c:
            rows = c.execute(
                f"SELECT name, taken_at, {_TOTAL} AS bytes, full_bytes, edition, {_COMPLETE} AS complete"
                f" FROM photos WHERE slug=?{where} ORDER BY {_ORDER}", (slug,)).fetchall()
        return [dict(r, complete=bool(r["complete"])) for r in rows]

    def photo(self, slug: str, name: str):
        with self.conn() as c:
            r = c.execute(
                f"SELECT name, taken_at, full_bytes, view_bytes, thumb_bytes, edition, {_COMPLETE} AS complete"
                " FROM photos WHERE slug=? AND name=?", (slug, name)).fetchone()
        return dict(r) if r else None

    def set_photo_kind(self, slug, name, kind, size, taken_at: datetime | None):
        """Record an uploaded file. Returns whether the photo is now complete, or None if
        the gallery has disappeared meanwhile."""
        assert kind in KINDS
        iso = taken_at.isoformat() if taken_at else None
        ts = taken_at.timestamp() if taken_at else None
        with self.conn() as c:
            if c.execute("SELECT 1 FROM galleries WHERE slug=? AND deleted_at IS NULL",
                         (slug,)).fetchone() is None:
                return None
            c.execute(
                f"INSERT INTO photos(slug,name,taken_at,taken_ts,{kind}_bytes) VALUES (?,?,?,?,?)"
                f" ON CONFLICT(slug,name) DO UPDATE SET {kind}_bytes=excluded.{kind}_bytes,"
                " taken_at=COALESCE(excluded.taken_at, taken_at),"
                " taken_ts=COALESCE(excluded.taken_ts, taken_ts)",
                (slug, name, iso, ts, size))
            r = c.execute(f"SELECT {_COMPLETE} AS c FROM photos WHERE slug=? AND name=?",
                          (slug, name)).fetchone()
            return bool(r["c"])

    @contextmanager
    def edition_write(self):
        """Serialise publication and stale-file removal across workers, including the filesystem checks."""
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            yield c

    def expire_kind(self, slug, name, kind, edition, path: Path, cutoff: float) -> bool:
        """Recheck both the displayed edition and the file age under the same lock as publication."""
        with self.edition_write() as c:
            shown = c.execute("SELECT edition FROM photos WHERE slug=? AND name=?", (slug, name)).fetchone()
            if shown is not None and shown["edition"] == edition:
                return False
            if path.stat().st_mtime >= cutoff:
                return False
            path.unlink()
            c.execute("DELETE FROM staged WHERE slug=? AND name=? AND kind=? AND edition=?",
                      (slug, name, kind, edition))
            return True

    def stage_kind(self, c, photos_dir: Path, slug, name, kind, edition, size, taken_at: datetime | None):
        """Record one file of a new edition of a photo. The photo shown does not change until all three
        kinds of this edition are there; then it changes to the whole edition in one step. Returns None if
        the gallery has disappeared, else (published, the edition it replaced; "" for the plain files)."""
        assert kind in KINDS
        iso = taken_at.isoformat() if taken_at else None
        ts = taken_at.timestamp() if taken_at else None
        if c.execute("SELECT 1 FROM galleries WHERE slug=? AND deleted_at IS NULL",
                     (slug,)).fetchone() is None:
            return None
        # a started edition that was never finished is dropped when a newer one starts
        c.execute("DELETE FROM staged WHERE slug=? AND name=? AND edition<>?", (slug, name, edition))
        c.execute(
            "INSERT OR REPLACE INTO staged(slug,name,kind,edition,bytes,taken_at,taken_ts)"
            " VALUES (?,?,?,?,?,?,?)", (slug, name, kind, edition, size, iso, ts))
        rows = {r["kind"]: r for r in c.execute(
            "SELECT * FROM staged WHERE slug=? AND name=? AND edition=?", (slug, name, edition))}
        if set(rows) != set(KINDS):
            return False, None
        # Rows can outlive their files after a crash or a sweep by an older server.
        missing = []
        for part, row in rows.items():
            try:
                info = photo_path(photos_dir, slug, part, name, edition).lstat()
            except FileNotFoundError:
                missing.append(part)
            else:
                if not stat.S_ISREG(info.st_mode) or info.st_size != row["bytes"]:
                    missing.append(part)
        if missing:
            c.executemany("DELETE FROM staged WHERE slug=? AND name=? AND kind=? AND edition=?",
                          [(slug, name, part, edition) for part in missing])
            return False, None
        old = c.execute("SELECT edition FROM photos WHERE slug=? AND name=?", (slug, name)).fetchone()
        when = next((r for r in rows.values() if r["taken_ts"] is not None), None)
        c.execute(
            "INSERT INTO photos(slug,name,taken_at,taken_ts,full_bytes,view_bytes,thumb_bytes,edition)"
            " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(slug,name) DO UPDATE SET"
            " full_bytes=excluded.full_bytes, view_bytes=excluded.view_bytes,"
            " thumb_bytes=excluded.thumb_bytes, edition=excluded.edition,"
            " taken_at=COALESCE(excluded.taken_at, taken_at),"
            " taken_ts=COALESCE(excluded.taken_ts, taken_ts)",
            (slug, name, when["taken_at"] if when else None, when["taken_ts"] if when else None,
             rows["full"]["bytes"], rows["view"]["bytes"], rows["thumb"]["bytes"], edition))
        c.execute("DELETE FROM staged WHERE slug=? AND name=?", (slug, name))
        return True, (old["edition"] or "") if old else None

    def clear_edition(self, slug: str, name: str) -> None:
        with self.conn() as c:
            c.execute("UPDATE photos SET edition=NULL WHERE slug=? AND name=?", (slug, name))
            c.execute("DELETE FROM staged WHERE slug=? AND name=?", (slug, name))

    def editions(self, slug: str) -> dict[str, str | None]:
        """Photo name -> the edition that is shown (None: the plain files)."""
        with self.conn() as c:
            return {r["name"]: r["edition"] for r in c.execute(
                "SELECT name, edition FROM photos WHERE slug=?", (slug,))}

    def delete_photo(self, slug: str, name: str) -> bool:
        with self.conn() as c:
            c.execute("DELETE FROM staged WHERE slug=? AND name=?", (slug, name))
            return c.execute("DELETE FROM photos WHERE slug=? AND name=?", (slug, name)).rowcount > 0

    def used_bytes(self) -> int:
        with self.conn() as c:
            return c.execute(f"SELECT COALESCE(SUM({_TOTAL}),0) FROM photos").fetchone()[0]

    def gallery_count(self, today: str) -> int:
        with self.conn() as c:
            return c.execute("SELECT COUNT(*) FROM galleries WHERE deleted_at IS NULL AND expires_on >= ?",
                             (today,)).fetchone()[0]
