"""The holding folders' own safety: what must never be deleted or written over, even when something goes wrong
in the middle (an outside review, findings 3, 20, 21, 23, 24 and 30)."""

import io
import os
from datetime import datetime

import pytest
from link_support import link_dir

from fotothiki.core import held
from fotothiki.core.storage.base import HELD
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.steps import EngineStorage, HeldStorage

NOW = datetime(2026, 12, 6, 22, 41, 5)
DEVICE = "0123456789abcdef"
OTHER = "fedcba9876543210"
DAY = 86400.0


def put(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---------------------------------------------------------------------------
# 3: a folder that could not be read is "unknown, keep", never "empty"
# ---------------------------------------------------------------------------
def fail_once(monkeypatch, folder):
    """The next listing of ``folder`` fails, as a flaky drive or a permission problem would make it."""
    real, failed = os.scandir, []

    def scandir(path="."):
        if not failed and os.path.abspath(os.fspath(path)) == os.path.abspath(folder):
            failed.append(path)
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    return failed


@pytest.mark.parametrize("name", [held.INCOMING, held.INCOMING_STORAGE])
def test_seal_keeps_what_it_could_not_see(tmp_path, monkeypatch, name):
    only_copy = put(tmp_path / held.HELD_DIR / name / "Trip" / "a.ARW", b"the only copy")
    failed = fail_once(monkeypatch, only_copy.parent)
    held.seal(tmp_path, NOW, name)
    assert failed
    found = [p for p in (tmp_path / held.HELD_DIR).rglob("a.ARW")]
    assert [p.read_bytes() for p in found] == [b"the only copy"]


def test_seal_removes_only_folders_that_are_really_empty(tmp_path, monkeypatch):
    incoming = tmp_path / held.HELD_DIR / held.INCOMING
    (incoming / "empty" / "deeper").mkdir(parents=True)
    # A file arrives after the look that found nothing and before the tidying.
    real = held._has_content

    def look(path):
        found = real(path)
        put(incoming / "late" / "b.jpg", b"arrived late")
        return found

    monkeypatch.setattr(held, "_has_content", look)
    held.seal(tmp_path, NOW)
    assert (incoming / "late" / "b.jpg").read_bytes() == b"arrived late"
    assert not (incoming / "empty").exists()


# ---------------------------------------------------------------------------
# 20: a device's short setting does not shorten what another device was promised
# ---------------------------------------------------------------------------
class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        self.now += 1.0
        return self.now


def batch_of(store, device, stamp, files, keep_days):
    steps = EngineStorage(store, device, stamp)
    for path, data in files.items():
        steps.remove(path, store.write(path, io.BytesIO(data), len(data)))
    if keep_days is False:
        steps.close_batch()  # as an older version of the app closed it: no promise written down
    else:
        steps.close_batch(keep_days)
    return f"{stamp}_{device}", store.stat(f"{HELD}/{stamp}_{device}/.closed").modified


def test_a_short_setting_elsewhere_does_not_shorten_a_batchs_promised_days():
    store = MemoryStorage(clock=Clock())
    _name, marked = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 30)
    # Device B keeps things for one day only.
    assert held.expire_storage(HeldStorage(store), 1, marked + 2 * DAY) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 1, marked + 30 * DAY - 1) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 1, marked + 30 * DAY) == (1, 3)


def test_a_longer_setting_here_keeps_a_batch_longer():
    store = MemoryStorage(clock=Clock())
    _name, marked = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 7)
    assert held.expire_storage(HeldStorage(store), 60, marked + 59 * DAY) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 60, marked + 60 * DAY) == (1, 3)


def test_a_batch_without_a_promise_gets_at_least_thirty_days():
    store = MemoryStorage(clock=Clock())
    _name, marked = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, False)
    assert held.expire_storage(HeldStorage(store), 1, marked + 29 * DAY) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 1, marked + 30 * DAY) == (1, 3)


def test_an_unrecognized_marker_is_recoverable_and_never_automatically_purged(tmp_path):
    store = MemoryStorage(clock=Clock())
    name, _ = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 7)
    marker = f"{HELD}/{name}/.closed"
    store.write(marker, io.BytesIO(b"\xff not json"), 10)
    marked = store.stat(marker).modified
    assert held.expire_storage(HeldStorage(store), 1, marked + 29 * DAY) == (0, 0)
    assert held.expire_storage(HeldStorage(store), 1, marked + 300 * DAY) == (0, 0)
    assert held.restore_storage(HeldStorage(store), tmp_path, name, ".closed").restored == [".closed"]
    assert (tmp_path / ".closed").read_bytes() == b"\xff not json"
    steps = EngineStorage(store, DEVICE, "20270101T000000Z")
    steps.remove("b.jpg", store.write("b.jpg", io.BytesIO(b"b"), 1))
    steps.close_batch(1)
    assert b"".join(store.read(marker)) == b"\xff not json"


# ---------------------------------------------------------------------------
# 21: "Empty now" empties the library that was looked at, and only the batches that were shown
# ---------------------------------------------------------------------------
def library_storage(library_id):
    store = MemoryStorage(clock=Clock())
    info = layout.FormatInfo(library_id, "2027-01-01T00:00:00Z")
    store.write(layout.FORMAT_FILE, io.BytesIO(info.encode()), len(info.encode()))
    return store


def test_empty_now_refuses_another_library():
    reviewed, other = layout.new_library_id(), layout.new_library_id()
    store = library_storage(other)  # another drive came up at the same place
    name, _ = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 30)
    before = store.snapshot()
    with pytest.raises(held.HeldError):
        held.empty_storage(HeldStorage(store), [name], library_id=reviewed)
    assert store.snapshot() == before
    store_without_format = MemoryStorage(clock=Clock())
    batch_of(store_without_format, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 30)
    with pytest.raises(held.HeldError):
        held.empty_storage(HeldStorage(store_without_format), None, library_id=reviewed)
    assert len(store_without_format.snapshot()) == 2


def test_empty_now_removes_only_the_batches_that_were_shown():
    library_id = layout.new_library_id()
    store = library_storage(library_id)
    shown, _ = batch_of(store, DEVICE, "20270101T000000Z", {"a.jpg": b"aaa"}, 30)
    later, _ = batch_of(store, OTHER, "20270102T000000Z", {"b.jpg": b"bb"}, 30)  # came after the look
    assert held.empty_storage(HeldStorage(store), [shown], library_id=library_id) == (1, 3)
    assert HeldStorage(store).batches() == [later]
    assert held.empty_storage(HeldStorage(store), [shown, "../.."], library_id=library_id) == (0, 0)


def test_empty_here_can_be_limited_to_the_batches_that_were_shown(tmp_path):
    put(tmp_path / held.HELD_DIR / "2026-11-01_100000" / "a.jpg")
    put(tmp_path / held.HELD_DIR / "2026-11-02_100000" / "b.jpg")
    put(tmp_path / held.HELD_DIR / held.INCOMING / "c.jpg")
    assert held.empty(tmp_path, ["2026-11-01_100000", "nonsense", "../.."]) == (1, 1)
    assert [b.name for b in held.batches(tmp_path)] == ["2026-11-02_100000"]
    assert (tmp_path / held.HELD_DIR / held.INCOMING / "c.jpg").exists()


# ---------------------------------------------------------------------------
# 23: a file that turns up at the destination after the check is never written over
# ---------------------------------------------------------------------------
def test_restore_never_writes_over_a_file_that_turned_up_after_the_check(tmp_path, monkeypatch):
    put(tmp_path / held.HELD_DIR / "2026-11-01_100000" / "2024" / "a.jpg", b"held")
    (tmp_path / "2024").mkdir()
    real = held._blocked_by_file

    def meanwhile(root, folder):
        put(tmp_path / "2024" / "a.jpg", b"the phone just put this here")
        return real(root, folder)

    monkeypatch.setattr(held, "_blocked_by_file", meanwhile)
    done = held.restore(tmp_path, "2026-11-01_100000", "2024/a.jpg")
    assert done.restored == [] and done.clashes == ["2024/a.jpg"]
    assert (tmp_path / "2024" / "a.jpg").read_bytes() == b"the phone just put this here"
    assert (tmp_path / held.HELD_DIR / "2026-11-01_100000" / "2024" / "a.jpg").read_bytes() == b"held"


# ---------------------------------------------------------------------------
# 24: a library file called ".closed" is held like any other, never under the batch's marker
# ---------------------------------------------------------------------------
def test_a_library_file_named_like_the_marker_keeps_its_contents(tmp_path):
    store = MemoryStorage(clock=Clock())
    name, _ = batch_of(store, DEVICE, "20270101T000000Z", {".closed": b"precious", "a.jpg": b"aaa"}, 30)
    files = held.storage_files(HeldStorage(store), name)
    assert sorted(held.storage_original(f.rel) for f in files) == [".closed", "a.jpg"]
    only = [f for f in files if held.storage_original(f.rel) == ".closed"]
    assert b"".join(store.read(f"{HELD}/{name}/{only[0].rel}")) == b"precious"
    batch = held.storage_batches(HeldStorage(store))[0]
    assert batch.closed and batch.count == 2
    done = held.restore_storage(HeldStorage(store), tmp_path, name, "")
    assert sorted(done.restored) == [".closed", "a.jpg"]
    assert (tmp_path / ".closed").read_bytes() == b"precious"


def test_a_repeated_remove_of_an_empty_marker_named_file_is_not_taken_for_the_marker():
    store = MemoryStorage(clock=Clock())
    steps = EngineStorage(store, DEVICE, "20270101T000000Z")
    stamp = store.write(".closed", io.BytesIO(b""), 0)
    store.write(f"{HELD}/20270101T000000Z_{DEVICE}/.closed", io.BytesIO(b""), 0)  # another device marked it
    where = steps.remove(".closed", stamp)
    assert where != f"{HELD}/20270101T000000Z_{DEVICE}/.closed"
    assert store.stat(".closed") is None and store.stat(where) is not None


# ---------------------------------------------------------------------------
# 30: a link anywhere between the library and the destination is refused
# ---------------------------------------------------------------------------
def linked_library(tmp_path):
    root, outside = tmp_path / "lib", tmp_path / "outside"
    (root / "2024").mkdir(parents=True)
    outside.mkdir()
    link_dir(root / "2024" / "trip", outside)  # 2024/trip -> outside the library
    (outside / "day1").mkdir()  # the destination's own parent is a real folder
    return root, outside


def test_restore_does_not_follow_a_linked_folder_on_the_way(tmp_path):
    root, outside = linked_library(tmp_path)
    put(root / held.HELD_DIR / "2026-11-01_100000" / "2024" / "trip" / "day1" / "a.jpg", b"held")
    put(root / held.HELD_DIR / "2026-11-01_100000" / "2024" / "trip" / "new" / "b.jpg", b"held too")
    done = held.restore(root, "2026-11-01_100000", "")
    assert done.restored == []
    assert list((outside / "day1").iterdir()) == [] and not (outside / "new").exists()
    assert (root / held.HELD_DIR / "2026-11-01_100000" / "2024" / "trip" / "day1" / "a.jpg").exists()


def test_restore_from_the_storage_does_not_follow_a_linked_folder_on_the_way(tmp_path):
    root, outside = linked_library(tmp_path)
    store = MemoryStorage(clock=Clock())
    name, _ = batch_of(store, DEVICE, "20270101T000000Z", {"2024/trip/day1/a.jpg": b"aaa"}, 30)
    done = held.restore_storage(HeldStorage(store), root, name, "")
    assert done.restored == []
    assert list((outside / "day1").iterdir()) == []


def test_the_storage_sync_puts_nothing_aside_through_a_link_in_its_holding_folder(tmp_path):
    from fotothiki.core.noreplace import Blocked
    from storagesync_devices import Device

    a = Device(tmp_path, "a", MemoryStorage()).join()
    outside = tmp_path / "outside"
    outside.mkdir()
    incoming = held.incoming_dir(a.root, held.INCOMING_STORAGE)
    incoming.mkdir(parents=True, exist_ok=True)
    link_dir(incoming / "2024", outside)
    with pytest.raises(Blocked):
        a.engine._held_name("2024/trip/a.jpg")
    assert list(outside.iterdir()) == []
    assert a.engine._held_name("top.jpg") == incoming / "top.jpg"


def test_a_single_name_is_not_taken_for_a_list_of_batches(tmp_path):
    put(tmp_path / held.HELD_DIR / "2026-11-01_100000" / "a.jpg")
    with pytest.raises(TypeError):
        held.empty(tmp_path, "2026-11-01_100000")
    with pytest.raises(TypeError):
        held.empty_storage(HeldStorage(MemoryStorage()), "20270101T000000Z_" + DEVICE)
    assert held.stats(tmp_path) == (1, 1)
