"""Shared helpers and fixtures for the Backup page and dialog tests."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fotothiki import backup as backup_mod
from fotothiki.backup import BackupManager
from fotothiki.core import restic as restic_mod
from fotothiki.core import secrets, sshsetup
from fotothiki.core.backup_config import BackupConfig
from fotothiki.core.restic import Snapshot
from fotothiki.core.sshsetup import KeyNotAccepted, SshError
from fotothiki.drives import VolumeMonitor

live = pytest.mark.skipif(restic_mod.find_restic() is None, reason="restic is not installed")


def collect(signal) -> list:
    seen: list = []
    signal.connect(lambda *a: seen.append(a[0] if len(a) == 1 else a))
    return seen


def make_photos(root: Path, **files: bytes) -> Path:
    for rel, data in {"a.jpg": b"A" * 2000, "b/b.jpg": b"B" * 3000, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def fake_host_keys(monkeypatch, *, scan: str = "KEY1", saved: dict[tuple[str, int], str] | None = None) -> dict:
    """Stand-ins for ssh-keyscan and ssh-keygen -l: a host's key is the one word ``scan`` and its fingerprint is
    ``SHA256:`` plus that word. ``saved`` ({(host, port): word}) is written into the app's known_hosts (a temp
    folder in tests) through the real ``trust_host_key``. Returns ``{"scan": word, "scans": count}``; change
    ``["scan"]`` to make another key answer."""
    state = {"scan": scan, "scans": 0}

    def key_for(target, word):
        label = sshsetup._host_label(target)
        return sshsetup.HostKey(f"{label} ssh-ed25519 {word}", f"SHA256:{word}")

    def scan_host_key(target):
        state["scans"] += 1
        return key_for(target, state["scan"])

    monkeypatch.setattr(sshsetup, "scan_host_key", scan_host_key)
    monkeypatch.setattr(sshsetup, "_fingerprint", lambda lines: "SHA256:" + lines[0].split()[-1])
    for (host, port), word in (saved or {}).items():
        target = sshsetup.SshTarget(host, "u", port)
        sshsetup.trust_host_key(target, key_for(target, word))
    return state


def known_hosts_text(host: str = "x", port: int = 22) -> str:
    """What the app's known_hosts holds now ("" when there is none)."""
    try:
        return sshsetup.SshTarget(host, "u", port).known_hosts.read_text(encoding="utf-8")
    except OSError:
        return ""


class KeyFlow:
    """A fake ssh and restic for the first-use tests: records what was sent where."""

    def __init__(self, monkeypatch, *, saved=None, scan="KEY1"):
        self.calls = []
        self.key_ok = False
        self.hostkey = fake_host_keys(monkeypatch, scan=scan, saved=saved)
        ssh = sshsetup
        monkeypatch.setattr(ssh, "ensure_key", lambda path: "ssh-ed25519 AAAA")
        monkeypatch.setattr(ssh, "test_connection", self.test_connection)
        monkeypatch.setattr(ssh, "install_key", self.install_key)

        class FakeRestic:
            def __init__(self, repo):
                pass

            def exists(self):
                return False

        monkeypatch.setattr(backup_mod, "Restic", FakeRestic)

    def test_connection(self, target):
        self.calls.append("test")
        if not self.key_ok:
            raise KeyNotAccepted("The server did not accept this computer's key. Install the key again.")

    def install_key(self, target, password):
        self.calls.append(("install", password))
        self.key_ok = True

    def sent(self):
        return [c for c in self.calls if c == "test" or isinstance(c, tuple)]


def snap(sid: str, when: datetime, path="/p/a", host="mac", run="r1", files=10, size=1000) -> Snapshot:
    return Snapshot(sid, sid[:4], when, host, Path(path), ("fotothiki", f"run-{run}"), run, files, size)


def stamp(minute: int = 0, day: int = 2) -> datetime:
    return datetime(2026, 12, day, 10, minute, tzinfo=timezone.utc)


@pytest.fixture
def managers():
    made: list[BackupManager] = []
    yield made
    for m in made:
        m.shutdown()


@pytest.fixture
def make_manager(qapp, tmp_path, managers):
    def make(protected=None) -> BackupManager:
        m = BackupManager(VolumeMonitor(lambda: [], watch=False), BackupConfig.load(tmp_path / "backup.json"),
                          protected=protected)
        managers.append(m)
        return m

    return make


@pytest.fixture
def stub_connected(make_manager):
    """A manager that counts as connected (host, user and a password in the redirected secrets file) and
    whose tool check passes, without any restic or network."""

    def make(**kw) -> BackupManager:
        m = make_manager(**kw)
        m.config.host, m.config.user = "u123-sub1.storage.example.com", "u123-sub1"
        secrets.set_secret("repository-password", "hunter2")
        m._tool_problem = ""
        assert m.connected
        return m

    return make


@pytest.fixture(scope="module")
def template_repo(tmp_path_factory):
    """One initialised repository (password "hunter2"), copied per test: restic's key derivation is slow."""
    path = tmp_path_factory.mktemp("template") / "repo"
    if restic_mod.find_restic() is not None:
        restic_mod.Restic(restic_mod.Repo(str(path), "hunter2")).init()
    return path


@pytest.fixture
def existing_repo(template_repo, tmp_path, monkeypatch):
    """A repository that exists (password "hunter2") but this computer is not connected to yet."""
    path = tmp_path / "repo"
    shutil.copytree(template_repo, path)
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(path))
    return path


@pytest.fixture
def ready_repo(existing_repo):
    """The same, with its password already in the (redirected) keychain: connected."""
    secrets.set_secret("repository-password", "hunter2")
    return existing_repo
