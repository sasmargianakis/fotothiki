"""Spot removal without any learned model: Clone, Heal and Remove. Pure numpy and Pillow, no Qt.

A *spot* is a brush stroke over something that should go. Its place is stored as fractions of the
decoded photo (before any turn or crop), so the same spot fits a half-size preview, the full
photo and a thumbnail alike. Spots are applied to the linear pixels, one after the other, before
the tone pipeline and before the crop.

Clone    copies the pixels found at ``source`` (an offset) over the stroke, with a soft edge.
Heal     does the same, then adds a smooth correction (a *membrane*: the difference between the
         surroundings of the stroke and of the source, interpolated across the stroke) so that the
         copied texture takes on the colour and light of its new place.
Remove   has no single source. A patch-based fill (multi-scale PatchMatch) decides, cell by cell
         on a coarse grid, where each bit of the stroke is best copied from. That decision is made
         once, when the spot is painted, and stored with the spot (``Fill``); applying it is then
         plain copying plus the heal correction, so the view and the export show the same picture.
"""

from __future__ import annotations

import base64
import math
import zlib
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np
from PIL import Image, ImageFilter

REMOVE, HEAL, CLONE = "remove", "heal", "clone"
TOOLS = (REMOVE, HEAL, CLONE)

SIZE_MIN, SIZE_MAX = 1, 100       # the Size slider
RADIUS_PER_SIZE = 0.0005          # brush radius per slider step, as a fraction of the photo's longer side
RADIUS_MIN, RADIUS_MAX = SIZE_MIN * RADIUS_PER_SIZE, SIZE_MAX * RADIUS_PER_SIZE
DEFAULT_SIZE = 30
DEFAULT_FEATHER = 0.35
REMOVE_FEATHER = 0.3              # Remove has no Feather slider
MAX_SPOTS = 300
MAX_POINTS = 48                   # per stroke, after simplifying

_GAMMA = 2.2                      # blending and matching are done on gamma-encoded values
_ENCODE = (np.arange(65536, dtype=np.float64) / 65535.0) ** (1.0 / _GAMMA)
_ENCODE = _ENCODE.astype(np.float32)
_ENCODE.setflags(write=False)

_MEMBRANE_PX = 64                 # the heal correction is solved on a grid about this large
_FILL_CELLS = 56                  # the stroke's longer side, in cells of the fill grid
_FILL_CONTEXT = 2.0               # how far around the stroke the fill looks for material (x its size)
_PATCH = 3                        # patch radius: 7 x 7 cells
_PEEL_PATCH = 2                   # patch radius of the first, ring-by-ring pass
_PEEL_EXTENT = 16                 # that pass runs where the stroke is at most this many cells long
_DEPTH_FALLOFF = 0.8              # weight of a cell per step into the hole, when patches are compared
_COHERENCE = 1.0                  # what a cell pays per neighbour that copies from elsewhere (x the texture's strength)
_LOCALITY = 0.5                   # what copying from one stroke-size away costs (x the texture's strength)
_TEXTURE_WEIGHT = 4.0             # how much "how rough is it here" counts against colour when patches are compared


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Fill:
    """Where each cell of a Remove spot is copied from.

    A grid of ``cols`` x ``rows`` square cells whose top-left corner is at (``x0``, ``y0``)
    (fractions of the photo's width / height); ``cell`` is a cell's side as a fraction of the
    longer side. ``data`` holds, per cell, the offset to its source in cells (dy, dx as int16,
    zlib, base64). Cells outside the stroke hold (0, 0).
    """

    x0: float
    y0: float
    cell: float
    cols: int
    rows: int
    data: str
    seed: int = 0

    def offsets(self) -> np.ndarray:
        """(rows, cols, 2) int16: dy, dx in cells. Zeros when the data is unusable."""
        return _decode_offsets(self.data, self.cols, self.rows)

    @classmethod
    def from_dict(cls, data: object) -> "Fill | None":
        if not isinstance(data, dict):
            return None
        try:
            fill = cls(x0=round(float(data["x0"]), 6), y0=round(float(data["y0"]), 6),
                       cell=round(float(data["cell"]), 7), cols=int(data["cols"]), rows=int(data["rows"]),
                       data=str(data["data"]), seed=int(data.get("seed", 0)))
        except (KeyError, TypeError, ValueError):
            return None
        usable = (all(math.isfinite(v) for v in (fill.x0, fill.y0, fill.cell)) and fill.cell > 0
                  and 1 <= fill.cols <= 1024 and 1 <= fill.rows <= 1024)
        return fill if usable else None


@lru_cache(maxsize=64)
def _decode_offsets(data: str, cols: int, rows: int) -> np.ndarray:
    try:
        raw = zlib.decompress(base64.b64decode(data.encode("ascii"), validate=True))
        offsets = np.frombuffer(raw, dtype="<i2").reshape(rows, cols, 2).astype(np.int16)
    except Exception:  # truncated, hand-edited, wrong size: the spot then does nothing
        offsets = np.zeros((rows, cols, 2), np.int16)
    offsets.setflags(write=False)
    return offsets


def _encode_offsets(offsets: np.ndarray) -> str:
    return base64.b64encode(zlib.compress(offsets.astype("<i2").tobytes(), 9)).decode("ascii")


@dataclass(frozen=True)
class Spot:
    tool: str = HEAL
    points: tuple[tuple[float, float], ...] = ()  # the stroke's centre line: fractions of width / height
    radius: float = DEFAULT_SIZE * RADIUS_PER_SIZE  # brush radius, fraction of the longer side
    feather: float = DEFAULT_FEATHER              # share of the radius over which the edge fades (Heal, Clone)
    source: tuple[float, float] | None = None     # Heal, Clone: offset to the source, fractions of width / height
    fill: Fill | None = None                      # Remove

    @property
    def size(self) -> int:
        """The radius as a Size slider value."""
        return int(min(SIZE_MAX, max(SIZE_MIN, round(self.radius / RADIUS_PER_SIZE))))

    @classmethod
    def from_dict(cls, data: object) -> "Spot | None":
        """Tolerant loader; None when there is nothing usable."""
        if not isinstance(data, dict) or data.get("tool") not in TOOLS:
            return None

        def number(value: object, lo: float, hi: float, default: float) -> float:
            try:
                value = float(value)
            except (TypeError, ValueError):
                return default
            return min(hi, max(lo, value)) if math.isfinite(value) else default

        def pair(value: object, lo: float, hi: float) -> tuple[float, float] | None:
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                return None
            try:
                x, y = float(value[0]), float(value[1])
            except (TypeError, ValueError):
                return None
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            return round(min(hi, max(lo, x)), 5), round(min(hi, max(lo, y)), 5)

        raw = data.get("points")
        points = tuple(p for p in (pair(v, 0.0, 1.0) for v in (raw if isinstance(raw, (list, tuple)) else ())) if p)
        if not points:
            return None
        tool = data["tool"]
        return cls(
            tool=tool,
            points=points[:MAX_POINTS],
            radius=round(number(data.get("radius"), RADIUS_MIN, RADIUS_MAX, DEFAULT_SIZE * RADIUS_PER_SIZE), 6),
            feather=round(number(data.get("feather"), 0.0, 1.0, DEFAULT_FEATHER), 2),
            source=pair(data.get("source"), -1.0, 1.0) if tool != REMOVE else None,
            fill=Fill.from_dict(data.get("fill")) if tool == REMOVE else None,
        )


def spots_from(data: object) -> tuple[Spot, ...]:
    """The spots of a saved ``"spots"`` list; unusable entries are dropped."""
    if not isinstance(data, (list, tuple)):
        return ()
    spots = (Spot.from_dict(item) for item in data)
    return tuple(s for s in spots if s is not None)[:MAX_SPOTS]


def radius_for(size: float) -> float:
    return round(min(SIZE_MAX, max(SIZE_MIN, size)) * RADIUS_PER_SIZE, 6)


# ---------------------------------------------------------------------------
# Strokes
# ---------------------------------------------------------------------------
def simplify(points: list[tuple[float, float]], step: float) -> list[tuple[float, float]]:
    """Thin a freshly painted stroke (in pixels): no two kept points nearer than ``step``, and at
    most ``MAX_POINTS`` in all. The first and the last point are kept."""
    if not points:
        return []
    kept = [points[0]]
    for point in points[1:-1]:
        if math.dist(point, kept[-1]) >= step:
            kept.append(point)
    if len(points) > 1 and math.dist(points[-1], kept[-1]) > 1e-6:
        kept.append(points[-1])
    if len(kept) > MAX_POINTS:
        picks = np.linspace(0, len(kept) - 1, MAX_POINTS).round().astype(int)
        kept = [kept[i] for i in picks]
    return kept


def pixels_of(spot: Spot, size: tuple[int, int], source: bool = False) -> tuple[np.ndarray, float]:
    """The stroke's points in pixels of a ``size`` (width, height) photo, and the brush radius there.
    ``source`` gives the place the copy comes from instead (Heal, Clone)."""
    w, h = size
    points = np.asarray(spot.points, dtype=np.float64).reshape(-1, 2) * (w, h)
    if source and spot.source is not None:
        points = points + (spot.source[0] * w, spot.source[1] * h)
    return points, spot.radius * max(w, h)


def contains(spot: Spot, x: float, y: float, size: tuple[int, int], source: bool = False) -> bool:
    """Whether the pixel point (x, y) lies under the stroke (or under its source)."""
    points, radius = pixels_of(spot, size, source)
    return bool(_distance(points, radius, x - 0.5, y - 0.5, 1, 1)[0, 0] <= radius)


def moved(spot: Spot, dx: float, dy: float) -> Spot:
    """The spot shifted by (dx, dy) fractions of the photo, kept inside it. A source keeps its offset."""
    xs = [p[0] for p in spot.points]
    ys = [p[1] for p in spot.points]
    dx = min(1.0 - max(xs), max(-min(xs), dx))
    dy = min(1.0 - max(ys), max(-min(ys), dy))
    points = tuple((round(x + dx, 5), round(y + dy, 5)) for x, y in spot.points)
    fill = spot.fill
    if fill is not None:
        fill = replace(fill, x0=round(fill.x0 + dx, 6), y0=round(fill.y0 + dy, 6))
    return replace(spot, points=points, fill=fill)


def _distance(points: np.ndarray, radius: float, x0: float, y0: float, w: int, h: int) -> np.ndarray:
    """Distance from each pixel centre of the w x h window at (x0, y0) to the stroke's centre line.
    Only computed within reach of the brush; ``inf`` elsewhere."""
    out = np.full((h, w), np.inf, dtype=np.float32)
    xs = x0 + np.arange(w, dtype=np.float32) + 0.5
    ys = y0 + np.arange(h, dtype=np.float32) + 0.5
    reach = radius + 1.5
    segments = list(zip(points[:-1], points[1:])) if len(points) > 1 else [(points[0], points[0])]
    for (ax, ay), (bx, by) in segments:
        i0 = max(0, int(math.floor(min(ax, bx) - reach - x0)))
        i1 = min(w, int(math.ceil(max(ax, bx) + reach - x0)) + 1)
        j0 = max(0, int(math.floor(min(ay, by) - reach - y0)))
        j1 = min(h, int(math.ceil(max(ay, by) + reach - y0)) + 1)
        if i0 >= i1 or j0 >= j1:
            continue
        px = xs[None, i0:i1] - ax
        py = ys[j0:j1, None] - ay
        vx, vy = bx - ax, by - ay
        length2 = vx * vx + vy * vy
        if length2 > 1e-12:
            t = np.clip((px * vx + py * vy) / length2, 0.0, 1.0)
            dist = np.hypot(px - t * vx, py - t * vy)
        else:
            dist = np.hypot(px, py)
        np.minimum(out[j0:j1, i0:i1], dist, out=out[j0:j1, i0:i1])
    return out


def _bounds(points: np.ndarray, radius: float, pad: float, w: int, h: int) -> tuple[int, int, int, int] | None:
    x0 = max(0, int(math.floor(points[:, 0].min() - radius - pad)))
    y0 = max(0, int(math.floor(points[:, 1].min() - radius - pad)))
    x1 = min(w, int(math.ceil(points[:, 0].max() + radius + pad)))
    y1 = min(h, int(math.ceil(points[:, 1].max() + radius + pad)))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


# ---------------------------------------------------------------------------
# The heal correction
# ---------------------------------------------------------------------------
def _window_sum(a: np.ndarray, r: int) -> np.ndarray:
    """Sum over a (2r+1) square window of a 2-D array (zero beyond the borders)."""
    h, w = a.shape
    c = np.zeros((h + 1, w + 1), dtype=np.float64)
    c[1:, 1:] = a.cumsum(0).cumsum(1)
    y0 = np.clip(np.arange(h) - r, 0, h)
    y1 = np.clip(np.arange(h) + r + 1, 0, h)
    x0 = np.clip(np.arange(w) - r, 0, w)
    x1 = np.clip(np.arange(w) + r + 1, 0, w)
    return (c[y1][:, x1] - c[y0][:, x1] - c[y1][:, x0] + c[y0][:, x0]).astype(np.float32)


def _block_sum(a: np.ndarray, f: int) -> np.ndarray:
    """Sum over f x f blocks (the last block of a row or column may be smaller)."""
    h, w = a.shape[:2]
    ph, pw = -h % f, -w % f
    if ph or pw:
        a = np.pad(a, ((0, ph), (0, pw)) + ((0, 0),) * (a.ndim - 2))
    shape = (a.shape[0] // f, f, a.shape[1] // f, f) + a.shape[2:]
    return a.reshape(shape).sum(axis=(1, 3))


def _harmonic(values: np.ndarray, known: np.ndarray) -> np.ndarray:
    """Fill the unknown cells of ``values`` (h x w x c) smoothly from the known ones (Laplace's
    equation), coarse to fine."""
    if known.all():
        return values
    out = values.copy()
    unknown = ~known
    h, w = known.shape
    if min(h, w) > 6 and max(h, w) > 12:
        weight = known.astype(np.float32)
        coarse_weight = _block_sum(weight, 2)
        coarse = _block_sum(values * weight[..., None], 2) / np.maximum(coarse_weight, 1e-6)[..., None]
        guess = _harmonic(coarse, coarse_weight > 0)
        guess = np.repeat(np.repeat(guess, 2, axis=0), 2, axis=1)[:h, :w]
        out[unknown] = guess[unknown]
        rounds = 30
    else:
        out[unknown] = values[known].mean(axis=0)
        rounds = 200
    for _ in range(rounds):
        p = np.pad(out, ((1, 1), (1, 1), (0, 0)), mode="edge")
        mean = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]) * 0.25
        out[unknown] = mean[unknown]
    return out


def _membrane(diff: np.ndarray, inside: np.ndarray, known: np.ndarray, smooth: int) -> np.ndarray:
    """``diff`` (target minus source, h x w x 3) as seen around the stroke (where ``known``),
    carried smoothly across it. Only the result under ``inside`` is meaningful."""
    h, w = inside.shape
    if not known.any() or not inside.any():
        return np.zeros_like(diff)
    weight = known.astype(np.float32)
    # average the surroundings a little, so single pixels of texture do not streak into the patch
    total = np.maximum(_window_sum(weight, smooth), 1e-6)
    values = np.stack([_window_sum(diff[..., c] * weight, smooth) / total for c in range(3)], axis=-1)
    f = max(1, math.ceil(max(h, w) / _MEMBRANE_PX))
    coarse_weight = _block_sum(weight, f)
    coarse = _block_sum(values * weight[..., None], f) / np.maximum(coarse_weight, 1e-6)[..., None]
    solved = _harmonic(coarse.astype(np.float32), coarse_weight > 0)
    if f == 1:
        return solved
    ch, cw = solved.shape[:2]
    channels = [np.asarray(Image.fromarray(np.ascontiguousarray(solved[..., c]))
                           .resize((cw * f, ch * f), Image.Resampling.BILINEAR), dtype=np.float32)[:h, :w]
                for c in range(3)]
    return np.stack(channels, axis=-1)


# ---------------------------------------------------------------------------
# Applying spots
# ---------------------------------------------------------------------------
def _alpha(distance: np.ndarray, radius: float, feather: float) -> np.ndarray:
    band = max(radius * feather, 1.0)
    t = np.clip((radius - distance) / band, 0.0, 1.0)
    return (t * t * (3.0 - 2.0 * t)).astype(np.float32)


def _shifted(img: np.ndarray, box: tuple[int, int, int, int], dx: int, dy: int) -> np.ndarray:
    """The pixels of ``box`` moved by (dx, dy); beyond the photo its edge pixels repeat."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    if 0 <= x0 + dx and x1 + dx <= w and 0 <= y0 + dy and y1 + dy <= h:
        return img[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
    ys = np.clip(np.arange(y0, y1) + dy, 0, h - 1)
    xs = np.clip(np.arange(x0, x1) + dx, 0, w - 1)
    return img[ys[:, None], xs[None, :]]


def _filled(img: np.ndarray, box: tuple[int, int, int, int], fill: Fill) -> np.ndarray:
    """Encoded source pixels for ``box`` from a Remove spot's grid. Between the centres of four
    cells their sources are mixed, so neighbouring cells that copy from different places join softly;
    where they agree the copy is exact."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    offsets = fill.offsets()
    cell = fill.cell * max(w, h)
    u = (np.arange(x0, x1) + 0.5 - fill.x0 * w) / cell - 0.5
    v = (np.arange(y0, y1) + 0.5 - fill.y0 * h) / cell - 0.5
    iu, iv = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
    fu, fv = (u - iu).astype(np.float32), (v - iv).astype(np.float32)
    xs, ys = np.arange(x0, x1), np.arange(y0, y1)
    out = np.zeros((y1 - y0, x1 - x0, 3), dtype=np.float32)
    for a, wu in ((0, 1.0 - fu), (1, fu)):
        ci = np.clip(iu + a, 0, fill.cols - 1)
        for b, wv in ((0, 1.0 - fv), (1, fv)):
            cj = np.clip(iv + b, 0, fill.rows - 1)
            off = offsets[cj[:, None], ci[None, :]]
            sy = np.clip(ys[:, None] + np.rint(off[..., 0] * cell).astype(np.int64), 0, h - 1)
            sx = np.clip(xs[None, :] + np.rint(off[..., 1] * cell).astype(np.int64), 0, w - 1)
            out += (wv[:, None] * wu[None, :])[..., None] * _ENCODE[img[sy, sx]]
    return out


def _apply_spot(img: np.ndarray, spot: Spot) -> tuple[int, int, np.ndarray] | None:
    """Apply one spot to ``img`` (linear uint16) in place. Returns what it overwrote, for undoing."""
    h, w = img.shape[:2]
    if spot.tool == REMOVE:
        if spot.fill is None:
            return None
    elif spot.source is None:
        return None
    points, radius = pixels_of(spot, (w, h))
    smooth = int(min(8, max(1, round(radius * 0.15))))
    box = _bounds(points, radius, 2 * smooth + 3, w, h)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    distance = _distance(points, radius, x0, y0, x1 - x0, y1 - y0)
    alpha = _alpha(distance, radius, REMOVE_FEATHER if spot.tool == REMOVE else spot.feather)
    if not alpha.any():
        return None
    target = img[y0:y1, x0:x1]
    before = target.copy()
    encoded = _ENCODE[target]
    inside = distance < radius
    if spot.tool == REMOVE:
        source = _filled(img, box, spot.fill)
        # the grid only knows a source for the cells at the stroke; further out it copies nothing
        known = ~inside & (distance < radius + (_PATCH - 0.5) * spot.fill.cell * max(w, h))
    else:
        dx, dy = round(spot.source[0] * w), round(spot.source[1] * h)
        source = _ENCODE[_shifted(img, box, dx, dy)]
        known = ~inside
    if spot.tool != CLONE:
        source = source + _membrane(encoded - source, inside, known, smooth)
    mixed = encoded + alpha[..., None] * (source - encoded)
    np.clip(mixed, 0.0, 1.0, out=mixed)
    linear = np.power(mixed, _GAMMA) * 65535.0 + 0.5
    target[...] = np.where(alpha[..., None] > 0, linear.astype(np.uint16), before)
    return x0, y0, before


def apply(linear: np.ndarray, spots: tuple[Spot, ...]) -> np.ndarray:
    """``linear`` (uint16, h x w x 3) with the spots applied in order. The input is not changed;
    without spots it is returned as it is."""
    if not spots:
        return linear
    out = linear.copy()
    for spot in spots:
        _apply_spot(out, spot)
    return out


class Retouched:
    """One decoded photo with a changing list of spots, for the live view.

    Keeps a working copy and what each spot overwrote, so that after a change only the spots from
    the first changed one on are undone and applied again. Not thread-safe: one caller at a time.
    """

    def __init__(self, base: np.ndarray):
        self.base = base
        self._work: np.ndarray | None = None
        self._done: list[tuple[Spot, tuple[int, int, np.ndarray] | None]] = []

    def image(self, spots: tuple[Spot, ...]) -> np.ndarray:
        keep = 0
        while keep < len(spots) and keep < len(self._done) and self._done[keep][0] == spots[keep]:
            keep += 1
        for _spot, patch in reversed(self._done[keep:]):
            if patch is not None:
                x, y, before = patch
                self._work[y:y + before.shape[0], x:x + before.shape[1]] = before
        del self._done[keep:]
        if not spots:
            self._work = None
            return self.base
        if self._work is None:
            self._work = self.base.copy()
        for spot in spots[keep:]:
            self._done.append((spot, _apply_spot(self._work, spot)))
        return self._work


# ---------------------------------------------------------------------------
# Choosing a source (Heal, Clone)
# ---------------------------------------------------------------------------
def _resample_encoded(linear: np.ndarray, box: tuple[float, float, float, float], size: tuple[int, int]) -> np.ndarray:
    """``box`` of the photo averaged down to ``size`` (width, height), gamma-encoded float32."""
    x0, y0, x1, y1 = box
    left, top = int(math.floor(x0)), int(math.floor(y0))
    cut = linear[top:int(math.ceil(y1)), left:int(math.ceil(x1))]
    if (x1 - x0, y1 - y0) == tuple(size) and (left, top) == (x0, y0):
        return _ENCODE[cut]
    inner = (x0 - left, y0 - top, x1 - left, y1 - top)
    channels = [np.asarray(Image.fromarray(cut[..., c].astype(np.float32))
                           .resize(size, Image.Resampling.BOX, box=inner), dtype=np.float32) for c in range(3)]
    small = np.clip(np.stack(channels, axis=-1), 0.0, 65535.0) / 65535.0
    return np.power(small, 1.0 / _GAMMA).astype(np.float32)


def auto_source(linear: np.ndarray, spot: Spot) -> tuple[float, float]:
    """An offset (fractions of width / height) to a nearby place that suits the stroke as a source:
    its surroundings look like the stroke's surroundings and it lies wholly inside the photo."""
    h, w = linear.shape[:2]
    points, radius = pixels_of(spot, (w, h))
    bx0, by0 = points.min(axis=0) - radius
    bx1, by1 = points.max(axis=0) + radius
    bw, bh = bx1 - bx0, by1 - by0
    ring_px = max(3.0, 0.6 * radius)
    margin = 2.5 * max(bw, bh) + ring_px + 2
    wx0, wy0 = max(0, int(bx0 - margin)), max(0, int(by0 - margin))
    wx1, wy1 = min(w, int(math.ceil(bx1 + margin))), min(h, int(math.ceil(by1 + margin)))
    f = max(1.0, radius / 10.0)  # work with a brush of about ten pixels
    ww, wh = max(1, round((wx1 - wx0) / f)), max(1, round((wy1 - wy0) / f))
    fx, fy = (wx1 - wx0) / ww, (wy1 - wy0) / wh
    work = _resample_encoded(linear, (wx0, wy0, wx1, wy1), (ww, wh))
    small_points = (points - (wx0, wy0)) / (fx, fy)
    small_radius = radius / f
    distance = _distance(small_points, small_radius, 0.0, 0.0, ww, wh)
    ring = (distance > small_radius) & (distance <= small_radius + ring_px / f)
    inner = distance <= small_radius
    best, best_score = None, math.inf
    if ring.any() and inner.any():
        ry, rx = np.nonzero(ring)
        iy, ix = np.nonzero(inner)
        around = work[ry, rx]
        colour, texture = around.mean(axis=0), around.std(axis=0)
        ay0, ay1 = min(ry.min(), iy.min()), max(ry.max(), iy.max())
        ax0, ax1 = min(rx.min(), ix.min()), max(rx.max(), ix.max())
        for step in range(16):
            angle = 2 * math.pi * step / 16
            c, s = math.cos(angle), math.sin(angle)
            clear = min(bw / max(abs(c), 1e-6), bh / max(abs(s), 1e-6))  # just past the stroke's own box
            for k in (1.15, 1.7, 2.4):
                dx, dy = round(clear * k * c / fx), round(clear * k * s / fy)
                if ax0 + dx < 0 or ax1 + dx >= ww or ay0 + dy < 0 or ay1 + dy >= wh:
                    continue
                there = work[ry + dy, rx + dx]
                inside = work[iy + dy, ix + dx]
                # The same kind of surface: the same colour and the same amount of texture, around
                # the source and in it. Matching pixel for pixel matters less (it rewards flat
                # places), but it lets a line or an edge continue through the stroke.
                score = float(((there.mean(axis=0) - colour) ** 2).sum() + ((inside.mean(axis=0) - colour) ** 2).sum()
                              + ((there.std(axis=0) - texture) ** 2).sum() + ((inside.std(axis=0) - texture) ** 2).sum()
                              + 0.25 * (there - around).var(axis=0).sum() + 1e-5 * k)
                if score < best_score:
                    best, best_score = (dx * fx, dy * fy), score
    if best is None:  # no room for a whole source: go where there is most room
        room = {(bw, 0.0): w - bx1, (-bw, 0.0): bx0, (0.0, bh): h - by1, (0.0, -bh): by0}
        best = max(room, key=room.get)
    return round(best[0] / w, 5), round(best[1] / h, 5)


# ---------------------------------------------------------------------------
# Remove: the patch-based fill
# ---------------------------------------------------------------------------
def _dilate(mask: np.ndarray, r: int) -> np.ndarray:
    return _window_sum(mask.astype(np.float32), r) > 0.5


class _Level:
    """One resolution of the fill: the picture, the hole, and where every patch is copied from."""

    def __init__(self, img: np.ndarray, hole: np.ndarray, rng: np.random.Generator):
        self.img, self.hole, self.rng = img, hole, rng
        self.rows, self.cols = hole.shape
        p = _PATCH
        inner = np.zeros_like(hole)
        inner[p:self.rows - p, p:self.cols - p] = True
        near = _dilate(hole, p)
        self.valid = inner & ~near                   # patch centres that may serve as a source
        self.ty, self.tx = np.nonzero(inner & near)  # patch centres that overlap the hole
        self.vy, self.vx = np.nonzero(self.valid)
        self.usable = self.ty.size > 0 and self.vy.size > 0
        oy, ox = np.mgrid[-p:p + 1, -p:p + 1]
        self.oy, self.ox = oy.ravel(), ox.ravel()
        # cells deep inside the hole are guesses: they count less when patches are compared
        depth = np.zeros(hole.shape, dtype=np.float32)
        rest = hole.copy()
        while rest.any():
            depth += rest
            rest = _window_sum(rest.astype(np.float32), 1) > 8.5  # erode
        self.weight = np.maximum(_DEPTH_FALLOFF ** depth, 0.05).astype(np.float32)
        self.sy = np.repeat(np.arange(self.rows)[:, None], self.cols, axis=1)
        self.sx = np.repeat(np.arange(self.cols)[None, :], self.rows, axis=0)
        # how much two neighbouring cells of the surroundings differ: the scale of a visible seam
        known = ~hole
        across = ((img[:, 1:] - img[:, :-1]) ** 2).sum(axis=2)[known[:, 1:] & known[:, :-1]]
        down = ((img[1:] - img[:-1]) ** 2).sum(axis=2)[known[1:] & known[:-1]]
        self.roughness = float((across.mean() if across.size else 0.0) + (down.mean() if down.size else 0.0)) / 2
        hy, hx = np.nonzero(hole)
        self.extent = float(max(hy.max() - hy.min(), hx.max() - hx.min()) + 1) if hy.size else 1.0

    def random_sources(self) -> None:
        pick = self.rng.integers(0, self.vy.size, self.ty.size)
        self.sy[self.ty, self.tx], self.sx[self.ty, self.tx] = self.vy[pick], self.vx[pick]

    def peel(self) -> bool:
        """A first answer, grown inwards from the edge of the hole: again and again, take the cell at
        the edge whose surroundings are best known, find the patch elsewhere that matches what is
        known around it, and copy the missing cells from there. Whatever touches the stroke at a
        place is thereby continued into it at that place. False when there is nothing to copy from."""
        r, reach = _PEEL_PATCH, _PATCH + _PEEL_PATCH
        room = np.zeros_like(self.hole)
        room[reach:self.rows - reach, reach:self.cols - reach] = True
        cy, cx = np.nonzero(room & ~_dilate(self.hole, reach))  # every cell of such a patch is a valid source
        if cy.size == 0:
            return False
        oy, ox = (a.ravel() for a in np.mgrid[-r:r + 1, -r:r + 1])
        candidates = self.img[cy[:, None] + oy, cx[:, None] + ox]
        far = _LOCALITY * self.roughness / self.extent ** 2
        unknown = self.hole.copy()
        self.random_sources()
        while unknown.any():
            known = (~unknown).astype(np.float32)
            fy, fx = np.nonzero(unknown & (_window_sum(known, 1) > 0.5))
            py, px = np.clip(fy, r, self.rows - r - 1), np.clip(fx, r, self.cols - r - 1)
            first = int(np.argmax(_window_sum(known, r)[py, px]))
            py, px = int(py[first]), int(px[first])
            ky, kx = py + oy, px + ox
            seen = ~unknown[ky, kx]
            diff = candidates[:, seen] - self.img[ky[seen], kx[seen]]
            cost = (diff * diff).sum(axis=(1, 2)) / max(1, int(seen.sum()))
            cost += far * ((cy - py) ** 2 + (cx - px) ** 2)
            cost *= 1.0 + 0.05 * self.rng.random(cost.size)  # near-ties fall differently per seed
            best = int(np.argmin(cost))
            gy, gx = ky[~seen], kx[~seen]
            self.img[gy, gx] = self.img[gy + cy[best] - py, gx + cx[best] - px]
            self.sy[gy, gx], self.sx[gy, gx] = gy + cy[best] - py, gx + cx[best] - px
            unknown[gy, gx] = False
        return True

    def inherit(self, coarse: "_Level") -> None:
        """Start from the coarser level's answer, doubled."""
        cy = np.minimum(self.ty // 2, coarse.rows - 1)
        cx = np.minimum(self.tx // 2, coarse.cols - 1)
        sy = np.clip(2 * coarse.sy[cy, cx] + self.ty % 2, 0, self.rows - 1)
        sx = np.clip(2 * coarse.sx[cy, cx] + self.tx % 2, 0, self.cols - 1)
        bad = ~self.valid[sy, sx]
        if bad.any():
            pick = self.rng.integers(0, self.vy.size, int(bad.sum()))
            sy[bad], sx[bad] = self.vy[pick], self.vx[pick]
        self.sy[self.ty, self.tx], self.sx[self.ty, self.tx] = sy, sx
        hy, hx = np.nonzero(self.hole)
        self.img[hy, hx] = coarse.img[np.minimum(hy // 2, coarse.rows - 1), np.minimum(hx // 2, coarse.cols - 1)]

    def _cost(self, patches: np.ndarray, weights: np.ndarray, sy: np.ndarray, sx: np.ndarray) -> np.ndarray:
        ok = (sy >= 0) & (sy < self.rows) & (sx >= 0) & (sx < self.cols)
        ok[ok] = self.valid[sy[ok], sx[ok]]
        cost = np.full(sy.shape, np.inf, dtype=np.float32)
        if ok.any():
            source = self.img[sy[ok][:, None] + self.oy, sx[ok][:, None] + self.ox]
            diff = source - patches[ok]
            cost[ok] = ((diff * diff).sum(axis=2) * weights[ok]).sum(axis=1)
        return cost

    def search(self, passes: int = 2, coherent: bool = True) -> None:
        """PatchMatch: try each neighbour's source (shifted) and random places around the present one."""
        ty, tx = self.ty, self.tx
        patches = self.img[ty[:, None] + self.oy, tx[:, None] + self.ox]
        weights = self.weight[ty[:, None] + self.oy, tx[:, None] + self.ox]
        weights = weights / weights.sum(axis=1, keepdims=True)
        sy, sx = self.sy[ty, tx], self.sx[ty, tx]
        cost = self._cost(patches, weights, sy, sx)
        # Neighbouring cells that copy from the same place give one clean piece of texture; cells that
        # each copy from somewhere else give noise. So a cell pays for every neighbour it disagrees with.
        penalty = _COHERENCE * self.roughness if coherent else 0.0
        # Material from nearby is the likelier match: two surfaces of much the same colour (grey
        # pebbles, grey water) are told apart by where they are.
        far = _LOCALITY * self.roughness / self.extent ** 2
        around = [(np.clip(ty + dy, 0, self.rows - 1), np.clip(tx + dx, 0, self.cols - 1))
                  for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0))]
        parity = (ty + tx) % 2

        def disagreements(cy: np.ndarray, cx: np.ndarray) -> np.ndarray:
            oy, ox = cy - ty, cx - tx
            count = np.zeros(ty.size, dtype=np.float32)
            for ny, nx in around:
                count += ((self.sy[ny, nx] - ny) != oy) | ((self.sx[ny, nx] - nx) != ox)
            return count

        def consider(cy: np.ndarray, cx: np.ndarray) -> None:
            nonlocal sy, sx, cost
            new = self._cost(patches, weights, cy, cx)
            for phase in (0, 1):  # like a chessboard, so two neighbours never swap sources for ever
                there = new + penalty * disagreements(cy, cx) + far * ((cy - ty) ** 2 + (cx - tx) ** 2)
                here = cost + penalty * disagreements(sy, sx) + far * ((sy - ty) ** 2 + (sx - tx) ** 2)
                better = (parity == phase) & (there < here)
                sy, sx, cost = np.where(better, cy, sy), np.where(better, cx, sx), np.where(better, new, cost)
                self.sy[ty, tx], self.sx[ty, tx] = sy, sx

        for _ in range(passes):
            for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                ny, nx = np.clip(ty - dy, 0, self.rows - 1), np.clip(tx - dx, 0, self.cols - 1)
                consider(self.sy[ny, nx] + dy, self.sx[ny, nx] + dx)
            reach = max(self.rows, self.cols)
            while reach >= 1:
                consider(np.clip(sy + self.rng.integers(-reach, reach + 1, sy.size), 0, self.rows - 1),
                         np.clip(sx + self.rng.integers(-reach, reach + 1, sx.size), 0, self.cols - 1))
                reach //= 2

    def vote(self) -> None:
        """Every hole cell becomes the average of what the patches covering it say it should be."""
        ty, tx = self.ty, self.tx
        sy, sx = self.sy[ty, tx], self.sx[ty, tx]
        dest = ((ty[:, None] + self.oy) * self.cols + (tx[:, None] + self.ox)).ravel()
        channels = self.img.shape[2]
        colours = self.img[sy[:, None] + self.oy, sx[:, None] + self.ox].reshape(-1, channels)
        count = np.bincount(dest, minlength=self.rows * self.cols)
        total = np.stack([np.bincount(dest, weights=colours[:, c], minlength=self.rows * self.cols)
                          for c in range(channels)], -1)
        fill = self.hole.ravel() & (count > 0)
        flat = self.img.reshape(-1, channels)
        flat[fill] = (total[fill] / count[fill][:, None]).astype(np.float32)


def _complete(img: np.ndarray, hole: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray] | None:
    """Source cell (sy, sx) for every cell of ``img`` (h x w x channels float32, changed in place)
    whose patch overlaps ``hole``. None when there is nothing to copy from."""
    pyramid = [(img, hole)]
    while True:
        top_img, top_hole = pyramid[-1]
        ys, xs = np.nonzero(top_hole)
        if ys.size == 0:
            return None
        extent = max(ys.max() - ys.min(), xs.max() - xs.min()) + 1
        if extent <= _PEEL_EXTENT or min(top_hole.shape) < 6 * (2 * _PATCH + 1):
            break
        known = (~top_hole).astype(np.float32)
        weight = _block_sum(known, 2)
        small = _block_sum(top_img * known[..., None], 2) / np.maximum(weight, 1e-6)[..., None]
        pyramid.append((small.astype(np.float32), _block_sum(top_hole.astype(np.float32), 2) > 0))
    coarse: _Level | None = None
    rounds = [2, 2, 3, 3]
    for index in range(len(pyramid) - 1, -1, -1):
        level = _Level(*pyramid[index], rng)
        if not level.usable:
            if coarse is None:
                continue  # too coarse to leave anything to copy from: start one level finer
            return None
        if coarse is None:
            if not level.peel():
                return None
        else:
            level.inherit(coarse)
            level.vote()
        for _ in range(rounds[min(index, len(rounds) - 1)]):
            level.search()
            level.vote()
        coarse = level
    if coarse is None:
        return None
    coarse.search(1)
    return coarse.sy, coarse.sx


def _fill_picture(linear: np.ndarray, box: tuple[float, float, float, float], size: tuple[int, int],
                  hole: np.ndarray) -> np.ndarray:
    """What the fill compares: per grid cell the colour (3 channels) and how rough the photo is
    there, across and down (2 channels). Colour alone would take a smooth surface for a rough one
    of the same average colour, because a smooth patch is never far off."""
    x0, y0, x1, y1 = box
    left, top = int(math.floor(x0)), int(math.floor(y0))
    cut = linear[top:int(math.ceil(y1)), left:int(math.ceil(x1))]
    inner = (x0 - left, y0 - top, x1 - left, y1 - top)

    def to_grid(channel: np.ndarray) -> np.ndarray:
        image = Image.fromarray(np.ascontiguousarray(channel, dtype=np.float32))
        return np.asarray(image.resize(size, Image.Resampling.BOX, box=inner), dtype=np.float32)

    colour = np.stack([to_grid(cut[..., c]) for c in range(3)], axis=-1)
    colour = np.power(np.clip(colour, 0.0, 65535.0) / 65535.0, 1.0 / _GAMMA)
    light = _ENCODE[cut].mean(axis=2)
    across, down = np.zeros_like(light), np.zeros_like(light)
    across[:, 1:] = np.abs(light[:, 1:] - light[:, :-1])
    down[1:] = np.abs(light[1:] - light[:-1])
    known = (~hole).astype(np.float32)
    total = np.maximum(_window_sum(known, 2), 1e-6)
    rough = [_window_sum(to_grid(g) * known, 2) / total for g in (across, down)]
    return np.ascontiguousarray(np.concatenate([colour, _TEXTURE_WEIGHT * np.stack(rough, axis=-1)], axis=-1),
                                dtype=np.float32)


def make_fill(linear: np.ndarray, spot: Spot, seed: int = 0) -> Fill | None:
    """Work out a Remove spot's fill from the photo's pixels. None when the stroke leaves nothing
    around it to copy from. Another ``seed`` gives another, equally valid, answer."""
    h, w = linear.shape[:2]
    points, radius = pixels_of(spot, (w, h))
    hx0, hy0 = points.min(axis=0) - radius
    hx1, hy1 = points.max(axis=0) + radius
    extent = max(hx1 - hx0, hy1 - hy0)
    cell = max(1.0, extent / _FILL_CELLS)
    margin = max(_FILL_CONTEXT * extent, 14 * cell)
    rx0, ry0 = max(0, int(hx0 - margin)), max(0, int(hy0 - margin))
    cols, rows = int((min(w, hx1 + margin) - rx0) // cell), int((min(h, hy1 + margin) - ry0) // cell)
    if cols < 4 * _PATCH + 3 or rows < 4 * _PATCH + 3:
        return None
    rx1, ry1 = rx0 + cols * cell, ry0 + rows * cell
    grid_points = (points - (rx0, ry0)) / cell
    hole = _distance(grid_points, radius / cell, 0.0, 0.0, cols, rows) <= radius / cell + 0.75
    if not hole.any():
        return None
    work = _fill_picture(linear, (rx0, ry0, rx1, ry1), (cols, rows), hole)
    result = _complete(work, hole, np.random.default_rng(seed))
    if result is None:
        return None
    sy, sx = result
    keep = _dilate(hole, _PATCH)  # every cell whose patch touches the stroke has a source
    offsets = np.zeros((rows, cols, 2), dtype=np.int16)
    yy, xx = np.nonzero(keep)
    offsets[yy, xx, 0] = sy[yy, xx] - yy
    offsets[yy, xx, 1] = sx[yy, xx] - xx
    y0, y1, x0, x1 = yy.min(), yy.max() + 1, xx.min(), xx.max() + 1
    return Fill(x0=round((rx0 + x0 * cell) / w, 6), y0=round((ry0 + y0 * cell) / h, 6),
                cell=round(cell / max(w, h), 7), cols=int(x1 - x0), rows=int(y1 - y0),
                data=_encode_offsets(offsets[y0:y1, x0:x1]), seed=seed)


# ---------------------------------------------------------------------------
# Visualize spots
# ---------------------------------------------------------------------------
THRESHOLD_MIN, THRESHOLD_MAX, THRESHOLD_DEFAULT = 1, 100, 40


def visualize(rgb: np.ndarray, threshold: int = THRESHOLD_DEFAULT, radius: float = 4.0) -> np.ndarray:
    """A black-and-white view (h x w x 3, 8-bit) of a rendered picture in which small, sharp things
    such as sensor dust stand out: white where the picture differs from its own blur. A higher
    ``threshold`` shows more."""
    grey = Image.fromarray(np.ascontiguousarray(rgb)).convert("L")
    soft = np.asarray(grey.filter(ImageFilter.GaussianBlur(radius)), dtype=np.int16)
    edges = np.abs(np.asarray(grey, dtype=np.int16) - soft)
    t = (min(THRESHOLD_MAX, max(THRESHOLD_MIN, threshold)) - THRESHOLD_MIN) / (THRESHOLD_MAX - THRESHOLD_MIN)
    level = 2.0 * (32.0 / 2.0) ** (1.0 - t)  # 32 grey levels at the low end, 2 at the high end
    white = np.where(edges > level, 255, 0).astype(np.uint8)
    return np.repeat(white[..., None], 3, axis=2)
