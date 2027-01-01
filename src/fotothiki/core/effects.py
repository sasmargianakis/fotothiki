"""The Effects panel: Denoise, Dehaze, Texture, Sharpen, Glow, Vignette and Grain.

Pure numpy, no Qt. Effects work on the *finished* picture: the 8-bit sRGB output of the tone pipeline
(``develop.render``), after the crop. So a vignette follows the crop, and everything that has a size
(a blur radius, a grain) is measured on the cropped picture, never on the window: Fit, 100 % and an
export show the same photo, only at different sizes.

Each call gets a :class:`Frame` that says which part of the cropped picture the pixels are and how big
the whole picture is at full resolution. The view renders the whole picture small, or a region of it;
export renders it whole, in strips (:func:`apply_full`); thumbnails render it tiny.

Order of operations (each one only runs when its slider is not 0)
    1. Denoise    self-guided filter on brightness (edges stay), a plain blur on colour noise
    2. Dehaze     dark-channel haze estimate, lifted (+) or added (-)
    3. Texture    detail between fine noise and larger shapes, boosted (+) or smoothed (-)
    4. Sharpen    the finest detail boosted, in brightness only; smooth areas are left alone (Protect smooth
                  areas) and hard edges get steeper without a halo
    5. Glow       bright parts blurred and screened back on
    6. Vignette   corners darker (-) or lighter (+), shaped like the cropped picture
    7. Grain      monochrome film grain, fixed to the picture so it does not crawl when you zoom
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# the sliders that do something on their own; "sharpen_protect" only steers "sharpen"
FIELDS = ("texture", "dehaze", "vignette", "grain", "glow", "sharpen", "denoise")
SIGNED = ("texture", "dehaze", "vignette")      # -100..+100; the rest are 0..100

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)

# Sizes as a fraction of the cropped picture's long edge, unless they say "source px".
_SMALL_GRID_PX = 400          # Dehaze and Glow are worked out on a grid about this long
_DEHAZE_WINDOW = 0.012        # the area the haze is judged over
_DEHAZE_STRENGTH = 0.75       # share of the haze removed at +100
_DEHAZE_FLOOR = 0.35          # the transmission never drops below this (no black skies)
_DEHAZE_AIR = 0.98            # brightness of the haze itself
_ADD_HAZE = 0.55              # share of haze laid on at -100
_TEXTURE_RADIUS = 0.0018      # the detail Texture works on
_TEXTURE_GAIN = 1.6           # detail gain at +100
_TEXTURE_LIMIT = 0.12         # detail steps beyond this are compressed (no halos on hard edges)
_GLOW_RADIUS = 0.02
_GLOW_FROM = 0.55             # brightness where things start to glow
_GLOW_STRENGTH = 0.85
_VIGNETTE_FROM = 0.40         # distance (centre 0, corner 1) where the vignette starts
_VIGNETTE_STRENGTH = 0.85     # darkening of the corners at -100
_GRAIN_CELLS = 2000           # grain cells along the long edge
_GRAIN_SIGMA = 0.075          # grain strength (sRGB units, standard deviation) at 100
_DENOISE_RADIUS = 2.0         # source px
_DENOISE_EPS = 0.055          # brightness steps below this many sRGB units count as noise, at 100
_CHROMA_RADIUS = 4.0          # source px
_SHARPEN_SIGMA = 1.0          # source px (standard deviation of the blur)
_SHARPEN_GAIN = 2.5           # detail gain at 100
_SHARPEN_WINDOW = 2.0         # source px: the area local contrast is judged over
_SHARPEN_NOISE = 0.075        # local contrast (sRGB units) that counts as smooth at protection 100
_SHARPEN_OVERSHOOT = 0.08     # how far fine detail may go past the brightness around it
_SHARPEN_EDGE = 0.20          # brightness steps from about here count as hard edges: almost no overshoot
_SHARPEN_NOTHING = 0.1        # below this blur (output px) there is nothing left to sharpen


@dataclass(frozen=True)
class Frame:
    """Where ``rgb`` sits in the cropped picture.

    ``full_size`` is the cropped picture at full resolution (width, height) in source px; ``box`` the part
    of it the pixels show, as (left, top, right, bottom) fractions."""

    full_size: tuple[float, float]
    box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)

    def scale(self, shape: tuple[int, ...]) -> float:
        """Output px per source px."""
        width = (self.box[2] - self.box[0]) * self.full_size[0]
        return shape[1] / max(width, 1e-6)

    def picture_long(self, shape: tuple[int, ...]) -> float:
        """The long edge of the whole cropped picture, in output px."""
        return max(self.full_size) * self.scale(shape)


def active(settings) -> bool:
    return any(getattr(settings, f) for f in FIELDS)


def margin(settings, picture_long: float) -> int:
    """Rows of context the small-radius effects need on each side of a strip (for :func:`apply_full`)."""
    reach = 0
    if settings.denoise:
        reach = max(reach, 2 * round(_CHROMA_RADIUS) + 2)
    if settings.texture:
        reach = max(reach, 2 * round(max(1.0, _TEXTURE_RADIUS * picture_long)) + 2)
    if settings.sharpen:  # works on what the two above made, so their reach adds up; even, as Denoise needs
        own = max(len(_gaussian(_SHARPEN_SIGMA)) - 1, 2 * round(_SHARPEN_WINDOW))
        reach = own + own % 2 + (2 * round(_CHROMA_RADIUS) + 2 if settings.denoise else 0) + (
            2 * round(max(1.0, _TEXTURE_RADIUS * picture_long)) + 2 if settings.texture else 0)
    return reach


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _box_axis(img: np.ndarray, r: int, axis: int) -> np.ndarray:
    """Mean over 2r+1 values along ``axis``, normalised at the borders."""
    n = img.shape[axis]
    r = min(r, n - 1)
    if r < 1:
        return img
    a = np.moveaxis(img, axis, 0)
    count = (np.minimum(np.arange(n) + r + 1, n) - np.maximum(np.arange(n) - r, 0)).astype(np.float32)
    count = count.reshape((n,) + (1,) * (a.ndim - 1))
    if r <= 6:  # small windows: a few shifted adds beat a running sum
        total = a.astype(np.float32, copy=True)
        for k in range(1, r + 1):
            total[k:] += a[:-k]
            total[:-k] += a[k:]
        return np.moveaxis(total / count, 0, axis)
    c = np.empty((n + 1,) + a.shape[1:], dtype=np.float64)
    c[0] = 0.0
    np.cumsum(a, axis=0, dtype=np.float64, out=c[1:])
    hi = np.concatenate([c[r + 1:], np.repeat(c[n:n + 1], r, axis=0)])
    lo = np.concatenate([np.repeat(c[:1], r, axis=0), c[: n - r]])
    out = (hi - lo) / count
    return np.moveaxis(out.astype(np.float32), 0, axis)


def _box(img: np.ndarray, r: int) -> np.ndarray:
    return _box_axis(_box_axis(img, r, 0), r, 1)


def _blur(img: np.ndarray, radius: float) -> np.ndarray:
    """About a Gaussian of ``radius`` px: two box passes."""
    r = int(round(radius))
    if r < 1:
        return img
    return _box(_box(img, r), r)


def _gaussian(sigma: float) -> np.ndarray:
    """One side of a Gaussian kernel, centre first. The discrete form, exact for a sigma below 1 px as well:
    a view shrunk to a fraction is then blurred as a full-size picture shrunk afterwards would be."""
    n = 64
    kernel = np.fft.ifft(np.exp(sigma * sigma * (np.cos(2 * np.pi * np.arange(n) / n) - 1.0))).real
    side = kernel[: max(1, math.ceil(3.0 * sigma)) + 1]
    return side / (side[0] + 2.0 * side[1:].sum())


def _convolve(img: np.ndarray, side: np.ndarray) -> np.ndarray:
    """``img`` (2-D) blurred both ways with a symmetric kernel; past the borders the last value repeats."""
    r = len(side) - 1
    for axis in (0, 1):
        a = np.moveaxis(img, axis, 0)
        n = len(a)
        padded = np.concatenate([np.repeat(a[:1], r, axis=0), a, np.repeat(a[-1:], r, axis=0)])
        total = a * np.float32(side[0])
        for k in range(1, r + 1):
            total += np.float32(side[k]) * (padded[r - k:r - k + n] + padded[r + k:r + k + n])
        img = np.moveaxis(total, 0, axis)
    return img


def _extreme(img: np.ndarray, r: int, pick) -> np.ndarray:
    """The smallest or largest value (``pick``: np.minimum or np.maximum) within ``r`` px, in a square."""
    for axis in (0, 1):
        a = np.moveaxis(img, axis, 0)
        out = a.copy()
        for k in range(1, min(r, len(a) - 1) + 1):
            pick(out[k:], a[:-k], out=out[k:])
            pick(out[:-k], a[k:], out=out[:-k])
        img = np.moveaxis(out, 0, axis)
    return img


def _grid_factor(picture_long: float) -> int:
    return max(1, int(round(picture_long / _SMALL_GRID_PX)))


def _down(img: np.ndarray, f: int, how: str = "mean") -> np.ndarray:
    """Shrink by an integer factor, padding the far edges by repetition."""
    if f == 1:
        return img
    h, w = img.shape[:2]
    ph, pw = -h % f, -w % f
    if ph or pw:
        pad = [(0, ph), (0, pw)] + [(0, 0)] * (img.ndim - 2)
        img = np.pad(img, pad, mode="edge")
    shape = (img.shape[0] // f, f, img.shape[1] // f, f) + img.shape[2:]
    blocks = img.reshape(shape)
    return (blocks.min(axis=(1, 3)) if how == "min" else blocks.mean(axis=(1, 3))).astype(np.float32)


def _up(small: np.ndarray, f: int, h: int, w: int, row0: int = 0) -> np.ndarray:
    """Bilinear back to (h, w) px, cell centres aligned with :func:`_down`. ``row0``: the first row's place
    in the picture the small grid was made from (a strip of it)."""
    if f == 1:
        return small[row0:row0 + h, :w]

    def coords(n: int, m: int, first: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        s = np.clip((first + np.arange(n) + 0.5) / f - 0.5, 0, m - 1)
        i0 = np.floor(s).astype(np.intp)
        i1 = np.minimum(i0 + 1, m - 1)
        return i0, i1, (s - i0).astype(np.float32)

    y0, y1, ty = coords(h, small.shape[0], row0)
    x0, x1, tx = coords(w, small.shape[1])
    extra = (None,) * (small.ndim - 2)
    rows = small[y0] * (1 - ty)[(slice(None), None) + extra] + small[y1] * ty[(slice(None), None) + extra]
    return rows[:, x0] * (1 - tx)[(None, slice(None)) + extra] + rows[:, x1] * tx[(None, slice(None)) + extra]


def _smoothstep(lo: float, hi: float, v: np.ndarray) -> np.ndarray:
    t = np.clip((v - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb @ _LUMA


def _hash(ix: np.ndarray, iy: np.ndarray) -> np.ndarray:
    """A repeatable value in [-1, 1) per integer lattice point (a 32-bit integer hash)."""
    h = (ix.astype(np.int64) * 0x27D4EB2D + iy.astype(np.int64) * 0x165667B1) & 0xFFFFFFFF
    h ^= h >> 15
    h = (h * 0x2C1B3C6D) & 0xFFFFFFFF
    h ^= h >> 12
    h = (h * 0x297A2D39) & 0xFFFFFFFF
    h ^= h >> 15
    return (h.astype(np.float32) / 2147483648.0) - 1.0


def _lattice(ix: np.ndarray, iy: np.ndarray) -> np.ndarray:
    """Roughly Gaussian lattice values with a standard deviation of 1."""
    return (_hash(ix, iy) + _hash(ix + 7919, iy - 104729)) * 1.2247


# ---------------------------------------------------------------------------
# The effects (float32 sRGB in [0, 1], height x width x 3)
# ---------------------------------------------------------------------------
def _denoise(rgb: np.ndarray, amount: float, scale: float) -> np.ndarray:
    a = amount / 100.0
    # noise is a source-pixel thing: shrunk views have already averaged most of it away
    shrink = min(1.0, scale)
    r = max(1, int(round(_DENOISE_RADIUS * scale)))
    eps = (_DENOISE_EPS * a * shrink) ** 2
    y = _luma(rgb)
    mean = _box(y, r)
    var = np.maximum(_box(y * y, r) - mean * mean, 0.0)
    gain = var / (var + eps)
    y2 = _box(gain, r) * y + _box((1.0 - gain) * mean, r)
    chroma = rgb - y[..., None]
    rc = _CHROMA_RADIUS * scale
    if rc >= 2.0:  # colour noise is soft: blurred on a half-size grid, which is four times cheaper
        h, w = y.shape
        half = _down(chroma, 2)
        smooth = _up(np.stack([_blur(half[..., c], rc / 2) for c in range(3)], axis=-1), 2, h, w)
    else:
        smooth = np.stack([_blur(chroma[..., c], max(1.0, rc)) for c in range(3)], axis=-1)
    chroma = chroma + min(1.0, 1.25 * a) * (smooth - chroma)
    return y2[..., None] + chroma


@dataclass
class _Maps:
    """The wide, soft parts of Dehaze and Glow, worked out once on a small grid from the picture as it comes
    in (before any effect): ``f`` source rows per grid row."""

    f: int
    dark: np.ndarray | None = None   # Dehaze +: local darkest channel
    veil: np.ndarray | None = None   # Dehaze -: the picture's own soft colour
    halo: np.ndarray | None = None   # Glow: the bright parts, blurred


def _small_grids(rgb: np.ndarray, f: int, settings, rows_per_strip: int = 1024) -> tuple:
    """(min of the channels, mean colour, bright parts), each shrunk by ``f``; worked in row strips that line
    up with the grid, so the whole picture is never held in float."""
    want_dark = settings.dehaze > 0
    want_mean = settings.dehaze < 0
    want_bright = bool(settings.glow)
    dark, mean, bright = [], [], []
    step = max(f, rows_per_strip // f * f)
    for top in range(0, rgb.shape[0], step):
        part = rgb[top:top + step].astype(np.float32) / 255.0
        if want_dark:
            dark.append(_down(part.min(axis=2), f, "min"))
        if want_mean:
            mean.append(_down(part, f))
        if want_bright:
            bright.append(_down(part * _smoothstep(_GLOW_FROM, 1.0, _luma(part))[..., None], f))
    join = lambda parts: np.concatenate(parts) if parts else None
    return join(dark), join(mean), join(bright)


def _maps(rgb: np.ndarray, settings, picture_long: float) -> _Maps:
    f = _grid_factor(picture_long)
    maps = _Maps(f)
    if not (settings.dehaze or settings.glow):
        return maps
    dark, mean, bright = _small_grids(rgb, f, settings)
    if dark is not None:
        maps.dark = _blur(dark, _DEHAZE_WINDOW * picture_long / f)
    if mean is not None:
        veil = np.stack([_blur(mean[..., c], 0.05 * picture_long / f) for c in range(3)], axis=-1)
        maps.veil = 1.0 - (1.0 - veil) * 0.35
    if bright is not None:
        halo = np.stack([_blur(bright[..., c], _GLOW_RADIUS * picture_long / f) for c in range(3)], axis=-1)
        maps.halo = np.clip(halo, 0.0, 1.0)
    return maps


def _dehaze(rgb: np.ndarray, amount: float, maps: _Maps, row0: int) -> np.ndarray:
    d = amount / 100.0
    h, w = rgb.shape[:2]
    if d > 0:
        dark = _up(maps.dark, maps.f, h, w, row0)
        t = np.maximum(1.0 - _DEHAZE_STRENGTH * d * dark / _DEHAZE_AIR, _DEHAZE_FLOOR)[..., None]
        out = (rgb - _DEHAZE_AIR) / t + _DEHAZE_AIR
        # the haze also hid colour: give back a little saturation in step with what was removed
        y = _luma(out)[..., None]
        return y + (out - y) * (1.0 + 0.25 * d)
    # adding haze: a veil of the picture's own soft, brightened colour
    veil = _up(maps.veil, maps.f, h, w, row0)
    return rgb + _ADD_HAZE * -d * (veil - rgb)


def _texture(rgb: np.ndarray, amount: float, picture_long: float) -> np.ndarray:
    t = amount / 100.0
    y = _luma(rgb)
    detail = y - _blur(y, max(1.0, _TEXTURE_RADIUS * picture_long))
    if t > 0:
        detail = detail / (1.0 + np.abs(detail) / _TEXTURE_LIMIT)
        return rgb + (_TEXTURE_GAIN * t * detail)[..., None]
    return rgb + (t * detail)[..., None]


def _sharpen(rgb: np.ndarray, amount: float, protect: float, scale: float) -> np.ndarray:
    """Unsharp mask on brightness: the same change on all three channels, so no colour fringes."""
    sigma = _SHARPEN_SIGMA * scale
    if sigma < _SHARPEN_NOTHING:
        return rgb
    y = _luma(rgb)
    change = _SHARPEN_GAIN * amount / 100.0 * (y - _convolve(y, _gaussian(sigma)))
    if protect:
        # Contrast around each pixel: noise and soft gradients stay below the limit, detail is above it.
        r = max(1, round(_SHARPEN_WINDOW * scale))
        mean = _box(y, r)
        var = np.maximum(_box(y * y, r) - mean * mean, 0.0)
        var *= var
        change *= var / (var + (_SHARPEN_NOISE * protect / 100.0) ** 4)
    # Up to the darkest and brightest neighbour an edge only gets steeper. What goes past them would be a halo:
    # it is compressed, hardly at all in fine texture and almost completely on a hard edge.
    r = max(1, round(scale))
    low, high = _extreme(y, r, np.minimum), _extreme(y, r, np.maximum)
    limit = _SHARPEN_OVERSHOOT / (1.0 + ((high - low) / _SHARPEN_EDGE) ** 2)
    new = y + change
    inside = np.clip(new, low, high)
    past = new - inside
    return rgb + (inside + past / (1.0 + np.abs(past) / limit) - y)[..., None]


def _glow(rgb: np.ndarray, amount: float, maps: _Maps, row0: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    halo = _up(maps.halo, maps.f, h, w, row0)
    return 1.0 - (1.0 - np.clip(rgb, 0.0, 1.0)) * (1.0 - _GLOW_STRENGTH * amount / 100.0 * halo)


def _vignette(rgb: np.ndarray, amount: float, box: tuple[float, float, float, float]) -> np.ndarray:
    v = amount / 100.0
    h, w = rgb.shape[:2]
    fx = box[0] + (np.arange(w, dtype=np.float32) + 0.5) / w * (box[2] - box[0])
    fy = box[1] + (np.arange(h, dtype=np.float32) + 0.5) / h * (box[3] - box[1])
    ex = (2.0 * fx - 1.0) ** 2
    ey = (2.0 * fy - 1.0) ** 2
    d = np.sqrt((ey[:, None] + ex[None, :]) / 2.0)
    m = (_VIGNETTE_STRENGTH * abs(v) * _smoothstep(_VIGNETTE_FROM, 1.15, d))[..., None]
    if v < 0:
        return rgb * (1.0 - m)
    return 1.0 - (1.0 - rgb) * (1.0 - m)


def _grain(rgb: np.ndarray, amount: float, frame: Frame) -> np.ndarray:
    h, w = rgb.shape[:2]
    scale = frame.scale(rgb.shape)
    cell = max(frame.full_size) / _GRAIN_CELLS * scale        # output px per grain cell
    left = frame.box[0] * frame.full_size[0] * scale            # where these pixels start, in output px
    top = frame.box[1] * frame.full_size[1] * scale
    u = (left + np.arange(w, dtype=np.float64) + 0.5) / cell
    v = (top + np.arange(h, dtype=np.float64) + 0.5) / cell
    if cell >= 1.0:
        # zoomed in: smooth grain, each cell several pixels wide; the lattice is made once per cell
        u0 = np.floor(u - 0.5).astype(np.int64)
        v0 = np.floor(v - 0.5).astype(np.int64)
        cols = np.arange(u0[0], u0[-1] + 2)
        rows = np.arange(v0[0], v0[-1] + 2)
        grid = _lattice(*np.meshgrid(cols, rows))
        tu = (u - 0.5 - u0).astype(np.float32)[None, :]
        tv = (v - 0.5 - v0).astype(np.float32)[:, None]
        iy, ix = v0 - rows[0], u0 - cols[0]
        top_row = grid[iy] * (1 - tv) + grid[iy + 1] * tv
        noise = top_row[:, ix] * (1 - tu) + top_row[:, ix + 1] * tu
        noise *= 1.5  # bilinear blending of independent values loses about a third of the spread
    else:
        # zoomed out: several cells share a pixel and average out, as they would in a smaller export
        noise = _lattice(*np.meshgrid(np.floor(u).astype(np.int64), np.floor(v).astype(np.int64))) * cell
    y = _luma(rgb)
    weight = 0.35 + 2.6 * y * (1.0 - y)   # strongest in the mid-tones, like film
    return rgb + (_GRAIN_SIGMA * amount / 100.0 * weight * noise)[..., None]


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def apply(rgb: np.ndarray, settings, frame: Frame, maps: _Maps | None = None, row0: int = 0) -> np.ndarray:
    """``rgb`` (uint8 sRGB) with the effects of ``settings``; returned unchanged when there are none.
    ``maps``/``row0`` come from :func:`apply_full`; otherwise they are made from ``rgb`` itself."""
    if not active(settings) or rgb.size == 0:
        return rgb
    scale = frame.scale(rgb.shape)
    long = frame.picture_long(rgb.shape)
    if maps is None:
        maps = _maps(rgb, settings, long)
    out = rgb.astype(np.float32) / 255.0
    if settings.denoise:
        out = _denoise(out, settings.denoise, scale)
    if settings.dehaze:
        out = _dehaze(out, settings.dehaze, maps, row0)
    if settings.texture:
        out = _texture(out, settings.texture, long)
    if settings.sharpen:
        out = _sharpen(out, settings.sharpen, settings.sharpen_protect, scale)
    if settings.glow:
        out = _glow(out, settings.glow, maps, row0)
    if settings.vignette:
        out = _vignette(out, settings.vignette, frame.box)
    if settings.grain:
        out = _grain(out, settings.grain, frame)
    np.clip(out, 0.0, 1.0, out=out)
    out *= 255.0
    out += 0.5
    return out.astype(np.uint8)


def apply_full(rgb: np.ndarray, settings, rows_per_strip: int = 1024) -> np.ndarray:
    """The whole cropped picture at full resolution, worked strip by strip to keep memory bounded.
    The wide parts (Dehaze, Glow) are worked out once for the whole picture on a small grid; strips
    overlap by :func:`margin` rows for the rest, so there are no seams."""
    if not active(settings):
        return rgb
    h, w = rgb.shape[:2]
    frame = Frame((w, h))
    long = float(max(w, h))
    maps = _maps(rgb, settings, long)
    m = margin(settings, long)
    if h <= rows_per_strip + 2 * m:
        return apply(rgb, settings, frame, maps)
    out = np.empty_like(rgb)
    for top in range(0, h, rows_per_strip):
        bottom = min(h, top + rows_per_strip)
        a, b = max(0, top - m), min(h, bottom + m)
        done = apply(rgb[a:b], settings, Frame((w, h), (0.0, a / h, 1.0, b / h)), maps, a)
        out[top:bottom] = done[top - a: bottom - a]
    return out
