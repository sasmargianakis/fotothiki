"""Left panel: favorites list and a lazily loaded tree of the mapped folders."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QPainter,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..core import cloud, folders, library
from ..core.foldersizes import format_size
from ..backup import BackupManager
from ..foldersizes import FolderSizes
from ..core.backup_config import EXCLUDED, EXCLUDED_INHERITED, INCLUDED, INHERITED, NONE
from ..state import AppState
from .drop_rows import DropMixin as _DropMixin
from .drop_rows import paint_drop_row as _paint_drop_row
from .icons import icon
from .people_list import PeopleList
from .photo_grid import photos_from_mime
from .tag_list import TagList
from .widgets import REVEAL_TEXT, EmptyState, SegmentedControl, transparent

_PATH_ROLE = Qt.ItemDataRole.UserRole
_LOADED_ROLE = Qt.ItemDataRole.UserRole + 1
_LEFT_PAD = 14
_CHEVRON_W = 18
_ICON_PX = 18
_STAR_PX = 14


def menu_action(status: str, entry: str) -> str | None:
    """What clicking a backup menu entry does: ``"include"``, ``"exclude"``, ``"clear"`` or None.

    ``entry`` is ``"include"`` or ``"exclude"``; ``status`` is how the folder is marked now.
    """
    if entry == "include":
        if status == INCLUDED:
            return "clear"
        if status == INHERITED:
            return "exclude"
        return "include"
    if entry == "exclude":
        if status == NONE:
            return None  # nothing to exclude from: the entry is disabled
        if status == EXCLUDED:
            return "clear"
        if status == EXCLUDED_INHERITED:
            return "include"
        return "exclude"
    raise ValueError(f"unknown menu entry {entry!r}")


def _depth(index: QModelIndex) -> int:
    depth = 0
    while index.parent().isValid():
        index = index.parent()
        depth += 1
    return depth


def _chevron_rect(row: QRect, depth: int) -> QRect:
    return QRect(row.left() + _LEFT_PAD + depth * theme.TREE_INDENT, row.top(), _CHEVRON_W, row.height())


class _FolderDelegate(QStyledItemDelegate):
    """Paints the whole row: selection bar, chevron, folder icon, name, backup mark, favorite star."""

    def __init__(self, state: AppState, backup: BackupManager, sizes: FolderSizes | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._backup = backup
        self._sizes = sizes
        self._drive = icon("hard-drive")
        self._drive_faint = icon("hard-drive", theme.TEXT_FAINT)
        self._folder_faint = icon("folder-simple", theme.TEXT_FAINT)
        self._badges = {
            INCLUDED: icon("check-circle", theme.STATUS_OK),
            EXCLUDED: icon("minus-circle", theme.STATUS_WARN),
            INHERITED: icon("check-circle", theme.TEXT_FAINT),
            EXCLUDED_INHERITED: icon("minus-circle", theme.TEXT_FAINT),
        }
        self._chevron_closed = icon("caret-right")
        self._chevron_open = icon("caret-down")
        self._folder = icon("folder-simple")
        self._star = icon("star-fill", theme.TEXT)

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), theme.ROW_H)

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = option.rect
        cut = self._state.cut_folder is not None and index.data(_PATH_ROLE) == self._state.cut_folder
        drop = getattr(self.parent(), "drop_path", None)
        if drop is not None and index.data(_PATH_ROLE) == drop:
            _paint_drop_row(painter, row)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED if selected else theme.BG_HOVER))
            painter.drawRoundedRect(row.adjusted(6, 1, -6, -1), theme.RADIUS, theme.RADIUS)

        if cut:
            painter.setOpacity(theme.CUT_OPACITY)  # the folder waiting to be pasted somewhere else
        depth = _depth(index)
        path: Path = index.data(_PATH_ROLE)
        away = depth == 0 and not self._state.root_available(path)
        chevron = _chevron_rect(row, depth)
        if not away and index.model().hasChildren(index):
            opened = bool(option.state & QStyle.StateFlag.State_Open)
            (self._chevron_open if opened else self._chevron_closed).paint(
                painter, QRect(chevron.left(), chevron.top() + (chevron.height() - 14) // 2, 14, 14)
            )
        icon_x = chevron.right() + 2
        if away:
            glyph = self._drive_faint
        elif depth == 0 and self._state.root_is_external(path):
            glyph = self._drive
        else:
            glyph = self._folder
        glyph.paint(painter, QRect(icon_x, row.top() + (row.height() - _ICON_PX) // 2, _ICON_PX, _ICON_PX))

        right = row.right() - 16  # the free edge of the row, moving left as things are drawn
        if away:
            base = painter.font()
            small = QFont(base)
            small.setPixelSize(theme.FONT_SMALL_PX)
            painter.setFont(small)
            label = "Not connected"
            width = painter.fontMetrics().horizontalAdvance(label)
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(QRect(right - width, row.top(), width, row.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, label)
            right -= width
            painter.setFont(base)
        else:
            if self._state.is_favorite(path):
                self._star.paint(painter, QRect(right - _STAR_PX, row.top() + (row.height() - _STAR_PX) // 2,
                                                _STAR_PX, _STAR_PX))
                right -= _STAR_PX + 6
            badge = self._badges.get(self._backup.status(path))
            if badge is not None:
                size = theme.BADGE_PX
                badge.paint(painter, QRect(right - size, row.top() + (row.height() - size) // 2, size, size))
                right -= size + 6
            total = self._sizes.size(path) if self._sizes is not None else None
            if total is not None:
                base = painter.font()
                small = QFont(base)
                small.setPixelSize(theme.FONT_SMALL_PX)
                label = format_size(total)
                width = QFontMetrics(small).horizontalAdvance(label)
                name_w = painter.fontMetrics().horizontalAdvance(index.data(Qt.ItemDataRole.DisplayRole) or "")
                name_end = icon_x + _ICON_PX + 8 + name_w + 4
                # The name comes first (the folders are named by date): when it would be cut short only
                # because of the size, the size is left out on that row.
                if name_end <= right - width - theme.FOLDER_SIZE_GAP or name_end > right:
                    painter.setFont(small)
                    painter.setPen(QColor(theme.TEXT_FAINT))
                    painter.drawText(QRect(right - width, row.top(), width, row.height()),
                                     Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, label)
                    right -= width + theme.FOLDER_SIZE_GAP
                    painter.setFont(base)
        text_x = icon_x + _ICON_PX + 8
        text_rect = QRect(text_x, row.top(), right - 4 - text_x, row.height())
        elide = Qt.TextElideMode.ElideMiddle if away else Qt.TextElideMode.ElideRight  # keep the drive and folder
        name = painter.fontMetrics().elidedText(index.data(Qt.ItemDataRole.DisplayRole), elide,
                                                max(0, text_rect.width()))
        painter.setPen(QColor(theme.TEXT_FAINT if away else theme.TEXT))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        painter.restore()


class _FolderTree(_DropMixin, QTreeView):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.setInterval(theme.DROP_EXPAND_MS)
        self._open_timer.timeout.connect(self._open_hovered)
        self._open_path: Path | None = None
        self._open_pos = None

    def _path_at(self, pos) -> Path | None:
        index = self.indexAt(pos)
        return index.data(_PATH_ROLE) if index.isValid() else None

    def _hovering(self, path: Path | None, pos) -> None:
        """Holding over a closed folder for a moment opens it, so the way down to a deep folder is open."""
        index = self.indexAt(pos) if pos is not None else QModelIndex()
        if (path is None or not index.isValid() or not self.model().hasChildren(index)
                or self.isExpanded(index)):
            self._open_timer.stop()
            self._open_path = None
        elif path != self._open_path:
            self._open_path = path
            self._open_pos = pos
            self._open_timer.start()

    def _open_hovered(self) -> None:
        path, self._open_path = self._open_path, None
        index = self.indexAt(self._open_pos) if self._open_pos is not None else QModelIndex()
        if path is not None and index.isValid() and index.data(_PATH_ROLE) == path and self.drop_path == path:
            self.setExpanded(index, True)

    def mousePressEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        if (index.isValid() and event.button() == Qt.MouseButton.LeftButton and self.model().hasChildren(index)
                and _chevron_rect(self.visualRect(index), _depth(index)).contains(event.position().toPoint())):
            self.setExpanded(index, not self.isExpanded(index))
            return
        super().mousePressEvent(event)


class _FavoritesList(_DropMixin, QListWidget):
    def _path_at(self, pos) -> Path | None:
        item = self.itemAt(pos)
        return item.data(_PATH_ROLE) if item is not None else None

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.drop_path is None:
            return
        for row in range(self.count()):
            item = self.item(row)
            if item.data(_PATH_ROLE) == self.drop_path:
                painter = QPainter(self.viewport())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                _paint_drop_row(painter, self.visualItemRect(item))
                painter.end()


class _WidthGrip(QWidget):
    """The strip on the panel's right edge: drag it to make the panel wider or narrower, double-click
    for the usual width."""

    def __init__(self, state: AppState, parent: QWidget):
        super().__init__(parent)
        self._state = state
        self._start: tuple[float, int] | None = None  # where the drag began on the screen, the width then
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setToolTip("Drag to make the list wider or narrower")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = (event.globalPosition().x(), self._state.folder_panel_width)

    def mouseMoveEvent(self, event) -> None:
        if self._start is not None:
            x, width = self._start
            self._state.set_folder_panel_width(round(width + event.globalPosition().x() - x))

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = None

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = None
            self._state.set_folder_panel_width(theme.FOLDER_PANEL_W)


class FolderPanel(QFrame):
    addFolderRequested = Signal()
    trashFolderRequested = Signal(object)  # "Move to Trash…" on a folder (not a mapped root): its Path
    pasteRequested = Signal(object)  # "Paste N photos here" / "Paste folder X here" on a folder: its Path
    newFolderRequested = Signal(object)  # "New folder…" on a folder: the Path it goes into
    renameFolderRequested = Signal(object)  # "Rename…" on a folder (not a mapped root): its Path
    cutFolderRequested = Signal(object)  # "Cut folder" on a folder (not a mapped root): its Path
    applyPresetRequested = Signal(object)  # "Apply preset to folder…" on a folder: its Path
    photosDropped = Signal(list, object)  # photos dragged from the grid onto a folder: [Path], the folder

    _TREE, _BROWSE_EMPTY, _FAVORITES, _FAVORITES_EMPTY, _PEOPLE = range(5)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._grip.setGeometry(self.width() - theme.PANEL_GRIP_W, 0, theme.PANEL_GRIP_W, self.height())
        self._grip.raise_()

    def __init__(self, state: AppState, backup: BackupManager, sizes: FolderSizes | None = None,
                 parent: QWidget | None = None, people=None, tags=None):
        super().__init__(parent)
        self._state = state
        self._backup = backup
        self._people = people  # PeopleManager | None
        self._tags = tags  # TagManager | None
        self._syncing = False
        self.setObjectName("folderPanel")
        self.setFixedWidth(state.folder_panel_width)
        state.folderPanelWidthChanged.connect(self.setFixedWidth)
        self._grip = _WidthGrip(state, self)
        self.setStyleSheet(
            f"#folderPanel {{ background: {theme.BG_PANEL}; border-right: 1px solid {theme.LINE}; }}"
            f"QTreeView, QListWidget {{ background: {theme.BG_PANEL}; border: none; outline: none; }}"
            f"QListWidget::item {{ height: {theme.ROW_H}px; padding-left: 8px; border-radius: {theme.RADIUS}px; }}"
            f"QListWidget::item:hover {{ background: {theme.BG_HOVER}; }}"
            f"QListWidget::item:selected {{ background: {theme.BG_SELECTED}; color: {theme.TEXT}; }}"
        )

        self._tab_kinds = ["favorites", "browse"] + (["people"] if people is not None else []) \
            + (["tags"] if tags is not None else [])
        labels = [kind.capitalize() for kind in self._tab_kinds]
        self._tabs = SegmentedControl(labels, current=1)
        self._tabs.setAcceptDrops(True)  # hovering a tab while photos are dragged switches to it
        self._tabs.installEventFilter(self)
        self._model = QStandardItemModel(self)
        self._tree = _FolderTree()
        self._tree._init_drop(self._accepts_drop, self.photosDropped.emit)
        self._tree.setModel(self._model)
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(False)
        self._tree.setIndentation(0)
        self._tree.setUniformRowHeights(True)
        self._tree.setMouseTracking(True)
        self._tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tree.setItemDelegate(_FolderDelegate(state, backup, sizes, self._tree))
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._tree.expanded.connect(lambda index: self._ensure_loaded(self._model.itemFromIndex(index)))
        self._tree.customContextMenuRequested.connect(self._tree_menu)
        self._tree.selectionModel().currentChanged.connect(self._on_current_changed)

        self._favorites = _FavoritesList()
        self._favorites._init_drop(self._accepts_drop, self.photosDropped.emit)
        self._favorites.setIconSize(QSize(_ICON_PX, _ICON_PX))
        self._favorites.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._favorites.itemClicked.connect(lambda item: state.open_folder(item.data(_PATH_ROLE)))
        self._favorites.customContextMenuRequested.connect(self._favorites_menu)

        browse_empty = EmptyState("Add a folder to start", "Add folder")
        browse_empty.buttonClicked.connect(self.addFolderRequested)
        self._stack = transparent(QStackedWidget())
        self._stack.addWidget(self._tree)
        self._stack.addWidget(browse_empty)
        self._stack.addWidget(self._favorites)
        self._stack.addWidget(EmptyState("Star a folder to keep it here."))
        self.people_list = PeopleList(state, people) if people is not None else None
        if self.people_list is not None:
            self._stack.addWidget(self.people_list)
        self.tag_list = TagList(state, tags) if tags is not None else None
        self._tags_page = self._stack.count()
        if self.tag_list is not None:
            self._stack.addWidget(self.tag_list)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 9, 8)
        layout.setSpacing(8)
        layout.addWidget(self._tabs)
        layout.addWidget(self._stack, 1)

        self._tabs.currentChanged.connect(lambda _i: self._update_page())
        state.rootsChanged.connect(self._rebuild_tree)
        state.foldersChanged.connect(self._add_new_folders)
        backup.changed.connect(self._tree.viewport().update)
        if sizes is not None:
            sizes.changed.connect(self._tree.viewport().update)
        state.favoritesChanged.connect(self._on_favorites_changed)
        state.cutChanged.connect(self._tree.viewport().update)
        state.folderChanged.connect(self._select_folder)
        self._rebuild_tree()
        self._rebuild_favorites()

    # ---- dragging photos onto folders -----------------------------------
    def _accepts_drop(self, photos: list[Path], folder: Path) -> bool:
        """A folder takes dropped photos unless it is a drive that is away or already holds all of them."""
        if not photos or not self._state.folder_available(folder):
            return False
        return any(p.parent != folder for p in photos)

    def eventFilter(self, obj, event) -> bool:
        if obj is self._tabs and event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if photos_from_mime(event.mimeData()):
                event.acceptProposedAction()
                width = max(1, self._tabs.width())
                tab = int(event.position().x() * self._tabs.count() // width)
                if tab <= 1 or self._tab_kinds[tab] == "tags":  # a drag never switches to People
                    self._tabs.setCurrentIndex(tab)
                return True
        return super().eventFilter(obj, event)

    # ---- public --------------------------------------------------------
    def selected_folder(self) -> Path | None:
        index = self._tree.currentIndex()
        return index.data(_PATH_ROLE) if index.isValid() and self._tree.selectionModel().isSelected(index) else None

    def set_tab(self, index: int) -> None:
        self._tabs.setCurrentIndex(index)

    def tab_index(self, kind: str) -> int | None:
        """The position of the tab "favorites", "browse", "people" or "tags"; None when this panel has none."""
        return self._tab_kinds.index(kind) if kind in self._tab_kinds else None

    # ---- tree ----------------------------------------------------------
    def _new_item(self, path: Path, root: bool = False) -> QStandardItem:
        if root:
            item = QStandardItem(self._state.root_display(path))
        else:
            item = QStandardItem(self._label(path))
        item.setData(path, _PATH_ROLE)
        item.setEditable(False)
        if root and not self._state.root_available(path):
            # A drive that is away: no children and nothing to open. Its path is never looked at.
            item.setData(True, _LOADED_ROLE)
            item.setEnabled(False)
            return item
        item.setData(not library.has_subfolders(path), _LOADED_ROLE)
        if not item.data(_LOADED_ROLE):
            item.appendRow(QStandardItem())  # placeholder so the row shows a chevron
        return item

    @staticmethod
    def _label(path: Path) -> str:
        """A folder's name; with a cloud when none of its photos is on this computer (they show from previews)."""
        name = path.name or str(path)
        return f"{name}  \u2601" if cloud.only_here_as_previews(path) else name

    def _ensure_loaded(self, item: QStandardItem) -> None:
        if item.data(_LOADED_ROLE):
            return
        item.setData(True, _LOADED_ROLE)
        item.removeRows(0, item.rowCount())
        for sub in library.list_subfolders(item.data(_PATH_ROLE)):
            item.appendRow(self._new_item(sub))

    def _add_new_folders(self) -> None:
        """Rows for folders made since a level was loaded (an import makes day folders); nothing is collapsed."""
        def sync(item: QStandardItem) -> None:
            if not item.data(_LOADED_ROLE) or not item.isEnabled():
                return
            path: Path = item.data(_PATH_ROLE)
            have = {item.child(r).data(_PATH_ROLE): item.child(r) for r in range(item.rowCount())
                    if item.child(r).data(_PATH_ROLE) is not None}
            if item.rowCount() == 1 and item.child(0).data(_PATH_ROLE) is None:
                item.removeRows(0, 1)  # the placeholder of a level that had no folders
                have = {}
            present = library.list_subfolders(path)
            for r in reversed(range(item.rowCount())):  # folders that went away (moved to the Trash)
                if item.child(r).data(_PATH_ROLE) not in present:
                    item.removeRow(r)
            have = {p: i for p, i in have.items() if p in present}
            for sub in present:
                if sub not in have:
                    row = len([p for p in have if library.folder_sort_key(p.name) < library.folder_sort_key(sub.name)])
                    new_item = self._new_item(sub)
                    item.insertRow(row, [new_item])
                    have[sub] = new_item
            for r in range(item.rowCount()):
                child = item.child(r)
                label = self._label(child.data(_PATH_ROLE))
                if child.text() != label:
                    child.setText(label)  # its photos came here, or left
                sync(child)

        # Rows going away must not move the tree's current row to a neighbour (that would open it).
        self._syncing = True
        try:
            for row in range(self._model.rowCount()):
                sync(self._model.item(row))
        finally:
            self._syncing = False
        folder = self._state.folder
        if folder is not None and self.selected_folder() != folder:
            self._select_folder(folder)  # a renamed or moved open folder: its new row is selected and open

    def _rebuild_tree(self) -> None:
        self._model.clear()
        for root in self._state.roots:
            self._model.appendRow(self._new_item(root, root=True))
        self._select_folder(self._state.folder)
        self._update_page()

    def _find_child(self, parent: QStandardItem, path: Path) -> QStandardItem | None:
        for row in range(parent.rowCount()):
            child = parent.child(row)
            if child.data(_PATH_ROLE) == path:
                return child
        return None

    def _select_folder(self, folder: Path | None) -> None:
        self._syncing = True
        try:
            item = self._item_for(folder) if folder is not None else None
            if item is None:
                self._tree.clearSelection()
                self._tree.setCurrentIndex(QModelIndex())
            else:
                index = item.index()
                self._tree.setCurrentIndex(index)
                self._tree.scrollTo(index)
        finally:
            self._syncing = False

    def _item_for(self, folder: Path) -> QStandardItem | None:
        """The row for ``folder``, expanding and loading the rows above it; None if outside every root."""
        for row in range(self._model.rowCount()):
            top = self._model.item(row)
            root: Path = top.data(_PATH_ROLE)
            if folder != root and root not in folder.parents:
                continue
            item = top
            for part in folder.relative_to(root).parts:
                self._ensure_loaded(item)
                self._tree.expand(item.index())
                item = self._find_child(item, item.data(_PATH_ROLE) / part)
                if item is None:
                    return None
            self._ensure_loaded(item)
            self._tree.expand(item.index())
            return item
        return None

    def _on_current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if self._syncing or not current.isValid():
            return
        path: Path = current.data(_PATH_ROLE)
        if not current.parent().isValid() and not self._state.root_available(path):
            return
        self._state.open_folder(path)

    def _tree_menu(self, pos) -> None:
        index = self._tree.indexAt(pos)
        menu = self._build_tree_menu(index) if index.isValid() else self._build_blank_menu()
        if menu is not None:
            menu.exec(self._tree.viewport().mapToGlobal(pos))

    def _build_blank_menu(self) -> QMenu | None:
        """The menu for a right-click in the empty space below the folders: just Refresh."""
        if not self._state.roots:
            return None
        menu = QMenu(self)
        self._add_refresh_action(menu)
        return menu

    def _build_tree_menu(self, index: QModelIndex) -> QMenu:
        path: Path = index.data(_PATH_ROLE)
        is_root = not index.parent().isValid()
        menu = QMenu(self)
        if is_root and not self._state.root_available(path):
            menu.addAction("Remove folder from app", lambda: self._state.remove_root(path))
            self._add_refresh_action(menu)
            return menu
        self._add_paste_action(menu, path)
        self._add_backup_actions(menu, path)
        self._add_favorite_action(menu, path)
        menu.addSeparator()
        self._add_folder_actions(menu, path, is_root)
        preset = menu.addAction("Apply preset to folder…")
        preset.setObjectName("apply_preset")
        preset.triggered.connect(lambda _c=False: self.applyPresetRequested.emit(path))
        if is_root:
            self._add_duplicates_action(menu, path)
            menu.addAction("Remove folder from app", lambda: self._state.remove_root(path))
        self._add_show_action(menu, path)
        self._add_refresh_action(menu)
        if not is_root:
            menu.addSeparator()
            self._add_duplicates_action(menu, path)
            trash = menu.addAction("Move to Trash…")
            trash.setObjectName("trash")
            trash.triggered.connect(lambda _c=False: self.trashFolderRequested.emit(path))
        return menu

    def _add_duplicates_action(self, menu: QMenu, path: Path) -> None:
        action = menu.addAction("Find duplicates…")
        action.setObjectName("duplicates")
        action.triggered.connect(lambda _c=False: self._state.find_duplicates(path))

    def _add_folder_actions(self, menu: QMenu, path: Path, is_root: bool, new: bool = True) -> None:
        """"New folder…", and for a folder that is not a mapped one "Rename…" and "Cut folder"."""
        entries = [("new_folder", "New folder…", self.newFolderRequested)] if new else []
        if not is_root:
            entries += [("rename", "Rename…", self.renameFolderRequested),
                        ("cut_folder", "Cut folder", self.cutFolderRequested)]
        for name, text, signal in entries:
            action = menu.addAction(text)
            action.setObjectName(name)
            action.triggered.connect(lambda _c=False, sig=signal: sig.emit(path))

    def _add_backup_actions(self, menu: QMenu, path: Path) -> None:
        status = self._backup.status(path)
        for entry, label, checked in (
            ("include", "Include in backup", status in (INCLUDED, INHERITED)),
            ("exclude", "Exclude from backup", status in (EXCLUDED, EXCLUDED_INHERITED)),
        ):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(checked)
            decision = menu_action(status, entry)
            if decision is None:
                action.setEnabled(False)
            else:
                action.triggered.connect(lambda _c=False, d=decision: getattr(self._backup, d)(path))
        menu.addSeparator()

    # ---- favorites -----------------------------------------------------
    def _on_favorites_changed(self) -> None:
        self._tree.viewport().update()
        self._rebuild_favorites()

    def _rebuild_favorites(self) -> None:
        self._favorites.clear()
        for path in self._state.favorites:
            item = QListWidgetItem(icon("folder-simple"), path.name or str(path))
            item.setData(_PATH_ROLE, path)
            item.setToolTip(str(path))
            self._favorites.addItem(item)
        self._update_page()

    def _favorites_menu(self, pos) -> None:
        item = self._favorites.itemAt(pos)
        if item is None:
            return
        path: Path = item.data(_PATH_ROLE)
        menu = self._build_favorites_menu(path)
        menu.exec(self._favorites.viewport().mapToGlobal(pos))

    def _build_favorites_menu(self, path: Path) -> QMenu:
        menu = QMenu(self)
        self._add_paste_action(menu, path)
        menu.addAction("Remove from favorites", lambda: self._state.toggle_favorite(path))
        if path not in self._state.roots and self._state.folder_available(path):
            self._add_folder_actions(menu, path, False, new=False)
        return menu

    # ---- shared --------------------------------------------------------
    def _add_paste_action(self, menu: QMenu, path: Path) -> None:
        """"Paste N photos here" / "Paste folder X here" (then a separator), only while something is cut; greyed
        out where it cannot go (the folder the photos are in, the folder itself, a drive that is away)."""
        cut = self._state.cut_paths
        cut_folder = self._state.cut_folder
        if not cut and cut_folder is None:
            return
        menu.setToolTipsVisible(True)
        if cut_folder is not None:
            problem = folders.move_problem(cut_folder, path) or (
                "" if self._state.folder_available(path) else "That drive is not connected.")
            action = menu.addAction(f"Paste folder {cut_folder.name} here")
            action.setEnabled(not problem)
            action.setToolTip(problem)
        else:
            text = f"Paste {len(cut)} photo{'s' if len(cut) != 1 else ''} here"
            action = menu.addAction(text)
            action.setEnabled(any(p.parent != path for p in cut) and self._state.folder_available(path))
        action.setObjectName("paste")
        action.triggered.connect(lambda _c=False: self.pasteRequested.emit(path))
        menu.addSeparator()

    def _add_favorite_action(self, menu: QMenu, path: Path) -> None:
        label = "Remove from favorites" if self._state.is_favorite(path) else "Add to favorites"
        menu.addAction(label, lambda: self._state.toggle_favorite(path))

    def _add_refresh_action(self, menu: QMenu) -> None:
        """Refresh: read every folder level again, for changes made outside the app (the whole tree, not one row)."""
        action = menu.addAction("Refresh", self._state.refresh_folders)
        action.setObjectName("refresh")

    @staticmethod
    def _add_show_action(menu: QMenu, path: Path) -> None:
        menu.addAction(REVEAL_TEXT, lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))

    def _update_page(self) -> None:
        kind = self._tab_kinds[self._tabs.currentIndex()]
        if kind == "people":
            self._stack.setCurrentIndex(self._PEOPLE)
        elif kind == "tags":
            self._stack.setCurrentIndex(self._tags_page)
        elif kind == "favorites":
            self._stack.setCurrentIndex(self._FAVORITES if self._state.favorites else self._FAVORITES_EMPTY)
        else:
            self._stack.setCurrentIndex(self._TREE if self._state.roots else self._BROWSE_EMPTY)
