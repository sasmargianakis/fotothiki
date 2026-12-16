"""One sync, end to end, with pretend devices sharing one storage (docs/design/storage-sync.md, sections 6-12)."""

import json
import os
import shutil

import pytest

from fotothiki.core.storage.base import AREA, HELD
from fotothiki.core.storage.folder import FolderStorage
from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.engine import BIG_DELETE, CONFLICT, SETTINGS, Stopped

from storagesync_devices import Device, everywhere, held_on_storage, library, settle

RAW = b"raw file " * 3000
JPG = b"jpeg " * 500


@pytest.fixture(params=["memory", "folder"])
def storage(request, tmp_path):
    if request.param == "memory":
        return MemoryStorage()
    (tmp_path / "the-storage").mkdir()
    store = FolderStorage(tmp_path / "the-storage")

    def snapshot():
        found = {}
        for folder, _dirs, names in os.walk(tmp_path / "the-storage"):
            for name in names:
                full = os.path.join(folder, name)
                found[os.path.relpath(full, tmp_path / "the-storage").replace(os.sep, "/")] = open(full, "rb").read()
        return found

    store.snapshot = snapshot
    return store


@pytest.fixture
def pair(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    return a, b


def start(a, b, files=None):
    """Both devices hold the same library, synced."""
    for rel, data in (files or {"2024/Κρήτη/IMG_1.ARW": RAW, "2024/Κρήτη/IMG_2.jpg": JPG}).items():
        a.write(rel, data)
    a.sync()
    b.sync()
    assert a.files() == b.files()


# ---------------------------------------------------------------------------
# The plain cases
# ---------------------------------------------------------------------------
def test_first_upload_and_a_second_device_that_joins(pair, storage):
    a, b = pair
    a.write("2024/Κρήτη/IMG_1.ARW", RAW)
    a.write("2024/Κρήτη/IMG_2.jpg", JPG)
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea"])
    (a.root / "2025/empty").mkdir(parents=True)
    done = a.sync()
    assert done.uploaded == 3 and done.left == [] and done.questions == 0
    assert library(storage) == a.files() and held_on_storage(storage) == []
    assert layout.FORMAT_FILE in storage.snapshot()

    got = b.sync()
    assert got.downloaded == 3 and b.files() == a.files() and side in b.files()
    assert "2025/empty" in b.folders()  # an empty folder is made on the other devices too
    assert b.held() == [] and b.leftovers() == []
    # the file's own date travels with it
    assert os.stat(b.root / "2024/Κρήτη/IMG_1.ARW").st_mtime == pytest.approx(
        os.stat(a.root / "2024/Κρήτη/IMG_1.ARW").st_mtime, abs=1e-3
    )
    # and a sync with nothing to do does nothing
    for device in (a, b):
        again = device.sync()
        assert again.changes == 0 and again.left == []


def test_a_changed_file_replaces_the_old_one_which_goes_to_the_holding_folders(pair, storage):
    a, b = pair
    start(a, b)
    a.write("2024/Κρήτη/IMG_2.jpg", b"edited in another program")
    assert a.sync().uploaded == 1
    assert library(storage)["2024/Κρήτη/IMG_2.jpg"] == b"edited in another program"
    assert held_on_storage(storage) == [JPG]  # the old version, kept
    assert b.sync().downloaded == 1
    assert b.files() == a.files() and b.held() == [JPG]


def test_a_deleted_file_goes_to_the_holding_folders_never_away(pair, storage):
    a, b = pair
    start(a, b)
    a.delete("2024/Κρήτη/IMG_1.ARW")
    assert a.sync().removed_there == 1
    assert "2024/Κρήτη/IMG_1.ARW" not in library(storage) and held_on_storage(storage) == [RAW]
    assert b.sync().removed_here == 1
    assert b.files() == a.files() and b.held() == [RAW]
    assert f"{HELD}/" in "".join(storage.snapshot())


def test_a_move_is_sent_and_applied_as_a_move_not_as_a_new_upload(pair, tmp_path):
    a, b = pair
    storage = a.storage
    start(a, b)
    side = a.sidecar("2024/Κρήτη/IMG_1.ARW", tags=["boat"])
    settle(a, b)
    counted = isinstance(storage, MemoryStorage)  # only the in-memory storage keeps a list of its calls
    calls = len(storage.calls) if counted else 0
    a.move("2024/Κρήτη/IMG_1.ARW", "2025/Χανιά/IMG_1.ARW")
    a.move(side, "2025/Χανιά/.fotothiki/IMG_1.ARW.json")
    done = a.sync()
    assert done.moved == 2 and done.uploaded == 0
    if counted:
        writes = [paths for name, paths in storage.calls[calls:] if name == "write" and not paths[0].startswith(AREA)]
        assert writes == []  # the RAW file is not uploaded again
        calls = len(storage.calls)
    assert "2025/Χανιά/IMG_1.ARW" in library(storage) and "2024/Κρήτη/IMG_1.ARW" not in library(storage)
    assert held_on_storage(storage) == []
    got = b.sync()
    assert got.moved == 2 and got.downloaded == 0 and b.files() == a.files()
    if counted:
        reads = [paths for name, paths in storage.calls[calls:] if name == "read" and not paths[0].startswith(AREA)]
        assert reads == []  # and not downloaded again
    assert b.held() == []


def test_a_renamed_folder_moves_every_file_in_it(pair, storage):
    a, b = pair
    start(a, b, {f"2024/trip/IMG_{n}.jpg": b"photo %d" % n for n in range(12)})
    os.rename(a.root / "2024/trip", a.root / "2024/Crete trip")
    assert a.sync().moved == 12
    assert b.sync().moved == 12
    assert b.files() == a.files() and "2024/trip" not in b.folders()
    assert held_on_storage(storage) == [] and b.held() == []


# ---------------------------------------------------------------------------
# Conflicts: nothing is decided silently
# ---------------------------------------------------------------------------
def test_the_same_new_name_on_two_devices_asks_and_changes_nothing(pair, storage):
    a, b = pair
    a.write("new.jpg", b"from a")
    b.write("new.jpg", b"from b")
    a.sync()
    done = b.sync()
    assert b.questions() == [(CONFLICT, "new.jpg")] and done.questions == 1
    assert b.files()["new.jpg"] == b"from b" and library(storage)["new.jpg"] == b"from a"
    b.sync()
    assert b.questions() == [(CONFLICT, "new.jpg")] and b.files()["new.jpg"] == b"from b"  # still waiting


@pytest.mark.parametrize("answer", ["mine", "theirs"])
def test_an_answered_conflict_reaches_every_device_and_the_other_version_is_held(pair, storage, answer):
    a, b = pair
    start(a, b)
    a.write("2024/Κρήτη/IMG_2.jpg", b"edited on a")
    b.write("2024/Κρήτη/IMG_2.jpg", b"edited on b!")
    a.write("other.jpg", b"unrelated")
    a.sync()
    b.sync()
    assert b.questions() == [(CONFLICT, "2024/Κρήτη/IMG_2.jpg")]
    assert b.files()["other.jpg"] == b"unrelated"  # everything else carries on
    b.answer(CONFLICT, "2024/Κρήτη/IMG_2.jpg", answer)
    settle(b, a)
    kept, dropped = (b"edited on b!", b"edited on a") if answer == "mine" else (b"edited on a", b"edited on b!")
    assert a.files() == b.files() and a.files()["2024/Κρήτη/IMG_2.jpg"] == kept
    assert library(storage)["2024/Κρήτη/IMG_2.jpg"] == kept
    assert a.questions() == [] and b.questions() == []
    assert dropped in everywhere(storage, a, b) and JPG in everywhere(storage, a, b)


def test_deleted_on_one_device_and_changed_on_the_other_asks_and_keeps_the_photo(pair, storage):
    a, b = pair
    start(a, b)
    a.delete("2024/Κρήτη/IMG_2.jpg")
    b.write("2024/Κρήτη/IMG_2.jpg", b"edited on b")
    a.sync()
    b.sync()
    assert b.questions() == [(CONFLICT, "2024/Κρήτη/IMG_2.jpg")]
    assert b.files()["2024/Κρήτη/IMG_2.jpg"] == b"edited on b"
    b.answer(CONFLICT, "2024/Κρήτη/IMG_2.jpg", "mine")
    settle(b, a)
    assert a.files()["2024/Κρήτη/IMG_2.jpg"] == b"edited on b" and a.files() == b.files()


def test_deleted_here_and_changed_there_can_be_answered_either_way(pair, storage):
    a, b = pair
    start(a, b)
    a.write("2024/Κρήτη/IMG_2.jpg", b"edited on a")
    b.delete("2024/Κρήτη/IMG_2.jpg")
    a.sync()
    b.sync()
    assert b.questions() == [(CONFLICT, "2024/Κρήτη/IMG_2.jpg")] and "2024/Κρήτη/IMG_2.jpg" not in b.files()
    b.answer(CONFLICT, "2024/Κρήτη/IMG_2.jpg", "mine")  # mine is "deleted"
    settle(b, a)
    assert "2024/Κρήτη/IMG_2.jpg" not in a.files() and a.files() == b.files()
    assert {b"edited on a", JPG} <= everywhere(storage, a, b)


def test_both_sides_ending_with_the_same_content_is_no_conflict(pair, storage):
    a, b = pair
    start(a, b)
    a.write("2024/Κρήτη/IMG_2.jpg", b"the same edit")
    b.write("2024/Κρήτη/IMG_2.jpg", b"the same edit")
    a.sync()
    done = b.sync()
    assert done.questions == 0 and done.changes == 0 and b.held() == []
    assert b.sync().changes == 0


# ---------------------------------------------------------------------------
# Settings files
# ---------------------------------------------------------------------------
def test_tags_added_on_two_devices_are_combined_without_a_question(pair, storage):
    a, b = pair
    start(a, b)
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea"], edits={"exposure": 1.0})
    settle(a, b)
    a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea", "boat"], edits={"exposure": 1.0})
    b.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea", "sunset"], edits={"exposure": 1.0})
    a.sync()
    done = b.sync()
    assert done.combined == 1 and done.questions == 0
    settle(a, b)
    assert a.files() == b.files()
    combined = json.loads(a.files()[side])
    assert combined["tags"][0] == "sea" and sorted(combined["tags"]) == ["boat", "sea", "sunset"]
    assert combined["edits"] == {"exposure": 1.0}
    assert library(storage)[side] == a.files()[side]


def test_edits_changed_on_both_ask_and_the_answer_reaches_every_device(pair, storage):
    a, b = pair
    start(a, b)
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", edits={"exposure": 1.0})
    settle(a, b)
    a.sidecar("2024/Κρήτη/IMG_2.jpg", edits={"exposure": 2.0}, tags=["a"])
    b.sidecar("2024/Κρήτη/IMG_2.jpg", edits={"exposure": -1.0}, tags=["b"])
    a.sync()
    b.sync()
    assert b.questions() == [(SETTINGS, side)]
    assert json.loads(b.files()[side])["edits"] == {"exposure": -1.0}  # untouched while the question is open
    b.answer(SETTINGS, side, json.dumps({"edits": "theirs"}))
    settle(b, a)
    assert a.files() == b.files() and b.questions() == []
    assert json.loads(a.files()[side]) == {"version": 1, "edits": {"exposure": 2.0}, "tags": ["a", "b"]}


def test_a_photo_reset_on_one_device_and_tagged_on_the_other(pair, storage):
    a, b = pair
    start(a, b)
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", edits={"exposure": 1.0}, tags=["sea"])
    settle(a, b)
    a.delete(side)  # that is how the app resets a photo
    b.sidecar("2024/Κρήτη/IMG_2.jpg", edits={"exposure": 1.0}, tags=["sea", "boat"])
    a.sync()
    b.sync()
    settle(a, b)
    assert a.files() == b.files() and json.loads(a.files()[side]) == {"version": 1, "tags": ["boat"]}
    assert a.questions() == [] and b.questions() == []


# ---------------------------------------------------------------------------
# A missing or empty side is never "everything was deleted"
# ---------------------------------------------------------------------------
def test_a_library_folder_that_is_away_or_empty_stops_the_sync_and_changes_nothing(pair, storage, tmp_path):
    a, b = pair
    start(a, b)
    before = storage.snapshot()
    os.rename(a.root, tmp_path / "unplugged")
    with pytest.raises(Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.MISSING
    a.root.mkdir()  # the drive's empty mount point
    with pytest.raises(Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.EMPTY and "Nothing was changed" in stopped.value.message
    (a.root / ".DS_Store").write_bytes(b"junk")  # system junk does not make it "not empty"
    with pytest.raises(Stopped):
        a.sync()
    assert storage.snapshot() == before
    assert b.sync().changes == 0 and len(b.files()) == 2
    # the drive comes back: everything is as it was
    os.rmdir(a.root) if not os.listdir(a.root) else (os.unlink(a.root / ".DS_Store"), os.rmdir(a.root))
    os.rename(tmp_path / "unplugged", a.root)
    assert a.sync().changes == 0


def test_a_storage_without_this_library_stops_the_sync(pair, storage, tmp_path):
    a, b = pair
    start(a, b)
    other = MemoryStorage()
    stranger = Device(tmp_path, "stranger", other).join()
    stranger.write("x.jpg", b"x")
    stranger.sync()
    a.engine.storage = other  # the settings now point at another library's storage
    with pytest.raises(Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.OTHER_LIBRARY
    a.engine.storage = MemoryStorage()  # or at an empty one
    with pytest.raises(Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.NO_LIBRARY
    assert len(a.files()) == 2 and library(other) == {"x.jpg": b"x"}


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a folder that cannot be read")
def test_a_folder_that_cannot_be_read_is_not_taken_for_deleted(pair, storage):
    a, b = pair
    start(a, b)
    os.chmod(a.root / "2024/Κρήτη", 0)
    try:
        done = a.sync()
    finally:
        os.chmod(a.root / "2024/Κρήτη", 0o755)
    assert done.removed_there == 0 and done.problems == 1
    assert len(library(storage)) == 2 and held_on_storage(storage) == []
    assert a.sync().changes == 0


def test_a_file_missing_on_the_storage_is_never_a_reason_to_delete_it_here(pair, storage):
    a, b = pair
    start(a, b)
    storage.delete("2024/Κρήτη/IMG_2.jpg")  # someone removed it with another tool
    for device in (a, b):
        done = device.sync()
        assert done.removed_here == 0 and len(device.files()) == 2


# ---------------------------------------------------------------------------
# Big deletions and a library that went back in time ask first
# ---------------------------------------------------------------------------
def many(count=8):
    return {f"2024/trip/IMG_{n}.jpg": b"photo %d" % n for n in range(count)}


def test_many_deletions_made_here_are_held_back_until_the_owner_says_yes(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=5).join()
    b = Device(tmp_path, "b", storage, limit=5).join()
    start(a, b, {**many(), "keep.jpg": b"keep"})
    for rel in many():
        a.delete(rel)
    a.write("new.jpg", b"new")
    done = a.sync()
    assert done.removed_there == 0 and done.uploaded == 1  # everything else carries on
    assert a.questions() == [(BIG_DELETE, "there")] and a.state.questions()[0].data["count"] == 8
    assert len(library(storage)) == 10
    assert a.sync().removed_there == 0  # still waiting
    a.answer(BIG_DELETE, "there", "yes")
    assert a.sync().removed_there == 8 and a.questions() == []
    assert set(library(storage)) == {"keep.jpg", "new.jpg"} and len(held_on_storage(storage)) == 8


def test_many_deletions_coming_from_another_device_are_held_back_too(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=50).join()
    b = Device(tmp_path, "b", storage, limit=5).join()
    start(a, b, {**many(), "keep.jpg": b"keep"})
    for rel in many():
        a.delete(rel)
    a.sync()
    done = b.sync()
    assert done.removed_here == 0 and b.questions() == [(BIG_DELETE, "here")] and len(b.files()) == 9
    b.answer(BIG_DELETE, "here", "yes")
    assert b.sync().removed_here == 8
    assert set(b.files()) == {"keep.jpg"} and len(b.held()) == 8 and b.questions() == []


def test_a_few_deletions_and_deleted_settings_files_do_not_ask(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=5).join()
    files = {f"2024/IMG_{n}.jpg": b"p%d" % n for n in range(4)}
    for rel in files:
        a.write(rel, files[rel])
        a.sidecar(rel, tags=["x"])
    a.sync()
    for rel in list(files)[:3]:
        a.delete(rel)
    for rel in files:
        a.delete(rel.replace("2024/", "2024/.fotothiki/") + ".json")
    done = a.sync()
    assert done.removed_there == 7 and a.questions() == []


def test_a_library_restored_from_an_older_copy_asks_before_sending_old_files_up(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=5).join()
    files = many()
    for rel, data in files.items():
        a.write(rel, data + b" newest", when=1_800_000_000)
    a.sync()
    for rel, data in files.items():
        a.write(rel, data + b" from the old backup", when=1_700_000_000)
    done = a.sync()
    assert done.uploaded == 0 and a.questions() == [(eng.WENT_BACK, "")]
    assert all(data.endswith(b" newest") for data in library(storage).values())
    a.answer(eng.WENT_BACK, "", "yes")
    assert a.sync().uploaded == 8 and a.questions() == []
    assert len(held_on_storage(storage)) == 8  # the newer versions are kept all the same


# ---------------------------------------------------------------------------
# A device whose own memory cannot be trusted
# ---------------------------------------------------------------------------
def test_a_database_restored_from_a_backup_is_noticed_and_joining_again_deletes_nothing(pair, storage, tmp_path):
    a, b = pair
    start(a, b)
    a.state.close()
    saved = {p.name: p.read_bytes() for p in a.home.iterdir() if p.name.startswith("state.sqlite")}
    a.reopen()
    a.write("later.jpg", b"made after the backup")
    a.delete("2024/Κρήτη/IMG_2.jpg")
    a.sync()
    b.sync()
    a.state.close()
    for p in list(a.home.iterdir()):
        if p.name.startswith("state.sqlite"):
            p.unlink()
    for name, data in saved.items():
        (a.home / name).write_bytes(data)  # the old database is back
    a.reopen()
    before = (a.files(), library(storage))
    with pytest.raises(Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.OUTDATED
    assert (a.files(), library(storage)) == before
    old_id = a.state.device
    a.engine.rejoin()
    assert a.state.device != old_id
    settle(a, b)
    assert a.files() == b.files() and set(a.files()) == {"2024/Κρήτη/IMG_1.ARW", "later.jpg"}
    assert a.held() == [] and JPG in held_on_storage(storage)


def test_two_copies_of_one_device_are_noticed(pair, storage, tmp_path):
    a, b = pair
    start(a, b)
    a.state.close()
    shutil.copytree(a.home, tmp_path / "twin")
    a.reopen()
    twin = Device(tmp_path, "twin", storage)  # a cloned disk: same database, same device id
    assert twin.state.device == a.state.device
    a.write("from-a.jpg", b"a")
    a.sync()
    twin.write("from-twin.jpg", b"twin")
    with pytest.raises(Stopped) as stopped:
        twin.sync()
    assert stopped.value.code in (eng.OUTDATED, eng.COPIED)
    twin.engine.rejoin()
    settle(twin, a, b)
    assert twin.files() == a.files() == b.files() and "from-twin.jpg" in a.files()


def test_two_copies_of_one_device_writing_at_the_same_moment(tmp_path):
    storage = MemoryStorage()  # the test steps in between two storage calls
    a, b = Device(tmp_path, "a", storage).join(), Device(tmp_path, "b", storage).join()
    start(a, b)
    a.state.close()
    shutil.copytree(a.home, tmp_path / "twin")
    a.reopen()
    twin = Device(tmp_path, "twin", storage)
    a.write("from-a.jpg", b"a")
    twin.write("from-twin.jpg", b"twin")
    slipped = []

    def let_a_go_first(_number, name, paths):
        # right before the twin writes its record file, the original writes one with the same number
        if name == "write" and paths[0].startswith(layout.LOG) and not slipped:
            slipped.append(True)
            a.sync()

    storage.faults.on_call = let_a_go_first
    try:
        with pytest.raises(Stopped) as stopped:
            twin.sync()
    finally:
        storage.faults.on_call = None
    assert stopped.value.code == eng.COPIED
    twin.engine.rejoin()
    settle(twin, a, b)
    assert twin.files() == a.files() == b.files() and {"from-a.jpg", "from-twin.jpg"} <= set(a.files())


# ---------------------------------------------------------------------------
# Joining with a library that is already somewhere
# ---------------------------------------------------------------------------
def test_joining_with_the_same_photos_transfers_nothing_and_deletes_nothing(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    files = {"2024/a.ARW": RAW, "2024/b.jpg": JPG, "2024/only-a.jpg": b"only a"}
    for rel, data in files.items():
        a.write(rel, data)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.write("2024/a.ARW", RAW)  # the same photos, copied over by hand earlier
    b.write("2024/b.jpg", b"another version of b")
    b.write("2024/only-b.jpg", b"only b")
    done = b.sync()
    assert done.downloaded == 1 and done.uploaded == 1 and done.removed_here == 0
    assert b.questions() == [(CONFLICT, "2024/b.jpg")] and b.held() == []
    assert b.files()["2024/b.jpg"] == b"another version of b"
    a.sync()
    assert set(a.files()) == set(files) | {"2024/only-b.jpg"} and a.held() == []


def test_joining_with_an_old_copy_asks_about_photos_deleted_elsewhere(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    a.write("kept.jpg", b"kept")
    a.write("deleted-last-month.jpg", b"deleted")
    a.sync()
    a.delete("deleted-last-month.jpg")
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.write("kept.jpg", b"kept")
    b.write("deleted-last-month.jpg", b"deleted")  # an old copy of the library
    b.sync()
    assert b.questions() == [(eng.DELETED_ELSEWHERE, "")] and b.state.questions()[0].data["count"] == 1
    assert "deleted-last-month.jpg" in b.files() and "deleted-last-month.jpg" not in library(storage)
    b.answer(eng.DELETED_ELSEWHERE, "", "theirs")
    settle(b, a)
    assert set(b.files()) == {"kept.jpg"} and b.held() == [b"deleted"] and b.questions() == []


# ---------------------------------------------------------------------------
# Looking again before acting
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("damage", [b"jpeg " * 499 + b"JPEG ", b"something else entirely"])
def test_a_file_on_the_storage_that_is_not_the_recorded_version_is_never_given_its_name_here(pair, storage, damage):
    a, b = pair
    a.write("2024/IMG_2.jpg", JPG)
    a.sync()
    storage.write("2024/IMG_2.jpg", __import__("io").BytesIO(damage), len(damage))  # damaged, or changed by another tool
    done = b.sync()
    assert done.downloaded == 0 and [path for path, _why in done.left] == ["2024/IMG_2.jpg"]
    assert b.files() == {} and b.leftovers() == []
    assert a.sync().removed_here == 0 and a.files() == {"2024/IMG_2.jpg": JPG}


def test_a_file_that_changes_while_it_is_uploaded_never_reaches_the_storage_whole(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("big.ARW", b"A" * 300_000)
    changed = []

    def edit_meanwhile(_number, name, paths):
        if name == "write" and paths == ("big.ARW",) and not changed:
            changed.append(True)
            a.write("big.ARW", b"B" * 300_000, when=1_900_000_000)  # the owner saves it again right now

    storage.faults.on_call = edit_meanwhile
    done = a.sync()
    storage.faults.on_call = None
    if "big.ARW" in library(storage):  # the storage had taken all of it before the change
        assert library(storage)["big.ARW"] in (b"A" * 300_000, b"B" * 300_000)
    else:
        assert [path for path, _why in done.left] == ["big.ARW"]
    a.sync()
    assert library(storage)["big.ARW"] == b"B" * 300_000  # never a mix of the two


def test_a_file_on_the_storage_that_nobody_recorded_is_not_written_over(pair, storage):
    import io

    a, b = pair
    storage.write("2024/IMG_9.jpg", io.BytesIO(b"put there with another tool"), 27)
    a.write("2024/IMG_9.jpg", b"the owner's own photo")
    done = a.sync()
    assert done.uploaded == 0 and library(storage)["2024/IMG_9.jpg"] == b"put there with another tool"
    a.sync()
    assert a.questions() == [(CONFLICT, "2024/IMG_9.jpg")]
    assert a.files()["2024/IMG_9.jpg"] == b"the owner's own photo"
    a.answer(CONFLICT, "2024/IMG_9.jpg", "mine")
    settle(a, b)
    assert b.files()["2024/IMG_9.jpg"] == b"the owner's own photo"
    assert b"put there with another tool" in held_on_storage(storage)


def test_the_same_file_already_on_the_storage_is_not_uploaded_again(tmp_path):
    import io

    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    storage.write("2024/IMG_1.ARW", io.BytesIO(RAW), len(RAW))  # an earlier sync was killed right after its upload
    a.write("2024/IMG_1.ARW", RAW)
    calls = len(storage.calls)
    assert a.sync().uploaded == 1 and a.sync().changes == 0
    writes = [paths for name, paths in storage.calls[calls:] if name == "write" and paths[0] == "2024/IMG_1.ARW"]
    assert writes == [] and held_on_storage(storage) == []  # it is recognised by its content, not sent again


@pytest.mark.skipif(os.name != "posix", reason="needs links")
def test_nothing_is_written_through_a_link_that_leads_out_of_the_library(pair, storage, tmp_path):
    a, b = pair
    a.write("2024/album/IMG_1.jpg", JPG)
    a.sync()
    outside = tmp_path / "outside"
    outside.mkdir()
    (b.root / "2024").mkdir()
    os.symlink(outside, b.root / "2024/album")
    done = b.sync()
    assert done.downloaded == 0 and list(outside.iterdir()) == []


def test_a_name_that_differs_only_by_case_from_one_here_is_left_alone(pair, storage, tmp_path):
    if isinstance(storage, FolderStorage) and (tmp_path / "The-Storage").exists():
        pytest.skip("this file system cannot hold two names that differ only by case, so a folder storage on it cannot")
    a, b = pair
    a.write("2024/IMG_1.JPG", b"from a")
    b.write("2024/img_1.jpg", b"from b")
    a.sync()
    done = b.sync()
    assert b.files() == {"2024/img_1.jpg": b"from b"} and "2024/IMG_1.JPG" in [path for path, _why in done.left]
    assert library(storage) == {"2024/IMG_1.JPG": b"from a", "2024/img_1.jpg": b"from b"}


def test_a_stopped_sync_can_be_cancelled_between_steps_and_carried_on(pair, storage):
    a, b = pair
    for n in range(6):
        a.write(f"2024/IMG_{n}.jpg", b"photo %d" % n)
    seen = []

    def cancel():
        seen.append(True)
        return len(seen) > 4

    with pytest.raises(eng.Cancelled):
        a.engine.sync_once(cancel)
    assert 0 < len(library(storage)) < 6
    a.sync()
    b.sync()
    assert b.files() == a.files() and len(b.files()) == 6


def test_a_file_the_records_know_but_whose_place_on_the_storage_is_empty_is_waited_for(tmp_path):
    """Another device is replacing or removing it right now, or was lost halfway. This device waits and takes
    nothing for deleted; it does not put the file back itself (that could undo a removal being made)."""
    storage = MemoryStorage()
    a, b = Device(tmp_path, "a", storage).join(), Device(tmp_path, "b", storage).join()
    a.write("2024/IMG_1.ARW", RAW)
    a.write("2024/IMG_2.jpg", JPG)
    a.sync()
    batch = f"{HELD}/20260101T000000Z_{a.state.device}"
    storage.move("2024/IMG_1.ARW", f"{batch}/2024/IMG_1.ARW")  # as far as the other sync got
    done = b.sync()
    assert done.left == [("2024/IMG_1.ARW", "missing on the storage")] and done.removed_here == 0
    assert b.files() == {"2024/IMG_2.jpg": JPG} and b.leftovers() == []
    assert a.sync().removed_here == 0 and len(a.files()) == 2  # and the device that has it keeps it
    assert library(storage) == {"2024/IMG_2.jpg": JPG} and held_on_storage(storage) == [RAW]
    # a device that has the file and changes it puts its version into the empty place
    a.write("2024/IMG_1.ARW", b"edited on a")
    assert a.sync().uploaded == 1 and b.sync().downloaded == 1
    assert a.files() == b.files() == library(storage)


def test_put_back_only_copies_out_of_the_holding_folder_onto_a_free_name(tmp_path):
    import io

    from fotothiki.core.storage.base import AlreadyThere
    from fotothiki.core.storagesync.steps import EngineStorage, Forbidden

    storage = MemoryStorage()
    held = f"{HELD}/20260101T000000Z_0123456789abcdef/a.jpg"
    storage.write(held, io.BytesIO(b"held"), 4)
    storage.write("taken.jpg", io.BytesIO(b"taken"), 5)
    steps = EngineStorage(storage, "0123456789abcdef", "20260101T000000Z")
    with pytest.raises(AlreadyThere):
        steps.put_back(held, "taken.jpg")
    with pytest.raises(Forbidden):
        steps.put_back("taken.jpg", "copy.jpg")
    with pytest.raises(Forbidden):
        steps.put_back(held, f"{AREA}/x")
    steps.put_back(held, "a.jpg")
    assert storage.snapshot() == {held: b"held", "taken.jpg": b"taken", "a.jpg": b"held"}


# ---------------------------------------------------------------------------
# Moves that meet something else (design, sections 7 and 8)
# ---------------------------------------------------------------------------
def test_moved_on_one_device_and_edited_on_the_other_both_apply(pair, storage):
    a, b = pair
    start(a, b)
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea"])
    settle(a, b)
    # on a: the photo and its settings file move to another folder
    a.move("2024/Κρήτη/IMG_2.jpg", "2025/best/IMG_2.jpg")
    a.move(side, "2025/best/.fotothiki/IMG_2.jpg.json")
    # on b, meanwhile: the photo gets another tag
    b.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea", "boat"])
    b.sync()
    done = a.sync()
    assert done.questions == 0 and done.moved == 2 and done.uploaded == 0
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert set(a.files()) == {"2024/Κρήτη/IMG_1.ARW", "2025/best/IMG_2.jpg", "2025/best/.fotothiki/IMG_2.jpg.json"}
    assert json.loads(a.files()["2025/best/.fotothiki/IMG_2.jpg.json"])["tags"] == ["sea", "boat"]
    assert a.questions() == [] and b.questions() == []


def test_moved_on_one_device_and_the_photo_itself_changed_on_the_other(pair, storage):
    a, b = pair
    start(a, b)
    a.move("2024/Κρήτη/IMG_2.jpg", "2025/IMG_2.jpg")
    b.write("2024/Κρήτη/IMG_2.jpg", b"retouched on b")
    b.sync()
    a.sync()
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert a.files()["2025/IMG_2.jpg"] == b"retouched on b" and "2024/Κρήτη/IMG_2.jpg" not in a.files()
    assert JPG in a.held()  # the version a had, kept


def test_moved_on_one_device_and_deleted_on_the_other_keeps_the_photo_at_its_new_place(pair, storage):
    a, b = pair
    start(a, b)
    a.move("2024/Κρήτη/IMG_2.jpg", "2025/IMG_2.jpg")
    b.delete("2024/Κρήτη/IMG_2.jpg")
    b.sync()
    a.sync()
    settle(a, b)
    assert a.files() == b.files() == library(storage) and a.files()["2025/IMG_2.jpg"] == JPG
    assert a.questions() == [] and b.questions() == []


@pytest.mark.parametrize("answer", ["mine", "theirs"])
def test_moved_to_two_different_places_asks_which_one(pair, storage, answer):
    a, b = pair
    start(a, b)
    a.move("2024/Κρήτη/IMG_2.jpg", "2025/a-chose/IMG_2.jpg")
    b.move("2024/Κρήτη/IMG_2.jpg", "2025/b-chose/IMG_2.jpg")
    a.sync()
    done = b.sync()
    assert b.questions() == [(eng.TWO_PLACES, "2024/Κρήτη/IMG_2.jpg")] and done.uploaded == 0 and done.downloaded == 0
    asked = {k: v for k, v in b.state.questions()[0].data.items() if k != "seen"}  # ("seen": what it was asked about)
    assert asked == {"here": "2025/b-chose/IMG_2.jpg", "there": "2025/a-chose/IMG_2.jpg"}
    assert "2025/b-chose/IMG_2.jpg" in b.files() and "2025/a-chose/IMG_2.jpg" not in b.files()  # nothing yet
    b.sync()
    assert b.questions() == [(eng.TWO_PLACES, "2024/Κρήτη/IMG_2.jpg")]
    b.answer(eng.TWO_PLACES, "2024/Κρήτη/IMG_2.jpg", answer)
    settle(b, a)
    kept = "2025/b-chose/IMG_2.jpg" if answer == "mine" else "2025/a-chose/IMG_2.jpg"
    assert a.files() == b.files() == library(storage)
    assert {path for path in a.files() if path.endswith("IMG_2.jpg")} == {kept}
    assert a.questions() == [] and b.questions() == [] and a.held() == [] and b.held() == []
    assert held_on_storage(storage) == []  # one photo, moved: never uploaded or held twice


# ---------------------------------------------------------------------------
# One sync of a device at a time
# ---------------------------------------------------------------------------
def test_a_second_sync_of_the_same_device_does_not_start_while_one_runs(tmp_path):
    from fotothiki.core.storagesync.check import check_storage
    from fotothiki.core.storagesync.state import State

    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage, transfers=1).join()  # one transfer: the hook opens the app once, here
    a.write("2024/IMG_1.ARW", RAW)
    a.write("2024/IMG_2.jpg", JPG)
    tried = []
    device = a.state.device  # read here: the hook may run on a transfer's worker, which never uses a's database

    def twice(_number, name, _paths):
        if name == "write" and not tried:
            # the app was opened a second time, on the same library and the same sync data
            second_state = State(a.home / "state.sqlite")
            second = eng.Engine(a.root, storage, second_state, name="a")
            before = dict(storage.snapshot())
            for start in (second.sync_once, lambda: check_storage(second), second.rejoin):
                with pytest.raises(eng.Stopped) as stopped:
                    start()
                tried.append(stopped.value.code)
            assert storage.snapshot() == before and second_state.device == device
            second_state.close()

    storage.faults.on_call = twice
    done = a.sync()
    storage.faults.on_call = None
    assert tried == [eng.RUNNING] * 3
    assert done.uploaded == 2 and library(storage) == a.files()
    assert a.sync().changes == 0  # and it is free again afterwards


def test_a_sync_that_was_killed_does_not_keep_the_next_one_out(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("2024/IMG_1.ARW", RAW)

    def stop(_number, name, _paths):
        if name == "write":
            raise Killed()

    storage.faults.on_call = stop
    with pytest.raises(Killed):
        a.sync()
    storage.faults.on_call = None
    assert a.sync().uploaded == 1  # the same process, without starting the app again
    a.reopen()
    assert a.sync().changes == 0


# ---------------------------------------------------------------------------
# A folder removed elsewhere, and what the system left in it here
# ---------------------------------------------------------------------------
# (One photo elsewhere stays: a library that loses every file at once stops the sync instead.)
STAYS = {"2024/Κρήτη/IMG_1.ARW": RAW, "2024/Κρήτη/IMG_2.jpg": JPG, "2023/stays.jpg": b"stays"}


def test_system_clutter_does_not_keep_a_removed_folder_and_is_held_not_deleted(pair, storage):
    a, b = pair
    start(a, b, STAYS)
    (b.root / "2024/Κρήτη/.DS_Store").write_bytes(b"finder's notes")
    (b.root / "2024/Κρήτη/Thumbs.db").write_bytes(b"windows thumbnails")
    (b.root / "2024/Κρήτη/._IMG_2.jpg").write_bytes(b"apple double")
    for name in ("IMG_1.ARW", "IMG_2.jpg"):
        a.delete(f"2024/Κρήτη/{name}")
    (a.root / "2024/Κρήτη").rmdir()
    settle(a, b)
    assert not (b.root / "2024/Κρήτη").exists()
    assert {b"finder's notes", b"windows thumbnails", b"apple double"} <= set(b.held())
    assert a.files() == b.files() == library(storage) and a.folders() == b.folders()


@pytest.mark.parametrize("extra", ["notes.txt.sync-conflict-1", "sub", "late.jpg"])
def test_a_removed_folder_stays_while_it_holds_anything_but_system_clutter(pair, storage, extra):
    a, b = pair
    start(a, b, STAYS)
    (b.root / "2024/Κρήτη/.DS_Store").write_bytes(b"finder's notes")
    for name in ("IMG_1.ARW", "IMG_2.jpg"):
        a.delete(f"2024/Κρήτη/{name}")
    (a.root / "2024/Κρήτη").rmdir()
    a.sync()
    if extra == "sub":
        (b.root / "2024/Κρήτη/.Trash-1000").mkdir()  # a folder the sync never touches
    else:
        (b.root / "2024/Κρήτη" / extra).write_bytes(b"something of the owner's")
    b.sync()
    assert (b.root / "2024/Κρήτη/.DS_Store").read_bytes() == b"finder's notes"  # nothing was moved out
    assert b"finder's notes" not in b.held()
    if extra == "late.jpg":  # a new photo in the folder: the folder comes back for everyone
        settle(b, a)
        assert a.files() == library(storage) == {
            "2024/Κρήτη/late.jpg": b"something of the owner's", "2023/stays.jpg": b"stays",
        }  # fmt: skip
        # the clutter is never synced
        assert set(b.files()) == {"2024/Κρήτη/late.jpg", "2024/Κρήτη/.DS_Store", "2023/stays.jpg"}


# ---------------------------------------------------------------------------
# A large upload that was interrupted continues where it stopped
# ---------------------------------------------------------------------------
BIG = os.urandom(50_000)
PHOTO = "2024/video.mov"


def resuming(tmp_path, kind="renaming"):
    """A device that continues uploads from 1,000 bytes up, and a list of where each upload of PHOTO started."""
    from fotothiki.core.storage.base import Abilities
    from test_storagesync_steps import TwoStepMove

    if kind == "copying":  # a storage like S3: a move is a copy and a delete, a replace is one step
        storage = TwoStepMove(abilities=Abilities(True, True, True, one_step_move=False, real_folders=True, resumes_uploads=True))
    else:
        storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.engine.resume_from = 1000
    started = []
    real = storage.write

    def write(path, source, size, **kwargs):
        if path == PHOTO:
            started.append((source.tell(), kwargs.get("resume_key")))
        return real(path, source, size, **kwargs)

    storage.write = write
    return storage, a, started


def drop_upload_after(storage, count, path=PHOTO):
    """The connection drops once, after ``count`` bytes of the next upload of ``path``."""

    def arm(_number, name, paths):
        if name == "write" and paths and paths[0] == path:
            storage.faults.drop_write_after = count
            storage.faults.on_call = None

    storage.faults.on_call = arm


def kept_uploads(storage):
    return {key: bytes(data) for key, data in storage._kept.items() if data}


@pytest.mark.parametrize("kind", ["renaming", "copying"])
def test_an_interrupted_upload_continues_where_it_stopped(tmp_path, kind):
    from fotothiki.core.storage.base import Offline

    storage, a, started = resuming(tmp_path, kind)
    a.write(PHOTO, BIG)
    drop_upload_after(storage, 20_000)
    with pytest.raises(Offline):
        a.sync()
    assert library(storage) == {} and len(kept_uploads(storage)) == 1
    a.reopen()
    a.engine.resume_from = 1000
    done = a.sync()
    assert done.uploaded == 1 and done.left == []
    assert [offset for offset, _key in started] == [0, 20_000] and started[0][1] == started[1][1] is not None
    assert library(storage) == {PHOTO: BIG} and kept_uploads(storage) == {}
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.files() == {PHOTO: BIG}  # the record's fingerprint is that of the whole file


@pytest.mark.parametrize("kind", ["renaming", "copying"])
def test_a_new_version_whose_upload_was_interrupted_continues_too(tmp_path, kind):
    from fotothiki.core.storage.base import Offline

    storage, a, started = resuming(tmp_path, kind)
    old = os.urandom(40_000)
    a.write(PHOTO, old)
    a.sync()
    a.write(PHOTO, BIG)
    drop_upload_after(storage, 30_000)
    with pytest.raises(Offline):
        a.sync()
    assert old in everywhere(storage, a)  # the version it replaces is in its place or in the holding folder
    done = a.sync()
    assert done.uploaded == 1 and [offset for offset, _key in started][-1] == 30_000
    assert library(storage) == {PHOTO: BIG} and old in held_on_storage(storage)


def test_small_files_and_storages_that_cannot_continue_start_again(tmp_path):
    from fotothiki.core.storage.base import Abilities, Offline

    storage, a, started = resuming(tmp_path)
    a.engine.resume_from = len(BIG) + 1  # too small to be worth it
    a.write(PHOTO, BIG)
    drop_upload_after(storage, 20_000)
    with pytest.raises(Offline):
        a.sync()
    a.sync()
    assert started == [(0, None), (0, None)] and library(storage) == {PHOTO: BIG}

    other = MemoryStorage(abilities=Abilities(True, True, True, one_step_move=True, real_folders=True, resumes_uploads=False))
    c = Device(tmp_path, "c", other).join()
    c.engine.resume_from = 1000
    c.write(PHOTO, BIG)
    calls = []
    other.faults.on_call = lambda _n, name, _p: calls.append(name)
    c.sync()
    assert "resume_offset" not in calls and library(other) == {PHOTO: BIG}


@pytest.mark.parametrize("change", ["other content", "saved again"])
def test_a_photo_that_was_saved_again_never_continues_the_older_upload(tmp_path, change):
    from fotothiki.core.storage.base import Offline

    storage, a, started = resuming(tmp_path)
    a.write(PHOTO, BIG, when=1_700_000_000)
    drop_upload_after(storage, 20_000)
    with pytest.raises(Offline):
        a.sync()
    # the same size both times, so only the fingerprint and the date can tell the uploads apart
    now = os.urandom(len(BIG)) if change == "other content" else BIG
    a.write(PHOTO, now, when=1_700_000_500)
    done = a.sync()
    assert done.uploaded == 1 and [offset for offset, _key in started] == [0, 0]
    assert started[0][1] != started[1][1]
    assert library(storage) == {PHOTO: now}


@pytest.mark.parametrize("kind", ["renaming", "copying"])
@pytest.mark.parametrize("first", [False, True])
def test_a_continued_upload_that_is_not_the_file_is_held_and_the_file_is_sent_again(tmp_path, kind, first):
    """What the storage kept of an upload turns out not to be the start of the file (it must never happen; the
    upload is read back all the same)."""
    from fotothiki.core.storage.base import Offline

    storage, a, started = resuming(tmp_path, kind)
    old = os.urandom(40_000)
    if not first:
        a.write(PHOTO, old)
        a.sync()
    a.write(PHOTO, BIG)
    drop_upload_after(storage, 20_000)
    with pytest.raises(Offline):
        a.sync()
    (key,) = kept_uploads(storage)
    wrong = os.urandom(20_000)
    storage._kept[key] = wrong
    done = a.sync()
    assert done.uploaded == 1 and done.left == []
    assert [offset for offset, _key in started][-2:] == [20_000, 0]  # continued, found wrong, sent whole
    assert library(storage) == {PHOTO: BIG}
    assert wrong + BIG[20_000:] in held_on_storage(storage)  # not deleted: held like everything else
    if not first:
        assert old in held_on_storage(storage)
    assert a.state.get("resume_salt") == "1"
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.files() == {PHOTO: BIG}


def test_a_file_that_changed_while_it_was_uploaded_ends_every_upload_that_was_kept(tmp_path):
    from fotothiki.core.storage.base import Offline

    storage, a, started = resuming(tmp_path)
    other_photo = "2024/other.mov"
    a.write(other_photo, os.urandom(30_000), when=1_700_000_000)
    drop_upload_after(storage, 10_000, other_photo)
    with pytest.raises(Offline):
        a.sync()
    assert len(kept_uploads(storage)) == 1
    large = os.urandom(2_500_000)  # read in several pieces, so the first ones are with the storage already
    a.write(PHOTO, large, when=1_700_000_000)

    def meddle(_number, name, paths):
        if name == "write" and paths and paths[0] == PHOTO:
            storage.faults.on_call = None
            with open(a.root / PHOTO, "r+b") as handle:  # another program writes into the file, in place
                handle.seek(100)
                handle.write(b"changed while it was uploaded")

    storage.faults.on_call = meddle
    first = a.sync()
    assert (PHOTO, "busy") in first.left and PHOTO not in library(storage)
    assert a.state.get("resume_salt") == "1"
    assert any(b"changed while it was uploaded" in data for data in kept_uploads(storage).values())
    # the file is put back exactly as it was, date included: the upload that was kept holds the changed bytes
    a.write(PHOTO, large, when=1_700_000_000)
    started.clear()
    again = a.sync()
    assert again.left == [] and [offset for offset, _key in started] == [0]
    assert library(storage)[PHOTO] == large and len(library(storage)) == 2


def test_what_names_an_upload_that_can_be_continued(tmp_path):
    """This device, the file's fingerprint and its date, and the count of uploads that ended badly."""
    storage, a, _started = resuming(tmp_path)
    b = Device(tmp_path, "b", storage).join()
    key = a.engine._resume_key("fingerprint-1", 5)
    assert key == a.engine._resume_key("fingerprint-1", 5) and len(key) == 64
    assert key != a.engine._resume_key("fingerprint-2", 5)
    assert key != a.engine._resume_key("fingerprint-1", 6)
    assert key != b.engine._resume_key("fingerprint-1", 5)
    a.engine._distrust_uploads()
    assert key != a.engine._resume_key("fingerprint-1", 5)
    assert a.state.device not in key and "fingerprint" not in key
