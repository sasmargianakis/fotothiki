"""Fit | Fill | 100% | zoom out, slider, zoom in | the zoom level with its menu.

Used in the bottom bar and in the bar floating over full view. Talks to ``AppState`` only.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMenu, QPushButton, QToolButton, QWidget

from .. import theme
from ..core import zoom as zoommod
from ..state import AppState
from .icons import icon
from .widgets import ThinSlider, transparent

SLIDER_TICKS = 1000


def stylesheet(prefix: str = "") -> str:
    """The look of the zoom buttons and the level field; ``prefix`` scopes it to one container."""
    p = f"{prefix} " if prefix else ""
    return (
        f"{p}#zoomButton {{ background: transparent; border: none; border-radius: {theme.RADIUS}px; padding: 0 12px;"
        f" font-size: {theme.FONT_SMALL_PX + 1}px; color: {theme.TEXT}; }}"
        f"{p}#zoomButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
        f"{p}#zoomButton:checked {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG}; font-weight: bold; }}"
        f"{p}#zoomButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
        f"{p}#zoomStep {{ border: none; border-radius: {theme.RADIUS}px; background: transparent; }}"
        f"{p}#zoomStep:hover:enabled {{ background: {theme.BG_HOVER}; }}"
        f"{p}#zoomLevel {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE_STRONG};"
        f" border-radius: {theme.RADIUS}px; padding: 0 4px 0 8px; color: {theme.TEXT};"
        f" font-size: {theme.FONT_SMALL_PX + 1}px; }}"
        f"{p}#zoomLevel:hover:enabled {{ background: {theme.BG_HOVER}; }}"
        f"{p}#zoomLevel::menu-indicator {{ image: none; width: 0; }}"
        f"{p}#zoomRule {{ background: {theme.LINE_STRONG}; }}"
    )


def rule() -> QFrame:
    """A short upright line between groups of controls."""
    line = QFrame()
    line.setObjectName("zoomRule")
    line.setFixedSize(1, theme.ZOOM_RULE_H)
    return line


class ZoomControls(QWidget):
    def __init__(self, state: AppState, height: int = theme.CONTROL_H, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        self._state = state
        mod = "⌘" if sys.platform == "darwin" else "Ctrl+"

        self.fit_button = self._mode_button("Fit", f"Fit the photo in the window ({mod}0)", height,
                                            lambda: state.set_zoom_mode("fit"))
        self.fill_button = self._mode_button("Fill", "Fill the window; the edges are cut", height,
                                             lambda: state.set_zoom_mode("fill"))
        self.zoom_100_button = self._mode_button("100%", "One image pixel per screen pixel", height,
                                                 lambda: state.set_zoom_mode("100"))
        self.out_button = self._step_button("magnifying-glass-minus", f"Zoom out ({mod}−)", height, state.zoom_out)
        self.in_button = self._step_button("magnifying-glass-plus", f"Zoom in ({mod}+)", height, state.zoom_in)
        self.slider = ThinSlider(0, SLIDER_TICKS, 0, default=0)
        self.slider.setFixedWidth(theme.ZOOM_SLIDER_W)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.setToolTip("Zoom. Double-click for Fit.")
        self.slider.valueChanged.connect(self._on_slider)

        self.level = QToolButton()
        self.level.setObjectName("zoomLevel")
        self.level.setFixedSize(theme.ZOOM_LEVEL_W, theme.ZOOM_LEVEL_H)
        self.level.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.level.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # the caret after the text
        self.level.setIcon(icon("caret-down"))
        self.level.setIconSize(QSize(theme.ZOOM_CARET_PX, theme.ZOOM_CARET_PX))
        self.level.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.level.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.level.setCursor(Qt.CursorShape.PointingHandCursor)
        self.level.setToolTip("Zoom level")
        self.menu = QMenu(self)
        self.menu.addAction(self._action(f"Fit\t{mod}0", lambda: state.set_zoom_mode("fit")))
        self.menu.addAction(self._action("Fill", lambda: state.set_zoom_mode("fill")))
        self.menu.addSeparator()
        for scale in (0.25, 0.5, 1.0, 1.5, 2.0, 4.0, 8.0):
            self.menu.addAction(self._action(zoommod.label(scale), lambda s=scale: state.set_zoom_scale(s)))
        self.level.setMenu(self.menu)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.ZOOM_GAP)
        for button in (self.fit_button, self.fill_button, self.zoom_100_button):
            layout.addWidget(button)
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(rule())
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(self.out_button)
        layout.addWidget(self.slider)
        layout.addWidget(self.in_button)
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(self.level)

        state.zoomModeChanged.connect(lambda _m: self.sync())
        state.zoomLimitsChanged.connect(self.sync)
        state.cropModeChanged.connect(lambda _on: self.sync())
        self.sync()

    def _mode_button(self, text: str, tooltip: str, height: int, action) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("zoomButton")
        button.setCheckable(True)
        button.setFixedHeight(height)
        button.setToolTip(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _c=False: (action(), self.sync()))
        return button

    @staticmethod
    def _step_button(name: str, tooltip: str, height: int, action) -> QToolButton:
        button = QToolButton()
        button.setObjectName("zoomStep")
        button.setIcon(icon(name))
        button.setIconSize(QSize(theme.ZOOM_STEP_ICON_PX, theme.ZOOM_STEP_ICON_PX))
        button.setFixedSize(theme.ZOOM_STEP_W, height)
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _c=False: action())
        return button

    def _action(self, text: str, slot) -> QAction:
        action = QAction(text, self)
        action.triggered.connect(lambda _c=False: slot())
        return action

    def _on_slider(self, position: int) -> None:
        self._state.set_zoom_scale(zoommod.from_slider(position, self._state.fit_scale, SLIDER_TICKS))

    def sync(self) -> None:
        state = self._state
        mode, scale = state.zoom_mode, state.zoom_scale
        free = not state.crop_mode  # the crop tool always shows the whole photo
        self.fit_button.setChecked(mode == "fit")
        self.fill_button.setChecked(mode == "fill")
        self.zoom_100_button.setChecked(mode == "scale" and scale is not None and abs(scale - 1.0) < 1e-6)
        for widget in (self.fill_button, self.zoom_100_button, self.out_button, self.in_button, self.slider, self.level):
            widget.setEnabled(free)
        if mode == "fit":
            text = "Fit"
        elif mode == "fill":
            text = "Fill"
        else:
            text = zoommod.label(scale or 1.0)
        self.level.setText(text)
        self.level.setToolTip(f"Zoom level: {zoommod.label(scale)}" if scale else "Zoom level")
        self.slider.blockSignals(True)
        self.slider.setValue(zoommod.to_slider(scale, state.fit_scale, SLIDER_TICKS) if scale else 0)
        self.slider.blockSignals(False)
        self.slider.update()
