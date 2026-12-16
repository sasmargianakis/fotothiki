"""The Backup page: destination, folders in the backup, history, and progress while a run is going.

Everything it shows comes from ``BackupManager``; it never touches restic, the keychain or the network
itself. Nothing is asked of the manager before the page is first shown, so opening the app does no work.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..backup import OVERRIDE_ENV, BackupManager, FolderEntry, Run, RunProgress, RunResult
from ..state import AppState
from . import backup_format as fmt
from .backup_dialogs import BackupDestinationDialog, RestoreDialog
from .backup_widgets import ElidedLabel, role_label, set_role
from .icons import icon
from .widgets import IconWidget, transparent


def _style_sheet() -> str:
    t = theme
    rules = [
        ("QScrollArea", "border: none; background: transparent;"),
        ("#pageTitle", f"font-size: {t.FONT_TITLE_PX}px;"),
        ('QLabel[role="section"]', f"color: {t.TEXT_DIM}; font-weight: bold; font-size: {t.FONT_EDIT_PX}px;"),
        ('QLabel[role="dim"]', f"color: {t.TEXT_DIM};"),
        ('QLabel[role="faint"]', f"color: {t.TEXT_FAINT};"),
        ('QLabel[role="ok"]', f"color: {t.STATUS_OK};"),
        ('QLabel[role="warn"]', f"color: {t.STATUS_WARN};"),
        ('QLabel[role="small"]', f"color: {t.TEXT_DIM}; font-size: {t.FONT_SMALL_PX + 1}px;"),
        ("QFrame#card", f"background: {t.BG_PANEL}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"),
        ("QFrame#hairline", f"background: {t.LINE}; border: none;"),
        ("QPushButton", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"
                        f" padding: 0 18px; min-height: {t.CONTROL_H - 2}px;"),
        ("QPushButton:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QPushButton:disabled", f"color: {t.TEXT_FAINT}; border-color: {t.LINE};"),
        ("QPushButton#primary", f"background: {t.ICON_ACTIVE_BG}; color: {t.ICON_ACTIVE_FG};"
                                f" border-color: {t.ICON_ACTIVE_BG}; font-weight: bold;"),
        ("QPushButton#primary:hover:enabled", f"background: {t.TEXT};"),
        ("QPushButton#primary:disabled", f"background: {t.BG_SELECTED}; color: {t.TEXT_FAINT};"
                                         f" border-color: {t.BG_SELECTED};"),
        ("QPushButton#flat", f"border: none; color: {t.TEXT_DIM}; padding: 0 10px; min-height: {t.SMALL_BTN_H}px;"),
        ("QPushButton#flat:hover:enabled", f"background: {t.BG_HOVER}; color: {t.TEXT};"),
        ("QPushButton#link", f"border: none; padding: 0 4px; min-height: 22px; color: {t.TEXT_DIM};"
                             f" font-size: {t.FONT_SMALL_PX + 1}px; text-decoration: underline;"),
        ("QPushButton#link:hover:enabled", f"background: transparent; color: {t.TEXT};"),
        ("QToolButton#remove", f"border: none; border-radius: {t.RADIUS}px; background: transparent;"),
        ("QToolButton#remove:hover", f"background: {t.BG_HOVER};"),
        ("QProgressBar", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.PROGRESS_H // 2 + 1}px;"
                         f" height: {t.PROGRESS_H}px; max-height: {t.PROGRESS_H}px;"),
        ("QProgressBar::chunk", f"background: {t.ICON_ACTIVE_BG}; border-radius: {t.PROGRESS_H // 2}px;"),
    ]
    return "\n".join(f"#backupPage {sel} {{ {decl} }}" for sel, decl in rules)


class Row(QFrame):
    """One row of a card: fixed height, content margins, optional hover callback."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("row")
        self.setMinimumHeight(theme.CARD_ROW_H)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(theme.CARD_PAD, 0, theme.CARD_PAD - 4, 0)
        self.layout_.setSpacing(12)


class FolderRow(Row):
    def __init__(self, entry: FolderEntry, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.entry = entry
        faint = not entry.available
        glyph = "hard-drive" if entry.ref.external else "folder-simple"
        self.layout_.addWidget(IconWidget(icon(glyph, theme.TEXT_FAINT if faint else theme.TEXT_DIM), theme.ICON_PX))
        self.name_label = ElidedLabel(entry.ref.display)
        self.name_label.setProperty("role", "faint" if faint else "")
        self.excluded_label = role_label(fmt.folder_excluded_text(entry.excluded_count), "faint" if faint else "dim")
        self.excluded_label.setVisible(bool(entry.excluded_count))
        self.stats_label = role_label(text, "faint" if faint else "dim")
        self.stats_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.remove_button = QToolButton()
        self.remove_button.setObjectName("remove")
        self.remove_button.setIcon(icon("x", theme.TEXT_DIM))
        self.remove_button.setIconSize(QSize(theme.ICON_PX - 6, theme.ICON_PX - 6))
        self.remove_button.setFixedSize(theme.SMALL_BTN_H, theme.SMALL_BTN_H)
        self.remove_button.setToolTip("Remove from backup")
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        policy = self.remove_button.sizePolicy()
        policy.setRetainSizeWhenHidden(True)  # the numbers must not jump when the × appears
        self.remove_button.setSizePolicy(policy)
        self.remove_button.setVisible(False)
        name_box = QHBoxLayout()
        name_box.setSpacing(0)
        name_box.addWidget(self.name_label)
        name_box.addWidget(self.excluded_label)
        name_box.addStretch(1)
        # the name gives way to the numbers when the row is narrow
        self.layout_.addLayout(name_box, 1)
        self.layout_.addWidget(self.stats_label)
        self.layout_.addWidget(self.remove_button)

    def enterEvent(self, event) -> None:
        self.remove_button.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.remove_button.setVisible(False)
        super().leaveEvent(event)


class HistoryRow(Row):
    def __init__(self, run: Run, parent: QWidget | None = None):
        super().__init__(parent)
        self.run = run
        self.layout_.addWidget(IconWidget(icon("clock-counter-clockwise", theme.TEXT_DIM), theme.ICON_PX))
        self.summary_label = ElidedLabel(fmt.run_summary(run))
        self.layout_.addWidget(self.summary_label, 1)
        self.restore_button = QPushButton("Restore…")
        self.restore_button.setObjectName("flat")
        self.restore_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.layout_.addWidget(self.restore_button)


class BackupPage(QWidget):
    def __init__(self, state: AppState, backup: BackupManager, parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._backup = backup
        self._looked = False  # nothing is asked of the manager before the page is first shown
        self._progress: RunProgress | None = None
        self._history_state = "unloaded"  # unloaded | loading | ok | failed
        self._history_error = ""
        self._history_requested = False
        self._show_all = False
        self._dialog: QDialog | None = None
        self.history_status: QLabel | None = None
        self.try_again_button: QPushButton | None = None
        self.show_all_button: QPushButton | None = None
        self.folder_rows: list[FolderRow] = []
        self.history_rows: list[HistoryRow] = []
        self.setObjectName("backupPage")
        transparent(self)
        self.setStyleSheet(_style_sheet())

        column = transparent(QWidget())
        column.setMaximumWidth(theme.BACKUP_MAX_W)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body = QVBoxLayout(column)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.CARD_GAP)
        body.addLayout(self._build_header())
        body.addWidget(self._build_progress_card())
        body.addWidget(self._build_result())
        body.addWidget(self._build_restic_card())
        body.addWidget(self._build_destination_card())
        self.folders_section = self._section("Included in backup")
        body.addSpacing(theme.SECTION_GAP - theme.CARD_GAP)
        body.addWidget(self.folders_section)
        self.folders_card, self._folders_box = self._card()
        body.addWidget(self.folders_card)
        self.history_section = self._section("History")
        body.addSpacing(theme.SECTION_GAP - theme.CARD_GAP)
        body.addWidget(self.history_section)
        self.history_card, self._history_box = self._card()
        body.addWidget(self.history_card)
        body.addStretch(1)

        content = transparent(QWidget())
        row = QHBoxLayout(content)
        row.setContentsMargins(theme.PAGE_PAD, theme.PAGE_PAD, theme.PAGE_PAD, theme.PAGE_PAD)
        row.addWidget(column, 1, Qt.AlignmentFlag.AlignTop)
        row.addStretch(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(content)
        self.scroll.viewport().setAutoFillBackground(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.scroll)

        backup.changed.connect(self._on_manager_change)
        backup.runStateChanged.connect(self._on_run_state)
        backup.progressChanged.connect(self._on_progress)
        backup.runFinished.connect(self._on_manager_change)
        backup.historyChanged.connect(self._on_manager_change)
        backup.busyChanged.connect(self._on_manager_change)
        backup.taskFinished.connect(self._on_task_finished)

    # ---- construction -----------------------------------------------------------------------
    @staticmethod
    def _section(text: str) -> QLabel:
        return role_label(text, "section")

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        box = QVBoxLayout(card)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        return card, box

    def _build_header(self) -> QHBoxLayout:
        title = QLabel("Backup")
        title.setObjectName("pageTitle")
        self.start_button = QPushButton("Back up now")
        self.start_button.setObjectName("primary")
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.clicked.connect(self._start)
        row = QHBoxLayout()
        row.addWidget(title)
        row.addStretch(1)
        row.addWidget(self.start_button)
        title.setMinimumHeight(theme.CONTROL_H)  # the header keeps its height while the button is hidden
        return row

    def _build_progress_card(self) -> QFrame:
        self.progress_card, box = self._card()
        box.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
        box.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(theme.PROGRESS_H)
        self.progress_title = QLabel("")
        self.progress_detail = role_label("", "dim")
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._backup.cancel)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(self.progress_title)
        texts.addWidget(self.progress_detail)
        # A first backup runs for days; say that stopping it loses nothing.
        self.progress_hint = role_label("Cancel is safe: the next backup continues from here.", "faint")
        texts.addWidget(self.progress_hint)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addLayout(texts, 1)
        row.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addWidget(self.progress_bar)
        box.addLayout(row)
        self.progress_card.setVisible(False)
        return self.progress_card

    def _build_result(self) -> QWidget:
        self.result_box = transparent(QWidget())
        box = QVBoxLayout(self.result_box)
        box.setContentsMargins(2, 0, 2, 0)
        box.setSpacing(2)
        self.result_label = role_label("", "dim")
        self.result_label.setWordWrap(True)
        self.skipped_label = role_label("", "dim")
        self.skipped_label.setWordWrap(True)
        self.warnings_label = role_label("", "warn")
        box.addWidget(self.result_label)
        box.addWidget(self.skipped_label)
        box.addWidget(self.warnings_label)
        self.result_box.setVisible(False)
        return self.result_box

    def _build_restic_card(self) -> QFrame:
        self.restic_card, box = self._card()
        box.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(IconWidget(icon("warning", theme.STATUS_WARN), theme.ICON_PX), 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.restic_label = QLabel("")
        self.restic_label.setWordWrap(True)
        self.install_label = role_label(fmt.install_hint(), "dim")
        self.install_label.setWordWrap(True)
        self.install_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.restic_label)
        texts.addWidget(self.install_label)
        self.recheck_button = QPushButton("Check again")
        self.recheck_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recheck_button.clicked.connect(self._backup.recheck_tool)
        row.addLayout(texts, 1)
        row.addWidget(self.recheck_button, 0, Qt.AlignmentFlag.AlignTop)
        box.addLayout(row)
        self.restic_card.setVisible(False)
        return self.restic_card

    def _build_destination_card(self) -> QFrame:
        self.destination_card, self._destination_box = self._card()
        self._destination_box.setContentsMargins(theme.CARD_PAD, 12, theme.CARD_PAD - 4, 12)
        self._destination_box.setSpacing(2)
        self.settings_button: QPushButton | None = None
        self.connect_button: QPushButton | None = None
        self.destination_status: QLabel | None = None
        return self.destination_card

    # ---- public ---------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Bring every part up to date with the manager (the first call is what makes the page look at it)."""
        self._looked = True
        self._refresh_run()
        self._refresh_destination()
        self._refresh_folders()
        self._refresh_history()
        self._maybe_load_history()

    def start_blocker(self) -> str:
        b = self._backup
        return fmt.start_blocker(b.connected, b.restic_problem(), b.folders(), b.busy)

    # ---- manager signals ------------------------------------------------------------------------
    def _on_manager_change(self, *_args) -> None:
        if self._looked:
            self.refresh()

    def _on_run_state(self, _state: str) -> None:
        if self._backup.state != "idle":
            self._progress = None
        if self._looked:
            self.refresh()

    def _on_progress(self, progress: RunProgress) -> None:
        self._progress = progress
        if self._looked:
            self._refresh_progress()

    def _on_task_finished(self, kind: str, ok: bool, message: str) -> None:
        if kind == "open" and ok:
            self._history_state, self._history_requested = "loading", True
        elif kind == "history":
            self._history_state = "ok" if ok else "failed"
            self._history_error = "" if ok else message
            if self._looked:
                self._refresh_history()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    # ---- run: button, progress, result, tool problem ------------------------------------------
    def _start(self) -> None:
        self._backup.start()

    def _refresh_run(self) -> None:
        b = self._backup
        running = b.state != "idle"
        blocker = self.start_blocker()
        self.start_button.setVisible(not running)
        self.start_button.setEnabled(not blocker and b.can_start())
        self.start_button.setToolTip(blocker)
        self.progress_card.setVisible(running)
        if running:
            self._refresh_progress()
        result = b.last_result
        shown = not running and result is not None and result.kind == "backup"
        self.result_box.setVisible(shown)
        if shown:
            self._show_result(result)
        problem = b.restic_problem()
        self.restic_card.setVisible(bool(problem))
        self.restic_label.setText(problem)

    def _refresh_progress(self) -> None:
        b = self._backup
        kind = b.run_kind or "backup"
        self.progress_bar.setValue(fmt.progress_percent(self._progress))
        self.progress_title.setText(fmt.progress_title(self._progress, kind))
        self.progress_detail.setText(fmt.progress_detail(self._progress, kind))
        self.progress_detail.setVisible(bool(self.progress_detail.text()))
        self.progress_hint.setVisible(kind == "backup")
        cancelling = b.state == "cancelling"
        self.cancel_button.setEnabled(not cancelling)
        self.cancel_button.setText("Cancelling…" if cancelling else "Cancel")

    def _show_result(self, result: RunResult) -> None:
        message, skipped, warnings, tip = fmt.result_texts(result)
        self.result_label.setText(message)
        set_role(self.result_label, "dim" if result.ok or result.cancelled else "warn")
        self.skipped_label.setText(skipped)
        self.skipped_label.setVisible(bool(skipped))
        self.warnings_label.setText(warnings)
        self.warnings_label.setToolTip(tip)
        self.warnings_label.setVisible(bool(warnings))

    # ---- destination ----------------------------------------------------------------------------
    @staticmethod
    def _clear(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                BackupPage._clear(item.layout())

    def _refresh_destination(self) -> None:
        b = self._backup
        self._clear(self._destination_box)
        local_test = bool(os.environ.get(OVERRIDE_ENV))
        top = QHBoxLayout()
        top.setSpacing(12)
        if b.connected:
            top.addWidget(IconWidget(icon("hard-drives", theme.TEXT_DIM), theme.ICON_PX))
            top.addWidget(QLabel(fmt.destination_title(b.config.user, local_test)))
            top.addStretch(1)
            top.addWidget(role_label("Connected", "ok"))
            self.settings_button = QPushButton("Settings")
            self.settings_button.setObjectName("flat")
            self.settings_button.setIcon(icon("gear", theme.TEXT_DIM))
            self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.settings_button.clicked.connect(self.show_destination_dialog)
            self.destination_status = role_label(fmt.last_backup_line(b.config.last_run, b.stored_size), "dim")
            bottom = QHBoxLayout()
            bottom.setSpacing(12)
            bottom.addSpacing(theme.ICON_PX + top.spacing())  # line the text up under the title
            bottom.addWidget(self.destination_status, 1)
            bottom.addWidget(self.settings_button)
            self._destination_box.addLayout(top)
            self._destination_box.addLayout(bottom)
            self.connect_button = None
        else:
            top.addWidget(IconWidget(icon("hard-drives", theme.TEXT_FAINT), theme.ICON_PX))
            top.addWidget(role_label("No backup storage connected", "dim"))
            top.addStretch(1)
            self.connect_button = QPushButton("Connect…")
            self.connect_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.connect_button.clicked.connect(self.show_destination_dialog)
            top.addWidget(self.connect_button)
            self._destination_box.addLayout(top)
            self.settings_button = None
            self.destination_status = None

    # ---- folders --------------------------------------------------------------------------------
    def _refresh_folders(self) -> None:
        self._clear(self._folders_box)
        self.folder_rows = []
        entries = self._backup.folders()
        if not entries:
            empty = role_label("Right-click a folder in the list on the left and choose “Include in backup”.", "dim")
            empty.setWordWrap(True)
            empty.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
            self._folders_box.addWidget(empty)
            return
        for i, entry in enumerate(entries):
            if i:
                self._folders_box.addWidget(self._hairline())
            row = FolderRow(entry, fmt.folder_stats_text(entry))
            row.remove_button.clicked.connect(lambda _=False, path=entry.ref.path: self._backup.clear(path))
            self._folders_box.addWidget(row)
            self.folder_rows.append(row)

    @staticmethod
    def _hairline() -> QFrame:
        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        return line

    # ---- history --------------------------------------------------------------------------------
    def _maybe_load_history(self) -> None:
        """Ask for the history the first time the page is on screen while connected (never at app start)."""
        b = self._backup
        if not b.connected:
            self._history_requested, self._history_state = False, "unloaded"
            return
        if self._history_requested or not self.isVisible() or b.busy or b.state != "idle":
            return
        self._request_history()

    def _request_history(self) -> None:
        self._history_requested = True
        self._history_state = "loading"
        self._backup.refresh_history()  # a failure comes back as taskFinished("history", False, ...)
        if self._history_state == "loading" and not self._backup.busy:
            self._history_requested, self._history_state = False, "unloaded"  # did not start; try on the next change
        self._refresh_history()

    def _try_again(self) -> None:
        self._history_error = ""
        self._request_history()

    def _show_all_runs(self, on: bool) -> None:
        self._show_all = on
        self._refresh_history()

    def _refresh_history(self) -> None:
        b = self._backup
        self._clear(self._history_box)
        self.history_rows = []
        self.history_status = None
        self.try_again_button = None
        self.show_all_button = None
        shown = b.connected
        self.history_section.setVisible(shown)
        self.history_card.setVisible(shown)
        if not shown:
            return
        runs = b.runs()
        if runs:
            visible = runs if self._show_all else runs[: fmt.HISTORY_LIMIT]
            for i, run in enumerate(visible):
                if i:
                    self._history_box.addWidget(self._hairline())
                row = HistoryRow(run)
                row.restore_button.clicked.connect(lambda _=False, r=run: self.show_restore_dialog(r))
                self._history_box.addWidget(row)
                self.history_rows.append(row)
            if len(runs) > fmt.HISTORY_LIMIT:
                self._history_box.addWidget(self._hairline())
                more = QPushButton("Show fewer" if self._show_all else f"Show all ({len(runs)})")
                more.setObjectName("link")
                more.setCursor(Qt.CursorShape.PointingHandCursor)
                more.clicked.connect(lambda: self._show_all_runs(not self._show_all))
                self.show_all_button = more
                holder = Row()
                holder.setMinimumHeight(theme.CARD_ROW_H - 8)
                holder.layout_.addWidget(more)
                holder.layout_.addStretch(1)
                self._history_box.addWidget(holder)
            return
        if self._history_state == "failed":
            text = self._history_error or "The history could not be loaded."
            role = "warn"
        elif self._history_state == "ok":
            text, role = "No backups yet", "dim"
        else:
            text, role = "Loading…", "dim"
        row = Row()
        self.history_status = role_label(text, role)
        self.history_status.setWordWrap(True)
        row.layout_.addWidget(self.history_status, 1)
        if self._history_state == "failed":
            self.try_again_button = QPushButton("Try again")
            self.try_again_button.setObjectName("link")
            self.try_again_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.try_again_button.clicked.connect(self._try_again)
            row.layout_.addWidget(self.try_again_button)
        self._history_box.addWidget(row)

    # ---- dialogs --------------------------------------------------------------------------------
    def make_destination_dialog(self) -> BackupDestinationDialog:
        return BackupDestinationDialog(self._backup, self.window())

    def make_restore_dialog(self, run: Run) -> RestoreDialog:
        return RestoreDialog(self._backup, run, self.window())

    def show_destination_dialog(self) -> None:
        self._exec_dialog(self.make_destination_dialog)

    def show_restore_dialog(self, run: Run) -> None:
        self._exec_dialog(lambda: self.make_restore_dialog(run))

    def _exec_dialog(self, make) -> None:
        if self._dialog is not None:
            return
        dialog = self._dialog = make()
        try:
            dialog.exec()
        finally:
            self._dialog = None
            dialog.deleteLater()

    def close_dialogs(self) -> None:
        """Close an open dialog (the application is quitting); a running restore is cancelled."""
        if self._dialog is not None:
            self._dialog.reject()
