"""The small dialog that asks for a folder's name: "Rename folder" and "New folder", and "Rename photo".

For a photo the field holds the base name, a fixed label to its right shows the rest of the file's name
(``_edited.jpg``), and a list under it shows each file that is renamed (``files(name)`` gives the lines).

It shows why a name will not do while the user types, and keeps its button off until the name is good.
``check(name)`` is given by the caller and returns the problem as a sentence, or "" when the name is fine.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from .connect_dialog import gallery_dialog_style
from .export_dialog import build_header, drag_window_by_header


class NameDialog(QDialog):
    def __init__(self, title: str, text: str, initial: str, check: Callable[[str], str],
                 button: str = "Rename", parent: QWidget | None = None, suffix: str = "",
                 files: Callable[[str], list[str]] | None = None, location: str | None = None,
                 change_location: Callable[[], str | None] | None = None):
        super().__init__(parent)
        self._check = check
        self._change_location = change_location
        self._files = files
        self.setObjectName("nameDialog")
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(theme.FOLDER_NAME_W)
        self.setStyleSheet(gallery_dialog_style())

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self._header = build_header(title, self.reject)
        layout.addWidget(self._header)

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 20, 24, 16)
        v.setSpacing(0)
        self.prompt = QLabel(text)
        self.prompt.setWordWrap(True)
        v.addWidget(self.prompt)
        v.addSpacing(10)
        self.edit = QLineEdit(initial)
        self.edit.setFixedHeight(theme.CONTROL_H)
        self.suffix = QLabel(suffix)
        self.suffix.setObjectName("nameSuffix")
        self.suffix.setProperty("role", "dimsmall")
        self.suffix.setVisible(bool(suffix))
        field = QHBoxLayout()
        field.setSpacing(6)
        field.addWidget(self.edit, 1)
        field.addWidget(self.suffix)
        v.addLayout(field)
        self.location_row = QWidget()
        row_layout = QHBoxLayout(self.location_row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(theme.PERSON_LOCATION_GAP)
        where = QLabel("In")
        where.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self.location = QLabel(location or "")
        self.location.setStyleSheet("font-weight: bold;")
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.change_button = QPushButton("Change…")
        self.change_button.setObjectName("link")
        self.change_button.setFlat(True)
        self.change_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.change_button.setStyleSheet(
            f"QPushButton {{ border: none; background: transparent; color: {theme.TEXT}; text-decoration: underline;"
            f" padding: 0; }} QPushButton:hover {{ color: {theme.ACCENT}; }}")
        self.change_button.clicked.connect(self._on_change_location)
        row_layout.addWidget(where)
        row_layout.addWidget(self.location, 1)
        row_layout.addWidget(self.change_button)
        self.location_row.setVisible(location is not None)
        v.addSpacing(10)
        v.addWidget(self.location_row)
        v.addSpacing(8)
        self.message = QLabel("")
        self.message.setProperty("role", "warn")
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(self.message.fontMetrics().lineSpacing() * 2)
        self.message.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        v.addWidget(self.message)
        self.file_list = QLabel("")
        self.file_list.setObjectName("fileList")
        self.file_list.setWordWrap(True)
        self.file_list.setTextFormat(Qt.TextFormat.PlainText)
        self.file_list.setVisible(files is not None)
        v.addWidget(self.file_list)
        layout.addWidget(body)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        row.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button = QPushButton(button)
        self.ok_button.setObjectName("primary")
        self.ok_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self._accept)
        row.addWidget(self.cancel_button)
        row.addWidget(self.ok_button)
        layout.addWidget(footer)

        self.edit.textChanged.connect(self._update)
        self.edit.returnPressed.connect(self._accept)
        self._update()
        self.edit.selectAll()
        self.edit.setFocus()

    def name(self) -> str:
        return self.edit.text()

    def location_text(self) -> str:
        """The folder the new one is made in ("" for a dialog without that row)."""
        return self.location.text() if not self.location_row.isHidden() else ""

    def _on_change_location(self) -> None:
        if self._change_location is None:
            return
        label = self._change_location()
        if label is not None:
            self.location.setText(label)
            self._update()

    def problem_text(self) -> str:
        """The sentence under the field ("" when the name is fine)."""
        return self.message.text()

    def _update(self) -> None:
        problem = self._check(self.edit.text())
        self.message.setText(problem)
        self.ok_button.setEnabled(not problem)
        if self._files is not None:
            self.file_list.setText("\n".join(["These files are renamed:", *self._files(self.edit.text())]))

    def files_text(self) -> str:
        """The list under the field ("" for a dialog that has none)."""
        return self.file_list.text() if self._files is not None else ""

    def _accept(self) -> None:
        if self.ok_button.isEnabled():
            self.accept()

    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


def make_name_dialog(title: str, text: str, initial: str, check: Callable[[str], str], button: str,
                     parent: QWidget | None = None, suffix: str = "",
                     files: Callable[[str], list[str]] | None = None, location: str | None = None,
                     change_location: Callable[[], str | None] | None = None) -> NameDialog:
    """The one place the dialog is constructed (the screenshot script goes through it too).

    ``location`` adds the row "In <folder>  Change…" under the field; ``change_location()`` is called by the
    link and returns the new label, or None to keep the old one."""
    return NameDialog(title, text, initial, check, button, parent, suffix, files, location, change_location)
