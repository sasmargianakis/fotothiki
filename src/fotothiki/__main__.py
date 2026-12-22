"""Entry point: ``python -m fotothiki [FOLDER]``."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
from collections.abc import Callable
from importlib import resources
from pathlib import Path

from PySide6.QtCore import QLockFile, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QWidget

from . import APP_NAME, ORG_NAME, __version__, theme
from .core import legacy, paths
from .state import AppState
from .ui.main_window import MainWindow


def app_icon() -> QIcon:
    """The app icon at every size it is drawn in (``data/icon-<px>.png``; ``icon.png`` is 1024 px), so Qt
    picks a sharp one for the title bar, the taskbar and the dock. The artwork is ``packaging/icon.svg``."""
    data = resources.files("fotothiki.data")
    icon = QIcon()
    for px in (16, 24, 32, 48, 64, 128, 256, 512):
        icon.addFile(str(data / f"icon-{px}.png"), QSize(px, px))
    icon.addFile(str(data / "icon.png"), QSize(1024, 1024))
    return icon


APP_USER_MODEL_ID = "org.fotothiki.Fotothiki"
_SERVER_NAME = "org.fotothiki.Fotothiki.instance"
_MAX_MESSAGE = 128 * 1024  # bytes a first copy reads from one peer (a Windows path is at most 32767 characters)
_MESSAGE_TIMEOUT_MS = 2000  # a peer that has not finished its message by then is dropped
_LEGACY_RAISE_MS = 300  # an older second start sends a bare b"raise" with no newline: taken as complete after this
_WAIT_FOR_ANSWER = 20.0  # seconds a second start keeps asking a copy that holds the lock but does not answer


def _set_taskbar_identity() -> None:
    """Windows groups taskbar buttons and picks their icon by this id; without it the window is "python.exe"."""
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


class SingleInstance:
    """Windows only: one running copy. The first copy holds a lock file in the settings folder (``QLockFile``
    drops one a crashed process left behind) and listens on a local socket; a second start asks it to raise its
    window and then exits. A second start given a folder sends it too (``b"open <path>\\n"``, UTF-8; a plain
    ``b"raise"`` or ``b"raise\\n"`` only raises) and the first copy opens it through ``on_folder``."""

    def __init__(self) -> None:
        from PySide6.QtNetwork import QLocalServer

        self._lock = QLockFile(str(paths.config_dir() / "fotothiki.lock"))
        self._lock.setStaleLockTime(0)  # a lock is stale as soon as its process is gone
        self._server_class = QLocalServer
        self._server: QLocalServer | None = None
        self.window: QWidget | None = None
        self.on_folder: Callable[[Path], object] | None = None  # opens a folder the way a start with it would
        self._closing = False
        # One pipe per settings folder, like the lock: a copy with other settings (a test, a shot run) must not
        # answer, and be handed a folder by, a start that belongs to this one.
        key = os.path.normcase(str(paths.config_dir().resolve())).encode("utf-8")
        self._name = f"{_SERVER_NAME}.{hashlib.sha256(key).hexdigest()[:16]}"

    @staticmethod
    def encode(folder: str | os.PathLike[str] | None) -> bytes:
        """The message a second start sends: the folder made absolute here (this copy's working directory)."""
        if folder is None:
            return b"raise\n"
        try:
            text = os.path.abspath(os.fspath(folder))
            data = text.encode("utf-8")
        except (OSError, ValueError, UnicodeEncodeError):
            return b"raise\n"
        if b"\n" in data or b"\r" in data or b"\0" in data or len(data) + 8 > _MAX_MESSAGE:
            return b"raise\n"
        return b"open " + data + b"\n"

    @staticmethod
    def decode(message: bytes) -> Path | None:
        """The folder path in a message, or None (a plain raise, or anything that is not a well-formed open)."""
        if not message.startswith(b"open "):
            return None
        raw = message[5:].rstrip(b"\r\n")
        if not raw or b"\0" in raw or b"\n" in raw:
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return Path(text)

    def claim(self, folder: str | os.PathLike[str] | None = None) -> bool:
        """True when this is the only copy (and it now listens); False when another one answered (and was
        sent ``folder``, if there is one)."""
        from PySide6.QtNetwork import QLocalSocket

        # The other copy can answer only once its window is up, and opening a large library on a slow disk
        # takes a while: it is asked again for some time before this one runs beside it.
        deadline = time.monotonic() + _WAIT_FOR_ANSWER
        while True:
            if self._lock.tryLock(0):  # free, or left behind by a copy that is gone
                QLocalServer = self._server_class
                QLocalServer.removeServer(self._name)  # a name a crashed copy left behind
                self._server = QLocalServer()
                self._server.newConnection.connect(self._on_connection)
                self._server.listen(self._name)  # (if it fails the lock is still ours: only raising is lost)
                return True
            socket = QLocalSocket()
            socket.connectToServer(self._name)
            if socket.waitForConnected(1500):
                socket.write(self.encode(folder))
                socket.waitForBytesWritten(1000)
                # A connection alone proves nothing (the pipe accepts without the other copy's event loop):
                # the copy has to answer.
                answered = socket.waitForReadyRead(3000) and socket.readAll().data().startswith(b"ok")
                socket.disconnectFromServer()
                if answered:
                    return False
            else:
                time.sleep(0.2)
            if time.monotonic() >= deadline:
                return True  # a lock but nobody answers (a hung copy): do not lock the owner out

    def release(self) -> None:
        self._lock.unlock()

    def stop(self) -> None:
        """The window is closing: stop answering (a later start runs by itself) and give the lock back."""
        self._closing = True
        if self._server is not None:
            self._server.close()
        self.release()

    def _on_connection(self) -> None:
        while self._server is not None and self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            if self._closing:
                client.disconnectFromServer()
                client.deleteLater()
                continue
            self._serve(client)

    def _serve(self, client) -> None:
        """Read one peer's message (never trusting it: size limit, timeout), answer ``ok``, then act on it."""
        state = {"buf": b"", "done": False}

        def finish(message: bytes) -> None:
            if state["done"]:
                return
            state["done"] = True
            # A second start that gave up waiting has gone on to run by itself: its folder is not opened here too.
            waiting = client.state() == client.LocalSocketState.ConnectedState
            if not self._closing:
                client.write(b"ok")
                client.flush()
            client.disconnectFromServer()
            client.deleteLater()
            if self._closing:
                return
            folder = self.decode(message)
            # (nor under an open question: like every other way to change folder, it waits for the dialog)
            if (folder is not None and self.on_folder is not None and waiting
                    and QApplication.activeModalWidget() is None):
                try:
                    self.on_folder(folder)  # (it ignores a path that is not an existing folder)
                except Exception:  # noqa: BLE001 - a bad path from a peer must not take the running copy down
                    pass
            self._raise_window()

        def on_ready() -> None:
            if state["done"]:
                return
            state["buf"] += bytes(client.readAll().data())
            buf = state["buf"]
            if len(buf) > _MAX_MESSAGE:
                finish(b"raise")  # too long to be a folder path: raised only
            elif b"\n" in buf:
                finish(buf.split(b"\n", 1)[0])
            elif buf == b"raise":  # an older second start: no newline will follow
                QTimer.singleShot(_LEGACY_RAISE_MS, lambda: finish(b"raise"))

        client.readyRead.connect(on_ready)
        client.disconnected.connect(lambda: finish(b"") if not state["done"] and not state["buf"] else None)
        QTimer.singleShot(_MESSAGE_TIMEOUT_MS, lambda: finish(b"raise" if state["buf"] == b"raise" else b""))
        if client.bytesAvailable():
            on_ready()

    def _raise_window(self) -> None:
        window = self.window
        if window is None or self._closing:
            return
        window.setWindowState((window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        window.show()
        window.raise_()
        window.activateWindow()


def open_folder_in(window, folder: Path) -> bool:
    """Add and open ``folder`` in ``window`` when it is an existing folder; False (nothing done) otherwise."""
    try:
        if not folder.is_dir():
            return False
        window.open_root(folder.resolve())
    except OSError:
        return False
    return True


def main() -> int:
    for name in ("stdout", "stderr"):  # a windowed Windows exe has none, and print() would raise
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    parser = argparse.ArgumentParser(prog="fotothiki", description=APP_NAME)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--fetch-models", action="store_true",
                        help="download the face models (needed for People) into the user's cache folder, then exit")
    parser.add_argument("folder", nargs="?", type=Path, help="folder to add and open")
    args, qt_args = parser.parse_known_args()
    if args.fetch_models:  # before any window: works on a computer without a display
        from .core import models

        return models.main()

    # Settings and cache an earlier version made under its old name are moved to the new names
    # now, before anything creates the new folders or reads either of them.
    paths.config_dir()
    paths.cache_dir()

    if sys.platform == "win32":
        _set_taskbar_identity()
    app = QApplication([sys.argv[0], *qt_args])
    single = None
    if sys.platform == "win32" and not os.environ.get("FOTOTHIKI_ALLOW_SECOND"):  # (the variable: tests and shots)
        single = SingleInstance()
        if not single.claim(args.folder):
            return 0
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(ORG_NAME)
    app.setDesktopFileName("fotothiki")  # lets Linux desktops match the window to its launcher
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())

    settings_file = os.environ.get("FOTOTHIKI_SETTINGS_FILE")
    settings = QSettings(settings_file, QSettings.Format.IniFormat) if settings_file else None
    # (on Windows legacy.disabled() is always true: nothing to bring along, and settings go to an ini file)
    if settings is None and not legacy.disabled():  # first start after the rename: bring the old settings along
        legacy.migrate_qsettings(QSettings(ORG_NAME, ORG_NAME), QSettings(legacy.OLD_QSETTINGS_ORG, legacy.OLD_QSETTINGS_ORG))
    state = AppState(settings)
    window = MainWindow(state)

    def open_folder(folder: Path) -> bool:  # a start with a folder, and a second start handing one over
        return open_folder_in(window, folder)

    if single is not None:
        single.window = window
        single.on_folder = open_folder
        original_shutdown = window.shutdown

        def shutdown_after_stopping() -> None:  # (a second start must not bring a closed window back)
            single.stop()
            original_shutdown()

        window.shutdown = shutdown_after_stopping
    if args.folder is not None and open_folder(args.folder):
        pass
    else:
        last = state.last_folder()
        if last is not None:
            state.open_folder(last)
    window.show()
    app.aboutToQuit.connect(window.shutdown)
    if single is not None:
        app.aboutToQuit.connect(single.release)
    quit_after = os.environ.get("FOTOTHIKI_QUIT_AFTER_MS")  # smoke tests: leave through the normal close path
    if quit_after and quit_after.isdigit():
        QTimer.singleShot(int(quit_after), window.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
