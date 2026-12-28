"""The Panorama window: a preview of the selected photos joined, Auto crop, then the panorama itself.

Opening it starts the look at the photos (small copies, ``core.panorama.register``) and a small panorama
from them; "Create panorama" then makes the full one from the same answer and writes it
(``core.panofile``). Both run on a worker thread that only ever emits a Qt signal; widgets are touched on
the GUI thread alone. The window does not go away while a worker runs: closing it asks the worker to stop
and the window closes once it has. Nothing is written unless "Create panorama" ran to its end.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import theme
from ..core import panofile, panorama
from .export_dialog import OptionRow, _label, _style_sheet, build_header, drag_window_by_header, plural

DIALOG_W = 760
PICTURE_H = 300
PREVIEW_MAX_PIXELS = 2_000_000
_BAR_W, _BAR_H = 260, 4


@dataclass
class Preview:
    """What the look at the photos gave."""

    registration: panorama.Registration
    rgb: np.ndarray                          # the small panorama, whole, 8-bit sRGB
    rectangle: tuple[int, int, int, int]     # its clean rectangle (x, y, width, height)
    scale: float                             # the full panorama is this many times larger
    raw: bool


def left_out_text(names: list[str], asked: int) -> str:
    """The notice above the preview when some of the photos share nothing with the rest."""
    shown = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
    if len(names) == 1:
        return f"1 of the {asked} photos shares nothing with the others and is left out: {shown}"
    return f"{len(names)} of the {asked} photos share nothing with the others and are left out: {shown}"


def size_text(photos: int, width: float, height: float) -> str:
    """"5 photos · about 14,200 × 4,400 px": the size to the nearest hundred, the preview cannot know more."""
    def near(v: float) -> str:
        return f"{max(100, round(v / 100) * 100):,}"

    return f"{plural(photos, 'photo')} · about {near(width)} × {near(height)} px"


class _Relay(QObject):
    """Lives on the GUI thread; the worker emits its signals, which Qt queues to the GUI thread."""

    step = Signal(int, int, int)       # run serial, done, total
    looked = Signal(int, object)       # run serial, Preview
    made = Signal(int, object)         # run serial, Path
    failed = Signal(int, str, object)  # run serial, message, positions of the photos that do not fit
    stopped = Signal(int)              # run serial: the worker was asked to stop and has


class _Picture(QWidget):
    """The picture area: the preview fitted into it (cut to its clean rectangle, or whole with that
    rectangle drawn), a line of text, and a thin bar while something runs."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(PICTURE_H)
        self._image: QImage | None = None
        self._rectangle: tuple[int, int, int, int] | None = None
        self._auto_crop = True
        self._text = ""
        self._progress: float | None = None

    def set_preview(self, rgb: np.ndarray, rectangle: tuple[int, int, int, int]) -> None:
        h, w = rgb.shape[:2]
        rgb = np.ascontiguousarray(rgb)
        self._image = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
        self._rectangle = rectangle
        self.update()

    def set_auto_crop(self, on: bool) -> None:
        self._auto_crop = on
        self.update()

    def set_busy(self, text: str, progress: float | None) -> None:
        """``text`` under a bar filled to ``progress`` (0 to 1); None for no bar, "" for no text."""
        self._text, self._progress = text, progress
        self.update()

    def shown_rect(self) -> QRectF | None:
        """Where the picture is drawn, in widget coordinates (tests look at it)."""
        if self._image is None:
            return None
        if self._auto_crop and self._rectangle is not None:
            w, h = self._rectangle[2], self._rectangle[3]
        else:
            w, h = self._image.width(), self._image.height()
        if w <= 0 or h <= 0:
            return None
        scale = min(self.width() / w, self.height() / h)
        return QRectF((self.width() - w * scale) / 2, (self.height() - h * scale) / 2, w * scale, h * scale)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(theme.BG_PHOTO))
        where = self.shown_rect()
        if where is not None:
            if self._auto_crop and self._rectangle is not None:
                p.drawImage(where, self._image, QRectF(*self._rectangle))
            else:
                p.drawImage(where, self._image, QRectF(self._image.rect()))
                if self._rectangle is not None and self._rectangle[2] > 0:
                    scale = where.width() / self._image.width()
                    x, y, w, h = self._rectangle
                    pen = QPen(QColor(theme.TEXT), 1, Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRect(QRectF(where.x() + x * scale, where.y() + y * scale, w * scale, h * scale))
            if self._progress is not None:  # the full size is being made: the preview steps back
                dim = QColor(theme.BG_PHOTO)
                dim.setAlphaF(0.65)
                p.fillRect(self.rect(), dim)
        middle = self.height() / 2
        if self._progress is not None:
            track = QRectF((self.width() - _BAR_W) / 2, middle - 14, _BAR_W, _BAR_H)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.LINE_STRONG))
            p.drawRoundedRect(track, 2, 2)
            p.setBrush(QColor(theme.ICON_ACTIVE_BG))
            p.drawRoundedRect(QRectF(track.x(), track.y(), _BAR_W * min(1.0, max(0.0, self._progress)), _BAR_H), 2, 2)
        if self._text:
            p.setPen(QColor(theme.TEXT_DIM))
            top = middle if self._progress is not None else middle - 20
            p.drawText(QRectF(20, top, self.width() - 40, 40),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                       self._text)


class PanoramaDialog(QDialog):
    """``photos`` are the selected photos in their order (``panofile.frames``). After it closed, ``made`` is
    the panorama's path (None when none was written) and ``used`` the photos that went into it."""

    def __init__(self, photos: list[Path], parent: QWidget | None = None):
        super().__init__(parent)
        self._photos = [Path(p) for p in photos]
        self.made: Path | None = None
        self.used: list[Path] = []
        self.setObjectName("panoramaDialog")
        self.setWindowTitle("Panorama")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setFixedWidth(DIALOG_W)
        self.setStyleSheet(_style_sheet() + f'\n#dlgFrame QLabel[role="warn"] {{ color: {theme.STATUS_WARN}; }}')

        self._preview: Preview | None = None
        self._state = "looking"   # looking, preview, making, failed
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._serial = 0
        self._close_result: int | None = None
        self._relay = _Relay(self)
        self._relay.step.connect(self._on_step)
        self._relay.looked.connect(self._on_looked)
        self._relay.made.connect(self._on_made)
        self._relay.failed.connect(self._on_failed)
        self._relay.stopped.connect(self._on_stopped)

        frame = QFrame()
        frame.setObjectName("dlgFrame")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self._header = build_header("Panorama", self.reject)
        layout.addWidget(self._header)

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(22, 18, 22, 14)
        v.setSpacing(8)
        self.notice = _label("", "warn")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.hide()
        self.picture = _Picture()
        self.size_label = QLabel("")
        self.crop_row = OptionRow("Auto crop", "Cuts the uneven edges away")
        self.crop_row.setChecked(True)
        self.crop_row.toggled.connect(self._on_auto_crop)
        self.name_label = _label("", "dim")
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        for widget in (self.notice, self.picture, self.size_label, self.crop_row, self.name_label):
            v.addWidget(widget)
        layout.addWidget(body)

        footer = QWidget()
        footer.setObjectName("dlgFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(22, 12, 22, 14)
        row.setSpacing(10)
        row.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self.reject)
        self.create_button = QPushButton("Create panorama")
        self.create_button.setObjectName("primary")
        self.create_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.create_button.clicked.connect(self.create)
        row.addWidget(self.cancel_button)
        row.addWidget(self.create_button)
        layout.addWidget(footer)

        self._show_state()
        self._start(self._look)

    # ---- what is shown ---------------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    def auto_crop(self) -> bool:
        return self.crop_row.isChecked()

    def _show_state(self) -> None:
        state = self._state
        ready = state == "preview"
        self.size_label.setVisible(state in ("preview", "making"))
        self.crop_row.setVisible(state in ("preview", "making"))
        self.name_label.setVisible(state in ("preview", "making"))
        self.crop_row.setEnabled(ready)
        self.create_button.setVisible(state in ("looking", "preview"))
        self.create_button.setEnabled(ready)
        self.cancel_button.setText("Close" if state == "failed" else "Cancel")
        if state == "looking":
            self.picture.set_busy(f"Looking at the {len(self._photos)} photos…", 0.0)
        elif ready:
            self.picture.set_busy("", None)
            self._show_size()
        self.adjustSize()

    def _show_size(self) -> None:
        preview = self._preview
        if preview is None:
            return
        if self.auto_crop():
            w, h = preview.rectangle[2], preview.rectangle[3]
        else:
            h, w = preview.rgb.shape[:2]
        self.size_label.setText(size_text(len(self.used), w * preview.scale, h * preview.scale))

    def _on_auto_crop(self, on: bool) -> None:
        self.picture.set_auto_crop(on)
        self._show_size()

    # ---- the worker ------------------------------------------------------------------------------
    def _start(self, work) -> None:
        self._serial += 1
        self._cancel = threading.Event()
        serial, relay, cancel = self._serial, self._relay, self._cancel

        def run() -> None:
            try:
                work(serial, relay, cancel)
            except panorama.Cancelled:
                relay.stopped.emit(serial)
            except panorama.PanoramaError as refused:
                relay.failed.emit(serial, str(refused), tuple(refused.left_out))
            except BaseException as exc:  # never leave the window waiting
                if cancel.is_set():
                    relay.stopped.emit(serial)
                else:
                    reason = str(exc) or type(exc).__name__
                    if reason.startswith(("b'", 'b"')) and reason[-1] == reason[1]:  # rawpy reports bytes
                        reason = reason[2:-1]
                    relay.failed.emit(serial, reason, ())

        self._thread = threading.Thread(target=run, name="fotothiki-panorama", daemon=True)
        self._thread.start()

    def _look(self, serial: int, relay: _Relay, cancel: threading.Event) -> None:
        photos = self._photos
        total = len(photos) + 2
        smalls, widths = [], []
        for done, photo in enumerate(photos):
            if cancel.is_set():
                raise panorama.Cancelled()
            copy, full_size = panofile.small(photo)
            smalls.append(copy)
            widths.append(full_size[0])
            relay.step.emit(serial, done + 1, total)
        registration = panorama.register(smalls, cancelled=cancel.is_set)
        relay.step.emit(serial, total - 1, total)
        joined = panorama.compose(registration, lambda i: smalls[i], max_pixels=PREVIEW_MAX_PIXELS,
                                  cancelled=cancel.is_set)
        raw = panofile.scene_referred([photos[i] for i in registration.used])
        scale = panorama.size_at(registration, widths[registration.used[0]])[0] / joined.size[0]
        rgb = panofile.picture(joined, None, raw)
        relay.looked.emit(serial, Preview(registration, rgb, panorama.clean_rectangle(joined.mask), scale, raw))

    def _make(self, crop: bool, serial: int, relay: _Relay, cancel: threading.Event) -> None:
        preview, photos = self._preview, self._photos
        joined = panorama.compose(preview.registration, lambda i: panofile.full(photos[i]),
                                  progress=lambda done, total: relay.step.emit(serial, done, total),
                                  cancelled=cancel.is_set)
        rectangle = panorama.clean_rectangle(joined.mask) if crop else None
        rgb = panofile.picture(joined, rectangle, preview.raw)
        del joined
        if cancel.is_set():
            raise panorama.Cancelled()
        relay.made.emit(serial, panofile.write(rgb, photos[preview.registration.used[0]]))

    def _finish_thread(self) -> None:
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _closing(self) -> bool:
        """True when the window was only waiting for the worker to close: it closes now."""
        if self._close_result is None:
            return False
        result, self._close_result = self._close_result, None
        super().done(result)
        return True

    # ---- what the worker reports -----------------------------------------------------------------
    def _on_step(self, serial: int, done: int, total: int) -> None:
        if serial != self._serial or self._close_result is not None:
            return
        if self._state == "looking":
            self.picture.set_busy(f"Looking at the {len(self._photos)} photos…", done / total)
        elif self._state == "making":
            count = total - 1  # the last step is the blending and the writing
            if done < count:
                text = f"Joining photo {done + 1} of {count}…"
            else:
                text = "Writing the panorama…"
            self.picture.set_busy(text, done / total)

    def _on_looked(self, serial: int, preview: Preview) -> None:
        if serial != self._serial:
            return
        self._finish_thread()
        if self._closing():
            return
        self._preview = preview
        photos = self._photos
        self.used = [photos[i] for i in preview.registration.used]
        left = [photos[i].name for i in preview.registration.left_out]
        if left:
            self.notice.setText(left_out_text(left, len(photos)))
            self.notice.show()
            self.create_button.setText(f"Create panorama from {plural(len(self.used), 'photo')}")
        first = self.used[0]
        self.name_label.setText(f"Saved as {panofile.target(first).name} next to {first.name}")
        self.picture.set_preview(preview.rgb, preview.rectangle)
        self.picture.set_auto_crop(self.auto_crop())
        self._state = "preview"
        self._show_state()

    def _on_failed(self, serial: int, message: str, left_out: tuple) -> None:
        if serial != self._serial:
            return
        self._finish_thread()
        if self._closing():
            return
        made_nothing = "Nothing was made."
        if self._state == "making":
            message = f"The panorama could not be made: {message}"
        self.notice.hide()
        self.picture.set_busy(f"{message} {made_nothing}", None)
        self._state = "failed"
        self._show_state()

    def _on_made(self, serial: int, path: Path) -> None:
        if serial != self._serial:
            return
        self._finish_thread()
        self.made = Path(path)
        self._close_result = None
        super().done(QDialog.DialogCode.Accepted)

    def _on_stopped(self, serial: int) -> None:
        if serial != self._serial:
            return
        self._finish_thread()
        self._closing()

    # ---- the buttons -----------------------------------------------------------------------------
    def create(self) -> None:
        """Make the panorama at full size and write it; the window closes when it is there."""
        if self._state != "preview" or self._preview is None:
            return
        self._state = "making"
        self._show_state()
        self.picture.set_busy(f"Joining photo 1 of {len(self.used)}…", 0.0)
        crop = self.auto_crop()  # read here: the worker never touches a widget
        self._start(lambda serial, relay, cancel: self._make(crop, serial, relay, cancel))

    def is_running(self) -> bool:
        return self._thread is not None

    def done(self, result: int) -> None:
        """Every way of closing ends here: while a worker runs it is asked to stop first and the window
        stays until it has. A panorama that was being made is then not written."""
        if self._thread is not None:
            self._cancel.set()
            self.cancel_button.setEnabled(False)
            self.create_button.setEnabled(False)
            self.picture.set_busy("Stopping…", None)
            self._close_result = result
            return
        super().done(result)

    def shutdown(self) -> None:
        """Stop a running worker and wait for it (the application is quitting)."""
        self._serial += 1
        self._cancel.set()
        self._finish_thread()

    def mousePressEvent(self, event) -> None:
        if not drag_window_by_header(self, self._header, event):
            super().mousePressEvent(event)


def make_panorama_dialog(photos: list[Path], parent: QWidget | None = None) -> PanoramaDialog:
    """The one place the window is constructed (tests and the screenshot script go through it)."""
    return PanoramaDialog(photos, parent)
