"""What the screens need from the sync core besides a sync: a look that changes nothing (before a device joins),
the number of changes waiting, progress, the "no" answers to the two big questions, and what is on the storage
before sync is set up (docs/design/storage-sync.md, sections 9 and 10)."""

import os

import pytest

from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout, scan
from fotothiki.core.storagesync.engine import BIG_DELETE, CONFLICT, Stopped

from storagesync_devices import Device, everywhere, held_on_storage, library

OLD = 1_700_000_000  # a date well before any look, so a fingerprint taken once still holds


def many(count=8):
    return {f"2024/trip/IMG_{n}.jpg": b"photo %d" % n for n in range(count)}


@pytest.fixture
def storage():
    return MemoryStorage()


def counting(monkeypatch):
    """How often a whole file is read for its fingerprint."""
    read = []
    real = scan.fingerprint

    def fingerprint(path, *args, **kwargs):
        read.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(scan, "fingerprint", fingerprint)
    return read


# ---------------------------------------------------------------------------
# Before a device joins
# ---------------------------------------------------------------------------
def test_what_the_folder_on_the_storage_holds(tmp_path, storage):
    assert eng.look_at_storage(storage) == (eng.STORAGE_EMPTY, [])
    storage.write(f"{layout.SCRATCH}/probe", __import__("io").BytesIO(b"x"), 1)  # what a connection test may leave
    assert eng.look_at_storage(storage)[0] == eng.STORAGE_EMPTY
    a = Device(tmp_path, "Studio PC", storage).join()
    kind, devices = eng.look_at_storage(storage)
    assert kind == eng.STORAGE_LIBRARY and devices == []  # joined, and no sync finished yet
    a.write("a.jpg", b"a")
    a.sync()
    Device(tmp_path, "Laptop", storage).join().sync()
    kind, devices = eng.look_at_storage(storage)
    assert kind == eng.STORAGE_LIBRARY
    assert [d.name for d in devices] == ["Laptop", "Studio PC"] and all(d.synced for d in devices)
    assert a.state.remote_totals() == (1, 1)  # files and bytes of the library on the storage


def test_a_folder_that_holds_something_else_is_not_joined(tmp_path, storage):
    storage.write("holiday/video.mp4", __import__("io").BytesIO(b"not ours"), 8)
    assert eng.look_at_storage(storage) == (eng.STORAGE_OTHER, [])
    a = Device(tmp_path, "a", storage)
    with pytest.raises(Stopped) as stopped:
        a.join()
    assert stopped.value.code == eng.NOT_EMPTY
    assert set(storage.snapshot()) == {"holiday/video.mp4"} and not a.state.device  # nothing was written


def test_a_look_before_joining_says_what_would_happen_and_changes_nothing(tmp_path, storage, monkeypatch):
    a = Device(tmp_path, "a", storage).join()
    for rel, data in {"same.jpg": b"same", "there.jpg": b"only there", "both.jpg": b"a's version"}.items():
        a.write(rel, data, when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage)
    for rel, data in {"same.jpg": b"same", "here.jpg": b"only here!", "both.jpg": b"b's version, longer"}.items():
        b.write(rel, data, when=OLD)
    b.join()
    before_storage, before_b = storage.snapshot(), b.files()
    progress = []
    b.engine.on_progress = progress.append
    found = b.engine.look()
    assert (found.same, found.upload, found.upload_size) == (1, 1, 10)
    assert (found.download, found.download_size, found.conflicts) == (1, 10, 1)
    assert b.files() == before_b and b.held() == [] and b.leftovers() == []
    assert library(storage) == library_of(before_storage)  # no library file was touched on the storage
    assert b.questions() == [(CONFLICT, "both.jpg")]
    assert {p.phase for p in progress} >= {eng.COMPARING}
    # The sync that follows does not read the files again.
    read = counting(monkeypatch)
    done = b.sync()
    assert read == []
    assert (done.uploaded, done.downloaded) == (1, 1) and set(b.files()) == {"same.jpg", "here.jpg", "there.jpg", "both.jpg"}


def library_of(snapshot):
    return {path: data for path, data in snapshot.items() if not path.startswith(".fotothiki-storage/")}


def test_a_file_changed_since_the_look_is_read_again(tmp_path, storage, monkeypatch):
    first = Device(tmp_path, "first", storage).join()
    files = {"steady.jpg": b"steady", "old.jpg": b"old", "fresh.jpg": b"fresh"}
    for rel, data in files.items():
        first.write(rel, data, when=OLD)
    first.sync()
    a = Device(tmp_path, "a", storage)
    a.write("steady.jpg", b"steady", when=OLD)
    a.write("old.jpg", b"old", when=OLD)
    a.write("fresh.jpg", b"fresh")  # its date is now: a later change could carry the same date
    a.join()
    assert a.engine.look().same == 3
    a.write("old.jpg", b"new", when=OLD + 5)  # the same size, another date
    read = counting(monkeypatch)
    a.sync()
    assert sorted(os.path.basename(name) for name in read) == ["fresh.jpg", "old.jpg"]
    assert a.questions() == [(CONFLICT, "old.jpg")] and a.files()["old.jpg"] == b"new"


def test_changes_waiting_are_counted_without_asking_the_storage(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    for rel, data in many(4).items():
        a.write(rel, data, when=OLD)
    a.sync()
    calls = len(storage.calls)
    assert a.engine.look_here() == 0
    a.write("2024/trip/IMG_0.jpg", b"edited")
    a.write("new.jpg", b"new")
    a.delete("2024/trip/IMG_3.jpg")
    assert a.engine.look_here() == 3
    assert len(storage.calls) == calls and len(library(storage)) == 4


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------
def test_a_sync_says_where_it_stands(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    a.write("big.raw", b"r" * 300_000)
    a.write("small.jpg", b"s" * 1000)
    seen = []
    a.engine.on_progress = seen.append
    a.sync()
    moving = [p for p in seen if p.phase == eng.MOVING]
    assert moving[-1].done == moving[-1].files == 2 and moving[-1].done_size == moving[-1].size == 301_000
    assert [p.path for p in moving if p.path][0] == "small.jpg"  # small files first
    assert all(p.direction == eng.UP for p in moving if p.path)
    assert all(0 <= p.done_size <= p.size for p in moving)
    b = Device(tmp_path, "b", storage).join()
    seen.clear()
    b.engine.on_progress = seen.append
    b.sync()
    assert {p.direction for p in seen if p.phase == eng.MOVING and p.path} == {eng.DOWN}


@pytest.mark.parametrize("transfers", [1, 4])
def test_large_files_that_can_be_continued_say_where_the_sync_stands_too(tmp_path, storage, transfers):
    """The end of a first upload is large files only: the screen showed an empty bar and a speed, no numbers."""
    a = Device(tmp_path, "a", storage, resume_from=100_000, transfers=transfers).join()
    sizes = {"small.jpg": 1000, "one.raw": 300_000, "two.raw": 400_000, "three.raw": 500_000}
    for number, (name, size) in enumerate(sizes.items()):
        a.write(name, bytes([number]) * size)
    total, seen = sum(sizes.values()), []
    a.engine.on_progress = seen.append
    assert a.sync().uploaded == 4
    moving = [p for p in seen if p.phase == eng.MOVING]
    assert {(p.files, p.size) for p in moving} == {(4, total)}
    assert {p.path for p in moving if p.path} >= {"one.raw", "two.raw", "three.raw"}
    assert all(p.direction == eng.UP for p in moving if p.path)
    done = [p.done_size for p in moving]
    assert done == sorted(done) and done[-1] == total and [p.done for p in moving] == sorted(p.done for p in moving)


# ---------------------------------------------------------------------------
# "No, put them back" and "Get the newer ones back"
# ---------------------------------------------------------------------------
def both(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=50).join()
    b = Device(tmp_path, "b", storage, limit=5).join()
    for rel, data in {**many(), "keep.jpg": b"keep"}.items():
        a.write(rel, data, when=OLD)
    a.sidecar("2024/trip/IMG_0.jpg", tags=["sea"])
    a.sync()
    b.sync()
    assert a.files() == b.files() and len(a.files()) == 10
    return a, b


def test_a_big_deletion_from_another_device_can_be_put_back(tmp_path, storage):
    a, b = both(tmp_path, storage)
    whole = dict(a.files())
    for rel in list(many()) + ["2024/trip/.fotothiki/IMG_0.jpg.json"]:
        a.delete(rel)
    a.sync()
    assert len(library(storage)) == 1
    b.sync()
    assert b.questions() == [(BIG_DELETE, "here")] and b.files() == whole
    before = everywhere(storage, a, b)
    b.answer(BIG_DELETE, "here", "no")
    done = b.sync()
    assert done.removed_here == 0 and b.questions() == [] and b.files() == whole and b.held() == []
    assert library(storage) == whole  # back on the storage, the settings file with them
    a.sync()
    assert a.files() == whole and a.questions() == []
    assert before <= everywhere(storage, a, b)
    assert b.sync().changes == 0 and a.sync().changes == 0


def test_a_big_deletion_made_here_can_be_taken_back(tmp_path, storage):
    a, b = both(tmp_path, storage)
    whole = dict(b.files())
    for rel in many():
        b.delete(rel)
    b.sync()
    assert b.questions() == [(BIG_DELETE, "there")] and library(storage) == whole
    b.answer(BIG_DELETE, "there", "no")
    b.sync()
    assert b.files() == whole and b.questions() == [] and library(storage) == whole
    assert held_on_storage(storage) == []
    assert a.sync().changes == 0 and a.files() == whole


def test_an_answer_counts_only_for_the_deletion_it_was_given_for(tmp_path, storage):
    a, b = both(tmp_path, storage)
    for rel in list(many())[:6]:
        a.delete(rel)
    a.sync()
    b.sync()
    b.answer(BIG_DELETE, "here", "no")
    for rel in list(many())[6:]:  # more are deleted before b's next sync: the answer was for six, not eight
        a.delete(rel)
    a.sync()
    b.sync()
    assert b.questions() == [(BIG_DELETE, "here")] and b.state.questions()[0].answer is None
    assert len(b.files()) == 10


def test_a_yes_is_not_taken_for_other_files_that_happen_to_be_as_many(tmp_path, storage):
    """The owner said yes to six photos. Before the next sync the six are not the same six any more: the answer
    must not delete a photo it was never asked about."""
    a, b = both(tmp_path, storage)
    names = list(many())
    for rel in names[:6]:
        a.delete(rel)
    a.sync()
    b.sync()
    assert b.state.questions()[0].data["count"] == 6
    b.answer(BIG_DELETE, "here", "yes")
    a.write(names[0], many()[names[0]], when=OLD)  # one comes back, another one goes: six again
    a.delete(names[6])
    a.sync()
    done = b.sync()
    assert done.removed_here == 0 and len(b.files()) == 10
    assert b.questions() == [(BIG_DELETE, "here")] and b.state.questions()[0].answer is None
    b.answer(BIG_DELETE, "here", "yes")  # asked about these six, and yes to these six
    assert b.sync().removed_here == 6 and names[0] in b.files() and names[6] not in b.files()


def test_a_restored_library_can_take_the_newer_versions_back(tmp_path, storage):
    a = Device(tmp_path, "a", storage, limit=5).join()
    files = many()
    for rel, data in files.items():
        a.write(rel, data + b" newest", when=1_800_000_000)
    a.sync()
    for rel, data in files.items():
        a.write(rel, data + b" from the old backup", when=OLD)
    a.sync()
    assert a.questions() == [(eng.WENT_BACK, "")]
    a.answer(eng.WENT_BACK, "", "no")
    done = a.sync()
    assert done.uploaded == 0 and done.downloaded == 8 and a.questions() == []
    assert all(data.endswith(b" newest") for data in a.files().values())
    assert sorted(a.held()) == sorted(data + b" from the old backup" for data in files.values())
    assert held_on_storage(storage) == [] and all(d.endswith(b" newest") for d in library(storage).values())
    assert a.sync().changes == 0


# ---------------------------------------------------------------------------
# What a sync changed on this device, for the screens to refresh
# ---------------------------------------------------------------------------
def test_a_sync_names_the_paths_it_changed_on_this_device(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    for rel in ("new.jpg", "edit.jpg", "gone.jpg", "move.jpg"):
        a.write(rel, rel.encode(), when=OLD)
    a.sidecar("edit.jpg", tags=["one"])
    assert a.sync().changed_here == []  # sending up changes nothing here
    first = b.sync()
    assert sorted(first.changed_here) == [".fotothiki/edit.jpg.json", "edit.jpg", "gone.jpg", "move.jpg", "new.jpg"]
    a.write("edit.jpg", b"edited again", when=OLD + 50)
    a.delete("gone.jpg")
    a.move("move.jpg", "2025/move.jpg")
    a.sidecar("edit.jpg", tags=["one", "two"])
    b.sidecar("edit.jpg", tags=["one", "three"])
    a.sync()
    done = b.sync()
    assert sorted(done.changed_here) == [".fotothiki/edit.jpg.json", "2025/move.jpg", "edit.jpg", "gone.jpg", "move.jpg"]
