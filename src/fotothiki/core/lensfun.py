"""Lens profiles from the Lensfun database, for a RAW photo whose own file has none. No Qt.

The database travels with the app as a compact index (``data/lensfun/index.jsonl``, made by
``scripts/build_lensfun_index.py``; CC BY-SA 3.0, see ``data/lensfun/README.md``). It is opened when a photo first needs
it, and of the measurements only those of the lens in question are read. Nothing is downloaded.

``find`` says which lens a photo was taken with, ``profile`` turns its measurements into the neutral
``core.lensprofile.LensProfile`` that ``core.lens`` applies.

When a lens is certain
    All of these must hold; else the owner chooses (``Match.status`` MANY or NONE) and the app never does.

    1. The camera is in the database, by maker and model, with one crop factor.
    2. The lens fits its mount, and was measured on a sensor at least as large (to 4%).
    3. The photo's focal length is one the lens has.
    4. The name in the photo and a name in the database say the same thing: the same focal lengths, the same
       apertures and the same words, whatever the order, the spacing and the capitals ("EF24-70mm f/2.8L II USM" is
       "Canon EF 24-70mm f/2.8L II USM"). Only the maker's name, and Sony's order code or the serial number the database
       adds, may be missing on one side. Two makers are two lenses, and so are two of Tamron's codes ("A063"), which
       alone tell some of its lenses apart.
    5. The name says more than numbers. Nikon's F bodies write "24.0-70.0 mm f/2.8", which many lenses are, or only note
       the numbers.
    6. Exactly one lens passes. Of several, one that is written exactly as in the photo wins.

    A camera whose lens is built in needs no name: it is certain when the database has one entry for it.
    A lens the owner chose for "every photo taken with this camera and lens" is certain too (``remember``).

The maths is that of Lensfun (LGPL-3.0, ``libs/lensfun``: lens.cpp and mod-*.cpp), written anew for curves by radius:

* A length on the sensor is what counts, so a measurement made with another crop factor is stretched by the ratio of the
  two, and one made on another picture shape by its aspect ratio (the lines and the fringes are measured in half short sides,
  the dark corners in half diagonals).
* Between two measured focal lengths the terms are interpolated by a cubic, those that fall as 1/f after multiplying by
  f. The dark corners are weighted by distance over focal length, 1/aperture and 1/subject distance. The subject distance is
  not known, so it is taken as far.
* The fringes are measured at the radius in the photo, after the lines.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib import resources
from pathlib import Path

import numpy as np

from . import cloud, fsutil, photoinfo
from .library import is_raw
from .lensprofile import LIMITS, LensProfile
from .paths import config_dir

FOUND, MANY, NONE = "found", "many", "none"
PARTS = {"l": "lines", "f": "fringes", "c": "corners"}  # as the index writes what was measured
CHOICES_FILENAME = "lens-choices.json"

_FAR = 1000.0           # metres: the subject distance when it is not known, as Lensfun's users do
_LARGER = 0.96          # a lens measured on a smaller sensor says nothing about the corners of a larger one
_FOCAL_SLACK = 1.1      # a measured range is used this far beyond its ends (lenses report rounded focal lengths)
_APS_C = 1.53           # what an APS-C crop of a full-frame sensor multiplies the crop factor by
_KNOTS = 64             # of a curve, closer together near its ends, where a lens changes most
_MAX_CHOICES = 1000


# ---------------------------------------------------------------------------
# The index
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Lens:
    maker: str
    name: str                        # as cameras write it; with ``maker`` it identifies the lens
    shown: str                       # the name for people
    mounts: tuple[str, ...]
    focal: tuple[float, float] | None
    crops: tuple[tuple[float, str], ...]  # (crop factor of the measurement, letters of PARTS)
    start: int
    length: int

    @property
    def fixed(self) -> bool:
        """Built into a camera: such mounts have a small first letter in Lensfun."""
        return all(mount[:1].islower() for mount in self.mounts)

    @property
    def title(self) -> str:
        """The name to show, with the maker unless the name already says it."""
        shown = self.name if self.shown.startswith("fixed lens") else self.shown
        named = _brands(shown) or _plain(shown).startswith(_plain(self.maker))
        return shown if named else f"{self.maker} {shown}"


@dataclass(frozen=True)
class _Camera:
    mount: str
    crop: float


@dataclass(frozen=True)
class _Index:
    mounts: dict[str, list[str]]
    cameras: dict[str, tuple[_Camera, ...]]
    lenses: tuple[Lens, ...]
    body: int  # where the measurements start in the file


def _file():
    return resources.files("fotothiki.data").joinpath("lensfun", "index.jsonl")


@lru_cache(maxsize=1)
def _index() -> _Index:
    try:
        with _file().open("rb") as f:
            line = f.readline()
        head = json.loads(line)
    except (OSError, ValueError):  # the Android app does not carry it
        return _Index({}, {}, (), 0)
    cameras: dict[str, tuple[_Camera, ...]] = {}
    for maker, model, mount, crop in head["cameras"]:
        key, camera = _camera_key(maker, model), _Camera(mount, crop)
        if camera not in cameras.get(key, ()):
            cameras[key] = (*cameras.get(key, ()), camera)
    lenses = tuple(Lens(maker, name, shown or name, tuple(mounts), tuple(focal) if focal else None,
                        tuple((crop, parts) for crop, parts in crops), start, length)
                   for maker, name, shown, mounts, focal, _aperture, crops, start, length in head["lenses"])
    return _Index(head["mounts"], cameras, lenses, len(line))


def _measurements(lens: Lens) -> list[dict]:
    with _file().open("rb") as f:
        f.seek(_index().body + lens.start)
        return json.loads(f.read(lens.length))


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
# a word in a lens name -> the maker it stands for
_BRANDS = {word: word for word in (
    "7artisans astrhori canon casio contax cosina fujifilm hasselblad huawei irix kipon kodak konica laowa leica mamiya "
    "meike meyer minolta mitakon nikon olympus opteka panasonic pentax pergear ricoh samsung samyang schneider sigma sony "
    "tamron tokina ttartisan viltrox vivitar voigtlander yashica yongnuo zeiss zenit").split()}
_BRANDS |= {"nikkor": "nikon", "lumix": "panasonic", "zuiko": "olympus", "rokinon": "samyang", "venus": "laowa",
            "dji": "dji", "gopro": "gopro", "apple": "apple"}
_SAME_WORD = {"art": "a", "contemporary": "c", "sports": "s", "sport": "s", "asph": "aspherical", "mkii": "ii"}
_NO_WORD = {"extender", "converter", "teleconverter", "ext", "lens", "zoom"}
_FOCAL = re.compile(r"(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*(?:mm|(?=/\s?f))")
_APERTURE = re.compile(r"(?:(?<![a-z])f\s?/?\s?|\b1:)(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?")
_CODE = re.compile(r"([abcf]\d{3})[a-z]{0,2}")   # Tamron's; the letters after it are for the mount
_SONY_CODE = re.compile(r"s[ae]l[a-z]?\d+[a-z0-9]*")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).replace("–", "-").replace("×", "x")
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def _brands(text: str) -> frozenset[str]:
    return frozenset(_BRANDS[w] for w in re.findall(r"[a-z0-9]+", _plain(text)) if w in _BRANDS)


@dataclass(frozen=True)
class _Name:
    """What a lens name says."""

    brands: frozenset[str]
    focal: tuple[float, float] | None
    aperture: tuple[float, float] | None
    words: tuple[str, ...]           # the rest, in its order
    codes: frozenset[str]            # Tamron's codes

    def differs(self, other: "_Name") -> bool:
        """True when the two cannot be the same lens."""
        return bool((self.brands and other.brands and not self.brands & other.brands)
                    or (self.focal and other.focal and self.focal != other.focal)
                    or (self.aperture and other.aperture and self.aperture != other.aperture)
                    or (self.codes and other.codes and not self.codes & other.codes))

    def same(self, other: "_Name") -> bool:
        if self.differs(other) or self.focal != other.focal or self.aperture != other.aperture:
            return False
        if self.codes or other.codes:
            return bool(self.codes & other.codes)
        return sorted(self.words) == sorted(other.words) or "".join(self.words) == "".join(other.words)

    def within(self, other: "_Name") -> bool:
        """True when ``other`` says all this name says, and maybe more."""
        return not self.differs(other) and (self.focal is None or other.focal is not None) \
            and set(self.words) <= set(other.words)


def _span(match: re.Match | None) -> tuple[float, float] | None:
    return None if match is None else (float(match[1]), float(match[2] or match[1]))


def _name(text: str, serial: bool = False) -> _Name:
    """``serial``: numbers at the end are left out (the database adds Nikon's and Sigma's lens numbers to some names)."""
    rest = _plain(text)
    focal = _FOCAL.search(rest)
    if focal is not None:
        rest = f"{rest[:focal.start()]} {rest[focal.end():]}"
    aperture = _APERTURE.search(rest)
    if aperture is not None:
        rest = f"{rest[:aperture.start()]} {rest[aperture.end():]}"
    words, codes = [], set()
    for word in re.findall(r"\d+(?:\.\d+)?x|[a-z]+\d+[a-z0-9]*|[a-z]+|\d+(?:\.\d+)?|[*+]", rest):
        word = _SAME_WORD.get(word, word)
        if code := _CODE.fullmatch(word):
            codes.add(code[1])
        elif word in _BRANDS or word in _NO_WORD or word == "+" or _SONY_CODE.fullmatch(word):
            continue
        elif (words and words[-1] == word) or (word == "ef" and word in words):  # "EF 300mm + EF 1.4x extender"
            continue
        else:
            words.append(word)
    while words and re.fullmatch(r"\d{2,3}", words[-1]) and (serial or words[-2:-1] in (["a"], ["c"], ["s"])):
        words.pop()
        if len(words) > 1 and words[-1] == words[-2]:
            words.pop()
    return _Name(_brands(text), _span(focal), _span(aperture), tuple(words), frozenset(codes))


@lru_cache(maxsize=4096)
def _names_of(lens: Lens) -> tuple[_Name, ...]:
    """What the names of a lens in the database say. "I/II" stands for both versions."""
    texts = {lens.name, lens.shown}
    for text in tuple(texts):
        if " I/II" in text:
            texts = texts - {text} | {text.replace(" I/II", ""), text.replace(" I/II", " II")}
    names = [_name(text, serial=True) for text in sorted(texts)]
    own, codes = _brands(lens.maker), frozenset().union(*(n.codes for n in names))
    return tuple(_Name(n.brands | own, n.focal, n.aperture, n.words, codes) for n in names)


def _camera_key(maker: str, model: str) -> str:
    """The same for "NIKON CORPORATION" + "NIKON Z 6" and "Nikon Corporation" + "Nikon Z 6"."""
    first = (re.findall(r"[a-z0-9]+", _plain(maker)) or [""])[0]
    name = re.sub(r"[^a-z0-9+*]", "", _plain(model))
    return f"{first} {name.removeprefix(first)}"


# ---------------------------------------------------------------------------
# Which lens
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Shot:
    """What a photo's file says about how it was taken."""

    make: str = ""
    model: str = ""
    lens: str = ""
    focal: float | None = None
    aperture: float | None = None
    focal35: float | None = None

    @classmethod
    def of(cls, info: photoinfo.PhotoInfo) -> "Shot":
        def positive(value: float | None) -> float | None:
            return value if value and value > 0 else None

        lens = " ".join((info.lens or "").split())
        if not lens.strip("- ") or re.match(r"0(\.0)? ?mm", lens):  # cameras write so for a lens they do not know
            lens = ""
        return cls(info.make or "", info.model or "", lens, positive(info.focal_mm),
                   positive(info.aperture), positive(info.focal35))


def shot_of(path: Path | str | None) -> Shot | None:
    """For a RAW photo whose original is at hand; None for any other, which gets no profile from here."""
    if path is None or not is_raw(Path(path)):
        return None
    path = cloud.original_path(Path(path))
    if not path.is_file():
        return None
    shot = Shot.of(photoinfo.read(path))
    if not shot.lens and path.suffix.lower() == ".nef":
        shot = replace(shot, lens=_nikon_lens(path))
    return shot


def _nikon_lens(path: Path) -> str:
    """"18-105mm f/3.5-5.6": older Nikons name the lens nowhere, but note its numbers (tag 0x84 of the maker's note)."""
    try:
        with open(path, "rb") as f:
            header = photoinfo._tiff_header(f.read(8))
            end, first = header
            exif = photoinfo._read_ifd(f, photoinfo._read_ifd(f, first, end)[0x8769], end, refs=(0x927C,))
            f.seek(exif[0x927C].offset)
            note = f.read(min(exif[0x927C].count, 262144))
        if not note.startswith(b"Nikon\0"):
            return ""
        end, first = photoinfo._tiff_header(note[10:18])  # it is a TIFF file of its own, with its own offsets
        near, far, wide, narrow = photoinfo._read_ifd(io.BytesIO(note[10:]), first, end)[0x84]
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return ""
    if not all(0 < v < 10000 for v in (near, far, wide, narrow)):
        return ""

    def span(low: float, high: float) -> str:
        return f"{low:g}" if low == high else f"{low:g}-{high:g}"

    return f"{span(near, far)}mm f/{span(round(wide, 1), round(narrow, 1))}"


@dataclass(frozen=True)
class Match:
    status: str = NONE               # FOUND, MANY or NONE
    lens: Lens | None = None         # with FOUND
    profile: LensProfile | None = None  # with FOUND
    close: tuple[Lens, ...] = ()     # the lenses whose names fit, for the list to begin with
    known: bool = False              # the camera is in the database: a lens can be chosen


def _camera(shot: Shot) -> _Camera | None:
    """The camera, with the crop factor of this photo; None when that is not certain."""
    found = _index().cameras.get(_camera_key(shot.make, shot.model), ())
    if len(found) != 1:
        return None  # unknown, or one that has several (sensors that change with the picture's shape)
    camera = found[0]
    if camera.mount[:1].islower() or not shot.focal or not shot.focal35 or shot.focal35 < 20:
        return camera
    ratio = shot.focal35 / shot.focal / camera.crop
    if camera.crop < 1.1 and 1.4 < ratio < 1.65:  # APS-C mode: the file holds only the middle of the sensor
        return _Camera(camera.mount, camera.crop * _APS_C)
    return camera if 0.88 < ratio < 1.12 else None  # another part of the sensor, how large nobody says


def _fits(lens: Lens, camera: _Camera) -> bool:
    return camera.mount in lens.mounts or any(m in _index().mounts.get(camera.mount, ()) for m in lens.mounts)


def _has_focal(lens: Lens, focal: float | None) -> bool:
    spans = [span for span in (lens.focal, *(n.focal for n in _names_of(lens))) if span]
    if focal is None or not spans or re.search(r"\d ?[x×]\b|converter|extender", lens.name.casefold()):
        return True  # with a converter the name gives the focal lengths without it
    return any(low / _FOCAL_SLACK <= focal <= high * _FOCAL_SLACK for low, high in spans)


def find(shot: Shot) -> Match:
    """The lens of a photo; see "When a lens is certain" above."""
    camera = _camera(shot)
    if camera is None:
        return Match()
    fixed = camera.mount[:1].islower()
    lenses = [lens for lens in _index().lenses if _fits(lens, camera) and _parts(lens, camera.crop)
              and _has_focal(lens, shot.focal)]
    chosen = _remembered(shot)
    if chosen is not None:
        got = profile(chosen, shot)
        if got is not None:
            return Match(FOUND, chosen, got, (chosen,), True)
    if fixed:
        close = sure = lenses
    elif not shot.lens:
        return Match(known=True)
    else:
        name = _name(shot.lens)
        if not (name.words or name.brands or name.codes):
            sure = []  # numbers only
        else:
            sure = [lens for lens in lenses if any(name.same(n) for n in _names_of(lens))]
        close = sure or [lens for lens in lenses if (name.focal or name.words)
                         and any(name.within(n) for n in _names_of(lens))]
        if len(sure) > 1:
            written = [lens for lens in sure if _plain(shot.lens) in (_plain(lens.name), _plain(lens.shown))]
            sure = written if len(written) == 1 else sure
    if len(sure) == 1:
        got = profile(sure[0], shot)
        if got is not None:
            return Match(FOUND, sure[0], got, tuple(close), True)
    return Match(MANY if len(close) > 1 else NONE, close=tuple(close), known=True)


def for_photo(path: Path) -> LensProfile | None:
    """The profile of a photo whose own file has none; None when its lens is not certain."""
    shot = shot_of(path)
    return None if shot is None else find(shot).profile


def _parts(lens: Lens, crop: float) -> set[str]:
    return {PARTS[p] for measured, parts in lens.crops if crop >= measured * _LARGER for p in parts}


def choices(shot: Shot) -> list[tuple[Lens, LensProfile]]:
    """Every lens the owner can choose for this photo, with its profile: any that was measured for such a sensor at
    this focal length, those that fit the camera first and then the others, for there are adapters. A built-in lens belongs to its camera only."""
    camera = _camera(shot)
    if camera is None:
        return []
    fixed = camera.mount[:1].islower()
    lenses = [lens for lens in _index().lenses if _parts(lens, camera.crop) and _has_focal(lens, shot.focal)
              and (_fits(lens, camera) if fixed else not lens.fixed)]
    found = [(lens, profile(lens, shot)) for lens in lenses]
    return sorted(((lens, got) for lens, got in found if got is not None),
                  key=lambda item: (not _fits(item[0], camera), _plain(item[0].title)))


# ---------------------------------------------------------------------------
# From measurements to curves
# ---------------------------------------------------------------------------
def _closest(sets: list[dict], kind: str, crop: float) -> dict | None:
    """The measurement of the smallest sensor that covers this one."""
    able = [s for s in sets if kind in s and crop >= s["crop"] * _LARGER]
    return max(able, key=lambda s: s["crop"], default=None)


def _between(y: list[np.ndarray | None], t: float) -> np.ndarray:
    """A cubic from y[1] to y[2], with the slopes their neighbours y[0] and y[3] give (Lensfun's)."""
    before = y[2] - y[1] if y[0] is None else (y[2] - y[0]) / 2
    after = y[2] - y[1] if y[3] is None else (y[3] - y[1]) / 2
    return ((2 * t**3 - 3 * t**2 + 1) * y[1] + (t**3 - 2 * t**2 + t) * before
            + (3 * t**2 - 2 * t**3) * y[2] + (t**3 - t**2) * after)


def _at_focal(rows: list[list[float]], focal: float, constant: int = 0) -> np.ndarray | None:
    """The terms at ``focal``, from rows of [focal, terms...]; None too far outside them. The first ``constant`` terms do
    not change with the focal length, the others fall as 1 / focal."""
    focals = [row[0] for row in rows]
    if not min(focals) / _FOCAL_SLACK <= focal <= max(focals) * _FOCAL_SLACK:
        return None
    exact = next((row for row in rows if row[0] == focal), None)
    if exact is not None:
        return np.array(exact[1:], dtype=np.float64)
    below = sorted((row for row in rows if row[0] < focal), key=lambda row: -row[0])[:2]
    above = sorted((row for row in rows if row[0] > focal), key=lambda row: row[0])[:2]
    if not below or not above:
        return np.array((below or above)[0][1:], dtype=np.float64)

    def scale(f: float) -> np.ndarray:
        return np.array([1.0 if i < constant else f for i in range(len(rows[0]) - 1)])

    around = [below[1] if len(below) > 1 else None, below[0], above[0], above[1] if len(above) > 1 else None]
    values = [None if row is None else np.array(row[1:]) * scale(row[0]) for row in around]
    return _between(values, (focal - below[0][0]) / (above[0][0] - below[0][0])) / scale(focal)


def _at_aperture(rows: list[list[float]], focal: float, aperture: float,
                 span: tuple[float, float]) -> np.ndarray | None:
    """The terms of the dark corners, from rows of [focal, aperture, distance, terms...], weighted by how near each was
    taken; None when none is near."""
    data = np.array(rows, dtype=np.float64)
    wide = (span[1] - span[0]) or 1.0
    away = np.sqrt(((data[:, 0] - focal) / wide) ** 2 + (4 / data[:, 1] - 4 / aperture) ** 2
                   + (0.1 / data[:, 2] - 0.1 / _FAR) ** 2)
    nearest = int(np.argmin(away))
    if away[nearest] > 1:
        return None
    if away[nearest] < 1e-4:
        return data[int(np.argmax(away < 1e-4)), 3:]
    weight = away ** -3.5
    return (weight[:, None] * data[:, 3:]).sum(axis=0) / weight.sum()


def _lines(model: str, terms: np.ndarray, r: np.ndarray) -> np.ndarray | None:
    """Radius in the photo / radius in the corrected picture ``r`` (in half short sides). It need not be 1 in the middle:
    ``core.lens`` finds the zoom."""
    if model == "poly3":
        return 1 - terms[0] + terms[0] * r**2
    if model == "poly5":
        return 1 + terms[0] * r**2 + terms[1] * r**4
    if model == "ptlens":
        return 1 - terms.sum() + terms[0] * r**3 + terms[1] * r**2 + terms[2] * r
    return None


def _fringes(model: str, terms: np.ndarray, r: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """The same for (red, blue), at the radius in the photo ``r``."""
    if model == "linear":
        return np.full_like(r, terms[0]), np.full_like(r, terms[1])
    if model == "poly3":
        vr, vb, cr, cb, br, bb = terms
        return vr + cr * r + br * r**2, vb + cb * r + bb * r**2
    return None


def _light(model: str, terms: np.ndarray, r: np.ndarray) -> np.ndarray | None:
    """What the light at the radius ``r`` (in half diagonals) is multiplied by."""
    if model != "pa":
        return None
    left = 1 + terms[0] * r**2 + terms[1] * r**4 + terms[2] * r**6
    return 1 / left if (left > 0).all() else None


def _usable(name: str, curve: np.ndarray | None) -> bool:
    low, high = LIMITS[name]
    return curve is not None and bool(np.isfinite(curve).all()) and low <= curve.min() and curve.max() <= high


def _knots(end: float) -> np.ndarray:
    even = np.linspace(0.0, 1.0, _KNOTS)
    return end * (0.4 * even + 0.6 * (1 - np.cos(np.pi * even)) / 2)


def _light_knots() -> np.ndarray:
    """In the corners a curve can climb steeply."""
    even = np.linspace(0.0, 1.0, _KNOTS)
    return 0.3 * even + 0.7 * (1 - (1 - even) ** 2.5)


def _reach(factor) -> float:
    """The radius up to which ``core.lens`` can ask for the curve ``factor``: its zoom makes the middle of the picture's
    side, at 0.71 of the half diagonal at most, come from the photo's edge."""
    r = np.linspace(0.0, 2.0, 2001)
    past = np.flatnonzero(r * factor(r * math.sqrt(0.5)) >= 1)
    return min(2.0, 1.02 * max(1.0, float(r[past[0]]) if len(past) else 2.0))


def profile(lens: Lens, shot: Shot) -> LensProfile | None:
    """The curves of ``lens`` for this photo; None when nothing was measured for its sensor and focal length. What was
    not measured, or cannot be right, is left out of it."""
    camera = _camera(shot)
    focal = shot.focal or (lens.focal[0] if lens.focal and lens.focal[0] == lens.focal[1] else None)
    if focal is None:  # a lens that does not talk to the camera: its name says it, unless it is a zoom
        focal = next((n.focal[0] for n in _names_of(lens) if n.focal and n.focal[0] == n.focal[1]), None)
    if camera is None or focal is None:
        return None
    sets = _measurements(lens)

    def terms_of(kind: str, constant: int = 0):
        """(model, terms, half short sides in a half diagonal of the photo)"""
        found = _closest(sets, kind, camera.crop)
        terms = None if found is None else _at_focal(found[kind][1:], focal, constant)
        if terms is None:
            return None
        return found[kind][0], terms, found["crop"] / camera.crop * math.hypot(found["aspect"], 1)

    line, fringe = terms_of("distortion"), terms_of("tca", constant=2)

    def bent(r: np.ndarray) -> np.ndarray | None:
        return np.ones_like(r) if line is None else _lines(line[0], line[1], r * line[2])

    if line is not None and bent(np.zeros(1)) is None:
        line = None
    radii = _knots(_reach(bent) if line is not None else 1.02)
    lines = None if line is None else bent(radii)
    if not _usable("lines", lines) or (np.diff(radii * lines) <= 0).any():
        lines = None
    colours = None if fringe is None else _fringes(fringe[0], fringe[1], radii * fringe[2])
    if colours is None or not (_usable("red", colours[0]) and _usable("blue", colours[1])):
        colours = None

    light, light_radii = None, _light_knots()
    dark = _closest(sets, "vignetting", camera.crop)
    if dark is not None and shot.aperture:
        rows = dark["vignetting"][1:]
        focals = [row[0] for row in rows]
        if min(focals) / _FOCAL_SLACK <= focal <= max(focals) * _FOCAL_SLACK:
            terms = _at_aperture(rows, focal, shot.aperture, _focal_span(lens, sets))
            if terms is not None:
                light = _light(dark["vignetting"][0], terms, light_radii * dark["crop"] / camera.crop)
    if not _usable("light", light):
        light = None
    if lines is None and colours is None and light is None:
        return None

    def listed(curve: np.ndarray | None) -> list[float] | None:
        return None if curve is None else [float(v) for v in curve]

    red, blue = colours or (None, None)
    return LensProfile.from_dict({
        "lens": lens.title, "source": "lensfun",
        "radii": None if lines is None and red is None else listed(radii),
        "lines": listed(lines), "red": listed(red), "blue": listed(blue),
        "light_radii": None if light is None else listed(light_radii), "light": listed(light)})


def _focal_span(lens: Lens, sets: list[dict]) -> tuple[float, float]:
    """The focal lengths of a lens as Lensfun takes them: given, or in its name, or measured."""
    if lens.focal:
        return lens.focal
    named = _FOCAL.search(_plain(lens.name))
    if named and not re.search(r"adapter|reducer|booster|extender|converter|magnifier|\d ?x", lens.name):
        return _span(named)
    measured = [row[0] for s in sets for kind in ("distortion", "tca", "vignetting") for row in s.get(kind, [""])[1:]]
    return min(measured), max(measured)


def search(lens: Lens, text: str) -> bool:
    """Whether every word of ``text`` is in the lens's name, however either is spaced."""
    name = _plain(f"{lens.maker} {lens.name} {lens.shown}")
    return all(word in name or word in name.replace(" ", "") for word in _plain(text).split())


# ---------------------------------------------------------------------------
# "Use for every photo taken with this camera and lens"
# ---------------------------------------------------------------------------
def _choices_path() -> Path:
    return config_dir() / CHOICES_FILENAME


def _load_choices() -> list[list[str]]:
    """[camera, lens name in the photo, maker, name in the database]; an unusable file counts as empty."""
    try:
        data = json.loads(_choices_path().read_text(encoding="utf-8"))
        return [row for row in data["choices"]
                if isinstance(row, list) and len(row) == 4 and all(isinstance(v, str) for v in row)][:_MAX_CHOICES]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def can_remember(shot: Shot) -> bool:
    """Not when the photo does not name its lens and the camera takes many: the choice would then hold for all."""
    camera = _camera(shot)
    return camera is not None and (bool(shot.lens) or camera.mount[:1].islower())


def _remembered(shot: Shot) -> Lens | None:
    if not can_remember(shot):
        return None
    key = [_camera_key(shot.make, shot.model), _plain(shot.lens)]
    ids = next((row[2:] for row in _load_choices() if row[:2] == key), None)
    return None if ids is None else next((x for x in _index().lenses if [x.maker, x.name] == ids), None)


def remember(shot: Shot, lens: Lens) -> None:
    """Take ``lens`` for every photo with this camera and lens name from now on. Raises OSError."""
    key = [_camera_key(shot.make, shot.model), _plain(shot.lens)]
    rows = [[*key, lens.maker, lens.name], *(row for row in _load_choices() if row[:2] != key)][:_MAX_CHOICES]
    path = _choices_path()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".lens-choices-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"choices": rows}, fh, ensure_ascii=False, indent=1)
        fsutil.replace(tmp, path)
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except FileNotFoundError:
            pass
        raise
