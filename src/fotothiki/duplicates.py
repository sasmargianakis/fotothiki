"""The one object the Duplicates page talks to.

It looks for duplicates below a folder on a worker thread (``core.duplicates.find_in_tree``) and hands the
results over folder by folder, keeps the marks of what is to go to the Trash (``core.dupmarks.Marks``), and
does the moving to the Trash in small batches from a timer on the GUI thread, so the window stays alive and
the move can be stopped. Photos only ever go to the Trash, with their edits file, as Delete does.
"""

from __future__ import annotations

import os
import stat
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from . import trash as trashmod
from .core import duplicates as dup
from .core.dupmarks import Marks, Row
from .core.library import PhotoInfo
from .relay_guard import RelayGuard
from .state import AppState

SHUTDOWN_WAIT = 5.0
MOVE_SLICE_S = 0.03  # a batch of moves lasts about this long before the window gets the keyboard and mouse back
MOVE_SLICE_MAX = 25


class _Relay(QObject):
    batch = Signal(int, object, object)  # run, groups, {path: (width, height)}
    progress = Signal(int, int, int)  # run, folders done, folders in all
    finished = Signal(int, bool)  # run, an error ended it before the last folder


class DuplicateManager(QObject):
    scanStarted = Signal()
    rowsAdded = Signal()  # a folder's results arrived
    progressChanged = Signal()
    scanFinished = Signal()  # finished or stopped
    marksChanged = Signal()  # a mark was changed (by the user)
    moveStarted = Signal()
    moveProgress = Signal(int, int)  # photos worked through, photos
    rowsRemoved = Signal()  # rows went off the page after a move
    moveFinished = Signal(int, object)  # photos moved to the Trash, [Path] that could not be
    photosGone = Signal(object)  # [Path] that are no longer in their folder: the catalog and sizes should know

    def __init__(self, state: AppState | None = None, parent: QObject | None = None, cache_factory=dup.MetaCache):
        super().__init__(parent)
        self._cache_factory = cache_factory
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.batch.connect(self._on_batch)
        self._relay.progress.connect(self._on_progress)
        self._relay.finished.connect(self._on_finished)
        self.marks = Marks()
        self.folder: Path | None = None
        self._run = 0
        self._cancel: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._scanning = False
        self._scan_failed = False
        self._done = 0
        self._total = 0
        self._dims: dict[Path, tuple[int, int]] = {}
        self._queue: list[PhotoInfo] = []
        self._moving = False
        self._stop = False
        self._moved: list[Path] = []
        self._vanished: list[Path] = []
        self._changed: list[Path] = []
        self._failed: list[Path] = []
        self.sidecars_left: list[Path] = []  # photos that went to the Trash while their edits file could not
        self._keepers: dict[Path, tuple[list[PhotoInfo], bool]] = {}
        self._processed = 0
        self._to_move = 0
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._step)
        if state is not None:
            state.duplicatesRequested.connect(self.start)

    # ---- state for the page ---------------------------------------------------------------------
    @property
    def scanning(self) -> bool:
        return self._scanning

    @property
    def scan_failed(self) -> bool:
        """The last scan was ended by an error, so folders may be missing from what the page shows."""
        return self._scan_failed

    @property
    def moving(self) -> bool:
        return self._moving

    @property
    def folders_done(self) -> int:
        return self._done

    @property
    def folders_total(self) -> int:
        return self._total

    def dims(self, photo: PhotoInfo) -> tuple[int, int] | None:
        return self._dims.get(photo.path)

    # ---- looking --------------------------------------------------------------------------------
    def start(self, folder: Path) -> None:
        """Look through ``folder`` and everything below it. A scan that is running is stopped first; while photos
        are being moved to the Trash nothing new starts."""
        if self._moving:
            return
        self._stop_scan()
        self._run += 1
        run = self._run
        self.folder = Path(folder)
        self.marks = Marks()
        self._dims = {}
        self._done = self._total = 0
        self._scanning = True
        self._scan_failed = False
        cancel = threading.Event()
        self._cancel = cancel
        self.scanStarted.emit()
        thread = threading.Thread(target=self._work, args=(run, self.folder, cancel), name="fotothiki-duplicates",
                                  daemon=True)
        self._thread = thread
        thread.start()

    def _stop_scan(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        self._scanning = False

    def stop_scan(self) -> None:
        """Stop looking; what was found stays."""
        if self._scanning:
            self._stop_scan()
            self.scanFinished.emit()

    def _work(self, run: int, folder: Path, cancel: threading.Event) -> None:
        cache = None
        failed = False
        try:
            cache = self._cache_factory()

            def progress(_folder: Path, done: int, total: int) -> None:
                self._guard.emit("progress", run, done, total)

            for _found, groups in dup.find_in_tree(folder, cache=cache, progress=progress, cancelled=cancel.is_set):
                if not groups:
                    continue
                dims: dict[Path, tuple[int, int]] = {}
                for group in groups:
                    for photo in (group.original, *(c.photo for c in group.copies)):
                        meta = cache.get_meta(photo) if cache is not None else None
                        meta = meta or dup.read_meta(photo.path)
                        if meta.width and meta.height:
                            dims[photo.path] = (meta.width, meta.height)
                self._guard.emit("batch", run, groups, dims)
        except Exception:  # noqa: BLE001 - whatever was found stays, and the page says the search did not finish
            failed = True
            traceback.print_exc()
        finally:
            if cache is not None:
                try:
                    cache.close()
                except Exception:  # noqa: BLE001
                    pass
            self._guard.emit("finished", run, failed)

    def _on_batch(self, run: int, groups, dims) -> None:
        if run != self._run:
            return
        self._dims.update(dims)
        self.marks.add_groups(groups)
        self.rowsAdded.emit()

    def _on_progress(self, run: int, done: int, total: int) -> None:
        if run != self._run:
            return
        self._done, self._total = done, total
        self.progressChanged.emit()

    def _on_finished(self, run: int, failed: bool) -> None:
        if run != self._run or not self._scanning:
            return
        self._scanning = False
        self._scan_failed = failed
        self.scanFinished.emit()

    def wait_for_scan(self, timeout: float = SHUTDOWN_WAIT) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    # ---- marks ----------------------------------------------------------------------------------
    def choose(self, key: str, choice: str) -> None:
        self.marks.apply_choice(key, choice)
        self.marksChanged.emit()

    def click(self, row: Row, side: str) -> None:
        if not self._moving and self.marks.click(row, side):
            self.marksChanged.emit()

    def restore(self, row: Row, sides: tuple[bool, bool]) -> None:
        if not self._moving and self.marks.set_sides(row, *sides):
            self.marksChanged.emit()

    def keep_only(self, row: Row, side: str) -> None:
        if not self._moving and self.marks.keep_only(row, side):
            self.marksChanged.emit()

    def keep_both(self, row: Row) -> None:
        if not self._moving and self.marks.keep_both(row):
            self.marksChanged.emit()

    # ---- moving to the Trash --------------------------------------------------------------------
    def move(self, photos: list[PhotoInfo]) -> bool:
        """Start moving ``photos`` to the Trash, a few at a time. False when nothing was started."""
        if self._moving or not photos:
            return False
        self._queue = list(photos)
        self._moving = True
        self._stop = False
        self._moved, self._vanished, self._changed, self._failed = [], [], [], []
        self.sidecars_left = []
        self._keepers = self.marks.keepers(photos)
        self._processed = 0
        self._to_move = len(photos)
        self.moveStarted.emit()
        self.moveProgress.emit(0, self._to_move)
        self._timer.start()
        return True

    def stop_move(self) -> None:
        """Stop after the photo being moved; what was moved stays moved."""
        if self._moving:
            self._stop = True

    def _step(self) -> None:
        deadline = time.monotonic() + MOVE_SLICE_S
        worked = 0
        while self._queue and not self._stop and worked < MOVE_SLICE_MAX and time.monotonic() < deadline:
            self._move_one(self._queue.pop(0))
            worked += 1
        self.moveProgress.emit(self._processed, self._to_move)
        if self._stop or not self._queue:
            self._finish_move()

    def _move_one(self, photo: PhotoInfo) -> None:
        path = photo.path
        self._processed += 1
        try:
            current = os.lstat(path)
        except OSError:
            self._vanished.append(path)  # not there any more: nothing to move, and its row goes
            return
        if (not stat.S_ISREG(current.st_mode) or current.st_size != photo.size
                or current.st_mtime_ns != photo.mtime_ns or not self._keeper_ok(photo, current)):
            # not the file that was scanned, or nothing is left that still matches it: left alone, row goes
            self._changed.append(path)
            return
        if trashmod.move_to_trash(path):
            self._moved.append(path)
            if not trashmod.trash_sidecar(path):
                self.sidecars_left.append(path)
        else:
            self._failed.append(path)

    def _keeper_ok(self, photo: PhotoInfo, current: os.stat_result) -> bool:
        """A keeper must survive moving the marked photo. Never follow a link to prove that it will."""
        keepers, identical = self._keepers.get(photo.path, ([], False))
        for keeper in keepers:
            try:
                st = os.lstat(keeper.path)
                if not stat.S_ISREG(st.st_mode) or st.st_size != keeper.size or st.st_mtime_ns != keeper.mtime_ns:
                    continue
                if identical:
                    digest = dup._sha1(keeper.path)
                    if digest is None or st.st_size != photo.size or digest != dup._sha1(photo.path):
                        continue
                elif not os.access(keeper.path, os.R_OK):
                    continue
                # Hashing large photos takes time. Either name could now be a link or a different file.
                if os.path.samestat(st, os.lstat(keeper.path)) and os.path.samestat(current, os.lstat(photo.path)):
                    return True
            except OSError:
                continue
        return False

    def _finish_move(self) -> None:
        self._timer.stop()
        self._queue = []
        self._moving = False
        gone = self._moved + self._vanished
        dropped = self.marks.remove_gone(gone + self._changed)
        if gone:
            self.photosGone.emit(gone)
        if dropped:
            self.rowsRemoved.emit()
        self.moveFinished.emit(len(self._moved), list(self._failed))

    # ---- closing --------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Stop looking and moving, and wait a moment for the worker (safe to call twice)."""
        self._timer.stop()
        self._queue = []
        self._moving = False
        self._stop_scan()
        self._guard.close()
        self.wait_for_scan()
