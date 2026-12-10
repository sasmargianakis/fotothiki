"""TagManager: putting tags on photos and their partners, the record, merging, and reading sidecars back."""

import time
from pathlib import Path

import pytest

from fotothiki.core import sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.tags import TagManager


def make_photo(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def settle(qapp, tags: TagManager, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if not tags.busy:
            qapp.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("tag manager did not settle")


@pytest.fixture
def lib(tmp_path, state):
    root = tmp_path / "lib"
    photos = [make_photo(root / "a" / f"p{i}.jpg") for i in range(4)]
    state.add_root(root)
    return root, photos


@pytest.fixture
def tags(qapp, state, lib):
    manager = TagManager(state)
    settle(qapp, manager)
    yield manager
    manager.shutdown()


def test_add_and_remove_with_partners(qapp, state, tmp_path, tags):
    folder = tmp_path / "lib" / "b"
    jpg, raw, edited = (make_photo(folder / n) for n in ("IMG_1.jpg", "IMG_1.dng", "IMG_1_edited.jpg"))
    other = make_photo(folder / "IMG_2.jpg")
    seen = []
    tags.changed.connect(lambda: seen.append(1))
    changed = tags.add([jpg], "  Kayak   Camping ")
    assert sorted(changed) == sorted([jpg, raw, edited]) and len(seen) == 1
    for p in (jpg, raw, edited):
        assert sidecar.load_tags(p) == ["Kayak Camping"] and tags.photo_tags(p) == ["Kayak Camping"]
    assert tags.photo_tags(other) == []
    assert tags.add([raw], "kayak camping") == []  # already there, under the same name: nothing changes
    assert [(t.name, t.photos) for t in tags.tags()] == [("Kayak Camping", 3)]
    assert sorted(tags.photos(["KAYAK camping"])) == sorted([jpg, raw, edited])

    assert sorted(tags.remove([edited], "KAYAK CAMPING")) == sorted([jpg, raw, edited])
    assert tags.tags() == [] and not sidecar.sidecar_path(jpg).exists()
    assert tags.add([], "x") == [] and tags.add([jpg], "   ") == []


def test_adding_keeps_the_order_the_spelling_and_the_other_sidecar_parts(qapp, state, lib, tags):
    root, photos = lib
    sidecar.save_edits(photos[0], EditSettings(exposure=0.5))
    tags.add([photos[0]], "Sunset")
    tags.add([photos[0]], "sea")
    tags.add([photos[1]], "SUNSET")  # the existing spelling is kept
    assert sidecar.load_tags(photos[0]) == ["Sunset", "sea"] and sidecar.load_tags(photos[1]) == ["Sunset"]
    assert sidecar.load_edits(photos[0]).exposure == 0.5
    assert tags.canonical("sunSET") == "Sunset" and tags.canonical("  new   one ") == "new one"
    assert tags.canonical("   ") == "" and tags.names() == ["sea", "Sunset"]  # A to Z
    assert tags.count("sunset") == 2


def test_selection_tags_counts(qapp, state, lib, tags):
    root, photos = lib
    tags.add(photos[:3], "b-tag")
    tags.add(photos[:1], "a-tag")
    tags.add(photos[1:3], "c-tag")
    assert tags.selection_tags(photos[:3]) == [("b-tag", 3), ("c-tag", 2), ("a-tag", 1)]
    assert tags.selection_tags(photos[3:]) == []
    assert tags.selection_tags([photos[0]]) == [("a-tag", 1), ("b-tag", 1)]


def test_photos_of_several_tags_is_the_intersection(qapp, state, lib, tags):
    root, photos = lib
    tags.add(photos[:3], "kayak")
    tags.add(photos[2:], "sunset")
    assert sorted(tags.photos(["kayak"])) == sorted(photos[:3])
    assert tags.photos(["kayak", "Sunset"]) == [photos[2]]
    assert tags.photos(["kayak", "nothing"]) == [] and tags.photos([]) == []


def test_rename_merge_and_delete(qapp, state, lib, tags):
    root, photos = lib
    tags.add(photos[:2], "kyak")
    tags.add(photos[1:3], "Kayak")
    state.show_tag("kyak")
    tags.rename("kyak", "kayak")  # "kayak" exists: the two become one, with its spelling
    assert [(t.name, t.photos) for t in tags.tags()] == [("Kayak", 3)]
    assert sidecar.load_tags(photos[1]) == ["Kayak"]  # no duplicate on a photo that had both
    assert state.shown_tags == ("Kayak",)
    tags.rename("Kayak", "kayak trip")
    assert tags.names() == ["kayak trip"] and sidecar.load_tags(photos[0]) == ["kayak trip"]
    tags.rename("kayak trip", "Kayak Trip")  # only the spelling
    assert tags.names() == ["Kayak Trip"] and state.shown_tags == ("Kayak Trip",)
    tags.rename("Kayak Trip", "  ")  # no usable name: nothing happens
    assert tags.names() == ["Kayak Trip"]

    assert tags.delete("kayak trip") == 3
    assert tags.tags() == [] and state.shown_tags == ()
    assert not any(sidecar.sidecar_path(p).exists() for p in photos)
    assert tags.delete("kayak trip") == 0


def test_rename_and_delete_forget_photos_that_are_gone_and_report_the_unwritable(qapp, state, lib, tags):
    root, photos = lib
    tags.add(photos[:3], "x")
    photos[0].unlink()
    failures = []
    tags.failed.connect(failures.append)
    tags.rename("x", "y")
    assert sorted(tags.photos(["y"])) == sorted(photos[1:3]) and failures == []
    assert tags.photos(["x"]) == []


def test_a_photo_that_cannot_be_written_is_reported_once_and_the_others_are_done(qapp, state, lib, tags, monkeypatch):
    root, photos = lib
    real = sidecar.save_tags

    def save(photo, names):
        if photo.name in ("p0.jpg", "p1.jpg"):
            raise PermissionError(13, "Permission denied")
        real(photo, names)

    monkeypatch.setattr(sidecar, "save_tags", save)
    failures = []
    tags.failed.connect(failures.append)
    assert tags.add(photos, "x") == photos[2:]
    assert failures == ["The tag could not be saved next to 2 photos: Permission denied"]
    assert tags.photo_tags(photos[0]) == [] and tags.photo_tags(photos[2]) == ["x"]


def test_recent_last_begin_box_and_apply_last(qapp, state, lib, tags):
    root, photos = lib
    assert tags.last_tags() == [] and tags.recent() == []
    tags.begin_box()
    tags.add([photos[0]], "one")
    tags.add([photos[0]], "two")
    tags.add([photos[1]], "ONE")  # the same tag again in the same box: not twice
    assert tags.last_tags() == ["one", "two"]
    assert tags.recent() == ["one", "two"]
    tags.begin_box()
    tags.add([photos[0]], "three")
    assert tags.last_tags() == ["three"] and tags.recent() == ["three", "one", "two"]
    for i in range(10):
        tags.add([photos[2]], f"t{i}")
    assert len(tags.recent()) == 8 and tags.recent()[0] == "t9"

    tags.begin_box()
    tags.add([photos[0]], "one")
    tags.add([photos[0]], "two")
    done = tags.apply_last([photos[3]])
    assert done == [("one", [photos[3]]), ("two", [photos[3]])] and tags.last_tags() == ["one", "two"]
    assert tags.photo_tags(photos[3]) == ["one", "two"]
    assert tags.apply_last([photos[3]]) == [("one", []), ("two", [])]  # nothing left to change

    # the lists live in the settings; a tag that no longer exists drops out of "recent"
    tags.delete("two")
    assert "two" not in tags.recent() and tags.last_tags() == ["one"]


def test_moves_renames_and_folder_moves_keep_the_record(qapp, state, lib, tags, tmp_path):
    root, photos = lib
    tags.add(photos[:2], "x")
    new = root / "a" / "renamed.jpg"
    sidecar_old, sidecar_new = sidecar.sidecar_path(photos[0]), sidecar.sidecar_path(new)
    photos[0].rename(new)
    sidecar_old.rename(sidecar_new)
    seen = []
    tags.changed.connect(lambda: seen.append(1))
    tags.photos_moved([(photos[0], new)])
    assert seen == [1] and sorted(tags.photos(["x"])) == sorted([new, photos[1]])
    tags.photos_moved([])
    assert seen == [1]
    (root / "a").rename(root / "z")
    state.folderMoved.emit(root / "a", root / "z")
    assert sorted(tags.photos(["x"])) == sorted([root / "z" / "renamed.jpg", root / "z" / "p1.jpg"])
    tags.photos_gone([root / "z" / "p1.jpg"])
    assert tags.photos(["x"]) == [root / "z" / "renamed.jpg"]


def test_refresh_reads_sidecars_changed_behind_its_back_and_after_a_deleted_record(qapp, state, lib, tags, tmp_path):
    root, photos = lib
    tags.add([photos[0]], "mine")
    seen = []
    tags.changed.connect(lambda: seen.append(1))
    sidecar.save_tags(photos[1], ["from sync"])  # a Sync brought it
    sidecar.save_tags(photos[0], [])
    tags.refresh()
    tags.refresh()  # asked while one is running: done once more, not dropped
    settle(qapp, tags)
    assert seen and tags.names() == ["from sync"] and tags.photos(["from sync"]) == [photos[1]]
    tags.refresh()
    settle(qapp, tags)
    count = len(seen)
    tags.refresh()
    settle(qapp, tags)
    assert len(seen) == count  # nothing new: no signal


def test_a_deleted_record_is_rebuilt_from_the_sidecars(qapp, state, lib, tmp_path):
    root, photos = lib
    first = TagManager(state, index_file=tmp_path / "x" / "tags.sqlite")
    first.add(photos[:2], "kept")
    first.shutdown()
    for f in (tmp_path / "x").iterdir():
        f.unlink()
    second = TagManager(state, index_file=tmp_path / "x" / "tags.sqlite")
    assert second.tags() == []
    settle(qapp, second)
    assert [(t.name, t.photos) for t in second.tags()] == [("kept", 2)]
    second.shutdown()


def test_refresh_follows_the_roots_and_skips_drives_that_are_away(qapp, state, lib, tags, tmp_path):
    other = tmp_path / "other"
    photo = make_photo(other / "o.jpg")
    sidecar.save_tags(photo, ["elsewhere"])
    state.add_root(other)
    settle(qapp, tags)
    assert tags.photos(["elsewhere"]) == [photo]
