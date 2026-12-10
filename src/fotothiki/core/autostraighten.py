"""Auto straighten for one photo file: measure its tilt and work out its new settings. No Qt.

``core/straighten.py`` has the maths; this module is the part a batch needs around it: the decoded
photo's size without decoding it, and the new edit settings for a measurement. Nothing is written here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from . import crop as cropmod
from . import straighten
from .develop import EditSettings
from .library import is_raw

_EXIF_ORIENTATION = 0x0112


def photo_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of the photo as the app decodes it (upright, at full resolution), read from the
    file's header only. None when it cannot be read."""
    path = Path(path)
    try:
        if is_raw(path):
            import rawpy

            with rawpy.imread(str(path)) as raw:
                sizes = raw.sizes
                w, h = sizes.iwidth, sizes.iheight
                if sizes.flip in (5, 6):  # LibRaw: turned a quarter, which postprocess applies
                    w, h = h, w
                return int(w), int(h)
        from PIL import Image

        with Image.open(path) as image:
            w, h = image.size
            if image.getexif().get(_EXIF_ORIENTATION, 1) in (5, 6, 7, 8):
                w, h = h, w
            return int(w), int(h)
    except Exception:  # unreadable files are the caller's "left alone"
        return None


@dataclass(frozen=True)
class Outcome:
    path: Path
    measurement: straighten.Measurement
    size: tuple[int, int] | None  # decoded size, for ``with_angle``

    @property
    def found(self) -> bool:
        return self.measurement.found and self.size is not None


def measure_file(path: Path, flip: bool, turns: int, lens=None) -> Outcome:
    """Measure ``path`` as it looks with the given flip and quarter turns (and lens correction, a
    ``core.lens.LensSettings``). Never raises."""
    path = Path(path)
    try:
        measurement = straighten.measure_photo(path, flip, turns, lens)
    except Exception:  # a file that cannot be previewed is left alone
        measurement = straighten.NOT_SURE
    size = photo_size(path) if measurement.found else None
    return Outcome(path, measurement, size)


def straightened(settings: EditSettings, outcome: Outcome) -> EditSettings | None:
    """``settings`` with the measured angle, or None when the outcome is not usable."""
    if not outcome.found:
        return None
    crop = cropmod.with_angle(settings.crop, outcome.measurement.angle, outcome.size)
    return replace(settings, crop=crop)
