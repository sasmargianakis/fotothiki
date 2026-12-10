"""Keeps the total size of every folder under the mapped roots, counted in the background.

The last known sizes are loaded at once; each connected root is then recounted on its own worker thread (one
pass per root, never two at once on the same root) and the sizes saved. Triggers close together are merged by
a debounce. A root whose drive is away is never touched on disk.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from .core import foldersizes as core
from .core.paths import cache_dir
from .relay_guard import RelayGuard
from .state import AppState

DEBOUNCE_MS = 1500
FILE_NAME = "folder_sizes.json"


class _Relay(QObject):
    done = Signal(str, object)  # root, {path: bytes} | None


class FolderSizes(QObject):
    changed = Signal()

    def __init__(
        self,
        state: AppState,
        parent: QObject | None = None,
        file: Path | None = None,
        counter: Callable[[Path, threading.Event], dict[str, int] | None] | None = None,
        debounce_ms: int = DEBOUNCE_MS,
        auto_start: bool = True,
    ):
        super().__init__(parent)
        self._state = state
        self._file = Path(file) if file is not None else cache_dir() / FILE_NAME
        self._counter = counter or core.count_tree
        self._sizes = core.load_sizes(self._file)
        self._running: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self._again: set[str] = set()
        self._closed = False
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.done.connect(self._on_done)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self._run)
        state.rootsChanged.connect(self.recount)
        state.foldersChanged.connect(self.recount)
        state.drives.changed.connect(self.recount)
        state.importer.finished.connect(lambda _report: self.recount())
        if auto_start:
            self.recount()

    # ---- public --------------------------------------------------------
    def size(self, path: Path) -> int | None:
        """Total bytes of the folder, or None when not known yet."""
        return self._sizes.get(str(path))

    def recount(self) -> None:
        """Ask for a quiet recount of every connected root (merged with other asks made shortly before)."""
        if not self._closed:
            self._timer.start()

    def busy(self) -> bool:
        return bool(self._running) or self._timer.isActive()

    def shutdown(self) -> None:
        self._closed = True
        self._timer.stop()
        self._guard.close()
        for _thread, stop in self._running.values():
            stop.set()
        for thread, _stop in list(self._running.values()):
            thread.join(timeout=5)
        self._running.clear()

    # ---- passes --------------------------------------------------------
    def _connected(self) -> list[str]:
        return [str(r) for r in self._state.roots if self._state.root_available(r)]

    def _run(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        for root in list(self._running):  # a root removed or gone away: its pass is not wanted any more
            if root not in connected:
                self._running[root][1].set()
        for root in connected:
            if root in self._running:
                self._again.add(root)
            else:
                self._start(root)
        self._forget_removed()

    def _start(self, root: str) -> None:
        stop = threading.Event()
        guard, counter = self._guard, self._counter

        def work() -> None:
            try:
                result = counter(Path(root), stop)
            except Exception:  # a failed pass keeps the old numbers
                result = None
            guard.emit("done", root, result)

        thread = threading.Thread(target=work, name="fotothiki-foldersizes", daemon=True)
        self._running[root] = (thread, stop)
        thread.start()

    def _on_done(self, root: str, result) -> None:
        self._running.pop(root, None)
        if self._closed:
            return
        if result is not None and root in self._connected():
            self._sizes = {k: v for k, v in self._sizes.items() if not core.is_under(k, root)}
            self._sizes.update(result)
            try:
                core.save_sizes(self._file, self._sizes)
            except OSError:
                pass
            self.changed.emit()
        if root in self._again:
            self._again.discard(root)
            if root in self._connected():
                self._start(root)

    def _forget_removed(self) -> None:
        """Drop sizes of roots that are no longer mapped (a drive that is only away keeps its last numbers)."""
        known = [str(r) for r in self._state.roots]
        stale = [k for k in self._sizes if not any(core.is_under(k, r) for r in known)]
        if stale:
            for k in stale:
                del self._sizes[k]
            try:
                core.save_sizes(self._file, self._sizes)
            except OSError:
                pass
