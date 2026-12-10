"""Camera cards: finding them when they are put in, and copying their photos on a worker thread.

``CardMonitor`` looks at every mounted external volume (and again whenever the list of volumes changes) for a
``DCIM`` folder, scans it on a worker thread and keeps the result, so the banner and the Import dialog can show
what is new on the card. ``ImportRunner`` runs one import, so it carries on when the dialog is closed. Neither
touches anything on the card but reads.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .core import importer
from .core.importer import CardFile, ImportPlan, ImportReport, Ledger
from .core.volumes import Volume
from .drives import VolumeMonitor
from .relay_guard import RelayGuard


@dataclass(frozen=True)
class CardInfo:
    volume: Volume
    dcim: Path
    files: tuple[CardFile, ...]  # photos not imported before (by the ledger), oldest first
    skipped: int                 # photos the ledger says were imported before

    @property
    def mount(self) -> Path:
        return self.volume.mount_point

    @property
    def label(self) -> str:
        return self.volume.label or self.volume.mount_point.name

    @property
    def first_taken(self) -> datetime | None:
        return self.files[0].taken if self.files else None

    @property
    def last_taken(self) -> datetime | None:
        return self.files[-1].taken if self.files else None


class _CardRelay(QObject):
    """Lives on the GUI thread; the scan threads emit, Qt queues the call to the GUI thread."""

    scanned = Signal(object, object, bool)  # Volume, CardInfo | None, announce


class CardMonitor(QObject):
    changed = Signal()
    inserted = Signal(object)  # CardInfo: a card with new photos was put in

    def __init__(self, drives: VolumeMonitor, parent: QObject | None = None):
        super().__init__(parent)
        self._drives = drives
        self._cards: dict[Path, CardInfo] = {}
        self._known: set[Path] = set()      # external mount points already looked at
        self._dismissed: set[Path] = set()
        self._pending = 0
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._closed = False
        self._relay = _CardRelay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.scanned.connect(self._on_scanned)
        drives.changed.connect(self.update_from_drives)
        self.update_from_drives()

    # ---- what is there ------------------------------------------------------------------
    @property
    def cards(self) -> list[CardInfo]:
        return sorted(self._cards.values(), key=lambda c: (c.label.lower(), str(c.mount)))

    @property
    def busy(self) -> bool:
        return self._pending > 0

    def card_at(self, mount: Path) -> CardInfo | None:
        return self._cards.get(Path(mount))

    def _external(self) -> dict[Path, Volume]:
        return {v.mount_point: v for v in self._drives.volumes if v.external}

    def update_from_drives(self) -> None:
        """Forget cards that are gone (so a card put in again is announced again), look at new volumes."""
        current = self._external()
        changed = False
        for mount in list(self._known - set(current)):
            self._known.discard(mount)
            self._dismissed.discard(mount)
            changed = self._cards.pop(mount, None) is not None or changed
        if changed:
            self.changed.emit()
        for mount, volume in current.items():
            if mount not in self._known:
                self._known.add(mount)
                self._probe(volume, announce=True)

    def refresh(self) -> None:
        """Look at every external volume again (the dialog does this when it opens); nothing is announced."""
        for volume in self._external().values():
            self._probe(volume, announce=False)

    def mark_imported(self, mount: Path, sources: set[Path]) -> None:
        """Right after an import: these files are no longer new, without waiting for the card to be read again."""
        info = self._cards.get(Path(mount))
        if info is None or not sources:
            return
        left = tuple(f for f in info.files if f.path not in sources)
        self._cards[Path(mount)] = CardInfo(info.volume, info.dcim, left, info.skipped + len(info.files) - len(left))
        self.changed.emit()

    def refresh_card(self, mount: Path) -> None:
        volume = self._external().get(Path(mount))
        if volume is not None:
            self._probe(volume, announce=False)

    # ---- dismissing ---------------------------------------------------------------------
    def dismiss(self, mount: Path) -> None:
        """"Not now": no more banner for this card until it is taken out and put in again."""
        self._dismissed.add(Path(mount))
        self.changed.emit()

    def is_dismissed(self, mount: Path) -> bool:
        return Path(mount) in self._dismissed

    # ---- scanning -----------------------------------------------------------------------
    def _probe(self, volume: Volume, announce: bool) -> None:
        if self._closed:
            return
        self._pending += 1
        guard, stop = self._guard, self._stop

        def work() -> None:
            info: CardInfo | None = None
            try:
                dcim = importer.find_dcim(volume.mount_point)
                if dcim is not None:
                    files = importer.scan_card(dcim, stop)
                    new, old = importer.split_imported(files, Ledger())
                    info = CardInfo(volume, dcim, tuple(new), len(old))
            except Exception:  # a card that cannot be read is simply not offered
                info = None
            if stop.is_set():
                return
            guard.emit("scanned", volume, info, announce)

        thread = threading.Thread(target=work, name="fotothiki-card-scan", daemon=True)
        self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        thread.start()

    def _on_scanned(self, volume: Volume, info: CardInfo | None, announce: bool) -> None:
        self._pending = max(0, self._pending - 1)
        if self._closed:
            return
        mount = volume.mount_point
        if mount not in self._known:  # taken out while it was being read
            self.changed.emit()
            return
        if info is None:
            self._cards.pop(mount, None)
        else:
            self._cards[mount] = info
        if info is not None and announce and info.files and mount not in self._dismissed:
            self.inserted.emit(info)
        self.changed.emit()

    def shutdown(self) -> None:
        self._closed = True
        self._guard.close()
        self._stop.set()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=5)


class _RunRelay(QObject):
    progress = Signal(int, int, int, int)  # files done, files total, bytes done, bytes total
    finished = Signal(object)              # ImportReport
    ejected = Signal(bool, str)


class ImportRunner(QObject):
    """One import at a time, on a worker thread of its own."""

    progressChanged = Signal()
    finished = Signal(object)  # ImportReport
    ejectFinished = Signal(bool, str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._eject_thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._running = False
        self._progress = (0, 0, 0, 0)
        self._report: ImportReport | None = None
        self._relay = _RunRelay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.progress.connect(self._on_progress)
        self._relay.finished.connect(self._on_finished)
        self._relay.ejected.connect(self.ejectFinished)

    @property
    def running(self) -> bool:
        return self._running

    @property
    def stopping(self) -> bool:
        return self._running and self._cancel.is_set()

    @property
    def progress(self) -> tuple[int, int, int, int]:
        """``(files done, files total, bytes done, bytes total)`` of the run that is going or went last."""
        return self._progress

    @property
    def report(self) -> ImportReport | None:
        return self._report

    def clear_report(self) -> None:
        if not self._running:
            self._report = None

    def start(self, plan: ImportPlan) -> bool:
        if self._running or plan.count == 0:
            return False
        ledger = Ledger()
        self._cancel.clear()
        self._report = None
        self._running = True
        self._progress = (0, plan.count, 0, plan.size)
        guard, cancel = self._guard, self._cancel

        def work() -> None:
            try:
                report = importer.run_import(
                    plan, ledger,
                    progress=lambda fd, ft, bd, bt, _path: guard.emit("progress", fd, ft, bd, bt),
                    cancel=cancel,
                )
            except BaseException as exc:  # never leave the dialog waiting
                report = ImportReport(failed=[(Path(), str(exc) or type(exc).__name__)], cancelled=cancel.is_set())
            guard.emit("finished", report)

        self._thread = threading.Thread(target=work, name="fotothiki-import", daemon=True)
        self._thread.start()
        self.progressChanged.emit()
        return True

    def cancel(self) -> None:
        if self._running:
            self._cancel.set()
            self.progressChanged.emit()

    def _on_progress(self, files_done: int, files_total: int, bytes_done: int, bytes_total: int) -> None:
        if not self._running:
            return
        self._progress = (files_done, files_total, bytes_done, bytes_total)
        self.progressChanged.emit()

    def _on_finished(self, report: ImportReport) -> None:
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        self._running = False
        self._report = report
        self.finished.emit(report)

    def eject(self, mount: Path) -> None:
        """Unmount the card on a worker thread; ``ejectFinished`` says how it went."""
        guard = self._guard

        def work() -> None:
            try:
                ok, message = importer.eject_card(mount)
            except Exception as exc:
                ok, message = False, str(exc) or type(exc).__name__
            guard.emit("ejected", ok, message)

        self._eject_thread = threading.Thread(target=work, name="fotothiki-eject", daemon=True)
        self._eject_thread.start()

    def shutdown(self) -> None:
        """Stop a running import and wait for the worker (the application is quitting)."""
        self._guard.close()
        if self._thread is not None:
            self._cancel.set()
            self._thread.join()
            self._thread = None
        self._running = False
