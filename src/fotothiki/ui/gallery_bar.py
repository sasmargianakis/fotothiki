"""The bar at the bottom of the grid for an upload whose dialog was hidden: progress with Cancel, then the
link with Copy link, or the problem with Try again. Talks to the gallery manager only."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from .. import theme
from ..core import share
from ..galleries import FINISHED, RUNNING, GalleryManager
from .widgets import float_bar_stylesheet


def running_text(done: int, total: int) -> str:
    return f"Uploading {min(done + 1, total)} of {total}…"


def online_text(title: str, adding: bool = False) -> str:
    return f"Added to “{title}”." if adding else f"“{title}” is online."


class GalleryBar(QFrame):
    resized = Signal()  # its size changed: the user puts it back in place

    def __init__(self, manager: GalleryManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._manager = manager
        self.setObjectName("galleryBar")
        self.setFixedHeight(theme.FLOAT_BAR_H)
        self.setStyleSheet(float_bar_stylesheet("galleryBar"))

        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(theme.FLOAT_BAR_PROGRESS_W)
        self.cancel_button = self._button("Cancel", "cancel")
        self.copy_button = self._button("Copy link", "copy")
        self.retry_button = self._button("Try again", "retry")
        self.close_button = self._button("×", "close")
        self.close_button.setToolTip("Close")
        self.cancel_button.clicked.connect(manager.cancel)
        self.copy_button.clicked.connect(self.copy_link)
        self.retry_button.clicked.connect(manager.resume)
        self.close_button.clicked.connect(manager.dismiss)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(12)
        for widget in (self.message, self.progress, self.cancel_button, self.copy_button, self.retry_button,
                       self.close_button):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(theme.COPIED_MS)
        self._copy_timer.timeout.connect(lambda: self.copy_button.setText("Copy link"))

        manager.jobChanged.connect(self.sync)
        manager.progressChanged.connect(self._on_progress)
        self.sync()

    def _button(self, text: str, name: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def _parts(self, running: bool = False, copy: bool = False, retry: bool = False) -> None:
        self.progress.setVisible(running)
        self.cancel_button.setVisible(running)
        self.copy_button.setVisible(copy)
        self.retry_button.setVisible(retry)
        self.close_button.setVisible(not running)
        self.adjustSize()
        self.resized.emit()

    def sync(self) -> None:
        m = self._manager
        result = m.result
        if m.dialog_open or m.job_state not in (RUNNING, FINISHED):
            self.hide()
            return
        if m.job_state == RUNNING:
            done, total, bytes_done, bytes_total = m.progress
            self.progress.setRange(0, max(1, bytes_total))
            self.progress.setValue(min(bytes_done, max(1, bytes_total)))
            self.message.setText(self._manager.bringing or running_text(done, total))
            self.cancel_button.setEnabled(True)
            self._parts(running=True)
        elif result is not None:
            if result.state == share.DONE and result.online:
                self.message.setText(result.message or online_text(result.title, result.adding))
                self.copy_button.setText("Copy link")
                self._parts(copy=True)
            else:
                self.message.setText(result.message or "Something went wrong.")
                self._parts(retry=result.state == share.STOPPED)
        else:
            self.hide()
            return
        self.show()
        self.raise_()

    def _on_progress(self, done: int, total: int, bytes_done: int, bytes_total: int) -> None:
        if self._manager.job_state == RUNNING and not self.isHidden():
            self.progress.setRange(0, max(1, bytes_total))
            self.progress.setValue(min(bytes_done, max(1, bytes_total)))
            self.message.setText(self._manager.bringing or running_text(done, total))

    def copy_link(self) -> None:
        result = self._manager.result
        if result is not None and result.url:
            QApplication.clipboard().setText(result.url)
            self.copy_button.setText("Copied ✓")
            self._copy_timer.start()

    # ---- for tests ----------------------------------------------------------------------------------
    def texts(self) -> str:
        return self.message.text()
