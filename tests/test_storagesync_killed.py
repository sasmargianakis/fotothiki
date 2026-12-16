"""A sync that is killed anywhere (docs/design/storage-sync.md, section 11; invariant 4).

One busy sync is stopped dead at every storage call, before and after it, and at every change it makes to the
library folder. After each kill the app "starts again" and syncs. Two things must hold every time:

- nothing is lost: every file content that existed before is still somewhere (a library, a holding folder,
  the storage);
- the devices end exactly where an unbroken run ends.
"""

import os

import pytest

from fotothiki.core.storage.base import Abilities, Offline
from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import engine as eng

from storagesync_devices import Device, everywhere, library, settle
from test_storagesync_steps import TwoStepMove

SIDE = "2024/.fotothiki/p1.jpg.json"


def renaming():
    return MemoryStorage()


def copying():
    return TwoStepMove(
        abilities=Abilities(
            refuses_existing_write=True, refuses_changed_write=True, refuses_existing_move=True,
            one_step_move=False, real_folders=True, resumes_uploads=True,
        )
    )  # fmt: skip


KINDS = {"renaming": renaming, "copying": copying}


def scene(tmp_path, kind):
    """Two devices in sync, then a pile of changes on each that the next syncs have to carry."""
    storage = KINDS[kind]()
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    for n in range(1, 5):
        a.write(f"2024/p{n}.jpg", b"photo %d as it was" % n)
    a.sidecar("2024/p1.jpg", tags=["sea"], edits={"exposure": 1.0})
    a.sync()
    b.sync()
    assert a.files() == b.files()
    # on a: an edit, a deletion, a move, a new photo, a new tag
    a.write("2024/p1.jpg", b"photo 1 edited on a")
    a.delete("2024/p2.jpg")
    a.move("2024/p3.jpg", "2025/moved/p3.jpg")
    a.write("2024/p5.jpg", b"photo 5, new on a")
    a.sidecar("2024/p1.jpg", tags=["sea", "boat"], edits={"exposure": 1.0})
    # on b, at the same time: a new photo and another tag on the same photo
    b.write("2024/p6.jpg", b"photo 6, new on b")
    b.sidecar("2024/p1.jpg", tags=["sea", "sunset"], edits={"exposure": 1.0})
    return storage, a, b


def finish(a, b):
    a.sync()
    b.sync()
    settle(a, b)
    return a.files(), b.files(), library(a.storage)


@pytest.fixture(scope="module")
def unbroken(tmp_path_factory):
    result = {}
    for kind in KINDS:
        _storage, a, b = scene(tmp_path_factory.mktemp(f"unbroken-{kind}"), kind)
        result[kind] = finish(a, b)
        files_a, files_b, on_storage = result[kind]
        assert files_a == files_b == on_storage
        assert set(files_a) == {"2024/p1.jpg", "2024/p4.jpg", "2024/p5.jpg", "2024/p6.jpg", "2025/moved/p3.jpg", SIDE}
        assert b'"boat"' in files_a[SIDE] and b'"sunset"' in files_a[SIDE]
    return result


def count_calls(tmp_path, kind, who):
    storage, a, b = scene(tmp_path, kind)
    if who == "b":
        a.sync()
    start = len(storage.calls)
    (a if who == "a" else b).sync()
    return len(storage.calls) - start


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("who", ["a", "b"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("failure", [Killed, Offline])
def test_killed_at_every_storage_call(tmp_path, unbroken, kind, who, when, failure):
    total = count_calls(tmp_path / "count", kind, who)
    assert total >= 15
    for n in range(1, total + 1):
        storage, a, b = scene(tmp_path / f"{n}", kind)
        if who == "b":
            a.sync()
        device = a if who == "a" else b
        before = everywhere(storage, a, b)
        first = len(storage.calls)

        def stop(number, _name, _paths, n=n, first=first):
            if number - first == n:
                raise failure("the connection dropped") if failure is Offline else failure()

        setattr(storage.faults, "on_call" if when == "before" else "after_call", stop)
        with pytest.raises(failure):
            device.sync()
        storage.faults.on_call = storage.faults.after_call = None
        assert before <= everywhere(storage, a, b), f"content lost: stopped {when} call {n}"
        device.reopen()  # the app starts again
        assert finish(a, b) == unbroken[kind], f"another ending: stopped {when} call {n}"
        assert before <= everywhere(storage, a, b), f"content lost later: stopped {when} call {n}"
        assert a.leftovers() == [] and b.leftovers() == []
        assert a.questions() == [] and b.questions() == []


LOCAL_CALLS = ("rename", "link", "replace", "unlink", "utime", "rmdir")


@pytest.mark.parametrize("who", ["a", "b"])
@pytest.mark.parametrize("links", [True, False])
def test_killed_at_every_change_to_the_library_folder(tmp_path, unbroken, monkeypatch, who, links):
    """``links`` False: a drive that has no hard links (exFAT), where replacing a file takes two renames.
    A no-replace rename (``noreplace.move_new``, a system call made outside ``os`` where the system has one) is
    one local change too."""
    real = {name: getattr(os, name) for name in LOCAL_CALLS}
    real_move_new = eng.noreplace.move_new

    def arm(kill_at):
        seen = [0]

        def wrap(name):
            def call(*args, **kwargs):
                if name == "link" and not links:
                    raise OSError(1, "Operation not permitted")
                seen[0] += 1
                if seen[0] == kill_at:
                    raise Killed()
                return real[name](*args, **kwargs)

            return call

        def move_new(*args, **kwargs):
            seen[0] += 1
            if seen[0] == kill_at:
                raise Killed()
            return real_move_new(*args, **kwargs)

        for name in LOCAL_CALLS:
            monkeypatch.setattr(eng.os, name, wrap(name))
        monkeypatch.setattr(eng.noreplace, "move_new", move_new)
        return seen

    def disarm():
        for name in LOCAL_CALLS:
            monkeypatch.setattr(eng.os, name, real[name])
        monkeypatch.setattr(eng.noreplace, "move_new", real_move_new)

    def ready(folder):
        """Up to the sync that changes this device's own folder: for b its first, for a the one after b's."""
        storage, a, b = scene(folder, "renaming")
        a.sync()
        if who == "a":
            b.sync()
        return storage, a, b

    storage, a, b = ready(tmp_path / "count")
    seen = arm(-1)
    (a if who == "a" else b).sync()
    disarm()
    total = seen[0]
    assert total >= (8 if who == "b" else 2)
    for n in range(1, total + 1):
        storage, a, b = ready(tmp_path / f"{n}")
        device = a if who == "a" else b
        before = everywhere(storage, a, b)
        arm(n)
        with pytest.raises(Killed):
            device.sync()
        disarm()
        assert before <= everywhere(storage, a, b), f"content lost: killed at local change {n}"
        device.reopen()
        assert finish(a, b) == unbroken["renaming"], f"another ending: killed at local change {n}"
        assert before <= everywhere(storage, a, b)
        assert a.leftovers() == [] and b.leftovers() == []


# ---------------------------------------------------------------------------
# Moves that meet an edit, or another move
# ---------------------------------------------------------------------------
def moves_scene(tmp_path, kind):
    """a moved two photos. Meanwhile b edited the first and moved the second somewhere else, and synced."""
    storage = KINDS[kind]()
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    for n in range(1, 4):
        a.write(f"2024/p{n}.jpg", b"photo %d as it was" % n)
    a.sync()
    b.sync()
    a.move("2024/p1.jpg", "2025/a/p1.jpg")
    a.move("2024/p2.jpg", "2025/a/p2.jpg")
    b.write("2024/p1.jpg", b"photo 1 retouched on b")
    b.move("2024/p2.jpg", "2025/b/p2.jpg")
    b.sync()
    return storage, a, b


def moves_finish(a, b, answer):
    for _ in range(4):
        a.sync()
        for kind, path in a.questions():
            a.answer(kind, path, answer)
        b.sync()
        for kind, path in b.questions():
            b.answer(kind, path, "theirs" if answer == "mine" else "mine")  # the same place, seen from b
    settle(a, b)
    return a.files(), b.files(), library(a.storage)


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("answer", ["mine", "theirs"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_moves_that_meet_killed_at_every_storage_call(tmp_path, kind, answer, when):
    _storage, a, b = moves_scene(tmp_path / "unbroken", kind)
    unbroken = moves_finish(a, b, answer)
    place = "2025/a/p2.jpg" if answer == "mine" else "2025/b/p2.jpg"
    assert unbroken[0] == unbroken[1] == unbroken[2] == {
        "2025/a/p1.jpg": b"photo 1 retouched on b",
        place: b"photo 2 as it was",
        "2024/p3.jpg": b"photo 3 as it was",
    }
    assert a.questions() == [] and b.questions() == []

    for stage in (1, 2):  # 1: the sync that meets the moves and asks; 2: the one that carries the answer out

        def ready(folder):
            storage, a, b = moves_scene(folder, kind)
            if stage == 2:
                a.sync()
                assert a.questions() == [(eng.TWO_PLACES, "2024/p2.jpg")]
                a.answer(eng.TWO_PLACES, "2024/p2.jpg", answer)
            return storage, a, b

        storage, a, b = ready(tmp_path / f"count-{stage}")
        start = len(storage.calls)
        a.sync()
        total = len(storage.calls) - start
        assert total >= 6  # a folder that just came down is no longer taken for removed and sent back
        for n in range(1, total + 1):
            storage, a, b = ready(tmp_path / f"{stage}-{n}")
            before = everywhere(storage, a, b)
            first = len(storage.calls)

            def stop(number, _name, _paths, n=n, first=first):
                if number - first == n:
                    raise Killed()

            setattr(storage.faults, "on_call" if when == "before" else "after_call", stop)
            with pytest.raises(Killed):
                a.sync()
            storage.faults.on_call = storage.faults.after_call = None
            assert before <= everywhere(storage, a, b), f"content lost: stage {stage}, stopped {when} call {n}"
            a.reopen()
            assert moves_finish(a, b, answer) == unbroken, f"another ending: stage {stage}, stopped {when} call {n}"
            assert before <= everywhere(storage, a, b)
            assert a.leftovers() == [] and b.leftovers() == []
            assert a.questions() == [] and b.questions() == []


# ---------------------------------------------------------------------------
# Two devices at the same moment (invariant 6)
# ---------------------------------------------------------------------------
def clash_scene(tmp_path, kind):
    """Both devices changed the very same photos, each in its own way, and neither has synced yet."""
    storage = KINDS[kind]()
    a = Device(tmp_path, "a", storage, transfers=1).join()  # one transfer: a hook runs the other device between two exact calls
    b = Device(tmp_path, "b", storage, transfers=1).join()
    for n in range(1, 6):
        a.write(f"2024/p{n}.jpg", b"photo %d as it was" % n)
    a.sync()
    b.sync()
    a.move("2024/p1.jpg", "2025/a/p1.jpg")
    a.write("2024/p2.jpg", b"photo 2 edited on a")
    a.delete("2024/p3.jpg")
    a.move("2024/p4.jpg", "2025/a/p4.jpg")
    a.write("2024/new.jpg", b"a new photo from a")
    b.write("2024/p1.jpg", b"photo 1 edited on b")
    b.write("2024/p2.jpg", b"photo 2 edited on b!")
    b.write("2024/p3.jpg", b"photo 3 edited on b")
    b.move("2024/p4.jpg", "2025/b/p4.jpg")
    b.delete("2024/p5.jpg")
    b.write("2024/new.jpg", b"another new photo, from b")
    return storage, a, b


def rest(a, b, answer):
    """Sync and answer until neither device has anything left to do. True when they got there."""
    for _ in range(12):
        busy = 0
        for device in (a, b):
            for question in device.state.questions():
                if not question.answer:
                    device.answer(question.kind, question.path, "yes" if question.kind == eng.BIG_DELETE else answer)
            done = device.sync()
            busy += done.changes + len(done.left) + len(device.questions())
        if not busy:
            return True
    return False


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("answer", ["mine", "theirs"])
@pytest.mark.parametrize("first", ["a", "b"])
def test_another_device_syncs_in_the_middle_at_every_storage_call(tmp_path, kind, answer, first):
    """One device's whole sync runs between two storage calls of the other's, at every such place. Nothing
    may be lost, and both devices and the storage must end with the same library, without any repair."""
    storage, a, b = clash_scene(tmp_path / "count", kind)
    one, other = (a, b) if first == "a" else (b, a)
    start = len(storage.calls)
    one.sync()
    total = len(storage.calls) - start
    assert total >= 20
    for n in range(1, total + 1):
        storage, a, b = clash_scene(tmp_path / f"{n}", kind)
        one, other = (a, b) if first == "a" else (b, a)
        before = everywhere(storage, a, b)
        begun = len(storage.calls)

        def meanwhile(number, _name, _paths, n=n, begun=begun, other=other, storage=storage):
            if number - begun == n:
                storage.faults.on_call = None
                other.sync()

        storage.faults.on_call = meanwhile
        one.sync()
        storage.faults.on_call = None
        assert before <= everywhere(storage, a, b), f"content lost: the other device synced before call {n}"
        assert rest(a, b, answer), f"never came to rest: the other device synced before call {n}"
        assert a.files() == b.files() == library(storage), f"another library: call {n}"
        assert before <= everywhere(storage, a, b), f"content lost later: call {n}"
        assert a.leftovers() == [] and b.leftovers() == []


# ---------------------------------------------------------------------------
# Large uploads that continue where they stopped
# ---------------------------------------------------------------------------
BIG_OLD = os.urandom(40_000)
BIG_NEW = os.urandom(50_000)
BIG_MORE = os.urandom(30_000)


def big_scene(tmp_path, kind):
    """Two devices in sync; then one saves a new version of a large file and adds another large one."""
    storage = KINDS[kind]()
    a = Device(tmp_path, "a", storage, resume_from=1000).join()
    b = Device(tmp_path, "b", storage, resume_from=1000).join()
    a.write("2024/film.mov", BIG_OLD)
    a.write("2024/p1.jpg", b"a small photo")
    a.sync()
    b.sync()
    a.write("2024/film.mov", BIG_NEW)
    a.write("2024/more.mov", BIG_MORE)
    return storage, a, b


BIG_END = {"2024/film.mov": BIG_NEW, "2024/more.mov": BIG_MORE, "2024/p1.jpg": b"a small photo"}


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("failure", [Killed, Offline])
def test_large_uploads_killed_at_every_storage_call(tmp_path, kind, when, failure):
    storage, a, b = big_scene(tmp_path / "count", kind)
    start = len(storage.calls)
    a.sync()
    total = len(storage.calls) - start
    assert total >= 10
    for n in range(1, total + 1):
        storage, a, b = big_scene(tmp_path / f"{n}", kind)
        before = everywhere(storage, a, b)
        first = len(storage.calls)

        def stop(number, _name, _paths, n=n, first=first):
            if number - first == n:
                raise failure("the connection dropped") if failure is Offline else failure()

        setattr(storage.faults, "on_call" if when == "before" else "after_call", stop)
        with pytest.raises(failure):
            a.sync()
        storage.faults.on_call = storage.faults.after_call = None
        assert before <= everywhere(storage, a, b), f"content lost: stopped {when} call {n}"
        a.reopen()
        assert finish(a, b) == (BIG_END, BIG_END, BIG_END), f"another ending: stopped {when} call {n}"
        assert before <= everywhere(storage, a, b), f"content lost later: stopped {when} call {n}"
        assert a.leftovers() == [] and b.leftovers() == []


@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("path", ["2024/film.mov", "2024/more.mov"])
def test_large_uploads_dropped_after_any_number_of_bytes_and_then_killed_again(tmp_path, kind, path):
    """The connection drops in the middle of the upload; the upload that continues it is dropped or killed too."""
    size = len(BIG_END[path])
    for n, (cut, again) in enumerate([(1, None), (size // 2, None), (size - 1, None), (size // 3, 2 * size // 3), (size // 2, "kill")]):
        storage, a, b = big_scene(tmp_path / f"{n}", kind)
        before = everywhere(storage, a, b)

        def arm(count, path=path, storage=storage):
            def hook(_number, name, paths):
                if name == "write" and paths and paths[0] == path:
                    storage.faults.on_call = None
                    if count == "kill":
                        raise Killed()
                    storage.faults.drop_write_after = count

            storage.faults.on_call = hook

        arm(cut)
        with pytest.raises(Offline):
            a.sync()
        assert before <= everywhere(storage, a, b)
        a.reopen()
        if again is not None:
            arm(again if again == "kill" else again - cut)
            with pytest.raises(Killed if again == "kill" else Offline):
                a.sync()
            assert before <= everywhere(storage, a, b)
            a.reopen()
        assert finish(a, b) == (BIG_END, BIG_END, BIG_END), f"another ending: cut at {cut}, then {again}"
        assert before <= everywhere(storage, a, b)
        assert a.leftovers() == [] and b.leftovers() == []
        assert storage._kept == {} or not any(storage._kept.values())  # nothing unfinished is left behind
