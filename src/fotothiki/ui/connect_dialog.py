"""The Connect dialog: the gallery server's address and key, tested before they are kept.

Save asks the server for its status. Only when that works are the address (settings file) and the key
(keychain) saved; otherwise the dialog stays open with a plain sentence about what went wrong.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..core.galleryclient import normalize_address
from ..galleries import GalleryManager
from .export_dialog import _label, _section, _style_sheet, build_header, drag_window_by_header
from .import_dialog import _extra_style


def gallery_dialog_style() -> str:
    """The Export dialog's look, plus the fields and status colours the gallery dialogs use."""
    t = theme
    rules = [
        ('QLabel[role="ok"]', f"color: {t.STATUS_OK};"),
        ('QLabel[role="warn"]', f"color: {t.STATUS_WARN};"),
        ('QLabel[role="note"]', f"color: {t.TEXT_FAINT}; font-size: {t.FONT_SMALL_PX + 1}px;"),
        ('QLabel[role="dimsmall"]', f"color: {t.TEXT_DIM}; font-size: {t.FONT_EDIT_PX}px;"),
        ("QLineEdit#mono", "font-family: Menlo, 'DejaVu Sans Mono', monospace;"),
    ]
    extra = "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in rules)
    return _style_sheet() + "\n" + _extra_style() + "\n" + extra


class ConnectDialog(QDialog):
    def __init__(self, manager: GalleryManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._manager = manager
        self._checking = False
        self.setObjectName("connectDialog")
        self.setWindowTitle("Connect to your gallery server")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(theme.GALLERY_CONNECT_W)
        self.setStyleSheet(gallery_dialog_style())

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self._header = build_header("Connect to your gallery server", self.reject)
        layout.addWidget(self._header)

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(0)
        v.addWidget(_section("Address"))
        v.addSpacing(6)
        self.address = QLineEdit(manager.config.address)
        self.address.setPlaceholderText("https://galleries.example.com")
        self.address.setFixedHeight(theme.CONTROL_H)
        v.addWidget(self.address)
        v.addSpacing(16)
        v.addWidget(_section("Key"))
        v.addSpacing(6)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self._show_key_placeholder()
        self.key.setFixedHeight(theme.CONTROL_H)
        v.addWidget(self.key)
        v.addSpacing(8)
        note = _label("Kept on this computer only. Use the same key on every computer that shares to this server.", "note")
        note.setWordWrap(True)
        v.addWidget(note)
        layout.addWidget(body)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = QPushButton("Save")
        self.save_button.setObjectName("primary")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.status, 1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.save_button)
        layout.addWidget(footer)

        self.saved = False
        self._pending: tuple[str, str] | None = None  # the (address, key) pair being checked
        self._token: object | None = None
        manager.checkFinished.connect(self._on_checked)
        self.address.editingFinished.connect(self._show_key_placeholder)
        self.address.returnPressed.connect(self.save)
        self.key.returnPressed.connect(self.save)

    # ---- the status line -------------------------------------------------------------------------------
    def _say(self, text: str, role: str = "") -> None:
        self.status.setText(text)
        self.status.setProperty("role", role)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def status_text(self) -> str:
        return self.status.text()

    # ---- saving ----------------------------------------------------------------------------------------
    def _saved_key(self, address: str) -> str:
        from ..core import galleries as g

        return g.get_key(address)

    def _show_key_placeholder(self) -> None:
        """"Saved on this computer" only when a key is saved for the address in the field."""
        self.key.setPlaceholderText("Saved on this computer" if self._saved_key(self.address.text()) else "Paste the key")

    def _lock_fields(self, locked: bool) -> None:
        self.address.setReadOnly(locked)
        self.key.setReadOnly(locked)

    def save(self) -> None:
        """Test the address and key; keep them only when the server accepts them."""
        if self._checking or self.saved:
            return
        try:
            address = normalize_address(self.address.text())
        except ValueError as exc:
            self._say(str(exc), "warn")
            return
        key = self.key.text().strip() or self._saved_key(address)
        if not key:
            self._say("Paste the key for this server.", "warn")
            return
        self._checking = True
        self._pending = (address, key)
        self._token = object()
        self._lock_fields(True)
        self.save_button.setEnabled(False)
        self._say("Checking…")
        self._manager.check_server(address, key, self._token)

    def _on_checked(self, token: object, ok: bool, message: str, _status) -> None:
        if not self._checking or token is not self._token or self._pending is None:
            return  # not the answer to this dialog's own check
        address, key = self._pending
        self._checking = False
        self._pending = self._token = None
        self._lock_fields(False)
        self.save_button.setEnabled(True)
        if not ok:
            self._say(message, "warn")
            return
        self._manager.save_server(address, key)
        self.saved = True
        self._lock_fields(True)
        self._say(f"✓ {message}", "ok")
        self.save_button.setEnabled(False)
        QTimer.singleShot(theme.CONNECT_CLOSE_MS, self._finish)

    def _finish(self) -> None:
        if self.isVisible():
            self.accept()

    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)
