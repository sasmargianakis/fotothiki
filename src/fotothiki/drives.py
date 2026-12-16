"""Which volumes are mounted, kept up to date for the UI.

The mount table is read once at start, again whenever a folder where drives show up changes (a mount
appears a moment after its directory, so the re-read is debounced) and on demand. The read runs on a
worker thread; nothing here touches the path of a drive that may be away.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from .core import volumes as volumes_mod
from .core.volumes import Volume

DEBOUNCE_MS = 500


class _Relay(QObject):
    """Lives on the GUI thread; the reader thread emits, Qt queues the call to the GUI thread."""

    read = Signal(object)  # list[Volume]


class VolumeMonitor(QObject):
    changed = Signal()

    def __init__(
        self,
        reader: Callable[[], list[Volume]] | None = None,
        parent: QObject | None = None,
        watch: bool = True,
    ):
        super().__init__(parent)
        self._reader = reader or volumes_mod.mounted_volumes
        # Sync workers need the actual mount table even while a change notification is pending.
        self.read_current = reader or (lambda: volumes_mod.mounted_volumes(fresh=True))
        self._volumes: list[Volume] = list(self._reader())
        self._thread: threading.Thread | None = None
        self._again = False
        self._closed = False
        self._relay = _Relay(self)
        self._relay.read.connect(self._on_read)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self.refresh)
        self._watcher: QFileSystemWatcher | None = None
        if watch:
            dirs = [str(p) for p in volumes_mod.watch_dirs()]
            if dirs:
                self._watcher = QFileSystemWatcher(dirs, self)
                self._watcher.directoryChanged.connect(lambda _p: self._timer.start())

    @property
    def volumes(self) -> list[Volume]:
        return list(self._volumes)

    def refresh(self, sync: bool = False) -> None:
        """Read the mount table again (on a worker thread, or right here with ``sync``)."""
        if self._closed:
            return
        if sync:
            self._apply(list(self._reader()))
            return
        if self._thread is not None and self._thread.is_alive():
            self._again = True  # one more read after the running one, so a late mount is not missed
            return
        reader, relay = self._reader, self._relay

        def work() -> None:
            try:
                found = list(reader())
            except Exception:  # a failed read must not kill the thread silently; keep the old list
                return
            try:
                relay.read.emit(found)
            except RuntimeError:  # deleted during shutdown
                pass

        self._thread = threading.Thread(target=work, name="fotothiki-volumes", daemon=True)
        self._thread.start()

    def _on_read(self, found: list[Volume]) -> None:
        if self._closed:
            return
        self._apply(found)
        if self._again:
            self._again = False
            self.refresh()

    def _apply(self, found: list[Volume]) -> None:
        if found != self._volumes:
            self._volumes = found
            self.changed.emit()

    def shutdown(self) -> None:
        self._closed = True
        self._timer.stop()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
