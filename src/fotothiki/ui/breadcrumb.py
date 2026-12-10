"""Path of the open folder, plus the include-subfolders switch, in one row."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget

from .. import theme
from ..state import AppState
from .icons import icon
from .widgets import ClickableLabel, IconWidget, ToggleSwitch, transparent

_CRUMB_STYLE = (
    f"ClickableLabel {{ color: {theme.TEXT_DIM}; }}"
    f"ClickableLabel:hover {{ color: {theme.TEXT}; }}"
)


def crumbs_for(folder: Path) -> list[tuple[str, Path]]:
    """(label, target) for each path component, starting at the home folder when ``folder`` is under it."""
    home = Path.home()
    if folder == home or home in folder.parents:
        start, rest = home, folder.relative_to(home).parts
        first = home.name or str(home)
    else:
        start, rest = Path(folder.anchor), folder.parts[1:]
        first = folder.anchor
    result = [(first, start)]
    for part in rest:
        start = start / part
        result.append((part, start))
    return result


class _PathRow(QWidget):
    resized = Signal()

    def __init__(self):
        super().__init__()
        transparent(self)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class BreadcrumbBar(QFrame):
    def __init__(self, state: AppState, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._crumbs: list[QWidget] = []
        self._text = ""
        transparent(self)
        self.setFixedHeight(44)
        self.setStyleSheet(_CRUMB_STYLE)

        self._path = _PathRow()
        self._path_layout = QHBoxLayout(self._path)
        self._path_layout.setContentsMargins(0, 0, 0, 0)
        self._path_layout.setSpacing(6)
        self._path_layout.addStretch(1)
        self._path.resized.connect(self._fit)

        toggle = ToggleSwitch()
        toggle.setChecked(state.include_subfolders)
        toggle.toggled.connect(state.set_include_subfolders)
        state.includeSubfoldersChanged.connect(toggle.setChecked)
        label = QLabel("Include subfolders")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 0, 18, 0)
        layout.setSpacing(8)
        layout.addWidget(self._path, 1)
        layout.addWidget(toggle)
        layout.addWidget(label)

        state.folderChanged.connect(lambda _f: self._rebuild())
        state.currentPhotoChanged.connect(lambda _p: self._rebuild())
        self._rebuild()

    def text(self) -> str:
        return self._text

    def _rebuild(self) -> None:
        for widget in self._crumbs:
            self._path_layout.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self._crumbs.clear()
        photo = self._state.current_photo
        folder = photo.parent if photo is not None else self._state.folder
        items = crumbs_for(folder) if folder is not None else []
        names = [name for name, _ in items]
        if photo is not None:
            names.append(photo.name)
        self._text = " > ".join(names)
        # The last crumb is the current place and is not clickable; in single view that is the file name.
        for i, name in enumerate(names):
            last = i == len(names) - 1
            if last:
                crumb = QLabel(name)
                crumb.setStyleSheet(f"color: {theme.TEXT}; font-weight: bold;")
            else:
                crumb = ClickableLabel(name)
                crumb.clicked.connect(lambda target=items[i][1]: self._go(target))
            self._add(crumb)
            if not last:
                self._add(IconWidget(icon("caret-right", theme.TEXT_FAINT), 12))
        self._fit()

    def _go(self, target: Path) -> None:
        if target == self._state.folder:
            self._state.show_grid()  # the folder crumb of a photo: back to its grid
        else:
            self._state.open_folder(target)

    def _add(self, widget: QWidget) -> None:
        self._path_layout.insertWidget(len(self._crumbs), widget)
        self._crumbs.append(widget)

    def _fit(self) -> None:
        """Hide the leading crumbs (each with its chevron) that do not fit, so the current folder stays visible."""
        for widget in self._crumbs:
            widget.show()
        hidden = 0
        while hidden < len(self._crumbs) - 1 and self._crumbs_width() > self._path.width():
            self._crumbs[hidden].hide()
            self._crumbs[hidden + 1].hide()
            hidden += 2

    def _crumbs_width(self) -> int:
        shown = [w for w in self._crumbs if not w.isHidden()]
        return sum(w.sizeHint().width() for w in shown) + self._path_layout.spacing() * max(0, len(shown) - 1)
