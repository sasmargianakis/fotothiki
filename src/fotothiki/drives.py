"""Which volumes are mounted, kept up to date for the UI.

The mount table is read once at start, again whenever a folder where drives show up changes (a mount
appears a moment after its directory, so the re-read is debounced) and on demand. The read runs on a
worker thread; nothing here touches the path of a drive that may be away.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from .core import volumes as volumes_mod
from .core.volumes import Volume

DEBOUNCE_MS = 500
WINDOWS_POLL_MS = 2000  # Windows: how often the set of drive letters is compared (no disk access)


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
        self._poll: QTimer | None = None
        if watch and sys.platform == "win32":
            # No folder shows a new drive here, so compare the drive letters in use on a timer.
            self._mask = volumes_mod.drive_mask()
            self._removable: tuple | None = None
            self._poll = QTimer(self)
            self._poll.setInterval(WINDOWS_POLL_MS)
            self._poll.timeout.connect(self._poll_letters)
            self._poll.start()
        elif watch:
            dirs = [str(p) for p in volumes_mod.watch_dirs()]
            if dirs:
                self._watcher = QFileSystemWatcher(dirs, self)
                self._watcher.directoryChanged.connect(lambda _p: self._timer.start())

    def _poll_letters(self) -> None:
        mask = volumes_mod.drive_mask()
        if mask != self._mask:
            self._mask = mask
            self._timer.start()
        elif volumes_mod.removable_mask():
            # A card reader keeps its letter when a card goes in or out, so while one is present the
            # list is read again (on the worker thread; the signal comes only when it differs).
            state = volumes_mod.removable_state()
            if state != self._removable:
                self._removable = state
                self.refresh()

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
        if self._poll is not None:
            self._poll.stop()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
