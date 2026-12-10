"""Lens correction: straighten the lines a fisheye-like wide lens (GoPro, action cams) bends. No Qt.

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

Correction happens on the decoded photo, before the Remove spots, tone, crop and effects.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from PIL import Image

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

    def is_default(self) -> bool:
        return self == LensSettings()

    def active(self) -> bool:
        """True when the pixels change."""
        return self.on and self.amount > 0

    def to_dict(self) -> dict:
        return {"on": self.on, "amount": self.amount, "trim": self.trim}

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
        return cls(
            on=data.get("on") is True,
            amount=int(round(min(AMOUNT_MAX, max(AMOUNT_MIN, amount)))),
            trim=data.get("trim") is not False,
        )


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

    def factor(self, r: np.ndarray) -> np.ndarray:
        """Source radius / corrected radius, for corrected radii ``r`` (>= 0)."""
        r = np.asarray(r, dtype=np.float64)
        safe = np.where(r > 1e-9, r, 1.0)
        return np.where(r > 1e-9, _g(self.zoom * safe, self.f, self.a) / safe, self.zoom)


def _model(size: tuple[int, int], lens: LensSettings, focal35: float | None) -> _Model:
    w, h = size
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
    # source radius r * factor(r) = G(zoom r) rises with r; find r for rs
    lo, hi = 0.0, rs / max(1e-9, float(m.factor(rs))) * 4 + 1
    while float(_g(m.zoom * hi, m.f, m.a)) < rs and hi < 1e7:
        hi *= 2
    for _ in range(60):
        mid = (lo + hi) / 2
        if float(_g(m.zoom * mid, m.f, m.a)) < rs:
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


def correct(linear: np.ndarray, lens: LensSettings, focal35: float | None) -> np.ndarray:
    """The corrected picture of a decoded photo (height x width x 3, uint16 linear), the same size.

    Where the corrected picture reaches past the photo (only when not trimmed) it is black.
    """
    if not lens.active():
        return linear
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
