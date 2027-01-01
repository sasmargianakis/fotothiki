"""The Effects panel: Reset, the Look sliders (Texture, Dehaze, Vignette, Grain, Glow) and Detail (Sharpen, Denoise).
Talks to the edit session only; built like the Edit panel."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import theme
from ..core.develop import AMOUNT_MAX, AMOUNT_MIN, EditSettings
from ..editing import EditSession
from .edit_panel import SliderRow, panel_style
from .icons import icon
from .widgets import ClickableLabel, IconWidget, transparent

# (section, [(field, label, minimum, maximum)])
_SECTIONS = (
    ("Look", (
        ("texture", "Texture", AMOUNT_MIN, AMOUNT_MAX),
        ("dehaze", "Dehaze", AMOUNT_MIN, AMOUNT_MAX),
        ("vignette", "Vignette", AMOUNT_MIN, AMOUNT_MAX),
        ("grain", "Grain", 0, AMOUNT_MAX),
        ("glow", "Glow", 0, AMOUNT_MAX),
    )),
    ("Detail", (
        ("sharpen", "Sharpen", 0, AMOUNT_MAX),
        ("sharpen_protect", "Protect smooth areas", 0, AMOUNT_MAX),
        ("denoise", "Denoise", 0, AMOUNT_MAX),
    )),
)
_DETAIL_HINT = "Zoom to 100 % to judge sharpening and noise."


class _Section(QWidget):
    """A heading with a chevron that folds the rows below it."""

    def __init__(self, title: str, body: QWidget):
        super().__init__()
        transparent(self)
        self.body = body
        self._chevron = IconWidget(icon("caret-down", theme.TEXT), 14)
        self.label = ClickableLabel(title)
        self.label.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX}px;")
        self.label.clicked.connect(self.toggle)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self._chevron)
        row.addWidget(self.label)
        row.addStretch(1)

    def toggle(self) -> None:
        open_now = self.body.isHidden()
        self.body.setVisible(open_now)
        self._chevron._icon = icon("caret-down" if open_now else "caret-right", theme.TEXT)
        self._chevron.update()

    def is_open(self) -> bool:
        return not self.body.isHidden()


class EffectsPanel(QFrame):
    def __init__(self, session: EditSession, parent: QWidget | None = None):
        super().__init__(parent)
        self._session = session
        self.setObjectName("effectsPanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setStyleSheet(panel_style("effectsPanel"))

        title = QLabel("Effects")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")
        self.reset_button = QPushButton("Reset")
        self.reset_button.setObjectName("resetButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setFlat(True)
        self.reset_button.setToolTip("Put every effect back to its starting value")
        self.reset_button.clicked.connect(session.reset_effects)
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.reset_button)

        # The sections scroll when the window is too low for them; the header stays.
        self._content = transparent(QWidget())
        layout = QVBoxLayout(self._content)
        layout.setSpacing(14)
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._content)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        self._scroll.verticalScrollBar().rangeChanged.connect(self._fit_margins)
        self._fit_margins()
        header.setContentsMargins(theme.EDIT_PAD, 0, theme.EDIT_PAD, 0)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 20, 0, 16)
        outer.setSpacing(14)
        outer.addLayout(header)
        outer.addWidget(self._scroll, 1)

        self._rows: dict[str, SliderRow] = {}
        self._sections: dict[str, _Section] = {}
        for title_text, rows in _SECTIONS:
            layout.addWidget(self._hairline())
            body = transparent(QWidget())
            body_layout = QVBoxLayout(body)
            body_layout.setContentsMargins(0, 0, 0, 0)
            body_layout.setSpacing(8)
            for field, label, lo, hi in rows:
                row = SliderRow(field, label, lo, hi, 1, default=getattr(EditSettings(), field))
                row.slider.valueChanged.connect(lambda v, r=row: self._session.update(**{r.field: v}))
                body_layout.addWidget(row)
                self._rows[field] = row
            if title_text == "Detail":
                hint = QLabel(_DETAIL_HINT)
                hint.setWordWrap(True)
                hint.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_SMALL_PX}px;")
                body_layout.addWidget(hint)
            section = _Section(title_text, body)
            self._sections[title_text] = section
            layout.addWidget(section)
            layout.addWidget(body)
        layout.addStretch(1)

        session.settingsChanged.connect(self._on_settings)
        self._on_settings(session.settings)

    def _fit_margins(self, *_args) -> None:
        """The sections keep the panel's side margin; a scroll bar, when shown, sits inside the right one."""
        bar = self._scroll.verticalScrollBar()
        right = theme.EDIT_PAD - (bar.sizeHint().width() if bar.maximum() > bar.minimum() else 0)
        self._content.layout().setContentsMargins(theme.EDIT_PAD, 0, max(0, right), 0)

    @staticmethod
    def _hairline() -> QFrame:
        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        return line

    def _on_settings(self, settings: EditSettings) -> None:
        for field, row in self._rows.items():
            row.set_value(getattr(settings, field))
        self.reset_button.setEnabled(not settings.effects_is_default())
        has_photo = self._session.photo is not None
        for field, row in self._rows.items():
            row.setEnabled(has_photo and (field != "sharpen_protect" or settings.sharpen > 0))

    def row(self, field: str) -> SliderRow:
        return self._rows[field]

    def section(self, title: str) -> _Section:
        return self._sections[title]
