"""Tagging from the keyboard, the menus and the tag box, and what the bar under the grid says about it.

``TagActions`` is the one object the grid, the photo views, the tag box and the ``TagBar`` share, so none of
them needs to know the others. The keys: T opens the tag box for the selected photos (or the open photo),
Shift+T puts the tags of the last time on them. Every tagging that goes through here leaves a report for the
bar ("Tagged 3 photos “kayak camping”") with an Undo that reverses exactly the photos that changed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

from ..core import move
from ..state import AppState
from ..tags import TagManager
from .tag_box import TagBox

# where a box opens: (a global point, which corner of the box sits on it: "tl", "bl" or "c")
Anchor = tuple[QPoint, str]


def photos_text(count: int) -> str:
    return f"{count} photo" if count == 1 else f"{count} photos"


def quoted(names: list[str]) -> str:
    return ", ".join(f"“{n}”" for n in names)


def tagged_text(count: int, names: list[str]) -> str:
    return f"Tagged {photos_text(count)} {quoted(names)}"


def removed_text(count: int, name: str) -> str:
    return f"Removed “{name}” from {photos_text(count)}"


@dataclass
class TagReport:
    """What the bar shows: the text, and per tag the photos that changed, to take back."""

    text: str
    added: list[tuple[str, list[Path]]] = field(default_factory=list)    # tags put on these photos
    removed: list[tuple[str, list[Path]]] = field(default_factory=list)  # tags taken off these photos


class TagActions(QObject):
    changed = Signal()  # the report appeared, changed or went

    def __init__(self, state: AppState, tags: TagManager, window: QWidget):
        super().__init__(window)
        self._state = state
        self.tags = tags
        self._window = window
        self._report: TagReport | None = None
        self._box: TagBox | None = None
        self._anchors: dict[str, Callable[[], Anchor | None]] = {}

        self._shortcuts = [
            QShortcut(QKeySequence(Qt.Key.Key_T), window, activated=self.open_for_shown),
            QShortcut(QKeySequence("Shift+T"), window, activated=self.apply_last_to_shown),
        ]
        for shortcut in self._shortcuts:
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        for signal in (state.cropModeChanged, state.removeModeChanged, state.peopleModeChanged):
            signal.connect(lambda _on: self._enable_keys())
        state.pageChanged.connect(lambda _p: self._enable_keys())
        # the report is about the photos of the place it was made in
        state.folderChanged.connect(lambda _f: self.forget())
        state.personChanged.connect(lambda *_: self.forget())
        state.tagsShownChanged.connect(self.forget)
        self._enable_keys()

    # ---- keys ------------------------------------------------------------------------------------------
    def _enable_keys(self) -> None:
        state = self._state
        # While the crop, Remove or People tool is open the keys are not ours.
        on = state.page == "library" and not (state.crop_mode or state.remove_mode or state.people_mode)
        for shortcut in self._shortcuts:
            shortcut.setEnabled(on)

    @staticmethod
    def _typing() -> bool:
        return isinstance(QApplication.focusWidget(), QLineEdit)  # a text field keeps its own keys

    def shown_paths(self) -> list[Path]:
        """The open photo in single view, else the selected photos of the grid."""
        state = self._state
        if state.view_mode == "single":
            return [state.current_photo] if state.current_photo is not None else []
        return [Path(p) for p in state.selection]

    def set_anchor(self, view_mode: str, provider: Callable[[], Anchor | None]) -> None:
        """Where the box opens for T in the ``"grid"`` or ``"single"`` view: ``provider()`` gives a global
        point and the corner of the box on it, or None for the middle of the window."""
        self._anchors[view_mode] = provider

    def open_for_shown(self) -> None:
        """T: the box for the open photo or the selection."""
        if not self._typing():
            self.open_box(self.shown_paths())

    def apply_last_to_shown(self) -> None:
        """Shift+T: the tags of the last time on the open photo or the selection."""
        if not self._typing():
            self.apply_last(self.shown_paths())

    # ---- the box ---------------------------------------------------------------------------------------
    @property
    def box(self) -> TagBox | None:
        return self._box

    def open_box(self, paths: list[Path], anchor: Anchor | None = None) -> TagBox | None:
        """Open the tag box for ``paths`` (nothing when there are none, or while a box is open)."""
        paths = [Path(p) for p in paths]
        if not paths or self._box is not None:
            return None
        box = TagBox(self.tags, self, paths, self._window)
        self._box = box
        box.closed.connect(lambda: self._box_closed(box))
        if anchor is None:
            provider = self._anchors.get(self._state.view_mode)
            anchor = provider() if provider is not None else None
        bounds = QRect(self._window.mapToGlobal(QPoint(0, 0)), self._window.size())
        if anchor is None:
            anchor = (bounds.center(), "c")
        box.show_at(anchor[0], anchor[1], bounds)
        return box

    def _box_closed(self, box: TagBox) -> None:
        if self._box is box:
            self._box = None
        box.deleteLater()

    # ---- tagging ---------------------------------------------------------------------------------------
    @staticmethod
    def _count(paths: list[Path], changed: list[Path]) -> int:
        """How many of the photos asked about changed (a RAW and its JPEG that both changed count as the
        two that were asked about; a partner alone does not make a photo of its own)."""
        done = set(changed)
        asked: dict[Path, None] = {}
        for path in paths:
            asked[Path(path)] = None
        return sum(1 for path in asked if any(p in done for p in move.partners(path)))

    def add(self, paths, name: str) -> list[Path]:
        """Put the tag on the photos. The photos that changed; the bar tells of it."""
        paths = [Path(p) for p in paths]
        name = self.tags.canonical(name)
        changed = self.tags.add(paths, name)
        if changed:
            self._set_report(TagReport(tagged_text(self._count(paths, changed), [name]), added=[(name, changed)]))
        return changed

    def remove(self, paths, name: str) -> list[Path]:
        paths = [Path(p) for p in paths]
        name = self.tags.canonical(name)
        changed = self.tags.remove(paths, name)
        if changed:
            self._set_report(TagReport(removed_text(self._count(paths, changed), name), removed=[(name, changed)]))
        return changed

    def apply_last(self, paths) -> list[tuple[str, list[Path]]]:
        """Shift+T: every tag of the last time on the photos."""
        paths = [Path(p) for p in paths]
        if not paths or not self.tags.last_tags():
            return []
        done = [(name, photos) for name, photos in self.tags.apply_last(paths) if photos]
        if done:
            every = [p for _name, photos in done for p in photos]
            text = tagged_text(self._count(paths, every), [name for name, _p in done])
            self._set_report(TagReport(text, added=done))
        return done

    # ---- the bar ---------------------------------------------------------------------------------------
    @property
    def report(self) -> TagReport | None:
        return self._report

    @property
    def can_undo(self) -> bool:
        return self._report is not None

    def _set_report(self, report: TagReport) -> None:
        self._report = report
        self.changed.emit()

    def forget(self) -> None:
        """Close the bar's report (its ×), or the place it was made in changed."""
        if self._report is not None:
            self._report = None
            self.changed.emit()

    def undo(self) -> None:
        """Take the last tagging back, on exactly the photos it changed."""
        report = self._report
        if report is None:
            return
        self._report = None
        for name, photos in report.added:
            self.tags.remove(photos, name)
        if report.removed:
            # putting a tag back must not count as "used lately" or as part of the last box
            recent, last = self._state.tag_list_pref("recent"), self._state.tag_list_pref("last")
            for name, photos in report.removed:
                self.tags.add(photos, name)
            self._state.set_tag_list_pref("recent", recent)
            self._state.set_tag_list_pref("last", last)
        self.changed.emit()
