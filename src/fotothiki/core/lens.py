"""Lens correction: "Fix wide-angle distortion" and "Use lens profile", never both on one photo. No Qt.

Fix wide-angle distortion
    Straightens the lines a fisheye-like wide lens (GoPro, action cams) bends, without knowing the lens.

The lens is taken to be a stereographic fisheye: a ray at angle theta from the axis lands at radius
``2 f tan(theta / 2)`` from the centre, where ``f`` is the focal length in pixels. A straight-line
(rectilinear) picture puts it at ``f tan(theta)`` instead. Correcting therefore means: for each pixel
of the corrected picture at radius ``r``, take the photo's pixel at radius ``2 f tan(atan(r / f) / 2)``
on the same line through the centre. ``f`` comes from the 35 mm equivalent focal length the camera
writes. Checked on the user's DJI Osmo Action photos (3.3 mm, "12 mm equivalent", sold as 155
degrees, which is what this model gives): an off-centre horizon comes out straight, where the
equidistant model (``f theta``) bent it the other way.

``amount`` blends between no correction and the full one, radius by radius:
``G(r) = (1 - a) r + a 2 f tan(atan(r / f) / 2)``. ``G`` is concave with ``G(0) = 0``, so ``G(r) / r`` falls
with ``r``: the middle of the photo shrinks and the edges stretch.

The corrected picture keeps the photo's size, so a crop, Remove spots and the rest of the pipeline see
an ordinary decoded photo. Its zoom ``c`` (source radius = ``G(c r)``) is chosen one of two ways:

* trim (the default): the largest view with no empty parts. The edge midpoint nearest the centre is
  the tightest place, so ``G(c * min(w, h) / 2) = min(w, h) / 2``.
* not trimmed: the photo's full width (its long side) stays, so ``G(c * max(w, h) / 2) = max(w, h) / 2``.
  The short sides then show curved empty (black) areas at their middles and the far corners are lost.
  Keeping every corner instead would, at a GoPro's 155 degrees, leave little more than a star shape.

Use lens profile
    Applies the curves of a ``core.lensprofile.LensProfile``: first the dark corners, on the decoded photo's own
    pixels, then the lines and the colour fringes in one resampling, so the picture stays sharp. The zoom is the
    largest view with no empty parts in any channel. Pillow does the resampling, in bands on a few threads: the phone
    and the web app have no OpenCV, and one engine gives every device the same pixels.

Correction happens on the decoded photo, before the Remove spots, tone, crop and effects.
"""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import numpy as np
from PIL import Image

from .lensprofile import LENSFUN, LensProfile, smooth

AMOUNT_MIN, AMOUNT_MAX = 0, 100
DEFAULT_FOCAL35 = 12.0      # mm, 35 mm equivalent, when the photo does not say (an action cam)
FOCAL35_MIN = 6.0           # shorter values are taken as this
FULL_FRAME_DIAGONAL = 43.2666  # mm, the diagonal of a 36 x 24 mm frame
MESH_CELLS = 64             # cells along the long side of the resampling mesh
_ZOOM_MAX = 50.0


@dataclass(frozen=True)
class LensSettings:
    on: bool = False        # "Fix wide-angle distortion"
    amount: int = 100       # 0..100, how much of the full correction
    trim: bool = True       # "Trim the curved edges"
    # "Use lens profile" is on while there is a profile: the numbers of this very photo, saved with its edits
    profile: LensProfile | None = None
    lines: bool = True      # "Straighten lines"; these three only count (and are only saved) with a profile
    fringes: bool = True    # "Remove colour fringes"
    corners: bool = True    # "Brighten dark corners"

    def is_default(self) -> bool:
        return self == LensSettings()

    def active(self) -> bool:
        """True when the pixels change."""
        if self.profile is not None:
            return any(self.does(part) for part in ("lines", "fringes", "corners"))
        return self.on and self.amount > 0

    def does(self, part: str) -> bool:
        """True when "lines", "fringes" or "corners" is ticked and was measured for this lens."""
        return self.profile is not None and getattr(self, part) and self.profile.has(part)

    def moves_faces(self) -> bool:
        """True when a face found on the photo's preview has another place in the corrected picture. Not when the
        camera had already straightened that preview: the face was then found where it belongs."""
        if self.profile is not None:
            return self.active() and not (self.does("lines") and self.profile.preview_straight)
        return self.active()

    def with_profile(self, profile: LensProfile | None) -> "LensSettings":
        """The profile switched on with these numbers, and the wide-angle fix off; None switches it off."""
        if profile is None:
            return LensSettings(self.on, self.amount, self.trim)
        return replace(self, profile=profile, on=False)

    def for_photo(self, profile: LensProfile | None) -> "LensSettings":
        """These settings for another photo, whose own profile is ``profile``: it gets the ticks, never the
        numbers. A photo without a profile is left without one."""
        return self if self.profile is None else self.with_profile(profile)

    def to_dict(self) -> dict:
        data = {"on": self.on, "amount": self.amount, "trim": self.trim}
        if self.profile is not None:
            data["profile"] = self.profile.to_dict()
            data.update({name: False for name in ("lines", "fringes", "corners") if not getattr(self, name)})
        return data

    @classmethod
    def from_dict(cls, data: object) -> "LensSettings":
        """Tolerant loader: anything unusable falls back to its default."""
        if not isinstance(data, dict):
            return cls()
        try:
            amount = float(data.get("amount", 100))
        except (TypeError, ValueError):
            amount = 100.0
        if not math.isfinite(amount):
            amount = 100.0
        settings = cls(
            on=data.get("on") is True,
            amount=int(round(min(AMOUNT_MAX, max(AMOUNT_MIN, amount)))),
            trim=data.get("trim") is not False,
        )
        # never both: a file that says so is drawn as the versions without profiles draw it
        profile = None if settings.on else LensProfile.from_dict(data.get("profile"))
        if profile is None:
            return settings
        return replace(settings, profile=profile,
                       **{name: data.get(name) is not False for name in ("lines", "fringes", "corners")})


def focal_px(size: tuple[int, int], focal35: float | None) -> float:
    """The focal length in pixels of a ``size`` (width, height) picture, from the 35 mm equivalent."""
    f35 = DEFAULT_FOCAL35 if not focal35 or not math.isfinite(focal35) else max(FOCAL35_MIN, float(focal35))
    return f35 / FULL_FRAME_DIAGONAL * math.hypot(size[0], size[1])


def _g(r, f: float, a: float):
    """Source radius for radius ``r`` of the unzoomed corrected picture (works on arrays too)."""
    return (1.0 - a) * r + a * 2.0 * f * np.tan(np.arctan(np.asarray(r, dtype=np.float64) / f) / 2.0)


@dataclass(frozen=True)
class _Model:
    w: int
    h: int
    f: float
    a: float
    zoom: float

    def source(self, r: float) -> float:
        """The source radius of the corrected radius ``r``; it rises with ``r``."""
        return float(_g(self.zoom * r, self.f, self.a))

    def factor(self, r: np.ndarray) -> np.ndarray:
        """Source radius / corrected radius, for corrected radii ``r`` (>= 0)."""
        r = np.asarray(r, dtype=np.float64)
        safe = np.where(r > 1e-9, r, 1.0)
        return np.where(r > 1e-9, _g(self.zoom * safe, self.f, self.a) / safe, self.zoom)


_RED, _GREEN, _BLUE = range(3)


@dataclass(frozen=True)
class _ProfileModel:
    """The geometry of a lens profile on a ``w`` x ``h`` picture."""

    w: int
    h: int
    lens: LensSettings
    zoom: float = 1.0

    def _curve(self, r: np.ndarray, channel: int) -> np.ndarray:
        """Source radius / unzoomed corrected radius ``r``, where 1 is half the diagonal."""
        p = self.lens.profile
        k = smooth(p.radii, p.lines, r) if self.lens.does("lines") else np.ones_like(r)
        if self.lens.does("fringes") and channel != _GREEN:
            at = r * k if p.source == LENSFUN else r  # Lensfun's fringes go by the radius in the photo
            k = k * smooth(p.radii, p.red if channel == _RED else p.blue, at)
        return k

    def factor(self, r: np.ndarray, channel: int = _GREEN) -> np.ndarray:
        """Source radius / corrected radius, for corrected radii ``r`` (>= 0) in pixels."""
        r = np.asarray(r, dtype=np.float64)
        return self.zoom * self._curve(self.zoom * r / (math.hypot(self.w, self.h) / 2), channel)

    def source(self, r: float) -> float:
        return r * float(self.factor(r))

    def fitted(self) -> "_ProfileModel":
        """With the zoom that fills the frame: no point of its border comes from outside the photo."""
        half = math.hypot(self.w, self.h) / 2
        border = np.linspace(min(self.w, self.h) / 2 / half, 1.0, 100)
        channels = (_RED, _GREEN, _BLUE) if self.lens.does("fringes") else (_GREEN,)
        lo, hi = 0.25, 4.0
        for _ in range(50):
            mid = (lo + hi) / 2
            if max(float(np.max(mid * self._curve(mid * border, c))) for c in channels) <= 1.0:
                lo = mid
            else:
                hi = mid
        return replace(self, zoom=lo)


def _model(size: tuple[int, int], lens: LensSettings, focal35: float | None) -> "_Model | _ProfileModel":
    w, h = size
    if lens.profile is not None:
        return _ProfileModel(w, h, lens).fitted()
    f = focal_px(size, focal35)
    a = lens.amount / 100.0
    target = min(w, h) / 2 if lens.trim else max(w, h) / 2
    # G(c * target) = target; G(c * target) grows with c, from G(target) <= target at c = 1
    lo, hi = 1.0, _ZOOM_MAX
    if float(_g(hi * target, f, a)) <= target:
        return _Model(w, h, f, a, hi)  # wider than the model allows: as wide as it goes
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(_g(mid * target, f, a)) < target:
            lo = mid
        else:
            hi = mid
    return _Model(w, h, f, a, (lo + hi) / 2)


def to_source(x: np.ndarray | float, y: np.ndarray | float, size: tuple[int, int], lens: LensSettings,
              focal35: float | None):
    """Points of the corrected picture (pixels, edges at 0 and width) in pixels of the decoded photo."""
    if not lens.active():
        return x, y
    m = _model(size, lens, focal35)
    cx, cy = m.w / 2, m.h / 2
    dx, dy = np.asarray(x, dtype=np.float64) - cx, np.asarray(y, dtype=np.float64) - cy
    k = m.factor(np.hypot(dx, dy))
    sx, sy = cx + dx * k, cy + dy * k
    return (float(sx), float(sy)) if np.ndim(sx) == 0 else (sx, sy)


def from_source(x: float, y: float, size: tuple[int, int], lens: LensSettings,
                focal35: float | None) -> tuple[float, float]:
    """The inverse of :func:`to_source` for one point (a face box corner, say)."""
    if not lens.active():
        return x, y
    m = _model(size, lens, focal35)
    cx, cy = m.w / 2, m.h / 2
    dx, dy = x - cx, y - cy
    rs = math.hypot(dx, dy)
    if rs < 1e-9:
        return x, y
    # the source radius r * factor(r) rises with r; find r for rs
    lo, hi = 0.0, rs / max(1e-9, float(m.factor(rs))) * 4 + 1
    while m.source(hi) < rs and hi < 1e7:
        hi *= 2
    for _ in range(60):
        mid = (lo + hi) / 2
        if m.source(mid) < rs:
            lo = mid
        else:
            hi = mid
    r = (lo + hi) / 2
    return cx + dx * r / rs, cy + dy * r / rs


def _mesh(m: _Model) -> list:
    step = max(8.0, max(m.w, m.h) / MESH_CELLS)
    xs = np.unique(np.append(np.arange(0.0, m.w, step), float(m.w)))
    ys = np.unique(np.append(np.arange(0.0, m.h, step), float(m.h)))
    gx, gy = np.meshgrid(xs, ys)
    dx, dy = gx - m.w / 2, gy - m.h / 2
    k = m.factor(np.hypot(dx, dy))
    sx, sy = m.w / 2 + dx * k, m.h / 2 + dy * k
    mesh = []
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            box = (int(xs[i]), int(ys[j]), int(xs[i + 1]), int(ys[j + 1]))
            quad = (sx[j, i], sy[j, i], sx[j + 1, i], sy[j + 1, i],
                    sx[j + 1, i + 1], sy[j + 1, i + 1], sx[j, i + 1], sy[j, i + 1])
            mesh.append((box, tuple(float(v) for v in quad)))
    return mesh


_BAND_CELLS = 6      # rows of mesh cells worked on at a time
_LIGHT_STEPS = 16384  # the light curve is looked up by the square of the radius, in this many steps
_WORKERS = min(4, os.cpu_count() or 1)


def _light_table(lens: LensSettings) -> np.ndarray:
    """The factor of the light at ``radius ** 2 * _LIGHT_STEPS`` (radius 1: half the diagonal)."""
    at = np.sqrt((np.arange(_LIGHT_STEPS + 1) + 0.5) / _LIGHT_STEPS)
    return smooth(lens.profile.light_radii, lens.profile.light, at).astype(np.float32)


def _apply_profile(linear: np.ndarray, lens: LensSettings) -> np.ndarray:
    h, w = linear.shape[:2]
    out = np.empty_like(linear)
    cx, cy = w / 2, h / 2
    lines, fringes, corners = (lens.does(part) for part in ("lines", "fringes", "corners"))
    table = _light_table(lens) if corners else None
    across = (np.arange(w, dtype=np.float32) + 0.5 - cx) ** 2 if corners else None
    moves = lines or fringes
    model = _model((w, h), lens, None) if moves else None

    def light(top: int, bottom: int) -> np.ndarray:
        down = (np.arange(top, bottom, dtype=np.float32) + 0.5 - cy) ** 2
        return table[((across + down[:, None]) * (_LIGHT_STEPS / (cx * cx + cy * cy))).astype(np.int32)]

    step = max(8.0, max(w, h) / MESH_CELLS)
    xs = np.unique(np.append(np.arange(0.0, w, step), float(w)).astype(np.int64))
    ys = np.unique(np.append(np.arange(0.0, h, step), float(h)).astype(np.int64))

    def band(first: int) -> None:
        rows = ys[first:first + _BAND_CELLS + 1]
        y0, y1 = int(rows[0]), int(rows[-1])
        if not moves:
            lit = linear[y0:y1] * light(y0, y1)[:, :, None]
            out[y0:y1] = np.minimum(lit + 0.5, 65535.0).astype(np.uint16)
            return
        dx, dy = np.meshgrid(xs - cx, rows - cy)
        r = np.hypot(dx, dy)
        factors = [model.factor(r, c) for c in ((_RED, _GREEN, _BLUE) if fringes else (_GREEN,))]
        places = [(cx + dx * k, cy + dy * k) for k in factors]
        # the photo's rows this band is made from, with what the bicubic filter reads around them
        top = max(0, math.floor(min(float(sy.min()) for _, sy in places)) - 3)
        bottom = min(h, math.ceil(max(float(sy.max()) for _, sy in places)) + 3)
        gain = light(top, bottom) if corners else None
        for c in range(3):
            sx, sy = places[c if fringes else 0]
            sy = sy - top
            mesh = [((int(xs[i]), int(rows[j]) - y0, int(xs[i + 1]), int(rows[j + 1]) - y0),
                     (sx[j, i], sy[j, i], sx[j + 1, i], sy[j + 1, i],
                      sx[j + 1, i + 1], sy[j + 1, i + 1], sx[j, i + 1], sy[j, i + 1]))
                    for j in range(len(rows) - 1) for i in range(len(xs) - 1)]
            channel = linear[top:bottom, :, c].astype(np.float32)
            if gain is not None:
                channel = np.minimum(channel * gain, 65535.0)  # white stays an even white
            moved = Image.fromarray(channel, "F").transform((w, y1 - y0), Image.Transform.MESH, mesh,
                                                            resample=Image.Resampling.BICUBIC)
            out[y0:y1, :, c] = np.clip(np.asarray(moved) + 0.5, 0.0, 65535.0).astype(np.uint16)

    with ThreadPoolExecutor(_WORKERS) as pool:
        list(pool.map(band, range(0, len(ys) - 1, _BAND_CELLS)))
    return out


def correct(linear: np.ndarray, lens: LensSettings, focal35: float | None) -> np.ndarray:
    """The corrected picture of a decoded photo (height x width x 3, uint16 linear), the same size.

    Where the corrected picture reaches past the photo (only when not trimmed) it is black.
    """
    if not lens.active():
        return linear
    if lens.profile is not None:
        return _apply_profile(linear, lens)
    h, w = linear.shape[:2]
    m = _model((w, h), lens, focal35)
    mesh = _mesh(m)
    out = np.empty_like(linear)
    for c in range(linear.shape[2]):
        channel = Image.fromarray(np.ascontiguousarray(linear[:, :, c], dtype=np.float32), "F")
        moved = channel.transform((w, h), Image.Transform.MESH, mesh, resample=Image.Resampling.BICUBIC)
        out[:, :, c] = np.clip(np.asarray(moved), 0, 65535).round().astype(np.uint16)
    return out


def correct_source(source, lens: LensSettings, focal35: float | None):
    """A ``core.decode.Source`` with corrected pixels; the same object when nothing changes."""
    if not lens.active():
        return source
    return replace(source, linear=correct(source.linear, lens, focal35))


def focal35_of(path) -> float | None:
    """The 35 mm equivalent focal length the photo's file says it was shot at; None when it does not say
    (or cannot be read), and ``correct`` then uses its default."""
    if path is None:
        return None
    try:
        from . import photoinfo
        return photoinfo.read(path).focal35
    except Exception:
        return None
