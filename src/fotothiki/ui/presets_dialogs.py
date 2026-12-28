"""The dialogs of the presets feature: Import progress and result, Export, the delete confirmation, and "Apply a
preset" (for the selected photos and for a folder). Frameless, in the look of the other dialogs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QRadioButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from .. import theme
from ..core import lrpresets
from ..core.develop import EditSettings
from ..core.lrpresets import Entry, ImportReport
from .connect_dialog import gallery_dialog_style
from .export_dialog import build_header, drag_window_by_header
from .preset_list import PresetList, count_text
from .preset_preview import PresetPreviewer
from .widgets import CheckBox


def photos_word(count: int) -> str:
    return "1 photo" if count == 1 else f"{count} photos"


def presets_word(count: int) -> str:
    return "1 preset" if count == 1 else f"{count} presets"


def added_text(report: ImportReport) -> str:
    groups = len(report.groups)
    if not report.added:
        return "No presets were added"
    return f"{count_text(len(report.added))} {'preset' if len(report.added) == 1 else 'presets'} added in " \
           f"{groups} {'group' if groups == 1 else 'groups'}"


def skipped_text(report: ImportReport) -> str:
    parts = []
    for reason, count in report.skipped.most_common():
        one, many = lrpresets.SKIP_WORDS.get(reason, (reason, reason))
        parts.append(f"{count_text(count)} {one if count == 1 else many}")
    return "Skipped: " + ", ".join(parts) if parts else ""


def already_text(report: ImportReport) -> str:
    if not report.already:
        return ""
    return f"{count_text(report.already)} {'was' if report.already == 1 else 'were'} already in your presets."


_EXTRA_STYLE = (
    f"#dlgFrame QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE_STRONG};"
    f" border-radius: {theme.RADIUS}px; padding: 0 8px; }}"
    f"#dlgFrame QRadioButton {{ spacing: 10px; padding: 3px 0; }}"
    f"#dlgFrame QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px;"
    f" border: 1px solid {theme.TEXT_DIM}; background: transparent; }}"
    f"#dlgFrame QRadioButton::indicator:checked {{ border-color: {theme.TEXT};"
    f" background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,"
    f" stop:0 {theme.TEXT}, stop:0.4 {theme.TEXT}, stop:0.5 {theme.BG_PANEL}); }}"
    f"#dlgFrame QLabel#pictureBox {{ background: {theme.BG_PHOTO}; border: 1px solid {theme.LINE};"
    f" border-radius: {theme.RADIUS}px; }}"
    f"#dlgFrame QLabel#caption {{ color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px; }}"
    f"#dlgFrame QTreeView {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE};"
    f" border-radius: {theme.RADIUS}px; outline: 0; }}"
)


class PresetDialog(QDialog):
    """A frameless dialog: header with the title, a body, a footer with buttons (set with ``set_buttons``)."""

    def __init__(self, title: str, width: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("presetDialog")
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(width)
        self.setStyleSheet(gallery_dialog_style() + _EXTRA_STYLE)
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
        self.body = QVBoxLayout()
        self.body.setContentsMargins(24, 20, 24, 16)
        self.body.setSpacing(10)
        body = QWidget()
        body.setLayout(self.body)
        layout.addWidget(body, 1)
        footer = QWidget()
        footer.setObjectName("dlgFooter")
        self._footer = QHBoxLayout(footer)
        self._footer.setContentsMargins(22, 14, 22, 14)
        self._footer.setSpacing(10)
        layout.addWidget(footer)

    def label(self, text: str, role: str = "") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            label.setProperty("role", role)
        self.body.addWidget(label)
        return label

    def set_buttons(self, cancel: str | None, ok: str | None) -> tuple[QPushButton | None, QPushButton | None]:
        self._footer.addStretch(1)
        cancel_button = ok_button = None
        if cancel:
            cancel_button = QPushButton(cancel)
            cancel_button.setObjectName("cancel")
            cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel_button.setAutoDefault(False)
            cancel_button.clicked.connect(self.reject)
            self._footer.addWidget(cancel_button)
        if ok:
            ok_button = QPushButton(ok)
            ok_button.setObjectName("primary")
            ok_button.setCursor(Qt.CursorShape.PointingHandCursor)
            ok_button.setDefault(True)
            ok_button.clicked.connect(self.accept)
            self._footer.addWidget(ok_button)
        self.cancel_button, self.ok_button = cancel_button, ok_button
        return cancel_button, ok_button

    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


# ---- delete -----------------------------------------------------------------------------------------
def delete_question(count: int, group: str) -> str:
    return f"Delete {presets_word(count)} in “{group}”? Photos that already use them keep their look."


def make_delete_dialog(count: int, group: str, parent: QWidget | None = None) -> PresetDialog:
    dialog = PresetDialog("Delete presets", theme.PRESET_DIALOG_W, parent)
    dialog.question = dialog.label(delete_question(count, group))
    dialog.set_buttons("Cancel", "Delete")
    return dialog


# ---- import -----------------------------------------------------------------------------------------
class ImportProgressDialog(PresetDialog):
    cancelRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Import presets", theme.PRESET_DIALOG_W, parent)
        self.status = self.label("Reading presets…")
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.body.addWidget(self.bar)
        cancel, _ = self.set_buttons("Cancel", None)
        cancel.clicked.disconnect()
        cancel.clicked.connect(self._on_cancel)
        self.cancelled = False

    def set_count(self, seen: int) -> None:
        if not self.cancelled:
            self.status.setText(f"Reading presets… {count_text(seen)}")

    def _on_cancel(self) -> None:
        self.cancelled = True
        self.status.setText("Stopping…")
        self.cancel_button.setEnabled(False)
        self.cancelRequested.emit()

    def reject(self) -> None:  # the close button, Esc: the same as Cancel; the dialog goes when the import ends
        if self.cancel_button.isEnabled():
            self._on_cancel()


def make_result_dialog(report: ImportReport, parent: QWidget | None = None) -> PresetDialog:
    dialog = PresetDialog("Import presets", theme.PRESET_DIALOG_W, parent)
    title = added_text(report)
    if report.cancelled:
        title += " (stopped)"
    dialog.headline = dialog.label(title, "headline")
    dialog.skipped = dialog.label(skipped_text(report), "dim") if report.skipped else None
    dialog.already = dialog.label(already_text(report), "dim") if report.already else None
    dialog.errors = [dialog.label(line, "warn") for line in report.errors]
    dialog.set_buttons(None, "Done")
    return dialog


# ---- export -----------------------------------------------------------------------------------------
EXPORT_NOTE = ("The original Lightroom files are saved, in their groups. The zip can be imported in Lightroom or in "
               "Fotothiki on another computer.")
EXPORT_FILE = "fotothiki-presets.zip"


class ExportPresetsDialog(PresetDialog):
    """``choices`` is [(key, text)]; ``scope()`` is the key of the one picked."""

    def __init__(self, choices: list[tuple[str, str]], default: str, parent: QWidget | None = None):
        super().__init__("Export presets", theme.PRESET_DIALOG_W, parent)
        self._buttons: dict[str, QRadioButton] = {}
        for key, text in choices:
            button = QRadioButton(text)
            button.setChecked(key == default)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.body.addWidget(button)
            self._buttons[key] = button
        save = self.label(f"Save as: {EXPORT_FILE}", "dim")
        save.setObjectName("saveAs")
        self.note = self.label(EXPORT_NOTE, "note")
        self.set_buttons("Cancel", "Export")

    def scope(self) -> str:
        return next((key for key, button in self._buttons.items() if button.isChecked()), "")

    def choice_texts(self) -> list[str]:
        return [button.text() for button in self._buttons.values()]


# ---- apply -----------------------------------------------------------------------------------------
class ApplyPresetDialog(PresetDialog):
    """The searchable list on the left, Before / After of ``photo`` on the right.

    ``counts`` is (photos, photos with subfolders): with the second (a folder) a tick box "Include subfolders" is
    shown. ``base`` is the look of ``photo`` now."""

    def __init__(self, title: str, entries: list[Entry], photo: Path | None, base: EditSettings,
                 counts: tuple[int, int | None], parent: QWidget | None = None, previewer: PresetPreviewer | None = None):
        super().__init__(title, theme.PRESET_APPLY_W, parent)
        self._photo, self._base = photo, base
        self._counts = counts
        self._chosen: Entry | None = None
        self._shown: Entry | None = None   # the preset the right side shows (hovered, else chosen)
        self.list = PresetList()
        self.list.set_entries(entries)
        self.list.setFixedWidth(theme.PRESET_APPLY_LIST_W)
        self.list.setMinimumHeight(theme.PRESET_APPLY_LIST_H)
        self.list.clicked.connect(self._on_clicked)
        self.list.hovered.connect(self._on_hovered)

        self.include = None
        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(self.list, 1)
        if counts[1] is not None:
            self.include = CheckBox(f"Include subfolders ({photos_word(counts[1])})")
            self.include.toggled.connect(lambda _on: self._update_button())
            if counts[0] == 0:  # nothing directly in the folder: the subfolders are what there is to apply to
                self.include.setChecked(True)
            left.addWidget(self.include)

        self.before_box = self._picture_box()
        self.after_box = self._picture_box()
        self.before_caption = QLabel("Before")
        self.after_caption = QLabel("After")
        for caption in (self.before_caption, self.after_caption):
            caption.setObjectName("caption")
            caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pictures = QGridLayout()
        pictures.setHorizontalSpacing(12)
        pictures.setVerticalSpacing(6)
        for column, (box, caption) in enumerate(((self.before_box, self.before_caption),
                                                 (self.after_box, self.after_caption))):
            pictures.addWidget(box, 0, column)
            pictures.addWidget(caption, 1, column)
            pictures.setColumnStretch(column, 1)
        self.hint = QLabel("" if photo is not None else "No picture to show.")
        row = QHBoxLayout()
        row.setSpacing(18)
        row.addLayout(left)
        row.addLayout(pictures, 1)
        self.body.addLayout(row)

        _cancel, self.apply_button = self.set_buttons("Cancel", "Apply")
        self.apply_button.clicked.disconnect()
        self.apply_button.clicked.connect(self._accept)
        self._update_button()

        self._previewer = previewer or (PresetPreviewer(theme.PRESET_RENDER_PX, self) if photo is not None else None)
        if self._previewer is not None:
            self._previewer.rendered.connect(self._on_rendered)
            if photo is not None:
                self._previewer.request(photo, base, None)
        self.setMinimumHeight(theme.PRESET_APPLY_LIST_H + 190)

    @staticmethod
    def _picture_box() -> QLabel:
        box = QLabel()
        box.setObjectName("pictureBox")
        box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.setMinimumSize(theme.PRESET_PICTURE_PX // 2, theme.PRESET_PICTURE_PX // 2)
        box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        return box

    # ---- choosing -------------------------------------------------------------------------------
    def selected_entry(self) -> Entry | None:
        return self._chosen

    def include_subfolders(self) -> bool:
        return bool(self.include is not None and self.include.isChecked())

    def photo_count(self) -> int:
        if self.include_subfolders():
            return self._counts[1] or 0
        return self._counts[0]

    def button_text(self) -> str:
        return f"Apply to {photos_word(self.photo_count())}"

    def _update_button(self) -> None:
        self.apply_button.setText(self.button_text())
        self.apply_button.setEnabled(self._chosen is not None and self.photo_count() > 0)

    def _on_clicked(self, entry: Entry) -> None:
        self._chosen = entry
        self._update_button()
        self._show(entry)

    def _on_hovered(self, entry: Entry | None) -> None:
        self._show(entry or self._chosen)

    def _accept(self) -> None:
        if self._chosen is not None:
            self.accept()

    # ---- the pictures -------------------------------------------------------------------------------
    def _show(self, entry: Entry | None) -> None:
        self._shown = entry
        if entry is None:
            self.after_caption.setText("After")
            if self._previewer is not None and self._photo is not None:
                self._previewer.request(self._photo, self._base, None)
            return
        self.after_caption.setText(f"After: {entry.name}")
        try:
            preset = lrpresets.load(entry)
        except (OSError, lrpresets.PresetError):
            self.after_caption.setText(f"After: {entry.name} (can't be read)")
            return
        if self._previewer is not None and self._photo is not None:
            self._previewer.request(self._photo, self._base, lrpresets.apply(self._base, preset))

    def _on_rendered(self, before: QImage | None, after: QImage | None) -> None:
        self._set_picture(self.before_box, before)
        self._set_picture(self.after_box, after if after is not None else (before if self._shown is None else None))

    @staticmethod
    def _set_picture(box: QLabel, image: QImage | None) -> None:
        if image is None:
            box.clear()
            return
        pixmap = QPixmap.fromImage(image).scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation)
        box.setPixmap(pixmap)

    def done(self, result: int) -> None:
        if self._previewer is not None:
            self._previewer.shutdown()
        super().done(result)


# ---- import: where from ---------------------------------------------------------------------------------
class ImportChoiceDialog(PresetDialog):
    """"Import presets": what to choose from. ``mode`` is "files" or "folder" once it was accepted."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("Import presets", theme.PRESET_DIALOG_W, parent)
        self.mode = ""
        self.label("Choose a .zip, .rar or .7z file, a folder, or preset files (.lrtemplate, .xmp).")
        self.label("You can also drop them on the Presets panel.", "note")
        self.set_buttons("Cancel", None)
        folder = QPushButton("Choose a folder…")
        folder.setObjectName("chooseFolder")
        folder.setCursor(Qt.CursorShape.PointingHandCursor)
        folder.setAutoDefault(False)
        files = QPushButton("Choose files…")
        files.setObjectName("primary")
        files.setCursor(Qt.CursorShape.PointingHandCursor)
        files.setDefault(True)
        self._footer.insertWidget(0, folder)
        self._footer.addWidget(files)
        self.folder_button, self.files_button = folder, files
        folder.clicked.connect(lambda: self._pick("folder"))
        files.clicked.connect(lambda: self._pick("files"))

    def _pick(self, mode: str) -> None:
        self.mode = mode
        self.accept()
