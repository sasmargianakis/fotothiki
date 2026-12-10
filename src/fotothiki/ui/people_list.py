"""The People tab of the folder panel: the people who have a name, and the look through the library.

A click on a person shows their photos in the grid (``AppState.show_person``). The right-click menu renames a
person (or merges two) and takes a name off its photos. At the bottom a short block tells how far the look
through the library has got, and holds its Start / Pause / Continue button.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QModelIndex, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QMenu,
    QProgressBar,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..core import facetags
from ..core.otherscan import UNREACHABLE, Comparison
from ..people import PeopleManager
from ..state import AppState
from .folder_dialogs import make_name_dialog
from .other_scan_dialog import OtherScanDialog, OtherScanProblemDialog
from .icons import icon

_NAME_ROLE = Qt.ItemDataRole.UserRole
_SELECTED = QStyle.StateFlag.State_Selected
_HOVER = QStyle.StateFlag.State_MouseOver
_EMPTY_TEXT = ("Open a photo, choose the People tool on the right edge and name a face. "
               "The people you name are listed here.")
_OFF_TEXT = "To find people, Fotothiki looks at each photo once, in the background. Nothing leaves this computer."


def number_text(count: int) -> str:
    return f"{count:,}"


def time_left_text(seconds: float | None) -> str:
    """"about 35 min left", "under a minute left", "about 2 h 5 min left"; "" when it is not known."""
    if seconds is None:
        return ""
    if seconds < 60:
        return "under a minute left"
    minutes = math.ceil(seconds / 60)
    if minutes <= 90:
        return f"about {minutes} min left"
    hours, rest = divmod(minutes, 60)
    return f"about {hours} h {rest} min left" if rest else f"about {hours} h left"


def count_text(photos: int, to_check: int) -> str:
    return f"{number_text(photos)} · {number_text(to_check)} ?" if to_check else number_text(photos)


class _PersonDelegate(QStyledItemDelegate):
    def __init__(self, people: PeopleManager, parent: QWidget):
        super().__init__(parent)
        self._people = people
        self._font = QFont()
        self._font.setPixelSize(theme.FONT_PX)
        self._small = QFont()
        self._small.setPixelSize(theme.FONT_SMALL_PX + 1)
        self._none = icon("user", theme.TEXT_FAINT)
        self._round: dict[str, tuple[int, QPixmap]] = {}
        self.counts: dict[str, str] = {}

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), theme.PERSON_ROW_H)

    def _picture(self, name: str, dpr: float) -> QPixmap | None:
        image = self._people.avatar(name)
        if image is None or image.isNull():
            return None
        kept = self._round.get(name)
        if kept is not None and kept[0] == image.cacheKey():
            return kept[1]
        side = theme.PERSON_AVATAR_PX
        scaled = QPixmap.fromImage(image).scaled(round(side * dpr), round(side * dpr),
                                                 Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                 Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(dpr)
        out = QPixmap(round(side * dpr), round(side * dpr))
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(QRectF(0, 0, side, side))
        painter.setClipPath(path)
        logical = scaled.deviceIndependentSize()
        painter.drawPixmap(QPoint(round((side - logical.width()) / 2), round((side - logical.height()) / 2)), scaled)
        painter.end()
        self._round[name] = (image.cacheKey(), out)
        return out

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        name = index.data(_NAME_ROLE)
        rect = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & _SELECTED)
        hovered = bool(option.state & _HOVER)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED if selected else theme.BG_HOVER))
            painter.drawRoundedRect(QRectF(rect).adjusted(0, 1, 0, -1), theme.RADIUS, theme.RADIUS)
        side = theme.PERSON_AVATAR_PX
        face = QRect(rect.left() + theme.PERSON_ROW_PAD, rect.center().y() - side // 2 + 1, side, side)
        picture = self._picture(name, painter.device().devicePixelRatioF())
        if picture is not None:
            painter.drawPixmap(face.topLeft(), picture)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_FIELD))
            painter.drawEllipse(face)
            inner = face.adjusted(6, 6, -6, -6)
            self._none.paint(painter, inner)
        counts = self.counts.get(name, "")
        painter.setFont(self._small)
        small = QFontMetrics(self._small)
        counts_w = small.horizontalAdvance(counts)
        right = rect.right() - theme.PERSON_ROW_PAD
        painter.setPen(QColor(theme.TEXT_FAINT))
        painter.drawText(QRect(right - counts_w, rect.top(), counts_w, rect.height()),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, counts)
        painter.setFont(self._font)
        text_left = face.right() + 1 + theme.PERSON_ROW_GAP
        room = max(0, right - counts_w - theme.PERSON_ROW_GAP - text_left)
        painter.setPen(QColor(theme.TEXT))
        shown = QFontMetrics(self._font).elidedText(name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(QRect(text_left, rect.top(), room, rect.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)
        painter.restore()


class PeopleList(QWidget):
    def __init__(self, state: AppState, people: PeopleManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._people = people
        self._syncing = False
        self.setStyleSheet("background: transparent;")

        self._list = QListWidget()
        self._list.setObjectName("peopleList")
        self._list.setFrameShape(QListWidget.Shape.NoFrame)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setMouseTracking(True)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.setStyleSheet(f"QListWidget {{ background: transparent; border: none; outline: none; }}")
        self._delegate = _PersonDelegate(people, self._list)
        self._list.setItemDelegate(self._delegate)
        self._list.itemClicked.connect(lambda item: state.show_person(item.data(_NAME_ROLE)))
        self._list.customContextMenuRequested.connect(self._context_menu)

        self._empty = QLabel(_EMPTY_TEXT)
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._empty.setStyleSheet(f"color: {theme.TEXT_DIM}; padding: {theme.PERSON_STATUS_PAD}px;")

        self._title = QLabel()
        self._title.setWordWrap(True)
        self._title.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(theme.PROGRESS_H)
        self._bar.setStyleSheet(
            f"QProgressBar {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE};"
            f" border-radius: {theme.PROGRESS_H // 2 + 1}px; }}"
            f"QProgressBar::chunk {{ background: {theme.ICON_ACTIVE_BG}; border-radius: {theme.PROGRESS_H // 2}px; }}")
        self._detail = QLabel()
        self._detail.setWordWrap(True)
        self._detail.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX + 1}px;")
        self._button = QPushButton()
        self._button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._button.clicked.connect(self._on_status_button)
        self._other_button = QPushButton()  # "Use X's scan" as a button of the block
        self._other_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._other_button.clicked.connect(self._people.fetch_other_scan)
        self._other_link = self._make_link()  # the same, as a quiet link under Continue
        self._other_link.clicked.connect(self._people.fetch_other_scan)
        self._cancel_link = self._make_link("Cancel")
        self._cancel_link.clicked.connect(self._people.cancel_other_scan)
        self._hint = QLabel()
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX + 1}px;")
        self._note = QLabel()
        self._note.setWordWrap(True)
        self._note.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX + 1}px;")
        self._status = QWidget()
        status = QVBoxLayout(self._status)
        status.setContentsMargins(theme.PERSON_STATUS_PAD, theme.PERSON_STATUS_PAD, theme.PERSON_STATUS_PAD, 4)
        status.setSpacing(theme.PERSON_STATUS_GAP)
        status.addWidget(self._title)
        status.addWidget(self._bar)
        status.addWidget(self._detail)
        status.addWidget(self._other_button)
        status.addWidget(self._button, alignment=Qt.AlignmentFlag.AlignLeft)
        status.addWidget(self._hint)
        status.addWidget(self._other_link, alignment=Qt.AlignmentFlag.AlignLeft)
        status.addWidget(self._cancel_link, alignment=Qt.AlignmentFlag.AlignLeft)
        status.addWidget(self._note)
        self._status_box = status

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._empty)
        layout.addWidget(self._list, 1)
        layout.addStretch(0)
        layout.addWidget(self._status)

        people.changed.connect(self._refresh)
        people.scanChanged.connect(self._refresh_status)
        people.otherScanChanged.connect(self._refresh_status)
        people.otherScanReady.connect(self._on_other_ready)
        people.otherScanFailed.connect(self._on_other_failed)
        people.avatarChanged.connect(lambda _name: self._list.viewport().update())
        state.personChanged.connect(self._select_current)
        self._refresh()

    # ---- the list ---------------------------------------------------------------------------
    def _refresh(self) -> None:
        summaries = self._people.people()
        self._delegate.counts = {p.name: count_text(p.photos, p.to_check) for p in summaries}
        self._syncing = True
        try:
            self._list.clear()
            for summary in summaries:
                item = QListWidgetItem()
                item.setData(_NAME_ROLE, summary.name)
                item.setSizeHint(QSize(10, theme.PERSON_ROW_H))
                self._list.addItem(item)
        finally:
            self._syncing = False
        self._empty.setVisible(not summaries)
        self._list.setVisible(bool(summaries))
        self._select_current()
        self._refresh_status()

    def _select_current(self) -> None:
        current = self._state.person
        for row in range(self._list.count()):
            item = self._list.item(row)
            if item.data(_NAME_ROLE) == current:
                self._list.setCurrentItem(item)
                return
        self._list.clearSelection()
        self._list.setCurrentItem(None)

    def names(self) -> list[str]:
        return [self._list.item(row).data(_NAME_ROLE) for row in range(self._list.count())]

    def count_text(self, name: str) -> str:
        return self._delegate.counts.get(name, "")

    def selected_name(self) -> str | None:
        item = self._list.currentItem()
        return item.data(_NAME_ROLE) if item is not None and item.isSelected() else None

    def click_person(self, name: str) -> None:
        self._state.show_person(name)

    # ---- the look through the library --------------------------------------------------------
    def _refresh_status(self) -> None:
        people = self._people
        mode = people.scan_state
        other = people.other_scan_state
        name = people.other_scan_name
        done, total = people.scan_progress
        button = ""
        title, detail, bar = "", "", False
        busy_bar = False
        offered = people.other_scan_offered
        cancel = False
        if other:
            if other == "fetching":
                title = f"Getting {name}'s scan"
                got, size = people.other_scan_progress
                detail = f"{round(got / 1e6)} of {max(1, round(size / 1e6))} MB" if size else "Connecting…"
                bar = True
                if size:
                    self._bar.setRange(0, size)
                    self._bar.setValue(min(got, size))
                else:
                    busy_bar = True
                cancel = True
            elif other == "comparing":
                title, bar, busy_bar, cancel = "Comparing with the photos here", True, True, True
            elif other == "ready":
                title, bar, busy_bar = "Comparing with the photos here", True, True
            else:
                title, bar, busy_bar = f"Taking over {name}'s scan", True, True
        elif mode == "unavailable":
            title = people.problem()
        elif mode == "off":
            title, button = _OFF_TEXT, "Start"
        elif mode == "running":
            folder = people.scan_folder
            title = f"Looking for faces · {folder}" if folder else "Looking for faces"
            detail = f"{number_text(done)} of {number_text(total)} photos"
            left = time_left_text(people.seconds_left)
            if left:
                detail += f" · {left}"
            bar, button = True, "Pause"
            self._bar.setRange(0, max(1, total))
            self._bar.setValue(min(done, max(1, total)))
        elif mode == "paused":
            title = f"Paused · {number_text(done)} of {number_text(total)} photos"
            button = "Continue"
        else:
            title = f"All {number_text(total)} photos looked at"
        if busy_bar:
            self._bar.setRange(0, 0)
        big = offered and mode == "off"  # two stacked buttons, each the width of the block
        self._title.setText(title)
        self._detail.setText(detail)
        self._detail.setVisible(bool(detail))
        self._bar.setVisible(bar)
        self._button.setText(button)
        self._button.setVisible(bool(button))
        align = Qt.AlignmentFlag(0) if big else Qt.AlignmentFlag.AlignLeft
        self._status_box.setAlignment(self._button, align)
        primary = mode == "off" and not big
        self._button.setStyleSheet(self._button_style(primary))
        use_text = f"Use {name}'s scan"
        self._other_button.setText(use_text)
        self._other_button.setVisible(big)
        self._other_button.setStyleSheet(self._button_style(True))
        self._hint.setText(f"{name} may have looked at these photos already. "
                           f"Using its scan takes about a minute instead of an hour." if big else "")
        self._hint.setVisible(big)
        self._other_link.setText(use_text)
        self._other_link.setVisible(offered and mode == "paused")
        self._cancel_link.setVisible(cancel)
        note = people.other_scan_note
        self._note.setText(note)
        self._note.setVisible(bool(note) and not other)
        self._status.setVisible(bool(title) or bool(note))
        self._fit_wrapped_text()

    @staticmethod
    def _make_link(text: str = "") -> QPushButton:
        link = QPushButton(text)
        link.setFlat(True)
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.setStyleSheet(
            f"QPushButton {{ border: none; background: transparent; color: {theme.TEXT}; text-decoration: underline;"
            f" padding: 0; font-size: {theme.FONT_SMALL_PX + 1}px; }}"
            f" QPushButton:hover {{ color: {theme.ACCENT}; }}")
        return link

    def _fit_wrapped_text(self) -> None:
        """A wrapped label inside a layout that sits in a stacked page is given too few lines unless told its height."""
        for label in (self._title, self._detail, self._empty, self._hint, self._note):
            width = max(1, self.width() - 2 * theme.PERSON_STATUS_PAD)
            label.setMinimumHeight(label.heightForWidth(width) if label.wordWrap() and label.text() else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_wrapped_text()

    @staticmethod
    def _button_style(primary: bool) -> str:
        if primary:
            return (f"QPushButton {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG}; font-weight: bold;"
                    f" border: 1px solid {theme.ICON_ACTIVE_BG}; border-radius: {theme.RADIUS}px; padding: 0 18px;"
                    f" min-height: {theme.CONTROL_H}px; }}"
                    f"QPushButton:hover {{ background: {theme.TEXT}; }}")
        return (f"QPushButton {{ background: transparent; color: {theme.TEXT}; border: 1px solid {theme.LINE_STRONG};"
                f" border-radius: {theme.RADIUS}px; padding: 0 14px; min-height: {theme.SMALL_BTN_H}px; }}"
                f"QPushButton:hover {{ background: {theme.BG_HOVER}; }}")

    def status_text(self) -> str:
        parts = [self._title.text(), self._detail.text() if not self._detail.isHidden() else ""]
        return "\n".join(p for p in parts if p)

    def status_button_text(self) -> str:
        return self._button.text() if not self._button.isHidden() else ""

    def click_status_button(self) -> None:
        if not self._button.isHidden():
            self._button.click()

    def status_is_primary(self) -> bool:
        """The look's own button (Start / Pause / Continue) is the white one."""
        return "background: " + theme.ICON_ACTIVE_BG in self._button.styleSheet()

    def other_button_text(self) -> str:
        """"Use X's scan" as the button of the block or as the link under Continue; "" when neither shows."""
        for widget in (self._other_button, self._other_link):
            if not widget.isHidden():
                return widget.text()
        return ""

    def other_button_is_primary(self) -> bool:
        return not self._other_button.isHidden()

    def click_other_button(self) -> None:
        for widget in (self._other_button, self._other_link):
            if not widget.isHidden():
                widget.click()
                return

    def cancel_link_text(self) -> str:
        return self._cancel_link.text() if not self._cancel_link.isHidden() else ""

    def click_cancel_link(self) -> None:
        if not self._cancel_link.isHidden():
            self._cancel_link.click()

    def hint_text(self) -> str:
        return self._hint.text() if not self._hint.isHidden() else ""

    def note_text(self) -> str:
        return self._note.text() if not self._note.isHidden() else ""

    def bar_is_busy(self) -> bool:
        return not self._bar.isHidden() and self._bar.maximum() == 0

    def _on_status_button(self) -> None:
        if self._people.scan_state == "running":
            self._people.pause_scan()
        else:
            self._people.start_scan()

    # ---- the right-click menu ----------------------------------------------------------------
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
        rename.triggered.connect(lambda: self.rename(name))
        remove = menu.addAction("Remove this name…")
        remove.setObjectName("remove")
        remove.triggered.connect(lambda: self.remove(name))
        return menu

    def rename(self, name: str) -> None:
        new = self._ask_rename(name)
        if new is None:
            return
        new = facetags.clean_name(new)
        if not new or new == name:
            return
        other = next((n for n in self._people.names()
                      if n != name and facetags.same_name(n, new)), None)
        if other is not None:
            if not self._confirm_merge(name, other):
                return
            new = other
        self._people.rename_person(name, new)

    def remove(self, name: str) -> None:
        photos = next((p.photos for p in self._people.people() if p.name == name), 0)
        if self._confirm_forget(name, photos):
            self._people.forget_person(name)

    # ---- the other computer's scan -------------------------------------------------------------
    def _on_other_ready(self, comparison: Comparison) -> None:
        if self._ask_other_scan(comparison):
            self._people.use_other_scan()
        else:
            self._people.cancel_other_scan()

    def _on_other_failed(self, code: str, message: str) -> None:
        if self._show_other_scan_problem(code, message) and code == UNREACHABLE:
            self._people.fetch_other_scan()

    # ---- dialogs (tests replace these) -------------------------------------------------------
    def _ask_other_scan(self, comparison: Comparison) -> bool:
        """Show what taking over the other computer's scan would do; True when the user says use it."""
        dialog = OtherScanDialog(self._people.other_scan_name, comparison, self.window())
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()

    def _show_other_scan_problem(self, code: str, message: str) -> bool:
        """Say why the scan cannot be used; True when the user chose Try again."""
        dialog = OtherScanProblemDialog(self._people.other_scan_name, code, message, self.window())
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()

    def _ask_rename(self, name: str) -> str | None:
        """The new name for ``name``; None when cancelled."""
        def check(text: str) -> str:
            return "" if facetags.clean_name(text) else "The name cannot be empty."

        dialog = make_name_dialog("Rename person", f"New name for “{name}”:", name, check, "Rename", self.window())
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
        return self._confirm(f"Make “{name}” and “{other}” one person?",
                             f"All the photos of “{name}” are named “{other}” instead.", "Make one person")

    def _confirm_forget(self, name: str, photos: int) -> bool:
        noun = "photo" if photos == 1 else "photos"
        return self._confirm(f"Take the name “{name}” off {number_text(photos)} {noun}?",
                             "The photos themselves are not touched.", "Remove name")
