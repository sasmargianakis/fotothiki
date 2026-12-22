import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from backup_support import KeyFlow, fake_host_keys, known_hosts_text
from conftest import wait_until
from fake_exe import fake_program

from fotothiki import backup as backup_mod
from fotothiki.backup import BackupManager, ProbeResult, Run, group_runs
from fotothiki.core import restic as restic_mod
from fotothiki.core import secrets
from fotothiki.core.backup_config import EXCLUDED, INCLUDED, INHERITED, BackupConfig
from fotothiki.core.restic import ResticError, Snapshot
from fotothiki.core.sshsetup import KeyNotAccepted, SshError
from fotothiki.core.volumes import Volume
from fotothiki.drives import VolumeMonitor

live = pytest.mark.skipif(restic_mod.find_restic() is None, reason="restic is not installed")


class Drives:
    def __init__(self, *vols):
        self.vols = list(vols)
        self.monitor = VolumeMonitor(lambda: list(self.vols), watch=False)

    def set(self, *vols):
        self.vols = list(vols)
        self.monitor.refresh(sync=True)


@pytest.fixture
def managers():
    """Managers made by a test; all are shut down afterwards so no worker thread outlives it."""
    made: list[BackupManager] = []
    yield made
    for m in made:
        m.shutdown()


@pytest.fixture
def make_manager(qapp, tmp_path, managers):
    def make(drives: Drives | None = None, protected=None) -> BackupManager:
        drives = drives or Drives()
        m = BackupManager(drives.monitor, BackupConfig.load(tmp_path / "backup.json"), protected=protected)
        managers.append(m)
        return m

    return make


@pytest.fixture
def repo(tmp_path, monkeypatch):
    path = tmp_path / "repo"
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(path))
    return path


@pytest.fixture(scope="module")
def template_repo(tmp_path_factory):
    """One initialised repository (password "hunter2"), copied per test: restic's key derivation is slow."""
    path = tmp_path_factory.mktemp("template") / "repo"
    if restic_mod.find_restic() is not None:
        restic_mod.Restic(restic_mod.Repo(str(path), "hunter2")).init()
    return path


@pytest.fixture
def ready_repo(template_repo, tmp_path, monkeypatch):
    """The copy of the template as this test's repository, and its password already in the keychain file."""
    path = tmp_path / "repo"
    shutil.copytree(template_repo, path)
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(path))
    secrets.set_secret("repository-password", "hunter2")
    return path


def connected(m: BackupManager) -> BackupManager:
    m.config.host, m.config.user = "box.example", "u1"
    assert m.connected
    return m


def collect(signal) -> list:
    seen: list = []
    signal.connect(lambda *a: seen.append(a[0] if len(a) == 1 else a))
    return seen


def make_photos(root: Path, **files: bytes) -> Path:
    for rel, data in {"a.jpg": b"A" * 2000, "b/b.jpg": b"B" * 3000, "b/skip/s.jpg": b"S" * 1000, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def connect(qapp, m: BackupManager, password="hunter2", create=True):
    probes = collect(m.probeFinished)
    m.probe("box.example", "u1")
    wait_until(qapp, lambda: probes)
    opened = collect(m.taskFinished)
    m.open_repository(password, create)
    wait_until(qapp, lambda: any(o[0] == "open" for o in opened))
    wait_until(qapp, lambda: not m.busy)
    return probes[0], [o for o in opened if o[0] == "open"][0]


def finish_run(qapp, m: BackupManager, timeout=60):
    results = collect(m.runFinished)
    wait_until(qapp, lambda: results, timeout)
    return results[0]


# ---------------------------------------------------------------------------
# No restic needed
# ---------------------------------------------------------------------------
def snap(sid, run, when, path="/p/a", host="mac"):
    tags = ("fotothiki", f"run-{run}") if run else ("fotothiki",)
    return Snapshot(sid, sid[:4], datetime(2026, 12, 2, 10, when, tzinfo=timezone.utc), host, Path(path), tags,
                    run, 1, 1)  # fmt: skip


def test_group_runs_by_run_id_newest_first():
    runs = group_runs([
        snap("aaaa1", "r1", 1, "/p/b"), snap("bbbb2", "r1", 2, "/p/a"),
        snap("cccc3", "r2", 30, "/p/a"), snap("dddd4", "", 15, "/p/old"), snap("eeee5", "", 16, "/p/old2"),
    ])  # fmt: skip
    assert [r.run_id for r in runs] == ["r2", "eeee5", "dddd4", "r1"]
    r1 = runs[-1]
    assert isinstance(r1, Run) and r1.host == "mac"
    assert [s.path for s in r1.snapshots] == [Path("/p/a"), Path("/p/b")]
    assert r1.time.minute == 2  # the run's time is its latest snapshot
    assert len(runs[1].snapshots) == 1  # a snapshot without a run id is a run by itself


def test_human_size():
    assert backup_mod.human_size(512) == "512 B"
    assert backup_mod.human_size(1500) == "1.5 KB"
    assert backup_mod.human_size(2_500_000_000) == "2.5 GB"


def test_marks_persist_across_a_reload(make_manager, tmp_path):
    m = make_manager()
    changes = collect(m.changed)
    photos = tmp_path / "photos"
    (photos / "x").mkdir(parents=True)
    m.include(photos)
    m.exclude(photos / "x")
    assert m.status(photos) == INCLUDED and m.status(photos / "x") == EXCLUDED
    assert len(changes) == 2
    m.exclude(tmp_path / "elsewhere")  # nothing to exclude from: no change, no signal
    assert len(changes) == 2

    again = make_manager()
    assert again.status(photos) == INCLUDED and again.status(photos / "x") == EXCLUDED
    assert again.status(photos / "y") == INHERITED
    again.clear(photos)
    assert make_manager().status(photos) == "none"


def test_folders_availability_follows_the_drive(make_manager, tmp_path):
    mount = tmp_path / "drive"
    (mount / "Archive").mkdir(parents=True)
    drives = Drives(Volume(mount, "PHOTOS", "U1", True))
    m = make_manager(drives)
    local = tmp_path / "local"
    local.mkdir()
    m.include(mount / "Archive")
    m.include(local)
    by_name = {e.ref.display: e for e in m.folders()}
    assert by_name["PHOTOS / Archive"].available and by_name["PHOTOS / Archive"].path == mount / "Archive"
    changes = collect(m.changed)
    drives.set()
    assert len(changes) == 1  # the manager passes on drives.changed
    entry = {e.ref.display: e for e in m.folders()}["PHOTOS / Archive"]
    assert not entry.available and entry.path is None
    assert entry.excluded_count == 0


def test_restic_problem_messages(make_manager, tmp_path, monkeypatch):
    m = make_manager()
    monkeypatch.setattr(restic_mod, "find_restic", lambda: None)
    m.recheck_tool()
    assert m.restic_problem() == "restic is not installed."
    fake = fake_program(tmp_path / "restic", sh="#!/bin/sh\necho 'restic 0.14.0 compiled'\n",
                        py="print('restic 0.14.0 compiled')\n")
    monkeypatch.setattr(restic_mod, "find_restic", lambda: fake)
    changes = collect(m.changed)
    m.recheck_tool()
    assert m.restic_problem() == "restic 0.14 is too old; 0.17 or newer is needed."
    assert changes


def test_nothing_runs_at_construction(make_manager, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not run at construction")

    monkeypatch.setattr(restic_mod, "find_restic", boom)
    monkeypatch.setattr(restic_mod, "restic_version", boom)
    monkeypatch.setattr(backup_mod.secrets, "get_secret", boom)
    m = make_manager()
    assert m.state == "idle" and not m.busy and m.runs() == [] and m.stored_size is None


def test_probe_installs_the_key_with_the_storage_password(qapp, make_manager, tmp_path, monkeypatch):
    calls = []
    outcome = {"key_ok": False}

    def test_connection(target):
        calls.append("test")
        if not outcome["key_ok"]:
            raise KeyNotAccepted("The server did not accept this computer's key. Install the key again.")

    def install_key(target, password):
        calls.append(("install", password))
        outcome["key_ok"] = True

    ssh = backup_mod.sshsetup
    monkeypatch.setattr(ssh, "ensure_key", lambda path: "ssh-ed25519 AAAA")
    fake_host_keys(monkeypatch, scan="fingerprint", saved={("u1.storage.example.com", 22): "fingerprint"})
    monkeypatch.setattr(ssh, "test_connection", test_connection)
    monkeypatch.setattr(ssh, "install_key", install_key)

    class FakeRestic:
        def __init__(self, repo):
            calls.append(("restic", repo.location, repo.password == backup_mod._PROBE_PASSWORD))

        def exists(self):
            return False

    monkeypatch.setattr(backup_mod, "Restic", FakeRestic)
    m = make_manager()
    results = collect(m.probeFinished)

    m.probe("u1.storage.example.com", "u1")  # no storage password, key not installed yet
    wait_until(qapp, lambda: results)
    first = results.pop()
    assert not first.ok and "password is needed once" in first.message and first.fingerprint
    assert not any(isinstance(c, tuple) and c[0] == "install" for c in calls)

    m.probe("u1.storage.example.com", "u1", 22, "s3cret")
    wait_until(qapp, lambda: results)
    second = results.pop()
    assert second == ProbeResult(True, "No backup repository there yet.", "SHA256:fingerprint", "missing")
    assert ("install", "s3cret") in calls
    assert ("restic", "sftp://u1@u1.storage.example.com:22/fotothiki-backup", True) in calls
    # the storage password is nowhere on disk and nothing was saved before open_repository
    for path in [tmp_path / "config", tmp_path / "secrets.json"]:
        files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
        assert all(b"s3cret" not in f.read_bytes() for f in files)
    assert m.config.host == "" and not m.connected


HOST = "u1.storage.example.com"


def _probe(qapp, m, *args, **kw):
    results = collect(m.probeFinished)
    m.probe(HOST, "u1", 22, *args, **kw)
    wait_until(qapp, lambda: results)
    return results.pop()


def test_first_use_asks_before_anything_is_sent(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch)
    m = make_manager()
    first = _probe(qapp, m, "s3cret")
    assert not first.ok and first.key is not None and first.key.state == "new"
    assert (first.key.host, first.key.port, first.key.found.fingerprint) == (HOST, 22, "SHA256:KEY1")
    assert flow.sent() == []  # neither a login nor the password went out
    assert known_hosts_text(HOST) == ""
    again = _probe(qapp, m, "s3cret")  # cancelled before: asks again
    assert again.key is not None and known_hosts_text(HOST) == "" and flow.sent() == []


def test_confirming_trusts_the_shown_key_then_uses_the_password(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch)
    m = make_manager()
    shown = _probe(qapp, m, "s3cret").key.found
    flow.hostkey["scan"] = "EVIL"  # a rescan would now give another key: the confirmed one must be used
    results = collect(m.probeFinished)
    m.probe_confirmed(HOST, "u1", 22, "s3cret", shown)
    wait_until(qapp, lambda: results)
    done = results.pop()
    assert done == ProbeResult(True, "No backup repository there yet.", "SHA256:KEY1", "missing")
    assert flow.calls == ["test", ("install", "s3cret"), "test"]
    assert f"{HOST} ssh-ed25519 KEY1" in known_hosts_text(HOST) and "EVIL" not in known_hosts_text(HOST)
    assert flow.hostkey["scans"] == 1


def test_a_trusted_server_is_not_asked_about(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch, saved={(HOST, 22): "KEY1"})
    m = make_manager()
    result = _probe(qapp, m, "s3cret")
    assert result.ok and result.key is None and result.fingerprint == "SHA256:KEY1"
    assert flow.hostkey["scans"] == 0  # known: nothing is fetched, ssh enforces the saved key


def test_a_changed_key_is_reported_and_nothing_is_sent_or_saved(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch, saved={(HOST, 22): "KEY1"}, scan="KEY2")

    def mismatch(target):
        flow.calls.append("test")
        raise backup_mod.HostKeyChanged("The server's identity does not match the one saved earlier.")

    monkeypatch.setattr(backup_mod.sshsetup, "test_connection", mismatch)
    before = known_hosts_text(HOST)
    m = make_manager()
    result = _probe(qapp, m, "s3cret")
    assert not result.ok and result.key.state == "changed"
    assert (result.key.saved, result.key.found.fingerprint) == ("SHA256:KEY1", "SHA256:KEY2")
    assert flow.calls == ["test"] and known_hosts_text(HOST) == before  # no install, nothing saved
    # the user's "continue" cannot replace it either: a confirmed key that differs is reported again
    results = collect(m.probeFinished)
    m.probe_confirmed(HOST, "u1", 22, "s3cret", result.key.found)
    wait_until(qapp, lambda: results)
    assert results.pop().key.state == "changed" and known_hosts_text(HOST) == before


def test_a_changed_key_whose_answer_cannot_be_scanned_shows_the_saved_one_only(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch, saved={(HOST, 22): "KEY1"})
    monkeypatch.setattr(backup_mod.sshsetup, "test_connection",
                        lambda t: (_ for _ in ()).throw(backup_mod.HostKeyChanged("changed")))

    def no_scan(target):
        raise SshError("The server gave no host key.")

    monkeypatch.setattr(backup_mod.sshsetup, "scan_host_key", no_scan)
    result = _probe(qapp, make_manager(), "x")
    assert result.key.state == "changed" and result.key.saved == "SHA256:KEY1" and result.key.found is None
    assert flow.sent() == []


def test_forgetting_the_saved_key_makes_the_next_probe_ask(qapp, make_manager, monkeypatch):
    flow = KeyFlow(monkeypatch, saved={(HOST, 22): "KEY1", ("other.example", 22): "OTHER"}, scan="KEY2")
    m = make_manager()
    m.forget_host_key(HOST, "u1", 22)
    assert HOST not in known_hosts_text(HOST) and "other.example" in known_hosts_text(HOST)
    result = _probe(qapp, m, "s3cret")
    assert result.key.state == "new" and result.key.found.fingerprint == "SHA256:KEY2" and flow.sent() == []


def test_the_local_test_repository_skips_ssh(qapp, make_manager, repo, monkeypatch):
    flow = KeyFlow(monkeypatch)
    result = _probe(qapp, make_manager())
    assert result.key is None and flow.hostkey["scans"] == 0 and flow.sent() == []


def test_a_second_short_task_while_busy_is_ignored(qapp, make_manager, monkeypatch):
    gate = threading.Event()
    started = []

    class SlowRestic:
        def __init__(self, repo):
            started.append(1)

        def exists(self):
            gate.wait(10)
            return False

    monkeypatch.setattr(backup_mod, "Restic", SlowRestic)
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", "/nowhere")
    m = make_manager()
    busy = collect(m.busyChanged)
    results = collect(m.probeFinished)
    m.probe("h", "u")
    assert m.busy
    m.probe("h2", "u2")  # ignored
    gate.set()
    wait_until(qapp, lambda: results)
    qapp.processEvents()
    assert len(started) == 1 and len(results) == 1 and busy == [True, False] and not m.busy


# ---------------------------------------------------------------------------
# Against a local restic repository
# ---------------------------------------------------------------------------
@live
def test_full_cycle(qapp, make_manager, tmp_path, repo):
    photos = make_photos(tmp_path / "photos")
    other = make_photos(tmp_path / "other", **{"c.jpg": b"C" * 500})
    mount = tmp_path / "drive"
    (mount / "Archive").mkdir(parents=True)
    (mount / "Archive" / "old.jpg").write_bytes(b"old")
    drives = Drives(Volume(mount, "PHOTOS", "U1", True))
    m = make_manager(drives)

    m.include(photos)
    m.exclude(photos / "b" / "skip")
    m.include(other)
    m.include(mount / "Archive")
    drives.set()  # the drive is unplugged before the run
    assert not m.can_start()  # not connected yet

    probe, opened = connect(qapp, m)
    assert probe.ok and probe.repository == "missing"
    assert opened[1] is True and m.connected
    assert m.config.host == "box.example" and m.config.user == "u1"
    assert secrets.get_secret("repository-password") == "hunter2"
    assert m.can_start()

    states, progress = collect(m.runStateChanged), collect(m.progressChanged)
    m.start()
    assert m.state == "running" and not m.can_start()
    result = finish_run(qapp, m)
    assert result.kind == "backup" and result.ok and not result.cancelled, result
    local = [e.ref.display for e in m.folders() if e.ref.path in (photos, other)]  # a home-relative name sorts after a drive's
    assert sorted(result.backed_up) == sorted(local) and len(local) == 2
    assert result.skipped == ("PHOTOS / Archive",) and result.added > 0
    assert "not connected" in result.message and "PHOTOS / Archive" in result.message
    assert states == ["running", "idle"] and m.state == "idle" and m.last_result is result
    assert progress and all(p.folder_count == 2 and 0 <= p.percent <= 100 for p in progress)

    by_display = {e.ref.display: e for e in m.folders()}
    done = by_display[next(d for d in by_display if d.endswith("photos"))]
    assert done.stats.snapshot_id and done.stats.files == 2 and done.stats.last_backup and done.excluded_count == 1
    assert by_display["PHOTOS / Archive"].stats.snapshot_id == ""
    assert BackupConfig.load(tmp_path / "backup.json").last_run  # saved

    wait_until(qapp, lambda: len(m.runs()) == 1 and not m.busy)
    run = m.runs()[0]
    assert len(run.snapshots) == 2 and run.run_id and all(s.run_id == run.run_id for s in run.snapshots)
    assert m.stored_size and m.stored_size > 0

    # a second computer-like manager: finds the repository, wrong password rejected, right one accepted
    again = make_manager()
    again.disconnect()
    assert not again.connected and again.config.host == ""
    probes = collect(again.probeFinished)
    again.probe("box.example", "u1")
    wait_until(qapp, lambda: probes)
    assert probes[0].ok and probes[0].repository == "present"
    opened2 = collect(again.taskFinished)
    again.open_repository("wrong", create=False)
    wait_until(qapp, lambda: opened2)
    assert opened2[0] == ("open", False, "That is not the backup's password.")
    assert not again.connected
    wait_until(qapp, lambda: not again.busy)
    opened2.clear()
    again.open_repository("hunter2", create=False)
    wait_until(qapp, lambda: opened2)
    assert opened2[0][:2] == ("open", True) and again.connected
    wait_until(qapp, lambda: len(again.runs()) == 1)

    # verify
    again_done = []
    again.taskFinished.connect(lambda kind, ok, msg: again_done.append((kind, ok)))
    wait_until(qapp, lambda: not again.busy)
    again.verify()
    wait_until(qapp, lambda: ("verify", True) in again_done)

    # restore the "photos" snapshot into a fresh folder: the excluded subfolder is not in the backup
    snapshot = next(s for s in run.snapshots if s.path.name == "photos")
    target = tmp_path / "restored"
    m.restore(snapshot, target)
    assert m.state == "running"
    res = finish_run(qapp, m)
    assert res.kind == "restore" and res.ok, res
    assert {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()} == {"a.jpg", "b/b.jpg"}
    assert (target / "a.jpg").read_bytes() == b"A" * 2000


@live
def test_restore_refuses_to_write_over_photos(qapp, make_manager, tmp_path, ready_repo):
    photos = make_photos(tmp_path / "library" / "photos")
    roots = tmp_path / "mapped"
    roots.mkdir()
    m = make_manager(protected=lambda: [roots])
    m.include(photos)
    connected(m)
    snapshot = snap("f" * 64, "r", 1, str(photos))
    results = collect(m.runFinished)
    for bad in (photos, photos / "new", tmp_path / "library", tmp_path, roots, roots / "x"):
        results.clear()
        m.restore(snapshot, bad)
        assert len(results) == 1 and not results[0].ok and results[0].kind == "restore", bad
        assert "never writes over your photos" in results[0].message
        assert m.state == "idle"  # refused at once, no worker thread
    assert not (photos / "new").exists() and not (roots / "x").exists()


def _blocking_second_backup(monkeypatch):
    """The first Restic.backup is real; the second waits until it is cancelled."""
    real = restic_mod.Restic.backup
    calls = []
    started = threading.Event()

    def backup(self, folder, excludes=(), *, run_id, progress=None, cancel=None):
        calls.append(folder)
        if len(calls) == 1:
            return real(self, folder, excludes, run_id=run_id, progress=progress, cancel=cancel)
        started.set()
        cancel.wait(30)
        raise ResticError("cancelled", "Cancelled.")

    monkeypatch.setattr(restic_mod.Restic, "backup", backup)
    return started


@live
def test_cancel_mid_run_keeps_what_finished(qapp, make_manager, tmp_path, ready_repo, monkeypatch):
    one, two = make_photos(tmp_path / "one"), make_photos(tmp_path / "two")
    m = connected(make_manager())
    m.include(one)
    m.include(two)
    started = _blocking_second_backup(monkeypatch)
    states = collect(m.runStateChanged)
    m.start()
    wait_until(qapp, started.is_set)
    m.cancel()
    assert m.state == "cancelling"
    result = finish_run(qapp, m)
    assert result.cancelled and not result.ok
    assert result.message == ("Backup cancelled. What was uploaded is kept and the next backup continues from there.")
    assert len(result.backed_up) == 1
    assert states == ["running", "cancelling", "idle"]
    stats = [e.stats for e in m.folders()]
    assert sum(1 for s in stats if s.snapshot_id) == 1  # the folder that finished kept its stats
    assert not BackupConfig.load(tmp_path / "backup.json").last_run


@live
def test_shutdown_during_a_run_returns(qapp, make_manager, tmp_path, ready_repo, monkeypatch):
    one, two = make_photos(tmp_path / "one"), make_photos(tmp_path / "two")
    m = connected(make_manager())
    m.include(one)
    m.include(two)
    started = _blocking_second_backup(monkeypatch)
    m.start()
    wait_until(qapp, started.is_set)
    thread = m._run_thread
    t0 = time.monotonic()
    m.shutdown()
    assert time.monotonic() - t0 < 10
    assert thread is not None and not thread.is_alive()
    m.start()  # ignored after shutdown
    assert m.state in ("running", "cancelling")  # nothing started a new run


@live
def test_run_where_every_folder_is_away_fails_cleanly(qapp, make_manager, tmp_path, ready_repo):
    mount = tmp_path / "drive"
    (mount / "Archive").mkdir(parents=True)
    drives = Drives(Volume(mount, "PHOTOS", "U1", True))
    m = connected(make_manager(drives))
    m.include(mount / "Archive")
    plan = [(ref, [], 0) for ref in m.config.included]
    drives.set()  # the drive goes away between the click and the worker looking at it
    result = m._backup_worker(plan, "20261202-100000")
    assert not result.ok and not result.cancelled
    assert result.message == "None of the folders to back up are connected."
    assert result.skipped == ("PHOTOS / Archive",) and result.backed_up == ()


@live
def test_disconnect_forgets_the_connection_but_not_the_marks(qapp, make_manager, tmp_path, ready_repo):
    photos = make_photos(tmp_path / "photos")
    m = connected(make_manager())
    m.include(photos)
    m.disconnect()
    assert not m.connected and secrets.get_secret("repository-password") is None
    assert m.config.host == "" and m.status(photos) == INCLUDED
    assert not m.can_start()


def test_overall_percent_follows_the_amount_of_data():
    from fotothiki.backup import overall_percent

    # a large folder first, a small one still to come: halfway through the large one is nearly half of all
    assert 49 < overall_percent(0, 500, 1000, [10], 50.0) < 50
    # the second folder starts where the first one ended
    assert overall_percent(1000, 0, 10, [], 0.0) > 99
    # a folder that was never backed up counts as an average one
    assert overall_percent(0, 100, 100, [0], 100.0) == 50.0
    # nothing known yet: fall back to restic's own figure spread over the folders
    assert overall_percent(0, 0, 0, [0], 40.0) == 20.0
    assert overall_percent(0, 2000, 1000, [], 100.0) == 100.0
