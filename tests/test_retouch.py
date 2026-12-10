"""Spot removal maths: Clone, Heal, the Remove fill, choosing a source, Visualize spots."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pytest

from fotothiki.core import retouch as R
from fotothiki.core.develop import EditSettings
from fotothiki.core.retouch import Spot

W, H = 400, 300


def noise(seed: int = 0, level: int = 20000, spread: int = 2500, size: tuple[int, int] = (W, H)) -> np.ndarray:
    """A textured grey photo (linear 16-bit)."""
    rng = np.random.default_rng(seed)
    grey = rng.normal(level, spread, (size[1], size[0], 1))
    return np.clip(grey + rng.normal(0, spread / 4, (size[1], size[0], 3)), 0, 65535).astype(np.uint16)


def with_blob(img: np.ndarray, cx: int, cy: int, r: int, value: int = 1500) -> np.ndarray:
    out = img.copy()
    yy, xx = np.mgrid[0:img.shape[0], 0:img.shape[1]]
    out[(xx - cx) ** 2 + (yy - cy) ** 2 <= r * r] = value
    return out


def disc(img: np.ndarray, cx: int, cy: int, r: int) -> np.ndarray:
    yy, xx = np.mgrid[0:img.shape[0], 0:img.shape[1]]
    return img[(xx - cx) ** 2 + (yy - cy) ** 2 <= r * r]


def spot_at(cx: float, cy: float, radius_px: float, **fields) -> Spot:
    return Spot(points=((cx / W, cy / H),), radius=radius_px / W, **fields)


# ---- data -------------------------------------------------------------------------------------------
def test_spots_survive_the_sidecar_round_trip():
    img = with_blob(noise(), 300, 100, 10)
    heal = spot_at(300, 100, 16, tool=R.HEAL, source=(-0.2, 0.1), feather=0.5)
    remove = spot_at(100, 200, 14, tool=R.REMOVE)
    remove = replace(remove, fill=R.make_fill(img, remove, seed=3))
    settings = EditSettings(exposure=0.5, spots=(heal, remove))
    saved = EditSettings.from_dict(settings.to_dict())  # positions are written with five decimals
    again = EditSettings.from_dict(json.loads(json.dumps(saved.to_dict())))
    assert again == saved and again.spots[1].fill.seed == 3 and again.exposure == 0.5
    assert again.spots[0].points[0] == pytest.approx(heal.points[0], abs=1e-5)
    assert again.spots[1].fill.data == remove.fill.data
    assert np.abs(R.apply(img, again.spots).astype(int) - R.apply(img, settings.spots).astype(int)).max() < 700
    assert not settings.is_default() and EditSettings(spots=(heal,)).tone_is_default()
    assert EditSettings(spots=(heal,)).with_tone(EditSettings(contrast=10)) == EditSettings(contrast=10, spots=(heal,))


def test_unusable_saved_spots_are_dropped_or_clamped():
    data = [
        {"tool": "heal", "points": [[0.5, 0.5]], "radius": 9, "feather": -3, "source": [5, "x"]},
        {"tool": "magic", "points": [[0.5, 0.5]]},
        {"tool": "clone", "points": []},
        {"tool": "remove", "points": [[2, -1], "nonsense"], "fill": {"x0": 0, "y0": 0, "cell": 0.01, "cols": 2,
                                                                    "rows": 2, "data": "not base64!"}},
        "nonsense",
    ]
    spots = R.spots_from(data)
    assert [s.tool for s in spots] == ["heal", "remove"]
    assert spots[0].radius == R.RADIUS_MAX and spots[0].feather == 0.0 and spots[0].source is None
    assert spots[1].points == ((1.0, 0.0),)
    assert not spots[1].fill.offsets().any()  # broken data: the spot copies nothing
    img = noise()
    assert np.array_equal(R.apply(img, spots), img)  # and neither spot changes the photo
    assert R.spots_from("nonsense") == ()


def test_size_slider_and_radius():
    assert Spot(radius=R.radius_for(60)).size == 60
    assert R.radius_for(500) == R.RADIUS_MAX and R.radius_for(-1) == R.RADIUS_MIN


# ---- strokes ------------------------------------------------------------------------------------------
def test_simplify_thins_a_stroke_and_keeps_its_ends():
    stroke = [(float(x), 10.0) for x in range(0, 101)]
    kept = R.simplify(stroke, 10)
    assert kept[0] == (0.0, 10.0) and kept[-1] == (100.0, 10.0) and len(kept) == 11
    long = R.simplify([(float(x), 0.0) for x in range(5000)], 1)
    assert len(long) == R.MAX_POINTS and long[0] == (0.0, 0.0) and long[-1] == (4999.0, 0.0)
    assert R.simplify([(3.0, 4.0)], 5) == [(3.0, 4.0)] and R.simplify([], 5) == []


def test_contains_follows_the_stroke_and_its_source():
    spot = Spot(points=((0.25, 0.5), (0.5, 0.5)), radius=10 / W, source=(0.25, 0.0))
    assert R.contains(spot, 150, 150, (W, H)) and R.contains(spot, 150, 158, (W, H))
    assert not R.contains(spot, 150, 162, (W, H)) and not R.contains(spot, 215, 150, (W, H))
    assert R.contains(spot, 250, 150, (W, H), source=True) and not R.contains(spot, 120, 150, (W, H), source=True)


def test_moving_a_spot_keeps_it_inside_the_photo():
    spot = Spot(points=((0.2, 0.5), (0.4, 0.6)), source=(0.3, 0.0))
    assert R.moved(spot, 0.1, -0.1).points == ((0.3, 0.4), (0.5, 0.5))
    assert R.moved(spot, 5.0, 5.0).points == ((0.8, 0.9), (1.0, 1.0))
    assert R.moved(spot, -5.0, -5.0).points == ((0.0, 0.0), (0.2, 0.1))
    assert R.moved(spot, 0.1, 0.1).source == (0.3, 0.0)


# ---- clone and heal -----------------------------------------------------------------------------------
def test_without_spots_nothing_is_copied():
    img = noise()
    assert R.apply(img, ()) is img


def test_clone_copies_the_source_exactly():
    img = noise()
    before = img.copy()
    spot = spot_at(100, 150, 20, tool=R.CLONE, source=(120 / W, -40 / H), feather=0.0)
    out = R.apply(img, (spot,))
    assert np.array_equal(img, before)  # the input is left alone
    yy, xx = np.mgrid[0:H, 0:W]
    inside = (xx + 0.5 - 100) ** 2 + (yy + 0.5 - 150) ** 2 < 18 ** 2
    outside = (xx + 0.5 - 100) ** 2 + (yy + 0.5 - 150) ** 2 > 21 ** 2
    shifted = np.roll(img, (40, -120), axis=(0, 1))
    assert np.abs(out[inside].astype(int) - shifted[inside].astype(int)).max() <= 1  # one code of rounding
    assert np.array_equal(out[outside], img[outside])


def test_feather_fades_the_edge():
    img = np.full((H, W, 3), 10000, np.uint16)
    img[:, 200:] = 40000
    hard = R.apply(img, (spot_at(100, 150, 30, tool=R.CLONE, source=(0.4, 0.0), feather=0.0),))
    soft = R.apply(img, (spot_at(100, 150, 30, tool=R.CLONE, source=(0.4, 0.0), feather=1.0),))
    assert hard[150, 100, 0] == 40000 and soft[150, 100, 0] > 39500  # the middle is all source
    assert hard[150, 125, 0] > 39000 and 10500 < soft[150, 125, 0] < 30000  # 25 of 30 px out
    assert soft[150, 125, 0] < soft[150, 115, 0] < soft[150, 105, 0]


def test_heal_takes_the_texture_but_keeps_the_local_light():
    img = noise(spread=1500)
    img[:, 200:] = np.clip(img[:, 200:].astype(int) + 20000, 0, 65535).astype(np.uint16)  # a brighter right half
    img = with_blob(img, 100, 150, 9)
    target = spot_at(100, 150, 18, source=(0.5, 0.0))
    cloned = R.apply(img, (replace(target, tool=R.CLONE),))
    healed = R.apply(img, (replace(target, tool=R.HEAL),))
    around = float(np.median(img[100:200, 20:80]))
    assert abs(float(np.median(disc(cloned, 100, 150, 9))) - around) > 15000  # a bright patch
    assert abs(float(np.median(disc(healed, 100, 150, 9))) - around) < 1500   # the blob is gone, the light fits
    assert disc(healed, 100, 150, 9).std() > 700                              # and it is texture, not a smear


def test_a_source_beyond_the_edge_repeats_the_edge():
    img = noise()
    out = R.apply(img, (spot_at(380, 150, 15, tool=R.CLONE, source=(0.2, 0.0), feather=0.0),))
    assert out.shape == img.shape and np.array_equal(out[150, 370:390], np.repeat(img[150, 399:400], 20, axis=0))


def test_a_spot_looks_the_same_at_any_decode_size():
    small = with_blob(noise(spread=1200), 300, 100, 8)
    big = np.repeat(np.repeat(small, 2, axis=0), 2, axis=1)
    heal = spot_at(300, 100, 16, tool=R.HEAL, source=(-0.2, 0.2))
    remove = spot_at(300, 100, 16, tool=R.REMOVE)
    remove = replace(remove, fill=R.make_fill(small, remove))
    for spot in (heal, remove):
        a = R.apply(small, (spot,)).astype(float)
        b = R.apply(big, (spot,)).astype(float).reshape(H, 2, W, 2, 3).mean(axis=(1, 3))
        assert np.abs(a - b)[70:130, 270:330].mean() < 350, spot.tool  # texture spread is 1200


# ---- choosing a source ---------------------------------------------------------------------------------
def test_auto_source_stays_on_the_same_surface_and_inside_the_photo():
    img = noise(level=12000, spread=800)
    img[:, 200:] = noise(1, level=30000, spread=4000)[:, 200:]  # another surface on the right
    spot = spot_at(150, 150, 20)
    dx, dy = R.auto_source(img, spot)
    sx, sy = 150 + dx * W, 150 + dy * H
    assert 20 <= sx <= 180 and 20 <= sy <= H - 20          # in the left surface, whole
    assert abs(sx - 150) >= 40 or abs(sy - 150) >= 40      # and clear of the stroke itself
    assert R.auto_source(img, spot) == (dx, dy)            # the same answer every time


def test_auto_source_copes_with_no_room():
    tiny = noise(size=(30, 20))
    dx, dy = R.auto_source(tiny, Spot(points=((0.5, 0.5),), radius=0.3))
    assert (dx, dy) != (0.0, 0.0)


# ---- remove -------------------------------------------------------------------------------------------
def test_remove_fills_a_blob_with_its_surroundings():
    clean = noise(spread=2000)
    img = with_blob(clean, 300, 100, 10)
    spot = spot_at(300, 100, 18, tool=R.REMOVE)
    fill = R.make_fill(img, spot)
    assert fill is not None and fill.offsets().any()
    out = R.apply(img, (replace(spot, fill=fill),))
    filled = disc(out, 300, 100, 10).astype(float)
    assert abs(filled.mean() - 20000) < 1200 and filled.min() > 8000  # no trace of the dark blob
    assert filled.std() > 1000                                         # texture, not a flat patch
    yy, xx = np.mgrid[0:H, 0:W]
    far = (xx - 300) ** 2 + (yy - 100) ** 2 > 20 ** 2
    assert np.array_equal(out[far], img[far])


def test_remove_keeps_to_the_surface_it_is_on():
    img = noise(level=9000, spread=600)
    img[:, 200:] = noise(1, level=36000, spread=3000)[:, 200:]
    img = with_blob(img, 120, 150, 10, value=60000)
    spot = spot_at(120, 150, 18, tool=R.REMOVE)
    out = R.apply(img, (replace(spot, fill=R.make_fill(img, spot)),))
    assert disc(out, 120, 150, 10).max() < 16000  # nothing of the bright surface 60 px away, nor of the blob


def test_the_fill_is_repeatable_and_another_seed_differs():
    img = with_blob(noise(), 200, 150, 12)
    spot = spot_at(200, 150, 20, tool=R.REMOVE)
    first = R.make_fill(img, spot, seed=0)
    assert R.make_fill(img, spot, seed=0) == first
    assert R.make_fill(img, spot, seed=1).data != first.data


def test_no_fill_when_there_is_nothing_to_copy_from():
    assert R.make_fill(noise(size=(20, 14)), Spot(tool=R.REMOVE, points=((0.5, 0.5),), radius=0.05)) is None
    img = noise()
    spot = Spot(tool=R.REMOVE, points=((0.5, 0.5),), radius=0.05)  # never filled
    assert np.array_equal(R.apply(img, (spot,)), img)


# ---- the live working copy ------------------------------------------------------------------------------
def test_the_working_copy_matches_a_fresh_apply_after_every_change():
    img = with_blob(with_blob(noise(), 300, 100, 8), 100, 200, 8)
    base = img.copy()
    a = spot_at(300, 100, 14, tool=R.HEAL, source=(-0.2, 0.1))
    b = spot_at(100, 200, 14, tool=R.CLONE, source=(0.2, -0.1))
    c = spot_at(310, 105, 10, tool=R.HEAL, source=(0.0, 0.3))  # overlaps the first
    live = R.Retouched(img)
    assert live.image(()) is img
    for spots in ((a,), (a, b), (a, b, c), (replace(a, source=(-0.3, 0.1)), b, c), (b, c), (c,), (), (a, c)):
        assert np.array_equal(live.image(spots), R.apply(img, spots)), spots
        assert np.array_equal(img, base)
    assert live.image(()) is img


# ---- visualize ------------------------------------------------------------------------------------------
def test_visualize_makes_small_things_stand_out():
    rgb = np.full((120, 160, 3), 128, np.uint8)
    rgb[:, :80] = 120            # a soft step
    rgb[58:62, 118:122] = 96     # a speck of dust
    low = R.visualize(rgb, 1)
    high = R.visualize(rgb, 100)
    assert set(np.unique(high)) <= {0, 255} and high.shape == rgb.shape
    assert high[60, 120, 0] == 255 and high[20, 140, 0] == 0
    assert low[60, 120, 0] == 0 or low.sum() < high.sum()
    assert high.sum() >= low.sum()


@pytest.mark.parametrize("tool", R.TOOLS)
def test_every_tool_is_a_known_name(tool):
    assert Spot.from_dict({"tool": tool, "points": [[0.5, 0.5]]}).tool == tool
