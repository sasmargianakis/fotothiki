"""Auto straighten for many photos: measure them on a worker thread, save the angles, keep Undo.

Owned by the content area next to the grid. The worker only measures (decoding a preview and a Hough
search, about 35 ms a photo, and reading the file's size); everything that touches edit settings runs on
the GUI thread through the ``EditSession``, so the photo being edited, the unsaved-edit bookkeeping and the
thumbnail refresh (``editsSaved``) behave exactly as for copy and paste. Originals are never modified;
the angle goes into the sidecars like any other edit.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .core import autostraighten
from .core.autostraighten import Outcome
from .core.develop import EditSettings
from .editing import EditSession


@dataclass
class Summary:
    """What a finished batch did. ``total`` counts the photos looked at (fewer than asked if cancelled)."""

    total: int = 0
    asked: int = 0
    changed: list[Path] = field(default_factory=list)
    left_alone: list[Path] = field(default_factory=list)
    cancelled: bool = False

    @property
    def stopped_early(self) -> bool:
        return self.cancelled and self.total < self.asked


class _Relay(QObject):
    measured = Signal(int, object)  # run serial, Outcome
    finished = Signal(int)


class _Task(QRunnable):
    def __init__(self, relay: _Relay, serial: int, jobs: list[tuple[Path, bool, int, object]], stop: threading.Event):
        super().__init__()
        self.setAutoDelete(True)
        self._relay, self._serial, self._jobs, self._stop = relay, serial, jobs, stop

    def run(self) -> None:
        try:
            for path, flip, turns, lens in self._jobs:
                if self._stop.is_set():
                    break
                self._relay.measured.emit(self._serial, autostraighten.measure_file(path, flip, turns, lens))
        finally:
            self._relay.finished.emit(self._serial)


class StraightenBatch(QObject):
    started = Signal(int)            # photos to do
    progressed = Signal(int, int)    # done, total
    finished = Signal(object)        # Summary
    undone = Signal()

    def __init__(self, session: EditSession, parent: QObject | None = None):
        super().__init__(parent)
        self._session = session
        self._relay = _Relay(self)
        self._relay.measured.connect(self._on_measured)
        self._relay.finished.connect(self._on_finished)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._serial = 0
        self._stop = threading.Event()
        self._running = False
        self._total = 0
        self._done = 0
        self._summary = Summary()
        self._before: dict[Path, EditSettings] = {}

    # ---- state ---------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._running

    @property
    def summary(self) -> Summary:
        return self._summary

    def can_undo(self) -> bool:
        return not self._running and bool(self._before)

    # ---- running ---------------------------------------------------------------------------
    def start(self, paths: list[Path]) -> bool:
        """Straighten ``paths``. False when nothing was started (no photos, or a batch is running)."""
        paths = [Path(p) for p in dict.fromkeys(paths)]
        if self._running or not paths:
            return False
        self._serial += 1
        self._stop = threading.Event()
        self._running = True
        self._before = {}
        self._total, self._done = len(paths), 0
        self._summary = Summary(asked=len(paths))
        jobs = []
        for path in paths:
            settings = self._session.settings_of(path)
            jobs.append((path, settings.crop.flip, settings.crop.turns, settings.lens))
        self.started.emit(self._total)
        self.progressed.emit(0, self._total)
        self._pool.start(_Task(self._relay, self._serial, jobs, self._stop))
        return True

    def cancel(self) -> None:
        """Stop after the photo being measured; the ones already done stay done."""
        if self._running:
            self._stop.set()
            self._summary.cancelled = True

    def _on_measured(self, serial: int, outcome: Outcome) -> None:
        if serial != self._serial or not self._running:
            return
        self._done += 1
        self._summary.total += 1
        before = self._session.settings_of(outcome.path)
        after = autostraighten.straightened(before, outcome)
        if after is None:
            self._summary.left_alone.append(outcome.path)
        else:
            self._before[outcome.path] = before
            self._session.apply_to(outcome.path, after)
            self._summary.changed.append(outcome.path)
        self.progressed.emit(self._done, self._total)

    def _on_finished(self, serial: int) -> None:
        if serial != self._serial or not self._running:
            return
        self._running = False
        self.finished.emit(self._summary)

    # ---- undo ----------------------------------------------------------------------------------
    def undo(self) -> None:
        """Put the crop each changed photo had before back. Only the crop (angle and the frame it shrank)
        is restored, so edits made to the photos since, say sliders, are kept."""
        if self._running:
            return
        for path, before in self._before.items():
            self._session.apply_to(path, replace(self._session.settings_of(path), crop=before.crop))
        self._before = {}
        self._summary = Summary()
        self.undone.emit()

    def shutdown(self) -> None:
        self._stop.set()
        self._serial += 1
        self._running = False
        self._pool.waitForDone(5000)
