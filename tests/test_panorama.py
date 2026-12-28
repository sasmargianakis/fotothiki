"""Panorama: made-up scenes cut into overlapping photos by a camera that turns, then joined again."""

from __future__ import annotations

import dataclasses
import math

import cv2
import numpy as np
import pytest

from fotothiki.core import panorama

FOCAL = 700.0
FRAME = (640, 480)


def scene(seed: int = 1, w: int = 2000, h: int = 900) -> np.ndarray:
    """A flat, rough wall full of shapes of many sizes over a soft gradient, linear uint16, never near
    white or black: plenty of points to match."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    base = 0.35 + 0.15 * np.sin(x / 310.0 + seed) * np.cos(y / 270.0)
    img = np.stack([base, base * 0.9 + 0.03, base * 0.8 + 0.06], axis=-1)
    for _ in range(700):
        colour = tuple(float(c) for c in rng.uniform(0.12, 0.62, 3))
        cx, cy = int(rng.integers(0, w)), int(rng.integers(0, h))
        size = int(rng.integers(4, 60))
        if rng.random() < 0.5:
            cv2.circle(img, (cx, cy), size // 2, colour, -1, cv2.LINE_AA)
        else:
            cv2.rectangle(img, (cx, cy), (cx + size, cy + int(size * rng.uniform(0.4, 1.6))), colour, -1)
    img = cv2.GaussianBlur(img, (0, 0), 0.8)
    for grain, strength in ((1.5, 0.05), (4.0, 0.05), (12.0, 0.04)):  # rough surfaces, as real things have
        noise = cv2.GaussianBlur(rng.standard_normal((h, w)).astype(np.float32), (0, 0), grain)
        img += (noise / noise.std() * strength)[..., None]
    return np.round(np.clip(img, 0.03, 0.68) * 65535.0).astype(np.uint16)


def turn(yaw: float, pitch: float = 0.0, roll: float = 0.0) -> np.ndarray:
    """The camera turned ``yaw`` degrees to the right, ``pitch`` up and ``roll`` about its own axis."""
    a, b, c = (math.radians(v) for v in (yaw, pitch, roll))
    ry = np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
    rx = np.array([[1, 0, 0], [0, math.cos(b), -math.sin(b)], [0, math.sin(b), math.cos(b)]])
    rz = np.array([[math.cos(c), -math.sin(c), 0], [math.sin(c), math.cos(c), 0], [0, 0, 1]])
    return ry @ rx @ rz


def photo(wall: np.ndarray, rotation: np.ndarray, exposure: float = 1.0, size=FRAME, focal: float = FOCAL) -> np.ndarray:
    """What a camera standing ``FOCAL`` pixels in front of the wall's middle sees when turned by ``rotation``."""
    h, w = wall.shape[:2]
    k_wall = np.array([[FOCAL, 0, w / 2], [0, FOCAL, h / 2], [0, 0, 1]])
    k = np.array([[focal, 0, size[0] / 2], [0, focal, size[1] / 2], [0, 0, 1]])
    to_photo = k @ rotation.T @ np.linalg.inv(k_wall)
    seen = cv2.warpPerspective(wall.astype(np.float32), to_photo, size, flags=cv2.INTER_LINEAR)
    return np.round(np.clip(seen * exposure, 0, 65535)).astype(np.uint16)


TURNS = (turn(-24, 1.5, 1.0), turn(0, -1.0, -0.5), turn(24, 0.5, 0.8))


@pytest.fixture(scope="module")
def wall():
    return scene()


@pytest.fixture(scope="module")
def photos(wall):
    return [photo(wall, t) for t in TURNS]


@pytest.fixture(scope="module")
def registration(photos):
    return panorama.register(photos)


def angle_between(a: np.ndarray, b: np.ndarray) -> float:
    cos = (np.trace(a.T @ b) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, float(cos)))))


# ---- register ------------------------------------------------------------------------------------
def test_the_cameras_are_found_as_they_were_turned(registration):
    assert registration.used == (0, 1, 2) and registration.left_out == ()
    for frame in registration.frames:
        assert frame.focal == pytest.approx(FOCAL, rel=0.03)
    found = [f.rotation.astype(np.float64) for f in registration.frames]
    for i, j in ((0, 1), (1, 2), (0, 2)):
        asked = angle_between(TURNS[i], TURNS[j])
        assert angle_between(found[i], found[j]) == pytest.approx(asked, rel=0.02)


def test_photos_with_the_same_exposure_keep_their_values(registration):
    for frame in registration.frames:
        assert frame.gains == pytest.approx((1.0, 1.0, 1.0), abs=0.02)


def test_a_photo_of_something_else_is_left_out(photos):
    stranger = photo(scene(seed=7), turn(5))
    found = panorama.register([photos[0], stranger, photos[1], photos[2]])
    assert found.left_out == (1,)
    assert found.used == (0, 2, 3)
    assert panorama.compose(found, lambda i: [photos[0], stranger, photos[1], photos[2]][i]).size[0] > 1000


def test_photos_that_share_nothing_are_refused(photos):
    with pytest.raises(panorama.PanoramaError) as refused:
        panorama.register([photos[0], photo(scene(seed=7), turn(5))])
    assert refused.value.left_out == (0, 1)


def test_one_photo_is_no_panorama(photos):
    with pytest.raises(panorama.PanoramaError):
        panorama.register(photos[:1])


def test_register_stops_when_cancelled(photos):
    with pytest.raises(panorama.Cancelled):
        panorama.register(photos, cancelled=lambda: True)


# ---- compose -------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def joined(registration, photos):
    return panorama.compose(registration, lambda i: photos[i])


def test_the_panorama_is_wider_than_its_photos_and_its_crop_is_clean(joined):
    w, h = joined.size
    assert w > 1.7 * FRAME[0] and 0.8 * FRAME[1] < h < 1.4 * FRAME[1]
    assert joined.linear.dtype == np.uint16 and joined.mask.shape == (h, w)
    assert joined.mask[0].any() and joined.mask[-1].any() and joined.mask[:, 0].any() and joined.mask[:, -1].any()
    assert not joined.mask.all()  # the corners are empty: the photos were turned
    x, y, cw, ch = panorama.clean_rectangle(joined.mask)
    assert joined.mask[y:y + ch, x:x + cw].all()
    assert cw * ch > 0.6 * w * h
    picture = panorama.cropped(joined)
    assert picture.shape == (ch, cw, 3) and picture.min() > 0


def place_of(part: np.ndarray, whole: np.ndarray) -> tuple[int, int]:
    """Where the middle of ``part`` lies in ``whole``: the top-left corner ``part`` would have there."""
    h, w = part.shape[:2]
    patch = part[h // 2 - 60:h // 2 + 60, w // 2 - 60:w // 2 + 60, 1].astype(np.float32)
    scores = cv2.matchTemplate(whole[..., 1].astype(np.float32), patch, cv2.TM_SQDIFF)
    _, _, (px, py), _ = cv2.minMaxLoc(scores)
    return px - (w // 2 - 60), py - (h // 2 - 60)


def test_every_photo_is_in_the_panorama_where_it_belongs(registration, photos, joined):
    """Each photo laid on the sphere alone is the same picture as its part of the panorama: the photos
    come from one wall, so wherever two were blended they agreed."""
    for frame in registration.frames:
        alone = panorama.compose(dataclasses.replace(registration, frames=(frame,)), lambda i: photos[i])
        x, y = place_of(alone.linear, joined.linear)
        h, w = alone.mask.shape
        assert 0 <= x and 0 <= y and x + w <= joined.size[0] and y + h <= joined.size[1]
        inside = cv2.erode(alone.mask, np.ones((9, 9), np.uint8)) > 0
        there = joined.linear[y:y + h, x:x + w].astype(np.float64)
        apart = np.abs(there - alone.linear)[inside]
        assert apart.mean() < 0.01 * 65535


def test_photos_taken_brighter_and_darker_are_evened_out(wall):
    exposures = (0.7, 1.0, 1.4)
    even = [photo(wall, t) for t in TURNS]
    uneven = [photo(wall, t, e) for t, e in zip(TURNS, exposures)]
    found = panorama.register(uneven)
    gains = np.array([f.gains for f in found.frames])
    assert gains[0] / gains[1] == pytest.approx(np.full(3, 1.0 / 0.7), rel=0.04)
    assert gains[2] / gains[1] == pytest.approx(np.full(3, 1.0 / 1.4), rel=0.04)
    assert gains.min() < 1.0 < gains.max()  # some up and some down, not all one way
    # the same layout with the evenly exposed photos, left as they are, is what it should look like
    plain = dataclasses.replace(found, frames=tuple(dataclasses.replace(f, gains=(1.0, 1.0, 1.0)) for f in found.frames))
    a = panorama.cropped(panorama.compose(plain, lambda i: even[i]))
    b = panorama.cropped(panorama.compose(found, lambda i: uneven[i]))
    ratio = cv2.blur(b.astype(np.float32), (25, 25)) / cv2.blur(a.astype(np.float32), (25, 25))
    assert ratio.std() / ratio.mean() < 0.02  # one brightness all over, whatever it is


def test_the_preview_and_the_full_size_are_the_same_picture(wall):
    large = [photo(wall, t, size=(1280, 960), focal=2 * FOCAL) for t in TURNS]
    small = [cv2.resize(p, FRAME, interpolation=cv2.INTER_AREA) for p in large]
    found = panorama.register(small)
    preview = panorama.compose(found, lambda i: small[i])
    full = panorama.compose(found, lambda i: large[i])
    assert full.size[0] == pytest.approx(2 * preview.size[0], abs=4)
    assert full.size[1] == pytest.approx(2 * preview.size[1], abs=4)
    px, py, pw, ph = panorama.clean_rectangle(preview.mask)
    fx, fy, fw, fh = panorama.clean_rectangle(full.mask)
    assert (fx, fy, fw, fh) == pytest.approx((2 * px, 2 * py, 2 * pw, 2 * ph), abs=12)
    # the same things at the same places: compared a little blurred, as the fine grain is resampled differently
    shrunk = cv2.resize(full.linear, preview.size, interpolation=cv2.INTER_AREA)
    apart = np.abs(cv2.blur(shrunk.astype(np.float32), (7, 7)) - cv2.blur(preview.linear.astype(np.float32), (7, 7)))
    assert apart[py:py + ph, px:px + pw].mean() < 0.01 * 65535


def test_a_panorama_is_made_no_larger_than_asked(registration, photos):
    small = panorama.compose(registration, lambda i: photos[i], max_pixels=150_000)
    assert small.size[0] * small.size[1] <= 150_000
    assert small.size[0] / small.size[1] == pytest.approx(2.2, abs=0.5)


def test_compose_reports_each_photo_and_stops_when_cancelled(registration, photos):
    steps = []
    panorama.compose(registration, lambda i: photos[i], progress=lambda done, total: steps.append((done, total)))
    assert steps == [(1, 4), (2, 4), (3, 4), (4, 4)]
    asked = []

    def load(i):
        asked.append(i)
        return photos[i]

    with pytest.raises(panorama.Cancelled):
        panorama.compose(registration, load, cancelled=lambda: len(asked) >= 2)
    assert asked == [0, 1]  # each photo is asked for once, and none after the cancel


# ---- brightness ----------------------------------------------------------------------------------
def test_a_darkened_photo_keeps_its_whites():
    values = np.array([[[6553.5] * 3, [32767.0] * 3, [62258.0] * 3, [65535.0] * 3]], np.float32)
    panorama._apply_gains(values, (0.7, 0.7, 0.7))
    assert values[0, 0, 0] == pytest.approx(0.7 * 6553.5, rel=1e-4)
    assert values[0, 1, 0] == pytest.approx(0.7 * 32767.0, rel=1e-4)
    assert values[0, 2, 0] == pytest.approx(0.7 * 62258.0, rel=1e-3)  # 95 % of white: still the whole factor
    assert values[0, 3, 0] == pytest.approx(65535.0)                  # white stays white
    ramp = np.linspace(0, 65535, 500, dtype=np.float32).reshape(1, -1, 1).repeat(3, axis=2)
    panorama._apply_gains(ramp, (0.6, 0.8, 1.0))
    assert (np.diff(ramp[0], axis=0) >= 0).all()  # brighter in, brighter out


def test_a_brightened_photo_is_simply_multiplied():
    values = np.full((2, 2, 3), 1000.0, np.float32)
    panorama._apply_gains(values, (1.5, 1.2, 1.0))
    assert values[0, 0].tolist() == pytest.approx([1500.0, 1200.0, 1000.0])


# ---- blending ------------------------------------------------------------------------------------
def test_two_halves_of_one_picture_blend_back_into_it(wall):
    picture = wall[:400, :600].astype(np.float32)
    left = np.zeros((400, 600), np.uint8)
    left[:, :300] = 255
    blender = panorama._Blender(600, 400)
    blender.feed(picture, left, (0, 0))
    blender.feed(picture[:, 200:], 255 - left[:, 200:], (200, 0))
    result, covered = blender.result()
    assert covered.all()
    assert np.abs(result - picture).max() < 2.0


def test_a_step_in_brightness_is_spread_out_not_left_as_a_line():
    flat = np.full((300, 800, 3), 20000.0, np.float32)
    left = np.zeros((300, 800), np.uint8)
    left[:, :400] = 255
    blender = panorama._Blender(800, 300)
    blender.feed(flat, left, (0, 0))
    blender.feed(flat * 1.1, 255 - left, (0, 0))
    result, _ = blender.result()
    row = result[150, :, 0]
    assert row[5] == pytest.approx(20000.0, rel=0.01) and row[-5] == pytest.approx(22000.0, rel=0.01)
    assert np.abs(np.diff(row)).max() < 0.25 * 2000.0  # no single pixel carries the step


# ---- auto crop -----------------------------------------------------------------------------------
def brute_force_area(valid: np.ndarray) -> int:
    best = 0
    rows, cols = valid.shape
    for y0 in range(rows):
        for y1 in range(y0 + 1, rows + 1):
            run = 0
            for x in range(cols):
                run = run + 1 if valid[y0:y1, x].all() else 0
                best = max(best, run * (y1 - y0))
    return best


def test_the_clean_rectangle_is_the_largest_there_is():
    rng = np.random.default_rng(5)
    for _ in range(40):
        valid = rng.random((11, 13)) > 0.2
        x, y, w, h = panorama.clean_rectangle(valid.astype(np.uint8) * 255)
        assert w * h == brute_force_area(valid)
        assert w == 0 or valid[y:y + h, x:x + w].all()


def test_a_full_mask_is_kept_whole_and_an_empty_one_gives_nothing():
    assert panorama.clean_rectangle(np.full((30, 50), 255, np.uint8)) == (0, 0, 50, 30)
    assert panorama.clean_rectangle(np.zeros((30, 50), np.uint8)) == (0, 0, 0, 0)


def test_the_clean_rectangle_of_a_large_bowed_picture_reaches_its_edges():
    """A large mask is searched small and then fitted: the answer has no empty pixel, and no side can be
    moved out by one more row or column."""
    h, w = 1500, 4100
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    top = 90 + 60 * np.sin(x / 600.0)
    bottom = h - 110 - 70 * np.cos(x / 450.0)
    left = 70 + 50 * np.sin(y / 300.0)
    right = w - 85 - 40 * np.cos(y / 260.0)
    valid = (y > top) & (y < bottom) & (x > left) & (x < right)
    cx, cy, cw, ch = panorama.clean_rectangle(valid.astype(np.uint8) * 255)
    assert valid[cy:cy + ch, cx:cx + cw].all()
    assert cw * ch > 0.75 * valid.sum()
    assert not valid[cy - 1, cx:cx + cw].all() and not valid[cy + ch, cx:cx + cw].all()
    assert not valid[cy:cy + ch, cx - 1].all() and not valid[cy:cy + ch, cx + cw].all()
