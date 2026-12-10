"""Write small DNG files laid out like Lightroom's stitched panoramas, as stand-ins in tests."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import rawpy

_RATIONAL, _SRATIONAL, _SHORT, _LONG, _BYTE, _ASCII = 5, 10, 3, 4, 1, 2


def _rationals(values, signed=False):
    fmt = "i" if signed else "I"
    out = b""
    for v in values:
        out += struct.pack("<" + fmt * 2, int(round(v * 10000)), 10000)
    return out


def write_linear_dng(path: Path, rgb: np.ndarray, tile=(32, 16), preview_size=(64, 10), mosaic=False,
                     tiled=True) -> Path:
    """A little-endian DNG: IFD0 holds a small RGB preview of ``preview_size`` (deliberately not the
    picture's shape, as in Lightroom's panoramas) and points at one SubIFD with ``rgb`` (uint16,
    height x width x 3) as an uncompressed tiled LinearRaw image. ``mosaic`` marks it a CFA image
    instead, ``tiled=False`` stores it in one strip."""
    h, w = rgb.shape[:2]
    tw, tl = tile
    blobs: list[bytes] = []  # data placed after the directories

    def entry(tag, typ, values):
        if typ == _ASCII:
            data = values.encode() + b"\0"
            count = len(data)
        elif typ in (_RATIONAL, _SRATIONAL):
            data = _rationals(values, typ == _SRATIONAL)
            count = len(values)
        else:
            fmt = {_SHORT: "H", _LONG: "I", _BYTE: "B"}[typ]
            data = struct.pack(f"<{len(values)}{fmt}", *values)
            count = len(values)
        return [tag, typ, count, data]

    pw, ph = preview_size
    preview = np.zeros((ph, pw, 3), np.uint8)
    preview[:, : pw // 2] = (200, 30, 30)

    if tiled:
        tiles = []
        for ty in range(0, h, tl):
            for tx in range(0, w, tw):
                block = np.zeros((tl, tw, 3), np.uint16)
                part = rgb[ty: ty + tl, tx: tx + tw]
                block[: part.shape[0], : part.shape[1]] = part
                tiles.append(block.astype("<u2").tobytes())
    else:
        tiles = [rgb.astype("<u2").tobytes()]

    raw_ifd = [
        entry(254, _LONG, [0]),
        entry(256, _LONG, [w]),
        entry(257, _LONG, [h]),
        entry(258, _SHORT, [16, 16, 16]),
        entry(259, _SHORT, [1]),
        entry(262, _SHORT, [32803 if mosaic else 34892]),
        entry(277, _SHORT, [3]),
        entry(284, _SHORT, [1]),
        entry(50714, _RATIONAL, [0, 0, 0]),
        entry(50717, _LONG, [65535, 65535, 65535]),
        entry(50719, _RATIONAL, [0, 0]),
        entry(50720, _RATIONAL, [w, h]),
    ]
    if tiled:
        raw_ifd += [
            entry(322, _LONG, [tw]),
            entry(323, _LONG, [tl]),
            entry(324, _LONG, [0] * len(tiles)),  # offsets, filled in below
            entry(325, _LONG, [len(t) for t in tiles]),
        ]
    else:
        raw_ifd += [entry(273, _LONG, [0]), entry(278, _LONG, [h]), entry(279, _LONG, [len(tiles[0])])]
    ifd0 = [
        entry(254, _LONG, [1]),
        entry(256, _LONG, [pw]),
        entry(257, _LONG, [ph]),
        entry(258, _SHORT, [8, 8, 8]),
        entry(259, _SHORT, [1]),
        entry(262, _SHORT, [2]),
        entry(271, _ASCII, "Sony"),
        entry(272, _ASCII, "ILCE-7C"),
        entry(273, _LONG, [0]),       # preview offset, filled in below
        entry(274, _SHORT, [1]),
        entry(277, _SHORT, [3]),
        entry(278, _LONG, [ph]),
        entry(279, _LONG, [preview.size]),
        entry(284, _SHORT, [1]),
        entry(330, _LONG, [0]),       # SubIFD offset, filled in below
        entry(50706, _BYTE, [1, 4, 0, 0]),
        entry(50707, _BYTE, [1, 1, 0, 0]),
        entry(50708, _ASCII, "Sony ILCE-7C"),
        # camera space = XYZ (D65) scaled to a white of 1, so the colours stay close to the input
        entry(50721, _SRATIONAL, [3.2406, -1.5372, -0.4986, -0.9689, 1.8758, 0.0415, 0.0557, -0.2040, 1.0570]),
        entry(50728, _RATIONAL, [1, 1, 1]),
        entry(50778, _SHORT, [21]),
    ]

    def ifd_bytes(entries, start, next_ifd=0):
        """Directory at ``start`` followed by its own out-of-line values."""
        table = struct.pack("<H", len(entries))
        extra = b""
        base = start + 2 + 12 * len(entries) + 4
        for tag, typ, count, data in sorted(entries, key=lambda e: e[0]):
            if len(data) <= 4:
                value = data.ljust(4, b"\0")
            else:
                if (base + len(extra)) % 2:
                    extra += b"\0"
                value = struct.pack("<I", base + len(extra))
                extra += data
            table += struct.pack("<HHI", tag, typ, count) + value
        return table + struct.pack("<I", next_ifd) + extra

    def set_values(entries, tag, values):
        for e in entries:
            if e[0] == tag:
                e[3] = struct.pack(f"<{len(values)}I", *values)

    # lay out: header, IFD0, raw IFD, preview, tiles; sizes do not depend on the offsets filled in
    ifd0_at = 8
    raw_at = ifd0_at + len(ifd_bytes(ifd0, ifd0_at))
    raw_at += raw_at % 2
    data_at = raw_at + len(ifd_bytes(raw_ifd, raw_at))
    data_at += data_at % 2
    set_values(ifd0, 273, [data_at])
    set_values(ifd0, 330, [raw_at])
    offsets, pos = [], data_at + preview.size
    for t in tiles:
        pos += pos % 2
        offsets.append(pos)
        pos += len(t)
    set_values(raw_ifd, 324 if tiled else 273, offsets)

    out = bytearray(b"II*\x00" + struct.pack("<I", ifd0_at))
    out += ifd_bytes(ifd0, ifd0_at)
    out += b"\0" * (raw_at - len(out))
    out += ifd_bytes(raw_ifd, raw_at)
    out += b"\0" * (data_at - len(out))
    out += preview.tobytes()
    for off, t in zip(offsets, tiles):
        out += b"\0" * (off - len(out))
        out += t
    Path(path).write_bytes(bytes(out))
    return Path(path)


def scene(width: int, height: int, empty_corners: bool = False) -> np.ndarray:
    """A smooth, varied linear picture; ``empty_corners`` blacks out two corners as in a panorama."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    r = 6000 + 20000 * (x / width)
    g = 8000 + 18000 * (y / height)
    b = 5000 + 10000 * (0.5 + 0.5 * np.sin(x / 7.0 + y / 11.0))
    rgb = np.stack([r, g, b], axis=-1).astype(np.uint16)
    if empty_corners:
        rgb[: height // 3, : width // 3] = 0
        rgb[-height // 3:, -width // 3:] = 0
    return rgb


class _Refusing:
    """A file opened by path whose picture LibRaw refuses to develop, as with a 300-megapixel
    panorama: it opens and gives its preview, but developing it fails."""

    def __init__(self, raw):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._raw.close()

    def __getattr__(self, name):
        if name in ("postprocess", "raw_image", "raw_image_visible", "unpack"):
            raise rawpy.LibRawTooBigError(b"Image too big for processing")
        return getattr(self._raw, name)


def refuse_by_path(monkeypatch):
    """LibRaw refuses every file opened by path; the bands, handed over in memory, still go through.
    Gives the real ``rawpy.imread``."""
    real = rawpy.imread

    def imread(path_or_file, *args, **kwargs):
        raw = real(path_or_file, *args, **kwargs)
        return _Refusing(raw) if isinstance(path_or_file, str) else raw

    monkeypatch.setattr(rawpy, "imread", imread)
    return real
