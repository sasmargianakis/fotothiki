"""What the Presets panel, the grid's menu and the folder menu ask for: import, export, delete (with Undo), and
"Apply preset" on the selected photos or a folder. The dialogs are methods (``_ask_*``, ``_show_result``, ``_tell``)
so tests replace them. Nothing here changes a photo itself: applying goes through ``PresetsBatch`` and the edit
session."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from .. import APP_NAME
from ..core import library as photolib
from ..core import lrpresets
from ..core.develop import EditSettings
from ..core.lrpresets import Entry, ImportReport
from ..editing import EditSession
from ..preset_library import PresetLibrary
from ..presets_batch import PresetsBatch
from ..state import AppState
from .preset_list import count_text
from .presets_dialogs import (EXPORT_FILE, ApplyPresetDialog, ExportPresetsDialog, ImportChoiceDialog,
                              ImportProgressDialog, make_delete_dialog, make_result_dialog, photos_word)

IMPORT_FILTER = "Presets and archives (*.zip *.rar *.7z *.tar *.tgz *.tar.gz *.tar.bz2 *.tar.xz *.lrtemplate *.xmp);;All files (*)"


class PresetActions(QObject):
    def __init__(self, state: AppState, session: EditSession, library: PresetLibrary, batch: PresetsBatch,
                 window: QWidget):
        super().__init__(window)
        self._state = state
        self._session = session
        self._library = library
        self._batch = batch
        self._window = window
        self._progress: ImportProgressDialog | None = None
        library.importProgressed.connect(self._on_import_progress)
        library.importFinished.connect(self._on_import_finished)

    # ---- dialogs (tests replace these) ----------------------------------------------------------
    def _tell(self, text: str, info: str = "") -> None:
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    def _choose_sources(self) -> list[Path]:
        dialog = ImportChoiceDialog(self._window)
        try:
            if dialog.exec() != dialog.DialogCode.Accepted:
                return []
            mode = dialog.mode
        finally:
            dialog.deleteLater()
        if mode == "folder":
            folder = QFileDialog.getExistingDirectory(self._window, "Choose a folder of presets")
            return [Path(folder)] if folder else []
        files, _filter = QFileDialog.getOpenFileNames(self._window, "Choose presets", "", IMPORT_FILTER)
        return [Path(f) for f in files]

    def _show_result(self, report: ImportReport) -> None:
        dialog = make_result_dialog(report, self._window)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _ask_export(self, choices: list[tuple[str, str]], default: str) -> str | None:
        dialog = ExportPresetsDialog(choices, default, self._window)
        try:
            return dialog.scope() if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def _ask_save_path(self) -> Path | None:
        name, _filter = QFileDialog.getSaveFileName(self._window, "Export presets", str(Path.home() / EXPORT_FILE),
                                                    "Zip files (*.zip)")
        return Path(name) if name else None

    def _confirm_delete(self, count: int, group: str) -> bool:
        dialog = make_delete_dialog(count, group, self._window)
        try:
            return dialog.exec() == dialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()

    def _run_apply_dialog(self, title: str, entries: list[Entry], photo: Path | None,
                          counts: tuple[int, int | None]) -> tuple[Entry, bool] | None:
        """Show the Apply a preset dialog; (the preset, whether subfolders are included) or None."""
        base = self._session.settings_of(photo) if photo is not None else EditSettings()
        dialog = ApplyPresetDialog(title, entries, photo, base, counts, self._window)
        try:
            if dialog.exec() != dialog.DialogCode.Accepted or dialog.selected_entry() is None:
                return None
            return dialog.selected_entry(), dialog.include_subfolders()
        finally:
            dialog.deleteLater()

    # ---- import -----------------------------------------------------------------------------------
    def import_presets(self) -> None:
        """The panel's "Import presets…": ask what to read, then read it."""
        if self._library.importing:
            return
        self.import_paths(self._choose_sources())

    def import_paths(self, paths: list[Path]) -> bool:
        """Read these files, folders and archives (a drop, or the choice); shows the progress and then the result."""
        if self._library.importing or not paths:
            return False
        dialog = ImportProgressDialog(self._window)
        dialog.cancelRequested.connect(self._library.cancel_import)
        self._progress = dialog
        if not self._library.start_import(paths):
            self._progress = None
            dialog.deleteLater()
            return False
        dialog.show()
        return True

    def _on_import_progress(self, seen: int) -> None:
        if self._progress is not None:
            self._progress.set_count(seen)

    def _on_import_finished(self, report: ImportReport) -> None:
        dialog, self._progress = self._progress, None
        if dialog is not None:
            dialog.hide()
            dialog.deleteLater()
        self._show_result(report)

    # ---- export -----------------------------------------------------------------------------------
    def export(self, scope: str, payload) -> None:
        """``scope`` is "preset" (``payload`` an Entry), "group" (its name) or "all". The dialog opens on that one
        and offers the wider ones too."""
        entries = self._library.entries
        if not entries:
            return
        group = payload.group if scope == "preset" else payload if scope == "group" else None
        choices: list[tuple[str, str]] = []
        if scope == "preset":
            choices.append(("preset", "The selected preset"))
        if group is not None:
            choices.append(("group", f"This group ({count_text(len(self._library.groups().get(group, [])))})"))
        choices.append(("all", f"All presets ({count_text(len(entries))})"))
        pick = self._ask_export(choices, scope)
        if pick is None:
            return
        chosen = {"preset": [payload] if scope == "preset" else [],
                  "group": self._library.groups().get(group, []) if group is not None else [],
                  "all": entries}[pick]
        dest = self._ask_save_path()
        if dest is None:
            return
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            lrpresets.export_zip(chosen, dest)
        except OSError as exc:
            QGuiApplication.restoreOverrideCursor()
            self._tell("The presets could not be exported.", exc.strerror or str(exc))
            return
        QGuiApplication.restoreOverrideCursor()

    # ---- delete -------------------------------------------------------------------------------------
    def delete(self, scope: str, payload) -> None:
        """A single preset goes at once (the panel offers Undo); a group asks first."""
        if scope == "preset":
            self._library.delete([payload])
            return
        entries = self._library.groups().get(payload, [])
        if entries and self._confirm_delete(len(entries), payload):
            self._library.delete(entries)

    # ---- apply -------------------------------------------------------------------------------------
    def _start(self, entry: Entry, photos: list[Path]) -> bool:
        if self._batch.running:
            return False
        try:
            preset = lrpresets.load(entry)
        except (OSError, lrpresets.PresetError):
            self._tell(f"“{entry.name}” can't be read any more.", "Import it again, or delete it.")
            return False
        return self._batch.start(preset, photos)

    def apply_to_selection(self, entry: Entry) -> bool:
        """The preset's right-click "Apply to the selected photos (N)"."""
        return self._start(entry, list(self._state.selection))

    def apply_dialog_for_selection(self) -> None:
        """The grid's "Apply preset…"."""
        photos = list(self._state.selection)
        if not photos or self._batch.running:
            return
        title = f"Apply a preset to {photos_word(len(photos))}"
        picked = self._run_apply_dialog(title, self._library.entries, photos[0], (len(photos), None))
        if picked is not None:
            self._start(picked[0], photos)

    def apply_dialog_for_folder(self, folder: Path) -> None:
        """The folder menu's "Apply preset to folder…"."""
        folder = Path(folder)
        if self._batch.running or not folder.is_dir():
            return
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            here = photolib.scan_photos(folder)
            below = photolib.scan_photos(folder, recursive=True)
        finally:
            QGuiApplication.restoreOverrideCursor()
        if not below:
            self._tell(f"There are no photos in “{folder.name or folder}”.")
            return
        title = f"Apply a preset to the {len(here)} photos in “{folder.name or folder}”"
        sample = (here or below)[0].path
        picked = self._run_apply_dialog(title, self._library.entries, sample, (len(here), len(below)))
        if picked is None:
            return
        entry, include = picked
        self._start(entry, [p.path for p in (below if include else here)])
