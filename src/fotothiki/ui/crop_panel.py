"""The crop panel: shape, straighten, rotate and flip. Talks to the edit session only."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionToolButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core.crop import ANGLE_MAX, ASPECTS, FREE, ORIGINAL, Aspect, oriented_size, rect_px
from ..editing import EditSession
from .icons import icon
from .widgets import ThinSlider, transparent

_RATIO_LIMIT = 20
_RATIO_TOLERANCE = 0.005


def ratio_text(width: float, height: float) -> str:
    """A shape as "2 : 3". Within 0.5 % of a ratio of two integers up to 20 the smallest such ratio is
    shown, otherwise two decimals: "1.91 : 1" for landscape, "1 : 1.37" for portrait."""
    if width <= 0 or height <= 0:
        return ""
    ratio = width / height
    best: tuple[int, int] | None = None
    for b in range(1, _RATIO_LIMIT + 1):
        for a in {max(1, int(ratio * b)), max(1, int(ratio * b) + 1)}:
            if a > _RATIO_LIMIT or abs(a / b - ratio) > _RATIO_TOLERANCE * ratio:
                continue
            if best is None or max(a, b) < max(best) or (max(a, b) == max(best) and a + b < sum(best)):
                best = (a, b)
    if best is not None:
        return f"{best[0]} : {best[1]}"
    return f"{ratio:.2f} : 1" if ratio >= 1 else f"1 : {1 / ratio:.2f}"


def angle_text(degrees: float) -> str:
    return "0.0°" if round(degrees, 1) == 0 else f"{degrees:+.1f}°"


def _small_caps(text: str) -> QLabel:
    label = QLabel(text.upper())
    label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX - 1}px;"
                        f" font-weight: bold; letter-spacing: {theme.CROP_GROUP_LABEL_SPACING}px;")
    return label


def _dim_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
    return label


def _icon_button(name: str | None, tooltip: str) -> QToolButton:
    button = QToolButton()
    if name:
        button.setIcon(icon(name))
        button.setIconSize(QSize(theme.CROP_BTN_ICON, theme.CROP_BTN_ICON))
    button.setFixedSize(theme.CROP_BTN, theme.CROP_BTN)
    button.setToolTip(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return button


class ShapeGlyph(QWidget):
    """A small outlined rectangle in a given width : height (dashed when ``ratio`` is None)."""

    def __init__(self, ratio: tuple[float, float] | None, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        self.ratio = ratio
        self.selected = False
        self.setFixedSize(theme.CROP_GLYPH_BOX, theme.CROP_GLYPH_BOX)

    def set_state(self, ratio: tuple[float, float] | None, selected: bool) -> None:
        if (ratio, selected) != (self.ratio, self.selected):
            self.ratio, self.selected = ratio, selected
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.TEXT if self.selected else theme.TEXT_DIM), theme.CROP_GLYPH_PEN)
        w, h = (1.25, 1.0) if self.ratio is None else self.ratio
        if self.ratio is None:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([theme.CROP_GLYPH_DASH, theme.CROP_GLYPH_DASH])
        k = theme.CROP_GLYPH_LONG / max(w, h)
        rw, rh = max(float(theme.CROP_GLYPH_MIN), w * k), max(float(theme.CROP_GLYPH_MIN), h * k)
        box = theme.CROP_GLYPH_BOX
        painter.setPen(pen)
        painter.drawRoundedRect(QRectF((box - rw) / 2, (box - rh) / 2, rw, rh),
                                theme.CROP_GLYPH_RADIUS, theme.CROP_GLYPH_RADIUS)


class FlipButton(QToolButton):
    """Two mirrored triangles about a dashed axis. Drawn with explicit coordinates, so the vertical one is
    exactly as centred as the horizontal one."""

    def __init__(self, vertical: bool, tooltip: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.vertical = vertical
        self.setFixedSize(theme.CROP_BTN, theme.CROP_BTN)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # the button's own hover background comes from the stylesheet
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_PanelButtonTool, option, painter, self)
        hovered = self.underMouse() and self.isEnabled()
        color = QColor(theme.TEXT if hovered else theme.TEXT_DIM if self.isEnabled() else theme.TEXT_FAINT)
        c = theme.CROP_BTN / 2
        half_w, half_h = theme.CROP_FLIP_HALF_W, theme.CROP_FLIP_HALF_H
        gap, over = theme.CROP_FLIP_GAP_AXIS, theme.CROP_FLIP_AXIS_OVER

        def point(along: float, across: float) -> QPointF:
            """``along`` runs parallel to the axis, ``across`` is the distance from it (negative = first side)."""
            return QPointF(c + along, c + across) if self.vertical else QPointF(c + across, c + along)

        painter.setPen(QPen(color, theme.CROP_GLYPH_PEN))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(QPolygonF([point(-half_h, -gap), point(half_h, -gap), point(half_h, -gap - half_w)]))
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([point(-half_h, gap), point(half_h, gap), point(half_h, gap + half_w)]))
        dash = QPen(color, theme.CROP_GLYPH_PEN, Qt.PenStyle.DashLine)
        dash.setDashPattern([theme.CROP_GLYPH_DASH, theme.CROP_GLYPH_DASH])
        painter.setPen(dash)
        painter.drawLine(point(-half_h - over, 0), point(half_h + over, 0))


class _AspectRow(QFrame):
    """One shape: glyph, name, ratio. ``selected`` paints the highlight; ``ratio_text()`` is the text on the right."""

    clicked = Signal(str)

    def __init__(self, aspect: Aspect, parent: QWidget | None = None):
        super().__init__(parent)
        transparent(self)
        self.aspect = aspect
        self.selected = False
        self.setFixedHeight(theme.CROP_ROW_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.glyph = ShapeGlyph(aspect.ratio)
        self.name = QLabel(aspect.label)
        self.value = QLabel(aspect.text)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(theme.CROP_ROW_PAD_L, 0, theme.CROP_ROW_PAD_R, 0)
        layout.setSpacing(theme.CROP_ROW_GAP)
        layout.addWidget(self.glyph)
        layout.addWidget(self.name)
        layout.addStretch(1)
        layout.addWidget(self.value)
        self._restyle()

    def show_state(self, selected: bool, ratio: tuple[float, float] | None, text: str) -> None:
        changed = selected != self.selected
        self.selected = selected
        self.glyph.set_state(ratio, selected)
        self.value.setText(text)
        if changed:
            self._restyle()
            self.update()

    def ratio_text(self) -> str:
        return self.value.text()

    def _restyle(self) -> None:
        on = self.selected
        self.name.setStyleSheet(f"color: {theme.TEXT if on else theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;"
                                + (" font-weight: bold;" if on else ""))
        self.value.setStyleSheet(f"color: {theme.TEXT_DIM if on else theme.TEXT_FAINT};"
                                 f" font-size: {theme.FONT_EDIT_PX}px;")

    def paintEvent(self, event) -> None:
        if self.selected:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED))
            painter.drawRoundedRect(QRectF(self.rect()), theme.CROP_ROW_RADIUS, theme.CROP_ROW_RADIUS)
        super().paintEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.aspect.id)
        super().mouseReleaseEvent(event)


class CropPanel(QFrame):
    def __init__(self, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._session = session
        self.setObjectName("cropPanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setStyleSheet(
            f"#cropPanel {{ background: {theme.BG_PANEL}; border-left: 1px solid {theme.LINE}; }}"
            f"#cropPanel QLabel, #cropPanel QWidget[transparent=\"true\"] {{ background: transparent; }}"
            f"#cropPanel QToolButton {{ border: none; border-radius: {theme.RADIUS}px; background: transparent; }}"
            f"#cropPanel QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"#cropPanel #hairline {{ background: {theme.LINE}; }}"
            f"#cropPanel #resetButton {{ border: none; padding: 0; background: transparent;"
            f" font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT_DIM}; }}"
            f"#cropPanel #resetButton:hover:enabled {{ color: {theme.TEXT}; }}"
            f"#cropPanel #resetButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
            f"#cropPanel #autoButton {{ border: 1px solid {theme.LINE_STRONG}; border-radius: {theme.RADIUS}px;"
            f" padding: 0 10px; background: transparent; font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT}; }}"
            f"#cropPanel #autoButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"#cropPanel #autoButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
        )

        title = QLabel("Crop")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")
        self.reset_button = QPushButton("Reset")
        self.reset_button.setObjectName("resetButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setFlat(True)
        self.reset_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_button.clicked.connect(lambda: session.reset_crop())
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.reset_button)

        self.swap_button = _icon_button("arrows-clockwise", "Swap portrait and landscape")
        self.swap_button.clicked.connect(lambda: session.swap_crop_orientation())
        self.lock_button = _icon_button(None, "Keep the shape while dragging")
        self.lock_button.setCheckable(True)
        self.lock_button.setIconSize(QSize(theme.CROP_BTN_ICON, theme.CROP_BTN_ICON))
        self.lock_button.clicked.connect(self._on_lock_clicked)
        aspect_row = QHBoxLayout()
        aspect_row.setContentsMargins(0, 0, 0, 0)
        aspect_row.setSpacing(theme.CROP_BTN_GAP)
        aspect_row.addWidget(_dim_label("Aspect"))
        aspect_row.addStretch(1)
        aspect_row.addWidget(self.swap_button)
        aspect_row.addWidget(self.lock_button)

        self._shapes = transparent(QWidget())
        shapes = QVBoxLayout(self._shapes)
        shapes.setContentsMargins(0, 0, 0, 0)
        shapes.setSpacing(0)
        self._rows: dict[str, _AspectRow] = {}
        group = ""
        for aspect in ASPECTS:
            if aspect.group and aspect.group != group:
                shapes.addSpacing(theme.CROP_GROUP_GAP)
                shapes.addWidget(_small_caps(aspect.group))
                shapes.addSpacing(theme.CROP_AFTER_LABEL)
            group = aspect.group
            row = _AspectRow(aspect)
            row.clicked.connect(self._on_row_clicked)
            shapes.addWidget(row)
            self._rows[aspect.id] = row

        hairline = QFrame()
        hairline.setObjectName("hairline")
        hairline.setFixedHeight(1)

        self._angle_value = QLabel()
        straighten = QHBoxLayout()
        straighten.setContentsMargins(0, 0, 0, 0)
        straighten.setSpacing(10)
        straighten.addWidget(_dim_label("Straighten"))
        self.auto_button = QPushButton("Auto")
        self.auto_button.setObjectName("autoButton")
        self.auto_button.setFixedHeight(theme.FLOAT_BAR_BTN_H)
        self.auto_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.auto_button.setToolTip("Level the photo from its horizon or its upright lines")
        self.auto_button.clicked.connect(lambda: session.auto_straighten())
        straighten.addWidget(self.auto_button)
        straighten.addStretch(1)
        straighten.addWidget(self._angle_value)
        scale = 10
        self._angle_scale = scale
        self.angle_slider = ThinSlider(-round(ANGLE_MAX * scale), round(ANGLE_MAX * scale), 0, default=0, step=1)
        self.angle_slider.setToolTip("Straighten. Double-click to reset.")
        self.angle_slider.valueChanged.connect(self._on_slider)

        self.rotate_left_button = _icon_button("arrow-counter-clockwise", "Rotate left")
        self.rotate_left_button.clicked.connect(lambda: session.rotate(-1))
        self.rotate_right_button = _icon_button("arrow-clockwise", "Rotate right")
        self.rotate_right_button.clicked.connect(lambda: session.rotate(1))
        self.flip_h_button = FlipButton(False, "Flip horizontal")
        self.flip_h_button.clicked.connect(lambda: session.flip(False))
        self.flip_v_button = FlipButton(True, "Flip vertical")
        self.flip_v_button.clicked.connect(lambda: session.flip(True))
        rotate_row = QHBoxLayout()
        rotate_row.setContentsMargins(0, 0, 0, 0)
        rotate_row.setSpacing(theme.CROP_FLIP_GAP)
        rotate_row.addWidget(_dim_label("Rotate & Flip"))
        rotate_row.addStretch(1)
        for button in (self.rotate_left_button, self.rotate_right_button, self.flip_h_button, self.flip_v_button):
            rotate_row.addWidget(button)

        self._auto_note = QLabel()  # what Auto did; empty until it is pressed
        self._auto_note.setWordWrap(True)
        self._auto_note.setMinimumHeight(theme.CROP_NOTE_H)
        self._auto_state: tuple | None = None  # (photo, angle) the note was written for

        self._tools = transparent(QWidget())  # everything below the header
        tools = QVBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(0)
        tools.addLayout(aspect_row)
        tools.addSpacing(theme.CROP_AFTER_LABEL)
        tools.addWidget(self._shapes)
        tools.addSpacing(theme.CROP_SECTION_GAP)
        tools.addWidget(hairline)
        tools.addSpacing(theme.CROP_SECTION_GAP)
        tools.addLayout(straighten)
        tools.addSpacing(theme.CROP_SLIDER_GAP)
        tools.addWidget(self.angle_slider)
        tools.addSpacing(theme.CROP_ROTATE_GAP)
        tools.addLayout(rotate_row)
        tools.addSpacing(theme.CROP_NOTE_GAP)
        tools.addWidget(self._auto_note)
        tools.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.EDIT_PAD, theme.CROP_PAD_TOP, theme.EDIT_PAD, theme.CROP_PAD_BOTTOM)
        layout.setSpacing(0)
        layout.addLayout(header)
        layout.addSpacing(theme.CROP_AFTER_HEADER)
        layout.addWidget(self._tools, 1)

        session.settingsChanged.connect(lambda _s: self._sync())
        session.sourceChanged.connect(self._sync)
        session.cropLockChanged.connect(lambda _on: self._sync())
        session.straightenMeasured.connect(self._on_measured)
        self._sync()

    # ---- session -> widgets -------------------------------------------------------------
    def _sync(self) -> None:
        session = self._session
        crop = session.crop
        size = session.image_size()
        ready = session.photo is not None and size is not None
        self._tools.setEnabled(ready)
        self.reset_button.setEnabled(ready and not crop.is_default())

        locked = session.crop_locked
        self.lock_button.blockSignals(True)
        self.lock_button.setChecked(locked)
        self.lock_button.blockSignals(False)
        self.lock_button.setIcon(icon("lock-simple" if locked else "lock-simple-open",
                                      theme.TEXT if locked else theme.TEXT_DIM))

        self.angle_slider.blockSignals(True)
        self.angle_slider.setValue(round(crop.angle * self._angle_scale))
        self.angle_slider.blockSignals(False)
        self._angle_value.setText(angle_text(crop.angle))
        color = theme.TEXT if round(crop.angle, 1) != 0 else theme.TEXT_DIM
        self._angle_value.setStyleSheet(f"color: {color}; font-size: {theme.FONT_EDIT_PX}px;")
        self.auto_button.setEnabled(session.source is not None)
        if self._auto_state is not None and self._auto_state != (session.photo, crop.angle):
            self._clear_note()  # another photo, or the angle was changed by something else (Reset, a drag)

        oriented = oriented_size(size, crop.turns) if size is not None else None
        for aspect_id, row in self._rows.items():
            ratio, text = row.aspect.ratio, row.aspect.text
            if aspect_id == ORIGINAL:
                ratio = oriented
                text = ratio_text(*oriented) if oriented else ""
            elif aspect_id == FREE and locked and crop.aspect == FREE and size is not None:
                _, _, w_px, h_px = rect_px(crop, size)
                text = ratio_text(w_px, h_px)
            row.show_state(aspect_id == crop.aspect, ratio, text)

    def _on_measured(self, measurement) -> None:
        found = measurement.found
        text = ("Levelled from the horizon." if measurement.source == "horizon" else "Levelled from upright lines."
                ) if found else "No clear horizon or level lines; left as it was."
        color = theme.TEXT_DIM if found else theme.STATUS_WARN
        self._auto_note.setStyleSheet(f"color: {color}; font-size: {theme.FONT_EDIT_PX - 1}px;")
        self._auto_note.setText(text)
        self._auto_state = (self._session.photo, self._session.crop.angle)

    def _clear_note(self) -> None:
        self._auto_note.setText("")
        self._auto_state = None

    def note_text(self) -> str:
        return self._auto_note.text()

    # ---- widgets -> session ---------------------------------------------------------------
    def _on_slider(self, value: int) -> None:
        self._clear_note()
        self._session.set_crop_angle(value / self._angle_scale)

    def _on_row_clicked(self, aspect_id: str) -> None:
        self._session.set_crop_aspect(aspect_id)

    def _on_lock_clicked(self, checked: bool) -> None:
        self._session.set_crop_locked(checked)
        self._sync()  # the session decides (a platform shape cannot stay selected unlocked)

    # ---- for tests ----------------------------------------------------------------------
    def row(self, aspect_id: str) -> _AspectRow:
        """The row widget: ``.selected`` (bool) and ``.ratio_text()`` (the text at its right)."""
        return self._rows[aspect_id]

    def selected_aspect(self) -> str | None:
        return next((i for i, r in self._rows.items() if r.selected), None)
