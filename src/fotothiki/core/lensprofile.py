"""A lens profile: how one lens, as one photo was taken, bends lines, splits colours and darkens the corners. No Qt.

``LensProfile`` is the neutral form. It says nothing about the brand, so each source (the camera's own data in a RAW
file, read here; the Lensfun database, ``core.lensfun``) only needs a reader that fills it. ``core.lens`` applies it.

It holds curves: factors at some radii, where radius 1 is half the picture's diagonal.

* ``lines``: where the corrected picture's radius ``r`` is found in the photo, as ``r * factor``.
* ``red`` / ``blue``: the same for these channels, on top of ``lines``. Their radius is that of the corrected picture in
  the camera's own data, and that of the photo in a profile from Lensfun.
* ``light``: what the (linear) light at a radius of the *photo* is multiplied by. It has radii of its own, because
  the RX100 VI writes 11 values for the lines and 16 for the light.

A profile from Lensfun (``source`` says so) can lack a part that nobody measured: its curves are then None, and are saved as
null. The camera's own data always has all of them.

``preview_straight`` says that the camera already straightened the preview inside the RAW file. Faces are found on
that preview, so their places are then those of the corrected picture.

The numbers that were used are saved with the photo's edits (``to_dict``): a device that only has the photo's
preview, without the RAW file's tags, then draws the same picture. They are rounded once, here, so that saving and
loading never changes them.

Sony ARW
    The tags are in the SubIFD of IFD0. Each holds signed 16-bit values, the first being how many follow. The radii
    and the formulas are those of darktable (``src/iop/lens.cc`` and ``src/common/exif.cc``, GPL-3.0-or-later, based
    on work by Freddie Witherden).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_DECIMALS = 7      # of a factor or a radius: under 0.001 px on any photo
_MAX_KNOTS = 64
_MAX_NAME = 120
_FACTORS = (0.5, 2.0)      # a curve outside these is damage, not a lens
_FRINGES = (0.98, 1.02)
_LIGHT = (0.5, 8.0)

LIMITS = {"lines": _FACTORS, "red": _FRINGES, "blue": _FRINGES, "light": _LIGHT}
LENSFUN = "lensfun"


@dataclass(frozen=True)
class LensProfile:
    lens: str                        # the name to show; "" when the file has none
    radii: tuple[float, ...] | None  # of ``lines``, ``red`` and ``blue``
    lines: tuple[float, ...] | None
    red: tuple[float, ...] | None
    blue: tuple[float, ...] | None
    light_radii: tuple[float, ...] | None
    light: tuple[float, ...] | None
    preview_straight: bool = False
    source: str = ""                 # LENSFUN, or "" for the photo's own file

    def has(self, part: str) -> bool:
        """Whether ``part`` ("lines", "fringes" or "corners", the ticks) was measured."""
        return {"lines": self.lines, "fringes": self.red, "corners": self.light}[part] is not None

    def to_dict(self) -> dict:
        data = {"lens": self.lens}
        for name in ("radii", "lines", "red", "blue", "light_radii", "light"):
            curve = getattr(self, name)
            data[name] = None if curve is None else list(curve)
        if self.preview_straight:
            data["preview_straight"] = True
        if self.source:
            data["source"] = self.source
        return data

    @classmethod
    def from_dict(cls, data: object) -> "LensProfile | None":
        """The profile in ``data``, or None when anything in it is missing or cannot be right: a photo is then
        left uncorrected, never corrected wrongly."""
        if not isinstance(data, dict):
            return None
        source = LENSFUN if data.get("source") == LENSFUN else ""
        curves: dict = dict.fromkeys(LIMITS)
        if source:  # a part that was not measured is there as null; one that is just not there is damage
            missing = {name for name in LIMITS if name in data and data[name] is None}
            if ("red" in missing) != ("blue" in missing) or missing == LIMITS.keys():
                return None
        else:
            missing = set()
        radii = light_radii = None
        if not {"lines", "red"} <= missing and (radii := _radii(data.get("radii"))) is None:
            return None
        if "light" not in missing and (light_radii := _radii(data.get("light_radii"))) is None:
            return None
        for name, limits in LIMITS.items():
            if name in missing:
                continue
            curve = _numbers(data.get(name), len(light_radii if name == "light" else radii))
            if curve is None or not all(limits[0] <= v <= limits[1] for v in curve):
                return None
            curves[name] = curve
        if curves["lines"] is not None:
            reach = [r * f for r, f in zip(radii, curves["lines"])]
            if any(b <= a for a, b in zip(reach, reach[1:])):
                return None  # the picture would fold over itself
        name = data.get("lens")
        return cls(" ".join(name.split())[:_MAX_NAME] if isinstance(name, str) else "", radii, light_radii=light_radii,
                   preview_straight=data.get("preview_straight") is True, source=source, **curves)


def _numbers(values: object, count: int | None = None) -> tuple[float, ...] | None:
    if not isinstance(values, (list, tuple)) or not 2 <= len(values) <= _MAX_KNOTS:
        return None
    if count is not None and len(values) != count:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        return None
    return tuple(round(float(v), _DECIMALS) for v in values)


def _radii(values: object) -> tuple[float, ...] | None:
    found = _numbers(values)
    if found is None or found[0] < 0 or found[-1] > 2 or any(b <= a for a, b in zip(found, found[1:])):
        return None
    return found


def smooth(radii: tuple[float, ...], factors: tuple[float, ...], at: np.ndarray) -> np.ndarray:
    """The curve through the knots at the radii ``at``: a cubic with the slope of its neighbours in each knot, so no
    ring shows where two pieces meet. Beyond the first and the last knot it keeps their value."""
    x, y = np.asarray(radii, dtype=np.float64), np.asarray(factors, dtype=np.float64)
    slope = np.gradient(y, x)
    t = np.clip(at, x[0], x[-1])
    i = np.clip(np.searchsorted(x, t, side="right") - 1, 0, len(x) - 2)
    step = x[i + 1] - x[i]
    u = (t - x[i]) / step
    return ((1 + 2 * u) * (1 - u) ** 2 * y[i] + u * (1 - u) ** 2 * step * slope[i]
            + u * u * (3 - 2 * u) * y[i + 1] + u * u * (u - 1) * step * slope[i + 1])


# ---------------------------------------------------------------------------
# Sony ARW
# ---------------------------------------------------------------------------
_TAG_MAKE, _TAG_SUB_IFD = 0x010F, 0x014A
_TAG_LIGHT, _TAG_FRINGES, _TAG_CORRECTED, _TAG_LINES = 0x7032, 0x7035, 0x7036, 0x7037
_NOT_CORRECTED = (0, 255)  # of _TAG_CORRECTED: off, and no lens recognised


def _counted(value: object) -> tuple[int, ...] | None:
    """The values after the count they start with; None when they are not as many as it says."""
    if not isinstance(value, tuple) or not all(isinstance(v, int) for v in value):
        return None
    count = value[0]
    if not 2 <= count <= len(value) - 1:
        return None
    return value[1:count + 1]


def _sony_radii(count: int) -> list[float]:
    return [(i + 0.5) / (count - 1) for i in range(count)]


def from_sony_tags(tags: dict, lens: str = "") -> LensProfile | None:
    """The profile in a Sony SubIFD's tags ({tag: value}); None when it has none or it is damaged."""
    lines, fringes, light = (_counted(tags.get(tag)) for tag in (_TAG_LINES, _TAG_FRINGES, _TAG_LIGHT))
    if lines is None or fringes is None or light is None or len(fringes) != 2 * len(lines):
        return None
    if not any(lines) and not any(fringes) and not any(light):
        return None  # the camera did not know the lens
    n = len(lines)
    corrected = tags.get(_TAG_CORRECTED)
    return LensProfile.from_dict({
        "lens": lens,
        "radii": _sony_radii(n),
        "lines": [1 + v / 2**14 for v in lines],
        "red": [1 + v / 2**21 for v in fringes[:n]],
        "blue": [1 + v / 2**21 for v in fringes[n:]],
        "light_radii": _sony_radii(len(light)),
        "light": [2 ** (2 ** (v / 2**13 - 1) - 0.5) for v in light],
        "preview_straight": isinstance(corrected, int) and corrected not in _NOT_CORRECTED,
    })


def read(path: Path | str | None) -> LensProfile | None:
    """The profile the camera stored in this photo's own file, or None. Reads a few small parts of the file's header.
    A photo that is on the storage only is read from its original when that was brought, else it has none here."""
    from . import cloud, photoinfo

    if path is None:
        return None
    try:
        path = cloud.original_path(Path(path))
        if path.suffix.lower() != ".arw":
            return None
        with open(path, "rb") as f:
            header = photoinfo._tiff_header(f.read(8))
            if header is None:
                return None
            end, first = header
            ifd0 = photoinfo._read_ifd(f, first, end)
            if not str(ifd0.get(_TAG_MAKE, "")).upper().startswith("SONY"):
                return None
            sub = ifd0.get(_TAG_SUB_IFD)
            sub = sub[0] if isinstance(sub, tuple) else sub
            tags = photoinfo._read_ifd(f, sub, end) if isinstance(sub, int) else {}
        info = photoinfo.read(path)
        name = info.lens if info.lens and info.lens.strip("- ") else info.camera  # a compact camera names no lens
        return from_sony_tags(tags, name or "")
    except Exception:  # whatever a damaged file does: no profile
        return None
