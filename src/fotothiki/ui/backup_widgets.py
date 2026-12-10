"""Small widgets shared by the Backup page and its dialogs."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget


def role_label(text: str = "", role: str = "") -> QLabel:
    """A label whose colour comes from the ``role`` rules of the style sheet (dim, faint, ok, warn, ...)."""
    label = QLabel(text)
    if role:
        label.setProperty("role", role)
    return label


def set_role(label: QLabel, role: str) -> None:
    """Change a label's colour role and make the style sheet pick it up."""
    label.setProperty("role", role)
    label.style().unpolish(label)
    label.style().polish(label)


class ElidedLabel(QLabel):
    """A one-line label that cuts its text with an ellipsis instead of widening its row."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        super().setText("")
        self.update()

    def text(self) -> str:
        return self._full

    def minimumSizeHint(self) -> QSize:
        self.ensurePolished()
        return QSize(20, QFontMetrics(self.font()).height())

    def sizeHint(self) -> QSize:
        self.ensurePolished()  # the style sheet sets the font size
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self._full) + 2, fm.height())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(QColor(self.palette().windowText().color()))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self.font()).elidedText(self._full, Qt.TextElideMode.ElideRight, self.width()))
