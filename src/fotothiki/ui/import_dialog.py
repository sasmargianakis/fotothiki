"""The Import dialog: pick a card, a base folder and optional day names, then copy.

It looks and behaves like the Export dialog: the same frame, header, footer and buttons. The copy itself runs
in ``AppState.importer`` (one worker thread), not here, so "Hide" can close the dialog while it goes on; the
banner shows it then. Closing the dialog any other way while it copies stops the copy first.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..cards import CardInfo
from ..core import importer
from ..core.importer import LAYOUT_DAY, LAYOUT_YEAR_DAY, ImportPlan
from ..state import AppState, ImportPrefs
from .export_dialog import (
    DIALOG_W,
    OptionRow,
    PathField,
    _FitScrollArea,
    _label,
    _section,
    _style_sheet,
    build_header,
    drag_window_by_header,
    plural,
)
from .icons import icon
from .widgets import DropdownPicker, SegmentedControl

LEFT_W = 260
LAYOUT_KEYS = (LAYOUT_YEAR_DAY, LAYOUT_DAY)
NAME_MAX = 60


class _DaysScroll(_FitScrollArea):
    MAX_H = 330


def import_summary(files: int, size: int) -> str:
    return f"{plural(files, 'file')} · {importer.size_text(size)}"


def progress_text(done: int, total: int, bytes_done: int, bytes_total: int) -> str:
    return (f"Copying {done} of {total} · {importer.size_text(bytes_done, unit_of=bytes_total)} of "
            f"{importer.size_text(bytes_total)}")


def result_text(report, card_label: str = "") -> tuple[str, str]:
    """``(what happened, dim second sentence)`` for the done footer."""
    folders = plural(len(report.folders), "folder")
    got = plural(report.imported, "photo")
    if report.cancelled:
        first = f"Stopped. {got} imported" + (f" into {folders}." if report.imported else ".")
    elif report.imported == 0:
        first = "No photos were imported."
    else:
        first = f"Imported {got} into {folders}."
    if report.failed:
        first = first.rstrip(".") + f"; {len(report.failed)} could not be copied."
    return first, "The card was left as it was."


def _extra_style() -> str:
    t = theme
    rules = [
        ("#cardPicker", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QLineEdit", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                      f" padding: 0 10px; min-height: {t.CONTROL_H - 2}px; selection-background-color: {t.BG_SELECTED};"),
        ("QLineEdit:focus", f"border-color: {t.TEXT_DIM};"),
        ('QLabel[role="strong"]', "font-weight: bold;"),
        ('QLabel[role="faint"]', f"color: {t.TEXT_FAINT}; font-size: {t.FONT_SMALL_PX + 1}px;"),
        ('QLabel[role="value"]', f"color: {t.TEXT_DIM};"),
    ]
    return "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in rules)


class _CountRow(QWidget):
    """A label at the left and a dim value at the right."""

    def __init__(self, text: str, dim_label: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.label = _label(text, "dim" if dim_label else "plain")
        self.value = _label("", "value")
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label)
        row.addStretch(1)
        row.addWidget(self.value)
        self.setFixedHeight(24)

    def set_value(self, text: str) -> None:
        self.value.setText(text)


class _DayRow(QWidget):
    """One day: its folder name and photo count, and a field for an optional name."""

    def __init__(self, day: date, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.day = day
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 6, 0, 6)
        row.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = _label("", "strong")
        self.detail = _label("", "faint")
        texts.addWidget(self.title)
        texts.addWidget(self.detail)
        self.edit = QLineEdit(name)
        self.edit.setPlaceholderText("Add a name")
        self.edit.setMaxLength(NAME_MAX)
        self.edit.setFixedWidth(200)
        self.edit.setFixedHeight(theme.CONTROL_H)
        row.addLayout(texts, 1)
        row.addWidget(self.edit)


class ImportDialog(QDialog):
    PAGE_FORM, PAGE_COPYING, PAGE_DONE = 0, 1, 2

    def __init__(self, state: AppState, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self.setObjectName("importDialog")
        self.setWindowTitle("Import")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(DIALOG_W + 120)
        self.setStyleSheet(_style_sheet() + "\n" + _extra_style())

        prefs = state.import_prefs()
        self._base = prefs.base
        self._layout_key = prefs.layout
        self._open_when_done = prefs.open_when_done
        self._names: dict[date, str] = {}
        self._cards: list[CardInfo] = []
        self._card: CardInfo | None = None
        self._plan: ImportPlan | None = None
        self._day_rows: dict[date, _DayRow] = {}
        self._loading = True
        self._closing_result: int | None = None
        self._page = self.PAGE_FORM
        self._ejected = False

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = self._frame_layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self._header = build_header("Import", self.reject)
        layout.addWidget(self._header)
        self.body = QStackedWidget()
        self.body.addWidget(self._build_form())
        spacer = QWidget()
        spacer.setFixedHeight(28)
        self.body.addWidget(spacer)
        layout.addWidget(self.body)
        self.footer = QStackedWidget()
        self.footer.setObjectName("dlgFooter")
        self.footer.addWidget(self._build_form_footer())
        self.footer.addWidget(self._build_copy_footer())
        self.footer.addWidget(self._build_done_footer())
        layout.addWidget(self.footer)

        state.cardsChanged.connect(self._on_cards_changed)
        state.importChanged.connect(self._on_import_changed)
        state.ejectFinished.connect(self._on_eject_finished)
        self._loading = False
        state.set_import_hidden(False)
        self._on_cards_changed()
        state.cards.refresh()
        if state.import_running:
            self._show_page(self.PAGE_COPYING)
            self._on_import_changed()
        elif state.import_report is not None:
            self._show_done()
        else:
            self._show_page(self.PAGE_FORM)

    # ---- construction ----------------------------------------------------------------------
    def _build_form(self) -> QWidget:
        body = QWidget()
        columns = QHBoxLayout(body)
        columns.setContentsMargins(22, 18, 22, 20)
        columns.setSpacing(36)

        left = QWidget()
        left.setFixedWidth(LEFT_W)
        v = QVBoxLayout(left)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(_section("From"))
        v.addSpacing(6)
        self.card_picker = DropdownPicker("No card found")
        self.card_picker.currentChanged.connect(self._on_card_picked)
        v.addWidget(self.card_picker)
        v.addSpacing(12)
        self.new_row = _CountRow("New photos")
        self.skipped_row = _CountRow("Already imported", dim_label=True)
        self.taken_row = _CountRow("Taken", dim_label=True)
        for row in (self.new_row, self.skipped_row, self.taken_row):
            v.addWidget(row)
        v.addSpacing(14)
        self.open_row = OptionRow("Open the folder when done")
        self.open_row.setChecked(self._open_when_done)
        self.open_row.toggled.connect(self._on_open_toggled)
        v.addWidget(self.open_row)
        v.addSpacing(20)
        v.addWidget(_section("Into"))
        v.addSpacing(6)
        into = QHBoxLayout()
        into.setSpacing(8)
        self.path_field = PathField()
        self.path_field.setPath(self._base)
        self.browse_button = QToolButton()
        self.browse_button.setIcon(icon("folder-open", theme.TEXT))
        self.browse_button.setIconSize(QSize(theme.ICON_PX - 2, theme.ICON_PX - 2))
        self.browse_button.setFixedSize(theme.CONTROL_H, theme.CONTROL_H)
        self.browse_button.setToolTip("Choose another folder")
        self.browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_button.clicked.connect(self.browse)
        into.addWidget(self.path_field, 1)
        into.addWidget(self.browse_button)
        v.addLayout(into)
        v.addSpacing(20)
        v.addWidget(_section("Folders"))
        v.addSpacing(6)
        self.layout_control = SegmentedControl(["Year / day", "Day only"], LAYOUT_KEYS.index(self._layout_key))
        self.layout_control.currentChanged.connect(self._on_layout)
        v.addWidget(self.layout_control)
        v.addStretch(1)

        right = QWidget()
        r = QVBoxLayout(right)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(0)
        r.addWidget(_section("Day folders"))
        r.addSpacing(6)
        self._days_widget = QWidget()
        self._days_layout = QVBoxLayout(self._days_widget)
        self._days_layout.setContentsMargins(0, 0, 8, 0)
        self._days_layout.setSpacing(0)
        self.empty_label = _label("", "dim")
        self.empty_label.setWordWrap(True)
        self._days_layout.addWidget(self.empty_label)
        self._rows_box = QVBoxLayout()
        self._rows_box.setSpacing(0)
        self._days_layout.addLayout(self._rows_box)
        self._days_layout.addSpacing(12)
        self.create_title = _label("Will create:", "faint")
        self.create_text = _label("", "value")
        self.create_text.setWordWrap(True)
        self.exists_title = _label("Adding to folders that exist:", "faint")
        self.exists_text = _label("", "value")
        self.exists_text.setWordWrap(True)
        for w in (self.create_title, self.create_text, self.exists_title, self.exists_text):
            self._days_layout.addWidget(w)
        self._days_layout.addStretch(1)
        self._days_scroll = _DaysScroll()
        self._days_scroll.setWidgetResizable(True)
        self._days_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._days_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._days_scroll.setWidget(self._days_widget)
        self._days_widget.setProperty("transparent", True)
        r.addWidget(self._days_scroll, 1)
        r.addStretch(1)

        columns.addWidget(left)
        columns.addWidget(right, 1)
        return body

    def _button(self, text: str, slot, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(slot)
        return button

    def _build_form_footer(self) -> QWidget:
        footer = QWidget()
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        self.summary = _label("", "dim")
        self.cancel_button = self._button("Cancel", self.reject)
        self.import_button = self._button("Import", self.start_import, primary=True)
        self.import_button.setDefault(True)
        row.addWidget(self.summary, 1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.import_button)
        return footer

    def _build_copy_footer(self) -> QWidget:
        footer = QWidget()
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(14)
        self.copy_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(180, 8)
        self.stop_button = self._button("Cancel", self.cancel_run)
        self.hide_button = self._button("Hide", self.hide_import)
        row.addWidget(self.copy_label)
        row.addWidget(self.progress)
        row.addStretch(1)
        row.addWidget(self.stop_button)
        row.addWidget(self.hide_button)
        return footer

    def _build_done_footer(self) -> QWidget:
        footer = QWidget()
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        self.done_label = QLabel("")
        self.done_label.setWordWrap(True)
        self.done_label.setTextFormat(Qt.TextFormat.RichText)
        self.eject_button = self._button("Eject card", self.eject)
        self.show_button = self._button("Show photos", self.show_photos, primary=True)
        row.addWidget(self.done_label, 1)
        row.addWidget(self.eject_button)
        row.addWidget(self.show_button)
        return footer

    # ---- the form ----------------------------------------------------------------------------
    @property
    def page(self) -> str:
        return ("form", "copying", "done")[self._page]

    def card(self) -> CardInfo | None:
        return self._card

    def plan(self) -> ImportPlan | None:
        return self._plan

    def base(self) -> Path:
        return self._base

    def layout_key(self) -> str:
        return self._layout_key

    def names(self) -> dict[date, str]:
        return {d: t for d, t in self._names.items() if t.strip()}

    def set_base(self, path: Path) -> None:
        self._base = Path(path)
        self.path_field.setPath(self._base)
        self._refresh()

    def browse(self) -> None:
        start = str(self._base if self._base.is_dir() else self._base.parent)
        chosen = QFileDialog.getExistingDirectory(self, "Import photos into", start)
        if chosen:
            self.set_base(Path(chosen))

    def set_layout(self, key: str) -> None:
        self.layout_control.setCurrentIndex(LAYOUT_KEYS.index(key))

    def set_day_name(self, day: date, text: str) -> None:
        row = self._day_rows.get(day)
        if row is not None:
            row.edit.setText(text)
        else:
            self._names[day] = text
            self._refresh()

    def _on_layout(self, index: int) -> None:
        self._layout_key = LAYOUT_KEYS[index]
        self._rebuild_days()
        self._refresh()

    def _on_open_toggled(self, on: bool) -> None:
        self._open_when_done = on
        self._refresh()

    def prefs(self) -> ImportPrefs:
        return ImportPrefs(self._base, self._layout_key, self._open_when_done)

    def _on_card_picked(self, index: int) -> None:
        if 0 <= index < len(self._cards):
            self._card = self._cards[index]
            self._names.clear()
            self._rebuild_days()
            self._refresh()

    def _on_cards_changed(self) -> None:
        if self._loading:
            return
        keep = self._card.mount if self._card is not None else None
        self._cards = self._state.cards.cards
        index = next((i for i, c in enumerate(self._cards) if c.mount == keep), 0)
        self.card_picker.blockSignals(True)
        self.card_picker.setItems([f"SD card · {c.label}" for c in self._cards], index)
        self.card_picker.blockSignals(False)
        card = self._cards[index] if self._cards else None
        if self._page == self.PAGE_FORM and card != self._card:
            if card is None or self._card is None or card.mount != self._card.mount:
                self._names.clear()
            self._card = card
            self._rebuild_days()
        self._refresh()

    def _rebuild_days(self) -> None:
        while self._rows_box.count():
            item = self._rows_box.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)  # out of the layout at once, so the dialog's size is right now
                item.widget().deleteLater()
        self._day_rows.clear()
        files = self._card.files if self._card is not None else ()
        for day in sorted({f.day for f in files}):
            row = _DayRow(day, self._names.get(day, ""))
            row.edit.textChanged.connect(lambda text, day=day: self._on_name(day, text))
            self._rows_box.addWidget(row)
            self._day_rows[day] = row

    def _on_name(self, day: date, text: str) -> None:
        self._names[day] = text
        self._refresh()

    def _refresh(self) -> None:
        if self._loading or self._page != self.PAGE_FORM:
            return
        card = self._card
        files = list(card.files) if card is not None else []
        self._plan = importer.plan_import(files, self._base, self._layout_key, self.names()) if card else None
        plan = self._plan
        count = plan.count if plan else 0
        skipped = (card.skipped if card else 0) + (plan.skipped if plan else 0)
        self.new_row.set_value(str(count) if card else "—")
        self.skipped_row.set_value(f"{skipped} · skipped" if card else "—")
        taken = [f.taken.date() for f in files]
        self.taken_row.set_value(importer.date_range_text(min(taken), max(taken)) if taken else "—")
        for day_plan in plan.days if plan else []:
            row = self._day_rows.get(day_plan.day)
            if row is None:
                continue
            year = f"{day_plan.day.year} / " if self._layout_key == LAYOUT_YEAR_DAY else ""
            row.title.setText(f"{year}{day_plan.day.strftime('%d-%m-%Y')}")
            n = len(day_plan.files)
            detail = plural(n, "photo")
            if day_plan.skipped:
                detail += f" · {day_plan.skipped} already there"
            row.detail.setText(detail if n or not day_plan.skipped else f"all {day_plan.skipped} already there")
        creating, existing = [], []
        for day_plan in plan.days if plan else []:
            if not day_plan.files:
                continue
            rel = day_plan.folder.relative_to(self._base) if self._base in day_plan.folder.parents else day_plan.folder
            text = f"{self._base.name or self._base}/{rel.as_posix()}"
            (existing if day_plan.exists else creating).append(text)
        self.create_title.setVisible(bool(creating))
        self.create_text.setVisible(bool(creating))
        self.create_text.setText("\n".join(creating))
        self.exists_title.setVisible(bool(existing))
        self.exists_text.setVisible(bool(existing))
        self.exists_text.setText("\n".join(existing))
        self.empty_label.setVisible(not files)
        if card is None:
            busy = self._state.cards.busy
            self.empty_label.setText("Looking for a card…" if busy else
                                     "No card found. Put the camera's card in; it is noticed on its own.")
            self.summary.setText("Looking for a card…" if busy else "No card found")
        elif not files:
            self.empty_label.setText("Everything on this card was imported before." if card.skipped
                                     else "There are no photos on this card.")
            self.summary.setText("No new photos on this card")
        elif count == 0:
            self.empty_label.setVisible(False)
            self.summary.setText("These photos are already in the folders")
        else:
            self.summary.setText(import_summary(count, plan.size))
        self.import_button.setText(f"Import {plural(count, 'file')}" if count else "Import")
        self.import_button.setEnabled(count > 0)
        self._fit()

    def _fit(self) -> None:
        """Resize the dialog to what its current page needs, now and once more when the layouts have settled
        (they keep a stale minimum size otherwise)."""
        self._fit_now()
        QTimer.singleShot(0, self, self._fit_now)

    def _fit_now(self) -> None:
        self._frame_layout.invalidate()
        self.layout().invalidate()
        self.setMinimumHeight(0)  # the layout lowers it again on its next pass; until then it would hold the old height
        self.adjustSize()

    # ---- copying -----------------------------------------------------------------------------
    def start_import(self) -> None:
        if self._page != self.PAGE_FORM or self._state.import_running:
            return
        plan, card = self._plan, self._card
        if plan is None or card is None or plan.count == 0:
            return
        self._state.set_import_prefs(self.prefs())
        if not self._state.start_import(card, plan, self._base, self._open_when_done):
            self.summary.setText("Could not create the folder")
            return
        self._show_page(self.PAGE_COPYING)
        self._on_import_changed()

    def cancel_run(self) -> None:
        if self._state.import_running:
            self._state.cancel_import()

    def hide_import(self) -> None:
        """Close the dialog and let the copy go on; the banner shows it."""
        self._state.set_import_hidden(True)
        self._closing_result = None
        super().done(QDialog.DialogCode.Accepted)

    def _on_import_changed(self) -> None:
        if self._loading:
            return
        runner = self._state.importer
        if runner.running:
            if self._page != self.PAGE_COPYING:
                self._show_page(self.PAGE_COPYING)
            fd, ft, bd, bt = runner.progress
            self.progress.setRange(0, 1000)  # permille: a card can hold more than a 32-bit bar counts
            self.progress.setValue(bd * 1000 // bt if bt else 0)
            if runner.stopping:
                self.copy_label.setText("Stopping…")
                self.stop_button.setEnabled(False)
            else:
                self.copy_label.setText(progress_text(min(fd + 1, ft) if fd < ft else ft, ft, bd, bt))
                self.stop_button.setEnabled(True)
            return
        if self._page == self.PAGE_COPYING and self._state.import_report is not None:
            if self._closing_result is not None:
                result, self._closing_result = self._closing_result, None
                self._state.clear_import_result()
                super().done(result)
                return
            self._show_done()

    def _show_done(self) -> None:
        report = self._state.import_report
        if report is None:
            return
        first, second = result_text(report)
        if sys.platform == "win32":  # no eject on Windows: say how to take the card out
            second = f"{second} {importer.EJECT_HINT_WINDOWS}"
        self.done_label.setText(f"{first} <span style=\"color:{theme.TEXT_DIM}\">{second}</span>")
        if report.failed:
            self.done_label.setToolTip("\n".join(f"{p.name}: {msg}" for p, msg in report.failed[:20]))
        card = self._state.import_card
        self._ejected = False
        self.eject_button.setText("Eject card")
        self.eject_button.setEnabled(True)
        self.eject_button.setVisible(sys.platform != "win32" and card is not None and card.mount.exists())
        self.show_button.setVisible(bool(report.folders))
        self._show_page(self.PAGE_DONE)

    def show_photos(self) -> None:
        self._state.show_imported_photos()
        self.accept()

    def eject(self) -> None:
        self.eject_button.setEnabled(False)
        self.eject_button.setText("Ejecting…")
        self._state.eject_import_card()

    def _on_eject_finished(self, ok: bool, message: str) -> None:
        if self._page != self.PAGE_DONE:
            return
        report = self._state.import_report
        if ok:
            self._ejected = True
            self.eject_button.setVisible(False)
            text = "The card was ejected. You can take it out."
            if message:
                text = message
            self.done_label.setText(text)
        else:
            self.eject_button.setText("Eject card")
            self.eject_button.setEnabled(True)
            first, second = result_text(report) if report is not None else ("", "")
            self.done_label.setText(f"Could not eject the card: {message or 'unknown error'}. "
                                    f"<span style=\"color:{theme.TEXT_DIM}\">{first}</span>")

    def _show_page(self, page: int) -> None:
        """Show a page and fit the dialog to it (a stack is otherwise as tall as its tallest page)."""
        self._page = page
        compact = page != self.PAGE_FORM
        self.body.setCurrentIndex(1 if compact else 0)
        self.footer.setCurrentIndex(page)
        for stack, index in ((self.body, 1 if compact else 0), (self.footer, page)):
            for i in range(stack.count()):
                stack.widget(i).setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Preferred if i == index else QSizePolicy.Policy.Ignored)
        if page == self.PAGE_FORM:
            self._refresh()
        self._fit()

    # ---- closing -----------------------------------------------------------------------------------
    def done(self, result: int) -> None:
        """Every way of closing ends here. While the copy runs it is stopped first and the dialog stays
        until the worker has finished; a result that was not dismissed is forgotten."""
        if self._state.import_running:
            self._closing_result = result
            self.cancel_run()
            return
        if self._page == self.PAGE_DONE:
            self._state.clear_import_result()
        super().done(result)

    def shutdown(self) -> None:
        """The application is quitting: stop the copy and wait for the worker."""
        self._state.importer.shutdown()

    # ---- dragging the frameless window -----------------------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


def make_import_dialog(state: AppState, parent: QWidget | None = None) -> ImportDialog:
    """The one place the dialog is constructed (tests and the screenshot script go through it)."""
    return ImportDialog(state, parent)
