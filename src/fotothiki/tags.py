"""Tags: the words the user puts on photos, and the look through the library for them.

``TagManager`` is what the widgets talk to. A tag is kept in the photo's sidecar (``core.sidecar``), so it
travels with the photo; this computer's record of them (``core.tagindex``) makes "every photo with this tag"
instant. A tag put on a photo goes on its partners too (the RAW next to the JPEG, the ``_edited`` copy).
Writing happens on the calling thread, sidecar first and then the record. The record is brought in step
with the sidecars on a thread now and then (at start, when folders change and after a Sync), which is how
tags changed on another computer show up. The manager never moves or deletes a photo.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from .core import move, sidecar, tagindex, tagnames
from .core.paths import cache_dir
from .core.tagindex import TagIndex
from .relay_guard import RelayGuard
from .state import AppState

INDEX_FILE = "tags.sqlite"
RECENT_MAX = 8
SHUTDOWN_WAIT = 15.0


@dataclass(frozen=True)
class TagSummary:
    name: str
    photos: int


class _Relay(QObject):
    refreshed = Signal(bool)  # the pass over the sidecars ended: it found something


class TagManager(QObject):
    changed = Signal()  # the tags, their counts, or which photos have them changed
    failed = Signal(str)  # a tag could not be written next to its photo: why

    def __init__(self, state: AppState, parent: QObject | None = None, index_file: Path | None = None):
        super().__init__(parent)
        self._state = state
        self.index = TagIndex(Path(index_file) if index_file is not None else cache_dir() / INDEX_FILE)
        self._cache_version = -1
        self._spelling: dict[str, str] = {}
        self._photo_cache: dict[Path, list[str]] = {}
        self._fresh = True  # the next add() starts a new "last time" list
        self._side_threads: list[threading.Thread] = []
        self._refreshing = False
        self._again = False
        self._start_pending = True
        self._stop = False
        self._closed = False

        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.refreshed.connect(self._on_refreshed)

        state.folderMoved.connect(self._on_folder_moved)
        state.rootsChanged.connect(self.refresh)
        state.folderRefreshed.connect(self.refresh)
        state.foldersChanged.connect(self.refresh)
        QTimer.singleShot(0, self._first_refresh)

    def _first_refresh(self) -> None:
        self._start_pending = False
        self.refresh()

    # ---- reading ---------------------------------------------------------------------------------
    def _sync_cache(self) -> None:
        version = self.index.version
        if version != self._cache_version:
            self._cache_version = version
            self._spelling = {name.casefold(): name for name, _n in self.index.summary()}
            self._photo_cache = {}

    def tags(self) -> list[TagSummary]:
        """Every tag with its number of photos, A to Z."""
        found = [TagSummary(name, n) for name, n in self.index.summary()]
        return sorted(found, key=lambda t: (t.name.casefold(), t.name))

    def names(self) -> list[str]:
        return [t.name for t in self.tags()]

    def canonical(self, name: str) -> str:
        """``name`` spelled as the tag is already spelled when it exists, else cleaned. "" for no usable name."""
        name = tagnames.clean(name)
        if not name:
            return ""
        self._sync_cache()
        return self._spelling.get(name.casefold(), name)

    def count(self, name: str) -> int:
        return self.index.count(tagnames.key(name))

    def photo_tags(self, path: Path) -> list[str]:
        """The tags of one photo in the order they were added (cheap enough to ask while painting)."""
        self._sync_cache()
        path = Path(path)
        cached = self._photo_cache.get(path)
        if cached is None:
            cached = [self._spelling.get(n.casefold(), n) for n in self.index.tags(path)]
            self._photo_cache[path] = cached
        return list(cached)

    def selection_tags(self, paths) -> list[tuple[str, int]]:
        """(tag, how many of ``paths`` have it): the most first, then A to Z."""
        self._sync_cache()
        counts: dict[str, int] = {}
        for names in self.index.tags_of([Path(p) for p in paths]).values():
            for name in names:
                name = self._spelling.get(name.casefold(), name)
                counts[name] = counts.get(name, 0) + 1
        return sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))

    def photos(self, names) -> list[Path]:
        """The photos that have all of these tags."""
        return self.index.photos([tagnames.key(n) for n in names])

    # ---- recent and last ---------------------------------------------------------------------------
    def recent(self) -> list[str]:
        """The tags last used, newest first (at most 8), leaving out those that no longer exist."""
        out: list[str] = []
        for name in self._state.tag_list_pref("recent"):
            name = self.canonical(name)
            if name and self.count(name) and name not in out:
                out.append(name)
        return out[:RECENT_MAX]

    def last_tags(self) -> list[str]:
        """What Shift+T puts on photos: the tags added the last time the tag box was open."""
        return self._state.tag_list_pref("last")

    def begin_box(self) -> None:
        """The tag box opened: the next ``add`` starts a new "last time" list, later ones extend it."""
        self._fresh = True

    def _used(self, name: str, remember_last: bool) -> None:
        recent = [n for n in self._state.tag_list_pref("recent") if not tagnames.same(n, name)]
        self._state.set_tag_list_pref("recent", [name, *recent][:RECENT_MAX * 2])
        if remember_last:
            last = [] if self._fresh else self.last_tags()
            self._fresh = False
            if not any(tagnames.same(n, name) for n in last):
                last.append(name)
            self._state.set_tag_list_pref("last", last)

    # ---- writing -----------------------------------------------------------------------------------
    def _targets(self, paths) -> list[Path]:
        """``paths`` and their partners, each once."""
        out: dict[Path, None] = {}
        for path in paths:
            path = Path(path)
            if path in out:
                continue
            for partner in move.partners(path):
                out[partner] = None
        return list(out)

    def _write(self, photo: Path, names: list[str]) -> None:
        sidecar.save_tags(photo, names)
        self.index.set_tags(photo, names)

    def _report(self, failures: list[OSError | str]) -> None:
        if not failures:
            return
        first = failures[0]
        why = first if isinstance(first, str) else (first.strerror or str(first))
        count = len(failures)
        self.failed.emit(f"The tag could not be saved next to {count} photo{'s' if count != 1 else ''}: {why}")

    def _edit(self, photos: list[Path], change) -> tuple[list[Path], list]:
        """Apply ``change(current tags) -> new tags | None`` to each photo's sidecar. (changed, failures)"""
        changed: list[Path] = []
        failures: list = []
        for photo in photos:
            try:
                current = sidecar.load_tags(photo)
                new = change(current)
                if new is None or new == current:
                    # the sidecar is right, but the record may be behind
                    self.index.set_tags(photo, current)
                    continue
                self._write(photo, new)
                changed.append(photo)
            except OSError as exc:
                failures.append(exc)
        return changed, failures

    def add(self, paths, name: str) -> list[Path]:
        """Put the tag on the photos and on their partners. The photos that changed (the ones that had it
        already are not in the answer)."""
        name = self.canonical(name)
        if not name:
            return []
        key = name.casefold()

        def change(current: list[str]):
            if any(tagnames.key(n) == key for n in current):
                return None
            return [*current, name]

        changed, failures = self._edit(self._targets(paths), change)
        self._used(name, remember_last=True)
        self._finish(bool(changed), failures)
        return changed

    def remove(self, paths, name: str) -> list[Path]:
        """Take the tag off the photos and off their partners. The photos that changed."""
        key = tagnames.key(name)
        if not key:
            return []

        def change(current: list[str]):
            rest = [n for n in current if tagnames.key(n) != key]
            return rest if len(rest) != len(current) else None

        changed, failures = self._edit(self._targets(paths), change)
        self._finish(bool(changed), failures)
        return changed

    def apply_last(self, paths) -> list[tuple[str, list[Path]]]:
        """Put every tag of the last time on the photos. Per tag the photos that changed. The "last time"
        list stays as it is."""
        targets = self._targets(paths)
        done: list[tuple[str, list[Path]]] = []
        failures: list = []
        any_changed = False
        for name in self.last_tags():
            name = self.canonical(name)
            if not name:
                continue
            key = name.casefold()

            def change(current: list[str], key=key, name=name):
                return None if any(tagnames.key(n) == key for n in current) else [*current, name]

            changed, failed = self._edit(targets, change)
            failures.extend(failed)
            done.append((name, changed))
            any_changed = any_changed or bool(changed)
        for name, _photos in reversed(done):
            self._used(name, remember_last=False)
        self._finish(any_changed, failures)
        return done

    def _finish(self, changed: bool, failures: list) -> None:
        self._report(failures)
        if changed:
            self.changed.emit()

    def _every_photo(self, key: str) -> tuple[list[Path], list]:
        """The photos that have the tag whose files can be reached now; the ones that are gone are forgotten."""
        photos: list[Path] = []
        gone: list[Path] = []
        unreachable: list = []
        for photo in self.index.photos([key]):
            if not self._state.folder_available(photo.parent):
                unreachable.append("that folder is not available")
            elif not os.path.exists(photo):
                gone.append(photo)
            else:
                photos.append(photo)
        if gone:
            self.index.forget(gone)
        return photos, unreachable

    def rename(self, old: str, new: str) -> None:
        """Call the tag ``new`` on every photo. When ``new`` is another tag that exists, the two become one
        (and keep that tag's spelling)."""
        old_key = tagnames.key(old)
        # a change of spelling alone is taken as typed; any other name that exists keeps its spelling
        new = tagnames.clean(new) if tagnames.key(new) == old_key else self.canonical(new)
        if not old_key or not new:
            return
        shown_old = self.canonical(old)
        if shown_old == new:
            return
        new_key = new.casefold()

        def change(current: list[str]):
            out: list[str] = []
            seen: set[str] = set()
            for n in current:
                k = tagnames.key(n)
                if k == old_key:
                    n, k = new, new_key
                if k not in seen:
                    seen.add(k)
                    out.append(n)
            return out

        photos, unreachable = self._every_photo(old_key)
        _changed, failures = self._edit(photos, change)
        self._swap_remembered(old, new)
        self._state.tag_renamed(shown_old, new)
        self._report([*failures, *unreachable])
        self.changed.emit()

    def delete(self, name: str) -> int:
        """Take the tag off every photo. How many photos that was."""
        key = tagnames.key(name)
        if not key:
            return 0
        shown = self.canonical(name)

        def change(current: list[str]):
            rest = [n for n in current if tagnames.key(n) != key]
            return rest if len(rest) != len(current) else None

        photos, unreachable = self._every_photo(key)
        changed, failures = self._edit(photos, change)
        self._swap_remembered(name, None)
        self._state.tag_removed(shown)
        self._report([*failures, *unreachable])
        self.changed.emit()
        return len(changed)

    def _swap_remembered(self, old: str, new: str | None) -> None:
        for which in ("recent", "last"):
            out: list[str] = []
            for n in self._state.tag_list_pref(which):
                if tagnames.same(n, old):
                    n = new
                if n and not any(tagnames.same(n, o) for o in out):
                    out.append(n)
            self._state.set_tag_list_pref(which, out)

    # ---- files that moved or went ------------------------------------------------------------------
    def photos_moved(self, pairs) -> None:
        """The app moved or renamed photos (with their sidecars): their tags follow."""
        pairs = [(Path(a), Path(b)) for a, b in pairs]
        if pairs and self.index.relink(pairs):
            self.changed.emit()

    def photos_gone(self, paths) -> None:
        paths = [Path(p) for p in paths]
        if paths and self.index.forget(paths):
            self.changed.emit()

    def _on_folder_moved(self, old: Path, new: Path) -> None:
        if self.index.relink_folder(Path(old), Path(new)):
            self.changed.emit()

    # ---- the look at the sidecars ------------------------------------------------------------------
    def refresh(self) -> None:
        """Read the sidecars that changed since the last look (on a thread). Asked while a look is on, it
        is done once more when that one ends."""
        if self._closed:
            return
        if self._refreshing:
            self._again = True
            return
        state = self._state
        roots = [root for root in state.roots if state.root_available(root)]
        self._refreshing = True
        index = self.index

        def work() -> None:
            found = False
            try:
                found = tagindex.refresh(index, roots, lambda: self._stop)
            finally:
                self._guard.emit("refreshed", found)

        self._side(work)

    def _on_refreshed(self, found: bool) -> None:
        self._refreshing = False
        if self._closed:
            return
        if found:
            self.changed.emit()
        if self._again:
            self._again = False
            self.refresh()

    def _side(self, work) -> None:
        def run() -> None:
            try:
                work()
            except Exception:  # the record was closed under it (the app is quitting)
                pass

        self._side_threads = [t for t in self._side_threads if t.is_alive()]
        thread = threading.Thread(target=run, name="fotothiki-tags", daemon=True)
        self._side_threads.append(thread)
        thread.start()

    @property
    def busy(self) -> bool:
        """True while the sidecars are being looked at (tests wait for this to end)."""
        return bool(self._refreshing or self._again or self._start_pending
                    or any(t.is_alive() for t in self._side_threads))

    def shutdown(self) -> None:
        """Stop looking (the pass in hand ends early) and wait for the thread."""
        if self._closed:
            return
        self._closed = True
        self._stop = True
        self._guard.close()
        deadline = time.monotonic() + SHUTDOWN_WAIT
        for thread in self._side_threads:
            thread.join(max(0.1, deadline - time.monotonic()))
        self.index.close()
