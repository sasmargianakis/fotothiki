"""Rows that take photos dragged from the grid: the folder tree, the favorites and the Tags list share this."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractItemView

from .. import theme
from .photo_grid import photos_from_mime


def paint_drop_row(painter: QPainter, row: QRect) -> None:
    """The folder row under dragged photos: a faint fill and a rounded outline."""
    box = QRectF(row.adjusted(6, 1, -6, -1))
    fill = QColor(theme.ACCENT)
    fill.setAlpha(theme.DROP_FILL_ALPHA)
    painter.setPen(QPen(QColor(theme.ACCENT), theme.DROP_OUTLINE_W))
    painter.setBrush(fill)
    painter.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), theme.RADIUS, theme.RADIUS)


class DropMixin:
    """Accepts photos dragged from the grid (the private format only) onto its rows. ``accepts(photos, key)``
    says whether a row (a folder's Path, a tag's name) is a target; ``dropped(photos, key)`` is called on a drop.
    ``drop_path`` is the row under the pointer while it is a target."""

    def _init_drop(self, accepts: Callable[[list[Path], object], bool],
                   dropped: Callable[[list[Path], object], None]) -> None:
        self._accepts = accepts
        self._dropped = dropped
        self.drop_path: object = None
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setDropIndicatorShown(False)
        self.setAutoScroll(True)

    def _path_at(self, pos):
        raise NotImplementedError

    def _hovering(self, path, pos) -> None:
        """The pointer moved over ``path`` (a row that is a target, or None)."""

    def _set_drop_path(self, path) -> None:
        if path != self.drop_path:
            self.drop_path = path
            self.viewport().update()

    def _target(self, event) -> tuple[list[Path], object]:
        photos = photos_from_mime(event.mimeData())
        path = self._path_at(event.position().toPoint()) if photos else None
        return photos, path if path is not None and self._accepts(photos, path) else None

    def dragEnterEvent(self, event) -> None:
        if photos_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()  # a file dragged in from outside is not ours to move

    def dragMoveEvent(self, event) -> None:
        photos, path = self._target(event)
        self._set_drop_path(path)
        self._hovering(path, event.position().toPoint())
        if hasattr(self, "startAutoScroll"):
            self.startAutoScroll()  # near the top or bottom edge the list scrolls
        if path is None:
            event.ignore()
        else:
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()

    def dragLeaveEvent(self, event) -> None:
        self._set_drop_path(None)
        self._hovering(None, None)
        if hasattr(self, "stopAutoScroll"):
            self.stopAutoScroll()
        event.accept()

    def dropEvent(self, event) -> None:
        photos, path = self._target(event)
        self._set_drop_path(None)
        self._hovering(None, None)
        if hasattr(self, "stopAutoScroll"):
            self.stopAutoScroll()
        if path is None:
            event.ignore()
            return
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()
        self._dropped(photos, path)
