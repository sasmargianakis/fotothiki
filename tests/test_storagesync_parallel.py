"""Several files moved at a time (engine ``transfers``).

Only the bytes move on workers; what must hold is that the result is exactly the one-at-a-time result, that a
sync killed at any storage call loses nothing and ends where an unbroken one ends, and that Pause lets running
transfers end and leaves nothing half placed."""

from __future__ import annotations

import random
import threading
import time

import pytest
from storagesync_devices import Device, everywhere, library, settle

from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import engine as eng

OLD = 1_700_000_000


def workers() -> list[str]:
    """The sync's transfer threads still alive (other tests may leave threads of their own)."""
    return [t.name for t in threading.enumerate() if t.name.startswith("storage-sync")]


def random_library(seed: int) -> dict[str, bytes]:
    rnd = random.Random(seed)
    files = {}
    for n in range(rnd.randint(8, 25)):
        folder = rnd.choice(["2023", "2024/trip", "2024/home", "people"])
        files[f"{folder}/IMG_{n}.{rnd.choice(['jpg', 'ARW', 'png'])}"] = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 3000)))
    return files


def two_devices(tmp_path, transfers, seed):
    storage = MemoryStorage()
    a = Device(tmp_path / "a", "a", storage, transfers=transfers).join()
    b = Device(tmp_path / "b", "b", storage, transfers=transfers).join()
    rnd = random.Random(seed)
    for rel, data in random_library(seed).items():
        rnd.choice([a, b]).write(rel, data, when=OLD + len(data))
    a.sidecar(next(iter(random_library(seed))), tags=["sea"])
    settle(a, b)
    # a second round of changes on both sides: edits, deletions, new files
    for rel in sorted(a.files())[: rnd.randint(1, 5)]:
        if not rel.endswith(".json"):
            a.write(rel, b"edited " + rel.encode(), when=OLD + 7)
    for rel in sorted(b.files())[-rnd.randint(1, 3) :]:
        if not rel.endswith(".json"):
            b.delete(rel)
    for n in range(rnd.randint(2, 8)):
        b.write(f"new/b{n}.jpg", b"new on b %d" % n, when=OLD + n)
    settle(a, b)
    return storage, a, b


@pytest.mark.parametrize("seed", range(8))
def test_four_at_a_time_ends_exactly_where_one_at_a_time_ends(tmp_path, seed):
    _s1, a1, b1 = two_devices(tmp_path / "one", 1, seed)
    _s4, a4, b4 = two_devices(tmp_path / "four", 4, seed)
    assert a1.files() == b1.files() == a4.files() == b4.files()
    assert library(_s1) == library(_s4)
    assert sorted(a4.held()) == sorted(a1.held()) and sorted(b4.held()) == sorted(b1.held())

    def current(device):
        return {path: [(r.kind, r.hash) for r in device.state.current(path)] for path in device.files()}

    assert current(a4) == current(a1) and current(b4) == current(b1)


def busy_scene(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage, transfers=4).join()
    b = Device(tmp_path, "b", storage, transfers=4).join()
    for n in range(6):
        a.write(f"2024/p{n}.jpg", b"photo %d" % n, when=OLD + n)
    a.sync()
    b.sync()
    for n in range(6, 12):
        a.write(f"2024/p{n}.jpg", b"photo %d" % n, when=OLD + n)  # uploads on a
    for n in range(3):
        a.write(f"2024/p{n}.jpg", b"photo %d edited" % n, when=OLD + 20)  # replacements
    for n in range(5):
        b.write(f"b/q{n}.jpg", b"from b %d" % n, when=OLD + n)  # downloads for a later
    b.sync()
    return storage, a, b


def finish(a, b):
    a.sync()
    b.sync()
    settle(a, b)
    return a.files(), b.files()


@pytest.mark.parametrize("when", ["before", "after"])
def test_killed_at_every_storage_call_with_four_at_a_time(tmp_path, when):
    storage, a, b = busy_scene(tmp_path / "count")
    start = len(storage.calls)
    a.sync()
    total = len(storage.calls) - start
    expected = finish(a, b)
    assert expected[0] == expected[1]
    for n in range(1, total + 1):
        storage, a, b = busy_scene(tmp_path / f"{n}")
        before = everywhere(storage, a, b)
        first = len(storage.calls)

        def stop(number, _name, _paths, n=n, first=first):
            if number - first == n:
                raise Killed()

        setattr(storage.faults, "on_call" if when == "before" else "after_call", stop)
        try:
            a.sync()
        except Killed:
            pass
        storage.faults.on_call = storage.faults.after_call = None
        assert workers() == [], "a worker outlived the sync"
        assert before <= everywhere(storage, a, b), f"content lost: killed {when} call {n}"
        a.reopen()
        assert finish(a, b) == expected, f"another ending: killed {when} call {n}"
        assert before <= everywhere(storage, a, b), f"content lost later: killed {when} call {n}"
        assert a.leftovers() == [] and b.leftovers() == []


class Slow(MemoryStorage):
    """Each write and read takes a while, as over a network."""

    def __init__(self, delay: float):
        super().__init__()
        self.delay = delay
        self.most = 0
        self._now = 0
        self._count = threading.Lock()

    def _slow(self):
        with self._count:
            self._now += 1
            self.most = max(self.most, self._now)
        time.sleep(self.delay)
        with self._count:
            self._now -= 1

    def write(self, path, *args, **kwargs):
        if not path.startswith(".fotothiki-storage"):
            self._slow()
        return super().write(path, *args, **kwargs)


def test_four_at_a_time_is_faster_on_a_slow_storage(tmp_path):
    times = {}
    for transfers in (1, 4):
        storage = Slow(0.05)
        a = Device(tmp_path / str(transfers), "a", storage, transfers=transfers).join()
        for n in range(16):
            a.write(f"2024/p{n}.jpg", b"photo %d" % n, when=OLD + n)
        started = time.monotonic()
        assert a.sync().uploaded == 16
        times[transfers] = time.monotonic() - started
        assert storage.most == transfers
    assert times[4] < times[1] / 2


def test_pause_lets_running_transfers_end_and_leaves_nothing_half_done(tmp_path):
    storage = Slow(0.03)
    a = Device(tmp_path / "a", "a", storage, transfers=4).join()
    for n in range(20):
        a.write(f"2024/p{n}.jpg", b"photo %d" % n, when=OLD + n)
    calls = [0]

    def cancel():
        calls[0] += 1
        return storage.most >= 4  # once four are on their way

    a.engine.sync_once  # the engine exists
    with pytest.raises(eng.Cancelled):
        a.engine.sync_once(cancel)
    assert workers() == []
    sent = library(storage)
    assert 4 <= len(sent) < 20
    assert all(sent[path] == a.files()[path] for path in sent)  # each one whole
    assert a.leftovers() == []
    done = a.sync()  # the rest goes next time, and what went is not sent again
    assert done.uploaded == 20 - len(sent) and library(storage) == a.files()


def test_one_at_a_time_is_still_there(tmp_path):
    storage = Slow(0.0)
    a = Device(tmp_path / "a", "a", storage, transfers=1).join()
    for n in range(5):
        a.write(f"2024/p{n}.jpg", b"photo %d" % n, when=OLD + n)
    a.sync()
    assert storage.most == 1 and library(storage) == a.files()
