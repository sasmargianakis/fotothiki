"""The storage sync manager's "Empty now": bound to the library and the batches the owner was shown (review, #21)."""

import io

from conftest import wait_until
from test_storagesync_manager import world  # noqa: F401  (the fixture)

from fotothiki import storagesync as S
from fotothiki.core.storage.base import HELD
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout


def held_paths(storage):
    return sorted(p for p in storage.snapshot() if p.startswith(HELD + "/"))


def test_empty_now_removes_only_the_batches_that_were_listed(qapp, world):  # noqa: F811
    w = world(autostart=True)
    w.start_empty(qapp, {"a.jpg": b"aaaa", "b.jpg": b"bb"})
    (w.lib / "a.jpg").unlink()
    w.sync(qapp)
    assert w.m.load_held()
    wait_until(qapp, lambda: w.seen.count("heldLoaded") >= 1)
    w.quiet(qapp)
    # Another batch arrives after the owner looked (another device's sync).
    later = f"{HELD}/20991231T000000Z_fedcba9876543210/b.jpg"
    w.storage.write(later, io.BytesIO(b"bb"), 2)
    assert w.m.empty_held()
    wait_until(qapp, lambda: w.seen.count("heldEmptied") >= 1)
    w.quiet(qapp)
    assert w.seen.of("heldEmptied")[-1] == (S.HELD_STORAGE, 1, 4)
    assert held_paths(w.storage) == [later]


def test_empty_now_refuses_a_storage_that_holds_another_library(qapp, world):  # noqa: F811
    w = world(autostart=True)
    w.start_empty(qapp, {"a.jpg": b"aaaa", "b.jpg": b"bb"})
    (w.lib / "a.jpg").unlink()
    w.sync(qapp)
    before = held_paths(w.storage)
    assert before
    # Another drive, with another library, now answers at the same place.
    other = MemoryStorage()
    for path, data in w.storage.snapshot().items():
        other.write(path, io.BytesIO(data), len(data))
    info = layout.FormatInfo(layout.new_library_id(), "2027-01-01T00:00:00Z").encode()
    other.delete(layout.FORMAT_FILE)
    other.write(layout.FORMAT_FILE, io.BytesIO(info), len(info))
    w.storage = other
    assert w.m.empty_held()
    wait_until(qapp, lambda: w.seen.count("taskFinished") >= 1 or w.seen.count("heldEmptied") >= 1)
    w.quiet(qapp)
    assert w.seen.count("heldEmptied") == 0
    assert w.seen.of("taskFinished")[-1][:2] == ("empty", False)
    assert held_paths(other) == before
