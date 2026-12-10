"""Auto straighten: how far a photo is tilted, measured from its horizon or its long upright lines.

Pure numpy and Pillow, no Qt. The measurement is made on a small upright preview of the photo after
its flip and quarter turns (the *oriented* photo, see ``core/crop.py``), so the result is the
straighten angle to store, whatever angle the photo has now.

The method
    1. Edges: Sobel gradients of a lightly smoothed grey copy, at most ``WORK_PX`` on the long side.
       Only edge pixels whose gradient points (nearly) across the line family being looked for are
       kept, thinned to one pixel across the edge.
    2. Candidates: a Hough vote over angles within ``MAX_TILT`` of level (or of upright), each pixel
       voting with its gradient strength. The strongest few peaks are candidate lines.
    3. Check: each candidate collects the edge pixels near it and gets a robust quadratic fit (a
       wide lens bends a horizon that is off the middle), then the tilt is read as the slope where
       the curve crosses the middle of the photo. It is kept only if it is straight enough and its
       edge is unbroken over enough of the photo's width (or height): scattered ripples that happen
       to line up do not count.
    4. Decision: a horizon wins. Without one, at least two upright lines must agree. Anything less
       is "not sure": the photo keeps the angle it has. A horizon must also look like one: it
       crosses the middle neither near the top nor in the lower part of the photo, its edge stands
       out from the texture just above and below it, and it is darker below (water) than above (sky
       or land). Among those, the longest and strongest wins, leaning towards small tilts.
       The thresholds were set on the user's own trip photos (Sony RX0 II, 2026-12-03): on 141 of
       them it straightened 68 and left the rest; its known mistake is a long kayak hull in the
       foreground taken for the horizon.

Sign: the straighten angle turns the picture clockwise (``core/crop.py``). A horizon whose right end
is lower (the picture turned clockwise) needs a negative angle.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

WORK_PX = 900             # long side the measurement works at
MAX_TILT = 10.0           # degrees; a bigger tilt is taken as intended, not a mistake
ANGLE_STEP = 0.25         # Hough angle step, degrees
RHO_BIN = 2.0             # Hough distance step, pixels
PEAKS = 10                # candidate lines looked at per family
BAND_PX = 3.0             # how near a candidate an edge pixel must be to belong to it
FIT_PX = 1.5              # residual a supporting pixel may have after the fit
ORIENT_TOL = 20.0         # degrees between an edge pixel's own direction and the family
MIN_EDGE = 0.04           # weakest gradient that counts as an edge (grey 0..1, Sobel units / 4)
HORIZON_COVER = 0.5       # share of the width a horizon's pixels must cover
UPRIGHT_COVER = 0.3       # share of the height an upright line's pixels must cover
UPRIGHT_STAND_OUT = 1.6  # upright lines (walls, masts) must stand out more: rock and ripples make many
UPRIGHT_AGREE = 1.0       # degrees within which two upright lines must agree
MAX_RMS = 1.0             # pixels, after the fit
MAX_SAG = 0.03            # largest bend of the fitted curve, as a share of the photo's width
COVER_BINS = 48
DENSE = 0.5               # share of a stretch's columns that must lie on the line for it to count
HORIZON_TOP, HORIZON_BOTTOM = 0.12, 0.72   # where a horizon may cross the middle, share of the height
STAND_OUT = 1.3           # a horizon's edge must be this much stronger than the texture beside it
DARKER_BELOW = 0.05       # water is darker than the sky or land above it (grey 0..1)
TILT_PRIOR = 4.0          # degrees; how fast the preference for small tilts falls off


@dataclass(frozen=True)
class Measurement:
    """``angle`` is the straighten angle to store, or None when not sure. ``source`` is "horizon",
    "lines" or "". ``lines`` are the measured lines as (x0, y0, x1, y1) fractions of the oriented
    photo, for showing what was measured."""

    angle: float | None
    source: str
    lines: tuple[tuple[float, float, float, float], ...] = ()

    @property
    def found(self) -> bool:
        return self.angle is not None


NOT_SURE = Measurement(None, "")


@dataclass(frozen=True)
class _Line:
    tilt: float          # degrees, slope at the middle: + means the far end is further down / right
    cover: float         # share of the span covered by supporting pixels
    strength: float      # summed gradient of the supporting pixels
    rms: float
    rho: float           # where it crosses the middle, across the family (pixels)
    segment: tuple[float, float, float, float]  # in work pixels, along-axis coordinates


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def measure(rgb: np.ndarray) -> Measurement:
    """The straighten angle for an oriented photo given as height x width x 3 (uint8 or float 0..1)."""
    grey = _work(rgb)
    h, w = grey.shape
    if min(h, w) < 32:
        return NOT_SURE
    gx, gy = _sobel(_smooth(grey))

    mag = np.hypot(gx, gy)
    horizon = _likeliest([line for line in _lines(gx, gy, w, h)
                        if line.cover >= HORIZON_COVER and line.rms <= MAX_RMS
                        and _looks_like_horizon(line, grey, mag)])
    if horizon is not None:
        x0, y0, x1, y1 = horizon.segment
        return Measurement(_angle(-horizon.tilt), "horizon", ((x0 / w, y0 / h, x1 / w, y1 / h),))

    # Upright lines: the same search on the transposed picture, where they lie level.
    uprights = [line for line in _lines(gy.T, gx.T, h, w)
                if line.cover >= UPRIGHT_COVER and line.rms <= MAX_RMS and _stands_out(line, mag.T, UPRIGHT_STAND_OUT)]
    agreeing = _agreeing(uprights)
    if len(agreeing) >= 2:
        tilt = float(np.median([line.tilt for line in agreeing]))
        segments = tuple((y0 / w, x0 / h, y1 / w, x1 / h) for x0, y0, x1, y1 in (l.segment for l in agreeing))
        return Measurement(_angle(tilt), "lines", segments)
    return NOT_SURE


def measure_photo(path: Path, flip: bool = False, turns: int = 0, lens=None) -> Measurement:
    """Measure a photo file from its upright preview, after the given flip and quarter turns. With an
    active ``lens`` (core.lens.LensSettings) the preview is the lens-corrected picture: that is what the
    crop's angle turns, and a wide-angle photo's lines are only straight after the correction."""
    from .develop import EditSettings
    from .thumbnails import render_thumbnail  # the preview reader; kept local so this module stays light

    settings = EditSettings(lens=lens) if lens is not None and lens.active() else None
    rgb = np.asarray(render_thumbnail(Path(path), settings).convert("RGB"))
    if flip:
        rgb = rgb[:, ::-1]
    if turns % 4:
        rgb = np.rot90(rgb, -(turns % 4))
    return measure(np.ascontiguousarray(rgb))


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
def _angle(value: float) -> float:
    return round(value, 1) + 0.0


def _work(rgb: np.ndarray) -> np.ndarray:
    """A grey copy, at most ``WORK_PX`` on the long side, 0..1."""
    arr = np.asarray(rgb)
    if arr.ndim == 2:
        arr = np.stack([arr] * 3, axis=-1)
    arr = arr[..., :3]
    if arr.dtype != np.uint8:
        arr = (np.clip(arr.astype(np.float32), 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    image = Image.fromarray(np.ascontiguousarray(arr))
    if max(image.size) > WORK_PX:
        scale = WORK_PX / max(image.size)
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                             Image.Resampling.BOX)
    return np.asarray(image.convert("L"), dtype=np.float32) / 255.0


def _smooth(g: np.ndarray) -> np.ndarray:
    """A [1 2 1] blur each way: calms ripples and sensor noise, keeps long edges."""
    p = np.pad(g, 1, mode="edge")
    v = (p[:-2] + 2 * p[1:-1] + p[2:]) * 0.25
    return (v[:, :-2] + 2 * v[:, 1:-1] + v[:, 2:]) * 0.25


def _sobel(g: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    p = np.pad(g, 1, mode="edge")
    gx = ((p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])) * 0.25
    gy = ((p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])) * 0.25
    return gx, gy


def _edge_points(gx: np.ndarray, gy: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Pixels of nearly level edges (gradient pointing up or down), thinned to one pixel in y.
    Returns x, y, strength and the edge's own tilt in degrees."""
    mag = np.hypot(gx, gy)
    h, w = mag.shape
    level = np.abs(gx) <= np.abs(gy) * math.tan(math.radians(ORIENT_TOL))
    peak = np.zeros_like(level)
    peak[1:-1] = (mag[1:-1] >= mag[:-2]) & (mag[1:-1] > mag[2:])
    keep = level & peak & (mag >= MIN_EDGE)
    keep[:3] = keep[-3:] = False
    keep[:, :3] = keep[:, -3:] = False
    ys, xs = np.nonzero(keep)
    strength = mag[ys, xs]
    # an edge's direction is across its gradient: tilt = atan(-gx / gy)
    tilt = np.degrees(np.arctan(-gx[ys, xs] / gy[ys, xs]))
    if len(xs) > 40000:  # keep the strongest; enough for any line, bounded time
        top = np.argpartition(strength, -40000)[-40000:]
        xs, ys, strength, tilt = xs[top], ys[top], strength[top], tilt[top]
    return xs.astype(np.float64), ys.astype(np.float64), strength.astype(np.float64), tilt


def _lines(gx: np.ndarray, gy: np.ndarray, w: int, h: int) -> list[_Line]:
    """Checked candidate lines of the level family, strongest Hough peaks first."""
    xs, ys, strength, own = _edge_points(gx, gy)
    if len(xs) < 20:
        return []
    angles = np.arange(-MAX_TILT, MAX_TILT + 1e-9, ANGLE_STEP)
    rad = np.radians(angles)
    reach = w * math.sin(math.radians(MAX_TILT))
    n_bins = int((h + 2 * reach) / RHO_BIN) + 2
    acc = np.zeros((len(angles), n_bins))
    for i, a in enumerate(rad):
        # pixels vote only for angles near their own direction
        near = np.abs(own - angles[i]) <= 3.0
        if not near.any():
            continue
        rho = -xs[near] * math.sin(a) + ys[near] * math.cos(a)
        bins = ((rho + reach) / RHO_BIN).astype(np.int64)
        acc[i] += np.bincount(np.clip(bins, 0, n_bins - 1), weights=strength[near], minlength=n_bins)

    found: list[_Line] = []
    work = acc.copy()
    for _ in range(PEAKS):
        i, j = np.unravel_index(int(np.argmax(work)), work.shape)
        if work[i, j] <= 0:
            break
        work[max(0, i - 8):i + 9, max(0, j - 4):j + 5] = 0
        a = rad[i]
        rho = j * RHO_BIN - reach + RHO_BIN / 2
        line = _check(xs, ys, strength, own, a, rho, w)
        if line is not None and all(abs(line.rho - other.rho) > 6 for other in found):
            found.append(line)
    return found


def _check(xs, ys, strength, own, a: float, rho: float, w: int) -> _Line | None:
    """Fit the pixels near the line (angle ``a``, distance ``rho``) and measure it."""
    dist = np.abs(-xs * math.sin(a) + ys * math.cos(a) - rho)
    pick = (dist <= BAND_PX) & (np.abs(own - math.degrees(a)) <= ORIENT_TOL)
    if pick.sum() < 0.1 * w:
        return None
    x, y, s, o = xs[pick], ys[pick], strength[pick], own[pick]
    xm = w / 2.0
    coef = None
    for band in (BAND_PX, 2.0, FIT_PX):
        if len(x) < 0.1 * w:
            return None
        coef = np.polyfit(x - xm, y, 2, w=np.sqrt(s))
        res = np.abs(np.polyval(coef, x - xm) - y)
        keep = res <= band
        x, y, s, o = x[keep], y[keep], s[keep], o[keep]
    if coef is None or len(x) < 0.1 * w:
        return None
    # one more fit on the final pixels; a straight line when there is little to bend
    coef = np.polyfit(x - xm, y, 2 if np.ptp(x) > 0.4 * w else 1, w=np.sqrt(s))
    if len(coef) == 2:
        coef = np.array([0.0, coef[0], coef[1]])
    res = np.polyval(coef, x - xm) - y
    rms = float(np.sqrt(np.average(res ** 2, weights=s)))
    sag = abs(coef[0]) * (w / 2.0) ** 2
    if sag > MAX_SAG * w:
        return None
    # cover: the share of the width where the edge is (nearly) unbroken. Counting a stretch only when
    # most of its columns have a pixel on the line keeps scattered ripples from filling the gaps.
    columns = np.unique(np.clip(x.astype(np.int64), 0, w - 1))
    per_bin = np.bincount((columns * COVER_BINS) // w, minlength=COVER_BINS)[:COVER_BINS]
    cover = float(np.mean(per_bin >= DENSE * (w / COVER_BINS)))
    tilt = math.degrees(math.atan(coef[1]))
    x0, x1 = float(x.min()), float(x.max())
    segment = (x0, float(np.polyval(coef, x0 - xm)), x1, float(np.polyval(coef, x1 - xm)))
    return _Line(tilt=tilt, cover=cover, strength=float(s.sum()), rms=rms, rho=float(coef[2]), segment=segment)


def _along(line: _Line, h: int) -> tuple[np.ndarray, np.ndarray]:
    """Columns and rows of the line, one per column it covers."""
    x0, y0, x1, y1 = line.segment
    xs = np.arange(int(x0), int(x1) + 1)
    return xs, np.interp(xs, [x0, x1], [y0, y1])


def _band_mean(values: np.ndarray, xs: np.ndarray, ys: np.ndarray, offsets) -> float:
    h = values.shape[0]
    return float(np.mean([values[np.clip(np.round(ys + d).astype(np.int64), 0, h - 1), xs] for d in offsets]))


def _stands_out(line: _Line, mag: np.ndarray, ratio: float) -> bool:
    """The line's edge is ``ratio`` times stronger than the texture just above and below it."""
    h, w = mag.shape
    xs, ys = _along(line, h)
    if len(xs) < 8:
        return False
    near, far = max(3, round(0.008 * w)), max(8, round(0.045 * w))
    on = max(_band_mean(mag, xs, ys, (d,)) for d in (-1, 0, 1))  # the edge is thin: its best row
    around = max(_band_mean(mag, xs, ys, range(-far, -near, 3)), _band_mean(mag, xs, ys, range(near, far, 3)))
    return on >= ratio * max(around, 1e-6)


def _looks_like_horizon(line: _Line, grey: np.ndarray, mag: np.ndarray) -> bool:
    h, w = grey.shape
    if not HORIZON_TOP <= line.rho / h <= HORIZON_BOTTOM or not _stands_out(line, mag, STAND_OUT):
        return False
    xs, ys = _along(line, h)
    near, far = max(3, round(0.008 * w)), max(8, round(0.045 * w))
    mean_in = lambda values, offsets: _band_mean(values, xs, ys, offsets)  # noqa: E731
    return mean_in(grey, range(-far, -near, 3)) >= mean_in(grey, range(near, far, 3)) + DARKER_BELOW



def _likeliest(lines: list[_Line]) -> _Line | None:
    """The longest, strongest line wins, with a lean towards small tilts: a hand-held photo is rarely
    more than a few degrees off, while a shoreline running away from the camera slopes a lot."""
    def score(line: _Line) -> float:
        return line.cover * line.strength / (1.0 + (line.tilt / TILT_PRIOR) ** 2)
    return max(lines, key=score) if lines else None


def _agreeing(lines: list[_Line]) -> list[_Line]:
    """The largest group of lines whose tilts lie within ``UPRIGHT_AGREE`` of each other."""
    best: list[_Line] = []
    for line in lines:
        group = [other for other in lines if abs(other.tilt - line.tilt) <= UPRIGHT_AGREE]
        if len(group) > len(best) or (len(group) == len(best) and
                                      sum(g.strength for g in group) > sum(b.strength for b in best)):
            best = group
    return best
