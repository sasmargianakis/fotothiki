"""Android Python worker, isolated from the legacy sync manager and real credentials."""
import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest
from storagesync_devices import Device
from test_storagesync_viewer import guard

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.viewer_cache import ViewerCache


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "mobile/app/android/app/src/main/python"))
    viewer = importlib.import_module("phone_viewer")
    saved = {}
    monkeypatch.setattr(viewer.secrets, "get_secret", saved.get)
    monkeypatch.setattr(viewer.secrets, "set_secret", saved.__setitem__)
    return viewer


def test_reopen_previous_without_starting_sync(module, tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.write("top.jpg", b"one")
    pc.sync()
    other = MemoryStorage()
    Device(tmp_path, "other", other).join()
    blocked = guard(store, monkeypatch)
    cfg = module.sc.StorageConfig(kind="s3", enabled=True)
    monkeypatch.setattr(module.sc.StorageConfig, "load", lambda: cfg)
    monkeypatch.setattr(module.sc, "open_storage", lambda config: store)

    def start():
        return module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))

    session = start()
    assert not session.connected_before()
    session.connect('{"existing":true}')
    session.close()
    session = start()
    assert session.connected_before()
    session.connect()
    monkeypatch.setattr(module.sc, "open_storage", lambda config: other)
    with pytest.raises(layout.LayoutError):
        session.connect('{"existing":true}')
    monkeypatch.setattr(module.sc, "open_storage", Mock(side_effect=ValueError("login refused")))
    with pytest.raises(ValueError):
        session.connect()
    assert session.catalogue.photos("")[0].path == "top.jpg"
    session.close()
    blocked.assert_not_called()


def test_unknown_host_rejected_before_password(module, monkeypatch):
    paramiko = pytest.importorskip("paramiko")
    ssh = Mock()
    monkeypatch.setattr(paramiko, "SSHClient", lambda: ssh)
    store = module._open(dict(kind="sftp", server="example.test", port="22", user="test",
                              password="test", folder="photos", fingerprint="SHA256:wrong"))

    def check(*args, **kwargs):
        policy = ssh.set_missing_host_key_policy.call_args.args[0]
        policy.missing_host_key(ssh, "example.test", Mock(asbytes=lambda: b"unexpected"))

    ssh.connect.side_effect = check
    from fotothiki.core.storage.base import WrongLogin
    with pytest.raises(WrongLogin):
        store._open_ssh()
    ssh.close.assert_called_once()
    store.close()


def test_folder_date_order_uses_newest_nested_photo(module, tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.write("A/sub/one.jpg", b"one", when=1700000000)
    pc.write("B/two.jpg", b"two", when=1700000005)
    pc.sync()
    blocked = guard(store, monkeypatch)
    monkeypatch.setattr(module, "_open", lambda draft: store)
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.connect("{}")
    import json
    assert json.loads(session.browse("")) == [["A", 1], ["B", 1]]
    assert json.loads(session.browse("", True)) == [["B", 1], ["A", 1]]
    assert json.loads(session.browse("A")) == [["A/sub", 1]]
    assert json.loads(session.browse("B")) == [["B/two.jpg", -1]]
    blocked.assert_not_called()
    session.close()


def test_thumbnail_hit_offline_and_edit_invalidates_paths(module, tmp_path, monkeypatch):
    from test_storagesync_thumbs import jpeg

    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    pc.write("album/top.jpg", jpeg())
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: store)

    def start():
        return module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))

    session = start()
    session.connect("{}")
    session.browse("album")
    store.calls.clear()
    first = session.image("album/top.jpg")
    assert Path(first).read_bytes().startswith(b"\xff\xd8")
    assert session.image("album/top.jpg") == first
    assert len(store.calls) == 1 and store.calls[0][1][0].startswith(layout.THUMBS)
    session.close()
    session = start()
    session.browse("album")
    assert session.image("album/top.jpg") == first
    assert session.image("album/top.jpg", "display") == ""
    pc.sidecar("album/top.jpg", edits={"exposure": 1})
    pc.sync()
    session.connect()
    session.browse("album")
    assert session.image("album/top.jpg") != first
    session.close()


def test_selection_offline_and_full_export(module, tmp_path, monkeypatch):
    from test_storagesync_thumbs import jpeg
    from PIL import Image
    from io import BytesIO

    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    pc.write("top.jpg", jpeg())
    pc.sidecar("top.jpg", edits={"crop": {"w": .5, "aspect": "free"}})
    pc.sync()
    blocked = guard(store, monkeypatch)
    monkeypatch.setattr(module, "_open", lambda draft: store)
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.connect("{}")
    session.browse("")
    assert session.image("top.jpg")
    assert session.image("top.jpg", "display")
    assert Image.open(BytesIO(session.export("top.jpg"))).size == (600, 800)
    session.reader = None
    session.pin("top.jpg")
    session.cache.clear()
    assert session.image("top.jpg", "display")
    assert session.cache.groups() == ["photo:top.jpg"]
    blocked.assert_not_called()
    session.close()


def test_settings_and_offline_retry(module, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from test_storagesync_thumbs import jpeg
    import json

    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    for i in range(2):
        pc.write(f"Trip/{i}.jpg", jpeg(colour=(100, 30, i * 80)))
    pc.sync()
    blocked = guard(store, monkeypatch)
    monkeypatch.setattr(module, "_open", lambda draft: store)
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.connect("{}")
    session.configure(1000000000, False)
    progress = Mock()
    progress.advance.side_effect = [True, False]
    with pytest.raises(InterruptedError):
        session.bulk("Trip", progress)
    progress.advance.side_effect = None
    session.bulk("Trip", progress)
    session.bulk(None, progress)
    session.clear()
    session.close()
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.browse("Trip")
    info = json.loads(session.storage_info())
    assert info["limit"] == 1000000000 and not info["wifi"]
    assert info["cached"] == 0 and info["offline"] > 0
    session.remove("album:Trip")
    assert session.image("Trip/0.jpg") and not session.image("Trip/0.jpg", "display")
    session.remove("all-thumbnails")
    assert not session.image("Trip/0.jpg")
    assert len(session.catalogue.photos("Trip")) == 2
    session.close()
    blocked.assert_not_called()


def test_bulk_recovers_and_skips_missing_preview(module, tmp_path, monkeypatch):
    from fotothiki.core.storage.base import NotFound, Offline
    from test_storagesync_thumbs import jpeg

    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    for i in range(3):
        pc.write(f"{i}.jpg", jpeg(colour=(100, 30, i * 80)))
    pc.sync()
    opened = Mock(return_value=store)
    monkeypatch.setattr(module, "_open", opened)
    monkeypatch.setattr(module.time, "sleep", Mock())
    session = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    session.connect("{}")
    session.configure(1000000000, False)
    photos = list(session.catalogue.subtree())
    first, second, third = photos
    read = session.reader.read
    session.reader.read = Mock(side_effect=[read(layout.thumb_file(first.fingerprint, first.edits)),
                                            NotFound("missing"), Offline("dropped")])
    progress = Mock()
    assert session.bulk(None, progress) == 1
    assert opened.call_count == 2
    assert session.cache.lookup(first, "thumb")
    assert not session.cache.lookup(second, "thumb")
    assert session.cache.lookup(third, "thumb")
    session.reader.read = Mock(wraps=session.reader.read)
    assert session.bulk(None, progress) == 0
    session.reader.read.assert_called_once_with(layout.thumb_file(second.fingerprint, second.edits))
    session.remove("all-thumbnails")
    session.reader.read = Mock(side_effect=Offline("lost"))
    progress.retrying.return_value = False
    with pytest.raises(InterruptedError):
        session.bulk(None, progress)
    session.configure(1000000000, True)
    with pytest.raises(Offline, match="Waiting for Wi-Fi"):
        session.bulk(None, progress)
    assert opened.call_count == 2
    session.configure(1000000000, False)
    assert session.bulk(None, progress) == 0
    session.close()
