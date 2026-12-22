"""Full-width bar below everything: view mode, sort, copy/paste of edits, thumbnail size or zoom."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QWidget,
)

from .. import theme
from ..editing import EditSession
from ..state import AppState
from .icons import icon
from . import zoom_controls
from .widgets import ThinSlider, transparent


class BottomBar(QFrame):
    singleViewRequested = Signal()  # the single-photo button was clicked in grid view

    def __init__(self, state: AppState, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._session = session
        self.setObjectName("bottomBar")
        self.setFixedHeight(theme.BOTTOM_BAR_H)
        self.setStyleSheet(
            f"#bottomBar {{ background: {theme.BG_APP}; border-top: 1px solid {theme.LINE}; }}"
            f"QToolButton {{ border: none; border-radius: {theme.RADIUS}px; }}"
            f"QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QToolButton:checked {{ background: {theme.ICON_ACTIVE_BG}; }}"
            f"QPushButton {{ background: {theme.BG_FIELD}; border: none; border-radius: {theme.PILL_H // 2}px;"
            f" padding: 0 16px; font-size: {theme.FONT_SMALL_PX + 1}px; }}"
            f"QPushButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QPushButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
            + zoom_controls.stylesheet("#bottomBar")
        )

        left = transparent(QWidget())
        left_layout = QHBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        self._grid_button = self._button("squares-four", "Grid view (G)", checked=True)
        self._single_button = self._button("square", "Single photo", checked=True)
        for button in (self._grid_button, self._single_button):
            button.setEnabled(True)
            left_layout.addWidget(button)
        self._grid_button.clicked.connect(self._on_grid_clicked)
        self._single_button.clicked.connect(self._on_single_clicked)
        left_layout.addSpacing(14)
        self._sort_buttons = [
            self._button("list-bullets", "Sort"),
            self._button("caret-down", "Sort", size=12, width=20),
        ]
        for button in self._sort_buttons:
            button.setEnabled(True)
            button.clicked.connect(self._show_sort_menu)
            left_layout.addWidget(button)
        self._build_sort_menu()
        left_layout.addStretch()

        self.copy_button = QPushButton("Copy edit settings")
        self.paste_button = QPushButton("Paste")
        for button, tip in ((self.copy_button, "Copy the edit settings (Ctrl/Cmd+C)"),
                            (self.paste_button, "Paste the copied edit settings (Ctrl/Cmd+V)")):
            if sys.platform == "win32":
                tip = tip.replace("Ctrl/Cmd", "Ctrl")
            button.setFixedHeight(theme.PILL_H)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(tip)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_button.clicked.connect(self.copy_edits)
        self.paste_button.clicked.connect(self.paste_edits)
        centre = transparent(QWidget())
        centre_layout = QHBoxLayout(centre)
        centre_layout.setContentsMargins(0, 0, 0, 0)
        centre_layout.setSpacing(8)
        centre_layout.addWidget(self.copy_button)
        centre_layout.addWidget(self.paste_button)

        self.slider = ThinSlider(theme.THUMB_MIN, theme.THUMB_MAX, state.thumbnail_size, default=theme.THUMB_DEFAULT)
        self.slider.setToolTip("Thumbnail size. Double-click to reset.")
        self.slider.valueChanged.connect(state.set_thumbnail_size)
        state.thumbnailSizeChanged.connect(self.slider.setValue)
        grid_tools = transparent(QWidget())
        grid_layout = QHBoxLayout(grid_tools)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.addStretch()
        grid_layout.addWidget(self.slider)

        self.zoom = zoom_controls.ZoomControls(state)
        self.fit_button, self.zoom_100_button = self.zoom.fit_button, self.zoom.zoom_100_button
        self.full_view_button = self._button("arrows-out", "Full view: the photo alone in the window (F)", size=18)
        self.full_view_button.setEnabled(True)
        self.full_view_button.clicked.connect(lambda: state.set_full_view(True))
        self.before_button = self._button("square-half", "Show the photo before editing (hold \\)", size=20)
        self.before_button.setEnabled(True)
        self.before_button.setCheckable(True)
        self.before_button.clicked.connect(lambda on: state.set_show_before(on))
        single_tools = transparent(QWidget())
        single_layout = QHBoxLayout(single_tools)
        single_layout.setContentsMargins(0, 0, 0, 0)
        single_layout.setSpacing(4)
        single_layout.addStretch()
        single_layout.addWidget(self.zoom)
        single_layout.addSpacing(theme.ZOOM_GAP)
        single_layout.addWidget(zoom_controls.rule())
        single_layout.addSpacing(theme.ZOOM_GAP)
        single_layout.addWidget(self.full_view_button)
        single_layout.addWidget(self.before_button)

        self._tools = QStackedWidget()
        self._tools.setProperty("transparent", True)
        self._tools.addWidget(grid_tools)
        self._tools.addWidget(single_tools)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 18, 0)
        layout.addWidget(left, 1)
        layout.addWidget(centre)
        layout.addWidget(self._tools, 1)

        state.viewModeChanged.connect(lambda _m: self._sync())
        state.zoomModeChanged.connect(lambda _m: self._sync())
        state.showBeforeChanged.connect(lambda _on: self._sync())
        state.cropModeChanged.connect(lambda _on: self._sync())
        state.selectionChanged.connect(self._sync)
        state.currentPhotoChanged.connect(lambda _p: self._sync())
        session.clipboardChanged.connect(self._sync)
        self._sync()

    # ---- copy and paste of edit settings --------------------------------------------------
    def _targets(self) -> list[Path]:
        if self._state.view_mode == "single":
            return [self._state.current_photo] if self._state.current_photo is not None else []
        return self._state.selection

    def copy_edits(self) -> None:
        """Copy the settings of the current photo (single view) or of the first selected one (grid)."""
        targets = self._targets()
        if targets:
            self._session.copy(targets[0])

    def paste_edits(self) -> None:
        targets = self._targets()
        if targets and self._session.can_paste():
            self._session.paste(targets)

    def _on_grid_clicked(self) -> None:
        self._state.show_grid()
        self._sync()  # a click on the active button must not leave it unchecked

    def _on_single_clicked(self) -> None:
        if self._state.view_mode == "single":
            self._single_button.setChecked(True)  # already there: the click must not untoggle it
        else:
            self.singleViewRequested.emit()

    def _sync(self) -> None:
        single = self._state.view_mode == "single"
        self._grid_button.setChecked(not single)
        self._single_button.setChecked(single)
        self._tools.setCurrentIndex(1 if single else 0)
        self.zoom.sync()
        self.before_button.setChecked(self._state.show_before)
        has_targets = bool(self._targets())
        self.copy_button.setEnabled(has_targets)
        self.paste_button.setEnabled(has_targets and self._session.can_paste())

    @staticmethod
    def _button(name: str, tooltip: str, checked: bool = False, size: int = theme.ICON_PX,
                width: int = theme.CONTROL_H) -> QToolButton:
        button = QToolButton()
        button.setIcon(icon(name, color_on=theme.ICON_ACTIVE_FG))
        button.setIconSize(QSize(size, size))
        button.setFixedSize(width, theme.CONTROL_H)
        button.setToolTip(tooltip)
        button.setCheckable(checked)
        button.setChecked(checked)
        button.setEnabled(False)
        return button

    def _build_sort_menu(self) -> None:
        self._sort_menu = QMenu(self)
        keys = QActionGroup(self._sort_menu)
        self._key_actions: dict[str, QAction] = {}
        for key, label in (("name", "Name"), ("date", "Date modified"), ("type", "File type")):
            action = self._sort_menu.addAction(label)
            action.setCheckable(True)
            action.setActionGroup(keys)
            action.triggered.connect(lambda _c=False, k=key: self._state.set_sort(key=k))
            self._key_actions[key] = action
        self._sort_menu.addSeparator()
        direction = QActionGroup(self._sort_menu)
        self._direction_actions: dict[bool, QAction] = {}
        for descending, label in ((False, "Ascending"), (True, "Descending")):
            action = self._sort_menu.addAction(label)
            action.setCheckable(True)
            action.setActionGroup(direction)
            action.triggered.connect(lambda _c=False, d=descending: self._state.set_sort(descending=d))
            self._direction_actions[descending] = action
        self._state.sortChanged.connect(self._sync_sort_menu)
        self._sync_sort_menu()

    def _sync_sort_menu(self) -> None:
        self._key_actions[self._state.sort_key].setChecked(True)
        self._direction_actions[self._state.sort_descending].setChecked(True)

    def sort_menu(self) -> QMenu:
        return self._sort_menu

    def _show_sort_menu(self) -> None:
        anchor = self._sort_buttons[0]
        height = self._sort_menu.sizeHint().height()
        self._sort_menu.exec(anchor.mapToGlobal(QPoint(0, -height - 4)))
