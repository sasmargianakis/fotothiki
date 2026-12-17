"""Only the cache and offline directories can change, including after failed transfers."""

from dataclasses import replace
from types import SimpleNamespace
import shutil

import pytest
from storagesync_devices import Device
from test_storagesync_thumbs import jpeg
from test_storagesync_viewer import guard

from fotothiki.core.storage.base import Offline
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.catalogue import Catalogue
from fotothiki.core.storagesync.viewer import ViewerReader
from fotothiki.core.storagesync.viewer_cache import ALL_THUMBNAILS, GB, ViewerCache


@pytest.fixture
def scene(tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    for i in range(3):
        pc.write(f"Trip/{i}.jpg", jpeg((180, 120), (10 + i * 30, 70, 120)))
    pc.sync()
    before = store.snapshot()
    blocked = guard(store, monkeypatch)
    reader = ViewerReader(store, None)
    private = tmp_path / "files"
    cat = Catalogue(private)
    cat.refresh(reader)
    photos = cat.photos("Trip")
    pending = private / "pending"
    pending.write_bytes(b"edits")
    wifi = [True]

    def open_cache():
        return ViewerCache(tmp_path / "cache", private, reader.library_id, lambda: wifi[0])

    scene = SimpleNamespace(cache=open_cache(), reader=reader, store=store, photos=photos, wifi=wifi,
                            reopen=open_cache)
    yield scene
    scene.cache.close()
    blocked.assert_not_called()
    assert before == store.snapshot()
    assert cat.photos("Trip") == photos
    assert pending.read_bytes() == b"edits"
    assert all((pc.root / p.path).read_bytes() == before[p.path] for p in photos)
    cat.close()


def test_lru_limit_reduction_and_restart(scene):
    c, r = scene.cache, scene.reader
    assert c.limit == 25 * GB and c.wifi_only
    a, b, d = scene.photos
    first = c.fetch(r, a, "thumb")
    second = c.fetch(r, b, "thumb")
    c.configure(limit=first.stat().st_size + second.stat().st_size)
    assert c.lookup(a, "thumb") == first
    third = c.fetch(r, d, "thumb")
    assert third.exists() and first.exists() and not second.exists()
    assert c.usage().cached <= c.limit
    c.configure(limit=third.stat().st_size, wifi_only=False)
    assert not first.exists() and third.exists()
    c.close()
    scene.cache = scene.reopen()
    assert not scene.cache.wifi_only and scene.cache.limit == third.stat().st_size
    with pytest.raises(ValueError):
        scene.cache.configure(limit=-1)
    scene.cache.clear()
    assert scene.cache.usage().cached == 0


def test_overlapping_groups_reuse_cache_and_survive_clear_and_restart(scene):
    c, r = scene.cache, scene.reader
    a, b, _ = scene.photos
    old = c.fetch(r, a, "display")
    scene.store.calls.clear()
    c.save_group(r, "album:Trip", [a, b])
    assert not old.exists()
    assert len(scene.store.calls) == 3  # reuse one of four
    c.save_group(r, ALL_THUMBNAILS, scene.photos)
    c.save_group(r, "selection", [a])
    assert len(scene.store.calls) == 4
    c.configure(limit=1)
    c.clear()
    c.close()
    scene.cache = c = scene.reopen()
    assert set(c.groups()) == {"album:Trip", "selection", ALL_THUMBNAILS}
    assert c.usage().cached == 0 < c.usage().offline
    c.remove_offline("album:Trip")
    assert c.lookup(a, "display") and not c.lookup(b, "display")
    assert c.lookup(b, "thumb")
    c.remove_offline("selection")
    assert not c.lookup(a, "display") and c.lookup(a, "thumb")
    c.remove_offline(ALL_THUMBNAILS)
    assert c.usage().offline == 0


def test_android_reclaims_files_and_directory(scene):
    c, r = scene.cache, scene.reader
    a, b, d = scene.photos
    c.save_group(r, "one", [a])
    c.fetch(r, b, "display").unlink()
    assert c.lookup(b, "display") is None
    c.fetch(r, d, "thumb")
    shutil.rmtree(c.cache)
    assert c.usage().cached == 0
    assert c.lookup(a, "thumb")
    assert c.fetch(r, d, "thumb").exists()


def test_bulk_wifi_pause_and_interruption_keep_completed_files(scene):
    c, r = scene.cache, scene.reader
    a, b, _ = scene.photos
    scene.wifi[0] = False
    scene.store.calls.clear()
    with pytest.raises(Offline):
        c.save_group(r, "album", [a])
    assert not scene.store.calls
    c.fetch(r, a, "thumb")  # interactive
    scene.wifi[0] = True
    scene.store.faults.drop_read_after = 5
    with pytest.raises(Offline):
        c.save_group(r, "album", [a])
    assert not list(c.offline.glob("*.part"))
    assert c.lookup(a, "thumb") and not c.lookup(a, "display")
    c.save_group(r, "album", [a])
    scene.wifi[0] = False
    with pytest.raises(Offline):
        c.save_group(r, "album", [b])
    assert c.lookup(a, "display")
    c.configure(wifi_only=False)
    c.save_group(r, "album", [b])
    assert not c.lookup(a, "display") and c.lookup(b, "display")


def test_wrong_library_stale_edits_and_mismatched_original(scene):
    c, r = scene.cache, scene.reader
    a, b, _ = scene.photos
    c.fetch(r, a, "display")
    assert not c.lookup(replace(a, settings=b'{"edits":{"exposure":1}}'), "display")
    with pytest.raises(ValueError):
        c.fetch(r, replace(a, path=b.path), "original")
    assert not c.lookup(a, "original")
    c.fetch(r, a, "original")
    assert c.usage().editing == a.size
    c.clear()
    assert not c.lookup(a, "original")
    c.save_group(r, "album", [a])
    r.library_id = "a" * 32
    with pytest.raises(layout.LayoutError):
        c.fetch(r, a, "thumb")
    with pytest.raises(ValueError):
        c.save_group(r, "album", [])
    assert c.lookup(a, "thumb")


def test_oversized_and_truncated_files_are_not_published(scene, monkeypatch):
    c, r = scene.cache, scene.reader
    a = scene.photos[0]
    c.configure(limit=1)
    with pytest.raises(ValueError, match="limit"):
        c.fetch(r, a, "display")
    c.configure(limit=GB)
    read = r.read
    monkeypatch.setattr(r, "read", lambda name: iter([b"".join(read(name))[:-3]]))
    for kind in ("display", "thumb"):
        with pytest.raises(ValueError):
            c.fetch(r, a, kind)
    assert c.usage().cached == 0
    assert not list(c.cache.iterdir())


def test_restart_removes_unfinished_transfers_without_losing_offline_files(scene):
    c, r = scene.cache, scene.reader
    a, b, d = scene.photos
    c.save_group(r, "selection", [a])
    cached = c.fetch(r, b, "thumb")
    orphan = c.fetch(r, d, "display")
    c.close()
    cached.unlink()
    orphan.write_bytes(b"cut short")
    for folder in (c.offline, c.cache):
        (folder / "fetch-interrupted.part").write_bytes(b"partial")
    scene.cache = c = scene.reopen()
    assert c.lookup(a, "display")
    assert c.usage().cached == 0
    assert not list(c.cache.iterdir())
    assert not list(c.offline.glob("*.part"))
    c.save_group(r, "selection", [])
    assert c.lookup(a, "thumb")


def test_album_descendants_all_thumbnails_and_no_prefix_collision(tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    for i, folder in enumerate(("Trip", "Trip/Day", "Trip/Day/Sea", "Trip2")):
        pc.write(folder + "/image.jpg", jpeg((80, 60), (60 * i, 50, 90)))
    pc.sync()
    blocked = guard(store, monkeypatch)
    reader = ViewerReader(store, None)
    cat = Catalogue(tmp_path / "private")
    cat.refresh(reader)
    c = ViewerCache(tmp_path / "cache", tmp_path / "private", cat.library_id, lambda: True)
    c.save_album(reader, cat, "Trip")
    assert len(list(cat.subtree("Trip"))) == 3
    assert all(c.lookup(photo, "display") for photo in cat.subtree("Trip"))
    assert not c.lookup(cat.photos("Trip2")[0], "display")
    c.save_all_thumbnails(reader, cat)
    c.remove_offline("album:Trip")
    assert all(c.lookup(photo, "thumb") and not c.lookup(photo, "display") for photo in cat.subtree())
    blocked.assert_not_called()
    c.close()
    cat.close()


def test_failed_rename_after_eviction_preserves_budget(scene, monkeypatch):
    c, r = scene.cache, scene.reader
    a, b, d = scene.photos
    first = c.fetch(r, a, "thumb")
    c.configure(limit=first.stat().st_size + 10)

    def no_space(*args):
        raise OSError("out of space")

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", no_space)
        with pytest.raises(OSError):
            c.fetch(r, b, "thumb")
    assert not c.lookup(a, "thumb") and not c.lookup(b, "thumb")
    c.fetch(r, b, "thumb")
    c.fetch(r, d, "thumb")
    assert not c.lookup(b, "thumb")
    assert c.lookup(d, "thumb")
    assert c.usage().cached <= c.limit
