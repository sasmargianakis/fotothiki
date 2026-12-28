"""The kept Lightroom presets as the screens see them: the list, importing on a worker thread, deleting with Undo.

Shared like ``EditSession``: the Presets panel and the Apply dialogs read ``entries`` and listen to ``changed``;
the actions (``ui/presets_actions.py``) start imports and deletes. The files themselves are handled by
``core/lrpresets``; nothing here touches a photo.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .core import lrpresets
from .core.lrpresets import Entry, ImportReport


@dataclass
class DeletedPresets:
    """What a delete took away, with the bytes of each file so Undo can write them back."""

    files: list[tuple[Entry, bytes]]

    @property
    def count(self) -> int:
        return len(self.files)


class _Relay(QObject):
    progressed = Signal(int, int)  # run serial, files looked at
    finished = Signal(int, object)  # run serial, ImportReport


class _ImportTask(QRunnable):
    def __init__(self, relay: _Relay, serial: int, sources: list[Path], stop: threading.Event):
        super().__init__()
        self.setAutoDelete(True)
        self._relay, self._serial, self._sources, self._stop = relay, serial, sources, stop

    def run(self) -> None:
        report = ImportReport()
        try:
            report = lrpresets.import_from(
                self._sources,
                progress=lambda n: self._relay.progressed.emit(self._serial, n),
                cancelled=self._stop.is_set,
            )
        except Exception as exc:  # import_from does not raise for a bad source; this is for the unforeseen
            report.errors.append(f"Importing stopped: {exc}")
        finally:
            self._relay.finished.emit(self._serial, report)


class PresetLibrary(QObject):
    changed = Signal()                 # the list of kept presets changed (import, delete, undo)
    importStarted = Signal()
    importProgressed = Signal(int)     # files looked at so far
    importFinished = Signal(object)    # ImportReport
    deleted = Signal(object)           # DeletedPresets: what a delete took away (Undo is ``restore``)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._entries: list[Entry] = []
        self._loaded = False
        self._relay = _Relay(self)
        self._relay.progressed.connect(self._on_progress)
        self._relay.finished.connect(self._on_finished)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._serial = 0
        self._stop = threading.Event()
        self._importing = False

    # ---- the list ------------------------------------------------------------------------------
    @property
    def entries(self) -> list[Entry]:
        if not self._loaded:
            self.refresh(announce=False)
        return self._entries

    def refresh(self, announce: bool = True) -> None:
        """Read the library folders again (cheap: only the folders are listed, not the files)."""
        self._entries = lrpresets.list_presets()
        self._loaded = True
        if announce:
            self.changed.emit()

    def groups(self) -> dict[str, list[Entry]]:
        return lrpresets.groups(self.entries)

    # ---- import --------------------------------------------------------------------------------
    @property
    def importing(self) -> bool:
        return self._importing

    def start_import(self, sources: list[Path]) -> bool:
        """Read ``sources`` (files, folders, archives) on a worker thread. False when nothing was started."""
        sources = [Path(s) for s in sources]
        if self._importing or not sources:
            return False
        self._serial += 1
        self._stop = threading.Event()
        self._importing = True
        self.importStarted.emit()
        self._pool.start(_ImportTask(self._relay, self._serial, sources, self._stop))
        return True

    def cancel_import(self) -> None:
        """Stop after the file being read; what was kept before stays."""
        self._stop.set()

    def _on_progress(self, serial: int, seen: int) -> None:
        if serial == self._serial and self._importing:
            self.importProgressed.emit(seen)

    def _on_finished(self, serial: int, report: ImportReport) -> None:
        if serial != self._serial or not self._importing:
            return
        self._importing = False
        self.refresh()
        self.importFinished.emit(report)

    # ---- delete ----------------------------------------------------------------------------------
    def delete(self, entries: list[Entry]) -> DeletedPresets:
        """Remove these presets, keeping their bytes in memory for :meth:`restore`."""
        kept: list[tuple[Entry, bytes]] = []
        for entry in entries:
            try:
                kept.append((entry, entry.path.read_bytes()))
            except OSError:
                continue
        lrpresets.delete([entry for entry, _ in kept])
        self.refresh()
        result = DeletedPresets(kept)
        self.deleted.emit(result)
        return result

    def restore(self, deleted: DeletedPresets) -> int:
        """Write the deleted files back (a file that is there again meanwhile is left alone). Returns how many."""
        back = 0
        for entry, data in deleted.files:
            try:
                entry.path.parent.mkdir(parents=True, exist_ok=True)
                if entry.path.exists():
                    continue
                entry.path.write_bytes(data)
                back += 1
            except OSError:
                continue
        self.refresh()
        return back

    def shutdown(self) -> None:
        self._stop.set()
        self._serial += 1
        self._importing = False
        self._pool.waitForDone(5000)
