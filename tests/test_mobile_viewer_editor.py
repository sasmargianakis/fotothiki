import io
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from dng_support import scene, write_linear_dng
from PIL import Image
from storagesync_devices import Device
from test_mobile_viewer import module  # noqa: F401
from test_storagesync_thumbs import jpeg

from fotothiki.core import crop, sidecar
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.viewer_cache import ViewerCache


@pytest.fixture
def editor_library(module, tmp_path, monkeypatch):
    store = MemoryStorage()
    pc = Device(tmp_path, "desktop", store).join()
    pc.engine.publish_viewer = True
    pc.write("x.jpg", jpeg())
    pc.write("y.dng", write_linear_dng(tmp_path / "fake.dng", scene(640, 480)).read_bytes())
    pc.sidecar("x.jpg", tags=["sky"], edits={"contrast": 20, "vignette": 5}, future=True)
    pc.sync()
    monkeypatch.setattr(module, "_open", lambda draft: store)

    def start():
        s = module.Session(tmp_path, lambda library: ViewerCache(tmp_path / "cache", tmp_path, library))
        s.connect("{}")
        s.browse("")
        return s

    return start, store, pc


def test_local_edit_share_and_export(editor_library):
    start, store, pc = editor_library
    s = start()
    before = store.snapshot()
    with pytest.raises(PermissionError):
        s.editor("x.jpg")
    s.editing(True)
    editor = s.editor("x.jpg")
    state = json.loads(editor.initial())
    assert state["light"][1] == 20
    assert len(json.loads(editor.auto())) == 6
    state["light"] = [1.1, 25, -5, 6, 8, 10]
    state["crop"] = json.loads(editor.geometry(json.dumps(state["crop"]), "aspect", "ig-square"))
    values = json.dumps(state)
    s.reader = None
    assert Image.open(io.BytesIO(editor.render(values, "before"))).size == (1200, 800)
    assert Image.open(io.BytesIO(editor.render(values, "share"))).size == (800, 800)
    editor.save(values)
    data, folder = s.drafts.get(s.photos["x.jpg"])
    assert json.loads(data)["future"]
    target = sidecar.sidecar_path(pc.root / "x.jpg")
    target.write_bytes(data)
    assert sidecar.load_edits(pc.root / "x.jpg") == editor.settings(values)
    assert sidecar.load_tags(pc.root / "x.jpg") == ["sky"]
    assert editor.settings(values).vignette == 5
    s.clear()
    s.close()
    s = start()
    assert Path(s.image("x.jpg")) == folder / "thumb"
    assert Image.open(s.image("x.jpg", "display")).size == (800, 800)
    assert Image.open(io.BytesIO(s.export("x.jpg"))).size == (800, 800)
    assert store.snapshot() == before
    s.editing(True)
    s.save_tags('["x.jpg"]', '["tag"]', '[]')
    assert s.sync_tags() == 0
    assert json.loads(store.snapshot()[".fotothiki/x.jpg.json"])["edits"] == {"contrast": 20, "vignette": 5}
    s.close()


def test_crop_geometry(editor_library):
    start, _, _ = editor_library
    s = start()
    s.editing(True)
    e = s.editor("x.jpg")
    for aspect in crop.ASPECTS:
        frame = e.geometry("{}", "aspect", aspect.id)
        frame = e.geometry(frame, "angle", "7.5")
        frame = e.geometry(frame, "turn", "1")
        frame = e.geometry(frame, "br", "", -.2, -.1)
        frame = e.geometry(frame, "move", "", -.1, .2)
        c = crop.CropSettings.from_dict(json.loads(frame))
        assert crop.fits(c, (1200, 800)) and c.angle == 7.5 and c.turns == 1
        assert crop.CropSettings.from_dict(json.loads(e.geometry(frame, "reset"))).is_default()
    s.close()


def test_raw_preview_then_original(editor_library):
    start, store, _ = editor_library
    s = start()
    s.editing(True)
    store.calls.clear()
    e = s.editor("y.dng")
    assert e.raw_preview and not any(args[0] == "y.dng" for _, args, *_ in store.calls)
    assert Image.open(io.BytesIO(e.render(e.initial(), "share"))).size == (640, 480)
    assert not s.editor("y.dng", True).raw_preview
    s.close()


def test_missing_raw_preview_needs_explicit_original(editor_library):
    from fotothiki.core.storage.base import NotFound
    from fotothiki.core.storagesync import layout

    start, store, _ = editor_library
    s = start()
    s.editing(True)
    store.delete(layout.preview_file(s.photos["y.dng"].fingerprint))
    store.calls.clear()
    with pytest.raises(NotFound):
        s.editor("y.dng")
    assert not any(args[0] == "y.dng" for _, args, *_ in store.calls)
    assert not s.editor("y.dng", True).raw_preview
    s.close()


def test_desktop_change_protects_local_edit(editor_library):
    start, _, pc = editor_library
    s = start()
    s.editing(True)
    editor = s.editor("x.jpg")
    state = json.loads(editor.initial())
    state["light"][0] = 2
    editor.save(json.dumps(state))
    _, folder = s.drafts.get(s.photos["x.jpg"])
    pc.sidecar("x.jpg", edits={"contrast": 70})
    pc.sync()
    s.connect()
    s.browse("")
    assert json.loads(s.storage_info())["drafts"] == 1
    assert Path(s.image("x.jpg")) != folder / "thumb"
    with pytest.raises(ValueError, match="changed"):
        s.editor("x.jpg")
    assert (folder / "display").exists()
    s.close()


@pytest.mark.parametrize("path", ["x.jpg", "y.dng"])
def test_pending_survives_eviction_and_offline_restart(editor_library, path):
    start, store, _ = editor_library
    s = start()
    s.editing(True)
    e = s.editor(path)
    s.clear()
    s.reader = None
    e.save(e.initial())
    _, folder = s.drafts.get(s.photos[path])
    assert json.loads(s.storage_info())["draft_bytes"] > 0
    orphan = folder.parent / "save-interrupted"
    orphan.mkdir()
    s.close()
    s = start()
    s.reader = None
    s.editing(True)
    store.calls.clear()
    e = s.editor(path)
    assert e.render(e.initial(), "share")
    if path == "x.jpg":
        assert s.export(path)
    assert not store.calls and not orphan.exists()
    s.close()


def test_no_space_keeps_previous_draft(editor_library, monkeypatch):
    import shutil

    start, _, _ = editor_library
    s = start()
    s.editing(True)
    e = s.editor("x.jpg")
    e.save(e.initial())
    old = s.drafts.get(e.photo)

    def full(*args):
        raise OSError(28, "disk full")

    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(OSError):
        e.save(e.initial())
    assert s.drafts.get(e.photo) == old and (old[1] / "display").exists()
    s.close()


def test_killed_worker_after_save(editor_library):
    import subprocess
    import sys

    start, _, _ = editor_library
    s = start()
    s.editing(True)
    s.editor("x.jpg")
    root = s.drafts.directory.parent.parent
    s.close()
    subprocess.run([sys.executable, "-c", """
from pathlib import Path
import os, sys
sys.path[:0] = ["src", "mobile/app/android/app/src/main/python"]
from phone_viewer import Session
from fotothiki.core.storagesync.viewer_cache import ViewerCache
root = Path(sys.argv[1])
s = Session(root, lambda key: ViewerCache(root / "cache", root, key))
s.browse("")
s.editing(True)
e = s.editor("x.jpg")
s.clear()
e.save(e.initial())
os._exit(0)
""", str(root)], check=True)
    s = start()
    s.reader = None
    s.editing(True)
    assert s.editor("x.jpg").initial()
    s.close()


@pytest.mark.parametrize("path", ["x.jpg", "y.dng"])
def test_phone_derivatives(editor_library, path):
    from fotothiki.core import preview, thumbnails
    from fotothiki.core.storagesync import derivatives

    start, _, pc = editor_library
    s = start()
    s.editing(True)
    editor = s.editor(path)
    state = json.loads(editor.initial())
    state["light"] = [.8, 10, 12, 14, -4, 6]
    state["crop"] = json.loads(editor.geometry("{}", "aspect", "ig-square"))
    editor.save(json.dumps(state))
    settings, folder = s.drafts.get(editor.photo)
    thumb = Image.open(folder / "thumb")
    display = Image.open(folder / "display")
    assert thumb.format == "JPEG" and display.format == "WEBP"
    edge = 480 if path.endswith("dng") else 800
    assert display.size == (edge, edge)
    assert thumb.size == (min(edge, 500),) * 2
    if path.endswith("dng"):
        src = preview.read(folder / "raw.png")
        edits = thumbnails.settings_from(settings)
        assert (folder / "thumb").read_bytes() == thumbnails.encode_thumb(pc.root / path, edits, src)
        expected = thumbnails.render_edited(pc.root / path, edits, source=src, px=2048)
        out = io.BytesIO()
        expected.save(out, "WEBP", quality=75)
        assert (folder / "display").read_bytes() == out.getvalue()
    else:
        expected = derivatives.generate(pc.root / path, editor.photo.fingerprint, settings)
        assert list(expected.values()) == [(folder / k).read_bytes() for k in ("thumb", "display")]
    s.close()


def on_storage(store, name="x.jpg"):
    return json.loads(store.snapshot()[f".fotothiki/{name}.json"])["edits"]


def test_white_balance_keeps_every_other_grade_field(editor_library):
    """Both when the edit is saved on the phone and when it is published."""
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.grade import Grade

    start, store, pc = editor_library
    grade = dict(Grade(temp=20, tint=4, curve=((0, 12), (255, 250)), hue=(1, 2, 3, 4, 5, 6, 7, 8), shadow_hue=40,
                       shadow_sat=10, balance=-5).to_dict(), from_a_newer_version=[1, 2])
    pc.sidecar("x.jpg", tags=["sky"], edits={"contrast": 20, "preset": "Film", "grade": grade})
    pc.sync()
    s = start()
    s.editing(True)
    editor = s.editor("x.jpg")
    state = json.loads(editor.initial())
    assert state["wb"] == [20, 4]
    unmoved = editor.render(json.dumps(state))
    state["wb"] = [-35, 4]
    assert editor.render(json.dumps(state)) != unmoved
    editor.save(json.dumps(state))
    expected = json.loads(json.dumps(dict(grade, temp=-35)))
    assert json.loads(s.drafts.get(s.photos["x.jpg"])[0])["edits"]["grade"] == expected
    assert json.loads(s.editor("x.jpg").initial())["wb"] == [-35, 4]  # opened again before it is sent
    assert s.sync_edits() == 0
    assert on_storage(store)["grade"] == expected and on_storage(store)["preset"] == "Film"
    pc.sync()
    assert sidecar.load_edits(pc.root / "x.jpg") == EditSettings.from_dict(
        {"contrast": 20, "preset": "Film", "grade": expected})
    s.close()


def test_sharpening_shows_and_survives_a_save(editor_library):
    start, store, pc = editor_library
    data = io.BytesIO()
    Image.effect_noise((1200, 800), 60).convert("RGB").save(data, "JPEG", quality=95)
    pc.write("x.jpg", data.getvalue())
    pc.sidecar("x.jpg", tags=["sky"], edits={"contrast": 20, "sharpen": 90, "sharpen_protect": 0})
    pc.sync()
    s = start()
    s.editing(True)
    editor = s.editor("x.jpg")
    state = json.loads(editor.initial())
    sharp = editor.render(json.dumps(state), "share")
    editor.current = replace(editor.current, sharpen=0)
    assert editor.render(json.dumps(state), "share") != sharp
    editor = s.editor("x.jpg")
    state["light"][0] = 0.5
    editor.save(json.dumps(state))
    assert s.sync_edits() == 0
    assert (on_storage(store)["sharpen"], on_storage(store)["sharpen_protect"]) == (90, 0)
    pc.sync()
    saved = sidecar.load_edits(pc.root / "x.jpg")
    assert (saved.exposure, saved.contrast, saved.sharpen, saved.sharpen_protect) == (0.5, 20, 90, 0)
    s.close()


@pytest.mark.parametrize("made", ["profile", "from_lensfun"])
def test_lens_profile_from_the_desktop_shows_and_survives_a_save(editor_library, made):
    """The phone has the RAW's preview without its tags: it draws with the numbers saved in the settings file."""
    import lens_support

    from fotothiki.core import export
    from fotothiki.core.lens import LensSettings

    start, store, pc = editor_library
    lens = LensSettings(profile=getattr(lens_support, made)(), fringes=False)
    pc.sidecar("y.dng", tags=["sky"], edits={"lens": lens.to_dict()})
    pc.sync()
    s = start()
    s.editing(True)
    editor = s.editor("y.dng")
    assert editor.raw_preview and editor.current.lens == lens
    state = json.loads(editor.initial())
    state["light"][0] = 0.5
    drawn = np.asarray(Image.open(io.BytesIO(editor.render(json.dumps(state), "share"))), dtype=int)
    desktop = export.render_photo(pc.root / "y.dng", editor.settings(json.dumps(state)))
    assert desktop.size == (640, 480) and np.abs(drawn - np.asarray(desktop, dtype=int)).mean() < 3
    editor.current = replace(editor.current, lens=LensSettings())
    plain = np.asarray(Image.open(io.BytesIO(editor.render(json.dumps(state), "share"))), dtype=int)
    assert np.abs(drawn - plain).mean() > 5
    editor = s.editor("y.dng")
    editor.save(json.dumps(state))
    assert s.sync_edits() == 0
    assert on_storage(store, "y.dng")["lens"] == lens.to_dict()
    pc.sync()
    saved = sidecar.load_edits(pc.root / "y.dng")
    assert saved.exposure == 0.5 and saved.lens == lens
    s.close()


def test_untouched_white_balance_adds_nothing_and_as_shot_removes_it(editor_library):
    start, store, pc = editor_library
    s = start()
    s.editing(True)
    for shift, stored in (([0, 0], None), ([12, 0], {"temp": 12}), ([0, 0], None)):
        s.browse("")
        editor = s.editor("x.jpg")
        state = json.loads(editor.initial())
        state["wb"] = shift
        editor.save(json.dumps(state))
        assert s.sync_edits() == 0
        assert on_storage(store).get("grade") == stored
    pc.sync()
    assert sidecar.load_edits(pc.root / "x.jpg").grade.is_default()
    s.close()


def test_the_phone_shows_the_desktops_colours(editor_library):
    import numpy as np
    from fotothiki.core import thumbnails

    start, _, pc = editor_library
    s = start()
    s.editing(True)
    editor = s.editor("x.jpg")
    state = json.loads(editor.initial())
    assert state["wb_limit"] == 300
    state["wb"] = [-280, 120]
    editor.save(json.dumps(state))
    data, folder = s.drafts.get(s.photos["x.jpg"])
    desktop = np.asarray(thumbnails.render_thumbnail(pc.root / "x.jpg", thumbnails.settings_from(data)).resize((60, 40)))
    phone = np.asarray(Image.open(folder / "thumb").convert("RGB").resize((60, 40)))
    assert np.abs(desktop.astype(int) - phone.astype(int)).mean() < 2
    s.close()


def saved_edit(s, path="x.jpg"):
    s.editing(True)
    editor = s.editor(path)
    state = json.loads(editor.initial())
    state["light"][0] = .75
    editor.save(json.dumps(state))


@pytest.mark.parametrize("number", range(1, 5))
@pytest.mark.parametrize("after", [False, True])
def test_edit_publication_retry(editor_library, monkeypatch, number, after):
    from fotothiki.core.storagesync import layout, records

    start, store, pc = editor_library
    s = start()
    saved_edit(s)
    original = store.snapshot()["x.jpg"]
    write = store.write
    calls = []

    def interrupted(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == number and not after:
            raise OSError("offline")
        stamp = write(path, *args, **kwargs)
        if len(calls) == number:
            raise OSError("lost response")
        return stamp

    monkeypatch.setattr(store, "write", interrupted)
    with pytest.raises(OSError):
        s.sync_edits()
    s.clear()
    s.close()
    s = start()
    with pytest.raises(PermissionError):
        s.sync_edits()
    s.editing(True)
    assert s.sync_edits() == 0
    assert s.sync_edits() == 0
    snapshot = store.snapshot()
    assert snapshot["x.jpg"] == original
    assert len(set(calls)) == 4 and len(calls) == 4 + int(not after)
    assert calls[0].startswith(layout.THUMBS + "/")
    assert calls[-1].startswith(layout.log_folder(s.tags.device))
    change, = records.decode(snapshot[calls[-1]])[1]
    assert change.kind == records.FILE and change.path == ".fotothiki/x.jpg.json"
    assert not s.drafts.pending()
    assert s.image("x.jpg", "display")
    pc.sync()
    assert sidecar.load_edits(pc.root / "x.jpg").exposure == .75
    s.close()


def test_edit_rebases_tags_and_respects_new_desktop_edits(editor_library):
    start, store, pc = editor_library
    s = start()
    saved_edit(s)
    pc.sidecar("x.jpg", tags=["new"], edits={"contrast": 20, "vignette": 5})
    pc.sync()
    assert s.sync_edits() == 0
    pc.sync()
    assert sidecar.load_tags(pc.root / "x.jpg") == ["new"]
    assert sidecar.load_edits(pc.root / "x.jpg").exposure == .75
    saved_edit(s)
    pc.sidecar("x.jpg", edits={"contrast": 99})
    pc.sync()
    before = store.snapshot()
    assert s.sync_edits() == 1
    assert store.snapshot() == before
    s.close()


def test_changed_during_upload(editor_library, monkeypatch):
    from fotothiki.core.storagesync import layout

    start, store, pc = editor_library
    s = start()
    saved_edit(s)
    write = store.write

    def concurrent(path, *args, **kwargs):
        stamp = write(path, *args, **kwargs)
        if path.startswith(layout.DISPLAYS + "/"):
            monkeypatch.setattr(store, "write", write)
            pc.sidecar("x.jpg", edits={"contrast": 55})
            pc.sync()
        return stamp

    monkeypatch.setattr(store, "write", concurrent)
    assert s.sync_edits() == 1
    assert json.loads(store.snapshot()[".fotothiki/x.jpg.json"])["edits"] == {"contrast": 55}
    assert not any(p.startswith(layout.log_folder(s.tags.device)) for p in store.snapshot())
    s.close()


def test_legacy_jpeg_draft_and_pinned_copy(editor_library):
    start, store, _ = editor_library
    s = start()
    s.configure(1000000000, False)
    s.pin("x.jpg")
    saved_edit(s)
    _, folder = s.drafts.get(s.photos["x.jpg"])
    (folder / "display").write_bytes(jpeg())
    (folder / "photo.jpg").unlink()
    s.clear()
    assert s.sync_edits() == 0
    s.clear()
    s.reader = None
    assert Image.open(s.image("x.jpg", "display")).format == "WEBP"
    s.remove("photo:x.jpg")
    assert not s.image("x.jpg", "display")
    s.close()


def test_export_presets_and_offline(editor_library):
    start, store, _ = editor_library
    s = start()
    before = store.snapshot()
    assert ["instagram-square", "Instagram / Square", True] in json.loads(s.export_options())
    with pytest.raises(FileNotFoundError):
        s.export("x.jpg", cached=True)
    s.image("x.jpg", "display")
    s.reader = None
    square = Image.open(io.BytesIO(s.export("x.jpg", "instagram-square", True, True, True)))
    assert square.format == "WEBP" and square.size == (1080, 1080)
    assert max(square.getpixel((0, 0))) < 10
    assert Image.open(io.BytesIO(s.export("x.jpg", cached=True))).size == (1200, 800)
    assert store.snapshot() == before
    s.close()
