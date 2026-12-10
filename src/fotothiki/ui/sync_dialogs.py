"""The Sync dialogs: which side is right (first sync), files changed on both sides, the holding folder (and
emptying it), the sync settings and setting up the other computer.

All of them talk to ``SyncManager`` only. The login password lives in a line edit alone: it is never logged,
never stored here and is cleared when the dialog closes.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core import held as held_mod
from ..core import unison as U
from ..sync import DRIVE, LOCAL, REMOTE, SyncManager
from . import sync_format as fmt
from ..core.sshsetup import NEW, HostCheck
from .backup_dialogs import HostKeyPages, KeyTexts, _field_label, _footer, _FramelessDialog, _password_edit
from .backup_dialogs import _dialog_style_sheet as backup_dialog_sheet
from .backup_format import format_count
from .backup_widgets import ElidedLabel, role_label, set_role
from .export_dialog import PathField
from .icons import icon
from .widgets import SegmentedControl


def pick_folder(parent: QWidget | None, title: str, start: str) -> str:
    """Ask for a folder ("" when cancelled). A function of its own so tests can stand in for the dialog."""
    return QFileDialog.getExistingDirectory(parent, title, start)


def _sync_sheet() -> str:
    t = theme
    extra = [
        ("QFrame#choice", f"background: transparent; border: 1px solid {t.LINE_STRONG}; border-radius: {t.RADIUS}px;"),
        ("QFrame#choice[picked=true]", f"border: 2px solid {t.ACCENT};"),
        ("QRadioButton", "spacing: 10px;"),
        ("QRadioButton::indicator", f"width: 14px; height: 14px; border-radius: 8px; border: 1px solid {t.TEXT_DIM};"
                                    f" background: transparent;"),
        ("QRadioButton::indicator:checked", f"border: 5px solid {t.ACCENT}; background: {t.BG_FIELD};"),
        ("QFrame#conflictRow", f"border-bottom: 1px solid {t.LINE};"),
        ("QPushButton#danger", f"border: 1px solid {t.STATUS_WARN}; color: {t.STATUS_WARN};"),
        ("QPushButton#danger:hover:enabled", f"background: {t.BG_HOVER};"),
        ("QPushButton#danger:disabled", f"border-color: {t.LINE}; color: {t.TEXT_FAINT};"),
        ("QTreeWidget", f"background: {t.BG_FIELD}; border: 1px solid {t.LINE}; border-radius: {t.RADIUS}px;"
                        f" outline: 0; alternate-background-color: {t.BG_FIELD};"),
        ("QTreeWidget::item", "padding: 3px 0;"),
        ("QTreeWidget::item:selected", f"background: {t.BG_SELECTED}; color: {t.TEXT};"),
        ("QTreeWidget::item:hover:!selected", f"background: {t.BG_HOVER};"),
        ("QHeaderView::section", f"background: transparent; color: {t.TEXT_DIM}; border: none;"
                                 f" border-bottom: 1px solid {t.LINE}; padding: 6px 4px;"),
        ("QSpinBox#days", f"min-width: {t.SYNC_DAYS_W - 16}px; max-width: {t.SYNC_DAYS_W}px;"),
        ('QLabel[role="body"]', f"color: {t.TEXT};"),
    ]
    return backup_dialog_sheet() + "\n" + "\n".join(f"#dlgFrame {sel} {{ {decl} }}" for sel, decl in extra)


class _SyncDialog(_FramelessDialog):
    def __init__(self, title: str, width: int, sync: SyncManager, parent: QWidget | None = None):
        super().__init__(title, width, parent)
        self._sync = sync
        self.setStyleSheet(_sync_sheet())

    @staticmethod
    def _wrapped(text: str, role: str = "") -> QLabel:
        label = role_label(text, role)
        label.setWordWrap(True)
        return label


# ---------------------------------------------------------------------------------------------
# First sync: which side is right?
# ---------------------------------------------------------------------------------------------
class _Dot(QWidget):
    """The round radio mark of a choice card."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.on = False
        self.setFixedSize(16, 16)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.ACCENT if self.on else theme.TEXT_DIM), 1.4))
        p.drawEllipse(QRectF(1.5, 1.5, 13, 13))
        if self.on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(QRectF(4.5, 4.5, 7, 7))


class _Choice(QFrame):
    """One radio card: the side's name and, when known, how big it is."""

    clicked = Signal()

    def __init__(self, bold: str, rest: str, detail: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("choice")
        self.setProperty("picked", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.picked = False
        self.radio = _Dot()
        self.text = QLabel(f"<b>{bold}</b>{rest}")
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.detail = role_label(detail, "dim")
        self.detail.setVisible(bool(detail))
        box = QVBoxLayout()
        box.setSpacing(2)
        box.addWidget(self.text)
        box.addWidget(self.detail)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(12)
        row.addWidget(self.radio, 0, Qt.AlignmentFlag.AlignTop)
        row.addLayout(box, 1)
        # the labels must not swallow the click
        for w in (self.text, self.detail, self.radio):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_picked(self, on: bool) -> None:
        self.picked = on
        self.radio.on = on
        self.radio.update()
        self.setProperty("picked", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def click(self) -> None:
        self.clicked.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.click()
        super().mousePressEvent(event)


class FirstSyncDialog(_SyncDialog):
    """Asked once per pair, before the first comparison. No side is preselected."""

    def __init__(self, sync: SyncManager, pair_key: str, sizes: dict[str, int | None] | None = None,
                 parent: QWidget | None = None):
        other = sync.other_name(pair_key)
        super().__init__("First sync: which side is right?", theme.SYNC_FIRST_W, sync, parent)
        self.force: str | None = None
        sizes = sizes or {}
        _page, box = self._page()
        intro = self._wrapped(fmt.first_sync_intro(other), "body")
        box.addWidget(intro)
        box.addSpacing(6)
        box.addWidget(self._wrapped(fmt.FIRST_SYNC_QUESTION, "body"))
        box.addSpacing(4)
        machine = sync.config.machine_name
        local_size = sizes.get(LOCAL)
        other_size = sizes.get("other")
        self.this_choice = _Choice("This computer", f" ({machine})" if machine else "",
                                   fmt.size_text(local_size) if local_size else "")
        self.other_choice = _Choice(other, "", fmt.size_text(other_size) if other_size else "")
        self.this_choice.clicked.connect(lambda: self._pick(U.A))
        self.other_choice.clicked.connect(lambda: self._pick(U.B))
        box.addWidget(self.this_choice)
        box.addWidget(self.other_choice)
        box.addSpacing(6)
        box.addWidget(self._wrapped(fmt.first_sync_explain(sync.hold_days), "dim"))
        box.addSpacing(14)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.go_button = self._button("Compare and preview", primary=True)
        self.go_button.setEnabled(False)
        self.go_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.cancel_button, self.go_button)))
        self._fit()

    def _pick(self, side: str) -> None:
        self.force = side
        self.this_choice.set_picked(side == U.A)
        self.other_choice.set_picked(side == U.B)
        self.go_button.setEnabled(True)


# ---------------------------------------------------------------------------------------------
# Files changed on both sides
# ---------------------------------------------------------------------------------------------
class _ConflictRow(QFrame):
    def __init__(self, item: U.PlanItem, other: str, side: str | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.item = item
        self.setObjectName("conflictRow")
        name, edits = fmt.conflict_name(item)
        head = QLabel(f"{name}" + (' <span style="color:%s">· edits</span>' % theme.TEXT_DIM if edits else ""))
        head.setTextFormat(Qt.TextFormat.RichText)
        self.name_label = head
        self.text_label = role_label(fmt.conflict_text(item, other), "dim")
        self.text_label.setWordWrap(True)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(head)
        texts.addWidget(self.text_label)
        self.choice = SegmentedControl(list(fmt.conflict_labels(item, other)), fmt.conflict_index(item, side))
        self.choice.setFixedWidth(theme.SYNC_CONFLICT_SEG_W)
        row = QHBoxLayout(self)
        row.setContentsMargins(22, 12, 22, 12)
        row.setSpacing(16)
        row.addLayout(texts, 1)
        row.addWidget(self.choice, 0, Qt.AlignmentFlag.AlignVCenter)

    def side(self) -> str | None:
        return fmt.conflict_choice_side(self.item, self.choice.currentIndex())


class ConflictDialog(_SyncDialog):
    """The one question the app asks: per file, whose version wins, or leave it for the next sync."""

    def __init__(self, sync: SyncManager, parent: QWidget | None = None):
        data = sync.preview
        conflicts = data.conflicts if data else []
        other = data.other if data else sync.other_name("remote")
        super().__init__(fmt.conflicts_headline(len(conflicts)), theme.SYNC_CONFLICT_W, sync, parent)
        _page, box = self._page()
        box.setContentsMargins(0, 0, 0, 20)
        box.setSpacing(0)
        self.rows: list[_ConflictRow] = []
        inner = QWidget()
        column = QVBoxLayout(inner)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        for item in conflicts:
            row = _ConflictRow(item, other, data.choices.get(item.path) if data else None)
            column.addWidget(row)
            self.rows.append(row)
        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedHeight(min(theme.SYNC_CONFLICT_LIST_H, max(1, len(conflicts)) * 84))
        scroll.viewport().setAutoFillBackground(False)
        box.addWidget(scroll)
        self.note = role_label(f"The version you don't pick goes to the holding folder for {sync.hold_days} days.", "dim")
        self.note.setWordWrap(True)
        self.back_button = self._button("Back")
        self.back_button.clicked.connect(self.reject)
        self.use_button = self._button("Use these choices", primary=True)
        self.use_button.clicked.connect(self._use)
        footer = QHBoxLayout()
        footer.setContentsMargins(22, 16, 22, 0)
        footer.setSpacing(10)
        footer.addWidget(self.note, 1)
        footer.addWidget(self.back_button)
        footer.addWidget(self.use_button)
        box.addLayout(footer)
        self._fit()

    def choices(self) -> dict[str, str | None]:
        return {row.item.path: row.side() for row in self.rows}

    def _use(self) -> None:
        for path, side in self.choices().items():
            self._sync.set_choice(path, side)
        self.accept()


# ---------------------------------------------------------------------------------------------
# The holding folder
# ---------------------------------------------------------------------------------------------
class EmptyHeldDialog(_SyncDialog):
    """"Empty the holding folder?" Cancel is the default button, so Enter does not delete."""

    def __init__(self, sync: SyncManager, name: str, files: int, size: int, parent: QWidget | None = None):
        super().__init__("Empty the holding folder?", theme.SYNC_EMPTY_W, sync, parent)
        _page, box = self._page()
        body = role_label(fmt.empty_body(name, files, size), "body")
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setWordWrap(True)
        self.body_label = body
        self.warning_label = self._wrapped(fmt.EMPTY_WARNING, "body")
        self.later_label = self._wrapped(fmt.empty_remaining(sync.hold_days), "body")
        box.addWidget(body)
        box.addWidget(self.warning_label)
        box.addWidget(self.later_label)
        box.addSpacing(14)
        self.cancel_button = self._button("Cancel", primary=True)
        self.cancel_button.setDefault(True)
        self.cancel_button.setAutoDefault(True)
        self.cancel_button.clicked.connect(self.reject)
        self.remove_button = self._button(fmt.empty_button(files))
        self.remove_button.setObjectName("danger")
        self.remove_button.setAutoDefault(False)
        self.remove_button.setDefault(False)
        self.remove_button.clicked.connect(self.accept)
        box.addLayout(_footer(right=(self.cancel_button, self.remove_button)))
        self._fit()
        self.cancel_button.setFocus()


class HeldDialog(_SyncDialog):
    """What a holding folder keeps, grouped by the sync that held it and the folder the files were in. Restore and
    Empty now work for the folders on this computer; the other computer's list is read-only."""

    FILE_ROLE = Qt.ItemDataRole.UserRole + 1
    GROUP_ROLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self, sync: SyncManager, key: str, name: str, parent: QWidget | None = None,
                 now: datetime | None = None):
        super().__init__(fmt.held_title(name, sync.held_stats(key)), theme.SYNC_HELD_W, sync, parent)
        self._key = key
        self._name = name
        self._now = now or datetime.now()
        self._pending_restores: list[tuple[str, list[str]]] = []
        self._restored = held_mod.Restored()
        self.last_report = ""
        self._batches: dict[str, held_mod.Batch] = {}
        self._loaded = False
        _page, box = self._page()
        box.setContentsMargins(22, 14, 22, 20)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["File", "Was in", "Held since", "Goes on", "Size"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setFixedHeight(theme.SYNC_HELD_LIST_H)
        self.tree.setIndentation(14)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, header.ResizeMode.Stretch)
        header.setSectionResizeMode(0, header.ResizeMode.Fixed)
        self.tree.setColumnWidth(0, 190)
        for col, width in ((2, 86), (3, 86), (4, 80)):
            header.setSectionResizeMode(col, header.ResizeMode.Fixed)
            self.tree.setColumnWidth(col, width)
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        box.addWidget(self.tree)
        self.status_label = role_label("Loading…", "dim")
        self.status_label.setWordWrap(True)
        box.addSpacing(6)
        box.addWidget(self.status_label)
        self.status_label.setVisible(True)
        self.hint_label = role_label("", "faint")
        self.hint_label.setWordWrap(True)
        box.addWidget(self.hint_label)
        box.addSpacing(10)
        self.restore_button = self._button("Restore")
        self.restore_button.clicked.connect(self.restore_selected)
        self.empty_button = self._button("Empty now…")
        self.empty_button.setObjectName("danger")
        self.empty_button.clicked.connect(self.empty_now)
        self.close_button = self._button("Close")
        self.close_button.clicked.connect(self.reject)
        box.addLayout(_footer(self.restore_button, right=(self.empty_button, self.close_button)))
        self._empty_dialog: EmptyHeldDialog | None = None
        sync.heldLoaded.connect(self._on_loaded)
        sync.heldRestored.connect(self._on_restored)
        sync.heldEmptied.connect(self._on_emptied)
        sync.taskFinished.connect(self._on_task_finished)
        self._fit()
        self._update_buttons()
        sync.load_held(key)

    def _say(self, text: str, role: str = "dim") -> None:
        self.status_label.setText(text)
        set_role(self.status_label, role)
        self.status_label.setVisible(bool(text))
        self._fit()

    # ---- building -----------------------------------------------------------------------------
    @property
    def can_modify(self) -> bool:
        return self._sync.can_modify_held(self._key)

    def _on_loaded(self, key: str, batches: list, error: str) -> None:
        if key != self._key:
            return
        self._loaded = True
        self.tree.clear()
        self._batches = {b.name: b for b in batches}
        if error:
            self._say(error, "warn")
        else:
            nothing = not any(b.count for b in batches)
            self._say("Nothing is held." if nothing else "")
            self._fill(batches)
        self.title_label.setText(self._title())
        self._update_buttons()

    def _title(self) -> str:
        files = sum(b.count for b in self._batches.values())
        size = sum(b.size for b in self._batches.values())
        return fmt.held_title(self._name, fmt.HeldStats(files, size)) if self._loaded else fmt.held_title(
            self._name, self._sync.held_stats(self._key))

    def _fill(self, batches: list[held_mod.Batch]) -> None:
        days = self._sync.hold_days
        for batch in batches:
            groups: dict[str, list[held_mod.HeldFile]] = {}
            for f in batch.files:
                folder = f.original.rpartition("/")[0]
                groups.setdefault(folder, []).append(f)
            when = fmt.short_day(batch.held_on)
            ends = fmt.goes_on(batch, days)
            for folder in sorted(groups, key=lambda f: (-sum(x.size for x in groups[f]), f)):
                files = groups[folder]
                item = QTreeWidgetItem([f"{format_count(len(files))} file{'' if len(files) == 1 else 's'}",
                                        fmt.held_group_label(folder, files), when, fmt.short_day(ends),
                                        fmt.size_text(sum(f.size for f in files))])
                item.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setData(0, self.GROUP_ROLE, (batch.name, folder, tuple(f.rel for f in files)))
                item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                item.setData(0, self.FILE_ROLE, None)
                item.setData(1, self.GROUP_ROLE, files)  # the files, turned into rows when the group is opened
                if fmt.is_soon(ends, self._now, theme.SYNC_SOON_DAYS):
                    item.setForeground(3, QColor(theme.STATUS_WARN))
                self.tree.addTopLevelItem(item)
        self.tree.headerItem().setTextAlignment(4, Qt.AlignmentFlag.AlignRight)

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        files = item.data(1, self.GROUP_ROLE)
        if not files or item.childCount():
            return
        batch_name, _folder, _rels = item.data(0, self.GROUP_ROLE)
        batch = self._batches.get(batch_name)
        ends = fmt.goes_on(batch, self._sync.hold_days) if batch else None
        for f in files:
            name, _folder, edits = fmt.describe_path(f.original)
            note = "older version" if f.rel != f.original else ("edits" if edits else "")
            child = QTreeWidgetItem([name, note, item.text(2), item.text(3), fmt.size_text(f.size)])
            child.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            child.setData(0, self.FILE_ROLE, (batch_name, f.rel))
            if ends is not None and fmt.is_soon(ends, self._now, theme.SYNC_SOON_DAYS):
                child.setForeground(3, QColor(theme.STATUS_WARN))
            item.addChild(child)

    def expand_all_groups(self) -> None:
        """For tests and screenshots: open every group."""
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)

    # ---- selection and buttons -------------------------------------------------------------------
    def selected_targets(self) -> dict[str, list[str]]:
        """{batch: [path inside the batch]} for the selected rows: a group line stands for all its files."""
        out: dict[str, list[str]] = {}
        seen: set[tuple[str, str]] = set()
        for item in self.tree.selectedItems():
            single = item.data(0, self.FILE_ROLE)
            group = item.data(0, self.GROUP_ROLE)
            pairs = []
            if single:
                pairs = [(single[0], single[1])]
            elif group:
                pairs = [(group[0], rel) for rel in group[2]]
            for batch, rel in pairs:
                if (batch, rel) not in seen:
                    seen.add((batch, rel))
                    out.setdefault(batch, []).append(rel)
        return out

    def _update_buttons(self) -> None:
        modify = self.can_modify
        self.restore_button.setEnabled(modify and bool(self.tree.selectedItems()))
        has_files = any(b.count for b in self._batches.values())
        self.empty_button.setEnabled(modify and has_files)
        if self._key == REMOTE:
            self.hint_label.setText(f"Restore and Empty now: on {self._name}")
            self.hint_label.setVisible(True)
        else:
            self.hint_label.setVisible(False)

    # ---- actions ----------------------------------------------------------------------------------
    def restore_selected(self) -> None:
        targets = self.selected_targets()
        if not targets or not self.can_modify:
            return
        self._pending_restores = list(targets.items())
        self._restored = held_mod.Restored()
        self._restore_next()

    def _restore_next(self) -> None:
        if not self._pending_restores:
            self._finish_restore()
            return
        batch, rels = self._pending_restores.pop(0)
        self.restore_button.setEnabled(False)
        self._say("Restoring…")
        if not self._sync.restore_held(self._key, batch, rels):
            self._say("Could not restore now. Try again in a moment.", "warn")
            self._pending_restores = []

    def _on_restored(self, key: str, restored: held_mod.Restored) -> None:
        if key != self._key:
            return
        self._restored.restored.extend(restored.restored)
        self._restored.clashes.extend(restored.clashes)
        self._restored.failed.extend(restored.failed)
        QTimer.singleShot(0, self._restore_next)

    def _finish_restore(self) -> None:
        r = self._restored
        self.last_report = fmt.restore_report(len(r.restored), len(r.clashes), len(r.failed))
        self._say(self.last_report, "warn" if r.clashes or r.failed else "dim")
        self._sync.load_held(self._key)  # the list again, without what came back

    def _on_task_finished(self, kind: str, ok: bool, message: str) -> None:
        if kind in ("restore", "empty") and not ok:
            self._say(message, "warn")
            self._pending_restores = []

    def make_empty_dialog(self, files: int, size: int) -> EmptyHeldDialog:
        return EmptyHeldDialog(self._sync, self._name, files, size, self)

    def empty_now(self) -> None:
        """Ask first; nothing is removed unless the red button is pressed."""
        if not self.can_modify:
            return
        files = sum(b.count for b in self._batches.values())
        size = sum(b.size for b in self._batches.values())
        if not files:
            return
        dialog = self._empty_dialog = self.make_empty_dialog(files, size)
        try:
            accepted = dialog.exec() == EmptyHeldDialog.DialogCode.Accepted
        finally:
            self._empty_dialog = None
            dialog.deleteLater()
        if accepted:
            self.empty_button.setEnabled(False)
            self._sync.empty_held(self._key)

    def _on_emptied(self, key: str, files: int, size: int) -> None:
        if key != self._key:
            return
        self._say(f"Removed {format_count(files)} file{'' if files == 1 else 's'} ({fmt.size_text(size)}) for good.")
        self._sync.load_held(self._key)

    def done(self, result: int) -> None:
        for signal, slot in ((self._sync.heldLoaded, self._on_loaded), (self._sync.heldRestored, self._on_restored),
                             (self._sync.heldEmptied, self._on_emptied),
                             (self._sync.taskFinished, self._on_task_finished)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        super().done(result)


# ---------------------------------------------------------------------------------------------
# Settings, and the other computer
# ---------------------------------------------------------------------------------------------
class SyncSettingsDialog(_SyncDialog):
    def __init__(self, sync: SyncManager, parent: QWidget | None = None):
        super().__init__("Sync settings", theme.SYNC_SETTINGS_W, sync, parent)
        self.wants_remote = False
        _page, box = self._page()
        cfg = sync.config
        self.library_field = PathField()
        self.library_field.setPath(cfg.library.display if cfg.library else "")
        self.library_button = self._button("Choose…")
        self.drive_field = PathField()
        self.drive_field.setPath(cfg.drive.display if cfg.drive.configured else "")
        self.drive_button = self._button("Choose…")
        self.status_label = role_label("", "warn")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        self.days = QSpinBox()
        self.days.setObjectName("days")
        self.days.setRange(1, 365)
        self.days.setValue(cfg.hold_days)
        self.days.setFixedWidth(theme.SYNC_DAYS_W)
        self.days_unit = QLabel("days")
        self.remote_button = self._button("The other computer…")
        self.remote_button.setObjectName("link")
        self.remote_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_button = self._button("Done", primary=True)
        self.library_button.clicked.connect(self.choose_library)
        self.drive_button.clicked.connect(self.choose_drive)
        self.days.valueChanged.connect(self._days_changed)
        self.remote_button.clicked.connect(self._open_remote)
        self.done_button.clicked.connect(self.accept)
        box.addWidget(_field_label("Library folder on this computer"))
        box.addLayout(self._path_row(self.library_field, self.library_button))
        box.addWidget(_field_label("Library folder on the drive"))
        box.addLayout(self._path_row(self.drive_field, self.drive_button))
        box.addWidget(self.status_label)
        box.addWidget(_field_label("Keep deleted and replaced files for"))
        days_row = QHBoxLayout()
        days_row.setSpacing(10)
        days_row.addWidget(self.days)
        days_row.addWidget(self.days_unit)
        days_row.addStretch(1)
        box.addLayout(days_row)
        box.addSpacing(10)
        link_row = QHBoxLayout()
        link_row.addWidget(self.remote_button)
        link_row.addStretch(1)
        box.addLayout(link_row)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.done_button,)))
        self._fit()

    @staticmethod
    def _path_row(field: QWidget, button: QPushButton) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(field, 1)
        row.addWidget(button)
        return row

    def _start_dir(self, path: Path | None) -> str:
        return str(path) if path is not None else str(Path.home())

    def _complain(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))
        self._fit()

    def choose_library(self) -> None:
        chosen = pick_folder(self, "Library folder on this computer", self._start_dir(self._sync.library_path()))
        if not chosen:
            return
        if not self._sync.set_library(chosen):
            self._complain("Wait until the sync is finished.")
            return
        self._complain("")
        self.library_field.setPath(self._sync.config.library.display)  # type: ignore[union-attr]

    def choose_drive(self) -> None:
        chosen = pick_folder(self, "Library folder on the drive", self._start_dir(self._sync.drive_path()))
        if not chosen:
            return
        try:
            ok = self._sync.set_drive(chosen)
        except ValueError:
            self._complain("That folder is not on an external drive. Plug the drive in and choose its library folder.")
            return
        if not ok:
            self._complain("Wait until the sync is finished.")
            return
        self._complain("")
        self.drive_field.setPath(self._sync.config.drive.display)

    def _days_changed(self, value: int) -> None:
        self._sync.set_hold_days(value)
        self.days_unit.setText(fmt.days_text(value))

    def _open_remote(self) -> None:
        self.wants_remote = True
        self.accept()


_SYNC_KEY_TEXTS = KeyTexts(
    confirm_title="Is this your other computer?",
    key_label="That computer's key",
    intro="This computer has not connected to <b>{host}</b> before. Check that the key below is that computer's, "
          "so your login password goes to the right place.",
    how="On the other computer, open a terminal and run:",
    command="ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub",
    sent="Nothing has been sent to that computer yet.",
    changed_intro="The key of <b>{host}</b> has changed. Either that computer was reinstalled, or something else "
                  "is answering at this address.",
    stop="Nothing was sent. If you did not reinstall that computer, stop here.",
)


class RemoteDialog(HostKeyPages, _SyncDialog):
    """Set up the other computer: its address and user, where its library is, and its login password once."""

    def __init__(self, sync: SyncManager, parent: QWidget | None = None):
        super().__init__("The other computer", theme.SYNC_REMOTE_W, sync, parent)
        _page, box = self._page()
        self.form_page = _page
        remote = sync.config.remote
        self._working = False
        self.host_edit = QLineEdit(remote.host)
        self.host_edit.setPlaceholderText("name or address")
        self.user_edit = QLineEdit(remote.user)
        self.path_edit = QLineEdit(remote.path)
        self.path_edit.setPlaceholderText("~/Pictures")
        self.name_edit = QLineEdit(remote.name)
        self.name_edit.setPlaceholderText("Studio PC")
        self.password_edit = _password_edit()
        self.note = role_label("", "note")
        self.note.setWordWrap(True)
        self.status_label = role_label("", "warn")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        self.cancel_button = self._button("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.connect_button = self._button("Connect", primary=True)
        self.connect_button.clicked.connect(self.start_connect)
        for edit in (self.host_edit, self.user_edit, self.path_edit, self.name_edit, self.password_edit):
            edit.returnPressed.connect(self.start_connect)
            edit.textChanged.connect(self._update_button)
        box.addWidget(_field_label("Name or address"))
        box.addWidget(self.host_edit)
        box.addWidget(_field_label("User there"))
        box.addWidget(self.user_edit)
        box.addWidget(_field_label("Library folder there"))
        box.addWidget(self.path_edit)
        box.addWidget(_field_label("Name to show (optional)"))
        box.addWidget(self.name_edit)
        box.addWidget(_field_label("Its login password, once, to install this app's key (not kept)"))
        box.addWidget(self.password_edit)
        box.addSpacing(4)
        box.addWidget(self.note)
        box.addWidget(self.status_label)
        box.addSpacing(14)
        box.addLayout(_footer(right=(self.cancel_button, self.connect_button)))
        self._build_key_pages(_SYNC_KEY_TEXTS)
        sync.remoteSetupFinished.connect(self._on_finished)
        sync.remoteKeyQuestion.connect(self._on_key_question)
        self.title_label.setText("The other computer")
        self._set_page(self.form_page)
        self._update_button()
        self._fit()

    def _update_button(self) -> None:
        ready = bool(self.host_edit.text().strip() and self.user_edit.text().strip()
                     and self.path_edit.text().strip())
        self.connect_button.setEnabled(ready and not self._working)

    def start_connect(self) -> None:
        if self._working or not self.connect_button.isEnabled():
            return
        self._working = True
        self.status_label.setVisible(False)
        self.note.setText("Connecting…")
        self.connect_button.setEnabled(False)
        self._fit()
        self._sync.set_remote(self.host_edit.text(), self.user_edit.text(), self.path_edit.text(),
                              self.name_edit.text(), self.password_edit.text())

    def _on_key_question(self, check: HostCheck) -> None:
        """The other computer's key needs the user's eyes; nothing was sent to it."""
        if not self._working:
            return
        self._working = False
        self.note.setText("")
        self._update_button()
        if check.state == NEW:
            self.show_key_confirm(check)
        else:
            self.show_key_changed(check)

    def _key_back(self) -> None:
        self._show_form()

    def _show_form(self) -> None:
        self.title_label.setText("The other computer")
        self._set_page(self.form_page)
        self.password_edit.setFocus()

    def _key_continue(self, key) -> None:
        self._working = True
        self._sync.set_remote(self.host_edit.text(), self.user_edit.text(), self.path_edit.text(),
                              self.name_edit.text(), self.password_edit.text(), trusted=key)

    def _key_forget(self, check: HostCheck) -> None:
        self._sync.forget_host_key(check.host, self.user_edit.text())
        self._show_form()
        self.start_connect()  # asks again, now as a first use

    def _on_finished(self, ok: bool, message: str) -> None:
        self._working = False
        if not ok and self.current_page() is self.key_page:
            self.key_failed(message)  # the password stays for another try
            return
        self.password_edit.clear()
        self.note.setText("")
        if ok:
            if message:  # connected, but the other side has something to fix (no Unison, wrong folder)
                self.note.setText(message)
            self.accept()
            return
        self.status_label.setText(message)
        self.status_label.setVisible(True)
        self._update_button()
        self._fit()

    def done(self, result: int) -> None:
        for signal, slot in ((self._sync.remoteSetupFinished, self._on_finished),
                             (self._sync.remoteKeyQuestion, self._on_key_question)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        super().done(result)
