"""The Tags tab of the folder panel: every tag with its number of photos, and the look through the library.

A click on a tag shows its photos in the grid (``AppState.show_tag``); Ctrl/Cmd+click adds a second tag to
the shown ones (the grid then keeps the photos that have both) or takes it out again. The right-click menu
renames a tag (or merges two) and takes a tag off every photo. Photos dragged from the grid and dropped on
a row are tagged with it.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..core import tagnames
from ..state import AppState
from ..tags import TagManager
from .drop_rows import DropMixin, paint_drop_row
from .folder_dialogs import make_name_dialog
from .icons import icon

_NAME_ROLE = Qt.ItemDataRole.UserRole
_HOVER = QStyle.StateFlag.State_MouseOver
_EMPTY_TEXT = "Select photos and press T to tag them. Your tags are listed here."
_ORDERS = (("name", "A to Z"), ("used", "Most used"))


def number_text(count: int) -> str:
    return f"{count:,}"


def tags_text(count: int, total: int | None = None) -> str:
    """"23 tags", "1 tag"; "5 of 23 tags" while the filter hides some."""
    word = "tag" if (total if total is not None else count) == 1 else "tags"
    if total is not None and total != count:
        return f"{number_text(count)} of {number_text(total)} {word}"
    return f"{number_text(count)} {word}"


class _Choice(QLabel):
    """One of the two words of the "A to Z · Most used" choice: bright and underlined when it is the one in use."""

    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_chosen(False)

    def set_chosen(self, chosen: bool) -> None:
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SMALL_PX + 1)
        font.setUnderline(chosen)
        self.setFont(font)
        self.setStyleSheet(f"color: {theme.TEXT if chosen else theme.TEXT_DIM}; background: transparent;")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()


class _TagDelegate(QStyledItemDelegate):
    def __init__(self, state: AppState, parent: QWidget):
        super().__init__(parent)
        self._state = state
        self._font = QFont()
        self._font.setPixelSize(theme.FONT_PX)
        self._icon = icon("tag", theme.TEXT_DIM)
        self._icon_on = icon("tag", theme.TEXT)
        self.counts: dict[str, str] = {}

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), theme.TAGTAB_ROW_H)

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        name = index.data(_NAME_ROLE)
        rect = option.rect
        shown = [t.casefold() for t in self._state.shown_tags]
        key = name.casefold()
        first = bool(shown) and shown[0] == key
        also = key in shown[1:]
        hovered = bool(option.state & _HOVER)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = theme.BG_SELECTED if first else theme.TAGTAB_ALSO_BG if also else theme.BG_HOVER if hovered else None
        if fill is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(QRectF(rect).adjusted(0, 1, 0, -1), theme.RADIUS, theme.RADIUS)
        side = theme.TAGTAB_ICON_PX
        glyph = QRect(rect.left() + theme.TAGTAB_ROW_PAD, rect.center().y() - side // 2 + 1, side, side)
        (self._icon_on if first or also else self._icon).paint(painter, glyph)
        painter.setFont(self._font)
        counts = self.counts.get(name, "")
        count_w = QFontMetrics(self._font).horizontalAdvance(counts)
        right = rect.right() - theme.TAGTAB_ROW_PAD
        painter.setPen(QColor(theme.TEXT_FAINT))
        painter.drawText(QRect(right - count_w, rect.top(), count_w, rect.height()),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, counts)
        left = glyph.right() + 1 + theme.TAGTAB_ROW_GAP
        room = max(0, right - count_w - theme.TAGTAB_ROW_GAP - left)
        painter.setPen(QColor(theme.TEXT))
        text = QFontMetrics(self._font).elidedText(name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(QRect(left, rect.top(), room, rect.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.restore()


class _TagRows(DropMixin, QListWidget):
    """The rows. A click is reported with its modifier (Ctrl/Cmd), and photos dropped on a row light it up."""

    rowClicked = Signal(str, bool)  # the tag, whether Ctrl/Cmd was held

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pressed: str | None = None

    def _path_at(self, pos):
        item = self.itemAt(pos)
        return item.data(_NAME_ROLE) if item is not None else None

    def mousePressEvent(self, event) -> None:
        item = self.itemAt(event.position().toPoint())
        self._pressed = item.data(_NAME_ROLE) if item is not None and event.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        item = self.itemAt(event.position().toPoint())
        name, self._pressed = self._pressed, None
        if name is not None and item is not None and item.data(_NAME_ROLE) == name:
            self.rowClicked.emit(name, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.drop_path is None:
            return
        for row in range(self.count()):
            item = self.item(row)
            if item.data(_NAME_ROLE) == self.drop_path:
                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                paint_drop_row(painter, self.visualItemRect(item))
                painter.end()


class TagList(QWidget):
    def __init__(self, state: AppState, tags: TagManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._tagger = None
        self._state = state
        self._tags = tags
        self.setStyleSheet("background: transparent;")

        self._filter = QLineEdit()
        self._filter.setObjectName("tagFilter")
        self._filter.setPlaceholderText("Find a tag")
        self._filter.setClearButtonEnabled(True)
        self._filter.setFixedHeight(theme.TAGTAB_FIELD_H)
        self._filter.addAction(icon("magnifying-glass", theme.TEXT_DIM), QLineEdit.ActionPosition.LeadingPosition)
        self._filter.setStyleSheet(
            f"QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.RADIUS}px; padding: 0 6px; selection-background-color: {theme.BG_SELECTED}; }}"
            f"QLineEdit:focus {{ border-color: {theme.TEXT_DIM}; }}")
        self._filter.textChanged.connect(lambda _t: self._refresh())

        self._count = QLabel()
        self._count.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX + 1}px;")
        self._choices: dict[str, _Choice] = {}
        info = QWidget()
        info_row = QHBoxLayout(info)
        info_row.setContentsMargins(theme.TAGTAB_INFO_PAD, 0, theme.TAGTAB_INFO_PAD, 0)
        info_row.setSpacing(4)
        info_row.addWidget(self._count, 1)
        for i, (order, label) in enumerate(_ORDERS):
            if i:
                dot = QLabel("·")
                dot.setStyleSheet(f"color: {theme.TEXT_FAINT};")
                info_row.addWidget(dot)
            choice = _Choice(label)
            choice.clicked.connect(lambda order=order: state.set_tag_sort(order))
            info_row.addWidget(choice)
            self._choices[order] = choice
        self._info = info

        self._list = _TagRows()
        self._list.setObjectName("tagList")
        self._list.setFrameShape(QListWidget.Shape.NoFrame)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.setMouseTracking(True)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.setStyleSheet("QListWidget { background: transparent; border: none; outline: none; }")
        self._delegate = _TagDelegate(state, self._list)
        self._list.setItemDelegate(self._delegate)
        self._list._init_drop(self._accepts_drop, self._on_drop)
        self._list.rowClicked.connect(self.click_tag)
        self._list.customContextMenuRequested.connect(self._context_menu)

        self._empty = QLabel(_EMPTY_TEXT)
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._empty.setStyleSheet(f"color: {theme.TEXT_DIM}; padding: {theme.TAGTAB_HINT_PAD}px;")
        self._none = QLabel()
        self._none.setWordWrap(True)
        self._none.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._none.setStyleSheet(f"color: {theme.TEXT_DIM}; padding: {theme.TAGTAB_HINT_PAD}px;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self._empty)
        layout.addWidget(self._filter)
        layout.addWidget(self._info)
        layout.addWidget(self._none)
        layout.addWidget(self._list, 1)

        tags.changed.connect(self._refresh)
        state.tagsShownChanged.connect(self._list.viewport().update)
        state.tagSortChanged.connect(self._refresh)
        self._refresh()

    # ---- the list ---------------------------------------------------------------------------
    def _rows(self) -> tuple[list, int]:
        """The tags to list (filtered, in the chosen order) and how many tags there are."""
        everything = self._tags.tags()  # A to Z
        text = " ".join(self._filter.text().split()).casefold()
        rows = [t for t in everything if text in t.name.casefold()]
        if self._state.tag_sort == "used":
            rows.sort(key=lambda t: (-t.photos, t.name.casefold(), t.name))
        return rows, len(everything)

    def _refresh(self) -> None:
        rows, total = self._rows()
        self._delegate.counts = {t.name: number_text(t.photos) for t in rows}
        bar = self._list.verticalScrollBar()
        scroll = bar.value()
        self._list.clear()
        for summary in rows:
            item = QListWidgetItem()
            item.setData(_NAME_ROLE, summary.name)
            item.setSizeHint(QSize(10, theme.TAGTAB_ROW_H))
            item.setToolTip(summary.name)
            self._list.addItem(item)
        self._list.doItemsLayout()
        bar.setValue(scroll)
        self._count.setText(tags_text(len(rows), total))
        sort = self._state.tag_sort
        for order, choice in self._choices.items():
            choice.set_chosen(order == sort)
        text = " ".join(self._filter.text().split())
        self._empty.setVisible(total == 0)
        for widget in (self._filter, self._info):
            widget.setVisible(total > 0)
        self._none.setText(f"No tag matches “{text}”")
        self._none.setVisible(total > 0 and not rows)
        self._list.setVisible(bool(rows))
        self._fit_wrapped_text()
        self._list.viewport().update()

    def names(self) -> list[str]:
        return [self._list.item(row).data(_NAME_ROLE) for row in range(self._list.count())]

    def count_text(self, name: str) -> str:
        return self._delegate.counts.get(name, "")

    def info_text(self) -> str:
        return self._count.text()

    def chosen_order(self) -> str:
        return next((order for order, choice in self._choices.items() if choice.font().underline()), "")

    def choose_order(self, order: str) -> None:
        self._state.set_tag_sort(order)

    def set_filter(self, text: str) -> None:
        self._filter.setText(text)

    def highlighted(self) -> list[str]:
        """The tags whose rows are lit: the shown ones that are in the list, the first of them first."""
        shown = {t.casefold(): i for i, t in enumerate(self._state.shown_tags)}
        lit = [n for n in self.names() if n.casefold() in shown]
        return sorted(lit, key=lambda n: shown[n.casefold()])

    def row_rect(self, name: str) -> QRect:
        """The rectangle of a row in the list's own coordinates (empty when it is not listed)."""
        for row in range(self._list.count()):
            item = self._list.item(row)
            if item.data(_NAME_ROLE) == name:
                return self._list.visualItemRect(item)
        return QRect()

    def _fit_wrapped_text(self) -> None:
        """A wrapped label inside a layout that sits in a stacked page is given too few lines unless told its height."""
        for label in (self._empty, self._none):
            width = max(1, self.width() - 2 * theme.TAGTAB_HINT_PAD)
            label.setMinimumHeight(label.heightForWidth(width) if label.wordWrap() and label.text() else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_wrapped_text()

    # ---- clicks -------------------------------------------------------------------------------
    def click_tag(self, name: str, additive: bool = False) -> None:
        """A click on a row (``additive``: with Ctrl/Cmd held). A second click on the tag that is the only one
        shown changes nothing."""
        shown = [t.casefold() for t in self._state.shown_tags]
        if not additive:
            self._state.show_tag(name)
        elif shown != [name.casefold()]:
            self._state.toggle_shown_tag(name)

    # ---- dropping photos on a row -------------------------------------------------------------
    def _accepts_drop(self, photos: list[Path], name) -> bool:
        """A tag takes dropped photos unless every one of them has it already."""
        if not photos or not isinstance(name, str):
            return False
        have = {tag.casefold(): n for tag, n in self._tags.selection_tags(photos)}
        return have.get(name.casefold(), 0) < len(photos)

    def _on_drop(self, photos: list[Path], name) -> None:
        (self._tagger or self._tags.add)(photos, name)

    def set_tagger(self, tagger) -> None:
        """Who puts a tag on dropped photos: ``tagger(photos, name)``. The window passes the one that also
        shows the bar with Undo; without it the tag is simply put on."""
        self._tagger = tagger

    # ---- the right-click menu -----------------------------------------------------------------
    def _context_menu(self, pos) -> None:
        item = self._list.itemAt(pos)
        if item is None:
            return
        menu = self.build_context_menu(item.data(_NAME_ROLE))
        menu.exec(self._list.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def build_context_menu(self, name: str) -> QMenu:
        """Actions named ``rename`` and ``remove``."""
        menu = QMenu(self)
        rename = menu.addAction("Rename…")
        rename.setObjectName("rename")
        rename.triggered.connect(lambda _c=False: self.rename(name))
        remove = menu.addAction("Remove this tag from all photos…")
        remove.setObjectName("remove")
        remove.triggered.connect(lambda _c=False: self.remove(name))
        return menu

    def rename(self, name: str) -> None:
        new = self._ask_rename(name)
        if new is None:
            return
        new = tagnames.clean(new)
        if not new or new == name:
            return
        if not tagnames.same(new, name):
            other = next((n for n in self._tags.names() if tagnames.same(n, new)), None)
            if other is not None:
                if not self._confirm_merge(name, other):
                    return
                new = other
        self._tags.rename(name, new)

    def remove(self, name: str) -> None:
        photos = self._tags.count(name)
        if self._confirm_remove(name, photos):
            self._tags.delete(name)

    # ---- dialogs (tests replace these) --------------------------------------------------------
    def make_rename_dialog(self, name: str):
        def check(text: str) -> str:
            cleaned = " ".join(text.split())
            if not cleaned:
                return "The name cannot be empty."
            if len(cleaned) > tagnames.NAME_MAX:
                return f"A tag name has at most {tagnames.NAME_MAX} characters."
            return ""

        return make_name_dialog("Rename tag", f"New name for “{name}”:", name, check, "Rename", self.window())

    def _ask_rename(self, name: str) -> str | None:
        """The new name for ``name``; None when cancelled."""
        dialog = self.make_rename_dialog(name)
        try:
            return dialog.name() if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def _confirm(self, text: str, info: str, button: str) -> bool:
        box = QMessageBox(self.window())
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        ok = box.addButton(button, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is ok

    def _confirm_merge(self, name: str, other: str) -> bool:
        return self._confirm(f"Merge “{name}” into “{other}”?",
                             f"Every photo with “{name}” gets “{other}” instead. The photos themselves are not touched.",
                             "Merge")

    def _confirm_remove(self, name: str, photos: int) -> bool:
        noun = "photo" if photos == 1 else "photos"
        return self._confirm(f"Remove the tag “{name}” from {number_text(photos)} {noun}?",
                             "The photos themselves are not touched.", "Remove tag")
