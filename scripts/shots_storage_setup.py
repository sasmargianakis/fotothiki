"""Render one state of the storage sync dialogs (set up, log in again, joining) to a PNG, offscreen.

    PYTHONPATH=src QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/shots_storage_setup.py <state> <out.png>

States: s3-empty, s3-tested, s3-failed, s3-http, sftp, sftp-tested, webdav, webdav-tested, webdav-http, step2-empty,
step2-library, step2-other, step2-error, login-s3, login-sftp, join, join-none, join-too-big.

Nothing is contacted: the manager is the real class with the methods the dialogs call replaced by stand-ins
that record the call and answer with made-up data. The settings live in a temp folder; the example keys are
made up here, from pieces.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication

from fotothiki import theme
from fotothiki.core import storage_config as sc
from fotothiki.core.storagesync import engine as eng
from fotothiki.drives import VolumeMonitor
from fotothiki.storagesync import (
    COMPARING,
    Found,
    JoinSummary,
    Status,
    StorageInfo,
    StorageSync,
    TestLine,
    TestResult,
)
from fotothiki.ui.storage_setup import JoinDialog, LoginDialog, SetupDialog

STATES = (
    "s3-empty s3-tested s3-failed s3-http sftp sftp-tested webdav webdav-tested webdav-http step2-empty step2-library "
    "step2-other step2-error login-s3 login-sftp join join-none join-too-big"
).split()

OK_S3 = (
    TestLine("ok", "The server answers, and the login is accepted"),
    TestLine("ok", "A test file can be written, read back and removed"),
    TestLine("ok", "Two devices cannot write over each other's file"),
    TestLine("ok", "A large upload that is interrupted continues where it stopped"),
)
LIMITS = (
    TestLine("ok", "The server answers, and the login is accepted"),
    TestLine("ok", "A test file can be written, read back and removed"),
    TestLine(
        "warn", "This server lets two devices write a new file of the same name at the same moment.",
        "The app looks first, so this only matters if two devices add a photo of the same name in the same second.",
    ),
    TestLine("info", "A large upload that is interrupted starts again from the beginning"),
)
FAILED = (TestLine("bad", "The storage did not accept the login", "Was the key or password changed?"),)


def make_storage(tmp: Path) -> StorageSync:
    storage = StorageSync(
        VolumeMonitor(lambda: [], watch=False), sc.StorageConfig(file_path=tmp / "storage.json"), autostart=False
    )
    storage.suggested_name = lambda: "Studio PC"
    storage.suggested_library = lambda: Path.home() / "Pictures" / "Photos"
    return storage


def answer_test(storage: StorageSync, lines, ok: bool) -> None:
    storage.test_connection = lambda draft: storage.testFinished.emit(TestResult(ok, tuple(lines))) or True


def fill_s3(d: SetupDialog, endpoint: str = "https://s3.example.com") -> None:
    d.s3_endpoint.setText(endpoint)
    d.s3_bucket.setText("photos")
    d.s3_prefix.setText("library")
    d.s3_access.setText("".join(["AK", "X" * 8, "X" * 10]))
    d.s3_secret.setText("".join(["s", "e", "c", "r", "e", "t"] * 4))


def fill_sftp(d: SetupDialog) -> None:
    d.kind_control.setCurrentIndex(1)
    d.sftp_host.setText("files.example.com")
    d.sftp_user.setText("alex")
    d.sftp_folder.setText("photos/library")
    d.sftp_password.setText("".join(["pass", "word", "12"]))


def fill_dav(d: SetupDialog) -> None:
    d.kind_control.setCurrentIndex(2)
    d.dav_url.setText("https://cloud.example.com/dav/files/alex/Photos")
    d.dav_user.setText("alex")
    d.dav_password.setText("".join(["pass", "word", "12"]))


def build(state: str, tmp: Path):
    storage = make_storage(tmp)
    if state.startswith("login-"):
        cfg = storage.config
        if state == "login-s3":
            cfg.kind = sc.KIND_S3
            cfg.s3 = sc.S3Address("https://s3.example.com", "photos", "us-east-1", "library", True)
            display = "s3.example.com · photos/library"
        else:
            cfg.kind = sc.KIND_SFTP
            cfg.sftp = sc.SftpAddress("files.example.com", 22, "alex", "photos/library")
            display = "files.example.com · photos/library"
        storage.storage = lambda: StorageInfo(cfg.kind, "", display)
        storage._status = Status(state="idle", problem="login", message="The storage did not accept the login")
        return LoginDialog(storage)
    if state.startswith("join"):
        if state in ("join", "join-too-big"):
            summary = JoinSummary(47875, 222, 1_100_000_000, 4040, 26_000_000_000, 3, 12,
                                  free_space=18_000_000_000 if state == "join-too-big" else -1)
            storage.join_summary = lambda: summary
        else:
            storage._status = Status(state=COMPARING)
        return JoinDialog(storage)
    d = SetupDialog(storage)
    d.show()
    kind = state.split("-")[0]
    if state.startswith("step2"):
        fill_s3(d)
        answer_test(storage, OK_S3, True)
        found = {
            "empty": Found(eng.STORAGE_EMPTY, (), 48112, 205_000_000_000),
            "library": Found(eng.STORAGE_LIBRARY, ("Laptop", "Phone"), 48112, 205_000_000_000),
            "other": Found(eng.STORAGE_OTHER, (), 48112, 205_000_000_000),
            "error": Found(error="The storage did not accept the login"),
        }[state.split("-")[1]]
        storage.look_at_storage = lambda draft, library: storage.foundReady.emit(found) or True
        d.start_test()
        d.go_next()
        return d
    if kind == "s3":
        fill_s3(d, "http://s3.example.com" if state == "s3-http" else "https://s3.example.com")
    elif kind == "sftp":
        fill_sftp(d)
    elif kind == "webdav":
        fill_dav(d)
        if state == "webdav-http":
            d.dav_url.setText("http://nas.local/dav/photos")
    if state.endswith("tested"):
        answer_test(storage, OK_S3 if kind == "s3" else LIMITS, True)
        d.start_test()
    elif state == "s3-failed":
        answer_test(storage, FAILED, False)
        d.start_test()
    return d


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in STATES:
        print(__doc__)
        return 2
    state, out = sys.argv[1], sys.argv[2]
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())
    with tempfile.TemporaryDirectory() as tmp:
        dialog = build(state, Path(tmp))
        dialog.show()
        for _ in range(3):
            app.processEvents()
        dialog._fit()
        app.processEvents()
        dialog.grab().save(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
