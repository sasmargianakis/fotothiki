"""The only ways the sync engine can change a storage (docs/design/storage-sync.md, sections 6, 9, 11 and 12).

The kill tests stop each step at every storage call, before and after it, and then check two things: nothing
that was on the storage is gone, and doing the step again finishes the job exactly as an unbroken run would.
"""

import io

import pytest

from fotothiki.core.storage.base import (
    AREA,
    HELD,
    Abilities,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    NotFound,
    Offline,
    Stamp,
)
from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.steps import CLOSED, EngineStorage, Forbidden, HeldStorage

DEVICE = "0123456789abcdef"
OTHER = "fedcba9876543210"
STAMP = "20261212T101500Z"
BATCH = f"{HELD}/{STAMP}_{DEVICE}"
PHOTO = "2024/Κρήτη/IMG_0412.ARW"
OLD, NEW, THEIRS = b"old version", b"the new version", b"another device's version"


class TwoStepMove(MemoryStorage):
    """A storage where a move is a copy and then a delete, as on S3: it can be interrupted in between."""

    def move(self, src, dst, *, overwrite=False):
        self.copy(src, dst, overwrite=overwrite)
        self.delete(src)


def renaming() -> MemoryStorage:
    """Like SFTP, WebDAV or a folder: a move is one step."""
    return MemoryStorage()


def copying() -> MemoryStorage:
    """Like S3: a move is a copy and a delete."""
    return TwoStepMove(
        abilities=Abilities(
            refuses_existing_write=True,
            refuses_changed_write=True,
            refuses_existing_move=True,
            one_step_move=False,
            real_folders=True,
            resumes_uploads=True,
        )
    )


KINDS = {"renaming": renaming, "copying": copying}


@pytest.fixture(params=sorted(KINDS))
def kind(request):
    return request.param


@pytest.fixture
def store(kind):
    return KINDS[kind]()


def put(store, path, data) -> Stamp:
    return store.write(path, io.BytesIO(data), len(data))


def engine(store) -> EngineStorage:
    return EngineStorage(store, DEVICE, STAMP)


def contents(store) -> set[bytes]:
    return set(store.snapshot().values())


# ---------------------------------------------------------------------------
# The four steps
# ---------------------------------------------------------------------------
def test_add_puts_a_new_file_and_never_writes_over_one(store):
    eng = engine(store)
    eng.add(PHOTO, io.BytesIO(NEW), len(NEW))
    assert store.snapshot() == {PHOTO: NEW}
    with pytest.raises(AlreadyThere):
        eng.add(PHOTO, io.BytesIO(THEIRS), len(THEIRS))
    assert store.snapshot() == {PHOTO: NEW}


def test_remove_moves_the_file_into_this_syncs_holding_batch(store):
    stamp = put(store, PHOTO, OLD)
    held = engine(store).remove(PHOTO, stamp)
    assert held == f"{BATCH}/{PHOTO}"
    assert store.snapshot() == {held: OLD}


def test_remove_leaves_a_file_that_is_not_the_expected_version(store):
    old = put(store, PHOTO, OLD)
    put(store, PHOTO, THEIRS)
    with pytest.raises(ChangedMeanwhile):
        engine(store).remove(PHOTO, old)
    assert store.snapshot() == {PHOTO: THEIRS}
    with pytest.raises(ChangedMeanwhile):
        engine(store).remove("not/there.jpg", old)


def test_replace_holds_the_old_version_before_the_new_one_appears(store):
    stamp = put(store, PHOTO, OLD)
    seen = []

    def held_done(where):
        seen.append((where, dict(store.snapshot())))

    new_stamp = engine(store).replace(PHOTO, io.BytesIO(NEW), len(NEW), stamp, held_done=held_done)
    assert store.snapshot() == {PHOTO: NEW, f"{BATCH}/{PHOTO}": OLD}
    assert store.stat(PHOTO).stamp == new_stamp
    where, at_that_moment = seen[0]
    assert where == f"{BATCH}/{PHOTO}" and at_that_moment[where] == OLD
    assert NEW not in at_that_moment.values()  # the old one was safe before the new one was put


def test_replace_leaves_a_file_that_is_not_the_expected_version(store):
    old = put(store, PHOTO, OLD)
    put(store, PHOTO, THEIRS)
    with pytest.raises(ChangedMeanwhile):
        engine(store).replace(PHOTO, io.BytesIO(NEW), len(NEW), old)
    assert store.snapshot() == {PHOTO: THEIRS}
    with pytest.raises(ChangedMeanwhile):
        engine(store).replace("not/there.jpg", io.BytesIO(NEW), len(NEW), old)
    assert store.snapshot() == {PHOTO: THEIRS}


def test_relocate_moves_to_a_free_name_only(store):
    stamp = put(store, PHOTO, OLD)
    put(store, "taken.ARW", THEIRS)
    eng = engine(store)
    with pytest.raises(AlreadyThere):
        eng.relocate(PHOTO, "taken.ARW", stamp)
    assert store.snapshot() == {PHOTO: OLD, "taken.ARW": THEIRS}
    eng.relocate(PHOTO, "2025/new/IMG_0412.ARW", stamp)
    assert store.snapshot() == {"2025/new/IMG_0412.ARW": OLD, "taken.ARW": THEIRS}
    with pytest.raises(ChangedMeanwhile):
        eng.relocate("gone.ARW", "x.ARW", stamp)


def test_relocate_leaves_a_file_that_is_not_the_expected_version(store):
    old = put(store, PHOTO, OLD)
    put(store, PHOTO, THEIRS)
    with pytest.raises(ChangedMeanwhile):
        engine(store).relocate(PHOTO, "x.ARW", old)
    assert store.snapshot() == {PHOTO: THEIRS}


def test_the_same_name_held_twice_in_one_batch_keeps_both(store):
    eng = engine(store)
    first = eng.remove(PHOTO, put(store, PHOTO, OLD))
    second = eng.remove(PHOTO, put(store, PHOTO, b"a second one, longer"))
    assert first != second and second.startswith(first)
    assert store.snapshot() == {first: OLD, second: b"a second one, longer"}


def test_two_versions_of_the_same_size_held_in_one_batch_are_both_kept(store):
    """Found by the random simulation: telling "already held" by size alone lost the first of them."""
    one, two, three = b"version number 1", b"version number 2", b"version number 3"
    eng = engine(store)
    eng.remove(PHOTO, put(store, PHOTO, one))
    eng.remove(PHOTO, put(store, PHOTO, two))
    eng.replace(PHOTO, io.BytesIO(NEW), len(NEW), put(store, PHOTO, three))
    assert {one, two, three, NEW} == contents(store)
    eng.replace(PHOTO, io.BytesIO(three), len(three), store.stat(PHOTO).stamp)
    eng.replace(PHOTO, io.BytesIO(NEW), len(NEW), store.stat(PHOTO).stamp)
    assert sorted(store.snapshot().values()).count(three) == 2  # held once more, never written over


def test_relocate_never_writes_over_another_file_of_the_same_size(store):
    stamp = put(store, PHOTO, b"version number 1")
    put(store, "taken.ARW", b"version number 2")
    with pytest.raises(AlreadyThere):
        engine(store).relocate(PHOTO, "taken.ARW", stamp)
    assert store.snapshot() == {PHOTO: b"version number 1", "taken.ARW": b"version number 2"}


def test_folders(store):
    eng = engine(store)
    eng.make_folder("2026/empty")
    assert "2026/empty" in store.folders()
    put(store, "2026/full/a.jpg", OLD)
    assert eng.remove_folder("2026/full") is False
    assert eng.remove_folder("2026/empty") is True
    assert store.snapshot() == {"2026/full/a.jpg": OLD}


# ---------------------------------------------------------------------------
# What the engine cannot do
# ---------------------------------------------------------------------------
OURS = [AREA, f"{AREA}/log/x", layout.FORMAT_FILE, f"{BATCH}/{PHOTO}", ""]


@pytest.mark.parametrize("path", OURS)
def test_the_library_steps_refuse_anything_that_is_not_a_library_file(store, path):
    put(store, PHOTO, OLD)
    stamp = Stamp(1, "x")
    eng = engine(store)
    before = store.snapshot()
    for call in (
        lambda: eng.add(path, io.BytesIO(NEW), len(NEW)),
        lambda: eng.remove(path, stamp),
        lambda: eng.replace(path, io.BytesIO(NEW), len(NEW), stamp),
        lambda: eng.relocate(path, "x.jpg", stamp),
        lambda: eng.relocate(PHOTO, path, stamp),
        lambda: eng.make_folder(path),
        lambda: eng.remove_folder(path),
    ):
        with pytest.raises(Forbidden):
            call()
    assert store.snapshot() == before


@pytest.mark.parametrize("path", [PHOTO, "", HELD, f"{BATCH}/{PHOTO}", f"{HELD}/x", ".fotothiki-storage2/x", AREA])
def test_the_engine_writes_and_deletes_only_its_own_files_and_never_held_ones(store, path):
    put(store, PHOTO, OLD)
    put(store, f"{BATCH}/{PHOTO}", OLD)
    before = store.snapshot()
    eng = engine(store)
    with pytest.raises(Forbidden):
        eng.put(path, b"x")
    with pytest.raises(Forbidden):
        eng.drop(path)
    assert store.snapshot() == before


def test_the_engines_own_files(store):
    eng = engine(store)
    record = layout.log_file(DEVICE, 1)
    eng.put(record, b"records", only_if_absent=True)
    with pytest.raises(AlreadyThere):
        eng.put(record, b"others", only_if_absent=True)
    assert eng.get(record) == b"records"
    assert eng.drop(record) is True and eng.drop(record) is False
    with pytest.raises(NotFound):
        eng.get(record)
    with pytest.raises(Forbidden):
        eng.get(PHOTO)  # library files are read in pieces, not through here


def test_the_format_file_is_written_once_and_never_deleted(store):
    eng = engine(store)
    with pytest.raises(Forbidden):
        eng.put(layout.FORMAT_FILE, b"{}")
    eng.put(layout.FORMAT_FILE, b"{}", only_if_absent=True)
    with pytest.raises(AlreadyThere):
        eng.put(layout.FORMAT_FILE, b"{other}", only_if_absent=True)
    with pytest.raises(Forbidden):
        eng.drop(layout.FORMAT_FILE)
    assert store.snapshot() == {layout.FORMAT_FILE: b"{}"}


def test_no_step_ever_deletes_or_writes_over_a_library_file(kind):
    """Every storage call the four steps make, checked one by one."""
    store = KINDS[kind]()
    eng = engine(store)
    a = put(store, "a.ARW", OLD)
    b = put(store, "b.ARW", OLD)
    c = put(store, "c.ARW", OLD)
    start = len(store.calls)
    eng.add("new.ARW", io.BytesIO(NEW), len(NEW))
    eng.remove("a.ARW", a)
    eng.replace("b.ARW", io.BytesIO(NEW), len(NEW), b)
    eng.relocate("c.ARW", "moved/c.ARW", c)
    for name, paths in store.calls[start:]:
        if name == "delete":
            # only as the second half of a move whose copy is already in place
            assert kind == "copying" and paths[0] in ("a.ARW", "c.ARW")
    assert store.snapshot() == {
        "new.ARW": NEW,
        f"{BATCH}/a.ARW": OLD,
        "b.ARW": NEW,
        f"{BATCH}/b.ARW": OLD,
        "moved/c.ARW": OLD,
    }


# ---------------------------------------------------------------------------
# Killed at every call
# ---------------------------------------------------------------------------
def scenario(kind):
    store = KINDS[kind]()
    stamps = {name: put(store, name, data) for name, data in (("a.ARW", b"aaa"), ("b.ARW", b"bbbb"), ("c.ARW", b"ccccc"))}
    return store, stamps


def run_steps(eng, stamps):
    eng.add("new.ARW", io.BytesIO(NEW), len(NEW))
    eng.remove("a.ARW", stamps["a.ARW"])
    eng.replace("b.ARW", io.BytesIO(NEW), len(NEW), stamps["b.ARW"])
    eng.relocate("c.ARW", "moved/c.ARW", stamps["c.ARW"])


def run_again(eng, stamps):
    """What the next sync does with the same plan: each step is repeated; one that already happened says so."""
    try:
        eng.add("new.ARW", io.BytesIO(NEW), len(NEW))
    except AlreadyThere:
        pass  # the engine finds its own file there and carries on
    eng.remove("a.ARW", stamps["a.ARW"])
    try:
        eng.replace("b.ARW", io.BytesIO(NEW), len(NEW), stamps["b.ARW"])
    except ChangedMeanwhile:
        # the new version is already in place: the engine sees its own content there
        assert eng.stat("b.ARW").size == len(NEW)
    try:
        eng.relocate("c.ARW", "moved/c.ARW", stamps["c.ARW"])
    except ChangedMeanwhile:
        # it was moved already: the engine finds the very same content at the new place
        assert eng.stat("c.ARW") is None and b"".join(eng.read("moved/c.ARW")) == b"ccccc"


def in_library(files: dict[str, bytes]) -> dict[str, bytes]:
    return {path: data for path, data in files.items() if not path.startswith(AREA + "/")}


def held_contents(files: dict[str, bytes]) -> set[bytes]:
    return {data for path, data in files.items() if path.startswith(HELD + "/")}


def unbroken(kind) -> dict[str, bytes]:
    store, stamps = scenario(kind)
    run_steps(engine(store), stamps)
    return store.snapshot()


def count_calls(kind) -> int:
    store, stamps = scenario(kind)
    start = len(store.calls)
    run_steps(engine(store), stamps)
    return len(store.calls) - start


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("failure", [Killed, Offline])
def test_stopped_at_every_storage_call_nothing_is_lost_and_a_repeat_finishes(kind, when, failure):
    expected = unbroken(kind)
    total = count_calls(kind)
    assert total >= 8
    for n in range(1, total + 1):
        store, stamps = scenario(kind)
        before = contents(store)
        first = len(store.calls)

        def stop(number, _name, _paths, n=n, first=first):
            if number - first == n:
                raise failure("stopped") if failure is Offline else failure()

        if when == "before":
            store.faults.on_call = stop
        else:
            store.faults.after_call = stop
        with pytest.raises(failure):
            run_steps(engine(store), stamps)
        store.faults.on_call = store.faults.after_call = None

        # Nothing that was on the storage is gone, whatever was interrupted.
        assert before <= contents(store), f"content lost when stopped {when} call {n}"
        # Doing it again finishes the job as an unbroken run does: the same library, the same contents
        # held (after an interruption a file may be held twice; it is never held less).
        run_again(engine(store), stamps)
        after = store.snapshot()
        assert in_library(after) == in_library(expected), f"not finished after being stopped {when} call {n}"
        assert held_contents(after) == held_contents(expected)


def test_a_write_dropped_at_every_byte_never_leaves_a_partial_library_file(kind):
    for n in range(len(NEW) + 1):
        store, stamps = scenario(kind)
        store.faults.drop_write_after = n
        with pytest.raises(Offline):
            engine(store).replace("b.ARW", io.BytesIO(NEW), len(NEW), stamps["b.ARW"])
        files = store.snapshot()
        assert files.get("b.ARW") in (None, b"bbbb")  # the old one, or (moved aside) nothing: never a part
        assert b"bbbb" in files.values()
        assert all(data in (b"aaa", b"bbbb", b"ccccc") for data in files.values())
        engine(store).replace("b.ARW", io.BytesIO(NEW), len(NEW), stamps["b.ARW"])
        assert store.snapshot()["b.ARW"] == NEW and store.snapshot()[f"{BATCH}/b.ARW"] == b"bbbb"


# ---------------------------------------------------------------------------
# Another device at the same moment
# ---------------------------------------------------------------------------
def test_another_device_puts_a_file_while_the_old_one_is_moved_aside():
    store = renaming()
    stamp = put(store, PHOTO, OLD)

    def slip_in(_number, name, _paths):
        if name == "move":
            store.faults.after_call = None
            put(store, PHOTO, THEIRS)

    store.faults.after_call = slip_in
    with pytest.raises(ChangedMeanwhile):
        engine(store).replace(PHOTO, io.BytesIO(NEW), len(NEW), stamp)
    # their file stands, the old one is held, ours was not written: nothing is gone
    assert store.snapshot() == {PHOTO: THEIRS, f"{BATCH}/{PHOTO}": OLD}


@pytest.mark.parametrize("make", [renaming, copying])
def test_another_device_replaces_the_file_between_the_look_and_the_act(make):
    """Both devices got through their checks in the same instant (a storage that cannot refuse in one step).
    One version ends in place, the others in a holding folder: no content is gone."""
    base = make()
    store = type(base)(
        abilities=Abilities(
            refuses_existing_write=False,
            refuses_changed_write=False,
            refuses_existing_move=False,
            one_step_move=base.abilities.one_step_move,
            resumes_uploads=True,
        )
    )
    stamp = put(store, PHOTO, OLD)
    theirs = EngineStorage(store, OTHER, STAMP)
    done = []

    def other_device(_number, name, paths):
        # right after our look at the file, the other device replaces it, having looked just before us
        if name == "stat" and paths == (PHOTO,) and not done:
            done.append(True)
            theirs.replace(PHOTO, io.BytesIO(THEIRS), len(THEIRS), stamp)

    store.faults.after_call = other_device
    try:
        engine(store).replace(PHOTO, io.BytesIO(NEW), len(NEW), stamp)
    except ChangedMeanwhile:
        pass
    assert {OLD, THEIRS} <= contents(store)
    assert store.snapshot()[PHOTO] in (NEW, THEIRS)


def test_a_device_removes_the_file_another_is_about_to_replace(kind):
    store = KINDS[kind]()
    stamp = put(store, PHOTO, OLD)
    EngineStorage(store, OTHER, STAMP).remove(PHOTO, stamp)
    with pytest.raises(ChangedMeanwhile):
        engine(store).replace(PHOTO, io.BytesIO(NEW), len(NEW), stamp)
    assert contents(store) == {OLD}  # held by the other device's batch; ours was not written


# ---------------------------------------------------------------------------
# Holding batches
# ---------------------------------------------------------------------------
def test_a_batch_is_closed_only_when_it_holds_something(store):
    eng = engine(store)
    assert eng.close_batch() is False
    assert store.snapshot() == {}
    eng.remove(PHOTO, put(store, PHOTO, OLD))
    assert eng.close_batch() is True and eng.close_batch() is True
    assert store.snapshot() == {f"{BATCH}/{PHOTO}": OLD, f"{BATCH}/{CLOSED}": b""}


def test_held_storage_reads_and_deletes_inside_the_holding_folder_only(store):
    eng = engine(store)
    held = eng.remove(PHOTO, put(store, PHOTO, OLD))
    put(store, "kept.ARW", THEIRS)
    put(store, layout.log_file(DEVICE, 1), b"records")
    put(store, f"{HELD}/not a batch/x", b"x")
    hold = HeldStorage(store)
    assert hold.batches() == [f"{STAMP}_{DEVICE}"]
    assert [e.path for e in hold.list(f"{STAMP}_{DEVICE}") if not e.is_dir] == [held]
    assert b"".join(hold.read(held)) == OLD and hold.stat(held).size == len(OLD)
    for path in ("kept.ARW", layout.log_file(DEVICE, 1), "", AREA, HELD):
        for call in (hold.delete, hold.stat, hold.remove_folder, lambda p: list(hold.read(p))):
            with pytest.raises(Forbidden):
                call(path)
    with pytest.raises(BadPath):  # no way out of the holding folder through ".."
        hold.delete(f"{HELD}/../kept.ARW")
    assert "kept.ARW" in store.snapshot() and layout.log_file(DEVICE, 1) in store.snapshot()
    assert hold.delete(held) is True
    assert held not in store.snapshot()
