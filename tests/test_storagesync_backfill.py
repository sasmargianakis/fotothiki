"""Desktop backfill on a library with no registered mobile viewer."""

import pytest
from storagesync_devices import Device
from test_storagesync_manager import world  # noqa: F401
from test_storagesync_thumbs import PHOTO, jpeg

from fotothiki.core.storage.base import Offline
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import derivatives, engine, layout, records


def prepared(tmp_path):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    data = jpeg()
    pc.write(PHOTO, data)
    pc.sync()  # a pre-upgrade sync
    pc.engine.publish_viewer = True
    store.calls.clear()
    return pc, store, records.content_hash(data)


def test_manager_repairs_missing_display_on_sync_now(qapp, world):
    w = world()
    data = jpeg()
    w.start_empty(qapp, {PHOTO: data})
    name = layout.display_file(records.content_hash(data))
    assert w.storage.delete(name)
    w.storage.calls.clear()
    w.sync(qapp)
    assert w.storage.snapshot()[name].startswith(b"RIFF")
    assert PHOTO not in [args[0] for op, args in w.storage.calls if op == "write"]


def test_resume_after_cancel_reuses_thumbnail_and_original(tmp_path):
    pc, store, h = prepared(tmp_path)
    thumb, display = layout.thumb_file(h), layout.display_file(h)
    with pytest.raises(engine.Cancelled):
        pc.engine.sync_once(lambda: thumb in store.snapshot())
    assert display not in store.snapshot()
    pc.reopen()
    pc.engine.publish_viewer = True
    assert pc.sync().displays_made == 1
    assert layout.preview_file(h) not in store.snapshot()
    assert pc.sync().displays_made == 0
    writes = [args[0] for op, args in store.calls if op == "write"]
    assert writes.count(thumb) == writes.count(display) == 1
    assert PHOTO not in writes


def test_interrupted_upload_retries_and_changed_edits_get_new_names(tmp_path):
    pc, store, h = prepared(tmp_path)
    display = layout.display_file(h)

    def cut(_number, operation, args):
        if operation == "write" and args[0] == display:
            raise Offline("interrupted")

    store.faults.on_call = cut
    with pytest.raises(Offline):
        pc.sync()
    store.faults.on_call = None
    assert pc.sync().displays_made == 1
    pc.sidecar(PHOTO, edits={"exposure": 1})
    assert pc.sync().displays_made == 1
    assert len([p for p in store.snapshot() if p.startswith(layout.DISPLAYS)]) == 2


@pytest.mark.parametrize("change", ["settings", "photo"])
def test_changed_during_render_is_not_published(tmp_path, monkeypatch, change):
    pc, store, h = prepared(tmp_path)
    generate = derivatives.generate

    def race(*args):
        files = generate(*args)
        if change == "settings":
            pc.sidecar(PHOTO, edits={"exposure": 1})
        else:
            pc.write(PHOTO, jpeg(colour=(20, 40, 60)))
        return files

    monkeypatch.setattr(derivatives, "generate", race)
    pc.sync()
    assert layout.display_file(h) not in store.snapshot()
    assert layout.thumb_file(h) not in store.snapshot()


def test_existing_legacy_png_and_thumb_survive_backfill(tmp_path):
    from test_storagesync_thumbs import scene

    store, pc, legacy, h = scene(tmp_path)
    before = store.snapshot()
    pc.engine.publish_viewer = True
    assert pc.sync().displays_made == 1
    legacy.sync()
    for name in (PHOTO, layout.preview_file(h), layout.thumb_file(h)):
        assert store.snapshot()[name] == before[name]
    assert layout.display_file(h) in store.snapshot()


def test_no_mobile_derivatives_created_by_phone_manager(qapp, world, monkeypatch):
    from fotothiki import storagesync

    monkeypatch.setattr(storagesync, "_DESKTOP", False)
    w = world()
    w.start_empty(qapp, {PHOTO: jpeg()})
    w.sync(qapp)
    assert not any(key.startswith(layout.DISPLAYS) for key in w.storage.snapshot())
