"""The Remove panel: Remove, Heal and Clone brushes, the spot view options and the selected spot."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..core import retouch
from ..editing import EditSession
from ..state import AppState
from .crop_panel import _dim_label, _icon_button
from .widgets import SegmentedControl, ThinSlider, ToggleSwitch, transparent

TOOL_LABELS = ("Remove", "Heal", "Clone")
TOOL_IDS = (retouch.REMOVE, retouch.HEAL, retouch.CLONE)
ABOUT = {
    retouch.REMOVE: "Fills the painted area from what is around it. No source to choose.",
    retouch.HEAL: "Copies from a source you can move, and matches its colour and light to the surroundings.",
    retouch.CLONE: "Copies the source exactly as it is.",
}
HINT = ("Paint over what should go. Drag a spot to move it. [ and ] change the size, Delete removes the "
        "selected spot. Hold Space and drag to move around at 100%.")


def count_text(n: int) -> str:
    if n == 0:
        return "No spots on this photo"
    return "1 spot on this photo" if n == 1 else f"{n} spots on this photo"


def _faint_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    return label


def _color_label(label: QLabel, color: str) -> None:
    label.setStyleSheet(f"color: {color}; font-size: {theme.FONT_EDIT_PX}px;")


class _SliderRow(QWidget):
    """Label, value at the right, and a thin slider under them."""

    def __init__(self, name: str, minimum: int, maximum: int, value: int, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        self.slider = ThinSlider(minimum, maximum, value, default=value, step=1)
        self.value_label = QLabel()
        _color_label(self.value_label, theme.TEXT)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(_dim_label(name))
        top.addStretch(1)
        top.addWidget(self.value_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.CROP_SLIDER_GAP)
        layout.addLayout(top)
        layout.addWidget(self.slider)
        self.slider.valueChanged.connect(lambda v: self.value_label.setText(str(v)))
        self.value_label.setText(str(value))

    def show_value(self, value: int) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(False)
        self.value_label.setText(str(self.slider.value()))


class _SwitchRow(QWidget):
    def __init__(self, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        self.label = QLabel(name)
        self.switch = ToggleSwitch()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        layout.addStretch(1)
        layout.addWidget(self.switch)

    def show_value(self, on: bool) -> None:
        self.switch.blockSignals(True)
        self.switch.setChecked(on)
        self.switch.blockSignals(False)
        _color_label(self.label, theme.TEXT if on else theme.TEXT_DIM)


class RemovePanel(QFrame):
    def __init__(self, state: AppState, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._session = session
        self.setObjectName("removePanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setStyleSheet(
            f"#removePanel {{ background: {theme.BG_PANEL}; border-left: 1px solid {theme.LINE}; }}"
            f"#removePanel QLabel, #removePanel QWidget[transparent=\"true\"] {{ background: transparent; }}"
            f"#removePanel QToolButton {{ border: none; border-radius: {theme.RADIUS}px; background: transparent; }}"
            f"#removePanel QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"#removePanel #hairline {{ background: {theme.LINE}; }}"
            f"#removePanel #resetButton {{ border: none; padding: 0; background: transparent;"
            f" font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT_DIM}; }}"
            f"#removePanel #resetButton:hover:enabled {{ color: {theme.TEXT}; }}"
            f"#removePanel #resetButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
        )

        title = QLabel("Remove")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")
        self.reset_button = QPushButton("Reset")
        self.reset_button.setObjectName("resetButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setFlat(True)
        self.reset_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_button.clicked.connect(lambda: session.reset_spots())
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.reset_button)

        self.tool_control = SegmentedControl(list(TOOL_LABELS), 0)
        self.tool_control.currentChanged.connect(lambda i: session.set_brush_tool(TOOL_IDS[i]))
        self.about_label = _faint_label(ABOUT[retouch.REMOVE])
        self.about_label.setFixedHeight(theme.REMOVE_ABOUT_H)

        self._size_row = _SliderRow("Size", retouch.SIZE_MIN, retouch.SIZE_MAX, retouch.DEFAULT_SIZE)
        self.size_slider = self._size_row.slider
        self.size_slider.valueChanged.connect(lambda v: session.set_brush_size(v))
        self._feather_row = _SliderRow("Feather", 0, 100, round(retouch.DEFAULT_FEATHER * 100))
        self.feather_slider = self._feather_row.slider
        self.feather_slider.valueChanged.connect(lambda v: session.set_brush_feather(v))

        self._outlines_row = _SwitchRow("Show outlines")
        self.outlines_switch = self._outlines_row.switch
        self.outlines_switch.toggled.connect(lambda on: state.set_spot_outlines(on))
        self._visualize_row = _SwitchRow("Visualize spots")
        self.visualize_switch = self._visualize_row.switch
        self.visualize_switch.toggled.connect(lambda on: state.set_visualize_spots(on))
        self._threshold_row = _SliderRow("Threshold", retouch.THRESHOLD_MIN, retouch.THRESHOLD_MAX,
                                         retouch.THRESHOLD_DEFAULT)
        self.threshold_slider = self._threshold_row.slider
        self.threshold_slider.valueChanged.connect(lambda v: state.set_visualize_threshold(v))

        self._spot_label = _dim_label("Selected spot")
        self.refill_button = _icon_button("arrows-clockwise", "Try again: fill it another way")
        self.refill_button.clicked.connect(lambda: session.refill_spot())
        self.delete_button = _icon_button("trash", "Delete this spot (Delete)")
        self.delete_button.clicked.connect(lambda: session.delete_spot())
        spot_row = QHBoxLayout()
        spot_row.setContentsMargins(0, 0, 0, 0)
        spot_row.setSpacing(theme.CROP_BTN_GAP)
        spot_row.addWidget(self._spot_label)
        spot_row.addStretch(1)
        spot_row.addWidget(self.refill_button)
        spot_row.addWidget(self.delete_button)
        self.count_label = _faint_label("")
        self.hint_label = _faint_label(HINT)

        self._tools = transparent(QWidget())  # everything below the header
        tools = QVBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(0)
        tools.addWidget(self.tool_control)
        tools.addSpacing(theme.REMOVE_AFTER_CONTROL)
        tools.addWidget(self.about_label)
        tools.addSpacing(theme.REMOVE_AFTER_ABOUT)
        tools.addWidget(self._size_row)
        tools.addSpacing(theme.REMOVE_SLIDER_GAP)
        tools.addWidget(self._feather_row)
        tools.addSpacing(theme.REMOVE_SLIDER_GAP + theme.REMOVE_AFTER_SLIDERS)
        tools.addWidget(self._hairline())
        tools.addSpacing(theme.CROP_SECTION_GAP)
        tools.addWidget(self._outlines_row)
        tools.addSpacing(theme.REMOVE_SWITCH_GAP)
        tools.addWidget(self._visualize_row)
        tools.addSpacing(theme.REMOVE_SLIDER_GAP)
        tools.addWidget(self._threshold_row)
        tools.addSpacing(theme.CROP_SECTION_GAP)
        tools.addWidget(self._hairline())
        tools.addSpacing(theme.REMOVE_SPOT_GAP)
        tools.addLayout(spot_row)
        tools.addSpacing(theme.REMOVE_COUNT_GAP)
        tools.addWidget(self.count_label)
        tools.addStretch(1)
        tools.addWidget(self.hint_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.EDIT_PAD, theme.CROP_PAD_TOP, theme.EDIT_PAD, theme.CROP_PAD_BOTTOM)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addSpacing(theme.CROP_AFTER_HEADER)
        layout.addWidget(self._tools, 1)

        session.settingsChanged.connect(lambda _s: self._sync())
        session.sourceChanged.connect(self._sync)
        session.retouchChanged.connect(self._sync)
        state.spotViewChanged.connect(self._sync)
        self._sync()

    @staticmethod
    def _hairline() -> QFrame:
        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        return line

    def _sync(self) -> None:
        session, state = self._session, self._state
        ready = session.photo is not None and session.image_size() is not None
        spots = session.spots
        self._tools.setEnabled(ready)
        self.reset_button.setEnabled(ready and bool(spots))

        tool = session.brush_tool if session.brush_tool in TOOL_IDS else retouch.REMOVE
        self.tool_control.blockSignals(True)
        self.tool_control.setCurrentIndex(TOOL_IDS.index(tool))
        self.tool_control.blockSignals(False)
        self.about_label.setText(ABOUT[tool])
        self._size_row.show_value(session.brush_size)
        self._feather_row.show_value(session.brush_feather)
        self._feather_row.setVisible(tool != retouch.REMOVE)

        self._outlines_row.show_value(state.spot_outlines)
        self._visualize_row.show_value(state.visualize_spots)
        self._threshold_row.show_value(state.visualize_threshold)
        self._threshold_row.setVisible(state.visualize_spots)

        selected = session.selected_spot
        has_spot = selected is not None and 0 <= selected < len(spots)
        self.delete_button.setEnabled(has_spot)
        self.refill_button.setEnabled(has_spot)
        self.refill_button.setVisible(has_spot and spots[selected].tool == retouch.REMOVE)
        _color_label(self._spot_label, theme.TEXT_DIM if has_spot else theme.TEXT_FAINT)
        self.count_label.setText(count_text(len(spots)))
