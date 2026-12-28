"""The bar at the bottom of the grid for "Apply preset": progress with Cancel, then "<preset> applied to N photos"
with Undo and a close button. It is the Auto straighten bar with other words and without "Select them"."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from ..presets_batch import PresetsBatch, Summary
from .straighten_bar import StraightenBar, photos_text
from .widgets import float_bar_stylesheet


def running_text(done: int, total: int) -> str:
    return f"Applying {min(done + 1, total)} of {total}…"


def done_text(summary: Summary) -> str:
    total = summary.asked if summary.stopped_early else summary.total
    stopped = "Stopped. " if summary.stopped_early else ""
    if not summary.changed:
        return f"{stopped}Nothing changed." if summary.total else "Stopped. Nothing changed."
    if summary.stopped_early:
        return f"{stopped}{summary.preset} applied to {len(summary.changed)} of {photos_text(total)}."
    return f"{stopped}{summary.preset} applied to {photos_text(len(summary.changed))}."


def left_alone_text(count: int) -> str:
    if count == 0:
        return ""
    if count == 1:
        return "1 already looked like this."
    return f"{count} already looked like this."


class PresetBar(StraightenBar):
    def __init__(self, batch: PresetsBatch, parent: QWidget | None = None):
        super().__init__(batch, parent)  # the batch has the same signals and methods as the straighten one
        self.setObjectName("presetBar")
        self.setStyleSheet(float_bar_stylesheet("presetBar"))

    def _on_started(self, total: int) -> None:
        super()._on_started(total)
        self.message.setText(running_text(0, total))

    def _on_progress(self, done: int, total: int) -> None:
        self.progress.setValue(done)
        self.message.setText(running_text(done, total))

    def _on_finished(self, summary: Summary) -> None:
        self.message.setText(done_text(summary))
        self.detail.setText(left_alone_text(len(summary.left_alone)))
        self._show_parts(running=False, detail=bool(summary.left_alone), undo=bool(summary.changed))
        self.show()
        self.raise_()
