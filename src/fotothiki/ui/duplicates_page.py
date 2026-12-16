"""The Find duplicates page: what the scan found, one list per kind, and the bar that moves marked photos to
the Trash. It shows what ``DuplicateManager`` knows and asks it to act; the marks themselves are decided in
``core.dupmarks``.

The list can hold tens of thousands of rows, so it is a model and a painting delegate with one fixed row
height; pictures are asked for only while a row is painted.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QAbstractListModel,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QListView,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..core import dupmarks as dm
from ..core import duplicates as dup
from ..core.dupmarks import Row, size_text
from ..duplicates import DuplicateManager
from ..editing import EditSession
from ..state import AppState
from .backup_widgets import ElidedLabel
from .photo_grid import ThumbnailLoader
from .trash_actions import _NAMES_SHOWN, TRASH_LABEL, _plural
from .widgets import SegmentedControl, transparent

ROW_ROLE = Qt.ItemDataRole.UserRole + 1

_KIND_TEXT = {dup.KIND_IDENTICAL: "Identical file", dup.KIND_EDIT_COPY: "Edited copy", dup.KIND_SAME_SHOT: "Same shot"}
_LOOK_TEXT = {
    dup.LOOK_SAME: "looks the same",
    dup.LOOK_SLIGHT: "slight change",
    dup.LOOK_EDITED: "clearly edited",
    dup.LOOK_CROPPED: "cropped",
    dup.LOOK_UNKNOWN: "not compared",
}
_CHOICE_INDEX = {dm.CHOICE_ORIGINALS: 0, dm.CHOICE_COPIES: 1, dm.CHOICE_BOTH: 2}


STOPPED_TEXT = "The search stopped on an error before the last folder"


def count_text(n: int) -> str:
    return f"{n:,}"


def _photos(n: int) -> str:
    return f"{n:,} photo" if n == 1 else f"{n:,} photos"


def _folders(n: int) -> str:
    return "1 folder" if n == 1 else f"{n:,} folders"


def _font(px: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setPixelSize(px)
    font.setBold(bold)
    return font


def _meta_text(manager: DuplicateManager, photo, role: str) -> str:
    parts = [size_text(photo.size)]
    dims = manager.dims(photo)
    if dims:
        parts.append(f"{dims[0]} × {dims[1]}")
    parts.append(role)
    return " · ".join(parts)


def paint_pill(painter: QPainter, corner: QPoint, goes: bool) -> None:
    """The Keep (green) or Trash (orange) tag in the corner of a picture."""
    text = "Trash" if goes else "Keep"
    font = _font(theme.DUP_PILL_PX, True)
    width = QFontMetrics(font).horizontalAdvance(text) + 14
    rect = QRectF(corner.x(), corner.y(), width, theme.DUP_PILL_H)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(theme.STATUS_WARN if goes else theme.STATUS_OK))
    painter.drawRoundedRect(rect, 4, 4)
    painter.setFont(font)
    painter.setPen(QColor(theme.ICON_ACTIVE_FG))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
    painter.restore()


def paint_picture(painter: QPainter, box: QRect, pixmap, goes: bool, background: str, failed: bool = False,
                  tight: bool = False) -> None:
    """A picture fitted in its box with the Keep / Trash tag; a photo that goes is dimmed and outlined.
    ``tight`` draws the box (and its outline and tag) around the picture itself, not the space it was given."""
    if tight and pixmap is not None and not pixmap.isNull():
        inner = box.adjusted(theme.DUP_OUTLINE_W, theme.DUP_OUTLINE_W, -theme.DUP_OUTLINE_W, -theme.DUP_OUTLINE_W)
        fitted = pixmap.size().scaled(inner.size(), Qt.AspectRatioMode.KeepAspectRatio)
        shrunk = QRect(0, 0, fitted.width() + 2 * theme.DUP_OUTLINE_W, fitted.height() + 2 * theme.DUP_OUTLINE_W)
        shrunk.moveCenter(box.center())
        box = shrunk
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(background))
    painter.drawRoundedRect(QRectF(box), 5, 5)
    inner = box.adjusted(theme.DUP_OUTLINE_W, theme.DUP_OUTLINE_W, -theme.DUP_OUTLINE_W, -theme.DUP_OUTLINE_W)
    if pixmap is not None and not pixmap.isNull():
        scaled = pixmap.size().scaled(inner.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(0, 0, scaled.width(), scaled.height())
        target.moveCenter(inner.center())
        painter.save()
        if goes:
            painter.setOpacity(theme.DUP_TRASH_OPACITY)
        painter.drawPixmap(target, pixmap)
        painter.restore()
    elif failed:
        painter.setPen(QColor(theme.TEXT_FAINT))
        painter.setFont(_font(theme.FONT_EDIT_PX))
        painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, "Cannot show")
    if goes:
        painter.setPen(QPen(QColor(theme.STATUS_WARN), theme.DUP_OUTLINE_W))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        half = theme.DUP_OUTLINE_W / 2
        painter.drawRoundedRect(QRectF(box).adjusted(half, half, -half, -half), 5, 5)
    painter.restore()
    paint_pill(painter, box.topLeft() + QPoint(6, 6), goes)


def picture_boxes(rect: QRect) -> tuple[QRect, QRect]:
    """Where the two pictures of a list row are: (original, copy)."""
    top = rect.top() + theme.DUP_ROW_PAD
    left = QRect(rect.left() + 4, top, theme.DUP_PICTURE_W, theme.DUP_PICTURE_H)
    right = QRect(left.right() + 1 + theme.DUP_PAIR_GAP, top, theme.DUP_PICTURE_W, theme.DUP_PICTURE_H)
    return left, right


class RowModel(QAbstractListModel):
    """The rows of the kind being shown. The list is the one ``Marks`` keeps, so results that arrive while the
    scan runs are appended without a reset."""

    def __init__(self, manager: DuplicateManager, parent=None):
        super().__init__(parent)
        self._manager = manager
        self._key: str | None = None
        self._rows: list[Row] = []
        self._shown = 0

    @property
    def key(self) -> str | None:
        return self._key

    def set_key(self, key: str | None) -> None:
        self.beginResetModel()
        self._key = key
        self._rows = self._manager.marks.rows(key) if key else []
        self._shown = len(self._rows)
        self.endResetModel()

    def sync(self) -> None:
        """Take over what the manager has now: new rows at the end, or everything again when rows went."""
        if self._key is None:
            return
        rows = self._manager.marks.rows(self._key)
        if rows is not self._rows:
            self.set_key(self._key)
        elif len(rows) > self._shown:
            self.beginInsertRows(QModelIndex(), self._shown, len(rows) - 1)
            self._shown = len(rows)
            self.endInsertRows()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self._shown

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < self._shown:
            return None
        row = self._rows[index.row()]
        if role == ROW_ROLE:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return row.copy.photo.name
        return None

    def row_at(self, i: int) -> Row | None:
        return self._rows[i] if 0 <= i < self._shown else None


class RowDelegate(QStyledItemDelegate):
    def __init__(self, manager: DuplicateManager, loader: ThumbnailLoader, parent=None):
        super().__init__(parent)
        self._manager = manager
        self._loader = loader

    def sizeHint(self, option, index) -> QSize:
        return QSize(100, theme.DUP_ROW_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        row: Row | None = index.data(ROW_ROLE)
        if row is None:
            return
        marks = self._manager.marks
        rect = option.rect
        painter.save()
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(rect, QColor(theme.BG_CELL_SELECTED))
        painter.setPen(QColor(theme.LINE))
        painter.drawLine(rect.left(), rect.top(), rect.right(), rect.top())
        original_goes, copy_goes = marks.sides(row)
        boxes = picture_boxes(rect)
        sides = ((row.original, original_goes, "original"), (row.copy.photo, copy_goes, "copy"))
        for box, (photo, goes, role) in zip(boxes, sides):
            pix = self._loader.pixmap(photo.path)
            failed = self._loader.has_failed(photo.path)
            if pix is None and not failed:
                self._loader.request(photo)
            paint_picture(painter, box, pix, goes, theme.BG_CELL, failed)
            metrics = QFontMetrics(_font(theme.FONT_EDIT_PX))
            name_y = box.bottom() + 6
            painter.setFont(_font(theme.FONT_EDIT_PX))
            painter.setPen(QColor(theme.TEXT))
            painter.drawText(QRect(box.left(), name_y, box.width(), 18), Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(photo.name, Qt.TextElideMode.ElideRight, box.width()))
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(QRect(box.left(), name_y + 18, box.width(), 18), Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(_meta_text(self._manager, photo, role),
                                                Qt.TextElideMode.ElideRight, box.width()))
        # the kind, the look and what moving frees
        x = boxes[1].right() + 1 + theme.DUP_COLUMN_GAP
        width = max(40, rect.right() - x - 8)
        y = boxes[0].top() + 28
        painter.setFont(_font(theme.FONT_PX, True))
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(QRect(x, y, width, 20), Qt.AlignmentFlag.AlignVCenter, _KIND_TEXT.get(row.copy.kind, ""))
        if row.copy.kind != dup.KIND_IDENTICAL:
            look = row.copy.look
            colour = theme.STATUS_OK if look == dup.LOOK_SAME else theme.STATUS_WARN if look == dup.LOOK_SLIGHT \
                else theme.TEXT_DIM
            painter.setFont(_font(theme.FONT_PX))
            painter.setPen(QColor(colour))
            painter.drawText(QRect(x, y + 20, width, 20), Qt.AlignmentFlag.AlignVCenter, _LOOK_TEXT.get(look, ""))
        painter.setFont(_font(theme.FONT_EDIT_PX))
        painter.setPen(QColor(theme.TEXT_FAINT))
        painter.drawText(QRect(x, y + 42, width, 18), Qt.AlignmentFlag.AlignVCenter,
                         f"frees {size_text(marks.freed(row))}")
        painter.restore()


class DuplicateList(QListView):
    """The list of pairs. A click on a picture flips it; a double-click or Enter asks to look at the pair."""

    pictureClicked = Signal(int, str)  # row, "original" | "copy"
    compareRequested = Signal(int, bool)  # row, by double-click

    def __init__(self, manager: DuplicateManager, loader: ThumbnailLoader, model: RowModel, parent=None):
        super().__init__(parent)
        self._loader = loader
        self._press: tuple[int, str] | None = None
        self._skip_release = False
        self.setModel(model)
        self.setItemDelegate(RowDelegate(manager, loader, self))
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(40)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.verticalScrollBar().valueChanged.connect(self._prune_loader)
        loader.loaded.connect(lambda *_a: self.viewport().update())

    def _side_at(self, pos: QPoint) -> tuple[int, str] | None:
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        left, right = picture_boxes(self.visualRect(index))
        if left.contains(pos):
            return index.row(), dm.ORIGINAL
        if right.contains(pos):
            return index.row(), dm.COPY
        return None

    def picture_center(self, row: int, side: str) -> QPoint:
        """Where a picture is on the viewport (for tests and for the screenshots)."""
        left, right = picture_boxes(self.visualRect(self.model().index(row)))
        return (left if side == dm.ORIGINAL else right).center()

    def mousePressEvent(self, event) -> None:
        self._press = self._side_at(event.position().toPoint()) if event.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        hit = self._side_at(event.position().toPoint())
        if self._skip_release:
            self._skip_release = False
        elif hit is not None and hit == self._press and event.button() == Qt.MouseButton.LeftButton:
            self.setCurrentIndex(self.model().index(hit[0]))
            self.pictureClicked.emit(*hit)
        self._press = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and index.isValid():
            self._skip_release = True
            self.setCurrentIndex(index)
            self.compareRequested.emit(index.row(), True)
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:
        over = self._side_at(event.position().toPoint()) is not None
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.compareRequested.emit(self.currentIndex().row(), False)
            return
        super().keyPressEvent(event)

    def visible_rows(self) -> range:
        height = self.viewport().height()
        first = self.indexAt(QPoint(4, 1))
        last = self.indexAt(QPoint(4, height - 2))
        if not first.isValid():
            return range(0)
        end = last.row() if last.isValid() else self.model().rowCount() - 1
        return range(first.row(), end + 1)

    def _prune_loader(self, *_args) -> None:
        model = self.model()
        keep = set()
        for i in self.visible_rows():
            row = model.row_at(i)
            if row is not None:
                keep.update((row.original.path, row.copy.photo.path))
        self._loader.retain(keep)


class ComparePane(QWidget):
    """One pair large and side by side, with names and sizes under each. Keys: 1, 2, B, arrows, Esc."""

    pictureClicked = Signal(str)
    action = Signal(str)  # "left" | "right" | "both" | "previous" | "next" | "back"

    _KEYS = {
        Qt.Key.Key_1: "left",
        Qt.Key.Key_2: "right",
        Qt.Key.Key_B: "both",
        Qt.Key.Key_Left: "previous",
        Qt.Key.Key_Right: "next",
        Qt.Key.Key_Escape: "back",
    }

    def __init__(self, manager: DuplicateManager, loader: ThumbnailLoader, parent=None):
        super().__init__(parent)
        self._manager = manager
        self._loader = loader
        self._row: Row | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        loader.loaded.connect(lambda *_a: self.update())

    def set_row(self, row: Row | None) -> None:
        self._row = row
        self.update()

    def row(self) -> Row | None:
        return self._row

    def boxes(self) -> tuple[QRect, QRect]:
        pad, gap = theme.DUP_COMPARE_PAD, theme.DUP_COMPARE_GAP
        width = (self.width() - 2 * pad - gap) // 2
        height = max(40, self.height() - 2 * pad - theme.DUP_COMPARE_TEXT_H)
        left = QRect(pad, pad, width, height)
        return left, QRect(left.right() + 1 + gap, pad, width, height)

    def keyPressEvent(self, event) -> None:
        name = self._KEYS.get(event.key())
        if name is not None and not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
            self.action.emit(name)
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            left, right = self.boxes()
            if left.contains(event.position().toPoint()):
                self.pictureClicked.emit(dm.ORIGINAL)
            elif right.contains(event.position().toPoint()):
                self.pictureClicked.emit(dm.COPY)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG_PHOTO))
        row = self._row
        if row is None:
            return
        marks = self._manager.marks
        goes = marks.sides(row)
        for box, photo, goes_, role in zip(self.boxes(), (row.original, row.copy.photo), goes, ("original", "copy")):
            pix = self._loader.pixmap(photo.path)
            if pix is None and not self._loader.has_failed(photo.path):
                self._loader.request(photo)
            paint_picture(p, box, pix, goes_, theme.BG_PHOTO, self._loader.has_failed(photo.path), tight=True)
            metrics = QFontMetrics(_font(theme.FONT_PX))
            p.setFont(_font(theme.FONT_PX))
            p.setPen(QColor(theme.TEXT))
            p.drawText(QRect(box.left(), box.bottom() + 8, box.width(), 20), Qt.AlignmentFlag.AlignCenter,
                       metrics.elidedText(photo.name, Qt.TextElideMode.ElideMiddle, box.width()))
            p.setFont(_font(theme.FONT_EDIT_PX))
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(QRect(box.left(), box.bottom() + 28, box.width(), 18), Qt.AlignmentFlag.AlignCenter,
                       _meta_text(self._manager, photo, role))


class FlowLayout(QLayout):
    """Children side by side, wrapping onto the next line when the width runs out."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, apply: bool) -> int:
        x, y, line_h = rect.x(), rect.y(), 0
        gap = self.spacing()
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x > rect.x() and x + hint.width() > rect.right() + 1:
                x = rect.x()
                y += line_h + gap
                line_h = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + gap
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


class Chip(QFrame):
    """One kind: its name, and how many copies it holds and their size. Dimmed and not clickable when empty."""

    clicked = Signal()

    def __init__(self, key: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("chip")
        self._title = QLabel(dm.LABELS[key])
        self._title.setObjectName("chipTitle")
        self._detail = QLabel("0")
        self._detail.setObjectName("chipDetail")
        box = QVBoxLayout(self)
        box.setContentsMargins(theme.DUP_CHIP_PAD[0], theme.DUP_CHIP_PAD[1], theme.DUP_CHIP_PAD[0],
                               theme.DUP_CHIP_PAD[1])
        box.setSpacing(0)
        box.addWidget(self._title)
        box.addWidget(self._detail)
        self._empty = True
        self.setProperty("current", False)
        self.setProperty("empty", True)

    def set_content(self, count: int, size: int) -> None:
        self._empty = count == 0
        self._detail.setText("0" if self._empty else f"{count_text(count)} · {size_text(size)}")
        self._polish("empty", self._empty)
        self.setCursor(Qt.CursorShape.ArrowCursor if self._empty else Qt.CursorShape.PointingHandCursor)

    def set_current(self, on: bool) -> None:
        self._polish("current", on)

    def is_empty(self) -> bool:
        return self._empty

    def is_current(self) -> bool:
        return bool(self.property("current"))

    def detail_text(self) -> str:
        return self._detail.text()

    def _polish(self, name: str, value: bool) -> None:
        if self.property(name) != value:
            self.setProperty(name, value)
            for widget in (self, self._title, self._detail):
                widget.style().unpolish(widget)
                widget.style().polish(widget)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._empty and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()


def _style_sheet() -> str:
    t = theme
    rules = [
        ("#pageTitle", f"font-size: {t.FONT_TITLE_PX}px; font-weight: bold;"),
        ("#pageSub", f"color: {t.TEXT_DIM}; font-size: {t.FONT_PX}px;"),
        ("QProgressBar", f"background: {t.BG_FIELD}; border: none; border-radius: {t.DUP_PROGRESS_H // 2}px;"
                         f" max-height: {t.DUP_PROGRESS_H}px; min-height: {t.DUP_PROGRESS_H}px;"),
        ("QProgressBar::chunk", f"background: {t.TEXT_DIM}; border-radius: {t.DUP_PROGRESS_H // 2}px;"),
        ("QFrame#chip", f"border: 1px solid {t.LINE_STRONG}; border-radius: 8px; background: transparent;"),
        ('QFrame#chip[current="true"]', f"border-color: {t.ACCENT}; background: {t.BG_CELL_SELECTED};"),
        ('QFrame#chip[empty="true"]', f"border-color: {t.LINE};"),
        ("QFrame#chip QLabel", "border: none; background: transparent;"),
        ("QLabel#chipTitle", f"color: {t.TEXT}; font-weight: bold; font-size: {t.FONT_PX}px;"),
        ("QLabel#chipDetail", f"color: {t.TEXT_DIM}; font-size: {t.FONT_PX}px;"),
        ('QFrame#chip[empty="true"] QLabel', f"color: {t.TEXT_FAINT};"),
        ("QFrame#bar", f"background: {t.BG_FLOAT}; border: 1px solid {t.LINE}; border-radius: 8px;"),
        ("QFrame#bar QLabel", f"border: none; background: transparent; font-size: {t.FONT_PX}px;"),
        ("QLabel#note", f"color: {t.TEXT_FAINT};"),
        ("QPushButton", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS + 1}px;"
                        f" padding: 0 14px; min-height: {t.SMALL_BTN_H + 4}px; color: {t.TEXT};"),
        ("QPushButton:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QPushButton:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QPushButton#primary", f"background: {t.ICON_ACTIVE_BG}; color: {t.ICON_ACTIVE_FG};"
                                f" border-color: {t.ICON_ACTIVE_BG}; font-weight: bold;"),
        ("QPushButton#primary:hover:enabled", f"background: {t.TEXT};"),
        ("QPushButton#primary:disabled", f"background: {t.BG_HOVER}; color: {t.TEXT_FAINT}; border-color: {t.BG_HOVER};"),
        ("QLabel#empty", f"color: {t.TEXT_DIM}; font-size: {t.FONT_PX}px;"),
        ("QLabel#counter", f"color: {t.TEXT_DIM}; font-size: {t.FONT_PX}px;"),
        ("QLabel#hint", f"color: {t.TEXT_DIM}; font-size: {t.FONT_PX}px;"),
        ("QListView", "background: transparent; border: none; outline: none;"),
        ("QListView::viewport", "background: transparent;"),
    ]
    return "\n".join(f"#duplicatesPage {sel} {{ {decl} }}" for sel, decl in rules)


def _key_cap(text: str) -> str:
    return (f'<span style="background:{theme.BG_HOVER}; color:{theme.TEXT}; font-family:monospace;">'
            f'&nbsp;{text}&nbsp;</span>')


class DuplicatesPage(QWidget):
    def __init__(self, state: AppState, manager: DuplicateManager, session: EditSession | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("duplicatesPage")
        transparent(self)
        self.setStyleSheet(_style_sheet())
        self._state = state
        self._manager = manager
        self._session = session
        self._key: str | None = None
        self._syncing = False
        self._last_flip: tuple[Row, tuple[bool, bool]] | None = None
        self.loader = ThumbnailLoader(self, max_entries=theme.DUP_CACHE_ENTRIES)

        # header
        self._title = QLabel("")
        self._title.setObjectName("pageTitle")
        self._sub = QLabel("")
        self._sub.setObjectName("pageSub")
        self.done_button = QPushButton("Done")
        self.done_button.clicked.connect(self._on_done)
        heading = QVBoxLayout()
        heading.setSpacing(0)
        heading.addWidget(self._title)
        heading.addWidget(self._sub)
        head = QHBoxLayout()
        head.addLayout(heading, 1)
        head.addWidget(self.done_button, 0, Qt.AlignmentFlag.AlignTop)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)

        # the list side
        self._chips: dict[str, Chip] = {}
        chips = FlowLayout(spacing=8)
        for key in dm.KEYS:
            chip = Chip(key)
            chip.clicked.connect(lambda k=key: self.select_key(k))
            self._chips[key] = chip
            chips.addWidget(chip)

        self.seg = SegmentedControl(["Originals", "Copies", "Both"], 2)
        self.seg.setFixedWidth(theme.DUP_SEG_W)
        self.seg.currentChanged.connect(self._on_choice)
        self._note = ElidedLabel("sets every pair below; click a photo to change one pair")
        self._note.setObjectName("note")
        self.move_button = QPushButton("Move to Trash")
        self.move_button.setObjectName("primary")
        self.move_button.clicked.connect(self.move_marked)
        self.bar = QFrame()
        self.bar.setObjectName("bar")
        bar_layout = QHBoxLayout(self.bar)
        bar_layout.setContentsMargins(12, 8, 12, 8)
        bar_layout.setSpacing(12)
        bar_layout.addWidget(QLabel("In this list keep"))
        bar_layout.addWidget(self.seg)
        bar_layout.addWidget(self._note, 1)
        bar_layout.addWidget(self.move_button)

        self.strip = QFrame()  # replaces the bar while photos are being moved
        self.strip.setObjectName("bar")
        self._moving_label = QLabel("")
        self.move_progress = QProgressBar()
        self.move_progress.setTextVisible(False)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self._manager.stop_move)
        strip_layout = QHBoxLayout(self.strip)
        strip_layout.setContentsMargins(12, 8, 12, 8)
        strip_layout.setSpacing(12)
        strip_layout.addWidget(self._moving_label)
        strip_layout.addWidget(self.move_progress, 1)
        strip_layout.addWidget(self.stop_button)
        self.strip.hide()

        self.model = RowModel(manager, self)
        self.list = DuplicateList(manager, self.loader, self.model)
        self.list.pictureClicked.connect(self._on_picture)
        self.list.compareRequested.connect(self._on_compare_requested)
        self._empty = QLabel("")
        self._empty.setObjectName("empty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._chip_host = QWidget()
        self._chip_host.setLayout(chips)
        transparent(self._chip_host)
        list_page = transparent(QWidget())
        list_layout = QVBoxLayout(list_page)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(0)
        list_layout.addWidget(self._chip_host)
        list_layout.addSpacing(14)
        list_layout.addWidget(self.bar)
        list_layout.addWidget(self.strip)
        list_layout.addSpacing(6)
        list_layout.addWidget(self.list, 1)
        list_layout.addWidget(self._empty, 1)

        # the compare side
        self.compare = ComparePane(manager, self.loader)
        self.compare.action.connect(self._on_compare_action)
        self.compare.pictureClicked.connect(self._on_compare_picture)
        self._counter = QLabel("")
        self._counter.setObjectName("counter")
        self._hint = QLabel(
            f"{_key_cap('1')} keep left &nbsp;&nbsp; {_key_cap('2')} keep right &nbsp;&nbsp; {_key_cap('B')} keep both"
            f" &nbsp;&nbsp; {_key_cap('←')} {_key_cap('→')} previous / next pair &nbsp;&nbsp; {_key_cap('Esc')} back to the list"
        )
        self._hint.setObjectName("hint")
        self._hint.setTextFormat(Qt.TextFormat.RichText)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        compare_page = transparent(QWidget())
        compare_layout = QVBoxLayout(compare_page)
        compare_layout.setContentsMargins(0, 0, 0, 0)
        compare_layout.setSpacing(8)
        compare_layout.addWidget(self._counter)
        compare_layout.addWidget(self.compare, 1)
        compare_layout.addWidget(self._hint)

        self._stack = transparent(QStackedWidget())
        self._stack.addWidget(list_page)
        self._stack.addWidget(compare_page)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.DUP_PAD, 18, theme.DUP_PAD, 16)
        layout.setSpacing(0)
        layout.addLayout(head)
        layout.addSpacing(8)
        layout.addWidget(self.progress)
        layout.addSpacing(14)
        layout.addWidget(self._stack, 1)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self.refresh)

        manager.scanStarted.connect(self._on_scan_started)
        manager.rowsAdded.connect(self._refresh_timer.start)
        manager.progressChanged.connect(self._refresh_timer.start)
        manager.scanFinished.connect(self.refresh)
        manager.marksChanged.connect(self._on_marks_changed)
        manager.moveStarted.connect(self._on_move_started)
        manager.moveProgress.connect(self._on_move_progress)
        manager.rowsRemoved.connect(self.refresh)
        manager.moveFinished.connect(self._on_move_finished)
        self.refresh()

    # ---- dialogs (tests replace these) ----------------------------------------------------------
    def _ask(self, text: str, info: str) -> bool:
        """The confirmation: Cancel, and Move to Trash as the default button (Enter)."""
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        confirm = box.addButton(TRASH_LABEL, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(confirm)
        box.exec()
        return box.clickedButton() is confirm

    def _tell(self, text: str, info: str) -> None:
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    # ---- what is shown --------------------------------------------------------------------------
    @property
    def current_key(self) -> str | None:
        return self._key

    @property
    def in_compare(self) -> bool:
        return self._stack.currentIndex() == 1

    def chip(self, key: str) -> Chip:
        return self._chips[key]

    def sub_text(self) -> str:
        return self._sub.text()

    def title_text(self) -> str:
        return self._title.text()

    def empty_text(self) -> str:
        return self._empty.text() if not self._empty.isHidden() else ""

    def _folder_name(self) -> str:
        folder = self._manager.folder
        return (folder.name or str(folder)) if folder is not None else ""

    def _on_scan_started(self) -> None:
        self._key = None
        self._back_to_list()
        self.refresh()

    def refresh(self) -> None:
        """Bring everything on the page in step with the manager."""
        self._refresh_timer.stop()
        manager, marks = self._manager, self._manager.marks
        name = self._folder_name()
        self._title.setText(f"Duplicates in {name}" if name else "Duplicates")
        copies, size = marks.total_copies()
        if manager.scanning:
            if manager.folders_total:
                head = f"Looking through {manager.folders_done} of {manager.folders_total} folders"
            else:
                head = "Looking through the folders"
            self._sub.setText(f"{head} · {_photos(copies)} with a copy so far")
        elif manager.scan_failed:
            found = f" · {_photos(copies)} with a copy · {size_text(size)}" if copies else ""
            self._sub.setText(f"{STOPPED_TEXT}{found}")
        elif copies:
            self._sub.setText(f"{_photos(copies)} with a copy · {size_text(size)}")
        elif manager.folder is not None:
            self._sub.setText(f"No duplicates found in {name}")
        else:
            self._sub.setText("")
        self.progress.setVisible(manager.scanning)
        self.progress.setRange(0, max(1, manager.folders_total))
        self.progress.setValue(manager.folders_done)

        for key, chip in self._chips.items():
            count, bytes_ = marks.stats(key)
            chip.set_content(count, bytes_)
            chip.setVisible(key != dm.KEY_UNKNOWN or count > 0)
        if self._key is None or marks.stats(self._key)[0] == 0:
            first = marks.first_key()
            if first is not None:
                self._key = first
        for key, chip in self._chips.items():
            chip.set_current(key == self._key and not chip.is_empty())
        shown = self._key if self._key is not None and marks.stats(self._key)[0] else None
        if shown != self.model.key:
            self.model.set_key(shown)
        else:
            self.model.sync()
        has_rows = shown is not None
        self._chip_host.setVisible(manager.folder is not None)
        self.bar.setVisible(has_rows and not manager.moving)
        self.list.setVisible(has_rows)
        if has_rows or manager.folder is None:
            self._empty.hide()
        else:
            if manager.scanning:
                self._empty.setText("Looking for photos that exist more than once…")
            elif manager.scan_failed:
                self._empty.setText(f"{STOPPED_TEXT}. Nothing was found up to there.")
            else:
                self._empty.setText(f"No duplicates found in {name}")
            self._empty.show()
        if has_rows and self.list.currentIndex().row() < 0:  # the first row is the current one, not selected
            self.list.selectionModel().setCurrentIndex(self.model.index(0), QItemSelectionModel.SelectionFlag.NoUpdate)
        self._update_bar()
        self.list.viewport().update()
        self.compare.update()

    def _update_bar(self) -> None:
        key = self._key
        marks = self._manager.marks
        if key is None:
            return
        choice = marks.choice(key)
        self._syncing = True
        self.seg.setCurrentIndex(_CHOICE_INDEX.get(choice, -1))
        self._syncing = False
        count, size = marks.marked(key)
        self.move_button.setText(f"Move {count_text(count)} to Trash · {size_text(size)}" if count else "Move to Trash")
        self.move_button.setEnabled(count > 0 and not self._manager.moving)

    def select_key(self, key: str) -> None:
        if self._manager.moving or self._manager.marks.stats(key)[0] == 0:
            return
        self._key = key
        self.refresh()
        self.list.scrollToTop()

    def _on_choice(self, index: int) -> None:
        if self._syncing or index < 0 or self._key is None:
            return
        self._manager.choose(self._key, dm.CHOICES[index])

    def _on_marks_changed(self) -> None:
        self._update_bar()
        self.list.viewport().update()
        self.compare.update()

    # ---- clicks and the compare view ------------------------------------------------------------
    def _on_picture(self, row_no: int, side: str) -> None:
        row = self.model.row_at(row_no)
        if row is None or self._manager.moving:
            return
        self._last_flip = (row, self._manager.marks.sides(row))
        self._manager.click(row, side)

    def _on_compare_requested(self, row_no: int, by_double_click: bool) -> None:
        row = self.model.row_at(row_no)
        if row is None or self._manager.moving:
            return
        if by_double_click and self._last_flip is not None and self._last_flip[0] is row:
            # the first click of the double-click flipped the picture: put the pair back as it was
            self._manager.restore(row, self._last_flip[1])
        self._last_flip = None
        self.show_compare(row_no)

    def show_compare(self, row_no: int) -> None:
        row = self.model.row_at(row_no)
        if row is None:
            return
        self.list.setCurrentIndex(self.model.index(row_no))
        self._show_pair(row_no)
        self._stack.setCurrentIndex(1)
        self.compare.setFocus()

    def _show_pair(self, row_no: int) -> None:
        row = self.model.row_at(row_no)
        self.compare.set_row(row)
        total = self.model.rowCount()
        self._counter.setText(f"{count_text(row_no + 1)} of {count_text(total)} · {dm.LABELS[row.key]}" if row else "")

    def compare_row_number(self) -> int:
        return self.list.currentIndex().row()

    def _back_to_list(self) -> None:
        if self.in_compare:
            self._stack.setCurrentIndex(0)
            index = self.list.currentIndex()
            if index.isValid():
                self.list.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
            self.list.setFocus()

    def _on_compare_action(self, name: str) -> None:
        row_no = self.compare_row_number()
        row = self.model.row_at(row_no)
        if name == "back":
            self._back_to_list()
        elif row is None or self._manager.moving:
            return
        elif name == "left":
            self._manager.keep_only(row, dm.ORIGINAL)
        elif name == "right":
            self._manager.keep_only(row, dm.COPY)
        elif name == "both":
            self._manager.keep_both(row)
        elif name in ("previous", "next"):
            target = row_no + (1 if name == "next" else -1)
            if 0 <= target < self.model.rowCount():
                self.list.setCurrentIndex(self.model.index(target))
                self._show_pair(target)

    def _on_compare_picture(self, side: str) -> None:
        row = self.model.row_at(self.compare_row_number())
        if row is not None and not self._manager.moving:
            self._manager.click(row, side)

    # ---- moving ---------------------------------------------------------------------------------
    def move_marked(self) -> None:
        """"Move N to Trash": ask, then hand the marked photos of the shown kind to the manager."""
        key = self._key
        manager = self._manager
        if key is None or manager.moving:
            return
        photos = manager.marks.marked_photos(key)
        if not photos:
            return
        folders = len({p.path.parent for p in photos})
        size = size_text(sum(p.size for p in photos))
        where = f"{_folders(folders)} in {self._folder_name()}"
        if len(photos) == 1:
            text = f"Move {photos[0].name} to the Trash?"
            info = f"{size}, from {where}. It has another copy that stays. It can be put back from the Trash."
        else:
            text = f"Move {count_text(len(photos))} photos to the Trash?"
            info = (f"{size}, from {where}. Each one has another copy that stays. "
                    f"They can be put back from the Trash.")
        if not self._ask(text, info):
            return
        if self._session is not None:
            self._session.flush()  # a pending edit is written before its edits file goes, not after
        manager.move(photos)

    def _on_move_started(self) -> None:
        self._back_to_list()
        self.bar.hide()
        self.strip.show()
        self.move_progress.setRange(0, 1)
        self.move_progress.setValue(0)
        self._set_busy(True)

    def _on_move_progress(self, done: int, total: int) -> None:
        self._moving_label.setText(f"Moving {count_text(done)} of {count_text(total)}…")
        self.move_progress.setRange(0, max(1, total))
        self.move_progress.setValue(done)

    def _on_move_finished(self, moved: int, failed: list) -> None:
        self.strip.hide()
        self._set_busy(False)
        self.refresh()
        if failed:
            shown = ", ".join(p.name for p in failed[:_NAMES_SHOWN])
            if len(failed) > _NAMES_SHOWN:
                shown += f" and {len(failed) - _NAMES_SHOWN} more"
            self._tell(f"{_plural(len(failed), 'photo')} could not be moved to the Trash.",
                       f"{shown}\n\nThey are still where they were.")
        left = self._manager.sidecars_left
        if left:
            shown = ", ".join(p.name for p in left[:_NAMES_SHOWN])
            if len(left) > _NAMES_SHOWN:
                shown += f" and {len(left) - _NAMES_SHOWN} more"
            self._tell(f"The edits of {_plural(len(left), 'photo')} could not be moved to the Trash.",
                       f"{shown}\n\nThe photos are in the Trash; their edits files are still in the folder.")

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.list, self.done_button, self._chip_host):
            widget.setEnabled(not busy)

    def _on_done(self) -> None:
        self._manager.stop_scan()
        self._back_to_list()
        self._state.set_page("library")

    def shutdown(self) -> None:
        self._refresh_timer.stop()
        self.loader.shutdown()
