"""The viewer must not write even a temporary probe or an acknowledgement."""

import io
from unittest.mock import Mock

import pytest
from storagesync_devices import Device

from fotothiki.core.storage.base import NotFound, Offline, Storage
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout, records
from fotothiki.core.storagesync.viewer import ViewerReader


def guard(storage, monkeypatch):
    """Count even rejected attempts, including methods MemoryStorage inherits as no-ops."""
    blocked = Mock(side_effect=AssertionError("viewer attempted a storage mutation"))
    for name in dir(Storage):
        if not name.startswith("_") and name not in {"stat", "list", "read", "close"}:
            if callable(getattr(Storage, name)):
                monkeypatch.setattr(storage, name, blocked)
    monkeypatch.setattr(storage, "check_abilities", blocked, raising=False)
    storage.calls.clear()
    return blocked


def test_browse_and_reconnect_without_registering_or_writing(tmp_path, monkeypatch):
    storage = MemoryStorage()
    desktop = Device(tmp_path, "desktop", storage).join()
    photo = "trip/sea.jpg"
    desktop.write(photo, b"photo")
    desktop.sync()
    thumb = layout.thumb_file(records.content_hash(b"photo"))
    storage.write(thumb, io.BytesIO(b"thumb"), 5)
    before = storage.snapshot()
    blocked = guard(storage, monkeypatch)

    reader = ViewerReader(storage, None)
    assert reader.library_id == desktop.state.library
    assert storage.calls == [("read", (layout.FORMAT_FILE,))]
    list(reader.records(indexes=True))
    assert storage.calls[-1] == ("list", (layout.INDEX,))
    paths = []
    for entry in reader.records():
        _, changes = records.decode(b"".join(reader.read(entry.path)))
        paths.extend(change.path for change in changes)
    assert photo in paths
    assert b"".join(reader.read(thumb)) == b"thumb"
    assert all(args[0] != photo for _, args in storage.calls)
    with pytest.raises(NotFound):
        b"".join(reader.read("missing.jpg"))

    storage.faults.drop_read_after = 2
    with pytest.raises(Offline):
        ViewerReader(storage, reader.library_id)
    again = ViewerReader(storage, reader.library_id)
    assert b"".join(again.read(photo)) == b"photo"
    with pytest.raises(layout.LayoutError, match="different library"):
        ViewerReader(storage, "another-library")
    blocked.assert_not_called()
    assert storage.snapshot() == before


@pytest.mark.parametrize("data, error", [
    (None, NotFound),
    (b"bad format", layout.LayoutError),
    (layout.FormatInfo("a" * 32, "", layout.FORMAT + 1).encode(), layout.NewerFormat),
])
def test_never_initialise_or_repair_storage(monkeypatch, data, error):
    storage = MemoryStorage()
    if data is not None:
        storage.write(layout.FORMAT_FILE, io.BytesIO(data), len(data))
    blocked = guard(storage, monkeypatch)
    with pytest.raises(error):
        ViewerReader(storage, None)
    blocked.assert_not_called()
    assert storage.calls == [("read", (layout.FORMAT_FILE,))]


def test_guard_catches_a_normal_sync_join_on_empty_storage(tmp_path, monkeypatch):
    storage = MemoryStorage()
    blocked = guard(storage, monkeypatch)
    with pytest.raises(AssertionError, match="viewer attempted"):
        Device(tmp_path, "writer", storage).join()
    blocked.assert_called_once()
    assert blocked.call_args.args[0] == layout.FORMAT_FILE
    assert storage.snapshot() == {}
