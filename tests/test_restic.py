import os
import shlex
import shutil
import threading
import time
from datetime import timezone
from pathlib import Path

import pytest

from fotothiki.core import restic
from fotothiki.core.restic import Repo, Restic, ResticError

BINARY = restic.find_restic()
live = pytest.mark.skipif(BINARY is None, reason="restic is not installed")


# ---------------------------------------------------------------------------
# No restic needed
# ---------------------------------------------------------------------------
def test_parse_version():
    assert restic.parse_version("restic 0.20.0 compiled with go1.27.4 on darwin/arm64") == (0, 20, 0)
    assert restic.parse_version("restic 0.17.3") == (0, 17, 3)
    assert restic.parse_version("restic 0.18") == (0, 18, 0)
    assert restic.parse_version("restic 0.19.0-dev (compiled manually)") == (0, 19, 0)
    with pytest.raises(ResticError):
        restic.parse_version("something else")
    assert (0, 16, 5) < restic.MIN_VERSION <= (0, 17, 0)


def _fake_restic(path: Path, version_line: str) -> Path:
    path.write_text(f"#!/bin/sh\necho '{version_line}'\n")
    path.chmod(0o755)
    return path


def test_find_restic_honours_env(tmp_path, monkeypatch):
    fake = _fake_restic(tmp_path / "my-restic", "restic 0.20.0")
    monkeypatch.setenv("FOTOTHIKI_RESTIC", str(fake))
    assert restic.find_restic() == fake
    monkeypatch.setenv("FOTOTHIKI_RESTIC", str(tmp_path / "missing"))
    assert restic.find_restic() != tmp_path / "missing"  # falls through to the other places


def test_find_restic_not_found(tmp_path, monkeypatch):
    monkeypatch.delenv("FOTOTHIKI_RESTIC", raising=False)
    monkeypatch.setattr(restic.shutil, "which", lambda name: None)
    monkeypatch.setattr(restic, "_usable", lambda p: False)
    assert restic.find_restic() is None
    monkeypatch.setattr(restic, "find_restic", lambda: None)
    with pytest.raises(ResticError) as err:
        Restic(Repo(str(tmp_path / "r"), "pw"))
    assert err.value.code == "not_installed"


def test_too_old_version(tmp_path):
    fake = _fake_restic(tmp_path / "old-restic", "restic 0.16.4 compiled")
    with pytest.raises(ResticError) as err:
        Restic(Repo(str(tmp_path / "r"), "pw"), binary=fake)
    assert err.value.code == "too_old"
    assert "0.16.4" in err.value.message


def test_sftp_location():
    assert restic.sftp_location("u1", "u1.storage.example.com", 23, "fotothiki-backup") == (
        "sftp://u1@u1.storage.example.com:23/fotothiki-backup"
    )
    assert restic.sftp_location("u1", "h", 23, "/x/") == "sftp://u1@h:23/x"


def test_sftp_args_round_trip_with_spaces():
    from fotothiki.core.sshsetup import SshTarget, ssh_options

    ssh = Path("/Users/me/Library/Application Support/fotothiki/ssh")
    opts = tuple(ssh_options(SshTarget("h", "u", 23, ssh / "id_ed25519", ssh / "known_hosts")))
    repo = Repo("sftp://u@h:23/x", "pw", ssh_options=opts)
    assert shlex.split(repo.sftp_args()) == list(opts)
    assert any("Application Support" in part for part in shlex.split(repo.sftp_args()))


def test_command_line_has_sftp_args_and_no_password(tmp_path):
    fake = _fake_restic(tmp_path / "r", "restic 0.20.0")
    repo = Repo("sftp://u@h:23/x", "hunter2", ssh_options=("-i", "/a b/key", "-o", "BatchMode=yes"))
    r = Restic(repo, binary=fake)
    argv = r._argv("snapshots")
    assert argv[:3] == [str(fake), "-r", "sftp://u@h:23/x"]
    assert argv[3] == "-o" and "sftp.args=" in argv[4]
    assert shlex.split(argv[4].split("=", 1)[1]) == ["-i", "/a b/key", "-o", "BatchMode=yes"]
    assert "hunter2" not in " ".join(argv)
    env = r._env()
    assert env["RESTIC_PASSWORD"] == "hunter2" and env["RESTIC_PROGRESS_FPS"] == "2"
    assert "hunter2" not in os.environ.values()


def test_parse_time_variants():
    t = restic._parse_time("2026-12-02T10:11:12.123456789+02:00")
    assert t.utcoffset().total_seconds() == 7200 and t.microsecond == 123456
    z = restic._parse_time("2026-12-02T10:11:12.5Z")
    assert z.tzinfo == timezone.utc
    assert restic._parse_time("2026-12-02T10:11:12").tzinfo is not None
    assert restic._parse_time("garbage").year == 1970


def test_exclude_pattern_is_literal():
    assert restic._escape_pattern(Path("/p/[old] a*b")) == "/p/\\[old] a\\*b"


def test_progress_parsing():
    p = restic._progress_from({"percent_done": 0.5, "files_done": 3, "total_files": 6, "bytes_done": 10,
                               "total_bytes": 20, "seconds_remaining": 7, "current_files": ["/a/b.jpg"]})  # fmt: skip
    assert (p.percent, p.files_done, p.total_files, p.seconds_remaining, p.current) == (50.0, 3, 6, 7, "/a/b.jpg")
    early = restic._progress_from({"message_type": "status", "total_files": 2})
    assert early.percent == 0 and early.seconds_remaining is None and early.current == ""
    restored = restic._progress_from({"percent_done": 1, "files_restored": 4, "bytes_restored": 9})
    assert restored.files_done == 4 and restored.bytes_done == 9


# ---------------------------------------------------------------------------
# Live tests against a local repository
# ---------------------------------------------------------------------------
def make_photos(root: Path) -> dict[str, bytes]:
    files = {
        "a.jpg": b"\xff\xd8" + os.urandom(3000) + b"\xff\xd9",
        "2025/b.jpg": b"\xff\xd8" + os.urandom(5000) + b"\xff\xd9",
        "2025/trip one/c.jpg": b"\xff\xd8" + os.urandom(4000) + b"\xff\xd9",
        "2025/trip one/.fotothiki/c.jpg.json": b'{"version": 1}',
        ".DS_Store": b"junk",
        ".fotothiki-held/2026-12-06_221500/a.jpg": b"held, not to be uploaded",
        "skip me/d.jpg": b"\xff\xd8" + os.urandom(1000) + b"\xff\xd9",
        "[old]/e.jpg": b"\xff\xd8" + os.urandom(1000) + b"\xff\xd9",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def photos(tmp_path):
    root = tmp_path / "photos with space"
    root.mkdir()
    make_photos(root)
    return root


PASSWORD = "correct horse"


@pytest.fixture(scope="module")
def template_repo(tmp_path_factory):
    """One initialised repository, copied per test: `restic init` takes seconds (key derivation)."""
    path = tmp_path_factory.mktemp("template") / "repo"
    Restic(Repo(str(path), PASSWORD), binary=BINARY).init()
    return path


@pytest.fixture
def repo(tmp_path):
    return Repo(str(tmp_path / "repo"), PASSWORD, host_name="testbox")


@pytest.fixture
def r(repo, template_repo):
    shutil.copytree(template_repo, repo.location)
    return Restic(repo, binary=BINARY)


@live
def test_exists_init(repo):
    client = Restic(repo, binary=BINARY)
    assert client.exists() is False
    client.init()
    assert client.exists() is True


@live
def test_wrong_password(r, repo):
    bad = Restic(Repo(repo.location, "nope"), binary=BINARY)
    with pytest.raises(ResticError) as err:
        bad.exists()
    assert err.value.code == "wrong_password"
    with pytest.raises(ResticError) as err:
        bad.snapshots()
    assert err.value.code == "wrong_password"


@live
def test_no_repository(repo):
    client = Restic(repo, binary=BINARY)
    for call in (client.snapshots, client.size, client.check):
        with pytest.raises(ResticError) as err:
            call()
        assert err.value.code == "no_repository"


@live
def test_backup_restore_and_excludes(r, photos, tmp_path):
    updates = []
    result = r.backup(
        photos, [photos / "skip me", photos / "[old]"], run_id="r1", progress=updates.append
    )
    assert result.snapshot_id and result.warnings == ()
    assert result.files >= 4 and result.size > 0 and result.added > 0 and result.duration >= 0
    assert updates, "progress callback was never called"
    assert all(isinstance(u, restic.Progress) for u in updates)
    assert updates[-1].percent == 100.0 and updates[-1].files_done == result.files

    snaps = r.snapshots()
    assert len(snaps) == 1
    snap = snaps[0]
    assert snap.id == result.snapshot_id and snap.path == photos and snap.host == "testbox"
    assert snap.run_id == "r1" and set(snap.tags) == {"fotothiki", "run-r1"}
    assert snap.time.tzinfo is not None and snap.files > 0 and snap.size > 0

    target = tmp_path / "restored"
    done = r.restore(snap.id, photos, target)
    assert done.files >= 4 and done.size > 0
    expected = {k: v for k, v in tree(photos).items()
                if not k.startswith(("skip me", "[old]", ".fotothiki-held")) and k != ".DS_Store"}  # fmt: skip
    got = tree(target)
    assert got == expected  # same names, same bytes, no nested absolute path
    assert "2025/trip one/.fotothiki/c.jpg.json" in got  # sidecars are backed up
    assert not any(".fotothiki-held" in k for k in got)  # the sync's holding folder is not


@live
def test_second_backup_uploads_almost_nothing(r, photos):
    first = r.backup(photos, run_id="r1")
    second = r.backup(photos, run_id="r2")
    assert second.added < max(4000, first.added // 10)  # snapshot metadata only; restic 0.20 writes ~2 KB
    snaps = r.snapshots()
    assert [s.run_id for s in snaps] == ["r2", "r1"]  # newest first
    assert r.size() > 0
    # a changed file adds only that file
    (photos / "a.jpg").write_bytes(b"\xff\xd8" + os.urandom(3000) + b"\xff\xd9")
    third = r.backup(photos, run_id="r3")
    assert 0 < third.added < first.added


@live
def test_two_folders_two_snapshots(r, tmp_path, photos):
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.jpg").write_bytes(os.urandom(500))
    r.backup(photos, run_id="r1")
    r.backup(other, run_id="r1")
    paths = {s.path for s in r.snapshots()}
    assert paths == {photos, other}


@live
def test_restore_refuses_non_empty_target(r, photos, tmp_path):
    snap = r.backup(photos, run_id="r1").snapshot_id
    target = tmp_path / "full"
    target.mkdir()
    (target / "keep.txt").write_text("mine")
    with pytest.raises(ResticError) as err:
        r.restore(snap, photos, target)
    assert err.value.code == "failed" and "not empty" in err.value.message
    assert (target / "keep.txt").read_text() == "mine"
    afile = tmp_path / "afile"
    afile.write_text("x")
    with pytest.raises(ResticError):
        r.restore(snap, photos, afile)
    # an existing empty directory is fine
    empty = tmp_path / "empty"
    empty.mkdir()
    assert r.restore(snap, photos, empty).files > 0


@live
def test_restore_progress(r, photos, tmp_path):
    snap = r.backup(photos, run_id="r1").snapshot_id
    seen = []
    r.restore(snap, photos, tmp_path / "out", progress=seen.append)
    assert all(isinstance(p, restic.Progress) for p in seen)


@live
def test_missing_folder(r, tmp_path):
    with pytest.raises(ResticError) as err:
        r.backup(tmp_path / "unplugged", run_id="r1")
    assert err.value.code == "failed" and "not available" in err.value.message


@live
def test_cancel_during_backup_leaves_repo_usable(r, tmp_path, photos, monkeypatch):
    big = tmp_path / "big"
    big.mkdir()
    for i in range(7):  # ~500 MB of incompressible data
        (big / f"{i}.raw").write_bytes(os.urandom(75 * 1024 * 1024))
    # A fast disk backs this up to a local repo before the app's usual 2 progress ticks a second.
    env = r._env
    monkeypatch.setattr(r, "_env", lambda: {**env(), "RESTIC_PROGRESS_FPS": "50"})
    cancel = threading.Event()

    def on_progress(p):
        assert p.percent < 100
        cancel.set()

    with pytest.raises(ResticError) as err:
        r.backup(big, run_id="r1", progress=on_progress, cancel=cancel)
    assert err.value.code == "cancelled"
    assert r.snapshots() == []
    r.unlock()
    assert r.backup(photos, run_id="r2").snapshot_id  # still works afterwards
    r.check()


def test_cancel_stops_a_silent_process(tmp_path):
    """A restic that prints nothing (a stalled connection) must still be cancellable."""
    fake = tmp_path / "slow-restic"
    fake.write_text("#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\nexec sleep 60\n")
    fake.chmod(0o755)
    client = Restic(Repo(str(tmp_path / "r"), "pw"), binary=fake)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(ResticError) as err:
        client.backup(tmp_path, run_id="x", cancel=cancel)
    assert err.value.code == "cancelled"
    assert time.monotonic() - started < 10


def test_cancel_kills_a_process_that_ignores_sigint(tmp_path, monkeypatch):
    monkeypatch.setattr(restic, "_CANCEL_GRACE", 0.5)
    fake = tmp_path / "stubborn-restic"
    fake.write_text(
        "#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\n"
        "trap '' INT\nwhile true; do sleep 0.1; done\n"
    )
    fake.chmod(0o755)
    client = Restic(Repo(str(tmp_path / "r"), "pw"), binary=fake)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    with pytest.raises(ResticError) as err:
        client._exec(["snapshots"], cancel=cancel)
    assert err.value.code == "cancelled"


def test_connection_failure_is_classified(tmp_path):
    fake = tmp_path / "bad-restic"
    fake.write_text(
        "#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\n"
        "echo '{\"message_type\":\"exit_error\",\"code\":1,\"message\":\"Fatal: unable to open repository: "
        "unable to start the sftp session, error: ssh: connect to host x port 23: Operation timed out\"}'\n"
        "exit 1\n"
    )
    fake.chmod(0o755)
    client = Restic(Repo("sftp://u@x:23/y", "pw"), binary=fake)
    with pytest.raises(ResticError) as err:
        client.snapshots()
    assert err.value.code == "connection"
    assert "timed out" in err.value.message


@live
def test_cancel_already_set(r, photos):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ResticError) as err:
        r.backup(photos, run_id="r1", cancel=cancel)
    assert err.value.code == "cancelled"


@live
def test_check_passes_and_detects_damage(r, photos):
    r.backup(photos, run_id="r1")
    r.check()
    data = [p for p in (Path(r.repo.location) / "data").rglob("*") if p.is_file()]
    data[0].chmod(0o644)  # restic writes its files read-only
    data[0].write_bytes(b"corrupted")
    with pytest.raises(ResticError) as err:
        r.check()
    assert err.value.code == "failed" and err.value.message


@live
def test_unreadable_file_is_a_warning(r, photos):
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    secret = photos / "locked.jpg"
    secret.write_bytes(b"x" * 100)
    secret.chmod(0)
    try:
        result = r.backup(photos, run_id="r1")
    finally:
        secret.chmod(0o644)
    assert result.snapshot_id
    assert any("locked.jpg" in w for w in result.warnings)


@live
def test_unlock_ok(r):
    r.unlock()


def test_keep_awake_command_names_the_process(monkeypatch):
    import sys as _sys

    from fotothiki.core import restic as mod

    monkeypatch.setattr(_sys, "platform", "linux")
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/usr/bin/{name}")
    argv = mod.keep_awake_command(4242)
    assert argv[0] == "/usr/bin/systemd-inhibit" and "--pid=4242" in argv and "--what=sleep:idle" in argv
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    assert mod.keep_awake_command(4242) is None  # no tool: the backup still runs


def test_backup_never_uploads_the_sync_holding_folder(tmp_path):
    fake = _fake_restic(tmp_path / "fake-restic", "restic 0.20.0")
    tool = Restic(Repo(str(tmp_path / "r"), "pw"), binary=fake)
    seen = {}

    def stop(args, **kw):
        seen["args"] = list(args)
        raise ResticError("failed", "stop here")

    tool._exec = stop  # type: ignore[method-assign]
    (tmp_path / "photos").mkdir()
    with pytest.raises(ResticError):
        tool.backup(tmp_path / "photos", run_id="r1")
    args = seen["args"]
    assert ".fotothiki-held" in [args[i + 1] for i, a in enumerate(args) if a == "--exclude"]
