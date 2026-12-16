"""A photo that was moved more than once on one device while another device edited it, or had not synced yet: its
settings follow it to where it is now, and the file itself is moved, not fetched again."""

import json
from pathlib import Path

import pytest

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.engine import CONFLICT

from storagesync_devices import Device, held_on_storage, library, settle


def side(photo: str) -> str:
    folder, _, name = photo.rpartition("/")
    return f"{folder}/.fotothiki/{name}.json"


def tags(files, photo: str) -> list[str]:
    return json.loads(files[side(photo)])["tags"]


@pytest.fixture
def storage():
    return MemoryStorage()


def devices(tmp_path, storage, had_settings: bool, previews_only: bool):
    def preview(path):
        return b"P:" + Path(path).read_bytes()

    a = Device(tmp_path, "a", storage, make_preview=preview).join()
    a.write("one/p.jpg", b"photo")
    a.write("keep.jpg", b"keep")
    if had_settings:
        a.sidecar("one/p.jpg", tags=["old"])
    a.sync()
    more = {"away_all": True, "previews_dir": tmp_path / "pv", "make_preview": preview} if previews_only else {}
    b = Device(tmp_path, "b", storage, **more).join()
    settle(b, a)
    return a, b


def move(device, old: str, new: str) -> None:
    """As the app moves a photo: its settings file goes along."""
    device.move(old, new)
    if side(old) in device.files():
        device.move(side(old), side(new))


@pytest.mark.parametrize("previews_only", [False, True])
@pytest.mark.parametrize("had_settings", [False, True])
def test_settings_edited_here_follow_a_photo_moved_twice_elsewhere(tmp_path, storage, had_settings, previews_only):
    a, b = devices(tmp_path, storage, had_settings, previews_only)
    old = ["old"] if had_settings else []
    b.sidecar("one/p.jpg", tags=[*old, "mine"])
    for before, after in (("one/p.jpg", "two/p.jpg"), ("two/p.jpg", "three/p.jpg")):
        move(a, before, after)
        a.sync()
    settle(b, a)
    for device in (a, b):
        assert device.questions() == [] and device.engine.summary.left == []
        assert tags(device.files(), "three/p.jpg") == [*old, "mine"]
        assert not [path for path in device.files() if path.startswith(("one/", "two/"))]
    assert a.files() == library(storage) and a.files()["three/p.jpg"] == b"photo"


def test_settings_made_elsewhere_follow_a_photo_moved_twice_here(tmp_path, storage):
    a, b = devices(tmp_path, storage, False, False)
    move(a, "one/p.jpg", "two/p.jpg")
    a.sync()
    b.sidecar("one/p.jpg", tags=["mine"])
    move(a, "two/p.jpg", "three/p.jpg")
    b.sync()  # goes to the second place, the only one the storage knows yet
    settle(a, b)
    assert tags(a.files(), "three/p.jpg") == ["mine"] and a.questions() == [] == b.questions()
    assert a.files() == b.files() == library(storage)


def test_a_file_moved_twice_elsewhere_is_moved_here_not_fetched_again(tmp_path, storage):
    a, b = devices(tmp_path, storage, True, False)
    for before, after in (("one/p.jpg", "two/p.jpg"), ("two/p.jpg", "three/p.jpg")):
        move(a, before, after)
        a.sync()
    done = b.sync()
    assert done.moved == 2 and done.downloaded == 0 and done.removed_here == 0
    assert b.held() == [] and held_on_storage(storage) == []
    assert a.files() == b.files() == library(storage)


def test_moved_and_then_deleted_elsewhere_still_asks_about_the_edited_photo(tmp_path, storage):
    a, b = devices(tmp_path, storage, True, False)
    b.sidecar("one/p.jpg", tags=["old", "mine"])
    move(a, "one/p.jpg", "two/p.jpg")
    a.sync()
    a.delete("two/p.jpg")
    a.delete(side("two/p.jpg"))
    a.sync()
    b.sync()
    assert b.questions() == [(CONFLICT, "one/p.jpg")]
    assert "one/p.jpg" in b.files() and tags(b.files(), "one/p.jpg") == ["old", "mine"]


def test_settings_left_behind_by_a_photo_that_is_gone_do_not_hold_up_every_sync(tmp_path, storage):
    """The photo was moved by hand here (its settings stayed), and moved and deleted elsewhere."""
    a, b = devices(tmp_path, storage, False, False)
    move(a, "one/p.jpg", "two/p.jpg")
    a.sync()
    a.delete("two/p.jpg")
    a.sync()
    b.sidecar("one/p.jpg", tags=["mine"])
    b.delete("one/p.jpg")
    settle(b, a)
    for device in (a, b):
        assert device.sync().left == [] and device.questions() == []
    assert tags(b.files(), "one/p.jpg") == ["mine"]  # kept, not thrown away
    assert a.files() == b.files() == library(storage)
