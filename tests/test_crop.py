"""The crop geometry: orientation, the rectangle's rules, dragging, and cutting pixels."""

from __future__ import annotations

import math
import random
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from fotothiki.core import crop as C
from fotothiki.core.crop import CropSettings
from fotothiki.core.develop import EditSettings

SIZE = (600, 400)  # width, height of the decoded photo


def ramp(size=SIZE) -> np.ndarray:
    """Red = x, green = y (both 0..250 over the photo), blue = 0: every pixel says where it came from."""
    w, h = size
    x = np.linspace(0, 250, w, dtype=np.float64)[None, :].repeat(h, 0)
    y = np.linspace(0, 250, h, dtype=np.float64)[:, None].repeat(w, 1)
    return np.round(np.stack([x, y, np.zeros_like(x)], axis=-1)).astype(np.uint8)


def random_crop(rng: random.Random, size=SIZE, angle=True) -> CropSettings:
    crop = CropSettings(
        cx=rng.uniform(0.2, 0.8), cy=rng.uniform(0.2, 0.8), w=rng.uniform(0.2, 0.9), h=rng.uniform(0.2, 0.9),
        angle=round(rng.uniform(-30, 30), 1) if angle else 0.0, turns=rng.randrange(4), flip=rng.random() < 0.5,
        aspect=C.FREE,
    )
    return C.constrain(crop, size)


# ---- settings ---------------------------------------------------------------------------------------
def test_defaults_and_round_trip():
    assert CropSettings().is_default() and not CropSettings().has_crop()
    assert CropSettings(turns=1).has_crop() is False and not CropSettings(turns=1).is_default()
    crop = CropSettings(0.4, 0.6, 0.5, 0.25, 3.5, 3, True, "ig-portrait")
    assert CropSettings.from_dict(EditSettings(crop=crop).to_dict()["crop"]) == crop
    settings = EditSettings(exposure=0.5, crop=crop)
    assert EditSettings.from_dict(settings.to_dict()) == settings


def test_from_dict_is_tolerant():
    assert CropSettings.from_dict(None) == CropSettings()
    assert CropSettings.from_dict("nonsense") == CropSettings()
    loaded = CropSettings.from_dict({"cx": 7, "cy": "x", "w": -1, "h": float("nan"), "angle": 400, "turns": 9,
                                     "flip": "yes", "aspect": "polaroid"})
    assert loaded == CropSettings(cx=1.0, cy=0.5, w=1e-4, h=1.0, angle=45.0, turns=1, flip=False, aspect=C.FREE)
    assert EditSettings.from_dict({"exposure": 1}).crop == CropSettings()  # sidecars written before crop existed


def test_tone_helpers_leave_the_crop_alone():
    crop = CropSettings(w=0.5, aspect=C.FREE)
    assert EditSettings(crop=crop).tone_is_default() and not EditSettings(crop=crop).is_default()
    assert not EditSettings(contrast=3).tone_is_default()
    assert EditSettings(crop=crop).with_tone(EditSettings(shadows=20)) == EditSettings(shadows=20, crop=crop)


# ---- orientation ------------------------------------------------------------------------------------
def test_orient_turns_clockwise_and_flips_first():
    a = np.array([[1, 2, 3], [4, 5, 6]])
    assert C.orient(a, CropSettings(turns=1)).tolist() == [[4, 1], [5, 2], [6, 3]]
    assert C.orient(a, CropSettings(flip=True)).tolist() == [[3, 2, 1], [6, 5, 4]]
    assert C.orient(a, CropSettings(flip=True, turns=1)).tolist() == [[6, 3], [5, 2], [4, 1]]
    assert C.oriented_size((3, 2), 1) == (2, 3) and C.oriented_size((3, 2), 2) == (3, 2)


@pytest.mark.parametrize("turns", range(4))
@pytest.mark.parametrize("flip", (False, True))
def test_to_source_matches_orient(turns, flip):
    crop = CropSettings(turns=turns, flip=flip)
    w, h = 5, 3
    a = np.arange(w * h).reshape(h, w)
    oriented = C.orient(a, crop)
    for oy in range(oriented.shape[0]):
        for ox in range(oriented.shape[1]):
            sx, sy = C._to_source(ox + 0.5, oy + 0.5, crop, (w, h))  # pixel centres
            assert a[int(sy), int(sx)] == oriented[oy, ox]


# ---- the rectangle ------------------------------------------------------------------------------------
def test_shapes():
    assert C.ratio_of(C.FREE, SIZE) is None
    assert C.ratio_of(C.ORIGINAL, SIZE) == pytest.approx(1.5)
    assert C.ratio_of(C.ORIGINAL, SIZE, turns=1) == pytest.approx(1 / 1.5)
    assert C.ratio_of("ig-portrait", SIZE) == pytest.approx(0.8)
    assert {a.group for a in C.ASPECTS} == {"", "Facebook", "Instagram", "TikTok"}

    portrait = (4000, 6000)
    crop = C.with_aspect(CropSettings(), "ig-portrait", portrait)
    assert (crop.w, crop.h, crop.cx, crop.cy) == pytest.approx((1.0, 5 / 6, 0.5, 0.5), abs=1e-5)
    assert C.output_size(crop, portrait) == (4000, 5000)
    assert C.with_aspect(crop, C.ORIGINAL, portrait) == CropSettings()
    story = C.with_aspect(replace(crop, cy=0.9), "tt-vertical", portrait)
    assert C.fits(story, portrait) and C.output_size(story, portrait) == (3375, 6000)
    free = C.with_aspect(crop, C.FREE, portrait)
    assert free == replace(crop, aspect=C.FREE)  # Free keeps the rectangle


def test_constrain_brings_any_rectangle_inside():
    rng = random.Random(1)
    for _ in range(300):
        wild = CropSettings(cx=rng.random(), cy=rng.random(), w=rng.uniform(0.05, 1), h=rng.uniform(0.05, 1),
                            angle=round(rng.uniform(-45, 45), 1), turns=rng.randrange(4), aspect=C.FREE)
        fixed = C.constrain(wild, SIZE)
        assert C.fits(fixed, SIZE, 0.01)
        _, _, w0, h0 = C.rect_px(wild, SIZE)
        _, _, w1, h1 = C.rect_px(fixed, SIZE)
        assert w1 / h1 == pytest.approx(w0 / h0, rel=1e-3)  # shrunk, not reshaped
    inside = CropSettings(0.5, 0.5, 0.4, 0.4, 10.0, aspect=C.FREE)
    assert C.constrain(inside, SIZE) == inside


def test_straighten_shrinks_and_gives_it_back():
    tilted = C.with_angle(CropSettings(), 5.0, SIZE)
    assert tilted.angle == 5.0 and C.fits(tilted, SIZE, 0.01)
    _, _, w_px, h_px = C.rect_px(tilted, SIZE)
    assert w_px / h_px == pytest.approx(1.5, rel=1e-3) and w_px < 600
    assert C._room(*C.rect_px(tilted, SIZE), 5.0, 600, 400) == pytest.approx(1.0, abs=1e-3)  # as large as it gets
    assert C.with_angle(tilted, 0.0, SIZE) == CropSettings()

    small = CropSettings(0.5, 0.5, 0.3, 0.3, aspect=C.FREE)
    assert C.with_angle(small, 20.0, SIZE) == replace(small, angle=20.0)  # had room: untouched
    assert C.with_angle(small, 99.0, SIZE).angle == 45.0


def test_turns_and_mirrors_are_reversible():
    rng = random.Random(2)
    for _ in range(50):
        crop = random_crop(rng)
        back = C.turned(C.turned(crop, 1, SIZE), -1, SIZE)
        assert (back.cx, back.cy, back.w, back.h) == pytest.approx((crop.cx, crop.cy, crop.w, crop.h), abs=2e-6)
        assert (back.turns, back.flip, back.angle) == (crop.turns, crop.flip, crop.angle)
        for vertical in (False, True):
            twice = C.mirrored(C.mirrored(crop, vertical), vertical)
            assert twice == crop
        assert C.fits(C.turned(crop, 1, SIZE), SIZE, 0.01)


def test_a_platform_shape_survives_a_turn_and_original_follows_the_photo():
    crop = C.with_aspect(CropSettings(), "ig-portrait", SIZE)
    turned = C.turned(crop, 1, SIZE)
    _, _, w_px, h_px = C.rect_px(turned, SIZE)
    assert turned.turns == 1 and w_px / h_px == pytest.approx(0.8, rel=1e-3) and C.fits(turned, SIZE)
    assert C.turned(CropSettings(), 1, SIZE) == CropSettings(turns=1)  # the whole photo stays the whole photo


def test_swap_inverts_the_shape():
    portrait = (4000, 6000)
    crop = C.swapped(CropSettings(), portrait)
    assert crop.aspect == C.FREE and C.output_size(crop, portrait) == (4000, 2667)
    assert C.fits(crop, portrait)


# ---- turning, mirroring and cutting agree with what is seen ---------------------------------------------
def test_buttons_do_to_the_picture_what_they_say():
    rgb = ramp()
    rng = random.Random(3)
    for _ in range(40):
        crop = random_crop(rng, angle=False)
        seen = C.apply(rgb, crop)
        assert seen.shape[:2] == C.output_size(crop, SIZE)[::-1]
        right = C.apply(rgb, C.turned(crop, 1, SIZE))
        np.testing.assert_allclose(right, np.rot90(seen, -1), atol=3)
        left = C.apply(rgb, C.turned(crop, -1, SIZE))
        np.testing.assert_allclose(left, np.rot90(seen, 1), atol=3)
        np.testing.assert_allclose(C.apply(rgb, C.mirrored(crop)), seen[:, ::-1], atol=3)
        np.testing.assert_allclose(C.apply(rgb, C.mirrored(crop, vertical=True)), seen[::-1], atol=3)


def test_mirroring_a_tilted_crop_mirrors_the_picture():
    rgb = ramp()
    crop = C.constrain(CropSettings(0.45, 0.55, 0.5, 0.5, 12.0, 1, False, C.FREE), SIZE)
    seen = C.apply(rgb, crop).astype(int)
    mirrored = C.apply(rgb, C.mirrored(crop)).astype(int)
    assert np.abs(mirrored - seen[:, ::-1]).mean() < 1.0


def test_plain_crop_is_an_exact_cut():
    rgb = ramp()
    crop = CropSettings(cx=0.5, cy=0.5, w=0.5, h=0.5, aspect=C.FREE)
    assert np.array_equal(C.apply(rgb, crop), rgb[100:300, 150:450])
    assert C.apply(rgb, CropSettings()) is rgb


def test_positive_angle_turns_the_picture_clockwise():
    rgb = ramp()
    angle = 10.0
    crop = C.constrain(CropSettings(0.5, 0.5, 0.5, 0.5, angle, aspect=C.FREE), SIZE)
    out = C.apply(rgb, crop).astype(float)
    cx, cy, w_px, h_px = C.rect_px(crop, SIZE)
    out_h, out_w = out.shape[:2]
    t = math.radians(angle)
    for i, j in ((5, 5), (out_w - 6, 5), (out_w // 2, out_h // 2), (7, out_h - 9)):
        dx, dy = i + 0.5 - out_w / 2, j + 0.5 - out_h / 2
        # going right in the picture goes right and *up* in the photo: the content has turned clockwise
        sx = cx + dx * math.cos(t) + dy * math.sin(t)
        sy = cy - dx * math.sin(t) + dy * math.cos(t)
        expected = ((sx - 0.5) / (SIZE[0] - 1) * 250, (sy - 0.5) / (SIZE[1] - 1) * 250)
        assert out[j, i, 0] == pytest.approx(expected[0], abs=1.5)
        assert out[j, i, 1] == pytest.approx(expected[1], abs=1.5)
    assert out[..., 2].max() == 0 and out[..., :2].min() > 0  # no black corners sampled from outside


# ---- dragging -------------------------------------------------------------------------------------------
def test_move_stops_at_the_edges():
    crop = CropSettings(0.5, 0.5, 0.5, 0.5, aspect=C.FREE)
    assert C.moved(crop, 30, -20, SIZE) == replace(crop, cx=0.55, cy=0.45)
    far = C.moved(crop, 5000, 5000, SIZE)
    assert (far.cx, far.cy, far.w, far.h) == (0.75, 0.75, 0.5, 0.5)
    tilted = C.with_angle(crop, 15.0, SIZE)
    assert C.fits(C.moved(tilted, -5000, 300, SIZE), SIZE, 0.01)


def test_free_resize_moves_only_the_dragged_side():
    crop = CropSettings(0.5, 0.5, 0.5, 0.5, aspect=C.FREE)  # x 150..450, y 100..300
    r = C.resized(crop, "r", 60, 999, SIZE)
    assert C.rect_px(r, SIZE) == pytest.approx((330, 200, 360, 200))
    tl = C.resized(crop, "tl", -50, 40, SIZE)
    assert C.rect_px(tl, SIZE) == pytest.approx((275, 220, 350, 160))
    past = C.resized(crop, "br", 5000, 20, SIZE)  # each direction stops on its own
    assert C.rect_px(past, SIZE) == pytest.approx((375, 210, 450, 220))
    tiny = C.resized(crop, "l", 5000, 0, SIZE)
    assert C.rect_px(tiny, SIZE) == pytest.approx((450 - C.MIN_SIDE_PX / 2, 200, C.MIN_SIDE_PX, 200), abs=0.01)


def test_locked_resize_keeps_the_shape():
    crop = CropSettings(0.5, 0.5, 0.5, 0.5, aspect=C.FREE)  # 300 x 200, ratio 1.5
    br = C.resized(crop, "br", 30, 0, SIZE, ratio=1.5)
    assert C.rect_px(br, SIZE) == pytest.approx((165 + 150, 110 + 100, 330, 220))  # top-left corner stays
    edge = C.resized(crop, "r", 30, 0, SIZE, ratio=1.5)
    assert C.rect_px(edge, SIZE) == pytest.approx((315, 200, 330, 220))  # grows evenly up and down
    limit = C.resized(crop, "br", 5000, 5000, SIZE, ratio=1.5)
    cx, cy, w_px, h_px = C.rect_px(limit, SIZE)
    assert w_px / h_px == pytest.approx(1.5, rel=1e-4) and C.fits(limit, SIZE, 0.01)
    assert (cx - w_px / 2, cy - h_px / 2) == pytest.approx((150, 100), abs=0.01)
    assert cy + h_px / 2 == pytest.approx(400, abs=0.01)  # stopped by the bottom edge


def test_dragging_never_leaves_the_photo():
    rng = random.Random(4)
    for _ in range(400):
        crop = random_crop(rng)
        ratio = rng.choice((None, 0.8, 1.0, 1.91))
        if ratio is not None:
            crop = C._largest(crop, ratio, SIZE)
            crop = C.constrain(replace(crop, w=crop.w * 0.6, h=crop.h * 0.6), SIZE)
        handle = rng.choice(C.HANDLES)
        out = C.resized(crop, handle, rng.uniform(-700, 700), rng.uniform(-700, 700), SIZE, ratio)
        assert C.fits(out, SIZE, 0.05), (crop, handle, out)
        _, _, w_px, h_px = C.rect_px(out, SIZE)
        assert w_px > 1 and h_px > 1
        if ratio is not None:
            assert w_px / h_px == pytest.approx(ratio, rel=2e-3)
        assert C.fits(C.moved(crop, rng.uniform(-700, 700), rng.uniform(-700, 700), SIZE), SIZE, 0.05)


# ---- the view's two-step route gives the same picture as the direct cut -------------------------------------
def _through_plan(rgb: np.ndarray, crop: CropSettings, region, out_size) -> np.ndarray:
    h, w = rgb.shape[:2]
    plan = C.plan_view(crop, (w, h), region, out_size)
    box = Image.fromarray(rgb).resize(plan.source_size, Image.Resampling.BILINEAR, box=plan.source_box)
    return C.finish_view(np.asarray(box), plan)


def test_view_plan_matches_apply():
    rgb = ramp()
    rng = random.Random(5)
    for n in range(40):
        crop = random_crop(rng, angle=n % 2 == 0)
        direct = C.apply(rgb, crop).astype(int)
        out_w, out_h = C.output_size(crop, SIZE)
        _, _, w_px, h_px = C.rect_px(crop, SIZE)
        seen = _through_plan(rgb, crop, (0.0, 0.0, w_px, h_px), (out_w, out_h)).astype(int)
        assert seen.shape == direct.shape
        assert np.abs(seen - direct).mean() < 0.8, crop
        assert np.abs(seen - direct).max() <= 4, crop


def test_view_plan_for_a_region_and_a_smaller_picture():
    rgb = ramp()
    crop = C.constrain(CropSettings(0.5, 0.5, 0.6, 0.6, 8.0, 3, True, C.FREE), SIZE)
    direct = C.apply(rgb, crop)
    out_w, out_h = C.output_size(crop, SIZE)
    region = (20.0, 30.0, 120.0, 110.0)  # a 100% view of part of the picture
    part = _through_plan(rgb, crop, region, (100, 80)).astype(int)
    assert np.abs(part - direct[30:110, 20:120].astype(int)).mean() < 0.8
    half = _through_plan(rgb, crop, (0.0, 0.0, float(out_w), float(out_h)), (out_w // 2, out_h // 2)).astype(int)
    reference = np.asarray(Image.fromarray(direct).resize((out_w // 2, out_h // 2), Image.Resampling.BILINEAR))
    assert np.abs(half - reference.astype(int)).mean() < 1.0


def test_view_plan_without_tilt_needs_no_second_resampling():
    crop = CropSettings(0.5, 0.5, 0.5, 0.5, 0.0, 1, False, C.FREE)
    plan = C.plan_view(crop, SIZE, (0.0, 0.0, 200.0, 300.0), (100, 150))
    assert plan.source_size == (150, 100)  # the decoded photo lies on its side
    assert plan.source_box == pytest.approx((150.0, 100.0, 450.0, 300.0))
    rgb = np.zeros((100, 150, 3), np.uint8)
    assert C.finish_view(rgb, plan).shape == (150, 100, 3)
