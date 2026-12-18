"""Actual isolated network backends with the phone's read path and mutation traps."""
from pathlib import Path
from unittest.mock import Mock

from storage_servers import minio_server, sftp_server, webdav_server  # noqa: F401
from storagesync_devices import Device
from test_mobile_viewer import module  # noqa: F401
from test_storagesync_real_storages import storage, on_storage  # noqa: F401
from test_storagesync_thumbs import jpeg

from fotothiki.core.storage.base import Storage
from fotothiki.core.storagesync.viewer_cache import ViewerCache


def test_read_only_viewer_cycle(module, storage, tmp_path, monkeypatch):
    pc = Device(tmp_path, "desktop", storage).join()
    pc.engine.publish_viewer = True
    photo = "Island/coast.jpg"
    original = jpeg()
    pc.write(photo, original)
    pc.sync()
    before = on_storage(storage)
    blocked = Mock(side_effect=AssertionError("viewer attempted a remote mutation"))
    for name in [*dir(Storage), "check_abilities"]:
        if not name.startswith("_") and name not in {"stat", "list", "read", "close"}:
            if callable(getattr(storage, name, None)):
                monkeypatch.setattr(storage, name, blocked)
    monkeypatch.setattr(module, "_open", lambda draft: storage)
    viewer = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library, lambda: True))
    viewer.connect("{}")
    viewer.browse("Island")
    assert Path(viewer.image(photo)).is_file()
    assert Path(viewer.image(photo, "display")).is_file()
    assert Path(viewer.image(photo, "original")).read_bytes() == original
    exported = viewer.export(photo)
    viewer.bulk("Island", Mock())
    viewer.clear()
    viewer.remove("album:Island")
    assert exported.startswith(b"\xff\xd8")
    assert on_storage(storage) == before
    blocked.assert_not_called()
    viewer.close()


def test_tag_write_backend(module, storage, tmp_path, monkeypatch):
    pc = Device(tmp_path, "desktop", storage).join()
    pc.write("Island/coast.jpg", b"original")
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: storage)
    viewer = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    viewer.connect("{}")
    viewer.editing(True)
    for name in ["sea", "sand"]:
        viewer.browse("Island")
        viewer.save_tags('["Island/coast.jpg"]', f'["{name}"]', '[]')
        assert viewer.sync_tags() == 0
        pc.sync()
        assert name.encode() in pc.files()["Island/.fotothiki/coast.jpg.json"]
        assert pc.files()["Island/coast.jpg"] == b"original"
    viewer.close()


def test_edit_round_trip(module, storage, tmp_path, monkeypatch):
    import json
    from dng_support import scene, write_linear_dng
    from fotothiki.core import sidecar
    from fotothiki.core.storagesync import layout
    from PIL import Image

    pc = Device(tmp_path, "desktop", storage).join()
    pc.engine.publish_viewer = True
    photo = "Island/coast.jpg"
    raw = "Island/sample.dng"
    originals = {photo: jpeg(), raw: write_linear_dng(tmp_path / "source.dng", scene(640, 480)).read_bytes()}
    for path, data in originals.items():
        pc.write(path, data)
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: storage)

    def start():
        s = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
        s.browse("Island")
        return s

    s = start()
    s.connect("{}")
    s.browse("Island")
    s.editing(True)
    old = s.image(photo, "display")
    for path in originals:
        editor = s.editor(path)
        assert editor.raw_preview == (path == raw)
        settings = json.loads(editor.initial())
        settings["light"][0] = .5
        settings["crop"] = json.loads(editor.geometry("{}", "aspect", "ig-square"))
        s.reader = None
        before = on_storage(storage)
        assert editor.render(json.dumps(settings), "share").startswith(b"\xff\xd8")
        editor.save(json.dumps(settings))
        assert on_storage(storage) == before
        s.reader = module.ViewerReader(storage, s.catalogue.library_id)
    s.close()
    pc.sidecar(photo, tags=["desktop"])
    pc.sync()
    s = start()
    s.editing(True)
    assert s.sync_edits() == 0
    assert s.image(photo, "display") != old
    pc.sync()
    assert sidecar.load_tags(pc.root / photo) == ["desktop"]
    for path, data in originals.items():
        edits = sidecar.load_edits(pc.root / path)
        assert edits.exposure == .5 and edits.crop.aspect == "ig-square"
        assert (pc.root / path).read_bytes() == data
        assert b"".join(storage.read(path)) == data
        p = s.photos[path]
        assert storage.stat(layout.display_file(p.fingerprint, p.edits))
        assert storage.stat(layout.thumb_file(p.fingerprint, p.edits))
    s.clear()
    assert Image.open(s.image(photo, "display")).size == (800, 800)
    assert Image.open(s.image(raw, "display")).size == (480, 480)
    # A new desktop edit changes the cache key and must survive a stale phone save.
    editor = s.editor(photo)
    state = json.loads(editor.initial())
    state["light"][0] = 2
    editor.save(json.dumps(state))
    pc.sidecar(photo, edits={"contrast": 70})
    pc.sync()
    before = on_storage(storage)
    assert s.sync_edits() == 1
    assert on_storage(storage) == before
    assert Image.open(s.image(photo, "display")).size == (1200, 800)
    assert s.drafts.pending() == [photo]
    s.close()


def test_camera_upload_backend(module, storage, tmp_path, monkeypatch):
    from phone_camera import Uploads
    from datetime import datetime

    pc = Device(tmp_path, "desktop", storage).join()
    monkeypatch.setattr(module, "_open", lambda draft: storage)
    viewer = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
    viewer.connect("{}")
    source = tmp_path / "phone.jpg"
    source.write_bytes(jpeg())
    taken = datetime(2026, 12, 17, 15).timestamp()
    assert Uploads(viewer).upload(source, source.name, taken) == "verified"
    viewer.connect()
    target = "Mobile/17-12-2026/phone.jpg"
    viewer.browse("Mobile/17-12-2026")
    assert Path(viewer.image(target, "display")).read_bytes()[8:12] == b"WEBP"
    assert Path(viewer.image(target)).read_bytes().startswith(b"\xff\xd8")
    pc.sync()
    assert pc.files()[target] == source.read_bytes()
    viewer.close()
