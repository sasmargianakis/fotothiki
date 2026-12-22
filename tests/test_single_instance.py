"""The first copy's side of the second start: one running copy, a folder handed over a local socket."""

import os
import subprocess
import sys
import time

import pytest
from PySide6.QtNetwork import QLocalSocket

from fotothiki import __main__ as entry
from fotothiki.__main__ import SingleInstance
from tests.conftest import wait_until


class FakeWindow:
    def __init__(self):
        self.raised = 0

    def windowState(self):
        from PySide6.QtCore import Qt
        return Qt.WindowState.WindowNoState

    def setWindowState(self, state):
        pass

    def show(self):
        pass

    def raise_(self):
        self.raised += 1

    def activateWindow(self):
        pass


@pytest.fixture
def first(qapp, config_dir):
    single = SingleInstance()
    assert single._lock.tryLock(0)
    from PySide6.QtNetwork import QLocalServer
    single._server = QLocalServer()
    single._server.newConnection.connect(single._on_connection)
    assert single._server.listen(single._name)
    single.window = FakeWindow()
    single.opened = []
    single.on_folder = lambda p: single.opened.append(p)
    yield single
    single.stop()


def send(qapp, single, data: bytes, wait_answer=True) -> bytes:
    sock = QLocalSocket()
    sock.connectToServer(single._name)
    assert sock.waitForConnected(2000)
    sock.write(data)
    sock.flush()
    answer = []
    sock.readyRead.connect(lambda: answer.append(bytes(sock.readAll().data())))
    if wait_answer:
        wait_until(qapp, lambda: bool(answer), timeout=5)
    return b"".join(answer)


def test_encode_makes_relative_paths_absolute_and_keeps_utf8(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    msg = SingleInstance.encode("Φωτό σειρά")
    assert msg.startswith(b"open ") and msg.endswith(b"\n")
    path = SingleInstance.decode(msg)
    assert path is not None and os.path.isabs(str(path)) and str(path).endswith("Φωτό σειρά")
    assert SingleInstance.encode(None) == b"raise\n"
    assert SingleInstance.encode("a\nb") == b"raise\n"
    assert SingleInstance.encode("x" * 200000) == b"raise\n"


def test_decode_rejects_what_is_not_an_open():
    assert SingleInstance.decode(b"raise") is None
    assert SingleInstance.decode(b"open ") is None
    assert SingleInstance.decode(b"open \xff\xfe") is None
    assert SingleInstance.decode(b"open a\0b") is None


def test_open_message_opens_the_folder_and_raises(qapp, first, tmp_path):
    folder = tmp_path / "Φωτογραφίες Ταξίδι"
    folder.mkdir()
    assert send(qapp, first, SingleInstance.encode(folder)) == b"ok"
    wait_until(qapp, lambda: first.opened)
    assert first.opened == [folder]
    assert first.window.raised == 1


def test_plain_raise_still_works_with_and_without_newline(qapp, first):
    assert send(qapp, first, b"raise") == b"ok"
    assert send(qapp, first, b"raise\n") == b"ok"
    wait_until(qapp, lambda: first.window.raised == 2)
    assert first.opened == []


def test_message_in_pieces_is_read_until_complete(qapp, first, tmp_path):
    folder = tmp_path / "a b"
    folder.mkdir()
    data = SingleInstance.encode(folder)
    sock = QLocalSocket()
    sock.connectToServer(first._name)
    assert sock.waitForConnected(2000)
    sock.write(data[:7])
    sock.flush()
    for _ in range(20):
        qapp.processEvents()
    assert first.opened == []
    sock.write(data[7:])
    sock.flush()
    wait_until(qapp, lambda: first.opened)
    assert first.opened == [folder]


def test_oversized_and_unfinished_messages_open_nothing(qapp, first):
    assert send(qapp, first, b"open " + b"x" * (entry._MAX_MESSAGE + 10)) == b"ok"
    assert first.opened == []
    sock = QLocalSocket()
    sock.connectToServer(first._name)
    assert sock.waitForConnected(2000)
    sock.write(b"open /tmp/never-finished")
    sock.flush()
    wait_until(qapp, lambda: first.window.raised >= 2, timeout=10)
    assert first.opened == []


def test_nothing_opens_while_closing(qapp, first, tmp_path):
    first._closing = True
    assert send(qapp, first, SingleInstance.encode(tmp_path), wait_answer=False) == b""
    for _ in range(50):
        qapp.processEvents()
    assert first.opened == [] and first.window.raised == 0


def test_callback_error_does_not_kill_the_copy(qapp, first, tmp_path):
    def boom(path):
        raise RuntimeError("x")

    first.on_folder = boom
    assert send(qapp, first, SingleInstance.encode(tmp_path)) == b"ok"
    wait_until(qapp, lambda: first.window.raised == 1)


@pytest.mark.skipif(sys.platform != "win32", reason="the second-start socket is only used on Windows")
def test_a_lone_start_claims_the_lock(qapp, config_dir, tmp_path):
    # (two copies in one process cannot answer each other: the first one's event loop is blocked in claim())
    one = SingleInstance()
    assert one.claim() is True
    one.stop()


class FakeRoot:
    def __init__(self):
        self.roots = []

    def open_root(self, path):
        self.roots.append(path)


def test_open_folder_in_ignores_missing_paths_and_files(tmp_path):
    win = FakeRoot()
    folder = tmp_path / "Φωτό σειρά"
    folder.mkdir()
    (tmp_path / "f.txt").write_text("x")
    assert entry.open_folder_in(win, folder) is True
    assert entry.open_folder_in(win, tmp_path / "missing") is False
    assert entry.open_folder_in(win, tmp_path / "f.txt") is False
    assert win.roots == [folder.resolve()]


def test_pipe_name_follows_the_settings_folder(qapp, config_dir, tmp_path, monkeypatch):
    one = SingleInstance()
    assert one._name == SingleInstance()._name
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "other"))
    assert SingleInstance()._name != one._name


def test_claim_sends_the_folder_to_the_first_copy(qapp, first, tmp_path):
    folder = tmp_path / "Φωτό σειρά"
    folder.mkdir()
    # (a second process: claim() blocks while it waits for the answer, which would block this event loop)
    code = "import sys; from fotothiki.__main__ import SingleInstance; from PySide6.QtCore import QCoreApplication; " \
           "a = QCoreApplication([]); sys.exit(0 if SingleInstance().claim(sys.argv[1]) is False else 1)"
    # the second process finds the package as this one does, also where it is not installed in the venv
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    proc = subprocess.Popen([sys.executable, "-c", code, str(folder)], env=env, cwd=str(tmp_path))
    wait_until(qapp, lambda: proc.poll() is not None, timeout=30)
    assert proc.returncode == 0
    wait_until(qapp, lambda: first.opened)
    assert first.opened == [folder]


@pytest.mark.skipif(sys.platform != "win32", reason="the second-start socket is only used on Windows")
def test_two_real_copies_second_start_opens_the_folder(tmp_path):
    folder = tmp_path / "Φωτό Ταξίδι 2026"
    folder.mkdir()
    missing = tmp_path / "does not exist"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", FOTOTHIKI_CONFIG_DIR=str(tmp_path / "cfg"),
               FOTOTHIKI_CACHE_DIR=str(tmp_path / "cache"), FOTOTHIKI_SETTINGS_FILE=str(tmp_path / "s.ini"),
               FOTOTHIKI_SECRETS_FILE=str(tmp_path / "sec.json"), FOTOTHIKI_QUIT_AFTER_MS="90000")
    env.pop("FOTOTHIKI_ALLOW_SECOND", None)
    cmd = [sys.executable, "-m", "fotothiki"]
    first = subprocess.Popen(cmd, env=env, cwd=str(tmp_path))
    try:
        ini = tmp_path / "s.ini"
        for _ in range(120):  # until the first copy is up (it listens before its window shows)
            time.sleep(0.5)
            if (tmp_path / "cfg" / "fotothiki.lock").exists() and first.poll() is None:
                break
        time.sleep(8)
        started = time.time()
        assert subprocess.run([*cmd, str(missing)], env=env, cwd=str(tmp_path), timeout=60).returncode == 0
        assert subprocess.run([*cmd, str(folder)], env=env, cwd=str(tmp_path), timeout=60).returncode == 0
        assert time.time() - started < 40
        time.sleep(3)
        text = ini.read_text(encoding="utf-8", errors="replace") if ini.exists() else ""
        assert "Φωτό Ταξίδι 2026" in text and "does not exist" not in text
        assert first.poll() is None
    finally:
        first.terminate()
        first.wait(timeout=30)
