import json

import pytest
from storagesync_devices import Device
from test_storagesync_thumbs import jpeg
from fotothiki.core.storage.memory import MemoryStorage
from library_api import Library, photo


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.delenv("LIBRARY_ID", raising=False)
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    pc.write("A/x.jpg", jpeg())
    pc.write("keep.jpg", jpeg() + b"second")
    pc.sync()
    lib = Library(tmp_path / "web", store)
    yield lib, pc
    lib.close()


def test_refresh(pair):
    lib, pc = pair
    assert photo(lib, "A/x.jpg")
    pc.delete("A/x.jpg")
    pc.sync()
    lib.refresh()
    assert not lib.catalogue.photos("A")


def test_evict(pair):
    lib, pc = pair
    before = lib.raw.snapshot()
    lib.browse("A")
    lib.image("A/x.jpg", "display")
    lib.cache.configure(limit=1)
    assert lib.cache.usage().cached == 0
    assert lib.catalogue.photos("A") and lib.raw.snapshot() == before


def test_gate(pair):
    import io
    from write_gate import writing, records, layout
    lib, pc = pair
    before = lib.raw.snapshot()
    with writing(lib, photo(lib, "A/x.jpg")):
        gate = lib.store
        assert not hasattr(gate, "delete")
        for path in ["A/x.jpg", "A/.fotothiki/other.jpg.json", "new.jpg"]:
            with pytest.raises(PermissionError):
                gate.write(path, io.BytesIO(b"{}"), 2, only_if_absent=True)
        device = lib.tags.device
        change = records.Record(records.make_id(device, 1, 1), gate.target, records.GONE)
        data = records.encode(records.Header(device, 1, {}, 1), [change])
        with pytest.raises(PermissionError):
            gate.validate_log(layout.log_file(device, 1), data)
    assert lib.raw.snapshot() == before and not lib.tags.enabled


def test_tags(pair):
    from write_gate import writing
    lib, pc = pair
    with writing(lib, photo(lib, "A/x.jpg")):
        lib.save_tags('["A/x.jpg"]', '["Coast"]', '[]')
        assert not lib.sync_tags()
    pc.sync()
    from fotothiki.core import sidecar
    assert sidecar.load_tags(pc.root / "A/x.jpg") == ["Coast"]


def test_editor(pair):
    import editing
    import json
    from werkzeug.exceptions import Conflict
    lib, pc = pair
    state = editing.begin(lib, "A/x.jpg")
    assert editing.active(lib, state).render(json.dumps(state)).startswith(b"\xff\xd8")
    old = lib.active.path
    editing.begin(lib, "keep.jpg")
    assert not old.exists()
    with pytest.raises(Conflict):
        editing.active(lib, state)


def test_save(pair):
    import editing
    from fotothiki.core import sidecar
    lib, pc = pair
    pc.sidecar("A/x.jpg", tags=["Trip"], future=True)
    pc.sync()
    lib.refresh()
    state = editing.begin(lib, "A/x.jpg")
    state["light"][0] = 1.25
    assert state["wb"] == [0, 0]
    state["wb"] = [-280, 120]
    editing.save(lib, state)
    pc.sync()
    path = pc.root / "A/x.jpg"
    saved = sidecar.load_edits(path)
    assert saved.exposure == 1.25 and (saved.grade.temp, saved.grade.tint) == (-280, 120)
    assert sidecar.load_tags(path) == ["Trip"]
    assert path.read_bytes() == jpeg()
    assert photo(lib, "A/x.jpg") and lib.image("A/x.jpg", "display")


@pytest.mark.parametrize("made", ["profile", "from_lensfun"])
def test_lens_profile_survives_a_save(pair, made):
    import sys
    from pathlib import Path

    import editing
    from fotothiki.core import sidecar
    from fotothiki.core.lens import LensSettings
    sys.path.insert(0, str(Path(__file__).parents[2] / "tests"))
    import lens_support
    lib, pc = pair
    lens = LensSettings(profile=getattr(lens_support, made)(), fringes=False)
    pc.sidecar("A/x.jpg", tags=["Trip"], edits={"lens": lens.to_dict()})
    pc.sync()
    lib.refresh()
    state = editing.begin(lib, "A/x.jpg")
    editor = editing.active(lib, state)
    drawn = editor.render(json.dumps(state))
    assert editor.current.lens == lens and drawn != editor.render(json.dumps(state), "before")
    state["light"][0] = 1.25
    editing.save(lib, state)
    pc.sync()
    saved = sidecar.load_edits(pc.root / "A/x.jpg")
    assert saved.exposure == 1.25 and saved.lens == lens


def test_stale(pair):
    import editing
    from werkzeug.exceptions import Conflict
    lib, pc = pair
    state = editing.begin(lib, "A/x.jpg")
    pc.sidecar("A/x.jpg", edits={"contrast": 20})
    pc.sync()
    before = lib.raw.snapshot()
    with pytest.raises(Conflict):
        editing.save(lib, state)
    assert lib.raw.snapshot() == before


def test_retry(pair, monkeypatch):
    import editing
    from write_gate import writing
    lib, pc = pair
    state = editing.begin(lib, "A/x.jpg")
    state["light"][1] = 50
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError
        patch.setattr(lib.raw, "write", fail)
        with pytest.raises(OSError):
            editing.save(lib, state)
    assert lib.drafts.pending() == ["A/x.jpg"]
    with writing(lib, photo(lib, "A/x.jpg")):
        assert lib.drafts.publish(lib, "A/x.jpg")
    assert not lib.drafts.pending()


@pytest.mark.parametrize("webp", [True, False])
def test_export(pair, webp):
    import io
    from PIL import Image
    lib, _ = pair
    lib.browse("A")
    result = Image.open(io.BytesIO(lib.export("A/x.jpg", "instagram-square", webp)))
    assert result.format == ("WEBP" if webp else "JPEG")
    assert result.size == (1080, 1080)


def test_log_must_match_remote_bytes(pair):
    import io
    from write_gate import writing, records, layout
    lib, _ = pair
    with writing(lib, photo(lib, "keep.jpg")):
        gate = lib.store
        gate.write(gate.target, io.BytesIO(b"{}"), 2, only_if_absent=True)
        def verify(payload):
            record = records.Record(records.make_id(gate.device, 1, 1), gate.target, records.FILE,
                                    hash=records.content_hash(payload), size=len(payload), inline=payload.decode())
            log = records.encode(records.Header(gate.device, 1, {}, 1), [record])
            gate.validate_log(layout.log_file(gate.device, 1), log)
        verify(b"{}")
        with pytest.raises(PermissionError):
            verify(b"[]")
