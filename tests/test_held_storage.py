"""The storage's holding folder: the only place files leave a storage for good (design, section 9)."""

import io
from datetime import datetime

import pytest

from fotothiki.core import held
from fotothiki.core.storage.base import AREA, HELD
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.steps import EngineStorage, Forbidden, HeldStorage

from storagesync_devices import Device, held_on_storage, library

DEVICE = "0123456789abcdef"
DAY = 86400.0


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        self.now += 1.0
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return MemoryStorage(clock=clock)


def hold(store, stamp, files, *, close=True):
    """One sync's batch: ``files`` removed from the library into the holding folder."""
    steps = EngineStorage(store, DEVICE, stamp)
    for path, data in files.items():
        steps.remove(path, store.write(path, io.BytesIO(data), len(data)))
    if close:
        steps.close_batch()
    return f"{stamp}_{DEVICE}"


def test_batches_are_listed_with_their_count_size_and_the_storages_date(store, clock):
    one = hold(store, "20270101T000000Z", {"2024/a.jpg": b"aaa", "2024/b.jpg": b"bbbbb"})
    two = hold(store, "20270102T000000Z", {"c.jpg": b"c"}, close=False)
    found = held.storage_batches(HeldStorage(store))
    assert [(b.name, b.closed, b.count, b.size) for b in found] == [(one, True, 2, 8), (two, False, 1, 1)]
    assert found[0].held_at == store.stat(f"{HELD}/{one}/.closed").modified
    assert found[1].held_at is None  # not closed: no age yet


def test_only_batches_whose_days_are_over_go_and_nothing_else_is_touched(store, clock):
    store.write("kept/in-library.jpg", io.BytesIO(b"library"), 7)
    old = hold(store, "20270101T000000Z", {"2024/a.jpg": b"aaa", "2024/deep/b.jpg": b"bbbbb"})
    clock.now += 20 * DAY
    young = hold(store, "20270121T000000Z", {"c.jpg": b"c"})
    clock.now += 11 * DAY  # the old batch is 31 days old now, the young one 11
    own = dict(store.snapshot())
    removed = held.expire_storage(HeldStorage(store), 30, clock())
    assert removed == (2, 8)
    left = store.snapshot()
    assert not any(path.startswith(f"{HELD}/{old}/") for path in left)
    assert {p: d for p, d in left.items() if not p.startswith(f"{HELD}/{old}/")} == {
        p: d for p, d in own.items() if not p.startswith(f"{HELD}/{old}/")
    }
    assert f"{HELD}/{old}" not in store.folders() and f"{HELD}/{young}" in store.folders()
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (0, 0)


def test_a_batch_is_kept_for_its_full_days_and_never_fewer_than_one(store, clock):
    hold(store, "20270101T000000Z", {"a.jpg": b"aaa"})
    marked = store.stat(f"{HELD}/20270101T000000Z_{DEVICE}/.closed").modified
    assert held.expire_storage(HeldStorage(store), 30, marked + 30 * DAY - 1) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 0, marked + DAY - 1) == (0, 0)  # "0 days" still means one
    assert held.expire_storage(HeldStorage(store), 30, marked + 30 * DAY) == (1, 3)


def test_a_device_with_a_wrong_clock_cannot_empty_a_batch_early(store, clock):
    # The batch is named after the device's clock, which says 2020. The storage knows better.
    hold(store, "20200101T000000Z", {"a.jpg": b"aaa"})
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (0, 0)
    assert len(held_on_storage(store)) == 1


def test_a_batch_that_was_never_closed_is_closed_first_and_then_gets_its_full_days(store, clock):
    """Its device was lost in the middle of a sync. (The test's clock stands at 15 January 2027.)"""
    name = hold(store, "20270101T000000Z", {"a.jpg": b"aaa"}, close=False)
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (0, 0)
    assert store.stat(f"{HELD}/{name}/.closed") is not None  # its days start now
    clock.now += 29 * DAY
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (0, 0)
    clock.now += 2 * DAY
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (1, 3)
    assert not any(path.startswith(f"{HELD}/{name}") for path in store.snapshot())


def test_a_batch_begun_less_than_a_day_ago_is_left_open(store, clock):
    name = hold(store, "20270115T073000Z", {"a.jpg": b"aaa"}, close=False)  # half an hour before the clock
    assert held.expire_storage(HeldStorage(store), 1, clock()) == (0, 0)
    assert store.stat(f"{HELD}/{name}/.closed") is None
    assert len(held_on_storage(store)) == 1


@pytest.mark.parametrize("close", [True, False])
def test_a_held_photo_with_an_old_date_of_its_own_is_not_taken_for_an_old_batch(tmp_path, close):
    """A real folder: a moved file keeps its date. The batch's age is its marker's, never its files'."""
    import os
    import time

    from fotothiki.core.storage.folder import FolderStorage

    (tmp_path / "storage").mkdir()
    store = FolderStorage(tmp_path / "storage")
    stamp = store.write("2019/old.jpg", io.BytesIO(b"a photo from 2019"), 17)
    os.utime(tmp_path / "storage/2019/old.jpg", (1_550_000_000, 1_550_000_000))
    stamp = store.stat("2019/old.jpg").stamp
    steps = EngineStorage(store, DEVICE, "20200101T000000Z")
    steps.remove("2019/old.jpg", stamp)
    if close:
        steps.close_batch()
    for _ in range(2):  # the second time the open batch has its marker, a fresh one
        assert held.expire_storage(HeldStorage(store), 30, time.time()) == (0, 0)
        assert [b"".join(store.read(e.path)) for e in store.list(HELD, recursive=True) if e.name == "old.jpg"] == [
            b"a photo from 2019"
        ]
    assert held.expire_storage(HeldStorage(store), 30, time.time() + 31 * DAY) == (1, 17)


def test_a_storage_that_gives_no_dates_empties_nothing_by_itself(store, clock):
    hold(store, "20270101T000000Z", {"a.jpg": b"aaa"})
    assert held.expire_storage(HeldStorage(store), 30, None) == (0, 0)
    assert len(held_on_storage(store)) == 1


def test_empty_now_removes_every_batch_and_only_the_holding_folder(store, clock):
    store.write("kept.jpg", io.BytesIO(b"library"), 7)
    store.write(f"{AREA}/log/{DEVICE}/00000001.jsonl.gz", io.BytesIO(b"records"), 7)
    hold(store, "20270101T000000Z", {"a.jpg": b"aaa"})
    hold(store, "20270102T000000Z", {"b.jpg": b"bb"}, close=False)
    store.write(f"{HELD}/not-a-batch/x.jpg", io.BytesIO(b"x"), 1)  # not ours to judge: left alone
    assert held.empty_storage(HeldStorage(store)) == (2, 5)
    assert store.snapshot() == {
        "kept.jpg": b"library",
        f"{AREA}/log/{DEVICE}/00000001.jsonl.gz": b"records",
        f"{HELD}/not-a-batch/x.jpg": b"x",
    }


def test_the_emptying_code_cannot_reach_outside_the_holding_folder(store):
    store.write("kept.jpg", io.BytesIO(b"library"), 7)

    class Careless(HeldStorage):
        """A mistake elsewhere: a batch name that climbs out of the holding folder."""

        def batches(self):
            return ["../.."]

    with pytest.raises(Exception) as caught:
        held.empty_storage(Careless(store))
    assert not isinstance(caught.value, AssertionError)
    assert store.snapshot() == {"kept.jpg": b"library"}
    with pytest.raises(Forbidden):
        HeldStorage(store).delete("kept.jpg")


def test_a_sync_empties_old_batches_at_its_end_by_the_storages_clock(tmp_path, clock):
    storage = MemoryStorage(clock=clock)
    a = Device(tmp_path, "a", storage).join()
    a.engine.clock = clock  # the device's clock runs with the storage's here
    a.write("2024/a.jpg", b"first version")
    a.write("2024/b.jpg", b"to be deleted")
    a.sync()
    a.write("2024/a.jpg", b"second version!")
    a.delete("2024/b.jpg")
    assert a.sync().expired == 0
    assert sorted(held_on_storage(storage)) == [b"first version", b"to be deleted"]
    clock.now += 29 * DAY
    assert a.sync().expired == 0 and len(held_on_storage(storage)) == 2
    clock.now += 2 * DAY
    done = a.sync()
    assert done.expired == 2 and held_on_storage(storage) == []
    assert library(storage) == {"2024/a.jpg": b"second version!"} == a.files()


def test_the_devices_own_holding_folder_counts_and_seals_what_a_storage_sync_put_aside(tmp_path):
    storage = MemoryStorage()
    a, b = Device(tmp_path, "a", storage).join(), Device(tmp_path, "b", storage).join()
    a.write("2024/a.jpg", b"first version")
    a.sync()
    b.sync()
    a.write("2024/a.jpg", b"second version!")
    a.sync()
    b.sync()
    batches = held.batches(b.root)
    assert len(batches) == 1 and [f.rel for f in batches[0].files] == ["2024/a.jpg"]
    assert held.stats(b.root) == (1, len(b"first version"))
    restored = held.restore(b.root, batches[0].name, "2024/a.jpg")
    assert restored.clashes == ["2024/a.jpg"] and restored.restored == []  # the newer one is in its place
    # a sync that was killed leaves "incoming-storage": it is counted, and sealed before anything expires
    incoming = held.incoming_dir(b.root, held.INCOMING_STORAGE)
    (incoming / "2024").mkdir(parents=True)
    (incoming / "2024/x.jpg").write_bytes(b"left by a killed sync")
    assert held.stats(b.root)[0] == 2
    assert held.expire(b.root, 30, datetime(2030, 1, 1)) == (1, len(b"first version"))
    assert not incoming.exists() and len(held.batches(b.root)) == 1  # sealed now: it gets its full 30 days
    assert held.expire(b.root, 30, datetime(2030, 1, 30)) == (0, 0)
    assert held.expire(b.root, 30, datetime(2030, 2, 1)) == (1, len(b"left by a killed sync"))
    with pytest.raises(held.HeldError):
        held.incoming_dir(b.root, "../somewhere")


def test_a_sync_that_adds_to_a_marked_batch_starts_its_days_again(store, clock):
    """Another device took the batch for abandoned and marked it; its own sync was only slow."""
    steps = EngineStorage(store, DEVICE, "20270101T000000Z")
    steps.remove("a.jpg", store.write("a.jpg", io.BytesIO(b"aaa"), 3))
    held.expire_storage(HeldStorage(store), 30, clock())  # marks it
    marker = f"{HELD}/20270101T000000Z_{DEVICE}/.closed"
    first = store.stat(marker).modified
    clock.now += 20 * DAY
    steps.remove("b.jpg", store.write("b.jpg", io.BytesIO(b"bb"), 2))
    steps.close_batch()
    assert store.stat(marker).modified >= first + 20 * DAY
    clock.now += 29 * DAY
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (0, 0)  # b.jpg has had 29 days, not 49
    clock.now += 2 * DAY
    assert held.expire_storage(HeldStorage(store), 30, clock()) == (2, 5)


def test_a_sync_that_holds_nothing_does_not_touch_the_marker_of_its_batch(store, clock):
    steps = EngineStorage(store, DEVICE, "20270101T000000Z")
    steps.remove("a.jpg", store.write("a.jpg", io.BytesIO(b"aaa"), 3))
    steps.close_batch()
    marker = f"{HELD}/20270101T000000Z_{DEVICE}/.closed"
    first = store.stat(marker).modified
    clock.now += 10 * DAY
    again = EngineStorage(store, DEVICE, "20270101T000000Z")  # the same name (a device whose clock stands still)
    again.close_batch()
    assert store.stat(marker).modified == first


# ---------------------------------------------------------------------------
# Restore: a held file is copied back down to this device; the storage stays as it is
# ---------------------------------------------------------------------------
def test_the_files_of_a_batch_are_listed_with_the_place_they_had(store):
    steps = EngineStorage(store, DEVICE, "20270101T000000Z")
    for data in (b"first", b"second!"):
        steps.remove("2024/a.jpg", store.write("2024/a.jpg", io.BytesIO(data), len(data)))
    steps.close_batch()
    files = held.storage_files(HeldStorage(store), f"20270101T000000Z_{DEVICE}")
    assert [(f.rel, f.size) for f in files] == [("2024/a.jpg", 5), ("2024/a.jpg.2.fotothiki-held", 7)]
    assert {held.storage_original(f.rel) for f in files} == {"2024/a.jpg"}


def test_a_held_file_or_folder_is_copied_back_and_the_storage_is_not_changed(store, tmp_path):
    batch = hold(store, "20270101T000000Z", {"2024/Κρήτη/a.jpg": b"aaa", "2024/Κρήτη/b.jpg": b"bbbbb", "c.jpg": b"c"})
    before = store.snapshot()
    done = held.restore_storage(HeldStorage(store), tmp_path, batch, "c.jpg")
    assert done.restored == ["c.jpg"] and (tmp_path / "c.jpg").read_bytes() == b"c"
    done = held.restore_storage(HeldStorage(store), tmp_path, batch, "2024")
    assert sorted(done.restored) == ["2024/Κρήτη/a.jpg", "2024/Κρήτη/b.jpg"]
    assert (tmp_path / "2024/Κρήτη/b.jpg").read_bytes() == b"bbbbb"
    assert store.snapshot() == before
    assert not [p for p in tmp_path.rglob("*") if p.name.endswith(".fotothiki-part")]


def test_restore_never_writes_over_a_file_that_is_there(store, tmp_path):
    batch = hold(store, "20270101T000000Z", {"2024/a.jpg": b"held", "2024/b.jpg": b"bbbbb"})
    (tmp_path / "2024").mkdir()
    (tmp_path / "2024/a.jpg").write_bytes(b"the one that is here now")
    done = held.restore_storage(HeldStorage(store), tmp_path, batch, "")
    assert done.clashes == ["2024/a.jpg"] and done.restored == ["2024/b.jpg"]
    assert (tmp_path / "2024/a.jpg").read_bytes() == b"the one that is here now"


def test_restore_of_something_that_is_not_held_and_of_a_path_that_leads_out(store, tmp_path):
    batch = hold(store, "20270101T000000Z", {"2024/a.jpg": b"held"})
    with pytest.raises(held.HeldError):
        held.restore_storage(HeldStorage(store), tmp_path, batch, "2024/zzz.jpg")
    with pytest.raises(held.HeldError):
        held.restore_storage(HeldStorage(store), tmp_path, batch, "../2024")
    assert list(tmp_path.iterdir()) == []


def test_a_copy_that_does_not_arrive_whole_gets_no_name(store, tmp_path, monkeypatch):
    batch = hold(store, "20270101T000000Z", {"2024/a.jpg": b"held file", "2024/b.jpg": b"bbbbb"})
    real = HeldStorage.read

    def cut(self, path, start=0, end=None):
        for piece in real(self, path, start, end):
            yield piece[:4] if path.endswith("a.jpg") else piece

    monkeypatch.setattr(HeldStorage, "read", cut)
    done = held.restore_storage(HeldStorage(store), tmp_path, batch, "")
    assert done.restored == ["2024/b.jpg"] and [path for path, _why in done.failed] == ["2024/a.jpg"]
    assert sorted(p.name for p in (tmp_path / "2024").iterdir()) == ["b.jpg"]


def test_a_restored_photo_goes_to_every_device_with_the_next_sync(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    a.write("2024/a.jpg", b"the photo")
    a.write("2024/other.jpg", b"stays")  # (deleting a library's only photo is asked about first: another test)
    a.sync()
    b.sync()
    a.delete("2024/a.jpg")
    a.sync()
    b.sync()
    assert a.files() == b.files() == {"2024/other.jpg": b"stays"} and held_on_storage(storage) == [b"the photo"]
    name = HeldStorage(storage).batches()[0]
    assert held.restore_storage(HeldStorage(storage), b.root, name, "2024/a.jpg").restored == ["2024/a.jpg"]
    b.sync()
    a.sync()
    assert a.files() == b.files() == library(storage) == {"2024/a.jpg": b"the photo", "2024/other.jpg": b"stays"}
