"""Camera details of a photo (EXIF), read from small header reads only: no pixels are decoded.

Raster files go through Pillow; TIFF-structured raw files (ARW, CR2, NEF, DNG, PEF, SRW, ORF, RW2) are parsed
with a minimal IFD reader; CR3 (ISO BMFF) and RAF (embedded JPEG) have their own small walkers. Nothing here
raises: a file that cannot be read gives a PhotoInfo with only the name and size.
"""

from __future__ import annotations

import io
import math
import struct
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from .library import RASTER_EXTENSIONS

_TAG_MAKE = 0x010F
_TAG_MODEL = 0x0110
_TAG_DATETIME = 0x0132
_TAG_ORIENTATION = 0x0112
_TAG_EXIF_IFD = 0x8769
_TAG_GPS_IFD = 0x8825
_TAG_RW2_JPEG = 0x002E

_CR3_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8}
_MAX_VALUE_BYTES = 65536
_MAX_IFD_ENTRIES = 2000
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_PROGRAMS = {1: "Manual", 3: "Aperture priority", 4: "Shutter priority"}


@dataclass(frozen=True)
class PhotoInfo:
    camera: str | None = None
    lens: str | None = None
    focal_mm: float | None = None
    focal35: float | None = None
    aperture: float | None = None
    shutter_s: float | None = None
    iso: int | None = None
    exposure_bias: float | None = None
    exposure_program: int | None = None
    flash: int | None = None
    white_balance: int | None = None
    taken: datetime | None = None
    width: int | None = None
    height: int | None = None
    file_size: int | None = None
    file_name: str = ""
    gps: tuple[float, float] | None = None
    make: str | None = None   # the maker and the model as the file has them; ``camera`` is for people
    model: str | None = None


# ---------------------------------------------------------------- reading

class _Ref:
    """A big value (an embedded JPEG) that is read on demand rather than decoded."""

    def __init__(self, offset: int, count: int):
        self.offset = offset
        self.count = count


def _read_ifd(f, offset: int, end: str, refs=()) -> dict:
    """``{tag: value}`` for the IFD at ``offset``; empty when it cannot be read.

    ASCII gives a str, one number gives a number, several give a tuple. Rationals are floats."""
    if offset < 8:
        return {}
    f.seek(offset)
    raw = f.read(2)
    if len(raw) < 2:
        return {}
    (count,) = struct.unpack(end + "H", raw)
    if count == 0 or count > _MAX_IFD_ENTRIES:
        return {}
    data = f.read(count * 12)
    found: dict = {}
    for i in range(len(data) // 12):
        entry = data[i * 12:i * 12 + 12]
        tag, kind, n = struct.unpack(end + "HHI", entry[:8])
        size = _TYPE_SIZE.get(kind)
        if size is None or n == 0:
            continue
        total = size * n
        if tag in refs:
            found[tag] = _Ref(struct.unpack(end + "I", entry[8:12])[0], n)
            continue
        if total > _MAX_VALUE_BYTES:
            continue
        if total <= 4:
            blob = entry[8:8 + total]
        else:
            (at,) = struct.unpack(end + "I", entry[8:12])
            f.seek(at)
            blob = f.read(total)
            if len(blob) < total:
                continue
        value = _decode(kind, n, blob, end)
        if value is not None:
            found[tag] = value
    return found


def _decode(kind: int, n: int, blob: bytes, end: str):
    if kind == 2:
        return blob.split(b"\x00", 1)[0].decode("latin-1", "replace").strip()
    if kind == 7:
        return blob
    if kind in (5, 10):
        code = "I" if kind == 5 else "i"
        vals = []
        for k in range(n):
            num, den = struct.unpack(end + code + code, blob[k * 8:k * 8 + 8])
            vals.append(num / den if den else float("nan"))
    else:
        code = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i"}[kind]
        vals = list(struct.unpack(end + code * n, blob))
    return vals[0] if n == 1 else tuple(vals)


def _tiff_header(head: bytes) -> tuple[str, int] | None:
    """(byte order, IFD0 offset) for a TIFF-like header (TIFF, ORF "IIRO", RW2 "IIU\\0"), else None."""
    if len(head) < 8:
        return None
    order = head[:2]
    if order not in (b"II", b"MM"):
        return None
    end = "<" if order == b"II" else ">"
    magic = head[2:4]
    if magic not in (b"*\x00", b"\x00*", b"RO", b"OR", b"U\x00", b"\x00U"):
        return None
    return end, struct.unpack(end + "I", head[4:8])[0]


def _tiff_ifds(f) -> tuple[dict, dict, dict]:
    """(IFD0, Exif IFD, GPS IFD) of a TIFF-structured file."""
    f.seek(0)
    header = _tiff_header(f.read(8))
    if header is None:
        return {}, {}, {}
    end, first = header
    ifd0 = _read_ifd(f, first, end, refs=(_TAG_RW2_JPEG,))
    exif = _read_ifd(f, ifd0[_TAG_EXIF_IFD], end) if isinstance(ifd0.get(_TAG_EXIF_IFD), int) else {}
    gps = _read_ifd(f, ifd0[_TAG_GPS_IFD], end) if isinstance(ifd0.get(_TAG_GPS_IFD), int) else {}
    ref = ifd0.pop(_TAG_RW2_JPEG, None)
    if isinstance(ref, _Ref) and 0 < ref.count <= 8_000_000:
        f.seek(ref.offset)
        e0, ex, gp = _pillow_ifds(f.read(min(ref.count, 262144)))
        ifd0 = {**e0, **ifd0}
        exif = {**ex, **exif}
        gps = {**gp, **gps}
    return ifd0, exif, gps


def _pillow_ifds(data: bytes | Path) -> tuple[dict, dict, dict]:
    ifd0, exif, gps, _size = _pillow_read(data)
    return ifd0, exif, gps


def _pillow_read(source) -> tuple[dict, dict, dict, tuple[int, int] | None]:
    from PIL import Image  # imported here: it is slow to import and not every caller needs it

    src = io.BytesIO(source) if isinstance(source, bytes) else source
    with Image.open(src) as im:  # header only
        ex = im.getexif()
        ifd0 = {k: v for k, v in ex.items() if k not in (_TAG_EXIF_IFD, _TAG_GPS_IFD)}
        exif = dict(ex.get_ifd(_TAG_EXIF_IFD))
        gps = dict(ex.get_ifd(_TAG_GPS_IFD))
        w, h = im.size
        if ex.get(_TAG_ORIENTATION) in (5, 6, 7, 8):
            w, h = h, w
    return ifd0, exif, gps, (w, h)


def _cr3_ifds(f, size: int) -> tuple[dict, dict, dict]:
    """Walk ftyp/moov/uuid/CMT1,2,4 of a Canon CR3."""
    found: dict[bytes, bytes] = {}

    def boxes(start: int, stop: int):
        pos = start
        while pos + 8 <= stop:
            f.seek(pos)
            head = f.read(8)
            if len(head) < 8:
                return
            length, kind = struct.unpack(">I4s", head)
            hdr = 8
            if length == 1:
                ext = f.read(8)
                if len(ext) < 8:
                    return
                (length,) = struct.unpack(">Q", ext)
                hdr = 16
            elif length == 0:
                length = stop - pos
            if length < hdr or pos + length > stop:
                return
            yield kind, pos + hdr, pos + length
            pos += length

    for kind, a, b in boxes(0, size):
        if kind != b"moov":
            continue
        for kind2, a2, b2 in boxes(a, b):
            if kind2 != b"uuid":
                continue
            f.seek(a2)
            if f.read(16) != _CR3_UUID:
                continue
            for kind3, a3, b3 in boxes(a2 + 16, b2):
                if kind3 in (b"CMT1", b"CMT2", b"CMT4") and 8 <= b3 - a3 <= 1_000_000:
                    f.seek(a3)
                    found[kind3] = f.read(b3 - a3)
        break

    def first_ifd(blob: bytes | None) -> dict:
        if not blob:
            return {}
        bio = io.BytesIO(blob)
        header = _tiff_header(blob[:8])
        return _read_ifd(bio, header[1], header[0]) if header else {}

    return first_ifd(found.get(b"CMT1")), first_ifd(found.get(b"CMT2")), first_ifd(found.get(b"CMT4"))


def _raf_ifds(f) -> tuple[dict, dict, dict]:
    f.seek(84)
    raw = f.read(8)
    if len(raw) < 8:
        return {}, {}, {}
    offset, length = struct.unpack(">II", raw)
    if length == 0:
        return {}, {}, {}
    f.seek(offset)
    return _pillow_ifds(f.read(min(length, 262144)))


# ---------------------------------------------------------------- building

def _first(v):
    if isinstance(v, (tuple, list)):
        return v[0] if v else None
    return v


def _float(v) -> float | None:
    v = _first(v)
    if v is None or isinstance(v, (str, bytes)):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return x if math.isfinite(x) else None


def _int(v) -> int | None:
    x = _float(v)
    return None if x is None else int(x)


def _text(v) -> str | None:
    if isinstance(v, bytes):
        v = v.split(b"\x00", 1)[0].decode("latin-1", "replace")
    if not isinstance(v, str):
        return None
    v = v.replace("\x00", "").strip()
    return v or None


def _date(v) -> datetime | None:
    text = _text(v)
    if not text:
        return None
    try:
        return datetime.strptime(text[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


_MAKE_SUFFIXES = (" corporation", " imaging corp.", " imaging corp", " corp.", " co., ltd.", " co.,ltd.",
                  " optical co.,ltd", " company")


def _camera(make: str | None, model: str | None) -> str | None:
    """"NIKON CORPORATION" + "NIKON D750" -> "NIKON D750"; "SONY" + "ILCE-7C" -> "SONY ILCE-7C"."""
    if make:
        lowered = make.lower()
        for suffix in _MAKE_SUFFIXES:
            if lowered.endswith(suffix):
                make = make[: -len(suffix)].strip()
                break
    if make and model:
        first = make.split()[0].lower()
        return model if model.lower().startswith((make.lower(), first)) else f"{make} {model}"
    return model or make


def _degrees(value, ref) -> float | None:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        return None
    parts = [_float(p) for p in value]
    if any(p is None for p in parts):
        return None
    deg = parts[0] + parts[1] / 60 + parts[2] / 3600
    r = (_text(ref) or "").upper()
    return -deg if r in ("S", "W") else deg


def _gps(gps: dict) -> tuple[float, float] | None:
    lat = _degrees(gps.get(2), gps.get(1))
    lon = _degrees(gps.get(4), gps.get(3))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None
    if lat == 0 and lon == 0:  # cameras without a fix often write zeros
        return None
    return lat, lon


def _build(ifd0: dict, exif: dict, gps: dict, **extra) -> PhotoInfo:
    focal35 = _float(exif.get(0xA405))
    return PhotoInfo(
        camera=_camera(_text(ifd0.get(_TAG_MAKE)), _text(ifd0.get(_TAG_MODEL))),
        lens=_text(exif.get(0xA434)),
        focal_mm=_float(exif.get(0x920A)),
        focal35=focal35 if focal35 and focal35 > 0 else None,
        aperture=_float(exif.get(0x829D)),
        shutter_s=_float(exif.get(0x829A)),
        iso=_int(exif.get(0x8827, exif.get(0x8833))),
        exposure_bias=_float(exif.get(0x9204)),
        exposure_program=_int(exif.get(0x8822)),
        flash=_int(exif.get(0x9209)),
        white_balance=_int(exif.get(0xA403)),
        taken=_date(exif.get(0x9003)) or _date(ifd0.get(_TAG_DATETIME)),
        gps=_gps(gps),
        make=_text(ifd0.get(_TAG_MAKE)),
        model=_text(ifd0.get(_TAG_MODEL)),
        **extra,
    )


def _read_uncached(path: Path, size: int | None) -> PhotoInfo:
    base = {"file_name": path.name, "file_size": size}
    try:
        if path.suffix.lower() in RASTER_EXTENSIONS:
            ifd0, exif, gps, dims = _pillow_read(path)
            return _build(ifd0, exif, gps, width=dims[0], height=dims[1], **base)
        with open(path, "rb") as f:
            head = f.read(16)
            if head[:15] == b"FUJIFILMCCD-RAW":
                ifds = _raf_ifds(f)
            elif head[4:8] == b"ftyp":
                ifds = _cr3_ifds(f, size or path.stat().st_size)
            else:
                ifds = _tiff_ifds(f)
        return _build(*ifds, **base)
    except Exception:  # an unreadable header is not an error: the caller just gets less
        return PhotoInfo(**base)


@lru_cache(maxsize=256)
def _read_cached(path: str, mtime_ns: int, size: int) -> PhotoInfo:
    return _read_uncached(Path(path), size)


def read(path: Path) -> PhotoInfo:
    """The camera details of ``path``. Never raises; cached by (path, mtime, size)."""
    path = Path(path)
    try:
        st = path.stat()
        return _read_cached(str(path), st.st_mtime_ns, st.st_size)
    except Exception:
        return PhotoInfo(file_name=path.name)


# ---------------------------------------------------------------- formatting

def _trim(x: float, places: int = 1) -> str:
    text = f"{x:.{places}f}"
    return text[:-2] if text.endswith(".0") and places == 1 else text


def format_aperture(f_number: float) -> str:
    return f"f/{_trim(round(f_number, 1))}"


def format_shutter(t: float) -> str:
    if t >= 0.5:
        return f"{_trim(t)} s"
    return f"1/{max(2, round(1 / t))} s"


def format_focal(mm: float) -> str:
    return f"{mm:.1f} mm" if mm < 10 and mm != round(mm) else f"{round(mm)} mm"


def format_ev(ev: float) -> str:
    text = f"{ev:+.1f}"
    return "+0.0" if text == "-0.0" else text


def format_taken(when: datetime) -> str:
    return f"{when.day} {_MONTHS[when.month - 1]} {when.year}, {when:%H:%M}"


def format_file_size(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    return f"{n / 1000:.1f} KB"


def format_gps(lat: float, lon: float) -> str:
    return f"{abs(lat):.4f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.4f}° {'E' if lon >= 0 else 'W'}"


def summary(info: PhotoInfo) -> list[str]:
    """The strip at the top of the section: aperture, shutter, ISO, focal length; missing ones left out."""
    out = []
    if info.aperture and info.aperture > 0:
        out.append(format_aperture(info.aperture))
    if info.shutter_s and info.shutter_s > 0:
        out.append(format_shutter(info.shutter_s))
    if info.iso:
        out.append(f"ISO {info.iso}")
    focal = info.focal35 or info.focal_mm
    if focal and focal > 0:
        out.append(format_focal(focal))
    return out


def rows(info: PhotoInfo, size: tuple[int, int] | None = None) -> list[tuple[str, str]]:
    """(label, value) pairs for the details list; missing ones left out."""
    out: list[tuple[str, str]] = []
    if info.camera:
        out.append(("Camera", info.camera))
    if info.lens:
        out.append(("Lens", info.lens))
    if info.focal_mm and info.focal_mm > 0:
        text = format_focal(info.focal_mm)
        if info.focal35:
            text += f" ({format_focal(info.focal35)} equiv.)"
        out.append(("Focal length", text))
    elif info.focal35:
        out.append(("Focal length", f"{format_focal(info.focal35)} equiv."))
    exposure = []
    if info.exposure_program:  # 0 is "not defined"
        exposure.append(_PROGRAMS.get(info.exposure_program, "Auto"))
    if info.exposure_bias is not None and abs(info.exposure_bias) >= 0.05:
        exposure.append(f"{format_ev(info.exposure_bias)} EV")
    if exposure:
        out.append(("Exposure", ", ".join(exposure)))
    if info.flash is not None:
        out.append(("Flash", "Fired" if info.flash & 1 else "Did not fire"))
    if info.white_balance is not None:
        out.append(("White balance", "Manual" if info.white_balance == 1 else "Auto"))
    if info.taken:
        out.append(("Taken", format_taken(info.taken)))
    w, h = size if size else (info.width, info.height)
    if w and h:
        out.append(("Dimensions", f"{w} × {h} ({w * h / 1e6:.1f} MP)"))
    if info.file_name:
        text = info.file_name
        if info.file_size is not None:
            text += f" · {format_file_size(info.file_size)}"
        out.append(("File", text))
    if info.gps:
        out.append(("Location", format_gps(*info.gps)))
    return out
