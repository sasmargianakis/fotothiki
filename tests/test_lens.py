"""Lens correction: settings, the maths on a synthetic fisheye, and the point mappings."""

import math

import numpy as np
import pytest

from fotothiki.core import lens

ON = lens.LensSettings(on=True, amount=100, trim=True)


def test_defaults_and_round_trip():
    assert lens.LensSettings().is_default() and not lens.LensSettings().active()
    s = lens.LensSettings(on=True, amount=60, trim=False)
    assert lens.LensSettings.from_dict(s.to_dict()) == s
    assert s.active() and not lens.LensSettings(on=True, amount=0).active()
    assert not lens.LensSettings(on=False, amount=80).active()


@pytest.mark.parametrize("data", [None, "x", 5, [], {"on": "yes", "amount": "abc", "trim": 0},
                                  {"amount": float("nan")}, {"amount": 900}, {"amount": -4}])
def test_tolerant_loading(data):
    got = lens.LensSettings.from_dict(data)
    assert 0 <= got.amount <= 100 and got.on is False
    if isinstance(data, dict) and data.get("amount") == 900:
        assert got.amount == 100
    if isinstance(data, dict) and data.get("amount") == -4:
        assert got.amount == 0


SU_LINE = 150.0  # the vertical scene line, in pixels of the scene plane (distance f from the camera)


def _fisheye_line(w=480, h=360, f35=16.0):
    """A photo of a straight vertical line, as a stereographic fisheye records it."""
    f = lens.focal_px((w, h), f35)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    dx, dy = xx + 0.5 - w / 2, yy + 0.5 - h / 2
    r_d = np.hypot(dx, dy)
    r_u = f * np.tan(2.0 * np.arctan(r_d / (2.0 * f)))  # the scene radius seen at fisheye radius r_d
    k = r_u / np.maximum(r_d, 1e-9)
    su = dx * k
    img = np.where(np.abs(su - SU_LINE) < 1.5, 60000, 4000).astype(np.uint16)
    return np.dstack([img] * 3)


def _line_xs(image, rows):
    """x of the line's centre on each row (the bright pixels' mean)."""
    out = []
    for r in rows:
        xs = np.nonzero(image[r, :, 0] > 30000)[0]
        assert len(xs), f"no line on row {r}"
        out.append(xs.mean())
    return out


def test_correct_makes_a_bent_line_straight():
    photo = _fisheye_line()
    h = photo.shape[0]
    rows = range(int(h * 0.15), int(h * 0.85), 12)
    raw = _line_xs(photo, rows)
    assert max(raw) - min(raw) > 8  # the fisheye really bends it
    fixed = lens.correct(photo, ON, 16.0)
    assert fixed.shape == photo.shape
    xs = _line_xs(fixed, rows)
    assert max(xs) - min(xs) <= 1.5, (min(xs), max(xs))


def test_inactive_returns_same_object():
    a = np.zeros((20, 30, 3), np.uint16)
    assert lens.correct(a, lens.LensSettings(), 16.0) is a
    assert lens.correct(a, lens.LensSettings(on=True, amount=0), 16.0) is a


def test_trim_leaves_no_empty_pixels_on_flat_image():
    flat = np.full((180, 240, 3), 30000, np.uint16)
    out = lens.correct(flat, ON, 16.0)
    assert out.min() >= 29900 and out.max() <= 30100
    untrimmed = lens.correct(flat, lens.LensSettings(on=True, amount=100, trim=False), 16.0)
    assert untrimmed.min() < 1000  # curved black areas at the short sides


def test_missing_focal_length_uses_default():
    flat = np.full((90, 120, 3), 20000, np.uint16)
    assert lens.correct(flat, ON, None).shape == flat.shape
    assert lens.focal_px((120, 90), None) == lens.focal_px((120, 90), lens.DEFAULT_FOCAL35)


@pytest.mark.parametrize("amount,trim", [(100, True), (60, True), (100, False)])
def test_to_source_from_source_round_trip(amount, trim):
    s = lens.LensSettings(on=True, amount=amount, trim=trim)
    size = (400, 300)
    for x, y in [(200, 150), (50, 40), (390, 20), (120, 280)]:
        sx, sy = lens.to_source(x, y, size, s, 16.0)
        bx, by = lens.from_source(sx, sy, size, s, 16.0)
        assert math.hypot(bx - x, by - y) < 0.01
    assert lens.to_source(10.0, 20.0, size, lens.LensSettings(), 16.0) == (10.0, 20.0)


def test_correct_source_keeps_size_and_object_when_off():
    from fotothiki.core.decode import Source

    lin = np.full((60, 80, 3), 1000, np.uint16)
    src = Source(linear=lin, scene_referred=False, full_size=(80, 60), reduced=1)
    assert lens.correct_source(src, lens.LensSettings(), None) is src
    done = lens.correct_source(src, ON, 16.0)
    assert done is not src and done.linear.shape == lin.shape and done.full_size == src.full_size
