"""Decode DNG files that are too big for LibRaw in one piece, such as stitched panoramas. No Qt.

LibRaw refuses a raw image whose working buffer would pass about 2 GB ("Image too big for
processing"); a 300-megapixel Lightroom panorama is far past that. Such a DNG keeps its picture in
tiles, so it is cut into bands of tile rows. Each band is written out as a small DNG of its own (the
original's colour tags plus that band's tiles, copied byte for byte) and developed by LibRaw exactly
like any other raw file. Every band is shrunk by a whole factor as it comes out and the bands are
stacked, so the whole picture is never held at full size. The original file is only ever read.

Only linear DNGs (already demosaiced, as Lightroom writes panoramas and HDR merges) are cut this
way: a sensor (Bayer) image cannot be developed in separate bands without seams.
"""

from __future__ import annotations

import io
import math
import os
import struct
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np
import rawpy

# TIFF field types -> size in bytes of one value
_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
_SHORT, _LONG = 3, 4

_NEW_SUBFILE_TYPE = 254
_IMAGE_WIDTH, _IMAGE_LENGTH = 256, 257
_PHOTOMETRIC = 262
_SAMPLES_PER_PIXEL = 277
_TILE_WIDTH, _TILE_LENGTH, _TILE_OFFSETS, _TILE_BYTE_COUNTS = 322, 323, 324, 325
_SUB_IFDS = 330
_DNG_VERSION = 50706
_ACTIVE_AREA = 50829
_LINEAR_RAW = 34892

# Tags of the first directory that are not copied into a band: they describe the small preview
# stored there, point at other parts of the file, or hold checksums of the whole picture.
_IFD0_SKIP = {
    254, 255, 256, 257, 258, 259, 262, 273, 277, 278, 279, 284, 322, 323, 324, 325, 330, 339,
    513, 514, 700, 34665, 34853, 50740, 50781, 50972, 50973, 51111,
}
# Tags of the raw directory that are not copied: replaced per band, or describing the whole picture.
_RAW_SKIP = {_IMAGE_LENGTH, _TILE_OFFSETS, _TILE_BYTE_COUNTS, _ACTIVE_AREA, 50719, 50720, 50780, 51110, 51111}

# Largest band LibRaw is given, in pixels; with 4 bands at once that keeps memory near 1.5 GB.
_BAND_PIXELS = 6_000_000
_MIN_BAND_HEIGHT = 32  # LibRaw takes no picture under 22 rows
_WORKERS = max(1, min(4, (os.cpu_count() or 1)))


class NotTiledLinearDng(Exception):
    """The file is not a DNG whose picture is a tiled linear (demosaiced) image."""


@dataclass(frozen=True)
class _Entry:
    tag: int
    type: int
    count: int
    data: bytes  # the values, in the file's byte order


@dataclass(frozen=True)
class Layout:
    """Where a tiled linear DNG keeps its picture."""
    byte_order: str          # "<" or ">"
    ifd0: tuple[_Entry, ...]
    raw: tuple[_Entry, ...]
    width: int
    height: int
    tile_width: int
    tile_length: int
    tile_offsets: tuple[int, ...]
    tile_byte_counts: tuple[int, ...]

    @property
    def tiles_across(self) -> int:
        return -(-self.width // self.tile_width)

    @property
    def tile_rows(self) -> int:
        return -(-self.height // self.tile_length)


def _values(entry: _Entry, bo: str) -> tuple[int, ...]:
    fmt = {_SHORT: "H", _LONG: "I", 1: "B", 16: "Q"}.get(entry.type)
    if fmt is None:
        return ()
    return struct.unpack(f"{bo}{entry.count}{fmt}", entry.data)


def _read_ifd(fh: BinaryIO, offset: int, bo: str) -> tuple[_Entry, ...]:
    fh.seek(offset)
    (count,) = struct.unpack(bo + "H", fh.read(2))
    raw = fh.read(12 * count)
    entries = []
    for i in range(count):
        tag, typ, n, value = struct.unpack(bo + "HHI4s", raw[12 * i: 12 * i + 12])
        size = _TYPE_SIZE.get(typ, 1) * n
        if size <= 4:
            data = value[:size]
        else:
            here = fh.tell()
            fh.seek(struct.unpack(bo + "I", value)[0])
            data = fh.read(size)
            fh.seek(here)
        entries.append(_Entry(tag, typ, n, data))
    return tuple(entries)


def read_layout(path: Path) -> Layout:
    """Find the full-size picture of a DNG and check that it can be decoded in bands."""
    with open(path, "rb") as fh:
        head = fh.read(8)
        if head[:4] not in (b"II*\x00", b"MM\x00*"):
            raise NotTiledLinearDng("not a TIFF-based file")
        bo = "<" if head[:2] == b"II" else ">"
        ifd0 = _read_ifd(fh, struct.unpack(bo + "I", head[4:])[0], bo)
        tags0 = {e.tag: e for e in ifd0}
        if _DNG_VERSION not in tags0:
            raise NotTiledLinearDng("not a DNG")
        candidates = [ifd0] + [_read_ifd(fh, off, bo) for off in _values(tags0[_SUB_IFDS], bo)] \
            if _SUB_IFDS in tags0 else [ifd0]
    raw = None
    for ifd in candidates:
        t = {e.tag: e for e in ifd}
        if _NEW_SUBFILE_TYPE in t and _values(t[_NEW_SUBFILE_TYPE], bo)[0] & 1:
            continue  # a reduced-size preview
        if _IMAGE_WIDTH not in t or _IMAGE_LENGTH not in t:
            continue
        if raw is None or _values(t[_IMAGE_WIDTH], bo)[0] > _values({e.tag: e for e in raw}[_IMAGE_WIDTH], bo)[0]:
            raw = ifd
    if raw is None:
        raise NotTiledLinearDng("no full-size picture")
    t = {e.tag: e for e in raw}
    if _values(t[_PHOTOMETRIC], bo)[0] != _LINEAR_RAW:
        raise NotTiledLinearDng("the picture is a sensor (mosaic) image")
    if _SAMPLES_PER_PIXEL not in t or _values(t[_SAMPLES_PER_PIXEL], bo)[0] != 3:
        raise NotTiledLinearDng("the picture does not have three colour channels")
    if _TILE_OFFSETS not in t:
        raise NotTiledLinearDng("the picture is not stored in tiles")
    if _ACTIVE_AREA in t and _values(t[_ACTIVE_AREA], bo)[:2] != (0, 0):
        raise NotTiledLinearDng("the picture has masked borders")
    return Layout(
        byte_order=bo,
        ifd0=ifd0,
        raw=raw,
        width=_values(t[_IMAGE_WIDTH], bo)[0],
        height=_values(t[_IMAGE_LENGTH], bo)[0],
        tile_width=_values(t[_TILE_WIDTH], bo)[0],
        tile_length=_values(t[_TILE_LENGTH], bo)[0],
        tile_offsets=_values(t[_TILE_OFFSETS], bo),
        tile_byte_counts=_values(t[_TILE_BYTE_COUNTS], bo),
    )


def _band_dng(layout: Layout, fh: BinaryIO, first_row: int, rows: int) -> bytes:
    """A DNG holding tile rows ``first_row`` .. ``first_row + rows - 1`` of the picture."""
    bo = layout.byte_order
    across = layout.tiles_across
    index = range(first_row * across, (first_row + rows) * across)
    height = min(layout.height - first_row * layout.tile_length, rows * layout.tile_length)

    entries: dict[int, _Entry] = {}
    for e in layout.ifd0:
        if e.tag not in _IFD0_SKIP:
            entries[e.tag] = e
    for e in layout.raw:
        if e.tag not in _RAW_SKIP:
            entries[e.tag] = e
    entries[_NEW_SUBFILE_TYPE] = _Entry(_NEW_SUBFILE_TYPE, _LONG, 1, struct.pack(bo + "I", 0))
    entries[_IMAGE_LENGTH] = _Entry(_IMAGE_LENGTH, _LONG, 1, struct.pack(bo + "I", height))
    counts = [layout.tile_byte_counts[i] for i in index]
    entries[_TILE_BYTE_COUNTS] = _Entry(_TILE_BYTE_COUNTS, _LONG, len(counts), struct.pack(f"{bo}{len(counts)}I", *counts))
    entries[_TILE_OFFSETS] = _Entry(_TILE_OFFSETS, _LONG, len(counts), b"\0" * 4 * len(counts))  # filled below

    ordered = [entries[k] for k in sorted(entries)]
    ifd_size = 2 + 12 * len(ordered) + 4
    out = bytearray(8 + ifd_size)
    out[:8] = (b"II*\x00" if bo == "<" else b"MM\x00*") + struct.pack(bo + "I", 8)

    def place(data: bytes) -> int:
        if len(out) % 2:
            out.append(0)
        pos = len(out)
        out.extend(data)
        return pos

    # tile data first, so the offsets are known
    offsets = []
    for i in index:
        fh.seek(layout.tile_offsets[i])
        offsets.append(place(fh.read(layout.tile_byte_counts[i])))
    entries[_TILE_OFFSETS] = _Entry(_TILE_OFFSETS, _LONG, len(offsets), struct.pack(f"{bo}{len(offsets)}I", *offsets))
    ordered = [entries[k] for k in sorted(entries)]

    table = bytearray(struct.pack(bo + "H", len(ordered)))
    for e in ordered:
        if len(e.data) <= 4:
            value = e.data.ljust(4, b"\0")
        else:
            value = struct.pack(bo + "I", place(e.data))
        table += struct.pack(bo + "HHI", e.tag, e.type, e.count) + value
    table += b"\0\0\0\0"
    out[8: 8 + ifd_size] = table
    return bytes(out)


def _shrink(rgb: np.ndarray, factor: int) -> np.ndarray:
    """Average ``factor`` x ``factor`` blocks (a part block at the right or bottom edge is dropped)."""
    if factor == 1:
        return rgb
    h, w = rgb.shape[:2]
    h2, w2 = h // factor, w // factor
    blocks = rgb[: h2 * factor, : w2 * factor].reshape(h2, factor, w2, factor, 3)
    total = blocks.sum(axis=3, dtype=np.uint32).sum(axis=1)
    return ((total + factor * factor // 2) // (factor * factor)).astype(np.uint16)


def bands(layout: Layout, factor: int, band_pixels: int = _BAND_PIXELS) -> list[tuple[int, int]]:
    """(first tile row, tile rows) of each band: as many rows as fit in ``band_pixels``, a whole
    number of ``factor`` blocks high (so each band shrinks on its own and the bands stack without a
    seam), and never lower than LibRaw accepts."""
    step = factor // math.gcd(factor, layout.tile_length)
    while step * layout.tile_length < _MIN_BAND_HEIGHT:
        step *= 2
    rows = max(step, band_pixels // (layout.width * layout.tile_length) // step * step)
    out = [(first, min(rows, layout.tile_rows - first)) for first in range(0, layout.tile_rows, rows)]
    last_height = layout.height - out[-1][0] * layout.tile_length
    if len(out) > 1 and last_height < _MIN_BAND_HEIGHT:
        first, count = out[-2]
        out[-2:] = [(first, count + out[-1][1])]
    return out


def decode(path: Path, factor: int, develop: Callable[[rawpy.RawPy], np.ndarray],
           layout: Layout | None = None, band_pixels: int | None = None, workers: int = _WORKERS) -> np.ndarray:
    """The whole picture, shrunk by ``factor`` on each side (rounded down). ``develop`` turns each band's
    ``RawPy`` into a height x width x 3 uint16 array, as for any other raw file. Bands are developed on
    ``workers`` threads; LibRaw and numpy let go of the interpreter lock while they work."""
    path = Path(path)
    layout = layout or read_layout(path)
    def one(band: tuple[int, int]) -> np.ndarray:
        with open(path, "rb") as fh:
            data = _band_dng(layout, fh, *band)
        with rawpy.imread(io.BytesIO(data)) as raw:
            del data
            band = develop(raw)
        return _shrink(band[:, : layout.width], factor)

    todo = bands(layout, factor, _BAND_PIXELS if band_pixels is None else band_pixels)
    if workers <= 1 or len(todo) == 1:
        parts = [one(band) for band in todo]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            parts = list(pool.map(one, todo))
    out = np.concatenate(parts)
    assert out.shape[:2] == (layout.height // factor, layout.width // factor), out.shape
    return out
