"""The Storage view of the Sync page: the top status card, the storage, and the devices that sync with it; and the
question shown when the app quits with changes that are not on the storage yet.

Everything it shows comes from ``StorageSync`` (``status()``, ``run()``, ``storage()``, ``library()``,
``devices()``, ``config``); it calls ``sync_now()``, ``stop()``, ``pause()`` and ``rejoin()`` and nothing else. The
windows that belong to the buttons (set-up, the join summary, the questions, the holding folders, settings, the
login) are somebody else's: the page only says that one was asked for, with a signal.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..storagesync import OFF, StorageSync
from . import storage_format as fmt
from .backup_page import Row
from .backup_page import _style_sheet as backup_style_sheet
from .backup_widgets import ElidedLabel, role_label, set_role
from .icons import icon
from .backup_dialogs import _footer
from .sync_dialogs import _SyncDialog
from .widgets import IconWidget, transparent

HELD_STORAGE, HELD_LOCAL = "storage", "local"  # the keys of heldRequested and emptyRequested

TOP_ICONS = {
    "ok": ("check-circle", theme.STATUS_OK),
    "sync": ("arrows-clockwise", theme.TEXT_DIM),
    "warn": ("warning", theme.STATUS_WARN),
    "question": ("question", theme.STATUS_WARN),
}


def _style_sheet() -> str:
    t = theme
    extra = [
        ('QLabel[role="ttl"]', f"font-size: {t.STORAGE_TITLE_PX}px;"),
        ('QLabel[role="ttlwarn"]', f"font-size: {t.STORAGE_TITLE_PX}px; color: {t.STATUS_WARN};"),
    ]
    rules = "\n".join(f"#storagePage {sel} {{ {decl} }}" for sel, decl in extra)
    return backup_style_sheet().replace("#backupPage", "#storagePage") + "\n" + rules


def _switch_sheet() -> str:
    t = theme
    return (
        f"QFrame#viewSwitch {{ background: {t.BG_FLOAT}; border-radius: {t.RADIUS + 2}px; border: none; }}"
        f"QFrame#viewSwitch QPushButton {{ background: transparent; color: {t.TEXT_DIM};"
        f" border: 1px solid transparent; border-radius: {t.RADIUS}px; padding: 5px {t.STORAGE_SWITCH_SEG_PAD}px;"
        f" min-height: 0; }}"
        f"QFrame#viewSwitch QPushButton:hover:!checked {{ color: {t.TEXT}; }}"
        f"QFrame#viewSwitch QPushButton:checked {{ background: {t.BG_APP}; color: {t.TEXT}; font-weight: bold;"
        f" border: 1px solid {t.TEXT}; }}"
    )


class ViewSwitch(QFrame):
    """"Computers and drive" | "Storage": two segments, one of them on."""

    viewChanged = Signal(str)  # fmt.VIEW_COMPUTERS or fmt.VIEW_STORAGE, only when the owner pressed one

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("viewSwitch")
        self.setStyleSheet(_switch_sheet())
        row = QHBoxLayout(self)
        pad = theme.STORAGE_SWITCH_PAD
        row.setContentsMargins(pad, pad, pad, pad)
        row.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for key, label in fmt.VIEW_LABELS:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _=False, k=key: self.viewChanged.emit(k))
            bold = button.font()
            bold.setBold(True)
            bold.setPixelSize(theme.FONT_PX)
            # wide enough for the bold text of the segment that is on, so the switch does not change size
            button.setMinimumWidth(QFontMetrics(bold).horizontalAdvance(label) + 2 * theme.STORAGE_SWITCH_SEG_PAD + 4)
            self._group.addButton(button)
            row.addWidget(button)
            self.buttons[key] = button
        self.set_view(fmt.VIEW_COMPUTERS)

    def set_view(self, key: str) -> None:
        for k, button in self.buttons.items():
            button.setChecked(k == key)

    def view(self) -> str:
        return next((k for k, b in self.buttons.items() if b.isChecked()), fmt.VIEW_COMPUTERS)


def _hairline() -> QFrame:
    line = QFrame()
    line.setObjectName("hairline")
    line.setFixedHeight(1)
    return line


def _card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    box = QVBoxLayout(card)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(0)
    return card, box


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()  # it is out of the layout now: never leave it drawn until it is deleted
            item.widget().deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


def _link(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName("link")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class InfoRow(Row):
    """One row of the Storage or Devices card: an icon, a name line, grey lines, and View / Empty now on the held line."""

    def __init__(self, glyph: str, name_html: str, lines: list[str], held: str = "", status: tuple[str, str] = ("", ""),
                 parent: QWidget | None = None, link: str = ""):
        super().__init__(parent)
        self.setMinimumHeight(0)
        self.layout_.setContentsMargins(theme.CARD_PAD, 12, theme.CARD_PAD, 12)
        self.layout_.addWidget(IconWidget(icon(glyph, theme.TEXT_DIM), theme.ICON_PX), 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(3)
        self.name_label = QLabel(name_html)
        self.name_label.setTextFormat(Qt.TextFormat.RichText)
        column.addWidget(self.name_label)
        self.line_labels: list[QLabel] = []
        self.link_button: QPushButton | None = _link(link) if link else None
        for number, text in enumerate(lines):
            label = ElidedLabel(text)
            label.setProperty("role", "dim")
            self.line_labels.append(label)
            if number == len(lines) - 1 and self.link_button is not None:  # "Change…" follows the last line
                line_row = QHBoxLayout()
                line_row.setSpacing(8)
                line_row.addWidget(label)
                line_row.addWidget(self.link_button)
                line_row.addStretch(1)
                column.addLayout(line_row)
            else:
                column.addWidget(label)
        self.held_label = role_label(held, "dim")
        self.held_label.setVisible(bool(held))
        self.view_button = _link("View")
        self.empty_button = _link("Empty now")
        held_row = QHBoxLayout()
        held_row.setSpacing(6)
        held_row.addWidget(self.held_label)
        held_row.addWidget(self.view_button)
        held_row.addWidget(self.empty_button)
        held_row.addStretch(1)
        column.addLayout(held_row)
        self.view_button.setVisible(False)
        self.empty_button.setVisible(False)
        self.layout_.addLayout(column, 1)
        word, role = status
        self.status_label = role_label(word, role)
        self.status_label.setVisible(bool(word))
        self.layout_.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)


class StoragePage(QWidget):
    """The Storage view. It lives inside the Sync page (below its title and switch) or on its own."""

    setupRequested = Signal()
    joinRequested = Signal()
    questionsRequested = Signal()
    keepRequested = Signal()  # "Change…" on this computer's row
    heldRequested = Signal(str)  # "storage" or "local"
    emptyRequested = Signal(str)  # "storage" or "local"
    settingsRequested = Signal()
    loginRequested = Signal()
    viewRequested = Signal(str)  # the switch was pressed: fmt.VIEW_COMPUTERS or fmt.VIEW_STORAGE

    def __init__(self, storage: StorageSync, parent: QWidget | None = None,
                 now: Callable[[], datetime] | None = None):
        super().__init__(parent)
        self._storage = storage
        self._now = now or datetime.now
        self._action = ""
        self.setObjectName("storagePage")
        transparent(self)
        self.setStyleSheet(_style_sheet())
        self.storage_rows: list[InfoRow] = []
        self.device_rows: list[InfoRow] = []

        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.CARD_GAP)
        body.addLayout(self._build_header())
        body.addWidget(self._build_top())
        self.note_label = role_label("", "dim")
        self.note_label.setWordWrap(True)
        self.note_label.setContentsMargins(2, 2, 2, 0)
        body.addWidget(self.note_label)
        self.warning_label = role_label(fmt.OFF_WARNING, "faint")
        self.warning_label.setWordWrap(True)
        self.warning_label.setContentsMargins(2, 2, 2, 0)
        body.addWidget(self.warning_label)

        self.on_box = transparent(QWidget())
        on = QVBoxLayout(self.on_box)
        on.setContentsMargins(0, 0, 0, 0)
        on.setSpacing(theme.CARD_GAP)
        on.addWidget(role_label("Storage", "section"))
        self.storage_card, self._storage_box = _card()
        on.addWidget(self.storage_card)
        on.addSpacing(theme.SECTION_GAP - theme.CARD_GAP)
        on.addWidget(role_label("Devices", "section"))
        self.devices_card, self._devices_box = _card()
        on.addWidget(self.devices_card)
        body.addWidget(self.on_box)
        body.addStretch(1)

        storage.changed.connect(self.refresh)
        storage.questionsChanged.connect(self.refresh)
        storage.progressChanged.connect(self._on_progress)
        storage.syncFinished.connect(self._on_finished)
        self.refresh()

    # ---- construction -----------------------------------------------------------------------
    def _build_header(self) -> QHBoxLayout:
        title = QLabel("Sync")
        title.setObjectName("pageTitle")
        title.setMinimumHeight(theme.CONTROL_H)
        self.switch = ViewSwitch()
        self.switch.set_view(fmt.VIEW_STORAGE)
        self.switch.viewChanged.connect(self.viewRequested)
        self.settings_button = QPushButton("Settings")
        self.settings_button.setObjectName("flat")
        self.settings_button.setIcon(icon("gear", theme.TEXT_DIM))
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.settingsRequested)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(title)
        header.addWidget(self.switch)
        header.addStretch(1)
        header.addWidget(self.settings_button)
        return header

    def _build_top(self) -> QFrame:
        self.top_card_frame, box = _card()
        box.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.top_icon = IconWidget(icon("check-circle", theme.STATUS_OK), theme.ICON_PX)
        row.addWidget(self.top_icon, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(6)
        self.top_title = role_label("", "ttl")
        self.top_title.setWordWrap(True)
        self.top_bar = QProgressBar()
        self.top_bar.setRange(0, 100)
        self.top_bar.setTextVisible(False)
        self.top_bar.setFixedHeight(theme.PROGRESS_H)
        self.top_sub = role_label("", "dim")
        self.top_sub.setWordWrap(True)
        self.top_current = ElidedLabel("")
        self.top_current.setProperty("role", "faint")
        texts.addWidget(self.top_title)
        texts.addWidget(self.top_bar)
        texts.addWidget(self.top_sub)
        self.off_label = role_label(fmt.OFF_NOTHING, "dim")  # the off state's second grey sentence
        self.off_label.setWordWrap(True)
        texts.addWidget(self.off_label)
        texts.addWidget(self.top_current)
        row.addLayout(texts, 1)
        self.top_button = QPushButton("")
        self.top_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top_button.clicked.connect(self._on_top_button)
        row.addWidget(self.top_button, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(row)
        return self.top_card_frame

    # ---- reading the manager ----------------------------------------------------------------------
    def top(self) -> fmt.TopCard:
        s = self._storage
        return fmt.top_card(s.status(), s.run(), s.storage(), s.library(), self._now())

    def refresh(self, *_args) -> None:
        """Bring everything up to date with the manager."""
        s = self._storage
        status = s.status()
        off = status.state == OFF
        first = status.joining and status.first_upload  # the screen of the first upload is the card alone
        self.settings_button.setEnabled(not off)
        self.warning_label.setVisible(off)
        self.on_box.setVisible(not off and not first)
        self._show_top(self.top(), off)
        if not off and not first:
            self._refresh_storage()
            self._refresh_devices()

    def _on_progress(self, _run) -> None:
        self._show_top(self.top(), self._storage.status().state == OFF)

    def _on_finished(self, _outcome) -> None:
        self.refresh()

    # ---- the top card -------------------------------------------------------------------------------
    def _show_top(self, card: fmt.TopCard, off: bool) -> None:
        self._action = card.action
        name, color = TOP_ICONS[card.icon]
        if off:
            name, color = "cloud", theme.TEXT_DIM
        self.top_icon.setIcon(icon(name, color))
        self.top_title.setText(card.title)
        set_role(self.top_title, "ttlwarn" if card.warn else "ttl")
        self.top_bar.setVisible(card.bar is not None)
        if card.bar is not None:
            if card.bar < 0:
                self.top_bar.setRange(0, 0)
            else:
                self.top_bar.setRange(0, 100)
                self.top_bar.setValue(card.bar)
        sub = card.sub
        if off:
            sub = fmt.OFF_TEXT
        self.top_sub.setText(sub)
        self.top_sub.setVisible(bool(sub))
        self.top_current.setText(card.current)
        self.top_current.setVisible(bool(card.current))
        self.top_button.setText(card.button)
        self.top_button.setVisible(bool(card.button))
        self.top_button.setEnabled(card.enabled)
        self.top_button.setObjectName("primary" if card.main else "")
        self.top_button.style().unpolish(self.top_button)
        self.top_button.style().polish(self.top_button)
        note = card.note
        if off:
            note = ""
        self.note_label.setText(note)
        self.note_label.setVisible(bool(note))
        self.off_label.setVisible(off)

    def _on_top_button(self) -> None:
        action, s = self._action, self._storage
        if action in (fmt.A_SYNC, fmt.A_RESUME):
            s.sync_now()
        elif action == fmt.A_STOP:
            s.stop()
        elif action == fmt.A_PAUSE:
            s.pause()
        elif action == fmt.A_REJOIN:
            s.rejoin()
        elif action == fmt.A_QUESTIONS:
            self.questionsRequested.emit()
        elif action == fmt.A_JOIN:
            self.joinRequested.emit()
        elif action == fmt.A_SETTINGS:
            self.settingsRequested.emit()
        elif action == fmt.A_LOGIN:
            self.loginRequested.emit()
        elif action == fmt.A_SETUP:
            self.setupRequested.emit()

    # ---- the storage and the devices ----------------------------------------------------------------
    def _refresh_storage(self) -> None:
        _clear(self._storage_box)
        self.storage_rows = []
        info = self._storage.storage()
        self.storage_card.setVisible(info is not None)
        if info is None:
            return
        row = fmt.storage_row(info)
        name = escape(row.name)
        if row.detail:
            name += f' <span style="color:{theme.TEXT_DIM}">· {escape(row.detail)}</span>'
        widget = InfoRow("cloud", name, [row.size] if row.size else [], row.held,
                         (row.status, "ok" if row.ok else "warn"))
        if info.held is not None and info.held.files:
            widget.view_button.setVisible(True)
            widget.empty_button.setVisible(True)
            widget.view_button.clicked.connect(lambda: self.heldRequested.emit(HELD_STORAGE))
            widget.empty_button.clicked.connect(lambda: self.emptyRequested.emit(HELD_STORAGE))
        self._storage_box.addWidget(widget)
        self.storage_rows.append(widget)

    def _refresh_devices(self) -> None:
        _clear(self._devices_box)
        self.device_rows = []
        s = self._storage
        library = s.library()
        cfg = s.config
        lines = fmt.device_lines(s.devices(), library, cfg.device_name, self._now())
        for i, line in enumerate(lines):
            if i:
                self._devices_box.addWidget(_hairline())
            name = escape(line.title)
            if line.detail:
                name += f' <span style="color:{theme.TEXT_DIM}">· {escape(line.detail)}</span>'
            widget = InfoRow(line.icon, name, [line.sub] if line.sub else [], line.held if line.this else "",
                             link=line.link if line.this and line.sub else "")
            if widget.link_button is not None:
                widget.link_button.clicked.connect(self.keepRequested)
            if line.this and library.held is not None and library.held.files:
                widget.view_button.setVisible(True)
                widget.empty_button.setVisible(True)
                widget.view_button.clicked.connect(lambda: self.heldRequested.emit(HELD_LOCAL))
                widget.empty_button.clicked.connect(lambda: self.emptyRequested.emit(HELD_LOCAL))
            self._devices_box.addWidget(widget)
            self.device_rows.append(widget)


class QuitDialog(_SyncDialog):
    """"12 changes are not on the storage yet": Cancel, "Quit, send them next time", "Send them, then quit".
    ``choice`` is "cancel", "quit" or "send" once it is closed."""

    CANCEL, QUIT, SEND = "cancel", "quit", "send"

    def __init__(self, unsent: int, parent: QWidget | None = None):
        super().__init__(fmt.quit_title(unsent), theme.STORAGE_QUIT_W, None, parent)  # type: ignore[arg-type]
        self.choice = self.CANCEL
        _page, box = self._page()
        self.body_label = self._wrapped(fmt.QUIT_TEXT, "body")
        box.addWidget(self.body_label)
        box.addSpacing(14)
        self.cancel_button = self._button(fmt.QUIT_CANCEL)
        self.quit_button = self._button(fmt.QUIT_LATER)
        self.send_button = self._button(fmt.QUIT_SEND, primary=True)
        self.send_button.setDefault(True)
        self.cancel_button.setAutoDefault(False)
        self.quit_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.quit_button.clicked.connect(lambda: self._done(self.QUIT))
        self.send_button.clicked.connect(lambda: self._done(self.SEND))
        box.addLayout(_footer(self.cancel_button, right=(self.quit_button, self.send_button)))
        self._fit()
        self.send_button.setFocus()

    def _done(self, choice: str) -> None:
        self.choice = choice
        self.accept()
