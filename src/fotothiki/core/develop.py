"""The tone pipeline: Exposure, Contrast, Highlights, Shadows, Whites, Blacks and Auto.

Pure numpy, no Qt. Images are held as *linear* 16-bit RGB (65535 = sensor clipping for RAW,
or sRGB white for JPEG/PNG). Everything a slider does is folded into lookup tables, so a
render is a handful of array passes and stays fast enough for live dragging.

Order of operations
    1. Exposure          gain in linear light (2**EV)
    2. Base curve        RAW only: the camera-like S-curve that turns sensor data into a picture
    3. sRGB encoding
    4. Contrast          S-curve around mid grey           } per channel, inside one
    5. Whites / Blacks   move the two ends of the range     } 65536-entry table
    6. Shadows / Highlights
                         brightness gain steered by an edge-aware *local* luminance map, so
                         a dark cave lifts as a whole while the texture inside it keeps its
                         contrast and bright edges don't grow halos
    7. Colour grade      only when the photo has one: curves, colour mixer, black and white, tints
                         (core/grade.py); its white balance shift is a gain in step 1
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache

import numpy as np
from PIL import Image

from . import grade as grademod
from .crop import CropSettings
from .grade import Grade
from .lens import LensSettings
from .lensprofile import LensProfile
from .retouch import Spot, spots_from

EXPOSURE_MIN, EXPOSURE_MAX = -5.0, 5.0
AMOUNT_MIN, AMOUNT_MAX = -100, 100

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
_CODES = 65536

# Base curve y = (1 + B) * x**C / (x**C + B), fitted to how a Sony camera renders its own JPEGs
# from the same sensor data (10 photos, RMS error 0.03 in sRGB units).
_BASE_C = 1.52
_BASE_B = 0.215

_CONTRAST_STRENGTH = 0.8   # exponent of the S-curve is 2**(amount * this)
_WHITES_STRENGTH = 0.20    # how far the white end moves at +/-100, in sRGB units
_BLACKS_STRENGTH = 0.15
_SHADOWS_STRENGTH = 1.3    # log2 of the brightness gain in the deepest shadows at +100
_HIGHLIGHTS_STRENGTH = 1.3
_SHADOWS_RANGE = (0.02, 0.60)     # local brightness over which the shadows gain fades out
_HIGHLIGHTS_RANGE = (0.40, 0.95)  # local brightness over which the highlights gain fades in
_RATIO_EPS = 0.02          # keeps colour stable when brightness is scaled near black

_LOCAL_SMALL_PX = 256      # the local-luminance model is computed at this long edge
_LOCAL_RADIUS = 0.04       # box radius as a fraction of that long edge
_LOCAL_EPS = 0.5           # (stops)**2: brightness steps bigger than this count as edges


@dataclass(frozen=True)
class EditSettings:
    exposure: float = 0.0  # EV, -5..+5
    contrast: int = 0      # the rest: -100..+100
    highlights: int = 0
    shadows: int = 0
    whites: int = 0
    blacks: int = 0
    # the Effects panel (see core/effects.py): texture, dehaze and vignette -100..+100, the rest 0..100
    texture: int = 0
    dehaze: int = 0
    vignette: int = 0
    grain: int = 0
    glow: int = 0
    sharpen: int = 0
    sharpen_protect: int = 30  # Protect smooth areas: only read while ``sharpen`` is not 0
    denoise: int = 0
    crop: CropSettings = CropSettings()  # geometry: crop, straighten, turns, flip (see core/crop.py)
    spots: tuple[Spot, ...] = ()         # things removed from the photo, in order (see core/retouch.py)
    lens: LensSettings = LensSettings()  # wide-angle fix or lens profile, on the decoded photo (see core/lens.py)
    grade: Grade = Grade()               # colour: white balance, curves, colour mixer, black and white, tints (see core/grade.py)
    preset: str = ""                     # the name of the preset the look came from, to show it (see core/lrpresets.py)

    def is_default(self) -> bool:
        return self == EditSettings()

    def tone_is_default(self) -> bool:
        """True when the six Light sliders are untouched, whatever the effects, the crop and the spots."""
        return all(getattr(self, f) == getattr(_DEFAULT, f) for f in TONE_FIELDS)

    def effects_is_default(self) -> bool:
        """True when the Effects sliders are all where they start."""
        return all(getattr(self, f) == getattr(_DEFAULT, f) for f in EFFECT_FIELDS)

    def lens_is_default(self) -> bool:
        """True when the lens correction is off and untouched."""
        return self.lens.is_default()

    def with_lens(self, other: "EditSettings") -> "EditSettings":
        """These settings with the lens correction of ``other``; the rest stays."""
        return replace(self, lens=other.lens)

    def with_tone(self, other: "EditSettings") -> "EditSettings":
        """These settings with the six Light sliders of ``other``; effects, crop and spots stay."""
        return replace(self, **{f: getattr(other, f) for f in TONE_FIELDS})

    def with_effects(self, other: "EditSettings") -> "EditSettings":
        """These settings with the Effects sliders of ``other``; the rest stays."""
        return replace(self, **{f: getattr(other, f) for f in EFFECT_FIELDS})

    def with_look(self, other: "EditSettings", profile: LensProfile | None = None) -> "EditSettings":
        """The Light and Effects sliders, the lens correction and the colour grade of ``other`` (what Copy /
        Paste edit settings carries: the lens fix belongs to the camera, so it suits a whole batch of shots);
        the crop and the spots stay, since they belong to this photo. ``profile`` is this photo's own lens
        profile: the numbers of ``other`` are never taken, so without one a profile is left off."""
        return replace(self.with_tone(other).with_effects(other), lens=other.lens.for_photo(profile),
                       grade=other.grade, preset=other.preset)

    def to_dict(self) -> dict:
        return {**asdict(self), "lens": self.lens.to_dict()}

    @classmethod
    def from_dict(cls, data: dict) -> "EditSettings":
        """Tolerant loader: unknown keys are ignored, bad or out-of-range values are clamped."""

        def number(key: str, default: float) -> float:
            try:
                value = float(data.get(key, default))
            except (TypeError, ValueError):
                return default
            return value if np.isfinite(value) else default

        def amount(key: str, lo: int = AMOUNT_MIN, default: int = 0) -> int:
            return int(round(min(AMOUNT_MAX, max(lo, number(key, default)))))

        return cls(
            exposure=round(min(EXPOSURE_MAX, max(EXPOSURE_MIN, number("exposure", 0.0))), 2),
            contrast=amount("contrast"),
            highlights=amount("highlights"),
            shadows=amount("shadows"),
            whites=amount("whites"),
            blacks=amount("blacks"),
            texture=amount("texture"),
            dehaze=amount("dehaze"),
            vignette=amount("vignette"),
            grain=amount("grain", 0),
            glow=amount("glow", 0),
            sharpen=amount("sharpen", 0),
            sharpen_protect=amount("sharpen_protect", 0, _DEFAULT.sharpen_protect),
            denoise=amount("denoise", 0),
            crop=CropSettings.from_dict(data.get("crop")),
            spots=spots_from(data.get("spots")),
            lens=LensSettings.from_dict(data.get("lens")),
            grade=Grade.from_dict(data.get("grade")),
            preset=preset_name(data.get("preset")),
        )


PRESET_NAME_MAX = 120


def preset_name(value: object) -> str:
    """A preset's name as it is kept with a photo: one line of text, not too long; "" for anything else."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:PRESET_NAME_MAX]


TONE_FIELDS = ("exposure", "contrast", "highlights", "shadows", "whites", "blacks")
EFFECT_FIELDS = ("texture", "dehaze", "vignette", "grain", "glow", "sharpen", "sharpen_protect", "denoise")
_DEFAULT = EditSettings()


# ---------------------------------------------------------------------------
# Curves
# ---------------------------------------------------------------------------
def _srgb_encode(v: np.ndarray) -> np.ndarray:
    return np.where(v <= 0.0031308, 12.92 * v, 1.055 * np.power(np.maximum(v, 1e-12), 1 / 2.4) - 0.055)


def _base_curve(x: np.ndarray) -> np.ndarray:
    p = np.power(x, _BASE_C)
    return (1.0 + _BASE_B) * p / (p + _BASE_B)


def _contrast(v: np.ndarray, amount: float) -> np.ndarray:
    if amount == 0:
        return v
    a = 2.0 ** (amount * _CONTRAST_STRENGTH)
    p = np.power(v, a)
    q = np.power(1.0 - v, a)
    return p / np.maximum(p + q, 1e-12)


def _whites_blacks(v: np.ndarray, whites: float, blacks: float) -> np.ndarray:
    if whites:
        v = np.clip(v * (1.0 + _WHITES_STRENGTH * whites * v * v), 0.0, 1.0)
    if blacks:
        u = 1.0 - v
        v = np.clip(1.0 - u * (1.0 - _BLACKS_STRENGTH * blacks * u**3), 0.0, 1.0)
    return v


def _smoothstep(lo: float, hi: float, v: np.ndarray) -> np.ndarray:
    t = np.clip((v - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@lru_cache(maxsize=16)
def _display_lut(exposure: float, contrast: int, whites: int, blacks: int, scene_referred: bool) -> np.ndarray:
    """Linear 16-bit code -> displayed sRGB value in [0, 1], with steps 1 to 5 applied."""
    x = np.arange(_CODES, dtype=np.float64) / (_CODES - 1) * 2.0**exposure
    v = np.clip(_base_curve(x) if scene_referred else x, 0.0, 1.0)
    v = _srgb_encode(v)
    v = _contrast(v, contrast / 100.0)
    v = _whites_blacks(v, whites / 100.0, blacks / 100.0)
    lut = np.clip(v, 0.0, 1.0).astype(np.float32)
    lut.setflags(write=False)
    return lut


def _local_gain_luts(display: np.ndarray, shadows: int, highlights: int) -> tuple[np.ndarray, np.ndarray]:
    """Per local-luminance code: the shadows gain, and the factor applied to (1 - brightness)."""
    s_mask = 1.0 - _smoothstep(*_SHADOWS_RANGE, display)
    h_mask = _smoothstep(*_HIGHLIGHTS_RANGE, display)
    shadows_gain = np.exp2(shadows / 100.0 * _SHADOWS_STRENGTH * s_mask).astype(np.float32)
    highlights_gain = np.exp2(-highlights / 100.0 * _HIGHLIGHTS_STRENGTH * h_mask).astype(np.float32)
    return shadows_gain, highlights_gain


# ---------------------------------------------------------------------------
# Local luminance (edge-aware blur of brightness, via a fast guided filter in log space)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LocalModel:
    """Low-resolution coefficients: local log-luminance = a * log-luminance + b."""

    a: np.ndarray
    b: np.ndarray


def luminance(linear: np.ndarray) -> np.ndarray:
    """Linear luminance in [0, 1] as float32, from 16-bit linear RGB."""
    return (linear.astype(np.float32) @ _LUMA) / (_CODES - 1)


def _box(img: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1) square window, with correct normalisation at the borders."""
    h, w = img.shape
    c = np.zeros((h + 1, w + 1), dtype=np.float64)
    c[1:, 1:] = img.cumsum(0).cumsum(1)
    y0 = np.clip(np.arange(h) - r, 0, h)
    y1 = np.clip(np.arange(h) + r + 1, 0, h)
    x0 = np.clip(np.arange(w) - r, 0, w)
    x1 = np.clip(np.arange(w) + r + 1, 0, w)
    total = c[y1][:, x1] - c[y0][:, x1] - c[y1][:, x0] + c[y0][:, x0]
    area = (y1 - y0)[:, None] * (x1 - x0)[None, :]
    return total / area


def _log_lum(lum: np.ndarray) -> np.ndarray:
    return np.log2(np.maximum(lum, 1.0 / 4096.0))


def build_local_model(linear: np.ndarray) -> LocalModel:
    """Analyse the whole photo once; reused for every view (fit, zoomed, export) of it."""
    lum = luminance(linear)
    h, w = lum.shape
    scale = _LOCAL_SMALL_PX / max(h, w)
    small_size = (max(1, round(w * scale)), max(1, round(h * scale))) if scale < 1 else (w, h)
    small = np.asarray(Image.fromarray(lum).resize(small_size, Image.Resampling.BOX), dtype=np.float32)
    guide = _log_lum(small).astype(np.float64)
    r = max(1, round(_LOCAL_RADIUS * max(small_size)))
    mean = _box(guide, r)
    var = np.maximum(_box(guide * guide, r) - mean * mean, 0.0)
    a = var / (var + _LOCAL_EPS)
    b = (1.0 - a) * mean
    return LocalModel(_box(a, r).astype(np.float32), _box(b, r).astype(np.float32))


def local_luminance(
    linear_view: np.ndarray,
    model: LocalModel,
    box: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
) -> np.ndarray:
    """Local-luminance codes (uint16, linear) for a view of the photo.

    ``linear_view`` is the pixels being shown: the whole photo resized, or a crop of it.
    ``box`` says which part of the photo that is, as (left, top, right, bottom) fractions.
    """
    h, w = linear_view.shape[:2]
    mh, mw = model.a.shape
    src = (box[0] * mw, box[1] * mh, box[2] * mw, box[3] * mh)

    def up(coeff: np.ndarray) -> np.ndarray:
        img = Image.fromarray(coeff).resize((w, h), Image.Resampling.BILINEAR, box=src)
        return np.asarray(img, dtype=np.float32)

    local = up(model.a) * _log_lum(luminance(linear_view)) + up(model.b)
    return np.clip(np.exp2(local) * (_CODES - 1), 0, _CODES - 1).astype(np.uint16)


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------
def render(
    linear: np.ndarray,
    local: np.ndarray | None,
    settings: EditSettings,
    scene_referred: bool = True,
) -> np.ndarray:
    """Apply ``settings`` to linear 16-bit RGB and return displayable 8-bit sRGB.

    ``local`` comes from :func:`local_luminance` for the same pixels; it is only needed
    (and only read) when Shadows or Highlights are non-zero.
    """
    lut = _display_lut(settings.exposure, settings.contrast, settings.whites, settings.blacks, scene_referred)
    graded = not settings.grade.is_default()
    gains = grademod.wb_gains(settings.grade) if graded else None
    if gains is None:
        rgb = lut[linear]
    else:  # the white balance shift: a gain per channel on the linear data, folded into the table
        codes = np.arange(_CODES, dtype=np.float64)
        rgb = np.stack([lut[np.minimum(codes * g + 0.5, _CODES - 1).astype(np.intp)][linear[..., c]]
                        for c, g in enumerate(gains)], axis=-1)
        rgb = grademod.keep_whites(rgb, linear, settings.grade)
    if settings.shadows or settings.highlights:
        if local is None:
            raise ValueError("Shadows/Highlights need the local luminance map")
        shadows_gain, highlights_gain = _local_gain_luts(lut, settings.shadows, settings.highlights)
        y = rgb @ _LUMA
        y2 = y * shadows_gain[local] if settings.shadows else y
        if settings.highlights:
            y2 = 1.0 - (1.0 - y2) * highlights_gain[local]
        np.clip(y2, 0.0, 1.0, out=y2)
        ratio = (y2 + _RATIO_EPS) / (y + _RATIO_EPS)
        rgb = (rgb + _RATIO_EPS) * ratio[..., None] - _RATIO_EPS
    if graded:
        rgb = grademod.apply(rgb, settings.grade)
    out = np.clip(rgb, 0.0, 1.0)
    out *= 255.0
    out += 0.5
    return out.astype(np.uint8)


def resample(
    linear: np.ndarray,
    size: tuple[int, int],
    box: tuple[float, float, float, float] | None = None,
) -> np.ndarray:
    """Resize linear 16-bit RGB to ``size`` (width, height), optionally from a pixel ``box``.

    Use this to build the pixels for a view: the whole photo scaled to fit the window, or a
    region of it. Downscaling is antialiased. Done in linear light, which is the correct
    space for averaging pixels.
    """
    channels = [
        np.asarray(
            Image.fromarray(linear[..., c].astype(np.float32)).resize(size, Image.Resampling.BILINEAR, box=box),
            dtype=np.float32,
        )
        for c in range(3)
    ]
    return np.clip(np.stack(channels, axis=-1) + 0.5, 0, _CODES - 1).astype(np.uint16)


def render_full(linear: np.ndarray, settings: EditSettings, scene_referred: bool = True,
                rows_per_strip: int = 512) -> np.ndarray:
    """Render a whole photo at its own resolution, strip by strip to keep memory bounded."""
    h = linear.shape[0]
    needs_local = bool(settings.shadows or settings.highlights)
    model = build_local_model(linear) if needs_local else None
    out = np.empty(linear.shape, dtype=np.uint8)
    for top in range(0, h, rows_per_strip):
        bottom = min(h, top + rows_per_strip)
        strip = linear[top:bottom]
        local = local_luminance(strip, model, (0.0, top / h, 1.0, bottom / h)) if needs_local else None
        out[top:bottom] = render(strip, local, settings, scene_referred)
    return out


# ---------------------------------------------------------------------------
# Auto
# ---------------------------------------------------------------------------
_AUTO_PX = 400
_AUTO_EMPTY_SHARE = 0.02  # pure black share above which those pixels count as empty space
_AUTO_MIDTONE = 0.46       # where the median brightness should land, in sRGB units
_AUTO_WHITE = 0.97
_AUTO_BLACK = 0.02
_AUTO_EXPOSURE_SHARE = 0.6  # how much of the wanted brightening Exposure does itself


def _percentiles(linear_small: np.ndarray, settings: EditSettings, scene_referred: bool, qs) -> np.ndarray:
    lut = _display_lut(settings.exposure, settings.contrast, settings.whites, settings.blacks, scene_referred)
    return np.quantile(lut[linear_small] @ _LUMA, qs)


def auto_settings(linear: np.ndarray, scene_referred: bool = True) -> EditSettings:
    """Pick slider values from the photo's brightness distribution."""
    h, w = linear.shape[:2]
    step = max(1, max(h, w) // _AUTO_PX)
    small = linear[::step, ::step].reshape(-1, 3)
    # Pure black pixels covering a good part of the photo are not picture but empty space, such
    # as the corners of an uncropped panorama: judge the photo without them.
    empty = ~small.any(axis=1)
    if _AUTO_EMPTY_SHARE <= empty.mean() < 0.99:
        small = small[~empty]

    # Exposure: move the median towards a mid tone, but only part of the way (the rest is left
    # to Shadows, which brightens without washing out the sky) and never so far that more
    # than 1% of the photo blows out.
    def solve(quantile: float, target: float, lo: float, hi: float) -> float:
        for _ in range(14):
            mid = (lo + hi) / 2
            if _percentiles(small, EditSettings(exposure=mid), scene_referred, quantile) < target:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    wanted = solve(0.5, _AUTO_MIDTONE, -2.0, 2.0)
    ceiling = solve(0.99, 0.985, -2.0, 2.0)
    exposure = min(_AUTO_EXPOSURE_SHARE * wanted, ceiling) if wanted > 0 else _AUTO_EXPOSURE_SHARE * wanted
    settings = EditSettings(exposure=float(np.clip(round(exposure * 20) / 20, -2.0, 2.0)))

    p01, p10, p50, p90, p95, p995 = _percentiles(
        small, settings, scene_referred, [0.005, 0.10, 0.50, 0.90, 0.95, 0.995]
    )

    # Tone range: recover bright areas, open up dark ones, add contrast to flat scenes.
    highlights = -60.0 * float(np.clip((p95 - 0.75) / 0.22, 0.0, 1.0))
    shadows = 35.0 * float(np.clip((0.22 - p10) / 0.20, 0.0, 1.0))
    shadows += 120.0 * max(0.0, _AUTO_MIDTONE - p50)  # what exposure left undone
    shadows = min(70.0, shadows)
    contrast = float(np.clip((0.50 - (p90 - p10)) * 100.0, 0.0, 30.0))

    # End points: stretch to nearly white and nearly black.
    whites = (_AUTO_WHITE / max(p995, 1e-3) - 1.0) / (_WHITES_STRENGTH * max(p995, 1e-3) ** 2) * 100.0
    u = 1.0 - p01
    blacks = (1.0 - (1.0 - _AUTO_BLACK) / max(u, 1e-3)) / (_BLACKS_STRENGTH * max(u, 1e-3) ** 3) * 100.0

    return replace(
        settings,
        contrast=int(round(contrast)),
        highlights=int(round(highlights)),
        shadows=int(round(shadows)),
        whites=int(round(np.clip(whites, -40.0, 60.0))),
        blacks=int(round(np.clip(blacks, -60.0, 40.0))),
    )
