"""The strip of thumbnails under the big photo. Shares the grid's model and thumbnail loader."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QAbstractItemView, QListView, QMenu, QStyle, QWidget

from .. import theme
from ..state import AppState
from .photo_grid import PHOTO_ROLE, PhotoDelegate, PhotoListModel, ThumbnailLoader


class _FilmstripDelegate(PhotoDelegate):
    """The grid's cell, with the current photo drawn as 'selected' (lighter cell, white outline)."""

    def __init__(self, loader: ThumbnailLoader, state: AppState, parent=None):
        super().__init__(loader, parent, state)
        self._state = state

    def paint(self, painter, option, index) -> None:
        photo = index.data(PHOTO_ROLE)
        if photo is not None and photo.path == self._state.current_photo:
            option.state |= QStyle.StateFlag.State_Selected
        else:
            option.state &= ~QStyle.StateFlag.State_Selected
        super().paint(painter, option, index)


class Filmstrip(QListView):
    renameRequested = Signal(object)  # Path: "Rename…" in the right-click menu of a thumbnail
    tagsRequested = Signal(object)  # Path: "Tags…" in the right-click menu of a thumbnail

    def __init__(self, state: AppState, model: PhotoListModel, loader: ThumbnailLoader,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._state = state
        self._model = model
        self._delegate = _FilmstripDelegate(loader, state, self)
        cell_h = theme.FILMSTRIP_H - theme.SCROLLBAR_H - 2
        self._delegate.set_cell_size(QSize(theme.FILMSTRIP_CELL_W, cell_h))

        self.setModel(model)
        self.setItemDelegate(self._delegate)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(False)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keys stay with the photo
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setFixedHeight(theme.FILMSTRIP_H)
        self.setStyleSheet(f"QListView {{ background: {theme.BG_APP}; }}")
        self.horizontalScrollBar().setSingleStep(48)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.clicked.connect(self._on_clicked)
        state.currentPhotoChanged.connect(self._on_current)
        state.cutChanged.connect(self.viewport().update)
        model.modelReset.connect(self._scroll_later)

    def _on_clicked(self, index: QModelIndex) -> None:
        photo = index.data(PHOTO_ROLE)
        if photo is not None:
            self._state.set_current_photo(photo.path)

    def _context_menu(self, pos: QPoint) -> None:
        index = self.indexAt(pos)
        if index.isValid():
            menu = self.build_context_menu(index)
            menu.exec(self.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def build_context_menu(self, index: QModelIndex) -> QMenu:
        """The menu for a right-click on ``index``: ``rename`` and ``tags``."""
        photo = index.data(PHOTO_ROLE)
        menu = QMenu(self)
        rename = menu.addAction("Rename…\tF2")
        rename.setObjectName("rename")
        rename.triggered.connect(lambda: self.renameRequested.emit(photo.path))
        tags = menu.addAction("Tags…\tT")
        tags.setObjectName("tags")
        tags.triggered.connect(lambda: self.tagsRequested.emit(photo.path))
        return menu

    def _on_current(self, path: Path | None) -> None:
        self.viewport().update()
        self._scroll_later()

    def _scroll_later(self) -> None:
        QTimer.singleShot(0, self.scroll_to_current)

    def scroll_to_current(self) -> None:
        """Bring the current photo into view, centred when it was out of sight."""
        path = self._state.current_photo
        row = self._model.row_of(path) if path is not None else None
        if row is None:
            return
        index = self._model.index(row)
        if self.isVisible() and not self.viewport().rect().contains(self.visualRect(index)):
            self.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    def visible_thumbnails_ready(self) -> bool:
        """True when every cell in view shows its thumbnail (or its failure) and nothing is in flight."""
        loader = self._delegate._loader
        for row in range(self._model.rowCount()):
            if self.viewport().rect().intersects(self.visualRect(self._model.index(row))):
                path = self._model.photo(row).path
                if loader.pixmap(path) is None and not loader.has_failed(path):
                    return False
        return loader.idle()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._scroll_later()

    def wheelEvent(self, event) -> None:
        delta = (event.pixelDelta().x() or event.angleDelta().x()
                 or event.pixelDelta().y() or event.angleDelta().y())
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - delta)
        event.accept()
