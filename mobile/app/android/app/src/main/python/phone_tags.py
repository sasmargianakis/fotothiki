"""Explicit phone writes. Never run a library scan, a sync plan or a device join."""
import io
import json
import sqlite3
import time
from pathlib import Path, PurePosixPath

from fotothiki.core import sidecar, tagnames
from fotothiki.core.legacy import SIDECAR_DIR
from fotothiki.core.storagesync import layout, records
from fotothiki.core.storagesync.viewer import ViewerReader


def document(photo):
    if photo.conflict or photo.edits is None:
        raise ValueError("Unresolved photo or settings.")
    data = json.loads(photo.settings) if photo.settings is not None else {"version": sidecar.VERSION}
    if not isinstance(data, dict) or not isinstance(data.get("tags", []), list):
        raise ValueError("Invalid settings.")
    return data


class Tags:
    def __init__(self, directory, catalogue):
        self.catalogue = catalogue
        self.enabled = False  # consent is scoped to this session
        self.db = sqlite3.connect(directory / "changes.sqlite")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS publishing (path TEXT PRIMARY KEY, digest TEXT);
            CREATE TABLE IF NOT EXISTS writer (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS queue (
                path TEXT PRIMARY KEY, fingerprint TEXT, base TEXT, payload BLOB, started INTEGER DEFAULT 0
            );
        """)
        with self.db:
            self.db.execute("INSERT INTO writer SELECT ? WHERE NOT EXISTS (SELECT 1 FROM writer)",
                            (layout.new_device_id(),))
        self.device, = self.db.execute("SELECT id FROM writer").fetchone()

    def require(self):
        if not self.enabled:
            raise PermissionError("Read only.")

    def pending(self):
        return [r[0] for r in self.db.execute("SELECT path FROM queue ORDER BY path")]

    def _values(self, photo):
        if self.db.execute("SELECT 1 FROM publishing WHERE path=?", (photo.path,)).fetchone():
            raise ValueError("Retry pending photo publication first.")
        data = document(photo)
        row = self.db.execute("SELECT fingerprint,base,payload,started FROM queue WHERE path=?", (photo.path,)).fetchone()
        if row:
            fingerprint, base, payload, started = row
            if started or (fingerprint, base) != (photo.fingerprint, photo.settings_hash):
                raise ValueError("Retry pending changes or resolve the conflict first.")
            data = json.loads(payload)
        return data

    def groups(self):
        """One pass over the local catalogue for both indexes, including queued tags."""
        from fotothiki.core.facetags import FaceTag

        revision = (self.catalogue.revision, self.db.total_changes)
        if getattr(self, "_revision", None) == revision:
            return self._groups
        pending = set(self.pending())
        groups = {"Tags": {}, "People": {}}
        for photo in self.catalogue.subtree():
            if photo.conflict or (not photo.settings and photo.path not in pending):
                continue
            try:
                data = self._values(photo) if photo.path in pending else document(photo)
            except ValueError:
                # A pending publication may block editing. Keep the synced names visible.
                try:
                    data = document(photo)
                except ValueError:
                    continue
            faces = data.get("faces")
            names = []
            if isinstance(faces, list):
                for entry in faces:
                    face = FaceTag.from_dict(entry)
                    if face and face.name and not face.hidden:
                        names.append(face.name)
            for section, labels in (("Tags", tagnames.unique(sidecar.tags_of(data))), ("People", names)):
                seen = set()
                for label in labels:
                    key = label.casefold()
                    if key not in seen:
                        groups[section].setdefault(key, (label, []))[1].append(photo)
                        seen.add(key)
        self._revision, self._groups = revision, groups
        return groups

    def names(self, photos):
        return json.dumps(tagnames.unique(tag for p in photos for tag in sidecar.tags_of(self._values(p))))

    def queue(self, photos, add, remove):
        self.require()
        removed = {tagnames.key(name) for name in remove}
        with self.db:
            for photo in photos:
                data = self._values(photo)
                old = sidecar.tags_of(data)
                tags = tagnames.unique([name for name in old if tagnames.key(name) not in removed] + add)
                if old == tags:
                    continue
                if tags:
                    data["tags"] = tags
                else:
                    data.pop("tags", None)  # a version-only sidecar, never a deletion
                payload = json.dumps(data, indent=2).encode()
                if len(payload) > records.MAX_INLINE:
                    raise ValueError("Settings too large.")
                self.db.execute("INSERT OR REPLACE INTO queue(path,fingerprint,base,payload) VALUES(?,?,?,?)",
                                (photo.path, photo.fingerprint, photo.settings_hash, payload))

    def publish(self, store, only_path=None):
        self.require()
        if not self.pending():
            return 0
        reader = ViewerReader(store, self.catalogue.library_id)
        self.catalogue.refresh(reader)
        folder = None
        n = None
        for path, fingerprint, base, payload in self.db.execute(
            "SELECT path,fingerprint,base,payload FROM queue ORDER BY path"
        ).fetchall():
            if only_path is not None and path != only_path:
                continue
            parent = path.rpartition("/")[0]
            if parent != folder:
                folder = parent
                photos = {p.path: p for p in self.catalogue.photos(folder)}
            photo = photos.get(path)
            if not photo or photo.conflict or photo.fingerprint != fingerprint:
                continue
            digest = records.content_hash(payload)
            if photo.settings_hash != digest:
                if photo.settings_hash != base:
                    continue
                result = self.write_settings(store, reader, photo, payload, n, batch=True)
                if result is None:
                    continue
                n = result
            with self.db:
                self.db.execute("DELETE FROM queue WHERE path=?", (path,))
        if n is not None:
            self.catalogue.refresh(reader)
        return len(self.pending()) if only_path is None else int(only_path in self.pending())

    def write_settings(self, store, reader, photo, payload, n=None, *, batch=False):
        self.require()
        path, base = photo.path, photo.settings_hash
        digest = records.content_hash(payload)
        # Derive the only allowed target from a verified catalogue photo.
        target = str(PurePosixPath(path).parent / SIDECAR_DIR / (PurePosixPath(path).name + ".json"))
        entry = store.stat(target)
        if entry and (entry.is_dir or entry.stamp is None or entry.size > records.MAX_INLINE):
            return None
        current = records.content_hash(b"".join(reader.read(target))) if entry else ""
        if current not in (base, digest):
            return None
        with self.db:
            if batch:
                self.db.execute("UPDATE queue SET started=1 WHERE path=?", (path,))
            else:
                self.db.execute("INSERT OR REPLACE INTO publishing VALUES (?,?)", (path, digest))
        stamp = entry.stamp if entry else None
        if current != digest:
            stamp = store.write(target, io.BytesIO(payload), len(payload),
                                only_if_absent=entry is None, only_if_stamp=stamp)
        seen, prev = self.catalogue.history(target)
        previous = seen.pop(self.device, 0)
        n = (previous if n is None else n) + 1
        now = time.time()
        change = records.Record(records.make_id(self.device, n, 1), target, records.FILE,
                                hash=digest, size=len(payload), mtime=now, at=now, prev=prev,
                                stamp=stamp, inline=payload.decode())
        log = records.encode(records.Header(self.device, n, seen, now), [change])
        store.write(layout.log_file(self.device, n), io.BytesIO(log), len(log), only_if_absent=True)
        return n
