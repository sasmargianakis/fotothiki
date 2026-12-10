"""Auto straighten: the measurement on made-up scenes with a known tilt."""

from __future__ import annotations

import math

import numpy as np
import pytest

from fotothiki.core import crop as cropmod
from fotothiki.core import straighten


def sea_scene(tilt: float, w: int = 1200, h: int = 800, horizon: float = 0.45, seed: int = 1) -> np.ndarray:
    """Sky over sea, the horizon turned clockwise by ``tilt`` degrees (its right end lower when > 0),
    with clouds, ripples and noise so it is not too easy."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    t = math.radians(tilt)
    cx, cy = w / 2, h * horizon
    # signed distance below the horizon line through (cx, cy) with direction (cos t, sin t)
    s = -(x - cx) * math.sin(t) + (y - cy) * math.cos(t)
    along = (x - cx) * math.cos(t) + (y - cy) * math.sin(t)
    sky = 0.75 + 0.1 * np.sin(x / 90.0 + y / 60.0) * np.cos(y / 37.0)      # soft clouds
    sea = 0.32 + 0.05 * np.sin(along / 7.0 + rng.uniform(0, 6)) * np.sin(s / 3.0)  # ripples along the waves
    grey = np.where(s < 0, sky, sea) + rng.normal(0, 0.02, (h, w))
    rgb = np.stack([grey * 0.8, grey * 0.9, np.minimum(1, grey * 1.2)], axis=-1)
    return (np.clip(rgb, 0, 1) * 255).astype(np.uint8)


def uprights_scene(tilt: float, w: int = 900, h: int = 1200, seed: int = 2) -> np.ndarray:
    """No horizon: a wall of tall upright bars (a building), turned clockwise by ``tilt`` degrees."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    t = math.radians(tilt)
    cx, cy = w / 2, h / 2
    across = (x - cx) * math.cos(t) + (y - cy) * math.sin(t)
    grey = np.where((np.floor(across / 110.0) % 2) == 0, 0.7, 0.35) + rng.normal(0, 0.02, (h, w))
    return (np.clip(np.stack([grey] * 3, axis=-1), 0, 1) * 255).astype(np.uint8)


@pytest.mark.parametrize("tilt", [-6.0, -2.3, -0.4, 0.0, 1.7, 4.0, 8.5])
def test_horizon_tilt_is_measured(tilt):
    m = straighten.measure(sea_scene(tilt))
    assert m.source == "horizon"
    assert m.angle == pytest.approx(-tilt, abs=0.15)


def test_horizon_off_the_middle_and_partly_hidden():
    rgb = sea_scene(3.0, horizon=0.25)
    rgb[300:, 500:700] = 20  # a kayak's bow in front of the horizon, cutting it in two... below it here
    rgb[150:260, 520:680] = 30  # ...and a paddler hiding a sixth of it
    m = straighten.measure(rgb)
    assert m.source == "horizon"
    assert m.angle == pytest.approx(-3.0, abs=0.2)


def test_the_angle_undoes_the_apps_own_straighten():
    """Turn a level scene with the app's straighten, then measure: the answer turns it back."""
    level = sea_scene(0.0)
    h, w = level.shape[:2]
    for angle in (3.0, -4.5):
        settings = cropmod.with_angle(cropmod.CropSettings(), angle, (w, h))
        turned = cropmod.apply(level, settings)
        m = straighten.measure(turned)
        assert m.source == "horizon"
        assert m.angle == pytest.approx(-angle, abs=0.2)


@pytest.mark.parametrize("tilt", [-3.0, 2.0])
def test_upright_lines_when_there_is_no_horizon(tilt):
    m = straighten.measure(uprights_scene(tilt))
    assert m.source == "lines"
    assert m.angle == pytest.approx(-tilt, abs=0.2)
    assert len(m.lines) >= 2


def test_noise_is_not_sure():
    rng = np.random.default_rng(3)
    m = straighten.measure((rng.random((600, 900, 3)) * 255).astype(np.uint8))
    assert m == straighten.NOT_SURE
    assert not m.found


def test_a_big_tilt_is_left_alone():
    assert not straighten.measure(sea_scene(20.0)).found


def test_tiny_and_flat_pictures_are_not_sure():
    assert not straighten.measure(np.zeros((20, 30, 3), np.uint8)).found
    assert not straighten.measure(np.full((400, 600, 3), 128, np.uint8)).found


def test_line_is_given_in_fractions_of_the_photo():
    m = straighten.measure(sea_scene(2.0))
    (x0, y0, x1, y1), = m.lines
    assert 0 <= x0 < 0.1 and 0.9 < x1 <= 1
    assert y0 == pytest.approx(0.45 - 0.5 * 1200 / 800 * math.tan(math.radians(2.0)), abs=0.02)
    assert y1 > y0  # the right end is lower, as in the picture


def test_float_input_and_big_pictures_work():
    rgb = sea_scene(-1.5, w=2400, h=1600).astype(np.float32) / 255.0
    assert straighten.measure(rgb).angle == pytest.approx(1.5, abs=0.15)


def test_measure_photo_reads_the_preview_and_applies_turns(tmp_path):
    from PIL import Image

    path = tmp_path / "sea.jpg"
    Image.fromarray(sea_scene(2.5)).save(path, quality=92)
    assert straighten.measure_photo(path).angle == pytest.approx(-2.5, abs=0.2)
    # mirrored, the tilt goes the other way
    assert straighten.measure_photo(path, flip=True).angle == pytest.approx(2.5, abs=0.2)
    # a quarter turn makes the horizon upright: measured from the upright family, or not at all
    turned = straighten.measure_photo(path, turns=1)
    assert turned.source != "horizon"
