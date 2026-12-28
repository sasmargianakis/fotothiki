"""The searchable, grouped list of kept presets: a model for 7 000+ rows, a delegate, and the widget that holds the
search field and the tree. Used by the Presets panel and by the Apply preset dialog.

Only names are held (``lrpresets.list_presets`` reads folders, not files); a preset is read when somebody asks for
it. The list signals what the pointer does (``hovered`` after a short rest, ``clicked``, ``contextRequested``) and
leaves what to do about it to the owner.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTreeView, QVBoxLayout, QWidget

from .. import theme
from ..core.lrpresets import Entry, groups

ENTRY_ROLE = Qt.ItemDataRole.UserRole + 1   # the Entry of a preset row, None for a group
GROUP_ROLE = Qt.ItemDataRole.UserRole + 2   # the group name of any row
COUNT_ROLE = Qt.ItemDataRole.UserRole + 3   # a group row: how many presets it shows
APPLIED_ROLE = Qt.ItemDataRole.UserRole + 4  # a preset row: the one on the open photo
NOTE_ROLE = Qt.ItemDataRole.UserRole + 5    # a preset row: the muted line under it ("" for none)
_PAD = 8


def count_text(count: int) -> str:
    """1 204 (a thin space between the thousands, as the mockup)."""
    return f"{count:,}".replace(",", " ")


class PresetModel(QAbstractItemModel):
    """Groups, each with its presets. ``set_filter`` keeps the presets whose name contains the text (and all of a
    group whose own name does)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all: list[tuple[str, list[Entry]]] = []
        self._shown: list[tuple[str, list[Entry]]] = []
        self._filter = ""
        self._applied: set = set()
        self._notes: dict = {}

    # ---- content ------------------------------------------------------------------------------
    def set_entries(self, entries: list[Entry]) -> None:
        self.beginResetModel()
        self._all = list(groups(entries).items())
        self._shown = self._filtered()
        self.endResetModel()

    def set_filter(self, text: str) -> None:
        text = text.strip().casefold()
        if text == self._filter:
            return
        self._filter = text
        self.beginResetModel()
        self._shown = self._filtered()
        self.endResetModel()

    @property
    def filter_text(self) -> str:
        return self._filter

    def _filtered(self) -> list[tuple[str, list[Entry]]]:
        if not self._filter:
            return self._all
        out = []
        for name, entries in self._all:
            if self._filter in name.casefold():
                out.append((name, entries))
            else:
                hits = [e for e in entries if self._filter in e.name.casefold()]
                if hits:
                    out.append((name, hits))
        return out

    def set_applied(self, paths: set, notes: dict) -> None:
        """Mark these presets (by file) as the one on the photo; ``notes`` maps a file to the line under it."""
        changed = self._applied | set(paths) | set(self._notes) | set(notes)
        self._applied, self._notes = set(paths), dict(notes)
        for index in self._rows_of(changed):
            self.dataChanged.emit(index, index)

    def _rows_of(self, paths: set) -> list[QModelIndex]:
        rows = []
        for g, (_name, entries) in enumerate(self._shown):
            for r, entry in enumerate(entries):
                if entry.path in paths:
                    rows.append(self.index(r, 0, self.index(g, 0)))
        return rows

    def group_count(self) -> int:
        return len(self._shown)

    def preset_count(self) -> int:
        return sum(len(entries) for _n, entries in self._shown)

    def total_count(self) -> int:
        return sum(len(entries) for _n, entries in self._all)

    def entries_of(self, group: str) -> list[Entry]:
        """Every kept preset of ``group``, not only the ones the filter shows."""
        for name, entries in self._all:
            if name == group:
                return list(entries)
        return []

    def index_of(self, entry: Entry) -> QModelIndex:
        for g, (name, entries) in enumerate(self._shown):
            if name == entry.group:
                for r, e in enumerate(entries):
                    if e.path == entry.path:
                        return self.index(r, 0, self.index(g, 0))
        return QModelIndex()

    def group_index(self, group: str) -> QModelIndex:
        for g, (name, _entries) in enumerate(self._shown):
            if name == group:
                return self.index(g, 0)
        return QModelIndex()

    def find_named(self, name: str) -> list[Entry]:
        return [e for _g, entries in self._all for e in entries if e.name == name]

    # ---- QAbstractItemModel ---------------------------------------------------------------------
    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if column != 0 or row < 0:
            return QModelIndex()
        if not parent.isValid():
            return self.createIndex(row, 0, 0) if row < len(self._shown) else QModelIndex()
        group = parent.row()
        if parent.internalId() != 0 or group >= len(self._shown) or row >= len(self._shown[group][1]):
            return QModelIndex()
        return self.createIndex(row, 0, group + 1)

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid() or index.internalId() == 0:
            return QModelIndex()
        return self.createIndex(index.internalId() - 1, 0, 0)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if not parent.isValid():
            return len(self._shown)
        if parent.internalId() == 0 and parent.row() < len(self._shown):
            return len(self._shown[parent.row()][1])
        return 0

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 1

    def flags(self, index: QModelIndex):
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable if index.isValid() else Qt.ItemFlag.NoItemFlags

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if index.internalId() == 0:
            name, entries = self._shown[index.row()]
            if role == Qt.ItemDataRole.DisplayRole or role == GROUP_ROLE:
                return name
            if role == COUNT_ROLE:
                return len(entries)
            if role == ENTRY_ROLE:
                return None
            return None
        name, entries = self._shown[index.internalId() - 1]
        entry = entries[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return entry.name
        if role == ENTRY_ROLE:
            return entry
        if role == GROUP_ROLE:
            return name
        if role == APPLIED_ROLE:
            return entry.path in self._applied
        if role == NOTE_ROLE:
            return self._notes.get(entry.path, "")
        return None


class PresetDelegate(QStyledItemDelegate):
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        note = index.data(NOTE_ROLE)
        extra = 0
        if note:
            width = max(40, self.parent().viewport().width() - 2 * _PAD - 24)  # indent, scroll bar
            font = QFont(option.font)
            font.setPixelSize(theme.FONT_SMALL_PX)
            box = QFontMetrics(font).boundingRect(0, 0, width, 1000, Qt.TextFlag.TextWordWrap, note)
            extra = box.height() + theme.PRESET_NOTE_PAD * 2
        return QSize(option.rect.width(), theme.PRESET_ROW_H + extra)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        rect = option.rect
        row = QRect(rect.left(), rect.top(), rect.width(), theme.PRESET_ROW_H)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        entry = index.data(ENTRY_ROLE)
        pad = _PAD
        if hovered:
            painter.fillRect(row, QColor(theme.BG_HOVER))
        font = QFont(option.font)
        if entry is None:  # a group
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(theme.TEXT))
            count = count_text(index.data(COUNT_ROLE))
            right = row.adjusted(0, 0, -pad, 0)
            painter.setPen(QColor(theme.TEXT_DIM))
            painter.drawText(right, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, count)
            painter.setPen(QColor(theme.TEXT))
            left = row.adjusted(pad, 0, -(painter.fontMetrics().horizontalAdvance(count) + 2 * pad), 0)
            text = painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, left.width())
            painter.drawText(left, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        else:
            applied = bool(index.data(APPLIED_ROLE))
            if applied:
                painter.fillRect(row, QColor(theme.BG_SELECTED))
            painter.setFont(font)
            tick_w = 20
            painter.setPen(QColor(theme.TEXT if applied else theme.TEXT_DIM))
            if applied:
                font.setBold(True)
                painter.setFont(font)
            left = row.adjusted(pad, 0, -(tick_w + pad), 0)
            painter.setPen(QColor(theme.TEXT if applied or hovered else theme.TEXT_DIM))
            text = painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, left.width())
            painter.drawText(left, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            if applied:
                painter.setPen(QColor(theme.TEXT))
                painter.drawText(row.adjusted(0, 0, -pad, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "✓")
            note = index.data(NOTE_ROLE)
            if note:
                small = QFont(option.font)
                small.setPixelSize(theme.FONT_SMALL_PX)
                painter.setFont(small)
                painter.setPen(QColor(theme.TEXT_FAINT))
                box = QRect(rect.left() + pad, row.bottom() + theme.PRESET_NOTE_PAD - 2,
                            rect.width() - 2 * pad, rect.height() - theme.PRESET_ROW_H - theme.PRESET_NOTE_PAD)
                painter.drawText(box, Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, note)
        painter.restore()


class _Tree(QTreeView):
    leftViewport = Signal()

    def leaveEvent(self, event) -> None:
        self.leftViewport.emit()
        super().leaveEvent(event)


class PresetList(QWidget):
    """Search field over a grouped tree. Rows are presets and groups; groups fold."""

    clicked = Signal(object)           # Entry: a preset row was clicked
    hovered = Signal(object)           # Entry after the pointer rested on it, or None once it moved on / left
    contextRequested = Signal(object, str, QPoint)  # Entry or None, the group name, global position

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("presetList")
        self.model = PresetModel(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search presets")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(theme.PRESET_FIELD_H)
        self.search.textChanged.connect(self._on_search)
        self.tree = _Tree()
        self.tree.setObjectName("presetTree")
        self.tree.setModel(self.model)
        self.tree.setItemDelegate(PresetDelegate(self.tree))
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setUniformRowHeights(False)
        self.tree.setMouseTracking(True)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.setFrameShape(QTreeView.Shape.NoFrame)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.setAcceptDrops(False)
        self.tree.viewport().setAcceptDrops(False)
        self.tree.setStyleSheet(f"QTreeView {{ background: transparent; outline: 0; }}"
                                f"QTreeView::item {{ padding: 0; }}")
        self.tree.clicked.connect(self._on_clicked)
        self.tree.entered.connect(self._on_entered)
        self.tree.leftViewport.connect(self._left)
        self.tree.customContextMenuRequested.connect(self._on_menu)
        self.tree.verticalScrollBar().valueChanged.connect(lambda _v: self._left())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.search)
        layout.addWidget(self.tree, 1)

        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.setInterval(theme.PRESET_PREVIEW_MS)
        self._dwell.timeout.connect(self._rested)
        self._over: Entry | None = None
        self._previewing = False

    # ---- content ------------------------------------------------------------------------------
    def set_entries(self, entries: list[Entry]) -> None:
        self._left()
        expanded = {self.model.index(r, 0).data(GROUP_ROLE) for r in range(self.model.rowCount())
                    if self.tree.isExpanded(self.model.index(r, 0))}
        self.model.set_entries(entries)
        self._restore_open(expanded)

    def _restore_open(self, groups_open: set[str]) -> None:
        searching = bool(self.model.filter_text)
        for r in range(self.model.rowCount()):
            index = self.model.index(r, 0)
            self.tree.setExpanded(index, searching or index.data(GROUP_ROLE) in groups_open)

    def _on_search(self, text: str) -> None:
        self._left()
        open_before = {self.model.index(r, 0).data(GROUP_ROLE) for r in range(self.model.rowCount())
                       if self.tree.isExpanded(self.model.index(r, 0))}
        self.model.set_filter(text)
        self._restore_open(open_before)

    def set_applied(self, paths: set, notes: dict) -> None:
        self.model.set_applied(paths, notes)
        self.tree.doItemsLayout()  # a note makes its row taller

    def expand_group(self, group: str) -> None:
        index = self.model.group_index(group)
        if index.isValid():
            self.tree.expand(index)

    def reveal(self, entry: Entry) -> None:
        index = self.model.index_of(entry)
        if index.isValid():
            self.tree.expand(index.parent())
            self.tree.scrollTo(index)

    def entry_at(self, index: QModelIndex) -> Entry | None:
        return index.data(ENTRY_ROLE) if index.isValid() else None

    def row_rect(self, entry: Entry) -> QRect:
        return self.tree.visualRect(self.model.index_of(entry))

    # ---- what the pointer does ----------------------------------------------------------------------
    def _on_clicked(self, index: QModelIndex) -> None:
        entry = self.entry_at(index)
        if entry is None:
            self.tree.setExpanded(index, not self.tree.isExpanded(index))
            return
        self._dwell.stop()
        self.clicked.emit(entry)

    def _on_entered(self, index: QModelIndex) -> None:
        entry = self.entry_at(index)
        if entry is self._over or (entry is not None and self._over is not None and entry.path == self._over.path):
            return
        self._left()
        self._over = entry
        if entry is not None:
            self._dwell.start()

    def _rested(self) -> None:
        if self._over is not None:
            self._previewing = True
            self.hovered.emit(self._over)

    def _left(self) -> None:
        """The pointer moved to another row or out of the list: a shown preview goes back."""
        self._dwell.stop()
        self._over = None
        if self._previewing:
            self._previewing = False
            self.hovered.emit(None)

    def _on_menu(self, pos: QPoint) -> None:
        index = self.tree.indexAt(pos)
        if not index.isValid():
            return
        self._left()
        self.contextRequested.emit(self.entry_at(index), index.data(GROUP_ROLE), self.tree.viewport().mapToGlobal(pos))

    def hideEvent(self, event) -> None:
        self._left()
        super().hideEvent(event)
