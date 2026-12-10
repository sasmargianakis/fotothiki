"""What floats over the photo in full view: the bar (previous / next, zoom, leave) that fades out when the
mouse rests, and the hint that is shown for a moment each time full view starts.

Both are children of the single-photo page and are placed by their owner (``ContentArea``). They talk to
``AppState`` and the catalog only; the photo view is not referenced.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QWidget,
)

from .. import theme
from ..catalog import PhotoCatalog
from ..state import AppState
from .icons import icon
from .zoom_controls import ZoomControls, rule
from .zoom_controls import stylesheet as zoom_stylesheet


def _float_colour() -> str:
    colour = QColor(theme.BG_FLOAT)
    return f"rgba({colour.red()}, {colour.green()}, {colour.blue()}, {theme.FULL_VIEW_BAR_ALPHA})"


class _Fading(QFrame):
    """A floating widget with an opacity effect; ``fade_to`` hides it completely once it is invisible."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(theme.FULL_VIEW_FADE_MS)
        self._fade.finished.connect(self._fade_finished)
        self._shown = False  # the state the last fade was heading for

    def opacity(self) -> float:
        return self._effect.opacity()

    def appear(self, animate: bool = True) -> None:
        self._shown = True
        self._fade.stop()
        self.show()
        self.raise_()
        if animate and self._effect.opacity() < 1.0:
            self._fade.setStartValue(self._effect.opacity())
            self._fade.setEndValue(1.0)
            self._fade.start()
        else:
            self._effect.setOpacity(1.0)

    def disappear(self, animate: bool = True) -> None:
        self._shown = False
        self._fade.stop()
        if animate and self.isVisible():
            self._fade.setStartValue(self._effect.opacity())
            self._fade.setEndValue(0.0)
            self._fade.start()
        else:
            self._effect.setOpacity(0.0)
            self.hide()

    def _fade_finished(self) -> None:
        if not self._shown:
            self.hide()  # fully faded: it takes no clicks


class FullViewBar(_Fading):
    def __init__(self, state: AppState, catalog: PhotoCatalog, parent: QWidget):
        super().__init__(parent)
        self._state = state
        self._catalog = catalog
        self.setObjectName("fullViewBar")
        self.setStyleSheet(
            f"#fullViewBar {{ background: {_float_colour()}; border: 1px solid {theme.LINE_STRONG};"
            f" border-radius: {theme.FLOAT_BAR_RADIUS}px; }}"
            f"#fullViewBar QToolButton#fullViewButton {{ border: none; border-radius: {theme.RADIUS}px;"
            f" background: transparent; }}"
            f"#fullViewBar QToolButton#fullViewButton:hover:enabled {{ background: {theme.BG_HOVER}; }}"
            + zoom_stylesheet("#fullViewBar")
        )
        h = theme.FULL_VIEW_BAR_BTN_H
        self.previous_button = self._button("caret-left", "Previous photo (←)", h, lambda: self.step(-1))
        self.next_button = self._button("caret-right", "Next photo (→)", h, lambda: self.step(1))
        self.zoom = ZoomControls(state, height=h)
        self.leave_button = self._button("arrows-in", "Leave full view (F or Esc)", h,
                                         lambda: state.set_full_view(False))
        pad_x, pad_y = theme.FULL_VIEW_BAR_PAD
        layout = QHBoxLayout(self)
        layout.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
        layout.setSpacing(theme.ZOOM_GAP)
        layout.addWidget(self.previous_button)
        layout.addWidget(self.next_button)
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(rule())
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(self.zoom)
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(rule())
        layout.addSpacing(theme.ZOOM_GAP)
        layout.addWidget(self.leave_button)
        self.adjustSize()

        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(theme.FULL_VIEW_IDLE_MS)
        self._idle.timeout.connect(self._on_idle)
        state.fullViewChanged.connect(self._on_full_view)
        self.hide()

    @staticmethod
    def _button(name: str, tooltip: str, height: int, action) -> QToolButton:
        button = QToolButton()
        button.setObjectName("fullViewButton")
        button.setIcon(icon(name))
        button.setIconSize(QSize(theme.ZOOM_STEP_ICON_PX, theme.ZOOM_STEP_ICON_PX))
        button.setFixedSize(theme.ZOOM_STEP_W, height)
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _c=False: action())
        return button

    def step(self, delta: int) -> None:
        """Previous / next photo of the folder, as the arrow keys do."""
        current = self._state.current_photo
        paths = [p.path for p in self._catalog.photos]
        if current is None or current not in paths:
            return
        i = paths.index(current) + delta
        if 0 <= i < len(paths):
            self._state.set_current_photo(paths[i])

    # ---- showing and fading --------------------------------------------------------------------
    def _on_full_view(self, on: bool) -> None:
        app = QApplication.instance()
        if on:
            app.installEventFilter(self)
            self.appear(animate=False)
            self._idle.start()
        else:
            app.removeEventFilter(self)
            self._idle.stop()
            self.disappear(animate=False)

    def _on_idle(self) -> None:
        if not self._state.full_view:
            return
        if self.underMouse():  # it stays while the mouse is over it
            self._idle.start()
            return
        self.disappear()

    def wake(self) -> None:
        """The mouse moved: show the bar and start the wait again."""
        if not self._state.full_view:
            return
        if not self._shown or self.opacity() < 1.0:
            self.appear()
        self._idle.start()

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.MouseMove and self._state.full_view:
            self.wake()
        return False


class FullViewHint(_Fading):
    """"Full view · press F or Esc to go back", at the top centre, for a moment each time full view starts."""

    def __init__(self, state: AppState, parent: QWidget):
        super().__init__(parent)
        self._state = state
        self.setObjectName("fullViewHint")
        self.setStyleSheet(
            f"#fullViewHint {{ background: {_float_colour()}; border-radius: {theme.FULL_VIEW_HINT_RADIUS}px; }}"
            f"#fullViewHint QLabel {{ background: transparent; color: {theme.TEXT_DIM}; font-size: {theme.FONT_PX}px; }}"
        )
        self.label = QLabel(f"Full view · press <b style='color:{theme.TEXT}'>F</b> or "
                            f"<b style='color:{theme.TEXT}'>Esc</b> to go back")
        self.label.setTextFormat(Qt.TextFormat.RichText)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.addWidget(self.label)
        self.adjustSize()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(theme.FULL_VIEW_HINT_MS)
        self._timer.timeout.connect(self.disappear)
        state.fullViewChanged.connect(self._on_full_view)
        self.hide()

    def _on_full_view(self, on: bool) -> None:
        if on:
            self.appear(animate=False)
            self._timer.start()
        else:
            self._timer.stop()
            self.disappear(animate=False)
