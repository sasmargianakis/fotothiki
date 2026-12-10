"""The frames around the faces, drawn over the photo while the People tool is open, and the name field.

``FaceOverlay`` only paints and listens: it sits over the photo view, transparent for the mouse, and an
event filter on the photo view handles hovering, clicking a frame and (while marking) dragging a new one.
Everything is computed from ``PhotoView.widget_point`` at paint time, so pans and zooms are always right.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QVBoxLayout, QWidget

from .. import theme
from ..people import FaceView, PeopleManager
from ..state import AppState
from .icons import icon

_LOOKING = "Looking for faces…"
_REMOVE = "Remove name"


# ---------------------------------------------------------------------------
# The name popup
# ---------------------------------------------------------------------------
class _Row(QWidget):
    """One choice of the popup: a round picture and a text."""

    def __init__(self, popup: NamePopup, index: int, text: str, name: str | None, kind: str):
        super().__init__(popup)
        self._popup, self.index, self.text, self.name, self.kind = popup, index, text, name, kind
        self.setFixedHeight(theme.NAME_ROW_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._popup.current == self.index:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_SELECTED))
            painter.drawRoundedRect(self.rect(), 5, 5)
        left = 6
        if self.kind == "name":
            d = theme.NAME_AVATAR_PX
            target = QRectF(left, (self.height() - d) / 2, d, d)
            picture = self._popup.people.avatar(self.name or "")
            if picture is not None and not picture.isNull():
                painter.save()
                path = QPainterPath()
                path.addEllipse(target)
                painter.setClipPath(path)
                painter.drawImage(target, picture)
                painter.restore()
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.BG_PLACEHOLDER))
                painter.drawEllipse(target)
                icon("user", theme.TEXT_DIM).paint(painter, target.adjusted(4, 4, -4, -4).toRect())
            left += d + 8
        colour = theme.TEXT if self.kind == "name" else theme.TEXT_DIM
        painter.setPen(QColor(colour))
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_PX)
        painter.setFont(font)
        text = QFontMetrics(font).elidedText(self.text, Qt.TextElideMode.ElideRight, self.width() - left - 6)
        painter.drawText(QRect(left, 0, self.width() - left - 6, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    def enterEvent(self, event) -> None:
        self._popup.highlight(self.index)
        super().enterEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._popup.pick(self.index)


class NamePopup(QFrame):
    """The name field and the choices under it. ``on_name(name)`` is called with the chosen name;
    ``on_remove()`` (only for a face that has a name) when "Remove name" is picked."""

    closed = Signal()

    def __init__(self, people: PeopleManager, face: FaceView | None, on_name: Callable[[str], None],
                 on_remove: Callable[[], None] | None = None, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.people = people
        self._face = face
        self._on_name = on_name
        self._on_remove = on_remove if (face is not None and face.name) else None
        self._rows: list[_Row] = []
        self.current = 0
        self._moved = False  # the arrow keys chose a row
        self._done = False
        self.setObjectName("namePopup")
        self.setFixedWidth(theme.NAME_POP_W)
        self.setStyleSheet(
            f"#namePopup {{ background: {theme.BG_FLOAT}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.NAME_POP_RADIUS}px; }}"
            f"#namePopup QLineEdit {{ background: {theme.BG_FIELD}; border: 1px solid {theme.TEXT_DIM};"
            f" border-radius: 4px; padding: 0 10px; color: {theme.TEXT}; font-size: {theme.FONT_PX}px; }}")
        self.field = QLineEdit()
        self.field.setPlaceholderText("Name")
        self.field.setFixedHeight(theme.NAME_FIELD_H)
        self.field.installEventFilter(self)
        self._layout = QVBoxLayout(self)
        pad = theme.NAME_POP_PAD
        self._layout.setContentsMargins(pad, pad, pad, pad)
        self._layout.setSpacing(theme.NAME_ROW_GAP)
        self._layout.addWidget(self.field)
        self.field.textChanged.connect(self._rebuild)
        self._rebuild()
        self.field.setFocus()

    # ---- the choices ---------------------------------------------------------------------------
    def _entries(self) -> list[tuple[str, str | None, str]]:
        """(row text, name, kind) for every row."""
        text = self.field.text().strip()
        low = text.casefold()
        names = [n for n in self.people.names() if low in n.casefold()]
        names.sort(key=lambda n: n.casefold() != low)  # the name as typed before longer ones that hold it
        if self._face is not None and self._face.guess in names:
            names.remove(self._face.guess)
            names.insert(0, self._face.guess)
        rows: list[tuple[str, str | None, str]] = [(n, n, "name") for n in names]
        if text and low not in {n.casefold() for n in self.people.names()}:
            rows.append((f"＋ New person “{text}”", text, "new"))
        if self._on_remove is not None:
            rows.append((_REMOVE, None, "remove"))
        return rows

    def _rebuild(self) -> None:
        for row in self._rows:
            self._layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows = []
        for i, (text, name, kind) in enumerate(self._entries()):
            row = _Row(self, i, text, name, kind)
            self._layout.addWidget(row)
            self._rows.append(row)
        self.current = 0
        self._moved = False
        self.adjustSize()
        self.update()

    def choices(self) -> list[str]:
        return [row.text for row in self._rows]

    def highlight(self, index: int) -> None:
        if 0 <= index < len(self._rows) and index != self.current:
            self.current = index
            for row in self._rows:
                row.update()

    def pick(self, index: int) -> None:
        if not 0 <= index < len(self._rows):
            return
        row = self._rows[index]
        self._finish(row.name, row.kind == "remove")

    def choose(self, which: str) -> None:
        """Pick the row with this text, or the person with this name (a new one when nobody has it)."""
        for i, row in enumerate(self._rows):
            if row.text == which or (row.name is not None and row.name.casefold() == which.casefold()):
                self.pick(i)
                return
        if which.strip():
            self._finish(which.strip(), False)

    def _finish(self, name: str | None, remove: bool) -> None:
        if self._done:
            return
        self._done = True
        if remove:
            if self._on_remove is not None:
                self._on_remove()
        elif name:
            self._on_name(name)
        self.close()

    # ---- keys ------------------------------------------------------------------------------------
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.field and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._moved = True
                self.highlight(min(self.current + 1, len(self._rows) - 1))
                return True
            if key == Qt.Key.Key_Up:
                self._moved = True
                self.highlight(max(self.current - 1, 0))
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._enter_picks():
                    self.pick(self.current)
                else:
                    self.close()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)

    def _enter_picks(self) -> bool:
        """Enter with nothing typed and no row chosen must not name the face after whoever is first in
        the list, or take a name off: it only accepts the guess."""
        if self._moved or self.field.text().strip() or not self._rows:
            return True
        row = self._rows[self.current]
        return self._face is not None and bool(self._face.guess) and row.name == self._face.guess

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not self._done:
            self._done = True
        self.closed.emit()

    def show_at(self, global_point: QPoint) -> None:
        """Show with its top-left near ``global_point``, moved so that it stays on the screen."""
        self.adjustSize()
        screen = QGuiApplication.screenAt(global_point) or QGuiApplication.primaryScreen()
        x, y = global_point.x(), global_point.y()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left(), min(x, area.right() - self.width() + 1))
            y = max(area.top(), min(y, area.bottom() - self.height() + 1))
        self.move(x, y)
        self.show()
        self.field.setFocus()


# ---------------------------------------------------------------------------
# The overlay
# ---------------------------------------------------------------------------
class FaceOverlay(QWidget):
    def __init__(self, state: AppState, people: PeopleManager, photo_view: QWidget):
        super().__init__(photo_view)
        self._state = state
        self._people = people
        self._view = photo_view
        self.popup: NamePopup | None = None
        self._press: tuple[QPointF, int | None] | None = None   # where the left button went down, the frame there
        self._mark: tuple[QPointF, QPointF] | None = None       # the rubber band: start and current point
        self._replaying = False
        self._escape_filter_on = False

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        photo_view.installEventFilter(self)
        self.setGeometry(photo_view.rect())
        self.setVisible(state.people_mode)

        state.peopleModeChanged.connect(self._on_mode)
        state.currentPhotoChanged.connect(self._on_photo)
        state.nameFaceRequested.connect(self.open_name_popup)
        state.faceMarkingChanged.connect(self._on_marking)
        for signal in (state.activeFaceChanged, state.zoomModeChanged):
            signal.connect(lambda *_: self.update())
        photo_view.rendered.connect(lambda *_: self.update())
        people.facesChanged.connect(lambda *_: self.update())
        people.changed.connect(self.update)
        if state.people_mode:
            self._on_mode(True)

    # ---- what is shown -------------------------------------------------------------------------
    def _path(self) -> Path | None:
        return self._state.current_photo

    def face_polygons(self) -> dict[int, QPolygonF]:
        """The frame of every face of the photo, in the photo view's coordinates."""
        path = self._path()
        if path is None:
            return {}
        corners = ((0, 0), (1, 0), (1, 1), (0, 1))
        result: dict[int, QPolygonF] = {}
        for face in self._people.faces(path):
            x, y, w, h = face.box
            points = [self._view.widget_point(x + w * cx, y + h * cy) for cx, cy in corners]
            if any(p is None for p in points):
                return {}
            result[face.id] = QPolygonF(points)
        return result

    def _face(self, face_id: int) -> FaceView | None:
        path = self._path()
        return next((f for f in self._people.faces(path) if f.id == face_id), None) if path else None

    def _frame_at(self, point: QPointF) -> int | None:
        """The face whose frame holds ``point`` (the smallest when frames overlap)."""
        best, best_area = None, 0.0
        for face_id, polygon in self.face_polygons().items():
            if polygon.containsPoint(point, Qt.FillRule.WindingFill):
                box = polygon.boundingRect()
                area = box.width() * box.height()
                if best is None or area < best_area:
                    best, best_area = face_id, area
        return best

    def paintEvent(self, _event) -> None:
        if not self._state.people_mode:
            return
        path = self._path()
        if path is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_EDIT_PX)
        painter.setFont(font)
        metrics = QFontMetrics(font)

        state = self._people.photo_state(path)
        if state != "ready":
            self._tag(painter, metrics, self._people.problem() or _LOOKING, QPointF(self.width() / 2, theme.FACE_STATUS_TOP),
                      theme.TEXT_DIM, centre=True)
        else:
            active = self._state.active_face
            faces = {f.id: f for f in self._people.faces(path)}
            polygons = self.face_polygons()
            for face_id, polygon in polygons.items():  # the active one last, so it is on top
                if face_id != active:
                    self._frame(painter, metrics, faces[face_id], polygon, False)
            if active in polygons:
                self._frame(painter, metrics, faces[active], polygons[active], True)

        if self._mark is not None:
            pen = QPen(QColor(theme.ACCENT), theme.FACE_MARK_W)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(*self._rect_of(self._mark)))

    def _frame(self, painter: QPainter, metrics: QFontMetrics, face: FaceView, polygon: QPolygonF, active: bool) -> None:
        named = bool(face.name)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if active:
            halo = QPen(QColor(theme.FACE_HALO), theme.FACE_LINE_W + 2 * theme.FACE_HALO_W)
            halo.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(halo)
            painter.drawPolygon(polygon)
        pen = QPen(QColor(theme.ACCENT if active else (theme.TEXT if named else theme.TEXT_DIM)), theme.FACE_LINE_W)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if not named:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawPolygon(polygon)
        text, colour = (face.name, theme.TEXT) if named else ((f"{face.guess}?", theme.TEXT_DIM) if face.guess else ("", ""))
        if text:
            box = polygon.boundingRect()
            self._tag(painter, metrics, text, QPointF(box.left(), box.bottom() + theme.FACE_TAG_GAP), colour)

    @staticmethod
    def _tag(painter: QPainter, metrics: QFontMetrics, text: str, anchor: QPointF, colour: str, centre: bool = False) -> None:
        pad_x, pad_y = theme.FACE_TAG_PAD
        w = metrics.horizontalAdvance(text) + 2 * pad_x
        h = metrics.height() + 2 * pad_y
        left = anchor.x() - w / 2 if centre else anchor.x()
        rect = QRectF(left, anchor.y(), w, h)
        background = QColor(theme.BG_FLOAT)
        background.setAlpha(theme.FACE_TAG_ALPHA)
        painter.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        painter.setBrush(background)
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), theme.FACE_TAG_RADIUS, theme.FACE_TAG_RADIUS)
        painter.setPen(QColor(colour))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    @staticmethod
    def _rect_of(band: tuple[QPointF, QPointF]) -> tuple[float, float, float, float]:
        a, b = band
        return min(a.x(), b.x()), min(a.y(), b.y()), abs(a.x() - b.x()), abs(a.y() - b.y())

    # ---- state changes -----------------------------------------------------------------------------
    def _on_mode(self, on: bool) -> None:
        self.setVisible(on)
        if on:
            self.setGeometry(self._view.rect())
            self.raise_()
            self._request()
        else:
            self._close_popup()
            self._press = self._mark = None
        self.update()

    def _on_photo(self, _path) -> None:
        self._close_popup()
        self._press = self._mark = None
        if self._state.people_mode:
            self._request()
        self.update()

    def _request(self) -> None:
        path = self._path()
        if path is not None and self._people.photo_state(path) == "unknown":
            self._people.request(path)

    def _on_marking(self, on: bool) -> None:
        self._mark = None
        self._press = None
        app = QApplication.instance()
        if on and not self._escape_filter_on:
            app.installEventFilter(self)
            self._escape_filter_on = True
        elif not on and self._escape_filter_on:
            app.removeEventFilter(self)
            self._escape_filter_on = False
        self._apply_cursor()
        self.update()

    def _apply_cursor(self) -> None:
        if self._state.face_marking:
            self._view.setCursor(Qt.CursorShape.CrossCursor)
        elif self._view.cursor().shape() == Qt.CursorShape.CrossCursor and not self._state.remove_mode:
            self._view.unsetCursor()

    # ---- the name popup --------------------------------------------------------------------------
    def _close_popup(self) -> None:
        if self.popup is not None:
            popup, self.popup = self.popup, None
            popup.close()

    def _popup_closed(self, popup: NamePopup) -> None:
        if self.popup is popup:
            self.popup = None
        popup.deleteLater()

    def _show_popup(self, popup: NamePopup, anchor: QPointF) -> None:
        self._close_popup()
        self.popup = popup
        popup.closed.connect(lambda p=popup: self._popup_closed(p))
        popup.show_at(self._view.mapToGlobal(anchor.toPoint()))

    def open_name_popup(self, face_id: int) -> None:
        """Open the name field under the frame of this face."""
        face = self._face(face_id)
        polygon = self.face_polygons().get(face_id)
        if face is None or polygon is None:
            return
        box = polygon.boundingRect()
        popup = NamePopup(self._people, face, lambda name, i=face_id: self._people.name_face(i, name),
                          lambda i=face_id: self._people.clear_face(i), parent=self._view.window())
        self._show_popup(popup, QPointF(box.left(), box.bottom() + theme.FACE_TAG_GAP + 4))

    def _open_new_face_popup(self, path: Path, box: tuple[float, float, float, float], anchor: QPointF) -> None:
        popup = NamePopup(self._people, None, lambda name: self._people.add_face(path, box, name),
                          parent=self._view.window())
        self._show_popup(popup, anchor)

    # ---- the mouse, through the photo view's event filter --------------------------------------------
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and self._state.face_marking \
                and self._view.isVisible() and event.key() == Qt.Key.Key_Escape and not self._text_focused():
            event.accept()  # Escape while marking only stops the marking (not the shortcut that leaves the tool)
            if kind == QEvent.Type.KeyPress:
                self._state.set_face_marking(False)
            return True
        if obj is self._view:
            if kind in (QEvent.Type.Resize, QEvent.Type.Show):
                self.setGeometry(self._view.rect())
                return False
            if not self._state.people_mode or self._replaying:
                return False
            if kind == QEvent.Type.Leave:
                self._state.set_active_face(None)
                return False
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
                return self._mouse(kind, event)
            return False
        return False

    @staticmethod
    def _text_focused() -> bool:
        return isinstance(QApplication.focusWidget(), QLineEdit)

    def _mouse(self, kind: QEvent.Type, event: QMouseEvent) -> bool:
        point = event.position()
        left = event.button() == Qt.MouseButton.LeftButton
        if self._state.face_marking:
            return self._marking_mouse(kind, event, point, left)
        if kind == QEvent.Type.MouseMove:
            if self._press is not None:
                start, face_id = self._press
                if face_id is not None and (point - start).manhattanLength() > theme.FACE_CLICK_SLOP:
                    self._replay_press(event, start)  # it is a drag: the photo view gets it from the beginning
                    self._press = None
                return False
            self._state.set_active_face(self._frame_at(point))
            return False
        if kind == QEvent.Type.MouseButtonPress and left:
            face_id = self._frame_at(point)
            self._press = (point, face_id)
            return face_id is not None  # a press on a frame waits to see whether it is a click
        if kind == QEvent.Type.MouseButtonRelease and left and self._press is not None:
            start, face_id = self._press
            self._press = None
            if face_id is not None:
                if (point - start).manhattanLength() <= theme.FACE_CLICK_SLOP:
                    self.open_name_popup(face_id)
                return True
        return False

    def _replay_press(self, move: QMouseEvent, start: QPointF) -> None:
        """The press on a frame was held back; the pointer moved on, so give it to the photo view now."""
        press = QMouseEvent(QEvent.Type.MouseButtonPress, start, self._view.mapToGlobal(start),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, move.modifiers())
        self._replaying = True
        try:
            QApplication.sendEvent(self._view, press)
        finally:
            self._replaying = False

    def _marking_mouse(self, kind: QEvent.Type, event: QMouseEvent, point: QPointF, left: bool) -> bool:
        if kind == QEvent.Type.MouseButtonPress:
            if left:
                self._mark = (point, point)
                self._view.setFocus()
            return True
        if kind == QEvent.Type.MouseMove:
            if self._mark is not None:
                self._mark = (self._mark[0], point)
                self.update()
            return True
        if left and self._mark is not None:
            band = (self._mark[0], point)
            self._mark = None
            self.update()
            self._finish_mark(band)
        return True

    def _finish_mark(self, band: tuple[QPointF, QPointF]) -> None:
        x, y, w, h = self._rect_of(band)
        if w < theme.FACE_MARK_MIN or h < theme.FACE_MARK_MIN:
            return
        path = self._path()
        box = self._to_fractions(QRectF(x, y, w, h))
        if path is None or box is None:
            return
        self._state.set_face_marking(False)
        self._open_new_face_popup(path, box, QPointF(x, y + h + theme.FACE_TAG_GAP + 4))

    def _to_fractions(self, rect: QRectF) -> tuple[float, float, float, float] | None:
        """The box of fractions of the photo that holds the widget rectangle (a bit of a tilted photo is
        covered by the bounding box of the four mapped corners)."""
        p0, px, py = (self._view.widget_point(0, 0, corrected=True), self._view.widget_point(1, 0, corrected=True),
                      self._view.widget_point(0, 1, corrected=True))
        if p0 is None or px is None or py is None:
            return None
        ax, ay, bx, by = px.x() - p0.x(), px.y() - p0.y(), py.x() - p0.x(), py.y() - p0.y()
        det = ax * by - ay * bx
        if abs(det) < 1e-9:
            return None
        us, vs = [], []
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            dx, dy = corner.x() - p0.x(), corner.y() - p0.y()
            us.append((dx * by - dy * bx) / det)
            vs.append((ax * dy - ay * dx) / det)
        u0, u1 = max(0.0, min(us)), min(1.0, max(us))
        v0, v1 = max(0.0, min(vs)), min(1.0, max(vs))
        if u1 <= u0 or v1 <= v0:
            return None
        u0, v0, u1, v1 = self._view.decoded_box(u0, v0, u1, v1)  # faces are kept in the decoded photo
        return (u0, v0, u1 - u0, v1 - v0)
