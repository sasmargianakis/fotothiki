"""The edit panel: Reset, Auto and four folding sections: Light (six sliders), White balance (two sliders, As shot
and Pick a neutral), Image details (read-only, from the file) and Lens correction (Use lens profile, or Fix wide-angle
distortion). The body scrolls when the open sections are taller than the window. Talks to the edit session only."""

from __future__ import annotations

import html
from dataclasses import replace

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..core import cloud, lensfun, photoinfo
from ..core import lens as lensmod
from ..core.develop import AMOUNT_MAX, AMOUNT_MIN, EXPOSURE_MAX, EXPOSURE_MIN, EditSettings
from ..core.grade import WB_LIMIT
from ..core.lensprofile import LENSFUN
from ..core.library import is_raw
from ..editing import EditSession
from .icons import icon
from .widgets import CheckBox, ClickableLabel, IconWidget, ThinSlider, transparent


LENS_NOTE = "Straightens lines bent by GoPro, action-cam and ultra-wide phone lenses."
PROFILE_STORED = "Stored in this photo by the camera"
PROFILE_LENSFUN = "Lensfun database"
PROFILE_NONE = "No profile for {}."
PROFILE_NO_CAMERA = "No profile for {} with this camera."
PROFILE_MANY = "More than one lens fits."
PROFILE_NOT_MEASURED = "Not measured for this lens."
CHANGE_LENS, CHOOSE_LENS = "Change lens…", "Choose lens…"
PROFILE_NOT_RAW = "For RAW photos. Cameras often correct a JPEG themselves."
PROFILE_ELSEWHERE = "The profile is in the original, which is on the storage only."
# (field of ``LensSettings``, label)
_PROFILE_PARTS = (("lines", "Straighten lines"), ("fringes", "Remove colour fringes"), ("corners", "Brighten dark corners"))

# (field, label, slider minimum, maximum, step). Exposure is held in hundredths of a stop.
_ROWS = (
    ("exposure", "Exposure", round(EXPOSURE_MIN * 100), round(EXPOSURE_MAX * 100), 5),
    ("contrast", "Contrast", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("highlights", "Highlights", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("shadows", "Shadows", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("whites", "Whites", AMOUNT_MIN, AMOUNT_MAX, 1),
    ("blacks", "Blacks", AMOUNT_MIN, AMOUNT_MAX, 1),
)


_WB_ROWS = (("temp", "Temperature", theme.WB_TEMP_TRACK), ("tint", "Tint", theme.WB_TINT_TRACK))
PICK_NOTE = "Then click something that should be grey or white."

UNSIGNED = ("grain", "glow", "sharpen", "sharpen_protect", "denoise", "lens_amount")  # 0..100: shown without a sign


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
        f"#{name} #pickButton:checked:enabled {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG}; }}"
        + "".join(
            f"#{name} #{button} {{ border: none; padding: 0; font-weight: normal;"
            f" font-size: {theme.FONT_EDIT_PX}px; color: {theme.TEXT_DIM}; }}"
            f"#{name} #{button}:hover:enabled {{ background: transparent; color: {theme.TEXT}; }}"
            f"#{name} #{button}:disabled {{ color: {theme.TEXT_FAINT}; }}"
            for button in ("resetButton", "asShotButton"))
        +
        f"#{name} #hairline {{ background: {theme.LINE}; }}"
        f"#{name} #detailsStrip {{ background: {theme.BG_FIELD}; border-radius: {theme.DETAILS_STRIP_RADIUS}px; }}"
        f"#{name} #detailsRule {{ background: {theme.LINE_STRONG}; }}"
    )


class SliderRow(QWidget):
    """A slider with its name and value above it, for one field of the edit settings."""

    def __init__(self, field: str, label: str, minimum: int, maximum: int, step: int, default: int = 0,
                 track: tuple[str, ...] = ()):
        super().__init__()
        transparent(self)
        self.field = field
        self._shown = 0.0
        self.scale = 100 if field == "exposure" else 1
        self.name = QLabel(label)
        self.name.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        self.value = QLabel()
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider = ThinSlider(minimum, maximum, default, default=default, step=step, track=track)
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
    """A hairline, a heading with a chevron (and ``action`` at its right), and a body that the heading folds away."""

    toggled = Signal(bool)

    def __init__(self, title: str, body: QWidget, action: QWidget | None = None):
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
        if action is not None:
            head.addWidget(action)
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


def _note(text: str = "", color: str = theme.TEXT_FAINT, size: int = theme.FONT_SMALL_PX) -> QLabel:
    """A line of small text under a checkbox, level with the checkbox's own text."""
    note = QLabel(text)
    note.setWordWrap(True)
    note.setContentsMargins(theme.CHECK_PX + theme.CHECK_GAP, 0, 0, 0)
    note.setStyleSheet(f"color: {color}; font-size: {size}px;")
    note.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return note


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
        self.reset_button.setToolTip("Put the Light sliders, the white balance and the lens correction back")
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

        # ---- White balance
        balance, wbox = _column()
        self._wb_rows: dict[str, SliderRow] = {}
        for field, label, track in _WB_ROWS:
            row = SliderRow(field, label, -WB_LIMIT, WB_LIMIT, 1, track=track)
            row.slider.valueChanged.connect(lambda v, f=field: session.set_white_balance(**{f: v}))
            wbox.addWidget(row)
            self._wb_rows[field] = row
        self.pick_button = QPushButton("Pick a neutral")
        self.pick_button.setObjectName("pickButton")
        self.pick_button.setCheckable(True)
        self.pick_button.setFixedHeight(24)
        self.pick_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_button.clicked.connect(session.set_picking)
        pick_note = QLabel(PICK_NOTE)
        pick_note.setWordWrap(True)
        pick_note.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
        wbox.addWidget(self.pick_button, alignment=Qt.AlignmentFlag.AlignLeft)
        wbox.addWidget(pick_note)
        self.as_shot_button = QPushButton("As shot")
        self.as_shot_button.setObjectName("asShotButton")
        self.as_shot_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.as_shot_button.setFlat(True)
        self.as_shot_button.setToolTip("Put Temperature and Tint back to 0")
        self.as_shot_button.clicked.connect(lambda: session.set_white_balance(temp=0, tint=0))
        self._balance = _Section("White balance", balance, self.as_shot_button)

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
        self.profile_check = CheckBox("Use lens profile")
        self.profile_name = _note(color=theme.TEXT, size=theme.FONT_EDIT_PX)
        self.profile_name.setTextFormat(Qt.TextFormat.PlainText)  # it comes from the photo's file
        self.profile_note = _note()
        self.profile_note.setTextFormat(Qt.TextFormat.RichText)
        self.profile_note.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                                  | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.profile_note.linkActivated.connect(lambda _link: self.choose_lens())
        names, nbox = _column(0)
        nbox.addWidget(self.profile_name)
        nbox.addWidget(self.profile_note)
        self._profile_box, pbox = _column()
        pbox.setContentsMargins(theme.CHECK_PX + theme.CHECK_GAP, 0, 0, 0)
        self.profile_parts: dict[str, CheckBox] = {}
        self.part_notes: dict[str, QLabel] = {}
        for field, label in _PROFILE_PARTS:
            part = CheckBox(label, True)
            part.toggled.connect(lambda on, f=field: self._on_lens(**{f: on}))
            note = _note(PROFILE_NOT_MEASURED)
            both, column = _column(0)
            column.addWidget(part)
            column.addWidget(note)
            pbox.addWidget(both)
            self.profile_parts[field], self.part_notes[field] = part, note
        self.profile_check.toggled.connect(session.set_lens_profile)
        self.lens_check = CheckBox("Fix wide-angle distortion")
        self.lens_amount = SliderRow("lens_amount", "Amount", lensmod.AMOUNT_MIN, lensmod.AMOUNT_MAX, 1,
                                     default=lensmod.LensSettings().amount)
        self.lens_trim = CheckBox("Trim the curved edges", True)
        lbox.addWidget(self.profile_check)
        lbox.addWidget(names)
        lbox.addWidget(self._profile_box)
        lbox.addSpacing(theme.EDIT_BODY_GAP)
        lbox.addWidget(self.lens_check)
        lbox.addWidget(_note(LENS_NOTE))
        lbox.addWidget(self.lens_amount)
        lbox.addWidget(self.lens_trim)
        self._lens = _Section("Lens correction", lens)
        self._lens.toggled.connect(lambda _open: self._update_profile())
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
        content.addWidget(self._balance)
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
        session.pickingChanged.connect(self.pick_button.setChecked)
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
        for field, row in self._wb_rows.items():
            row.set_value(getattr(settings.grade, field))
        self.as_shot_button.setEnabled(bool(settings.grade.temp or settings.grade.tint))
        self.reset_button.setEnabled(not (settings.tone_is_default() and settings.lens_is_default()
                                          and settings.grade.is_default()))  # Reset takes the whole grade off
        lens = settings.lens
        for widget, value in ((self.lens_check, lens.on), (self.lens_trim, lens.trim),
                              (self.profile_check, lens.profile is not None)):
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
        self.pick_button.setEnabled(has_photo and self._session.source is not None)
        for row in (*self._rows.values(), *self._wb_rows.values()):
            row.setEnabled(has_photo)
        self._update_profile()
        self.lens_check.setEnabled(has_photo and self._session.settings.lens.profile is None)
        fixing = has_photo and self._session.settings.lens.on
        self.lens_amount.setEnabled(fixing)
        self.lens_trim.setEnabled(fixing)

    def _update_profile(self) -> None:
        """Use lens profile: the lens and its three ticks, or why this photo has none. Off while the wide-angle fix
        is on, and the other way round, or lines would be corrected twice. Lensfun is asked only while this can be seen."""
        path, lens = self._session.photo, self._session.settings.lens
        match = self._session.find_lens() if self._lens.is_open() and self.isVisible() else None
        profile, shot = self._session.lens_profile, self._session.shot
        name = note = link = ""
        if profile is not None:
            name = profile.lens
            note = PROFILE_LENSFUN if profile.source == LENSFUN else PROFILE_STORED
            if match is not None and match.known:
                note, link = f"{note} · ", CHANGE_LENS
        elif match is not None:
            lens_name = shot.lens or ("" if match.known else shot.model)
            if match.status == lensfun.MANY:
                name = lens_name or shot.model
                note, link = f'<span style="color: {theme.STATUS_WARN};">{PROFILE_MANY}</span> ', CHOOSE_LENS
            else:
                shown = (f'<span style="color: {theme.TEXT}; font-size: {theme.FONT_EDIT_PX}px;">'
                         f"{html.escape(lens_name)}</span>" if lens_name else "this lens")
                note = (PROFILE_NONE if match.known else PROFILE_NO_CAMERA).format(shown) + " "
                link = CHOOSE_LENS if match.known else ""
        elif path is not None and not is_raw(path):
            note = PROFILE_NOT_RAW
        elif path is not None:
            source = cloud.source_of(path)
            note = PROFILE_ELSEWHERE if source is not None and source[0] == "preview" else ""
        if link:
            note += f'<a href="#lens" style="color: {theme.TEXT};">{link}</a>'
        self.profile_name.setText(name)
        self.profile_name.setVisible(bool(name))
        self.profile_note.setText(note)
        self.profile_note.setVisible(bool(note))
        self._profile_box.setVisible(profile is not None)
        self.profile_check.setEnabled(profile is not None and not lens.on)
        for field, part in self.profile_parts.items():
            measured = profile is None or profile.has(field)
            part.setEnabled(lens.profile is not None and measured)
            part.blockSignals(True)
            part.setChecked(getattr(lens, field) and measured)
            part.blockSignals(False)
            self.part_notes[field].setVisible(not measured)

    def choose_lens(self) -> None:
        """"Choose lens…" and "Change lens…"."""
        from .lens_dialog import LensDialog

        match = self._session.find_lens()
        if match is None or not match.known:
            return
        photo, profile = self._session.photo, self._session.lens_profile
        dialog = LensDialog(self._session.shot, match, profile.lens if profile is not None else "", self.window())
        if dialog.exec() == dialog.DialogCode.Accepted and self._session.photo == photo:
            self._session.choose_lens(*dialog.chosen(), dialog.remember.isChecked())
        dialog.deleteLater()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_profile()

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

    def hideEvent(self, event) -> None:
        if not event.spontaneous():  # another panel or tool, the grid, full view; not a minimised window
            self._session.set_picking(False)
        super().hideEvent(event)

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
        """Whether a section is open: ``"light"``, ``"balance"``, ``"details"`` or ``"lens"``."""
        return self._section(name).is_open()

    def set_section_open(self, name: str, open_now: bool) -> None:
        self._section(name).set_open(open_now)

    def _section(self, name: str) -> _Section:
        return {"light": self._light, "balance": self._balance, "details": self._details, "lens": self._lens}[name]

    def scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def row(self, field: str) -> SliderRow:
        return self._rows.get(field) or self._wb_rows[field]
