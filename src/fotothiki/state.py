"""Application state shared by every widget.

Widgets never talk to each other directly: they call methods here and react to
the signals. Mapped folders and favorites are persisted through QSettings.
"""

from __future__ import annotations

import json
import sys
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Signal

from . import ORG_NAME, theme
from .cards import CardInfo, CardMonitor, ImportRunner
from .core import backup_config, cloud, legacy
from .core.folders import remap
from .core import zoom as zoommod
from .core.backup_config import FolderRef
from .core.export import FIT_BORDER, FIT_CROP, FORMATS
from .core.importer import LAYOUT_YEAR_DAY, LAYOUTS, ImportPlan, ImportReport
from .core.presets import MAX_PX, MIN_PX
from .drives import VolumeMonitor

_KEY_ROOTS = "library/roots"  # the old list of paths, read once to migrate
_KEY_ROOT_REFS = "library/root_refs"  # JSON list of FolderRef dicts
_KEY_FAVORITES = "library/favorites"
_KEY_LAST_FOLDER = "library/last_folder"
_KEY_SUBFOLDERS = "library/include_subfolders"
_KEY_SORT_KEY = "view/sort_key"
_KEY_SORT_DESC = "view/sort_descending"
_KEY_THUMB_SIZE = "view/thumbnail_size"
_KEY_EDIT_PANEL = "view/edit_panel_open"
_KEY_SIDE_PANEL = "view/side_panel"  # which panel the right side shows: "edit", "effects" or "presets"
SIDE_PANELS = ("edit", "effects", "presets")
_KEY_PEOPLE_SCAN = "people/scan"  # "" (never started), "on" or "paused"
_KEY_PERSON_SCOPE = "people/scope"
_KEY_TAG_LISTS = "tags/"  # + "recent" or "last": a JSON list of tag names
_KEY_TAG_SORT = "tags/sort"  # the Tags tab: "name" (A to Z) or "used" (most used)
TAG_SORTS = ("name", "used")
_KEY_FOLDER_PANEL_W = "ui/folder_panel_width"
PERSON_SCOPES = ("library", "folder")

_KEY_EXPORT = "export/"
_KEY_IMPORT = "import/"

SORT_KEYS = ("name", "date", "type")


@dataclass(frozen=True)
class ExportPrefs:
    """What the export dialog remembers between runs (not the scope or the destination)."""

    preset_ids: tuple[str, ...] = ("original",)
    custom_width: int = 1600
    custom_on: bool = False
    fit: str = FIT_CROP
    fmt: str = "jpeg"
    quality_jpeg: int = 90
    quality_webp: int = 85
    tags_as_keywords: bool = False  # write each photo's tags into the exported file as XMP keywords


@dataclass(frozen=True)
class ImportPrefs:
    """What the Import dialog remembers between runs."""

    base: Path = Path.home() / "Pictures"
    layout: str = LAYOUT_YEAR_DAY
    open_when_done: bool = True


def default_qsettings() -> QSettings:
    """The app's settings: the platform's own store, except on Windows where an ini file in the settings folder
    is used instead of the registry."""
    if sys.platform == "win32":
        from .core import paths

        return QSettings(str(paths.settings_ini()), QSettings.Format.IniFormat)
    return QSettings(ORG_NAME, ORG_NAME)


def _load_paths(settings: QSettings, key: str) -> list[Path]:
    value = settings.value(key, [])
    if isinstance(value, str):
        value = [value] if value else []
    return [Path(v) for v in value or []]


PAGES = ("library", "backup", "galleries", "duplicates", "sync")


class AppState(QObject):
    rootsChanged = Signal()
    favoritesChanged = Signal()
    folderChanged = Signal(object)  # Path | None
    historyChanged = Signal()
    includeSubfoldersChanged = Signal(bool)
    searchChanged = Signal(str)
    sortChanged = Signal()
    thumbnailSizeChanged = Signal(int)
    selectionChanged = Signal()
    photoActivated = Signal(object)  # Path: double-click or Enter in the grid
    viewModeChanged = Signal(str)  # "grid" | "single"
    currentPhotoChanged = Signal(object)  # Path | None: the photo shown in single view
    photoFileChanged = Signal(object)  # Path: the file behind a photo changed (its original came from the storage)
    zoomModeChanged = Signal(str)  # "fit" | "fill" | "scale": the mode or the scale changed
    zoomLimitsChanged = Signal()  # the view reported new Fit / Fill scales (its size or photo changed)
    fullViewChanged = Signal(bool)  # F: the photo alone in the window, everything else hidden
    showBeforeChanged = Signal(bool)
    editPanelChanged = Signal(bool)
    sidePanelChanged = Signal(str)  # "edit" | "effects"
    cropModeChanged = Signal(bool)  # the crop tool is open (single view only)
    removeModeChanged = Signal(bool)  # the Remove tool is open (single view only)
    spotViewChanged = Signal()  # how the Remove tool shows the photo: outlines, Visualize spots, threshold
    peopleModeChanged = Signal(bool)  # the People tool is open (single view only)
    faceMarkingChanged = Signal(bool)  # People tool: the next drag on the photo draws a frame around a face
    activeFaceChanged = Signal()  # People tool: the face under the pointer (in the panel or on the photo)
    nameFaceRequested = Signal(int)  # People tool: open the name field for this face (its id)
    folderPanelWidthChanged = Signal(int)  # the folder panel was dragged wider or narrower
    personChanged = Signal()  # the grid shows a person's photos (or stopped), or the scope or filter changed
    tagSortChanged = Signal()  # the Tags tab lists A to Z or the most used first
    tagsShownChanged = Signal()  # the grid shows a tag's photos (or stopped), or which tags changed, or the scope
    pageChanged = Signal(str)  # "library" | "backup" | "galleries" | "duplicates" | "sync"
    duplicatesRequested = Signal(object)  # "Find duplicates…" on a folder: its Path (the scan starts, the page opens)
    foldersChanged = Signal()  # new folders appeared on disk (an import made them): trees should look again
    folderRefreshed = Signal()  # Refresh: the open folder stayed, but its photos may have changed on disk
    cutChanged = Signal()  # photos or a folder were cut (to be moved with Paste), or the cut was emptied
    folderMoved = Signal(object, object)  # a folder was renamed or moved: its old path, its new path
    cardsChanged = Signal()  # a card was put in or taken out, or what is new on it changed
    importChanged = Signal()  # an import started, moved on, finished, or was hidden or shown
    ejectFinished = Signal(bool, str)  # ok, message

    def __init__(
        self,
        settings: QSettings | None = None,
        parent: QObject | None = None,
        drives: VolumeMonitor | None = None,
    ):
        super().__init__(parent)
        self._settings = settings or default_qsettings()
        self.drives = drives if drives is not None else VolumeMonitor(parent=self)
        self._refs = self._load_refs()
        # (current path, available) per ref, in step with _refs; never stats a drive that is away
        self._resolved: list[tuple[Path, bool]] = []
        self._legacy_seen: set[Path] = set()  # mapped folders already handed to the old-name conversion
        self._resolve_roots()
        self._page = "library"
        self._duplicates_folder: Path | None = None
        self._favorites = _load_paths(self._settings, _KEY_FAVORITES)
        self._include_subfolders = self._settings.value(_KEY_SUBFOLDERS, False, type=bool)
        self._search = ""
        key = str(self._settings.value(_KEY_SORT_KEY, "date"))
        self._sort_key = key if key in SORT_KEYS else "date"
        self._sort_descending = self._settings.value(_KEY_SORT_DESC, True, type=bool)
        size = self._settings.value(_KEY_THUMB_SIZE, theme.THUMB_DEFAULT, type=int)
        self._thumb_size = max(theme.THUMB_MIN, min(theme.THUMB_MAX, size))
        self._selection: list[Path] = []
        self._cut: list[Path] = []
        self._cut_set: set[Path] = set()
        self._cut_folder: Path | None = None
        self._folder: Path | None = None
        self._back: list[Path] = []
        self._forward: list[Path] = []
        self._view_mode = "grid"
        self._current: Path | None = None
        self._zoom = "fit"  # "fit" | "fill" | "scale"
        self._zoom_scale = 1.0  # used when the mode is "scale"
        self._last_zoom: tuple[str, float] = ("scale", 1.0)  # where a click on a fitted photo goes
        self._fit_scale: float | None = None  # reported by the photo view
        self._fill_scale: float | None = None
        self._full_view = False
        self._show_before = False
        self._crop_mode = False
        self._remove_mode = False
        self._people_mode = False
        self._face_marking = False
        self._active_face: int | None = None
        self._person: str | None = None
        scope = str(self._settings.value(_KEY_PERSON_SCOPE, "library"))
        self._person_scope = scope if scope in PERSON_SCOPES else "library"
        self._person_check_only = False
        self._tags: tuple[str, ...] = ()
        self._folder_panel_width = self._clamp_folder_panel_width(
            self._settings.value(_KEY_FOLDER_PANEL_W, theme.FOLDER_PANEL_W))
        self._spot_outlines = True
        self._visualize_spots = False
        self._visualize_threshold = 40
        self._edit_panel_open = self._settings.value(_KEY_EDIT_PANEL, True, type=bool)
        side = str(self._settings.value(_KEY_SIDE_PANEL, "edit"))
        self._side_panel = side if side in SIDE_PANELS else "edit"
        self.cards = CardMonitor(self.drives, self)
        self.importer = ImportRunner(self)
        self._import_card: CardInfo | None = None
        self._import_plan: ImportPlan | None = None
        self._import_open_when_done = False
        self._import_hidden = False
        self.photoActivated.connect(self.open_photo)
        self.drives.changed.connect(self._on_drives_changed)
        self.cards.changed.connect(self.cardsChanged)
        self.importer.progressChanged.connect(self.importChanged)
        self.importer.finished.connect(self._on_import_finished)
        self.importer.ejectFinished.connect(self.ejectFinished)

    # ---- export dialog preferences ------------------------------------------
    def export_prefs(self) -> ExportPrefs:
        d = ExportPrefs()
        s, k = self._settings, _KEY_EXPORT
        ids = str(s.value(k + "preset_ids", ",".join(d.preset_ids)) or "")
        fit = str(s.value(k + "fit", d.fit))
        fmt = str(s.value(k + "format", d.fmt))
        return ExportPrefs(
            preset_ids=tuple(i for i in ids.split(",") if i),
            custom_width=max(MIN_PX, min(MAX_PX, s.value(k + "custom_width", d.custom_width, type=int))),
            custom_on=s.value(k + "custom_on", d.custom_on, type=bool),
            fit=fit if fit in (FIT_CROP, FIT_BORDER) else d.fit,
            fmt=fmt if fmt in FORMATS else d.fmt,
            quality_jpeg=max(1, min(100, s.value(k + "quality_jpeg", d.quality_jpeg, type=int))),
            quality_webp=max(1, min(100, s.value(k + "quality_webp", d.quality_webp, type=int))),
            tags_as_keywords=s.value(k + "tags_as_keywords", d.tags_as_keywords, type=bool),
        )

    def set_export_prefs(self, prefs: ExportPrefs) -> None:
        s, k = self._settings, _KEY_EXPORT
        s.setValue(k + "preset_ids", ",".join(prefs.preset_ids))
        s.setValue(k + "custom_width", prefs.custom_width)
        s.setValue(k + "custom_on", prefs.custom_on)
        s.setValue(k + "fit", prefs.fit)
        s.setValue(k + "format", prefs.fmt)
        s.setValue(k + "quality_jpeg", prefs.quality_jpeg)
        s.setValue(k + "quality_webp", prefs.quality_webp)
        s.setValue(k + "tags_as_keywords", prefs.tags_as_keywords)

    # ---- card import --------------------------------------------------------
    def import_prefs(self) -> ImportPrefs:
        d = ImportPrefs()
        s, k = self._settings, _KEY_IMPORT
        base = str(s.value(k + "base", "") or "")
        layout = str(s.value(k + "layout", d.layout))
        return ImportPrefs(
            base=Path(base) if base else d.base,
            layout=layout if layout in LAYOUTS else d.layout,
            open_when_done=s.value(k + "open_when_done", d.open_when_done, type=bool),
        )

    def set_import_prefs(self, prefs: ImportPrefs) -> None:
        s, k = self._settings, _KEY_IMPORT
        s.setValue(k + "base", str(prefs.base))
        s.setValue(k + "layout", prefs.layout)
        s.setValue(k + "open_when_done", prefs.open_when_done)

    def banner_card(self) -> CardInfo | None:
        """The card the banner offers: one with new photos that was not dismissed ("Not now")."""
        if self.importer.running or self._import_report_pending():
            return None
        return next((c for c in self.cards.cards if c.files and not self.cards.is_dismissed(c.mount)), None)

    def dismiss_card(self, card: CardInfo) -> None:
        self.cards.dismiss(card.mount)

    def _import_report_pending(self) -> bool:
        return self.importer.report is not None and self._import_hidden

    @property
    def import_running(self) -> bool:
        return self.importer.running

    @property
    def import_card(self) -> CardInfo | None:
        """The card of the import that is running or went last."""
        return self._import_card

    @property
    def import_plan(self) -> ImportPlan | None:
        return self._import_plan

    @property
    def import_report(self) -> ImportReport | None:
        return self.importer.report

    @property
    def import_hidden(self) -> bool:
        """True while the import goes on (or its result waits) without the dialog: the banner shows it."""
        return self._import_hidden

    def set_import_hidden(self, hidden: bool) -> None:
        if hidden != self._import_hidden:
            self._import_hidden = hidden
            self.importChanged.emit()

    def clear_import_result(self) -> None:
        """Forget the last import's result (the banner's close button, or a new import starting)."""
        if self.importer.running:
            return
        self.importer.clear_report()
        self._import_hidden = False
        self.importChanged.emit()

    def ensure_mapped(self, folder: Path) -> None:
        """Make ``folder`` visible in the folder tree: create it if needed and map it unless a mapped folder
        already is it or contains it."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        if self._root_index(folder) is None:
            self.add_root(folder)

    def start_import(self, card: CardInfo, plan: ImportPlan, base: Path, open_when_done: bool = True) -> bool:
        """Copy ``plan`` (made for ``base``) on a worker thread. ``base`` is mapped first if the folder tree
        does not show it yet, so the new folders can be seen."""
        if self.importer.running or plan.count == 0:
            return False
        try:
            self.ensure_mapped(base)
        except OSError:
            return False
        self._import_card, self._import_plan = card, plan
        self._import_open_when_done = open_when_done
        self._import_hidden = False
        self.importer.clear_report()
        return self.importer.start(plan)

    def cancel_import(self) -> None:
        self.importer.cancel()

    def _on_import_finished(self, report: ImportReport) -> None:
        if report.imported:
            self.foldersChanged.emit()
        if self._import_card is not None:
            if self._import_plan is not None:
                done = set(report.copied)
                self.cards.mark_imported(self._import_card.mount,
                                         {p.source.path for p in self._import_plan.files if p.target in done})
            self.cards.refresh_card(self._import_card.mount)
        if report.imported and self._import_open_when_done and report.folders and not report.cancelled:
            self.show_imported_photos()
        self.importChanged.emit()

    def show_imported_photos(self) -> None:
        """Open the first day folder the last import wrote to."""
        report = self.importer.report
        if report is None or not report.folders:
            return
        self.foldersChanged.emit()
        self.open_folder(report.folders[0])

    def eject_import_card(self) -> None:
        if self._import_card is not None:
            self.importer.eject(self._import_card.mount)

    # ---- pages -------------------------------------------------------------
    @property
    def page(self) -> str:
        return self._page

    def set_page(self, page: str) -> None:
        if page not in PAGES:
            raise ValueError(f"unknown page {page!r}")
        if page != "library":
            self.show_grid()
        if page != self._page:
            self._page = page
            self.pageChanged.emit(page)

    def find_duplicates(self, folder: Path) -> None:
        """Open the Duplicates page for ``folder`` and everything below it, and start looking."""
        self._duplicates_folder = Path(folder)
        self.set_page("duplicates")
        self.duplicatesRequested.emit(self._duplicates_folder)

    @property
    def duplicates_folder(self) -> Path | None:
        return self._duplicates_folder

    # ---- mapped folders -------------------------------------------------
    def _load_refs(self) -> list[FolderRef]:
        raw = self._settings.value(_KEY_ROOT_REFS, "")
        if raw:
            try:
                return [FolderRef.from_dict(d) for d in json.loads(str(raw))]
            except (ValueError, TypeError, KeyError, AttributeError):
                pass
        # first run with the new format: keep every old path, even one that is missing today
        volumes = self.drives.volumes
        refs = [backup_config.make_ref(p, volumes) for p in _load_paths(self._settings, _KEY_ROOTS)]
        self._settings.setValue(_KEY_ROOT_REFS, json.dumps([r.to_dict() for r in refs]))
        return refs

    def _save_refs(self) -> None:
        self._settings.setValue(_KEY_ROOT_REFS, json.dumps([r.to_dict() for r in self._refs]))

    def _resolve_roots(self) -> bool:
        """Work out where each mapped folder is now. True when a path or an availability changed."""
        volumes = self.drives.volumes
        resolved: list[tuple[Path, bool]] = []
        moved = False
        for i, ref in enumerate(self._refs):
            where = backup_config.resolve(ref, volumes)
            if where is None:
                resolved.append((ref.path, False))
            else:
                if ref.external and where != ref.path:  # the drive came back under another mount point
                    self._refs[i] = ref = replace(ref, path=where)
                    moved = True
                resolved.append((where, True))
        if moved:
            self._save_refs()
        changed = resolved != self._resolved
        self._resolved = resolved
        self._convert_legacy_roots()
        return changed

    def _convert_legacy_roots(self) -> None:
        """Convert the old ``.lrlight`` folders below every connected mapped folder, once each time it is
        connected, on a background thread (the folders are also converted one by one when they are first used)."""
        if legacy.disabled():
            return
        connected = {path for path, available in self._resolved if available}
        self._legacy_seen &= connected  # a drive that went away is looked at again when it comes back
        for path in sorted(connected - self._legacy_seen):
            self._legacy_seen.add(path)
            threading.Thread(target=legacy.migrate_library, args=(path,), name="fotothiki-legacy", daemon=True).start()

    def _on_drives_changed(self) -> None:
        if not self._resolve_roots():
            return
        self.rootsChanged.emit()
        if self._folder is not None:
            owner = self._root_index(self._folder)
            if owner is None or not self._resolved[owner][1]:
                self._clear_folder()

    def _root_index(self, path: Path) -> int | None:
        """Index of the mapped folder that is ``path`` or contains it (pure path comparison)."""
        for i, (root, _ok) in enumerate(self._resolved):
            if path == root or root in path.parents:
                return i
        return None

    def _clear_folder(self) -> None:
        self._back.clear()
        self._forward.clear()
        self._set_folder(None)
        self.historyChanged.emit()

    @property
    def roots(self) -> list[Path]:
        return [path for path, _ok in self._resolved]

    def root_available(self, path: Path) -> bool:
        for root, ok in self._resolved:
            if root == path:
                return ok
        return False

    def folder_available(self, path: Path) -> bool:
        """False for a folder on a mapped drive that is away (it is never looked at); True for any other."""
        owner = self._root_index(path)
        return owner is None or self._resolved[owner][1]

    def root_display(self, path: Path) -> str:
        for ref, (root, _ok) in zip(self._refs, self._resolved):
            if root == path:
                return ref.display if ref.external else (path.name or str(path))
        return path.name or str(path)

    def root_is_external(self, path: Path) -> bool:
        return any(ref.external for ref, (root, _ok) in zip(self._refs, self._resolved) if root == path)

    def add_root(self, folder: Path) -> None:
        folder = Path(folder)
        if folder in self.roots or not folder.is_dir():
            return
        self._refs.append(backup_config.make_ref(folder, self.drives.volumes))
        self._save_refs()
        self._resolve_roots()
        self.rootsChanged.emit()

    def remove_root(self, folder: Path) -> None:
        if folder not in self.roots:
            return
        index = self.roots.index(folder)
        del self._refs[index]
        self._save_refs()
        self._resolve_roots()
        self.rootsChanged.emit()
        if self._folder is not None and (self._folder == folder or folder in self._folder.parents):
            self._clear_folder()

    # ---- favorites ------------------------------------------------------
    @property
    def favorites(self) -> list[Path]:
        return list(self._favorites)

    def is_favorite(self, folder: Path) -> bool:
        return folder in self._favorites

    def toggle_favorite(self, folder: Path) -> None:
        if folder in self._favorites:
            self._favorites.remove(folder)
        else:
            self._favorites.append(folder)
        self._settings.setValue(_KEY_FAVORITES, [str(p) for p in self._favorites])
        self.favoritesChanged.emit()

    def folder_trashed(self, folder: Path) -> None:
        """``folder`` (and everything in it) went to the Trash: open its parent if the open folder was inside
        it, and forget the favorites and history entries that pointed into it. The folder trees are told to
        look again."""
        folder = Path(folder)

        def inside(path: Path) -> bool:
            return path == folder or folder in path.parents

        if self._folder is not None and inside(self._folder):
            self.open_folder(folder.parent)
        self._forget_folders(inside)
        self.foldersChanged.emit()

    def folder_moved(self, old: Path, new: Path) -> None:
        """``old`` was renamed or moved to ``new`` (on disk already): everything that pointed into it follows.
        The open folder opens again at its new path (the photos are read again) without a history entry;
        history, favorites, the saved last folder and the cut photos or folder are remapped. The folder trees
        are told to look again, and the open folder ends up selected in them."""
        old, new = Path(old), Path(new)

        def follow(path: Path) -> Path:
            moved = remap(path, old, new)
            return path if moved is None else moved

        self._back = [follow(p) for p in self._back]
        self._forward = [follow(p) for p in self._forward]
        favorites = [follow(p) for p in self._favorites]
        favorites_changed = favorites != self._favorites
        if favorites_changed:
            self._favorites = list(dict.fromkeys(favorites))
            self._settings.setValue(_KEY_FAVORITES, [str(p) for p in self._favorites])
        cut = [follow(p) for p in self._cut]
        cut_folder = follow(self._cut_folder) if self._cut_folder is not None else None
        cut_changed = cut != self._cut or cut_folder != self._cut_folder
        self._cut, self._cut_set, self._cut_folder = cut, set(cut), cut_folder
        last = self._settings.value(_KEY_LAST_FOLDER, "")
        if last:
            self._settings.setValue(_KEY_LAST_FOLDER, str(follow(Path(last))))
        self.folderMoved.emit(old, new)
        self.historyChanged.emit()
        if favorites_changed:
            self.favoritesChanged.emit()
        if cut_changed:
            self.cutChanged.emit()
        if self._folder is not None and remap(self._folder, old, new) is not None:
            self._set_folder(follow(self._folder))
        self.foldersChanged.emit()

    def photo_file_changed(self, path: Path) -> None:
        """The pixels of ``path`` are to be read again: its original was brought from the storage."""
        self.photoFileChanged.emit(Path(path))

    def refresh_folders(self) -> None:
        """Refresh: look at the disk again for changes made outside the app. Folders that are gone leave the
        trees, favorites and history; if the open folder is gone, the nearest folder above it that is still
        there opens, otherwise its photos are read again. Drives that are away are never looked at."""
        self.drives.refresh()

        def gone(path: Path) -> bool:
            owner = self._root_index(path)
            if owner is None or not self._resolved[owner][1]:
                return False
            try:
                return not path.is_dir() and not cloud.is_cloud_folder(path)  # its photos may be on the storage only
            except OSError:
                return True

        folder = self._folder
        if folder is not None and gone(folder):
            root = self._resolved[self._root_index(folder)][0]
            target = folder.parent
            while target != root and gone(target):
                target = target.parent
            if gone(target):
                self._clear_folder()
            else:
                self.open_folder(target)
        self._forget_folders(gone)
        self.foldersChanged.emit()
        if self._folder is not None and self._folder == folder:
            self.folderRefreshed.emit()

    def _forget_folders(self, drop) -> None:
        """Drop the history and favorites entries for which ``drop(path)`` is true."""
        self._back = [p for p in self._back if not drop(p)]
        self._forward = [p for p in self._forward if not drop(p)]
        self.historyChanged.emit()
        if self._cut_folder is not None and drop(self._cut_folder):
            self.set_cut_folder(None)
        kept = [p for p in self._favorites if not drop(p)]
        if len(kept) != len(self._favorites):
            self._favorites = kept
            self._settings.setValue(_KEY_FAVORITES, [str(p) for p in self._favorites])
            self.favoritesChanged.emit()

    # ---- current folder and history --------------------------------------
    @property
    def folder(self) -> Path | None:
        return self._folder

    def last_folder(self) -> Path | None:
        """Folder that was open when the app last closed, if it is still there."""
        value = self._settings.value(_KEY_LAST_FOLDER, "")
        path = Path(value) if value else None
        if path is None:
            return None
        owner = self._root_index(path)
        if owner is not None and not self._resolved[owner][1]:
            return None  # its drive is away: do not touch the path
        return path if path.is_dir() else None

    def open_folder(self, folder: Path) -> None:
        """Navigate to ``folder`` and record the move in the history."""
        folder = Path(folder)
        if folder == self._folder:
            if self._person is not None:  # back from a person's photos to the folder that was open
                self.close_person()
            if self._tags:  # likewise from the photos with a tag
                self.close_tags()
            return
        if self._folder is not None:
            self._back.append(self._folder)
        self._forward.clear()
        self._set_folder(folder)
        self.historyChanged.emit()

    def can_go_back(self) -> bool:
        return bool(self._back)

    def can_go_forward(self) -> bool:
        return bool(self._forward)

    def go_back(self) -> None:
        if not self._back:
            return
        if self._folder is not None:
            self._forward.append(self._folder)
        self._set_folder(self._back.pop())
        self.historyChanged.emit()

    def go_forward(self) -> None:
        if not self._forward:
            return
        if self._folder is not None:
            self._back.append(self._folder)
        self._set_folder(self._forward.pop())
        self.historyChanged.emit()

    def _set_folder(self, folder: Path | None) -> None:
        self.show_grid()
        if folder is not None:
            self.set_page("library")
        self._folder = folder
        self._settings.setValue(_KEY_LAST_FOLDER, str(folder) if folder else "")
        self._selection = []
        self.set_search("")
        had_person, self._person = self._person is not None, None
        had_tags, self._tags = bool(self._tags), ()
        self.folderChanged.emit(folder)
        if had_person:
            self.personChanged.emit()
        if had_tags:
            self.tagsShownChanged.emit()
        self.selectionChanged.emit()

    # ---- a person's photos in the grid -------------------------------------
    @property
    def person(self) -> str | None:
        """The person whose photos the grid shows instead of the open folder's; None for the folder."""
        return self._person

    @property
    def person_scope(self) -> str:
        """Where a person's photos are looked for: the whole "library", or the open "folder" and below."""
        return self._person_scope if self._folder is not None else "library"

    @property
    def person_check_only(self) -> bool:
        """True while only the guesses that wait to be checked are shown."""
        return self._person_check_only

    def show_person(self, name: str) -> None:
        """Show ``name``'s photos in the grid. The open folder stays open underneath (it is the scope
        "folder", and where Paste and new folders go); opening any folder ends it."""
        self.set_page("library")
        self.show_grid()
        had_tags, self._tags = bool(self._tags), ()
        if name == self._person:
            if had_tags:
                self.tagsShownChanged.emit()
            return
        self._person = name
        self._person_check_only = False
        self._selection = []
        self.set_search("")
        self.personChanged.emit()
        if had_tags:
            self.tagsShownChanged.emit()
        self.selectionChanged.emit()

    def close_person(self) -> None:
        if self._person is None:
            return
        self.show_grid()
        self._person = None
        self._selection = []
        self.set_search("")
        self.personChanged.emit()
        self.selectionChanged.emit()

    def person_renamed(self, old: str, new: str) -> None:
        if self._person == old:
            self._person = new
            self.personChanged.emit()

    # ---- the photos with a tag in the grid ----------------------------------
    @property
    def shown_tags(self) -> tuple[str, ...]:
        """The tags whose photos the grid shows (the photos that have all of them); () for the folder or a
        person. Names are compared without regard to case."""
        return self._tags

    def _leave_person(self) -> bool:
        had, self._person = self._person is not None, None
        self._person_check_only = False
        return had

    def show_tag(self, name: str) -> None:
        """The grid shows the photos that have this one tag, from the whole library or the open folder and
        below (the scope shared with a person's photos). Ends a person's photos; opening a folder ends it."""
        name = " ".join(str(name).split())
        if not name:
            return
        self.set_page("library")
        self.show_grid()
        if self._person is None and len(self._tags) == 1 and self._tags[0].casefold() == name.casefold():
            return
        had_person = self._leave_person()
        self._tags = (name,)
        self._selection = []
        self.set_search("")
        if had_person:
            self.personChanged.emit()
        self.tagsShownChanged.emit()
        self.selectionChanged.emit()

    def toggle_shown_tag(self, name: str) -> None:
        """Ctrl/Cmd+click on a tag: add it to the shown ones, or take it out (the last one out closes the
        tags). With no tag shown it is :meth:`show_tag`."""
        name = " ".join(str(name).split())
        if not name:
            return
        if not self._tags:
            self.show_tag(name)
            return
        key = name.casefold()
        if any(t.casefold() == key for t in self._tags):
            rest = tuple(t for t in self._tags if t.casefold() != key)
            if not rest:
                self.close_tags()
                return
            self._tags = rest
        else:
            self._tags = (*self._tags, name)
        self._selection = []
        self.tagsShownChanged.emit()
        self.selectionChanged.emit()

    def close_tags(self) -> None:
        if not self._tags:
            return
        self.show_grid()
        self._tags = ()
        self._selection = []
        self.set_search("")
        self.tagsShownChanged.emit()
        self.selectionChanged.emit()

    def tag_renamed(self, old: str, new: str) -> None:
        """A tag was renamed (or merged into another): the shown tags follow, without a duplicate."""
        if not self._tags:
            return
        key = old.casefold()
        seen: set[str] = set()
        out: list[str] = []
        for tag in self._tags:
            tag = new if tag.casefold() == key else tag
            if tag.casefold() not in seen:
                seen.add(tag.casefold())
                out.append(tag)
        if tuple(out) != self._tags:
            self._tags = tuple(out)
            self.tagsShownChanged.emit()

    def tag_removed(self, name: str) -> None:
        """A tag was taken off every photo: it is no longer shown; none left closes the tags."""
        key = name.casefold()
        rest = tuple(t for t in self._tags if t.casefold() != key)
        if rest == self._tags:
            return
        if not rest:
            self.close_tags()
        else:
            self._tags = rest
            self.tagsShownChanged.emit()

    def tag_list_pref(self, which: str) -> list[str]:
        """A list of tag names the user's choices left behind (``"recent"`` or ``"last"``)."""
        try:
            value = json.loads(str(self._settings.value(_KEY_TAG_LISTS + which, "") or "[]"))
        except ValueError:
            return []
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    def set_tag_list_pref(self, which: str, names: list[str]) -> None:
        self._settings.setValue(_KEY_TAG_LISTS + which, json.dumps(list(names)))

    @property
    def tag_sort(self) -> str:
        """How the Tags tab orders the tags: ``"name"`` (A to Z) or ``"used"`` (most photos first)."""
        value = str(self._settings.value(_KEY_TAG_SORT, "name") or "name")
        return value if value in TAG_SORTS else "name"

    def set_tag_sort(self, order: str) -> None:
        if order not in TAG_SORTS or order == self.tag_sort:
            return
        self._settings.setValue(_KEY_TAG_SORT, order)
        self.tagSortChanged.emit()

    @staticmethod
    def _clamp_folder_panel_width(value) -> int:
        try:
            width = int(value)
        except (TypeError, ValueError):
            width = theme.FOLDER_PANEL_W
        return max(theme.FOLDER_PANEL_W_MIN, min(theme.FOLDER_PANEL_W_MAX, width))

    @property
    def folder_panel_width(self) -> int:
        return self._folder_panel_width

    def set_folder_panel_width(self, width: int) -> None:
        """The user dragged the edge of the folder panel; the width is kept for the next start."""
        width = self._clamp_folder_panel_width(width)
        if width == self._folder_panel_width:
            return
        self._folder_panel_width = width
        self._settings.setValue(_KEY_FOLDER_PANEL_W, width)
        self.folderPanelWidthChanged.emit(width)

    def set_person_scope(self, scope: str) -> None:
        if scope not in PERSON_SCOPES or scope == self._person_scope:
            return
        self._person_scope = scope
        self._settings.setValue(_KEY_PERSON_SCOPE, scope)
        if self._person is not None:
            self.personChanged.emit()
        if self._tags:
            self.tagsShownChanged.emit()

    def set_person_check_only(self, on: bool) -> None:
        if bool(on) != self._person_check_only:
            self._person_check_only = bool(on)
            if self._person is not None:
                self.personChanged.emit()

    def people_scan_pref(self) -> str:
        """What the user last asked of the look for faces: "" (never started), "on" or "paused"."""
        value = str(self._settings.value(_KEY_PEOPLE_SCAN, "") or "")
        return value if value in ("on", "paused") else ""

    def set_people_scan_pref(self, value: str) -> None:
        self._settings.setValue(_KEY_PEOPLE_SCAN, value)

    # ---- view options ----------------------------------------------------
    @property
    def include_subfolders(self) -> bool:
        return self._include_subfolders

    def set_include_subfolders(self, on: bool) -> None:
        if on == self._include_subfolders:
            return
        self._include_subfolders = on
        self._settings.setValue(_KEY_SUBFOLDERS, on)
        self.includeSubfoldersChanged.emit(on)

    @property
    def search(self) -> str:
        return self._search

    def set_search(self, text: str) -> None:
        if text == self._search:
            return
        self._search = text
        self.searchChanged.emit(text)

    # ---- sorting, thumbnail size, selection ------------------------------
    @property
    def sort_key(self) -> str:
        return self._sort_key

    @property
    def sort_descending(self) -> bool:
        return self._sort_descending

    def set_sort(self, key: str | None = None, descending: bool | None = None) -> None:
        key = self._sort_key if key is None else key
        descending = self._sort_descending if descending is None else descending
        if key not in SORT_KEYS:
            raise ValueError(f"unknown sort key {key!r}")
        if (key, descending) == (self._sort_key, self._sort_descending):
            return
        self._sort_key, self._sort_descending = key, descending
        self._settings.setValue(_KEY_SORT_KEY, key)
        self._settings.setValue(_KEY_SORT_DESC, descending)
        self.sortChanged.emit()

    @property
    def thumbnail_size(self) -> int:
        return self._thumb_size

    def set_thumbnail_size(self, size: int) -> None:
        size = max(theme.THUMB_MIN, min(theme.THUMB_MAX, int(size)))
        if size == self._thumb_size:
            return
        self._thumb_size = size
        self._settings.setValue(_KEY_THUMB_SIZE, size)
        self.thumbnailSizeChanged.emit(size)

    @property
    def selection(self) -> list[Path]:
        return list(self._selection)

    def set_selection(self, paths: list[Path]) -> None:
        paths = list(paths)
        if paths == self._selection:
            return
        self._selection = paths
        self.selectionChanged.emit()

    # ---- cut photos (Ctrl+X, then Paste into a folder) -----------------------
    @property
    def cut_paths(self) -> list[Path]:
        """The photos waiting to be moved; they stay where they are until pasted."""
        return list(self._cut)

    def is_cut(self, path: Path) -> bool:
        return path in self._cut_set

    def set_cut(self, paths: list[Path]) -> None:
        """Cutting again replaces the cut; an empty list cancels it. Cutting photos drops a cut folder."""
        paths = list(dict.fromkeys(Path(p) for p in paths))
        dropped = bool(paths) and self._cut_folder is not None
        if dropped:
            self._cut_folder = None
        if paths == self._cut and not dropped:
            return
        self._cut = paths
        self._cut_set = set(paths)
        self.cutChanged.emit()

    @property
    def cut_folder(self) -> Path | None:
        """The folder waiting to be moved by Paste; it stays where it is until then."""
        return self._cut_folder

    def set_cut_folder(self, folder: Path | None) -> None:
        """Cutting a folder replaces any cut (of photos or another folder); None cancels the folder cut."""
        folder = Path(folder) if folder is not None else None
        dropped = folder is not None and bool(self._cut)
        if dropped:
            self._cut, self._cut_set = [], set()
        if folder == self._cut_folder and not dropped:
            return
        self._cut_folder = folder
        self.cutChanged.emit()

    # ---- single photo view -------------------------------------------------
    @property
    def view_mode(self) -> str:
        return self._view_mode

    @property
    def current_photo(self) -> Path | None:
        return self._current

    @property
    def zoom_mode(self) -> str:
        return self._zoom

    @property
    def zoom_scale(self) -> float | None:
        """Device px per image px of the picture as shown; None while Fit / Fill are not known yet."""
        if self._zoom == "fit":
            return self._fit_scale
        if self._zoom == "fill":
            return self._fill_scale
        return self._zoom_scale

    @property
    def fit_scale(self) -> float | None:
        return self._fit_scale

    @property
    def full_view(self) -> bool:
        return self._full_view

    @property
    def show_before(self) -> bool:
        return self._show_before

    @property
    def edit_panel_open(self) -> bool:
        """Whether the right side shows a panel (Edit, Effects or Presets, see :attr:`side_panel`)."""
        return self._edit_panel_open

    @property
    def side_panel(self) -> str:
        """The panel shown while :attr:`edit_panel_open`: "edit", "effects" or "presets"."""
        return self._side_panel

    @property
    def crop_mode(self) -> bool:
        return self._crop_mode

    @property
    def remove_mode(self) -> bool:
        return self._remove_mode

    @property
    def people_mode(self) -> bool:
        return self._people_mode

    @property
    def face_marking(self) -> bool:
        """True while the People tool waits for the user to drag a frame around a face it missed."""
        return self._face_marking

    def set_face_marking(self, on: bool) -> None:
        on = bool(on) and self._people_mode
        if on != self._face_marking:
            self._face_marking = on
            self.faceMarkingChanged.emit(on)

    @property
    def active_face(self) -> int | None:
        """The id of the face the pointer is on, in the People panel or on the photo; None for none."""
        return self._active_face

    def set_active_face(self, face_id: int | None) -> None:
        if face_id != self._active_face:
            self._active_face = face_id
            self.activeFaceChanged.emit()

    def request_name_face(self, face_id: int) -> None:
        """Ask for the name field of this face to open (a click on its row in the People panel)."""
        if self._people_mode:
            self.nameFaceRequested.emit(int(face_id))

    @property
    def spot_outlines(self) -> bool:
        """Whether the Remove tool draws the outlines of the spots."""
        return self._spot_outlines

    @property
    def visualize_spots(self) -> bool:
        """Whether the Remove tool shows the black-and-white view that makes dust stand out."""
        return self._visualize_spots

    @property
    def visualize_threshold(self) -> int:
        """1..100; higher shows more."""
        return self._visualize_threshold

    def open_photo(self, path: Path) -> None:
        """Show ``path`` in single view (switching to it from the grid, or stepping to another photo)."""
        path = Path(path)
        self.set_page("library")
        mode_changed = self._view_mode != "single"
        photo_changed = path != self._current
        self._view_mode = "single"
        self._current = path
        if photo_changed:
            self._set_zoom("fit")
            self._set_show_before(False)
            self._fit_scale = self._fill_scale = None  # the view reports the new photo's
        if mode_changed:
            self.viewModeChanged.emit("single")
        if photo_changed:
            self.currentPhotoChanged.emit(path)
        self.set_selection([path])

    set_current_photo = open_photo

    def show_grid(self) -> None:
        """Leave single view; the photo that was shown stays selected."""
        if self._view_mode == "grid":
            return
        self._view_mode = "grid"
        self._current = None
        self._set_zoom("fit")
        self._set_show_before(False)
        self.set_full_view(False)
        was_cropping, self._crop_mode = self._crop_mode, False
        was_removing, self._remove_mode = self._remove_mode, False
        was_naming, self._people_mode = self._people_mode, False
        self.viewModeChanged.emit("grid")
        if was_cropping:
            self.cropModeChanged.emit(False)
        if was_removing:
            self.removeModeChanged.emit(False)
        if was_naming:
            self._active_face = None
            if self._face_marking:
                self._face_marking = False
                self.faceMarkingChanged.emit(False)
            self.peopleModeChanged.emit(False)
        self.currentPhotoChanged.emit(None)

    def set_zoom_mode(self, mode: str) -> None:
        """Fit, Fill, or "100" for the scale 1.0."""
        if mode == "100":
            self.set_zoom_scale(1.0)
            return
        if mode not in ("fit", "fill"):
            raise ValueError(f"unknown zoom mode {mode!r}")
        if self._crop_mode and mode != "fit":
            return  # the crop tool always shows the whole photo
        self._set_zoom(mode)

    def set_zoom_scale(self, scale: float) -> None:
        """Zoom to ``scale`` (1.0 = 100 %), kept between 25 % (or Fit, if lower) and 800 %. A scale
        that is the fitted one is Fit."""
        if self._crop_mode:
            return
        scale = zoommod.clamp(float(scale), self._fit_scale)
        if zoommod.is_fit(scale, self._fit_scale):
            self._set_zoom("fit")
        else:
            self._set_zoom("scale", scale)

    def zoom_in(self) -> None:
        self.set_zoom_scale(zoommod.step(self.zoom_scale or 1.0, up=True))

    def zoom_out(self) -> None:
        self.set_zoom_scale(zoommod.step(self.zoom_scale or 1.0, up=False))

    def toggle_zoom(self) -> None:
        """A click on the photo: Fit, or back to the last other zoom (100 % at first)."""
        if self._zoom != "fit":
            self.set_zoom_mode("fit")
        elif self._last_zoom[0] == "fill":
            self.set_zoom_mode("fill")
        else:
            self.set_zoom_scale(self._last_zoom[1])

    def set_zoom_limits(self, fit: float, fill: float) -> None:
        """The photo view reports what Fit and Fill come to for its size and photo."""
        if (fit, fill) != (self._fit_scale, self._fill_scale):
            self._fit_scale, self._fill_scale = fit, fill
            self.zoomLimitsChanged.emit()

    def _set_zoom(self, mode: str, scale: float | None = None) -> None:
        if mode == "scale" and scale is not None:
            changed = mode != self._zoom or abs(scale - self._zoom_scale) > 1e-9
            self._zoom_scale = scale
        else:
            changed = mode != self._zoom
        self._zoom = mode
        if mode != "fit":
            self._last_zoom = (mode, self._zoom_scale)
        if changed:
            self.zoomModeChanged.emit(mode)

    def set_full_view(self, on: bool) -> None:
        """F: show the photo alone in the window. Only in single view; it closes the crop and Remove tools,
        whose panels it hides."""
        on = bool(on) and self._view_mode == "single"
        if on == self._full_view:
            return
        if on:
            self.set_crop_mode(False)
            self.set_remove_mode(False)
            self.set_people_mode(False)
        self._full_view = on
        self.fullViewChanged.emit(on)

    def set_show_before(self, on: bool) -> None:
        self._set_show_before(bool(on))

    def _set_show_before(self, on: bool) -> None:
        if on != self._show_before:
            self._show_before = on
            self.showBeforeChanged.emit(on)

    def set_crop_mode(self, on: bool) -> None:
        """Open or close the crop tool. It needs a photo in single view and always shows it fitted."""
        on = bool(on) and self._view_mode == "single"
        if on == self._crop_mode:
            return
        if on:
            self.set_remove_mode(False)  # one tool at a time
            self.set_people_mode(False)
            self.set_full_view(False)
        self._crop_mode = on
        if on:
            self._set_zoom("fit")
            self._set_show_before(False)
        self.cropModeChanged.emit(on)

    def set_remove_mode(self, on: bool) -> None:
        """Open or close the Remove tool (Remove, Heal, Clone). It needs a photo in single view."""
        on = bool(on) and self._view_mode == "single"
        if on == self._remove_mode:
            return
        if on:
            self.set_crop_mode(False)  # one tool at a time
            self.set_people_mode(False)
            self.set_full_view(False)
            self._set_show_before(False)
        self._remove_mode = on
        self.removeModeChanged.emit(on)

    def set_people_mode(self, on: bool) -> None:
        """Open or close the People tool (frames around the faces, to name them). It needs a photo in
        single view."""
        on = bool(on) and self._view_mode == "single"
        if on == self._people_mode:
            return
        if on:
            self.set_crop_mode(False)  # one tool at a time
            self.set_remove_mode(False)
            self.set_full_view(False)
            self._set_show_before(False)
        self._people_mode = on
        if not on:
            self.set_face_marking(False)
            self.set_active_face(None)
        self.peopleModeChanged.emit(on)

    def set_spot_outlines(self, on: bool) -> None:
        if bool(on) != self._spot_outlines:
            self._spot_outlines = bool(on)
            self.spotViewChanged.emit()

    def set_visualize_spots(self, on: bool) -> None:
        if bool(on) != self._visualize_spots:
            self._visualize_spots = bool(on)
            self.spotViewChanged.emit()

    def set_visualize_threshold(self, value: int) -> None:
        value = int(min(100, max(1, value)))
        if value != self._visualize_threshold:
            self._visualize_threshold = value
            self.spotViewChanged.emit()

    def set_edit_panel_open(self, on: bool) -> None:
        if on == self._edit_panel_open:
            return
        self._edit_panel_open = on
        self._settings.setValue(_KEY_EDIT_PANEL, on)
        self.editPanelChanged.emit(on)

    def set_side_panel(self, panel: str) -> None:
        if panel not in SIDE_PANELS or panel == self._side_panel:
            return
        self._side_panel = panel
        self._settings.setValue(_KEY_SIDE_PANEL, panel)
        self.sidePanelChanged.emit(panel)
