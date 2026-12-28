"""Join overlapping photos into one panorama, and find the clean rectangle to crop it to. No Qt.

The work is in two steps, so that a small preview and the full-size picture come from the same answer:

``register`` looks at small copies of the photos. It finds the points two photos share, which photos
belong together, how the camera was turned for each one, how much brighter or darker each photo is than
its neighbours, and where the joins run (through the places where two photos agree best). Photos that
share nothing with the others are left out and named in the result.

``compose`` takes the photos at the size that is wanted, lays each one on a sphere around the camera and
blends them into one picture. Asked for small photos it gives the preview, asked for the full ones it
gives the panorama; both have the same shape and the same joins.

``clean_rectangle`` is the auto crop: the largest upright rectangle with no empty pixel in it.

OpenCV does the geometry (matching points, the cameras, the projection, the seams). The brightness of
the photos and the blending are done here, in linear light on the 16-bit data, so a panorama of RAW
photos keeps what the RAW photos had; OpenCV's own blender works on 8-bit pictures.
Nothing is read from or written to disk in this module: photos come in as arrays (``decode.Source.linear``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import cv2
import numpy as np

# Sizes the photos are looked at, in pixels. Finding and matching points does not get better with more.
WORK_PIXELS = 600_000
SEAM_PIXELS = 400_000
# A panorama is made no larger than the app works on whole (``decode.MAX_WORKING_PIXELS``).
MAX_PIXELS = 64_000_000

# Two photos belong together when OpenCV's measure of their shared points reaches this (its own default).
_CONFIDENCE = 1.0
_MATCH_CONFIDENCE = 0.65
# Cameras that came out wrong show as a canvas far larger than the photos laid side by side, or as one
# photo spread over many times its own size.
_MAX_CANVAS_RATIO = 3.0
_MAX_PHOTO_SPREAD = 8.0
# Pixels this close to white or black say nothing about how two photos differ in brightness.
_GAIN_HIGH = 0.95 * 65535.0
_GAIN_LOW = 0.002 * 65535.0
_GAIN_RANGE = (0.25, 4.0)
_KEEP_FROM = 0.95
_BLEND_STRENGTH = 1.5  # the widest band is about this many percent of the panorama's size
_CROP_SIDE = 800       # the auto crop is searched on a mask no longer than this, then fitted exactly


class PanoramaError(Exception):
    """The photos could not be joined. ``left_out`` has the positions of the ones that share nothing
    with the others (empty when the reason is another one)."""

    def __init__(self, message: str, left_out: Sequence[int] = ()):
        super().__init__(message)
        self.left_out = tuple(left_out)


class Cancelled(Exception):
    """``cancelled()`` answered True while a panorama was being made."""


@dataclass(frozen=True)
class Frame:
    """One photo's place in the panorama, measured on its small copy."""

    index: int               # position in the list given to ``register``
    size: tuple[int, int]    # (width, height) of the small copy the camera values below belong to
    focal: float
    aspect: float
    centre: tuple[float, float]
    rotation: np.ndarray     # 3 x 3, float32
    gains: tuple[float, float, float]  # what its red, green and blue are multiplied by
    seam: np.ndarray         # uint8 mask on the sphere at seam size: the part of the photo that is used

    def camera(self, scale: float) -> np.ndarray:
        """The camera matrix for this photo ``scale`` times the size of the small copy."""
        k = np.eye(3, dtype=np.float32)
        k[0, 0] = self.focal * scale
        k[1, 1] = self.focal * self.aspect * scale
        k[0, 2] = self.centre[0] * scale
        k[1, 2] = self.centre[1] * scale
        return k


@dataclass(frozen=True)
class Registration:
    frames: tuple[Frame, ...]     # the photos that are joined
    left_out: tuple[int, ...]     # positions of the photos that share nothing with them
    sphere: float                 # radius of the sphere, in pixels of the small copies

    @property
    def used(self) -> tuple[int, ...]:
        return tuple(f.index for f in self.frames)


@dataclass(frozen=True)
class Panorama:
    linear: np.ndarray   # uint16, height x width x 3, linear light; black where no photo reaches
    mask: np.ndarray     # uint8, 255 where the picture is, 0 in the empty corners

    @property
    def size(self) -> tuple[int, int]:
        return self.linear.shape[1], self.linear.shape[0]


# ---------------------------------------------------------------------------
# Small copies
# ---------------------------------------------------------------------------
def scaled(image: np.ndarray, pixels: int) -> np.ndarray:
    """``image`` made smaller to about ``pixels`` pixels; itself when it is no larger than that."""
    h, w = image.shape[:2]
    scale = math.sqrt(pixels / (w * h))
    if scale >= 1.0:
        return image
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def _for_matching(linear: np.ndarray) -> np.ndarray:
    """An 8-bit copy with the tones spread out, so a dark RAW photo still shows its detail."""
    top = float(np.percentile(linear[::4, ::4], 99.5)) or 1.0
    v = np.clip(linear.astype(np.float32) / top, 0.0, 1.0)
    return np.round(np.sqrt(v) * 255.0).astype(np.uint8)


def _warper(scale: float) -> cv2.PyRotationWarper:
    return cv2.PyRotationWarper("spherical", float(scale))


# ---------------------------------------------------------------------------
# Which photos belong together
# ---------------------------------------------------------------------------
def _biggest_group(count: int, matches) -> list[int]:
    """The largest set of photos tied to each other by matches that are sure enough."""
    parent = list(range(count))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for m in matches:
        if m.src_img_idx >= 0 and m.dst_img_idx >= 0 and m.confidence >= _CONFIDENCE:
            parent[root(m.src_img_idx)] = root(m.dst_img_idx)
    groups: dict[int, list[int]] = {}
    for i in range(count):
        groups.setdefault(root(i), []).append(i)
    return max(groups.values(), key=lambda g: (len(g), -g[0]))


def _match(features):
    """OpenCV's matches between every two photos, each with how sure it is that they belong together.

    OpenCV sets that to zero when nearly every shared point fits (above 3 on its scale), taking the two
    for the same picture twice. Sharp photos from a tripod fit that well too and would be thrown out as
    not overlapping, so the value is put back; the same picture twice does no harm in a panorama."""
    matcher = cv2.detail.BestOf2NearestMatcher(False, _MATCH_CONFIDENCE)
    matches = matcher.apply2(features)
    matcher.collectGarbage()
    for m in matches:
        if m.confidence == 0.0 and m.num_inliers >= 6 and m.H is not None and len(m.H):
            m.confidence = m.num_inliers / (8.0 + 0.3 * len(m.matches))
    return matches


def _cameras(features, matches):
    """OpenCV's cameras for photos that belong together: a first guess from the homographies, then all
    of them adjusted at once, then turned so the horizon runs level."""
    ok, cameras = cv2.detail.HomographyBasedEstimator().apply(features, matches, None)
    if not ok:
        raise PanoramaError("These photos could not be lined up.")
    for camera in cameras:
        camera.R = camera.R.astype(np.float32)
    adjuster = cv2.detail.BundleAdjusterRay()
    adjuster.setConfThresh(_CONFIDENCE)
    refine = np.zeros((3, 3), np.uint8)
    refine[0, :] = 1      # focal length, skew and the centre across
    refine[1, 1:] = 1     # aspect and the centre down
    adjuster.setRefinementMask(refine)
    ok, cameras = adjuster.apply(features, matches, cameras)
    if not ok:
        raise PanoramaError("These photos could not be lined up.")
    rotations = cv2.detail.waveCorrect([np.copy(c.R) for c in cameras],
                                       getattr(cv2.detail, "WAVE_CORRECT_AUTO", cv2.detail.WAVE_CORRECT_HORIZ))
    for camera, rotation in zip(cameras, rotations):
        camera.R = rotation
    return cameras


# ---------------------------------------------------------------------------
# Brightness
# ---------------------------------------------------------------------------
def _overlap_means(images, masks, corners):
    """For every pair of photos that overlap on the sphere: how many pixels, and each one's mean red,
    green and blue there. Pixels near white or black in either photo are not counted."""
    found = []
    for i in range(len(images)):
        xi, yi = corners[i]
        hi, wi = masks[i].shape
        for j in range(i + 1, len(images)):
            xj, yj = corners[j]
            hj, wj = masks[j].shape
            x0, y0 = max(xi, xj), max(yi, yj)
            x1, y1 = min(xi + wi, xj + wj), min(yi + hi, yj + hj)
            if x1 <= x0 or y1 <= y0:
                continue
            a = images[i][y0 - yi:y1 - yi, x0 - xi:x1 - xi]
            b = images[j][y0 - yj:y1 - yj, x0 - xj:x1 - xj]
            both = (masks[i][y0 - yi:y1 - yi, x0 - xi:x1 - xi] > 0) & (masks[j][y0 - yj:y1 - yj, x0 - xj:x1 - xj] > 0)
            both &= (a.max(axis=2) < _GAIN_HIGH) & (b.max(axis=2) < _GAIN_HIGH)
            both &= (a.min(axis=2) > _GAIN_LOW) & (b.min(axis=2) > _GAIN_LOW)
            count = int(both.sum())
            if count < 50:
                continue
            found.append((i, j, count, a[both].mean(axis=0), b[both].mean(axis=0)))
    return found


def _gains(images, masks, corners) -> np.ndarray:
    """What each photo's red, green and blue are multiplied by so that overlapping photos agree.

    A camera on automatic exposure or white balance changes them from one shot to the next; in linear
    light that is one factor per colour. The factors are the least-squares answer over all overlaps (in
    logarithms, each overlap weighed by its size) that changes the photos least: some are made a little
    brighter and some a little darker, none by the whole difference.
    """
    n = len(images)
    pairs = _overlap_means(images, masks, corners)
    gains = np.ones((n, 3), np.float64)
    if not pairs:
        return gains
    for c in range(3):
        a = np.zeros((n, n))
        b = np.zeros(n)
        for i, j, count, mean_i, mean_j in pairs:
            d = math.log(mean_j[c] / mean_i[c])  # wanted: log g_i - log g_j = d
            a[i, i] += count
            a[j, j] += count
            a[i, j] -= count
            a[j, i] -= count
            b[i] += count * d
            b[j] -= count * d
        a += np.eye(n) * 1e-3 * max(1.0, a.diagonal().max())  # ties the free overall factor down
        gains[:, c] = np.exp(np.linalg.solve(a, b))
    return np.clip(gains, *_GAIN_RANGE)


def _apply_gains(image: np.ndarray, gains: Sequence[float]) -> None:
    """Multiply ``image`` (float32, 0 to 65535, changed in place) by its photo's factors. A photo that is
    made darker keeps its brightest tones: a blown window or sky would turn grey otherwise, so from
    ``_KEEP_FROM`` of white upwards the darkening fades out and white stays white."""
    factors = np.asarray(gains, np.float32)
    if float(factors.min()) >= 1.0:
        image *= factors
        return
    t = (image.max(axis=2) / 65535.0 - _KEEP_FROM) / (1.0 - _KEEP_FROM)
    np.clip(t, 0.0, 1.0, out=t)
    t = t * t * (3.0 - 2.0 * t)
    for c in range(3):
        g = float(factors[c])
        if g < 1.0:
            image[..., c] *= g + (1.0 - g) * t
        else:
            image[..., c] *= g


# ---------------------------------------------------------------------------
# register
# ---------------------------------------------------------------------------
def register(photos: Sequence[np.ndarray], cancelled: Callable[[], bool] | None = None) -> Registration:
    """Work out how ``photos`` (linear uint16, any size, small copies are enough) fit together.

    Raises ``PanoramaError`` when fewer than two of them belong together."""
    if len(photos) < 2:
        raise PanoramaError("A panorama needs at least two photos.")

    def check() -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()

    work = [scaled(np.asarray(p), WORK_PIXELS) for p in photos]
    finder = cv2.SIFT_create()
    features = []
    for image in work:
        check()
        features.append(cv2.detail.computeImageFeatures2(finder, _for_matching(image)))
    check()
    matches = _match(features)
    group = _biggest_group(len(work), matches)
    left_out = [i for i in range(len(work)) if i not in group]
    if len(group) < 2:
        raise PanoramaError("These photos do not overlap.", left_out=range(len(work)))
    check()
    if left_out:  # matched again among themselves, so the numbering OpenCV keeps is theirs alone
        features = [features[i] for i in group]
        for position, feature in enumerate(features):
            feature.img_idx = position
        matches = _match(features)
    cameras = _cameras(features, matches)
    check()

    focals = sorted(float(c.focal) for c in cameras)
    middle = len(focals) // 2
    sphere = focals[middle] if len(focals) % 2 else (focals[middle - 1] + focals[middle]) / 2
    if not math.isfinite(sphere) or sphere <= 0:
        raise PanoramaError("These photos could not be lined up.")

    # The photos on the sphere at seam size: their brightness and the joins are measured there.
    images, masks, corners = [], [], []
    for position, camera in enumerate(cameras):
        check()
        small = scaled(work[group[position]], SEAM_PIXELS)
        ratio = small.shape[1] / work[group[position]].shape[1]
        k = camera.K().astype(np.float32)
        k[:2] *= ratio
        warper = _warper(sphere * ratio)
        roi = warper.warpRoi((small.shape[1], small.shape[0]), k, camera.R)
        if roi[2] * roi[3] > _MAX_PHOTO_SPREAD * small.shape[0] * small.shape[1]:
            raise PanoramaError("These photos could not be lined up.")
        corner, warped = warper.warp(small, k, camera.R, cv2.INTER_LINEAR, cv2.BORDER_REFLECT)
        _, mask = warper.warp(np.full(small.shape[:2], 255, np.uint8), k, camera.R,
                              cv2.INTER_NEAREST, cv2.BORDER_CONSTANT)
        images.append(warped.astype(np.float32))
        masks.append(mask)
        corners.append(corner)
    _check_canvas(corners, [(m.shape[1], m.shape[0]) for m in masks])

    gains = _gains(images, masks, corners)
    check()
    # The seam finder compares the photos where they overlap, so they are made to agree first.
    shown = []
    for image, gain in zip(images, gains):
        _apply_gains(image, gain)
        shown.append(np.sqrt(np.clip(image / 65535.0, 0.0, 1.0)) * 255.0)
    seams = cv2.detail.GraphCutSeamFinder("COST_COLOR_GRAD").find(shown, corners, [m.copy() for m in masks])
    check()

    frames = []
    for position, camera in enumerate(cameras):
        seam = seams[position]
        seam = seam.get() if isinstance(seam, cv2.UMat) else np.asarray(seam)
        h, w = work[group[position]].shape[:2]
        frames.append(Frame(
            index=group[position], size=(w, h), focal=float(camera.focal), aspect=float(camera.aspect),
            centre=(float(camera.ppx), float(camera.ppy)), rotation=np.asarray(camera.R, np.float32),
            gains=tuple(float(g) for g in gains[position]), seam=seam))
    return Registration(tuple(frames), tuple(left_out), sphere)


def _check_canvas(corners, sizes) -> None:
    """Refuse a layout whose canvas is far larger than its photos: the cameras came out wrong."""
    x0 = min(c[0] for c in corners)
    y0 = min(c[1] for c in corners)
    x1 = max(c[0] + s[0] for c, s in zip(corners, sizes))
    y1 = max(c[1] + s[1] for c, s in zip(corners, sizes))
    if (x1 - x0) * (y1 - y0) > _MAX_CANVAS_RATIO * sum(s[0] * s[1] for s in sizes):
        raise PanoramaError("These photos could not be lined up.")


# ---------------------------------------------------------------------------
# Blending
# ---------------------------------------------------------------------------
class _Blender:
    """Blend photos band by band (Burt and Adelson's pyramids, laid out as OpenCV's MultiBandBlender):
    fine detail changes over at the seam itself, broad differences in brightness over a wide stretch, so
    neither a hard line nor a ghost shows. Works in float on linear values of any range."""

    def __init__(self, width: int, height: int):
        area = math.sqrt(width * height) * _BLEND_STRENGTH / 100.0
        self.bands = max(1, min(8, math.ceil(math.log2(max(area, 2.0))) - 1))
        step = 1 << self.bands
        self.size = (width, height)
        w, h = -(-width // step) * step, -(-height // step) * step
        self._sum, self._weight = [], []
        for _ in range(self.bands + 1):
            self._sum.append(np.zeros((h, w, 3), np.float32))
            self._weight.append(np.zeros((h, w), np.float32))
            w, h = (w + 1) // 2, (h + 1) // 2

    def feed(self, image: np.ndarray, mask: np.ndarray, corner: tuple[int, int]) -> None:
        """Add ``image`` (float32, with real picture also outside its mask) whose top-left pixel is at
        ``corner`` of the canvas; ``mask`` (uint8) is the part of it the seams give to this photo."""
        step = 1 << self.bands
        gap = 3 * step
        full_h, full_w = self._weight[0].shape
        x, y = corner
        h, w = image.shape[:2]
        x0, y0 = max(0, (x - gap) // step * step), max(0, (y - gap) // step * step)
        x1 = min(full_w, -(-(x + w + gap) // step) * step)
        y1 = min(full_h, -(-(y + h + gap) // step) * step)
        pad = (y - y0, y1 - y - h, x - x0, x1 - x - w)
        level = cv2.copyMakeBorder(image, *pad, cv2.BORDER_REFLECT)
        weight = cv2.copyMakeBorder(mask.astype(np.float32) / 255.0, *pad, cv2.BORDER_CONSTANT, value=0)
        for band in range(self.bands + 1):
            if band < self.bands:
                smaller = cv2.pyrDown(level)
                detail = level - cv2.pyrUp(smaller, dstsize=(level.shape[1], level.shape[0]))
            else:
                smaller, detail = None, level
            rows = slice(y0 >> band, (y0 >> band) + level.shape[0])
            cols = slice(x0 >> band, (x0 >> band) + level.shape[1])
            self._sum[band][rows, cols] += detail * weight[..., None]
            self._weight[band][rows, cols] += weight
            if smaller is not None:
                level, weight = smaller, cv2.pyrDown(weight)

    def result(self) -> tuple[np.ndarray, np.ndarray]:
        """The blended picture (float32) and where it has any (bool), at the canvas size."""
        tiny = 1e-5
        covered = self._weight[0] > tiny
        picture = None
        for band in range(self.bands, -1, -1):
            total = self._sum[band]
            total /= (self._weight[band] + tiny)[..., None]
            if picture is not None:
                total += cv2.pyrUp(picture, dstsize=(total.shape[1], total.shape[0]))
            picture = total
            self._sum[band] = self._weight[band] = None  # each band is let go as soon as it is used
        w, h = self.size
        return picture[:h, :w], covered[:h, :w]


# ---------------------------------------------------------------------------
# compose
# ---------------------------------------------------------------------------
def _layout(registration: Registration, scale: float):
    """The projection and the canvas (x, y, width, height on the sphere) for the photos ``scale`` times
    the size of their small copies."""
    warper = _warper(registration.sphere * scale)
    rois = [warper.warpRoi((round(f.size[0] * scale), round(f.size[1] * scale)), f.camera(scale), f.rotation)
            for f in registration.frames]
    x0, y0 = min(r[0] for r in rois), min(r[1] for r in rois)
    x1, y1 = max(r[0] + r[2] for r in rois), max(r[1] + r[3] for r in rois)
    return warper, (x0, y0, x1 - x0, y1 - y0)


def _fitted(registration: Registration, width: int, max_pixels: int):
    """The scale, projection and canvas when the first joined photo is ``width`` pixels wide, made
    smaller when the canvas would pass ``max_pixels``."""
    scale = width / registration.frames[0].size[0]
    warper, canvas = _layout(registration, scale)
    if canvas[2] * canvas[3] > max_pixels:
        scale *= math.sqrt(max_pixels / (canvas[2] * canvas[3])) * 0.999
        warper, canvas = _layout(registration, scale)
    return scale, warper, canvas


def size_at(registration: Registration, width: int, max_pixels: int = MAX_PIXELS) -> tuple[int, int]:
    """About the (width, height) ``compose`` gives when the first joined photo is ``width`` pixels wide:
    the size of a panorama before it is made."""
    _, _, canvas = _fitted(registration, width, max_pixels)
    return canvas[2], canvas[3]


def compose(
    registration: Registration,
    load: Callable[[int], np.ndarray],
    max_pixels: int = MAX_PIXELS,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Panorama:
    """Make the panorama. ``load(index)`` gives a photo (linear uint16) by its position in the list that
    was registered; it is asked once per photo, one at a time, and may give any size of the same picture:
    the result is as large as the photos allow, at most ``max_pixels``. ``progress(done, total)`` is
    called as photos are placed. Raises ``Cancelled`` when ``cancelled()`` turns True."""
    frames = registration.frames
    total = len(frames) + 1
    first = np.asarray(load(frames[0].index))
    scale, warper, canvas = _fitted(registration, first.shape[1], max_pixels)
    blender = _Blender(canvas[2] + 2, canvas[3] + 2)  # the projection may round a pixel past its own box

    for done, frame in enumerate(frames):
        if cancelled is not None and cancelled():
            raise Cancelled()
        photo = first if done == 0 else np.asarray(load(frame.index))
        first = None
        size = (round(frame.size[0] * scale), round(frame.size[1] * scale))
        if (photo.shape[1], photo.shape[0]) != size:
            shrink = size[0] < photo.shape[1]
            photo = cv2.resize(photo, size, interpolation=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC)
        k = frame.camera(scale)
        corner, warped = warper.warp(photo, k, frame.rotation, cv2.INTER_CUBIC, cv2.BORDER_REFLECT)
        _, mask = warper.warp(np.full(photo.shape[:2], 255, np.uint8), k, frame.rotation,
                              cv2.INTER_NEAREST, cv2.BORDER_CONSTANT)
        del photo
        seam = cv2.resize(cv2.dilate(frame.seam, None), (mask.shape[1], mask.shape[0]),
                          interpolation=cv2.INTER_LINEAR)
        mask = cv2.bitwise_and(mask, seam)
        image = warped.astype(np.float32)
        del warped
        _apply_gains(image, frame.gains)
        blender.feed(image, mask, (corner[0] - canvas[0], corner[1] - canvas[1]))
        del image, mask
        if progress is not None:
            progress(done + 1, total)

    if cancelled is not None and cancelled():
        raise Cancelled()
    picture, covered = blender.result()
    np.clip(picture, 0.0, 65535.0, out=picture)
    linear = np.round(picture).astype(np.uint16)
    del picture
    linear[~covered] = 0
    if progress is not None:
        progress(total, total)
    return _trimmed(Panorama(linear, covered.astype(np.uint8) * 255))


def _trimmed(panorama: Panorama) -> Panorama:
    """Without the empty rows and columns around the picture."""
    rows = np.flatnonzero(panorama.mask.any(axis=1))
    cols = np.flatnonzero(panorama.mask.any(axis=0))
    if rows.size == 0:
        raise PanoramaError("These photos could not be lined up.")
    box = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
    return Panorama(np.ascontiguousarray(panorama.linear[box]), np.ascontiguousarray(panorama.mask[box]))


# ---------------------------------------------------------------------------
# Auto crop
# ---------------------------------------------------------------------------
def _largest_rectangle(valid: np.ndarray) -> tuple[int, int, int, int]:
    """(x, y, width, height) of the largest rectangle of True cells: for every row the heights of the
    True columns ending there, and the largest rectangle under that outline (the stack method)."""
    rows, cols = valid.shape
    heights = np.zeros(cols, np.int64)
    best = (0, 0, 0, 0)
    best_area = 0
    for y in range(rows):
        heights = np.where(valid[y], heights + 1, 0)
        if heights.max() * cols <= best_area:
            continue
        stack: list[int] = []
        line = heights.tolist() + [0]
        for x, height in enumerate(line):
            while stack and line[stack[-1]] >= height:
                top = line[stack.pop()]
                left = stack[-1] + 1 if stack else 0
                if top * (x - left) > best_area:
                    best_area = top * (x - left)
                    best = (left, y - top + 1, x - left, top)
            stack.append(x)
    return best


def clean_rectangle(mask: np.ndarray) -> tuple[int, int, int, int]:
    """The auto crop: (x, y, width, height) of the largest upright rectangle inside ``mask`` (non-zero
    where the picture is) that holds no empty pixel. (0, 0, 0, 0) for an empty mask."""
    valid = np.asarray(mask) > 0
    h, w = valid.shape
    step = max(1, -(-max(w, h) // _CROP_SIDE))
    if step > 1:
        # A cell of the small mask counts only when every pixel under it is picture, so the rectangle
        # found there is clean at full size too; it is then let out to the exact edge below.
        ph, pw = -(-h // step) * step, -(-w // step) * step
        padded = np.zeros((ph, pw), bool)
        padded[:h, :w] = valid
        small = padded.reshape(ph // step, step, pw // step, step).all(axis=(1, 3))
    else:
        small = valid
    x, y, rw, rh = _largest_rectangle(small)
    if rw == 0 or rh == 0:
        return (0, 0, 0, 0)
    x0, y0, x1, y1 = x * step, y * step, min(w, (x + rw) * step), min(h, (y + rh) * step)
    grew = step > 1
    while grew:
        grew = False
        if y0 > 0 and valid[y0 - 1, x0:x1].all():
            y0, grew = y0 - 1, True
        if y1 < h and valid[y1, x0:x1].all():
            y1, grew = y1 + 1, True
        if x0 > 0 and valid[y0:y1, x0 - 1].all():
            x0, grew = x0 - 1, True
        if x1 < w and valid[y0:y1, x1].all():
            x1, grew = x1 + 1, True
    return (x0, y0, x1 - x0, y1 - y0)


def cropped(panorama: Panorama, rectangle: tuple[int, int, int, int] | None = None) -> np.ndarray:
    """The panorama's picture cut to ``rectangle``, by default its clean rectangle."""
    x, y, w, h = rectangle if rectangle is not None else clean_rectangle(panorama.mask)
    return np.ascontiguousarray(panorama.linear[y:y + h, x:x + w])
