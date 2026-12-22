"""The bar at the top of the grid: a card was put in, an import is going on in the background, or it is done."""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QToolButton, QWidget

from .. import theme
from ..core import importer
from ..state import AppState
from .icons import icon
from .import_dialog import progress_text, result_text
from .widgets import IconWidget

_OFFER, _COPYING, _DONE = "offer", "copying", "done"


class ImportBanner(QFrame):
    importRequested = Signal()  # open the Import dialog

    def __init__(self, state: AppState, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._mode = ""
        self._ejected = False
        self._note = ""  # a message that replaces the text for a while (the result of an eject)
        self.setObjectName("importBanner")
        self.setStyleSheet(
            f"#importBanner {{ background: {theme.BG_CELL_SELECTED}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: 8px; }}"
            f"QLabel {{ background: transparent; }}"
            f"QPushButton {{ background: transparent; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.RADIUS}px; padding: 0 16px; min-height: 28px; }}"
            f"QPushButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QPushButton#primary {{ background: {theme.ICON_ACTIVE_BG}; color: {theme.ICON_ACTIVE_FG};"
            f" border-color: {theme.ICON_ACTIVE_BG}; font-weight: bold; }}"
            f"QPushButton#primary:hover:enabled {{ background: {theme.TEXT}; }}"
            f"QToolButton {{ background: transparent; border: none; border-radius: {theme.RADIUS}px; }}"
            f"QToolButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            f"QProgressBar {{ background: {theme.BG_FIELD}; border: 1px solid {theme.LINE}; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background: {theme.ICON_ACTIVE_BG}; border-radius: 3px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 10, 12, 10)
        row.setSpacing(14)
        self._icon = IconWidget(icon("download-simple", theme.TEXT), theme.ICON_PX)
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(160, 8)
        self.primary = self._button(self._on_primary, primary=True)
        self.secondary = self._button(self._on_secondary)
        self.close_button = QToolButton()
        self.close_button.setIcon(icon("x", theme.TEXT_DIM))
        self.close_button.setIconSize(QSize(theme.ICON_PX - 6, theme.ICON_PX - 6))
        self.close_button.setFixedSize(theme.CONTROL_H - 6, theme.CONTROL_H - 6)
        self.close_button.setToolTip("Close")
        self.close_button.clicked.connect(self._on_close)
        row.addWidget(self._icon)
        row.addWidget(self.text)
        row.addWidget(self.progress)
        row.addStretch(1)
        row.addWidget(self.primary)
        row.addWidget(self.secondary)
        row.addWidget(self.close_button)

        state.cardsChanged.connect(self.refresh)
        state.importChanged.connect(self.refresh)
        state.ejectFinished.connect(self._on_ejected)
        self.refresh()

    def _button(self, slot, primary: bool = False) -> QPushButton:
        button = QPushButton()
        button.setFixedHeight(30)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(slot)
        return button

    def mode(self) -> str:
        return self._mode

    def refresh(self) -> None:
        state = self._state
        dim = '<span style="color:' + theme.TEXT_DIM + '">{}</span>'
        self.progress.setVisible(False)
        self.close_button.setVisible(False)
        self.primary.setVisible(True)
        self.secondary.setVisible(True)
        self.secondary.setEnabled(True)
        if state.import_running and state.import_hidden:
            self._mode = _COPYING
            fd, ft, bd, bt = state.importer.progress
            card = state.import_card
            status = "Stopping…" if state.importer.stopping else progress_text(min(fd + 1, ft), ft, bd, bt)
            self.text.setText(f"<b>Importing from “{card.label if card else ''}”.</b> " + dim.format(status))
            self.progress.setRange(0, 1000)  # permille: a card can hold more than a 32-bit bar counts
            self.progress.setValue(bd * 1000 // bt if bt else 0)
            self.progress.setVisible(True)
            self.primary.setText("Show")
            self.secondary.setText("Cancel")
            self.secondary.setEnabled(not state.importer.stopping)
        elif state.import_hidden and state.import_report is not None:
            self._mode = _DONE
            report, card = state.import_report, state.import_card
            first, second = result_text(report)
            tip = ""
            if sys.platform == "win32":  # no eject on Windows: say how to take the card out (short: the bar is one line)
                second = f"{second} Safely remove the card before taking it out."
                tip = importer.EJECT_HINT_WINDOWS
            self.text.setText(self._note or f"<b>{first}</b> " + dim.format(second))
            self.text.setToolTip(tip)
            self.primary.setText("Show photos")
            self.primary.setVisible(bool(report.folders))
            self.secondary.setText("Eject card")
            self.secondary.setVisible(sys.platform != "win32" and card is not None
                                      and card.mount.exists() and not self._ejected)
            self.close_button.setVisible(True)
        else:
            card = state.banner_card()
            if card is None:
                self._mode, self._note, self._ejected = "", "", False
                self.setVisible(False)
                return
            self._mode = _OFFER
            count = len(card.files)
            taken = importer.date_range_text(card.first_taken.date(), card.last_taken.date())
            self.text.setText(f"<b>Card “{card.label}” is in.</b> " +
                              dim.format(f"{count} new photo{'' if count == 1 else 's'}, taken {taken}."))
            self.primary.setText("Import…")
            self.secondary.setText("Not now")
        self.setVisible(True)

    def _on_primary(self) -> None:
        if self._mode == _DONE:
            self._state.show_imported_photos()
            self._state.clear_import_result()
        else:
            self.importRequested.emit()

    def _on_secondary(self) -> None:
        if self._mode == _OFFER:
            card = self._state.banner_card()
            if card is not None:
                self._state.dismiss_card(card)
        elif self._mode == _COPYING:
            self._state.cancel_import()
        elif self._mode == _DONE:
            self.secondary.setEnabled(False)
            self._state.eject_import_card()

    def _on_close(self) -> None:
        self._note, self._ejected = "", False
        self._state.clear_import_result()

    def _on_ejected(self, ok: bool, message: str) -> None:
        if self._mode != _DONE:
            return
        self._ejected = ok
        self._note = (message or "The card was ejected. You can take it out.") if ok else \
            f"Could not eject the card: {message or 'unknown error'}."
        self.refresh()
