"""The main window: top bar, rails, folder panel, centre and bottom bar."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core import cloud, storage_config
from ..originals import Originals
from ..backup import BackupManager
from ..foldersizes import FolderSizes
from ..editing import EditSession
from ..preset_library import PresetLibrary
from ..duplicates import DuplicateManager
from ..galleries import GalleryManager
from ..people import PeopleManager
from ..tags import TagManager
from ..state import AppState
from .. import storagesync as storage_states
from .. import sync as sync_states
from ..storagesync import StorageSync
from ..sync import SyncManager
from .bottom_bar import BottomBar
from .content_area import ContentArea
from .connect_dialog import ConnectDialog
from .crop_panel import CropPanel
from .edit_panel import EditPanel
from .effects_panel import EffectsPanel
from .presets_actions import PresetActions
from .presets_panel import PresetsPanel
from .export_dialog import ExportDialog, make_export_dialog
from .face_overlay import FaceOverlay
from .folder_actions import FolderActions
from .folder_panel import FolderPanel
from .help_dialog import HelpDialog, Shade
from .import_dialog import ImportDialog, make_import_dialog
from .people_panel import PeoplePanel
from . import storage_format as sfmt
from .rails import Rail, RailItem
from .storage_page import QuitDialog
from .remove_panel import RemovePanel
from .share_dialog import ShareDialog, make_share_dialog
from .move_actions import MoveActions
from .panorama_actions import PanoramaActions
from .tag_actions import TagActions
from .top_bar import TopBar
from .trash_actions import TrashActions


class MainWindow(QMainWindow):
    def __init__(
        self,
        state: AppState,
        session: EditSession | None = None,
        backup: BackupManager | None = None,
        galleries: GalleryManager | None = None,
        duplicates: DuplicateManager | None = None,
        sync: SyncManager | None = None,
        parent: QWidget | None = None,
        people: PeopleManager | None = None,
        tags: TagManager | None = None,
        storage: StorageSync | None = None,
    ):
        super().__init__(parent)
        self._state = state
        self.people = people or PeopleManager(state, parent=self)
        self.tags = tags or TagManager(state, parent=self)
        own_sync = sync is None
        self.sync = sync or SyncManager(state.drives, parent=self)
        self.storage = storage or StorageSync(
            state.drives, parent=self, sync_library=lambda: self.sync.library_path(),
            local_busy=lambda: self.sync.state in (sync_states.CHECKING, sync_states.RUNNING, sync_states.CANCELLING),
            local_hold_days=lambda: self.sync.hold_days,
            sync_roots=lambda: [self.sync.library_path(), self.sync.drive_path()],
        )
        self.sync.fallback_library = lambda: self.storage.library().folder if self.storage.config.enabled else None
        # Not only while storage sync is on: what it took off this computer stays away after Turn off too.
        self.sync.partly_kept_library = self.storage.partial_library
        # Neither sync clears a holding folder while the other one is filling it.
        self.sync.expire_hold_off = lambda: self.storage.status().state in (
            storage_states.SYNCING, storage_states.COMPARING, storage_states.STOPPING
        )
        self._quit_without_asking = False
        self._sending_then_quit = False
        self._send_done = None  # the slot "Send them, then quit" waits with
        self._in_path_refresh = False  # a sync's own refresh of the folders is not a change of the library
        self.people.set_scan_source(self.sync.scan_source)
        self.sync.changed.connect(self.people.otherScanChanged)
        self.backup = backup or BackupManager(state.drives, parent=self, protected=lambda: state.roots)
        self.galleries = galleries or GalleryManager(parent=self)
        self.session = session or EditSession(self)
        # first in line, so every widget that reacts to a new photo already finds its edits loaded
        state.currentPhotoChanged.connect(self.session.set_photo)
        self.setWindowTitle(f"{APP_NAME} {__version__}")  # so the user can see which release is open
        self.resize(1440, 900)
        self.setMinimumSize(1100, 700)

        self.top_bar = TopBar(state, tags=self.tags)
        self.left_rail = Rail(
            [
                RailItem("folders", "folder", "Folders", checkable=True),
                RailItem("backup", "cloud-arrow-up", "Backup", checkable=True),
                RailItem("galleries", "link", "Shared galleries", checkable=True),
                RailItem("sync", "arrows-clockwise", "Sync", checkable=True),
                RailItem("help", "question", "Keyboard shortcuts (F1)", bottom=True),
            ],
            side="right",
        )
        self.right_rail = Rail(
            [
                RailItem("edit", "sliders-horizontal", "Edit", checkable=True),
                RailItem("crop", "crop", "Crop and rotate", checkable=True),
                RailItem("remove", "eraser", "Remove", checkable=True),
                RailItem("effects", "sparkle", "Effects", checkable=True),
                RailItem("presets", "stack", "Presets", checkable=True),
                RailItem("people", "user", "People", checkable=True),
            ],
            side="left",
        )
        self.sizes = FolderSizes(state, parent=self)
        self.folder_panel = FolderPanel(state, self.backup, self.sizes, people=self.people, tags=self.tags)
        self.duplicates = duplicates or DuplicateManager(state, self)
        self.content = ContentArea(state, self.session, self.backup, self.galleries, self.duplicates, self.sync,
                                   self.sizes, people=self.people, tags=self.tags, storage=self.storage)
        self.edit_panel = EditPanel(self.session)
        self.effects_panel = EffectsPanel(self.session)
        self.preset_library = PresetLibrary(self)
        self.presets_panel = PresetsPanel(self.session, self.preset_library, state)
        self.crop_panel = CropPanel(self.session)
        self.remove_panel = RemovePanel(state, self.session)
        self.people_panel = PeoplePanel(state, self.people)
        self.face_overlay = FaceOverlay(state, self.people, self.content.photo_view)
        self.people.failed.connect(self._on_people_failed)
        self.tags.failed.connect(self._on_tags_failed)
        self.sync.syncFinished.connect(lambda _outcome: self.tags.refresh())  # a Sync may have brought sidecars
        self.bottom_bar = BottomBar(state, self.session)
        self.trash = TrashActions(state, self.content.catalog, self.session, self.sizes, self)
        self.content.grid.trashRequested.connect(self.trash.delete_selection)
        self.folder_panel.trashFolderRequested.connect(self.trash.delete_folder)
        self.panorama = PanoramaActions(state, self.session, self.trash, self)
        self.content.grid.panoramaRequested.connect(self.panorama.merge_selection)
        self.duplicates.photosGone.connect(self._on_duplicates_gone)
        self.mover = MoveActions(state, self.content.catalog, self.session, self.sizes, self, self.backup,
                                 people=self.people, tags=self.tags)
        self.folder_actions = FolderActions(state, self.session, self.sizes, self.backup, self)
        self.folder_panel.newFolderRequested.connect(self.folder_actions.new_folder)
        self.folder_panel.renameFolderRequested.connect(self.folder_actions.rename)
        self.folder_panel.cutFolderRequested.connect(self.mover.cut_folder_at)
        self.preset_actions = PresetActions(state, self.session, self.preset_library, self.content.presets_batch, self)
        self.presets_panel.importRequested.connect(self.preset_actions.import_presets)
        self.presets_panel.importDropped.connect(self.preset_actions.import_paths)
        self.presets_panel.exportRequested.connect(self.preset_actions.export)
        self.presets_panel.deleteRequested.connect(self.preset_actions.delete)
        self.presets_panel.applyToSelectionRequested.connect(self.preset_actions.apply_to_selection)
        self.content.grid.applyPresetRequested.connect(self.preset_actions.apply_dialog_for_selection)
        self.folder_panel.applyPresetRequested.connect(self.preset_actions.apply_dialog_for_folder)
        self.content.attach_move_bar(self.mover)
        self.content.grid.cutRequested.connect(self.mover.cut_selection)
        self.content.grid.moveToNewFolderRequested.connect(self.mover.move_selection_to_new_folder)
        self.content.grid.renameRequested.connect(self.mover.rename_selected)
        self.content.filmstrip.renameRequested.connect(self.mover.rename_photo)
        self.tag_actions = TagActions(state, self.tags, self)
        self.content.attach_tag_bar(self.tag_actions)
        if self.folder_panel.tag_list is not None:
            self.folder_panel.tag_list.set_tagger(self.tag_actions.add)  # a drop on a tag shows the bar too
        self.tag_actions.set_anchor("grid", self.content.grid.tag_box_anchor)
        self.tag_actions.set_anchor("single", self.content.photo_view.tag_box_anchor)
        self.content.grid.tagsRequested.connect(lambda: self.tag_actions.open_box(self.tag_actions.shown_paths()))
        self.content.grid.removeTagRequested.connect(
            lambda name: self.tag_actions.remove(self.tag_actions.shown_paths(), name))
        self.content.filmstrip.tagsRequested.connect(lambda path: self.tag_actions.open_box([path]))
        self.folder_panel.pasteRequested.connect(self.mover.paste_into)
        self.folder_panel.photosDropped.connect(self.mover.move_to)

        # The folder panel is shown in grid view and hidden in single view by default; the Folders button
        # shows and toggles whichever of the two is current, so it always matches what is on screen.
        self._folders_open = {"grid": True, "single": False, "backup": True}
        self._export_dialog: ExportDialog | None = None
        self._share_dialog: ShareDialog | None = None
        self._connect_dialog: ConnectDialog | None = None
        self._import_dialog: ImportDialog | None = None
        self._help_dialog: HelpDialog | None = None
        self.left_rail.button("help").clicked.connect(self.show_help_dialog)
        self.left_rail.button("folders").clicked.connect(self._on_folders_clicked)
        self.left_rail.button("backup").clicked.connect(self._on_backup_clicked)
        self.left_rail.button("galleries").clicked.connect(self._on_galleries_clicked)
        self.left_rail.button("sync").clicked.connect(self._on_sync_clicked)
        self.sync.pathsChanged.connect(self._on_sync_changed_paths)
        self.storage.pathsChanged.connect(lambda paths: self._on_sync_changed_paths(paths, from_storage=True))
        self.storage.syncFinished.connect(lambda _outcome: self.tags.refresh())  # a sync may have brought sidecars
        # Photos whose originals are on the storage only show from their previews (core/cloud.py).
        self.originals = Originals(self.storage, state.photo_file_changed)
        self.galleries.originals = self.originals
        state.currentPhotoChanged.connect(self.originals.open)
        self.storage.syncFinished.connect(self._refresh_cloud)
        self.storage.freedFinished.connect(self._refresh_cloud)
        self.storage.changed.connect(self._refresh_cloud)
        self.storage.changed.connect(self._update_sync_dot)
        # Looked at once the change has been handled: a finished sync says changed just before its outcome.
        self.storage.changed.connect(lambda: QTimer.singleShot(0, self, self._on_storage_changed_while_sending))
        self.storage.progressChanged.connect(lambda _run: self._update_sync_dot())
        self._connect_library_changes()
        self._refresh_cloud()
        self._update_sync_dot()
        state.pageChanged.connect(lambda _p: self._apply_layout())
        self.top_bar.exportRequested.connect(self.show_export_dialog)
        self.top_bar.importRequested.connect(self.show_import_dialog)
        self.top_bar.shareRequested.connect(self.show_share_dialog)
        self.content.grid.shareRequested.connect(self.show_share_dialog)
        self.content.galleries_page.addPhotosRequested.connect(lambda slug: self.show_share_dialog(add_to=slug))
        self.content.galleries_page.connectRequested.connect(self.show_connect_dialog)
        self.content.importRequested.connect(self.show_import_dialog)
        self.content.grid.exportRequested.connect(self.show_export_dialog)
        self.content.catalog.changed.connect(self._update_export_enabled)
        self.right_rail.button("edit").clicked.connect(lambda: self._on_side_panel_clicked("edit"))
        self.right_rail.button("effects").clicked.connect(lambda: self._on_side_panel_clicked("effects"))
        self.right_rail.button("presets").clicked.connect(lambda: self._on_side_panel_clicked("presets"))
        self.right_rail.button("crop").clicked.connect(self._on_crop_clicked)
        self.right_rail.button("remove").clicked.connect(self._on_remove_clicked)
        self.right_rail.button("people").clicked.connect(self._on_people_clicked)
        state.peopleModeChanged.connect(lambda _on: self._apply_layout())
        state.fullViewChanged.connect(lambda _on: self._apply_layout())
        state.cropModeChanged.connect(lambda _on: self._apply_layout())
        state.removeModeChanged.connect(lambda _on: self._apply_layout())
        self.bottom_bar.singleViewRequested.connect(self.open_single)
        state.viewModeChanged.connect(lambda _m: self._apply_layout())
        state.editPanelChanged.connect(lambda _on: self._apply_layout())
        state.sidePanelChanged.connect(lambda _p: self._apply_layout())
        for source in (self.top_bar, self.folder_panel, self.content):
            source.addFolderRequested.connect(self.add_folder)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.left_rail)
        body.addWidget(self.folder_panel)
        body.addWidget(self.content, 1)
        body.addWidget(self.edit_panel)
        body.addWidget(self.effects_panel)
        body.addWidget(self.presets_panel)
        body.addWidget(self.crop_panel)
        body.addWidget(self.remove_panel)
        body.addWidget(self.people_panel)
        body.addWidget(self.right_rail)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.top_bar)
        layout.addLayout(body, 1)
        layout.addWidget(self.bottom_bar)
        self.setCentralWidget(central)

        for sequence, slot in ((QKeySequence.StandardKey.Copy, self.bottom_bar.copy_edits),
                               (QKeySequence.StandardKey.Paste, self._paste_shortcut)):
            shortcut = QShortcut(QKeySequence(sequence), self, activated=lambda slot=slot: self._edit_shortcut(slot))
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        export_shortcut = QShortcut(QKeySequence("Ctrl+Shift+E"), self, activated=self.show_export_dialog)
        export_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        help_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F1), self, activated=self.show_help_dialog)
        help_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        full_view_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F), self, activated=self._full_view_shortcut)
        full_view_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._apply_layout()
        self._update_export_enabled()
        if own_sync:
            self.sync.start_maintenance()  # once, off the UI thread: what was held long enough goes for good

    def _full_view_shortcut(self) -> None:
        """F: full view on or off in single view; from the grid, the selected photo opens in full view."""
        state = self._state
        if state.page != "library" or isinstance(QApplication.focusWidget(), QLineEdit):
            return
        if state.view_mode == "single":
            state.set_full_view(not state.full_view)
            return
        selected = set(state.selection)
        chosen = next((p.path for p in self.content.catalog.photos if p.path in selected), None)
        if chosen is not None:
            state.open_photo(chosen)
            state.set_full_view(True)

    def _paste_shortcut(self) -> None:
        """Ctrl+V: while photos or a folder are cut it pastes them into the open folder, otherwise it pastes edit settings
        (also while the crop or Remove tool is open, where it always means the edits)."""
        state = self._state
        if (state.cut_paths or state.cut_folder) and state.page == "library" and not (state.crop_mode or state.remove_mode):
            self.mover.paste_into_open()
        else:
            self.bottom_bar.paste_edits()

    def _edit_shortcut(self, slot) -> None:
        if not isinstance(QApplication.focusWidget(), QLineEdit):  # the search field keeps its own copy/paste
            slot()

    def _apply_layout(self) -> None:
        """The folder panel belongs to the grid and the Backup page, the edit panel to single view."""
        backup = self._state.page == "backup"
        galleries = self._state.page == "galleries"
        duplicates = self._state.page == "duplicates"
        syncing = self._state.page == "sync"
        single = self._state.view_mode == "single" and not (backup or galleries or duplicates or syncing)
        full = self._state.full_view and single  # the photo alone: nothing else, and nothing remembered is lost
        folders = self._folders_open[self._folders_mode()]
        self.top_bar.setVisible(not full)
        self.left_rail.setVisible(not full)
        self.right_rail.setVisible(not full)
        self.folder_panel.setVisible(folders and not full)
        self.left_rail.button("folders").setChecked(folders)
        self.left_rail.button("backup").setChecked(backup)
        self.left_rail.button("galleries").setChecked(galleries)
        self.left_rail.button("sync").setChecked(syncing)
        self.bottom_bar.setVisible(not (backup or galleries or duplicates or syncing) and not full)
        cropping = single and self._state.crop_mode
        removing = single and self._state.remove_mode
        naming = single and self._state.people_mode
        editing = single and self._state.edit_panel_open and not cropping and not removing and not naming
        effects = editing and self._state.side_panel == "effects"
        presets = editing and self._state.side_panel == "presets"
        editing = editing and not effects and not presets
        self.edit_panel.setVisible(editing and not full)
        self.effects_panel.setVisible(effects and not full)
        self.presets_panel.setVisible(presets and not full)
        self.crop_panel.setVisible(cropping and not full)
        self.remove_panel.setVisible(removing and not full)
        self.people_panel.setVisible(naming and not full)
        self.right_rail.button("people").setChecked(naming)
        self.right_rail.button("edit").setChecked(editing)
        self.right_rail.button("effects").setChecked(effects)
        self.right_rail.button("presets").setChecked(presets)
        self.right_rail.button("crop").setChecked(cropping)
        self.right_rail.button("remove").setChecked(removing)

    def _folders_mode(self) -> str:
        if self._state.page in ("backup", "galleries", "duplicates", "sync"):
            return "backup"
        return "single" if self._state.view_mode == "single" else "grid"

    def _on_duplicates_gone(self, paths: list) -> None:
        """Photos the Duplicates page moved to the Trash: the grid drops them and the folder sizes recount."""
        self.content.catalog.remove(paths)
        self.sizes.recount()

    def _on_backup_clicked(self) -> None:
        self._state.set_page("library" if self._state.page == "backup" else "backup")
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_galleries_clicked(self) -> None:
        self._state.set_page("library" if self._state.page == "galleries" else "galleries")
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_sync_clicked(self) -> None:
        self._state.set_page("library" if self._state.page == "sync" else "sync")
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_sync_changed_paths(self, _paths, from_storage: bool = False) -> None:
        """A sync or a restore changed files: the folder tree, the open folder, its thumbnails and the sizes read
        the disk again (the same path as Refresh in the folder menu). What the storage sync itself brought is not a
        change to send back; what the computer-to-computer Sync brought is."""
        self._in_path_refresh = from_storage
        try:
            self._state.refresh_folders()
            self.session.reload()  # the open photo keeps its place; its settings may have come from elsewhere
        finally:
            self._in_path_refresh = False
        self.sizes.recount()
        if not from_storage:
            self.storage.note_change()

    # ---- storage sync: the dot on the Sync button and the changes it has to hear about ---------------------
    def _update_sync_dot(self) -> None:
        s = self.storage
        status = s.status()
        self.left_rail.set_dot("sync", status.dot, sfmt.dot_tooltip(status, s.run(), s.storage(), s.library()))

    def _refresh_cloud(self, *_args) -> None:
        """Tell ``core/cloud.py`` which photos this computer shows from previews; the trees and the open folder
        look again when that changed."""
        shown = self.storage.previews()
        root = self.storage.library().folder if shown else None
        if shown and root is None and not self.storage.config.enabled:
            # Turn off clears the live status, but the local preview index still belongs to this folder.
            try:
                root = storage_config.library_folder(self.storage.config, self._state.drives.volumes)
            except storage_config.StorageConfigError:
                pass
        if cloud.set_shown(root, shown):
            self._on_sync_changed_paths([], from_storage=True)

    def _library_changed(self, *_args) -> None:
        if not self._in_path_refresh:
            self.storage.note_change()

    def _connect_library_changes(self) -> None:
        """Whatever changes the library on this computer tells the storage sync, which counts what is waiting:
        edits saved (sidecars), tags, imports, new/renamed/moved/deleted folders and moved photos (the folder
        trees look again), photos moved to the Trash from the grid or the Duplicates page."""
        state = self._state
        self.session.editsSaved.connect(self._library_changed)
        self.tags.changed.connect(self._library_changed)
        state.foldersChanged.connect(self._library_changed)
        state.folderMoved.connect(self._library_changed)
        self.duplicates.photosGone.connect(self._library_changed)
        self.content.grid.trashRequested.connect(self._library_changed)
        self.folder_panel.trashFolderRequested.connect(self._library_changed)

    def _on_folders_clicked(self) -> None:
        mode = self._folders_mode()
        self._folders_open[mode] = not self._folders_open[mode]
        self._apply_layout()

    def _on_crop_clicked(self) -> None:
        if self._state.view_mode == "single":
            self._state.set_crop_mode(not self._state.crop_mode)
        else:
            self.open_single()
            self._state.set_crop_mode(True)
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_remove_clicked(self) -> None:
        if self._state.view_mode == "single":
            self._state.set_remove_mode(not self._state.remove_mode)
        else:
            self.open_single()
            self._state.set_remove_mode(True)
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_people_clicked(self) -> None:
        if self._state.view_mode == "single":
            self._state.set_people_mode(not self._state.people_mode)
        else:
            self.open_single()
            self._state.set_people_mode(True)
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def _on_people_failed(self, why: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("The name could not be saved next to the photo.")
        box.setInformativeText(f"{why}\n\nIt is kept on this computer only, until the photo is looked at again.")
        box.exec()

    def _on_tags_failed(self, why: str) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText("A tag could not be saved next to its photo.")
        box.setInformativeText(f"{why}\n\nIt is kept on this computer only, until the tag is put on again.")
        box.exec()

    def _on_side_panel_clicked(self, panel: str) -> None:
        """The Edit, Effects or Presets rail button: show that panel, or close it when it is already showing."""
        showing = (self._state.view_mode == "single" and self._state.edit_panel_open
                   and self._state.side_panel == panel)
        if self._state.remove_mode:
            self._state.set_remove_mode(False)
            self._state.set_edit_panel_open(True)
        elif self._state.crop_mode:
            self._state.set_crop_mode(False)
            self._state.set_edit_panel_open(True)
        elif self._state.people_mode:
            self._state.set_people_mode(False)
            self._state.set_edit_panel_open(True)
        elif self._state.view_mode == "single":
            self._state.set_edit_panel_open(not showing)
        else:
            self._state.set_edit_panel_open(True)
            self.open_single()
        self._state.set_side_panel(panel)
        self._apply_layout()  # a click toggles the checkable button; show the real state again

    def open_single(self) -> None:
        """Open the first selected photo (or the first photo) in single view."""
        photos = self.content.catalog.photos
        if not photos:
            return
        selected = {p for p in self._state.selection}
        chosen = next((p.path for p in photos if p.path in selected), photos[0].path)
        self._state.open_photo(chosen)

    # ---- export ---------------------------------------------------------------------------
    def _update_export_enabled(self) -> None:
        self.top_bar.set_export_enabled(self.can_export())

    def can_export(self) -> bool:
        showing = self._state.folder is not None or self.content.catalog.listing
        return showing and self.content.catalog.total > 0

    def make_export_dialog(self) -> ExportDialog:
        dialog = make_export_dialog(self._state, self.content.catalog, self.session, self)
        dialog.originals = self.originals
        return dialog

    def show_export_dialog(self) -> None:
        """Open the export dialog for what is on screen (single photo, selection or folder)."""
        if self._export_dialog is not None or not self.can_export():
            return
        self.session.flush()
        dialog = self._export_dialog = self.make_export_dialog()
        try:
            dialog.exec()
        finally:
            self._export_dialog = None
            dialog.deleteLater()
            self.sizes.recount()

    # ---- sharing ---------------------------------------------------------------------------
    def make_share_dialog(self, add_to: str = "") -> ShareDialog:
        return make_share_dialog(self._state, self.content.catalog, self.session, self.galleries, self, add_to)

    def make_connect_dialog(self) -> ConnectDialog:
        return ConnectDialog(self.galleries, self)

    def show_connect_dialog(self) -> bool:
        """Ask for the server's address and key. True when they were tested and saved."""
        if self._connect_dialog is not None:
            return False
        dialog = self._connect_dialog = self.make_connect_dialog()
        try:
            return dialog.exec() == ConnectDialog.DialogCode.Accepted and dialog.saved
        finally:
            self._connect_dialog = None
            dialog.deleteLater()

    def show_share_dialog(self, add_to: str = "") -> None:
        """Open the Share dialog for what is on screen. The first time, the Connect dialog comes first."""
        if self._share_dialog is not None or self._connect_dialog is not None:
            return
        if not self.can_export() and not self.galleries.busy and self.galleries.job_state == "idle":
            return
        if not self.galleries.configured and not self.show_connect_dialog():
            return
        self.session.flush()
        self.galleries.refresh()
        dialog = self._share_dialog = self.make_share_dialog(add_to if isinstance(add_to, str) else "")
        try:
            dialog.exec()
        finally:
            self._share_dialog = None
            dialog.shutdown()
            dialog.deleteLater()

    # ---- import ---------------------------------------------------------------------------
    def make_import_dialog(self) -> ImportDialog:
        return make_import_dialog(self._state, self)

    def show_import_dialog(self) -> None:
        """Open the Import dialog (card, folder and day names; or the copy that is already running)."""
        if self._import_dialog is not None:
            return
        dialog = self._import_dialog = self.make_import_dialog()
        try:
            dialog.exec()
        finally:
            self._import_dialog = None
            dialog.deleteLater()

    # ---- help -----------------------------------------------------------------------------
    def make_help_dialog(self) -> HelpDialog:
        return HelpDialog(self)

    def _centre_over_window(self, dialog: QWidget) -> None:
        dialog.adjustSize()
        centre = self.mapToGlobal(self.rect().center())
        dialog.move(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2)

    def show_help_dialog(self) -> None:
        """The Keyboard shortcuts list, centred over the window, which is shaded while it is open."""
        if self._help_dialog is not None:
            return
        dialog = self._help_dialog = self.make_help_dialog()
        shade = Shade(self)
        shade.show()
        shade.raise_()
        try:
            self._centre_over_window(dialog)
            dialog.exec()
        finally:
            shade.hide()
            shade.deleteLater()
            self._help_dialog = None
            dialog.deleteLater()

    def add_folder(self) -> None:
        """Ask for a folder, map it and open it."""
        chosen = QFileDialog.getExistingDirectory(self, "Add folder", str(Path.home()))
        if chosen:
            self.open_root(Path(chosen))

    def open_root(self, folder: Path) -> None:
        self._state.add_root(folder)
        self._state.open_folder(folder)

    def shutdown(self) -> None:
        """Save pending edits, cancel queued background work and wait for running workers."""
        if self._export_dialog is not None:
            self._export_dialog.shutdown()
        self.panorama.shutdown()
        self.content.backup_page.close_dialogs()
        self.content.sync_page.close_dialogs()
        self._state.importer.shutdown()
        self._state.cards.shutdown()
        self.mover.shutdown()
        self.preset_library.shutdown()
        self.session.shutdown()
        self.content.shutdown()
        self.sizes.shutdown()
        self.backup.shutdown()
        self.sync.shutdown()
        self.storage.shutdown()
        self.galleries.shutdown()
        self.duplicates.shutdown()
        self.people.shutdown()
        self.tags.shutdown()
        self._state.drives.shutdown()

    def confirm_quit_during_run(self) -> bool:
        """Ask before closing in the middle of a backup or restore. True = close."""
        restoring = self.backup.run_kind == "restore"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText("A restore is running." if restoring else "A backup is running.")
        box.setInformativeText(
            "Quitting stops it." if restoring
            else "Quitting stops it. What was uploaded is kept, and the next backup continues from there."
        )  # fmt: skip
        quit_button = box.addButton("Quit", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Keep running", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is quit_button

    def confirm_quit_during_import(self) -> bool:
        """Ask before closing in the middle of an import. True = close."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText("Photos are being imported.")
        box.setInformativeText("Quitting stops the copy. The photos copied so far stay; "
                               "the rest can be imported again from the card.")
        quit_button = box.addButton("Quit", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Keep running", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is quit_button

    def confirm_quit_during_sync(self) -> bool:
        """Ask before closing in the middle of a sync. True = close."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText("A sync is running.")
        box.setInformativeText("Quitting stops it. What was copied stays, and the rest comes up again at the next sync.")
        quit_button = box.addButton("Quit", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Keep running", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is quit_button

    def make_quit_dialog(self, unsent: int) -> QuitDialog:
        return QuitDialog(unsent, self)

    def _ask_about_unsent(self, event: QCloseEvent) -> bool:
        """Quitting with changes that are not on the storage yet. True = go on closing. "Send them, then quit" starts
        a sync and closes the window when it has finished."""
        dialog = self.make_quit_dialog(self.storage.unsent() or 0)
        try:
            dialog.exec()
            choice = dialog.choice
        finally:
            dialog.deleteLater()
        if choice == QuitDialog.QUIT:
            return True
        event.ignore()
        if choice == QuitDialog.SEND:
            self._send_then_quit()
        return False

    def _send_then_quit(self) -> None:
        def done(outcome) -> None:
            self._stop_sending(done)
            if outcome.ok and not outcome.cancelled:
                self._quit_without_asking = True  # sent, as the owner asked
                self.close()
            # Not sent (offline, a problem, stopped): the window stays open, and the dot on the Sync button and
            # the Sync page say why. Quitting again asks again.

        self._sending_then_quit = True
        self._send_done = done
        self.storage.syncFinished.connect(done)
        # False: one is running already, and its end decides all the same; or none could start (nothing will end)
        if not self.storage.sync_now() and not self.storage.sync_wanted():
            self._stop_sending(done)

    def _on_storage_changed_while_sending(self) -> None:
        """A sync that ends without an outcome (another sync of this device held the data) sends no
        ``syncFinished``: once nothing runs or waits any more, the window stops waiting and stays open."""
        if self._sending_then_quit and not self.storage.sync_wanted():
            self._stop_sending(self._send_done)

    def _stop_sending(self, done) -> None:
        try:
            self.storage.syncFinished.disconnect(done)
        except (RuntimeError, TypeError):
            pass
        self._send_done = None
        self._sending_then_quit = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._state.import_running and self.isVisible() and not self.confirm_quit_during_import():
            event.ignore()
            return
        if self.backup.state != "idle" and self.isVisible() and not self.confirm_quit_during_run():
            event.ignore()
            return
        if self.sync.running and self.isVisible() and not self.confirm_quit_during_sync():
            event.ignore()
            return
        if self._sending_then_quit:
            event.ignore()  # the window closes by itself when the sync has finished
            return
        if not self._quit_without_asking and self.isVisible() and (self.storage.unsent() or 0) > 0:
            if not self._ask_about_unsent(event):
                return
        self.shutdown()
        super().closeEvent(event)
