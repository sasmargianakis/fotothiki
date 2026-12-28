"""Small Before / After pictures of one photo for the Apply preset dialog, drawn on a worker thread.

The photo is decoded once (half size, then decimated to a few hundred px) and kept; each request renders the two
looks from those pixels. Requests are numbered: a picture that arrives after a newer request is dropped."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage

from ..core import develop, effects
from ..core.decode import load_source
from ..core.develop import EditSettings


class _Small:
    def __init__(self, linear: np.ndarray, scene: bool, full_size: tuple[int, int]):
        self.linear, self.scene, self.full_size = linear, scene, full_size
        self.local = develop.local_luminance(linear, develop.build_local_model(linear))


def render_settings(small: _Small, settings: EditSettings) -> QImage:
    rgb = develop.render(small.linear, small.local, settings, small.scene)
    if effects.active(settings):
        rgb = effects.apply(rgb, settings, effects.Frame(tuple(float(v) for v in small.full_size)))
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class _Relay(QObject):
    done = Signal(int, object, object)  # serial, before QImage | None, after QImage | None


class _Task(QRunnable):
    def __init__(self, owner: "PresetPreviewer", serial: int, path: Path, before: EditSettings, after: EditSettings | None):
        super().__init__()
        self.setAutoDelete(True)
        self._owner, self._serial, self._path, self._before, self._after = owner, serial, path, before, after

    def run(self) -> None:
        owner = self._owner
        before = after = None
        if self._serial == owner.serial:  # nobody asked for something newer meanwhile
            try:
                small = owner.small_of(self._path)
                before = render_settings(small, self._before)
                if self._after is not None and self._serial == owner.serial:
                    after = render_settings(small, self._after)
            except Exception:
                before = after = None
        try:
            owner.relay.done.emit(self._serial, before, after)
        except RuntimeError:
            pass


class PresetPreviewer(QObject):
    rendered = Signal(object, object)  # before QImage | None, after QImage | None

    def __init__(self, long_side: int, parent: QObject | None = None):
        super().__init__(parent)
        self._long_side = long_side
        self.serial = 0
        self.relay = _Relay(self)
        self.relay.done.connect(self._on_done)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._small: tuple[Path, _Small] | None = None  # only touched by the worker thread

    def small_of(self, path: Path) -> _Small:
        if self._small is None or self._small[0] != path:
            source = load_source(path, half_size=True)
            step = max(1, -(-max(source.linear.shape[:2]) // self._long_side))
            linear = np.ascontiguousarray(source.linear[::step, ::step])
            self._small = (path, _Small(linear, source.scene_referred, source.full_size))
        return self._small[1]

    def request(self, path: Path, before: EditSettings, after: EditSettings | None) -> None:
        self.serial += 1
        self._pool.start(_Task(self, self.serial, Path(path), before, after))

    def _on_done(self, serial: int, before, after) -> None:
        if serial == self.serial:
            self.rendered.emit(before, after)

    def shutdown(self) -> None:
        self.serial += 1
        self._pool.waitForDone(10000)
