"""Capabilities for one selected photo. Never expose a general-purpose storage API."""
import io
import json
from contextlib import contextmanager
from pathlib import Path

from fotothiki.core.legacy import SIDECAR_DIR
from fotothiki.core.storagesync import derivatives, layout, records
from fotothiki.core.storage.base import clean_path
from fotothiki.core.library import is_image


def settings_path(path):
    return str(Path(path).parent / SIDECAR_DIR / (Path(path).name + ".json"))


class SettingsOnly:
    def __init__(self, lib, item):
        self.item = item
        self.device = lib.tags.device
        self.target = settings_path(item.path)
        self.storage = lib.raw
        self.read = lib.raw.read
        self.stat = lib.raw.stat
        self.list = lib.raw.list
        self.derivatives = set()
        data, folder = lib.drafts.get(item)
        if folder:
            self.derivatives.update(derivatives.names(Path(item.path), item.fingerprint, data)[:2])

    def validate_log(self, path, data):
        header, changes = records.decode(data)
        if (header.kind != records.LOG or header.device != self.device or len(changes) != 1
                or path != layout.log_file(self.device, header.number)):
            raise PermissionError
        change = changes[0]
        if (change.kind != records.FILE or change.path != self.target or change.moved_from
                or change.moved_to or not change.inline):
            raise PermissionError

        payload = change.inline.encode()
        if (len(payload) != change.size or len(payload) > records.MAX_INLINE
                or records.content_hash(payload) != change.hash):
            raise PermissionError
        # Also covers a retry after the sidecar write succeeded but the log did not.
        entry = self.stat(self.target)
        if not entry or entry.is_dir or entry.size != len(payload):
            raise PermissionError
        offset = 0
        for chunk in self.read(self.target):
            if payload[offset:offset+len(chunk)] != chunk:
                raise PermissionError
            offset += len(chunk)
        if offset != len(payload):
            raise PermissionError

    def write(self, path, stream, size, *, only_if_absent=False, only_if_stamp=None):
        if clean_path(path) != path:
            raise PermissionError
        if path == self.target:
            if size > records.MAX_INLINE or not (only_if_absent or only_if_stamp is not None):
                raise PermissionError
            data = stream.read()
            if len(data) != size or not isinstance(json.loads(data), dict):
                raise PermissionError
            stream = io.BytesIO(data)
        elif not only_if_absent:
            raise PermissionError
        elif path.startswith(layout.LOG + "/"):
            data = stream.read()
            self.validate_log(path, data)
            stream = io.BytesIO(data)
        elif path not in self.derivatives:
            raise PermissionError
        return self.storage.write(path, stream, size, only_if_absent=only_if_absent, only_if_stamp=only_if_stamp)


@contextmanager
def writing(lib, item):
    if (item.conflict or item.edits is None or not is_image(Path(item.path))
            or clean_path(item.path) != item.path or any(p.startswith(".") for p in item.path.split("/"))):
        raise PermissionError
    lib.store = SettingsOnly(lib, item)
    lib.editing(True)
    try:
        yield
    finally:
        lib.editing(False)
        lib.store = lib.reader
        lib.photos = {}
