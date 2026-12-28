"""Viewer copies only, owned by a single worker. Never pass a photo folder as a root.

Android may discard cacheDir at any time. The catalogue, offline groups and any
pending editor work live separately in filesDir. Only hashed names created here
are eligible for eviction. Remote access is restricted to ViewerReader.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .. import fsutil
from ..library import is_raw
from ..storage.base import Offline
from . import layout
from .catalogue import Catalogue, Photo
from .viewer import ViewerReader

class InvalidPreview(ValueError):
    """An incomplete or malformed viewing copy."""


GB = 1_000_000_000
LIMITS_GB = (1, 5, 10, 25, 50)
ALL_THUMBNAILS = "all-thumbnails"


def _forget(path) -> None:
    """Remove a file of this app's own, when it is there (what ``Path.unlink(missing_ok=True)`` does)."""
    try:
        fsutil.remove_file(path)
    except FileNotFoundError:
        pass


@dataclass(frozen=True)
class Usage:
    thumbnails: int
    displays: int
    editing: int
    offline: int

    @property
    def cached(self) -> int:
        return self.thumbnails + self.displays + self.editing


def _remote(photo: Photo, kind: str) -> str:
    if photo.conflict or not layout.is_hash(photo.fingerprint):
        raise ValueError("This photo has no agreed version.")
    if kind == "original":
        return photo.path
    if kind == "raw" and is_raw(Path(photo.path)):
        return layout.preview_file(photo.fingerprint)
    code = photo.edits
    if code is None:
        raise ValueError("The photo's edits aren't available yet.")
    if kind == "thumb":
        return layout.thumb_file(photo.fingerprint, code)
    if kind == "display":
        return layout.display_file(photo.fingerprint, code)
    raise ValueError("Unknown viewing copy.")


class ViewerCache:
    def __init__(self, cache_dir: Path, files_dir: Path, library_id: str,
                 wifi: Callable[[], bool] | None = None):
        if not layout.is_library_id(library_id):
            raise ValueError("Invalid library id.")
        self.library_id = library_id
        self._wifi = wifi or (lambda: False)
        self.cache = Path(cache_dir) / "viewer-v1"
        self.offline = Path(files_dir) / "viewer-offline-v1"
        for folder in (self.cache, self.offline):
            folder.mkdir(parents=True, exist_ok=True)
            if fsutil.is_link(folder):
                raise ValueError("Viewer folders must be private directories.")
        self.db = sqlite3.connect(Path(files_dir) / "viewer-cache-v1.sqlite")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS options (id INTEGER PRIMARY KEY, budget INTEGER, wifi INTEGER);
            INSERT OR IGNORE INTO options VALUES (1, 25000000000, 1);
            CREATE TABLE IF NOT EXISTS copies (
                key TEXT PRIMARY KEY, kind TEXT, bytes INTEGER, touched INTEGER, pinned INTEGER
            );
            CREATE INDEX IF NOT EXISTS lru ON copies(pinned, touched);
            CREATE TABLE IF NOT EXISTS pins (
                library TEXT, label TEXT, key TEXT, PRIMARY KEY(library, label, key)
            );
            CREATE INDEX IF NOT EXISTS by_key ON pins(key);
        """)
        self.limit, self.wifi_only = self.db.execute("SELECT budget, wifi FROM options WHERE id=1").fetchone()
        self.tick = self.db.execute("SELECT coalesce(max(touched),0) FROM copies").fetchone()[0]
        self._reconcile()

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _transaction(self):
        # A failed rename or full disk can roll SQL back after a file was evicted.
        # Keep the byte counter consistent with the rows until the next lookup/reconcile.
        try:
            with self.db:
                yield
        except (OSError, sqlite3.Error):
            self._used = self.db.execute("SELECT coalesce(sum(bytes),0) FROM copies WHERE pinned=0").fetchone()[0]
            raise

    def _key(self, photo: Photo, kind: str) -> str:
        name = _remote(photo, kind)
        identity = photo.fingerprint if kind == "original" else name
        return hashlib.sha256(f"{self.library_id}/{kind}/{identity}".encode()).hexdigest()

    def _file(self, key: str, pinned: bool) -> Path:
        if not layout.is_hash(key):
            raise ValueError("Invalid cache key.")
        return (self.offline if pinned else self.cache) / key

    def _reconcile(self) -> None:
        """Recover from Android eviction or a process killed between rename and commit."""
        known = {key: (size, pin) for key, size, pin in self.db.execute("SELECT key, bytes, pinned FROM copies")}
        self._used = 0
        with self._transaction():
            for pinned, folder in enumerate((self.cache, self.offline)):
                folder.mkdir(parents=True, exist_ok=True)
                with os.scandir(folder) as entries:
                    for entry in entries:
                        key = entry.name
                        if key.startswith("fetch-") and key.endswith(".part"):
                            _forget(Path(entry.path))
                        if not layout.is_hash(key):
                            continue
                        try:
                            size = entry.stat(follow_symlinks=False).st_size
                        except FileNotFoundError:
                            continue
                        if known.get(key) == (size, pinned) and entry.is_file(follow_symlinks=False):
                            del known[key]
                            if not pinned:
                                self._used += size
                        elif not entry.is_dir(follow_symlinks=False):
                            _forget(Path(entry.path))
            self.db.executemany("DELETE FROM copies WHERE key=?", ((k,) for k in known))
            self._trim(self.limit)

    def usage(self) -> Usage:
        self._reconcile()
        sizes = dict(self.db.execute("SELECT kind, sum(bytes) FROM copies WHERE pinned=0 GROUP BY kind"))
        offline = self.db.execute("SELECT coalesce(sum(bytes),0) FROM copies WHERE pinned=1").fetchone()[0]
        return Usage(sizes.get("thumb", 0), sizes.get("display", 0),
                     sizes.get("original", 0) + sizes.get("raw", 0), offline)

    def configure(self, *, limit: int | None = None, wifi_only: bool | None = None) -> None:
        """Positive byte limits also allow custom budgets."""
        budget = self.limit if limit is None else limit
        if type(budget) is not int or not 0 < budget < 2**63:
            raise ValueError("Invalid cache limit.")
        wifi = self.wifi_only if wifi_only is None else bool(wifi_only)
        with self._transaction():
            self._trim(budget)
            self.db.execute("UPDATE options SET budget=?, wifi=? WHERE id=1", (budget, wifi))
        self.limit, self.wifi_only = budget, wifi

    def _trim(self, target: int) -> None:
        while self._used > target:
            key, size = self.db.execute(
                "SELECT key, bytes FROM copies WHERE pinned=0 ORDER BY touched LIMIT 1"
            ).fetchone()
            _forget(self._file(key, False))
            self.db.execute("DELETE FROM copies WHERE key=?", (key,))
            self._used -= size

    def clear(self) -> None:
        with self._transaction():
            self._trim(0)

    def lookup(self, photo: Photo, kind: str) -> Path | None:
        """A missing file is a cache miss, never a library change."""
        key = self._key(photo, kind)
        row = self.db.execute("SELECT bytes, pinned FROM copies WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        size, pinned = row
        path = self._file(key, pinned)
        with self._transaction():
            try:
                if not fsutil.is_link(path) and path.stat().st_size == size:
                    if not pinned:
                        self.tick += 1
                        self.db.execute("UPDATE copies SET touched=? WHERE key=?", (self.tick, key))
                    return path
            except FileNotFoundError:
                pass
            _forget(path)
            self.db.execute("DELETE FROM copies WHERE key=?", (key,))
            if not pinned:
                self._used -= size
        return None

    def accept_edit(self, photo: Photo, folder: Path) -> None:
        """Reuse the just-rendered bytes locally, including existing offline selections."""
        groups = self.groups()
        for kind in ("thumb", "display"):
            self._fetch(None, photo, kind, "", folder / kind)
            for group in groups:
                if (group == "photo:" + photo.path or
                        (group.startswith("album:") and photo.path.startswith(group[6:] + "/")) or
                        (group == ALL_THUMBNAILS and kind == "thumb")):
                    self.fetch(None, photo, kind, group=group)

    def fetch(self, reader: ViewerReader | None, photo: Photo, kind: str, *, group: str = "") -> Path:
        """Pin when a group is given. Promote a cached copy without another network request."""
        return self._fetch(reader, photo, kind, group, None)

    def require_bulk_network(self):
        if self.wifi_only and not self._wifi():
            raise Offline("Waiting for Wi-Fi.")

    def _fetch(self, reader, photo, kind, group, local):
        if reader is not None and reader.library_id != self.library_id:
            raise layout.LayoutError("The cache belongs to another library.")
        key = self._key(photo, kind)
        existing = self.lookup(photo, kind)
        if existing and (not group or existing.parent == self.offline):
            if group:
                with self._transaction():
                    self._pin(group, key)
            return existing
        target = self._file(key, bool(group))
        target.parent.mkdir(parents=True, exist_ok=True)
        if not existing and reader is None and local is None:
            raise Offline("This copy is not on the phone.")
        if not existing and group:
            self.require_bulk_network()
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix="fetch-", suffix=".part", delete=False) as out:
            temp = Path(out.name)
        try:
            if existing or local:
                source = existing or local
                expected = source.stat().st_size
                shutil.copyfile(source, temp)
                size = temp.stat().st_size
                if size != expected:
                    raise ValueError("The cached copy changed during the transfer.")
            else:
                size = self._download(reader, photo, kind, temp, bool(group))
            with self._transaction():
                if not group:
                    self._trim(self.limit - size)
                fsutil.replace(temp, target)
                self.tick += 1
                self.db.execute("INSERT OR REPLACE INTO copies VALUES (?,?,?,?,?)",
                                (key, kind, size, self.tick, bool(group)))
                if group:
                    self._pin(group, key)
            if existing:
                self._used -= size
                _forget(existing)
            elif not group:
                self._used += size
            return target
        finally:
            _forget(temp)

    def _download(self, reader: ViewerReader, photo: Photo, kind: str, temp: Path, pinned: bool) -> int:
        digest = hashlib.sha256()
        size = 0
        with temp.open("wb") as stream:
            for chunk in reader.read(_remote(photo, kind)):
                if pinned and self.wifi_only and not self._wifi():
                    raise Offline("Waiting for Wi-Fi.")
                size += len(chunk)
                if not pinned and size > self.limit:
                    raise ValueError("This file exceeds the cache limit.")
                if kind == "original":
                    digest.update(chunk)
                stream.write(chunk)
        if kind == "display":
            with temp.open("rb") as stream:
                header = stream.read(12)
            if header[:4] != b"RIFF" or header[8:] != b"WEBP" or int.from_bytes(header[4:8], "little") + 8 != size:
                raise InvalidPreview("Incomplete display image.")
        elif kind in ("thumb", "raw"):
            with temp.open("rb") as stream:
                tail = b"\xff\xd9" if kind == "thumb" else b"IEND\xaeB`\x82"
                if size < len(tail) or stream.read(2) != (b"\xff\xd8" if kind == "thumb" else b"\x89P"):
                    raise InvalidPreview("Invalid image.")
                stream.seek(-len(tail), os.SEEK_END)
                if stream.read() != tail:
                    raise InvalidPreview("Incomplete image.")
        if not size or (kind == "original" and (size != photo.size or digest.hexdigest() != photo.fingerprint)):
            raise ValueError("Incomplete or changed photo.")
        return size

    def _pin(self, group: str, key: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO pins VALUES (?,?,?)", (self.library_id, group, key))

    def save_group(self, reader: ViewerReader | None, group: str, photos: Iterable[Photo]) -> None:
        """Retry with the same selection after interruption. Retire stale edits only on success."""
        if not group or (reader is not None and reader.library_id != self.library_id):
            raise ValueError("Choose an offline group in this library.")
        def pin(photo, kind):
            self.fetch(reader, photo, kind, group=group)
            return True

        self.pin_group(group, photos, pin)

    def pin_group(self, group: str, photos: Iterable[Photo], pin: Callable[[Photo, str], bool]) -> int:
        """A resumable caller may skip unavailable copies. Preserve old pins on partial success."""
        if not group:
            raise ValueError("Choose an offline group.")
        missing = 0
        wanted = set()
        kinds = ("thumb",) if group == ALL_THUMBNAILS else ("thumb", "display")
        for photo in photos:
            for kind in kinds:
                if pin(photo, kind):
                    wanted.add(self._key(photo, kind))
                else:
                    missing += 1
        if wanted and not missing:  # an empty or renamed folder must not silently unpin saved copies
            self._release(group, wanted)
        return missing

    def save_album(self, reader: ViewerReader, catalogue: Catalogue, folder: str) -> None:
        if catalogue.library_id != self.library_id:
            raise layout.LayoutError("The catalogue belongs to another library.")
        self.save_group(reader, "album:" + folder, catalogue.subtree(folder))

    def save_all_thumbnails(self, reader: ViewerReader, catalogue: Catalogue) -> None:
        if catalogue.library_id != self.library_id:
            raise layout.LayoutError("The catalogue belongs to another library.")
        self.save_group(reader, ALL_THUMBNAILS, catalogue.subtree())

    def groups(self) -> list[str]:
        """Persistent named selections, including partially downloaded ones."""
        return [row[0] for row in self.db.execute(
            "SELECT DISTINCT label FROM pins WHERE library=? ORDER BY label", (self.library_id,)
        )]

    def remove_offline(self, group: str) -> None:
        self._release(group, set())

    def _release(self, group: str, keep: set[str]) -> None:
        """Keep overlapping selections pinned until the last reference is removed."""
        rows = self.db.execute("SELECT key FROM pins WHERE library=? AND label=?", (self.library_id, group))
        stale = {key for key, in rows} - keep
        released = []
        with self._transaction():
            for key in stale:
                self.db.execute("DELETE FROM pins WHERE library=? AND label=? AND key=?",
                                (self.library_id, group, key))
                if not self.db.execute("SELECT 1 FROM pins WHERE key=?", (key,)).fetchone():
                    self.db.execute("DELETE FROM copies WHERE key=? AND pinned=1", (key,))
                    released.append(key)
        for key in released:
            _forget(self._file(key, True))
