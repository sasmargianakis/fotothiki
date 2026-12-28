"""Delete: move photos, or a whole folder, to the system Trash after asking.

This is the one place where the app takes away something the user made, and only when the user asks.
Nothing is ever deleted for good: ``trash.move_to_trash`` puts files in the Trash or fails, and a file that
could not be moved stays where it is (and in the grid). Each photo's sidecar goes along with it.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox, QWidget

from .. import APP_NAME
from .. import trash as trashmod
from ..catalog import PhotoCatalog
from ..core import cloud, library
from ..core.foldersizes import format_size
from ..editing import EditSession
from ..foldersizes import FolderSizes
from ..state import AppState

TRASH_LABEL = "Move to Trash"
_NAMES_SHOWN = 5


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


class TrashActions(QObject):
    """The Delete and Backspace keys, the grid's and the folder tree's "Move to Trash…", and what follows."""

    def __init__(self, state: AppState, catalog: PhotoCatalog, session: EditSession, sizes: FolderSizes,
                 window: QWidget):
        super().__init__(window)
        self._state = state
        self._catalog = catalog
        self._session = session
        self._sizes = sizes
        self._window = window
        self._busy = False
        # While the crop or Remove tool is open the keys are not ours: the Remove tool's own Delete / Backspace
        # remove the selected spot, and two window shortcuts on one key would cancel each other.
        self._shortcuts: list[QShortcut] = []
        for key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            shortcut = QShortcut(QKeySequence(key), window, activated=self.delete_shown_or_selected)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            self._shortcuts.append(shortcut)
        state.cropModeChanged.connect(lambda _on: self._enable_keys())
        state.removeModeChanged.connect(lambda _on: self._enable_keys())
        self._enable_keys()

    def _enable_keys(self) -> None:
        on = not (self._state.crop_mode or self._state.remove_mode)
        for shortcut in self._shortcuts:
            shortcut.setEnabled(on)

    # ---- dialogs (tests replace these) ----------------------------------------------------------
    def _ask(self, text: str, info: str) -> bool:
        """The confirmation: Cancel, and Move to Trash as the default button (Enter)."""
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        confirm = box.addButton(TRASH_LABEL, QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(confirm)
        box.exec()
        return box.clickedButton() is confirm

    def _tell(self, text: str, info: str) -> None:
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    # ---- photos ---------------------------------------------------------------------------------
    def delete_shown_or_selected(self) -> None:
        """Delete / Backspace: the photo in the single view, else the selected photos of the grid."""
        state = self._state
        if state.page != "library" or state.crop_mode or state.remove_mode:
            return
        if isinstance(QApplication.focusWidget(), QLineEdit):
            return  # a text field keeps its own keys
        if state.view_mode == "single":
            paths = [state.current_photo] if state.current_photo is not None else []
        else:
            paths = state.selection
        self.delete_photos(paths)

    def delete_selection(self) -> None:
        """The grid's "Move to Trash…": the selected photos."""
        self.delete_photos(self._state.selection)

    def delete_photos(self, paths: list[Path]) -> None:
        paths = [Path(p) for p in paths]
        if not paths or self._busy or self._refused(paths):
            return
        self._busy = True
        try:
            self._delete_photos(paths)
        finally:
            self._busy = False

    def _delete_photos(self, paths: list[Path]) -> None:
        if len(paths) == 1:
            text = f"Move {paths[0].name} to the Trash?"
            info = "Its edits go to the Trash with it."
        else:
            text = f"Move {len(paths)} photos to the Trash?"
            info = "Their edits go to the Trash with them."
        if not self._ask(text, info):
            return
        self._move_photos(paths)

    def move_asked(self, paths: list[Path], select: Path | None = None) -> None:
        """Move ``paths`` to the Trash without the question: for a caller that has asked its own (the
        panorama's "Move the 5 single photos to the Trash?"). ``select`` is the photo selected afterwards."""
        paths = [Path(p) for p in paths]
        if not paths or self._busy or self._refused(paths):
            return
        self._busy = True
        try:
            self._move_photos(paths, select)
        finally:
            self._busy = False

    def _move_photos(self, paths: list[Path], select: Path | None = None) -> None:
        self._session.flush()  # so a pending edit is written before its sidecar goes, not after
        neighbour_of = self._neighbour_finder(paths)
        done: list[Path] = []
        failed: list[Path] = []
        edits_left: list[Path] = []
        for path in paths:
            if trashmod.move_to_trash(path):
                done.append(path)
                if not self._trash_sidecar(path):
                    edits_left.append(path)
            else:
                failed.append(path)
        if done:
            self._after_photos(done, select if select is not None else neighbour_of(set(done)))
        if edits_left:
            shown = ", ".join(p.name for p in edits_left[:_NAMES_SHOWN])
            if len(edits_left) > _NAMES_SHOWN:
                shown += f" and {len(edits_left) - _NAMES_SHOWN} more"
            self._tell(f"The edits of {_plural(len(edits_left), 'photo')} could not be moved to the Trash.",
                       f"{shown}\n\nThe photos are in the Trash; their edits files are still in the folder.")
        if failed:
            shown = ", ".join(p.name for p in failed[:_NAMES_SHOWN])
            if len(failed) > _NAMES_SHOWN:
                shown += f" and {len(failed) - _NAMES_SHOWN} more"
            self._tell(f"{_plural(len(failed), 'photo')} could not be moved to the Trash.",
                       f"{shown}\n\nThey are still where they were.")

    def _refused(self, paths) -> bool:
        """True (and says why) for photos or folders that are on the storage only: nothing of them is here to
        move to the Trash, and moving their settings files would undo their edits on every device."""
        text, more = cloud.refusal(paths, "moved to the Trash")
        if text:
            self._tell(text, more)
        return bool(text)

    def _neighbour_finder(self, paths: list[Path]):
        """A function that, given the paths that did go, says which photo to show next: the first one after
        the first deleted photo, or the one before it when that was the last."""
        order = [p.path for p in self._catalog.photos]
        wanted = set(paths)
        first = next((i for i, p in enumerate(order) if p in wanted), None)

        def find(gone: set[Path]) -> Path | None:
            if first is None:
                return None
            for p in order[first:]:
                if p not in gone:
                    return p
            for p in reversed(order[:first]):
                if p not in gone:
                    return p
            return None

        return find

    @staticmethod
    def _trash_sidecar(photo: Path) -> bool:
        return trashmod.trash_sidecar(photo)

    def _after_photos(self, done: list[Path], neighbour: Path | None) -> None:
        state = self._state
        if state.view_mode == "single":
            if state.current_photo in done:
                if neighbour is not None:
                    state.open_photo(neighbour)
                else:
                    state.show_grid()  # also leaves full view
                    state.set_selection([])
        else:
            state.set_selection([neighbour] if neighbour is not None else [])
        self._catalog.remove(done)
        self._sizes.recount()

    # ---- folders --------------------------------------------------------------------------------
    def delete_folder(self, folder: Path) -> None:
        folder = Path(folder)
        if self._busy or folder in self._state.roots or self._refused([folder]) or not folder.is_dir():
            return
        self._busy = True
        try:
            self._delete_folder(folder)
        finally:
            self._busy = False

    def _delete_folder(self, folder: Path) -> None:
        photos = library.scan_photos(folder, recursive=True)
        inside = _plural(len(photos), "photo") if photos else "no photos"
        total = self._sizes.size(folder)
        if total is not None:
            inside += f", {format_size(total)}"
        info = (f"It has {inside}. The whole folder goes to the Trash: all its subfolders and "
                f"their photos, with their edits.")
        if not self._ask(f"Move the folder {folder.name} to the Trash?", info):
            return
        self._session.flush()
        if not trashmod.move_to_trash(folder):
            self._tell(f"The folder {folder.name} could not be moved to the Trash.",
                       "It is still where it was.")
            return
        self._state.folder_trashed(folder)
        # with "include subfolders" on, an ancestor stays open and still lists its photos
        self._catalog.remove([p.path for p in self._catalog.all_photos if folder in p.path.parents])
        self._sizes.recount()
