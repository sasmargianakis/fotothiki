"""The bar at the bottom of the grid after tagging: what was done, with Undo and a close button."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from .. import theme
from .tag_actions import TagActions
from .widgets import float_bar_stylesheet


class TagBar(QFrame):
    resized = Signal()  # its size changed: the user puts it back in place

    def __init__(self, actions: TagActions, parent: QWidget | None = None):
        super().__init__(parent)
        self._actions = actions
        self.setObjectName("tagBar")
        self.setFixedHeight(theme.FLOAT_BAR_H)
        self.setStyleSheet(
            float_bar_stylesheet("tagBar")
            + "#tagBar QLabel#message { font-weight: bold; }"
            + f"#tagBar QPushButton#undo {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG};"
              f" border-color: {theme.ICON_ACTIVE_BG}; }}"
            + f"#tagBar QPushButton#undo:hover {{ background: {theme.TEXT}; }}"
        )
        self.message = QLabel()
        self.message.setObjectName("message")
        self.undo_button = self._button("Undo", "undo")
        self.close_button = self._button("×", "close")
        self.close_button.setToolTip("Close")
        self.undo_button.clicked.connect(actions.undo)
        self.close_button.clicked.connect(actions.forget)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(12)
        for widget in (self.message, self.undo_button, self.close_button):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignVCenter)

        actions.changed.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _button(text: str, name: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def refresh(self) -> None:
        report = self._actions.report
        if report is not None:
            self.message.setText(report.text)
        self.setVisible(report is not None)
        self.adjustSize()
        self.resized.emit()
        if report is not None:
            self.raise_()

    def text(self) -> str:
        """The main line (for tests)."""
        return self.message.text()
