"""Catalogue integration using immutable records from simulated desktop devices."""

import io

import pytest
from storagesync_devices import Device
from test_storagesync_viewer import guard

from fotothiki.core.storage.base import Offline
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import engine, layout, records as rec
from fotothiki.core.storagesync.catalogue import Album, Catalogue
from fotothiki.core.storagesync.viewer import ViewerReader
from fotothiki.core.thumbnails import edits_code


@pytest.fixture
def library(tmp_path):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.write("Trip/Coast/b.jpg", b"b", when=1700000010)
    pc.write("Trip/Coast/a.jpg", b"a", when=1700000000)
    pc.write("Trip/video.mov", b"video")
    pc.write("top.arw", b"raw")
    pc.sidecar("Trip/Coast/a.jpg", edits={"exposure": 1})
    pc.sync()
    return pc, store


def refresh(cat, store):
    cat.refresh(ViewerReader(store, cat.library_id))


def test_offline_folders_and_edited_names_without_preview_downloads(tmp_path, library, monkeypatch):
    pc, store = library
    blocked = guard(store, monkeypatch)
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    assert cat.library_id == pc.state.library
    assert all(args[0].startswith(layout.LOG + "/") or args[0] == layout.FORMAT_FILE
               for op, args in store.calls if op == "read")
    store.calls.clear()
    refresh(cat, store)
    assert [args[0] for op, args in store.calls if op == "read"] == [layout.FORMAT_FILE]
    cat.close()

    cat = Catalogue(tmp_path / "private")
    assert cat.albums() == [Album("Trip", 2)]
    assert cat.albums("Trip") == [Album("Trip/Coast", 2)]
    assert cat.photos("")[0].path == "top.arw"
    a, b = cat.photos("Trip/Coast")
    assert cat.photos("Trip/Coast", by_date=True) == [b, a]
    assert (a.path, a.fingerprint, a.size, a.mtime) == ("Trip/Coast/a.jpg", rec.content_hash(b"a"), 1, 1700000000)
    assert a.edits == edits_code(b'{"edits":{"exposure":1}}')
    assert b.edits == ""
    blocked.assert_not_called()
    cat.close()


def test_incremental_move_and_delete_do_not_depend_on_cached_images(tmp_path, library):
    pc, store = library
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    pc.move("Trip/Coast/b.jpg", "New/2026/moved.jpg")
    pc.delete("top.arw")
    pc.sync()
    refresh(cat, store)
    assert [p.path for p in cat.photos("Trip/Coast")] == ["Trip/Coast/a.jpg"]
    assert cat.photos("New/2026")[0].fingerprint == rec.content_hash(b"b")
    assert not cat.photos("")
    cat.close()


def test_refresh_is_atomic_even_after_one_complete_log(tmp_path, library):
    pc, store = library
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    for name in ("sun", "sea"):
        pc.write(name + ".jpg", name.encode())
        pc.sync()
    calls = []

    def disconnect(_number, operation, args):
        if operation == "read" and args[0].startswith(layout.LOG):
            calls.append(args[0])
            if len(calls) == 2:
                raise Offline("stopped")

    store.faults.on_call = disconnect
    with pytest.raises(Offline):
        refresh(cat, store)
    cat.close()
    cat = Catalogue(tmp_path / "private")
    assert [p.path for p in cat.photos("")] == ["top.arw"]
    store.faults.on_call = None
    refresh(cat, store)
    assert len(cat.photos("")) == 3
    with pytest.raises(layout.LayoutError):
        other = MemoryStorage()
        Device(tmp_path, "other", other).join()
        cat.refresh(ViewerReader(other, None))
    assert cat.library_id == pc.state.library
    cat.close()


def test_compaction_replaces_old_snapshot_and_keeps_incremental_tail(tmp_path, library, monkeypatch):
    pc, store = library
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    monkeypatch.setattr(engine, "INDEX_EVERY", 1)
    pc.write("second.jpg", b"new")
    pc.sync()
    for entry in list(store.list(layout.LOG, recursive=True)):
        if not entry.is_dir:
            store.delete(entry.path)
    monkeypatch.setattr(engine, "INDEX_EVERY", 100)
    pc.write("third.jpg", b"another")
    pc.sync()
    for viewer in (cat, Catalogue(tmp_path / "fresh")):
        refresh(viewer, store)
        assert [p.path for p in viewer.photos("")] == ["second.jpg", "third.jpg", "top.arw"]
        viewer.close()


def log(store, device, number, path, *, seen=None, prev=(), data=b"one"):
    rid = rec.make_id(device, number, 1)
    record = rec.Record(rid, path, rec.FILE, hash=rec.content_hash(data), size=len(data), prev=prev)
    raw = rec.encode(rec.Header(device, number, seen or {}), [record])
    store.write(layout.log_file(device, number), io.BytesIO(raw), len(raw))
    return rid


def test_conflict_and_dependency_order_and_missing_history(tmp_path):
    store = MemoryStorage()
    Device(tmp_path, "desktop", store).join()
    a, b = "a" * 16, "b" * 16
    one = log(store, a, 1, "same.jpg")
    two = log(store, b, 1, "same.jpg", data=b"two")
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    photo, = cat.photos("")
    assert photo.conflict and not photo.fingerprint and photo.edits is None
    log(store, a, 2, "same.jpg", seen={b: 2}, prev=(one, two))
    with pytest.raises(rec.BadRecords):
        refresh(cat, store)
    assert cat.photos("") == [photo]
    log(store, b, 2, "nested/path/b.png")
    refresh(cat, store)
    assert not cat.photos("")[0].conflict
    assert cat.albums() == [Album("nested", 1)]
    log(store, b, 4, "gap.jpg")
    with pytest.raises(rec.BadRecords):
        refresh(cat, store)
    assert len(cat.photos("")) == 1
    cat.close()


def test_index_from_one_writer_can_replay_another_writers_newer_log(tmp_path):
    store = MemoryStorage()
    Device(tmp_path, "desktop", store).join()
    a, b = "a" * 16, "b" * 16
    log(store, a, 1, "a.jpg")
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    index = rec.Header(b, 0, {b: 2}, kind=rec.INDEX)
    folder = rec.Record(rec.make_id(b, 2, 1), "Empty", rec.FOLDER)
    raw = rec.encode(index, [folder])
    store.write(layout.index_file(b, 1), io.BytesIO(raw), len(raw))
    refresh(cat, store)
    assert cat.albums() == [Album("Empty", 0)]
    assert cat.photos("")[0].path == "a.jpg"
    cat.close()


def test_damaged_index_cannot_erase_the_last_good_catalogue(tmp_path, library):
    pc, store = library
    cat = Catalogue(tmp_path / "private")
    refresh(cat, store)
    before = cat.photos("Trip/Coast")
    d = pc.state.device
    header = rec.Header(d, 0, {d: 100}, kind=rec.INDEX)
    raw = rec.encode(header, [])[:-4]
    store.write(layout.index_file(d, 99), io.BytesIO(raw), len(raw))
    with pytest.raises(rec.BadRecords):
        refresh(cat, store)
    assert cat.photos("Trip/Coast") == before
    cat.close()


def test_desktop_edit_points_the_viewer_at_new_browsing_copies(tmp_path):
    from test_storagesync_thumbs import PHOTO, jpeg

    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    pc.write(PHOTO, jpeg())
    cat = Catalogue(tmp_path / "private")
    codes = []
    for exposure in (0, 1):
        if exposure:
            pc.sidecar(PHOTO, edits={"exposure": exposure})
        pc.sync()
        refresh(cat, store)
        photo, = cat.photos("2024/trip")
        codes.append(photo.edits)
        assert store.stat(layout.thumb_file(photo.fingerprint, photo.edits))
        assert store.stat(layout.display_file(photo.fingerprint, photo.edits))
    assert codes[0] == "" and codes[1]
    cat.close()
