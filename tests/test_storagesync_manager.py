"""The storage sync manager: set-up, automatic syncing, problems, questions, the holding folder. Everything runs on
temporary folders with in-memory storages; no network, no real photo folder."""

import json
import logging
import os
import time
import threading
from dataclasses import replace
from datetime import datetime
from functools import partial

import pytest
from conftest import wait_until
from storagesync_devices import Device

from fotothiki import storagesync as S
from fotothiki.core import held as held_core
from fotothiki.core import secrets, sshsetup
from fotothiki.core import storage_config as sc
from fotothiki.core.storage.base import Abilities, NoSpace, Offline, StorageError, WrongLogin
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storage.sftp import HostNotTrusted
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync.state import State
from fotothiki.drives import VolumeMonitor

OLD = 1_700_000_000
NOW = datetime(2026, 12, 12, 10, 0, 0)
ACCESS = "marker" + "-access-" + "one"
SECRET = "marker" + "-secret-" + "two"
DAV = "marker" + "-dav-" + "three"
PASSWORD = "marker" + "-pass-" + "four"
SIGNALS = (
    "changed", "progressChanged", "questionsChanged", "testFinished", "hostKeyQuestion", "foundReady", "setupFinished",
    "joinReady", "syncFinished", "pathsChanged", "heldLoaded", "heldRestored", "heldEmptied", "checkFinished",
    "busyChanged", "taskFinished", "keepLoaded", "freedFinished",
)  # fmt: skip


def put(root, rel, data, when=OLD):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(when * 10**9, when * 10**9))


def sidecar(root, photo, when=OLD, **parts):
    folder, _, name = photo.rpartition("/")
    rel = f"{folder}/.fotothiki/{name}.json" if folder else f".fotothiki/{name}.json"
    data = {"version": 1, **{k: v for k, v in parts.items() if v}}
    put(root, rel, json.dumps(data, indent=2).encode(), when)
    return rel


def draft(**kw):
    values = dict(kind=sc.KIND_S3, endpoint="https://s3.example.test", bucket="photos", prefix="library",
                  access_key=ACCESS, secret_key=SECRET)  # fmt: skip
    values.update(kw)
    return S.Draft(**values)


class Seen:
    """Every signal a manager emitted."""

    def __init__(self, manager):
        self.log = []
        for name in SIGNALS:
            getattr(manager, name).connect(partial(self._add, name))

    def _add(self, name, *args):
        self.log.append((name, args))

    def of(self, name):
        return [args for n, args in self.log if n == name]

    def count(self, name):
        return len(self.of(name))


class World:
    def __init__(self, tmp_path, *, storage=None, config=None, **kw):
        self.lib = tmp_path / "photos"
        self.lib.mkdir(exist_ok=True)
        self.tmp = tmp_path
        self.storage = storage if storage is not None else MemoryStorage()
        (tmp_path / "mgr").mkdir(exist_ok=True)
        self.opened = {"storage": 0, "state": 0}
        self.fail = None  # an exception the next openings of the storage raise
        self.config = config if config is not None else sc.StorageConfig.load()
        self.drives = VolumeMonitor(lambda: [], watch=False)
        defaults = dict(autostart=False, after_change_ms=10**8, every_ms=10**8, count_ms=20, first_ms=10**8)
        defaults.update(kw)
        self.m = S.StorageSync(
            self.drives, self.config, now=lambda: NOW, open_storage=self._open_storage, open_state=self._open_state,
            **defaults,
        )  # fmt: skip
        self.seen = Seen(self.m)

    def _open_storage(self, _cfg):
        self.opened["storage"] += 1
        if self.fail is not None:
            raise self.fail
        return self.storage

    def _open_state(self):
        self.opened["state"] += 1
        return State(self.tmp / "mgr" / "state.sqlite")

    # -- waiting -----------------------------------------------------------------------------------
    def quiet(self, qapp):
        wait_until(qapp, lambda: self.m._run_thread is None and self.m._task_thread is None and not self.m._queued)

    def synced(self, qapp, count=1):
        wait_until(qapp, lambda: self.seen.count("syncFinished") >= count)
        self.quiet(qapp)

    def turn_on(self, qapp, files=None, **kw):
        for rel, data in (files or {}).items():
            put(self.lib, rel, data)
        assert self.m.turn_on(kw.pop("draft", draft()), "Studio PC", self.lib)
        wait_until(qapp, lambda: self.seen.count("setupFinished") >= 1)
        assert self.seen.of("setupFinished")[-1][0] is True
        self.quiet(qapp)

    def start_empty(self, qapp, files=None):
        """Sync is turned on on an empty storage and the first upload has finished."""
        self.turn_on(qapp, files)
        self.synced(qapp)
        assert self.m.status().state == S.IDLE and not self.m.status().joining

    def sync(self, qapp):
        count = self.seen.count("syncFinished")
        assert self.m.sync_now()
        self.synced(qapp, count + 1)
        return self.seen.of("syncFinished")[-1][0]

    def close(self):
        self.m.shutdown()


@pytest.fixture
def world(qapp, tmp_path):
    made = []

    def make(**kw):
        w = World(tmp_path, **kw)
        made.append(w)
        return w

    yield make
    for w in made:
        w.close()


def library_on(storage):
    return {p: d for p, d in storage.snapshot().items() if not p.startswith(".fotothiki-storage/")}


def files_of(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and ".fotothiki-held" not in p.parts}  # fmt: skip


# ---------------------------------------------------------------------------------------------
# Off: nothing is contacted
# ---------------------------------------------------------------------------------------------
def test_off_contacts_nothing(qapp, world):
    w = world(autostart=True, first_ms=1, every_ms=5, after_change_ms=5, count_ms=5)
    assert w.m.status().state == S.OFF and w.m.storage() is None and w.m.status().dot == ""
    w.m.note_change()
    assert not w.m.sync_now() and not w.m.rejoin() and not w.m.check_storage() and not w.m.load_held()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert w.opened == {"storage": 0, "state": 0}
    assert w.m.unsent() == 0 and w.m.run() is None and w.m.devices() == [] and w.m.questions() == []
    assert w.seen.count("syncFinished") == 0


def test_off_makes_no_timers_until_turned_on(qapp, world):
    """Rule 8: while sync is off nothing of it runs, not even a timer that returns at once (#52)."""
    w = world(autostart=True, first_ms=10**8, every_ms=10**8, after_change_ms=10**8, count_ms=20)
    assert (w.m._t_first, w.m._t_every, w.m._t_change, w.m._t_count) == (None, None, None, None)
    w.start_empty(qapp, {"a.jpg": b"a"})
    assert w.m._t_every.isActive() and not w.m._t_first.isActive()  # set-up started the first sync itself
    w.m.note_change()
    assert w.m._t_change.isActive()
    w.m.turn_off()
    assert not any(t.isActive() for t in (w.m._t_first, w.m._t_every, w.m._t_change, w.m._t_count))


def test_suggestions(qapp, world, tmp_path):
    w = world(sync_library=lambda: tmp_path / "somewhere")
    assert w.m.suggested_library() == tmp_path / "somewhere"
    assert w.m.suggested_name() == sc.short_hostname()
    assert world().m.suggested_library() is None


# ---------------------------------------------------------------------------------------------
# Turning on
# ---------------------------------------------------------------------------------------------
def test_turn_on_with_an_empty_storage_uploads_the_library(qapp, world):
    w = world()
    files = {"2026/a.jpg": b"aaa", "2026/b.jpg": b"bbbb"}
    w.turn_on(qapp, files)
    w.synced(qapp)
    assert library_on(w.storage) == files
    assert w.seen.count("joinReady") == 0 and w.m.join_summary() is None
    st = w.m.status()
    assert (st.state, st.problem, st.joining, st.first_upload, st.join_waits) == (S.IDLE, "", False, False, False)
    assert st.last_sync == NOW and st.waiting == 0 and st.questions == 0 and st.dot == ""
    info = w.m.storage()
    assert (info.kind, info.label, info.display) == (sc.KIND_S3, "S3", "s3.example.test · photos/library")
    assert (info.files, info.size, info.connected, info.hold_days) == (2, 7, True, 30)
    assert info.held == S.HeldStats(0, 0)
    lib = w.m.library()
    assert (lib.folder, lib.reachable, lib.files, lib.size, lib.keeps) == (w.lib, True, 2, 7, "everything")
    assert lib.held == S.HeldStats(0, 0)
    rows = w.m.devices()
    assert len(rows) == 1 and rows[0].this and rows[0].name == "Studio PC" and rows[0].synced == NOW and rows[0].id
    outcome = w.m.last_outcome()
    assert outcome.ok and outcome.text == "2 sent" and outcome.changed_here == ()
    assert any(run.phase == eng.MOVING for (run,) in w.seen.of("progressChanged"))
    assert w.m.run() is None
    # the settings and the login are stored; the login is not in the settings file
    back = sc.StorageConfig.load()
    assert back.enabled and back.kind == sc.KIND_S3 and not back.first_upload and not back.join_waits
    assert back.library.path == w.lib and back.device_name == "Studio PC"
    assert secrets.get_secret(sc.SECRET_S3_ACCESS) == ACCESS
    assert ACCESS.encode() not in back.file_path.read_bytes() and SECRET.encode() not in back.file_path.read_bytes()
    assert back.last_summary == outcome.text and back.last_sync == NOW.isoformat()


def test_first_upload_is_marked_until_it_has_finished(qapp, world):
    w = world()
    put(w.lib, "a.jpg", b"a")
    assert w.m.turn_on(draft(), "Studio PC", w.lib)
    wait_until(qapp, lambda: w.seen.count("setupFinished") >= 1)
    # right after set-up the first upload is under way (or just done): the flags say so until the sync is over
    w.synced(qapp)
    assert not w.m.status().first_upload and not sc.StorageConfig.load().first_upload


def test_a_folder_holding_other_files_is_refused(qapp, world):
    storage = MemoryStorage()
    import io

    storage.write("holiday/video.mp4", io.BytesIO(b"not ours"), 8)
    w = world(storage=storage)
    put(w.lib, "a.jpg", b"a")
    assert w.m.turn_on(draft(), "Studio PC", w.lib)
    wait_until(qapp, lambda: w.seen.count("setupFinished") >= 1)
    ok, message = w.seen.of("setupFinished")[-1]
    assert ok is False and "not empty" in message
    w.quiet(qapp)
    assert w.m.status().state == S.OFF and w.m.storage() is None
    assert not w.config.enabled and not sc.StorageConfig.load().enabled
    assert not secrets.get_secret(sc.SECRET_S3_ACCESS)
    assert set(storage.snapshot()) == {"holiday/video.mp4"}  # nothing was written to it
    assert not w.m.sync_now()


def make_laptop(tmp_path, storage, files):
    laptop = Device(tmp_path, "Laptop", storage).join()
    for rel, data in files.items():
        laptop.write(rel, data, when=OLD)
    laptop.sync()
    return laptop


def test_joining_a_library_compares_and_copies_nothing_until_start(qapp, world, tmp_path):
    storage = MemoryStorage()
    laptop = make_laptop(tmp_path, storage, {"same.jpg": b"same", "theirs.jpg": b"only on the laptop!"})
    w = world(storage=storage)
    put(w.lib, "same.jpg", b"same")
    put(w.lib, "mine.jpg", b"only here")
    before_storage, before_lib = dict(storage.snapshot()), files_of(w.lib)
    assert w.m.turn_on(draft(), "Studio PC", w.lib)
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    assert w.seen.of("setupFinished") == [(True, "")]
    summary = w.seen.of("joinReady")[-1][0]
    assert summary == S.JoinSummary(same=1, upload=1, upload_size=9, download=1, download_size=19)
    assert w.m.join_summary() == summary
    st = w.m.status()
    assert st.state == S.IDLE and st.join_waits and st.joining and not st.first_upload and st.dot == "orange"
    assert sc.StorageConfig.load().join_waits
    assert files_of(w.lib) == before_lib  # nothing was copied here
    after = {p: d for p, d in storage.snapshot().items() if not p.startswith(".fotothiki-storage/log/")}
    assert {p: d for p, d in before_storage.items() if not p.startswith(".fotothiki-storage/log/")}.items() <= after.items()
    assert set(library_on(storage)) == {"same.jpg", "theirs.jpg"}
    assert w.m.unsent() == 0  # a join that waits is not "unsent changes"
    # Start
    assert w.m.start_join()
    w.synced(qapp)
    assert files_of(w.lib) == {"same.jpg": b"same", "mine.jpg": b"only here", "theirs.jpg": b"only on the laptop!"}
    assert set(library_on(storage)) == {"same.jpg", "mine.jpg", "theirs.jpg"}
    st = w.m.status()
    assert not st.join_waits and not st.joining and st.problem == "" and st.dot == ""
    assert not sc.StorageConfig.load().join_waits
    assert w.m.join_summary() is None
    assert w.m.last_outcome().changed_here == ("theirs.jpg",)
    assert any(paths == [str(w.lib / "theirs.jpg")] for (paths,) in w.seen.of("pathsChanged"))
    rows = w.m.devices()
    assert rows[0].this and [r.name for r in rows] == ["Studio PC", "Laptop"] and rows[1].synced is not None
    assert w.m.storage().files == 3
    laptop.sync()
    assert laptop.files()["mine.jpg"] == b"only here"


def test_the_comparison_is_done_again_when_the_app_starts_with_a_join_waiting(qapp, world, tmp_path):
    storage = MemoryStorage()
    make_laptop(tmp_path, storage, {"theirs.jpg": b"laptop"})
    w = world(storage=storage)
    put(w.lib, "mine.jpg", b"here")
    w.turn_on(qapp)
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    again = World.__new__(World)  # a second manager on the same settings and state: the app was restarted
    again.__dict__.update(w.__dict__)
    again.config = sc.StorageConfig.load()
    again.m = S.StorageSync(
        w.drives, again.config, now=lambda: NOW, open_storage=w._open_storage, open_state=w._open_state,
        first_ms=10, every_ms=10**8, after_change_ms=10**8, count_ms=10**8,
    )  # fmt: skip
    again.seen = Seen(again.m)
    status = again.m.status()
    assert status.compare_needed and not status.join_waits and status.state == S.IDLE
    assert not again.m.start_join()  # nothing starts on numbers nobody has seen
    wait_until(qapp, lambda: again.seen.count("joinReady") >= 1)
    again.quiet(qapp)
    assert again.m.status().join_waits and not again.m.status().compare_needed
    assert again.seen.of("joinReady")[-1][0].download == 1 and again.seen.count("syncFinished") == 0
    assert not (w.lib / "theirs.jpg").exists()
    again.close()


def test_turn_off_deletes_nothing_and_turning_on_again_joins_by_comparing(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a", "b.jpg": b"bb"})
    lib_before, store_before = files_of(w.lib), dict(w.storage.snapshot())
    state_file = w.tmp / "mgr" / "state.sqlite"
    assert state_file.exists()
    w.m.turn_off()
    assert w.m.status().state == S.OFF and w.m.storage() is None and w.m.devices() == [] and w.m.questions() == []
    assert not w.config.enabled and not sc.StorageConfig.load().enabled
    assert not secrets.get_secret(sc.SECRET_S3_ACCESS) and not secrets.get_secret(sc.SECRET_S3_SECRET)
    assert files_of(w.lib) == lib_before and w.storage.snapshot() == store_before and state_file.exists()
    assert not w.m.sync_now()
    w.m.note_change()
    # on again: the storage holds the library now, so it is compared first
    count = w.seen.count("setupFinished")
    assert w.m.turn_on(draft(), "Studio PC", w.lib)
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    assert w.seen.count("setupFinished") == count + 1
    assert w.seen.of("joinReady")[-1][0] == S.JoinSummary(same=2)
    assert files_of(w.lib) == lib_before


def test_rejoin_compares_again(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    assert w.m.rejoin()
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    assert w.seen.of("joinReady")[-1][0] == S.JoinSummary(same=1)
    st = w.m.status()
    assert st.join_waits and st.joining
    assert w.m.sync_now()  # a join that waits compares again rather than syncing
    w.quiet(qapp)
    assert w.seen.count("joinReady") == 2 and w.seen.count("syncFinished") == 1
    assert w.m.start_join()
    w.synced(qapp, 2)
    assert not w.m.status().join_waits


# ---------------------------------------------------------------------------------------------
# Test connection and look
# ---------------------------------------------------------------------------------------------
def test_test_connection_says_what_the_storage_can_do(qapp, world):
    w = world()
    assert w.m.test_connection(draft())
    assert not w.m.test_connection(draft())  # one at a time
    wait_until(qapp, lambda: w.seen.count("testFinished") >= 1)
    result = w.seen.of("testFinished")[-1][0]
    assert result.ok
    assert [(line.level, line.text) for line in result.lines] == [
        ("ok", "The server answers, and the login is accepted"),
        ("ok", "A test file can be written, read back and removed"),
        ("ok", "Two devices cannot write over each other's file"),
        ("ok", "A large upload that is interrupted continues where it stopped"),
    ]
    w.quiet(qapp)
    assert w.storage.snapshot() == {}  # the test file is gone again
    assert not secrets.get_secret(sc.SECRET_S3_ACCESS) and not w.config.enabled
    assert w.opened["state"] == 0


def test_test_connection_limits_and_warnings(qapp, world):
    weak = Abilities(refuses_existing_write=False, resumes_uploads=False)
    w = world(storage=MemoryStorage(abilities=weak))
    assert w.m.test_connection(draft(endpoint="http://insecure.example.test"))
    wait_until(qapp, lambda: w.seen.count("testFinished") >= 1)
    result = w.seen.of("testFinished")[-1][0]
    assert result.ok  # warnings and grey lines do not stop the set-up
    levels = [line.level for line in result.lines]
    assert levels == ["ok", "warn", "ok", "warn", "info"]
    assert "http://" in result.lines[1].text and "unprotected" in result.lines[1].text
    assert result.lines[3].text.startswith("This server lets two devices write a new file of the same name")
    assert result.lines[3].detail and result.lines[4].text == "A large upload that is interrupted starts again from the beginning"


@pytest.mark.parametrize("error, text", [
    (WrongLogin("secret details"), "The storage did not accept the login"),
    (Offline("The server did not answer."), "The storage can't be reached"),
    (NoSpace("x"), "The storage is full"),
    (StorageError("The bucket is not there."), "The bucket is not there."),
])  # fmt: skip
def test_test_connection_stops_at_a_bad_line(qapp, world, error, text):
    w = world()
    w.fail = error
    assert w.m.test_connection(draft())
    wait_until(qapp, lambda: w.seen.count("testFinished") >= 1)
    result = w.seen.of("testFinished")[-1][0]
    assert not result.ok and result.lines[-1].level == "bad" and result.lines[-1].text == text
    assert "secret details" not in repr(result)


def test_an_unknown_server_ends_with_the_host_key_question(qapp, world, monkeypatch):
    key = sshsetup.HostKey("files.example.test ssh-ed25519 AAAA", "SHA256:abc")
    check = sshsetup.HostCheck(sshsetup.NEW, "files.example.test", 22, "", key)
    trusted = []
    monkeypatch.setattr(sshsetup, "ensure_key", lambda _path: "public")
    monkeypatch.setattr(sshsetup, "check_host", lambda _target: check)
    monkeypatch.setattr(sshsetup, "confirm_host", lambda target, found: trusted.append((target.host, target.port, found)))
    w = world()
    sftp = draft(kind=sc.KIND_SFTP, host="files.example.test", user="alex", folder="photos", password=PASSWORD)
    assert w.m.test_connection(sftp)
    wait_until(qapp, lambda: w.seen.count("hostKeyQuestion") >= 1)
    w.quiet(qapp)
    assert w.seen.of("hostKeyQuestion") == [(check,)] and w.seen.count("testFinished") == 0
    w.m.trust_host(check)
    assert trusted == [("files.example.test", 22, key)]
    w.m.trust_host(sshsetup.HostCheck(sshsetup.CHANGED, "files.example.test", 22, "SHA256:old", key))
    assert len(trusted) == 1  # an identity that changed is never trusted from here
    assert PASSWORD not in repr(w.seen.log)


def test_look_at_storage(qapp, world, tmp_path):
    storage = MemoryStorage()
    w = world(storage=storage)
    put(w.lib, "a.jpg", b"aaa")
    put(w.lib, "x/b.jpg", b"bb")
    assert w.m.look_at_storage(draft(), w.lib)
    wait_until(qapp, lambda: w.seen.count("foundReady") >= 1)
    assert w.seen.of("foundReady")[-1][0] == S.Found(eng.STORAGE_EMPTY, (), 2, 5)
    w.quiet(qapp)
    make_laptop(tmp_path, storage, {"c.jpg": b"c"})
    assert w.m.look_at_storage(draft(), w.lib)
    wait_until(qapp, lambda: w.seen.count("foundReady") >= 2)
    assert w.seen.of("foundReady")[-1][0] == S.Found(eng.STORAGE_LIBRARY, ("Laptop",), 2, 5)
    w.quiet(qapp)
    other = MemoryStorage()
    import io

    other.write("stuff.bin", io.BytesIO(b"x"), 1)
    w.storage = other
    assert w.m.look_at_storage(draft(), w.lib)
    wait_until(qapp, lambda: w.seen.count("foundReady") >= 3)
    assert w.seen.of("foundReady")[-1][0].kind == eng.STORAGE_OTHER
    w.quiet(qapp)
    w.fail = Offline("down")
    assert w.m.look_at_storage(draft(), w.lib)
    wait_until(qapp, lambda: w.seen.count("foundReady") >= 4)
    assert w.seen.of("foundReady")[-1][0].error == "The storage can't be reached"
    assert not secrets.get_secret(sc.SECRET_S3_ACCESS) and not w.config.enabled


# ---------------------------------------------------------------------------------------------
# Automatic syncing
# ---------------------------------------------------------------------------------------------
def test_note_change_counts_the_waiting_changes_and_a_sync_follows_by_itself(qapp, world):
    w = world(autostart=True, after_change_ms=400)
    w.start_empty(qapp, {"a.jpg": b"a"})
    put(w.lib, "b.jpg", b"b")
    put(w.lib, "c.jpg", b"c")
    w.m.note_change()
    wait_until(qapp, lambda: w.m.status().waiting == 2)
    assert w.m.unsent() == 2 and w.m.status().dot == "white"
    assert w.seen.count("syncFinished") == 1  # not yet: it waits for the changes to stop
    wait_until(qapp, lambda: w.seen.count("syncFinished") == 2)
    w.quiet(qapp)
    assert set(library_on(w.storage)) == {"a.jpg", "b.jpg", "c.jpg"}
    assert w.m.status().waiting == 0 and w.m.last_outcome().text == "2 sent"


def test_only_when_i_press_sync(qapp, world):
    w = world(autostart=True, after_change_ms=30, every_ms=40)
    w.start_empty(qapp, {"a.jpg": b"a"})
    w.m.set_automatic(False)
    assert not w.m.status().automatic and not sc.StorageConfig.load().automatic
    before = w.seen.count("syncFinished")  # the 40 ms timer may have synced again before the switch went off
    put(w.lib, "b.jpg", b"b")
    w.m.note_change()
    wait_until(qapp, lambda: w.m.status().waiting == 1)
    assert w.m.unsent() == 0  # nothing is sent by itself, so the quit question stays quiet
    deadline = time.monotonic() + 0.4
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert w.seen.count("syncFinished") == before and "b.jpg" not in library_on(w.storage)
    assert w.sync(qapp).ok and "b.jpg" in library_on(w.storage)


def test_a_phone_on_mobile_data_waits_for_wifi(qapp, world):
    wait = [""]
    w = world(may_sync=lambda: wait[0])
    w.start_empty(qapp, {"a.jpg": b"a"})
    wait[0] = S.P_WIFI  # "Wi-Fi only" is on and the phone left the Wi-Fi
    put(w.lib, "b.jpg", b"b")
    assert not w.m.sync_now()  # not even Sync now sends anything
    st = w.m.status()
    assert (st.state, st.problem, st.dot) == (S.IDLE, S.P_WIFI, "white") and w.m._run_thread is None
    w.m._auto("change")
    w.m._auto("first")
    assert w.m._run_thread is None and "b.jpg" not in library_on(w.storage)
    wait[0] = ""  # back on Wi-Fi: the slow timer (or the phone itself) starts it
    w.m._auto("every")
    w.synced(qapp, 2)
    assert "b.jpg" in library_on(w.storage) and w.m.status().problem == ""


def test_the_timers_leave_a_problem_for_the_owner_alone(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    put(w.lib, "b.jpg", b"b")
    for problem in (eng.MISSING, eng.EMPTY, eng.NO_LIBRARY, eng.OTHER_LIBRARY, eng.COPIED, eng.OUTDATED, eng.NEWER,
                    eng.NOT_EMPTY, S.P_LOGIN, S.P_HOST, S.P_ERROR):  # fmt: skip
        w.m._status = replace(w.m._status, problem=problem)
        for why in ("first", "change", "every"):
            w.m._auto(why)
        assert w.m._run_thread is None
    for problem in (S.P_OFFLINE, S.P_FULL):
        w.m._status = replace(w.m._status, problem=problem)
        w.m._auto("first")
        w.m._auto("change")
        assert w.m._run_thread is None  # only the slow timer tries again
    w.m._auto("every")
    assert w.m._run_thread is not None
    w.synced(qapp, 2)
    assert w.m.status().problem == "" and "b.jpg" in library_on(w.storage)
    w.m.pause()
    put(w.lib, "c.jpg", b"c")
    w.m._auto("every")
    assert w.m._run_thread is None  # paused: nothing starts by itself


def test_pause_stops_and_sync_now_resumes(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    w.m.pause()
    assert w.m.status().paused and sc.StorageConfig.load().paused and w.m.status().state == S.IDLE
    put(w.lib, "b.jpg", b"b")
    w.m._auto("first")
    assert w.m._run_thread is None
    assert w.m.sync_now()
    assert not w.m.status().paused and not sc.StorageConfig.load().paused
    w.synced(qapp, 2)
    assert "b.jpg" in library_on(w.storage)


def test_stop_ends_the_sync_after_the_file_on_its_way(qapp, world, monkeypatch):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    for n in range(6):
        put(w.lib, f"more/{n}.jpg", b"x" * (n + 1))
    writing, release = threading.Event(), threading.Event()

    # Wait outside MemoryStorage's lock so the engine can prepare the other
    # parallel transfers and report MOVING before we ask it to stop.
    write = w.storage.write

    def hold_upload(path, *args, **kwargs):
        if path.startswith("more/"):
            writing.set()
            assert release.wait(25)
        return write(path, *args, **kwargs)

    monkeypatch.setattr(w.storage, "write", hold_upload)
    try:
        assert w.m.sync_now()
        wait_until(qapp, lambda: writing.is_set() and w.m.run() is not None and w.m.run().phase == eng.MOVING)
        w.m.stop()
        assert w.m.status().state == S.STOPPING
    finally:
        release.set()
    w.synced(qapp, 2)
    outcome = w.m.last_outcome()
    assert outcome.ok and outcome.cancelled and outcome.text.startswith("Stopped") and w.m.status().problem == ""
    assert w.sync(qapp).ok
    assert len(library_on(w.storage)) == 7


# ---------------------------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("error, problem, message", [
    (Offline("raw"), S.P_OFFLINE, "The storage can't be reached"),
    (WrongLogin("raw"), S.P_LOGIN, "The storage did not accept the login"),
    (HostNotTrusted("raw"), S.P_HOST, "The server is not the one this app knows"),
    (NoSpace("raw"), S.P_FULL, "The storage is full"),
    (sc.StorageConfigError("The key for the server is missing."), S.P_ERROR, "The key for the server is missing."),
    (RuntimeError("boom " + ACCESS), S.P_ERROR, None),
])  # fmt: skip
def test_a_failing_storage_becomes_a_problem_that_a_good_sync_clears(qapp, world, error, problem, message):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    w.fail = error
    outcome = w.sync(qapp)
    st = w.m.status()
    assert not outcome.ok and st.problem == problem and st.state == S.IDLE
    if message is not None:
        assert st.message == message
    else:
        assert "boom" not in st.message and "Traceback" not in st.message and ACCESS not in repr(w.seen.log)
    assert outcome.text == st.message and st.dot == ("white" if problem == S.P_OFFLINE else "orange")
    assert w.m.storage().connected is False
    w.fail = None
    assert w.sync(qapp).ok
    st = w.m.status()
    assert st.problem == "" and st.message == "" and w.m.storage().connected


def test_the_cores_own_reasons_keep_their_sentence(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a", "b.jpg": b"b"})
    gone = w.tmp / "elsewhere"
    w.lib.rename(gone)
    outcome = w.sync(qapp)
    assert w.m.status().problem == eng.MISSING and outcome.text == "The library folder is not there. Is its drive connected?"
    assert w.m.library().reachable is False
    gone.rename(w.lib)
    for item in w.lib.iterdir():
        item.unlink()
    w.sync(qapp)
    assert w.m.status().problem == eng.EMPTY and w.m.status().message.startswith("The library folder is empty")
    assert w.m.status().dot == "orange"
    put(w.lib, "a.jpg", b"a")
    put(w.lib, "b.jpg", b"b")
    w.storage.delete(".fotothiki-storage/format.json")
    w.sync(qapp)
    assert w.m.status().problem == eng.NO_LIBRARY
    assert sorted(files_of(w.lib)) == ["a.jpg", "b.jpg"]  # nothing was touched


def test_a_sync_that_another_one_is_holding_is_not_a_problem(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    holder = State(w.tmp / "mgr" / "state.sqlite")
    with holder.alone():
        assert w.m.sync_now()
        wait_until(qapp, lambda: w.m._run_thread is None)
    w.quiet(qapp)
    assert w.m.status().problem == "" and w.m.status().state == S.IDLE
    assert w.seen.count("syncFinished") == 1  # nothing to report: it simply did not run
    holder.close()


# ---------------------------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------------------------
@pytest.fixture
def pair(qapp, world, tmp_path):
    """A manager that has finished its first upload, and a second device on the same storage."""
    w = world()
    w.start_empty(qapp, {"a.jpg": b"photo a", "gone.jpg": b"will go", "route.gpx": b"<gpx>one</gpx>", "x/IMG.jpg": b"img"})
    sidecar(w.lib, "a.jpg", edits={"exposure": 1.0})
    w.sync(qapp)
    laptop = Device(tmp_path, "Laptop", w.storage).join()
    laptop.sync()
    assert laptop.files()[".fotothiki/a.jpg.json"]
    return w, laptop


def test_an_edits_clash_is_asked_with_both_versions_and_the_answer_reaches_the_other_device(qapp, pair):
    w, laptop = pair
    laptop.sidecar("a.jpg", edits={"exposure": 2.0, "shadows": 30}, tags=["trip"])
    laptop.sync()
    sidecar(w.lib, "a.jpg", when=OLD + 100, edits={"exposure": -1.0}, tags=["mine"])
    w.sync(qapp)
    assert w.seen.count("questionsChanged") >= 1 and w.m.status().questions == 1 and w.m.status().dot == "orange"
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.path) == (S.Q_EDITS, "Edited on two devices", ".fotothiki/a.jpg.json")
    assert view.mine.device == "This computer" and view.theirs.device == "Laptop"
    assert view.mine.edits == {"exposure": -1.0} and view.theirs.edits == {"exposure": 2.0, "shadows": 30}
    assert view.mine.note == "Exposure -1.00" and view.theirs.note == "Exposure +2.00 · Shadows +30"
    assert view.mine.photo == w.lib / "a.jpg" and view.theirs.photo == w.lib / "a.jpg"
    assert view.theirs.when is not None and view.mine.when == datetime.fromtimestamp(OLD + 100)
    assert [(c.label, c.answer, c.danger) for c in view.choices] == [
        ("Keep Laptop's", "theirs", False), ("Keep this computer's", "mine", False)]  # fmt: skip
    assert "holding folder" in view.footer
    assert json.loads((w.lib / ".fotothiki/a.jpg.json").read_text())["edits"] == {"exposure": -1.0}  # untouched
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "mine")
    assert w.m.questions() == [] and w.m.status().questions == 0  # gone at once
    w.synced(qapp, count + 1)
    assert w.m.questions() == []
    laptop.sync()
    combined = json.loads(laptop.files()[".fotothiki/a.jpg.json"])
    assert combined["edits"] == {"exposure": -1.0} and sorted(combined["tags"]) == ["mine", "trip"]


def test_one_photo_with_edits_and_faces_clashing_needs_both_answers(qapp, pair):
    w, laptop = pair
    face = [0.1, 0.1, 0.2, 0.2]
    laptop.sidecar("a.jpg", edits={"exposure": 2.0}, faces=[{"box": face, "name": "Maria"}])
    laptop.sync()
    sidecar(w.lib, "a.jpg", when=OLD + 100, edits={"exposure": -1.0}, faces=[{"box": face, "name": "Marina"}])
    w.sync(qapp)
    views = {v.kind: v for v in w.m.questions()}
    assert set(views) == {S.Q_EDITS, S.Q_FACE} and len(w.m.questions()) == 2
    face_view = views[S.Q_FACE]
    assert face_view.title == "One face, two names"
    assert (face_view.mine.note, face_view.theirs.note) == ("Marina", "Maria")
    assert face_view.mine.face == tuple(face) and face_view.theirs.photo == w.lib / "a.jpg"
    assert [(c.label, c.answer) for c in face_view.choices] == [("Maria", "theirs"), ("Marina", "mine")]
    count = w.seen.count("syncFinished")
    w.m.answer(views[S.Q_EDITS].id, "theirs")
    assert [v.kind for v in w.m.questions()] == [S.Q_FACE]
    assert w.m._run_thread is None and w.m._pending == []  # half an answer is kept, not sent
    w.m.answer(face_view.id, "mine")
    assert w.m.questions() == []
    w.synced(qapp, count + 1)
    assert w.m.questions() == []
    data = json.loads((w.lib / ".fotothiki/a.jpg.json").read_text())
    assert data["edits"] == {"exposure": 2.0} and data["faces"][0]["name"] == "Marina"


def test_a_file_changed_on_both_asks_which_to_keep(qapp, pair):
    w, laptop = pair
    laptop.write("route.gpx", b"<gpx>laptop's route, longer</gpx>", when=OLD + 50)
    laptop.sync()
    put(w.lib, "route.gpx", b"<gpx>mine</gpx>", OLD + 80)
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.path) == (S.Q_FILE, "Another kind of file changed on both", "route.gpx")
    assert view.theirs.device == "Laptop" and view.theirs.note == f"{len(b"<gpx>laptop's route, longer</gpx>")} B" and view.mine.note == "15 B"
    assert [(c.label, c.answer) for c in view.choices] == [("Keep Laptop's", "theirs"), ("Keep this computer's", "mine")]
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "theirs")
    w.synced(qapp, count + 1)
    assert (w.lib / "route.gpx").read_bytes() == b"<gpx>laptop's route, longer</gpx>"
    assert w.m.questions() == [] and w.m.last_outcome().changed_here == ("route.gpx",)
    assert any(held_core.stats(w.lib)) and b"<gpx>mine</gpx>" in [p.read_bytes() for p in (w.lib / ".fotothiki-held").rglob("*.gpx")]


def test_deleted_on_one_and_edited_on_the_other(qapp, pair):
    w, laptop = pair
    laptop.delete("gone.jpg")
    laptop.sync()
    put(w.lib, "gone.jpg", b"edited here, longer", OLD + 70)
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title) == (S.Q_DELETED, "Deleted on one, edited on the other")
    assert (view.mine.note, view.theirs.note, view.theirs.device) == ("Edited", "Deleted", "Laptop")
    assert [(c.label, c.answer, c.danger) for c in view.choices] == [
        ("Keep the photo", "mine", False), ("Delete it everywhere", "theirs", True)]  # fmt: skip
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "mine")
    w.synced(qapp, count + 1)
    laptop.sync()
    assert laptop.files()["gone.jpg"] == b"edited here, longer" and (w.lib / "gone.jpg").exists()


def test_moved_to_two_places_asks_which_folder(qapp, pair):
    w, laptop = pair
    (w.lib / "mine").mkdir()
    os.rename(w.lib / "x/IMG.jpg", w.lib / "mine/IMG.jpg")
    laptop.move("x/IMG.jpg", "theirs/IMG.jpg")
    laptop.sync()
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.path) == (S.Q_TWO_PLACES, "Moved to two places", "x/IMG.jpg")
    assert [(c.label, c.answer) for c in view.choices] == [("Keep it in theirs", "theirs"), ("Keep it in mine", "mine")]
    assert (view.mine.note, view.theirs.note) == ("mine", "theirs") and view.theirs.device == "Laptop"
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "theirs")
    w.synced(qapp, count + 1)
    assert (w.lib / "theirs/IMG.jpg").exists() and not (w.lib / "mine/IMG.jpg").exists()


def test_a_folder_moved_to_two_places_asks_once(qapp, pair):
    w, laptop = pair
    for n in range(3):
        put(w.lib, f"x/more{n}.jpg", b"more %d" % n, OLD + n)
    w.sync(qapp)
    laptop.sync()
    names = ["IMG.jpg", "more0.jpg", "more1.jpg", "more2.jpg"]
    (w.lib / "mine").mkdir()
    for name in names:
        os.rename(w.lib / "x" / name, w.lib / "mine" / name)
        laptop.move(f"x/{name}", f"theirs/{name}")
    laptop.sync()
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.path, view.count) == (S.Q_TWO_PLACES, "4 photos moved to two places", "x", 4)
    assert [(c.label, c.answer) for c in view.choices] == [("Keep them in theirs", "theirs"), ("Keep them in mine", "mine")]
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "mine")
    w.synced(qapp, count + 1)
    laptop.sync()
    assert all((w.lib / "mine" / name).exists() for name in names) and w.m.questions() == []
    assert all(f"mine/{n}" in laptop.files() for n in names)
    assert not any(p.startswith("theirs/") for p in laptop.files())


def test_a_big_deletion_answered_no_puts_the_photos_back(qapp, world, tmp_path):
    w = world()
    names = [f"trip/{n}.jpg" for n in range(4)]
    w.start_empty(qapp, {name: name.encode() for name in names})
    laptop = Device(tmp_path, "Laptop", w.storage).join()
    laptop.sync()
    for name in names[:3]:
        laptop.delete(name)
    laptop.sync()
    w.m.set_delete_limit(1)
    assert sc.StorageConfig.load().delete_limit == 1
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.path, view.count) == (S.Q_BIG_DELETE, "A big deletion", "", 3)
    assert list(view.some) == names[:3] and "3 photos were deleted on another device" in view.text
    assert [(c.label, c.answer, c.danger) for c in view.choices] == [
        ("Delete them here too", "yes", True), ("No, put them back", "no", False)]  # fmt: skip
    assert all((w.lib / name).exists() for name in names)  # until the owner answers they stay
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "no")
    w.synced(qapp, count + 1)
    laptop.sync()
    assert sorted(laptop.files()) == sorted(names) and w.m.questions() == []
    assert all((w.lib / name).exists() for name in names)


def test_a_big_deletion_made_here_and_answered_yes(qapp, world, tmp_path):
    w = world()
    names = [f"trip/{n}.jpg" for n in range(3)]
    w.start_empty(qapp, {name: name.encode() for name in names})
    w.m.set_delete_limit(1)
    for name in names:
        (w.lib / name).unlink()
    w.sync(qapp)
    (view,) = w.m.questions()
    assert view.kind == S.Q_BIG_DELETE and view.text.startswith("You deleted 3 photos here.")
    assert library_on(w.storage).keys() == set(names)
    w.m.answer(view.id, "yes")
    w.synced(qapp, 3)
    assert library_on(w.storage) == {}


def test_many_missing_settings_files_are_asked_about_and_brought_back(qapp, world, tmp_path):
    w = world()
    names = [f"trip/{n}.jpg" for n in range(3)]
    sides = [f"trip/.fotothiki/{n}.jpg.json" for n in range(3)]
    text = b'{"version": 1, "tags": ["sea"]}'
    w.start_empty(qapp, {**{name: name.encode() for name in names}, **{side: text for side in sides}})
    laptop = Device(tmp_path, "Laptop", w.storage).join()
    laptop.sync()
    w.m.set_delete_limit(1)
    for side in sides:
        (w.lib / side).unlink()
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.count) == (S.Q_LOST_SETTINGS, "Edits and tags are missing", 3)
    assert view.text.startswith("The edits, tags and names of 3 photos are missing on this computer.")
    assert list(view.some) == names
    assert [(c.label, c.answer, c.danger) for c in view.choices] == [
        ("Bring them back", "no", False), ("Remove them everywhere", "yes", True)]  # fmt: skip
    assert set(sides) <= library_on(w.storage).keys()
    count = w.seen.count("syncFinished")
    w.m.answer(view.id, "no")
    w.synced(qapp, count + 1)
    assert all((w.lib / side).read_bytes() == text for side in sides) and w.m.questions() == []
    # and the other way round: they are removed on the laptop, whose limit is higher
    for side in sides:
        laptop.delete(side)
    laptop.sync()
    w.sync(qapp)
    (view,) = w.m.questions()
    assert (view.kind, view.title, view.count) == (S.Q_LOST_SETTINGS, "Edits and tags removed", 3)
    assert "were removed on another device" in view.text and all((w.lib / side).exists() for side in sides)
    assert [(c.label, c.answer, c.danger) for c in view.choices] == [
        ("Keep them", "no", False), ("Remove them here too", "yes", True)]  # fmt: skip


# ---------------------------------------------------------------------------------------------
# The storage's holding folder
# ---------------------------------------------------------------------------------------------
def test_the_storages_holding_folder_can_be_listed_restored_and_emptied(qapp, world):
    w = world(autostart=True)
    w.start_empty(qapp, {"a.jpg": b"aaaa", "keep.jpg": b"k"})
    (w.lib / "a.jpg").unlink()
    w.sync(qapp)
    assert w.m.storage().held == S.HeldStats(1, 4) and "a.jpg" not in library_on(w.storage)
    assert w.m.load_held()
    wait_until(qapp, lambda: w.seen.count("heldLoaded") >= 1)
    key, batches, error = w.seen.of("heldLoaded")[-1]
    assert key == S.HELD_STORAGE and error == "" and len(batches) == 1
    batch = batches[0]
    assert isinstance(batch, held_core.Batch) and batch.count == 1 and batch.size == 4
    assert [f.rel for f in batch.files] == ["a.jpg"] and batch.files[0].original == "a.jpg"
    assert abs((datetime.now() - batch.held_on).total_seconds()) < 600  # local time of the sync that held it
    w.quiet(qapp)
    assert w.m.restore_held(batch.name, ["a.jpg"])
    wait_until(qapp, lambda: w.seen.count("heldRestored") >= 1)
    w.quiet(qapp)
    key, restored = w.seen.of("heldRestored")[-1]
    assert key == S.HELD_STORAGE and restored.restored == ["a.jpg"] and not restored.clashes and not restored.failed
    assert (w.lib / "a.jpg").read_bytes() == b"aaaa"
    assert [str(w.lib / "a.jpg")] in [paths for (paths,) in w.seen.of("pathsChanged")]
    wait_until(qapp, lambda: w.m.status().waiting == 1)  # it goes up again with the next sync
    assert w.storage.snapshot()  # the held copy stays until its days are over
    assert w.m.restore_held(batch.name, ["a.jpg"])  # a file is there now: never written over
    wait_until(qapp, lambda: w.seen.count("heldRestored") >= 2)
    w.quiet(qapp)
    assert w.seen.of("heldRestored")[-1][1].clashes == ["a.jpg"]
    assert w.m.empty_held()
    wait_until(qapp, lambda: w.seen.count("heldEmptied") >= 1)
    w.quiet(qapp)
    assert w.seen.of("heldEmptied")[-1] == (S.HELD_STORAGE, 1, 4) and w.m.storage().held == S.HeldStats(0, 0)
    assert w.m.load_held()
    wait_until(qapp, lambda: w.seen.count("heldLoaded") >= 2)
    assert w.seen.of("heldLoaded")[-1] == (S.HELD_STORAGE, [], "")
    assert files_of(w.lib) == {"a.jpg": b"aaaa", "keep.jpg": b"k"}  # this computer's own files are untouched


def test_restores_asked_for_while_busy_all_run_in_order(qapp, world):
    """Restore A runs, B and C wait: none of them replaces another (#48)."""
    import threading

    w = world()
    names = ["a.jpg", "b.jpg", "c.jpg"]
    w.start_empty(qapp, {name: name.encode() for name in names + ["keep.jpg"]})
    w.m.set_delete_limit(100)
    for name in names:
        (w.lib / name).unlink()
    w.sync(qapp)
    assert w.m.load_held()
    wait_until(qapp, lambda: w.seen.count("heldLoaded") >= 1)
    w.quiet(qapp)
    batch = w.seen.of("heldLoaded")[-1][1][0]
    release = threading.Event()
    assert w.m._start_task("block", lambda: (release.wait(5), (True, "", None))[1])  # something else holds the worker
    for name in names:
        assert w.m.restore_held(batch.name, [name])
    release.set()
    wait_until(qapp, lambda: w.seen.count("heldRestored") >= 3)
    w.quiet(qapp)
    assert [restored.restored for _key, restored in w.seen.of("heldRestored")] == [["a.jpg"], ["b.jpg"], ["c.jpg"]]
    assert files_of(w.lib) == {name: name.encode() for name in names + ["keep.jpg"]}


def test_a_holding_folder_that_cannot_be_read_says_so(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    w.fail = Offline("raw")
    assert w.m.load_held()
    wait_until(qapp, lambda: w.seen.count("heldLoaded") >= 1)
    assert w.seen.of("heldLoaded")[-1] == (S.HELD_STORAGE, [], "The storage can't be reached")
    w.quiet(qapp)
    assert w.m.empty_held()
    wait_until(qapp, lambda: w.seen.count("taskFinished") >= 1)
    assert w.seen.of("taskFinished")[-1] == ("empty", False, "The storage can't be reached")


def test_check_storage_reports_in_plain_words(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a", "b.jpg": b"bb"})
    assert w.m.check_storage()
    wait_until(qapp, lambda: w.seen.count("checkFinished") >= 1)
    result = w.seen.of("checkFinished")[-1][0]
    assert result.ok and [(line.level, line.text) for line in result.lines] == [("ok", "2 files are where they should be")]
    w.quiet(qapp)
    w.storage.delete("a.jpg")  # a file that went missing on the storage, and this computer still has it
    assert w.m.check_storage()
    wait_until(qapp, lambda: w.seen.count("checkFinished") >= 2)
    lines = w.seen.of("checkFinished")[-1][0].lines
    assert [(line.level, line.text) for line in lines] == [
        ("ok", "1 file is where they should be"),
        ("ok", "1 file was missing on the storage and was sent again from this computer"),
    ]
    assert lines[1].paths == ("a.jpg",)
    w.quiet(qapp)
    w.fail = Offline("x")
    assert w.m.check_storage()
    wait_until(qapp, lambda: w.seen.count("checkFinished") >= 3)
    last = w.seen.of("checkFinished")[-1][0]
    assert not last.ok and last.error == "The storage can't be reached"


# ---------------------------------------------------------------------------------------------
# Settings, login, secrets, shutdown
# ---------------------------------------------------------------------------------------------
def test_gently_is_saved_and_followed_by_a_running_sync(qapp, world, monkeypatch):
    engines = []
    make = sc.make_engine
    monkeypatch.setattr(sc, "make_engine", lambda *a, **kw: engines.append(make(*a, **kw)) or engines[-1])
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    engine = engines[-1]
    assert engine.preview_limit() == engine.preview_workers
    w.m.set_gentle_previews(True)  # while the engine works on its own copy of the settings
    assert sc.StorageConfig.load().gentle_previews and w.m.config.gentle_previews
    assert engine.preview_limit() == 1
    w.m.set_gentle_previews(False)
    assert engine.preview_limit() == engine.preview_workers
    assert w.m.most_preview_renders() == sc.most_preview_renders()


def test_settings_are_saved_and_used_by_the_next_sync(qapp, world):
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    w.m.set_hold_days(45)
    w.m.set_delete_limit(7)
    w.m.set_device_name("Desk")
    back = sc.StorageConfig.load()
    assert (back.hold_days, back.delete_limit, back.device_name) == (45, 7, "Desk")
    assert w.m.storage().hold_days == 45 and w.m.devices()[0].name == "Desk"
    w.sync(qapp)
    assert [d.name for d in eng.devices(w.storage)] == ["Desk"]


def test_change_login_tests_before_it_stores(qapp, world):
    w = world(autostart=False)
    w.start_empty(qapp, {"a.jpg": b"a"})
    new = draft(access_key="new-" + ACCESS, secret_key="new-" + SECRET)
    w.fail = WrongLogin("raw")
    assert w.m.change_login(new)
    wait_until(qapp, lambda: w.seen.count("taskFinished") >= 1)
    assert w.seen.of("taskFinished")[-1] == ("login", False, "The storage did not accept the login")
    assert secrets.get_secret(sc.SECRET_S3_ACCESS) == ACCESS  # the old one is kept
    w.quiet(qapp)
    w.fail = None
    w.m._status = replace(w.m._status, problem=S.P_LOGIN)
    assert w.m.change_login(new)
    wait_until(qapp, lambda: w.seen.count("taskFinished") >= 2)
    assert w.seen.of("taskFinished")[-1] == ("login", True, "The new login works.")
    assert secrets.get_secret(sc.SECRET_S3_ACCESS) == "new-" + ACCESS and secrets.get_secret(sc.SECRET_S3_SECRET) == "new-" + SECRET
    wait_until(qapp, lambda: w.seen.count("syncFinished") >= 2)  # a sync follows by itself
    w.quiet(qapp)
    assert w.m.status().problem == ""


def test_no_login_is_in_anything_the_manager_says(qapp, world, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    storage = MemoryStorage()
    w = world(storage=storage)
    secret_draft = draft(dav_password=DAV, password=PASSWORD)
    assert w.m.test_connection(secret_draft)
    wait_until(qapp, lambda: w.seen.count("testFinished") >= 1)
    w.quiet(qapp)
    w.fail = WrongLogin("The server said no to " + ACCESS)
    assert w.m.test_connection(secret_draft)
    wait_until(qapp, lambda: w.seen.count("testFinished") >= 2)
    w.quiet(qapp)
    w.fail = None
    w.turn_on(qapp, {"a.jpg": b"a"}, draft=secret_draft)
    w.synced(qapp)
    w.fail = RuntimeError(f"unexpected {SECRET}")
    w.sync(qapp)
    w.fail = None
    w.sync(qapp)
    everything = repr(w.seen.log) + repr(w.m.status()) + repr(w.m.storage()) + repr(w.m.library()) + repr(w.m.devices())
    everything += repr(w.m.last_outcome()) + repr(secret_draft) + caplog.text + repr(w.config)
    for marker in (ACCESS, SECRET, DAV, PASSWORD):
        assert marker not in everything
        assert marker.encode() not in w.config.file_path.read_bytes()


def test_shutdown_stops_the_threads_and_the_timers(qapp, world):
    w = world(autostart=True)
    w.start_empty(qapp, {"a.jpg": b"a"})
    for n in range(5):
        put(w.lib, f"more/{n}.jpg", b"x" * (n + 1))
    w.storage.faults.on_call = lambda _n, method, _p: time.sleep(0.02) if method == "write" else None
    assert w.m.sync_now()
    wait_until(qapp, lambda: w.m.run() is not None)
    thread = w.m._run_thread
    w.m.shutdown()
    assert thread is not None and not thread.is_alive() and not w.m._t_every.isActive() and not w.m._t_first.isActive()
    count = len(w.seen.log)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.005)
    assert len(w.seen.log) == count  # nothing is reported after the app closed
    assert not w.m.sync_now() and not w.m.test_connection(draft())


def test_the_screens_can_set_what_they_show(qapp, world):
    """The accessors return what the manager holds, so a screenshot can set it directly."""
    w = world()
    w.m._status = S.Status(state=S.SYNCING, waiting=3)
    w.m._run = S.Run(done=2, files=5)
    w.m._storage = S.StorageInfo(kind="s3", label="S3")
    w.m._devices = [S.DeviceRow("d", "Laptop", None)]
    w.m._questions = [S.QuestionView("id", S.Q_FILE, "t")]
    w.m._join = S.JoinSummary(same=1)
    w.m._outcome = S.Outcome(text="x")
    assert (w.m.status().waiting, w.m.run().files, w.m.storage().label, w.m.devices()[0].name) == (3, 5, "S3", "Laptop")
    assert w.m.questions()[0].id == "id" and w.m.join_summary().same == 1 and w.m.last_outcome().text == "x"


# ---------------------------------------------------------------------------------------------
# Found in review
# ---------------------------------------------------------------------------------------------
def test_join_again_that_does_not_finish_still_waits_for_start(qapp, world):
    """"Join again" that fails half way must not let an automatic sync carry the join out unseen."""
    w = world(autostart=True, first_ms=10**8, after_change_ms=15, every_ms=10**8)
    w.start_empty(qapp, {"a.jpg": b"a"})
    synced = w.seen.count("syncFinished")
    w.fail = Offline("down")
    assert w.m.rejoin()
    w.quiet(qapp)
    st = w.m.status()
    assert st.compare_needed and not st.join_waits and st.problem == S.P_OFFLINE
    assert w.config.join_waits and sc.StorageConfig.load().join_waits  # also after the app is closed
    assert not w.m.start_join()
    w.fail = None
    put(w.lib, "b.jpg", b"b")
    w.m.note_change()
    end = time.monotonic() + 0.2
    wait_until(qapp, lambda: time.monotonic() > end)
    w.quiet(qapp)
    assert w.seen.count("syncFinished") == synced and "b.jpg" not in library_on(w.storage)
    assert w.m.sync_now()  # "Compare again"
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    assert w.m.status().join_waits and "b.jpg" not in library_on(w.storage)
    assert w.m.start_join()
    w.synced(qapp, synced + 1)
    assert "b.jpg" in library_on(w.storage)


def test_this_computers_holding_folder_is_cleared_once_a_day_and_never_during_the_other_sync(qapp, world):
    busy = [True]
    w = world(local_busy=lambda: busy[0], local_hold_days=lambda: 30)
    w.start_empty(qapp, {"a.jpg": b"a"})
    old = w.lib / ".fotothiki-held" / "2026-01-01_000000" / "gone.jpg"
    fresh = w.lib / ".fotothiki-held" / NOW.strftime("%Y-%m-%d_%H%M%S") / "kept.jpg"
    for path in (old, fresh):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"held")
    w.sync(qapp)
    assert old.exists()  # the computer-to-computer Sync was at work
    busy[0] = False
    w.sync(qapp)
    assert not old.exists() and fresh.exists() and (w.lib / "a.jpg").exists()
    old.parent.mkdir(parents=True)
    old.write_bytes(b"held")
    w.sync(qapp)
    assert old.exists()  # once a day


def test_the_sftp_code_is_not_loaded_until_it_is_used():
    import subprocess
    import sys

    code = "import sys, fotothiki.storagesync; print(sorted(m for m in sys.modules if m.split('.')[0] in ('paramiko', 'nacl', 'bcrypt')))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=_env_with_src())
    assert out.stdout.strip() == "[]"


def _env_with_src():
    import os
    from pathlib import Path

    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent / "src")
    env["QT_QPA_PLATFORM"] = "offscreen"
    return env


# ---------------------------------------------------------------------------------------------
# What this computer keeps
# ---------------------------------------------------------------------------------------------
def test_folders_this_computer_stops_keeping_leave_it_only_after_they_are_on_the_storage(qapp, world):
    w = world()
    w.start_empty(qapp, {"2024/a.jpg": b"a", "2024/b.jpg": b"bb", "2025/c.jpg": b"c"})
    assert w.m.load_keep()
    wait_until(qapp, lambda: w.seen.count("keepLoaded") >= 1)
    info = w.seen.of("keepLoaded")[-1][0]
    assert [(f.path, f.files, f.size, f.kept) for f in info.folders] == [("2024", 2, 3, True), ("2025", 1, 1, True)]
    assert info.allowed and info.total_files == 3 and info.total_size == 4 and info.free_space > 0
    put(w.lib, "2024/new.jpg", b"only here so far")
    before = dict(library_on(w.storage))
    assert w.m.set_kept(["2024"])
    wait_until(qapp, lambda: w.seen.count("freedFinished") >= 1)
    w.quiet(qapp)
    freed = w.seen.of("freedFinished")[-1][0]
    assert freed.files == 3 and freed.kept == () and not (w.lib / "2024").exists() and (w.lib / "2025/c.jpg").exists()
    assert library_on(w.storage) == {**before, "2024/new.jpg": b"only here so far"}  # it went up first
    assert w.m.status().waiting == 0 and not w.m.status().problem and sc.StorageConfig.load().skip_folders == ["2024"]
    w.sync(qapp)
    assert library_on(w.storage) == {**before, "2024/new.jpg": b"only here so far"} and w.m.status().waiting == 0
    assert w.m.set_kept([])  # keep everything again: it comes back
    w.synced(qapp, w.seen.count("syncFinished") + 1)
    assert (w.lib / "2024/new.jpg").read_bytes() == b"only here so far" and (w.lib / "2024/b.jpg").read_bytes() == b"bb"


def test_a_computer_that_uses_the_other_sync_for_this_library_keeps_all_of_it(qapp, world, tmp_path):
    w = world(sync_library=lambda: tmp_path / "photos")
    w.start_empty(qapp, {"2024/a.jpg": b"a"})
    assert "Sync between computers" in w.m.keep_blocked()
    assert not w.m.set_kept(["2024"]) and w.config.skip_folders == [] and (w.lib / "2024/a.jpg").exists()
    assert w.m.set_kept([])  # keeping everything is always allowed
    w.quiet(qapp)


def test_the_other_sync_on_a_folder_inside_or_around_the_library_also_keeps_it_whole(qapp, world, tmp_path):
    """Nested folders count as the same library, and the drive's library counts too (#43)."""
    roots = [None, None]
    w = world(sync_roots=lambda: list(roots))
    w.start_empty(qapp, {"2024/a.jpg": b"a"})
    assert w.m.keep_blocked() == ""
    for other in (tmp_path, w.lib / "2024", w.lib):
        roots[1] = other  # the computer-to-computer Sync's drive library, say
        assert "Sync between computers" in w.m.keep_blocked()
        assert not w.m.set_kept(["2024"]) and not w.m.set_previews_only(True)
    roots[1] = tmp_path / "elsewhere"
    assert w.m.keep_blocked() == ""
    w.quiet(qapp)


def test_partial_library_counts_previews_only_and_outlives_turn_off(qapp, world):
    """What the computer-to-computer Sync must not run on: previews only with no folder unticked is partial too,
    and turning storage sync off brings nothing back (#43)."""
    w = world()
    w.start_empty(qapp, {"2024/a.jpg": b"a"})
    assert w.m.partial_library() is None
    assert w.m.set_previews_only(True) and w.config.skip_folders == []
    wait_until(qapp, lambda: w.seen.count("freedFinished") >= 1)
    w.quiet(qapp)
    assert w.m.partial_library() == w.lib
    w.m.turn_off()
    assert w.m.partial_library() == w.lib


def test_a_join_says_how_much_room_this_computer_has(qapp, world, tmp_path):
    storage = MemoryStorage()
    make_laptop(tmp_path, storage, {"2024/theirs.jpg": b"laptop", "2025/more.jpg": b"more"})
    w = world(storage=storage)
    w.turn_on(qapp)
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 1)
    w.quiet(qapp)
    summary = w.m.join_summary()
    assert summary.download == 2 and summary.free_space > 0 and summary.fits
    assert not S.JoinSummary(download_size=10, free_space=9).fits and S.JoinSummary(download_size=10).fits
    assert w.m.set_kept(["2024"])  # choosing folders while the join waits compares again
    wait_until(qapp, lambda: w.seen.count("joinReady") >= 2)
    w.quiet(qapp)
    assert w.m.join_summary().download == 1 and not (w.lib / "2025").exists()
    assert w.m.start_join()
    w.synced(qapp)
    assert (w.lib / "2025/more.jpg").exists() and not (w.lib / "2024").exists()


@pytest.mark.parametrize("change", ["same", "library", "storage"])
def test_phone_previews_survive_turn_off_but_belong_to_one_library(qapp, world, monkeypatch, change):
    w = world()
    w.config.keep_previews = w.config.previews_only = True
    monkeypatch.setattr(sc, "_make_preview", lambda path: b"preview:" + path.read_bytes())
    laptop = Device(w.tmp, "Laptop", w.storage, make_preview=sc._make_preview).join()
    rel = "Trip/photo.jpg"
    laptop.write(rel, b"first", when=OLD)
    settings = "Trip/.fotothiki/photo.jpg.json"
    laptop.write(settings, b'{"edits": {"exposure": 1.0}}', when=OLD)
    laptop.sync()
    w.turn_on(qapp)
    assert w.m.start_join()
    w.synced(qapp)
    laptop.sync()
    w.sync(qapp)
    shown = w.m.previews()
    assert list(shown) == [rel]
    preview = next(sc.previews_dir().glob("*/*.png"))
    assert preview.read_bytes() == b"preview:first"
    w.m.turn_off()
    w.close()

    # Start again with the saved settings and no login. Reading the index never opens the storage.
    restarted = world(storage=w.storage)
    assert not restarted.config.enabled
    assert restarted.m.previews() == shown and restarted.opened["storage"] == 0
    assert not restarted.m.fetch_original(rel, restarted.lib / rel)
    assert not (restarted.lib / rel).exists()
    put(restarted.lib, "Local/keep.jpg", b"mine")
    if change == "library":
        restarted.storage = MemoryStorage()
        Device(w.tmp, "Other", restarted.storage).join()
    if change == "same":
        laptop.write(rel, b"replacement", when=OLD + 10)
        laptop.sync()
    # A different bucket could contain a copy with the very same library id.
    restarted.turn_on(qapp, draft=draft(bucket="copy" if change == "storage" else "photos"))
    assert restarted.m.status().join_waits
    if change == "same":
        assert restarted.m.previews() == shown and preview.exists()
        assert restarted.m.start_join()
        restarted.synced(qapp)
        assert list(restarted.m.previews()) == [rel] and restarted.m.previews() != shown
    else:
        assert restarted.m.previews() == {}
        assert not (sc.previews_dir() / eng.PREVIEW_INDEX).exists()
    assert not preview.exists()
    assert (restarted.lib / "Local/keep.jpg").read_bytes() == b"mine"
    held_settings = list((restarted.lib / ".fotothiki-held").rglob("photo.jpg.json"))
    if change == "library":
        # Its photo was the other library's: sent on, its edits would land on a photo there with the same path.
        assert not (restarted.lib / settings).exists() and len(held_settings) == 1
        assert held_settings[0].read_bytes() == b'{"edits": {"exposure": 1.0}}'
    else:  # the same library (on this or on a copied storage): its edits stay
        assert (restarted.lib / settings).exists() and held_settings == []


def test_leaving_previews_only_goes_by_the_new_folder_choice_from_the_first_sync(qapp, world):
    """Previews only off and "do not keep Away" arrive together: Away never comes down, not even for one sync (#46)."""
    w = world()
    w.start_empty(qapp, {"Keep/a.jpg": b"aaa", "Away/b.jpg": b"bbb"})
    assert w.m.set_previews_only(True)
    wait_until(qapp, lambda: w.seen.count("freedFinished") >= 1)
    w.quiet(qapp)
    assert not (w.lib / "Keep/a.jpg").exists() and not (w.lib / "Away/b.jpg").exists()
    count = w.seen.count("syncFinished")
    assert w.m.set_previews_only(False, skip_folders=["Away"])
    assert w.config.skip_folders == ["Away"] and not w.config.previews_only
    w.synced(qapp, count + 1)
    w.quiet(qapp)
    assert (w.lib / "Keep/a.jpg").read_bytes() == b"aaa" and not (w.lib / "Away/b.jpg").exists()
    brought = [p for (outcome,) in w.seen.of("syncFinished") for p in outcome.changed_here]
    assert "Away/b.jpg" not in brought and w.m.library().keeps == "chosen"


def test_a_freed_photo_shows_from_its_preview_right_after_freeing(qapp, world, monkeypatch):
    """The preview index is written after the photos left, not only before: a freed photo never vanishes from the
    library until the next sync (#45)."""
    monkeypatch.setattr(sc, "_make_preview", lambda path: b"preview:" + path.read_bytes())
    w = world()
    w.start_empty(qapp, {"Trip/a.jpg": b"aaa", "Home/b.jpg": b"bbb"})
    assert w.m.set_kept(["Trip"])
    wait_until(qapp, lambda: w.seen.count("freedFinished") >= 1)
    w.quiet(qapp)
    assert w.seen.of("freedFinished")[-1][0].files == 1 and not (w.lib / "Trip/a.jpg").exists()
    assert list(w.m.previews()) == ["Trip/a.jpg"]


def test_a_free_that_could_not_start_waits_for_the_next_sync(qapp, world):
    """Offline when the folders were unticked: the request is kept and carried out by the next sync (#45)."""
    w = world()
    w.start_empty(qapp, {"Trip/a.jpg": b"aaa", "Home/b.jpg": b"bbb"})
    w.fail = Offline("raw")
    count = w.seen.count("syncFinished")
    assert w.m.set_kept(["Trip"])
    w.synced(qapp, count + 1)
    assert not w.seen.of("syncFinished")[-1][0].ok and (w.lib / "Trip/a.jpg").exists()
    w.fail = None
    w.sync(qapp)
    w.quiet(qapp)
    assert not (w.lib / "Trip/a.jpg").exists() and (w.lib / "Home/b.jpg").exists()
    assert w.seen.of("freedFinished")[-1][0].files == 1


def test_previews_only_also_frees_the_photos_directly_in_the_library_folder(qapp, world):
    w = world()
    w.start_empty(qapp, {"loose.jpg": b"loose", "Trip/a.jpg": b"aaa"})
    assert w.m.set_previews_only(True)
    wait_until(qapp, lambda: w.seen.count("freedFinished") >= 1)
    w.quiet(qapp)
    assert w.seen.of("freedFinished")[-1][0].files == 2
    assert not (w.lib / "loose.jpg").exists() and not (w.lib / "Trip/a.jpg").exists()
    assert library_on(w.storage) == {"loose.jpg": b"loose", "Trip/a.jpg": b"aaa"}


def test_the_holding_folder_is_not_cleared_while_another_sync_of_this_device_holds_it(qapp, world):
    """Another sync of this device (the app opened twice) is filling ``incoming-storage``: this one neither seals
    nor clears anything before it has the device's sync lock (#44)."""
    w = world()
    w.start_empty(qapp, {"a.jpg": b"a"})
    incoming = held_core.incoming_dir(w.lib, held_core.INCOMING_STORAGE)
    incoming.mkdir(parents=True, exist_ok=True)
    (incoming / "b.jpg").write_bytes(b"put aside by the other sync")
    w.m._expired_on = None
    other = State(w.tmp / "mgr" / "state.sqlite")
    try:
        with other.alone():
            assert w.m.sync_now()
            w.quiet(qapp)
            assert (incoming / "b.jpg").read_bytes() == b"put aside by the other sync"
            assert held_core.batches(w.lib) == []
    finally:
        other.close()
    w.sync(qapp)  # alone again: its own sync seals what is there and clears what was held long enough
    assert not (incoming / "b.jpg").exists() and len(held_core.batches(w.lib)) == 1


def test_the_computer_to_computer_sync_leaves_the_storage_syncs_incoming_folder_alone(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    incoming = held_core.incoming_dir(root, held_core.INCOMING_STORAGE)
    incoming.mkdir(parents=True)
    (incoming / "b.jpg").write_bytes(b"b")
    held_core.expire(root, 30, NOW, storage_incoming=False)
    assert (incoming / "b.jpg").exists() and held_core.batches(root) == []
    held_core.expire(root, 30, NOW)
    assert not (incoming / "b.jpg").exists() and len(held_core.batches(root)) == 1

def test_answer_to_an_old_dialog_does_not_resolve_a_new_question(qapp, pair):
    w, laptop = pair
    laptop.sidecar("a.jpg", edits={"exposure": 2.0})
    laptop.sync()
    sidecar(w.lib, "a.jpg", when=OLD + 100, edits={"exposure": -1.0})
    w.sync(qapp)
    old, = w.m.questions()
    laptop.sidecar("a.jpg", edits={"exposure": 3.0})
    laptop.sync()
    w.sync(qapp)
    new, = w.m.questions()
    assert new.id != old.id
    w.m.answer(old.id, "mine")
    assert w.m.questions() == [new] and not w.m._pending


def test_a_pending_free_survives_quit_and_is_consumed_once(qapp, world):
    w = world()
    w.start_empty(qapp, {"Trip/a.jpg": b"aaa", "Home/b.jpg": b"bbb"})
    w.fail = Offline("raw")
    assert w.m.set_kept(["Trip"])
    w.synced(qapp, 2)
    w.close()
    assert sc.StorageConfig.load().pending_free == ["Trip"]
    restarted = world(storage=w.storage)
    assert restarted.sync(qapp).ok
    assert not (w.lib / "Trip/a.jpg").exists()
    assert (w.lib / "Home/b.jpg").exists()
    assert [str(w.lib / "Trip/a.jpg")] in [paths for (paths,) in restarted.seen.of("pathsChanged")]
    assert sc.StorageConfig.load().pending_free == []


def test_disabled_desktop_start_does_not_import_connectors_or_engine(tmp_path):
    import subprocess
    import sys

    env = dict(os.environ, PYTHONPATH=os.path.abspath("src"), FOTOTHIKI_CONFIG_DIR=str(tmp_path))
    subprocess.run([sys.executable, "-c", """
import sys
from PySide6.QtWidgets import QApplication
from fotothiki.ui.main_window import StorageSync
from fotothiki.drives import VolumeMonitor
app = QApplication([])
manager = StorageSync(VolumeMonitor(lambda: [], watch=False))
assert not manager.config.enabled
manager.previews()
manager.shutdown()
for name in ("fotothiki.core.storage", "fotothiki.core.storagesync"):
    assert name not in sys.modules, name
"""], env=env, check=True)
