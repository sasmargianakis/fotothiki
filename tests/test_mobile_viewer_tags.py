import json

import pytest
from storagesync_devices import Device
from test_mobile_viewer import module  # noqa: F401

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout, records
from fotothiki.core.storagesync.viewer_cache import ViewerCache


@pytest.fixture
def library(module, tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.write("A/x.jpg", b"first")
    pc.write("A/y.jpg", b"second")
    pc.sidecar("A/x.jpg", edits={"contrast": 20}, tags=["one"], extra="keep")
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: store)

    def start():
        s = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
        s.browse("A")
        return s

    s = start()
    s.connect("{}")
    s.close()
    return pc, store, start


X = '["A/x.jpg"]'


def test_tag_batch(library):
    pc, store, start = library
    s = start()
    with pytest.raises(PermissionError):
        s.save_tags(X, '["no"]', '[]')
    s.editing(True)
    s.save_tags('["A/x.jpg","A/y.jpg"]', '["  New  Tag ", "NEW tag"]', '["ONE"]')
    s.clear()
    s.close()
    s = start()
    with pytest.raises(PermissionError):
        s.sync_tags()
    before = store.snapshot()
    s.editing(True)
    assert json.loads(s.tag_names(X)) == ["New Tag"]
    assert s.sync_tags() == 0
    after = store.snapshot()
    assert before.keys() <= after.keys()
    for path, data in after.items():
        if before.get(path) == data:
            continue
        if path.startswith(layout.LOG + "/"):
            assert all(r.kind == records.FILE and r.path.startswith("A/.fotothiki/") for r in records.decode(data)[1])
        else:
            assert path in ("A/.fotothiki/x.jpg.json", "A/.fotothiki/y.jpg.json")
    pc.sync()
    x = json.loads(pc.files()["A/.fotothiki/x.jpg.json"])
    assert x == dict(version=1, tags=["New Tag"], edits={"contrast": 20}, extra="keep")
    assert json.loads(pc.files()["A/.fotothiki/y.jpg.json"])["tags"] == ["New Tag"]
    s.close()


@pytest.mark.parametrize("stage", ["sidecar", "log"])
def test_tag_retry(library, monkeypatch, stage):
    pc, store, start = library
    s = start()
    s.editing(True)
    s.save_tags(X, '[]', '["one"]')
    write = store.write

    def interrupt(path, *args, **kw):
        stamp = write(path, *args, **kw)
        if path.startswith(layout.LOG + "/") == (stage == "log"):
            raise OSError("lost response")
        return stamp

    monkeypatch.setattr(store, "write", interrupt)
    with pytest.raises(OSError):
        s.sync_tags()
    s.close()
    monkeypatch.setattr(store, "write", write)
    s = start()
    s.editing(True)
    assert s.sync_tags() == 0
    assert len([p for p in store.snapshot() if p.startswith(layout.log_folder(s.tags.device))]) == 1
    pc.sync()
    assert "tags" not in json.loads(pc.files()["A/.fotothiki/x.jpg.json"])
    s.close()


@pytest.mark.parametrize("action", ["settings", "move", "replace"])
def test_stale_tags(library, action):
    pc, store, start = library
    s = start()
    s.editing(True)
    s.save_tags(X, '["local"]', '[]')
    if action == "settings":
        pc.sidecar("A/x.jpg", tags=["other"])
    elif action == "move":
        pc.move("A/x.jpg", "A/z.jpg")
    else:
        pc.write("A/x.jpg", b"replacement")
    pc.sync()
    before = store.snapshot()
    assert s.sync_tags() == 1
    assert store.snapshot() == before
    s.close()


def test_group_navigation_offline_and_refresh(library):
    pc, store, start = library
    face = {"box": [0.1, 0.1, 0.3, 0.3], "name": "Alex"}
    pc.write("B/x.jpg", b"third")
    pc.sidecar("B/x.jpg", tags=["ONE", "Sea/sky"], faces=[
        face, dict(face, name="ALEX"), dict(face, hidden=True, name="Hidden"), {"not": ["Other"]}])
    pc.sync()
    s = start()
    s.connect("{}")
    s.close()
    s = start()
    before = store.snapshot()
    assert json.loads(s.browse_group("Tags", "")) == [["one", 2], ["Sea/sky", 1]]
    assert json.loads(s.browse_group("People", "")) == [["Alex", 1]]
    assert json.loads(s.browse_group("People", "alex")) == [["B/x.jpg", -1]]
    assert list(s.photos) == ["B/x.jpg"]
    assert json.loads(s.browse_group("Tags", "ONE")) == [["A/x.jpg", -1], ["B/x.jpg", -1]]
    s.editing(True)
    s.save_tags(X, '["Two"]', '["one"]')
    assert json.loads(s.browse_group("Tags", "two")) == [["A/x.jpg", -1]]
    assert json.loads(s.browse_group("Tags", "one")) == [["B/x.jpg", -1]]
    assert store.snapshot() == before
    pc.sidecar("B/x.jpg", tags=["Holiday"])
    pc.sync()
    s.connect("{}")
    assert json.loads(s.browse_group("People", "Alex")) == []
    assert json.loads(s.browse_group("Tags", "Holiday", True)) == [["B/x.jpg", -1]]
    s.close()
