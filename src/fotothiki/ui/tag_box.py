"""The tag box: a small popup, opened for some photos, that puts tags on them and takes tags off.

It looks and behaves like the name field of the People tool (``face_overlay.NamePopup``): a popup with a
field, a few choices under it, Up / Down to choose, Enter to take the choice, Esc or a click outside to close.
Differences: Enter keeps the box open for the next tag, and the chips of the tags the photos already carry
sit above the field. The box does the tagging through ``TagActions`` (so the bar under the grid hears of
it) and redraws itself when ``TagManager.changed`` is emitted.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QVBoxLayout, QWidget

from .. import theme
from ..core import tagnames
from ..tags import TagManager
from .icons import icon

_USED_LATELY = "Used lately"
_FOOTER = "Enter adds · ↑ ↓ choose · Esc closes"


def heading_text(count: int) -> str:
    return f"Tag {count} photo" if count == 1 else f"Tag {count} photos"


def partial_text(name: str, have: int, total: int) -> str:
    return f"{name} · {have} of {total}"


def _font(widget: QWidget, px: int) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(px)
    return font


# ---------------------------------------------------------------------------
# A chip: a tag the photos already carry
# ---------------------------------------------------------------------------
class _Chip(QWidget):
    """A tag of the photos. Solid when all of them have it, dashed and dim when only some do. × takes the tag
    off all of them; a click on a dashed chip's text puts it on all."""

    def __init__(self, box: TagBox, name: str, have: int, total: int):
        super().__init__(box)
        self._box, self.name, self.have, self.total = box, name, have, total
        self.partial = have < total
        self.label = partial_text(name, have, total) if self.partial else name
        self._font = _font(self, theme.FONT_EDIT_PX)
        self._hover_x = False
        metrics = QFontMetrics(self._font)
        room = box.inner_width() - 2 * theme.TAG_CHIP_PAD - theme.TAG_CHIP_X_PX - 6
        self._text = metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, room)
        self.setFixedSize(metrics.horizontalAdvance(self._text) + 2 * theme.TAG_CHIP_PAD + 6 + theme.TAG_CHIP_X_PX,
                          theme.TAG_CHIP_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"On {have} of {total} photos: click to put it on all, × takes it off"
                        if self.partial else f"On all {total} photos: × takes it off")

    def _x_rect(self) -> QRect:
        return QRect(self.width() - theme.TAG_CHIP_PAD - theme.TAG_CHIP_X_PX, 0, theme.TAG_CHIP_X_PX + 4,
                     self.height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        pen = QPen(QColor(theme.LINE_STRONG), 1)
        if self.partial:
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        else:
            painter.setBrush(QColor(theme.BG_HOVER))
        painter.setPen(pen)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        painter.setFont(self._font)
        painter.setPen(QColor(theme.TEXT_DIM if self.partial else theme.TEXT))
        painter.drawText(QRect(theme.TAG_CHIP_PAD, 0, self.width(), self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)
        painter.setPen(QColor(theme.TEXT if self._hover_x else theme.TEXT_DIM))
        painter.drawText(self._x_rect(), Qt.AlignmentFlag.AlignCenter, "×")

    def mouseMoveEvent(self, event) -> None:
        over = self._x_rect().contains(event.position().toPoint())
        if over != self._hover_x:
            self._hover_x = over
            self.update()

    def leaveEvent(self, event) -> None:
        self._hover_x = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.rect().contains(event.position().toPoint()):
            return
        if self._x_rect().contains(event.position().toPoint()):
            self._box.take_off(self.name)
        elif self.partial:
            self._box.put_on(self.name)


class _Chips(QWidget):
    """The chips, wrapped into lines."""

    def __init__(self, box: TagBox):
        super().__init__(box)
        self._box = box
        self.chips: list[_Chip] = []

    def set_tags(self, tags: list[tuple[str, int]], total: int) -> None:
        for chip in self.chips:
            chip.hide()
            chip.deleteLater()
        self.chips = [_Chip(self._box, name, have, total) for name, have in tags]
        width = self._box.inner_width()
        x = y = 0
        for chip in self.chips:
            if x and x + chip.width() > width:
                x, y = 0, y + theme.TAG_CHIP_H + theme.TAG_CHIP_GAP
            chip.setParent(self)
            chip.move(x, y)
            chip.show()
            x += chip.width() + theme.TAG_CHIP_GAP
        self.setFixedSize(width, (y + theme.TAG_CHIP_H + 8) if self.chips else 0)  # 8: room above the field
        self.setVisible(bool(self.chips))


# ---------------------------------------------------------------------------
# A choice under the field
# ---------------------------------------------------------------------------
class _Row(QWidget):
    def __init__(self, box: TagBox, index: int, text: str, name: str, kind: str, count: int):
        super().__init__(box)
        self._box, self.index, self.text, self.name, self.kind, self.count = box, index, text, name, kind, count
        self.setFixedHeight(theme.TAG_ROW_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._icon = icon("tag", theme.TEXT_DIM)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._box.current == self.index:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED))
            painter.drawRoundedRect(self.rect(), 5, 5)
        left, right = 6, 8
        font = _font(self, theme.FONT_PX)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        if self.kind == "tag":
            side = theme.TAG_ROW_ICON_PX
            self._icon.paint(painter, QRect(left, (self.height() - side) // 2, side, side))
            left += side + 8
            number = str(self.count)
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(QRect(0, 0, self.width() - right, self.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, number)
            right += metrics.horizontalAdvance(number) + 10
        painter.setPen(QColor(theme.TEXT if self.kind == "tag" else theme.TEXT_DIM))
        text = metrics.elidedText(self.text, Qt.TextElideMode.ElideRight, self.width() - left - right)
        painter.drawText(QRect(left, 0, self.width() - left - right, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    def enterEvent(self, event) -> None:
        self._box.highlight(self.index)
        super().enterEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._box.pick(self.index)


# ---------------------------------------------------------------------------
# The box
# ---------------------------------------------------------------------------
class TagBox(QFrame):
    closed = Signal()

    def __init__(self, tags: TagManager, actions, paths: list[Path], parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.tags = tags
        self._actions = actions  # TagActions: add / remove, which also tell the bar
        seen: dict[Path, None] = {}
        for path in paths:
            seen[Path(path)] = None
        self.paths = list(seen)
        self._rows: list[_Row] = []
        self.current = 0
        self._moved = False  # the arrow keys (or the pointer) chose a row
        self._anchor: tuple[QPoint, str, QRect | None] | None = None

        self.setObjectName("tagBox")
        self.setFixedWidth(theme.TAG_BOX_W)
        self.setStyleSheet(
            f"#tagBox {{ background: {theme.BG_FLOAT}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.TAG_BOX_RADIUS}px; }}"
            f"#tagBox QWidget {{ background: transparent; }}"
            f"#tagBox QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.TEXT_DIM};"
            f" border-radius: 4px; padding: 0 10px; color: {theme.TEXT}; font-size: {theme.FONT_PX}px; }}"
            f"#tagBox QLineEdit:placeholder {{ color: {theme.TEXT_FAINT}; }}"
            f"#tagBox QFrame#tagFootLine {{ background: {theme.LINE}; border: none; }}")

        self.heading = QLabel(heading_text(len(self.paths)))
        self.heading.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        self._chips = _Chips(self)
        self.field = QLineEdit()
        self.field.setPlaceholderText("Add a tag")
        self.field.setFixedHeight(theme.TAG_FIELD_H)
        self.field.setMaxLength(tagnames.NAME_MAX)
        self.field.installEventFilter(self)
        self._lately = QLabel(_USED_LATELY)
        self._lately.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        self._rows_box = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_box)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(theme.TAG_ROW_GAP)
        self._foot_line = QFrame()
        self._foot_line.setObjectName("tagFootLine")
        self._foot_line.setFixedHeight(1)
        self._foot = QLabel(_FOOTER)
        self._foot.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_EDIT_PX}px;")

        layout = QVBoxLayout(self)
        pad = theme.TAG_BOX_PAD
        layout.setContentsMargins(pad, pad, pad, pad)
        layout.setSpacing(0)
        layout.addWidget(self.heading)
        layout.addSpacing(7)
        layout.addWidget(self._chips)
        layout.addWidget(self.field)
        layout.addSpacing(8)
        layout.addWidget(self._lately)
        layout.addSpacing(3)
        layout.addWidget(self._rows_box)
        layout.addSpacing(theme.TAG_FOOT_GAP)
        layout.addWidget(self._foot_line)
        layout.addSpacing(theme.TAG_FOOT_GAP)
        layout.addWidget(self._foot)

        self.field.textChanged.connect(self._on_text)
        tags.changed.connect(self._on_changed)
        tags.begin_box()
        self._rebuild(keep=False)
        self.field.setFocus()

    def inner_width(self) -> int:
        return theme.TAG_BOX_W - 2 - 2 * theme.TAG_BOX_PAD

    # ---- what is offered ---------------------------------------------------------------------------
    def _on_all(self) -> set[str]:
        """The tags (case folded) that every one of the photos has."""
        total = len(self.paths)
        return {name.casefold() for name, have in self.tags.selection_tags(self.paths) if have >= total}

    def entries(self) -> list[tuple[str, str, str, int]]:
        """(row text, tag name, kind, count) for every row: "tag" for a tag that exists, "new" for one to create."""
        text = tagnames.clean(self.field.text())
        low = text.casefold()
        if not text:
            full = self._on_all()
            return [(n, n, "tag", self.tags.count(n)) for n in self.tags.recent() if n.casefold() not in full]
        found = [t for t in self.tags.tags() if low in t.name.casefold()]
        found.sort(key=lambda t: (not t.name.casefold().startswith(low), -t.photos, t.name.casefold(), t.name))
        rows = [(t.name, t.name, "tag", t.photos) for t in found[:theme.TAG_SUGGEST_MAX]]
        if not any(t.name.casefold() == low for t in self.tags.tags()):
            rows.append((f"＋ New tag “{text}”", text, "new", 0))
        return rows

    def _rebuild(self, keep: bool = True) -> None:
        old = self.current if keep else 0
        selected = self.tags.selection_tags(self.paths)
        self._chips.set_tags(selected, len(self.paths))
        for row in self._rows:
            self._rows_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows = []
        entries = self.entries()
        for i, (text, name, kind, count) in enumerate(entries):
            row = _Row(self, i, text, name, kind, count)
            self._rows_layout.addWidget(row)
            self._rows.append(row)
        self.current = min(old, max(0, len(self._rows) - 1))
        if not keep:
            self._moved = False
        self._lately.setVisible(not self.field.text().strip() and bool(self._rows))
        self._rows_box.setVisible(bool(self._rows))
        self._chips.setVisible(bool(self._chips.chips))
        self.layout().invalidate()
        self.adjustSize()
        self._place()
        self.update()

    def _on_text(self, _text: str) -> None:
        self._rebuild(keep=False)

    def _on_changed(self) -> None:
        self._rebuild(keep=True)

    # ---- for the tests ------------------------------------------------------------------------------
    def choices(self) -> list[str]:
        return [row.text for row in self._rows]

    def counts(self) -> list[int]:
        return [row.count for row in self._rows]

    def chips(self) -> list[tuple[str, bool]]:
        """(tag, True when only some of the photos have it) for each chip."""
        return [(chip.name, chip.partial) for chip in self._chips.chips]

    def chip_labels(self) -> list[str]:
        return [chip.label for chip in self._chips.chips]

    def type(self, text: str) -> None:
        self.field.setText(text)

    # ---- choosing ----------------------------------------------------------------------------------
    def highlight(self, index: int) -> None:
        if 0 <= index < len(self._rows) and index != self.current:
            self.current = index
            for row in self._rows:
                row.update()

    def pick(self, index: int) -> None:
        if 0 <= index < len(self._rows):
            self.put_on(self._rows[index].name)

    def put_on(self, name: str) -> None:
        """Put the tag on all the photos; the field is cleared and the box stays open for the next tag."""
        self._actions.add(self.paths, name)
        if self.field.text():
            self.field.clear()  # rebuilds
        else:
            self._rebuild(keep=False)
        self.field.setFocus()

    def take_off(self, name: str) -> None:
        self._actions.remove(self.paths, name)
        self._rebuild(keep=True)
        self.field.setFocus()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.field and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._moved = True
                self.highlight(min(self.current + 1, len(self._rows) - 1))
                return True
            if key == Qt.Key.Key_Up:
                self._moved = True
                self.highlight(max(self.current - 1, 0))
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # With nothing typed and no row chosen Enter must not tag the photos with whatever "used
                # lately" lists first: it just closes the box.
                if self._rows and (self._moved or tagnames.clean(self.field.text())):
                    self.pick(self.current)
                elif not tagnames.clean(self.field.text()):
                    self.close()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        try:
            self.tags.changed.disconnect(self._on_changed)
        except (RuntimeError, TypeError):
            pass
        self.closed.emit()

    # ---- where it is -------------------------------------------------------------------------------
    def show_at(self, point: QPoint, corner: str = "tl", bounds: QRect | None = None) -> None:
        """Show with ``corner`` ("tl" top left, "bl" bottom left, "c" centre) at the global ``point``, moved
        so that the box stays inside ``bounds`` (the window, in global coordinates)."""
        self._anchor = (point, corner, bounds)
        self.adjustSize()
        self._place()
        self.show()
        self.field.setFocus()

    def _place(self) -> None:
        if self._anchor is None:
            return
        point, corner, bounds = self._anchor
        x, y = point.x(), point.y()
        if corner == "bl":
            y -= self.height()
        elif corner == "c":
            x, y = x - self.width() // 2, y - self.height() // 2
        if bounds is not None:
            edge = theme.TAG_BOX_EDGE
            x = max(bounds.left() + edge, min(x, bounds.right() - edge - self.width() + 1))
            y = max(bounds.top() + edge, min(y, bounds.bottom() - edge - self.height() + 1))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(theme.TAG_BOX_W, hint.height())
