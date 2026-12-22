"""The Sync page: where each copy of the library is, one row per pair with its Sync now button, the preview that
comes before anything is copied, and the progress while a sync runs.

Everything it shows comes from ``SyncManager``; it never runs Unison, the network or the disk itself. Nothing
is asked of the manager before the page is first shown, so opening the app does no work.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core import unison as U
from ..core.sync_config import PAIR_DRIVE, PAIR_REMOTE
from ..foldersizes import FolderSizes
from ..state import AppState
from ..sync import (
    ABSENT, AWAY, CONNECTED, DRIVE, IDLE, LOCAL, PREVIEW, PROBLEM, REMOTE, UNSET, CANCELLING, CHECKING, RUNNING,
    Location, PairInfo, SyncManager, SyncOutcome,
)  # fmt: skip
from . import storage_format as sfmt
from . import sync_format as fmt
from .backup_page import Row
from .backup_page import _style_sheet as backup_style_sheet
from .backup_widgets import ElidedLabel, role_label, set_role
from .icons import icon
from .storage_page import StoragePage, ViewSwitch
from .sync_dialogs import (
    ConflictDialog,
    EmptyHeldDialog,
    FirstSyncDialog,
    HeldDialog,
    RemoteDialog,
    SyncSettingsDialog,
    pick_folder,
)
from .widgets import IconWidget, transparent

LOCATION_ICONS = {LOCAL: "desktop", REMOTE: "laptop", DRIVE: "hard-drive"}


def _style_sheet() -> str:
    t = theme
    extra = [
        ("QFrame#lineRow", "background: transparent; border: none; border-radius: 4px;"),
        ("QFrame#lineRow:hover", f"background: {t.BG_HOVER};"),
        ("QFrame#lineRow[open=true]", f"background: {t.BG_HOVER};"),
        ("QListView", "background: transparent; border: none; outline: none;"),
        ("QListView::item", "border: none;"),
        ("QPushButton#warn", f"border: 1px solid {t.STATUS_WARN}; color: {t.STATUS_WARN};"),
    ]
    rules = "\n".join(f"#syncPage {sel} {{ {decl} }}" for sel, decl in extra)
    return backup_style_sheet().replace("#backupPage", "#syncPage") + "\n" + rules


# ---------------------------------------------------------------------------------------------
# Big file lists: a model and a painting delegate, so 50,000 rows stay fast
# ---------------------------------------------------------------------------------------------
SIZE_ROLE = Qt.ItemDataRole.UserRole + 1


class FileListModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._files: list[tuple[str, int]] = []

    def set_files(self, files: list[tuple[str, int]]) -> None:
        self.beginResetModel()
        self._files = files
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._files)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._files):
            return None
        path, size = self._files[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return path
        if role == SIZE_ROLE:
            return size
        return None


class FileDelegate(QStyledItemDelegate):
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), theme.SYNC_LIST_ROW_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        rect = option.rect
        size_w = theme.SYNC_LIST_SIZE_W
        painter.save()
        painter.setFont(option.font)
        fm = QFontMetrics(option.font)
        path = index.data(Qt.ItemDataRole.DisplayRole) or ""
        size = index.data(SIZE_ROLE) or 0
        painter.setPen(QColor(theme.TEXT))
        text_rect = QRect(rect.left() + theme.CARD_PAD, rect.top(), rect.width() - size_w - theme.CARD_PAD * 2,
                          rect.height())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(path, Qt.TextElideMode.ElideMiddle, text_rect.width()))
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(QRect(rect.right() - size_w - theme.CARD_PAD, rect.top(), size_w, rect.height()),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, fmt.size_text(size))
        painter.restore()


class FileList(QListView):
    """The files of one line of the preview. It is as tall as its rows, up to a limit, then it scrolls."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.file_model = FileListModel(self)
        self.setModel(self.file_model)
        self.setItemDelegate(FileDelegate(self))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)

    def set_files(self, files: list[tuple[str, int]]) -> None:
        self.file_model.set_files(files)
        height = min(theme.SYNC_LIST_MAX_H, max(1, len(files)) * theme.SYNC_LIST_ROW_H + 8)
        self.setFixedHeight(height)


# ---------------------------------------------------------------------------------------------
# Preview pieces
# ---------------------------------------------------------------------------------------------
class PlanLine(QFrame):
    """One line of a direction card: "▸ New · 412 files · 18.6 GB". Opens the file list when clicked."""

    clicked = Signal()

    def __init__(self, label: str, note: str, count: int, size: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("lineRow")
        self.setProperty("open", False)
        self.count = count
        self.arrow = QLabel("▸")
        self.arrow.setFixedWidth(14)
        text = label + (f' <span style="color:{theme.TEXT_FAINT}">{note}</span>' if note else "")
        self.label = QLabel(text)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.count_label = QLabel(fmt.line_count_text(count) if count else "—")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.count_label.setFixedWidth(theme.SYNC_CARD_COUNT_W)
        self.size_label = role_label(fmt.size_text(size) if count else "", "dim")
        self.size_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.size_label.setFixedWidth(theme.SYNC_CARD_SIZE_W)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(4)
        row.addWidget(self.arrow)
        row.addWidget(self.label, 1)
        row.addWidget(self.count_label)
        row.addWidget(self.size_label)
        if count:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            for w in (self.arrow, self.label, self.count_label):
                w.setStyleSheet(f"color: {theme.TEXT_FAINT};")
        for w in (self.arrow, self.label, self.count_label, self.size_label):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_open(self, on: bool) -> None:
        self.arrow.setText("▾" if on else "▸")
        self.setProperty("open", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.count:
            self.clicked.emit()
        super().mousePressEvent(event)


class PlanCard(QFrame):
    """"→ To this computer" or "← To MacBook Pro", with New, Changed and Deleted lines."""

    lineClicked = Signal(str, str)  # direction, kind

    def __init__(self, direction: str, title: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self.direction = direction
        self.lines: dict[str, PlanLine] = {}
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(theme.CARD_PAD - 4, 12, theme.CARD_PAD - 4, 10)
        self._box.setSpacing(2)
        self.title_label = QLabel(f"<b>{title}</b>")
        self.title_label.setTextFormat(Qt.TextFormat.RichText)
        self._box.addWidget(self.title_label)
        self._box.addSpacing(4)

    def add_line(self, kind: str, label: str, note: str, count: int, size: int) -> None:
        line = PlanLine(label, note, count, size)
        line.clicked.connect(lambda k=kind: self.lineClicked.emit(self.direction, k))
        self.lines[kind] = line
        self._box.addWidget(line)

    def set_open(self, kind: str | None) -> None:
        for k, line in self.lines.items():
            line.set_open(k == kind)


# ---------------------------------------------------------------------------------------------
# Rows of the Locations and Sync cards
# ---------------------------------------------------------------------------------------------
class LocationRow(Row):
    def __init__(self, loc: Location, name_line: str, path_line: str, held_text: str, status: tuple[str, str],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.loc = loc
        self.setMinimumHeight(theme.SYNC_ROW_H + 16)
        faint = loc.status in (ABSENT, UNSET)
        icon_name = LOCATION_ICONS.get(loc.key, "folder-simple")
        glyph = IconWidget(icon(icon_name, theme.TEXT_FAINT if faint else theme.TEXT_DIM), theme.ICON_PX)
        self.layout_.addWidget(glyph, 0, Qt.AlignmentFlag.AlignTop)
        self.layout_.setContentsMargins(theme.CARD_PAD, 12, theme.CARD_PAD, 12)
        column = QVBoxLayout()
        column.setSpacing(3)
        self.name_label = QLabel(name_line)
        self.name_label.setTextFormat(Qt.TextFormat.RichText)
        if faint:
            self.name_label.setProperty("role", "faint")
        self.path_label = ElidedLabel(path_line)
        self.path_label.setProperty("role", "faint" if faint else "dim")
        self.path_label.setVisible(bool(path_line))
        self.problem_label = role_label("", "dim")
        self.problem_label.setWordWrap(True)
        self.problem_label.setVisible(False)
        self.held_label = role_label(held_text, "dim")
        self.held_label.setVisible(bool(held_text))
        self.view_button = self._link("View")
        self.empty_button = self._link("Empty now")
        self.empty_hint = role_label("", "faint")
        self.retry_button = self._link("Try again")
        self.action_button = QPushButton("")
        self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_button.setVisible(False)
        held_row = QHBoxLayout()
        held_row.setSpacing(6)
        held_row.addWidget(self.held_label)
        held_row.addWidget(self.view_button)
        held_row.addWidget(self.empty_button)
        held_row.addWidget(self.empty_hint)
        held_row.addStretch(1)
        column.addWidget(self.name_label)
        column.addWidget(self.path_label)
        column.addWidget(self.problem_label)
        column.addLayout(held_row)
        self.layout_.addLayout(column, 1)
        word, role = status
        self.status_label = role_label(word, role)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        side = QVBoxLayout()
        side.setSpacing(2)
        side.addStretch(1)
        side.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignRight)
        side.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignRight)
        side.addStretch(1)
        self.layout_.addLayout(side)
        self.layout_.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignVCenter)
        for w in (self.view_button, self.empty_button, self.empty_hint, self.retry_button):
            w.setVisible(False)

    @staticmethod
    def _link(text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("link")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def show_problem(self, text: str, role: str = "dim") -> None:
        self.problem_label.setText(text)
        set_role(self.problem_label, role)
        self.problem_label.setVisible(bool(text))


class PairRow(Row):
    def __init__(self, pair: PairInfo, line: str, enabled: bool, parent: QWidget | None = None):
        super().__init__(parent)
        self.pair = pair
        self.layout_.addWidget(IconWidget(icon("arrows-left-right", theme.TEXT_DIM), theme.ICON_PX))
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title_label = QLabel(pair.title)
        self.line_label = ElidedLabel(line)
        self.line_label.setProperty("role", "dim")
        texts.addWidget(self.title_label)
        texts.addWidget(self.line_label)
        self.layout_.addLayout(texts, 1)
        self.sync_button = QPushButton("Sync now")
        if pair.first_done and enabled:
            self.sync_button.setObjectName("primary")
        self.sync_button.setEnabled(enabled)
        self.sync_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sync_button.setToolTip(pair.blocker if pair.blocker and pair.blocker != "busy" else "")
        self.layout_.addWidget(self.sync_button)
        self.setMinimumHeight(theme.SYNC_ROW_H)


# ---------------------------------------------------------------------------------------------
class SyncPage(QWidget):
    # The windows of the Storage view belong to other code: the page only says a button or link was pressed.
    setupRequested = Signal()
    joinRequested = Signal()
    questionsRequested = Signal()
    heldRequested = Signal(str)  # "storage" (this computer's own holding folder opens here)
    emptyRequested = Signal(str)
    settingsRequested = Signal()
    loginRequested = Signal()

    def __init__(self, state: AppState, sync: SyncManager, sizes: FolderSizes | None = None,
                 parent: QWidget | None = None, storage=None):
        super().__init__(parent)
        self._state = state
        self._sync = sync
        self._storage = storage
        self._view = sfmt.VIEW_COMPUTERS
        self._view_chosen = False  # the owner pressed the switch: the default no longer applies
        self.storage_page: StoragePage | None = None
        self._sizes = sizes
        self._looked = False
        self._dialog: QDialog | None = None
        self._open_line: tuple[str, str] | None = None
        self._pick: Callable[[QWidget | None, str, str], str] = pick_folder
        self._notice = ""
        self.location_rows: list[LocationRow] = []
        self.pair_rows: list[PairRow] = []
        self.setObjectName("syncPage")
        transparent(self)
        self.setStyleSheet(_style_sheet())

        column = transparent(QWidget())
        column.setMaximumWidth(theme.SYNC_MAX_W)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body = QVBoxLayout(column)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.CARD_GAP)
        self.main = self._build_main()
        self.preview_box = self._build_preview()
        self.progress_box = self._build_progress()
        body.addWidget(self.main)
        body.addWidget(self.preview_box)
        body.addWidget(self.progress_box)
        if storage is not None:
            self.storage_page = self._build_storage(storage)
            body.addWidget(self.storage_page)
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

        sync.changed.connect(self._on_manager_change)
        sync.heldChanged.connect(self._on_manager_change)
        sync.busyChanged.connect(self._on_manager_change)
        sync.stateChanged.connect(self._on_state)
        sync.previewChanged.connect(self._on_preview_changed)
        sync.progressChanged.connect(self._on_progress)
        sync.phaseChanged.connect(self._on_phase)
        sync.syncFinished.connect(self._on_finished)
        sync.firstChoiceNeeded.connect(self._ask_first_choice)
        if sizes is not None:
            sizes.changed.connect(self._on_manager_change)

    # ---- construction -----------------------------------------------------------------------
    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        box = QVBoxLayout(card)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        return card, box

    @staticmethod
    def _hairline() -> QFrame:
        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        return line

    @staticmethod
    def _clear(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                SyncPage._clear(item.layout())

    def _build_main(self) -> QWidget:
        main = transparent(QWidget())
        box = QVBoxLayout(main)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(theme.CARD_GAP)
        title = QLabel("Sync")
        title.setObjectName("pageTitle")
        title.setMinimumHeight(theme.CONTROL_H)
        self.settings_button = QPushButton("Settings")
        self.settings_button.setObjectName("flat")
        self.settings_button.setIcon(icon("gear", theme.TEXT_DIM))
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.show_settings_dialog)
        header = QHBoxLayout()
        header.setSpacing(16)
        header.addWidget(title)
        self.switch: ViewSwitch | None = None
        if self._storage is not None:
            self.switch = ViewSwitch()
            self.switch.set_view(self._view)
            self.switch.viewChanged.connect(self._on_switch)
            header.addWidget(self.switch)
        header.addStretch(1)
        header.addWidget(self.settings_button)
        box.addLayout(header)

        self.tool_card, tool_box = self._card()
        tool_box.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
        tool_row = QHBoxLayout()
        tool_row.setSpacing(12)
        tool_row.addWidget(IconWidget(icon("warning", theme.STATUS_WARN), theme.ICON_PX), 0,
                           Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.tool_label = role_label("", "warn")
        self.tool_label.setWordWrap(True)
        self.tool_hint = role_label("", "dim")
        self.tool_hint.setWordWrap(True)
        self.tool_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.tool_label)
        texts.addWidget(self.tool_hint)
        self.recheck_button = QPushButton("Check again")
        self.recheck_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recheck_button.clicked.connect(self._sync.recheck_tool)
        tool_row.addLayout(texts, 1)
        tool_row.addWidget(self.recheck_button, 0, Qt.AlignmentFlag.AlignTop)
        tool_box.addLayout(tool_row)
        self.tool_card.setVisible(False)
        box.addWidget(self.tool_card)

        self.result_box = transparent(QWidget())
        rbox = QVBoxLayout(self.result_box)
        rbox.setContentsMargins(2, 0, 2, 0)
        rbox.setSpacing(2)
        self.result_label = role_label("", "dim")
        self.result_label.setWordWrap(True)
        self.problems_label = role_label("", "warn")
        rbox.addWidget(self.result_label)
        rbox.addWidget(self.problems_label)
        self.result_box.setVisible(False)
        box.addWidget(self.result_box)

        box.addWidget(role_label("Locations", "section"))
        self.locations_card, self._locations_box = self._card()
        box.addWidget(self.locations_card)
        box.addSpacing(theme.SECTION_GAP - theme.CARD_GAP)
        box.addWidget(role_label("Sync", "section"))
        self.pairs_card, self._pairs_box = self._card()
        box.addWidget(self.pairs_card)
        self.versions_label = role_label("", "faint")
        self.versions_label.setWordWrap(bool(fmt.start_note()))  # Windows: a second line
        self.versions_label.setContentsMargins(2, 2, 2, 0)
        box.addWidget(self.versions_label)
        return main

    def _build_preview(self) -> QWidget:
        box_w = transparent(QWidget())
        box = QVBoxLayout(box_w)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(theme.CARD_GAP)
        self.preview_title = QLabel("")
        self.preview_title.setObjectName("pageTitle")
        self.preview_title.setMinimumHeight(theme.CONTROL_H)
        self.compared_label = role_label("compared just now · nothing has changed yet", "dim")
        header = QHBoxLayout()
        header.addWidget(self.preview_title)
        header.addStretch(1)
        header.addWidget(self.compared_label)
        box.addLayout(header)

        self.nothing_card, nbox = self._card()
        nbox.setContentsMargins(theme.CARD_PAD, 16, theme.CARD_PAD, 16)
        self.nothing_label = QLabel("Everything matches")
        self.nothing_note = role_label("", "dim")
        self.nothing_note.setWordWrap(True)
        nbox.addWidget(self.nothing_label)
        nbox.addWidget(self.nothing_note)
        box.addWidget(self.nothing_card)

        self.cards_row = transparent(QWidget())
        cards = QHBoxLayout(self.cards_row)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(theme.CARD_GAP)
        self.to_this = PlanCard(U.TO_A, "")
        self.to_other = PlanCard(U.TO_B, "")
        for card in (self.to_this, self.to_other):
            card.lineClicked.connect(self._toggle_line)
            cards.addWidget(card, 1)
        box.addWidget(self.cards_row)

        self.list_card, lbox = self._card()
        self.list_title = role_label("", "dim")
        self.list_title.setContentsMargins(theme.CARD_PAD, 12, theme.CARD_PAD, 10)
        self.file_list = FileList()
        lbox.addWidget(self.list_title)
        lbox.addWidget(self._hairline())
        lbox.addWidget(self.file_list)
        self.list_card.setVisible(False)
        box.addWidget(self.list_card)

        self.conflict_card, cbox = self._card()
        crow = QHBoxLayout()
        crow.setContentsMargins(theme.CARD_PAD, 10, theme.CARD_PAD - 4, 10)
        crow.setSpacing(12)
        crow.addWidget(IconWidget(icon("warning", theme.STATUS_WARN), theme.ICON_PX), 0, Qt.AlignmentFlag.AlignTop)
        ctexts = QVBoxLayout()
        ctexts.setSpacing(2)
        self.conflict_title = role_label("", "warn")
        self.conflict_note = role_label("", "dim")
        self.conflict_note.setWordWrap(True)
        ctexts.addWidget(self.conflict_title)
        ctexts.addWidget(self.conflict_note)
        self.choose_button = QPushButton("Choose…")
        self.choose_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.choose_button.clicked.connect(self.show_conflict_dialog)
        crow.addLayout(ctexts, 1)
        crow.addWidget(self.choose_button, 0, Qt.AlignmentFlag.AlignVCenter)
        cbox.addLayout(crow)
        self.conflict_card.setVisible(False)
        box.addWidget(self.conflict_card)

        self.footer_label = role_label("", "dim")
        self.footer_label.setWordWrap(True)
        self.cancel_preview_button = QPushButton("Cancel")
        self.cancel_preview_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_preview_button.clicked.connect(self._sync.discard_preview)
        self.go_button = QPushButton("Sync")
        self.go_button.setObjectName("primary")
        self.go_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.go_button.clicked.connect(self._sync.apply)
        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addWidget(self.footer_label, 1)
        footer.addWidget(self.cancel_preview_button)
        footer.addWidget(self.go_button)
        box.addSpacing(4)
        box.addLayout(footer)
        box_w.setVisible(False)
        return box_w

    def _build_progress(self) -> QWidget:
        box_w = transparent(QWidget())
        box = QVBoxLayout(box_w)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(theme.CARD_GAP)
        title = QLabel("Sync")
        title.setObjectName("pageTitle")
        title.setMinimumHeight(theme.CONTROL_H)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._sync.cancel)
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.cancel_button)
        box.addLayout(header)
        self.progress_card, pbox = self._card()
        pbox.setContentsMargins(theme.CARD_PAD, 14, theme.CARD_PAD, 14)
        pbox.setSpacing(10)
        self.progress_title = QLabel("")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(theme.PROGRESS_H)
        self.progress_detail = role_label("", "dim")
        self.progress_current = ElidedLabel("")
        self.progress_current.setProperty("role", "dim")
        self.progress_hint = role_label("Cancel is safe: what was copied stays, the rest comes up again next time.",
                                        "faint")
        pbox.addWidget(self.progress_title)
        pbox.addWidget(self.progress_bar)
        pbox.addWidget(self.progress_detail)
        pbox.addWidget(self.progress_current)
        pbox.addWidget(self.progress_hint)
        box.addWidget(self.progress_card)
        box_w.setVisible(False)
        return box_w

    def _build_storage(self, storage) -> StoragePage:
        page = StoragePage(storage)
        page.viewRequested.connect(self._on_switch)
        page.heldRequested.connect(self._on_held_requested)
        page.emptyRequested.connect(self._on_empty_requested)
        page.setupRequested.connect(self.setupRequested)
        page.joinRequested.connect(self.joinRequested)
        page.questionsRequested.connect(self.questionsRequested)
        page.settingsRequested.connect(self.settingsRequested)
        page.loginRequested.connect(self.loginRequested)
        for signal, which in ((page.setupRequested, "setup"), (page.joinRequested, "join"),
                              (page.questionsRequested, "questions"), (page.settingsRequested, "settings"),
                              (page.loginRequested, "login"), (page.keepRequested, "keep")):
            signal.connect(lambda which=which: self.show_storage_dialog(which))  # looked up when pressed
        storage.freedFinished.connect(self._on_freed)
        storage.joinReady.connect(lambda _summary: self.show_storage_dialog("join") if self.isVisible() else None)
        page.setVisible(False)
        storage.changed.connect(self._on_storage_change)
        return page

    # ---- the switch: Computers and drive | Storage ---------------------------------------------------
    def view(self) -> str:
        return self._view

    def set_view(self, view: str) -> None:
        """Show "computers" (today's page) or "storage". Without a storage manager there is only the first."""
        self._take_view(view)
        if self._looked:
            self.refresh()
        else:
            self._refresh_mode()

    def _take_view(self, view: str) -> None:
        if self.storage_page is None:
            view = sfmt.VIEW_COMPUTERS
        self._view = view
        for switch in (self.switch, self.storage_page.switch if self.storage_page is not None else None):
            if switch is not None:
                switch.set_view(view)

    def _on_switch(self, view: str) -> None:
        self._view_chosen = True
        self.set_view(view)

    def _on_storage_change(self) -> None:
        """Until the owner picks a side, the page shows the Storage view once storage sync is on."""
        if self._view_chosen or self._storage is None:
            return
        want = sfmt.VIEW_STORAGE if self._storage.config.enabled else sfmt.VIEW_COMPUTERS
        if want != self._view:
            self.set_view(want)

    def _on_held_requested(self, key: str) -> None:
        if key == "local":
            self.show_held_dialog(LOCAL, "this computer")
        else:
            self.heldRequested.emit(key)
            self.show_storage_dialog("held")

    def _on_empty_requested(self, key: str) -> None:
        if key == "local":
            self.show_empty_dialog(LOCAL, "this computer")
        else:
            self.emptyRequested.emit(key)
            self.show_storage_dialog("empty")

    # ---- the windows of storage sync ----------------------------------------------------------------
    def make_storage_dialog(self, which: str) -> QDialog | None:
        """The window behind a button of the Storage view. None: there is nothing to show."""
        from . import storage_dialogs as sd
        from . import storage_setup as ss

        storage = self._storage
        if which == "setup":
            return ss.SetupDialog(storage, self)
        if which == "login":
            return ss.LoginDialog(storage, self)
        if which == "join":
            dialog = ss.JoinDialog(storage, self)
            dialog.keepRequested.connect(lambda: setattr(self, "_storage_next", "keep"))
            return dialog
        if which == "keep":
            return sd.KeepDialog(storage, self)
        if which == "questions":
            return sd.QuestionsDialog(storage, self) if storage.questions() else None
        if which == "held":
            return sd.StorageHeldDialog(storage, self)
        if which == "check":
            return sd.CheckDialog(storage, self)
        if which == "turn-off":
            return sd.TurnOffDialog(self)
        if which == "empty":
            info = storage.storage()
            held_now = info.held if info is not None else None
            if held_now is None or not held_now.files:
                return None
            dialog = sd.EmptyStorageHeldDialog(held_now.files, sfmt.size_text(held_now.size), storage.config.hold_days, self)
            dialog.batches = held_now.batches  # freeze the names behind these totals before opening the dialog
            return dialog
        if which == "settings":
            dialog = sd.StorageSettingsDialog(storage, self)
            for signal, then in ((dialog.loginRequested, "login"), (dialog.checkRequested, "check"),
                                 (dialog.turnOffRequested, "turn-off")):
                signal.connect(lambda then=then, dialog=dialog: (setattr(self, "_storage_next", then), dialog.apply_and_close()))
            return dialog
        return None

    def _on_freed(self, result) -> None:
        """Folders left this computer; the files that could not go yet are said once."""
        kept = getattr(result, "kept", ())
        if not kept or not self.isVisible():
            return
        from . import storage_dialogs as sd

        dialog = sd.KeptNoteDialog(len(kept), self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def show_storage_dialog(self, which: str) -> None:
        """Open one window of storage sync and act on how it was closed. One window at a time."""
        if self._storage is None or self._dialog is not None:
            return
        dialog = self.make_storage_dialog(which)
        if dialog is None:
            return
        self._storage_next = ""
        self._dialog = dialog
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._dialog = None
            dialog.deleteLater()
        if accepted and which == "empty":
            self._storage.empty_held(list(dialog.batches))
        elif accepted and which == "turn-off":
            self._storage.turn_off()
        then, self._storage_next = self._storage_next, ""
        if then:  # a link in the settings: its window opens once the settings are closed
            self.show_storage_dialog(then)

    # ---- public --------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Bring every part up to date with the manager (the first call is what makes the page look at it)."""
        first = not self._looked
        self._looked = True
        if first and self._storage is not None and not self._view_chosen and self._storage.config.enabled:
            self._take_view(sfmt.VIEW_STORAGE)  # on: the Storage view is where it opens
        self._refresh_mode()
        self._refresh_tool()
        self._refresh_locations()
        self._refresh_pairs()
        if first:
            self._sync.look_at_remote_once()
            self._sync.refresh_held()

    # ---- manager signals -------------------------------------------------------------------------
    def _on_manager_change(self, *_args) -> None:
        if self._looked:
            self.refresh()

    def _on_state(self, _state: str) -> None:
        if self._looked:
            self.refresh()

    def _on_preview_changed(self) -> None:
        if self._looked:
            self._refresh_preview()
            self._refresh_mode()

    def _on_progress(self, _progress) -> None:
        if self._looked:
            self._refresh_progress()

    def _on_phase(self, _text: str) -> None:
        if self._looked:
            self._refresh_progress()

    def _on_finished(self, outcome: SyncOutcome) -> None:
        self._show_result(outcome)
        if self._looked:
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    # ---- which part is showing --------------------------------------------------------------------
    def _refresh_mode(self) -> None:
        state = self._sync.state
        computers = self._view == sfmt.VIEW_COMPUTERS
        preview = state == PREVIEW
        running = state in (RUNNING, CANCELLING, CHECKING) or (state == CANCELLING)
        self.main.setVisible(computers and not preview and not running)
        self.preview_box.setVisible(computers and preview)
        self.progress_box.setVisible(computers and running)
        if self.storage_page is not None:
            self.storage_page.setVisible(not computers)
            if not computers:
                self.storage_page.refresh()
        if preview:
            self._refresh_preview()
        if running:
            self._refresh_progress()

    # ---- tool problem -------------------------------------------------------------------------------
    def _refresh_tool(self) -> None:
        sync = self._sync
        state = sync.tool_state
        self.tool_card.setVisible(state != "ok")
        if state != "ok":
            self.tool_label.setText(fmt.tool_headline(state, sync.unison_problem()))
            self.tool_hint.setText(fmt.tool_hint(state))

    # ---- locations -------------------------------------------------------------------------------------
    def _size_of(self, loc: Location) -> int | None:
        if self._sizes is None or loc.path is None:
            return None
        return self._sizes.size(loc.path)

    def _refresh_locations(self) -> None:
        sync = self._sync
        self._clear(self._locations_box)
        self.location_rows = []
        other = sync.other_name(PAIR_REMOTE)
        for i, loc in enumerate(sync.locations()):
            if i:
                self._locations_box.addWidget(self._hairline())
            row = self._location_row(loc, other)
            self._locations_box.addWidget(row)
            self.location_rows.append(row)
        status = sync.remote_status
        self.versions_label.setText("\n".join(t for t in (fmt.versions_line(sync.unison_version, status, other),
                                                          fmt.start_note()) if t))
        self.versions_label.setVisible(bool(self.versions_label.text()))

    def _location_row(self, loc: Location, other: str) -> LocationRow:
        sync = self._sync
        name = f"{loc.name}" + (f' <span style="color:{theme.TEXT_DIM}">· {loc.detail}</span>' if loc.detail else "")
        stats = sync.held_stats(loc.key)
        held_text = ""
        path_line = fmt.location_path_line(loc, self._size_of(loc))
        problem = ""
        problem_role = "dim"
        if loc.status == UNSET:
            path_line, problem = "", loc.message
        elif loc.status == ABSENT:
            path_line, problem = "", fmt.drive_absent_line(loc)
        elif loc.status in (AWAY, PROBLEM):
            path_line, problem, problem_role = "", loc.message, "warn" if loc.status == PROBLEM else "dim"
        elif loc.message and loc.message != "Looking…":
            path_line, problem = "", loc.message
        elif loc.status == CONNECTED:
            held_text = fmt.held_line(sync.hold_days, stats)
        row = LocationRow(loc, name, path_line, held_text, fmt.status_word(loc))
        row.show_problem(problem, problem_role)
        if loc.status == CONNECTED and not problem and stats is not None and stats.files:
            row.view_button.setVisible(True)
            row.view_button.clicked.connect(lambda _=False, k=loc.key, n=loc.name: self.show_held_dialog(k, n))
            if loc.holder:
                row.empty_button.setVisible(True)
                row.empty_button.clicked.connect(lambda _=False, k=loc.key, n=loc.name: self.show_empty_dialog(k, n))
            else:
                row.empty_hint.setText(fmt.holder_hint(loc, other))
                row.empty_hint.setVisible(True)
        if loc.status in (AWAY, PROBLEM) or (loc.key == REMOTE and loc.status == CONNECTED and problem):
            row.retry_button.setVisible(True)
            row.retry_button.clicked.connect(self._sync.check_remote)
        if loc.key == REMOTE and loc.status == UNSET:
            row.action_button.setText("Set up…")
            row.action_button.setVisible(True)
            row.action_button.clicked.connect(self.show_remote_dialog)
        elif loc.key == LOCAL and loc.status in (UNSET, PROBLEM):
            row.action_button.setText("Choose…")
            row.action_button.setVisible(True)
            row.action_button.clicked.connect(self.choose_library)
            row.status_label.setVisible(False)
        elif loc.key == DRIVE and loc.status == UNSET:
            row.action_button.setText("Choose…")
            row.action_button.setVisible(True)
            row.action_button.clicked.connect(self.choose_drive)
        return row

    # ---- pairs ------------------------------------------------------------------------------------------
    def _refresh_pairs(self) -> None:
        sync = self._sync
        self._clear(self._pairs_box)
        self.pair_rows = []
        for i, pair in enumerate(sync.pairs()):
            if i:
                self._pairs_box.addWidget(self._hairline())
            row = PairRow(pair, fmt.pair_line(pair), sync.can_start(pair.key))
            row.sync_button.clicked.connect(lambda _=False, k=pair.key: self.sync_now(k))
            self._pairs_box.addWidget(row)
            self.pair_rows.append(row)

    def sync_now(self, key: str) -> None:
        """The pair's button: a first sync asks which side is right (the manager says so), then compares."""
        self._result_hide()
        self._sync.start_preview(key)

    def _ask_first_choice(self, key: str) -> None:
        if self._dialog is not None:
            return
        force = self._exec_first_dialog(key)
        if force:
            self._sync.start_preview(key, force)

    def _exec_first_dialog(self, key: str) -> str | None:
        dialog = self.make_first_dialog(key)
        self._dialog = dialog
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            return dialog.force if accepted else None
        finally:
            self._dialog = None
            dialog.deleteLater()

    # ---- result line --------------------------------------------------------------------------------------
    def _show_result(self, outcome: SyncOutcome) -> None:
        message, problems, tip = fmt.result_lines(outcome)
        self.result_label.setText(message)
        set_role(self.result_label, "dim" if outcome.ok or outcome.cancelled else "warn")
        self.problems_label.setText(problems)
        self.problems_label.setToolTip(tip)
        self.problems_label.setVisible(bool(problems))
        self.result_box.setVisible(True)

    def _result_hide(self) -> None:
        self.result_box.setVisible(False)

    # ---- preview -------------------------------------------------------------------------------------------
    def _refresh_preview(self) -> None:
        data = self._sync.preview
        if data is None:
            return
        plan, other = data.plan, data.other
        forced = bool(plan.force)
        self.preview_title.setText(self._sync.pair_title(data.pair_key))
        nothing = data.nothing_to_do
        self.nothing_card.setVisible(nothing)
        self.cards_row.setVisible(not nothing)
        if nothing:
            self.nothing_note.setText(fmt.nothing_to_do_text(forced))
            self.nothing_note.setVisible(True)
            self.list_card.setVisible(False)
            self.conflict_card.setVisible(False)
            self.cancel_preview_button.setVisible(False)
            self.go_button.setText("Done")
            self.footer_label.setText("")
            return
        self.cancel_preview_button.setVisible(True)
        self.go_button.setText("Sync")
        for card, direction in ((self.to_this, U.TO_A), (self.to_other, U.TO_B)):
            self._fill_card(card, direction, plan, other, forced)
        self._show_open_line()
        total = len(data.conflicts)
        self.conflict_card.setVisible(bool(total))
        if total:
            self.conflict_title.setText(fmt.conflicts_headline(total))
            self.conflict_note.setText(fmt.conflicts_note(data.unresolved, total))
        remote_pair = data.pair_key == PAIR_REMOTE
        self.footer_label.setText(fmt.footer_text(plan, remote_pair, data.rate))

    def _fill_card(self, card: PlanCard, direction: str, plan: U.Plan, other: str, forced: bool) -> None:
        # rebuild the lines: the counts changed
        while len(card.lines):
            _kind, line = card.lines.popitem()
            card._box.removeWidget(line)
            line.deleteLater()
        card.title_label.setText(f"<b>{fmt.direction_title(direction, other)}</b>")
        for kind in fmt.KINDS:
            files = fmt.line_files(plan, direction, kind)
            note = fmt.kind_note(plan.of(direction, kind), kind)
            card.add_line(kind, fmt.kind_label(direction, kind, other, forced), note, len(files),
                          sum(size for _p, size in files))

    def _toggle_line(self, direction: str, kind: str) -> None:
        self._open_line = None if self._open_line == (direction, kind) else (direction, kind)
        self._show_open_line()

    def _show_open_line(self) -> None:
        data = self._sync.preview
        line = self._open_line
        for card in (self.to_this, self.to_other):
            card.set_open(line[1] if line and line[0] == card.direction else None)
        if data is None or line is None:
            self.list_card.setVisible(False)
            return
        files = fmt.line_files(data.plan, *line)
        if not files:
            self._open_line = None
            self.list_card.setVisible(False)
            return
        self.list_title.setText(fmt.list_title(line[0], line[1], data.other, len(files), bool(data.plan.force)))
        self.file_list.set_files(files)
        self.list_card.setVisible(True)

    # ---- progress -----------------------------------------------------------------------------------------
    def _refresh_progress(self) -> None:
        sync = self._sync
        state = sync.state
        pair_title = sync.pair_title(sync.pair_key) if sync.pair_key else ""
        comparing = state == CHECKING or (state == CANCELLING and sync.progress is None)
        progress = sync.progress
        if comparing:
            self.progress_title.setText(f"Comparing {pair_title}")
            self.progress_bar.setRange(0, 0)
            self.progress_detail.setText(fmt.phase_text(sync.phase_text))
            self.progress_current.setText("")
            self.progress_hint.setVisible(False)
        else:
            self.progress_title.setText(fmt.progress_title(pair_title))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(fmt.progress_percent(progress))
            self.progress_detail.setText(fmt.progress_detail(progress))
            self.progress_current.setText(fmt.progress_current(progress))
            self.progress_hint.setVisible(True)
        self.progress_current.setVisible(bool(self.progress_current.text()))
        cancelling = state == CANCELLING
        self.cancel_button.setEnabled(not cancelling)
        self.cancel_button.setText("Cancelling…" if cancelling else "Cancel")

    # ---- folders ---------------------------------------------------------------------------------------------
    def choose_library(self) -> None:
        start = self._sync.library_path()
        chosen = self._pick(self.window(), "Library folder on this computer", str(start or Path.home()))
        if chosen:
            self._sync.set_library(chosen)

    def choose_drive(self) -> None:
        start = self._sync.drive_path()
        chosen = self._pick(self.window(), "Library folder on the drive", str(start or Path.home()))
        if not chosen:
            return
        try:
            self._sync.set_drive(chosen)
        except ValueError:
            self._show_result(SyncOutcome("preview", PAIR_DRIVE, False, False,
                                          "That folder is not on an external drive."))

    # ---- dialogs ------------------------------------------------------------------------------------------------
    def make_first_dialog(self, key: str) -> FirstSyncDialog:
        sizes = {LOCAL: self._size_of(self._sync.locations()[0]), "other": None}
        if key == PAIR_DRIVE:
            sizes["other"] = self._size_of(self._sync.locations()[2])
        return FirstSyncDialog(self._sync, key, sizes, self.window())

    def make_conflict_dialog(self) -> ConflictDialog:
        return ConflictDialog(self._sync, self.window())

    def make_settings_dialog(self) -> SyncSettingsDialog:
        return SyncSettingsDialog(self._sync, self.window())

    def make_remote_dialog(self) -> RemoteDialog:
        return RemoteDialog(self._sync, self.window())

    def make_held_dialog(self, key: str, name: str) -> HeldDialog:
        return HeldDialog(self._sync, key, name, self.window())

    def show_conflict_dialog(self) -> None:
        self._exec_dialog(self.make_conflict_dialog)

    def show_settings_dialog(self) -> None:
        def run() -> None:
            dialog = self.make_settings_dialog()
            self._dialog = dialog
            try:
                dialog.exec()
                wants = dialog.wants_remote
            finally:
                self._dialog = None
                dialog.deleteLater()
            if wants:
                self.show_remote_dialog()

        if self._dialog is None:
            run()

    def show_remote_dialog(self) -> None:
        self._exec_dialog(self.make_remote_dialog)

    def show_held_dialog(self, key: str, name: str) -> None:
        self._exec_dialog(lambda: self.make_held_dialog(key, name))

    def make_empty_dialog(self, key: str, name: str) -> EmptyHeldDialog:
        stats = self._sync.held_stats(key)
        return EmptyHeldDialog(self._sync, name, stats.files if stats else 0, stats.size if stats else 0, self.window())

    def show_empty_dialog(self, key: str, name: str) -> None:
        """"Empty now" on a location row: ask first; nothing is removed unless the red button is pressed."""
        if self._dialog is not None or not self._sync.can_modify_held(key):
            return
        dialog = self._dialog = self.make_empty_dialog(key, name)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self._dialog = None
            dialog.deleteLater()
        if accepted:
            self._sync.empty_held(key)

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
        """Close an open dialog (the application is quitting)."""
        if self._dialog is not None:
            self._dialog.reject()
