"""A photo's preview for storage sync (#23): what a device that does not keep the original shows and edits.

A preview is the photo without edits, at most ``PX`` pixels on the long side: its linear 16-bit data put through a
gamma 3 curve (``x ** (1/3)``) and kept as an 8-bit lossless PNG. Read back, the curve is undone (``x ** 3``), so the
editor gets ordinary linear 16-bit data and ``develop`` needs no change. Measured in
docs/design/android-test-build.md ("What a preview is"): an edit made on it is within 1 to 2 steps of 255 of the
same edit on the exact data, at about 5 MB for a 24 MP photo; chosen by the owner on 2026-12-13.

A small text chunk in the PNG says whether the data is scene-referred (RAW) and how large the original is. No Qt.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
from PIL import Image, PngImagePlugin

from . import decode, develop

PX = 2000  # the long side of a preview
SUFFIX = ".png"
_KEY = "fotothiki-preview"
_VERSION = 1

# The 256 codes back to linear 16-bit: exact, and much faster than a power per pixel.
_FROM_CODE = np.clip(np.rint((np.arange(256, dtype=np.float64) / 255.0) ** 3 * 65535.0), 0, 65535).astype(np.uint16)


class PreviewError(Exception):
    """The data is not a preview this app can read."""


def encode(linear: np.ndarray) -> np.ndarray:
    """Linear 16-bit RGB to the 8-bit gamma 3 codes."""
    scaled = np.cbrt(linear.astype(np.float32) * np.float32(1.0 / 65535.0))
    return np.clip(np.rint(scaled * 255.0), 0, 255).astype(np.uint8)


def decode_codes(codes: np.ndarray) -> np.ndarray:
    """The 8-bit gamma 3 codes back to linear 16-bit RGB."""
    return _FROM_CODE[codes]


def fit(linear: np.ndarray, px: int = PX) -> np.ndarray:
    """``linear`` scaled down so that its long side is at most ``px`` (never up)."""
    h, w = linear.shape[:2]
    if max(h, w) <= px:
        return linear
    scale = px / max(h, w)
    return develop.resample(linear, (max(1, round(w * scale)), max(1, round(h * scale))))


def from_source(source: decode.Source, px: int = PX) -> bytes:
    """The preview of an already decoded photo, as PNG bytes."""
    codes = encode(fit(source.linear, px))
    info = PngImagePlugin.PngInfo()
    width, height = source.full_size
    reduced = max(1, int(source.reduced))
    about = {"v": _VERSION, "scene": bool(source.scene_referred), "w": width * reduced, "h": height * reduced}
    info.add_text(_KEY, json.dumps(about, separators=(",", ":")))
    out = io.BytesIO()
    Image.fromarray(codes, "RGB").save(out, "PNG", optimize=True, pnginfo=info)
    return out.getvalue()


def make(path: Path | str, px: int = PX) -> bytes:
    """The preview of the photo at ``path``. A RAW file is developed at half size, as the screens show it: still
    larger than a preview for every camera, and about ten times faster than the whole file."""
    path = Path(path)
    source = decode.load_source(path, half_size=True)
    if source.scene_referred and max(source.linear.shape[:2]) < px:  # a small sensor: the whole file
        source = decode.load_source(path)
    return from_source(source, px)


def read(data: bytes | Path | str) -> decode.Source:
    """A preview back as a ``decode.Source`` (linear 16-bit, scene-referred or not, the original's size).
    ``PreviewError`` for anything that is not one."""
    try:
        raw = Path(data).read_bytes() if isinstance(data, (str, Path)) else data
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG" or image.mode != "RGB":
                raise PreviewError("That is not a preview.")
            about = json.loads(image.text.get(_KEY, "") or "null")
            codes = np.asarray(image)
    except PreviewError:
        raise
    except (OSError, ValueError, SyntaxError) as exc:
        raise PreviewError("That is not a preview.") from exc
    if not isinstance(about, dict) or about.get("v") != _VERSION:
        raise PreviewError("That is not a preview this version of the app can read.")
    height, width = codes.shape[:2]
    full = (int(about.get("w") or width), int(about.get("h") or height))
    return decode.Source(np.ascontiguousarray(decode_codes(codes)), bool(about.get("scene")), full)


__all__ = ["PX", "SUFFIX", "PreviewError", "decode_codes", "encode", "fit", "from_source", "make", "read"]
