import importlib
from datetime import datetime

import pytest
from storagesync_devices import Device
from test_mobile_viewer import module  # noqa: F401
from test_storagesync_thumbs import jpeg

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.viewer_cache import ViewerCache

DATE = datetime(2026, 12, 17, 15).timestamp()
TARGET = "Mobile/17-12-2026/a.jpg"


@pytest.fixture
def camera(module, tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.write("Existing/test.jpg", jpeg())
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: store)
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.connect("{}")
    local = tmp_path / "a.jpg"
    local.write_bytes(jpeg() + b"camera")
    yield importlib.import_module("phone_camera"), session, pc, store, local
    session.close()


def test_additive_import(camera):
    mod, s, pc, store, local = camera
    batch = mod.Uploads(s)
    for name in ("../a.jpg", "a/b.jpg", ".hidden.jpg", "bad.json"):
        with pytest.raises(ValueError):
            batch.upload(local, name, DATE)
    assert batch.upload(local, "a.jpg", DATE) == "verified"
    assert batch.upload(local, "b.jpg", DATE) == "duplicate"
    data = local.read_bytes()
    local.write_bytes(jpeg())
    assert batch.upload(local, "a.jpg", DATE) == "duplicate"
    local.write_bytes(data + b"new")
    assert batch.upload(local, "a.jpg", DATE) == "verified"
    local.unlink()
    pc.sync()
    assert pc.files()[TARGET] == data
    assert len(pc.files()) == 3
    pc.delete(TARGET)
    pc.sync()
    s.connect()
    local.write_bytes(data)
    assert mod.Uploads(s).upload(local, "a.jpg", DATE) == "duplicate"
    assert store.stat(TARGET) is None


@pytest.mark.parametrize("stage", ["original", "log"])
def test_lost_ack(camera, monkeypatch, stage):
    mod, s, pc, store, local = camera
    write = store.write

    def interrupt(path, *args, **kwargs):
        result = write(path, *args, **kwargs)
        if path == TARGET if stage == "original" else path.startswith(mod.layout.LOG + "/"):
            raise OSError("connection lost after write")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "write", interrupt)
        with pytest.raises(OSError):
            mod.Uploads(s).upload(local, "a.jpg", DATE)
    s.connect()
    assert mod.Uploads(s).upload(local, "a.jpg", DATE) == ("verified" if stage == "original" else "duplicate")
    pc.sync()
    assert pc.files()[TARGET] == local.read_bytes()
    assert len(pc.files()) == 2


def test_bad_readback_not_published(camera, monkeypatch):
    mod, s, pc, store, local = camera
    read = store.read
    monkeypatch.setattr(store, "read", lambda path: iter([b"bad"]) if path == TARGET else read(path))
    with pytest.raises(IOError, match="differ"):
        mod.Uploads(s).upload(local, "a.jpg", DATE)
    s.connect()
    assert not s.catalogue.photos("Mobile/17-12-2026")
    assert local.exists()


def test_video_and_raw(camera, tmp_path):
    from dng_support import scene, write_linear_dng
    mod, s, pc, store, local = camera
    batch = mod.Uploads(s)
    video = tmp_path / "test.mp4"
    video.write_bytes(b"synthetic-video")
    raw = write_linear_dng(tmp_path / "test.dng", scene(640, 480))
    for file in (video, raw):
        assert batch.upload(file, file.name, DATE) == "verified"
    pc.sync()
    for file in (video, raw):
        assert pc.files()[TARGET.replace("a.jpg", file.name)] == file.read_bytes()
    keys = mod.derivatives.names(raw, mod.scan.fingerprint(raw)[0], None)
    assert len(keys) == 3 and all(store.stat(k) for k in keys)


def test_cull_before_upload_and_clear_camera_afterwards(camera, tmp_path):
    """The camera is a source, never a sync mirror."""
    mod, s, pc, store, _ = camera
    folder = tmp_path / "DCIM" / "Camera"
    folder.mkdir(parents=True)
    data = jpeg()
    for i in range(100):
        (folder / f"{i}.jpg").write_bytes(data + bytes([i]))
    for i in range(20):
        (folder / f"{i}.jpg").unlink()
    kept = {p.name: p.read_bytes() for p in folder.iterdir()}
    batch = mod.Uploads(s)
    for p in folder.iterdir():
        assert batch.upload(p, p.name, DATE) == "verified"
    before = store.snapshot()
    for p in folder.iterdir():
        p.unlink()
    s.connect()
    assert len(s.catalogue.photos("Mobile/17-12-2026")) == 80
    assert store.snapshot() == before
    pc.sync()
    actual = pc.files()
    assert {name: actual["Mobile/17-12-2026/" + name] for name in kept} == kept


def test_batch_recovers_after_lost_publication(camera, monkeypatch):
    from fotothiki.core import secrets

    mod, s, pc, store, local = camera
    monkeypatch.setattr(secrets, "get_secret", lambda key: "{}")
    batch = object.__new__(mod.CameraBatch)
    batch.tags, batch.catalogue = s.tags, s.catalogue
    batch.store = batch.reader = batch.batch = None
    write = store.write

    def interrupt(path, *args, **kwargs):
        result = write(path, *args, **kwargs)
        if path.startswith(mod.layout.LOG + "/"):
            raise OSError("sensitive connection details")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "write", interrupt)
        assert batch.attempt(local, "a.jpg", DATE, "") == "storage"
    assert batch.store is batch.reader is batch.batch is None
    assert batch.attempt(local, "a.jpg", DATE, "") == "duplicate"
    local.write_bytes(local.read_bytes() + b"second")
    assert batch.attempt(local, "b.jpg", DATE, "") == "verified"
    pc.sync()
    assert pc.files()[TARGET.replace("a.jpg", "b.jpg")] == local.read_bytes()
