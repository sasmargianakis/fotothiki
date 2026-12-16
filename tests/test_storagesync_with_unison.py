"""The storage sync next to the computer-to-computer Sync, on the same library folders
(docs/design/storage-sync.md, section 15; invariant 13).

Two computers each hold the library. They sync with each other through the real Unison, and each of them syncs
with a storage. The two kinds of sync run in every order, and Unison is started in the middle of a storage
sync, as the other computer can do at any time. Every time: nothing that existed is gone, and both computers
and the storage end with the same library.
"""

import itertools

import pytest

from fotothiki.core import unison as U
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync.engine import CONFLICT

from storagesync_devices import Device, everywhere, library

real = pytest.mark.skipif(U.find_unison() is None, reason="unison is not installed")

SIDE = "2024/.fotothiki/p1.jpg.json"


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))


class World:
    """Two computers with the library, a storage both sync with, and Unison between the two folders."""

    def __init__(self, tmp_path):
        self.storage = MemoryStorage()
        self.a = Device(tmp_path, "a", self.storage).join()
        self.b = Device(tmp_path, "b", self.storage).join()
        self.pair = U.Pair(U.Side("This computer", self.a.root, "pc-a"), U.Side("The other one", self.b.root, "pc-b"))
        self.first = True

    def unison(self, choices=None):
        result = U.apply(self.pair, force="a" if self.first else None, choices=choices)
        self.first = False
        assert result.ok or result.skipped, result
        return result

    def run(self, step):
        return {"a": self.a.sync, "b": self.b.sync, "u": self.unison}[step]()

    def everything(self):
        return everywhere(self.storage, self.a, self.b)

    def settle(self, order="abu", rounds=8):
        """Every sync in turn (in the given order), until a whole round changes nothing anywhere."""
        for _ in range(rounds):
            before = (self.a.files(), self.b.files(), library(self.storage))
            moved = 0
            for step in order:
                done = self.run(step)
                moved += done.copied + done.deleted if step == "u" else done.changes
            if not moved and before == (self.a.files(), self.b.files(), library(self.storage)):
                return
        raise AssertionError("the syncs never came to rest")

    def same_everywhere(self):
        files = self.a.files()
        assert files == self.b.files() == library(self.storage)
        assert self.a.leftovers() == [] and self.b.leftovers() == []
        return files


def start(tmp_path, order="aub"):
    """Computer a has the photos; they reach b and the storage in the given order."""
    world = World(tmp_path)
    for n in range(1, 5):
        world.a.write(f"2024/p{n}.jpg", b"photo %d as it was" % n)
    world.a.sidecar("2024/p1.jpg", tags=["sea"], edits={"exposure": 1.0})
    for step in order:
        world.run(step)
    world.settle()
    assert len(world.same_everywhere()) == 5
    return world


def a_days_changes(world):
    a, b = world.a, world.b
    a.write("2024/p1.jpg", b"photo 1 edited on a")
    a.delete("2024/p2.jpg")
    a.move("2024/p3.jpg", "2025/moved/p3.jpg")
    a.write("2024/p5.jpg", b"photo 5, new on a")
    a.sidecar("2024/p1.jpg", tags=["sea", "boat"], edits={"exposure": 1.0})
    b.write("2024/p6.jpg", b"photo 6, new on b")
    b.write("2024/p4.jpg", b"photo 4 edited on b")


END = {"2024/p1.jpg", "2024/p4.jpg", "2024/p5.jpg", "2024/p6.jpg", "2025/moved/p3.jpg", SIDE}


def check_end(world, before):
    files = world.same_everywhere()
    assert set(files) == END
    assert files["2024/p1.jpg"] == b"photo 1 edited on a" and files["2024/p4.jpg"] == b"photo 4 edited on b"
    assert b'"boat"' in files[SIDE]
    assert before <= world.everything()  # what was removed or replaced is in a holding folder, not gone
    assert world.a.questions() == [] and world.b.questions() == []


@real
@pytest.mark.parametrize("order", ["".join(p) for p in itertools.permutations("abu")])
def test_the_first_time_in_every_order(tmp_path, order):
    """The library reaches the other computer through Unison and through the storage: one library, no question."""
    world = start(tmp_path, order)
    assert world.a.questions() == [] and world.b.questions() == []
    assert world.a.held() == [] and world.b.held() == []  # nothing had to be replaced to get there


@real
@pytest.mark.parametrize("then", ["abu", "uba"])
@pytest.mark.parametrize("order", ["".join(p) for p in itertools.permutations("abu")] + ["uabu", "aubua", "buaub"])
def test_a_days_changes_in_every_order(tmp_path, order, then):
    world = start(tmp_path)
    a_days_changes(world)
    before = world.everything()
    for step in order:
        world.run(step)
        assert before <= world.everything(), f"content lost after {step!r} of {order!r}"
    world.settle(then)
    check_end(world, before)


@real
def test_neither_sync_carries_the_others_working_files(tmp_path):
    world = start(tmp_path)
    a, b = world.a, world.b
    a.write("2024/p1.jpg", b"photo 1 edited on a")
    a.sync()
    b.sync()  # b's old version goes to b's own holding folder, in the storage sync's part of it
    assert b"photo 1 as it was" in b.held()
    (b.root / "2024" / "half.jpg.fotothiki-part").write_bytes(b"an unfinished download")
    (a.root / "2024" / ".unison.p9.jpg.123.unison.tmp").write_bytes(b"an unfinished Unison copy")
    world.unison()
    a.sync()
    b.sync()
    assert b"photo 1 as it was" not in a.held()  # b's holding folder stays on b
    assert not (a.root / "2024" / "half.jpg.fotothiki-part").exists()
    assert not list(b.root.rglob("*.unison.tmp"))
    assert not any(".unison" in path or "fotothiki-part" in path or "fotothiki-held" in path for path in library(world.storage))
    # the device's own sync data is not in the library, so Unison has nothing of it to copy
    assert not any(a.root.rglob("state.sqlite*")) and not any(b.root.rglob("state.sqlite*"))


@real
@pytest.mark.parametrize("first", ["unison", "storage"])
@pytest.mark.parametrize("winner", ["a", "b"])
def test_a_conflict_answered_in_one_sync_is_settled_for_the_other(tmp_path, first, winner):
    world = start(tmp_path)
    a, b = world.a, world.b
    a.write("2024/p1.jpg", b"photo 1 edited on a")
    b.write("2024/p1.jpg", b"photo 1 edited on b, differently")
    before = world.everything()
    wanted = b"photo 1 edited on a" if winner == "a" else b"photo 1 edited on b, differently"
    if first == "unison":
        seen = world.unison()  # Unison will not choose by itself
        assert any(path == "2024/p1.jpg" for path, _why in seen.skipped) and a.files() != b.files()
        a.sync()
        b.sync()
        assert (CONFLICT, "2024/p1.jpg") in b.questions()
        world.unison(choices={"2024/p1.jpg": winner})  # the owner answers on the Sync page
        assert a.files()["2024/p1.jpg"] == b.files()["2024/p1.jpg"] == wanted
    else:
        a.sync()
        b.sync()
        assert (CONFLICT, "2024/p1.jpg") in b.questions()
        b.answer(CONFLICT, "2024/p1.jpg", "theirs" if winner == "a" else "mine")  # the owner answers the storage sync
        b.sync()
        a.sync()
        assert a.files()["2024/p1.jpg"] == b.files()["2024/p1.jpg"] == wanted
        quiet = world.unison()
        assert quiet.copied == 0 and quiet.deleted == 0 and not quiet.skipped  # nothing left for Unison to ask
    world.settle()
    assert world.same_everywhere()["2024/p1.jpg"] == wanted
    assert a.questions() == [] and b.questions() == []
    assert before <= world.everything()  # the version that lost is held


ORDERS = ["".join(p) for p in itertools.permutations("abu")]


@real
@pytest.mark.parametrize("then", ORDERS)
@pytest.mark.parametrize("who", ["a", "b"])
def test_unison_started_in_the_middle_of_a_storage_sync(tmp_path, who, then):
    """The other computer starts its Sync while this one is in the middle of a storage sync, at every point;
    afterwards the syncs go on in every order."""
    probe = start(tmp_path / "count")
    a_days_changes(probe)
    if who == "b":
        probe.a.sync()
    calls = len(probe.storage.calls)
    probe.run(who)
    total = len(probe.storage.calls) - calls
    assert total >= 10
    for n in range(1, total + 1):
        world = start(tmp_path / f"{n}")
        a_days_changes(world)
        if who == "b":
            world.a.sync()
        before = world.everything()
        first = len(world.storage.calls)

        def meanwhile(number, _name, _paths, world=world, n=n, first=first):
            if number - first == n:
                world.storage.faults.on_call = None
                world.unison()

        world.storage.faults.on_call = meanwhile
        world.run(who)
        world.storage.faults.on_call = None
        assert before <= world.everything(), f"content lost: Unison ran at call {n}"
        world.settle(then)
        check_end(world, before)


@real
@pytest.mark.parametrize("then", ORDERS)
def test_unison_brings_newer_work_in_the_middle_of_a_storage_sync(tmp_path, then):
    """Computer a went on working after its storage sync. While b is taking in what the storage has, a's Sync
    brings the newer state straight to b: the storage sync must not put its older versions over it."""

    def scene(folder):
        world = start(folder)
        a = world.a
        a.write("2024/p1.jpg", b"photo 1, second version")
        a.write("2024/p2.jpg", b"photo 2, second version")
        a.delete("2024/p3.jpg")
        a.sync()  # the storage has the second versions, and p3 is gone there
        a.write("2024/p1.jpg", b"photo 1, third version, the newest")
        a.delete("2024/p2.jpg")
        a.write("2024/p3.jpg", b"photo 3, made again after all")
        return world

    end = {
        "2024/p1.jpg": b"photo 1, third version, the newest",
        "2024/p3.jpg": b"photo 3, made again after all",
        "2024/p4.jpg": b"photo 4 as it was",
    }
    probe = scene(tmp_path / "count")
    calls = len(probe.storage.calls)
    probe.b.sync()
    total = len(probe.storage.calls) - calls
    assert total >= 6
    for n in range(1, total + 1):
        world = scene(tmp_path / f"{n}")
        before = world.everything()
        first = len(world.storage.calls)

        def meanwhile(number, _name, _paths, world=world, n=n, first=first):
            if number - first == n:
                world.storage.faults.on_call = None
                world.unison()

        world.storage.faults.on_call = meanwhile
        world.b.sync()
        world.storage.faults.on_call = None
        assert before <= world.everything(), f"content lost: Unison ran at call {n}"
        world.settle(then)
        files = world.same_everywhere()
        assert {path: data for path, data in files.items() if path != SIDE} == end, f"Unison ran at call {n}"
        assert world.a.questions() == [] and world.b.questions() == [], f"Unison ran at call {n}"
        assert before <= world.everything()
