"""Shared helpers for the Sync manager, page and dialog tests.

Nothing here touches a real library, ssh or ``~/.unison``: the config lives in ``tmp_path``, Unison's state folder is
redirected by ``conftest`` and the core is replaced by fakes unless a test asks for the real Unison.
"""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

import pytest

from fotothiki import sync as sync_mod
from fotothiki.core import held, sshsetup
from fotothiki.core import unison as U
from fotothiki.core.sync_config import RemoteConfig, SyncConfig
from fotothiki.core.volumes import Volume
from fotothiki.drives import VolumeMonitor
from fotothiki.sync import SyncManager

real_unison = pytest.mark.skipif(U.find_unison() is None, reason="unison is not installed")

DRIVE_UUID = "drive-uuid-1"


def collect(signal) -> list:
    seen: list = []
    signal.connect(lambda *a: seen.append(a[0] if len(a) == 1 else a))
    return seen


def make_drive(tmp_path: Path, label: str = "2TBnvme") -> tuple[Volume, Path]:
    """A fake external volume mounted in tmp_path, with a library folder on it."""
    mount = tmp_path / "media" / label
    lib = mount / "Photos"
    lib.mkdir(parents=True)
    return Volume(mount, label, DRIVE_UUID, True), lib


class World:
    """A manager with a library, an optional drive and an optional other computer, all in tmp_path."""

    def __init__(self, tmp_path: Path, *, library: bool = True, drive: bool = False, remote: bool = False,
                 plugged: bool = True, now: datetime | None = None):
        self.tmp = tmp_path
        self.volumes: list[Volume] = []
        self.library = tmp_path / "Pictures" / "Photos"
        self.library.mkdir(parents=True, exist_ok=True)
        self.volume, self.drive_lib = make_drive(tmp_path)
        if plugged:
            self.volumes.append(self.volume)
        self.drives = VolumeMonitor(lambda: list(self.volumes), watch=False)
        self.config = SyncConfig(file_path=tmp_path / "sync.json", machine_name="studio-pc")
        if library:
            self.config.set_library(self.library, [])
        if drive:
            self.config.set_drive(self.drive_lib, [self.volume])
        if remote:
            self.config.remote = RemoteConfig("mac.local", "alex", 22, "~/Pictures/Photos", "MacBook Pro",
                                              "macbook")
        self.sync = SyncManager(self.drives, self.config, now=now)

    def unplug(self) -> None:
        self.volumes.clear()
        self.drives.refresh(sync=True)

    def plug(self) -> None:
        self.volumes[:] = [self.volume]
        self.drives.refresh(sync=True)


def item(path: str, a_status="unchanged", b_status="new", conflict=False, size=100, a_mtime=None, b_mtime=None,
         kind="file") -> U.Item:
    return U.Item(path, U.SideState(a_status, size, a_mtime, kind if a_status != "absent" else ""),
                  U.SideState(b_status, size, b_mtime, kind if b_status != "absent" else ""), conflict)


class FakeCore:
    """Stands in for ``unison.preview`` / ``apply`` / ``remote_probe`` / ``local_unison`` and the held helpers."""

    def __init__(self, monkeypatch):
        self.preview_result = U.Preview([], no_archive=False)
        self.apply_result = U.Result(finished=True)
        self.apply_raises: U.UnisonError | None = None
        self.preview_raises: U.UnisonError | None = None
        self.wait_for_cancel = False  # preview / apply wait until cancelled
        self.applied: list[dict] = []
        self.previewed: list[U.Pair] = []
        self.progress: list[U.Progress] = []
        self.started = threading.Event()
        self.remote_info = U.RemoteInfo("macbook", "/Users/alex/Pictures/Photos", "/opt/homebrew/bin/unison",
                                        (2, 54, 0), True, "/Users/alex")
        self.probe_raises: U.UnisonError | None = None
        self.remote_held = (18, 412_000_000)
        self.remote_batches: list[held.Batch] = []
        self.version = (2, 53, 7)
        self.local_error: U.UnisonError | None = None
        monkeypatch.setattr(U, "preview", self.preview)
        monkeypatch.setattr(U, "apply", self.apply)
        monkeypatch.setattr(U, "expand_plan", lambda plan, pair, run=None: plan)
        monkeypatch.setattr(U, "local_unison", self.local_unison)
        monkeypatch.setattr(U, "remote_probe", self.remote_probe)
        monkeypatch.setattr(U, "make_remote_runner", lambda *a, **k: (lambda script: ""))
        monkeypatch.setattr(held, "remote_stats", lambda run, root: self.remote_held)
        monkeypatch.setattr(held, "remote_batches", lambda run, root: list(self.remote_batches))

    def local_unison(self, binary=None):
        if self.local_error is not None:
            raise self.local_error
        return Path("/usr/bin/unison"), self.version

    def remote_probe(self, target, library_path, run=None):
        if self.probe_raises is not None:
            raise self.probe_raises
        return self.remote_info

    def _wait(self, cancel) -> bool:
        self.started.set()
        if self.wait_for_cancel and cancel is not None:
            for _ in range(500):
                if cancel.is_set():
                    return True
                threading.Event().wait(0.01)
        return False

    def preview(self, pair, *, cancel=None, on_status=None, run_remote=None, binary=None):
        self.previewed.append(pair)
        if on_status:
            on_status("Looking at Trip")
        if self._wait(cancel):
            raise U.UnisonError("cancelled", "Cancelled.")
        if self.preview_raises is not None:
            raise self.preview_raises
        return self.preview_result

    def apply(self, pair, *, force=None, choices=None, auto_paths=(), cancel=None, on_progress=None, run_remote=None,
              binary=None):
        self.applied.append(dict(pair=pair, force=force, choices=dict(choices or {}), auto_paths=list(auto_paths)))
        for p in self.progress:
            if on_progress:
                on_progress(p)
        if self._wait(cancel):
            return U.Result(cancelled=True)
        if self.apply_raises is not None:
            raise self.apply_raises
        return self.apply_result


def progress(percent=40.0, done_items=3, total_items=10, done_bytes=400, total_bytes=1000, eta=60, rate=100.0,
             path="Trip/a.ARW", direction="to_b", action="copy") -> U.Progress:
    return U.Progress(percent, done_items, total_items, done_bytes, total_bytes, eta, rate, path, direction, action)


def put(root: Path, rel: str, text: str = "x", age_days: float | None = None) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def hold(root: Path, batch: str, rel: str, text: str = "held") -> Path:
    """Put a file in a sealed batch of ``root``'s holding folder."""
    path = root / held.HELD_DIR / batch / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def fake_ssh_setup(monkeypatch, *, fail_first: bool = False, install_error: str = "",
                   trusted: tuple[str, ...] = ("mac.local", "other.local")) -> dict:
    """Replace the ssh helpers of ``core.sshsetup`` with fakes; returns what they were asked. The hosts in
    ``trusted`` have their key saved already (word ``KEY1``); ``calls["hostkey"]`` is what ``backup_support.
    fake_host_keys`` returns."""
    from backup_support import fake_host_keys

    calls = {"install": [], "test": 0, "keys": 0}
    calls["hostkey"] = fake_host_keys(monkeypatch, saved={(host, 22): "KEY1" for host in trusted})

    def test_connection(target):
        calls["test"] += 1
        if fail_first and not calls["install"]:
            raise sshsetup.SshError("This computer's key was not accepted. Install it with the login password.")

    def install_key(target, password):
        if install_error:
            raise sshsetup.SshError(install_error)
        calls["install"].append(password)

    monkeypatch.setattr(sshsetup, "ensure_key", lambda key_file: calls.__setitem__("keys", calls["keys"] + 1) or "k")
    monkeypatch.setattr(sshsetup, "test_connection", test_connection)
    monkeypatch.setattr(sshsetup, "install_key", install_key)
    return calls


__all__ = [name for name in dir() if not name.startswith("_")]
sync_mod  # noqa: B018  (imported for the tests that patch it)
