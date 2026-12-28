"""The thumbnail grid: a model over the catalog, a loader that decodes off-thread, a painting delegate."""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QMimeData,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDrag,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QKeySequence,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QWidget,
)

from .. import theme
from ..catalog import PhotoCatalog
from ..core import cloud
from ..core.library import PhotoInfo
from ..core.sidecar import load_edits
from ..core.thumbnails import ensure_thumbnail
from ..editing import EditSession
from ..state import AppState
from .icons import icon
from .widgets import REVEAL_TEXT

_SLACK = 2
PHOTO_ROLE = Qt.ItemDataRole.UserRole + 1
PHOTOS_MIME = "application/x-fotothiki-photos"  # what a drag from the grid carries (and the folder panel accepts)


def photos_from_mime(mime) -> list[Path]:
    """The photos a drag from the grid carries; empty for anything else (an outside file drop, say)."""
    if mime is None or not mime.hasFormat(PHOTOS_MIME):
        return []
    text = bytes(mime.data(PHOTOS_MIME)).decode("utf-8", "replace")
    return [Path(line) for line in text.split("\n") if line]


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------
class _LoadTask(QRunnable):
    def __init__(self, loader: ThumbnailLoader, photo: PhotoInfo):
        super().__init__()
        self.setAutoDelete(True)
        self._loader = loader
        self._photo = photo

    def run(self) -> None:
        loader, photo = self._loader, self._photo
        if not loader._claim(photo.path):  # cancelled while queued
            return
        image: QImage | None = None
        try:
            thumb = ensure_thumbnail(photo.path, photo.mtime_ns, photo.size, load_edits(photo.path))
            loaded = QImage(str(thumb))
            if not loaded.isNull():
                image = loaded.convertToFormat(QImage.Format.Format_RGB32)
        except Exception:
            image = None
        try:
            loader._done.emit(photo.path, image)
        except RuntimeError:  # loader deleted during shutdown
            pass


class ThumbnailLoader(QObject):
    """Decodes thumbnails on its own thread pool and keeps a bounded in-memory cache."""

    loaded = Signal(object, QImage)  # path, image
    failed = Signal(object)  # path
    _done = Signal(object, object)  # path, QImage | None (worker -> GUI thread)

    def __init__(self, parent: QObject | None = None, max_entries: int = theme.THUMB_CACHE_ENTRIES):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(2, (os.cpu_count() or 2) - 1))
        self._max = max_entries
        self._pixmaps: OrderedDict[Path, QPixmap] = OrderedDict()
        self._failed: set[Path] = set()
        self._pending: set[Path] = set()  # queued, not yet started
        self._running: set[Path] = set()  # started, not yet delivered
        self._rerun: dict[Path, PhotoInfo] = {}  # edits changed while the photo was being decoded
        self._lock = threading.Lock()
        self._priority = 0
        self._closed = False
        self._done.connect(self._on_done)

    # ---- queries ---------------------------------------------------------
    def pixmap(self, path: Path) -> QPixmap | None:
        pix = self._pixmaps.get(path)
        if pix is not None:
            self._pixmaps.move_to_end(path)
        return pix

    def has_failed(self, path: Path) -> bool:
        return path in self._failed

    def idle(self) -> bool:
        with self._lock:
            return not self._pending and not self._running

    # ---- requests --------------------------------------------------------
    def request(self, photo: PhotoInfo) -> None:
        path = photo.path
        if self._closed or path in self._pixmaps or path in self._failed:
            return
        with self._lock:
            if path in self._pending or path in self._running:
                return
            self._pending.add(path)
            self._priority += 1
            priority = self._priority  # newest first: what is on screen now beats what scrolled past
        self._pool.start(_LoadTask(self, photo), priority)

    def refresh(self, photo: PhotoInfo) -> None:
        """Re-render ``photo``'s thumbnail (its edits changed). The old pixmap stays until the new one arrives."""
        path = photo.path
        if self._closed or (path not in self._pixmaps and path not in self._failed
                            and not self._is_running(path)):
            return  # never requested: it will pick the edits up when it is
        self._failed.discard(path)
        with self._lock:
            if path in self._pending:
                return  # the queued task reads the sidecar when it starts
            if path in self._running:
                self._rerun[path] = photo
                return
            self._pending.add(path)
            self._priority += 1
            priority = self._priority
        self._pool.start(_LoadTask(self, photo), priority)

    def _is_running(self, path: Path) -> bool:
        with self._lock:
            return path in self._running or path in self._pending

    def retain(self, keep: set[Path]) -> None:
        """Cancel queued requests for photos that are no longer wanted."""
        with self._lock:
            self._pending &= keep

    def _claim(self, path: Path) -> bool:
        with self._lock:
            if path not in self._pending:
                return False
            self._pending.discard(path)
            self._running.add(path)
            return True

    def _on_done(self, path: Path, image: QImage | None) -> None:
        with self._lock:
            self._running.discard(path)
        if self._closed:
            return
        if image is None:
            self._failed.add(path)
            self.failed.emit(path)
        else:
            self._pixmaps[path] = QPixmap.fromImage(image)
            while len(self._pixmaps) > self._max:
                self._pixmaps.popitem(last=False)
            self.loaded.emit(path, image)
        again = self._rerun.pop(path, None)
        if again is not None:
            self.refresh(again)

    def shutdown(self) -> None:
        """Cancel queued work and wait for running workers."""
        self._closed = True
        with self._lock:
            self._pending.clear()
        self._pool.clear()
        self._pool.waitForDone()


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
class PhotoListModel(QAbstractListModel):
    def __init__(self, catalog: PhotoCatalog, loader: ThumbnailLoader, parent: QObject | None = None):
        super().__init__(parent)
        self._catalog = catalog
        self._photos: list[PhotoInfo] = []
        self._rows: dict[Path, int] = {}
        catalog.changed.connect(self._reload)
        loader.loaded.connect(self._on_loaded)
        loader.failed.connect(self._on_loaded)
        self._reload()

    def _reload(self) -> None:
        self.beginResetModel()
        self._photos = list(self._catalog.photos)
        self._rows = {p.path: i for i, p in enumerate(self._photos)}
        self.endResetModel()

    def _on_loaded(self, path: Path, *_rest) -> None:
        row = self._rows.get(path)
        if row is not None:
            index = self.index(row)
            self.dataChanged.emit(index, index)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._photos)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._photos):
            return None
        photo = self._photos[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return photo.stem
        if role == PHOTO_ROLE:
            return photo
        return None

    def flags(self, index: QModelIndex):
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else flags

    def photo(self, row: int) -> PhotoInfo:
        return self._photos[row]

    def row_of(self, path: Path) -> int | None:
        return self._rows.get(path)

    def paths(self) -> list[Path]:
        return [p.path for p in self._photos]


# ---------------------------------------------------------------------------
# Delegate
# ---------------------------------------------------------------------------
class PhotoDelegate(QStyledItemDelegate):
    def __init__(self, loader: ThumbnailLoader, parent: QObject | None = None, state: AppState | None = None,
                 catalog: PhotoCatalog | None = None, tags=None):
        super().__init__(parent)
        self._loader = loader
        self._tags = tags  # TagManager | None: asked which tags a photo has, for the mark on its cell
        self._catalog = catalog  # asked whether a person's photos are listed, and which of them are guesses
        self._check = icon("check", theme.TEXT)
        self._cross = icon("x", theme.TEXT)
        self._state = state  # asked which photos are cut, to draw them dimmed
        self._cell = QSize(theme.THUMB_DEFAULT, round(theme.THUMB_DEFAULT * theme.CELL_ASPECT))
        self._scaled: dict[tuple, QPixmap] = {}
        self._font = QFont()
        self._font.setPixelSize(theme.FONT_CELL_PX)
        self._font.setBold(True)
        self._broken = icon("file-x", theme.TEXT_FAINT)
        self._tag_glyph = icon("tag", theme.TEXT)
        self._mark_font = QFont()
        self._mark_font.setPixelSize(theme.FONT_CELL_PX)

    def set_cell_size(self, size: QSize) -> None:
        self._cell = size
        self._scaled.clear()

    def sizeHint(self, option, index) -> QSize:
        return self._cell

    def is_dimmed(self, path: Path) -> bool:
        """True for a photo that was cut and waits to be pasted."""
        return self._state is not None and self._state.is_cut(path)

    def _scaled_pixmap(self, path: Path, pix: QPixmap, target: QSize, dpr: float) -> QPixmap:
        key = (path, pix.cacheKey(), target.width(), target.height(), dpr)
        scaled = self._scaled.get(key)
        if scaled is None:
            if len(self._scaled) > 1500:
                self._scaled.clear()
            scaled = pix.scaled(round(target.width() * dpr), round(target.height() * dpr),
                                Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(dpr)
            self._scaled[key] = scaled
        return scaled

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        photo: PhotoInfo = index.data(PHOTO_ROLE)
        if photo is None:
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        cell = option.rect.adjusted(0, 0, -theme.CELL_GAP, -theme.CELL_GAP)
        painter.save()
        if self.is_dimmed(photo.path):
            painter.setOpacity(theme.CUT_OPACITY)
        painter.fillRect(cell, QColor(theme.BG_CELL_SELECTED if selected else theme.BG_CELL))

        pad = theme.CELL_PAD
        painter.setFont(self._font)
        painter.setPen(QColor(theme.TEXT_DIM))
        label = QRect(cell.left() + pad, cell.top() + 4, cell.width() - 2 * pad, theme.CELL_LABEL_H - 4)
        metrics = QFontMetrics(self._font)
        # a person's photos show the folder each one is in where the format would be
        right_text = photo.path.parent.name if self.listing_mode() else photo.format
        if cloud.is_cloud(photo.path):
            right_text = "\u2601 " + right_text  # on the storage only: shown from its preview
        fmt_w = metrics.horizontalAdvance(right_text)
        if self.listing_mode() and fmt_w > label.width() // 2:
            fmt_w = label.width() // 2
            right_text = metrics.elidedText(right_text, Qt.TextElideMode.ElideRight, fmt_w)
        painter.drawText(label, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right_text)
        name_rect = label.adjusted(0, 0, -(fmt_w + 8), 0)
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(photo.stem, Qt.TextElideMode.ElideRight, name_rect.width()))

        area = QRect(cell.left() + pad, cell.top() + theme.CELL_LABEL_H + 2,
                     cell.width() - 2 * pad, cell.height() - theme.CELL_LABEL_H - 2 - pad)
        pix = self._loader.pixmap(photo.path)
        if pix is not None:
            self._paint_photo(painter, photo, pix, area, selected)
        elif self._loader.has_failed(photo.path):
            side = theme.BROKEN_ICON_PX
            self._broken.paint(painter, QRect(area.center().x() - side // 2, area.center().y() - side // 2, side, side))
        else:
            self._loader.request(photo)
            height = min(area.width() * 2 // 3, area.height())
            box = QRectF(area.left(), area.center().y() - height / 2, area.width(), height)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_PLACEHOLDER))
            painter.drawRoundedRect(box, theme.RADIUS, theme.RADIUS)
        if self.is_guess(photo.path):
            self._paint_guess_buttons(painter, cell)
        else:
            self._paint_tag_mark(painter, cell, photo.path)
        painter.restore()

    def listing_mode(self) -> bool:
        """True while the photos of a person or a tag are listed: the cells name each photo's folder."""
        return self._catalog is not None and self._catalog.listing

    def person_mode(self) -> bool:
        return self._catalog is not None and self._catalog.person is not None

    def is_guess(self, path: Path) -> bool:
        return self.person_mode() and self._catalog.is_guess(path)

    @staticmethod
    def guess_button_rects(cell_rect: QRect) -> tuple[QRect, QRect]:
        """The ✓ and ✕ buttons of a guessed photo, at the top right corner of the photo area of the cell
        (``cell_rect`` is the cell without its gap)."""
        side, gap, margin, pad = theme.PERSON_GUESS_BTN, theme.PERSON_GUESS_GAP, theme.PERSON_GUESS_MARGIN, theme.CELL_PAD
        top = cell_rect.top() + theme.CELL_LABEL_H + 2 + margin
        right = cell_rect.right() + 1 - pad - margin
        cross = QRect(right - side, top, side, side)
        check = QRect(cross.left() - gap - side, top, side, side)
        return check, cross

    def _paint_guess_buttons(self, painter: QPainter, cell: QRect) -> None:
        painter.setOpacity(1.0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for rect, mark in zip(self.guess_button_rects(cell), (self._check, self._cross)):
            painter.setPen(QPen(QColor(theme.LINE_STRONG), 1))
            painter.setBrush(QColor(theme.BG_FLOAT))
            painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), theme.PERSON_GUESS_RADIUS,
                                    theme.PERSON_GUESS_RADIUS)
            side = theme.PERSON_GUESS_ICON_PX
            mark.paint(painter, QRect(rect.center().x() - side // 2, rect.center().y() - side // 2, side, side))

    @staticmethod
    def _photo_area(cell: QRect) -> QRect:
        pad = theme.CELL_PAD
        return QRect(cell.left() + pad, cell.top() + theme.CELL_LABEL_H + 2,
                     cell.width() - 2 * pad, cell.height() - theme.CELL_LABEL_H - 2 - pad)

    @staticmethod
    def _photo_target(pix: QPixmap, area: QRect) -> QRect:
        """Where the picture is drawn inside the photo area of a cell."""
        ratio = pix.width() / max(1, pix.height())
        width = area.width()
        height = round(width / ratio)
        if height > area.height():
            height = area.height()
            width = round(height * ratio)
        return QRect(area.center().x() - width // 2, area.center().y() - height // 2, width, height)

    # ---- tags: the small mark at the top right corner of the photo --------------------------------
    def tag_mark_rect(self, cell: QRect, path: Path) -> QRect | None:
        """The mark of a tagged photo (``cell`` is the cell without its gap); None for a photo without tags and
        for a guessed one, whose corner holds the ✓ and ✕ buttons."""
        if self._tags is None or self.is_guess(path):
            return None
        count = len(self._tags.photo_tags(path))
        if not count:
            return None
        pix = self._loader.pixmap(path)
        area = self._photo_area(cell)
        target = self._photo_target(pix, area) if pix is not None and not pix.isNull() else area
        left, right = theme.TAG_MARK_PAD
        width = left + theme.TAG_MARK_ICON_PX + theme.TAG_MARK_GAP + QFontMetrics(self._mark_font).horizontalAdvance(
            str(count)) + right
        margin = theme.TAG_MARK_MARGIN
        return QRect(target.right() + 1 - margin - width, target.top() + margin, width, theme.TAG_MARK_H)

    def _paint_tag_mark(self, painter: QPainter, cell: QRect, path: Path) -> None:
        rect = self.tag_mark_rect(cell, path)
        if rect is None:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor(theme.BG_FLOAT)
        fill.setAlpha(theme.TAG_MARK_ALPHA)
        painter.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), theme.TAG_MARK_RADIUS, theme.TAG_MARK_RADIUS)
        side = theme.TAG_MARK_ICON_PX
        left = rect.left() + theme.TAG_MARK_PAD[0]
        self._tag_glyph.paint(painter, QRect(left, rect.center().y() - side // 2 + 1, side, side))
        painter.setFont(self._mark_font)
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(QRect(left + side + theme.TAG_MARK_GAP, rect.top(), rect.right() - left, rect.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                         str(len(self._tags.photo_tags(path))))

    def helpEvent(self, event, view, option, index) -> bool:
        """The tooltip of the tag mark lists the tags."""
        photo = index.data(PHOTO_ROLE) if index.isValid() else None
        if event is not None and event.type() == QEvent.Type.ToolTip and photo is not None and self._tags is not None:
            cell = option.rect.adjusted(0, 0, -theme.CELL_GAP, -theme.CELL_GAP)
            rect = self.tag_mark_rect(cell, photo.path)
            if rect is not None and rect.contains(event.pos()):
                QToolTip.showText(event.globalPos(), "\n".join(self._tags.photo_tags(photo.path)), view)
                return True
        return super().helpEvent(event, view, option, index)

    def _paint_photo(self, painter: QPainter, photo: PhotoInfo, pix: QPixmap, area: QRect, selected: bool) -> None:
        target = self._photo_target(pix, area)
        dpr = painter.device().devicePixelRatioF()
        painter.drawPixmap(target.topLeft(), self._scaled_pixmap(photo.path, pix, target.size(), dpr))
        if selected:
            w = theme.PHOTO_OUTLINE_W
            painter.setPen(QPen(QColor(theme.ACCENT), w))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(target).adjusted(-w / 2, -w / 2, w / 2, w / 2))


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------
class PhotoGrid(QListView):
    exportRequested = Signal()  # "Export…" in the context menu: act on the selection
    shareRequested = Signal()  # "Share as gallery…" in the context menu: act on the selection
    applyPresetRequested = Signal()  # "Apply preset…" in the context menu: act on the selection
    autoStraightenRequested = Signal()  # "Auto straighten" in the context menu: act on the selection
    panoramaRequested = Signal()  # "Merge N photos into a panorama…" in the context menu: act on the selection
    trashRequested = Signal()  # "Move to Trash…" in the context menu: act on the selection
    cutRequested = Signal()  # "Cut" in the context menu: act on the selection
    moveToNewFolderRequested = Signal()  # "Move to new folder…" in the context menu: act on the selection
    renameRequested = Signal()  # "Rename…" in the context menu: act on the (one) selected photo
    tagsRequested = Signal()  # "Tags…" in the context menu: open the tag box for the selection
    removeTagRequested = Signal(str)  # "Remove tag “…”" in the context menu: take that tag off the selection

    def __init__(self, state: AppState, catalog: PhotoCatalog, session: EditSession | None = None,
                 parent: QWidget | None = None, people=None, tags=None):
        super().__init__(parent)
        self._state = state
        self._catalog = catalog
        self._people = people  # PeopleManager | None
        self._tags = tags  # TagManager | None
        self.loader = ThumbnailLoader(self)
        self._model = PhotoListModel(catalog, self.loader, self)
        self._delegate = PhotoDelegate(self.loader, self, state, catalog, tags)
        self._margins = (0, 0)
        self._columns = 1
        self._syncing = False
        self._carry: list[Path] = []  # selection to restore once a pending scan finishes

        self.setModel(self._model)
        self.setItemDelegate(self._delegate)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setSpacing(0)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # a drag starts on a selected photo and carries the whole selection; a press elsewhere is a rubber band
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setStyleSheet(f"QListView {{ background: {theme.BG_CONTENT}; }}")
        self.verticalScrollBar().setSingleStep(48)

        self.selectionModel().selectionChanged.connect(self._on_view_selection)
        self._model.modelAboutToBeReset.connect(self._before_reset)
        self._model.modelReset.connect(self._after_reset)
        self.doubleClicked.connect(self._activate)
        self.customContextMenuRequested.connect(self._context_menu)
        self.verticalScrollBar().valueChanged.connect(self._prune_loader)
        state.thumbnailSizeChanged.connect(lambda _s: self._relayout())
        state.selectionChanged.connect(self._on_state_selection)
        state.cutChanged.connect(self.viewport().update)
        state.viewModeChanged.connect(self._on_view_mode)
        if tags is not None:
            tags.changed.connect(self.viewport().update)
        if session is not None:
            session.editsSaved.connect(self._on_edits_saved)

    # ---- a person's photos: the buttons on a guess -------------------------------------------------
    def guess_button_rects(self, index) -> tuple[QRect, QRect] | None:
        """The ✓ and ✕ of the guessed photo at ``index`` or row number ``index``, in viewport coordinates;
        None for any other photo."""
        if isinstance(index, int):
            index = self._model.index(index)
        if not index.isValid():
            return None
        photo = index.data(PHOTO_ROLE)
        if photo is None or not self._delegate.is_guess(photo.path):
            return None
        cell = self.visualRect(index).adjusted(0, 0, -theme.CELL_GAP, -theme.CELL_GAP)
        return self._delegate.guess_button_rects(cell)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._people is not None:
            index = self.indexAt(event.position().toPoint())
            rects = self.guess_button_rects(index) if index.isValid() else None
            person = self._catalog.person
            if rects is not None and person is not None:
                path = index.data(PHOTO_ROLE).path
                pos = event.position().toPoint()
                if rects[0].contains(pos):
                    self._people.confirm_photos([path], person)
                    event.accept()
                    return
                if rects[1].contains(pos):
                    self._people.reject_photos([path], person)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def _on_edits_saved(self, path: Path) -> None:
        row = self._model.row_of(path)
        if row is not None:
            self.loader.refresh(self._model.photo(row))

    def _on_view_mode(self, mode: str) -> None:
        if mode == "grid":
            QTimer.singleShot(0, self._scroll_to_selection)

    def _scroll_to_selection(self) -> None:
        rows = [self._model.row_of(p) for p in self._state.selection]
        rows = [r for r in rows if r is not None]
        if rows:
            self.scrollTo(self._model.index(rows[0]), QAbstractItemView.ScrollHint.EnsureVisible)

    # ---- geometry ----------------------------------------------------------
    def available_width(self) -> int:
        """The width the cells are laid out in: the inside of the grid less a vertical scrollbar, whether
        or not one shows. If the cells grew when the scrollbar hides, a folder whose rows only just fit
        would show and hide the scrollbar forever (the grid flickered)."""
        return max(1, self.width() - 2 * self.frameWidth() - self._bar_width())

    def _bar_width(self) -> int:
        bar = self.verticalScrollBar()
        return bar.width() if bar.isVisible() else bar.sizeHint().width()

    def column_count(self) -> int:
        return self._columns

    def cell_size(self) -> QSize:
        return self._delegate.sizeHint(None, None)

    def _relayout(self) -> None:
        avail = self.available_width()
        columns = max(1, avail // self._state.thumbnail_size)
        # Qt wraps a row when it has no spare pixel, so keep SLACK px of room in the viewport and
        # spread the remaining few px as side margins (same colour as the gaps, so no visible strip).
        cell_w = max(1, (avail - _SLACK) // columns)
        # the margins too are worked out as if the scrollbar were there, so they stay put when it shows or hides
        spare = max(0, avail - cell_w * columns - _SLACK)
        margins = (spare // 2, spare - spare // 2)
        if margins != self._margins:
            self._margins = margins
            self.setViewportMargins(margins[0], 0, margins[1], 0)
        self._columns = columns
        size = QSize(cell_w, round(cell_w * theme.CELL_ASPECT))
        if size != self._delegate.sizeHint(None, None) or self.gridSize() != size:
            self._delegate.set_cell_size(size)
            self.setGridSize(size)
            self.doItemsLayout()
        self.viewport().update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    # ---- selection ----------------------------------------------------------
    def _selected_paths(self) -> list[Path]:
        rows = sorted(i.row() for i in self.selectionModel().selectedIndexes())
        return [self._model.photo(r).path for r in rows]

    def _on_view_selection(self, *_args) -> None:
        if not self._syncing:
            self._state.set_selection(self._selected_paths())

    def _on_state_selection(self) -> None:
        """Keep the view in step when something else changes the selection (e.g. folder change)."""
        if self._syncing or self._state.selection == self._selected_paths():
            return
        self._apply_selection(self._state.selection)

    def _apply_selection(self, paths: list[Path]) -> None:
        self._syncing = True
        try:
            selection = QItemSelection()
            for path in paths:
                row = self._model.row_of(path)
                if row is not None:
                    index = self._model.index(row)
                    selection.select(index, index)
            self.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        finally:
            self._syncing = False

    def _before_reset(self) -> None:
        # While a rescan is pending the list is momentarily empty; remember what was selected until it lands.
        self._carry = self._carry or self._state.selection

    def _after_reset(self) -> None:
        if self._catalog.loading:
            self._relayout()
            return
        wanted, self._carry = self._carry, []
        self._apply_selection(wanted)
        self._state.set_selection(self._selected_paths())
        self._relayout()

    # ---- activation, menu, loader hints --------------------------------------
    def _activate(self, index: QModelIndex) -> None:
        photo = index.data(PHOTO_ROLE)
        if photo is not None:
            self._state.photoActivated.emit(photo.path)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self._activate(self.currentIndex())
            return
        super().keyPressEvent(event)

    def _context_menu(self, pos: QPoint) -> None:
        index = self.indexAt(pos)
        if not index.isValid():
            return
        if not self.selectionModel().isSelected(index):
            self.setCurrentIndex(index)
        menu = self.build_context_menu(index)
        menu.exec(self.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def build_context_menu(self, index: QModelIndex) -> QMenu:
        """The menu for a right-click on ``index``; its actions are named ``straighten``, ``apply_preset``, ``panorama`` (two or more photos selected), ``export``, ``share``, ``reveal``, ``rename``, ``cut``, ``move_new`` and ``trash``."""
        photo: PhotoInfo = index.data(PHOTO_ROLE)
        menu = QMenu(self)
        straighten = menu.addAction("Auto straighten")
        straighten.setObjectName("straighten")
        straighten.triggered.connect(self.autoStraightenRequested)
        preset = menu.addAction("Apply preset…")
        preset.setObjectName("apply_preset")
        preset.triggered.connect(self.applyPresetRequested)
        if len(self._state.selection) >= 2:
            merge = menu.addAction(f"Merge {len(self._state.selection)} photos into a panorama…")
            merge.setObjectName("panorama")
            merge.triggered.connect(self.panoramaRequested)
        menu.addSeparator()
        export = menu.addAction("Export…")
        export.setObjectName("export")
        export.triggered.connect(self.exportRequested)
        share = menu.addAction("Share as gallery…")
        share.setObjectName("share")
        share.triggered.connect(self.shareRequested)
        if self._tags is not None:
            tag_item = menu.addAction("Tags…\tT")
            tag_item.setObjectName("tags")
            tag_item.triggered.connect(self.tagsRequested)
            for name in self._catalog.tags:  # while a tag's photos are shown: for the ones that got it by mistake
                remove_tag = menu.addAction(f"Remove tag “{name}”")
                remove_tag.setObjectName("remove_tag")
                remove_tag.triggered.connect(lambda _checked=False, n=name: self.removeTagRequested.emit(n))
        reveal = menu.addAction(REVEAL_TEXT)
        reveal.setObjectName("reveal")
        reveal.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(photo.path.parent))))
        person = self._catalog.person
        if self._catalog.listing:
            show_folder = menu.addAction("Show in its folder")
            show_folder.setObjectName("show_folder")
            show_folder.triggered.connect(lambda: self._show_in_folder(photo))
        menu.addSeparator()
        rename = menu.addAction("Rename…\tF2")
        rename.setObjectName("rename")
        rename.setEnabled(len(self._state.selection) <= 1)
        rename.triggered.connect(self.renameRequested)
        count = max(1, len(self._state.selection))
        if person is not None and self._people is not None:
            menu.addSeparator()
            not_person = menu.addAction(f"This is not {person}")
            not_person.setObjectName("not_person")
            not_person.triggered.connect(lambda: self._people.reject_photos(list(self._state.selection), person))
            menu.addSeparator()
        cut = menu.addAction(("Cut" if count == 1 else f"Cut {count} photos")
                             + "\t" + QKeySequence(QKeySequence.StandardKey.Cut).toString(
                                 QKeySequence.SequenceFormat.NativeText))
        cut.setObjectName("cut")
        cut.triggered.connect(self.cutRequested)
        move_new = menu.addAction("Move to new folder…" if count == 1 else f"Move {count} photos to new folder…")
        move_new.setObjectName("move_new")
        move_new.triggered.connect(self.moveToNewFolderRequested)
        trash = menu.addAction("Move to Trash…")
        trash.setObjectName("trash")
        trash.triggered.connect(self.trashRequested)
        return menu

    def tag_box_anchor(self):
        """Where T opens the tag box: beside the first selected cell in view, else the middle of the grid.
        (a global point and the corner of the box that sits on it)"""
        port = self.viewport().rect()
        for path in self._state.selection:
            row = self._model.row_of(path)
            if row is None:
                continue
            rect = self.visualRect(self._model.index(row)).adjusted(0, 0, -theme.CELL_GAP, -theme.CELL_GAP)
            if port.intersects(rect):
                return self.viewport().mapToGlobal(QPoint(rect.right() + theme.TAG_BOX_GAP, max(rect.top(), 0))), "tl"
        return self.mapToGlobal(self.rect().center()), "c"

    def _show_in_folder(self, photo: PhotoInfo) -> None:
        self._state.open_folder(photo.path.parent)
        self._state.set_selection([photo.path])

    # ---- drag ---------------------------------------------------------------------------------
    def build_drag(self, paths: list[Path]) -> QDrag:
        """The drag for ``paths``: their file URLs, the private format the folder panel accepts, and a small
        stack of thumbnails with the count."""
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        mime.setData(PHOTOS_MIME, "\n".join(str(p) for p in paths).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        pixmap = self._drag_pixmap(paths)
        drag.setPixmap(pixmap)
        logical = pixmap.deviceIndependentSize()
        drag.setHotSpot(QPoint(round(logical.width() / 2), round(logical.height() / 2)))
        return drag

    def _drag_pixmap(self, paths: list[Path]) -> QPixmap:
        dpr = self.devicePixelRatioF()
        side, step = theme.DRAG_THUMB_PX, theme.DRAG_STACK_OFFSET
        shown = paths[:3]
        extra = step * (len(shown) - 1)
        badge = 22
        width = height = side + extra + badge // 2
        out = QPixmap(round(width * dpr), round(height * dpr))
        out.setDevicePixelRatio(dpr)
        out.fill(Qt.GlobalColor.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, path in reversed(list(enumerate(shown))):  # the first photo on top
            box = QRect(i * step, i * step + badge // 2, side, side)
            painter.fillRect(box, QColor(theme.BG_CELL_SELECTED))
            pix = self.loader.pixmap(path)
            if pix is not None and not pix.isNull():
                scaled = pix.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
                painter.drawPixmap(box.center().x() - scaled.width() // 2, box.center().y() - scaled.height() // 2,
                                   scaled)
            painter.setPen(QPen(QColor(theme.ACCENT), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(box)
        circle = QRect(width - badge, 0, badge, badge)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.ACCENT))
        painter.drawEllipse(circle)
        painter.setPen(QColor(theme.ICON_ACTIVE_FG))
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SMALL_PX)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(len(paths)))
        painter.end()
        return out

    def startDrag(self, supported_actions) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        self.build_drag(paths).exec(Qt.DropAction.MoveAction)

    def _visible_range(self, margin_rows: int = 0) -> tuple[int, int]:
        """Row range (start, stop) of the cells in view, widened by ``margin_rows`` rows each way."""
        height = max(1, self.cell_size().height())
        top = self.verticalScrollBar().value()
        first_row = max(0, top // height - margin_rows)
        # a sliver of a row (under 8 px) does not count as in view
        last_row = (top + max(0, self.viewport().height() - 8)) // height + margin_rows
        return first_row * self._columns, (last_row + 1) * self._columns

    def _visible_paths(self) -> set[Path]:
        start, stop = self._visible_range(margin_rows=1)
        return set(self._model.paths()[start:stop])

    def visible_thumbnails_ready(self) -> bool:
        """True when every cell in view shows its thumbnail (or its failure) and nothing is in flight."""
        start, stop = self._visible_range()
        for path in self._model.paths()[start:stop]:
            if self.loader.pixmap(path) is None and not self.loader.has_failed(path):
                return False
        return self.loader.idle()

    def select_paths(self, paths: list[Path]) -> None:
        self._apply_selection(paths)
        self._state.set_selection(self._selected_paths())

    def _prune_loader(self, *_args) -> None:
        self.loader.retain(self._visible_paths())

    def shutdown(self) -> None:
        self.loader.shutdown()
