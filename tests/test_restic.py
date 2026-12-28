import contextlib
import sys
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

from fake_exe import fake_program

ON_WINDOWS = sys.platform == "win32"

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
    return fake_program(path, sh=f"#!/bin/sh\necho '{version_line}'\n", py=f"print({version_line!r})\n")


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
    # Windows writes the paths with forward slashes: OpenSSH reads them the same and a backslash in its quotes is an escape
    expected = [o.replace("\\", "/") for o in opts] if ON_WINDOWS else list(opts)
    assert shlex.split(repo.sftp_args()) == expected
    assert any("Application Support" in part for part in shlex.split(repo.sftp_args()))


def test_sftp_args_on_windows_use_forward_slashes(monkeypatch):
    monkeypatch.setattr(restic, "_WINDOWS", True)
    key = r"C:\Users\me\AppData\Roaming\Fotothiki\ssh\id_ed25519"
    hosts = r"C:\Users\me\AppData\Roaming\Fotothiki\ssh\known_hosts"
    opts = ("-i", key, "-o", f'UserKnownHostsFile="{hosts}"', "-o", "StrictHostKeyChecking=yes")
    parts = shlex.split(Repo("sftp://u@h:23/x", "pw", ssh_options=opts).sftp_args())
    assert parts == ["-i", key.replace("\\", "/"), "-o",
                     f'UserKnownHostsFile="{hosts.replace(chr(92), "/")}"', "-o", "StrictHostKeyChecking=yes"]  # fmt: skip
    assert "\\" not in " ".join(parts)  # nothing in it for ssh to take as an escape


@pytest.mark.skipif(not ON_WINDOWS, reason="the window and process-group flags exist only on Windows")
def test_every_start_hides_the_window_and_runs_have_their_own_process_group(tmp_path, monkeypatch):
    seen = {}

    def record(name, real):
        def wrapper(*args, **kwargs):
            seen[name] = kwargs
            return real(*args, **kwargs)
        return wrapper

    fake = _fake_restic(tmp_path / "r", "restic 0.20.0")
    monkeypatch.setattr(restic.subprocess, "run", record("run", restic.subprocess.run))
    restic.restic_version(fake)
    assert seen["run"]["creationflags"] == restic.subprocess.CREATE_NO_WINDOW
    assert seen["run"]["startupinfo"] is not None

    class Stop(OSError):
        strerror = "stop"

    def popen(*args, **kwargs):
        seen["popen"] = kwargs
        raise Stop()

    r = Restic(Repo(str(tmp_path / "repo"), "pw"), binary=fake)
    monkeypatch.setattr(restic.subprocess, "Popen", popen)
    with pytest.raises(ResticError):
        r._exec(["snapshots"])
    want = restic.subprocess.CREATE_NO_WINDOW | restic.subprocess.CREATE_NEW_PROCESS_GROUP
    assert seen["popen"]["creationflags"] == want
    assert seen["popen"]["startupinfo"] is not None


def test_sftp_repository_puts_windows_openssh_first_on_path(tmp_path, monkeypatch):
    fake = _fake_restic(tmp_path / "r", "restic 0.20.0")
    ssh_dir = tmp_path / "OpenSSH"
    monkeypatch.setattr(restic, "_WINDOWS", True)
    monkeypatch.setattr(restic, "_open_ssh_dir", lambda: ssh_dir)
    sftp = Restic(Repo("sftp://u@h/x", "pw"), binary=fake)._env()
    assert sftp["PATH"].split(os.pathsep)[0] == str(ssh_dir)
    local = Restic(Repo(str(tmp_path / "repo"), "pw"), binary=fake)._env()
    assert str(ssh_dir) not in local.get("PATH", "").split(os.pathsep)
    monkeypatch.setattr(restic, "_open_ssh_dir", lambda: None)  # no OpenSSH installed: PATH is left alone
    assert Restic(Repo("sftp://u@h/x", "pw"), binary=fake)._env().get("PATH") == local.get("PATH")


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


@pytest.mark.skipif(ON_WINDOWS, reason="Windows has its own form: see the next test")
def test_exclude_pattern_is_literal():
    assert restic._escape_pattern(Path("/p/[old] a*b")) == "/p/\\[old] a\\*b"


def test_exclude_pattern_on_windows(monkeypatch):
    """A backslash cannot escape anything on Windows: forward slashes, and ``[`` as the class ``[[]``."""
    monkeypatch.setattr(restic, "_WINDOWS", True)
    pure = type(Path()) if ON_WINDOWS else __import__("pathlib").PureWindowsPath
    assert restic._escape_pattern(pure(r"C:\Photos\[old] trip")) == "C:/Photos/[[]old] trip"
    assert restic._escape_pattern(pure(r"\\nas\share\a b")) == "//nas/share/a b"


def test_snapshot_subpath_forms(monkeypatch):
    """restic names a Windows folder ``/C/Users/me`` in a snapshot and wants forward slashes there."""
    if not ON_WINDOWS:
        assert restic.snapshot_subpath(Path("/a/b c")) == "/a/b c"  # untouched elsewhere
    monkeypatch.setattr(restic, "_WINDOWS", True)
    assert restic.snapshot_subpath(r"C:\Users\me\Photos 2026") == "/C/Users/me/Photos 2026"
    assert restic.snapshot_subpath("d:\\") == "/d/"
    assert restic.snapshot_subpath(r"\\nas\share\2026\trip") == r"/\\nas\share/2026/trip"
    assert restic.snapshot_subpath(r"\\nas\share") == r"/\\nas\share"
    assert restic.snapshot_subpath(r"\home\me\photos") == "/home/me/photos"  # a snapshot made on Linux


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
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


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


def test_cancel_stops_a_silent_process(tmp_path, interruptible_children):
    """A restic that prints nothing (a stalled connection) must still be cancellable."""
    fake = fake_program(
        tmp_path / "slow-restic",
        sh="#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\nexec sleep 60\n",
        py="import sys, time\nif sys.argv[1:2] == ['version']:\n    print('restic 0.20.0')\nelse:\n    time.sleep(60)\n",
    )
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
    fake = fake_program(
        tmp_path / "stubborn-restic",
        sh="#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\n"
           "trap '' INT\nwhile true; do sleep 0.1; done\n",  # fmt: skip
        py="import signal, sys, time\nif sys.argv[1:2] == ['version']:\n    print('restic 0.20.0')\n    sys.exit(0)\n"
           "signal.signal(signal.SIGINT, signal.SIG_IGN)\nsignal.signal(signal.SIGBREAK, signal.SIG_IGN)\n"
           "while True:\n    time.sleep(0.1)\n",  # fmt: skip
    )
    client = Restic(Repo(str(tmp_path / "r"), "pw"), binary=fake)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    with pytest.raises(ResticError) as err:
        client._exec(["snapshots"], cancel=cancel)
    assert err.value.code == "cancelled"


def test_connection_failure_is_classified(tmp_path):
    fake = fake_program(
        tmp_path / "bad-restic",
        sh="#!/bin/sh\n[ \"$1\" = version ] && { echo 'restic 0.20.0'; exit 0; }\n"
           "echo '{\"message_type\":\"exit_error\",\"code\":1,\"message\":\"Fatal: unable to open repository: "
           "unable to start the sftp session, error: ssh: connect to host x port 23: Operation timed out\"}'\n"
           "exit 1\n",  # fmt: skip
        py="import sys\nif sys.argv[1:2] == ['version']:\n    print('restic 0.20.0')\n    sys.exit(0)\n"
           "print('{\"message_type\":\"exit_error\",\"code\":1,\"message\":\"Fatal: unable to open repository: '\n"
           "      'unable to start the sftp session, error: ssh: connect to host x port 23: Operation timed out\"}')\n"
           "sys.exit(1)\n",  # fmt: skip
    )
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


@contextlib.contextmanager
def _unreadable(path: Path):
    """The file cannot be read by restic while this holds: a chmod bit on Linux, an exclusive open on Windows."""
    if not ON_WINDOWS:
        if os.geteuid() == 0:
            pytest.skip("root can read everything")
        path.chmod(0)
        try:
            yield
        finally:
            path.chmod(0o644)
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)  # read, share nothing, open existing
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


@live
def test_unreadable_file_is_a_warning(r, photos):
    secret = photos / "locked.jpg"
    secret.write_bytes(b"x" * 100)
    with _unreadable(secret):
        result = r.backup(photos, run_id="r1")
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


@pytest.mark.skipif(not ON_WINDOWS, reason="the Windows way of keeping the computer awake")
def test_windows_keep_awake_lives_as_long_as_it_is_asked_to():
    awake = restic.start_keep_awake(os.getpid())
    assert awake is not None and awake.poll() is None  # the thread that holds the request is running
    awake.terminate()
    assert awake.poll() == 0  # it cleared the request again and ended


@pytest.mark.skipif(not ON_WINDOWS, reason="the Windows way of keeping the computer awake")
def test_windows_keep_awake_ends_with_the_process_it_watches(tmp_path):
    import subprocess

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    awake = restic.start_keep_awake(child.pid)
    assert awake.poll() is None
    child.wait()
    awake.wait(10)  # looks at the process every two seconds
    assert awake.poll() == 0


def test_the_restic_search_on_windows_looks_next_to_the_app(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    (app / "restic.exe").write_bytes(b"x")
    monkeypatch.setattr(restic, "_WINDOWS", True)
    monkeypatch.delenv("FOTOTHIKI_RESTIC", raising=False)
    monkeypatch.setattr(restic.shutil, "which", lambda name: None)
    monkeypatch.setattr(restic, "_usable", lambda p: p.is_file())
    monkeypatch.setattr(restic.sys, "executable", str(app / "Fotothiki.exe"))
    assert restic.find_restic() == app / "restic.exe"
    (app / "restic.exe").unlink()
    for name in ("LOCALAPPDATA", "USERPROFILE", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        monkeypatch.setenv(name, str(tmp_path / "none"))
    assert restic.find_restic() is None
