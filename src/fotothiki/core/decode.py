"""Decode a photo file into linear 16-bit RGB for the tone pipeline. No Qt."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image, ImageOps

from . import cloud, largedng
from .library import is_raw


@dataclass(frozen=True)
class Source:
    linear: np.ndarray       # uint16, height x width x 3, linear light, sRGB primaries
    scene_referred: bool     # True for RAW (needs the base curve), False for JPEG/PNG/TIFF/WebP
    full_size: tuple[int, int]  # (width, height) of the photo at full resolution
    # A file too big to develop whole (a stitched panorama) is worked on smaller: each side of the
    # original is this many times longer than ``full_size``. 1 for every ordinary photo.
    reduced: int = 1


def _srgb_to_linear_table() -> np.ndarray:
    v = np.arange(256, dtype=np.float64) / 255.0
    lin = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
    return np.round(lin * 65535.0).astype(np.uint16)


_SRGB_TO_LINEAR = _srgb_to_linear_table()


# The most pixels a photo is worked on at "full" size. The largest camera photos (about 60 MP) fit;
# a bigger file that LibRaw cannot take in one piece is shrunk by a whole factor to fit.
MAX_WORKING_PIXELS = 64_000_000


def _develop(raw: rawpy.RawPy, half_size: bool = False, **options) -> np.ndarray:
    return raw.postprocess(
        **options,
        half_size=half_size,
        use_camera_wb=True,
        no_auto_bright=True,
        gamma=(1, 1),
        output_bps=16,
        output_color=rawpy.ColorSpace.sRGB,
    )


def reduction_for(width: int, height: int, max_pixels: int = MAX_WORKING_PIXELS) -> int:
    """The smallest whole factor that brings ``width`` x ``height`` within ``max_pixels``."""
    factor = 1
    while (width // factor) * (height // factor) > max_pixels:
        factor += 1
    return factor


def _develop_band(raw: rawpy.RawPy) -> np.ndarray:
    return _develop(raw, adjust_maximum_thr=0.0)


def _load_large_dng(path: Path, layout: largedng.Layout, half_size: bool) -> Source:
    """A DNG LibRaw cannot develop whole, developed band by band at a reduced size."""
    factor = reduction_for(layout.width, layout.height, MAX_WORKING_PIXELS)
    # LibRaw lowers the white point of a file whose brightest pixel is well below it; done per band
    # that would light the bands differently, so it is turned off (a panorama reaches white anyway).
    linear = largedng.decode(path, factor * 2 if half_size else factor, _develop_band, layout)
    full = (layout.width // factor, layout.height // factor)
    return Source(np.ascontiguousarray(linear), True, full, factor)


def load_source(path: Path, half_size: bool = False, *, allow_preview: bool = True) -> Source:
    """Read ``path``. ``half_size`` gives a RAW at half resolution, roughly ten times faster. A photo whose
    original is on the storage only is read from the original brought for use, else from its preview
    (``core/cloud.py``). Export and sharing require an original even if the cache changes while they run."""
    path = Path(path)
    elsewhere = cloud.source_of(path)
    if elsewhere is not None:
        kind, file = elsewhere
        if kind == "preview":
            if not allow_preview:
                raise ValueError(f"{path.name} is on the storage only.")
            from . import preview  # preview imports this module

            return preview.read(file)
        path = file
    if is_raw(path):
        try:
            with rawpy.imread(str(path)) as raw:
                linear = _develop(raw, half_size)
        except rawpy.LibRawTooBigError as too_big:
            try:
                layout = largedng.read_layout(path)
            except largedng.NotTiledLinearDng:
                raise too_big from None
            return _load_large_dng(path, layout, half_size)
        h, w = linear.shape[:2]
        full = (w * 2, h * 2) if half_size else (w, h)
        return Source(np.ascontiguousarray(linear), True, full)

    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        linear = _SRGB_TO_LINEAR[np.asarray(img)]
    return Source(linear, False, (linear.shape[1], linear.shape[0]))
