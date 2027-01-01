"""The colour grade: white balance shift, tone curves, saturation, the colour mixer, black and white, split toning.

Pure numpy, no Qt. This is the part of a look that the Light and Effects sliders cannot make; it is what an
imported preset (see ``lrpresets``) carries besides those sliders. The Edit panel's White balance section sets
``temp`` and ``tint`` (by hand, or measured by ``neutral_shift``); the rest has no panel: a photo gets it from a
preset. All of it is kept in the photo's sidecar, and ``develop.render`` applies it.

Everything here works on one pixel at a time, so a view, a strip of an export and a thumbnail give the same
colours. Order of operations (each one only runs when it is set)
    0. White balance   gains on the linear data, before the tone pipeline (``wb_gains``, used by ``develop``)
    1. Curves          the region curve (shadows, darks, lights, highlights), the point curve, then one
                       point curve per channel, on the displayed sRGB values
    2. Colour mixer    per colour band: hue shift, saturation, brightness
    3. Black and white brightness per colour band, colour removed; or Saturation and Vibrance
    4. Split toning    one tint for the shadows, one for the highlights
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from functools import lru_cache

import numpy as np

BANDS = ("red", "orange", "yellow", "green", "aqua", "blue", "purple", "magenta")
_BAND_HUES = (0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 270.0, 300.0)
_ZEROS = (0,) * len(BANDS)
DEFAULT_SPLITS = (25, 50, 75)
MAX_CURVE_POINTS = 32

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
_CODES = 65536

WB_LIMIT = 300             # temp and tint go this far either way: enough for a 3000 K lamp on a daylight photo
_WB_WHITES = (100, 200)     # beyond a shift of this much burnt-out whites are kept white, fully from the second value
_WB_TEMP_STOPS = 0.45      # red up and blue down by this many stops at +100
_WB_TINT_STOPS = 0.30      # green down by this many stops at +100 (towards magenta)
_REGION_STRENGTH = (0.10, 0.14, 0.14, 0.10)  # how far each region of the curve moves at +100, sRGB units
_HUE_SHIFT = 30.0          # degrees at +100
_BAND_LUM_STOPS = 0.6      # brightness of a fully saturated colour at +100
_GRAY_MIX_STOPS = 0.8
_VIBRANCE_DOWN = 0.7       # share of the colour Vibrance -100 takes away
_SPLIT_STRENGTH = 0.35     # tint laid on at saturation 100


def _int(value: object, lo: int, hi: int, default: int = 0) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not np.isfinite(number):
        return default
    return int(round(min(hi, max(lo, number))))


def _band_values(raw: object) -> tuple[int, ...]:
    if not isinstance(raw, (list, tuple)) or len(raw) != len(BANDS):
        return _ZEROS
    return tuple(_int(v, -100, 100) for v in raw)


def curve_points(raw: object) -> tuple[tuple[int, int], ...]:
    """A point curve as ((x, y), ...) in 0..255 with x rising; () for a straight line or anything unusable.
    Accepts pairs or a flat list x0, y0, x1, y1, ... (how a preset file writes it)."""
    if not isinstance(raw, (list, tuple)):
        return ()
    items = list(raw)
    if items and not isinstance(items[0], (list, tuple)):
        if len(items) % 2:
            return ()
        items = [items[i:i + 2] for i in range(0, len(items), 2)]
    points: dict[int, int] = {}
    for item in items[:MAX_CURVE_POINTS * 4]:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return ()
        x, y = _int(item[0], 0, 255, -1), _int(item[1], 0, 255, -1)
        if x < 0 or y < 0:
            return ()
        points[x] = y
    ordered = tuple(sorted(points.items()))[:MAX_CURVE_POINTS]
    if len(ordered) < 2 or all(x == y for x, y in ordered):
        return ()
    return ordered


@dataclass(frozen=True)
class Grade:
    temp: int = 0            # -WB_LIMIT cooler .. +WB_LIMIT warmer, on top of the photo's own white balance
    tint: int = 0            # -WB_LIMIT green .. +WB_LIMIT magenta
    saturation: int = 0      # -100..+100
    vibrance: int = 0
    curve: tuple = ()        # point curves: ((x, y), ...) in 0..255; () is a straight line
    curve_red: tuple = ()
    curve_green: tuple = ()
    curve_blue: tuple = ()
    regions: tuple = (0, 0, 0, 0)   # shadows, darks, lights, highlights: -100..+100
    splits: tuple = DEFAULT_SPLITS  # where the regions meet, in percent
    hue: tuple = _ZEROS      # per colour band (BANDS): -100..+100
    sat: tuple = _ZEROS
    lum: tuple = _ZEROS
    gray: bool = False       # black and white
    gray_mix: tuple = _ZEROS
    shadow_hue: int = 0      # split toning: hue 0..359, saturation 0..100
    shadow_sat: int = 0
    highlight_hue: int = 0
    highlight_sat: int = 0
    balance: int = 0         # -100 more shadow tint .. +100 more highlight tint

    def is_default(self) -> bool:
        return self == _DEFAULT

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> "Grade":
        """Tolerant loader: unknown keys are ignored, bad or out-of-range values are clamped or dropped."""
        if not isinstance(data, dict):
            return _DEFAULT
        return cls(**clean(data))


def clean(data: dict) -> dict:
    """The grade fields found in ``data``, each checked and clamped; fields that are not there are left out."""
    out: dict = {}
    for key in ("temp", "tint"):
        if key in data:
            out[key] = _int(data[key], -WB_LIMIT, WB_LIMIT)
    for key in ("saturation", "vibrance", "balance"):
        if key in data:
            out[key] = _int(data[key], -100, 100)
    for key in ("curve", "curve_red", "curve_green", "curve_blue"):
        if key in data:
            out[key] = curve_points(data[key])
    if "regions" in data:
        raw = data["regions"]
        ok = isinstance(raw, (list, tuple)) and len(raw) == 4
        out["regions"] = tuple(_int(v, -100, 100) for v in raw) if ok else (0, 0, 0, 0)
    if "splits" in data:
        raw = data["splits"]
        splits = tuple(_int(v, 5, 95, -1) for v in raw) if isinstance(raw, (list, tuple)) and len(raw) == 3 else ()
        out["splits"] = splits if len(splits) == 3 and splits[0] < splits[1] < splits[2] else DEFAULT_SPLITS
    for key in ("hue", "sat", "lum", "gray_mix"):
        if key in data:
            out[key] = _band_values(data[key])
    if "gray" in data:
        out["gray"] = data["gray"] is True
    for key in ("shadow_hue", "highlight_hue"):
        if key in data:
            out[key] = _int(data[key], 0, 360) % 360
    for key in ("shadow_sat", "highlight_sat"):
        if key in data:
            out[key] = _int(data[key], 0, 100)
    return out


_DEFAULT = Grade()
FIELDS = tuple(f.name for f in fields(Grade))


# ---------------------------------------------------------------------------
# White balance
# ---------------------------------------------------------------------------
def wb_gains(grade: Grade) -> tuple[float, float, float] | None:
    """Gains for the linear red, green and blue, or None when the white balance is not moved. Brightness is
    kept: the gains leave a neutral grey as bright as it was."""
    if not (grade.temp or grade.tint):
        return None
    t, m = grade.temp / 100.0, grade.tint / 100.0
    gains = np.array([2.0 ** (_WB_TEMP_STOPS * t), 2.0 ** (-_WB_TINT_STOPS * m), 2.0 ** (-_WB_TEMP_STOPS * t)])
    gains /= float(gains @ _LUMA)
    return float(gains[0]), float(gains[1]), float(gains[2])


def keep_whites(rgb: np.ndarray, linear: np.ndarray, grade: Grade) -> np.ndarray:
    """Burnt-out parts after a strong white balance shift. A channel at the sensor's limit was really brighter than
    recorded, so its gain leaves too little of it: a lamp turns cyan. Such a channel is raised to the pixel's
    brightest one. ``rgb`` is the shifted picture (0..1), ``linear`` the 16-bit data it came from. Shifts up to
    100 pass untouched: they look as they did before the sliders went further."""
    start, full = _WB_WHITES
    amount = min(1.0, (max(abs(grade.temp), abs(grade.tint)) - start) / (full - start))
    if amount <= 0:
        return rgb
    near = np.clip((np.arange(_CODES, dtype=np.float32) / (_CODES - 1) - 0.9) / 0.1, 0.0, 1.0)
    near = (amount * near * near * (3.0 - 2.0 * near)).astype(np.float32)
    return rgb + near[linear] * (rgb.max(axis=-1, keepdims=True) - rgb)


PICK_PX = 5                # Pick a neutral averages a square of this many pixels
_PICK_CLIPPED = 0.99       # a channel this bright has lost its true value, so the colour cannot be measured
_PICK_DARK = 0.003         # below this brightness, or
_PICK_DARK_CHANNEL = 0.001  # with a channel below this, noise and rounding decide the colour


class UnusableSpot(ValueError):
    """The spot cannot tell the colour of the light; the text says why, for the user."""


def neutral_shift(linear: np.ndarray) -> tuple[int, int]:
    """The (temp, tint) that make these pixels grey: ``wb_gains`` solved for equal red, green and blue. ``linear``
    is a small area of linear 16-bit RGB, before any tone step. Raises ``UnusableSpot``."""
    pixels = np.asarray(linear, dtype=np.float64).reshape(-1, 3) / (_CODES - 1)
    if not len(pixels):
        raise UnusableSpot("Nothing to measure here. Try another spot.")
    if pixels.max() >= _PICK_CLIPPED:
        raise UnusableSpot("Too bright to measure. Try a darker spot.")
    mean = pixels.mean(axis=0)
    if mean @ _LUMA < _PICK_DARK or mean.min() < _PICK_DARK_CHANNEL:
        raise UnusableSpot("Too dark to measure. Try a lighter spot.")
    r, g, b = mean
    temp = 100.0 * np.log2(b / r) / (2.0 * _WB_TEMP_STOPS)
    tint = 100.0 * np.log2(g / np.sqrt(r * b)) / _WB_TINT_STOPS
    return _int(temp, -WB_LIMIT, WB_LIMIT), _int(tint, -WB_LIMIT, WB_LIMIT)


# ---------------------------------------------------------------------------
# Curves
# ---------------------------------------------------------------------------
def _smoothstep(lo: float, hi: float, v: np.ndarray) -> np.ndarray:
    t = np.clip((v - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _bump(x: np.ndarray, lo: float, peak: float, hi: float) -> np.ndarray:
    return _smoothstep(lo, peak, x) * (1.0 - _smoothstep(peak, hi, x))


def _region_curve(x: np.ndarray, regions: tuple, splits: tuple) -> np.ndarray:
    s1, s2, s3 = (s / 100.0 for s in splits)
    shapes = ((0.0, s1 / 2, s2), (0.0, (s1 + s2) / 2, s3), (s1, (s2 + s3) / 2, 1.0), (s2, (s3 + 1) / 2, 1.0))
    y = x.copy()
    for amount, strength, shape in zip(regions, _REGION_STRENGTH, shapes):
        if amount:
            y += amount / 100.0 * strength * _bump(x, *shape)
    return np.maximum.accumulate(np.clip(y, 0.0, 1.0))  # a curve never turns back


def _point_curve(x: np.ndarray, points: tuple) -> np.ndarray:
    """A smooth curve through ``points`` that never overshoots them (monotone cubic, Fritsch-Carlson)."""
    px = np.array([p[0] for p in points], dtype=np.float64) / 255.0
    py = np.array([p[1] for p in points], dtype=np.float64) / 255.0
    h = np.diff(px)
    delta = np.diff(py) / h
    m = np.empty_like(px)
    m[0], m[-1] = delta[0], delta[-1]
    for i in range(1, len(px) - 1):
        if delta[i - 1] * delta[i] <= 0:
            m[i] = 0.0
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    i = np.clip(np.searchsorted(px, x, side="right") - 1, 0, len(px) - 2)
    t = np.clip((x - px[i]) / h[i], 0.0, 1.0)
    t2, t3 = t * t, t * t * t
    y = ((2 * t3 - 3 * t2 + 1) * py[i] + (t3 - 2 * t2 + t) * h[i] * m[i]
         + (-2 * t3 + 3 * t2) * py[i + 1] + (t3 - t2) * h[i] * m[i + 1])
    return np.clip(y, 0.0, 1.0)


@lru_cache(maxsize=8)
def _curve_luts(curve: tuple, red: tuple, green: tuple, blue: tuple, regions: tuple, splits: tuple):
    """One table per channel: displayed sRGB code -> value in [0, 1]; None when every curve is straight."""
    if not (curve or red or green or blue or any(regions)):
        return None
    x = np.arange(_CODES, dtype=np.float64) / (_CODES - 1)
    if any(regions):
        x = _region_curve(x, regions, splits)
    if curve:
        x = _point_curve(x, curve)
    luts = []
    for points in (red, green, blue):
        lut = (_point_curve(x, points) if points else x).astype(np.float32)
        lut.setflags(write=False)
        luts.append(lut)
    return tuple(luts)


# ---------------------------------------------------------------------------
# Colour
# ---------------------------------------------------------------------------
def _hue_sat(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Hue in degrees, saturation in [0, 1] (0 for greys), and the largest and smallest channel."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    chroma = mx - mn
    safe = np.maximum(chroma, np.float32(1e-6))
    hue = np.where(mx == r, (g - b) / safe, np.where(mx == g, (b - r) / safe + np.float32(2.0),
                                                     (r - g) / safe + np.float32(4.0)))
    hue *= np.float32(60.0)
    np.mod(hue, np.float32(360.0), out=hue)
    return hue, chroma / np.maximum(mx, np.float32(1e-6)), mx, mn


_HUE_STEPS = 4  # table entries per degree


def _per_band(hue: np.ndarray, values: tuple) -> np.ndarray:
    """``values`` (one per colour band) blended by hue: each colour takes from its two nearest bands."""
    xs = np.array((*_BAND_HUES, 360.0))
    ys = np.array((*values, values[0])) / 100.0
    table = np.interp(np.arange(360 * _HUE_STEPS + 1) / _HUE_STEPS, xs, ys).astype(np.float32)
    return table[(hue * np.float32(_HUE_STEPS)).astype(np.intp)]


def _from_hue(hue: np.ndarray, mx: np.ndarray, mn: np.ndarray) -> np.ndarray:
    """The colour with this hue between the given largest and smallest channel values."""
    span = mx - mn
    sixth = hue / np.float32(60.0)
    out = np.empty((*hue.shape, 3), dtype=np.float32)
    for channel, offset in enumerate((5.0, 3.0, 1.0)):
        k = np.mod(sixth + np.float32(offset), np.float32(6.0))
        np.minimum(k, np.float32(4.0) - k, out=k)
        np.clip(k, 0.0, 1.0, out=k)
        out[..., channel] = mx - span * k
    return out


def _tint_colour(hue: float) -> np.ndarray:
    """A pure colour of this hue with its brightness taken out: adding it tints without brightening."""
    colour = _from_hue(np.array([hue], dtype=np.float32), np.ones(1, np.float32), np.zeros(1, np.float32))[0]
    return (colour - float(colour @ _LUMA)).astype(np.float32)


def _mixer(rgb: np.ndarray, grade: Grade) -> np.ndarray:
    bands = any(grade.hue) or any(grade.sat) or any(grade.lum) or (grade.gray and any(grade.gray_mix))
    hue = sat = None
    if bands or grade.vibrance:
        hue, sat, mx, mn = _hue_sat(rgb)
        if any(grade.hue) and not grade.gray:
            rgb = _from_hue((hue + _HUE_SHIFT * _per_band(hue, grade.hue)) % 360.0, mx, mn)
    y = rgb @ _LUMA
    if any(grade.lum) and not grade.gray:
        gain = np.exp2(_BAND_LUM_STOPS * _per_band(hue, grade.lum) * sat)
        rgb = rgb * gain[..., None]
        y = y * gain
    if grade.gray:
        if any(grade.gray_mix):
            y = y * np.exp2(_GRAY_MIX_STOPS * _per_band(hue, grade.gray_mix) * sat)
        return np.repeat(y[..., None], 3, axis=-1)
    k = None
    if grade.saturation:
        k = np.float32(1.0 + grade.saturation / 100.0)
    if grade.vibrance:
        v = grade.vibrance / 100.0
        vib = 1.0 + v * (1.0 - sat) if v > 0 else np.float32(1.0 + _VIBRANCE_DOWN * v)  # pale colours gain most
        k = vib if k is None else k * vib
    if any(grade.sat):
        band = 1.0 + _per_band(hue, grade.sat)
        k = band if k is None else k * band
    if k is not None:
        k = np.asarray(k, dtype=np.float32)
        rgb = y[..., None] + (rgb - y[..., None]) * (k[..., None] if k.ndim else k)
    return rgb


def _split_tone(rgb: np.ndarray, grade: Grade) -> np.ndarray:
    y = np.clip(rgb @ _LUMA, 0.0, 1.0)
    pivot = 0.5 - grade.balance / 250.0
    high = _smoothstep(pivot - 0.35, pivot + 0.35, y)
    envelope = 1.0 - np.abs(2.0 * y - 1.0) ** 3  # black stays black, white stays white
    out = rgb
    if grade.shadow_sat:
        weight = (grade.shadow_sat / 100.0 * _SPLIT_STRENGTH) * (1.0 - high) * envelope
        out = out + weight[..., None] * _tint_colour(grade.shadow_hue)
    if grade.highlight_sat:
        weight = (grade.highlight_sat / 100.0 * _SPLIT_STRENGTH) * high * envelope
        out = out + weight[..., None] * _tint_colour(grade.highlight_hue)
    return out


def apply(rgb: np.ndarray, grade: Grade) -> np.ndarray:
    """Steps 1 to 4 on displayed sRGB values (float, about [0, 1], any shape ending in 3). Returns float32;
    the caller clips."""
    luts = _curve_luts(grade.curve, grade.curve_red, grade.curve_green, grade.curve_blue,
                       grade.regions, grade.splits)
    if luts is not None:
        codes = np.clip(rgb, 0.0, 1.0)
        codes = (codes * (_CODES - 1) + 0.5).astype(np.uint16)
        rgb = np.stack([luts[c][codes[..., c]] for c in range(3)], axis=-1)
    else:
        rgb = np.asarray(rgb, dtype=np.float32)
    if (grade.gray or grade.saturation or grade.vibrance or any(grade.hue) or any(grade.sat) or any(grade.lum)):
        rgb = _mixer(np.clip(rgb, 0.0, 1.0).astype(np.float32, copy=False), grade)
    if grade.shadow_sat or grade.highlight_sat:
        rgb = _split_tone(rgb, grade)
    return rgb.astype(np.float32, copy=False)
