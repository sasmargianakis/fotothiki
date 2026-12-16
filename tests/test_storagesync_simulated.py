"""Three made-up devices doing random things, syncing in random order, sometimes killed in the middle
(docs/design/storage-sync.md, section 17).

Whatever happens:
- no sync ever loses content: every file content that was somewhere before a sync (a library, a holding
  folder, the storage) is still somewhere after it, killed or not. Only the made-up owner's own hands
  (editing or deleting a file between syncs) take content away;
- once every question is answered, all devices and the storage hold exactly the same library.

The made-up owner can do what a real one rarely does: delete a file in the second between a sync being killed
and the next one, or have two devices work on one photo in the same instant. That can leave a file on the
storage that no record names, a path whose content is not what its record says, or a path whose place is
empty while its content sits in the storage's holding folder (design, section 11). No sync repairs those by
itself; when the devices have nothing else left to do, one of them runs "Check storage", as the owner would.
"""

import json
import random

import pytest

from fotothiki.core.storage.base import Abilities
from fotothiki.core.storage.memory import Killed, MemoryStorage
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync.engine import Stopped

from fotothiki.core.storagesync.check import check_storage

from storagesync_devices import Device, everywhere, library
from test_storagesync_steps import TwoStepMove

FOLDERS = ["2023", "2024/Κρήτη", "2024/trip", "2025"]
NAMES = [f"IMG_{n}.jpg" for n in range(6)]
TAGS = ["sea", "boat", "sunset", "Κρήτη", "kayak"]


def make_storage(rng):
    kind = rng.choice(["renaming", "copying", "cannot refuse"])
    if kind == "renaming":
        return MemoryStorage()
    if kind == "copying":
        return TwoStepMove(abilities=Abilities(True, True, True, one_step_move=False, real_folders=True, resumes_uploads=True))
    return MemoryStorage(abilities=Abilities(False, False, False, one_step_move=True, real_folders=True, resumes_uploads=True))


class World:
    def __init__(self, tmp_path, seed):
        self.rng = random.Random(seed)
        self.checks = 0
        self.storage = make_storage(self.rng)
        self.devices = [Device(tmp_path, name, self.storage, transfers=1) for name in "abc"]  # one transfer: a hook runs the other device between two exact calls
        self.joined: set[str] = set()
        self.counter = 0

    def content(self, device) -> bytes:
        self.counter += 1
        return f"{device.name} wrote this, number {self.counter}".encode()

    def photos(self, device) -> list[str]:
        return sorted(rel for rel in device.files() if "/.fotothiki/" not in rel)

    def act(self, device) -> None:
        rng = self.rng
        photos = self.photos(device)
        what = rng.choice(["add", "add", "edit", "delete", "move", "tag", "tag", "edits"])
        if what == "add" or not photos:
            device.write(f"{rng.choice(FOLDERS)}/{rng.choice(NAMES)}", self.content(device))
        elif what == "edit":
            device.write(rng.choice(photos), self.content(device))
        elif what == "delete":
            device.delete(rng.choice(photos))
        elif what == "move":
            old = rng.choice(photos)
            new = f"{rng.choice(FOLDERS)}/{rng.choice(NAMES)}"
            if new not in device.files():
                device.move(old, new)
        else:
            photo = rng.choice(photos)
            folder, _, name = photo.rpartition("/")
            side = f"{folder}/.fotothiki/{name}.json"
            now = json.loads(device.files()[side]) if side in device.files() else {}
            tags = [t for t in now.get("tags", []) if rng.random() < 0.7]
            tags += [t for t in rng.sample(TAGS, rng.randint(0, 2)) if t not in tags]
            edits = now.get("edits")
            if what == "edits":
                edits = {"exposure": rng.choice([-1.0, 0.5, 1.0, 2.0])}
            device.sidecar(photo, tags=tags, edits=edits)

    def sync(self, device, kill: bool = False, meanwhile=None) -> None:
        """One sync of ``device``. ``kill``: it is stopped dead at a random storage call. ``meanwhile``:
        another device that runs a whole sync of its own in the middle of this one, between two storage
        calls (two devices at the same moment)."""
        for one in (device, meanwhile):
            if one is not None and one.name not in self.joined:
                one.join()
                self.joined.add(one.name)
        before = everywhere(self.storage, *self.devices)
        if kill or meanwhile is not None:
            first, at = len(self.storage.calls), self.rng.randint(1, 40)
            busy = []

            def stop(number, _name, _paths):
                if number - first == at and not busy:
                    if kill:
                        raise Killed()
                    busy.append(True)
                    self.storage.faults.on_call = None
                    try:
                        meanwhile.sync()
                    except Stopped as stopped:
                        assert stopped.code == eng.EMPTY, stopped.message

            self.storage.faults.on_call = stop
        try:
            device.sync()
        except Killed:
            pass
        except Stopped as stopped:
            assert stopped.code == eng.EMPTY, stopped.message  # everything was deleted here: the guard holds
            device.write("2023/not-empty.jpg", self.content(device))
        finally:
            self.storage.faults.on_call = None
            if kill:
                device.reopen()
        missing = before - everywhere(self.storage, *self.devices)
        assert not missing, f"a sync of {device.name} lost content: {sorted(missing)[:3]}"

    def answer(self, device) -> None:
        for question in device.state.questions():
            if question.answer:
                continue
            if question.kind == eng.SETTINGS:
                reply = json.dumps({part: self.rng.choice(["mine", "theirs"]) for part in question.data["parts"]})
            elif question.kind in (eng.BIG_DELETE, eng.LOST_SETTINGS, eng.WENT_BACK):
                reply = "yes"
            else:
                reply = self.rng.choice(["mine", "theirs"])
            device.answer(question.kind, question.path, reply)

    def come_to_rest(self) -> None:
        checked = False
        for _ in range(60):
            moved = stuck = 0
            for device in self.devices:
                self.answer(device)
                self.sync(device)
                done = device.engine.summary
                moved += done.changes + len(device.questions())
                stuck += len(done.left)
            if not moved:
                if not stuck and checked:
                    return
                # nothing moves any more: the owner presses "Check storage" on one device
                before = everywhere(self.storage, *self.devices)
                try:
                    checked = check_storage(self.rng.choice(self.devices).engine, settle=0).clean
                except Stopped as stopped:
                    assert stopped.code == eng.EMPTY, stopped.message
                missing = before - everywhere(self.storage, *self.devices)
                assert not missing, f"Check storage lost content: {sorted(missing)[:3]}"
                self.checks += 1
        states = {d.name: (d.engine.summary, d.questions()) for d in self.devices}
        raise AssertionError(f"the devices never came to rest: {states}")


@pytest.mark.parametrize("seed", range(60))
def test_random_devices_lose_nothing_and_end_up_the_same(tmp_path, seed):
    world = World(tmp_path, seed)
    rng = world.rng
    for _step in range(rng.randint(20, 70)):
        device = rng.choice(world.devices)
        roll = rng.random()
        if roll < 0.55:
            world.act(device)
        elif roll < 0.85:
            kind = rng.random()
            other = rng.choice([d for d in world.devices if d is not device])
            world.sync(device, kill=kind < 0.25, meanwhile=other if 0.25 <= kind < 0.5 else None)
        else:
            world.answer(device)
    world.come_to_rest()
    a, b, c = world.devices
    assert a.files() == b.files() == c.files() == library(world.storage)
    for device in world.devices:
        assert device.leftovers() == [] and device.questions() == []
