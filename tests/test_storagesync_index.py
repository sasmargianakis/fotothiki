"""Index files and cleaning up record files (design section 2, "The index").

What must hold: a device that joins starts from an index and ends with exactly the library the others have; record
files are removed only when every device that synced lately has read them and an index covers them; a device that was
away so long that what it missed is gone notices it and joins again (which deletes nothing) instead of missing changes;
nothing but a device's own record and index files is ever removed."""

from __future__ import annotations

import pytest
from storagesync_devices import Device, held_on_storage, library, settle

from fotothiki.core import held
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout

OLD = 1_700_000_000


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def storage(clock):
    return MemoryStorage(clock=clock)


@pytest.fixture(autouse=True)
def small_index(monkeypatch):
    monkeypatch.setattr(eng, "INDEX_EVERY", 3)


def files_in(storage, folder):
    return sorted(e.path for e in storage.list(folder, recursive=True) if not e.is_dir)


def busy(device, rounds, tag):
    """One record file per sync: a new photo each time."""
    for n in range(rounds):
        device.write(f"{tag}/IMG_{n}.jpg", b"%s %d" % (tag.encode(), n), when=OLD + n)
        device.sync()


def test_a_device_that_joins_starts_from_an_index_and_gets_everything(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    busy(a, 6, "a")
    a.sidecar("a/IMG_0.jpg", tags=["sea"])
    a.sync()
    assert files_in(storage, layout.index_folder(a.state.device))  # it wrote one
    read = []
    b = Device(tmp_path, "b", storage).join()
    original = b.engine._read_index
    b.engine._read_index = lambda d, n: read.append((d, n)) or original(d, n)
    b.sync()
    assert read and b.files() == a.files()
    assert library(storage) == a.files() and held_on_storage(storage) == []


def test_record_files_go_only_once_every_device_read_them(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    b.sync()  # b has synced: it is counted from now on
    busy(a, 8, "a")
    logs = files_in(storage, layout.log_folder(a.state.device))
    assert len(logs) == 8  # b has read none of them yet: all stay
    b.sync()
    a.sync()
    left = files_in(storage, layout.log_folder(a.state.device))
    assert 1 <= len(left) < 8 and left[-1] == logs[-1]  # read by b and covered by a's index; the newest stays
    c = Device(tmp_path, "c", storage).join()
    c.sync()
    settle(a, b, c)
    assert a.files() == b.files() == c.files()


def test_only_the_newest_index_files_stay(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    busy(a, 20, "a")
    indexes = files_in(storage, layout.index_folder(a.state.device))
    assert 1 <= len(indexes) <= eng.KEEP_INDEXES


def test_a_device_away_for_long_joins_again_and_nothing_is_lost(tmp_path, storage, clock):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    busy(a, 2, "a")
    b.sync()
    clock.now += (eng.AWAY_DAYS + 1) * held.DAY  # b does not sync for months
    a.write("a/late.jpg", b"late", when=OLD)
    busy(a, 8, "more")
    b.write("b/own.jpg", b"made on b while away", when=OLD)
    with pytest.raises(eng.Stopped) as stopped:
        b.sync()
    assert stopped.value.code == eng.OUTDATED
    b.engine.rejoin()
    b.sync()
    settle(a, b)
    assert a.files() == b.files() and b.files()["b/own.jpg"] == b"made on b while away"
    assert a.held() == [] and b.held() == [] and held_on_storage(storage) == []


def test_a_device_that_synced_lately_holds_the_record_files_back(tmp_path, storage, clock):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    busy(a, 2, "a")
    b.sync()
    clock.now += (eng.AWAY_DAYS - 1) * held.DAY  # away, but not for long
    busy(a, 8, "more")
    b.sync()  # nothing it needs was removed
    settle(a, b)
    assert a.files() == b.files()


def test_cleaning_up_touches_only_the_devices_own_files(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    busy(b, 4, "b")
    a.sync()
    others = files_in(storage, layout.log_folder(b.state.device)) + files_in(storage, layout.index_folder(b.state.device))
    whole_library = library(storage)
    busy(a, 12, "a")
    b.sync()
    a.sync()
    assert set(others) <= set(files_in(storage, layout.AREA)) | set()  # b's files are b's to remove
    assert all(library(storage)[k] == v for k, v in whole_library.items())


def test_a_device_restored_from_a_backup_is_caught_by_its_index_too(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    busy(a, 4, "a")
    a.state.put("index_number", "0")  # it remembers less than it has written
    with pytest.raises(eng.Stopped) as stopped:
        a.sync()
    assert stopped.value.code == eng.OUTDATED


def test_a_new_device_can_always_start_somewhere(tmp_path, storage, clock):
    """Three devices that each write and clean up at their own pace; whenever a fourth joins it finds an index
    after which every record file is still there, and ends with the same library."""
    devices = [Device(tmp_path, name, storage).join() for name in "abc"]
    for d in devices:
        d.sync()
    for round_ in range(12):
        for k, d in enumerate(devices):
            if (round_ + k) % 3:  # each device skips one round in three
                d.write(f"{d.name}/r{round_}.jpg", b"%s %d" % (d.name.encode(), round_), when=OLD + round_)
                d.sync()
        clock.now += held.DAY
        if round_ % 4 == 3:
            newcomer = Device(tmp_path, f"new{round_}", storage).join()
            newcomer.sync()
            settle(*devices, newcomer)
            assert newcomer.files() == devices[0].files()
            devices.append(newcomer)
    assert len(files_in(storage, layout.LOG)) < 12 * 3  # cleaning up did happen


KILL_KINDS = ("before", "after")


def kill_scene(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    busy(a, 3, "a")
    busy(b, 3, "b")
    a.sync()
    b.sync()
    busy(a, 3, "more")
    b.write("b/late.jpg", b"late on b", when=OLD)
    return storage, a, b


def run(a, b):
    """The window that is killed: b reads, writes an index and cleans up; then a does the same."""
    b.sync()
    a.sync()


@pytest.mark.parametrize("when", KILL_KINDS)
def test_killed_while_writing_an_index_or_cleaning_up(tmp_path, when):
    from fotothiki.core.storage.memory import Killed
    from storagesync_devices import everywhere

    storage, a, b = kill_scene(tmp_path / "count")
    start = len(storage.calls)
    run(a, b)
    total = len(storage.calls) - start
    assert any(name == "delete" for name, _ in storage.calls[start:])  # the window does clean up
    settle(a, b)
    expected = a.files()
    for n in range(1, total + 1):
        storage, a, b = kill_scene(tmp_path / f"{n}")
        before = everywhere(storage, a, b)
        first = len(storage.calls)

        def stop(number, _name, _paths, n=n, first=first):
            if number - first == n:
                raise Killed()

        setattr(storage.faults, "on_call" if when == "before" else "after_call", stop)
        with pytest.raises(Killed):
            run(a, b)
        storage.faults.on_call = storage.faults.after_call = None
        a.reopen()
        b.reopen()
        a.sync()
        b.sync()  # sends the record the kill held back (a sync that only sends records counts no changes)
        settle(a, b)
        assert a.files() == b.files() == expected, f"another ending: killed {when} call {n}"
        assert before <= everywhere(storage, a, b), f"content lost: killed {when} call {n}"
        c = Device(tmp_path / f"{n}", "c", storage).join()
        c.sync()
        assert c.files() == expected, f"a new device got another library: killed {when} call {n}"
