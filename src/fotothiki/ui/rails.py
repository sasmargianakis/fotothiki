"""Vertical icon rails at the left and right edge of the window."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, Signal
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

    def button(self, name: str) -> QToolButton:
        return self._buttons[name]
