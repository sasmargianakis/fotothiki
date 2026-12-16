"""Previews in storage sync (#23): made by a device that has the original, only while some device keeps previews;
brought to a device that shows photos from previews ("Previews only", or the folders it does not keep); and the
original fetched when such a device needs it in full.

What must hold besides: previews are never library files, nothing of the library is deleted or replaced for them,
and a device that keeps previews keeps the settings files of the whole library."""

from __future__ import annotations

import json

import pytest
from storagesync_devices import Device, held_on_storage, library

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout

OLD = 1_700_000_000
PHOTOS = {"2024/trip/IMG_0.jpg": b"trip 0", "2024/trip/IMG_1.ARW": b"trip 1", "home/a.png": b"home a"}
OTHER = {"2024/trip/notes.txt": b"notes", "home/clip.mp4": b"video"}


def fake_preview(calls: list | None = None, bad: str = ""):
    def make(path):
        if calls is not None:
            calls.append(path.name)
        data = path.read_bytes()
        if bad and path.name == bad:
            raise ValueError("cannot read this photo")
        return b"PREVIEW:" + data

    return make


@pytest.fixture
def storage():
    return MemoryStorage()


def on_storage(storage) -> dict[str, bytes]:
    found = {}
    for entry in storage.list(layout.PREVIEWS, recursive=True):
        if not entry.is_dir:
            found[entry.path] = b"".join(storage.read(entry.path))
    return found


def preview_name(data: bytes) -> str:
    import hashlib

    return layout.preview_file(hashlib.sha256(data).hexdigest())


def desktop(tmp_path, storage, calls=None, bad=""):
    a = Device(tmp_path, "a", storage, make_preview=fake_preview(calls, bad)).join()
    for rel, data in {**PHOTOS, **OTHER}.items():
        a.write(rel, data, when=OLD)
    a.sidecar("2024/trip/IMG_0.jpg", tags=["sea"])
    a.sync()
    return a


def phone(tmp_path, storage, **kw):
    kw.setdefault("away_all", True)
    return Device(tmp_path, "b", storage, previews_dir=tmp_path / "b-previews", make_preview=fake_preview(), **kw)


def test_no_previews_are_made_while_no_device_keeps_them(tmp_path, storage):
    calls = []
    a = desktop(tmp_path, storage, calls)
    a.sync()
    assert calls == [] and on_storage(storage) == {}


def test_a_phone_with_previews_only_gets_previews_and_settings_but_no_originals(tmp_path, storage):
    calls = []
    a = desktop(tmp_path, storage, calls)
    everything = dict(a.files())
    b = phone(tmp_path, storage).join()
    b.sync()  # says that it keeps previews; there are none yet
    assert sorted(b.files()) == ["2024/trip/.fotothiki/IMG_0.jpg.json"]
    done = a.sync()
    assert sorted(calls) == ["IMG_0.jpg", "IMG_1.ARW", "a.png"] and done.previews_made == 3
    assert on_storage(storage) == {preview_name(d): b"PREVIEW:" + d for d in PHOTOS.values()}
    done = b.sync()
    assert done.previews_fetched == 3
    shown = b.engine.shown_from_previews()
    assert sorted(shown) == sorted(PHOTOS)
    for rel, data in PHOTOS.items():
        assert open(shown[rel], "rb").read() == b"PREVIEW:" + data
    assert sorted(b.files()) == ["2024/trip/.fotothiki/IMG_0.jpg.json"]  # previews are outside the library
    assert library(storage) == everything and held_on_storage(storage) == []
    a.sync()
    calls.clear()
    assert a.sync().previews_made == 0 and calls == [] and a.files() == everything and a.held() == []


def test_an_edited_photo_gets_a_new_preview_and_the_old_one_leaves_the_phone(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    a.sync()
    b.sync()
    old = b.engine.shown_from_previews()["home/a.png"]
    a.write("home/a.png", b"home a, edited", when=OLD + 60)
    a.sync()
    b.sync()
    new = b.engine.shown_from_previews()["home/a.png"]
    assert new != old and open(new, "rb").read() == b"PREVIEW:home a, edited"
    assert not (tmp_path / "b-previews" / old).exists() and not __import__("os").path.exists(old)


def test_a_photo_that_cannot_be_read_is_not_tried_again(tmp_path, storage):
    calls = []
    a = desktop(tmp_path, storage, calls, bad="IMG_1.ARW")
    b = phone(tmp_path, storage).join()
    b.sync()
    done = a.sync()
    assert done.previews_made == 2 and "IMG_1.ARW" in calls
    calls.clear()
    a.sync()
    assert calls == []
    b.sync()
    assert sorted(b.engine.shown_from_previews()) == ["2024/trip/IMG_0.jpg", "home/a.png"]


def test_edits_made_on_the_phone_from_a_preview_reach_the_desktop(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    rel = b.sidecar("home/a.png", tags=["kitchen"])
    b.sync()
    a.sync()
    assert json.loads(a.files()[rel])["tags"] == ["kitchen"]
    assert "home/a.png" not in b.files() and a.files()["home/a.png"] == PHOTOS["home/a.png"]


def test_a_photo_added_on_the_phone_is_sent_and_stays_until_it_is_freed(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.write("phone/new.jpg", b"from the phone", when=OLD)
    done = b.sync()
    assert done.uploaded == 1 and done.previews_made == 1  # its preview too, made where the photo is
    a.sync()
    assert a.files()["phone/new.jpg"] == b"from the phone"
    freed = b.free("phone")
    assert freed.files == 1 and "phone/new.jpg" not in b.files()
    b.sync()
    assert "phone/new.jpg" in b.engine.shown_from_previews()
    a.sync()
    assert a.files()["phone/new.jpg"] == b"from the phone" and held_on_storage(storage) == []


def test_freeing_a_folder_on_a_phone_with_previews_keeps_its_settings_files(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage, away_all=False)
    b.join()
    b.sync()  # keeps everything so far
    assert b.files()["2024/trip/IMG_0.jpg"] == PHOTOS["2024/trip/IMG_0.jpg"]
    b.keep_away("2024")
    a.sync()
    b.free("2024")
    assert "2024/trip/IMG_0.jpg" not in b.files() and "2024/trip/.fotothiki/IMG_0.jpg.json" in b.files()
    b.sync()
    assert sorted(b.engine.shown_from_previews()) == ["2024/trip/IMG_0.jpg", "2024/trip/IMG_1.ARW"]
    a.sync()
    assert library(storage)["2024/trip/IMG_0.jpg"] == PHOTOS["2024/trip/IMG_0.jpg"]


def test_the_original_is_fetched_when_needed_and_a_kept_one_is_simply_in_sync(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    outside = b.engine.fetch_original("2024/trip/IMG_1.ARW", tmp_path / "cache" / "IMG_1.ARW")
    assert outside.read_bytes() == PHOTOS["2024/trip/IMG_1.ARW"]
    kept = b.engine.fetch_original("home/a.png", b.root / "home" / "a.png")
    assert kept.read_bytes() == PHOTOS["home/a.png"]
    with pytest.raises(eng.StorageError):  # never over a file that is there
        b.engine.fetch_original("home/a.png", b.root / "home" / "a.png")
    done = b.sync()
    assert done.uploaded == 0 and done.downloaded == 0 and b.held() == [] and held_on_storage(storage) == []
    assert "home/a.png" not in b.engine.shown_from_previews()
    with pytest.raises(eng.StorageError):
        b.engine.fetch_original("home/nothing.png", tmp_path / "cache" / "nothing.png")


def test_many_previews_are_found_with_one_listing(tmp_path, storage):
    a = Device(tmp_path, "a", storage, make_preview=fake_preview()).join()
    for n in range(eng.LIST_PREVIEWS_FROM + 5):
        a.write(f"many/IMG_{n}.jpg", b"photo %d" % n, when=OLD)
    a.sync()
    b = phone(tmp_path, storage).join()
    b.sync()
    assert a.sync().previews_made == eng.LIST_PREVIEWS_FROM + 5
    c = Device(tmp_path, "c", storage, make_preview=fake_preview()).join()
    c.sync()
    assert c.sync().previews_made == 0  # it found them all there
    b.sync()
    assert len(b.engine.shown_from_previews()) == eng.LIST_PREVIEWS_FROM + 5



def test_the_settings_say_what_the_engine_does(tmp_path, monkeypatch):
    from fotothiki.core import storage_config as sc
    from fotothiki.core.storagesync.state import State

    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "config"))
    (tmp_path / "lib").mkdir()
    cfg = sc.StorageConfig(kind=sc.KIND_FOLDER, file_path=tmp_path / "storage.json")
    cfg.set_library(tmp_path / "lib")
    state, storage = State(":memory:"), MemoryStorage()
    plain = sc.make_engine(cfg, storage, state)
    assert plain.previews_dir is None and not plain.away_all and plain.make_preview is not None
    cfg.keep_previews = cfg.previews_only = True
    cfg.save()
    again = sc.StorageConfig.load(tmp_path / "storage.json")
    assert again.keep_previews and again.previews_only
    phone_engine = sc.make_engine(again, storage, state)
    assert phone_engine.away_all and phone_engine.previews_dir == sc.previews_dir()
    assert sc.previews_dir().parent == sc.state_file().parent  # never inside the library
    cfg.keep_previews = False  # "Previews only" means nothing on a device that keeps no previews
    assert cfg.to_dict()["previews_only"] is False and not sc.make_engine(cfg, storage, state).away_all


def test_join_counts_remote_photos_even_before_their_previews_exist(tmp_path, storage):
    a = desktop(tmp_path, storage)  # three photos, one sidecar, a video and a text file
    b = phone(tmp_path, storage).join()
    found = b.engine.look()
    assert found.download == len(PHOTOS)
    assert found.download_size == len(a.files()["2024/trip/.fotothiki/IMG_0.jpg.json"])
    assert b.files() == {} and b.engine.shown_from_previews() == {}


def test_join_counts_a_matching_photo_and_its_settings_once(tmp_path, storage):
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    for path, data in a.files().items():
        if "IMG_0.jpg" in path:
            b.write(path, data, when=OLD)
    found = b.engine.look()
    assert (found.same, found.download) == (1, 2)
    b.write("here/new.jpg", b"new", when=OLD)
    b.sidecar("here/new.jpg", tags=["local"])
    assert b.engine.look().upload == 1


# -- removing previews no photo uses any more ------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def preview_of(original: bytes) -> str:
    import hashlib

    return layout.preview_file(hashlib.sha256(original).hexdigest())


def everything_on(storage) -> dict[str, bytes]:
    return {e.path: b"".join(storage.read(e.path)) for e in storage.list("", recursive=True) if not e.is_dir}


def days_pass(clock, days, *devices):
    for _ in range(days):
        clock.now += 24 * 3600
        for d in devices:
            d.sync()


def test_an_edited_photos_old_preview_goes_after_the_holding_days_and_nothing_else(tmp_path):
    clock = Clock()
    storage = MemoryStorage(clock=clock)
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    a.sync()
    old = preview_of(b"trip 0")
    assert old in on_storage(storage)
    a.write("2024/trip/IMG_0.jpg", b"trip 0, retouched elsewhere", when=OLD + 5)
    a.sync()
    b.sync()
    new = preview_of(b"trip 0, retouched elsewhere")
    days_pass(clock, eng.PREVIEW_UNUSED_DAYS, a, b)
    assert old in on_storage(storage)  # not yet
    before = everything_on(storage)
    days_pass(clock, 2, a, b)
    after = everything_on(storage)
    assert old not in after and new in after
    gone = set(before) - set(after)
    assert all(layout.preview_fingerprint(p) for p in gone)  # only previews went
    assert set(a.files()) == set(PHOTOS) | set(OTHER) | {"2024/trip/.fotothiki/IMG_0.jpg.json"}


def test_a_deleted_photos_preview_stays_while_the_photo_is_held(tmp_path):
    clock = Clock()
    storage = MemoryStorage(clock=clock)
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    a.sync()
    name = preview_of(b"trip 1")
    a.delete("2024/trip/IMG_1.ARW")
    a.sync()
    b.sync()
    for _ in range(eng.PREVIEW_UNUSED_DAYS + 3):
        if b"trip 1" in held_on_storage(storage):
            assert name in on_storage(storage), "a held photo lost its preview"
        days_pass(clock, 1, a, b)
    assert not b"trip 1" in held_on_storage(storage)
    assert name not in on_storage(storage)


def test_a_preview_whose_photo_this_device_does_not_know_yet_stays(tmp_path):
    clock = Clock()
    storage = MemoryStorage(clock=clock)
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    stray = layout.preview_file("ab" * 32)
    days_pass(clock, 3, a, b)
    storage.write(stray, __import__("io").BytesIO(b"made elsewhere"), len(b"made elsewhere"))
    days_pass(clock, eng.PREVIEW_UNUSED_DAYS - 1, a, b)
    assert stray in on_storage(storage)


def test_nothing_is_removed_while_records_are_missing(tmp_path, monkeypatch):
    clock = Clock()
    storage = MemoryStorage(clock=clock)
    a = desktop(tmp_path, storage)
    b = phone(tmp_path, storage).join()
    b.sync()
    a.sync()  # makes the previews now that a device keeps them
    a.write("2024/trip/IMG_0.jpg", b"trip 0 v2", when=OLD + 5)
    a.sync()
    monkeypatch.setattr(eng.Engine, "_check_not_behind", lambda self, have, indexes, bad: bad.add("x"))
    removed = []
    for _ in range(eng.PREVIEW_UNUSED_DAYS + 3):
        clock.now += 24 * 3600
        removed.append(b.sync().previews_removed)
    assert sum(removed) == 0 and preview_of(b"trip 0") in on_storage(storage)


def test_removing_a_preview_never_reaches_anything_else(tmp_path, storage):
    from fotothiki.core.storage.base import BadPath
    from fotothiki.core.storagesync.steps import Forbidden

    a = desktop(tmp_path, storage)
    for path in ("2024/trip/IMG_0.jpg", layout.FORMAT_FILE, layout.log_file(a.state.device, 1), "x/../2024/trip/IMG_0.jpg"):
        with pytest.raises((Forbidden, BadPath)):
            a.engine.eng.drop_preview(path)
