"""The grid's "Merge N photos into a panorama…": the Panorama window, the new photo, and the question after.

The window (``panorama_dialog``) makes and writes the panorama. What follows is here: the panorama gets the
Light and Effects sliders of its first photo, shows in the grid, selected, and the owner is asked whether the
single photos go to the Trash. Keeping them is the default; the Trash is ``TrashActions``, the same as Delete.
The panorama code (and OpenCV with it) is loaded when the menu item is first used, not when the app starts.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox, QWidget

from .. import APP_NAME
from ..core import cloud
from ..editing import EditSession
from ..state import AppState
from .trash_actions import TRASH_LABEL, TrashActions

KEEP_LABEL = "Keep the photos"


def question_texts(panorama: Path, singles: int) -> tuple[str, str]:
    """The question after a panorama was added: (text, more)."""
    if singles == 1:
        ask, more = "Move the single photo to the Trash?", "Its edits go with it. It can be put back from the Trash."
    else:
        ask = f"Move the {singles} single photos to the Trash?"
        more = "Their edits go with them. They can be put back from the Trash."
    return f"The panorama {panorama.name} was added.", f"{ask}\n\n{more}"


class PanoramaActions(QObject):
    def __init__(self, state: AppState, session: EditSession, trash: TrashActions, window: QWidget):
        super().__init__(window)
        self._state = state
        self._session = session
        self._trash = trash
        self._window = window
        self._dialog = None

    # ---- dialogs (tests replace these) ----------------------------------------------------------
    def _tell(self, text: str, info: str) -> None:
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    def _ask_trash(self, text: str, info: str) -> bool:
        """The question about the single photos: Move to Trash, and Keep the photos as the default button
        (Enter) and the answer of Esc."""
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        trash = box.addButton(TRASH_LABEL, QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton(KEEP_LABEL, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(keep)
        box.exec()
        return box.clickedButton() is trash

    def _run(self, photos: list[Path]) -> tuple[Path | None, list[Path]]:
        """Show the Panorama window for ``photos``: (the panorama's path or None, the photos that went in)."""
        from .panorama_dialog import make_panorama_dialog

        dialog = self._dialog = make_panorama_dialog(photos, self._window)
        try:
            dialog.exec()
            return dialog.made, list(dialog.used)
        finally:
            self._dialog = None
            dialog.deleteLater()

    # ---- the action ------------------------------------------------------------------------------
    def merge_selection(self) -> None:
        """The grid's menu item: join the selected photos."""
        if self._dialog is not None:
            return
        from ..core import panofile

        photos = panofile.frames(self._state.selection)
        if len(photos) < 2:
            self._tell("A panorama needs at least two photos.",
                       "A RAW photo and its JPEG are one shot and count once.")
            return
        text, more = cloud.refusal(photos, "merged into a panorama")
        if text:
            self._tell(text, more)
            return
        self._session.flush()
        panorama, used = self._run(photos)
        if panorama is not None:
            self._added(panorama, used)

    def _added(self, panorama: Path, used: list[Path]) -> None:
        from ..core import panofile

        state = self._state
        look = panofile.look(self._session.settings_of(used[0]))
        if not look.is_default():
            self._session.apply_to(panorama, look)
        if state.view_mode == "grid":
            state.set_selection([panorama])  # kept across the re-read, so the panorama is selected
        state.refresh_folders()
        if self._ask_trash(*question_texts(panorama, len(used))):
            self._trash.move_asked(used, select=panorama)
            state.refresh_folders()  # the re-read above may have listed the photos before they went

    def shutdown(self) -> None:
        """Stop a panorama that is being made and wait for its worker (the application is quitting)."""
        if self._dialog is not None:
            self._dialog.shutdown()
