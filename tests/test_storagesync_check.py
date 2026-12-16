"""Check storage: the whole storage against the records (docs/design/storage-sync.md, section 11)."""

import io

import pytest

from fotothiki.core.storage.base import HELD
from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync.check import check_storage

from storagesync_devices import Device, everywhere, held_on_storage, library, settle

RAW = b"raw photo " * 40
JPG = b"jpeg photo " * 30


@pytest.fixture
def storage():
    return MemoryStorage()


@pytest.fixture
def pair(tmp_path, storage):
    a, b = Device(tmp_path, "a", storage).join(), Device(tmp_path, "b", storage).join()
    a.write("2024/IMG_1.ARW", RAW)
    a.write("2024/IMG_2.jpg", JPG)
    a.sync()
    b.sync()
    return a, b


def put(storage, path, data):
    return storage.write(path, io.BytesIO(data), len(data))


def test_a_storage_that_matches_its_records_is_left_exactly_as_it_is(pair, storage):
    a, b = pair
    before = dict(storage.snapshot())
    files = (a.files(), b.files())
    report = check_storage(a.engine)
    assert report.clean and report.files == 2
    assert storage.snapshot() == before and (a.files(), b.files()) == files
    assert a.sync().changes == 0 and b.sync().changes == 0


def test_a_file_nobody_wrote_down_is_adopted_and_reaches_every_device(pair, storage):
    a, b = pair
    put(storage, "2025/from-the-web/IMG_9.jpg", b"put there by hand")
    report = check_storage(a.engine)
    assert report.adopted == ["2025/from-the-web/IMG_9.jpg"] and not report.recorded
    assert "2025/from-the-web/IMG_9.jpg" not in a.files()  # the check itself changes no library folder
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert a.files()["2025/from-the-web/IMG_9.jpg"] == b"put there by hand"
    assert check_storage(b.engine).clean


def test_a_file_put_where_a_photo_was_deleted_is_adopted_not_removed(pair, storage):
    a, b = pair
    a.delete("2024/IMG_2.jpg")
    settle(a, b)
    put(storage, "2024/IMG_2.jpg", b"somebody put another one here")
    assert check_storage(b.engine).adopted == ["2024/IMG_2.jpg"]
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert a.files()["2024/IMG_2.jpg"] == b"somebody put another one here"


def test_a_file_with_another_content_than_its_record_is_written_down_as_it_is(pair, storage):
    a, b = pair
    storage.write("2024/IMG_2.jpg", io.BytesIO(b"changed on the storage itself"), 29)
    before = everywhere(storage, a, b)
    report = check_storage(a.engine)
    assert report.recorded == ["2024/IMG_2.jpg"] and not report.adopted
    settle(a, b)
    # neither device had touched its copy: both take the storage's file, their old one is held
    assert a.files() == b.files() == library(storage)
    assert a.files()["2024/IMG_2.jpg"] == b"changed on the storage itself"
    assert JPG in a.held() and JPG in b.held()
    assert before <= everywhere(storage, a, b)


def test_another_content_on_the_storage_and_a_change_here_becomes_a_question(pair, storage):
    a, b = pair
    storage.write("2024/IMG_2.jpg", io.BytesIO(b"changed on the storage itself"), 29)
    a.write("2024/IMG_2.jpg", b"and edited on a meanwhile")
    assert check_storage(a.engine).recorded == ["2024/IMG_2.jpg"]
    a.sync()
    assert a.questions() == [(eng.CONFLICT, "2024/IMG_2.jpg")]
    assert a.files()["2024/IMG_2.jpg"] == b"and edited on a meanwhile"
    assert library(storage)["2024/IMG_2.jpg"] == b"changed on the storage itself"


def strand(storage, device, path, *, close):
    """As far as a replace got before its device was lost: the old file is in the holding folder."""
    batch = f"{HELD}/20260101T000000Z_{device.state.device}"
    storage.move(path, f"{batch}/{path}")
    if close:
        put(storage, f"{batch}/.closed", b"")


def test_an_empty_place_is_filled_from_the_holding_folder(pair, storage):
    a, b = pair
    strand(storage, a, "2024/IMG_1.ARW", close=True)
    a.delete("2024/IMG_1.ARW")  # so only the holding folder has it; not synced
    a.reopen()
    c_report = check_storage(b.engine)
    assert c_report.put_back == ["2024/IMG_1.ARW"] and not c_report.missing
    assert library(storage) == {"2024/IMG_1.ARW": RAW, "2024/IMG_2.jpg": JPG}
    assert held_on_storage(storage).count(RAW) == 1  # copied out; the held one stays its 30 days
    assert check_storage(b.engine).clean


def test_a_batch_that_is_still_open_is_not_touched_but_this_devices_copy_fills_the_place(pair, storage):
    a, b = pair
    batch_time = "20260101T000000Z"
    strand(storage, a, "2024/IMG_1.ARW", close=False)
    b.engine.clock = lambda: 1767225600.0 + 3600  # one hour after that batch was begun
    report = check_storage(b.engine)
    assert report.put_back == [] and report.sent_again == ["2024/IMG_1.ARW"]
    assert library(storage)["2024/IMG_1.ARW"] == RAW
    assert batch_time in next(iter(p for p in storage.snapshot() if p.startswith(HELD)))


def test_an_open_batch_older_than_a_day_counts_as_abandoned(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    a.write("2024/IMG_1.ARW", RAW)
    a.sync()
    c = Device(tmp_path, "c", storage).join()  # has nothing yet: it cannot send the file again itself
    strand(storage, a, "2024/IMG_1.ARW", close=False)
    c.engine.clock = lambda: 1767225600.0 + 3600
    assert check_storage(c.engine).missing == ["2024/IMG_1.ARW"]
    assert "2024/IMG_1.ARW" not in library(storage)
    c.engine.clock = lambda: 1767225600.0 + 86400 + 60
    assert check_storage(c.engine).put_back == ["2024/IMG_1.ARW"]
    assert library(storage)["2024/IMG_1.ARW"] == RAW


def test_a_held_file_of_the_same_name_but_another_content_is_never_put_back(pair, storage):
    a, b = pair
    second = JPG.upper()  # the same size, another content
    a.write("2024/IMG_2.jpg", second)
    settle(a, b)  # the first version is in a closed batch now
    assert JPG in held_on_storage(storage) and len(second) == len(JPG)
    storage.delete("2024/IMG_2.jpg")
    for device in (a, b):
        device.delete("2024/IMG_2.jpg")
        device.reopen()
    report = check_storage(a.engine)
    assert report.missing == ["2024/IMG_2.jpg"] and not report.put_back
    assert "2024/IMG_2.jpg" not in library(storage)


def test_a_missing_file_is_reported_and_no_device_takes_it_for_deleted(pair, storage):
    a, b = pair
    storage.delete("2024/IMG_1.ARW")
    c = Device(a.root.parent.parent, "c", storage).join()
    c.sync()
    report = check_storage(c.engine)
    assert report.missing == ["2024/IMG_1.ARW"]
    assert a.sync().removed_here == 0 and b.sync().removed_here == 0
    assert a.files()["2024/IMG_1.ARW"] == RAW
    # a device that has it fills the place when it checks
    assert check_storage(a.engine).sent_again == ["2024/IMG_1.ARW"]
    settle(a, b, c)
    assert a.files() == b.files() == c.files() == library(storage)


def test_the_check_never_removes_replaces_or_moves_anything(pair, storage):
    a, b = pair
    put(storage, "stray.jpg", b"stray")
    storage.write("2024/IMG_2.jpg", io.BytesIO(b"changed on the storage itself"), 29)
    strand(storage, a, "2024/IMG_1.ARW", close=True)
    start = len(storage.calls)
    before = dict(storage.snapshot())
    check_storage(b.engine)
    for name, _paths in storage.calls[start:]:
        assert name not in ("delete", "move", "remove_folder"), name
    after = storage.snapshot()
    assert all(after.get(path) == data for path, data in before.items())  # everything that was there still is


def test_the_check_killed_anywhere_loses_nothing_and_the_next_one_finishes(tmp_path):
    def scene(folder):
        storage = MemoryStorage()
        a, b = Device(folder, "a", storage).join(), Device(folder, "b", storage).join()
        a.write("2024/IMG_1.ARW", RAW)
        a.write("2024/IMG_2.jpg", JPG)
        a.sync()
        b.sync()
        put(storage, "stray.jpg", b"stray")
        storage.write("2024/IMG_2.jpg", io.BytesIO(b"changed on the storage itself"), 29)
        strand(storage, a, "2024/IMG_1.ARW", close=True)
        return storage, a, b

    def ending(a, b):
        check_storage(b.engine)
        settle(a, b)
        return a.files(), b.files(), library(a.storage)

    storage, a, b = scene(tmp_path / "unbroken")
    start = len(storage.calls)
    check_storage(b.engine)
    total = len(storage.calls) - start
    settle(a, b)
    unbroken = (a.files(), b.files(), library(storage))
    assert unbroken[0] == unbroken[1] == unbroken[2] and set(unbroken[0]) == {"2024/IMG_1.ARW", "2024/IMG_2.jpg", "stray.jpg"}
    assert total >= 12
    for when in ("on_call", "after_call"):
        for n in range(1, total + 1):
            storage, a, b = scene(tmp_path / f"{when}-{n}")
            before = everywhere(storage, a, b)
            first = len(storage.calls)

            def stop(number, _name, _paths, n=n, first=first):
                if number - first == n:
                    raise Killed()

            setattr(storage.faults, when, stop)
            with pytest.raises(Killed):
                check_storage(b.engine)
            storage.faults.on_call = storage.faults.after_call = None
            assert before <= everywhere(storage, a, b), f"content lost: {when} {n}"
            b.reopen()
            assert ending(a, b) == unbroken, f"another ending: {when} {n}"
            assert before <= everywhere(storage, a, b)


def test_names_the_sync_never_touches_are_not_adopted(pair, storage):
    a, b = pair
    put(storage, "2024/.DS_Store", b"junk")
    put(storage, "2024/Thumbs.db", b"junk")
    put(storage, "2024/.unison.IMG_3.jpg.0001.unison.tmp", b"half a copy")
    assert check_storage(a.engine).clean


def test_the_check_needs_a_device_that_is_set_up(tmp_path, storage):
    loner = Device(tmp_path, "x", storage)
    with pytest.raises(eng.Stopped) as stopped:
        check_storage(loner.engine)
    assert stopped.value.code == eng.NOT_SET_UP
