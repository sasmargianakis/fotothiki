"""The list of photos the grid shows: scanned off-thread, then filtered and sorted in memory.

It is the open folder's photos, or, while ``AppState.person`` is set, one person's photos from the whole
library or from the open folder and below: first those with a face named as them, then the guesses, best
first. While ``AppState.shown_tags`` is set it is the photos that have all of those tags, from the same
places, sorted and searched like a folder's photos. ``listing`` is True in both cases: the list comes from
several folders.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .core import library
from .core.library import PhotoInfo
from .state import AppState


class _ScanSignals(QObject):
    done = Signal(int, object)  # generation, list[PhotoInfo]


class _ScanTask(QRunnable):
    def __init__(self, generation: int, folder: Path, recursive: bool, signals: _ScanSignals):
        super().__init__()
        self._generation = generation
        self._folder = folder
        self._recursive = recursive
        self._signals = signals

    def run(self) -> None:
        photos = library.scan_photos(self._folder, self._recursive)
        try:
            self._signals.done.emit(self._generation, photos)
        except RuntimeError:  # receiver already deleted during shutdown
            pass


class _PersonTask(QRunnable):
    """Reads size and date of a person's (or a tag's) photos; the ones that are gone from the disk are
    reported."""

    def __init__(self, generation: int, confirmed: list[Path], guesses: list[Path], scope: Path | None,
                 signals: _ScanSignals):
        super().__init__()
        self._generation = generation
        self._confirmed = confirmed
        self._guesses = guesses
        self._scope = scope
        self._signals = signals

    def _infos(self, paths: list[Path], gone: list[Path]) -> list[PhotoInfo]:
        found = []
        for path in paths:
            if self._scope is not None and self._scope != path.parent and self._scope not in path.parents:
                continue
            try:
                st = os.stat(path)
            except FileNotFoundError:
                gone.append(path)
                continue
            except OSError:  # a drive that is away: neither shown nor forgotten
                continue
            found.append(PhotoInfo(path, path.stem, library.format_label(path), st.st_mtime_ns, st.st_size))
        return found

    def run(self) -> None:
        gone: list[Path] = []
        result = (self._infos(self._confirmed, gone), self._infos(self._guesses, gone), gone)
        try:
            self._signals.done.emit(self._generation, result)
        except RuntimeError:  # receiver already deleted during shutdown
            pass


class PhotoCatalog(QObject):
    changed = Signal()

    def __init__(self, state: AppState, parent: QObject | None = None, people=None, tags=None):
        super().__init__(parent)
        self._state = state
        self._people = people  # PeopleManager | None
        self._tag_manager = tags  # TagManager | None
        self._guesses: list[PhotoInfo] = []  # in person mode: the guessed photos, best first (also in _all)
        self._guess_paths: set[Path] = set()
        self._person_key: tuple | None = None
        self._all: list[PhotoInfo] = []
        self._visible: list[PhotoInfo] = []
        self._loading = False
        self._generation = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = _ScanSignals(self)
        self._signals.done.connect(self._on_scanned)

        state.folderChanged.connect(lambda _f: self._rescan())
        state.includeSubfoldersChanged.connect(lambda _on: self._rescan())
        state.folderRefreshed.connect(self._rescan)
        state.searchChanged.connect(lambda _t: self._refilter())
        state.sortChanged.connect(self._refilter)
        state.personChanged.connect(self._on_person_changed)
        state.tagsShownChanged.connect(self._on_person_changed)
        self._shown_person: tuple | None = None
        if people is not None:
            people.changed.connect(self._on_people_changed)
        if tags is not None:
            tags.changed.connect(self._on_people_changed)
        self._rescan()

    # ---- a person's photos -------------------------------------------------
    @property
    def person(self) -> str | None:
        """The person whose photos are listed; None while it is the open folder's."""
        return self._state.person if self._people is not None else None

    @property
    def tags(self) -> tuple[str, ...]:
        """The tags whose photos are listed (the photos with all of them); () while it is a folder's or a person's."""
        return self._state.shown_tags if self._tag_manager is not None else ()

    @property
    def listing(self) -> bool:
        """True while the list is a person's or a tag's photos from several folders, not one folder's."""
        return self.person is not None or bool(self.tags)

    def is_guess(self, path: Path) -> bool:
        """True for a photo that is listed because a face in it is guessed (not named) to be the person."""
        return path in self._guess_paths

    @property
    def guess_count(self) -> int:
        return len(self._guesses)

    @property
    def confirmed_count(self) -> int:
        return len(self._all) - len(self._guesses)

    def _person_lists(self) -> tuple[list[Path], list[Path]]:
        if self.tags:
            return list(self._tag_manager.photos(self.tags)), []
        photos = self._people.person_photos(self._state.person)
        return list(photos.confirmed), [path for path, _score in photos.guesses]

    def _on_person_changed(self) -> None:
        """Another person, another scope, or back to the folder: read the list again. Only the "to check"
        switch keeps what is shown until the new list is there."""
        if self.person is not None:
            shown = ("person", self._state.person, self._state.person_scope)
        elif self.tags:
            shown = ("tags", tuple(t.casefold() for t in self.tags), self._state.person_scope)
        else:
            shown = None
        same, self._shown_person = shown is not None and shown == self._shown_person, shown
        self._rescan(keep=same)

    def _on_people_changed(self) -> None:
        """Names, guesses or tags changed: list the person or tags again, but only if their photos did, and
        without emptying the grid meanwhile."""
        if not self.listing:
            return
        confirmed, guesses = self._person_lists()
        if (tuple(confirmed), tuple(guesses)) != self._person_key:
            self._rescan(keep=True)

    @property
    def photos(self) -> list[PhotoInfo]:
        return self._visible

    @property
    def all_photos(self) -> list[PhotoInfo]:
        """Every photo of the open folder as scanned (subfolders per the setting), whatever the search says."""
        return self._all

    @property
    def total(self) -> int:
        return len(self._all)

    @property
    def loading(self) -> bool:
        return self._loading

    def shutdown(self) -> None:
        """Drop queued scans and wait for a running one."""
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone()

    def remove(self, paths) -> None:
        """Drop photos that were moved to the Trash from the lists, without a new scan."""
        gone = set(paths)
        if not gone or self._loading:
            return
        self._all = [p for p in self._all if p.path not in gone]
        self._guesses = [p for p in self._guesses if p.path not in gone]
        self._guess_paths -= gone
        self._visible = [p for p in self._visible if p.path not in gone]
        self.changed.emit()
        if self._people is not None:
            self._people.photos_gone(gone)  # a photo the app moved was already re-pointed: nothing to forget
        if self._tag_manager is not None:
            self._tag_manager.photos_gone(gone)

    def _rescan(self, keep: bool = False) -> None:
        """Read the list again. With ``keep`` what is shown stays until the new list is there."""
        self._generation += 1
        folder = self._state.folder
        if self.listing:
            confirmed, guesses = self._person_lists()
            self._person_key = (tuple(confirmed), tuple(guesses))
            scope = folder if self._state.person_scope == "folder" else None
            if not keep:
                self._all, self._visible, self._guesses, self._guess_paths = [], [], [], set()
                self._loading = True
            self._pool.start(_PersonTask(self._generation, confirmed, guesses, scope, self._signals))
            if not keep:
                self.changed.emit()
            return
        self._person_key = None
        self._guesses, self._guess_paths = [], set()
        self._all = []
        self._visible = []
        if folder is None:
            self._loading = False
        else:
            self._loading = True
            self._pool.start(_ScanTask(self._generation, folder, self._state.include_subfolders, self._signals))
        self.changed.emit()

    def _on_scanned(self, generation: int, photos) -> None:
        if generation != self._generation:
            return
        gone: list[Path] = []
        if isinstance(photos, tuple):  # a person's or tag's photos: (named, guessed, gone from the disk)
            confirmed, guesses, gone = photos
            self._all = confirmed + guesses
            self._guesses = guesses
            self._guess_paths = {p.path for p in guesses}
        else:
            self._all = photos
        self._loading = False
        self._visible = self._compute()
        self.changed.emit()
        if gone:
            if self.tags and self._tag_manager is not None:
                self._tag_manager.photos_gone(gone)
            elif self._people is not None:
                self._people.photos_gone(gone)

    def _refilter(self) -> None:
        if self._loading:
            return  # the pending scan result will be filtered when it arrives
        self._visible = self._compute()
        self.changed.emit()

    def _compute(self) -> list[PhotoInfo]:
        state = self._state
        if self.person is not None:
            guesses = library.filter_photos(self._guesses, state.search)  # these stay best guess first
            if state.person_check_only:
                return guesses
            named = [p for p in self._all if p.path not in self._guess_paths]
            named = library.sort_photos(library.filter_photos(named, state.search), state.sort_key,
                                        state.sort_descending)
            return named + guesses
        shown = library.filter_photos(self._all, state.search)
        return library.sort_photos(shown, state.sort_key, state.sort_descending)
