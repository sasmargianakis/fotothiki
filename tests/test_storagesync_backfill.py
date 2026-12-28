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
    assert w.m._watchdog is None
    desktop = {engine.CHECKING_THUMBS, engine.CHECKING_DISPLAYS, engine.CHECKING_PREVIEWS, engine.FINALIZING}
    assert not any(run.phase in desktop for (run,) in w.seen.of("progressChanged"))


def test_desktop_inventory_reused_after_restart_and_edit(tmp_path):
    pc, store, h = prepared(tmp_path)
    pc.sync()
    pc.reopen()
    pc.engine.publish_viewer = True
    pc.sidecar(PHOTO, edits={"exposure": 1})
    store.calls.clear()
    assert pc.sync().displays_made == 1
    assert not any(op == "list" and args[0] in (layout.THUMBS, layout.DISPLAYS) for op, args in store.calls)
    assert layout.display_file(h) in store.snapshot()


def test_manual_resume_reuses_only_completed_listings(tmp_path):
    pc, store, h = prepared(tmp_path)
    pc.engine.refresh_viewer = True

    def interrupt(_number, operation, args):
        if operation == "list" and args[0] == layout.DISPLAYS:
            raise Offline("interrupted")

    store.faults.on_call = interrupt
    with pytest.raises(Offline):
        pc.sync()
    store.faults.on_call = None
    store.calls.clear()
    pc.sync()
    listed = [args[0] for op, args in store.calls if op == "list"]
    assert layout.THUMBS not in listed and layout.DISPLAYS in listed
    assert store.delete(layout.display_file(h))
    assert pc.sync().displays_made == 1  # a new manual repair checks again


def test_parallel_inventory_finds_existing_copies_and_reports_stages(tmp_path):
    pc, store, h = prepared(tmp_path)
    pc.sync()
    pc.engine.refresh_viewer = True
    pc.engine.parallel_inventory = True
    seen = []
    pc.engine.on_progress = seen.append
    store.calls.clear()
    result = pc.sync()
    assert result.displays_made == result.thumbs_made == 0
    assert not any(op == "write" and args[0] == layout.display_file(h) for op, args in store.calls)
    assert any(op == "list" and args[0] == f"{layout.DISPLAYS}/{h[:2]}" for op, args in store.calls)
    phases = [p.phase for p in seen]
    assert engine.READING in phases and engine.CHECKING_THUMBS in phases and engine.CHECKING_DISPLAYS in phases
    assert seen[-1] == engine.Progress(engine.FINALIZING)


def test_connected_while_sync_is_still_running(qapp, world):
    from dataclasses import replace

    w = world()
    w.start_empty(qapp, {PHOTO: jpeg()})
    w.m._storage = replace(w.m.storage(), connected=False)
    connected = []
    w.m.progressChanged.connect(lambda run: connected.append((run.phase, w.m.storage().connected)))
    w.sync(qapp)
    assert (engine.READING, True) in connected


def test_interrupted_sftp_tree_resumes_only_complete_directories(tmp_path):
    import io

    pc, store, _ = prepared(tmp_path)
    for n in range(50):
        store.write(layout.thumb_file(f"{n:02x}" + "a" * 62), io.BytesIO(b"x"), 1)
    pc.engine.publish_viewer = pc.engine.parallel_inventory = True
    with pytest.raises(engine.Cancelled):
        pc.engine.sync_once(lambda: bool(pc.state.get("inventory_partial")))
    pc.reopen()
    pc.engine.publish_viewer = pc.engine.parallel_inventory = pc.engine.refresh_viewer = True
    store.calls.clear()
    pc.sync()
    paths = [args[0] for op, args in store.calls if op == "list" and args[0].startswith(layout.THUMBS + "/")]
    assert len(paths) == 50 - 32
    assert pc.state.get("inventory_partial") is None
