"""The Share dialog: what to share, a new gallery or an existing one, size and how long it stays; then the
upload, then the link.

It looks like the Export dialog (same frame, header, footer and rows). The upload itself belongs to
``GalleryManager``, not to the dialog, so Hide can close the dialog while it goes on; the bar at the bottom
of the grid shows it then. This dialog only mirrors the manager's state.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QMessageBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..catalog import PhotoCatalog
from ..core import galleries as g
from ..core import share
from ..core.autostraighten import photo_size
from ..core.importer import date_range_text, date_taken
from ..core.sidecar import load_edits
from ..editing import EditSession
from ..galleries import FINISHED, IDLE, RUNNING, GalleryManager
from ..state import AppState
from . import web_share
from .connect_dialog import gallery_dialog_style
from .export_dialog import OptionRow, _label, _section, build_header, drag_window_by_header
from .widgets import DropdownPicker, SegmentedControl

LEFT_W = 252
SCOPES = ("this", "selection", "folder")
MODES = ("new", "add")
TITLE_MAX = g.TITLE_MAX


def when_text(first: date, last: date) -> str:
    """The date a page shows under its title: ``Wednesday 3 December 2026``, or a short range for a trip."""
    return g.long_date(first) if first == last else date_range_text(first, last)


def photos_online_text(result: share.ShareResult) -> str:
    quoted = f"“{result.title}”"
    if result.adding:
        return f"{g.plural(result.online, 'photo')} added to {quoted}."
    return f"{quoted} is online: {g.plural(result.online, 'photo')}."


class _Pages(QWidget):
    """Pages of which only the current one is shown, so the dialog is exactly as tall as that page (a
    QStackedWidget would stay as tall as its tallest page)."""

    def __init__(self) -> None:
        super().__init__()
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._current = 0

    def addWidget(self, page: QWidget) -> None:
        self._layout.addWidget(page)
        page.setVisible(not self._pages)
        self._pages.append(page)

    def currentIndex(self) -> int:
        return self._current

    def setCurrentIndex(self, index: int) -> None:
        self._current = index
        for i, page in enumerate(self._pages):
            page.setVisible(i == index)


class ShareDialog(QDialog):
    PAGE_FORM, PAGE_UPLOADING, PAGE_DONE, PAGE_PROBLEM = 0, 1, 2, 3

    def __init__(self, state: AppState, catalog: PhotoCatalog, session: EditSession, manager: GalleryManager,
                 parent: QWidget | None = None, add_to: str = ""):
        super().__init__(parent)
        self._state, self._catalog, self._session, self._manager = state, catalog, session, manager
        self.setObjectName("shareDialog")
        self.setWindowTitle("Share as gallery")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(theme.GALLERY_DIALOG_W)
        self.setStyleSheet(gallery_dialog_style())
        self._loading = True
        self._today = manager.today
        self._sizes: dict[Path, tuple[int, int] | None] = {}
        self._dates: dict[Path, date] = {}
        self._gallery_slugs: list[str] = []
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(theme.COPIED_MS)
        self._copy_timer.timeout.connect(self._uncopy)

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self._header = build_header("Share as gallery", self.reject)
        layout.addWidget(self._header)
        self.stack = _Pages()
        layout.addWidget(self.stack)
        self.stack.addWidget(self._build_form())
        self.stack.addWidget(self._build_uploading())
        self.stack.addWidget(self._build_done())
        self.stack.addWidget(self._build_problem())
        # a wrapped label guesses its height from a narrow width: give the ones on these pages their real width
        for label in (self.done_title, self.done_when, self.done_failed, self.done_note, self.problem_title,
                      self.problem_hint):
            label.setFixedWidth(theme.GALLERY_DIALOG_W - 50)

        self._init_scope()
        self._fill_galleries(add_to)
        self.mode_control.setCurrentIndex(1 if add_to else 0)
        self._loading = False
        self._on_mode()

        manager.jobChanged.connect(self._sync)
        manager.progressChanged.connect(self._on_progress)
        manager.changed.connect(self._on_manager_changed)
        self._sync(initial=True)

    # ---- construction -----------------------------------------------------------------------------------
    def _build_form(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QWidget()
        columns = QHBoxLayout(body)
        columns.setContentsMargins(24, 20, 24, 20)
        columns.setSpacing(36)
        columns.addWidget(self._build_left())
        columns.addWidget(self._build_right(), 1)
        outer.addWidget(body, 1)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        self.summary = QLabel()
        self.summary.setProperty("role", "dim")
        self.cancel_button = self._button("Cancel", self.reject)
        self.share_button = self._button("Share", self.start_share, primary=True)
        self.share_button.setDefault(True)
        row.addWidget(self.summary, 1)
        self.web_config = web_share.connection()
        self.sender_choice = QComboBox()
        self.sender_choice.addItems(["This computer", "Web server"])
        self.sender_choice.setAccessibleName("Send from")
        row.addWidget(self.sender_choice)
        row.addWidget(self._button("Web settings", self._web_settings))
        row.addWidget(self.cancel_button)
        row.addWidget(self.share_button)
        outer.addWidget(footer)
        return page

    def _button(self, text: str, slot, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(slot)
        return button

    def _build_left(self) -> QWidget:
        column = QWidget()
        column.setFixedWidth(LEFT_W)
        v = QVBoxLayout(column)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(_section("Photos"))
        v.addSpacing(6)
        self.scope_rows: dict[str, OptionRow] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, text in (("this", "This photo"), ("selection", "Selected photos"), ("folder", "Whole folder")):
            row = OptionRow(text, kind="radio")
            group.addButton(row)
            row.toggled.connect(self._refresh)
            v.addWidget(row)
            self.scope_rows[key] = row
        self._scope_group = group

        v.addSpacing(22)
        v.addWidget(_section("Gallery"))
        v.addSpacing(6)
        self.mode_control = SegmentedControl(["New gallery", "Add to a gallery"], 0)
        self.mode_control.currentChanged.connect(self._on_mode)
        v.addWidget(self.mode_control)

        v.addSpacing(18)
        self.name_section = _section("Title")
        v.addWidget(self.name_section)
        v.addSpacing(6)
        folder = self._state.folder
        self.title_edit = QLineEdit(g.title_from_folder(folder.name if folder else ""))
        self.title_edit.setMaxLength(TITLE_MAX)
        self.title_edit.setFixedHeight(theme.CONTROL_H)
        self.title_edit.textChanged.connect(self._refresh)
        v.addWidget(self.title_edit)
        self.gallery_picker = DropdownPicker("No galleries yet")
        self.gallery_picker.currentChanged.connect(self._refresh)
        v.addWidget(self.gallery_picker)
        v.addSpacing(8)
        self.name_note = _label("", "note")
        self.name_note.setWordWrap(True)
        v.addWidget(self.name_note)
        v.addStretch(1)
        return column

    def _build_right(self) -> QWidget:
        column = QWidget()
        v = QVBoxLayout(column)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(_section("Photo size"))
        v.addSpacing(6)
        self.size_rows: dict[str, OptionRow] = {}
        self.size_notes: dict[str, QLabel] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, text, detail in ((g.SIZE_LARGE, "Large", f"{share.LARGE_PX} px long edge"),
                                  (g.SIZE_FULL, "Full size", "as the camera took it")):
            row = OptionRow(text, detail, kind="radio")
            group.addButton(row)
            row.toggled.connect(self._refresh)
            v.addWidget(row)
            note = _label("", "note")
            note.setWordWrap(True)
            note.setContentsMargins(24, 0, 0, 8)
            v.addWidget(note)
            self.size_rows[key], self.size_notes[key] = row, note
        self._size_group = group
        self.size_rows[self._manager.config.default_size].setChecked(True)

        v.addSpacing(16)
        v.addWidget(_section("Delete after"))
        v.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.days_picker = DropdownPicker()
        self.days_picker.setItems([g.plural(d, "day") for d in g.DAY_CHOICES],
                                  g.DAY_CHOICES.index(self._manager.config.default_days))
        self.days_picker.setFixedWidth(theme.GALLERY_PICKER_W)
        self.days_picker.currentChanged.connect(self._refresh)
        self.delete_date = _label("", "dimsmall")
        row.addWidget(self.days_picker)
        row.addWidget(self.delete_date, 1)
        v.addLayout(row)
        v.addSpacing(8)
        self.delete_note = _label("You can keep it longer later. The usual length is set on the Shared galleries page.",
                                  "note")
        self.delete_note.setWordWrap(True)
        v.addWidget(self.delete_note)
        v.addStretch(1)
        return column

    def _build_uploading(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(22, 22, 22, 22)
        row.setSpacing(14)
        self.upload_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(180, 8)
        self.stop_button = self._button("Cancel", self.cancel_upload)
        self.hide_button = self._button("Hide", self.hide_upload)
        row.addWidget(self.upload_label)
        row.addWidget(self.progress)
        row.addStretch(1)
        row.addWidget(self.stop_button)
        row.addWidget(self.hide_button)
        return page

    def _build_done(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 22, 24, 22)
        v.setSpacing(4)
        self.done_title = _label("", "headline")
        self.done_title.setTextFormat(Qt.TextFormat.RichText)
        self.done_title.setWordWrap(True)
        self.done_when = _label("", "dim")
        self.done_when.setWordWrap(True)
        self.done_failed = _label("", "warn")
        self.done_failed.setWordWrap(True)
        self.done_failed.setTextFormat(Qt.TextFormat.PlainText)
        link = QHBoxLayout()
        link.setSpacing(8)
        self.link_field = QLineEdit()
        self.link_field.setObjectName("mono")
        self.link_field.setReadOnly(True)
        self.link_field.setFixedHeight(theme.CONTROL_H + 2)
        self.copy_button = self._button("Copy link", self.copy_link, primary=True)
        self.copy_button.setFixedHeight(theme.CONTROL_H + 2)
        link.addWidget(self.link_field, 1)
        link.addWidget(self.copy_button)
        self.done_note = _label("Anyone with the link can see the photos. The link is long and random, and the "
                                "page is hidden from search engines.", "note")
        self.done_note.setWordWrap(True)
        v.addWidget(self.done_title)
        v.addWidget(self.done_when)
        v.addWidget(self.done_failed)
        v.addSpacing(12)
        v.addLayout(link)
        v.addSpacing(6)
        v.addWidget(self.done_note)
        outer.addWidget(body)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        row.addWidget(_label("Find it again on the Shared galleries page.", "note"), 1)
        self.open_button = self._button("Open in browser", self.open_in_browser)
        self.done_button = self._button("Done", self.accept)
        row.addWidget(self.open_button)
        row.addWidget(self.done_button)
        outer.addWidget(footer)
        return page

    def _build_problem(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 22, 24, 22)
        v.setSpacing(4)
        self.problem_title = _label("", "warn")
        self.problem_title.setWordWrap(True)
        self.problem_title.setTextFormat(Qt.TextFormat.PlainText)
        self.problem_hint = _label("", "dim")
        self.problem_hint.setWordWrap(True)
        v.addWidget(self.problem_title)
        v.addWidget(self.problem_hint)
        outer.addWidget(body)
        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 14, 22, 14)
        row.setSpacing(10)
        row.addStretch(1)
        self.close_button = self._button("Close", self.accept)
        self.retry_button = self._button("Try again", self.try_again, primary=True)
        row.addWidget(self.close_button)
        row.addWidget(self.retry_button)
        outer.addWidget(footer)
        return page

    # ---- scope ---------------------------------------------------------------------------------------------
    def this_photo(self) -> Path | None:
        if self._state.view_mode == "single" and self._state.current_photo is not None:
            return self._state.current_photo
        selection = self._state.selection
        return selection[0] if selection else None

    def _init_scope(self) -> None:
        this, selection = self.this_photo(), self._state.selection
        folder = [p.path for p in self._catalog.all_photos]
        self._folder_paths = folder
        self.scope_rows["this"].setDetail(this.stem if this is not None else "")
        self.scope_rows["selection"].setDetail(str(len(selection)) if selection else "")
        self.scope_rows["folder"].setDetail(str(len(folder)))
        self.scope_rows["this"].setEnabled(this is not None)
        self.scope_rows["selection"].setEnabled(bool(selection))
        self.scope_rows["folder"].setEnabled(bool(folder))
        if self._state.view_mode == "single":
            default = "this"
        elif len(selection) >= 2:
            default = "selection"
        elif len(selection) == 1:
            default = "this"
        else:
            default = "folder"
        if not self.scope_rows[default].isEnabled():
            default = next((k for k in SCOPES if self.scope_rows[k].isEnabled()), default)
        self.scope_rows[default].setChecked(True)

    def scope(self) -> str:
        return next((k for k in SCOPES if self.scope_rows[k].isChecked()), "folder")

    def set_scope(self, scope: str) -> None:
        self.scope_rows[scope].setChecked(True)

    def photos(self) -> list[Path]:
        scope = self.scope()
        if scope == "this":
            this = self.this_photo()
            return [this] if this is not None else []
        if scope == "selection":
            return list(self._state.selection)
        return list(self._folder_paths)

    # ---- the form ---------------------------------------------------------------------------------------------
    def mode(self) -> str:
        return MODES[self.mode_control.currentIndex()]

    def set_mode(self, mode: str) -> None:
        self.mode_control.setCurrentIndex(MODES.index(mode))

    def size_key(self) -> str:
        return g.SIZE_FULL if self.size_rows[g.SIZE_FULL].isChecked() else g.SIZE_LARGE

    def set_size(self, size: str) -> None:
        self.size_rows[size].setChecked(True)

    def days(self) -> int:
        return g.DAY_CHOICES[max(0, self.days_picker.currentIndex())]

    def set_days(self, days: int) -> None:
        self.days_picker.setCurrentIndex(g.DAY_CHOICES.index(days))

    def title_text(self) -> str:
        return self.title_edit.text().strip() or g.DEFAULT_TITLE

    def chosen_gallery(self) -> dict | None:
        index = self.gallery_picker.currentIndex()
        return self._manager.gallery(self._gallery_slugs[index]) if 0 <= index < len(self._gallery_slugs) else None

    def _fill_galleries(self, select: str = "") -> None:
        """The picker lists the galleries the manager knows; the one that was chosen stays chosen."""
        keep = select or (self._gallery_slugs[self.gallery_picker.currentIndex()]
                          if 0 <= self.gallery_picker.currentIndex() < len(self._gallery_slugs) else "")
        items = self._manager.galleries
        self._gallery_slugs = [x["slug"] for x in items]
        index = self._gallery_slugs.index(keep) if keep in self._gallery_slugs else 0
        blocked = self.gallery_picker.blockSignals(True)
        self.gallery_picker.setItems([x.get("title", "") for x in items], index)
        self.gallery_picker.blockSignals(blocked)

    def _on_manager_changed(self) -> None:
        if self.stack.currentIndex() == self.PAGE_FORM:
            self._fill_galleries()
            self._refresh()

    def _on_mode(self, *_args) -> None:
        adding = self.mode() == "add"
        self.sender_choice.setVisible(bool(self.web_config) and not adding)
        self.name_section.setText("Add to" if adding else "Title")
        self.title_edit.setVisible(not adding)
        self.gallery_picker.setVisible(adding)
        self.days_picker.setVisible(not adding)
        self.delete_note.setVisible(not adding)
        self._refresh()

    def _taken_range(self, paths: list[Path]) -> tuple[date, date] | None:
        days = []
        for path in paths[:200]:
            if path not in self._dates:
                self._dates[path] = date_taken(path).date()
            days.append(self._dates[path])
        return (min(days), max(days)) if days else None

    def _source_size(self, paths: list[Path]) -> tuple[int, int] | None:
        if not paths:
            return None
        first = paths[0]
        if first not in self._sizes:
            self._sizes[first] = photo_size(first)
        return self._sizes[first]

    def _refresh(self, *_args) -> None:
        if self._loading:
            return
        photos, adding = self.photos(), self.mode() == "add"
        size = self.size_key()
        source = self._source_size(photos)
        self.summary.setText(share.estimate_text(len(photos), source, size))
        for key, note in self.size_notes.items():
            mb = max(1, round(share.estimate_photo_bytes(source, key) / 1e6))
            note.setText("Sharp on any screen and good for prints up to A3. " if key == g.SIZE_LARGE else "")
            note.setText(note.text() + f"About {mb} MB a photo." + ("" if key == g.SIZE_LARGE
                                                                      else " Slower to upload and download."))
        taken = self._taken_range(photos)
        if adding:
            gallery = self.chosen_gallery()
            expires = g.parse_day(gallery.get("expires_on", "")) if gallery else None
            self.delete_date.setText(f"Deletes on {g.long_date(expires)}" if expires else "")
            self.name_note.setText("Photos shared before are replaced. Its title and date stay as they were."
                                   if gallery else "Share a first gallery, then add to it from here.")
        else:
            expires = g.expiry_date(self._today(), self.days())
            self.delete_date.setText(f"on {g.long_date(expires)}")
            shown = f" with the date: {when_text(*taken)}" if taken else ""
            self.name_note.setText(f"Shown at the top of the page,{shown}." if taken
                                   else "Shown at the top of the page.")
        self.share_button.setText(f"{'Add' if adding else 'Share'} {g.plural(len(photos), 'photo')}")
        self.share_button.setEnabled(bool(photos) and (not adding or self.chosen_gallery() is not None))

    # ---- sharing ----------------------------------------------------------------------------------------------
    def build_request(self) -> share.ShareRequest:
        current = self._session.photo
        photos = [share.SharePhoto(p, self._session.settings if p == current else load_edits(p))
                  for p in self.photos()]
        if self.mode() == "add":
            gallery = self.chosen_gallery()
            return share.ShareRequest(photos, size=self.size_key(), slug=gallery["slug"] if gallery else "")
        return share.ShareRequest(photos, size=self.size_key(), title=self.title_text(), days=self.days())

    def start_share(self) -> None:
        if self.stack.currentIndex() != self.PAGE_FORM or not self.share_button.isEnabled():
            return
        self._session.flush()  # what is on screen is what gets shared
        if self.mode() == "new" and self.web_config and self.sender_choice.currentIndex():
            self.web_task = web_share.Submit(self.web_config, self.build_request())
            self.web_task.result.ready.connect(self._web_result)
            self.stack.setEnabled(False)
            self.summary.setText("Checking synced versions…")
            QThreadPool.globalInstance().start(self.web_task)
            return
        if self._manager.start_share(self.build_request()):
            self._sync()

    def _web_settings(self):
        web_share.configure(self)
        self.web_config = web_share.connection()
        self._on_mode()

    def _web_result(self, job, count):
        self.stack.setEnabled(True)
        self._refresh()
        if job:
            QMessageBox.information(self, "Gallery accepted",
                                    "You can turn off this computer. Find the link in Shared on the web.")
            self.accept()
        elif count > 0:
            QMessageBox.warning(self, "Waiting for storage",
                                f"{count} photos need syncing. Retry after sync or choose This computer.")
        else:
            QMessageBox.warning(self, "Acceptance unconfirmed",
                                "Check Shared on the web before trying again or choosing This computer.")

    def cancel_upload(self) -> None:
        self.stop_button.setEnabled(False)
        self.stop_button.setText("Stopping…")
        self._manager.cancel()

    def hide_upload(self) -> None:
        """Close the dialog and let the upload go on; the bar at the bottom of the grid shows it."""
        self.done(QDialog.DialogCode.Accepted)

    def try_again(self) -> None:
        self._manager.resume()

    # ---- following the manager ------------------------------------------------------------------------------------
    @property
    def page(self) -> str:
        return ("form", "uploading", "done", "problem")[self.stack.currentIndex()]

    def _sync(self, initial: bool = False) -> None:
        m = self._manager
        if m.job_state == RUNNING:
            self._show_uploading()
        elif m.job_state == FINISHED and m.result is not None:
            result = m.result
            if result.state == share.DONE and result.online:
                if not initial:
                    self._show_done(result)
            elif result.state in (share.STOPPED, share.FAILED, share.DONE):
                if result.state == share.STOPPED or not initial:
                    self._show_problem(result)
        elif m.job_state == IDLE and self.stack.currentIndex() == self.PAGE_UPLOADING:
            self.done(QDialog.DialogCode.Rejected)  # cancelled

    def _show_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.layout().activate()
        self.adjustSize()

    def _show_uploading(self) -> None:
        self.stop_button.setEnabled(True)
        self.stop_button.setText("Cancel")
        done, total, bytes_done, bytes_total = self._manager.progress
        self._set_progress(done, total, bytes_done, bytes_total)
        self._show_page(self.PAGE_UPLOADING)

    def _set_progress(self, done: int, total: int, bytes_done: int, bytes_total: int) -> None:
        self.upload_label.setText(self._manager.bringing or share.progress_text(done, total, bytes_done, bytes_total))
        self.progress.setRange(0, max(1, bytes_total))
        self.progress.setValue(min(bytes_done, max(1, bytes_total)))

    def _on_progress(self, done: int, total: int, bytes_done: int, bytes_total: int) -> None:
        if self.stack.currentIndex() == self.PAGE_UPLOADING:
            self._set_progress(done, total, bytes_done, bytes_total)

    def _show_done(self, result: share.ShareResult) -> None:
        ok = f'<span style="color:{theme.STATUS_OK}">✓</span> '
        self.done_title.setText(ok + _escape(photos_online_text(result)))
        expires = g.parse_day(result.expires_on)
        self.done_when.setText(f"It will be deleted on {g.long_date(expires)}." if expires else "")
        self.done_failed.setText(result.message)
        self.done_failed.setVisible(bool(result.failed))
        self.link_field.setText(result.url)
        self.copy_button.setText("Copy link")
        self._show_page(self.PAGE_DONE)

    def _show_problem(self, result: share.ShareResult) -> None:
        self.problem_title.setText(result.message or "Something went wrong.")
        stopped = result.state == share.STOPPED
        self.problem_hint.setText("Try again picks up where it stopped: photos that are already online are not sent again."
                                  if stopped else "")
        self.problem_hint.setVisible(stopped)
        self.retry_button.setVisible(stopped)
        self._show_page(self.PAGE_PROBLEM)

    # ---- the link ---------------------------------------------------------------------------------------------
    def copy_link(self) -> None:
        QApplication.clipboard().setText(self.link_field.text())
        self.copy_button.setText("Copied ✓")
        self._copy_timer.start()

    def _uncopy(self) -> None:
        self.copy_button.setText("Copy link")

    def open_in_browser(self) -> None:
        QDesktopServices.openUrl(QUrl(self.link_field.text()))

    # ---- closing ------------------------------------------------------------------------------------------------
    def showEvent(self, event) -> None:
        self._manager.set_dialog_open(True)
        super().showEvent(event)

    def done(self, result: int) -> None:
        """Every way of closing ends here. While photos go up, closing is Hide: the upload goes on. On the
        done and stopped pages, closing clears the result (a stopped upload is then given up)."""
        m = self._manager
        self._manager.set_dialog_open(False)
        if m.job_state == RUNNING:
            super().done(QDialog.DialogCode.Accepted)
            return
        if self.stack.currentIndex() in (self.PAGE_DONE, self.PAGE_PROBLEM):
            m.dismiss()
        super().done(result)

    def shutdown(self) -> None:
        self._manager.set_dialog_open(False)

    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_share_dialog(state: AppState, catalog: PhotoCatalog, session: EditSession, manager: GalleryManager,
                      parent: QWidget | None = None, add_to: str = "") -> ShareDialog:
    """The one place the dialog is constructed (tests and the screenshot script go through it)."""
    return ShareDialog(state, catalog, session, manager, parent, add_to)
