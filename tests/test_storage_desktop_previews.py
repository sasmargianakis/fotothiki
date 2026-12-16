"""A computer that does not keep a folder shows its photos from previews, end to end: a real sync on a storage in
memory, another device that makes the previews, and the real window (core/cloud.py, ui/main_window.py)."""

from __future__ import annotations

import io

import pytest
from conftest import wait_until
from PIL import Image
from storagesync_devices import Device, held_on_storage
from test_storagesync_manager import put, world  # noqa: F401  (the fixture)

from fotothiki.core import cloud
from fotothiki.core import storage_config as sc
from fotothiki.ui.main_window import MainWindow


def jpeg(colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (120, 80), colour).save(out, "JPEG", quality=92)
    return out.getvalue()


@pytest.fixture(autouse=True)
def forget_cloud():
    yield
    cloud.set_shown(None, {})


def test_a_folder_this_computer_does_not_keep_shows_from_previews_and_opens_in_full(qapp, world, tmp_path, state):  # noqa: F811
    w = world()
    w.start_empty(qapp, {"Kept/here.jpg": jpeg((20, 120, 200))})
    laptop = Device(tmp_path, "Laptop", w.storage, make_preview=sc._make_preview).join()
    away = jpeg((220, 60, 20))
    laptop.write("Away/far.jpg", away)
    laptop.sync()

    assert w.m.set_kept(["Away"])  # this computer keeps everything but Away
    w.synced(qapp, 2)
    assert w.m.config.keep_previews and not (w.lib / "Away/far.jpg").exists()
    laptop.sync()  # it sees that a device keeps previews and makes the one of its photo
    w.sync(qapp)  # and this computer brings it
    shown = w.m.previews()
    assert list(shown) == ["Away/far.jpg"]

    state.add_root(w.lib)
    window = MainWindow(state, storage=w.m)
    window.resize(1200, 800)
    window.show()
    photo = w.lib / "Away/far.jpg"
    assert cloud.is_cloud(photo) and cloud.only_here_as_previews(w.lib / "Away")
    state.open_folder(w.lib / "Away")
    catalog = window.content.catalog
    wait_until(qapp, lambda: not catalog.loading and [p.path for p in catalog.photos] == [photo])

    state.open_photo(photo)  # opening it brings its original into the cache
    wait_until(qapp, lambda: cloud.fetched(photo) is not None, timeout=10)
    assert cloud.fetched(photo).read_bytes() == away
    assert not photo.exists()  # into the cache, never into the library
    w.quiet(qapp)
    outcome = w.sync(qapp)  # opening it changed nothing to send or to delete, here or there
    assert outcome.ok and not photo.exists()
    laptop.sync()
    assert laptop.files()["Away/far.jpg"] == away and "Away/far.jpg" in w.m.previews()
    assert held_on_storage(w.storage) == [] and laptop.held() == []  # nothing was deleted or replaced anywhere
    window.close()


@pytest.mark.parametrize("operation", ["export", "share"])
@pytest.mark.parametrize("case", ["on", "off", "only previews off", "failed", "cancel"])
def test_bring_originals_for_a_batch(qapp, world, tmp_path, state, monkeypatch, operation, case):
    from gallery_support import KEY, FakeGalleryServer
    from PySide6.QtWidgets import QLabel

    from fotothiki.core import export, galleries, share
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.importer import date_taken

    w = world()
    w.start_empty(qapp)
    laptop = Device(tmp_path, "Laptop", w.storage, make_preview=sc._make_preview).join()
    for name, colour in (("a", (220, 60, 20)), ("b", (10, 20, 200))):
        laptop.write(f"Trip/{name}.jpg", jpeg(colour))
    laptop.sync()
    assert w.m.set_kept(["Trip"])
    w.synced(qapp, 2)
    laptop.sync()
    w.sync(qapp)
    folder = w.lib / "Trip"
    put(w.lib, "Trip/here.jpg", jpeg((20, 120, 200)))
    server = FakeGalleryServer()
    galleries.save_config(galleries.GalleryConfig(server.url))
    galleries.set_key(server.url, KEY)
    state.add_root(w.lib)
    window = MainWindow(state, storage=w.m)
    dialog = None
    try:
        if case.endswith("off"):
            w.m.turn_off()
        state.open_folder(folder)
        wait_until(qapp, lambda: not window.content.catalog.loading and len(window.content.catalog.photos) == 3)
        state.set_sort(key="name", descending=False)
        paths = [folder / name for name in ("a.jpg", "b.jpg", "here.jpg")]
        if case == "only previews off":
            paths = paths[:2]
        state.set_selection(paths)
        calls = []
        fetch = w.m.fetch_original

        def bring(rel, dest, expect=""):
            calls.append(rel)
            assert dest == tmp_path / "cache/fetched" / cloud.preview_of(w.lib / rel).stem / rel
            w.fail = OSError("private detail") if case == "failed" and rel == "Trip/a.jpg" else None
            return fetch(rel, dest, expect)

        monkeypatch.setattr(w.m, "fetch_original", bring)
        if operation == "export":
            dialog = window.make_export_dialog()
            dialog.set_destination(tmp_path / "out")
            for key, row in dialog.size_rows.items():
                row.setChecked(key == "original")
            dialog.show()
            dialog.start_export()
            label = dialog.file_label
        else:
            dialog = window.make_share_dialog()
            dialog.show()
            dialog.start_share()
            label = dialog.upload_label
        if not case.endswith("off"):
            assert label.text() == "Bringing 1 of 2 from the storage…"
            assert len(calls) == 1
        if case == "cancel":
            dialog.stop_button.click()
            w.quiet(qapp)
            assert len(calls) == 1
            assert not (tmp_path / "out").exists() and not server.put_log
            assert dialog.report().cancelled if operation == "export" else not window.galleries.busy
            return
        if case == "only previews off" and operation == "share":
            assert dialog.page == "problem" and not server.galleries
            assert "sync is off" in dialog.problem_title.text()
            assert all(p.name in dialog.problem_title.text() for p in paths)
            return
        wait_until(qapp, lambda: dialog.page == "done", timeout=10)
        result = dialog.report() if operation == "export" else window.galleries.result
        missing = paths[:2] if case.endswith("off") else paths[:1] if case == "failed" else []
        assert {p for p, _ in result.failed} == set(missing)
        assert sorted(calls) == ([] if case.endswith("off") else ["Trip/a.jpg", "Trip/b.jpg"])
        if missing:
            reason = "sync is off" if case.endswith("off") else "could not provide"
            assert any(reason in label.text() and all(p.name in label.text() for p in missing)
                       for label in dialog.findChildren(QLabel))
        assert not any(p.exists() for p in paths[:2])
        for path in paths:
            output = tmp_path / "out/original" / path.name
            if path in missing:
                assert not output.exists()
                continue
            original = path if path.exists() else laptop.root / "Trip" / path.name
            if path != original:
                assert cloud.fetched(path).read_bytes() == original.read_bytes()
            if operation == "export":
                targets = export.plan_outputs([original], dialog.selected_presets(), tmp_path / "expected", dialog.fmt())
                export.export_photo(original, EditSettings(), targets, dialog.fmt(), dialog.quality.value(), dialog.fit())
                # The same picture; only the mark that says whose export it is differs (it names the photo's
                # place in this library, not the laptop's).
                with Image.open(output) as got, Image.open(targets[0].path) as want:
                    assert got.size == want.size and got.tobytes() == want.tobytes()
                assert export.is_export_of(output, path)
            else:
                files = share.render_share_files(original, EditSettings(), dialog.size_key(), date_taken(original))
                assert files.full in [p["full"] for p in server.photos[result.slug].values()]
        if operation == "share":
            assert result.online == 3 - len(missing)
    finally:
        if dialog is not None:
            dialog.close()
        window.shutdown()
        window.hide()
        server.close()


@pytest.mark.parametrize("second", ["cached", "fetch", "offline"])
def test_resume_share_after_forgetting_fetched_originals(qapp, world, tmp_path, state, monkeypatch, second):
    from gallery_support import KEY, FakeGalleryServer
    from test_galleries_ui import quick_client

    from fotothiki.core import galleries, share
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.importer import date_taken
    from fotothiki.galleries import GalleryManager

    w = world()
    w.start_empty(qapp)
    laptop = Device(tmp_path, "Laptop", w.storage, make_preview=sc._make_preview).join()
    laptop.write("Trip/a.jpg", jpeg((20, 90, 190)))
    laptop.write("Trip/b.jpg", jpeg((100, 30, 50)))
    laptop.sync()
    assert w.m.set_kept(["Trip"])
    w.synced(qapp, 2)
    laptop.sync()
    w.sync(qapp)
    server = FakeGalleryServer()
    galleries.save_config(galleries.GalleryConfig(server.url))
    galleries.set_key(server.url, KEY)
    manager = GalleryManager(client_factory=quick_client)
    window = MainWindow(state, storage=w.m, galleries=manager)
    try:
        paths = [w.lib / "Trip/a.jpg", w.lib / "Trip/b.jpg"]
        server.fail_puts = 100
        assert manager.start_share(share.ShareRequest([share.SharePhoto(p, EditSettings()) for p in paths]))
        wait_until(qapp, lambda: manager.result is not None)
        assert manager.result.state == share.STOPPED
        slug = manager.result.slug
        if second != "cached":
            cloud.fetched(paths[1]).unlink()
        cloud.set_shown(None, {})
        if second == "offline":
            w.m.turn_off()
        cloud.set_shown(w.lib, w.m.previews())
        assert all(cloud.fetched(p) is None for p in paths)
        calls = []
        fetch = w.m.fetch_original

        def bring(rel, dest, expect=""):
            calls.append(rel)
            return fetch(rel, dest, expect)

        monkeypatch.setattr(w.m, "fetch_original", bring)
        server.fail_puts = 0
        assert manager.resume()
        wait_until(qapp, lambda: manager.result is not None)
        result = manager.result
        assert result.state == share.DONE and result.slug == slug
        assert calls == (["Trip/b.jpg"] if second == "fetch" else [])
        assert result.total == 2 and result.online == (1 if second == "offline" else 2)
        if second == "offline":
            assert "b.jpg" in result.message and "sync is off" in result.message
        for path in paths[:result.online]:
            original = laptop.root / "Trip" / path.name
            assert cloud.fetched(path).read_bytes() == original.read_bytes()
            files = share.render_share_files(original, EditSettings(), share.SIZE_LARGE, date_taken(original))
            assert files.full in [p["full"] for p in server.photos[slug].values()]
    finally:
        window.shutdown()
        server.close()
