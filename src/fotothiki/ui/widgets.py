"""Small reusable widgets: painted controls and the empty state."""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .icons import icon

REVEAL_TEXT = "Show in Explorer" if sys.platform == "win32" else "Show in file manager"


def transparent(widget: QWidget) -> QWidget:
    """Let the parent's background show through (plain QWidgets otherwise paint the app background)."""
    widget.setProperty("transparent", True)
    return widget


def float_bar_stylesheet(name: str) -> str:
    """The look of a bar floating over the bottom of the grid (Auto straighten, Shared galleries)."""
    return (
        f"#{name} {{ background: {theme.BG_FLOAT}; border: 1px solid {theme.LINE_STRONG};"
        f" border-radius: {theme.FLOAT_BAR_RADIUS}px; }}"
        f"#{name} QLabel {{ background: transparent; font-size: {theme.FONT_PX}px; }}"
        f"#{name} QLabel#detail {{ color: {theme.TEXT_DIM}; }}"
        f"#{name} QPushButton {{ background: transparent; border: 1px solid {theme.LINE_STRONG};"
        f" border-radius: {theme.RADIUS}px; padding: 0 10px; height: {theme.FLOAT_BAR_BTN_H}px;"
        f" font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT}; }}"
        f"#{name} QPushButton:hover {{ background: {theme.BG_HOVER}; }}"
        f"#{name} QPushButton#close {{ border: none; padding: 0; width: {theme.FLOAT_BAR_BTN_H}px;"
        f" font-size: {theme.FONT_TITLE_PX}px; color: {theme.TEXT_FAINT}; }}"
        f"#{name} QPushButton#close:hover {{ color: {theme.TEXT}; }}"
        f"#{name} QProgressBar {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE};"
        f" border-radius: {theme.PROGRESS_H // 2 + 1}px; height: {theme.PROGRESS_H}px;"
        f" max-height: {theme.PROGRESS_H}px; }}"
        f"#{name} QProgressBar::chunk {{ background: {theme.ICON_ACTIVE_BG};"
        f" border-radius: {theme.PROGRESS_H // 2}px; }}"
    )


class IconWidget(QWidget):
    """Paints a vector icon at its natural size; sharp at any device pixel ratio."""

    def __init__(self, icon: QIcon, size: int = theme.ICON_PX, parent: QWidget | None = None):
        super().__init__(parent)
        self._icon = icon
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def setIcon(self, icon: QIcon) -> None:
        self._icon = icon
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        self._icon.paint(painter, self.rect())


class ClickableLabel(QLabel):
    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class EmptyState(QWidget):
    """Centred message with an optional button."""

    buttonClicked = Signal()

    def __init__(self, text: str, button_text: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(14)
        label = QLabel(text)
        label.setStyleSheet(f"color: {theme.TEXT_DIM};")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)
        if button_text:
            button = QPushButton(button_text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                f"QPushButton {{ background: {theme.BG_SELECTED}; border: 1px solid {theme.LINE_STRONG};"
                f" border-radius: {theme.RADIUS}px; padding: 7px 18px; }}"
                f"QPushButton:hover {{ background: {theme.BG_HOVER}; }}"
            )
            button.clicked.connect(self.buttonClicked)
            layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)


class ToggleSwitch(QWidget):
    """Small pill switch."""

    toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._checked = False
        self.setFixedSize(theme.TOGGLE_W, theme.TOGGLE_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool) -> None:
        if on != self._checked:
            self._checked = on
            self.update()
            self.toggled.emit(on)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.setChecked(not self._checked)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        track = QRectF(0.5, 0.5, w - 1, h - 1)
        p.setPen(QPen(QColor(theme.ACCENT if self._checked else theme.LINE_STRONG), 1))
        p.setBrush(QColor(theme.ACCENT if self._checked else theme.BG_FIELD))
        p.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        d = h - 8
        x = w - 4 - d if self._checked else 4
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.BG_APP if self._checked else theme.TEXT_DIM))
        p.drawEllipse(QRectF(x, 4, d, d))


class CheckBox(QWidget):
    """A square tick box with its text beside it. Click the box or the text to toggle; disabled, it dims."""

    toggled = Signal(bool)

    def __init__(self, text: str, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = text
        self._checked = checked
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(theme.CHECK_PX + 4)

    def text(self) -> str:
        return self._text

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool) -> None:
        if on != self._checked:
            self._checked = on
            self.update()
            self.toggled.emit(on)

    def sizeHint(self) -> QSize:
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_EDIT_PX)
        return QSize(theme.CHECK_PX + theme.CHECK_GAP + QFontMetrics(font).horizontalAdvance(self._text) + 2,
                     theme.CHECK_PX + 4)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange:
            self.setCursor(Qt.CursorShape.PointingHandCursor if self.isEnabled() else Qt.CursorShape.ArrowCursor)
            self.update()
        super().changeEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if (event.button() == Qt.MouseButton.LeftButton and self.isEnabled()
                and self.rect().contains(event.position().toPoint())):
            self.setChecked(not self._checked)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isEnabled():
            self.setChecked(not self._checked)
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isEnabled()
        size = theme.CHECK_PX
        box = QRectF(0.5, (self.height() - size) / 2 + 0.5, size - 1, size - 1)
        if self._checked:
            fill = theme.ICON_ACTIVE_BG if on else theme.LINE_STRONG
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(fill))
            p.drawRoundedRect(box, theme.CHECK_RADIUS, theme.CHECK_RADIUS)
            p.setPen(QPen(QColor(theme.ICON_ACTIVE_FG if on else theme.TEXT_FAINT), theme.CHECK_TICK_W,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            x, y, w, h = box.x(), box.y(), box.width(), box.height()
            p.drawPolyline([QPointF(x + w * 0.24, y + h * 0.52), QPointF(x + w * 0.44, y + h * 0.72),
                            QPointF(x + w * 0.78, y + h * 0.30)])
        else:
            p.setPen(QPen(QColor(theme.LINE_STRONG if on else theme.LINE), 1))
            p.setBrush(QColor(theme.BG_FIELD))
            p.drawRoundedRect(box, theme.CHECK_RADIUS, theme.CHECK_RADIUS)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_EDIT_PX)
        p.setFont(font)
        p.setPen(QColor(theme.TEXT if on else theme.TEXT_FAINT))
        text_rect = QRectF(size + theme.CHECK_GAP, 0, self.width() - size - theme.CHECK_GAP, self.height())
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.LINE_STRONG), 1, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), theme.CHECK_RADIUS, theme.CHECK_RADIUS)


class SegmentedControl(QWidget):
    """Two or more text segments; the selected one gets a light rounded outline."""

    currentChanged = Signal(int)

    def __init__(self, labels: list[str], current: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self._labels = labels
        self._current = current
        self.setFixedHeight(theme.CONTROL_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def currentIndex(self) -> int:
        return self._current

    def count(self) -> int:
        return len(self._labels)

    def setLabel(self, index: int, label: str) -> None:
        self._labels[index] = label
        self.update()

    def setCurrentIndex(self, index: int) -> None:
        if index != self._current:
            self._current = index
            self.update()
            self.currentChanged.emit(index)

    def _segment(self, index: int) -> QRectF:
        w = self.width() / len(self._labels)
        return QRectF(index * w, 0, w, self.height())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCurrentIndex(min(int(event.position().x() // (self.width() / len(self._labels))), len(self._labels) - 1))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.BG_HOVER))
        p.drawRoundedRect(QRectF(self.rect()), theme.RADIUS, theme.RADIUS)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SMALL_PX + 1)
        for i, label in enumerate(self._labels):
            rect = self._segment(i)
            selected = i == self._current
            enabled = self.isEnabled()
            if selected:
                p.setPen(QPen(QColor(theme.ACCENT if enabled else theme.LINE_STRONG), 2))
                p.setBrush(QColor(theme.BG_FIELD))
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), theme.RADIUS, theme.RADIUS)
            font.setBold(selected)
            p.setFont(font)
            if enabled:
                p.setPen(QColor(theme.TEXT if selected else theme.TEXT_DIM))
            else:
                p.setPen(QColor(theme.TEXT_DIM if selected else theme.TEXT_FAINT))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)


_NUDGE_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down,
               Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)


class ThinSlider(QWidget):
    """A thin line with a hollow round handle. Click or drag to set; double-click resets. ``track`` colours the
    line from left to right (evenly spaced colours); without it, and while disabled, it is plain."""

    valueChanged = Signal(int)

    def __init__(self, minimum: int, maximum: int, value: int, default: int | None = None,
                 step: int = 1, parent: QWidget | None = None, track: tuple[str, ...] = ()):
        super().__init__(parent)
        self._track = track
        self._min = minimum
        self._max = maximum
        self._step = max(1, step)
        self._value = value
        self._default = value if default is None else default
        self.setFixedHeight(theme.SLIDER_H)
        self.setMinimumWidth(theme.SLIDER_W)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(theme.SLIDER_W, theme.SLIDER_H)

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:
        value = max(self._min, min(self._max, value))
        if value != self._value:
            self._value = value
            self.update()
            self.valueChanged.emit(value)

    def _margin(self) -> float:
        return theme.SLIDER_HANDLE_D / 2 + 1

    def _value_at(self, x: float) -> int:
        span = max(1.0, self.width() - 2 * self._margin())
        fraction = (x - self._margin()) / span
        raw = self._min + max(0.0, min(1.0, fraction)) * (self._max - self._min)
        return round((raw - self._min) / self._step) * self._step + self._min

    def event(self, event) -> bool:
        # With keyboard focus the arrow keys belong to the slider, not to window-level shortcuts.
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in _NUDGE_KEYS:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in _NUDGE_KEYS:
            big = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier) or key in (
                Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)
            amount = self._step * (10 if big else 1)
            up = key in (Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_PageUp)
            self.setValue(self._value + (amount if up else -amount))
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._value_at(event.position().x()))

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.setValue(self._value_at(event.position().x()))

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._default)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        m = self._margin()
        cy = self.height() / 2
        span = self.width() - 2 * m
        fraction = (self._value - self._min) / max(1, self._max - self._min)
        hx = m + fraction * span
        enabled = self.isEnabled()
        line = QPen(QColor(theme.LINE_STRONG), 1.5)
        if self._track and enabled:
            colours = QLinearGradient(m, cy, self.width() - m, cy)
            for i, colour in enumerate(self._track):
                colours.setColorAt(i / max(1, len(self._track) - 1), QColor(colour))
            line.setBrush(colours)
        p.setPen(line)
        p.drawLine(QPointF(m, cy), QPointF(self.width() - m, cy))
        ring = theme.TEXT if self.hasFocus() else theme.TEXT_DIM
        p.setPen(QPen(QColor(ring if enabled else theme.TEXT_FAINT), 1.5))
        p.setBrush(QColor(theme.BG_APP))
        r = theme.SLIDER_HANDLE_D / 2
        p.drawEllipse(QPointF(hx, cy), r, r)


class DropdownPicker(QFrame):
    """A field showing the chosen item; with more than one item a click opens a list to choose from.
    Styled by the ``#cardPicker`` rule of the dialog or page that holds it."""

    currentChanged = Signal(int)

    def __init__(self, empty_text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("cardPicker")
        self.empty_text = empty_text
        self.setFixedHeight(theme.CONTROL_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._labels: list[str] = []
        self._current = -1
        self._caret = icon("caret-down", theme.TEXT_DIM)

    def setItems(self, labels: list[str], current: int = 0) -> None:
        self._labels = list(labels)
        self._current = current if 0 <= current < len(labels) else (0 if labels else -1)
        self.setCursor(Qt.CursorShape.PointingHandCursor if len(labels) > 1 else Qt.CursorShape.ArrowCursor)
        self.update()

    def currentIndex(self) -> int:
        return self._current

    def count(self) -> int:
        return len(self._labels)

    def currentText(self) -> str:
        return self._labels[self._current] if 0 <= self._current < len(self._labels) else ""

    def setCurrentIndex(self, index: int) -> None:
        if 0 <= index < len(self._labels) and index != self._current:
            self._current = index
            self.update()
            self.currentChanged.emit(index)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or len(self._labels) < 2:
            return
        menu = QMenu(self)
        for i, text in enumerate(self._labels):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(i == self._current)
            action.triggered.connect(lambda _c=False, i=i: self.setCurrentIndex(i))
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(QColor(theme.TEXT if self._labels else theme.TEXT_FAINT))
        text = self.currentText() or self.empty_text
        shown = QFontMetrics(self.font()).elidedText(text, Qt.TextElideMode.ElideRight, max(10, self.width() - 52))
        p.drawText(QRectF(12, 0, self.width() - 40, self.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)
        if len(self._labels) > 1:
            size = theme.ICON_PX - 6
            self._caret.paint(p, self.width() - size - 10, (self.height() - size) // 2, size, size)
