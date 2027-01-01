"""Choose lens: which lens of the Lensfun database a photo was taken with, when the app cannot be certain."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget

from .. import theme
from ..core import lensfun
from ..core.lensprofile import LensProfile
from .presets_dialogs import PresetDialog
from .widgets import CheckBox

REMEMBER = "Use for every photo taken with this camera and lens"
REMEMBER_NOTE = "Photos stay as they are until you tick “Use lens profile”."
NOT_NAMED_NOTE = "This photo does not say which lens it was taken with, so your choice is for this photo only."
NONE_FOUND = "No lens found"
NONE_MEASURED = "No lens was measured for this camera at this focal length."
_PARTS = (("lines", "lines"), ("fringes", "fringes"), ("corners", "corners"))
_ROW_ROLE = Qt.ItemDataRole.UserRole
_PAD = 12


def parts_text(profile: LensProfile) -> str:
    """What was measured, for this photo: "Lines, fringes, corners"."""
    return ", ".join(word for part, word in _PARTS if profile.has(part)).capitalize()


class _Delegate(QStyledItemDelegate):
    """The lens at the left, what was measured at the right."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), theme.LENS_ROW_H)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected or option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED if selected else theme.BG_HOVER))
            painter.drawRoundedRect(option.rect, theme.RADIUS, theme.RADIUS)
        font = QFont(option.font)
        font.setPixelSize(theme.FONT_PX)
        painter.setFont(font)
        row = QRect(option.rect).adjusted(_PAD, 0, -_PAD, 0)
        data = index.data(_ROW_ROLE)
        parts = parts_text(data[1]) if data else ""
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(row, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, parts)
        painter.setPen(QColor(theme.TEXT if data else theme.TEXT_DIM))
        left = row.adjusted(0, 0, -(painter.fontMetrics().horizontalAdvance(parts) + _PAD), 0)
        painter.drawText(left, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, left.width()))
        painter.restore()


class LensDialog(PresetDialog):
    """The lenses that were measured for such a photo, those whose names fit first. None is picked beforehand, unless the
    photo already has one (``current``, its name). ``chosen()`` after it was accepted."""

    def __init__(self, shot: lensfun.Shot, match: lensfun.Match, current: str = "", parent: QWidget | None = None):
        super().__init__("Choose lens", theme.LENS_DIALOG_W, parent)
        found = lensfun.choices(shot)
        first = {(lens.maker, lens.name): i for i, lens in enumerate(match.close)}
        self._rows = sorted(found, key=lambda row: first.get((row[0].maker, row[0].name), len(first)))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search lenses")
        self.search.setFixedHeight(theme.CONTROL_H)
        self.search.setClearButtonEnabled(True)
        self.list = QListWidget()
        self.list.setObjectName("lensList")
        self.list.setItemDelegate(_Delegate(self.list))
        self.list.setFixedHeight(theme.LENS_LIST_H)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setMouseTracking(True)
        self.list.setStyleSheet("#lensList { background: transparent; border: none; outline: 0; }")
        self.remember = CheckBox(REMEMBER)
        can_remember = lensfun.can_remember(shot)
        self.remember.setChecked(can_remember)
        self.remember.setEnabled(can_remember)
        self.body.addWidget(self.search)
        self.body.addWidget(self.list)
        self.note = self.label(REMEMBER_NOTE if can_remember else NOT_NAMED_NOTE, "note")
        self.note.setContentsMargins(theme.CHECK_PX + theme.CHECK_GAP, 0, 0, 0)
        tick = QVBoxLayout()
        tick.setSpacing(4)
        tick.addWidget(self.remember)
        tick.addWidget(self.note)
        self.body.addLayout(tick)
        self.set_buttons("Cancel", "Use this lens")
        self.search.textChanged.connect(self._fill)
        self.list.itemSelectionChanged.connect(self._update_button)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        self._fill()
        for i in range(self.list.count() if current else 0):
            if (data := self.list.item(i).data(_ROW_ROLE)) and data[0].title == current:
                self.list.setCurrentRow(i)
                break
        self.search.setFocus()

    def _fill(self, *_args) -> None:
        chosen = self.chosen()
        self.list.clear()
        for lens, profile in self._rows:
            if lensfun.search(lens, self.search.text()):
                item = QListWidgetItem(lens.title)
                item.setData(_ROW_ROLE, (lens, profile))
                item.setToolTip(lens.title)
                self.list.addItem(item)
                if chosen is not None and chosen[0] is lens:
                    self.list.setCurrentItem(item)
        if not self.list.count():
            item = QListWidgetItem(NONE_FOUND if self._rows else NONE_MEASURED)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(item)
        self._update_button()

    def chosen(self) -> tuple[lensfun.Lens, LensProfile] | None:
        items = self.list.selectedItems()
        return items[0].data(_ROW_ROLE) if items else None

    def _update_button(self) -> None:
        self.ok_button.setEnabled(self.chosen() is not None)

    def accept(self) -> None:
        if self.chosen() is not None:
            super().accept()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Down and self.search.hasFocus() and self._rows:
            self.list.setFocus()
            if self.chosen() is None:
                self.list.setCurrentRow(0)
            return
        super().keyPressEvent(event)
