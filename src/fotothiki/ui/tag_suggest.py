"""The tags offered under the search field while the user types.

The popup is a child of the window (not a window of its own), so it never takes the focus from the field.
``TopBar`` decides when it shows, and moves its highlight with the arrow keys; a click on a row chooses it.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .. import theme
from ..tags import TagManager
from .icons import icon

_HEADING = "Tags"


def matching_tags(tags: TagManager, text: str, limit: int = theme.TAG_SUGGEST_MAX) -> list[tuple[str, int]]:
    """The tags whose name contains ``text`` (without regard to case): those that start with it first, then the
    ones with most photos, then A to Z. At most ``limit``."""
    needle = " ".join(text.split()).casefold()
    if not needle:
        return []
    found = [(t.name, t.photos) for t in tags.tags() if needle in t.name.casefold()]
    found.sort(key=lambda t: (not t[0].casefold().startswith(needle), -t[1], t[0].casefold(), t[0]))
    return found[:limit]


class TagSuggest(QWidget):
    chosen = Signal(str)  # a row was clicked (or Enter was pressed on the highlighted one): the tag

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("tagSuggest")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rows: list[tuple[str, int]] = []
        self.footer = ""
        self.current = -1  # the row the arrow keys are on (-1: none, so Enter is the file-name search)
        self._hover = -1
        self._glyph = icon("tag", theme.TEXT_DIM)
        self._font = QFont()
        self._font.setPixelSize(theme.FONT_PX)
        self._small = QFont()
        self._small.setPixelSize(theme.FONT_SMALL_PX + 1)
        self.hide()

    # ---- what is shown ------------------------------------------------------------------------
    def set_rows(self, rows: list[tuple[str, int]], footer: str) -> None:
        self.rows = list(rows)
        self.footer = footer
        self.current = -1
        self._hover = -1
        self.setFixedHeight(self._height())
        self.update()

    def names(self) -> list[str]:
        return [name for name, _n in self.rows]

    def current_name(self) -> str | None:
        return self.rows[self.current][0] if 0 <= self.current < len(self.rows) else None

    def step(self, by: int) -> None:
        """Down (+1) goes into the list and on; Up (-1) goes back up and out of it again."""
        if not self.rows:
            return
        self.current = max(-1, min(len(self.rows) - 1, self.current + by))
        self.update()

    def place(self, field: QWidget) -> None:
        """Under ``field``, left edges together, in this widget's parent's coordinates."""
        parent = self.parentWidget()
        corner = field.mapTo(parent, QPoint(0, field.height() + theme.SUGGEST_GAP))
        self.setGeometry(corner.x(), corner.y(), theme.SUGGEST_W, self._height())
        self.raise_()

    # ---- geometry -----------------------------------------------------------------------------
    def _heading_h(self) -> int:
        return QFontMetrics(self._small).height() + 7

    def _footer_h(self) -> int:
        return theme.TAG_FOOT_GAP + 1 + theme.TAG_FOOT_GAP + QFontMetrics(self._small).height()

    def _height(self) -> int:
        rows = len(self.rows) * (theme.SUGGEST_ROW_H + theme.SUGGEST_ROW_GAP)
        return 2 * theme.SUGGEST_PAD + self._heading_h() + rows + self._footer_h()

    def _row_rect(self, index: int) -> QRect:
        top = theme.SUGGEST_PAD + self._heading_h() + index * (theme.SUGGEST_ROW_H + theme.SUGGEST_ROW_GAP)
        return QRect(theme.SUGGEST_PAD - 4, top, self.width() - 2 * theme.SUGGEST_PAD + 8, theme.SUGGEST_ROW_H)

    def _row_at(self, pos: QPoint) -> int:
        return next((i for i in range(len(self.rows)) if self._row_rect(i).contains(pos)), -1)

    def row_center(self, index: int) -> QPoint:
        return self._row_rect(index).center()

    # ---- mouse --------------------------------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:
        row = self._row_at(event.position().toPoint())
        if row != self._hover:
            self._hover = row
            self.update()

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event) -> None:
        event.accept()  # the click is ours; the window under the popup never sees it

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        row = self._row_at(event.position().toPoint())
        if row >= 0:
            self.chosen.emit(self.rows[row][0])

    # ---- painting -----------------------------------------------------------------------------
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        painter.setBrush(QColor(theme.BG_FLOAT))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                                theme.SUGGEST_RADIUS, theme.SUGGEST_RADIUS)
        pad = theme.SUGGEST_PAD
        small_metrics = QFontMetrics(self._small)
        painter.setFont(self._small)
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(QRect(pad, pad, self.width() - 2 * pad, small_metrics.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _HEADING)
        metrics = QFontMetrics(self._font)
        for i, (name, photos) in enumerate(self.rows):
            row = self._row_rect(i)
            if i == self.current or i == self._hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.BG_SELECTED if i == self.current else theme.BG_HOVER))
                painter.drawRoundedRect(QRectF(row), theme.RADIUS - 1, theme.RADIUS - 1)
            side = theme.TAG_ROW_ICON_PX
            self._glyph.paint(painter, QRect(row.left() + 6, row.center().y() - side // 2 + 1, side, side))
            painter.setFont(self._font)
            count = f"{photos:,}"
            count_w = metrics.horizontalAdvance(count)
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(QRect(row.right() - 6 - count_w, row.top(), count_w, row.height()),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, count)
            left = row.left() + 6 + side + 8
            room = max(0, row.right() - 6 - count_w - 8 - left)
            painter.setPen(QColor(theme.TEXT))
            painter.drawText(QRect(left, row.top(), room, row.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(name, Qt.TextElideMode.ElideRight, room))
        line_y = self.height() - pad - small_metrics.height() - theme.TAG_FOOT_GAP - 1
        painter.setPen(QPen(QColor(theme.LINE), 1))
        painter.drawLine(pad - 4, line_y, self.width() - pad + 4, line_y)
        painter.setFont(self._small)
        painter.setPen(QColor(theme.TEXT_DIM))
        width = self.width() - 2 * pad
        painter.drawText(QRect(pad, self.height() - pad - small_metrics.height(), width, small_metrics.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         small_metrics.elidedText(self.footer, Qt.TextElideMode.ElideRight, width))


def footer_text(text: str, where: str | None) -> str:
    """The dim line under the tags: what Enter still does. ``where`` is the folder's name, or None while a
    person's or a tag's photos are shown instead of a folder."""
    shown = " ".join(text.split())
    return f"Enter: file names with “{shown}” in {where or 'these photos'}, as now"
