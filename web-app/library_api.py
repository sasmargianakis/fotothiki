"""Private, single-worker catalogue. Never accept a storage address from the browser."""
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path

from flask import abort, request
from fotothiki.core.storagesync.viewer import ViewerReader
from fotothiki.core.storagesync.viewer_cache import ViewerCache
from phone_viewer import Session, _open as _open_login


def _open(data):
    """The same connections as the phone, or SFTP with a key made for this server alone (``key`` and ``known_hosts``)."""
    if data.get("kind") != "sftp" or "key" not in data:
        return _open_login(data)
    import paramiko
    from fotothiki.core.storage.sftp import SftpStorage, _BadKey

    class KeySftp(SftpStorage):
        def _load_key(self):  # stays in memory, never in a file
            for kind in (paramiko.Ed25519Key, paramiko.RSAKey):
                try:
                    return kind.from_private_key(io.StringIO(data["key"]))
                except Exception:
                    pass
            raise _BadKey() from None

    known = data["known_hosts"].strip() + "\n"
    hosts = Path(tempfile.gettempdir()) / ("known_hosts-" + hashlib.sha256(known.encode()).hexdigest())
    if not hosts.exists():
        fresh = hosts.with_name(f"{hosts.name}.{os.getpid()}")
        fresh.write_text(known)
        fresh.replace(hosts)
    return KeySftp(data["server"], int(data["port"]), data["user"], data["folder"], "", str(hosts))


class Library(Session):
    def __init__(self, root, storage):
        super().__init__(root, lambda identity: ViewerCache(root / "cache", root, identity))
        self.references = {}
        self.raw = storage
        if self.catalogue.library_id and os.getenv("LIBRARY_ID", self.catalogue.library_id) != self.catalogue.library_id:
            raise ValueError("Use a fresh volume for a different library")
        self.reader = ViewerReader(storage, self.catalogue.library_id or os.getenv("LIBRARY_ID"))
        self.store = self.reader
        self.photos = {}
        self.refresh()
        if self.cache is None:
            self.cache = self.factory(self.reader.library_id)
        self.cache.configure(limit=int(os.getenv("CACHE_BYTES", "2000000000")))

    def refresh(self):
        self.catalogue.refresh(self.reader)
        self.photos = {}

    def close(self):
        self.store = self.raw
        super().close()


def open_library(root):
    config = json.loads(os.environ["STORAGE_JSON"])
    if config.get("existing") or config.get("kind") not in {"sftp", "s3", "webdav"}:
        raise ValueError("Invalid storage configuration")
    if not os.getenv("LIBRARY_ID"):
        raise ValueError("Pin LIBRARY_ID first")
    return Library(root, _open(config))


def photo(lib, path):
    if not isinstance(path, str) or not path:
        abort(400)
    if path not in lib.photos:
        lib.browse(path.rpartition("/")[0])
    item = lib.photos.get(path)
    if not item or item.conflict or item.edits is None:
        abort(409)
    return item
