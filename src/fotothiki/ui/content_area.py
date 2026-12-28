"""Centre column: breadcrumb row, then either the grid page or the single-photo page."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..backup import BackupManager
from ..catalog import PhotoCatalog
from ..duplicates import DuplicateManager
from ..editing import EditSession
from ..galleries import GalleryManager
from ..foldersizes import FolderSizes
from ..state import AppState
from ..sync import SyncManager
from ..presets_batch import PresetsBatch
from ..straighten_batch import StraightenBatch
from .backup_page import BackupPage
from .breadcrumb import BreadcrumbBar
from .duplicates_page import DuplicatesPage
from .filmstrip import Filmstrip
from .full_view_bar import FullViewBar, FullViewHint
from .galleries_page import GalleriesPage
from .gallery_bar import GalleryBar
from .icons import icon
from .import_banner import ImportBanner
from .photo_grid import PhotoGrid
from .photo_view import PhotoView
from .sync_page import SyncPage
from .move_bar import MoveBar
from .preset_bar import PresetBar
from .straighten_bar import StraightenBar
from .widgets import EmptyState, IconWidget, SegmentedControl, transparent


def photo_count_text(count: int) -> str:
    return f"{count} photo" if count == 1 else f"{count} photos"


class _ElidedLabel(QLabel):
    """A label that shortens its text with "…" instead of being cut off when the header is crowded."""

    def minimumSizeHint(self) -> QSize:
        return QSize(40, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setFont(self.font())
        shown = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, shown)


class _ChipName(QLabel):
    """The "+ sunset" of a header chip: shortens itself with "…" when the header is crowded."""

    def minimumSizeHint(self) -> QSize:
        return QSize(theme.HEADER_CHIP_MIN_W - 2 * theme.TAG_CHIP_PAD - theme.TAG_CHIP_X_PX, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setFont(self.font())
        shown = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)


class TagChip(QFrame):
    """"+ sunset ×" next to the title while several tags are shown: the × takes that tag out again."""

    def __init__(self, name: str, on_remove, parent: QWidget | None = None):
        super().__init__(parent)
        self.name = name
        self.setObjectName("tagChip")
        self.setFixedHeight(theme.TAG_CHIP_H)
        self.setToolTip(name)
        self.setStyleSheet(
            f"#tagChip {{ background: {theme.BG_HOVER}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.TAG_CHIP_H // 2}px; }}")
        self.label = _ChipName(f"+ {name}")
        small = QFont(self.label.font())
        small.setPixelSize(theme.FONT_SMALL_PX + 1)
        self.label.setFont(small)
        self.label.setStyleSheet(f"color: {theme.TEXT}; background: transparent;")
        self.label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.remove_button = QToolButton()
        self.remove_button.setObjectName("tagChipRemove")
        self.remove_button.setIcon(icon("x", theme.TEXT_DIM))
        self.remove_button.setIconSize(QSize(theme.TAG_CHIP_X_PX - 4, theme.TAG_CHIP_X_PX - 4))
        self.remove_button.setFixedSize(theme.TAG_CHIP_X_PX, theme.TAG_CHIP_X_PX)
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_button.setToolTip(f"Show photos that do not need the tag “{name}”")
        self.remove_button.setStyleSheet(
            f"QToolButton {{ border: none; border-radius: {theme.TAG_CHIP_X_PX // 2}px; background: transparent; }}"
            f"QToolButton:hover {{ background: {theme.BG_SELECTED}; }}")
        self.remove_button.clicked.connect(lambda _c=False: on_remove(name))
        row = QHBoxLayout(self)
        row.setContentsMargins(theme.TAG_CHIP_PAD, 0, theme.TAG_CHIP_PAD - 3, 0)
        row.setSpacing(theme.TAG_CHIP_GAP - 2)
        row.addWidget(self.label, 1)
        row.addWidget(self.remove_button)

    def sizeHint(self) -> QSize:
        label = self.label.fontMetrics().horizontalAdvance(self.label.text()) + 2
        return QSize(2 * theme.TAG_CHIP_PAD - 3 + label + theme.TAG_CHIP_X_PX + theme.TAG_CHIP_GAP - 2 + 2,
                     theme.TAG_CHIP_H)

    def minimumSizeHint(self) -> QSize:
        return QSize(theme.HEADER_CHIP_MIN_W, theme.TAG_CHIP_H)


class ContentArea(QFrame):
    addFolderRequested = Signal()
    importRequested = Signal()

    def __init__(
        self,
        state: AppState,
        session: EditSession | None = None,
        backup: BackupManager | None = None,
        galleries: GalleryManager | None = None,
        duplicates: DuplicateManager | None = None,
        sync: SyncManager | None = None,
        sizes: FolderSizes | None = None,
        parent: QWidget | None = None,
        people=None,
        tags=None,
        storage=None,
    ):
        super().__init__(parent)
        self._state = state
        self._people = people  # PeopleManager | None
        self._tags = tags  # TagManager | None
        session = session or EditSession(self)
        self.catalog = PhotoCatalog(state, self, people, tags)
        self.setObjectName("content")
        self.setStyleSheet(f"#content {{ background: {theme.BG_CONTENT}; }}")

        self.breadcrumb = BreadcrumbBar(state)

        folder_icon = QFrame()
        folder_icon.setObjectName("folderIcon")
        folder_icon.setFixedSize(34, 34)
        folder_icon.setStyleSheet(
            f"#folderIcon {{ background: {theme.BG_SELECTED}; border-radius: {theme.RADIUS}px; }}"
        )
        icon_layout = QHBoxLayout(folder_icon)
        icon_layout.setContentsMargins(0, 0, 0, 0)
        self._title_icon = IconWidget(icon("folder-open", theme.TEXT), theme.ICON_PX)
        icon_layout.addWidget(self._title_icon, alignment=Qt.AlignmentFlag.AlignCenter)
        self._title = QLabel()
        self._title.setStyleSheet(f"font-size: {theme.FONT_TITLE_PX}px;")
        self._title.setMinimumWidth(60)  # a long name or folder gives way first when the header is crowded
        self._count = _ElidedLabel()
        self._count.setStyleSheet(f"color: {theme.TEXT_DIM}; font-weight: bold;")
        header = transparent(QWidget())
        header.setFixedHeight(56)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(18, 0, 22, 0)
        header_layout.setSpacing(10)
        header_layout.addWidget(folder_icon)
        header_layout.addWidget(self._title)
        # the further tags shown with the first one: "+ sunset ×"
        self._chip_box = transparent(QWidget())
        self._chip_row = QHBoxLayout(self._chip_box)
        self._chip_row.setContentsMargins(0, 0, 0, 0)
        self._chip_row.setSpacing(theme.TAG_CHIP_GAP)
        self._chips: list[TagChip] = []
        header_layout.addWidget(self._chip_box)
        self._chip_box.hide()  # shown while there are chips
        # a person's photos: where to look, which ones to show, and what to do with the selected ones
        self._scope = SegmentedControl(["In this folder", "Whole library"], current=1)
        self._scope.currentChanged.connect(lambda i: state.set_person_scope("folder" if i == 0 else "library"))
        self._check = SegmentedControl(["All", "To check"])
        self._check.setFixedWidth(2 * (self._switch_metrics().horizontalAdvance("To check") + 2 * theme.PERSON_SCOPE_PAD))
        self._check.currentChanged.connect(lambda i: state.set_person_check_only(i == 1))
        self._yes = QPushButton()
        self._yes.setObjectName("personYes")
        self._not = QPushButton()
        self._not.setObjectName("personNot")
        for button in (self._yes, self._not):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {theme.TEXT}; border: 1px solid {theme.LINE_STRONG};"
                f" border-radius: {theme.RADIUS}px; padding: 0 10px; min-height: {theme.SMALL_BTN_H}px; }}"
                f"QPushButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
                f"QPushButton:disabled {{ color: {theme.TEXT_FAINT}; border-color: {theme.LINE}; }}")
        self._yes.clicked.connect(self._confirm_selected)
        self._not.clicked.connect(self._reject_selected)
        header_layout.addWidget(self._scope)
        header_layout.addWidget(self._check)
        header_layout.addStretch(1)
        header_layout.addWidget(self._count)
        header_layout.addWidget(self._yes)
        header_layout.addWidget(self._not)
        self._header = header

        empty = EmptyState("Add a folder to start", "Add folder")
        empty.buttonClicked.connect(self.addFolderRequested)
        self.grid = PhotoGrid(state, self.catalog, session, people=people, tags=tags)
        self._no_photos = QLabel()
        self._no_photos.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._no_photos.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self._stack = transparent(QStackedWidget())
        self._stack.addWidget(empty)
        self._stack.addWidget(self.grid)
        self._stack.addWidget(self._no_photos)

        # Auto straighten: the grid's menu starts it, the bar floats over the bottom of the grid
        self.straighten = StraightenBatch(session, self)
        self.straighten_bar = StraightenBar(self.straighten, self._stack)
        # its result is about the photos of the folder it ran in: another folder closes it (a run goes on)
        state.folderChanged.connect(lambda _f: None if self.straighten.running else self.straighten_bar.hide())
        self.grid.autoStraightenRequested.connect(lambda: self.straighten.start(state.selection))
        self.straighten_bar.selectRequested.connect(self.grid.select_paths)
        self.straighten_bar.resized.connect(self._place_straighten_bar)
        # Apply preset: started from the Presets panel, the grid's menu or the folder menu; the bar floats there too
        self.presets_batch = PresetsBatch(session, self)
        self.preset_bar = PresetBar(self.presets_batch, self._stack)
        state.folderChanged.connect(lambda _f: None if self.presets_batch.running else self.preset_bar.hide())
        self.preset_bar.resized.connect(self._place_preset_bar)
        self._stack.installEventFilter(self)

        grid_page = transparent(QWidget())
        grid_layout = QVBoxLayout(grid_page)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(0)
        grid_layout.addWidget(header)
        grid_layout.addWidget(self._stack, 1)

        self.photo_view = PhotoView(state, session, self.catalog, self.grid.loader)
        self.filmstrip = Filmstrip(state, self.grid.model(), self.grid.loader)
        single_page = transparent(QWidget())
        single_layout = QVBoxLayout(single_page)
        single_layout.setContentsMargins(0, 0, 0, 0)
        single_layout.setSpacing(0)
        single_layout.addWidget(self.photo_view, 1)
        single_layout.addWidget(self.filmstrip)

        # in full view the bar and the hint float over the photo page
        self.full_view_bar = FullViewBar(state, self.catalog, single_page)
        self.full_view_hint = FullViewHint(state, single_page)
        single_page.installEventFilter(self)
        self._single_page = single_page

        self.backup_page = BackupPage(state, backup or BackupManager(state.drives, parent=self))

        self.galleries = galleries or GalleryManager(self)
        self.galleries_page = GalleriesPage(state, self.galleries)

        self.duplicates = duplicates or DuplicateManager(state, self)
        self.duplicates_page = DuplicatesPage(state, self.duplicates, session)

        self.sync = sync or SyncManager(state.drives, parent=self)
        self.sync_page = SyncPage(state, self.sync, sizes, storage=storage)

        self._pages = transparent(QStackedWidget())
        self._pages.addWidget(grid_page)
        self._pages.addWidget(single_page)
        self._pages.addWidget(self.backup_page)
        self._pages.addWidget(self.galleries_page)
        self._pages.addWidget(self.duplicates_page)
        self._pages.addWidget(self.sync_page)

        # the bar for an upload whose dialog was hidden floats over the bottom of whatever page is open
        self.gallery_bar = GalleryBar(self.galleries, self._pages)
        self.gallery_bar.resized.connect(self._place_gallery_bar)
        self._pages.installEventFilter(self)

        self.import_banner = ImportBanner(state)
        self.import_banner.importRequested.connect(self.importRequested)
        banner_row = transparent(QWidget())
        banner_layout = QVBoxLayout(banner_row)
        banner_layout.setContentsMargins(18, 10, 22, 0)
        banner_layout.addWidget(self.import_banner)
        self._banner_row = banner_row

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.breadcrumb)
        layout.addWidget(banner_row)
        layout.addWidget(self._pages, 1)

        state.viewModeChanged.connect(self._on_view_mode)
        state.fullViewChanged.connect(self._on_full_view)
        state.pageChanged.connect(lambda _p: self._show_page())
        self.catalog.changed.connect(self._refresh)
        state.selectionChanged.connect(self._update_count)
        state.personChanged.connect(self._sync_person_header)
        state.tagsShownChanged.connect(self._sync_person_header)
        state.cardsChanged.connect(self._update_banner)  # after the banner itself has looked at the news
        state.importChanged.connect(self._update_banner)
        self._update_banner()
        self._refresh()

    def eventFilter(self, obj, event) -> bool:
        if obj is self._stack and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._place_straighten_bar()
            self._place_preset_bar()
            self._place_move_bar()
            self._place_tag_bar()
        if obj is getattr(self, "_pages", None) and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._place_gallery_bar()
        if obj is getattr(self, "_single_page", None) and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._place_full_view_overlays()
        return super().eventFilter(obj, event)

    def _place_full_view_overlays(self) -> None:
        page = self._single_page
        bar, hint = self.full_view_bar, self.full_view_hint
        bar.adjustSize()
        bar.move((page.width() - bar.width()) // 2, page.height() - bar.height() - theme.FULL_VIEW_BAR_GAP)
        hint.adjustSize()
        hint.move((page.width() - hint.width()) // 2, theme.FULL_VIEW_HINT_TOP)

    def _on_full_view(self, on: bool) -> None:
        """Full view: the photo page alone; no breadcrumb row and no filmstrip."""
        self.breadcrumb.setVisible(self._state.page == "library" and not on)
        self.filmstrip.setVisible(not on)
        if on:
            self._place_full_view_overlays()

    def _place_straighten_bar(self) -> None:
        """Centred over the grid, a little above its bottom edge."""
        bar = self.straighten_bar
        bar.adjustSize()
        bar.move((self._stack.width() - bar.width()) // 2, self._stack.height() - bar.height() - theme.FLOAT_BAR_GAP)

    def _place_preset_bar(self) -> None:
        """Where the straighten bar is; the two never show together (one batch runs at a time), and the bars that
        float over the same place stay above them."""
        bar = self.preset_bar
        bar.adjustSize()
        bar.move((self._stack.width() - bar.width()) // 2, self._stack.height() - bar.height() - theme.FLOAT_BAR_GAP)

    def attach_move_bar(self, actions) -> None:
        """The bar for Cut / Paste and moves floats over the bottom of the grid, as the straighten bar does."""
        self.move_bar = MoveBar(actions, self._stack)
        self.move_bar.resized.connect(self._place_move_bar)
        self.preset_bar.resized.connect(self._place_move_bar)
        self.move_bar.showRequested.connect(self._state.open_folder)
        self._place_move_bar()

    def _place_move_bar(self) -> None:
        bar = getattr(self, "move_bar", None)
        if bar is None:
            return
        bar.adjustSize()
        above = sum(b.height() + 8 for b in (self.straighten_bar, self.preset_bar) if b.isVisible())  # never on top
        bar.move((self._stack.width() - bar.width()) // 2,
                 self._stack.height() - bar.height() - theme.FLOAT_BAR_GAP - above)

    def attach_tag_bar(self, actions) -> None:
        """The bar after tagging floats over the bottom of the grid, above the other bars when they show."""
        from .tag_bar import TagBar

        self.tag_bar = TagBar(actions, self._stack)
        self.tag_bar.resized.connect(self._place_tag_bar)
        self.straighten_bar.resized.connect(self._place_tag_bar)
        self.preset_bar.resized.connect(self._place_tag_bar)
        move_bar = getattr(self, "move_bar", None)
        if move_bar is not None:
            move_bar.resized.connect(self._place_tag_bar)
        self._place_tag_bar()

    def _place_tag_bar(self) -> None:
        bar = getattr(self, "tag_bar", None)
        if bar is None:
            return
        bar.adjustSize()
        above = 0  # never on top of the bars that float there too
        for other in (self.straighten_bar, self.preset_bar, getattr(self, "move_bar", None)):
            if other is not None and other.isVisible():
                above += other.height() + 8
        bar.move((self._stack.width() - bar.width()) // 2,
                 self._stack.height() - bar.height() - theme.FLOAT_BAR_GAP - above)

    def _place_gallery_bar(self) -> None:
        bar = self.gallery_bar
        bar.adjustSize()
        bar.move((self._pages.width() - bar.width()) // 2, self._pages.height() - bar.height() - theme.FLOAT_BAR_GAP)

    def count_text(self) -> str:
        return self._count.text()

    def _show_page(self) -> None:
        """The Backup, Shared galleries and Duplicates pages replace the breadcrumb row and the photo pages while open."""
        page = self._state.page
        self.breadcrumb.setVisible(page == "library" and not self._state.full_view)
        self._update_banner()
        if page == "backup":
            self._pages.setCurrentIndex(2)
        elif page == "galleries":
            self._pages.setCurrentIndex(3)
            self.galleries_page.refresh()
        elif page == "duplicates":
            self._pages.setCurrentIndex(4)
        elif page == "sync":
            self._pages.setCurrentIndex(5)
            self.sync_page.refresh()
        else:
            self._pages.setCurrentIndex(1 if self._state.view_mode == "single" else 0)

    def _update_banner(self) -> None:
        """The import banner sits above the grid; it is not shown over a single photo or the Backup page."""
        grid = self._state.page == "library" and self._state.view_mode == "grid"
        self._banner_row.setVisible(grid and self.import_banner.mode() != "")

    def _on_view_mode(self, mode: str) -> None:
        self._show_page()
        if mode == "single":
            self.photo_view.setFocus()

    def shutdown(self) -> None:
        """Cancel queued work and wait for running workers."""
        self.straighten.shutdown()
        self.presets_batch.shutdown()
        self.catalog.shutdown()
        self.photo_view.shutdown()
        self.grid.shutdown()
        self.duplicates_page.shutdown()
        self.sync_page.close_dialogs()

    def _refresh(self) -> None:
        folder = self._state.folder
        person = self.catalog.person
        tags = self.catalog.tags
        listing = self.catalog.listing
        self._header.setVisible(folder is not None or listing)
        self._title_icon.setIcon(icon("user" if person is not None else "tag" if tags else "folder-open",
                                      theme.TEXT))
        self._sync_person_header()
        if folder is None and not listing:
            self._title.setText("")
            self._stack.setCurrentIndex(0)
            self._update_count()
            return
        self._title.setText(person if person is not None else tags[0] if tags else (folder.name or str(folder)))
        if self.catalog.loading or self.catalog.photos:
            self._stack.setCurrentIndex(1)
        else:
            text = self._state.search.strip()
            if text:
                self._no_photos.setText(f"No photos match “{text}”")
            elif person is not None:
                self._no_photos.setText(f"No photos of {person} here")
            elif tags:
                self._no_photos.setText("No photos with this tag here")
            else:
                self._no_photos.setText("No photos in this folder")
            self._stack.setCurrentIndex(2)
        self._update_count()

    @staticmethod
    def _switch_metrics() -> QFontMetrics:
        """The font a SegmentedControl paints its selected (bold) segment in, to size one to its text."""
        font = QFont()
        font.setPixelSize(theme.FONT_SMALL_PX + 1)
        font.setBold(True)
        return QFontMetrics(font)

    def _sync_person_header(self) -> None:
        """The switches and buttons that belong to a person's photos."""
        state, person = self._state, self.catalog.person
        shown = self.catalog.listing  # the scope switch is the same for a person's and a tag's photos
        folder = state.folder
        self._scope.setVisible(shown and folder is not None)
        if shown and folder is not None:
            metrics = self._switch_metrics()
            pad = 2 * theme.PERSON_SCOPE_PAD
            library = metrics.horizontalAdvance("Whole library") + pad
            label = metrics.elidedText(f"In {folder.name or str(folder)}", Qt.TextElideMode.ElideRight,
                                       theme.PERSON_SCOPE_MAX_W // 2 - pad)
            self._scope.setLabel(0, label)
            self._scope.setFixedWidth(2 * max(metrics.horizontalAdvance(label) + pad, library))  # equal segments
        for control, index in ((self._scope, 0 if state.person_scope == "folder" else 1),
                               (self._check, 1 if state.person_check_only else 0)):
            control.blockSignals(True)
            control.setCurrentIndex(index)
            control.blockSignals(False)
        self._check.setVisible(person is not None and (self.catalog.guess_count > 0 or state.person_check_only))
        self._update_person_buttons()
        self._sync_tag_chips()

    def _sync_tag_chips(self) -> None:
        """The "+ second tag ×" chips next to the title while several tags are shown (``catalog.tags[1:]``)."""
        names = list(self.catalog.tags[1:])
        if names == [chip.name for chip in self._chips]:
            return
        for chip in self._chips:
            self._chip_row.removeWidget(chip)
            chip.hide()
            chip.deleteLater()
        self._chips = []
        for name in names:
            chip = TagChip(name, self._state.toggle_shown_tag)
            self._chip_row.addWidget(chip)
            self._chips.append(chip)
        self._chip_box.setVisible(bool(names))

    def _update_person_buttons(self) -> None:
        person = self.catalog.person
        selected = self._state.selection
        show = person is not None and bool(selected)
        self._yes.setVisible(show)
        self._not.setVisible(show)
        if person is not None:
            self._yes.setText(f"Yes, this is {person}")
            self._not.setText(f"Not {person}")
            self._yes.setEnabled(any(self.catalog.is_guess(p) for p in selected))

    def _confirm_selected(self) -> None:
        if self._people is not None and self.catalog.person is not None and self._state.selection:
            self._people.confirm_photos(list(self._state.selection), self.catalog.person)

    def _reject_selected(self) -> None:
        if self._people is not None and self.catalog.person is not None and self._state.selection:
            self._people.reject_photos(list(self._state.selection), self.catalog.person)

    def _update_count(self) -> None:
        self._update_person_buttons()
        person = self.catalog.person
        if (self._state.folder is None and not self.catalog.listing) or self.catalog.loading:
            self._count.setText("")
            return
        selected = len(self._state.selection)
        if person is not None:
            text = photo_count_text(self.catalog.confirmed_count)
            if self.catalog.guess_count:
                text += f" · {self.catalog.guess_count} to check"
            # with a selection the two buttons take the room, so only the selection is counted
            self._count.setText(f"{selected} selected" if selected else text)
            return
        total = len(self.catalog.photos)
        self._count.setText(f"{selected} of {photo_count_text(total)}" if selected else photo_count_text(total))
