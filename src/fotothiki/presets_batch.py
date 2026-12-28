"""Put one Lightroom preset on many photos, through the edit session, with progress, Cancel and Undo.

Modelled on ``straighten_batch``: every photo goes through ``EditSession.settings_of`` / ``apply_to``, so the photo
being edited, the unsaved-edit bookkeeping and the thumbnail refresh (``editsSaved``) behave as for copy and paste.
Nothing is measured, so there is no worker thread: the photos are done in small chunks on the GUI thread, driven by
a timer, which keeps the window responsive. Originals are never modified; the look goes into the sidecars.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from .core import lrpresets
from .core.develop import EditSettings
from .editing import EditSession

CHUNK_MS = 25  # the GUI thread is given back after about this long


@dataclass
class Summary:
    """What a finished batch did. ``total`` counts the photos looked at (fewer than asked if cancelled)."""

    preset: str = ""
    total: int = 0
    asked: int = 0
    changed: list[Path] = field(default_factory=list)
    left_alone: list[Path] = field(default_factory=list)  # already looked like this
    cancelled: bool = False

    @property
    def stopped_early(self) -> bool:
        return self.cancelled and self.total < self.asked


class PresetsBatch(QObject):
    started = Signal(int)            # photos to do
    progressed = Signal(int, int)    # done, total
    finished = Signal(object)        # Summary
    undone = Signal()

    def __init__(self, session: EditSession, parent: QObject | None = None):
        super().__init__(parent)
        self._session = session
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._step)
        self._running = False
        self._queue: list[Path] = []
        self._preset: lrpresets.Preset | None = None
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
    def start(self, preset: lrpresets.Preset, paths: list[Path]) -> bool:
        """Put ``preset`` on ``paths``. False when nothing was started (no photos, or a batch is running)."""
        paths = [Path(p) for p in dict.fromkeys(paths)]
        if self._running or not paths:
            return False
        self._running = True
        self._preset = preset
        self._queue = paths
        self._before = {}
        self._summary = Summary(preset=preset.name, asked=len(paths))
        self.started.emit(len(paths))
        self.progressed.emit(0, len(paths))
        self._timer.start()
        return True

    def cancel(self) -> None:
        """Stop after the photo being done; the ones already done keep the preset."""
        if self._running:
            self._summary.cancelled = True
            self._timer.stop()
            self._finish()

    def _step(self) -> None:
        if not self._running or self._preset is None:
            self._timer.stop()
            return
        deadline = time.perf_counter() + CHUNK_MS / 1000
        while self._queue:
            path = self._queue.pop(0)
            before = self._session.settings_of(path)
            after = lrpresets.apply(before, self._preset)
            self._summary.total += 1
            if after == before:
                self._summary.left_alone.append(path)
            else:
                self._before[path] = before
                self._session.apply_to(path, after)
                self._summary.changed.append(path)
            if time.perf_counter() >= deadline:
                break  # at least one photo a step, then the window gets its turn
        self.progressed.emit(self._summary.total, self._summary.asked)
        if not self._queue:
            self._timer.stop()
            self._finish()

    def _finish(self) -> None:
        self._running = False
        self._queue = []
        self.finished.emit(self._summary)

    # ---- undo ----------------------------------------------------------------------------------
    def undo(self) -> None:
        """Give every changed photo the look it had: sliders, colour grade and preset name. Its crop, spots and
        lens correction are the ones it has now, in case they were changed since."""
        if self._running:
            return
        for path, before in self._before.items():
            current = self._session.settings_of(path)
            self._session.apply_to(path, current.with_look(before).with_lens(current))
        self._before = {}
        self._summary = Summary()
        self.undone.emit()

    def shutdown(self) -> None:
        self._timer.stop()
        self._running = False
        self._queue = []
