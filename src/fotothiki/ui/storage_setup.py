"""The dialogs of storage sync that need the owner's input: set it up (two steps), log in again, and the
window that shows what joining a library found before anything is copied.

All of them talk to ``StorageSync`` only: every call returns at once and is answered by a signal. The secrets
(secret key, passwords) live in masked line edits alone: they are never logged, never put in a tooltip, a
title or an object name, and the ``Draft`` that carries them is built only at the moment a manager method is
called. The line edits are cleared when a dialog closes.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..backup import human_size
from ..core import storage_config as sc
from ..core.sshsetup import NEW, HostCheck
from ..core import storage_status as status_codes
from ..storagesync import P_LOGIN, COMPARING, Draft, Found, JoinSummary, StorageSync, TestResult
from .backup_dialogs import HostKeyPages, KeyTexts, _field_label, _footer, _FramelessDialog, _password_edit
from .backup_widgets import role_label, set_role
from .export_dialog import PathField
from .sync_dialogs import _sync_sheet, pick_folder
from .widgets import CheckBox, SegmentedControl

BUSY = "Busy, try again in a moment"
S3, SFTP, WEBDAV = 0, 1, 2  # the segments of the kind of storage
KINDS = (sc.KIND_S3, sc.KIND_SFTP, sc.KIND_WEBDAV)
MARKS = {"ok": ("✓", "ok", ""), "warn": ("!", "warn", "warn"), "info": ("–", "dim", "dim"), "bad": ("✕", "bad", "bad")}
HTTP_WARNING = "The address starts with http://, so the login travels unprotected"
# S3 signs each request and never sends the secret key, so there it is the photos that are exposed.
S3_HTTP_WARNING = "The address starts with http://, so your photos travel unprotected"
HTTP_DETAIL = "Use https:// if the server offers it."
HTTP_ACCEPT = "Send the login over http:// anyway (only on a network you trust)"

_KEY_TEXTS = KeyTexts(
    confirm_title="Is this the right server?",
    key_label="The server's key",
    intro="This computer has not connected to <b>{host}</b> before. Check that the key below is your server's, "
          "so the password goes to the right place.",
    how="Compare it with the key your storage provider shows for this server, or, on the server, run:",
    command="ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub",
    sent="Nothing has been sent to the server yet.",
    changed_intro="The key of <b>{host}</b> has changed. Either the server was reinstalled, or something else "
                  "is answering at this address.",
    stop="Nothing was sent. If you did not reinstall the server, stop here.",
)


def _storage_sheet() -> str:
    t = theme
    box = f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"
    extra = [
        ('QLabel[role="bad"]', f"color: {t.STATUS_BAD};"),
        ("QFrame#results", box),
        ("QFrame#foundBox", box),
        ("QFrame#keepsBox", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QFrame#joinRows", f"background: transparent; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
        ('QLabel[role="strong"]', "font-weight: bold;"),
    ]
    return _sync_sheet() + "\n" + "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in extra)


def _files(n: int) -> str:
    return f"{n:,} file" if n == 1 else f"{n:,} files"


def _size(n: int) -> str:
    return human_size(n).replace(".0 ", " ")


def _tilde(path: Path) -> str:
    text = str(path)
    home = str(Path.home())
    if text == home:
        return "~"
    return "~" + text[len(home):] if text.startswith(home + "/") else text


def _names(names: tuple[str, ...]) -> str:
    """"Laptop", "Laptop and Phone", "Laptop, Phone and Tablet"."""
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _plain_http(url: str) -> bool:
    return url.strip().lower().startswith("http://")


def _wrapped(text: str = "", role: str = "") -> QLabel:
    label = role_label(text, role)
    label.setWordWrap(True)
    return label


class _Results(QFrame):
    """The lines of a test: a mark, the sentence and, greyer below it, the detail."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("results")
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(14, 10, 14, 10)
        self._box.setSpacing(5)
        self.texts: list[str] = []
        self.levels: list[str] = []
        self.setVisible(False)

    def set_lines(self, lines) -> None:
        while self._box.count():
            item = self._box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.texts, self.levels = [], []
        for line in lines:
            mark, mark_role, text_role = MARKS.get(line.level, MARKS["info"])
            row = QHBoxLayout()
            row.setSpacing(8)
            mark_label = role_label(mark, mark_role)
            mark_label.setFixedWidth(14)
            column = QVBoxLayout()
            column.setSpacing(1)
            column.addWidget(_wrapped(line.text, text_role))
            if line.detail:
                column.addWidget(_wrapped(line.detail, "dim"))
            row.addWidget(mark_label, 0, Qt.AlignmentFlag.AlignTop)
            row.addLayout(column, 1)
            self._box.addLayout(row)
            self.texts.append(line.text)
            self.levels.append(line.level)
        self.setVisible(bool(self.texts))


class _StorageDialog(HostKeyPages, _FramelessDialog):
    """What the three dialogs share: the look, the "Is this the right server?" pages and the signals' clean-up."""

    def __init__(self, title: str, width: int, storage: StorageSync, parent: QWidget | None = None):
        super().__init__(title, width, parent)
        self._storage = storage
        self.setStyleSheet(_storage_sheet())
        self._connections: list[tuple[object, object]] = []
        self._key_return: QWidget | None = None
        self._key_return_title = ""

    def _connect(self, signal, slot) -> None:
        signal.connect(slot)
        self._connections.append((signal, slot))

    def _build_server_question(self) -> None:
        """The two pages of the host key. "Close" of the changed page goes back to the form."""
        self._build_key_pages(_KEY_TEXTS)
        self.changed_close.clicked.disconnect()
        self.changed_close.setText("Back")
        self.changed_close.clicked.connect(self._key_back)

    def _ask_server(self, check: HostCheck) -> None:
        """The server's identity needs the owner's eyes; nothing was sent to it."""
        if not self.showing_key_page():
            self._key_return = self.current_page()
            self._key_return_title = self.title_label.text()
        if check.state == NEW and check.found is not None:
            self.show_key_confirm(check)
        else:
            self.show_key_changed(check)

    def _leave_key_page(self) -> None:
        self._key_waiting = False
        self.key_back.setEnabled(True)
        self.key_continue.setEnabled(True)
        self.key_continue.setText("It matches, continue")
        if self._key_return is not None:
            self.title_label.setText(self._key_return_title)
            self._set_page(self._key_return)

    def _key_back(self) -> None:
        self._leave_key_page()
        self._after_key_back()

    def _after_key_back(self) -> None:
        pass

    def _key_continue(self, key) -> None:
        check = self._key_check
        self._storage.trust_host(check)
        self._leave_key_page()
        self._retry_after_trust()

    def _key_forget(self, check: HostCheck) -> None:
        self._storage.forget_host(check)
        self._leave_key_page()
        self._retry_after_trust()  # asks again, now as a server seen for the first time

    def _retry_after_trust(self) -> None:
        raise NotImplementedError

    def done(self, result: int) -> None:
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._connections.clear()
        super().done(result)

    @staticmethod
    def _plain_button(text: str, primary: bool = False) -> QPushButton:
        button = _FramelessDialog._button(text, primary)
        button.setAutoDefault(False)
        button.setDefault(False)
        return button


# ---------------------------------------------------------------------------------------------
# Set up: step 1 (the storage) and step 2 (this computer)
# ---------------------------------------------------------------------------------------------
class SetupDialog(_StorageDialog):
    """"Set up storage sync": which storage and how to log in (tested), then the name of this computer and its
    library folder. "Turn on" ends with ``setupFinished``."""

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("Set up storage sync", theme.SYNC_REMOTE_W, storage, parent)
        self.title_label.setText("Storage sync · 1 of 2 · The storage")
        self._testing = False
        self._passed = ""  # the signature of the values a test passed for
        self._test_sig = ""
        self._looking = False
        self._look_again = False
        self._turning = False
        self._pending = ""  # "test" or "turn_on": what a host key question belongs to
        self._library: Path | None = None
        self._found: Found | None = None
        self._main_text = ""
        self._key_origin = ""
        self._build_step1()
        self._build_step2()
        self._build_server_question()
        self._connect(storage.testFinished, self._on_test)
        self._connect(storage.hostKeyQuestion, self._on_host_question)
        self._connect(storage.foundReady, self._on_found)
        self._connect(storage.setupFinished, self._on_setup_finished)
        self._show_step1()

    # ---- step 1 -------------------------------------------------------------------------------
    def _edit(self, placeholder: str = "", text: str = "") -> QLineEdit:
        edit = QLineEdit(text)
        edit.setPlaceholderText(placeholder)
        edit.textChanged.connect(self._edited)
        edit.returnPressed.connect(self.start_test)
        return edit

    def _secret(self) -> QLineEdit:
        edit = _password_edit()
        edit.textChanged.connect(self._edited)
        edit.returnPressed.connect(self.start_test)
        return edit

    @staticmethod
    def _two(left: QWidget, right: QWidget, ratio: tuple[int, int] = (1, 1)) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        for column, stretch in ((left, ratio[0]), (right, ratio[1])):
            row.addWidget(column, stretch)
        return row

    @staticmethod
    def _labelled(label: str, widget: QWidget) -> QWidget:
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(_field_label(label))
        box.addWidget(widget)
        return holder

    def _build_step1(self) -> None:
        page, box = self._page()
        self.step1_page = page
        self.kind_control = SegmentedControl(["S3", "SFTP", "WebDAV"], S3)
        self.kind_control.currentChanged.connect(self._kind_changed)
        # S3
        self.s3_group = QWidget()
        s3 = QVBoxLayout(self.s3_group)
        s3.setContentsMargins(0, 0, 0, 0)
        s3.setSpacing(4)
        self.s3_endpoint = self._edit("https://s3.example.com")
        self.s3_bucket = self._edit()
        self.s3_prefix = self._edit()
        self.s3_access = self._edit()
        self.s3_secret = self._secret()
        self.s3_region = self._edit(text="us-east-1")
        self.s3_style = SegmentedControl(["Bucket in the path", "Bucket in the host name"], 0)
        self.s3_style.currentChanged.connect(self._edited)
        self.s3_http = _wrapped(f"{S3_HTTP_WARNING}. {HTTP_DETAIL}", "warn")
        self.s3_http.setVisible(False)
        self.more_button = self._plain_button("▸ More: region, address style")
        self.more_button.setObjectName("link")
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.clicked.connect(self._toggle_more)
        self.more_group = QWidget()
        more = QVBoxLayout(self.more_group)
        more.setContentsMargins(0, 0, 0, 0)
        more.setSpacing(4)
        more.addWidget(_field_label("Region"))
        more.addWidget(self.s3_region)
        more.addWidget(_field_label("Address style"))
        more.addWidget(self.s3_style)
        self.more_group.setVisible(False)
        s3.addWidget(_field_label("Server address"))
        s3.addWidget(self.s3_endpoint)
        s3.addWidget(self.s3_http)
        s3.addLayout(self._two(self._labelled("Bucket", self.s3_bucket),
                               self._labelled("Folder in the bucket (optional)", self.s3_prefix)))
        s3.addWidget(_field_label("Access key"))
        s3.addWidget(self.s3_access)
        s3.addWidget(_field_label("Secret key"))
        s3.addWidget(self.s3_secret)
        s3.addSpacing(8)
        s3.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignLeft)
        s3.addWidget(self.more_group)
        # SFTP
        self.sftp_group = QWidget()
        sftp = QVBoxLayout(self.sftp_group)
        sftp.setContentsMargins(0, 0, 0, 0)
        sftp.setSpacing(4)
        self.sftp_host = self._edit("files.example.com")
        self.sftp_port = QSpinBox()
        self.sftp_port.setRange(1, 65535)
        self.sftp_port.setValue(22)
        self.sftp_port.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.sftp_port.setFixedHeight(theme.CONTROL_H)
        self.sftp_port.valueChanged.connect(self._edited)
        self.sftp_user = self._edit()
        self.sftp_folder = self._edit("photos/library")
        self.sftp_password = self._secret()
        sftp.addLayout(self._two(self._labelled("Server", self.sftp_host), self._labelled("Port", self.sftp_port), (3, 1)))
        sftp.addLayout(self._two(self._labelled("User", self.sftp_user),
                                 self._labelled("Folder on the server", self.sftp_folder)))
        sftp.addWidget(_field_label("Its password, once, to install this app's key (not kept)"))
        sftp.addWidget(self.sftp_password)
        # WebDAV
        self.dav_group = QWidget()
        dav = QVBoxLayout(self.dav_group)
        dav.setContentsMargins(0, 0, 0, 0)
        dav.setSpacing(4)
        self.dav_url = self._edit("https://cloud.example.com/dav/files/alex/Photos")
        self.dav_user = self._edit()
        self.dav_password = self._secret()
        self.dav_http = _wrapped(f"{HTTP_WARNING}. {HTTP_DETAIL}", "warn")
        self.dav_http.setVisible(False)
        # #32: an http:// address is tested and saved only once the owner has ticked this, under the warning.
        self.dav_accept = CheckBox(HTTP_ACCEPT)
        self.dav_accept.setVisible(False)
        self.dav_accept.toggled.connect(self._edited)
        dav.addWidget(_field_label("Address of the folder"))
        dav.addWidget(self.dav_url)
        dav.addWidget(self.dav_http)
        dav.addWidget(self.dav_accept)
        dav.addLayout(self._two(self._labelled("User", self.dav_user), self._labelled("Password", self.dav_password)))
        self._groups = (self.s3_group, self.sftp_group, self.dav_group)
        self.results = _Results()
        self.status1 = _wrapped("", "warn")
        self.status1.setVisible(False)
        self.test_button = self._plain_button("Test connection")
        self.test_button.clicked.connect(lambda: self.start_test())
        self.cancel_button = self._plain_button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.next_button = self._plain_button("Next", primary=True)
        self.next_button.clicked.connect(self.go_next)
        box.addWidget(self.kind_control)
        for group in self._groups:
            box.addWidget(group)
        box.addSpacing(10)
        box.addWidget(self.results)
        self.make_button = self._plain_button("")
        self.make_button.setVisible(False)
        self.make_button.clicked.connect(self.make_folder)
        make_row = QHBoxLayout()
        make_row.addWidget(self.make_button)
        make_row.addStretch(1)
        box.addLayout(make_row)
        box.addWidget(self.status1)
        box.addSpacing(14)
        footer = _footer(self.test_button, right=(self.cancel_button, self.next_button))
        box.addLayout(footer)
        self._kind_changed()

    def _kind_changed(self, _index: int = 0) -> None:
        for number, group in enumerate(self._groups):
            group.setVisible(number == self.kind_control.currentIndex())
        self._edited()
        self._fit()

    def _toggle_more(self) -> None:
        show = not self.more_group.isVisible()
        self.more_group.setVisible(show)
        self.more_button.setText("▾ More: region, address style" if show else "▸ More: region, address style")
        self._fit()

    def kind(self) -> str:
        return KINDS[self.kind_control.currentIndex()]

    def _draft(self) -> Draft:
        """The values now in the fields. Built when a manager method is called and not kept."""
        kind = self.kind()
        if kind == sc.KIND_S3:
            return Draft(
                kind=kind, endpoint=self.s3_endpoint.text().strip(), bucket=self.s3_bucket.text().strip(),
                prefix=self.s3_prefix.text().strip().strip("/"), region=self.s3_region.text().strip() or "us-east-1",
                path_style=self.s3_style.currentIndex() == 0, access_key=self.s3_access.text().strip(),
                secret_key=self.s3_secret.text(),
            )  # fmt: skip
        if kind == sc.KIND_SFTP:
            return Draft(
                kind=kind, host=self.sftp_host.text().strip(), port=self.sftp_port.value(),
                user=self.sftp_user.text().strip(), folder=self.sftp_folder.text().strip(),
                password=self.sftp_password.text(),
            )  # fmt: skip
        url = self.dav_url.text().strip()
        return Draft(
            kind=kind, url=url, dav_user=self.dav_user.text().strip(), dav_password=self.dav_password.text(),
            accept_http=_plain_http(url) and self.dav_accept.isChecked(),
        )  # fmt: skip

    def _signature(self) -> str:
        """A digest of exactly the values a test would use; it stands in for them, so no secret is kept twice."""
        d = self._draft()
        values = (d.kind, d.endpoint, d.bucket, d.prefix, d.region, str(d.path_style), d.access_key, d.secret_key,
                  d.host, str(d.port), d.user, d.folder, d.password, d.url, d.dav_user, d.dav_password,
                  str(d.accept_http))
        return hashlib.sha256("\x1f".join(values).encode()).hexdigest()

    def _complete(self) -> bool:
        d = self._draft()
        if d.kind == sc.KIND_S3:
            return bool(d.endpoint and d.bucket and d.access_key and d.secret_key)
        if d.kind == sc.KIND_SFTP:
            return bool(d.host and d.user and d.folder)
        return bool(d.url and d.dav_user) and (d.accept_http or not _plain_http(d.url))

    def _edited(self, *_args) -> None:
        """A field changed: the test no longer says anything about what is typed."""
        if not hasattr(self, "test_button"):
            return
        self._passed = ""
        self.results.set_lines(())
        self.make_button.setVisible(False)
        self.status1.setVisible(False)
        for note, edit in ((self.s3_http, self.s3_endpoint), (self.dav_http, self.dav_url)):
            note.setVisible(_plain_http(edit.text()))
        self.dav_accept.setVisible(_plain_http(self.dav_url.text()))
        self._update_step1()
        self._fit()

    def _update_step1(self) -> None:
        self.test_button.setText("Testing…" if self._testing else "Test connection")
        self.test_button.setEnabled(self._complete() and not self._testing)
        self.next_button.setEnabled(bool(self._passed) and self._passed == self._signature() and not self._testing)

    def _show_step1(self) -> None:
        self.title_label.setText("Storage sync · 1 of 2 · The storage")
        self._set_page(self.step1_page)

    def start_test(self, make: bool = False) -> None:
        if self._testing or self._turning or not self.test_button.isEnabled() or self.current_page() is not self.step1_page:
            return
        self._testing = True
        self._pending = "test"
        self._test_sig = self._signature()
        self.status1.setVisible(False)
        self.results.set_lines(())
        self.make_button.setVisible(False)
        self._update_step1()
        self._fit()
        draft = self._draft()
        if not (self._storage.make_library_folder(draft) if make else self._storage.test_connection(draft)):
            self._testing = False
            self._pending = ""
            self._update_step1()
            self._say(self.status1, BUSY)

    def make_folder(self) -> None:
        """The owner asked to make the library's folder on the server; the storage then tests again."""
        if self.make_button.isVisible():
            self.start_test(make=True)

    def _say(self, label: QLabel, text: str) -> None:
        label.setText(text)
        label.setVisible(bool(text))
        self._fit()

    def _on_test(self, result: TestResult) -> None:
        if not self._testing:
            return
        self._testing = False
        self._pending = ""
        if self._test_sig != self._signature():  # the fields changed while it ran: it says nothing about them
            self._update_step1()
            return
        self.results.set_lines(result.lines)
        offer = result.missing_folder
        if offer:
            name = offer.rstrip("/").rsplit("/", 1)[-1] or offer
            self.make_button.setText(f"Make the folder \u201c{name}\u201d on the server")
        self.make_button.setVisible(bool(offer))
        for note in (self.s3_http, self.dav_http):
            note.setVisible(False)  # the test's own line says it
        self._passed = self._test_sig if result.ok else ""
        self._update_step1()
        self._fit()

    def _on_host_question(self, check: HostCheck) -> None:
        if not self._pending:  # not ours
            return
        origin = self._pending
        if origin == "test":
            self._testing = False
            self._update_step1()
        elif origin == "turn_on":
            self._turning = False
            self._set_turning(False)
        self._key_origin = origin
        self._ask_server(check)

    def _after_key_back(self) -> None:
        self._pending = ""

    def _retry_after_trust(self) -> None:
        if self._key_origin == "turn_on":
            self.start_turn_on()
        else:
            self.start_test()

    def go_next(self) -> None:
        if not self.next_button.isEnabled():
            return
        self._show_step2()

    # ---- step 2 -------------------------------------------------------------------------------
    def _build_step2(self) -> None:
        page, box = self._page()
        self.step2_page = page
        self.name_edit = QLineEdit(self._storage.suggested_name())
        self.name_edit.textChanged.connect(self._update_main)
        self.name_edit.returnPressed.connect(self.start_turn_on)
        self.library_field = PathField()
        self.choose_button = self._plain_button("Choose…")
        self.choose_button.clicked.connect(self.choose_library)
        suggested = self._storage.suggested_library()
        if suggested is not None:
            self._library = Path(suggested)
            self.library_field.setPath(_tilde(self._library))
        self.library_stats = role_label("", "dim")
        self.library_stats.setVisible(False)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.library_field, 1)
        row.addWidget(self.choose_button)
        sub = _wrapped("Everything in this folder syncs: photos, their edits, tags and faces, videos and other files.",
                       "note")
        keeps = QFrame()
        keeps.setObjectName("keepsBox")
        keeps_row = QVBoxLayout(keeps)
        keeps_row.setContentsMargins(14, 8, 14, 8)
        keeps_row.setSpacing(1)
        keeps_row.addWidget(role_label("Everything", "strong"))
        keeps_row.addWidget(role_label("every photo in full, as now", "dim"))
        self.keeps_text = "Everything"
        # what the storage holds
        self.found_box = QFrame()
        self.found_box.setObjectName("foundBox")
        found = QVBoxLayout(self.found_box)
        found.setContentsMargins(14, 12, 14, 12)
        found.setSpacing(4)
        self.found_title = _wrapped("")
        self.found_title.setTextFormat(Qt.TextFormat.PlainText)
        self.found_text = _wrapped("", "dim")
        self.found_note = _wrapped("", "strong")
        found.addWidget(self.found_title)
        found.addWidget(self.found_text)
        found.addWidget(self.found_note)
        self.status2 = _wrapped("", "warn")
        self.status2.setVisible(False)
        self.back_button = self._plain_button("Back")
        self.back_button.clicked.connect(self._show_step1)
        self.retry_button = self._plain_button("Try again")
        self.retry_button.clicked.connect(self._look)
        self.main_button = self._plain_button("", primary=True)
        self.main_button.clicked.connect(self.start_turn_on)
        box.addWidget(_field_label("Name of this computer, as the other devices will see it"))
        box.addWidget(self.name_edit)
        box.addWidget(_field_label("Library folder"))
        box.addLayout(row)
        box.addWidget(self.library_stats)
        box.addWidget(sub)
        box.addWidget(_field_label("This computer keeps"))
        box.addWidget(keeps)
        box.addSpacing(14)
        box.addWidget(self.found_box)
        box.addWidget(self.status2)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.back_button, self.retry_button, self.main_button)))
        self._show_found(None)

    def _show_step2(self) -> None:
        self.title_label.setText("Storage sync · 2 of 2 · This computer")
        self.status2.setVisible(False)
        self._set_page(self.step2_page)
        self._look()

    def library(self) -> Path | None:
        return self._library

    def choose_library(self) -> None:
        start = str(self._library) if self._library is not None else str(Path.home())
        chosen = pick_folder(self, "Choose the library folder", start)
        if not chosen:
            return
        self._library = Path(chosen)
        self.library_field.setPath(_tilde(self._library))
        self._look()

    def _look(self) -> None:
        """Ask what the storage holds, with this library folder; the answer is ``foundReady``."""
        self._found = None
        self.status2.setVisible(False)
        if self._library is None:
            self._show_found(None, "Choose the folder that holds your photos.")
            return
        self._show_found(None, "Looking at the storage…")
        if self._looking:
            self._look_again = True
            return
        self._looking = True
        if not self._storage.look_at_storage(self._draft(), self._library):
            self._looking = False
            self._show_found(Found(error=BUSY))

    def _on_found(self, found: Found) -> None:
        if not self._looking:
            return
        self._looking = False
        if self._look_again:
            self._look_again = False
            self._look()
            return
        self._found = found
        self._show_found(found)

    def _show_found(self, found: Found | None, waiting: str = "") -> None:
        """The box at the bottom of step 2 and the buttons that go with it."""
        title = text = note = ""
        title_role = ""
        self._main_text = ""
        self.retry_button.setVisible(False)
        stats = ""
        if found is None:
            title, title_role = waiting, "dim"
        elif found.error:
            title, title_role = found.error, "warn"
            self.retry_button.setVisible(True)
        else:
            stats = f"{_files(found.files)} · {_size(found.size)}"
            if found.kind == status_codes.STORAGE_EMPTY:
                title = "The storage is empty."
                text = (f"The whole library will be uploaded: {stats}. You can keep working, quit and shut down "
                        "meanwhile. Nothing on this computer is changed.")
                self._main_text = "Turn on and start the upload"
            elif found.kind == status_codes.STORAGE_LIBRARY:
                title = "The storage already holds a library"
                if found.devices:
                    title += f" · from {_names(found.devices)}"
                text = ("This computer's photos will be compared with it. That reads every file here once and takes "
                        "a while. You see the result before anything is copied.")
                note = "Joining never deletes or replaces anything on this computer."
                self._main_text = "Turn on and compare"
            else:
                title, title_role = "That folder on the storage is not empty and is not a Fotothiki library.", "warn"
                text = "Choose an empty folder, so that the sync never touches files that are not its own."
        set_role(self.found_title, title_role or "strong")
        self.found_title.setText(title)
        self.found_text.setText(text)
        self.found_text.setVisible(bool(text))
        self.found_note.setText(note)
        self.found_note.setVisible(bool(note))
        self.library_stats.setText(stats)
        self.library_stats.setVisible(bool(stats))
        self._update_main()
        self._fit()

    def _update_main(self, *_args) -> None:
        if not hasattr(self, "main_button"):
            return
        self.main_button.setVisible(bool(self._main_text))
        self.main_button.setText("Turning on…" if self._turning else self._main_text)
        self.main_button.setEnabled(bool(self._main_text) and bool(self.name_edit.text().strip()) and not self._turning)

    def _set_turning(self, busy: bool) -> None:
        self._turning = busy
        for widget in (self.name_edit, self.choose_button, self.back_button, self.retry_button):
            widget.setEnabled(not busy)
        self._update_main()

    def start_turn_on(self) -> None:
        if self._turning or not self.main_button.isEnabled() or self._library is None:
            return
        self.status2.setVisible(False)
        self._set_turning(True)
        self._pending = "turn_on"
        if not self._storage.turn_on(self._draft(), self.name_edit.text().strip(), self._library):
            self._pending = ""
            self._set_turning(False)
            self._say(self.status2, BUSY)

    def _on_setup_finished(self, ok: bool, message: str) -> None:
        if self._pending != "turn_on":
            return
        self._pending = ""
        if ok:
            self.accept()
            return
        self._set_turning(False)
        if self.showing_key_page():  # the answer is the server question, not a failure
            return
        self._say(self.status2, message)


# ---------------------------------------------------------------------------------------------
# Log in again / change the login
# ---------------------------------------------------------------------------------------------
class LoginDialog(_StorageDialog):
    """Only the login of the storage that is set up: the address stays as it is."""

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        again = storage.status().problem == P_LOGIN
        super().__init__("Log in again" if again else "Change the login", theme.SYNC_REMOTE_W, storage, parent)
        self._kind = storage.config.kind
        self._working = False
        page, box = self._page()
        self.form_page = page
        info = storage.storage()
        where = info.display if info is not None else ""
        intro = "The storage did not accept the login. Enter it again." if again else "Enter the new login."
        self.intro = _wrapped(intro)
        self.where = _wrapped(where, "dim")
        self.where.setVisible(bool(where))
        self.access_edit = self.secret_edit = self.password_edit = None
        box.addWidget(self.intro)
        box.addWidget(self.where)
        if self._kind == sc.KIND_S3:
            self.access_edit = QLineEdit()
            self.secret_edit = _password_edit()
            box.addWidget(_field_label("Access key"))
            box.addWidget(self.access_edit)
            box.addWidget(_field_label("Secret key"))
            box.addWidget(self.secret_edit)
            self._edits = [self.access_edit, self.secret_edit]
        else:
            self.password_edit = _password_edit()
            label = ("Its password, once, to install this app's key again (not kept)" if self._kind == sc.KIND_SFTP
                     else "Password")
            box.addWidget(_field_label(label))
            box.addWidget(self.password_edit)
            self._edits = [self.password_edit]
        for edit in self._edits:
            edit.textChanged.connect(self._update_button)
            edit.returnPressed.connect(self.start_login)
        self.status = _wrapped("", "warn")
        self.status.setVisible(False)
        self.cancel_button = self._plain_button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.login_button = self._plain_button("Log in", primary=True)
        self.login_button.clicked.connect(self.start_login)
        box.addSpacing(6)
        box.addWidget(self.status)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.cancel_button, self.login_button)))
        self._build_server_question()
        self._connect(storage.taskFinished, self._on_task)
        self._connect(storage.hostKeyQuestion, self._on_host_question)
        self._set_page(self.form_page)
        self._update_button()

    def _draft(self) -> Draft:
        """The address from the settings and the login typed now; built when ``change_login`` is called."""
        cfg = self._storage.config
        if self._kind == sc.KIND_S3:
            return Draft(
                kind=self._kind, endpoint=cfg.s3.endpoint, bucket=cfg.s3.bucket, prefix=cfg.s3.prefix,
                region=cfg.s3.region, path_style=cfg.s3.path_style, access_key=self.access_edit.text().strip(),
                secret_key=self.secret_edit.text(),
            )  # fmt: skip
        if self._kind == sc.KIND_SFTP:
            return Draft(
                kind=self._kind, host=cfg.sftp.host, port=cfg.sftp.port, user=cfg.sftp.user, folder=cfg.sftp.folder,
                password=self.password_edit.text(),
            )  # fmt: skip
        return Draft(kind=self._kind, url=cfg.webdav.url, dav_user=cfg.webdav.user, dav_password=self.password_edit.text(),
                     accept_http=cfg.webdav.plain_http_ok)

    def _update_button(self, *_args) -> None:
        ready = all(edit.text() for edit in self._edits)
        self.login_button.setEnabled(ready and not self._working)
        self.login_button.setText("Logging in…" if self._working else "Log in")

    def _set_working(self, working: bool) -> None:
        self._working = working
        for edit in self._edits:
            edit.setEnabled(not working)
        self._update_button()

    def start_login(self) -> None:
        if self._working or not self.login_button.isEnabled() or self.current_page() is not self.form_page:
            return
        self.status.setVisible(False)
        self._set_working(True)
        if not self._storage.change_login(self._draft()):
            self._set_working(False)
            self._say(BUSY)

    def _say(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self._fit()

    def _on_host_question(self, check: HostCheck) -> None:
        if not self._working:
            return
        self._ask_server(check)

    def _retry_after_trust(self) -> None:
        self._set_working(False)
        self.start_login()

    def _after_key_back(self) -> None:
        self._set_working(False)

    def _on_task(self, kind: str, ok: bool, message: str) -> None:
        if kind != "login" or not self._working:
            return
        if ok:
            self._set_working(False)
            self.accept()
            return
        if self.showing_key_page():  # "Confirm the server's identity first": the question is on screen
            return
        self._set_working(False)
        self._say(message)


# ---------------------------------------------------------------------------------------------
# Joining: what the comparison found
# ---------------------------------------------------------------------------------------------
class JoinDialog(_StorageDialog):
    """"Joining the library on the storage": what was found, shown once, before anything is copied. When what would
    come down does not fit on this computer's disk, "Start" is off and "Choose folders…" says so with
    ``keepRequested`` (and closes this window; the page opens "What this computer keeps" after it)."""

    keepRequested = Signal()

    def __init__(self, storage: StorageSync, parent: QWidget | None = None):
        super().__init__("Joining the library on the storage", theme.STORAGE_JOIN_W, storage, parent)
        self._page_widget, self._box = self._page()
        self._connect(storage.joinReady, self._on_ready)
        self._connect(storage.changed, self._on_changed)
        self._build()

    def _build(self) -> None:
        """(Re)build the page from ``join_summary()``."""
        box = self._box
        while box.count():
            item = box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._drop_layout(item.layout())
        summary = self._storage.join_summary()
        self.start_button = None
        self.choose_button = None
        self.too_big_label = None
        self.rows: list[tuple[str, str, str]] = []
        self.status = _wrapped("", "warn")
        self.status.setVisible(False)
        close = self._plain_button("Close" if summary is None else "Not now")
        close.clicked.connect(self.reject)
        self.close_button = close
        if summary is None:
            running = self._storage.status().state == COMPARING
            self.message = _wrapped(
                "The comparison is still running. This window shows what it found when it is done."
                if running else
                "The comparison has to run again before you can start. It runs by itself; open this window again "
                "when it has finished."
            )
            box.addWidget(self.message)
            box.addSpacing(14)
            box.addLayout(_footer(right=(close,)))
        else:
            self.message = None
            box.addWidget(self._table(summary))
            nothing = _wrapped("Nothing on this computer is deleted or replaced by joining.", "dim")
            box.addSpacing(6)
            box.addWidget(nothing)
            box.addWidget(self.status)
            self.start_button = self._plain_button("Start", primary=True)
            self.start_button.clicked.connect(self.start)
            left: tuple = ()
            if not summary.fits:
                self.too_big_label = _wrapped(
                    f"This computer has {_size(summary.free_space)} free, and the photos to download need "
                    f"{_size(summary.download_size)}. Choose which folders to keep here.", "warn")
                box.addSpacing(6)
                box.addWidget(self.too_big_label)
                self.choose_button = self._plain_button("Choose folders…")
                self.choose_button.clicked.connect(self.choose_folders)
                self.start_button.setEnabled(False)
                left = (self.choose_button,)
            box.addSpacing(14)
            box.addLayout(_footer(*left, right=(close, self.start_button)))
        self._set_page(self._page_widget)

    @staticmethod
    def _drop_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                JoinDialog._drop_layout(item.layout())

    def _table(self, s: JoinSummary) -> QFrame:
        lines = [
            ("The same here and on the storage", _files(s.same), "nothing to copy", ""),
            ("Only on this computer", f"{_files(s.upload)} · {_size(s.upload_size)}" if s.upload else _files(0),
             "will be uploaded" if s.upload else "nothing to upload", ""),
            ("Only on the storage", f"{_files(s.download)} · {_size(s.download_size)}" if s.download else _files(0),
             "will be downloaded" if s.download else "nothing to download", ""),
        ]
        if s.conflicts:
            lines.append(("Different here and on the storage", _files(s.conflicts), "you are asked, photo by photo", "warn"))
        if s.deleted_elsewhere:
            lines.append(("Here, but deleted on another device", _files(s.deleted_elsewhere),
                          "you are asked once", "warn"))
        frame = QFrame()
        frame.setObjectName("joinRows")
        grid = QGridLayout(frame)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(7)
        for number, (label, count, note, role) in enumerate(lines):
            first = role_label(label, role)
            second = role_label(count)
            second.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            third = role_label(note, "dim")
            grid.addWidget(first, number, 0)
            grid.addWidget(second, number, 1)
            grid.addWidget(third, number, 2)
            self.rows.append((label, count, note))
        grid.setColumnStretch(0, 1)
        return frame

    def _on_ready(self, _summary) -> None:
        self._build()

    def _on_changed(self) -> None:
        if self.start_button is None and self._storage.join_summary() is not None:
            self._build()

    def choose_folders(self) -> None:
        self.keepRequested.emit()
        self.reject()

    def start(self) -> None:
        if self.start_button is None or not self.start_button.isEnabled():
            return
        if self._storage.start_join():
            self.accept()
        else:
            self.status.setText(BUSY)
            self.status.setVisible(True)
            self._fit()
