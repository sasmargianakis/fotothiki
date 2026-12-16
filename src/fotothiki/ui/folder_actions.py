"""Rename a folder and make a new one, from the folder tree's right-click menu.

Neither changes what is in a file. A rename keeps the folder where it is; a new folder is empty. After a
rename everything that knows the folder (the open folder, favorites, history, backup marks, a waiting cut)
follows it, through ``AppState.folder_moved``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox, QWidget

from .. import APP_NAME
from ..backup import BackupManager
from ..core import cloud, folders
from ..editing import EditSession
from ..foldersizes import FolderSizes
from ..state import AppState
from .folder_dialogs import make_name_dialog


class FolderActions(QObject):
    def __init__(self, state: AppState, session: EditSession, sizes: FolderSizes, backup: BackupManager,
                 window: QWidget):
        super().__init__(window)
        self._state = state
        self._session = session
        self._sizes = sizes
        self._backup = backup
        self._window = window
        self._busy = False

    # ---- dialogs (tests replace these) ----------------------------------------------------------
    def _ask_name(self, title: str, text: str, initial: str, check: Callable[[str], str]) -> str | None:
        """Ask for a name; None when cancelled. ``check`` says why a name will not do ("" when it will)."""
        button = "Rename" if title.startswith("Rename") else "Create"
        dialog = make_name_dialog(title, text, initial, check, button, self._window)
        try:
            return dialog.name() if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def _tell(self, text: str, info: str) -> None:
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    # ---- rename ---------------------------------------------------------------------------------
    def can_change(self, folder: Path) -> bool:
        """A folder that can be renamed or moved: not a mapped folder, and on a drive that is here."""
        return folder not in self._state.roots and self._state.folder_available(folder)

    def rename(self, folder: Path) -> None:
        folder = Path(folder)
        if self._busy or not self.can_change(folder):
            return
        text, more = cloud.refusal([folder], "renamed")
        if text:
            self._tell(text, more)
            return
        if not folder.is_dir():
            return
        self._busy = True
        try:
            self._rename(folder)
        finally:
            self._busy = False

    def _rename(self, folder: Path) -> None:
        name = self._ask_name("Rename folder", f"Rename “{folder.name}” to:", folder.name,
                              lambda n: folders.rename_problem(folder, n))
        if name is None or name == folder.name:
            return
        self._session.flush()  # a pending edit is written to its sidecar before the folder is renamed
        state = self._state
        if state.view_mode == "single" and state.current_photo is not None and folder in state.current_photo.parents:
            state.show_grid()
        try:
            new = folders.rename_folder(folder, name)
        except (OSError, ValueError) as exc:
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            self._tell(f"The folder {folder.name} could not be renamed.", f"{why}\n\nIt is still called {folder.name}.")
            return
        self._backup.folder_moved(folder, new)
        state.folder_moved(folder, new)
        self._sizes.recount()

    # ---- new folder -----------------------------------------------------------------------------
    def new_folder(self, parent: Path) -> None:
        parent = Path(parent)
        if self._busy or not self._state.folder_available(parent) or not parent.is_dir():
            return
        self._busy = True
        try:
            self._new_folder(parent)
        finally:
            self._busy = False

    def _new_folder(self, parent: Path) -> None:
        state = self._state
        shown = state.root_display(parent) if parent in state.roots else (parent.name or str(parent))
        name = self._ask_name("New folder", f"New folder in “{shown}”:", folders.free_name(parent, folders.NEW_FOLDER_NAME),
                              lambda n: folders.new_problem(parent, n))
        if name is None:
            return
        try:
            new = folders.new_folder(parent, name)
        except (OSError, ValueError) as exc:
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            self._tell(f"The folder {name} could not be made.", why)
            return
        state.foldersChanged.emit()
        state.open_folder(new)
