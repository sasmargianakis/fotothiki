"""Settings files that are gone while their photos stay (docs/design/storage-sync.md, section 9, guard 2).

One such file is a photo the owner reset. Many at once may be a hidden folder that was cleaned up or a disk that
was partly restored, so the sync asks before every device loses those edits, tags and names."""

import json
from pathlib import Path

import pytest

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.engine import BIG_DELETE, HERE, LOST_SETTINGS, NO, THERE, YES

from storagesync_devices import Device, everywhere, held_on_storage, library, settle

PHOTOS = [f"2024/trip/IMG_{n}.jpg" for n in range(8)]


def side(photo: str) -> str:
    folder, _, name = photo.rpartition("/")
    return f"{folder}/.fotothiki/{name}.json"


def settings(files) -> set[str]:
    return {path for path in files if path.endswith(".json")}


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture(params=["everything", "previews only"])
def pair(request, tmp_path, storage):
    """Two devices that agree on eight photos with settings; the limit is five. ``b`` is the one that loses
    files: it keeps the whole library, or previews only like the phone."""
    def preview(path):
        return b"P:" + Path(path).read_bytes()

    a = Device(tmp_path, "a", storage, limit=5, make_preview=preview).join()
    for n, photo in enumerate(PHOTOS):
        a.write(photo, b"photo %d" % n)
        a.sidecar(photo, tags=[f"tag {n}"], edits={"exposure": n + 1})
    a.write("keep.jpg", b"keep")
    a.sync()
    more = {}
    if request.param == "previews only":
        more = {"away_all": True, "previews_dir": tmp_path / "previews", "make_preview": preview}
    b = Device(tmp_path, "b", storage, limit=5, **more).join()
    settle(b, a)
    return a, b


def lose(device, photos=PHOTOS) -> None:
    for photo in photos:
        device.delete(side(photo))


def quiet(storage, a, b, whole) -> None:
    """Both devices and the storage have every settings file again, and nothing is left to do or to ask."""
    settle(a, b)
    assert a.questions() == [] == b.questions()
    assert settings(a.files()) == settings(b.files()) == settings(library(storage)) == settings(whole)
    assert a.files() == whole and library(storage) == whole


def test_many_settings_files_gone_here_wait_for_the_owner(pair, storage):
    a, b = pair
    whole = dict(a.files())
    lose(b)
    b.write("2025/new.jpg", b"new")
    done = b.sync()
    assert b.questions() == [(LOST_SETTINGS, THERE)] and done.removed_there == 0
    assert done.uploaded == 1  # everything else carries on
    data = b.state.questions()[0].data
    assert data["count"] == 8 and data["some"] == PHOTOS  # photos, not settings files
    assert b.sync().removed_there == 0  # still waiting
    a.sync()
    assert a.questions() == [] and whole.items() <= a.files().items() and whole.items() <= library(storage).items()


def test_brought_back_they_return_from_the_storage(pair, storage):
    a, b = pair
    whole = dict(a.files())
    lose(b)
    b.sync()
    b.answer(LOST_SETTINGS, THERE, NO)
    done = b.sync()
    assert done.removed_there == 0 and b.questions() == []
    assert {p: d for p, d in b.files().items() if p in settings(whole)} == {p: whole[p] for p in settings(whole)}
    assert held_on_storage(storage) == []
    quiet(storage, a, b, whole)


def test_removed_everywhere_when_the_owner_says_so_and_held(pair, storage):
    a, b = pair
    before = everywhere(storage, a)
    photos = {p for p in a.files() if p not in settings(a.files())}
    lose(b)
    b.sync()
    b.answer(LOST_SETTINGS, THERE, YES)
    assert b.sync().removed_there == 8 and b.questions() == []
    assert settings(library(storage)) == set() and len(held_on_storage(storage)) == 8
    a.sync()  # the other device asks before it loses its own
    assert a.questions() == [(LOST_SETTINGS, HERE)] and len(settings(a.files())) == 8
    a.answer(LOST_SETTINGS, HERE, YES)
    assert a.sync().removed_here == 8 and len(a.held()) == 8
    settle(a, b)
    assert settings(a.files()) == set() and set(a.files()) == photos == set(library(storage))
    assert before <= everywhere(storage, a, b)


def test_a_loss_that_comes_from_another_device_can_be_put_back(pair, storage):
    """The other device let it through (its limit is higher, or its app is older)."""
    a, b = pair
    whole = dict(a.files())
    b.limit = 50
    b.engine = b._engine()
    lose(b)
    assert b.sync().removed_there == 8 and b.questions() == []
    done = a.sync()
    assert a.questions() == [(LOST_SETTINGS, HERE)] and done.removed_here == 0 and a.files() == whole
    assert a.state.questions()[0].data["count"] == 8
    a.answer(LOST_SETTINGS, HERE, NO)
    a.sync()
    assert a.questions() == [] and a.held() == []
    quiet(storage, a, b, whole)


def test_up_to_the_limit_it_is_a_reset_like_before(pair, storage):
    a, b = pair
    lose(b, PHOTOS[:5])
    assert b.sync().removed_there == 5 and b.questions() == []
    assert a.sync().removed_here == 5 and a.questions() == []


def test_files_that_come_back_by_themselves_close_the_question(pair, storage):
    a, b = pair
    whole = dict(a.files())
    lose(b)
    b.sync()
    assert b.questions() == [(LOST_SETTINGS, THERE)]
    for path in settings(whole):
        b.write(path, whole[path])
    assert b.sync().changes == 0 and b.questions() == []
    quiet(storage, a, b, whole)


def test_an_answer_counts_only_for_the_files_it_was_given_for(pair, storage):
    a, b = pair
    lose(b, PHOTOS[:6])
    b.sync()
    b.answer(LOST_SETTINGS, THERE, YES)
    lose(b, PHOTOS[6:])  # two more go before the next sync: the yes was for six
    assert b.sync().removed_there == 0
    question = b.state.questions()[0]
    assert (question.kind, question.answer, question.data["count"]) == (LOST_SETTINGS, None, 8)


@pytest.mark.parametrize("answer", [YES, NO])
def test_those_edited_on_the_other_device_meanwhile_are_part_of_the_question(pair, storage, answer):
    """Gone here and changed there is usually combined part by part, with "gone" taken for a reset."""
    a, b = pair
    a.sidecar(PHOTOS[0], tags=["tag 0", "newer"], edits={"exposure": 1})
    a.sync()
    whole = dict(a.files())
    lose(b)
    b.sync()
    assert b.questions() == [(LOST_SETTINGS, THERE)] and b.state.questions()[0].data["count"] == 8
    assert library(storage) == whole
    b.answer(LOST_SETTINGS, THERE, answer)
    b.sync()
    if answer == NO:
        quiet(storage, a, b, whole)
    else:  # the tag that was added on the other device was never reset by anybody: it stays
        (left,) = settings(library(storage))
        assert left == side(PHOTOS[0]) and json.loads(library(storage)[left])["tags"] == ["newer"]


def test_the_same_for_a_loss_that_comes_from_another_device(pair, storage):
    a, b = pair
    b.limit = 50
    b.engine = b._engine()
    lose(b)
    b.sync()
    a.sidecar(PHOTOS[0], tags=["tag 0", "newer"], edits={"exposure": 1})
    whole = dict(a.files())
    a.sync()
    assert a.questions() == [(LOST_SETTINGS, HERE)] and a.state.questions()[0].data["count"] == 8
    assert a.files() == whole
    a.answer(LOST_SETTINGS, HERE, NO)
    a.sync()
    quiet(storage, a, b, whole)


# ---------------------------------------------------------------------------
# Beside deleted and moved photos
# ---------------------------------------------------------------------------
@pytest.fixture
def two(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=5).join()
    b = Device(tmp_path, "b", storage, limit=5).join()
    for folder in ("2024/trip", "2025/walk"):
        for n in range(8):
            a.write(f"{folder}/IMG_{n}.jpg", f"{folder} {n}".encode())
            a.sidecar(f"{folder}/IMG_{n}.jpg", tags=[f"{folder} {n}"])
    a.write("keep.jpg", b"keep")
    settle(a, b)
    return a, b


WALK = [f"2025/walk/IMG_{n}.jpg" for n in range(8)]


def test_settings_that_go_with_their_photos_belong_to_the_big_deletion(two, storage):
    a, b = two
    whole = dict(b.files())
    for photo in PHOTOS:
        b.delete(photo)
    lose(b)
    b.sync()
    assert b.questions() == [(BIG_DELETE, THERE)] and b.state.questions()[0].data["count"] == 8
    b.answer(BIG_DELETE, THERE, NO)
    b.sync()
    assert b.files() == whole == library(storage) and b.questions() == []


@pytest.mark.parametrize("photos_answer", [YES, NO])
@pytest.mark.parametrize("settings_answer", [YES, NO])
def test_a_big_deletion_and_lost_settings_are_two_questions(two, storage, photos_answer, settings_answer):
    """The yes to one is never taken for the other."""
    a, b = two
    whole = dict(b.files())
    for photo in PHOTOS:
        b.delete(photo)
    lose(b)
    lose(b, WALK)
    b.sync()
    assert sorted(b.questions()) == [(BIG_DELETE, THERE), (LOST_SETTINGS, THERE)] and library(storage) == whole
    b.answer(BIG_DELETE, THERE, photos_answer)
    b.sync()
    assert b.questions() == [(LOST_SETTINGS, THERE)] and settings(whole) & set(map(side, WALK)) <= set(library(storage))
    b.answer(LOST_SETTINGS, THERE, settings_answer)
    b.sync()
    expected = dict(whole)
    if photos_answer == YES:
        for photo in PHOTOS:
            del expected[photo], expected[side(photo)]
    if settings_answer == YES:
        for photo in WALK:
            del expected[side(photo)]
    assert b.files() == expected == library(storage) and b.questions() == []
    assert b.sync().changes == 0


def test_a_yes_to_the_settings_alone_leaves_the_big_deletion_waiting(two, storage):
    a, b = two
    for photo in PHOTOS:
        b.delete(photo)
    lose(b)
    lose(b, WALK)
    b.sync()
    b.answer(LOST_SETTINGS, THERE, YES)
    assert b.sync().removed_there == 8 and b.questions() == [(BIG_DELETE, THERE)]
    assert set(PHOTOS) | set(map(side, PHOTOS)) <= set(library(storage))


def moved(photo: str) -> str:
    return photo.replace("2024/trip", "2026/Crete")


@pytest.mark.parametrize("wait", [False, True])
def test_photos_moved_without_their_settings_get_them_back_at_the_new_place(two, storage, wait):
    """Photos dragged to another folder in a file manager, and the old folder removed with its hidden one."""
    a, b = two
    for photo in PHOTOS:
        b.move(photo, moved(photo))
    lose(b)
    (b.root / "2024/trip/.fotothiki").rmdir()
    (b.root / "2024/trip").rmdir()
    b.sync()
    assert b.questions() == [(LOST_SETTINGS, THERE)]
    assert b.state.questions()[0].data["some"] == [moved(photo) for photo in PHOTOS]
    if wait:
        settle(a, b)  # the other device moves its photos meanwhile
        assert b.questions() == [(LOST_SETTINGS, THERE)]
    b.answer(LOST_SETTINGS, THERE, NO)
    b.sync()
    settle(b, a)
    for device in (a, b):
        assert device.questions() == []
        for n, photo in enumerate(PHOTOS):
            assert json.loads(device.files()[side(moved(photo))])["tags"] == [f"2024/trip {n}"]
            assert photo not in device.files() and side(photo) not in device.files()
    assert a.files() == b.files() == library(storage)


@pytest.mark.parametrize("first_with_settings", [False, True])
def test_the_same_when_another_device_moved_them(two, storage, first_with_settings):
    a, b = two
    b.limit = 50
    b.engine = b._engine()
    for photo in PHOTOS:
        b.move(photo, moved(photo))
        if first_with_settings:  # moved with them, and lost at the new place: the storage remembers them there
            b.move(side(photo), side(moved(photo)))
    if first_with_settings:
        b.sync()
        lose(b, [moved(photo) for photo in PHOTOS])
    else:
        lose(b)
    b.sync()
    assert b.questions() == []
    a.sync()
    assert a.questions() == [(LOST_SETTINGS, HERE)]
    a.answer(LOST_SETTINGS, HERE, NO)
    a.sync()
    settle(a, b)
    assert a.questions() == [] == b.questions()
    for n, photo in enumerate(PHOTOS):
        assert json.loads(a.files()[side(moved(photo))])["tags"] == [f"2024/trip {n}"]
    assert a.files() == b.files() == library(storage)


def test_photos_moved_and_edited_in_one_go_are_not_lost_settings(two, storage):
    a, b = two
    for n, photo in enumerate(PHOTOS):
        b.move(photo, moved(photo))
        b.delete(side(photo))
        b.sidecar(moved(photo), tags=[f"2024/trip {n}", "new"])
    b.sync()
    assert b.questions() == []
    settle(a, b)
    assert a.questions() == [] and a.files() == b.files() == library(storage)
