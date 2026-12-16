"""Vertical icon rails at the left and right edge of the window."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QToolButton, QVBoxLayout, QWidget

from .. import theme
from .icons import icon


@dataclass(frozen=True)
class RailItem:
    name: str
    icon: str
    tooltip: str
    checkable: bool = False
    bottom: bool = False  # placed at the bottom of the rail


DOT_WHITE, DOT_ORANGE = "white", "orange"


class _Dot(QWidget):
    """The small status dot in the corner of a rail button: a filled circle with a ring in the rail's colour."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        size = theme.STORAGE_DOT_PX + 2 * theme.STORAGE_DOT_RING
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.kind = ""
        self.hide()

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self.setVisible(bool(kind))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ring = theme.STORAGE_DOT_RING
        p.setPen(QPen(QColor(theme.BG_APP), ring))
        p.setBrush(QColor(theme.STATUS_WARN if self.kind == DOT_ORANGE else theme.TEXT))
        half = ring / 2
        p.drawEllipse(QRectF(half, half, self.width() - ring, self.height() - ring))


class Rail(QFrame):
    """A column of icon buttons. ``side`` is the edge that carries the hairline."""

    itemToggled = Signal(str, bool)

    def __init__(self, items: list[RailItem], side: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("rail")
        self.setFixedWidth(theme.RAIL_W)
        self.setStyleSheet(
            f"#rail {{ background: {theme.BG_APP}; border-{side}: 1px solid {theme.LINE}; }}"
            f"QToolButton {{ border: none; border-radius: {theme.RADIUS + 2}px; }}"
            f"QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QToolButton:checked {{ background: {theme.ICON_ACTIVE_BG}; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 12, 6, 12)
        layout.setSpacing(8)
        if not any(item.bottom for item in items):
            layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._buttons: dict[str, QToolButton] = {}
        self._tooltips: dict[str, str] = {}
        self._dots: dict[str, _Dot] = {}
        stretched = False
        for item in items:
            if item.bottom and not stretched:
                layout.addStretch(1)
                stretched = True
            button = QToolButton()
            button.setIcon(icon(item.icon, color_on=theme.ICON_ACTIVE_FG))
            button.setIconSize(QSize(theme.ICON_PX + 2, theme.ICON_PX + 2))
            button.setFixedSize(theme.RAIL_BTN, theme.RAIL_BTN)
            button.setToolTip(item.tooltip)
            button.setCheckable(item.checkable)
            button.toggled.connect(lambda on, name=item.name: self.itemToggled.emit(name, on))
            layout.addWidget(button)
            self._buttons[item.name] = button
            self._tooltips[item.name] = item.tooltip

    def button(self, name: str) -> QToolButton:
        return self._buttons[name]

    def set_dot(self, name: str, kind: str, tooltip: str = "") -> None:
        """Show a small dot on a button: ``kind`` is "" (none), "white" or "orange". While a dot shows, the button's
        tooltip is ``tooltip`` (the status sentence); without one it goes back to its own."""
        button = self._buttons[name]
        dot = self._dots.get(name)
        if dot is None:
            dot = self._dots[name] = _Dot(button)
            inset = theme.STORAGE_DOT_INSET - theme.STORAGE_DOT_RING
            dot.move(button.width() - dot.width() - inset, inset)
        dot.set_kind(kind)
        dot.raise_()
        button.setToolTip(tooltip if kind and tooltip else self._tooltips[name])

    def dot(self, name: str) -> str:
        """The dot now showing on a button: "", "white" or "orange"."""
        dot = self._dots.get(name)
        return dot.kind if dot is not None else ""
