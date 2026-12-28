"""The colour grade (core/grade.py) and its place in the tone pipeline."""

import numpy as np

from fotothiki.core import develop, grade
from fotothiki.core.develop import EditSettings
from fotothiki.core.grade import Grade
from fotothiki.core.sidecar import load_edits, save_edits, settings_token


def _ramp() -> np.ndarray:
    """Greys and a few colours as displayed sRGB values."""
    grey = np.repeat(np.linspace(0, 1, 64, dtype=np.float32)[:, None], 3, axis=1)
    colours = np.array([[0.8, 0.2, 0.2], [0.2, 0.7, 0.3], [0.2, 0.3, 0.8], [0.9, 0.8, 0.2], [0.6, 0.55, 0.5]],
                       dtype=np.float32)
    return np.concatenate([grey, colours])[None]


def _linear(seed: int = 1) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 65536, (24, 32, 3), dtype=np.uint16)


def test_default_grade_changes_nothing():
    rgb = _ramp()
    assert Grade().is_default()
    np.testing.assert_array_equal(grade.apply(rgb, Grade()), rgb)
    linear = _linear()
    np.testing.assert_array_equal(develop.render(linear, None, EditSettings()),
                                  develop.render(linear, None, EditSettings(grade=Grade())))


def test_point_curve_goes_through_its_points_and_never_turns_back():
    points = ((0, 20), (64, 50), (128, 140), (255, 240))
    out = grade.apply(_ramp(), Grade(curve=points))[0, :64, 0]
    assert np.all(np.diff(out) >= -1e-6)
    x = np.array([[p[0] / 255.0] * 3 for p in points], dtype=np.float32)[None]
    np.testing.assert_allclose(grade.apply(x, Grade(curve=points))[0, :, 0], [p[1] / 255.0 for p in points], atol=2e-3)


def test_channel_curve_moves_only_its_channel():
    rgb = _ramp()
    out = grade.apply(rgb, Grade(curve_blue=((0, 40), (255, 255))))
    np.testing.assert_allclose(out[..., :2], rgb[..., :2], atol=1e-4)
    assert out[0, 0, 2] > rgb[0, 0, 2] + 0.1


def test_region_curve_lifts_its_region_and_keeps_the_ends():
    rgb = _ramp()
    out = grade.apply(rgb, Grade(regions=(0, 0, 60, 0)))[0, :64, 0]
    grey = rgb[0, :64, 0]
    assert out[0] == 0 and abs(out[-1] - 1) < 1e-6
    assert (out - grey).argmax() > 32 and (out - grey).max() > 0.05
    assert np.all(np.diff(out) >= -1e-6)


def test_saturation_and_black_and_white():
    rgb = _ramp()
    colours = slice(64, None)
    spread = lambda a: (a.max(-1) - a.min(-1))[0, colours]  # noqa: E731
    assert np.all(spread(grade.apply(rgb, Grade(saturation=50))) > spread(rgb))
    assert np.allclose(spread(grade.apply(rgb, Grade(saturation=-100))), 0, atol=1e-5)
    gray = grade.apply(rgb, Grade(gray=True))
    assert np.allclose(spread(gray), 0, atol=1e-6)
    # the mix darkens the colour it names and leaves greys alone
    mixed = grade.apply(rgb, Grade(gray=True, gray_mix=(-80, 0, 0, 0, 0, 0, 0, 0)))
    assert mixed[0, 64, 0] < gray[0, 64, 0] - 0.02           # the red patch
    np.testing.assert_allclose(mixed[0, :64], gray[0, :64], atol=1e-5)
    # vibrance lifts a pale colour more than a strong one
    vib = spread(grade.apply(rgb, Grade(vibrance=80))) / spread(rgb)
    assert vib[4] > vib[0] > 1


def test_colour_mixer_works_on_one_band():
    rgb = _ramp()
    out = grade.apply(rgb, Grade(sat=(0, 0, 0, 0, 0, -100, 0, 0)))  # blue off
    blue, red = out[0, 66], out[0, 64]
    assert blue.max() - blue.min() < 0.15                        # it was 0.6; its hue sits a little off pure blue
    np.testing.assert_allclose(red, rgb[0, 64], atol=1e-5)
    shifted = grade.apply(rgb, Grade(hue=(100, 0, 0, 0, 0, 0, 0, 0)))  # red towards orange
    assert shifted[0, 64, 1] > rgb[0, 64, 1] + 0.1
    darker = grade.apply(rgb, Grade(lum=(0, 0, 0, -100, 0, 0, 0, 0)))  # green darker
    assert darker[0, 65].sum() < rgb[0, 65].sum() - 0.1
    np.testing.assert_allclose(darker[0, :64], rgb[0, :64], atol=1e-5)


def test_split_toning_tints_shadows_and_highlights_and_keeps_the_ends():
    rgb = _ramp()
    out = grade.apply(rgb, Grade(shadow_hue=240, shadow_sat=80, highlight_hue=50, highlight_sat=80))
    np.testing.assert_allclose(out[0, 0], 0, atol=1e-6)
    np.testing.assert_allclose(out[0, 63], 1, atol=1e-6)
    assert out[0, 12, 2] > out[0, 12, 0]      # blue shadows
    assert out[0, 52, 0] > out[0, 52, 2]      # warm highlights
    np.testing.assert_allclose(out[0, :64] @ grade._LUMA, rgb[0, :64] @ grade._LUMA, atol=2e-3)


def test_white_balance_shift_warms_the_render_and_keeps_brightness():
    assert grade.wb_gains(Grade()) is None
    r, g, b = grade.wb_gains(Grade(temp=60))
    assert r > g > b and abs(0.2126 * r + 0.7152 * g + 0.0722 * b - 1) < 1e-6
    linear = np.full((4, 4, 3), 20000, dtype=np.uint16)
    out = develop.render(linear, None, EditSettings(grade=Grade(temp=60)))
    assert out[0, 0, 0] > out[0, 0, 1] > out[0, 0, 2]
    out = develop.render(linear, None, EditSettings(grade=Grade(tint=60)))
    assert out[0, 0, 1] < out[0, 0, 0]


def test_strips_render_like_the_whole():
    linear = _linear(3)
    settings = EditSettings(contrast=10, grade=Grade(curve=((0, 10), (255, 245)), saturation=20, temp=15,
                                                     sat=(10, 0, 0, -30, 0, 20, 0, 0), shadow_hue=220, shadow_sat=30))
    whole = develop.render(linear, None, settings)
    np.testing.assert_array_equal(develop.render_full(linear, settings, rows_per_strip=5), whole)
    assert not np.array_equal(whole, develop.render(linear, None, EditSettings(contrast=10)))


def test_from_dict_is_tolerant():
    assert Grade.from_dict(None) == Grade()
    assert Grade.from_dict({"curve": "x", "hue": [1, 2], "saturation": "999", "splits": [80, 50, 20],
                            "shadow_hue": 400, "gray": 1, "unknown": 5}) == Grade(saturation=100)
    assert Grade.from_dict({"curve": [0, 0, 255, 255]}).curve == ()          # a straight line is no curve
    assert Grade.from_dict({"curve": [0, 10, 128, 140, 255, 255]}).curve == ((0, 10), (128, 140), (255, 255))
    g = Grade(curve=((0, 12), (255, 250)), hue=(1, 2, 3, 4, 5, 6, 7, 8), gray=True, balance=-20, splits=(20, 50, 80))
    assert Grade.from_dict(g.to_dict()) == g


def test_sidecar_keeps_the_grade_and_leaves_it_out_when_there_is_none(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    save_edits(photo, EditSettings(contrast=10))
    text = (tmp_path / ".fotothiki" / "a.jpg.json").read_text()
    assert "grade" not in text and "preset" not in text
    edited = EditSettings(contrast=10, preset="Warm film",
                          grade=Grade(curve=((0, 12), (255, 250)), sat=(0, 5, 0, 0, 0, -20, 0, 0)))
    save_edits(photo, edited)
    assert load_edits(photo) == edited
    assert settings_token(edited) != settings_token(EditSettings(contrast=10))
    only_grade = EditSettings(grade=Grade(gray=True))
    assert not only_grade.is_default()
    save_edits(photo, only_grade)
    assert load_edits(photo) == only_grade


def test_copy_paste_carries_the_grade_but_not_the_crop():
    from fotothiki.core.crop import CropSettings

    source = EditSettings(exposure=0.5, preset="P", grade=Grade(gray=True))
    crop = CropSettings.from_dict({"turns": 1})
    pasted = EditSettings(crop=crop).with_look(source)
    assert pasted.grade == source.grade and pasted.preset == "P" and pasted.crop == crop
