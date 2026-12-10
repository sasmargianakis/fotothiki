"""Crop, straighten, rotate and flip: the geometry of a photo. Pure numpy and Pillow, no Qt.

Order of operations, from the decoded photo to the picture that is shown or exported
    1. Flip          mirror left-right
    2. Turns         quarter turns clockwise
    3. Straighten    rotate the picture clockwise by ``angle`` degrees
    4. Crop          keep a rectangle of that

The photo after steps 1 and 2 is the *oriented* photo. The crop is a rectangle lying in the oriented
photo, tilted against it by ``angle``: its centre and its width and height are stored as fractions of
the oriented width and height, so the same settings fit the half-size and the full-size decode. A
crop is valid when its four corners are inside the oriented photo, which is the same as its
axis-aligned bounding box being inside.

Functions take ``size``: the (width, height) of the decoded photo *before* any of this.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from PIL import Image

ANGLE_MAX = 45.0
MIN_SIDE_PX = 16          # a crop is never narrower or lower than this (in full-resolution pixels)
_FULL_TOL = 1e-3          # a crop this close to as large as it can be counts as touching the edge


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Aspect:
    id: str
    group: str                          # "" for the two general rows, else the platform
    label: str
    ratio: tuple[float, float] | None   # width : height; None = follows the photo or is free
    text: str                           # the ratio as shown in the panel


FREE = "free"
ORIGINAL = "original"

ASPECTS: tuple[Aspect, ...] = (
    Aspect(FREE, "", "Free", None, "any shape"),
    Aspect(ORIGINAL, "", "Original", None, ""),
    Aspect("fb-portrait", "Facebook", "Feed, portrait", (4, 5), "4 : 5"),
    Aspect("fb-landscape", "Facebook", "Feed, landscape", (1.91, 1), "1.91 : 1"),
    Aspect("fb-story", "Facebook", "Story", (9, 16), "9 : 16"),
    Aspect("ig-square", "Instagram", "Square", (1, 1), "1 : 1"),
    Aspect("ig-portrait", "Instagram", "Portrait", (4, 5), "4 : 5"),
    Aspect("ig-landscape", "Instagram", "Landscape", (1.91, 1), "1.91 : 1"),
    Aspect("ig-story", "Instagram", "Story or reel", (9, 16), "9 : 16"),
    Aspect("tt-vertical", "TikTok", "Vertical", (9, 16), "9 : 16"),
)
_BY_ID = {a.id: a for a in ASPECTS}


def aspect(aspect_id: str) -> Aspect:
    return _BY_ID[aspect_id]


@dataclass(frozen=True)
class CropSettings:
    cx: float = 0.5        # centre, as fractions of the oriented width / height
    cy: float = 0.5
    w: float = 1.0         # size, as fractions of the oriented width / height
    h: float = 1.0
    angle: float = 0.0     # degrees, clockwise, -45..+45
    turns: int = 0         # quarter turns clockwise, 0..3
    flip: bool = False     # mirrored left-right before the turns
    aspect: str = ORIGINAL

    def is_default(self) -> bool:
        return self == CropSettings()

    def has_crop(self) -> bool:
        """True when part of the photo is cut away (as opposed to only turned or mirrored)."""
        return (self.cx, self.cy, self.w, self.h, self.angle) != (0.5, 0.5, 1.0, 1.0, 0.0)

    @classmethod
    def from_dict(cls, data: object) -> "CropSettings":
        """Tolerant loader: anything unusable falls back to its default, numbers are clamped."""
        if not isinstance(data, dict):
            return cls()

        def number(key: str, default: float, lo: float, hi: float) -> float:
            try:
                value = float(data.get(key, default))
            except (TypeError, ValueError):
                return default
            return min(hi, max(lo, value)) if math.isfinite(value) else default

        try:
            turns = int(data.get("turns", 0)) % 4
        except (TypeError, ValueError):
            turns = 0
        aspect_id = data.get("aspect", ORIGINAL)
        return cls(
            cx=round(number("cx", 0.5, 0.0, 1.0), 6),
            cy=round(number("cy", 0.5, 0.0, 1.0), 6),
            w=round(number("w", 1.0, 1e-4, 1.0), 6),
            h=round(number("h", 1.0, 1e-4, 1.0), 6),
            angle=round(number("angle", 0.0, -ANGLE_MAX, ANGLE_MAX), 1),
            turns=turns,
            flip=data.get("flip") is True,
            aspect=aspect_id if isinstance(aspect_id, str) and aspect_id in _BY_ID else FREE,
        )


# ---------------------------------------------------------------------------
# Orientation
# ---------------------------------------------------------------------------
def oriented_size(size: tuple[int, int], turns: int) -> tuple[int, int]:
    return (size[0], size[1]) if turns % 2 == 0 else (size[1], size[0])


def orient(array: np.ndarray, crop: CropSettings) -> np.ndarray:
    """Steps 1 and 2 on a height x width (x channels) array. Returns a view."""
    if crop.flip:
        array = array[:, ::-1]
    if crop.turns % 4:
        array = np.rot90(array, -(crop.turns % 4))
    return array


def _to_source(x: float, y: float, crop: CropSettings, size: tuple[int, int]) -> tuple[float, float]:
    """A point of the oriented photo, in the coordinates of the decoded photo."""
    w, h = oriented_size(size, crop.turns)
    for _ in range(crop.turns % 4):  # undo one clockwise quarter turn
        x, y, w, h = y, w - x, h, w
    if crop.flip:
        x = w - x
    return x, y


def _from_source(x: float, y: float, crop: CropSettings, size: tuple[int, int]) -> tuple[float, float]:
    """A point of the decoded photo, in the coordinates of the oriented photo."""
    w, h = size
    if crop.flip:
        x = w - x
    for _ in range(crop.turns % 4):  # one clockwise quarter turn
        x, y, w, h = h - y, x, h, w
    return x, y


def to_picture(x: float, y: float, crop: CropSettings, size: tuple[int, int]) -> tuple[float, float]:
    """A point of the decoded photo (pixels), in pixels of the cropped picture. It may lie outside
    the picture. ``crop`` must be valid for ``size``."""
    ox, oy = _from_source(x, y, crop, size)
    cx, cy, w_px, h_px = rect_px(crop, size)
    (ux, uy), (vx, vy) = _axes(crop.angle)
    dx, dy = ox - cx, oy - cy
    return dx * ux + dy * uy + w_px / 2, dx * vx + dy * vy + h_px / 2


def from_picture(x: float, y: float, crop: CropSettings, size: tuple[int, int]) -> tuple[float, float]:
    """The inverse of :func:`to_picture`: a point of the cropped picture, in pixels of the decoded photo."""
    cx, cy, w_px, h_px = rect_px(crop, size)
    (ux, uy), (vx, vy) = _axes(crop.angle)
    dx, dy = x - w_px / 2, y - h_px / 2
    return _to_source(cx + dx * ux + dy * vx, cy + dx * uy + dy * vy, crop, size)


def ratio_of(aspect_id: str, size: tuple[int, int], turns: int = 0) -> float | None:
    """Width / height a crop of this shape must have; None for Free."""
    if aspect_id == FREE:
        return None
    if aspect_id == ORIGINAL:
        ow, oh = oriented_size(size, turns)
        return ow / oh
    rw, rh = _BY_ID[aspect_id].ratio
    return rw / rh


# ---------------------------------------------------------------------------
# The rectangle, in oriented full-resolution pixels
# ---------------------------------------------------------------------------
def _axes(angle: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """The crop's own right and down directions, as vectors in the oriented photo (y points down)."""
    t = math.radians(angle)
    c, s = math.cos(t), math.sin(t)
    return (c, -s), (s, c)


def _reach(w_px: float, h_px: float, angle: float) -> tuple[float, float]:
    """Half the width and height of the tilted rectangle's axis-aligned bounding box."""
    t = math.radians(angle)
    c, s = abs(math.cos(t)), abs(math.sin(t))
    return (w_px * c + h_px * s) / 2, (w_px * s + h_px * c) / 2


def rect_px(crop: CropSettings, size: tuple[int, int]) -> tuple[float, float, float, float]:
    """(centre x, centre y, width, height) in oriented full-resolution pixels."""
    ow, oh = oriented_size(size, crop.turns)
    return crop.cx * ow, crop.cy * oh, crop.w * ow, crop.h * oh


def _with_rect(crop: CropSettings, cx: float, cy: float, w_px: float, h_px: float,
               size: tuple[int, int]) -> CropSettings:
    ow, oh = oriented_size(size, crop.turns)
    return replace(crop, cx=round(cx / ow, 6), cy=round(cy / oh, 6),
                   w=round(min(1.0, w_px / ow), 6), h=round(min(1.0, h_px / oh), 6))


def _clamp(value: float, lo: float, hi: float) -> float:
    return (lo + hi) / 2 if lo > hi else min(hi, max(lo, value))


def _room(cx: float, cy: float, w_px: float, h_px: float, angle: float, ow: float, oh: float) -> float:
    """How many times larger the rectangle could become around its centre before leaving the photo."""
    ex, ey = _reach(w_px, h_px, angle)
    return max(0.0, min(cx / ex, (ow - cx) / ex, cy / ey, (oh - cy) / ey))


def constrain(crop: CropSettings, size: tuple[int, int]) -> CropSettings:
    """The nearest valid crop: shrunk (keeping its shape) and moved until it lies inside the photo."""
    ow, oh = oriented_size(size, crop.turns)
    cx, cy, w_px, h_px = rect_px(crop, size)
    ex, ey = _reach(w_px, h_px, crop.angle)
    s = min(1.0, ow / (2 * ex), oh / (2 * ey))
    w_px, h_px, ex, ey = w_px * s, h_px * s, ex * s, ey * s
    return _with_rect(crop, _clamp(cx, ex, ow - ex), _clamp(cy, ey, oh - ey), w_px, h_px, size)


def fits(crop: CropSettings, size: tuple[int, int], tolerance_px: float = 0.51) -> bool:
    ow, oh = oriented_size(size, crop.turns)
    cx, cy, w_px, h_px = rect_px(crop, size)
    ex, ey = _reach(w_px, h_px, crop.angle)
    t = tolerance_px
    return cx - ex >= -t and cy - ey >= -t and cx + ex <= ow + t and cy + ey <= oh + t


def output_size(crop: CropSettings, size: tuple[int, int]) -> tuple[int, int]:
    """(width, height) in pixels of the cropped picture cut from a photo of ``size``."""
    _, _, w_px, h_px = rect_px(crop, size)
    return max(1, round(w_px)), max(1, round(h_px))


def _largest(crop: CropSettings, ratio: float, size: tuple[int, int]) -> CropSettings:
    """The largest crop of ``ratio`` at the crop's angle, centred as near its present centre as fits."""
    ow, oh = oriented_size(size, crop.turns)
    ex, ey = _reach(ratio, 1.0, crop.angle)
    s = min(ow / (2 * ex), oh / (2 * ey))
    cx, cy, _, _ = rect_px(crop, size)
    ex, ey = ex * s, ey * s
    return _with_rect(crop, _clamp(cx, ex, ow - ex), _clamp(cy, ey, oh - ey), ratio * s, s, size)


# ---------------------------------------------------------------------------
# What the panel does
# ---------------------------------------------------------------------------
def with_aspect(crop: CropSettings, aspect_id: str, size: tuple[int, int]) -> CropSettings:
    """Choose a shape. Free keeps the rectangle; any other shape takes the largest one that fits."""
    crop = replace(crop, aspect=aspect_id)
    ratio = ratio_of(aspect_id, size, crop.turns)
    return crop if ratio is None else _largest(crop, ratio, size)


def with_angle(crop: CropSettings, angle: float, size: tuple[int, int]) -> CropSettings:
    """Straighten. The crop keeps its centre and shape and shrinks as far as the tilt requires; one
    that was as large as it could be stays as large as it can be, so going back to 0 undoes it."""
    angle = round(min(ANGLE_MAX, max(-ANGLE_MAX, angle)), 1)
    ow, oh = oriented_size(size, crop.turns)
    cx, cy, w_px, h_px = rect_px(constrain(crop, size), size)
    was_full = _room(cx, cy, w_px, h_px, crop.angle, ow, oh) <= 1.0 + _FULL_TOL
    room = _room(cx, cy, w_px, h_px, angle, ow, oh)
    s = room if (was_full or room < 1.0) else 1.0
    return constrain(_with_rect(replace(crop, angle=angle), cx, cy, w_px * s, h_px * s, size), size)


def swapped(crop: CropSettings, size: tuple[int, int]) -> CropSettings:
    """Portrait <-> landscape: the largest crop with the inverse shape. The shape becomes Free."""
    _, _, w_px, h_px = rect_px(crop, size)
    return _largest(replace(crop, aspect=FREE), h_px / w_px, size)


def turned(crop: CropSettings, quarter_turns: int, size: tuple[int, int]) -> CropSettings:
    """Rotate photo and crop together by quarter turns clockwise (negative: anticlockwise)."""
    for _ in range(quarter_turns % 4):
        crop = replace(crop, cx=round(1.0 - crop.cy, 6), cy=crop.cx, w=crop.h, h=crop.w,
                       turns=(crop.turns + 1) % 4)
    if quarter_turns % 2 and _BY_ID[crop.aspect].ratio is not None:
        return with_aspect(crop, crop.aspect, size)  # a platform shape stays that shape
    return constrain(crop, size)


def mirrored(crop: CropSettings, vertical: bool = False) -> CropSettings:
    """Mirror the picture as it is seen now, left-right or (``vertical``) top-bottom."""
    if vertical:
        return replace(crop, cy=round(1.0 - crop.cy, 6), angle=-crop.angle + 0.0,
                       turns=(2 - crop.turns) % 4, flip=not crop.flip)
    return replace(crop, cx=round(1.0 - crop.cx, 6), angle=-crop.angle + 0.0,
                   turns=(-crop.turns) % 4, flip=not crop.flip)


# ---------------------------------------------------------------------------
# Dragging the frame. Distances are in the crop's own directions (right, down), in full-res pixels.
# ---------------------------------------------------------------------------
HANDLES = ("tl", "t", "tr", "r", "br", "b", "bl", "l")


def moved(start: CropSettings, du: float, dv: float, size: tuple[int, int]) -> CropSettings:
    ow, oh = oriented_size(size, start.turns)
    cx, cy, w_px, h_px = rect_px(start, size)
    (ux, uy), (vx, vy) = _axes(start.angle)
    ex, ey = _reach(w_px, h_px, start.angle)
    return _with_rect(start, _clamp(cx + du * ux + dv * vx, ex, ow - ex),
                      _clamp(cy + du * uy + dv * vy, ey, oh - ey), w_px, h_px, size)


def _limit(start: tuple[float, float, float, float], wanted: tuple[float, float, float, float],
           centre: tuple[float, float], angle: float, ow: float, oh: float) -> tuple[float, float, float, float]:
    """Go from the edges ``start`` towards ``wanted`` (u0, v0, u1, v1 around ``centre``) and stop
    where a corner would leave the photo. ``start`` is inside, and the set of rectangles that are
    inside is convex, so everything up to the stopping point is inside too."""
    (ux, uy), (vx, vy) = _axes(angle)
    t_max = 1.0
    for iu, iv in ((0, 1), (2, 1), (0, 3), (2, 3)):
        x0 = centre[0] + start[iu] * ux + start[iv] * vx
        y0 = centre[1] + start[iu] * uy + start[iv] * vy
        x1 = centre[0] + wanted[iu] * ux + wanted[iv] * vx
        y1 = centre[1] + wanted[iu] * uy + wanted[iv] * vy
        for inside0, inside1 in ((x0, x1), (ow - x0, ow - x1), (y0, y1), (oh - y0, oh - y1)):
            if inside1 < 0.0:
                inside0 = max(0.0, inside0)
                t_max = min(t_max, inside0 / (inside0 - inside1))
    return tuple(a + (b - a) * t_max for a, b in zip(start, wanted))


def resized(start: CropSettings, handle: str, du: float, dv: float, size: tuple[int, int],
            ratio: float | None = None) -> CropSettings:
    """Drag a corner or an edge by (du, dv). The opposite corner or edge stays where it is. With
    ``ratio`` (width / height) the shape is kept: a corner follows the pointer along the diagonal,
    an edge grows the other direction evenly on both sides."""
    start = constrain(start, size)
    ow, oh = oriented_size(size, start.turns)
    cx, cy, w_px, h_px = rect_px(start, size)
    a, b = w_px / 2, h_px / 2
    hx = (handle in ("tr", "r", "br")) - (handle in ("tl", "l", "bl"))
    hy = (handle in ("bl", "b", "br")) - (handle in ("tl", "t", "tr"))
    min_w, min_h = min(MIN_SIDE_PX, w_px), min(MIN_SIDE_PX, h_px)
    if ratio is not None:  # the smallest rectangle of this shape that respects both minimums
        min_w = max(min_w, min_h * ratio)
        min_h = min_w / ratio
    new_w = max(min_w, w_px + hx * du) if hx else w_px
    new_h = max(min_h, h_px + hy * dv) if hy else h_px
    if ratio is not None:
        if hx and hy:
            new_w = max(new_w, new_h * ratio)
        elif hy:
            new_w = new_h * ratio
        new_h = new_w / ratio

    def edges(width: float, height: float) -> tuple[float, float, float, float]:
        # the fixed side keeps its place; without a handle on an axis the rectangle grows from its middle
        u0 = -a if hx > 0 else (a - width if hx < 0 else -width / 2)
        v0 = -b if hy > 0 else (b - height if hy < 0 else -height / 2)
        return u0, v0, u0 + width, v0 + height

    before = (-a, -b, a, b)
    if ratio is None:  # each direction stops on its own
        after = _limit(before, edges(new_w, h_px), (cx, cy), start.angle, ow, oh)
        wanted = edges(new_w, new_h)
        after = _limit(after, (after[0], wanted[1], after[2], wanted[3]), (cx, cy), start.angle, ow, oh)
    else:
        after = _limit(before, edges(new_w, new_h), (cx, cy), start.angle, ow, oh)
    u0, v0, u1, v1 = after
    (ux, uy), (vx, vy) = _axes(start.angle)
    mu, mv = (u0 + u1) / 2, (v0 + v1) / 2
    return _with_rect(start, cx + mu * ux + mv * vx, cy + mu * uy + mv * vy, u1 - u0, v1 - v0, size)


# ---------------------------------------------------------------------------
# Cutting pixels
# ---------------------------------------------------------------------------
def apply(rgb: np.ndarray, crop: CropSettings) -> np.ndarray:
    """The cropped picture from a whole rendered photo (height x width x 3, 8-bit), at its resolution."""
    h, w = rgb.shape[:2]
    if crop.is_default():
        return rgb
    crop = constrain(crop, (w, h))
    out_w, out_h = output_size(crop, (w, h))
    return _cut(rgb, crop, (w, h), (0.0, 0.0, float(out_w), float(out_h)), (0.0, 0.0), (1.0, 1.0),
                (out_w, out_h))


@dataclass(frozen=True)
class ViewPlan:
    """How to get one region of the cropped picture onto the screen.

    Tone first, geometry second: ``source_box`` of the decoded photo is resampled to ``source_size``
    and rendered through the tone pipeline; :func:`finish_view` then turns, tilts and cuts that into
    the ``size`` picture. The same order as export, so both show the same picture.
    """

    crop: CropSettings
    image_size: tuple[int, int]
    region: tuple[float, float, float, float]       # in pixels of the cropped picture
    size: tuple[int, int]                           # device pixels of the finished picture
    source_box: tuple[float, float, float, float]   # in pixels of the decoded photo (full resolution)
    source_size: tuple[int, int]                    # what ``source_box`` is resampled to
    oriented_box: tuple[float, float, float, float]  # the same box, in the oriented photo


def plan_view(crop: CropSettings, image_size: tuple[int, int], region: tuple[float, float, float, float],
              size: tuple[int, int]) -> ViewPlan:
    """Plan the picture of ``region`` (left, top, right, bottom in pixels of the cropped picture) at
    ``size`` device pixels. ``crop`` must be valid for ``image_size``."""
    ow, oh = oriented_size(image_size, crop.turns)
    cx, cy, w_px, h_px = rect_px(crop, image_size)
    (ux, uy), (vx, vy) = _axes(crop.angle)
    x0, y0, x1, y1 = region
    scale_x, scale_y = size[0] / (x1 - x0), size[1] / (y1 - y0)
    corners = [(cx + (x - w_px / 2) * ux + (y - h_px / 2) * vx, cy + (x - w_px / 2) * uy + (y - h_px / 2) * vy)
               for x in (x0, x1) for y in (y0, y1)]
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    if crop.angle == 0:
        box = (max(0.0, min(xs)), max(0.0, min(ys)), min(float(ow), max(xs)), min(float(oh), max(ys)))
        box_size = (size[0], size[1])
        if (x1 - x0, y1 - y0) == (size[0], size[1]) and size[0] <= ow and size[1] <= oh:
            # one photo pixel per device pixel: start on a whole pixel, so nothing is resampled
            left = float(_clamp(round(min(xs)), 0, ow - size[0]))
            top = float(_clamp(round(min(ys)), 0, oh - size[1]))
            box = (left, top, left + size[0], top + size[1])
    else:
        pad = 2.0 + 2.0 / min(scale_x, scale_y)  # room for the resampling filter at the edges
        box = (float(max(0, math.floor(min(xs) - pad))), float(max(0, math.floor(min(ys) - pad))),
               float(min(ow, math.ceil(max(xs) + pad))), float(min(oh, math.ceil(max(ys) + pad))))
        box_size = (max(1, round((box[2] - box[0]) * scale_x)), max(1, round((box[3] - box[1]) * scale_y)))
    a = _to_source(box[0], box[1], crop, image_size)
    b = _to_source(box[2], box[3], crop, image_size)
    source_box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    source_size = box_size if crop.turns % 2 == 0 else (box_size[1], box_size[0])
    return ViewPlan(crop, image_size, region, size, source_box, source_size, box)


def finish_view(rgb: np.ndarray, plan: ViewPlan) -> np.ndarray:
    """Turn the rendered ``source_box`` pixels into the finished picture (height x width x 3)."""
    box = plan.oriented_box
    oriented = orient(rgb, plan.crop)
    if plan.crop.angle == 0:
        return np.ascontiguousarray(oriented)
    bh, bw = oriented.shape[:2]
    scale = (bw / (box[2] - box[0]), bh / (box[3] - box[1]))
    return _cut(oriented, replace(plan.crop, turns=0, flip=False), None, plan.region, (box[0], box[1]), scale,
                plan.size, rect=rect_px(plan.crop, plan.image_size))


def _cut(rgb: np.ndarray, crop: CropSettings, size: tuple[int, int] | None,
         region: tuple[float, float, float, float], origin: tuple[float, float], scale: tuple[float, float],
         out_size: tuple[int, int], rect: tuple[float, float, float, float] | None = None) -> np.ndarray:
    """Sample ``region`` of the cropped picture into ``out_size`` pixels.

    ``rgb`` shows the oriented photo from ``origin`` on, at ``scale`` pixels per photo pixel; with
    ``size`` given it is the whole decoded photo and is oriented here.
    """
    if size is not None:
        rgb = orient(rgb, crop)
        rect = rect_px(crop, size)
    cx, cy, w_px, h_px = rect
    x0, y0, x1, y1 = region
    out_w, out_h = out_size
    if crop.angle == 0 and scale == (1.0, 1.0) and (x1 - x0, y1 - y0) == (out_w, out_h):
        height, width = rgb.shape[:2]  # whole pixels: a plain cut, nothing is resampled
        left = int(_clamp(round(cx - w_px / 2 + x0 - origin[0]), 0, width - out_w))
        top = int(_clamp(round(cy - h_px / 2 + y0 - origin[1]), 0, height - out_h))
        return np.ascontiguousarray(rgb[top:top + out_h, left:left + out_w])
    (ux, uy), (vx, vy) = _axes(crop.angle)
    kx, ky = (x1 - x0) / out_w, (y1 - y0) / out_h  # cropped-picture pixels per output pixel
    # output (X, Y) -> cropped picture (x0 + kx X, y0 + ky Y) -> oriented photo -> pixels of ``rgb``
    px = cx + (x0 - w_px / 2) * ux + (y0 - h_px / 2) * vx
    py = cy + (x0 - w_px / 2) * uy + (y0 - h_px / 2) * vy
    sx, sy = scale
    coefficients = (kx * ux * sx, ky * vx * sx, (px - origin[0]) * sx,
                    kx * uy * sy, ky * vy * sy, (py - origin[1]) * sy)
    image = Image.fromarray(np.ascontiguousarray(rgb), "RGB")
    out = image.transform((out_w, out_h), Image.Transform.AFFINE, coefficients, resample=Image.Resampling.BICUBIC)
    return np.asarray(out)
