"""The bar at the bottom of the grid for Auto straighten: progress with Cancel, then the result with
"Select them", Undo and a close button. Talks to the batch runner only; selecting goes out as a signal."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from .. import theme
from ..straighten_batch import StraightenBatch, Summary
from .widgets import float_bar_stylesheet


def photos_text(count: int) -> str:
    return f"{count} photo" if count == 1 else f"{count} photos"


def running_text(done: int, total: int) -> str:
    return f"Straightening {min(done + 1, total)} of {total}…"


def done_text(summary: Summary) -> str:
    changed = len(summary.changed)
    total = summary.asked if summary.stopped_early else summary.total
    stopped = "Stopped. " if summary.stopped_early else ""
    if changed == total and total:
        return f"{stopped}Straightened {photos_text(total)}."
    if changed == 0:
        return f"{stopped}Nothing straightened."
    return f"{stopped}Straightened {changed} of {photos_text(total)}."


def left_alone_text(count: int) -> str:
    if count == 0:
        return ""
    if count == 1:
        return "1 had no clear horizon and was left as it was."
    return f"{count} had no clear horizon and were left as they were."


def select_text(count: int) -> str:
    return "Select it" if count == 1 else "Select them"


class StraightenBar(QFrame):
    selectRequested = Signal(list)  # paths of the photos that were left alone
    resized = Signal()              # its size changed: the user puts it back in the middle

    def __init__(self, batch: StraightenBatch, parent: QWidget | None = None):
        super().__init__(parent)
        self._batch = batch
        self.setObjectName("straightenBar")
        self.setFixedHeight(theme.FLOAT_BAR_H)
        self.setStyleSheet(float_bar_stylesheet("straightenBar"))

        self.message = QLabel()
        self.detail = QLabel()
        self.detail.setObjectName("detail")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(theme.FLOAT_BAR_PROGRESS_W)
        self.cancel_button = self._button("Cancel", "cancel")
        self.select_button = self._button("Select them", "select")
        self.undo_button = self._button("Undo", "undo")
        self.close_button = self._button("×", "close")
        self.close_button.setToolTip("Close")
        self.cancel_button.clicked.connect(batch.cancel)
        self.select_button.clicked.connect(self._on_select)
        self.undo_button.clicked.connect(batch.undo)
        self.close_button.clicked.connect(self.hide)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(12)
        for widget in (self.message, self.detail, self.progress, self.cancel_button, self.select_button,
                       self.undo_button, self.close_button):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._undone_timer = QTimer(self)
        self._undone_timer.setSingleShot(True)
        self._undone_timer.setInterval(theme.FLOAT_BAR_UNDONE_MS)
        self._undone_timer.timeout.connect(self.hide)

        batch.started.connect(self._on_started)
        batch.progressed.connect(self._on_progress)
        batch.finished.connect(self._on_finished)
        batch.undone.connect(self._on_undone)
        self.hide()

    def _button(self, text: str, name: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def _show_parts(self, running: bool, detail: bool = False, select: bool = False, undo: bool = False) -> None:
        self.progress.setVisible(running)
        self.cancel_button.setVisible(running)
        self.detail.setVisible(detail)
        self.select_button.setVisible(select)
        self.undo_button.setVisible(undo)
        self.close_button.setVisible(not running)
        self.adjustSize()
        self.resized.emit()

    def _on_started(self, total: int) -> None:
        self._undone_timer.stop()
        self.progress.setRange(0, total)
        self.progress.setValue(0)
        self.message.setText(running_text(0, total))
        self._show_parts(running=True)
        self.show()
        self.raise_()

    def _on_progress(self, done: int, total: int) -> None:
        self.progress.setValue(done)
        self.message.setText(running_text(done, total))

    def _on_finished(self, summary: Summary) -> None:
        self.message.setText(done_text(summary))
        left = summary.left_alone
        self.detail.setText(left_alone_text(len(left)))
        self.select_button.setText(select_text(len(left)))
        self._show_parts(running=False, detail=bool(left), select=bool(left), undo=bool(summary.changed))
        self.show()
        self.raise_()

    def _on_undone(self) -> None:
        self.message.setText("Undone.")
        self._show_parts(running=False)
        self._undone_timer.start()

    def _on_select(self) -> None:
        paths: list[Path] = list(self._batch.summary.left_alone)
        if paths:
            self.selectRequested.emit(paths)

    # ---- for tests ----------------------------------------------------------------------------
    def texts(self) -> tuple[str, str]:
        """(the main line, the dim line); the dim one is "" while it is hidden."""
        return self.message.text(), self.detail.text() if not self.detail.isHidden() else ""
