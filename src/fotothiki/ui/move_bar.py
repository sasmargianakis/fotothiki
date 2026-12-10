"""The bar at the bottom of the grid for moving photos: what is cut and waiting (with Cancel), the progress of a
move to another drive (with Cancel), then where the photos went, with Show, Undo and a close button."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from .. import theme
from .move_actions import MoveActions, Report, paste_key_text
from .widgets import float_bar_stylesheet


def photos_text(count: int) -> str:
    return f"{count} photo" if count == 1 else f"{count} photos"


def cut_text(count: int) -> str:
    return f"{photos_text(count)} cut"


def cut_hint() -> str:
    return f"· right-click a folder and choose Paste, or open it and press {paste_key_text()}"


def running_text(done: int, total: int) -> str:
    return f"Moving {min(done + 1, total)} of {total}…"


def cut_folder_text(folder: Path) -> str:
    return f"Folder {folder.name} cut"


def running_folder_text(folder: Path) -> str:
    return f"Moving {folder.name}…"


def files_text(done: int, total: int) -> str:
    return f"{done} of {total} files" if total else ""


def files_count_text(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def done_text(report: Report) -> str:
    if report.is_rename:
        return f"Renamed back {files_count_text(report.count)}" if report.undone else f"Renamed {files_count_text(report.count)}"
    if report.is_folder and report.new_folder is not None:
        name = report.new_folder.name
        return f"Moved back folder {name}" if report.undone else f"Moved folder {name}"
    return f"Moved back {photos_text(report.count)}" if report.undone else f"Moved {photos_text(report.count)}"


def where_text(report: Report) -> str:
    if report.is_rename:
        return "" if report.undone else f"to {report.rename_base}"
    if report.is_folder:
        old, new = report.old_folder, report.new_folder
        text = "" if report.undone else f"to {report.label}"
        if not report.undone and old is not None and new is not None and old.name != new.name:
            text += f" · named {new.name} because {old.name} was taken"
        return text.strip()
    text = "" if report.undone else f"to {report.label}"
    if report.renamed:
        why = "its name was" if report.renamed == 1 else "their names were"
        text += f"{' ' if text else ''}· {report.renamed} renamed because {why} taken"
    return text.strip()


class MoveBar(QFrame):
    showRequested = Signal(object)  # Path: "Show" opens the folder the photos went to
    resized = Signal()              # its size changed: the user puts it back in the middle

    def __init__(self, actions: MoveActions, parent: QWidget | None = None):
        super().__init__(parent)
        self._actions = actions
        self.setObjectName("moveBar")
        self.setFixedHeight(theme.FLOAT_BAR_H)
        self.setStyleSheet(
            float_bar_stylesheet("moveBar")
            + f"#moveBar QLabel#message {{ font-weight: bold; }}"
            + f"#moveBar QPushButton#undo {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG};"
              f" border-color: {theme.ICON_ACTIVE_BG}; }}"
            + f"#moveBar QPushButton#undo:hover {{ background: {theme.TEXT}; }}"
        )

        self.message = QLabel()
        self.message.setObjectName("message")
        self.detail = QLabel()
        self.detail.setObjectName("detail")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(theme.FLOAT_BAR_PROGRESS_W)
        self.cancel_button = self._button("Cancel", "cancel")
        self.show_button = self._button("Show", "show")
        self.undo_button = self._button("Undo", "undo")
        self.close_button = self._button("×", "close")
        self.close_button.setToolTip("Close")
        self.cancel_button.clicked.connect(actions.cancel)
        self.show_button.clicked.connect(self._on_show)
        self.undo_button.clicked.connect(actions.undo_last)
        self.close_button.clicked.connect(actions.forget_report)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(12)
        for widget in (self.message, self.detail, self.progress, self.cancel_button, self.show_button,
                       self.undo_button, self.close_button):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignVCenter)

        actions.changed.connect(self.refresh)
        self.refresh()

    def _button(self, text: str, name: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def refresh(self) -> None:
        actions = self._actions
        mode = actions.mode
        report = actions.report
        running, cut, done = mode == "running", mode == "cut", mode == "done"
        if running:
            shown, total = actions.progress
            self.progress.setRange(0, max(1, total))
            self.progress.setValue(shown)
            moving = actions.moving_folder
            if moving is not None:
                self.message.setText(running_folder_text(moving))
                self.detail.setText(files_text(shown, total))
            else:
                self.message.setText(running_text(shown, total))
                self.detail.setText("")
        elif cut and actions.cut_folder is not None:
            self.message.setText(cut_folder_text(actions.cut_folder))
            self.detail.setText(cut_hint())
        elif cut:
            self.message.setText(cut_text(actions.cut_count))
            self.detail.setText(cut_hint())
        elif done and report is not None:
            self.message.setText(done_text(report))
            self.detail.setText(where_text(report))
        self.progress.setVisible(running)
        self.cancel_button.setVisible(running or cut)
        self.show_button.setVisible(done and report is not None and not report.undone and report.folder is not None
                                 and not report.is_rename)
        self.undo_button.setVisible(actions.can_undo)
        self.close_button.setVisible(done)
        self.detail.setVisible(bool(self.detail.text()))
        self.setVisible(bool(mode))
        self.adjustSize()
        self.resized.emit()
        if mode:
            self.raise_()

    def _on_show(self) -> None:
        report = self._actions.report
        if report is not None and report.folder is not None:
            self.showRequested.emit(Path(report.folder))

    # ---- for tests ----------------------------------------------------------------------------
    def texts(self) -> tuple[str, str]:
        """(the main line, the dim line); the dim one is "" while it is hidden."""
        return self.message.text(), self.detail.text() if not self.detail.isHidden() else ""
