"""The edit panel: Reset, Auto and three folding sections: Light (six sliders), Image details (read-only,
from the file) and Lens correction. The body scrolls when the open sections are taller than the window.
Talks to the edit session only."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..core import lens as lensmod
from ..core import photoinfo
from ..core.develop import AMOUNT_MAX, AMOUNT_MIN, EXPOSURE_MAX, EXPOSURE_MIN, EditSettings
from ..editing import EditSession
from .icons import icon
from .widgets import CheckBox, ClickableLabel, IconWidget, ThinSlider, transparent


LENS_NOTE = "Straightens lines bent by GoPro, action-cam and ultra-wide phone lenses."

# (field, label, slider minimum, maximum, step). Exposure is held in hundredths of a stop.
_ROWS = (
    ("exposure", "Exposure", round(EXPOSURE_MIN * 100), round(EXPOSURE_MAX * 100), 5),
    ("contrast", "Contrast", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("highlights", "Highlights", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("shadows", "Shadows", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("whites", "Whites", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("blacks", "Blacks", AMOUNT_MIN, AMOUNT_MAX, 1),
)


UNSIGNED = ("grain", "glow", "denoise", "lens_amount")  # 0..100 sliders: shown without a sign


def format_value(field: str, value: float) -> str:
    """Exposure as +0.50 / 0.00, 0..100 amounts as plain numbers, the others as signed integers (0 unsigned)."""
    if field == "exposure":
        return "0.00" if round(value, 2) == 0 else f"{value:+.2f}"
    if field in UNSIGNED:
        return f"{int(value)}"
    return "0" if value == 0 else f"{int(value):+d}"


def panel_style(name: str) -> str:
    """The style sheet of a right-side panel whose object name is ``name`` (Edit, Effects)."""
    return (
        f"#{name} {{ background: {theme.BG_PANEL}; border-left: 1px solid {theme.LINE}; }}"
        f"#{name} QLabel, #{name} QWidget[transparent=\"true\"] {{ background: transparent; }}"
        f"#{name} QPushButton {{ background: transparent; border: 1px solid {theme.LINE_STRONG};"
        f" border-radius: 4px; padding: 0 12px; font-size: {theme.FONT_SMALL_PX}px; font-weight: bold; }}"
        f"#{name} QPushButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
        f"#{name} QPushButton:disabled {{ color: {theme.TEXT_FAINT}; border-color: {theme.LINE}; }}"
        f"#{name} #resetButton {{ border: none; padding: 0; font-weight: normal;"
        f" font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT_DIM}; }}"
        f"#{name} #resetButton:hover:enabled {{ background: transparent; color: {theme.TEXT}; }}"
        f"#{name} #resetButton:disabled {{ color: {theme.TEXT_FAINT}; }}"
        f"#{name} #hairline {{ background: {theme.LINE}; }}"
        f"#{name} #detailsStrip {{ background: {theme.BG_FIELD}; border-radius: {theme.DETAILS_STRIP_RADIUS}px; }}"
        f"#{name} #detailsRule {{ background: {theme.LINE_STRONG}; }}"
    )


class SliderRow(QWidget):
    """A slider with its name and value above it, for one field of the edit settings."""

    def __init__(self, field: str, label: str, minimum: int, maximum: int, step: int, default: int = 0):
        super().__init__()
        transparent(self)
        self.field = field
        self._shown = 0.0
        self.scale = 100 if field == "exposure" else 1
        self.name = QLabel(label)
        self.name.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        self.value = QLabel()
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider = ThinSlider(minimum, maximum, default, default=default, step=step)
        self.slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.slider.setToolTip(f"{label}. Double-click to reset; arrow keys nudge it.")
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.name)
        top.addStretch(1)
        top.addWidget(self.value)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(top)
        layout.addWidget(self.slider)
        self.setFixedHeight(theme.EDIT_ROW_H)
        self.show_value(float(default) / self.scale)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange:
            self.show_value(self._shown)  # the value's colour follows the row's state
        super().changeEvent(event)

    def show_value(self, value: float) -> None:
        self._shown = value
        self.value.setText(format_value(self.field, value))
        color = theme.TEXT if round(value, 2) != 0 else theme.TEXT_DIM
        if not self.isEnabled():
            color = theme.TEXT_FAINT
        self.value.setStyleSheet(f"color: {color}; font-size: {theme.FONT_EDIT_PX}px;")

    def set_value(self, value: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(round(value * self.scale))
        self.slider.blockSignals(False)
        self.show_value(value)


class _Section(QWidget):
    """A hairline, a heading with a chevron, and a body that the heading folds away."""

    toggled = Signal(bool)

    def __init__(self, title: str, body: QWidget):
        super().__init__()
        transparent(self)
        self.body = body
        hairline = QFrame()
        hairline.setObjectName("hairline")
        hairline.setFixedHeight(1)
        self._chevron = IconWidget(icon("caret-down", theme.TEXT), 14)
        self.label = ClickableLabel(title)
        self.label.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX}px;")
        self.label.clicked.connect(self.toggle)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        head.addWidget(self._chevron)
        head.addWidget(self.label)
        head.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.EDIT_SECTION_GAP)
        layout.addWidget(hairline)
        layout.addLayout(head)
        layout.addWidget(body)

    def toggle(self) -> None:
        self.set_open(self.body.isHidden())

    def set_open(self, open_now: bool) -> None:
        self.body.setVisible(open_now)
        self._chevron.setIcon(icon("caret-down" if open_now else "caret-right", theme.TEXT))
        self.toggled.emit(open_now)

    def is_open(self) -> bool:
        return not self.body.isHidden()


def _column(spacing: int = theme.EDIT_BODY_GAP) -> tuple[QWidget, QVBoxLayout]:
    box = transparent(QWidget())
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    return box, layout


class EditPanel(QFrame):
    def __init__(self, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._session = session
        self._shown_photo = None
        self._details_key: tuple | None = None
        self.setObjectName("editPanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setStyleSheet(panel_style("editPanel"))

        title = QLabel("Edit")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")
        self.reset_button = QPushButton("Reset")
        self.reset_button.setObjectName("resetButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setFlat(True)
        self.reset_button.setToolTip("Put the Light sliders and the lens correction back")
        self.reset_button.clicked.connect(session.reset)
        header = QHBoxLayout()
        header.setContentsMargins(theme.EDIT_PAD, 0, theme.EDIT_PAD, 0)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.reset_button)

        self.auto_button = QPushButton("Auto")
        self.auto_button.setFixedHeight(24)
        self.auto_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_button.clicked.connect(lambda: session.auto())
        auto_row = QHBoxLayout()
        auto_row.setContentsMargins(theme.EDIT_PAD, 0, theme.EDIT_PAD, 0)
        auto_row.addWidget(self.auto_button)
        auto_row.addStretch(1)

        # ---- Light
        light, body = _column()
        self._rows: dict[str, SliderRow] = {}
        for field, label, lo, hi, step in _ROWS:
            row = SliderRow(field, label, lo, hi, step)
            row.slider.valueChanged.connect(lambda v, r=row: self._on_slider(r, v))
            body.addWidget(row)
            self._rows[field] = row
        self._light = _Section("Light", light)

        # ---- Image details (read-only)
        details, dbox = _column()
        self._strip = QFrame()
        self._strip.setObjectName("detailsStrip")
        self._strip.setFixedHeight(theme.DETAILS_STRIP_H)
        self._strip_layout = QHBoxLayout(self._strip)
        self._strip_layout.setContentsMargins(0, 0, 0, 0)
        self._strip_layout.setSpacing(0)
        self._info_box, self._info_layout = _column(theme.DETAILS_ROW_GAP)
        self._no_photo = QLabel("No photo")
        self._no_photo.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_EDIT_PX}px;")
        dbox.addWidget(self._strip)
        dbox.addWidget(self._info_box)
        dbox.addWidget(self._no_photo)
        self._details = _Section("Image details", details)

        # ---- Lens correction
        lens, lbox = _column()
        self.lens_check = CheckBox("Fix wide-angle distortion")
        note = QLabel(LENS_NOTE)
        note.setWordWrap(True)
        note.setContentsMargins(theme.CHECK_PX + theme.CHECK_GAP, 0, 0, 0)
        note.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
        note.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.lens_amount = SliderRow("lens_amount", "Amount", lensmod.AMOUNT_MIN, lensmod.AMOUNT_MAX, 1,
                                     default=lensmod.LensSettings().amount)
        self.lens_trim = CheckBox("Trim the curved edges", True)
        lbox.addWidget(self.lens_check)
        lbox.addWidget(note)
        lbox.addWidget(self.lens_amount)
        lbox.addWidget(self.lens_trim)
        self._lens = _Section("Lens correction", lens)
        self.lens_check.toggled.connect(lambda on: self._on_lens(on=on))
        self.lens_amount.slider.valueChanged.connect(lambda v: self._on_lens(amount=v))
        self.lens_trim.toggled.connect(lambda on: self._on_lens(trim=on))

        self._message = QLabel()
        self._message.setWordWrap(True)
        self._message.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_SMALL_PX}px;")
        self._message.hide()

        # the sections scroll when they are taller than the window
        self._content, content = _column(theme.EDIT_SECTION_GAP)
        content.addWidget(self._light)
        content.addWidget(self._details)
        content.addWidget(self._lens)
        content.addStretch(1)
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setWidget(self._content)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        self._scroll.verticalScrollBar().rangeChanged.connect(self._fit_margins)
        self._fit_margins()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 20, 0, 16)
        layout.setSpacing(theme.EDIT_SECTION_GAP)
        layout.addLayout(header)
        layout.addLayout(auto_row)
        layout.addWidget(self._scroll, 1)
        message_row = QHBoxLayout()
        message_row.setContentsMargins(theme.EDIT_PAD, 0, theme.EDIT_PAD, 0)
        message_row.addWidget(self._message)
        layout.addLayout(message_row)

        session.settingsChanged.connect(self._on_settings)
        session.sourceChanged.connect(self._on_source)
        session.saveFailed.connect(self._on_save_failed)
        self._on_settings(session.settings)
        self._update_enabled()

    def _fit_margins(self, *_args) -> None:
        """The sections keep the panel's side margin; a scroll bar, when shown, sits inside the right one."""
        bar = self._scroll.verticalScrollBar()
        right = theme.EDIT_PAD - (bar.sizeHint().width() if bar.maximum() > bar.minimum() else 0)
        self._content.layout().setContentsMargins(theme.EDIT_PAD, 0, max(0, right), 0)

    # ---- state -> widgets ---------------------------------------------------------------
    def _on_settings(self, settings: EditSettings) -> None:
        for field, row in self._rows.items():
            row.set_value(getattr(settings, field))
        self.reset_button.setEnabled(not settings.tone_is_default() or not settings.lens_is_default())
        lens = settings.lens
        for widget, value in ((self.lens_check, lens.on), (self.lens_trim, lens.trim)):
            widget.blockSignals(True)
            widget.setChecked(value)
            widget.blockSignals(False)
        self.lens_amount.set_value(lens.amount)
        if self._session.photo != self._shown_photo:
            self._shown_photo = self._session.photo
            self._message.hide()  # the failure note belongs to the photo it was raised for
        self._refresh_details()
        self._update_enabled()

    def _on_source(self) -> None:
        self._refresh_details()  # the decoded size arrived (or went)
        self._update_enabled()

    def _update_enabled(self) -> None:
        has_photo = self._session.photo is not None
        self.auto_button.setEnabled(has_photo and self._session.source is not None)
        for row in self._rows.values():
            row.setEnabled(has_photo)
        self.lens_check.setEnabled(has_photo)
        fixing = has_photo and self._session.settings.lens.on
        self.lens_amount.setEnabled(fixing)
        self.lens_trim.setEnabled(fixing)

    def _refresh_details(self) -> None:
        """Fill Image details from the current photo's file; the decoded size stands in for what EXIF lacks."""
        path = self._session.photo
        size = self._session.image_size()
        key = (path, size)
        if key == self._details_key:
            return
        self._details_key = key
        self._clear_details()
        self._no_photo.setVisible(path is None)
        summary, rows = [], []
        if path is not None:
            info = photoinfo.read(path)
            summary, rows = photoinfo.summary(info), photoinfo.rows(info, size)
        for i, text in enumerate(summary):
            if i:
                rule = QFrame()
                rule.setObjectName("detailsRule")
                rule.setFixedSize(1, theme.DETAILS_RULE_H)
                self._strip_layout.addWidget(rule)
            cell = QLabel(text)
            cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)  # equal columns
            cell.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_EDIT_PX}px;")
            self._strip_layout.addWidget(cell, 1)
        self._strip.setVisible(bool(summary))
        for name, value in rows:
            label = QLabel(name)
            label.setFixedWidth(theme.DETAILS_LABEL_W)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
            text = QLabel(value)
            text.setWordWrap(True)
            text.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            text.setStyleSheet(f"font-size: {theme.FONT_EDIT_PX}px;")
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            line.addWidget(label)
            line.addWidget(text, 1)
            self._info_layout.addLayout(line)
        self._info_box.setVisible(bool(rows))

    def _clear_details(self) -> None:
        for layout in (self._strip_layout, self._info_layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
                elif item.layout() is not None:
                    inner = item.layout()
                    while inner.count():
                        inner_item = inner.takeAt(0)
                        if inner_item.widget() is not None:
                            inner_item.widget().deleteLater()

    def _on_save_failed(self, text: str) -> None:
        self._message.setText(text)
        self._message.show()

    # ---- widgets -> session ----------------------------------------------------------------
    def _on_slider(self, row: SliderRow, value: int) -> None:
        self._session.update(**{row.field: value / row.scale if row.scale != 1 else value})

    def _on_lens(self, **fields) -> None:
        self._session.set_lens(replace(self._session.settings.lens, **fields))

    def _toggle_section(self) -> None:
        self._light.toggle()

    def section_open(self, name: str = "light") -> bool:
        """Whether a section is open: ``"light"``, ``"details"`` or ``"lens"``."""
        return {"light": self._light, "details": self._details, "lens": self._lens}[name].is_open()

    def set_section_open(self, name: str, open_now: bool) -> None:
        {"light": self._light, "details": self._details, "lens": self._lens}[name].set_open(open_now)

    def scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def row(self, field: str) -> SliderRow:
        return self._rows[field]
