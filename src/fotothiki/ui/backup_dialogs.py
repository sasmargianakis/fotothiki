"""The two Backup dialogs: where the backup is kept (connect / settings) and restoring from a run.

Both are frameless like the export dialog and talk to ``BackupManager`` only. Passwords live in the
line edits alone: they are never logged, never stored here and are cleared when the dialog closes.
"""

from __future__ import annotations

import html
import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..backup import OVERRIDE_ENV, BackupManager, ProbeResult, Run, RunProgress, RunResult
from ..core import secrets
from ..core.restic import Snapshot
from ..core.sshsetup import NEW, HostCheck, format_server, split_server
from . import backup_format as fmt
from .backup_widgets import ElidedLabel, role_label, set_role
from .export_dialog import PathField
from .export_dialog import _style_sheet as export_style_sheet
from .icons import icon
from .widgets import REVEAL_TEXT


def _dialog_style_sheet() -> str:
    """The export dialog's rules plus the few extra widgets these dialogs have."""
    t = theme
    extra = [
        ('QLabel[role="ok"]', f"color: {t.STATUS_OK};"),
        ('QLabel[role="warn"]', f"color: {t.STATUS_WARN};"),
        ('QLabel[role="faint"]', f"color: {t.TEXT_FAINT};"),
        ('QLabel[role="headlinewarn"]', f"color: {t.STATUS_WARN}; font-size: {t.FONT_TITLE_PX}px;"),
        ("QLineEdit", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                      f" padding: 0 10px; min-height: {t.CONTROL_H - 2}px; selection-background-color: {t.BG_SELECTED};"),
        ("QLineEdit:focus", f"border-color: {t.TEXT_DIM};"),
        ("QLineEdit:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QListWidget", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px; outline: 0;"),
        ("QListWidget::item", f"border-bottom: 1px solid {t.LINE};"),
        ("QListWidget::item:selected", f"background: {t.BG_SELECTED};"),
        ("QListWidget::item:hover:!selected", f"background: {t.BG_HOVER};"),
        ("QFrame#confirm", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
        ("QFrame#how", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
        ("QLineEdit#fingerprint", f"font-family: \"{QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()}\";"
                                  f" font-size: {t.FONT_MONO_PX}px; color: {t.TEXT};"),
        ("QPushButton#link", f"border: none; background: transparent; color: {t.TEXT}; padding: 0;"),
        ("QPushButton#link:hover", f"color: {t.TEXT_DIM};"),
    ]
    return export_style_sheet() + "\n" + "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in extra)


class _FramelessDialog(QDialog):
    """Frameless dialog with the export dialog's frame, header (title and close button) and styling."""

    def __init__(self, title: str, width: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(width)
        self.setStyleSheet(_dialog_style_sheet())
        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        header = QWidget()
        header.setObjectName("dlgHeader")
        header.setFixedHeight(52)
        row = QHBoxLayout(header)
        row.setContentsMargins(22, 0, 12, 0)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("dlgTitle")
        close = QToolButton()
        close.setObjectName("close")
        close.setIcon(icon("x", theme.TEXT_DIM))
        close.setIconSize(QSize(theme.ICON_PX - 4, theme.ICON_PX - 4))
        close.setFixedSize(theme.CONTROL_H, theme.CONTROL_H)
        close.setToolTip("Close")
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.clicked.connect(self.reject)
        row.addWidget(self.title_label)
        row.addStretch(1)
        row.addWidget(close)
        self._header = header
        layout.addWidget(header)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(8)
        self.stack.addWidget(page)
        return page, box

    def _set_page(self, page: QWidget) -> None:
        self.stack.setCurrentWidget(page)
        self._fit()

    def _fit(self) -> None:
        """Make the dialog as tall as the current page (a stack is otherwise as tall as its tallest page).
        Called again whenever something on the page appears or goes away."""
        page = self.stack.currentWidget()
        if page is None:
            return
        page.layout().activate()
        wanted = max(page.sizeHint().height(), page.layout().totalHeightForWidth(self.width() - 2))
        self.stack.setFixedHeight(wanted)
        self.setFixedHeight(self._header.height() + wanted + 2)

    def current_page(self) -> QWidget:
        return self.stack.currentWidget()

    @staticmethod
    def _button(text: str, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _clear_secrets(self) -> None:
        for edit in self.findChildren(QLineEdit):
            edit.clear()

    def done(self, result: int) -> None:
        self._clear_secrets()
        super().done(result)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < self._header.height():
            handle = self.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                return
        super().mousePressEvent(event)


def _password_edit(placeholder: str = "") -> QLineEdit:
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    edit.setPlaceholderText(placeholder)
    edit.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhNoPredictiveText
                             | Qt.InputMethodHint.ImhNoAutoUppercase | Qt.InputMethodHint.ImhSensitiveData)
    return edit


def _field_label(text: str) -> QLabel:
    return role_label(text, "group")


def _footer(*left: QWidget, right: tuple[QWidget, ...] = ()) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(10)
    for w in left:
        row.addWidget(w)
    row.addStretch(1)
    for w in right:
        row.addWidget(w)
    return row


# ---------------------------------------------------------------------------------------------
# Is this the right server? (the two pages shared by Backup and Sync)
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class KeyTexts:
    """The words of the host-key pages, which differ between a backup server and another computer."""

    confirm_title: str
    key_label: str  # "The server's key"
    intro: str  # {host} is filled in
    how: str  # what to compare with
    command: str  # a command to run on the other side, or ""
    sent: str  # "Nothing has been sent to the server yet."
    changed_intro: str  # {host} is filled in
    stop: str  # "Nothing was sent. If you did not reinstall the server, stop here."


class HostKeyPages:
    """Mixin for a ``_FramelessDialog``: the confirmation page (first use of a host) and the changed-key page.

    The dialog supplies ``_key_back()`` (leave without saving), ``_key_continue(key)`` (the user confirmed
    exactly this key), ``_key_forget(check)`` (the user asked to forget the saved key) and ``_key_title``."""

    def _build_key_pages(self: "_FramelessDialog", texts: KeyTexts) -> None:  # type: ignore[misc]
        self._key_texts = texts
        self._key_check: HostCheck | None = None
        self._key_waiting = False
        # -- confirmation
        page, box = self._page()
        self.key_page = page
        self.key_intro = QLabel()
        self.key_intro.setWordWrap(True)
        self.key_intro.setTextFormat(Qt.TextFormat.RichText)
        self.key_field = self._fingerprint_edit()
        self.copy_button = self._button("Copy")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self.copy_fingerprint)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.key_field, 1)
        row.addWidget(self.copy_button)
        how = QFrame()
        how.setObjectName("how")
        how_box = QVBoxLayout(how)
        how_box.setContentsMargins(12, 10, 12, 10)
        how_box.setSpacing(6)
        how_box.addWidget(QLabel("How to check"))
        how_text = role_label(texts.how, "dim")
        how_text.setWordWrap(True)
        how_box.addWidget(how_text)
        if texts.command:
            command = self._fingerprint_edit()
            command.setText(texts.command)
            how_box.addWidget(command)
            self.key_command = command
        self.key_sent = role_label(texts.sent, "note")
        self.key_sent.setWordWrap(True)
        self.key_status = role_label("", "warn")
        self.key_status.setWordWrap(True)
        self.key_status.setVisible(False)
        self.key_back = self._button("Back")
        self.key_back.setAutoDefault(False)
        self.key_back.clicked.connect(self._key_back)
        self.key_continue = self._button("It matches, continue", primary=True)
        self.key_continue.setAutoDefault(False)  # Enter, still down from pressing Connect, must not confirm
        self.key_continue.setDefault(False)
        self.key_continue.clicked.connect(self.confirm_key)
        box.addWidget(self.key_intro)
        box.addSpacing(4)
        box.addWidget(_field_label(texts.key_label))
        box.addLayout(row)
        box.addWidget(how)
        box.addWidget(self.key_sent)
        box.addWidget(self.key_status)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.key_back, self.key_continue)))
        # -- changed key
        page, box = self._page()
        self.changed_page = page
        self.changed_intro = QLabel()
        self.changed_intro.setWordWrap(True)
        self.changed_intro.setTextFormat(Qt.TextFormat.RichText)
        self.saved_field = self._fingerprint_edit()
        self.answering_field = self._fingerprint_edit()
        stop = role_label(texts.stop, "warn")
        stop.setWordWrap(True)
        self.forget_button = self._button("Forget the saved key…")
        self.forget_button.setObjectName("link")
        self.forget_button.setAutoDefault(False)
        font = self.forget_button.font()
        font.setUnderline(True)
        self.forget_button.setFont(font)
        self.forget_button.clicked.connect(self.ask_forget)
        self.changed_close = self._button("Close", primary=True)
        self.changed_close.setAutoDefault(False)
        self.changed_close.clicked.connect(self.reject)
        self.changed_actions = QWidget()
        self.changed_actions.setLayout(_footer(self.forget_button, right=(self.changed_close,)))
        self.changed_actions.layout().setContentsMargins(0, 0, 0, 0)
        self.forget_confirm = QFrame()
        self.forget_confirm.setObjectName("confirm")
        confirm_row = QHBoxLayout(self.forget_confirm)
        confirm_row.setContentsMargins(14, 10, 10, 10)
        confirm_row.setSpacing(10)
        ask = QLabel("Forget the saved key? You will be asked to check the key again.")
        ask.setWordWrap(True)
        confirm_row.addWidget(ask, 1)
        self.forget_yes = self._button("Forget")
        self.forget_yes.setAutoDefault(False)
        self.forget_yes.clicked.connect(self.confirm_forget)
        self.forget_no = self._button("Cancel", primary=True)
        self.forget_no.setAutoDefault(False)
        self.forget_no.clicked.connect(self.cancel_forget)
        confirm_row.addWidget(self.forget_yes)
        confirm_row.addWidget(self.forget_no)
        self.forget_confirm.setVisible(False)
        box.addWidget(self.changed_intro)
        box.addSpacing(4)
        box.addWidget(_field_label("Saved earlier"))
        box.addWidget(self.saved_field)
        box.addWidget(_field_label("Answering now"))
        box.addWidget(self.answering_field)
        box.addSpacing(6)
        box.addWidget(stop)
        box.addSpacing(14)
        box.addWidget(self.changed_actions)
        box.addWidget(self.forget_confirm)

    @staticmethod
    def _fingerprint_edit() -> QLineEdit:
        edit = QLineEdit()
        edit.setObjectName("fingerprint")
        edit.setReadOnly(True)
        edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        return edit

    def show_key_confirm(self: "_FramelessDialog", check: HostCheck) -> None:  # type: ignore[misc]
        """Page: "Is this ...?" with the fingerprint that answered. Nothing is saved until the user confirms."""
        assert check.state == NEW and check.found is not None
        self._key_check = check
        self._key_waiting = False
        self.title_label.setText(self._key_texts.confirm_title)
        self.key_intro.setText(self._key_texts.intro.format(host=html.escape(check.host)))
        self.key_field.setText(check.found.fingerprint)
        self.key_field.setCursorPosition(0)
        self.key_status.setVisible(False)
        self.key_back.setEnabled(True)
        self.key_continue.setEnabled(True)
        self.key_continue.setText("It matches, continue")
        self._set_page(self.key_page)
        self.key_back.setFocus()

    def show_key_changed(self: "_FramelessDialog", check: HostCheck) -> None:  # type: ignore[misc]
        """Page: "This is not the server you connected to before". Nothing was sent; the only way on is Forget."""
        self._key_check = check
        self._key_waiting = False
        self.title_label.setText("This is not the server you connected to before")
        self.changed_intro.setText(self._key_texts.changed_intro.format(host=html.escape(check.host)))
        self.saved_field.setText(check.saved)
        self.saved_field.setCursorPosition(0)
        self.answering_field.setText(check.found.fingerprint if check.found else "Could not be read")
        self.answering_field.setCursorPosition(0)
        self.forget_confirm.setVisible(False)
        self.changed_actions.setVisible(True)
        self._set_page(self.changed_page)
        self.changed_close.setFocus()

    def showing_key_page(self: "_FramelessDialog") -> bool:  # type: ignore[misc]
        return self.current_page() in (self.key_page, self.changed_page)

    def copy_fingerprint(self) -> None:
        QGuiApplication.clipboard().setText(self.key_field.text())

    def confirm_key(self) -> None:
        """"It matches, continue": hand back exactly the key that was shown."""
        check = self._key_check
        if self._key_waiting or check is None or check.state != NEW or check.found is None:
            return
        self._key_waiting = True
        self.key_back.setEnabled(False)
        self.key_continue.setEnabled(False)
        self.key_continue.setText("Connecting…")
        self._key_continue(check.found)

    def key_failed(self: "_FramelessDialog", text: str) -> None:  # type: ignore[misc]
        """Something went wrong after the user confirmed: say so on the confirmation page."""
        self._key_waiting = False
        self.key_back.setEnabled(True)
        self.key_continue.setEnabled(True)
        self.key_continue.setText("It matches, continue")
        set_role(self.key_status, "warn")
        self.key_status.setText(text)
        self.key_status.setVisible(bool(text))
        self._fit()

    def ask_forget(self: "_FramelessDialog") -> None:  # type: ignore[misc]
        self.changed_actions.setVisible(False)
        self.forget_confirm.setVisible(True)
        self.forget_no.setFocus()
        self._fit()

    def cancel_forget(self: "_FramelessDialog") -> None:  # type: ignore[misc]
        self.forget_confirm.setVisible(False)
        self.changed_actions.setVisible(True)
        self._fit()

    def confirm_forget(self) -> None:
        check = self._key_check
        if check is not None:
            self._key_forget(check)


# ---------------------------------------------------------------------------------------------
# Destination
# ---------------------------------------------------------------------------------------------
_BACKUP_KEY_TEXTS = KeyTexts(
    confirm_title="Is this your server?",
    key_label="The server's key",
    intro="This computer has not connected to <b>{host}</b> before. Check that the key below is your server's, "
          "so the password goes to the right place.",
    how="Compare it with the ED25519 key your storage provider shows for this server (its website or your "
        "account page). It must be the same, letter for letter.",
    command="",
    sent="Nothing has been sent to the server yet.",
    changed_intro="The key of <b>{host}</b> has changed. Either the server was reinstalled, or something else "
                  "is answering at this address.",
    stop="Nothing was sent. If you did not reinstall the server, stop here.",
)


class BackupDestinationDialog(HostKeyPages, _FramelessDialog):
    """Connect to the backup server and its backup, or look at and disconnect the one that is connected."""

    def __init__(self, backup: BackupManager, parent: QWidget | None = None):
        super().__init__("Backup storage", theme.BACKUP_DIALOG_W, parent)
        self._backup = backup
        self._local = bool(os.environ.get(OVERRIDE_ENV))
        self._probing = False
        self._opening = False
        self._verifying = False
        self._create = False
        self._fingerprint = ""
        self._build_connect()
        self._build_new()
        self._build_existing()
        self._build_connected()
        self._build_key_pages(_BACKUP_KEY_TEXTS)
        backup.probeFinished.connect(self._on_probe)
        backup.taskFinished.connect(self._on_task)
        self.show_mode()

    # ---- the pages --------------------------------------------------------------------------
    def _build_connect(self) -> None:
        page, box = self._page()
        self.connect_page = page
        cfg = self._backup.config
        self.host_edit = QLineEdit(format_server(cfg.host, cfg.port) if cfg.host else "")
        self.host_edit.setPlaceholderText("storage.example.com")
        self.user_edit = QLineEdit(cfg.user)
        self.storage_edit = _password_edit()
        self.storage_edit.setPlaceholderText("")
        self.host_note = role_label("Add :port if your server does not use 22.", "note")
        self.host_note.setWordWrap(True)
        self.storage_note = role_label("Needed once on this computer, to install its key. It is not saved.", "note")
        self.storage_note.setWordWrap(True)
        self.local_label = QLabel("Using the local test repository.")
        self.connect_status = role_label("", "warn")
        self.connect_status.setWordWrap(True)
        self.connect_status.setVisible(False)
        self.connect_button = self._button("Connect", primary=True)
        self.connect_button.clicked.connect(self.start_probe)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self._connect_fields = [self.host_edit, self.user_edit, self.storage_edit]
        for edit in (self.host_edit, self.user_edit, self.storage_edit):
            edit.textChanged.connect(self._update_connect_button)
            edit.returnPressed.connect(self.start_probe)
        if self._local:
            box.addWidget(self.local_label)
        else:
            box.addWidget(_field_label("Server"))
            box.addWidget(self.host_edit)
            box.addWidget(self.host_note)
            box.addWidget(_field_label("User name"))
            box.addWidget(self.user_edit)
            box.addWidget(_field_label("Password"))
            box.addWidget(self.storage_edit)
            box.addWidget(self.storage_note)
        box.addSpacing(6)
        box.addWidget(self.connect_status)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.cancel_button, self.connect_button)))
        self._update_connect_button()

    def _build_new(self) -> None:
        page, box = self._page()
        self.new_page = page
        self.new_intro = QLabel("No backup on this storage yet. Choose a backup password.")
        self.new_intro.setWordWrap(True)
        self.new_fingerprint = role_label("", "note")
        self.new_edit = _password_edit()
        self.repeat_edit = _password_edit()
        self.new_hint = role_label("", "warn")
        self.new_hint.setWordWrap(True)
        note = role_label("Every computer that uses this backup needs this password. Without it the backup "
                          "cannot be read, so keep a copy somewhere safe.", "note")
        note.setWordWrap(True)
        self.new_status = role_label("", "warn")
        self.new_status.setWordWrap(True)
        self.new_status.setVisible(False)
        self.create_button = self._button("Create backup", primary=True)
        self.create_button.clicked.connect(self.start_open)
        self.new_back = self._button("Back")
        self.new_back.clicked.connect(self.show_connect_step)
        for edit in (self.new_edit, self.repeat_edit):
            edit.textChanged.connect(self._update_new)
            edit.returnPressed.connect(self.start_open)
        box.addWidget(self.new_fingerprint)
        box.addSpacing(4)
        box.addWidget(self.new_intro)
        box.addWidget(_field_label("Backup password"))
        box.addWidget(self.new_edit)
        box.addWidget(_field_label("Repeat the password"))
        box.addWidget(self.repeat_edit)
        box.addWidget(self.new_hint)
        box.addWidget(note)
        box.addSpacing(6)
        box.addWidget(self.new_status)
        box.addSpacing(14)
        box.addLayout(_footer(self.new_back, right=(self.create_button,)))
        self._update_new()

    def _build_existing(self) -> None:
        page, box = self._page()
        self.existing_page = page
        self.existing_fingerprint = role_label("", "note")
        intro = QLabel("A backup already exists on this storage. Enter its password.")
        intro.setWordWrap(True)
        self.existing_edit = _password_edit()
        self.existing_status = role_label("", "warn")
        self.existing_status.setWordWrap(True)
        self.existing_status.setVisible(False)
        self.open_button = self._button("Open backup", primary=True)
        self.open_button.clicked.connect(self.start_open)
        self.existing_back = self._button("Back")
        self.existing_back.clicked.connect(self.show_connect_step)
        self.existing_edit.textChanged.connect(self._update_existing)
        self.existing_edit.returnPressed.connect(self.start_open)
        box.addWidget(self.existing_fingerprint)
        box.addSpacing(4)
        box.addWidget(intro)
        box.addWidget(_field_label("Backup password"))
        box.addWidget(self.existing_edit)
        box.addSpacing(6)
        box.addWidget(self.existing_status)
        box.addSpacing(14)
        box.addLayout(_footer(self.existing_back, right=(self.open_button,)))
        self._update_existing()

    def _build_connected(self) -> None:
        page, box = self._page()
        self.connected_page = page
        self.server_value = QLabel()
        self.user_value = QLabel()
        self.key_value = QLabel()
        self.key_value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.key_value.setWordWrap(True)
        self.user_title = _field_label("User name")
        for title, value in (("Server", self.server_value), (None, self.user_value), ("Server key", self.key_value)):
            box.addWidget(self.user_title if title is None else _field_label(title))
            box.addWidget(value)
        self.password_note = role_label(f"The backup password is kept in {secrets.backend_label()}.", "note")
        self.password_note.setWordWrap(True)
        box.addSpacing(6)
        box.addWidget(self.password_note)
        self.verify_status = role_label("", "dim")
        self.verify_status.setWordWrap(True)
        self.verify_status.setVisible(False)
        box.addSpacing(6)
        box.addWidget(self.verify_status)
        self.verify_button = self._button("Verify backup")
        self.verify_button.clicked.connect(self.start_verify)
        self.disconnect_button = self._button("Disconnect")
        self.disconnect_button.clicked.connect(self.ask_disconnect)
        self.close_button = self._button("Close", primary=True)
        self.close_button.clicked.connect(self.accept)
        self.actions = QWidget()
        self.actions.setLayout(_footer(self.verify_button, self.disconnect_button, right=(self.close_button,)))
        self.actions.layout().setContentsMargins(0, 0, 0, 0)
        self.confirm = QFrame()
        self.confirm.setObjectName("confirm")
        confirm_row = QHBoxLayout(self.confirm)
        confirm_row.setContentsMargins(14, 10, 10, 10)
        confirm_row.setSpacing(10)
        confirm_row.addWidget(QLabel("Disconnect? Nothing is deleted from the storage."), 1)
        self.confirm_yes = self._button("Disconnect", primary=True)
        self.confirm_yes.clicked.connect(self.confirm_disconnect)
        self.confirm_no = self._button("Cancel")
        self.confirm_no.clicked.connect(self.cancel_disconnect)
        confirm_row.addWidget(self.confirm_yes)
        confirm_row.addWidget(self.confirm_no)
        self.confirm.setVisible(False)
        box.addSpacing(14)
        box.addWidget(self.actions)
        box.addWidget(self.confirm)

    # ---- modes and steps -----------------------------------------------------------------------
    def mode(self) -> str:
        return "connected" if self.current_page() is self.connected_page else "connect"

    def show_mode(self) -> None:
        if self._backup.connected:
            self._fill_connected()
            self.title_label.setText("Backup storage")
            self._set_page(self.connected_page)
        else:
            self.show_connect_step()

    def show_connect_step(self) -> None:
        self.title_label.setText("Connect backup storage")
        self._set_busy(False)
        self._set_page(self.connect_page)
        if not self._local:
            (self.host_edit if not self.host_edit.text() else self.storage_edit).setFocus()

    def show_password_step(self, repository: str, fingerprint: str = "") -> None:
        """Step 2: ``repository`` is "missing" (choose a password) or "present" (enter it)."""
        self._fingerprint = fingerprint
        text = f"Server key: {fingerprint}" if fingerprint else ""
        for label in (self.new_fingerprint, self.existing_fingerprint):
            label.setText(text)
            label.setVisible(bool(text))
        if repository == "present":
            self._create = False
            self._set_page(self.existing_page)
            self.existing_edit.setFocus()
        else:
            self._create = True
            self._set_page(self.new_page)
            self.new_edit.setFocus()

    def _fill_connected(self) -> None:
        cfg = self._backup.config
        if self._local:
            self.server_value.setText("Local test repository")
            self.user_title.setVisible(False)
            self.user_value.setVisible(False)
            self.key_value.setText("Not used")
        else:
            self.server_value.setText(format_server(cfg.host, cfg.port))
            self.user_value.setText(cfg.user)
            self.key_value.setText(self._backup.fingerprint() or "Not known yet")
        self.verify_status.setVisible(False)
        self.confirm.setVisible(False)
        self.actions.setVisible(True)
        self.verify_button.setEnabled(True)
        self.verify_button.setText("Verify backup")

    # ---- step 1: connect --------------------------------------------------------------------
    def _update_connect_button(self) -> None:
        ready = self._local or bool(self.host_edit.text().strip() and self.user_edit.text().strip())
        self.connect_button.setEnabled(ready and not self._probing)

    def _set_busy(self, busy: bool) -> None:
        """Lock the inputs of whichever step is running a task."""
        for edit in (*self._connect_fields, self.new_edit, self.repeat_edit, self.existing_edit):
            edit.setEnabled(not busy)
        self.connect_button.setText("Connecting…" if self._probing else "Connect")
        for button in (self.new_back, self.existing_back):
            button.setEnabled(not busy)
        self.create_button.setText("Creating…" if busy and self._opening and self._create else "Create backup")
        self.open_button.setText("Opening…" if busy and self._opening and not self._create else "Open backup")
        if busy:
            for button in (self.connect_button, self.create_button, self.open_button):
                button.setEnabled(False)
        else:
            self._update_connect_button()
            self._update_new()
            self._update_existing()

    def _server(self) -> tuple[str, int]:
        """The host and port typed in the Server field (``ValueError`` with a sentence if it is not valid)."""
        if self._local and not self.host_edit.text().strip():
            return "", self._backup.config.port
        return split_server(self.host_edit.text())

    def start_probe(self) -> None:
        if self._probing or not self.connect_button.isEnabled():
            return
        self._probing = True
        self.connect_status.setVisible(False)
        self._set_busy(True)
        try:
            host, port = self._server()
        except ValueError as exc:
            self._probing = False
            self._set_busy(False)
            self._show_status(self.connect_status, str(exc))
            return
        self._backup.probe(host, self.user_edit.text(), port, self.storage_edit.text())
        if not self._backup.busy:  # the manager ignored it: another task is running
            self._probing = False
            self._set_busy(False)
            self._show_status(self.connect_status, "Busy with something else. Try again in a moment.")

    def _on_probe(self, result: ProbeResult) -> None:
        if not self._probing:
            return
        self._probing = False
        self._set_busy(False)
        if result.key is not None:  # the server's key needs the user's eyes; nothing was sent
            if result.key.state == NEW:
                self.show_key_confirm(result.key)
            else:
                self.show_key_changed(result.key)
            return
        if not result.ok:
            if self.showing_key_page():
                if self.current_page() is self.key_page:
                    self.key_failed(result.message)
                    return
                self.show_connect_step()
            self._show_status(self.connect_status, result.message)
            return
        self.storage_edit.clear()  # it was needed once and is not kept
        self.show_password_step(result.repository, result.fingerprint)

    # ---- the server's key ---------------------------------------------------------------------
    def _key_back(self) -> None:
        self.show_connect_step()

    def _key_continue(self, key) -> None:
        host, port = self._server()
        self._probing = True
        self._backup.probe_confirmed(host, self.user_edit.text(), port, self.storage_edit.text(), key)
        if not self._backup.busy:  # ignored: another task is running
            self._probing = False
            self.key_failed("Busy with something else. Try again in a moment.")

    def _key_forget(self, check: HostCheck) -> None:
        self._backup.forget_host_key(check.host, self.user_edit.text(), check.port)
        self.show_connect_step()
        self.start_probe()  # asks again, now as a first use

    @staticmethod
    def _show_status(label: QLabel, text: str, role: str = "warn") -> None:
        set_role(label, role)
        label.setText(text)
        label.setVisible(bool(text))
        dialog = label.window()
        if isinstance(dialog, _FramelessDialog):
            dialog._fit()

    # ---- step 2: password ---------------------------------------------------------------------
    def _update_new(self) -> None:
        first, second = self.new_edit.text(), self.repeat_edit.text()
        problem = fmt.password_problem(first, second)
        # only nag once the user has typed something in the repeat field, or the first is too short
        self.new_hint.setText(problem if (second or (first and len(first) < fmt.MIN_PASSWORD)) else "")
        self.new_hint.setVisible(bool(self.new_hint.text()))
        self._fit()
        self.create_button.setEnabled(not problem and not self._opening)

    def _update_existing(self) -> None:
        self.open_button.setEnabled(bool(self.existing_edit.text()) and not self._opening)

    def start_open(self) -> None:
        if self._opening:
            return
        edit = self.new_edit if self._create else self.existing_edit
        button = self.create_button if self._create else self.open_button
        if not button.isEnabled():
            return
        self._opening = True
        status = self.new_status if self._create else self.existing_status
        status.setVisible(False)
        self._set_busy(True)
        self._backup.open_repository(edit.text(), create=self._create)
        if self._opening and not self._backup.busy:  # ignored, for instance while a backup is running
            self._opening = False
            self._set_busy(False)
            self._show_status(status, "Not possible while a backup is running. Try again afterwards.")

    # ---- manager's finished tasks ---------------------------------------------------------------
    def _on_task(self, kind: str, ok: bool, message: str) -> None:
        if kind == "open" and self._opening:
            self._opening = False
            self._set_busy(False)
            if ok:
                self.accept()
                return
            status = self.new_status if self._create else self.existing_status
            self._show_status(status, message)
            if not self._create:
                self.existing_edit.clear()
                self.existing_edit.setFocus()
        elif kind == "verify" and self._verifying:
            self._verifying = False
            self.verify_button.setEnabled(True)
            self.verify_button.setText("Verify backup")
            self._show_status(self.verify_status, message, "ok" if ok else "warn")

    # ---- connected mode -------------------------------------------------------------------------
    def start_verify(self) -> None:
        if self._verifying:
            return
        self._verifying = True
        self.verify_button.setEnabled(False)
        self.verify_button.setText("Checking…")
        self._show_status(self.verify_status, "", "dim")
        self._backup.verify()
        if self._verifying and not self._backup.busy:  # ignored: a backup is running
            self._verifying = False
            self.verify_button.setEnabled(True)
            self.verify_button.setText("Verify backup")
            self._show_status(self.verify_status, "Not possible while a backup is running. Try again afterwards.")

    def ask_disconnect(self) -> None:
        self.actions.setVisible(False)
        self.confirm.setVisible(True)
        self._fit()

    def cancel_disconnect(self) -> None:
        self.confirm.setVisible(False)
        self.actions.setVisible(True)
        self._fit()

    def confirm_disconnect(self) -> None:
        cfg = self._backup.config
        host, user = cfg.host, cfg.user  # kept in the fields so connecting again is quick
        self._backup.disconnect()
        self.host_edit.setText(host)
        self.user_edit.setText(user)
        self.confirm.setVisible(False)
        self.actions.setVisible(True)
        self.show_connect_step()


# ---------------------------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------------------------
class RestoreDialog(_FramelessDialog):
    PAGE_FORM, PAGE_RUNNING, PAGE_DONE = 0, 1, 2

    def __init__(self, backup: BackupManager, run: Run, parent: QWidget | None = None):
        super().__init__(f"Restore from {fmt.format_when(run.time, capital=False)}", theme.RESTORE_DIALOG_W, parent)
        self._backup = backup
        self._run = run
        self._started = False
        self._finished = False
        self._target_edited = False
        self._result: RunResult | None = None
        self._build_form()
        self._build_running()
        self._build_done()
        backup.runFinished.connect(self._on_finished)
        backup.progressChanged.connect(self._on_progress)
        backup.runStateChanged.connect(self._on_manager_state)
        backup.busyChanged.connect(self._on_manager_state)
        self._on_selection()
        self._set_page(self.form_page)

    # ---- pages -----------------------------------------------------------------------------
    def _build_form(self) -> None:
        page, box = self._page()
        self.form_page = page
        box.addWidget(role_label("Folders in this backup", "section"))
        self.snapshot_list = QListWidget()
        self.snapshot_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.snapshot_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        row_h = 52
        for snap in self._run.snapshots:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, snap)
            item.setSizeHint(QSize(0, row_h))
            self.snapshot_list.addItem(item)
            self.snapshot_list.setItemWidget(item, self._snapshot_row(snap))
        self.snapshot_list.setFixedHeight(min(theme.LIST_MAX_H, row_h * len(self._run.snapshots) + 2))
        self.snapshot_list.setCurrentRow(0)
        self.snapshot_list.currentRowChanged.connect(lambda _r: self._on_selection())
        box.addWidget(self.snapshot_list)
        box.addSpacing(8)
        box.addWidget(role_label("Restore to", "section"))
        row = QHBoxLayout()
        row.setSpacing(10)
        self.target_field = PathField()
        self.choose_button = self._button("Choose…")
        self.choose_button.clicked.connect(self.choose_target)
        row.addWidget(self.target_field, 1)
        row.addWidget(self.choose_button)
        box.addLayout(row)
        self.target_problem = role_label("", "warn")
        self.target_problem.setWordWrap(True)
        box.addWidget(self.target_problem)
        note = role_label("Restored photos go into a new or empty folder. Your own photo folders are never "
                          "written to.", "note")
        note.setWordWrap(True)
        box.addWidget(note)
        self.busy_note = role_label("", "warn")
        self.busy_note.setWordWrap(True)
        box.addWidget(self.busy_note)
        box.addSpacing(14)
        self.cancel_form_button = self._button("Cancel")
        self.cancel_form_button.clicked.connect(self.reject)
        self.restore_button = self._button("Restore", primary=True)
        self.restore_button.clicked.connect(self.start_restore)
        box.addLayout(_footer(right=(self.cancel_form_button, self.restore_button)))

    def _snapshot_row(self, snap: Snapshot) -> QWidget:
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = ElidedLabel(snap.path.name or str(snap.path))
        name.setFixedHeight(18)
        path = ElidedLabel(str(snap.path))
        path.setProperty("role", "note")
        path.setFixedHeight(16)
        texts.addStretch(1)
        texts.addWidget(name)
        texts.addWidget(path)
        texts.addStretch(1)
        detail = role_label(f"{fmt.format_count(snap.files)} files · {fmt.human_size(snap.size)}", "dim")
        layout.addLayout(texts, 1)
        layout.addWidget(detail)
        return row

    def _build_running(self) -> None:
        page, box = self._page()
        self.running_page = page
        box.setSpacing(10)
        self.running_title = role_label("Restoring…", "headline")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_label = QLabel("")
        self.progress_detail = role_label("", "dim")
        self.stop_button = self._button("Cancel")
        self.stop_button.clicked.connect(self.cancel_restore)
        box.addWidget(self.running_title)
        box.addSpacing(8)
        box.addWidget(self.progress_bar)
        box.addWidget(self.progress_label)
        box.addWidget(self.progress_detail)
        box.addSpacing(30)
        box.addLayout(_footer(right=(self.stop_button,)))

    def _build_done(self) -> None:
        page, box = self._page()
        self.done_page = page
        box.setSpacing(10)
        self.done_label = role_label("", "headline")
        self.done_label.setWordWrap(True)
        self.done_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reveal_button = self._button(REVEAL_TEXT)
        self.reveal_button.clicked.connect(self.reveal)
        self.back_button = self._button("Back")
        self.back_button.clicked.connect(self.show_form)
        self.done_button = self._button("Close", primary=True)
        self.done_button.clicked.connect(self.accept)
        box.addWidget(self.done_label)
        box.addSpacing(24)
        box.addLayout(_footer(self.reveal_button, self.back_button, right=(self.done_button,)))

    # ---- form -----------------------------------------------------------------------------------
    def selected_snapshot(self) -> Snapshot | None:
        item = self.snapshot_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def target(self) -> Path:
        return Path(self.target_field.path())

    def set_target(self, path: Path | str) -> None:
        self._target_edited = True
        self._apply_target(path)

    def _apply_target(self, path: Path | str) -> None:
        self.target_field.setPath(path)
        self._update_restore_button()

    def _on_selection(self) -> None:
        snap = self.selected_snapshot()
        if snap is not None and not self._target_edited:
            self._apply_target(fmt.default_restore_target(snap.path.name, snap.time))
        else:
            self._update_restore_button()

    def choose_target(self) -> None:
        start = self.target()
        while not start.exists() and start != start.parent:
            start = start.parent
        chosen = QFileDialog.getExistingDirectory(self, "Restore into", str(start))
        if chosen:
            self.set_target(Path(chosen))

    def _on_manager_state(self, *_args) -> None:
        self._update_restore_button()

    def _update_restore_button(self) -> None:
        b = self._backup
        problem = fmt.target_problem(self.target_field.path())
        self.target_problem.setText(problem)
        self.target_problem.setVisible(bool(problem))
        busy = b.state != "idle" or b.busy
        self.busy_note.setText("Wait for the running task to finish first." if busy and not self._started else "")
        self.busy_note.setVisible(bool(self.busy_note.text()))
        self._fit()
        self.restore_button.setEnabled(bool(not problem and not busy and self.selected_snapshot() is not None))

    def show_form(self) -> None:
        self._started = self._finished = False
        self._update_restore_button()
        self._set_page(self.form_page)

    # ---- running --------------------------------------------------------------------------------
    def is_running(self) -> bool:
        return self._started and not self._finished

    def start_restore(self) -> None:
        snap = self.selected_snapshot()
        if snap is None or not self.restore_button.isEnabled():
            return
        self._started, self._finished, self._result = True, False, None
        self.running_title.setText("Restoring…")
        self.progress_bar.setValue(0)
        self.progress_label.setText(fmt.progress_title(None, "restore"))
        self.progress_detail.setText("")
        self.stop_button.setEnabled(True)
        self.stop_button.setText("Cancel")
        self._set_page(self.running_page)
        self._backup.restore(snap, self.target())
        if self.is_running() and self._backup.state == "idle":  # the manager ignored it
            self._started = False
            self.show_form()
            self.busy_note.setText("Wait for the running task to finish first.")
            self.busy_note.setVisible(True)

    def cancel_restore(self) -> None:
        if self.is_running():
            self._backup.cancel()
            self.stop_button.setEnabled(False)
            self.stop_button.setText("Cancelling…")
            self.running_title.setText("Cancelling…")

    def _on_progress(self, progress: RunProgress) -> None:
        if not self.is_running():
            return
        self.progress_bar.setValue(fmt.progress_percent(progress))
        self.progress_label.setText(fmt.progress_title(progress, "restore"))
        self.progress_detail.setText(fmt.progress_detail(progress, "restore"))

    def _on_finished(self, result: RunResult) -> None:
        if result.kind != "restore" or not self.is_running():
            return
        self._finished = True
        self._result = result
        if result.ok:
            set_role(self.done_label, "headline")
            self.done_label.setText(fmt.restored_text(result, self.target()))
        else:
            set_role(self.done_label, "headline" if result.cancelled else "headlinewarn")
            self.done_label.setText(result.message)
        self.reveal_button.setVisible(result.ok)
        self.reveal_button.setEnabled(self.target().exists())
        self.back_button.setVisible(not result.ok)
        self._set_page(self.done_page)

    def result(self) -> RunResult | None:
        return self._result

    def reveal(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.target())))

    # ---- closing --------------------------------------------------------------------------------
    def done(self, result: int) -> None:
        """Closing during a restore cancels it; the manager finishes the stop on its own."""
        if self.is_running():
            self._backup.cancel()
        for signal, slot in ((self._backup.runFinished, self._on_finished),
                             (self._backup.progressChanged, self._on_progress)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        super().done(result)
