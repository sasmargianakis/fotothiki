"""One-way camera imports. Run on the viewer worker, with a freshly connected session."""
import hashlib
import io
import json
import tempfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

from fotothiki.core import library
from fotothiki.core.storage.base import NotFound, clean_path
from fotothiki.core.storagesync import derivatives, layout, records, scan

VIDEOS = {".mp4", ".mov", ".m4v", ".webm", ".3gp", ".mkv"}


def destination(name, taken):
    if (not name or name.startswith(".") or any(c in name for c in "/\\:") or
            not scan.is_synced(name) or not (library.is_image(Path(name)) or Path(name).suffix.lower() in VIDEOS)):
        raise ValueError("Invalid camera file name.")
    day = datetime.fromtimestamp(taken).strftime("%d-%m-%Y")
    return clean_path(f"Mobile/{day}/{name}")


class VerificationError(IOError):
    pass


def _step(report, name, done, total):
    """Tell the page where the file in hand is. Showing progress never affects an upload."""
    if report is not None:
        try:
            report.step(name, done, total)
        except Exception:
            pass


def verify(store, target, digest, report=None, size=0):
    check = hashlib.sha256()
    done = 0
    _step(report, "checking", done, size)
    for chunk in store.read(target):
        check.update(chunk)
        done += len(chunk)
        _step(report, "checking", done, size)
    if check.hexdigest() != digest:
        raise VerificationError("Stored bytes differ.")


class Uploads:
    def __init__(self, session):
        self.catalogue = session.catalogue
        self.store = session.store
        self.db = session.tags.db
        self.library = self.catalogue.library_id
        if not self.library or not session.reader or session.reader.library_id != self.library:
            raise ValueError("Connect to the library first.")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS camera_writer(library TEXT PRIMARY KEY, device TEXT);
            CREATE TABLE IF NOT EXISTS imports(
                library TEXT, digest TEXT, target TEXT, done INTEGER, PRIMARY KEY(library,digest));
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO camera_writer VALUES(?,?)", (self.library, layout.new_device_id()))
        self.device, = self.db.execute("SELECT device FROM camera_writer WHERE library=?", (self.library,)).fetchone()
        self.seen, _ = self.catalogue.history("Mobile")
        self.number = self.seen.pop(self.device, 0)
        self.paths = {}
        self.originals = {}
        for path, kind, digest in self.catalogue.import_inventory():
            if kind == records.FILE:
                self.originals.setdefault(digest, []).append(path)
            if path.casefold().split("/", 1)[0] == "mobile":
                self.paths.setdefault(scan.fold(path), set()).add((path, kind))
        self.uncertain = False

    def choose(self, path, digest):
        for i in range(100):
            candidate = path if not i else str(PurePosixPath(path).with_stem(f"{PurePosixPath(path).stem}-{digest[:10]}-{i}"))
            if scan.fold(candidate) not in self.paths and self.store.stat(candidate) is None:
                return candidate
        raise ValueError("No unused file name.")

    def previews(self, local, digest):
        from phone_editor import display_webp

        if not library.is_image(local):
            return
        present = set()
        for key in derivatives.names(local, digest, None):
            entry = self.store.stat(key)
            if entry:
                if entry.is_dir or not entry.size:
                    raise ValueError("Invalid preview on storage.")
                present.add(key)

        def encode(image):
            with tempfile.TemporaryDirectory(dir=local.parent) as temp:
                path = Path(temp) / "display.webp"
                display_webp(image, path)
                return path.read_bytes()

        images = derivatives.generate(local, digest, None, present, encode_display=encode)
        for key, data in images.items():
            self.store.write(key, io.BytesIO(data), len(data), only_if_absent=True)

    def upload(self, local, name, taken, report=None):
        if self.uncertain:
            raise IOError("Reconnect after interrupted publication.")
        local = Path(local)
        path = destination(name, taken)
        digest, size, _ = scan.fingerprint(local)
        if local.suffix.lower() != Path(name).suffix.lower():
            raise ValueError("Unexpected file extension.")
        if not size:
            raise ValueError("Empty file.")
        key = self.library, digest
        row = self.db.execute("SELECT target,done FROM imports WHERE library=? AND digest=?", key).fetchone()
        if row and row[1]:
            return "duplicate"
        if digest in self.originals:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?,1)", (*key, path))
            return "duplicate"
        target = row[0] if row else self.choose(path, digest)
        if scan.fold(target) in self.paths:
            raise ValueError("Pending target changed on another device.")
        folders = []
        for folder in ("Mobile", target.rpartition("/")[0]):
            existing = self.paths.get(scan.fold(folder))
            if existing and existing != {(folder, records.FOLDER)}:
                raise ValueError("Resolve the destination on desktop.")
            if not existing:
                folders.append(folder)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO imports VALUES(?,?,?,0)", (*key, target))
        _step(report, "preparing", 0, size)
        self.previews(local, digest)
        entry = self.store.stat(target)
        if not entry:
            offset = self.store.resume_offset(digest, target, size)
            watch = {}
            if report is not None:
                _step(report, "sending", offset, size)  # the speed counts from here, not the bytes kept
                watch["progress"] = lambda done: _step(report, "sending", done, size)
            with local.open("rb") as stream:
                stream.seek(offset)
                stamp = self.store.write(target, stream, size, only_if_absent=True, resume_key=digest, **watch)
        elif row and not entry.is_dir and entry.size == size:
            stamp = entry.stamp
        else:
            raise ValueError("Destination occupied.")
        verify(self.store, target, digest, report, size)
        now = time.time()
        n = self.number + 1
        changes = [records.Record(records.make_id(self.device, n, i), folder, records.FOLDER, at=now)
                   for i, folder in enumerate(folders, 1)]
        changes.append(records.Record(records.make_id(self.device, n, len(changes)+1), target, records.FILE,
                                      hash=digest, size=size, mtime=taken, at=now, stamp=stamp))
        payload = records.encode(records.Header(self.device, n, self.seen, now), changes)
        self.uncertain = True
        log = layout.log_file(self.device, n)
        self.store.write(log, io.BytesIO(payload), len(payload), only_if_absent=True)
        verify(self.store, log, records.content_hash(payload))
        self.number = n
        for record in changes:
            self.paths[scan.fold(record.path)] = {(record.path, record.kind)}
        self.originals.setdefault(digest, []).append(target)
        with self.db:
            self.db.execute("UPDATE imports SET done=1 WHERE library=? AND digest=?", key)
        self.uncertain = False
        return "verified"


class CameraBatch:
    """Skip unchanged MediaStore rows locally. Only content hashes decide a new import."""
    def __init__(self, context):
        import os
        import phone
        from phone_tags import Tags
        from fotothiki.core.storagesync.catalogue import Catalogue

        private = Path(str(context.getFilesDir()))
        os.environ["FOTOTHIKI_CONFIG_DIR"] = str(private / "config")
        phone.use_logins()
        self.catalogue = Catalogue(private / "viewer")
        self.tags = Tags(private / "viewer", self.catalogue)
        self.store = self.reader = self.batch = None
        self.tags.db.execute("CREATE TABLE IF NOT EXISTS camera_media (library TEXT, media TEXT, "
                             "PRIMARY KEY(library, media))")

        self.tags.db.execute("""CREATE TABLE IF NOT EXISTS phone_checks(
            library TEXT, media TEXT, state TEXT, checked INTEGER, review TEXT,
            PRIMARY KEY(library, media))""")

    def snapshot(self):
        library = self.catalogue.library_id
        rows = {key: ["recorded", 0, ""] for key, in self.tags.db.execute(
            "SELECT media FROM camera_media WHERE library=?", (library,))}
        rows.update({key: [state, at, review] for key, state, at, review in self.tags.db.execute(
            "SELECT media,state,checked,review FROM phone_checks WHERE library=?", (library,))})
        return json.dumps(rows)

    def remember(self, media, state, review=""):
        if media and self.catalogue.library_id:
            with self.tags.db:
                self.tags.db.execute("INSERT OR REPLACE INTO phone_checks VALUES(?,?,?,?,?)",
                                     (self.catalogue.library_id, media, state, int(time.time()), review))

    def known(self, media):
        return bool(media and self.tags.db.execute(
            "SELECT 1 FROM camera_media WHERE library=? AND media=?", (self.catalogue.library_id, media)
        ).fetchone())

    def attempt(self, *args):
        # Only fixed codes cross the UI boundary. Transport messages may contain credentials.
        try:
            return self.upload(*args)
        except VerificationError:
            return "mismatch"
        except TimeoutError:
            return "timeout"
        except PermissionError:
            return "denied"
        except ValueError:
            return "invalid"
        except Exception:
            return "storage"

    def upload(self, local, name, taken, media, report=None):
        try:
            return self._upload(local, name, taken, media, report)
        except Exception:
            # Publication may have reached storage. Rediscover the log and sequence
            # before another attempt, even if closing the broken socket fails.
            self.disconnect()
            raise

    def disconnect(self):
        store = self.store
        self.store = self.reader = self.batch = None
        if store is not None:
            try:
                store.close()
            except Exception:
                pass

    def connect(self):
        from phone_viewer import LOGIN, _open
        from fotothiki.core import secrets
        from fotothiki.core.storagesync.viewer import ViewerReader

        if self.batch is None:
            login = secrets.get_secret(LOGIN)
            if not login or not self.catalogue.library_id:
                raise ValueError("No saved library.")
            self.store = _open(json.loads(login))
            self.reader = ViewerReader(self.store, self.catalogue.library_id)
            self.catalogue.refresh(self.reader)
            self.batch = Uploads(self)

    def check_original(self, local, media, review, report=None):
        """Read only. Never count an upload receipt, tombstone or cached preview as proof."""
        try:
            result = self._compare(local, report)
        except Exception:
            self.disconnect()
            result = "storage"
        self.remember(media, result, review if result == "verified" else "")
        return result

    def _compare(self, local, report):
        self.connect()
        digest, size, _ = scan.fingerprint(Path(local))
        if not size:
            return "invalid"
        candidates = self.batch.originals.get(digest, ())
        for target in candidates:
            try:
                verify(self.store, target, digest, report, size)
            except (VerificationError, NotFound, FileNotFoundError):
                continue
            return "verified"
        return "mismatch" if candidates else "missing"

    def _upload(self, local, name, taken, media, report):
        self.connect()
        result = self.batch.upload(local, name, taken, report)
        if media:
            self.remember(media, result)
            with self.tags.db:
                self.tags.db.execute("INSERT OR IGNORE INTO camera_media VALUES(?,?)",
                                     (self.catalogue.library_id, media))
        return result

    def close(self):
        try:
            self.disconnect()
        finally:
            self.tags.db.close()
            self.catalogue.close()
