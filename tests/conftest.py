import atexit
import os
import shutil
import signal
import tempfile

# Before any fotothiki import: some test modules resolve cache/config paths while they are collected, before
# any fixture runs. Every user-level location is inside one scratch folder for the whole session, so nothing in
# a test process can ever resolve this computer's real settings, cache, Unison state or keychain.
_SESSION_DIR = tempfile.mkdtemp(prefix="fotothiki-tests-")
atexit.register(shutil.rmtree, _SESSION_DIR, ignore_errors=True)
os.environ["FOTOTHIKI_CONFIG_DIR"] = os.path.join(_SESSION_DIR, "config")
os.environ["FOTOTHIKI_CACHE_DIR"] = os.path.join(_SESSION_DIR, "cache")
os.environ["FOTOTHIKI_SYNC_STATE"] = os.path.join(_SESSION_DIR, "unison-state")
os.environ["FOTOTHIKI_SETTINGS_FILE"] = os.path.join(_SESSION_DIR, "settings.ini")
os.environ["FOTOTHIKI_SECRETS_FILE"] = os.path.join(_SESSION_DIR, "secrets.json")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    # The offscreen platform finds no fonts by itself on Windows, and a test that calls main() must not
    # hand over to (or be refused by) a Fotothiki that is really running on this computer.
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    os.environ["FOTOTHIKI_ALLOW_SECOND"] = "1"

import pytest  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fotothiki import theme  # noqa: E402
from fotothiki.drives import VolumeMonitor  # noqa: E402
from fotothiki.state import AppState  # noqa: E402


@pytest.fixture
def interruptible_children():
    """Background shells can pass SIG_IGN to pytest and every child it starts.
    A caught signal resets to its default on exec, so the test commands can handle SIGINT.
    """
    if os.name == "posix" and signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)
    else:
        yield


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())
    return app


@pytest.fixture(autouse=True)
def _forget_legacy_conversions(monkeypatch):
    """Which folders the old-name conversion looked at is remembered per process; every test starts afresh. The
    user-level conversion (settings, cache, Unison state, keychain) is off unless a test turns it on on purpose:
    the real folders of this computer are never looked at."""
    from fotothiki.core import legacy

    legacy.reset()
    monkeypatch.delenv(legacy.KILL_SWITCH, raising=False)
    yield
    legacy.reset()


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    path = tmp_path / "cache"
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(path))
    return path


@pytest.fixture(autouse=True)
def config_dir(tmp_path, monkeypatch):
    """Keep every test away from the real settings folder and the real keychain."""
    path = tmp_path / "config"
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(path))
    monkeypatch.setenv("FOTOTHIKI_SECRETS_FILE", str(tmp_path / "secrets.json"))
    monkeypatch.delenv("FOTOTHIKI_BACKUP_REPO", raising=False)
    # Unison's own state folder (~/.fotothiki-sync) is never used by a test either
    monkeypatch.setenv("FOTOTHIKI_SYNC_STATE", str(tmp_path / "unison-state"))
    return path


_WINDOWS: list = []  # every main window a test made, kept alive for the whole run


def _keep_windows() -> None:
    """Many tests leave their window open. If Python collected one in the middle of a later test,
    Qt could call its photo view's application-wide key filter while the view was half deleted and
    crash the run. So every window is kept until the end, hidden and with that filter taken off."""
    from fotothiki.ui.main_window import MainWindow

    original = MainWindow.__init__
    original_shutdown = MainWindow.shutdown

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        _WINDOWS.append(self)

    def shutdown(self):
        self._test_shut_down = True
        original_shutdown(self)

    MainWindow.__init__ = init
    MainWindow.shutdown = shutdown


_keep_windows()


@pytest.fixture(autouse=True)
def _retire_windows():
    first = len(_WINDOWS)
    yield
    for window in _WINDOWS[first:]:
        # Shut down what the test left running: its thread pools and watchers hold file handles,
        # and macOS allows only 256 by default, which hundreds of live windows run out of.
        if not getattr(window, "_test_shut_down", False):
            window.shutdown()
        window.content.photo_view._remove_filter()
        window.hide()


def wait_until(qapp, condition, timeout=20.0):
    """Spin the event loop until ``condition()`` is true; fail the test on timeout."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for condition")


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def state(qapp, settings):
    """An AppState whose list of mounted volumes is empty and fixed, so no test depends on this machine's drives."""
    return AppState(settings, drives=VolumeMonitor(lambda: [], watch=False))


class FakeTrash:
    """Stands in for the system Trash: things moved there land in a temp folder. No test touches the real one."""

    def __init__(self, folder):
        self.folder = folder
        self.moved: list = []  # original paths, in the order they were moved
        self.refuse: set[str] = set()  # file names that "cannot" be moved

    def move(self, path) -> bool:
        import shutil
        from pathlib import Path

        path = Path(path)
        if path.name in self.refuse or not path.exists():
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(self.folder / f"{len(self.moved)}-{path.name}"))
        self.moved.append(path)
        return True


@pytest.fixture(autouse=True)
def fake_trash(tmp_path, monkeypatch):
    fake = FakeTrash(tmp_path / "fake-trash")
    monkeypatch.setattr("fotothiki.trash.move_to_trash", fake.move)
    return fake
