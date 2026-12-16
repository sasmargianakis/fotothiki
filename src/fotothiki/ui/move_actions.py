"""Move photos to another folder: Cut and Paste, drag and drop, and Undo.

A move never changes a file's contents, only its folder (see ``core/move.py`` for the rules). Within one drive
it is instant and runs right here; to another drive every file is copied, checked and only then removed from
where it was, so that runs on a worker thread with progress and Cancel. The cut list lives in ``AppState`` so
the grid can dim the photos; this class does the work and keeps the last result for Undo.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QMessageBox, QWidget

from .. import APP_NAME
from ..backup import BackupManager
from ..catalog import PhotoCatalog
from ..core import cloud, folders, move, rename
from ..editing import EditSession
from ..foldersizes import FolderSizes
from ..relay_guard import RelayGuard
from ..state import AppState
from .folder_dialogs import make_name_dialog

_NAMES_SHOWN = 5
SHUTDOWN_WAIT = 20.0


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def paste_key_text() -> str:
    return "⌘V" if sys.platform == "darwin" else "Ctrl+V"


@dataclass
class Report:
    """What the last move did: shown in the bar and kept for Undo."""

    moved: list[move.Step]
    renamed: int
    folder: Path | None        # where the photos went (or, after Undo, where they were)
    label: str                 # that folder as the bar names it: "Trips / Holiday2026"
    undone: bool = False       # this report is itself an Undo: "Moved back N photos", nothing to undo
    old_folder: Path | None = None  # a moved folder (instead of photos): where it was ...
    new_folder: Path | None = None  # ... and where it is now (``folder`` is the same as this one)
    rename_base: str = ""      # a renamed photo (instead of a move): the base name its files now have

    @property
    def count(self) -> int:
        return len(self.moved)

    @property
    def is_folder(self) -> bool:
        return self.new_folder is not None

    @property
    def is_rename(self) -> bool:
        return bool(self.rename_base)


@dataclass
class _Job:
    undo: bool
    paste: bool
    folder: Path | None
    total: int
    source: Path | None = None   # a folder move (instead of photos): the folder and where it goes
    target: Path | None = None


class _Relay(QObject):
    progress = Signal(int, int)
    done = Signal(object)  # MoveResult


class MoveActions(QObject):
    changed = Signal()      # the mode, the progress or the report changed: the bar looks again
    finished = Signal(object)  # Report, after a move or an Undo that moved something

    def __init__(self, state: AppState, catalog: PhotoCatalog, session: EditSession, sizes: FolderSizes,
                 window: QWidget, backup: BackupManager | None = None, people=None, tags=None):
        super().__init__(window)
        self._backup = backup
        self._people = people  # PeopleManager | None: told where moved photos went, so their faces follow
        self._tags = tags  # TagManager | None: likewise for their tags
        self._state = state
        self._catalog = catalog
        self._session = session
        self._sizes = sizes
        self._window = window
        self._job: _Job | None = None
        self._report: Report | None = None
        self._progress = (0, 0)
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.progress.connect(self._on_progress)
        self._relay.done.connect(self._on_done)

        self._cut_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Cut), window,
                                       activated=self.cut_shown_or_selected)
        self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), window, activated=self._escape)
        self._undo_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Undo), window,
                                        activated=self.undo_last)
        self._rename_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F2), window, activated=self.rename_shown_or_selected)
        for shortcut in (self._cut_shortcut, self._esc_shortcut, self._undo_shortcut, self._rename_shortcut):
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        state.cropModeChanged.connect(lambda _on: self._enable_keys())
        state.removeModeChanged.connect(lambda _on: self._enable_keys())
        state.viewModeChanged.connect(lambda _m: self._enable_keys())
        state.pageChanged.connect(lambda _p: self._enable_keys())
        state.cutChanged.connect(self._on_cut_changed)
        state.folderChanged.connect(self._on_folder_changed)
        state.folderMoved.connect(self._on_folder_moved)
        self._enable_keys()

    # ---- keys -----------------------------------------------------------------------------------
    def _enable_keys(self) -> None:
        state = self._state
        # While the crop or Remove tool is open the keys are not ours (see TrashActions).
        self._cut_shortcut.setEnabled(not (state.crop_mode or state.remove_mode))
        self._rename_shortcut.setEnabled(not (state.crop_mode or state.remove_mode))
        # Esc belongs to full view, the tools and the single view when one of them is open; only the grid's
        # Esc is ours, and only while a cut waits.
        self._esc_shortcut.setEnabled(bool(state.cut_paths or state.cut_folder) and state.page == "library"
                                      and state.view_mode == "grid" and self._job is None)
        self._undo_shortcut.setEnabled(self.can_undo)

    def _on_folder_changed(self, folder: Path | None) -> None:
        """The result of a move belongs to where it was done: opening another folder closes it (and its Undo).
        "Show" opens the folder the photos went to, which keeps it. A waiting cut stays, to be pasted there."""
        report = self._report
        if report is not None and self._job is None and folder != report.folder:
            self.forget_report()

    def _on_folder_moved(self, _old: Path, _new: Path) -> None:
        """Paths of the last photo move may be inside the folder that was renamed or moved: its Undo is dropped."""
        if self._job is None and self._report is not None and not self._report.is_folder:
            self.forget_report()

    def _on_cut_changed(self) -> None:
        self._enable_keys()
        self.changed.emit()

    @staticmethod
    def _typing() -> bool:
        return isinstance(QApplication.focusWidget(), QLineEdit)  # a text field keeps its own keys

    def _escape(self) -> None:
        if not self._typing():
            self.cancel_cut()

    # ---- what the bar shows ---------------------------------------------------------------------
    @property
    def mode(self) -> str:
        """``"running"`` (a move to another drive), ``"done"``, ``"cut"`` (photos waiting) or ``""``."""
        if self._job is not None:
            return "running"
        if self._report is not None:
            return "done"
        return "cut" if self._state.cut_paths or self._state.cut_folder else ""

    @property
    def cut_count(self) -> int:
        return len(self._state.cut_paths)

    @property
    def cut_folder(self) -> Path | None:
        return self._state.cut_folder

    @property
    def moving_folder(self) -> Path | None:
        """The folder that is being moved to another drive, else None."""
        return self._job.source if self._job is not None else None

    @property
    def report(self) -> Report | None:
        return self._report

    @property
    def progress(self) -> tuple[int, int]:
        return self._progress

    @property
    def busy(self) -> bool:
        return self._job is not None

    @property
    def can_undo(self) -> bool:
        return (self._job is None and self._report is not None and not self._report.undone
                and (bool(self._report.moved) or self._report.is_folder))

    def forget_report(self) -> None:
        """The bar's close button: the result is dropped, and with it Undo."""
        if self._report is not None:
            self._report = None
            self._enable_keys()
            self.changed.emit()

    def cancel(self) -> None:
        """The bar's Cancel button: stop the move that runs, else drop the cut."""
        if self._job is not None:
            self._cancel.set()
        else:
            self.cancel_cut()

    # ---- dialogs (tests replace this) -----------------------------------------------------------
    def _tell(self, text: str, info: str) -> None:
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(text)
        box.setInformativeText(info)
        box.addButton("OK", QMessageBox.ButtonRole.AcceptRole)
        box.exec()

    # ---- cut ------------------------------------------------------------------------------------
    def cut_shown_or_selected(self) -> None:
        """Ctrl+X: the photo in the single view, else the selected photos of the grid."""
        state = self._state
        if state.page != "library" or state.crop_mode or state.remove_mode or self._typing():
            return
        if state.view_mode == "single":
            paths = [state.current_photo] if state.current_photo is not None else []
        else:
            paths = state.selection
        self.cut(paths)

    def cut_selection(self) -> None:
        """The grid's "Cut": the selected photos."""
        self.cut(self._state.selection)

    def _refused(self, paths, verb: str, into: Path | None = None) -> bool:
        """True (and says why) when photos or folders that are on the storage only would be changed."""
        text, more = cloud.refusal(paths, verb, into)
        if text:
            self._tell(text, more)
        return bool(text)

    def cut(self, paths: list[Path]) -> None:
        """Mark ``paths`` to be moved by the next Paste. Cutting again replaces the cut."""
        paths = [Path(p) for p in paths]
        if not paths or self._job is not None or self._refused(paths, "moved"):
            return
        self._report = None  # the last result is gone with the next cut (and so is its Undo)
        self._state.set_cut(paths)
        self._enable_keys()
        self.changed.emit()

    def cut_folder_at(self, folder: Path) -> None:
        """The folder tree's "Cut folder": mark a folder to be moved by the next Paste. Not a mapped folder."""
        folder = Path(folder)
        if (self._job is not None or folder in self._state.roots or not self._state.folder_available(folder)
                or not folder.is_dir() or self._refused([folder], "moved")):
            return
        self._report = None
        self._state.set_cut_folder(folder)
        self._enable_keys()
        self.changed.emit()

    def cancel_cut(self) -> None:
        if self._job is None:
            self._state.set_cut([])
            self._state.set_cut_folder(None)

    # ---- paste and drop -------------------------------------------------------------------------
    def paste_problem(self, folder: Path) -> str:
        """Why the cut folder cannot go into ``folder`` ("" when it can)."""
        cut = self._state.cut_folder
        if cut is None:
            return ""
        if not self._state.folder_available(folder):
            return "That drive is not connected."
        return folders.move_problem(cut, folder)

    def can_paste_into(self, folder: Path) -> bool:
        """Paste is possible when photos are cut and at least one is not in ``folder`` already, or when a
        folder is cut and may go into ``folder``."""
        if self._job is not None:
            return False
        if self._state.cut_folder is not None:
            return not self.paste_problem(folder)
        cut = self._state.cut_paths
        return bool(cut) and any(p.parent != folder for p in cut)

    def paste_into_open(self) -> None:
        """Ctrl+V while a cut waits: into the folder that is open."""
        if self._state.folder is not None:  # (the window's Ctrl+V already leaves a text field alone)
            self.paste_into(self._state.folder)

    def paste_into(self, folder: Path) -> None:
        folder = Path(folder)
        if self._state.cut_folder is not None:
            self._start_folder(self._state.cut_folder, folder)
        else:
            self._start(self._state.cut_paths, folder, paste=True)

    def move_to(self, paths: list[Path], folder: Path) -> None:
        """Drag and drop: move ``paths`` into ``folder``."""
        self._start([Path(p) for p in paths], Path(folder), paste=False)

    def _ask_new_folder_name(self, parent: Path, count: int) -> str | None:
        """Ask for the name of the new folder in ``parent`` for ``count`` photos; None when cancelled. (Tests replace this.)"""
        state = self._state
        shown = state.root_display(parent) if parent in state.roots else (parent.name or str(parent))
        dialog = make_name_dialog("Move to new folder", f"New folder in “{shown}” for {_plural(count, 'photo')}:",
                                  folders.free_name(parent, folders.NEW_FOLDER_NAME),
                                  lambda n: folders.new_problem(parent, n), "Create and move", self._window)
        try:
            return dialog.name() if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def _location_label(self, folder: Path) -> str:
        return self.folder_label(folder).replace(" / ", " › ")

    def _location_problem(self, folder: Path) -> str:
        """Why a new folder cannot be made in ``folder`` (it is not in a mapped folder, or the drive is away); or ""."""
        state = self._state
        if not any(folder == root or root in folder.parents for root in state.roots):
            return "Choose a folder that is inside one of the folders Fotothiki shows."
        if not state.folder_available(folder) or not folder.is_dir():
            return "That folder is not available."
        return ""

    def _first_parent(self) -> Path | None:
        """Where a new folder for a person's photos starts: the open folder, else the first mapped folder in reach."""
        state = self._state
        if state.folder is not None:
            return state.folder if state.folder_available(state.folder) else None
        return next((root for root in state.roots if state.folder_available(root)), None)

    def _ask_new_folder(self, parent: Path, count: int) -> tuple[Path, str] | None:
        """For a person's photos, which come from several folders: ask for the name and where the folder is made
        (starting in ``parent``). None when cancelled. (Tests replace this.)"""
        current = [parent]

        def change() -> str | None:
            chosen = QFileDialog.getExistingDirectory(self._window, "Where should the new folder be made?",
                                                      str(current[0]))
            if not chosen:
                return None
            folder = Path(chosen)
            problem = self._location_problem(folder)
            if problem:
                self._tell("That folder cannot be used.", problem)
                return None
            current[0] = folder
            return self._location_label(folder)

        dialog = make_name_dialog("Move to new folder", f"New folder for {_plural(count, 'photo')}:",
                                  folders.free_name(parent, folders.NEW_FOLDER_NAME),
                                  lambda n: folders.new_problem(current[0], n), "Create and move", self._window,
                                  location=self._location_label(parent), change_location=change)
        try:
            return (current[0], dialog.name()) if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def move_selection_to_new_folder(self) -> None:
        """The grid's "Move to new folder…": make a folder in the open folder and move the selection into it."""
        state = self._state
        paths = [Path(p) for p in state.selection]
        listing = self._catalog.listing  # a person's or a tag's photos: they come from several folders
        parent = self._first_parent() if listing else state.folder
        if self._job is not None or not paths or parent is None or not state.folder_available(parent):
            return
        if listing:
            asked = self._ask_new_folder(parent, len(paths))
            if asked is None:
                return
            parent, name = asked
        else:
            name = self._ask_new_folder_name(parent, len(paths))
            if name is None:
                return
        try:
            new = folders.new_folder(parent, name)
        except (OSError, ValueError) as exc:
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            self._tell(f"The folder {name} could not be made.", why)
            return
        state.foldersChanged.emit()
        self._start(paths, new, paste=False)

    def undo_last(self) -> None:
        if not self.can_undo:
            return
        report = self._report
        assert report is not None
        if report.is_folder:
            assert report.old_folder is not None and report.new_folder is not None
            self._run_folder(_Job(undo=True, paste=False, folder=report.old_folder, total=0,
                                  source=report.new_folder, target=report.old_folder))
            return
        steps = move.undo_steps(report.moved)
        if report.is_rename:
            self._rename_steps(steps, report.rename_base, folder=report.folder, undo=True)
            return
        self._run(steps, _Job(undo=True, paste=False, folder=steps[0].target.parent if steps else None,
                              total=len(steps)))

    # ---- rename one photo -----------------------------------------------------------------------
    def can_rename(self) -> bool:
        """F2 and the menu's Rename…: one photo in the grid, or the open one, and nothing else going on."""
        return self._rename_target() is not None

    def _rename_target(self) -> Path | None:
        state = self._state
        if self._job is not None or state.page != "library" or state.crop_mode or state.remove_mode:
            return None
        if state.view_mode == "single":
            return state.current_photo
        selection = state.selection
        return selection[0] if len(selection) == 1 else None

    def rename_shown_or_selected(self) -> None:
        """F2: rename the open photo, or the one selected photo of the grid."""
        if not self._typing():
            self.rename_selected()

    def rename_selected(self) -> None:
        """The grid's "Rename…": the one selected photo (or the open one)."""
        self.rename_photo(self._rename_target())

    def make_rename_dialog(self, photo: Path):
        """The Rename photo dialog for ``photo`` (the screenshot script builds it through here too)."""
        base = move.base_name(photo)

        def files(name: str) -> list[str]:
            return [f"{s.source.name} → {s.target.name}" for s in rename.plan_rename(photo, name)]

        return make_name_dialog("Rename photo", f"Rename “{photo.name}” to:", base,
                                lambda n: rename.problem(photo, n), "Rename", self._window,
                                photo.name[len(base):], files)

    def _ask_rename(self, photo: Path) -> str | None:
        """Ask for the photo's new base name; None when cancelled. (Tests replace this.)"""
        dialog = self.make_rename_dialog(photo)
        try:
            return dialog.name().strip() if dialog.exec() == dialog.DialogCode.Accepted else None
        finally:
            dialog.deleteLater()

    def rename_photo(self, photo: Path | None) -> None:
        """Ask for a new name for ``photo`` (and its partners), then rename them."""
        if photo is None or self._job is not None or self._refused([photo], "renamed") or not Path(photo).is_file():
            return
        photo = Path(photo)
        name = self._ask_rename(photo)
        if name is None or rename.problem(photo, name):
            return
        self._rename_steps(rename.plan_rename(photo, name), name, folder=photo.parent, undo=False)

    def _rename_steps(self, steps: list[move.Step], base: str, folder: Path | None, undo: bool) -> None:
        if not steps:
            return
        self._session.flush()  # a pending edit is written to its sidecar before the sidecar is renamed
        try:
            rename.run(steps)
        except OSError as exc:
            why = exc.strerror or str(exc)
            self._tell("The photo could not be renamed.", f"{why}\n\nEverything is still named as it was.")
            return
        state = self._state
        mapping = {s.source: s.target for s in steps}
        if self._people is not None:
            self._people.photos_moved(list(mapping.items()))
        if self._tags is not None:
            self._tags.photos_moved(list(mapping.items()))
        if any(p in mapping for p in state.cut_paths):
            state.set_cut([mapping.get(p, p) for p in state.cut_paths])
        if state.view_mode == "single" and state.current_photo in mapping:
            state.open_photo(mapping[state.current_photo])  # the edit session follows (flushed above)
        else:
            state.set_selection([mapping.get(p, p) for p in state.selection])
        state.refresh_folders()
        self._report = Report(steps, 0, folder, "", undone=undo, rename_base=base)
        self._enable_keys()
        self.changed.emit()
        self.finished.emit(self._report)

    # ---- running --------------------------------------------------------------------------------
    def _start(self, paths: list[Path], folder: Path, paste: bool) -> None:
        if not paths or self._job is not None or self._refused(paths, "moved", into=folder):
            return
        if not self._state.folder_available(folder) or not folder.is_dir():
            return
        self._session.flush()  # so a pending edit is written before its sidecar moves, not after
        steps = move.plan_move(paths, folder)
        if not steps:
            return
        self._run(steps, _Job(undo=False, paste=paste, folder=folder, total=len(steps)))

    @staticmethod
    def _same_device(steps: list[move.Step]) -> bool:
        """True when every file stays on one drive, so the move is a rename and takes no time."""
        try:
            return len({os.stat(s.source.parent).st_dev for s in steps}
                       | {os.stat(s.target.parent).st_dev for s in steps}) == 1
        except OSError:
            return False

    def _run(self, steps: list[move.Step], job: _Job) -> None:
        self._job = job
        self._progress = (0, job.total)
        self._cancel.clear()
        self._enable_keys()
        if self._same_device(steps):
            self._finish(move.run(steps))
            return
        self.changed.emit()
        guard = self._guard
        cancel = self._cancel

        def work() -> None:
            result = move.run(steps, cancel.is_set, lambda done, total: guard.emit("progress", done, total))
            guard.emit("done", result)

        self._thread = threading.Thread(target=work, name="fotothiki-move", daemon=True)
        self._thread.start()

    # ---- moving a folder ------------------------------------------------------------------------
    def _start_folder(self, folder: Path, destination: Path) -> None:
        if self._job is not None or self._refused([folder], "moved", into=destination):
            return
        if not folder.is_dir() or not destination.is_dir():
            return
        if folder in self._state.roots or self.paste_problem(destination):
            return
        self._run_folder(_Job(undo=False, paste=True, folder=destination, total=0, source=folder,
                              target=folders.move_target(folder, destination)))

    def _run_folder(self, job: _Job) -> None:
        source, target = job.source, job.target
        assert source is not None and target is not None
        state = self._state
        self._session.flush()  # a pending edit is written to its sidecar before the folder moves
        if state.view_mode == "single" and state.current_photo is not None and source in state.current_photo.parents:
            state.show_grid()
        self._job = job
        self._progress = (0, 0)
        self._cancel.clear()
        self._enable_keys()
        if folders.same_drive(source, target.parent):
            self._finish_folder(folders.move_folder(source, target))
            return
        self.changed.emit()
        guard = self._guard
        cancel = self._cancel

        def work() -> None:
            guard.emit("progress", 0, folders.count_files(source))
            result = folders.move_folder(source, target, cancel.is_set,
                                         lambda done, total: guard.emit("progress", done, total))
            guard.emit("done", result)

        self._thread = threading.Thread(target=work, name="fotothiki-move-folder", daemon=True)
        self._thread.start()

    def _finish_folder(self, result: folders.FolderMoveResult) -> None:
        job, self._job = self._job, None
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(1.0)
        assert job is not None
        old = result.source
        state = self._state
        self._report = None
        if result.moved:
            new = result.target
            assert new is not None
            if job.paste:
                state.set_cut_folder(None)  # used up
            if self._backup is not None:
                self._backup.folder_moved(old, new)
            state.folder_moved(old, new)
            folder = state.folder
            if state.include_subfolders and folder is not None and any(
                    folder == p or folder in p.parents for p in (old, new)):
                state.refresh_folders()  # the photos of the folder it left or came into change
            label = self.folder_label(job.folder) if job.folder is not None and not job.undo else ""
            self._report = Report([], 0, new, label, undone=job.undo, old_folder=old, new_folder=new)
        self._sizes.recount()
        self._enable_keys()
        self.changed.emit()
        if self._report is not None:
            self.finished.emit(self._report)
        name = old.name
        if result.error:
            self._tell(f"The folder {name} could not be moved.", f"{result.error}\n\nIt is still where it was.")
        elif result.left_behind:
            self._tell(f"The folder {name} was moved, but part of the old copy could not be removed.",
                       f"What is left is in {old}. You can delete it yourself.")

    def _on_progress(self, done: int, total: int) -> None:
        self._progress = (done, total)
        self.changed.emit()

    def _on_done(self, result) -> None:
        if isinstance(result, folders.FolderMoveResult):
            self._finish_folder(result)
        else:
            self._finish(result)

    def _finish(self, result: move.MoveResult) -> None:
        job, self._job = self._job, None
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(1.0)
        assert job is not None
        moved = result.moved
        # a photo that moved without its edits keeps its faces and tags in the file left behind
        linked = [(s.source, s.target) for s in moved if s not in {d.step for d in result.detached}]
        if linked and self._people is not None:
            self._people.photos_moved(linked)
        if linked and self._tags is not None:
            self._tags.photos_moved(linked)
        if moved:
            self._apply(moved)
        state = self._state
        if job.paste and not result.failed and not result.cancelled and not result.retry:
            state.set_cut([])  # used up
        elif moved and state.cut_paths:  # what did not move (failed, cancelled) stays cut, to paste again
            gone = {s.source for s in moved}
            pending = [p for p in state.cut_paths if p not in gone]
            if job.paste:
                pending.extend(result.retry)
            state.set_cut(pending)
        self._report = None
        if moved:
            folder = job.folder
            self._report = Report(moved, result.renamed, folder, self.folder_label(folder) if folder else "",
                                  undone=job.undo)
        self._sizes.recount()
        self._enable_keys()
        self.changed.emit()
        if self._report is not None:
            self.finished.emit(self._report)
        if result.detached:
            lines = [f"{d.step.target.name} is now in {d.step.target.parent}. Its edits file is still at "
                     f"{d.sidecar}. ({d.why})" for d in result.detached[:_NAMES_SHOWN]]
            if len(result.detached) > _NAMES_SHOWN:
                lines.append(f"and {len(result.detached) - _NAMES_SHOWN} more")
            self._tell(f"{_plural(len(result.detached), 'photo')} moved without its edits.",
                       "\n\n".join(lines) + "\n\nUndo brings the photo back to its edits.")
        if result.retry and not result.failed:
            self._tell("Some partners could not be moved back together.",
                       "These files stayed in the source folder.\n\n" + ", ".join(p.name for p in result.retry[:_NAMES_SHOWN]))
        if result.failed:
            failed = [path for path, _why in result.failed]
            shown = ", ".join(p.name for p in failed[:_NAMES_SHOWN])
            if len(failed) > _NAMES_SHOWN:
                shown += f" and {len(failed) - _NAMES_SHOWN} more"
            info = f"{shown}\n\nThey are still where they were."
            if result.retry:
                info += "\n\nSome partners could not be moved back and are still at the destination."
            edits = [f"{path.name}: {why}" for path, why in result.failed[:_NAMES_SHOWN]
                     if why.startswith("its edits")]
            if edits:
                info += "\n\n" + "\n".join(edits)
            self._tell(f"{_plural(len(failed), 'photo')} could not be moved.", info)

    def folder_label(self, folder: Path) -> str:
        """``folder`` as the bar names it: its path below its mapped folder, parts joined by " / "."""
        for root in self._state.roots:
            if folder == root:
                return self._state.root_display(root)
            if root in folder.parents:
                return " / ".join(folder.relative_to(root).parts)
        return folder.name or str(folder)

    # ---- after a move: the grid and the selection ------------------------------------------------
    def _apply(self, moved: list[move.Step]) -> None:
        state, catalog = self._state, self._catalog
        if catalog.listing:
            # a person's or a tag's photos are listed again by the catalog (the managers know where they went)
            where = {s.source: s.target for s in moved}
            if state.view_mode == "single":
                if state.current_photo in where:
                    state.open_photo(where[state.current_photo])
            else:
                state.set_selection(list(where.values()))
            return
        folder = state.folder
        if folder is None:
            return

        def inside(path: Path) -> bool:
            return path.parent == folder or (state.include_subfolders and folder in path.parents)

        arrived = [s.target for s in moved if inside(s.target)]
        if arrived:
            if state.view_mode == "grid":
                state.set_selection(arrived)  # kept across the re-read, so the pasted photos are selected
            state.refresh_folders()
            return
        here = {p.path for p in catalog.all_photos}
        left = [s.source for s in moved if s.source in here]
        if left:
            neighbour = self._neighbour_finder(left)(set(left))
            self._after_photos(left, neighbour)

    def _neighbour_finder(self, paths: list[Path]):
        """A function that, given the paths that went, says which photo to show next: the first one after
        the first photo that went, or the one before it when that was the last (as after Delete)."""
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

    # ---- shutdown -------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Stop a running move (the file being copied finishes or is cleaned up) and wait for it."""
        self._cancel.set()
        thread = self._thread
        if thread is not None:
            thread.join(SHUTDOWN_WAIT)
        self._guard.close()
