"""The big photo in single view: decoding, rendering through the edit engine, zoom and pan.

Zoom
    Fit shows the whole picture with a margin. Fill and any scale from 25 % to 800 % (``core.zoom``)
    show a region of it that can be dragged, or moved with the wheel / two fingers; ⌘ or Ctrl with the
    wheel, and a pinch, zoom around the pointer.

Threads
    * ``_DecodeTask`` reads the photo (half-size first, full resolution only when a zoom needs more
      pixels than the half-size decode has).
    * ``_RenderTask`` turns decoded pixels into the picture on screen. At most one runs at a time and
      only the newest request is kept ("latest wins"), so dragging a slider never queues stale work.
Per view geometry (the fitted size, or a region at some scale) the resampled pixels and the local
luminance are computed once and cached; a slider move is then only ``develop.render``.

Crop
    What is shown is the *cropped picture* (``core.crop``): tone is rendered on an upright box of
    the decoded photo, then that is turned, tilted and cut. While the crop tool is open the whole
    turned photo is shown instead, tilted by the straighten angle at paint time, with the crop frame
    drawn upright over it; dragging the frame changes the session's crop and needs no new render.

Pick a neutral
    While the session is ``picking``, a magnified circle follows the pointer and a bar with Cancel shows. A
    click hands the session the decoded pixels under it, as they are before the tone steps.

Remove
    Spots (``core.retouch``) are applied to the decoded pixels before anything else, on a working
    copy kept per photo. While the Remove tool is open the picture is shown as usual (cropped, at
    any zoom) with the spots' outlines over it; a drag paints a new spot, or moves the spot or
    the source under the pointer.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor, QFont, QImage, QKeySequence, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF,
    QShortcut, QTransform,
)
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from .. import theme
from ..catalog import PhotoCatalog
from ..core import crop as cropmod
from ..core import develop, effects, retouch
from ..core import grade as grademod
from ..core import lens as lensmod
from ..core import zoom as zoommod
from ..core.crop import CropSettings
from ..core.decode import Source, load_source
from ..core.develop import EditSettings
from ..core.lens import LensSettings
from ..editing import EditSession
from ..state import AppState
from .photo_grid import ThumbnailLoader
from .widgets import float_bar_stylesheet

LRU_SIZE = 3
PICK_TEXT = "Click something that should be grey or white"
_CROP_CURSORS = {
    "tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
    "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
    "l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
    "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
    "move": Qt.CursorShape.SizeAllCursor,
}
REGION_MARGIN = 256   # device px rendered beyond the visible part when zoomed in, so small pans cost nothing
CLICK_SLOP = 4        # logical px a press may move and still count as a click
SIZE_KEY_STEP = 5     # what [ and ] change the brush size by
WHEEL_STEP = 60       # device px the picture moves per wheel notch when zoomed in
WHEEL_ZOOM = 2 ** 0.25  # ⌘ / Ctrl + one wheel notch zooms by this factor
VISUALIZE_RADIUS = 4.0  # logical px: things smaller than this stand out in Visualize spots


# ---------------------------------------------------------------------------
# Decoded photos
# ---------------------------------------------------------------------------
@dataclass
class _Entry:
    half: Source | None = None
    full: Source | None = None
    model: develop.LocalModel | None = None
    model_key: tuple | None = None  # (lens settings, focal length) the model was built for
    error: str | None = None
    half_pending: bool = False
    full_pending: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    retouched: list = field(default_factory=list)  # retouch.Retouched, one per decoded size in use
    path: Path | None = None
    corrected: list = field(default_factory=list)  # (base Source, lens, focal35, corrected Source)
    _focal: tuple = ()  # (focal35,) once read

    def focal35(self) -> float | None:
        if not self._focal:
            self._focal = (lensmod.focal35_of(self.path),)
        return self._focal[0]

    def lens_source(self, source: Source, lens: LensSettings) -> Source:
        """``source`` with the lens correction applied (the same object when it is off). Cached per
        (base source, lens settings, focal length); copies of another setting or of a dropped decode go.
        Called by the render task only: a correction takes a good fraction of a second on a big photo."""
        if not lens.active():
            return source
        focal = self.focal35()
        alive = [s for s in (self.half, self.full, source) if s is not None]
        self.corrected = [c for c in self.corrected if c[1] == lens and c[2] == focal and any(c[0] is s for s in alive)]
        for base, _lens, _focal, done in self.corrected:
            if base is source:
                return done
        done = lensmod.correct_source(source, lens, focal)
        self.corrected.append((source, lens, focal, done))
        return done

    def pixels(self, source: Source, spots: tuple, lens: LensSettings = LensSettings()) -> np.ndarray:
        """``source``'s linear pixels, lens-corrected, with ``spots`` removed. Called by the render task only."""
        linear = self.lens_source(source, lens).linear
        bases = [s.linear for s in (self.half, self.full) if s is not None] + [c[3].linear for c in self.corrected]
        mine = None
        for item in list(self.retouched):
            if item.base is linear:
                mine = item
            elif not any(item.base is b for b in bases):
                self.retouched.remove(item)  # that decode (or that lens setting) was dropped
        if mine is None:
            if not spots:
                return linear
            mine = retouch.Retouched(linear)
            self.retouched.append(mine)
        return mine.image(spots)

    def best(self) -> Source | None:
        return self.full or self.half

    def dims(self) -> tuple[int, int] | None:
        """Full-resolution (width, height), as far as known."""
        if self.full is not None:
            h, w = self.full.linear.shape[:2]
            return w, h
        if self.half is not None:
            return self.half.full_size
        return None

    def local_model(self, lens: LensSettings = LensSettings()) -> develop.LocalModel:
        """The local-luminance model of the (lens-corrected) half-size photo, rebuilt when the lens changes."""
        with self.lock:
            key = (lens, self.focal35() if lens.active() else None)
            if self.model is None or self.model_key != key:
                src = self.lens_source(self.half or self.full, lens)
                self.model = develop.build_local_model(src.linear)
                self.model_key = key
            return self.model


class _Relay(QObject):
    decoded = Signal(object)   # _DecodeResult
    rendered = Signal(object)  # _RenderResult


@dataclass
class _DecodeResult:
    path: Path
    full: bool
    source: Source | None
    error: str | None


class _DecodeTask(QRunnable):
    def __init__(self, relay: _Relay, path: Path, full: bool, wanted):
        super().__init__()
        self.setAutoDelete(True)
        self._relay, self._path, self._full, self._wanted = relay, path, full, wanted

    def run(self) -> None:
        if not self._wanted(self._path):  # the user already left this photo
            result = _DecodeResult(self._path, self._full, None, "skipped")
        else:
            try:
                result = _DecodeResult(self._path, self._full, load_source(self._path, half_size=not self._full), None)
            except Exception as exc:  # decoders raise many unrelated types
                result = _DecodeResult(self._path, self._full, None, str(exc) or type(exc).__name__)
        try:
            self._relay.decoded.emit(result)
        except RuntimeError:  # view deleted during shutdown
            pass


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Geometry:
    """What is rendered: the whole cropped picture at ``size`` device px, or its region ``box`` at ``scale``."""

    mode: str                                   # "fit" | "region"
    box: tuple[int, int, int, int]              # (x0, y0, x1, y1) in full-resolution px of the cropped picture
    size: tuple[int, int]                       # device px of the rendered picture
    kind: str                                   # which source feeds it: "half" | "full"
    crop: CropSettings = CropSettings()         # the geometry applied (valid for the photo)
    scale: float = 1.0                          # device px per picture px ("region" only)


@dataclass
class _Job:
    serial: int
    path: Path
    entry: _Entry
    geometry: _Geometry
    settings: EditSettings              # sliders and spots; the geometry is in ``geometry.crop``
    image_dims: tuple[int, int]         # the decoded photo at full resolution
    full: Source | None  # snapshot: the entry drops its full-resolution pixels when the photo is left
    look: tuple | None = None           # ("spots", threshold, radius): the Visualize spots view


@dataclass
class _RenderResult:
    job: _Job
    image: QImage | None
    elapsed: float = 0.0


class _ViewCache:
    """Resampled pixels (and local luminance) for the last couple of geometries; used by one task at a time."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.items: OrderedDict[tuple, list] = OrderedDict()  # key -> [plan, pixels, local | None]

    def get(self, job: _Job, need_local: bool) -> tuple[cropmod.ViewPlan, np.ndarray, np.ndarray | None]:
        geometry = job.geometry
        key = (job.path, geometry, job.settings.spots, job.settings.lens)
        item = self.items.get(key)
        if item is None:
            plan = self._plan(job)
            item = [plan, self._pixels(job, plan), None]
            self.items[key] = item
            while len(self.items) > 2:
                self.items.popitem(last=False)
        self.items.move_to_end(key)
        if need_local and item[2] is None:
            iw, ih = job.image_dims
            x0, y0, x1, y1 = item[0].source_box
            box = (x0 / iw, y0 / ih, x1 / iw, y1 / ih)
            item[2] = develop.local_luminance(item[1], job.entry.local_model(job.settings.lens), box)
        return item[0], item[1], item[2]

    @staticmethod
    def _plan(job: _Job) -> cropmod.ViewPlan:
        geometry = job.geometry
        if geometry.mode == "fit":  # the whole cropped picture, at its exact (unrounded) size
            _, _, w_px, h_px = cropmod.rect_px(geometry.crop, job.image_dims)
            region = (0.0, 0.0, w_px, h_px)
        else:
            region = tuple(float(v) for v in geometry.box)
        return cropmod.plan_view(geometry.crop, job.image_dims, region, geometry.size)

    @staticmethod
    def _pixels(job: _Job, plan: cropmod.ViewPlan) -> np.ndarray:
        """The upright box of the decoded photo that the plan needs, resampled to the plan's size."""
        geometry = job.geometry
        entry = job.entry
        source = job.full if geometry.kind == "full" and job.full is not None else (entry.half or job.full)
        linear = entry.pixels(source, job.settings.spots, job.settings.lens)
        sh, sw = linear.shape[:2]
        iw, ih = job.image_dims
        x0, y0, x1, y1 = plan.source_box
        width, height = plan.source_size
        if (x0, y0, x1, y1) == (0.0, 0.0, float(iw), float(ih)):
            return develop.resample(linear, (width, height))
        whole = all(float(v).is_integer() for v in plan.source_box)
        if (sw, sh) == (iw, ih) and whole and (x1 - x0, y1 - y0) == (width, height):
            # 1 image pixel = 1 device pixel: a plain cut
            return np.ascontiguousarray(linear[int(y0):int(y1), int(x0):int(x1)])
        kx, ky = sw / iw, sh / ih
        return develop.resample(linear, (width, height), box=(x0 * kx, y0 * ky, x1 * kx, y1 * ky))


def _effects_frame(job: _Job) -> effects.Frame:
    """Where the rendered pixels sit in the cropped picture, for the effects."""
    geometry = job.geometry
    _, _, w_px, h_px = cropmod.rect_px(geometry.crop, job.image_dims)
    if geometry.mode == "fit":
        return effects.Frame((w_px, h_px))
    x0, y0, x1, y1 = geometry.box
    return effects.Frame((w_px, h_px), (x0 / w_px, y0 / h_px, x1 / w_px, y1 / h_px))


class _RenderTask(QRunnable):
    def __init__(self, relay: _Relay, cache: _ViewCache, job: _Job, current):
        super().__init__()
        self.setAutoDelete(True)
        self._relay, self._cache, self._job, self._current = relay, cache, job, current

    def run(self) -> None:
        import time

        job = self._job
        started = time.perf_counter()
        image: QImage | None = None
        if self._current(job.path):
            try:
                need_local = bool(job.settings.shadows or job.settings.highlights)
                with self._cache.lock:
                    plan, pixels, local = self._cache.get(job, need_local)
                    scene = (job.entry.half or job.entry.full).scene_referred
                    rgb = develop.render(pixels, local, job.settings, scene)
                rgb = cropmod.finish_view(rgb, plan)
                if effects.active(job.settings):
                    rgb = effects.apply(rgb, job.settings, _effects_frame(job))
                if job.look is not None:
                    rgb = retouch.visualize(rgb, job.look[1], job.look[2])
                rgb = np.ascontiguousarray(rgb)
                h, w = rgb.shape[:2]
                image = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
            except Exception:
                image = None
        try:
            self._relay.rendered.emit(_RenderResult(job, image, time.perf_counter() - started))
        except RuntimeError:
            pass


# ---------------------------------------------------------------------------
# The widget
# ---------------------------------------------------------------------------
class _PickBar(QFrame):
    """What to click while a neutral is picked, or why the last click could not be used, with Cancel."""

    entered = Signal()

    def __init__(self, view: QWidget, cancel):
        super().__init__(view)
        self.setObjectName("pickBar")
        self.setStyleSheet(float_bar_stylesheet("pickBar"))
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)  # a click beside Cancel picks nothing
        self.setCursor(Qt.CursorShape.ArrowCursor)  # not the photo's hidden one
        self.message = QLabel(PICK_TEXT)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_button.clicked.connect(cancel)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 10, 0)
        layout.setSpacing(12)
        layout.addWidget(self.message)
        layout.addWidget(self.cancel_button)
        self.setFixedHeight(theme.FLOAT_BAR_H)
        self.hide()

    def say(self, text: str) -> None:
        self.message.setText(text)
        self.place()

    def place(self) -> None:
        self.adjustSize()
        view = self.parentWidget()
        self.move((view.width() - self.width()) // 2, view.height() - self.height() - theme.PICK_BAR_GAP)

    def enterEvent(self, event) -> None:
        self.entered.emit()
        super().enterEvent(event)


class PhotoView(QWidget):
    rendered = Signal()  # a new picture was applied (after every render)

    def __init__(self, state: AppState, session: EditSession, catalog: PhotoCatalog, loader: ThumbnailLoader,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._state, self._session, self._catalog, self._loader = state, session, catalog, loader
        self._path: Path | None = None
        self._entries: OrderedDict[Path, _Entry] = OrderedDict()
        self._error: str | None = None
        self._closed = False

        self._relay = _Relay(self)
        self._relay.decoded.connect(self._on_decoded)
        self._relay.rendered.connect(self._on_rendered)
        self._decode_pool = QThreadPool(self)
        self._decode_pool.setMaxThreadCount(2)
        self._render_pool = QThreadPool(self)
        self._render_pool.setMaxThreadCount(1)
        self._cache = _ViewCache()

        self._image: QImage | None = None        # the last rendered picture (for the current photo)
        self._image_geometry: _Geometry | None = None
        self._image_key: tuple | None = None     # (photo, geometry, sliders) the picture was rendered for
        self._image_dpr = 1.0
        self._serial = 0                         # of the latest render request
        self._applied_serial = 0
        self._rendering = False
        self._dirty = False
        self._center: QPointF | None = None      # picture point at the view centre when zoomed; None = its centre
        self._anchor: tuple[QPointF, QPointF] | None = None  # (picture point, widget point) to keep together on a zoom
        self._press: QPointF | None = None
        self._dragging = False
        self._drag_center = QPointF()
        self._held_before = False
        self._crop_drag: tuple | None = None     # (handle, press point, crop at the press, ratio, px scale)
        self._hover: QPointF | None = None       # the pointer, while it is over the view (Remove tool, picking)
        self._stroke: list[tuple[float, float]] | None = None  # being painted, in photo px
        self._spot_drag: tuple | None = None     # ("spot" | "source", index, press in photo px, spot then)
        self._guides: tuple = ()                 # measured lines (fractions of the oriented photo) shown after Auto
        self._guide_alpha = 1.0
        self._guide_timer = QTimer(self)         # how long they stay before they fade
        self._guide_timer.setSingleShot(True)
        self._guide_timer.setInterval(theme.GUIDE_SHOW_MS)
        self._guide_timer.timeout.connect(self._fade_guides)
        self._guide_fade = QVariantAnimation(self)
        self._guide_fade.setDuration(theme.GUIDE_FADE_MS)
        self._guide_fade.setStartValue(1.0)
        self._guide_fade.setEndValue(0.0)
        self._guide_fade.valueChanged.connect(self._on_guide_alpha)
        self._guide_fade.finished.connect(self.clear_guides)
        self._space = False                      # Space is held: a drag moves the picture instead
        self._pick_bar = _PickBar(self, lambda: session.set_picking(False))
        self._pick_bar.entered.connect(self._forget_hover)
        self.render_count = 0
        self.last_render_ms = 0.0

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(200, 150)
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)  # the crop frame shows which handle is under the pointer

        # Window-level shortcuts so the keys also work while a slider has focus; the plain
        # keyPressEvent below covers the focused-photo case. A text field keeps its own keys.
        for key, action in ((Qt.Key.Key_Left, lambda: self.step(-1)), (Qt.Key.Key_Right, lambda: self.step(1)),
                            (Qt.Key.Key_Escape, self._escape), (Qt.Key.Key_G, self._leave)):
            shortcut = QShortcut(QKeySequence(key), self, activated=action)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        # Enter closes the crop tool or the Remove tool; the shortcuts exist only while one is open,
        # so Enter keeps its meaning everywhere else. The same goes for the Remove tool's own keys.
        self._done_shortcuts = []
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self, activated=self._finish_tool)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setEnabled(False)
            self._done_shortcuts.append(shortcut)
        self._remove_shortcuts = []
        for key, action in ((Qt.Key.Key_Delete, self._delete_spot), (Qt.Key.Key_Backspace, self._delete_spot),
                            (Qt.Key.Key_BracketLeft, lambda: self._step_size(-SIZE_KEY_STEP)),
                            (Qt.Key.Key_BracketRight, lambda: self._step_size(SIZE_KEY_STEP))):
            shortcut = QShortcut(QKeySequence(key), self, activated=action)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setEnabled(False)
            self._remove_shortcuts.append(shortcut)

        state.currentPhotoChanged.connect(self._on_photo)
        state.photoFileChanged.connect(self._on_file_changed)
        state.zoomModeChanged.connect(self._on_zoom)
        for keys, action in ((QKeySequence.StandardKey.ZoomIn, state.zoom_in), ("Ctrl+=", state.zoom_in),
                             (QKeySequence.StandardKey.ZoomOut, state.zoom_out), ("Ctrl+0", lambda: state.set_zoom_mode("fit"))):
            shortcut = QShortcut(QKeySequence(keys), self, activated=action)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        state.cropModeChanged.connect(self._on_crop_mode)
        state.fullViewChanged.connect(lambda _on: self.update())
        state.removeModeChanged.connect(self._on_remove_mode)
        state.spotViewChanged.connect(self._on_spot_view)
        state.showBeforeChanged.connect(lambda _on: self._schedule())
        session.settingsChanged.connect(self._on_settings)
        session.previewChanged.connect(self._schedule)
        session.retouchChanged.connect(self.update)
        session.straightenMeasured.connect(self._on_measured)
        session.pickingChanged.connect(self._on_picking)
        session.pickRefused.connect(self._pick_bar.say)
        loader.loaded.connect(self._on_thumbnail)
        # "Hold \ for the unedited photo" must work wherever the keyboard focus is (a slider, say),
        # so the key is caught for the whole application while a photo is shown.
        # Qt drops the filter by itself when the view is deleted, and shutdown() takes it off at quit; a slot
        # on ``destroyed`` would run while Python may already be clearing this object (see relay_guard.py).
        QApplication.instance().installEventFilter(self)
        self._update_cursor()

    def _remove_filter(self, *_args) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        try:
            return self._filter_event(obj, event)
        except AttributeError:  # the garbage collector is emptying this view; Qt has not deleted it yet
            return False

    def _filter_event(self, obj, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and event.key() == Qt.Key.Key_Backslash:
            if event.modifiers() & ~Qt.KeyboardModifier.ShiftModifier:
                return False
            if kind == QEvent.Type.KeyPress:
                if self._path is None or self._closed or self._text_field_focused() or self._state.view_mode != "single":
                    return False
                if not event.isAutoRepeat():
                    self._held_before = True
                    self._state.set_show_before(True)
                return True  # repeats of a held key are swallowed too
            if self._held_before:
                if not event.isAutoRepeat():
                    self._release_before()
                return True
            return False
        if kind == QEvent.Type.WindowDeactivate and obj is self.window():
            self._release_before()  # the key-up will go to another window
        return False

    # ---- queries (also used by tests and the screenshot script) -------------------
    @property
    def path(self) -> Path | None:
        return self._path

    def last_image(self) -> QImage | None:
        return self._image

    def error_text(self) -> str | None:
        return self._error

    def is_settled(self) -> bool:
        """True when nothing is pending and what is painted matches the photo, zoom and settings."""
        if self._path is None:
            return True
        if self._error is not None:
            return True
        entry = self._entries.get(self._path)
        if entry is None or entry.half is None or entry.half_pending:
            return False
        if self._needs_full(entry) and entry.full is None and entry.full_pending:
            return False
        return not self._rendering and not self._dirty and self._image is not None

    # ---- the photo -------------------------------------------------------------------
    def _on_photo(self, path: Path | None) -> None:
        previous = self._entries.get(self._path) if self._path is not None else None
        if previous is not None:
            previous.full = None  # full-resolution pixels are kept for the current photo only
        self._path = path
        self.clear_guides()
        self._image = None
        self._image_geometry = None
        self._image_key = None
        self._crop_drag = None
        self._stroke = None
        self._spot_drag = None
        self._error = None
        self._center = None
        self._session.set_photo(path)  # normally already done by the window; idempotent
        self._cache = _ViewCache()
        if path is None:
            self.update()
            return
        entry = self._entries.get(path)
        if entry is None:
            entry = self._entries[path] = _Entry(path=path)
            while len(self._entries) > LRU_SIZE:
                for key in self._entries:  # drop the oldest that is not the current photo
                    if key != path:
                        del self._entries[key]
                        break
        else:
            self._entries.move_to_end(path)
        if entry.half is None and not entry.half_pending:
            self._start_decode(path, entry, full=False)
        elif entry.half is not None:
            self._session.set_source(path, entry.best())
        self._request_thumbnail(path)
        self.update()
        self._schedule()

    def _on_file_changed(self, path: Path) -> None:
        """Its original arrived (it was shown from its preview): decode it again, from the original."""
        self._entries.pop(path, None)
        if path == self._path:
            self._on_photo(path)

    def _request_thumbnail(self, path: Path) -> None:
        if self._loader.pixmap(path) is None:
            for photo in self._catalog.photos:
                if photo.path == path:
                    self._loader.request(photo)
                    break

    def _on_thumbnail(self, path: Path, *_rest) -> None:
        if path == self._path and self._image is None:
            self.update()

    def _start_decode(self, path: Path, entry: _Entry, full: bool) -> None:
        if self._closed:
            return
        if full:
            entry.full_pending = True
        else:
            entry.half_pending = True
        self._decode_pool.start(_DecodeTask(self._relay, path, full, lambda p: p == self._path))

    def _on_decoded(self, result: _DecodeResult) -> None:
        entry = self._entries.get(result.path)
        if entry is None or self._closed:
            return
        if result.full:
            entry.full_pending = False
        else:
            entry.half_pending = False
        if result.source is None:
            if result.error == "skipped":
                if result.path == self._path and not entry.half_pending and entry.half is None:
                    self._start_decode(result.path, entry, full=False)  # wanted again since
                return
            entry.error = result.error
        elif result.full:
            entry.full = result.source
        else:
            entry.half = result.source
            if _is_full(result.source):
                entry.full = result.source  # a JPEG has no cheaper "half" decode
        if result.path != self._path:
            return  # a photo the user already left: kept in the LRU, not shown
        if result.source is None:
            self._error = f"Can't open {result.path.name}"
            self._image = None
            self._session.set_source(result.path, None)
            self.update()
            return
        if not result.full:
            self._session.set_source(result.path, entry.best())
        self._schedule()

    # ---- geometry -----------------------------------------------------------------------
    def _dpr(self) -> float:
        return max(1.0, self.devicePixelRatioF())

    def _view_dev(self) -> tuple[int, int]:
        dpr = self._dpr()
        return max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))

    def _display_crop(self, source_dims: tuple[int, int]) -> CropSettings:
        """The geometry of the picture on screen: the photo's crop, or, while the crop tool is open,
        only its turns and flip (the whole photo is shown and the frame is drawn over it)."""
        crop = self._session.crop if self._session.photo == self._path else CropSettings()
        if self._state.crop_mode:
            return CropSettings(turns=crop.turns, flip=crop.flip)
        return crop if crop.is_default() else cropmod.constrain(crop, source_dims)

    def _dims(self) -> tuple[int, int] | None:
        """Full-resolution (width, height) of the picture on screen, as far as known."""
        entry = self._entries.get(self._path) if self._path is not None else None
        source_dims = entry.dims() if entry is not None else None
        if source_dims is None:
            return None
        return cropmod.output_size(self._display_crop(source_dims), source_dims)

    def _fit_scale(self, dims: tuple[int, int], tilted: bool = True) -> float:
        """Device px per picture px that fits ``dims`` in the view. While cropping, the photo is shown
        tilted by the straighten angle, and ``tilted`` fits its bounding box instead."""
        vw, vh = self._view_dev()
        cropping = self._state.crop_mode
        # breathing room around a fitted photo; more while cropping, for the frame's handles
        margin = round((theme.CROP_MARGIN if cropping else theme.PHOTO_MARGIN) * self._dpr())
        w, h = dims
        if cropping and tilted:
            t = math.radians(self._session.crop.angle)
            c, s = abs(math.cos(t)), abs(math.sin(t))
            w, h = w * c + h * s, w * s + h * c
        return min(max(1, vw - 2 * margin) / w, max(1, vh - 2 * margin) / h)

    def _fill_scale(self, dims: tuple[int, int]) -> float:
        """Device px per picture px that covers the whole view, edges cut."""
        vw, vh = self._view_dev()
        return max(vw / dims[0], vh / dims[1])

    def _fitted(self) -> bool:
        """The whole picture is shown with its margin (Fit, or the crop tool)."""
        return self._state.crop_mode or self._state.zoom_mode == "fit"

    def _scale(self, dims: tuple[int, int]) -> float:
        """Device px per picture px of the current zoom."""
        mode = self._state.zoom_mode
        if self._fitted():
            return self._fit_scale(dims)
        if mode == "fill":
            return self._fill_scale(dims)
        return self._state.zoom_scale or 1.0

    def _report_limits(self) -> None:
        dims = None if self._state.crop_mode else self._dims()
        if dims is not None:
            self._state.set_zoom_limits(self._fit_scale(dims, tilted=False), self._fill_scale(dims))

    def _clamped_center(self, dims: tuple[int, int], scale: float | None = None) -> QPointF:
        """The picture point at the view centre, kept so that no empty space shows beside a picture
        larger than the view; a smaller picture is centred."""
        vw, vh = self._view_dev()
        s = scale if scale is not None else self._scale(dims)
        c = self._center if self._center is not None else QPointF(dims[0] / 2, dims[1] / 2)

        def axis(value: float, view: int, size: int) -> float:
            if size * s <= view:
                return size / 2
            half = view / (2 * s)
            return min(max(value, half), size - half)

        return QPointF(axis(c.x(), vw, dims[0]), axis(c.y(), vh, dims[1]))

    def _origin(self, dims: tuple[int, int]) -> tuple[float, float, float]:
        """(scale, x, y): device px per picture px, and where the picture's top-left lands in device px."""
        vw, vh = self._view_dev()
        s = self._scale(dims)
        if self._fitted():
            return s, round((vw - dims[0] * s) / 2), round((vh - dims[1] * s) / 2)
        c = self._clamped_center(dims, s)
        return s, round(vw / 2 - c.x() * s), round(vh / 2 - c.y() * s)

    def _visible_box(self, dims: tuple[int, int]) -> tuple[float, float, float, float]:
        s, ox, oy = self._origin(dims)
        vw, vh = self._view_dev()
        return (max(0.0, -ox / s), max(0.0, -oy / s), min(dims[0], (vw - ox) / s), min(dims[1], (vh - oy) / s))

    def _pannable(self) -> bool:
        """Zoomed in so far that part of the picture is outside the view."""
        dims = self._dims()
        if dims is None or self._fitted():
            return False
        s = self._scale(dims)
        vw, vh = self._view_dev()
        return dims[0] * s > vw + 0.5 or dims[1] * s > vh + 0.5

    def _needs_full(self, entry: _Entry) -> bool:
        """The zoom shows more detail than the half-size decode has."""
        if self._fitted() or entry.half is None:
            return False
        dims = self._dims()
        if dims is None:
            return False
        half_w = entry.half.linear.shape[1]
        return self._scale(dims) > half_w / entry.half.full_size[0] * 1.001

    def _wanted_geometry(self, entry: _Entry) -> _Geometry | None:
        source_dims = entry.dims()
        if source_dims is None:
            return None
        crop = self._display_crop(source_dims)
        dims = cropmod.output_size(crop, source_dims)
        iw, ih = dims
        if self._fitted():
            # While cropping the picture is rendered at its untilted size and scaled when painted,
            # so moving the straighten slider repaints without rendering again.
            s = self._fit_scale(dims, tilted=False)
            return _Geometry("fit", (0, 0, iw, ih), (max(1, round(iw * s)), max(1, round(ih * s))), "half", crop)
        kind = "full" if entry.full is not None and self._needs_full(entry) else "half"
        s = self._scale(dims)
        vx0, vy0, vx1, vy1 = self._visible_box(dims)
        current = self._image_geometry
        if (current is not None and current.mode == "region" and current.kind == kind and current.crop == crop
                and current.scale == s and self._covers(current, vx0, vy0, vx1, vy1)):
            return current  # still inside the rendered region: only the settings changed
        m = REGION_MARGIN / s
        box = (max(0, math.floor(vx0 - m)), max(0, math.floor(vy0 - m)),
               min(iw, math.ceil(vx1 + m)), min(ih, math.ceil(vy1 + m)))
        size = (max(1, round((box[2] - box[0]) * s)), max(1, round((box[3] - box[1]) * s)))
        return _Geometry("region", box, size, kind, crop, s)

    @staticmethod
    def _covers(g: _Geometry, x0: float, y0: float, x1: float, y1: float) -> bool:
        return g.box[0] <= x0 and g.box[1] <= y0 and g.box[2] >= x1 and g.box[3] >= y1

    # ---- rendering ------------------------------------------------------------------------
    def _effective_settings(self) -> EditSettings:
        """The sliders and spots to render with. The geometry travels separately, in the view geometry."""
        if self._state.show_before:
            return EditSettings()
        shown = self._session.preview or self._session.settings  # a preview rests on the photo while the pointer does
        return replace(shown, crop=CropSettings())

    def _look(self) -> tuple | None:
        """Set while the Remove tool shows its black-and-white Visualize spots view."""
        if self._state.remove_mode and self._state.visualize_spots and not self._state.show_before:
            return "spots", self._state.visualize_threshold, VISUALIZE_RADIUS * self._dpr()
        return None

    def _on_settings(self, _settings) -> None:
        self.update()  # the crop frame follows at once
        self._schedule()

    def _on_crop_mode(self, on: bool) -> None:
        self._crop_drag = None
        self.clear_guides()
        self._enable_tool_keys()
        self._update_cursor()
        self.update()
        self._schedule()

    def _on_remove_mode(self, on: bool) -> None:
        self._stroke = None
        self._spot_drag = None
        self._space = False
        self._enable_tool_keys()
        self._update_cursor()
        self.update()
        self._schedule()

    def _on_spot_view(self) -> None:
        self.update()
        self._schedule()

    def _enable_tool_keys(self) -> None:
        for shortcut in self._done_shortcuts:
            shortcut.setEnabled(self._state.crop_mode or self._state.remove_mode)
        for shortcut in self._remove_shortcuts:
            shortcut.setEnabled(self._state.remove_mode)

    def _schedule(self) -> None:
        """Ask for a render of the current state; coalesced so only the newest request runs."""
        if self._path is None or self._error is not None or self._closed:
            return
        entry = self._entries.get(self._path)
        if entry is None or entry.half is None:
            return
        self._report_limits()
        if self._needs_full(entry) and entry.full is None and not entry.full_pending:
            self._start_decode(self._path, entry, full=True)
        self._dirty = True
        if not self._rendering:
            self._start_render()

    def _start_render(self) -> None:
        entry = self._entries.get(self._path) if self._path is not None else None
        geometry = self._wanted_geometry(entry) if entry is not None and entry.half is not None else None
        if geometry is None:
            self._dirty = False
            return
        self._dirty = False
        settings = self._effective_settings()
        look = self._look()
        if self._image is not None and self._image_key == (self._path, geometry, settings, look):
            return  # what is on screen is already this picture (the crop frame moved, say)
        self._rendering = True
        self._serial += 1
        job = _Job(self._serial, self._path, entry, geometry, settings, entry.dims(), entry.full, look)
        self._render_pool.start(_RenderTask(self._relay, self._cache, job, lambda p: p == self._path))

    def _on_rendered(self, result: _RenderResult) -> None:
        self._rendering = False
        if self._closed:
            return
        job = result.job
        if job.path == self._path and result.image is not None and job.serial > self._applied_serial:
            self._applied_serial = job.serial
            self._image = result.image
            self._image_geometry = job.geometry
            self._image_key = (job.path, job.geometry, job.settings, job.look)
            self._image.setDevicePixelRatio(self._dpr())
            self.render_count += 1
            self.last_render_ms = result.elapsed * 1000
            self.update()
            self.rendered.emit()
        if self._dirty:
            self._start_render()

    def _on_zoom(self, mode: str) -> None:
        dims = self._dims()
        anchor, self._anchor = self._anchor, None
        if mode == "fit" or dims is None:
            self._center = None
        else:
            s = self._scale(dims)
            if anchor is not None:  # keep the picture point under the pointer where it is
                (point, at), dpr = anchor, self._dpr()
                vw, vh = self._view_dev()
                self._center = QPointF(point.x() - (at.x() * dpr - vw / 2) / s, point.y() - (at.y() * dpr - vh / 2) / s)
            self._center = self._clamped_center(dims, s)
        self._update_cursor()
        self.update()
        self._schedule()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._pick_bar.place()
        self._schedule()

    # ---- painting ----------------------------------------------------------------------------
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.BG_FULL_VIEW if self._state.full_view else theme.BG_PHOTO))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._error is not None:
            painter.setPen(QColor(theme.TEXT_DIM))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._error)
            return
        if self._path is None:
            return
        drawn = self._paint_image(painter) if self._image is not None else False
        if not drawn:
            self._paint_placeholder(painter)
        if self._state.show_before:
            self._paint_before_tag(painter)
        note = self.size_note()
        if note is not None and not self._state.full_view:
            self._paint_tag(painter, note, bottom=True, dim=True)

    def _paint_image(self, painter: QPainter) -> bool:
        entry = self._entries.get(self._path)
        geometry = self._image_geometry
        source_dims = entry.dims() if entry is not None else None
        if source_dims is None or geometry is None:
            return False
        crop = self._display_crop(source_dims)
        dims = cropmod.output_size(crop, source_dims)
        dpr = self._dpr()
        if self._state.crop_mode:
            if geometry.crop == crop:
                # the whole turned photo, tilted by the straighten angle about the middle of the view
                k = self._fit_scale(dims) / dpr
                painter.save()
                painter.translate(self.width() / 2, self.height() / 2)
                painter.rotate(self._session.crop.angle)
                painter.drawImage(QRectF(-dims[0] * k / 2, -dims[1] * k / 2, dims[0] * k, dims[1] * k), self._image)
                painter.restore()
            else:
                self._paint_stale(painter)
            self._paint_crop_frame(painter)
            self._paint_guides(painter)
            return True
        if geometry.crop != crop:
            self._paint_stale(painter)
            return True
        s, ox, oy = self._origin(dims)
        x0, y0, x1, y1 = geometry.box
        # the picture's rectangle in device px, mapped from its image box through the current view
        left, top = ox + x0 * s, oy + y0 * s
        width, height = (x1 - x0) * s, (y1 - y0) * s
        iw, ih = self._image.width(), self._image.height()
        if abs(iw - width) <= 1.01 and abs(ih - height) <= 1.01:
            width, height = iw, ih  # a current picture is drawn pixel for pixel
        target = QRectF(round(left) / dpr, round(top) / dpr, width / dpr, height / dpr)
        painter.drawImage(target, self._image)
        if self._state.remove_mode:
            self._paint_spots(painter, self._picture_rect())
        if self._session.picking:
            self._paint_loupe(painter, target)
        return True

    def _paint_stale(self, painter: QPainter) -> None:
        """The last picture was made for another crop or turn: show it fitted until the new one arrives."""
        dpr = self._dpr()
        iw, ih = self._image.width(), self._image.height()
        k = min(self.width() / iw, self.height() / ih, 1 / dpr)
        painter.drawImage(QRectF((self.width() - iw * k) / 2, (self.height() - ih * k) / 2, iw * k, ih * k), self._image)

    # ---- Pick a neutral ----------------------------------------------------------------------
    def _on_picking(self, on: bool) -> None:
        self._pick_bar.say(PICK_TEXT)
        self._pick_bar.setVisible(on)
        self._pick_bar.raise_()
        self._forget_hover()
        self._update_cursor()

    def _forget_hover(self) -> None:
        self._hover = None
        self.update()

    def _on_picture(self, point: QPointF) -> bool:
        picture = self._picture_rect()
        return picture is not None and picture.contains(point)

    def _shown_source(self, entry: _Entry) -> Source:
        """The decode the picture on screen was made from."""
        geometry = self._image_geometry
        zoomed = geometry is not None and geometry.kind == "full" and entry.full is not None
        return entry.full if zoomed else (entry.half or entry.full)

    def _pixels_under(self, point: QPointF) -> np.ndarray | None:
        """The decoded linear pixels around a widget point, lens-corrected and with the spots removed; None beside
        the picture."""
        entry, info, at = self._entries.get(self._path), self._photo_transform(), self.photo_point(point)
        if entry is None or info is None or at is None or not self._on_picture(point):
            return None
        shown = self._effective_settings()
        with self._cache.lock:  # the render task fills the same caches
            linear = entry.pixels(self._shown_source(entry), shown.spots, shown.lens)
            (h, w), (iw, ih) = linear.shape[:2], info[1]
            x = min(w - 1, max(0, int(at[0] * w / iw)))
            y = min(h - 1, max(0, int(at[1] * h / ih)))
            r = grademod.PICK_PX // 2
            return linear[max(0, y - r): y + r + 1, max(0, x - r): x + r + 1].copy()

    def _pick(self, point: QPointF) -> None:
        pixels = self._pixels_under(point)
        if pixels is not None:
            self._session.pick_neutral(pixels)

    def _paint_loupe(self, painter: QPainter, target: QRectF) -> None:
        """The photo under the pointer, magnified in a circle, with a square around the pixels a click measures.
        ``target`` is where the whole rendered picture is drawn."""
        at = self._hover
        if at is None or self._dragging or not self._on_picture(at):
            return
        radius = theme.PICK_RADIUS
        circle = QPainterPath()
        circle.addEllipse(at, radius, radius)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.setClipPath(circle)
        painter.fillPath(circle, QColor(theme.BG_PHOTO))
        painter.translate(at)
        painter.scale(theme.PICK_ZOOM, theme.PICK_ZOOM)
        painter.translate(-at)
        painter.drawImage(target, self._image)
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(theme.PICK_LINE), theme.PICK_LINE_W))
        painter.drawPath(circle)
        source = self._shown_source(self._entries[self._path])
        side = grademod.PICK_PX * source.full_size[0] / source.linear.shape[1] * self._scale(self._dims()) / self._dpr()
        side = min(theme.PICK_SQUARE_MAX, max(theme.PICK_SQUARE, side * theme.PICK_ZOOM))
        painter.setPen(QPen(QColor(theme.PICK_LINE), 1))
        painter.drawRect(QRectF(at.x() - side / 2, at.y() - side / 2, side, side))
        painter.restore()

    # ---- spots (the Remove tool) --------------------------------------------------------------
    def _photo_transform(self) -> tuple[QTransform, tuple[int, int]] | None:
        """(photo pixels -> widget coordinates, the photo's size) for the picture as it is shown now.
        Photo pixels are those of the decoded photo at full resolution, before any turn or crop."""
        entry = self._entries.get(self._path) if self._path is not None else None
        source_dims = entry.dims() if entry is not None else None
        if source_dims is None or self._session.photo != self._path:
            return None
        crop = self._display_crop(source_dims)
        dims = cropmod.output_size(crop, source_dims)
        s, ox, oy = self._origin(dims)
        dpr = self._dpr()

        def on_screen(x: float, y: float) -> tuple[float, float]:
            px, py = cropmod.to_picture(x, y, crop, source_dims)
            return (ox + px * s) / dpr, (oy + py * s) / dpr

        (x0, y0), (x1, y1), (x2, y2) = on_screen(0, 0), on_screen(1, 0), on_screen(0, 1)
        return QTransform(x1 - x0, y1 - y0, x2 - x0, y2 - y0, x0, y0), source_dims

    def _picture_rect(self) -> QRectF | None:
        """Where the (cropped) picture is in the widget; parts of it may be outside the view at 100%."""
        dims = self._dims()
        if dims is None:
            return None
        s, ox, oy = self._origin(dims)
        dpr = self._dpr()
        return QRectF(ox / dpr, oy / dpr, dims[0] * s / dpr, dims[1] * s / dpr)

    def photo_point(self, point: QPointF) -> tuple[float, float] | None:
        """The photo pixel under a widget point (it may lie outside the photo)."""
        info = self._photo_transform()
        if info is None:
            return None
        inverse, ok = info[0].inverted()
        if not ok:
            return None
        mapped = inverse.map(QPointF(point))
        return mapped.x(), mapped.y()

    def _lens_now(self) -> tuple[LensSettings, tuple[int, int], float | None] | None:
        """(lens settings, decoded size, focal length) while a lens correction that moves the faces is on screen, else
        None (see ``LensSettings.moves_faces``)."""
        entry = self._entries.get(self._path) if self._path is not None else None
        dims = entry.dims() if entry is not None else None
        lens = self._session.settings.lens
        if dims is None or self._session.photo != self._path or self._state.show_before or not lens.moves_faces():
            return None
        return lens, dims, entry.focal35()

    def widget_point(self, fx: float, fy: float, corrected: bool = False) -> QPointF | None:
        """Where the point at fractions (fx, fy) of the width and height of the *decoded* photo is drawn
        (a face box corner, say). With ``corrected`` the fractions are of the lens-corrected picture,
        which is what spots and the crop use; without a lens correction the two are the same."""
        info = self._photo_transform()
        if info is None:
            return None
        transform, (w, h) = info
        x, y = fx * w, fy * h
        now = None if corrected else self._lens_now()
        if now is not None:
            x, y = lensmod.from_source(x, y, now[1], now[0], now[2])
        return transform.map(QPointF(x, y))

    def decoded_box(self, u0: float, v0: float, u1: float, v1: float) -> tuple[float, float, float, float]:
        """The box (fractions of the decoded photo, as (u0, v0, u1, v1)) that holds the lens-corrected
        picture's box ``(u0, v0, u1, v1)`` (fractions too): the corrected edges are curved in the photo."""
        now = self._lens_now()
        if now is None:
            return u0, v0, u1, v1
        lens, (w, h), focal = now
        steps = 8
        us = [u0 + (u1 - u0) * i / steps for i in range(steps + 1)]
        vs = [v0 + (v1 - v0) * i / steps for i in range(steps + 1)]
        edge = [(u, v0) for u in us] + [(u, v1) for u in us] + [(u0, v) for v in vs] + [(u1, v) for v in vs]
        pts = [lensmod.to_source(u * w, v * h, (w, h), lens, focal) for u, v in edge]
        xs, ys = [p[0] / w for p in pts], [p[1] / h for p in pts]
        return max(0.0, min(xs)), max(0.0, min(ys)), min(1.0, max(xs)), min(1.0, max(ys))

    @staticmethod
    def _stroke_path(points, radius: float) -> QPainterPath:
        """The outline of a brush stroke through ``points`` (photo px)."""
        if len(points) == 1 or all(tuple(p) == tuple(points[0]) for p in points):
            path = QPainterPath()
            path.addEllipse(QPointF(*points[0]), radius, radius)
            return path
        line = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            line.lineTo(QPointF(*point))
        stroker = QPainterPathStroker()
        stroker.setWidth(2 * radius)
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return stroker.createStroke(line).simplified()

    def _spot_outline(self, index: int, source: bool = False) -> QPainterPath | None:
        """A spot's outline (or its source's) in widget coordinates."""
        info = self._photo_transform()
        spots = self._session.spots
        if info is None or not 0 <= index < len(spots):
            return None
        transform, dims = info
        points, radius = retouch.pixels_of(spots[index], dims, source)
        return transform.map(self._stroke_path(points.tolist(), radius))

    def spot_rect(self, index: int, source: bool = False) -> QRectF | None:
        """Where a spot's outline (or its source's) is drawn, in widget coordinates."""
        path = self._spot_outline(index, source)
        return path.boundingRect() if path is not None else None

    def _brush_radius(self) -> float | None:
        """The brush radius in widget px."""
        info = self._photo_transform()
        if info is None:
            return None
        transform, dims = info
        return self._session.brush_radius() * max(dims) * math.hypot(transform.m11(), transform.m12())

    def _outline(self, painter: QPainter, path: QPainterPath, selected: bool, dashed: bool = False) -> None:
        width = theme.SPOT_LINE_W if selected else theme.SPOT_IDLE_LINE_W
        halo, line = QColor(theme.SPOT_HALO), QColor(theme.SPOT_LINE)
        if self._look() is not None:  # white on white otherwise
            painter.setPen(QPen(halo, width + theme.SPOT_HALO_EXTRA_SOLID))
        else:
            halo.setAlpha(theme.SPOT_HALO_ALPHA)
            painter.setPen(QPen(halo, width + theme.SPOT_HALO_EXTRA))
            if not selected:
                line.setAlpha(theme.SPOT_IDLE_ALPHA)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        pen = QPen(line, width)
        if dashed:
            pen.setDashPattern([theme.SPOT_DASH, theme.SPOT_DASH_GAP])
        painter.setPen(pen)
        painter.drawPath(path)

    def _paint_arrow(self, painter: QPainter, source: QPainterPath, spot: QPainterPath) -> None:
        a, b = source.boundingRect().center(), spot.boundingRect().center()
        length = math.hypot(b.x() - a.x(), b.y() - a.y())
        if length < 1.0:
            return
        ux, uy = (b.x() - a.x()) / length, (b.y() - a.y()) / length
        # from where the line between the two centres leaves the source to where it enters the spot
        leaves, enters = 0, int(length)
        for step in range(int(length), 0, -1):
            if source.contains(QPointF(a.x() + ux * step, a.y() + uy * step)):
                leaves = step
                break
        for step in range(leaves + 1, int(length) + 1):
            if spot.contains(QPointF(a.x() + ux * step, a.y() + uy * step)):
                enters = step
                break
        leaves, enters = leaves + theme.SPOT_ARROW_GAP, enters - theme.SPOT_ARROW_GAP
        if enters - leaves <= theme.SPOT_ARROW:
            return  # the two outlines touch or overlap: no room
        start, end = QPointF(a.x() + ux * leaves, a.y() + uy * leaves), QPointF(a.x() + ux * enters, a.y() + uy * enters)
        head, half_w = theme.SPOT_ARROW, theme.SPOT_ARROW_HALF
        back = QPointF(end.x() - ux * head, end.y() - uy * head)
        tip = QPolygonF([end, QPointF(back.x() - uy * half_w, back.y() + ux * half_w),
                         QPointF(back.x() + uy * half_w, back.y() - ux * half_w)])
        halo, line = QColor(theme.SPOT_HALO), QColor(theme.SPOT_LINE)
        if self._look() is None:
            halo.setAlpha(theme.SPOT_HALO_ALPHA)
        for colour, extra in ((halo, theme.SPOT_HALO_EXTRA), (line, 0.0)):
            painter.setPen(QPen(colour, theme.SPOT_LINE_W + extra))
            painter.setBrush(colour)
            painter.drawLine(start, back)
            painter.drawPolygon(tip)

    def _paint_spots(self, painter: QPainter, picture: QRectF | None) -> None:
        info = self._photo_transform()
        if info is None or picture is None:
            return
        transform, dims = info
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(picture)
        spots, selected = self._session.spots, self._session.selected_spot
        if self._state.spot_outlines:
            for index in range(len(spots)):
                if index != selected:
                    self._outline(painter, self._spot_outline(index), False)
            if selected is not None and selected < len(spots):
                outline = self._spot_outline(selected)
                self._outline(painter, outline, True)
                if spots[selected].tool != retouch.REMOVE and spots[selected].source is not None:
                    source = self._spot_outline(selected, source=True)
                    self._outline(painter, source, True, dashed=True)
                    self._paint_arrow(painter, source, outline)
        radius_px = self._session.brush_radius() * max(dims)
        if self._stroke:
            paint = QColor(theme.SPOT_LINE)
            paint.setAlpha(theme.SPOT_PAINT_ALPHA)
            painter.fillPath(transform.map(self._stroke_path(self._stroke, radius_px)), paint)
        painter.setClipping(False)
        if self._hover is not None and self._stroke is None and self._spot_drag is None and not self._space:
            radius = self._brush_radius()
            circle = QPainterPath()
            circle.addEllipse(self._hover, radius, radius)
            self._outline(painter, circle, True)
            if self._session.brush_tool != retouch.REMOVE and self._session.brush_feather > 0:
                solid = radius * (1 - self._session.brush_feather / 100)
                inner = QPainterPath()
                inner.addEllipse(self._hover, solid, solid)
                self._outline(painter, inner, False, dashed=True)
        painter.restore()

    def _spot_hit(self, x: float, y: float) -> tuple[str, int] | None:
        """What a press at photo pixel (x, y) grabs: the selected spot's source, or the topmost spot."""
        info = self._photo_transform()
        if info is None or not self._state.spot_outlines:
            return None
        dims, spots, selected = info[1], self._session.spots, self._session.selected_spot
        if selected is not None and selected < len(spots) and spots[selected].tool != retouch.REMOVE \
                and retouch.contains(spots[selected], x, y, dims, source=True):
            return "source", selected
        for index in range(len(spots) - 1, -1, -1):
            if retouch.contains(spots[index], x, y, dims):
                return "spot", index
        return None

    def _begin_remove(self, point: QPointF) -> None:
        info, at = self._photo_transform(), self.photo_point(point)
        if info is None or at is None:
            return
        (w, h), (x, y) = info[1], at
        hit = self._spot_hit(x, y)
        if hit is not None:
            kind, index = hit
            self._session.select_spot(index)
            self._spot_drag = (kind, index, (x, y), self._session.spots[index])
        elif 0 <= x <= w and 0 <= y <= h and self._picture_rect().contains(point):
            self._session.select_spot(None)  # beside the picture, or on a part that is cropped away, nothing is painted
            self._stroke = [(x, y)]
        else:
            self._session.select_spot(None)
        self.update()

    def _continue_remove(self, point: QPointF, final: bool = False) -> None:
        info, at = self._photo_transform(), self.photo_point(point)
        if info is None or at is None:
            return
        (w, h), (x, y) = info[1], at
        if self._stroke is not None:
            self._stroke.append((min(max(x, 0.0), float(w)), min(max(y, 0.0), float(h))))
            self.update()
            return
        kind, index, (px, py), spot = self._spot_drag
        dx, dy = (x - px) / w, (y - py) / h
        if kind == "source":
            self._session.set_spot_source(index, (spot.source[0] + dx, spot.source[1] + dy))
        elif (dx, dy) != (0.0, 0.0) or not final:
            self._session.move_spot(index, spot, dx, dy, final=final)

    def _end_remove(self, point: QPointF) -> None:
        if self._stroke is not None:
            info = self._photo_transform()
            stroke, self._stroke = self._stroke, None
            if info is not None:
                w, h = info[1]
                step = max(1.0, self._session.brush_radius() * max(w, h) / 3)
                points = [(x / w, y / h) for x, y in retouch.simplify(stroke, step)]
                self.setCursor(Qt.CursorShape.WaitCursor)  # a Remove fill takes a moment
                try:
                    self._session.add_spot(points)
                finally:
                    self._update_cursor()
        elif self._spot_drag is not None:
            self._continue_remove(point, final=True)
            self._spot_drag = None
        self.update()

    def _delete_spot(self) -> None:
        if self._state.remove_mode and not self._text_field_focused():
            self._session.delete_spot()

    def _step_size(self, delta: int) -> None:
        if self._state.remove_mode and not self._text_field_focused():
            self._session.set_brush_size(self._session.brush_size + delta)

    # ---- the crop frame ----------------------------------------------------------------------
    def _tilted_screen(self, source_dims: tuple[int, int], crop: CropSettings):
        """((width, height) of the oriented photo, logical px per photo px, a function from a point of the
        oriented photo in px to the widget) as the crop tool draws it: fitted, and tilted by the angle."""
        ow, oh = cropmod.oriented_size(source_dims, crop.turns)
        k = self._fit_scale((ow, oh)) / self._dpr()
        t = math.radians(crop.angle)
        c, s = math.cos(t), math.sin(t)
        mid_x, mid_y = self.width() / 2, self.height() / 2

        def on_screen(x: float, y: float) -> QPointF:
            dx, dy = x - ow / 2, y - oh / 2
            return QPointF(mid_x + k * (dx * c - dy * s), mid_y + k * (dx * s + dy * c))

        return (ow, oh), k, on_screen

    def _crop_frame(self) -> tuple[QRectF, QPolygonF, float] | None:
        """(the frame, the photo's outline, logical px per photo px) as drawn while cropping."""
        entry = self._entries.get(self._path) if self._path is not None else None
        source_dims = entry.dims() if entry is not None else None
        if source_dims is None or self._session.photo != self._path:
            return None
        crop = cropmod.constrain(self._session.crop, source_dims)
        (ow, oh), k, on_screen = self._tilted_screen(source_dims, crop)
        cx, cy, w_px, h_px = cropmod.rect_px(crop, source_dims)
        centre = on_screen(cx, cy)
        frame = QRectF(centre.x() - w_px * k / 2, centre.y() - h_px * k / 2, w_px * k, h_px * k)
        outline = QPolygonF([on_screen(0, 0), on_screen(ow, 0), on_screen(ow, oh), on_screen(0, oh)])
        return frame, outline, k

    def crop_frame_rect(self) -> QRectF | None:
        """Where the crop frame is drawn, in widget coordinates (None when it is not shown)."""
        info = self._crop_frame() if self._state.crop_mode else None
        return info[0] if info is not None else None

    def _paint_crop_frame(self, painter: QPainter) -> None:
        info = self._crop_frame()
        if info is None:
            return
        frame, outline, _k = info
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        photo = QPainterPath()
        photo.addPolygon(outline)
        photo.closeSubpath()
        kept = QPainterPath()
        kept.addRect(frame)
        shade = QColor(theme.CROP_SHADE)
        shade.setAlpha(theme.CROP_SHADE_ALPHA)
        painter.fillPath(photo.subtracted(kept), shade)

        line = QColor(theme.CROP_LINE)
        line.setAlpha(theme.CROP_GRID_ALPHA)
        painter.setPen(QPen(line, 1))
        for i in (1, 2):
            x = frame.left() + frame.width() * i / 3
            y = frame.top() + frame.height() * i / 3
            painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
            painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
        line.setAlpha(theme.CROP_FRAME_ALPHA)
        painter.setPen(QPen(line, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(frame)

        handle = QPen(QColor(theme.TEXT), theme.CROP_HANDLE_W)
        handle.setCapStyle(Qt.PenCapStyle.FlatCap)
        handle.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(handle)
        o = theme.CROP_HANDLE_OFFSET
        arm = min(theme.CROP_HANDLE_ARM, frame.width() / 3, frame.height() / 3)
        for x, y, sx, sy in ((frame.left(), frame.top(), 1, 1), (frame.right(), frame.top(), -1, 1),
                             (frame.left(), frame.bottom(), 1, -1), (frame.right(), frame.bottom(), -1, -1)):
            px, py = x - sx * o, y - sy * o
            painter.drawPolyline(QPolygonF([QPointF(px + sx * arm, py), QPointF(px, py), QPointF(px, py + sy * arm)]))
        half_w = min(theme.CROP_EDGE_ARM, frame.width() / 8)
        half_h = min(theme.CROP_EDGE_ARM, frame.height() / 8)
        mx, my = frame.center().x(), frame.center().y()
        painter.drawLine(QPointF(mx - half_w, frame.top() - o), QPointF(mx + half_w, frame.top() - o))
        painter.drawLine(QPointF(mx - half_w, frame.bottom() + o), QPointF(mx + half_w, frame.bottom() + o))
        painter.drawLine(QPointF(frame.left() - o, my - half_h), QPointF(frame.left() - o, my + half_h))
        painter.drawLine(QPointF(frame.right() + o, my - half_h), QPointF(frame.right() + o, my + half_h))
        painter.restore()

    # ---- the lines Auto measured from ----------------------------------------------------------
    def _on_measured(self, measurement) -> None:
        self.clear_guides()
        if measurement.found and measurement.lines and self._state.crop_mode and self._session.photo == self._path:
            self._guides = tuple(measurement.lines)
            self._guide_alpha = 1.0
            self._guide_timer.start()
            self.update()

    def guide_lines(self) -> tuple:
        """The lines shown over the photo now, as fractions of the oriented photo (none when hidden)."""
        return self._guides

    def clear_guides(self) -> None:
        self._guide_timer.stop()
        self._guide_fade.stop()
        if self._guides:
            self._guides = ()
            self.update()

    def _fade_guides(self) -> None:
        if self._guides:
            self._guide_fade.start()

    def _on_guide_alpha(self, value) -> None:
        self._guide_alpha = float(value)
        self.update()

    def guide_segments(self) -> list[tuple[QPointF, QPointF]]:
        """Where the guide lines are on screen, in widget coordinates. After the angle is applied they are level."""
        entry = self._entries.get(self._path) if self._path is not None else None
        source_dims = entry.dims() if entry is not None else None
        if source_dims is None or not self._guides or self._session.photo != self._path:
            return []
        crop = cropmod.constrain(self._session.crop, source_dims)
        (ow, oh), _k, on_screen = self._tilted_screen(source_dims, crop)
        return [(on_screen(x0 * ow, y0 * oh), on_screen(x1 * ow, y1 * oh)) for x0, y0, x1, y1 in self._guides]

    def _paint_guides(self, painter: QPainter) -> None:
        segments = self.guide_segments()
        if not segments:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(theme.GUIDE_LINE)
        color.setAlphaF(max(0.0, min(1.0, self._guide_alpha)))
        pen = QPen(color, theme.GUIDE_LINE_W)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([theme.GUIDE_DASH, theme.GUIDE_DASH])
        painter.setPen(pen)
        for a, b in segments:
            painter.drawLine(a, b)
        painter.restore()

    def _crop_hit(self, point: QPointF) -> str | None:
        """What a press at ``point`` grabs: a handle name from ``core.crop.HANDLES``, "move", or None."""
        info = self._crop_frame()
        if info is None:
            return None
        frame, grab = info[0], theme.CROP_GRAB_PX
        x, y = point.x(), point.y()
        if not (frame.left() - grab <= x <= frame.right() + grab and frame.top() - grab <= y <= frame.bottom() + grab):
            return None
        to_l, to_r, to_t, to_b = abs(x - frame.left()), abs(x - frame.right()), abs(y - frame.top()), abs(y - frame.bottom())
        horizontal = ("l" if to_l <= to_r else "r") if min(to_l, to_r) <= grab else ""
        vertical = ("t" if to_t <= to_b else "b") if min(to_t, to_b) <= grab else ""
        return (vertical + horizontal) or "move"

    def _paint_placeholder(self, painter: QPainter) -> None:
        pix = self._loader.pixmap(self._path)
        if pix is None or pix.isNull():
            return
        ratio = pix.width() / max(1, pix.height())
        w = min(self.width(), self.height() * ratio)
        h = w / ratio
        target = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        painter.drawPixmap(target, pix, QRectF(pix.rect()))

    def _paint_before_tag(self, painter: QPainter) -> None:
        self._paint_tag(painter, "Before", bold=True)

    def tag_box_anchor(self):
        """Where T opens the tag box: the bottom left corner of the photo area (a global point and the corner of
        the box that sits on it), above the size note when that shows."""
        margin = theme.BEFORE_LABEL_MARGIN + (theme.TAG_BOX_LIFT if self.size_note() else 0)
        return self.mapToGlobal(QPoint(theme.BEFORE_LABEL_MARGIN, self.height() - margin)), "bl"

    def size_note(self) -> str | None:
        """What the bottom-left tag says when the photo is too big to be worked on whole."""
        entry = self._entries.get(self._path) if self._path is not None else None
        source = entry.best() if entry is not None else None
        if source is None or source.reduced <= 1:
            return None
        w, h = source.full_size
        return f"Large panorama: worked on at 1/{source.reduced} size, {w} \u00d7 {h}"

    def _paint_tag(self, painter: QPainter, text: str, bottom: bool = False, bold: bool = False,
                   dim: bool = False) -> None:
        """A small rounded label in the top-left (or bottom-left) corner of the photo area."""
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SMALL_PX + 1)
        font.setBold(bold)
        painter.setFont(font)
        rect = QRectF(painter.fontMetrics().boundingRect(text)).adjusted(-9, -4, 9, 4)
        margin = theme.BEFORE_LABEL_MARGIN
        if bottom:
            rect.moveBottomLeft(QPointF(margin, self.height() - margin))
        else:
            rect.moveTopLeft(QPointF(margin, margin))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        painter.setBrush(QColor(theme.BG_APP))
        painter.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
        painter.setPen(QColor(theme.TEXT_DIM if dim else theme.TEXT))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    # ---- mouse ----------------------------------------------------------------------------------
    def _update_cursor(self, point: QPointF | None = None) -> None:
        if self._state.crop_mode:
            hit = self._crop_drag[0] if self._crop_drag is not None else (self._crop_hit(point) if point is not None else None)
            if hit in _CROP_CURSORS:
                self.setCursor(_CROP_CURSORS[hit])
            else:
                self.unsetCursor()
            return
        if self._state.remove_mode and not (self._space or self._dragging):
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._session.picking and not self._dragging and self._hover is not None and self._on_picture(self._hover):
            self.setCursor(Qt.CursorShape.BlankCursor)  # the circle stands in for it
            return
        if self._pannable():
            self.setCursor(Qt.CursorShape.ClosedHandCursor if self._dragging else Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        if self._state.crop_mode:
            if event.button() == Qt.MouseButton.LeftButton:
                self._begin_crop_drag(event.position())
            return
        if self._state.remove_mode and not self._space:
            if event.button() == Qt.MouseButton.LeftButton:
                self._begin_remove(event.position())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position()
            self._dragging = False
            dims = self._dims()
            self._drag_center = self._clamped_center(dims) if dims else QPointF()

    def _begin_crop_drag(self, point: QPointF) -> None:
        hit, info = self._crop_hit(point), self._crop_frame()
        size = self._session.image_size()
        if hit is None or info is None or size is None:
            return
        start = cropmod.constrain(self._session.crop, size)
        self._crop_drag = (hit, point, start, self._session.crop_drag_ratio(), info[2])
        self._update_cursor()

    def _continue_crop_drag(self, point: QPointF) -> None:
        hit, origin, start, ratio, k = self._crop_drag
        size = self._session.image_size()
        if size is None:
            return
        # the frame is drawn upright, so a distance on screen is a distance in the crop's own directions
        du, dv = (point.x() - origin.x()) / k, (point.y() - origin.y()) / k
        if hit == "move":
            self._session.set_crop(cropmod.moved(start, du, dv, size))
        else:
            self._session.set_crop(cropmod.resized(start, hit, du, dv, size, ratio))

    def mouseMoveEvent(self, event) -> None:
        if self._state.crop_mode:
            if self._crop_drag is not None:
                self._continue_crop_drag(event.position())
            else:
                self._update_cursor(event.position())
            return
        if self._state.remove_mode:
            self._hover = event.position()
            if self._stroke is not None or self._spot_drag is not None:
                self._continue_remove(event.position())
                return
            self.update()  # the brush follows the pointer
        elif self._session.picking:
            self._hover = event.position()
            self._update_cursor()
            self.update()  # so does the circle
        if self._press is None:
            return
        delta = event.position() - self._press
        if not self._dragging and max(abs(delta.x()), abs(delta.y())) > CLICK_SLOP:
            if not self._pannable():
                self._press = None  # a drag on a picture that fits is not a click
                return
            self._dragging = True
            self._update_cursor()
        if self._dragging:
            dims = self._dims()
            if dims is None:
                return
            k = self._dpr() / self._scale(dims)  # picture px per logical px
            self._center = QPointF(self._drag_center.x() - delta.x() * k, self._drag_center.y() - delta.y() * k)
            self._center = self._clamped_center(dims)
            self.update()
            vx0, vy0, vx1, vy1 = self._visible_box(dims)
            g = self._image_geometry
            if g is None or not self._covers(g, vx0, vy0, vx1, vy1):
                self._schedule()

    def mouseReleaseEvent(self, event) -> None:
        if self._crop_drag is not None or self._state.crop_mode:
            if event.button() == Qt.MouseButton.LeftButton:
                self._crop_drag = None
                self._update_cursor(event.position())
            return
        if self._stroke is not None or self._spot_drag is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                self._end_remove(event.position())
            return
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        was_drag = self._dragging
        self._press, self._dragging = None, False
        self._update_cursor()
        if was_drag or self._path is None or self._error is not None or self._state.remove_mode:
            return  # in the Remove tool a click paints; the zoom is changed in the bottom bar
        if self._session.picking:
            self._pick(event.position())
            return
        self._toggle_zoom(event.position())

    def enterEvent(self, event) -> None:
        if self._state.remove_mode:
            self.setFocus()  # so Space, [ ] and Delete reach the photo without a click first
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover is not None:
            self._hover = None
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:
        """⌘ / Ctrl + wheel zooms around the pointer; when zoomed in, the wheel (or two fingers) moves
        the picture."""
        dims = self._dims()
        if dims is None or self._path is None or self._state.crop_mode:
            super().wheelEvent(event)
            return
        notches = event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if notches.y():
                self.zoom_at(event.position(), self._scale(dims) * WHEEL_ZOOM ** (notches.y() / 120))
            event.accept()
            return
        if not self._pannable():
            super().wheelEvent(event)
            return
        s = self._scale(dims)
        pixels = event.pixelDelta()
        if not pixels.isNull():
            dx, dy = pixels.x() * self._dpr(), pixels.y() * self._dpr()
        else:
            dx, dy = notches.x() / 120 * WHEEL_STEP, notches.y() / 120 * WHEEL_STEP
        centre = self._clamped_center(dims)
        self._center = QPointF(centre.x() - dx / s, centre.y() - dy / s)
        self._center = self._clamped_center(dims)
        self.update()
        self._schedule()
        event.accept()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            dims = self._dims()
            if dims is not None and not self._state.crop_mode:
                self.zoom_at(event.position(), self._scale(dims) * (1 + event.value()))
            return True
        return super().event(event)

    def _picture_point(self, point: QPointF, dims: tuple[int, int]) -> QPointF:
        """The point of the (cropped) picture, in its px, under a widget point."""
        s, ox, oy = self._origin(dims)
        dpr = self._dpr()
        return QPointF((point.x() * dpr - ox) / s, (point.y() * dpr - oy) / s)

    def zoom_at(self, point: QPointF, scale: float) -> None:
        """Zoom to ``scale`` keeping the picture point under ``point`` (widget coordinates) in place."""
        dims = self._dims()
        if dims is None or self._state.crop_mode:
            return
        self._anchor = (self._picture_point(point, dims), QPointF(point))
        self._state.set_zoom_scale(scale)
        self._anchor = None  # used by _on_zoom, or nothing changed

    def _toggle_zoom(self, point: QPointF) -> None:
        dims = self._dims()
        if dims is None:
            return
        if self._state.zoom_mode == "fit":
            self._anchor = (self._picture_point(point, dims), QPointF(point))
        self._state.toggle_zoom()
        self._anchor = None

    # ---- keys ----------------------------------------------------------------------------------------
    def step(self, delta: int) -> None:
        if self._path is None or self._text_field_focused():
            return
        paths = [p.path for p in self._catalog.photos]
        try:
            i = paths.index(self._path)
        except ValueError:
            return
        if 0 <= i + delta < len(paths):
            self._state.set_current_photo(paths[i + delta])

    @staticmethod
    def _text_field_focused() -> bool:
        return isinstance(QApplication.focusWidget(), QLineEdit)

    def _leave(self) -> None:
        if self._path is not None and not self._text_field_focused():
            self._state.show_grid()

    def _escape(self) -> None:
        """Escape stops picking a neutral, leaves full view or closes the crop tool or the Remove tool first, and
        leaves single view otherwise."""
        if self._session.picking:
            self._session.set_picking(False)
        elif self._state.full_view:
            if not self._text_field_focused():
                self._state.set_full_view(False)
        elif self._state.crop_mode or self._state.remove_mode or self._state.people_mode:
            self._finish_tool()
        else:
            self._leave()

    def _finish_tool(self) -> None:
        if self._text_field_focused():
            return
        if self._state.crop_mode:
            self._state.set_crop_mode(False)
        elif self._state.remove_mode:
            self._state.set_remove_mode(False)
        elif self._state.people_mode:
            self._state.set_people_mode(False)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.step(-1)
        elif key == Qt.Key.Key_Right:
            self.step(1)
        elif key == Qt.Key.Key_Escape:
            self._escape()
        elif key == Qt.Key.Key_G:
            self._leave()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (self._state.crop_mode or self._state.remove_mode):
            self._finish_tool()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._state.remove_mode:
            self._delete_spot()
        elif key in (Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight) and self._state.remove_mode:
            self._step_size(SIZE_KEY_STEP if key == Qt.Key.Key_BracketRight else -SIZE_KEY_STEP)
        elif key == Qt.Key.Key_Space and self._state.remove_mode:
            if not event.isAutoRepeat() and self._stroke is None and self._spot_drag is None:
                self._space = True
                self._update_cursor()
                self.update()
        elif key == Qt.Key.Key_Backslash and not event.isAutoRepeat():
            self._held_before = True
            self._state.set_show_before(True)
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Backslash and not event.isAutoRepeat():
            self._release_before()
        elif event.key() == Qt.Key.Key_Space and self._space:
            if not event.isAutoRepeat():
                self._space = False
                self._update_cursor()
                self.update()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        if not self.window().isActiveWindow():
            self._release_before()
        super().focusOutEvent(event)

    def _release_before(self) -> None:
        if self._held_before:
            self._held_before = False
            self._state.set_show_before(False)

    # ---- shutdown -----------------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Drop queued work and wait for running workers."""
        self._closed = True
        self._remove_filter()
        self._decode_pool.clear()
        self._render_pool.clear()
        self._decode_pool.waitForDone()
        self._render_pool.waitForDone()


def _is_full(source: Source) -> bool:
    h, w = source.linear.shape[:2]
    return (w, h) == tuple(source.full_size)
