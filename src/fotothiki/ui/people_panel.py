"""The People panel (right side, while the People tool is open): one row per face of the open photo.

A click on a row opens the name field over that face; the pointer on a row lights its frame on the photo.
Talks to ``AppState`` and ``PeopleManager`` only.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import theme
from ..people import FaceView, PeopleManager
from ..state import AppState
from .edit_panel import panel_style
from .icons import icon
from .widgets import ClickableLabel, transparent

_LOOKING = "Looking for faces…"
_NO_FACES = "No faces found in this photo."
_MARK = "Mark a face it missed"
_MARKING = "Drag a frame around the face · Esc cancels"
_HINT = "× takes the name off, or hides a frame that is not a face or not someone you want to name."


class _Picture(QWidget):
    """The small picture of a face: a rounded square, a dim user icon until it is made."""

    def __init__(self, people: PeopleManager, face_id: int):
        super().__init__()
        self._people, self._face_id = people, face_id
        self.setFixedSize(theme.PEOPLE_PICTURE_PX, theme.PEOPLE_PICTURE_PX)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, theme.PEOPLE_PICTURE_RADIUS, theme.PEOPLE_PICTURE_RADIUS)
        image = self._people.face_picture(self._face_id)
        if image is not None and not image.isNull():
            painter.setClipPath(path)
            painter.drawImage(rect, image)
        else:
            painter.fillPath(path, QColor(theme.BG_PLACEHOLDER))
            icon("user", theme.TEXT_FAINT).paint(painter, self.rect().adjusted(8, 8, -8, -8))


class _FaceRow(QWidget):
    def __init__(self, panel: PeoplePanel, face: FaceView, first: bool):
        super().__init__()
        self._panel = panel
        self._face = face
        self._first = first
        self.face_id = face.id
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(theme.PEOPLE_PICTURE_PX + 2 * theme.PEOPLE_ROW_PAD)

        named = bool(face.name)
        self._title = QLabel(face.name if named else "Who is this?")
        self._title.setStyleSheet(f"color: {theme.TEXT if named else theme.TEXT_DIM}; font-size: {theme.FONT_PX}px;")
        self._sub = QLabel()
        self._sub.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        self._yes: ClickableLabel | None = None
        self._sub_text = ""
        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(6)
        if not named and face.guess:
            self._sub.setText(f"looks like {face.guess}")
            self._yes = ClickableLabel("Yes")
            self._yes.setStyleSheet(f"color: {theme.TEXT}; font-size: {theme.FONT_EDIT_PX}px;"
                                    " text-decoration: underline;")
            self._yes.clicked.connect(self._confirm)
            sub_row.addWidget(self._sub)
            sub_row.addWidget(self._yes)
            sub_row.addStretch(1)
            self._sub_text = f"looks like {face.guess} Yes"
        else:
            text = "no name yet" if not named else ("frame drawn by you" if face.manual else "")
            self._sub.setText(text)
            self._sub.setVisible(bool(text))
            sub_row.addWidget(self._sub)
            sub_row.addStretch(1)
            self._sub_text = text

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        column.addStretch(1)
        column.addWidget(self._title)
        column.addLayout(sub_row)
        column.addStretch(1)

        self._remove = QPushButton()
        self._remove.setObjectName("faceX")
        self._remove.setIcon(icon("x", theme.TEXT_DIM))
        self._remove.setFlat(True)
        self._remove.setFixedSize(theme.PEOPLE_X_PX, theme.PEOPLE_X_PX)
        self._remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self._remove.setToolTip("Take the name off" if named else "Not a face, or nobody to name")
        self._remove.clicked.connect(self._on_remove)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, theme.PEOPLE_ROW_PAD, 0, theme.PEOPLE_ROW_PAD)
        row.setSpacing(theme.PEOPLE_ROW_GAP)
        row.addWidget(_Picture(panel.people, face.id))
        row.addLayout(column, 1)
        row.addWidget(self._remove, 0, Qt.AlignmentFlag.AlignVCenter)

    # ---- what tests and the panel read ---------------------------------------------------------
    def title_text(self) -> str:
        return self._title.text()

    def sub_text(self) -> str:
        return self._sub_text

    def click_yes(self) -> None:
        if self._yes is not None:
            self._yes.clicked.emit()

    def click_remove(self) -> None:
        self._remove.click()

    def _confirm(self) -> None:
        self._panel.people.name_face(self.face_id, self._face.guess)

    def _on_remove(self) -> None:
        if self._face.name:
            self._panel.people.clear_face(self.face_id)
        else:
            self._panel.people.hide_face(self.face_id)

    # ---- the mouse -------------------------------------------------------------------------------
    def enterEvent(self, event) -> None:
        self._panel.state.set_active_face(self.face_id)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._panel.state.active_face == self.face_id:
            self._panel.state.set_active_face(None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._panel.state.request_name_face(self.face_id)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        if self._panel.state.active_face == self.face_id:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.BG_HOVER))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(-6, 2, 6, -2), theme.RADIUS, theme.RADIUS)
        elif not self._first:
            painter.setPen(QColor(theme.LINE))
            painter.drawLine(0, 0, self.width(), 0)


class PeoplePanel(QFrame):
    def __init__(self, state: AppState, people: PeopleManager, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state
        self.people = people
        self._rows: list[_FaceRow] = []
        self._dirty = True
        self.setObjectName("peoplePanel")
        self.setFixedWidth(theme.EDIT_PANEL_W)
        self.setStyleSheet(panel_style("peoplePanel") + (
            f"#peoplePanel QPushButton#faceX {{ border: none; padding: 0; background: transparent; }}"
            f"#peoplePanel QPushButton#faceX:hover {{ background: {theme.BG_SELECTED}; border-radius: 4px; }}"
            f"#peoplePanel QScrollArea {{ background: transparent; border: none; }}"))

        title = QLabel("People")
        title.setStyleSheet(f"font-weight: bold; font-size: {theme.FONT_PX + 1}px;")

        self._rows_box = transparent(QWidget())
        self._rows_layout = QVBoxLayout(self._rows_box)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)

        self._message = QLabel()
        self._message.setWordWrap(True)
        self._message.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_PX}px;")

        self._mark = ClickableLabel(_MARK)
        self._mark.clicked.connect(lambda: state.set_face_marking(True))
        self._hint = QLabel(_HINT)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: {theme.FONT_EDIT_PX}px;")

        content = transparent(QWidget())
        inner = QVBoxLayout(content)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        inner.addWidget(self._rows_box)
        inner.addWidget(self._message)
        inner.addSpacing(14)
        inner.addWidget(self._mark)
        inner.addSpacing(10)
        inner.addWidget(self._hint)
        inner.addStretch(1)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self._scroll.viewport().setAutoFillBackground(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.EDIT_PAD, 20, theme.EDIT_PAD, 16)
        layout.setSpacing(12)
        layout.addWidget(title)
        layout.addWidget(self._scroll, 1)

        state.currentPhotoChanged.connect(lambda *_: self._refresh())
        state.peopleModeChanged.connect(lambda *_: self._refresh())
        people.facesChanged.connect(self._on_faces)
        people.changed.connect(self._refresh)
        people.facePicturesChanged.connect(self._on_faces)
        state.faceMarkingChanged.connect(lambda *_: self._style_mark())
        state.activeFaceChanged.connect(self._restyle)
        self._style_mark()
        self._refresh()

    # ---- what tests read -------------------------------------------------------------------------
    def rows(self) -> list[_FaceRow]:
        return list(self._rows)

    def message_text(self) -> str:
        return self._message.text() if not self._message.isHidden() else ""

    # ---- refreshing ---------------------------------------------------------------------------------
    def _on_faces(self, path) -> None:
        if path == self.state.current_photo:
            self._refresh()

    def _refresh(self) -> None:
        self._dirty = True
        if self.isVisible():
            self._rebuild()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self._rebuild()

    def _rebuild(self) -> None:
        self._dirty = False
        for row in self._rows:
            self._rows_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._rows = []
        path = self.state.current_photo
        faces = self.people.faces(path) if path is not None else []
        message = ""
        if path is not None:
            if self.people.problem():
                message = self.people.problem()
            elif self.people.photo_state(path) != "ready":
                message = _LOOKING
            elif not faces:
                message = _NO_FACES
        if message:
            faces = [] if self.people.problem() or self.people.photo_state(path) != "ready" else faces
        for i, face in enumerate(faces):
            row = _FaceRow(self, face, i == 0)
            self._rows_layout.addWidget(row)
            self._rows.append(row)
        self._message.setText(message)
        self._message.setVisible(bool(message))
        has_photo = path is not None
        self._mark.setVisible(has_photo)
        self._hint.setVisible(has_photo)
        active = self.state.active_face
        if active is not None and active not in {f.id for f in faces}:
            self.state.set_active_face(None)

    def _restyle(self) -> None:
        for row in self._rows:
            row.update()

    def _style_mark(self) -> None:
        if self.state.face_marking:
            self._mark.setText(_MARKING)
            self._mark.setCursor(Qt.CursorShape.ArrowCursor)
            self._mark.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {theme.FONT_EDIT_PX}px;")
        else:
            self._mark.setText(_MARK)
            self._mark.setCursor(Qt.CursorShape.PointingHandCursor)
            self._mark.setStyleSheet(f"color: {theme.TEXT}; font-size: {theme.FONT_EDIT_PX}px;"
                                     " text-decoration: underline;")
