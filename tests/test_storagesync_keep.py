"""A device that does not keep every folder of the library ("Keep chosen folders"), and freeing a folder.

What must hold: what is not kept is never read as deleted; freeing removes a file only when the storage has the
very same one; nothing changes on the storage or on the other devices by either."""

from __future__ import annotations

import io

import pytest
from link_support import link_file
from storagesync_devices import Device, everywhere, held_on_storage, library

from fotothiki.core import held
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import engine as eng

OLD = 1_700_000_000
TRIP = {f"2024/trip/IMG_{n}.jpg": b"trip %d" % n for n in range(4)}
HOME = {"2025/home/a.jpg": b"home a", "top.jpg": b"top"}
ALL = {**TRIP, **HOME}


@pytest.fixture
def storage():
    return MemoryStorage()


def pair(tmp_path, storage, **kw):
    a = Device(tmp_path, "a", storage).join()
    for rel, data in ALL.items():
        a.write(rel, data, when=OLD)
    a.sidecar("2024/trip/IMG_0.jpg", tags=["sea"])
    a.sync()
    b = Device(tmp_path, "b", storage, **kw)
    return a, b


def whole(a):
    return dict(a.files())


def test_a_folder_that_is_not_kept_never_arrives_and_nothing_is_deleted_for_it(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    everything = whole(a)
    b.keep_away("2024")
    b.join()
    done = b.sync()
    assert b.files() == HOME and done.downloaded == 2 and not (b.root / "2024").exists()
    assert b.engine.waiting() == 0 and b.sync().changes == 0
    assert library(storage) == everything and held_on_storage(storage) == []
    a.sync()
    assert a.files() == everything and a.held() == []


def test_changes_elsewhere_in_a_folder_that_is_not_kept_pass_this_device_by(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    b.keep_away("2024")
    b.join()
    b.sync()
    a.write("2024/trip/IMG_0.jpg", b"edited", when=OLD + 50)
    a.delete("2024/trip/IMG_1.jpg")
    a.move("2024/trip/IMG_2.jpg", "2024/other/IMG_2.jpg")
    a.write("2024/new.jpg", b"new", when=OLD)
    a.sync()
    done = b.sync()
    assert done.changes == 0 and b.files() == HOME and b.questions() == [] and b.held() == []
    a.sync()
    assert "2024/new.jpg" in a.files() and "2024/other/IMG_2.jpg" in a.files()


def test_a_photo_added_here_inside_a_folder_that_is_not_kept_still_goes_up(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    b.keep_away("2024")
    b.join()
    b.sync()
    b.write("2024/trip/from_b.jpg", b"made on b", when=OLD)
    assert b.sync().uploaded == 1
    a.sync()
    assert a.files()["2024/trip/from_b.jpg"] == b"made on b"
    assert b.free("2024").files == 1 and b.files() == HOME
    assert b.sync().changes == 0
    a.sync()
    assert a.files()["2024/trip/from_b.jpg"] == b"made on b"


def test_freeing_a_folder_removes_only_what_the_storage_has(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    everything = whole(a)
    b.join()
    b.sync()
    assert b.files() == everything
    before = everywhere(storage, a, b)
    b.write("2024/trip/IMG_0.jpg", b"edited here and not sent", when=OLD + 99)  # the only copy of this edit
    b.write("2024/trip/fresh.jpg", b"never sent", when=OLD)
    b.keep_away("2024")
    freed = b.free("2024")
    left = b.files()
    assert left["2024/trip/IMG_0.jpg"] == b"edited here and not sent" and left["2024/trip/fresh.jpg"] == b"never sent"
    assert sorted(path for path, _why in freed.kept) == ["2024/trip/IMG_0.jpg", "2024/trip/fresh.jpg"]
    assert freed.files == 4 and freed.size == sum(len(TRIP[k]) for k in list(TRIP)[1:]) + len(everything["2024/trip/.fotothiki/IMG_0.jpg.json"])
    assert set(left) == {*HOME, "2024/trip/IMG_0.jpg", "2024/trip/fresh.jpg"}
    assert library(storage) == everything and held_on_storage(storage) == [] and b.held() == []
    b.sync()  # the two that stayed go up; after that they can go
    assert b.free("2024").files == 2 and b.files() == HOME and not (b.root / "2024").exists()
    a.sync()
    assert a.files()["2024/trip/IMG_0.jpg"] == b"edited here and not sent" and len(a.files()) == len(everything) + 1
    assert before <= everywhere(storage, a, b)  # every version that ever was is still somewhere
    assert b.sync().changes == 0 and a.sync().changes == 0


def test_a_folder_that_is_kept_is_never_freed(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    b.join()
    b.sync()
    freed = b.free("2024")
    assert freed.files == 0 and b.files() == whole(a)
    b.keep_away("2024")
    assert b.free("2025").files == 0 and b.free("", "..", "/").files == 0 and b.files() == whole(a)


def test_a_file_the_storage_lost_or_changed_is_not_freed(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    b.join()
    b.sync()
    b.keep_away("2024")
    lost, changed = "2024/trip/IMG_1.jpg", "2024/trip/IMG_2.jpg"
    storage.delete(lost)
    other = b"someone else's bytes"
    storage.write(changed, io.BytesIO(other), len(other))
    freed = b.free("2024")
    kept = dict(freed.kept)
    assert set(kept) == {lost, changed} and b.files()[lost] == TRIP[lost] and b.files()[changed] == TRIP[changed]


def test_free_local_checks_by_itself(tmp_path):
    root = tmp_path / "lib"
    (root / "2024").mkdir(parents=True)
    photo = root / "2024/a.jpg"
    photo.write_bytes(b"the photo")
    import hashlib
    from types import SimpleNamespace as Entry

    digest = hashlib.sha256(b"the photo").hexdigest()
    there = Entry(is_dir=False, size=9, stamp="s1")
    refused = [
        (lambda p: None, "2024/a.jpg", digest, 9, "s1"),  # not on the storage
        (lambda p: Entry(is_dir=False, size=9, stamp="s2"), "2024/a.jpg", digest, 9, "s1"),  # another version there
        (lambda p: Entry(is_dir=False, size=8, stamp="s1"), "2024/a.jpg", digest, 9, "s1"),
        (lambda p: there, "2024/a.jpg", hashlib.sha256(b"other pho").hexdigest(), 9, "s1"),  # not this content
        (lambda p: there, "../lib/2024/a.jpg", digest, 9, "s1"),
        (lambda p: there, ".fotothiki-held/x/a.jpg", digest, 9, "s1"),
        (lambda p: there, "2024/missing.jpg", digest, 9, "s1"),
    ]
    for stat, local, content, size, stamp in refused:
        with pytest.raises(held.HeldError):
            held.free_local(stat, root, local, "2024/a.jpg", content, size, stamp)
        assert photo.read_bytes() == b"the photo"
    link = root / "2024/link.jpg"
    try:
        link_file(link, photo)
    except pytest.skip.Exception:
        link = None  # Windows without the privilege for file links: the rest still runs
    if link is not None:
        with pytest.raises(held.HeldError):
            held.free_local(lambda p: there, root, "2024/link.jpg", "2024/a.jpg", digest, 9, "s1")
    assert held.free_local(lambda p: there, root, "2024/a.jpg", "2024/a.jpg", digest, 9, "s1") == 9
    assert not photo.exists()


def test_keeping_a_folder_again_brings_it_back(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    everything = whole(a)
    b.join()
    b.sync()
    b.keep_away("2024")
    b.free("2024")
    assert b.files() == HOME
    b.keep_away()
    b.sync()
    assert b.files() == everything and b.held() == [] and library(storage) == everything
    assert a.sync().changes == 0


def test_deleting_by_hand_inside_a_folder_that_is_not_kept_deletes_nothing_elsewhere(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    everything = whole(a)
    b.join()
    b.sync()
    b.keep_away("2024")
    for rel in TRIP:
        b.delete(rel)  # the owner made room by hand instead of pressing the button
    done = b.sync()
    assert done.removed_there == 0 and b.questions() == []
    assert library(storage) == everything and held_on_storage(storage) == []
    a.sync()
    assert a.files() == everything


def test_the_folders_of_the_library_with_their_sizes(tmp_path, storage):
    a, b = pair(tmp_path, storage)
    folders = a.state.remote_folders()
    assert folders["2024"][0] == 5 and folders["2024/trip"][0] == 5 and folders["2025/home"] == (1, 6)
    assert folders["2024"][1] == sum(len(d) for d in TRIP.values()) + len(a.files()["2024/trip/.fotothiki/IMG_0.jpg.json"])
    assert eng.clean_folders(("a/b/", "/x", "..", "a/../b", "", "a/b")) == ("a/b", "x")
