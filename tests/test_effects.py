"""The Effects maths (core/effects.py) and the settings that carry it."""

from __future__ import annotations

import dataclasses
import hashlib
import json

import numpy as np
import pytest

from fotothiki.core import effects
from fotothiki.core.develop import EFFECT_FIELDS, EditSettings
from fotothiki.core.sidecar import load_edits, save_edits, settings_token


def _picture(h: int = 240, w: int = 360, seed: int = 1) -> np.ndarray:
    """A smooth gradient with some detail and noise: enough for every effect to do something."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    base = 0.15 + 0.7 * (x / w)[..., None] * np.array([1.0, 0.85, 0.7], np.float32)
    base += 0.08 * np.sin(x / 3.0)[..., None] * (y > h / 2)[..., None]
    base += rng.normal(0, 0.03, (h, w, 3)).astype(np.float32)
    return (np.clip(base, 0, 1) * 255 + 0.5).astype(np.uint8)


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb.astype(np.float32) @ np.array([0.2126, 0.7152, 0.0722], np.float32)


def test_no_effects_returns_the_same_pixels():
    rgb = _picture()
    assert effects.apply(rgb, EditSettings(), effects.Frame((360, 240))) is rgb
    assert effects.apply_full(rgb, EditSettings()) is rgb


@pytest.mark.parametrize("field", effects.FIELDS)
def test_each_effect_changes_the_picture(field):
    rgb = _picture()
    out = effects.apply(rgb, EditSettings(**{field: 60}), effects.Frame((360, 240)))
    assert out.shape == rgb.shape and out.dtype == np.uint8
    assert np.abs(out.astype(int) - rgb).mean() > 0.3


def test_vignette_darkens_or_lightens_the_corners_not_the_centre():
    rgb = np.full((200, 300, 3), 128, np.uint8)
    dark = effects.apply(rgb, EditSettings(vignette=-80), effects.Frame((300, 200)))
    light = effects.apply(rgb, EditSettings(vignette=80), effects.Frame((300, 200)))
    assert dark[100, 150, 0] == 128 and light[100, 150, 0] == 128
    assert dark[0, 0, 0] < 70 and light[0, 0, 0] > 190


def test_vignette_follows_the_part_of_the_picture_shown():
    """A region of the top-left quarter has its darkest corner at the top left, none at its bottom right."""
    rgb = np.full((100, 150, 3), 128, np.uint8)
    out = effects.apply(rgb, EditSettings(vignette=-80), effects.Frame((300, 200), (0.0, 0.0, 0.5, 0.5)))
    assert out[0, 0, 0] < out[-1, -1, 0]
    assert out[-1, -1, 0] == 128


def test_texture_raises_and_lowers_fine_detail():
    rgb = _picture()
    frame = effects.Frame((360, 240))
    detail = lambda img: np.abs(np.diff(_luma(img), axis=1)).mean()
    assert detail(effects.apply(rgb, EditSettings(texture=80), frame)) > detail(rgb) * 1.1
    assert detail(effects.apply(rgb, EditSettings(texture=-80), frame)) < detail(rgb) * 0.9


def test_denoise_smooths_noise_on_a_flat_area():
    rng = np.random.default_rng(3)
    rgb = np.clip(128 + rng.normal(0, 8, (120, 160, 3)), 0, 255).astype(np.uint8)
    out = effects.apply(rgb, EditSettings(denoise=80), effects.Frame((160, 120)))
    assert out.astype(float).std() < rgb.astype(float).std() * 0.6
    assert abs(out.astype(float).mean() - rgb.astype(float).mean()) < 1.5


def test_dehaze_clears_a_veil_and_negative_dehaze_adds_one():
    """A detailed scene under a bright veil: Dehaze brings its contrast back, negative Dehaze lowers it."""
    rng = np.random.default_rng(5)
    scene = rng.uniform(0.0, 0.6, (60, 90, 3)).repeat(4, axis=0).repeat(4, axis=1)
    hazy = (np.clip(0.55 * scene + 0.45 * 0.95, 0, 1) * 255 + 0.5).astype(np.uint8)
    frame = effects.Frame((360, 240))
    spread = lambda img: _luma(img).std()
    assert spread(effects.apply(hazy, EditSettings(dehaze=70), frame)) > spread(hazy) * 1.3
    assert spread(effects.apply(hazy, EditSettings(dehaze=-70), frame)) < spread(hazy) * 0.8


def test_glow_only_brightens():
    rgb = _picture()
    out = effects.apply(rgb, EditSettings(glow=80), effects.Frame((360, 240)))
    assert (out.astype(int) >= rgb.astype(int) - 1).all()
    assert out.astype(int).sum() > rgb.astype(int).sum()


def test_grain_is_the_same_for_the_same_place_in_the_picture():
    """Grain is fixed to the picture: a region rendered on its own matches the same part of the whole."""
    rgb = np.full((240, 360, 3), 128, np.uint8)
    settings = EditSettings(grain=70)
    whole = effects.apply(rgb, settings, effects.Frame((360, 240)))
    part = effects.apply(rgb[60:180, 90:270], settings, effects.Frame((360, 240), (0.25, 0.25, 0.75, 0.75)))
    assert np.array_equal(part, whole[60:180, 90:270])
    assert whole.std() > 1.0


def test_strips_match_the_whole_picture():
    """Export works in strips: the result is the same as one pass over the whole picture."""
    rgb = _picture(900, 300)
    settings = EditSettings(texture=40, dehaze=30, vignette=-40, grain=30, glow=40, denoise=50)
    whole = effects.apply(rgb, settings, effects.Frame((300, 900)))
    strips = effects.apply_full(rgb, settings, rows_per_strip=128)
    assert np.abs(whole.astype(int) - strips).max() <= 1


def test_settings_clamp_effect_ranges():
    s = EditSettings.from_dict({"texture": -300, "dehaze": 250, "grain": -5, "glow": 400, "denoise": "x"})
    assert (s.texture, s.dehaze, s.grain, s.glow, s.denoise) == (-100, 100, 0, 100, 0)


def test_tone_and_effects_are_separate():
    s = EditSettings(exposure=1.0, contrast=20, texture=30, grain=10)
    assert not s.tone_is_default() and not s.effects_is_default()
    assert s.with_tone(EditSettings()) == EditSettings(texture=30, grain=10)
    assert s.with_effects(EditSettings()) == EditSettings(exposure=1.0, contrast=20)
    other = EditSettings(shadows=40, vignette=-20)
    assert s.with_look(other) == EditSettings(shadows=40, vignette=-20)


def test_sidecar_leaves_out_effects_at_zero(tmp_path):
    """Edits from before the Effects panel keep their file and thumbnail token."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    save_edits(photo, EditSettings(contrast=10))
    text = (tmp_path / ".fotothiki" / "a.jpg.json").read_text()
    assert "grain" not in text and "texture" not in text and "sharpen" not in text
    save_edits(photo, EditSettings(contrast=10, grain=25))
    assert load_edits(photo) == EditSettings(contrast=10, grain=25)
    old_style = {k: v for k, v in EditSettings(contrast=10).to_dict().items() if k not in EFFECT_FIELDS and k not in ("lens", "grade", "preset")}
    text = json.dumps(old_style, sort_keys=True, separators=(",", ":"))
    assert settings_token(EditSettings(contrast=10)) == hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    assert settings_token(EditSettings(contrast=10)) != settings_token(EditSettings(contrast=10, grain=25))


# ---------------------------------------------------------------------------
# Sharpen
# ---------------------------------------------------------------------------
def _spread(rgb: np.ndarray) -> float:
    return float(_luma(rgb).std())


@pytest.mark.parametrize("protect", [0, 30, 100])
def test_protection_alone_is_no_effect(protect):
    rgb = _picture()
    alone = EditSettings(sharpen_protect=protect)
    assert not effects.active(alone) and effects.margin(alone, 6000) == 0
    assert effects.apply(rgb, alone, effects.Frame((360, 240))) is rgb and effects.apply_full(rgb, alone) is rgb
    others = EditSettings(texture=40, dehaze=30, vignette=-40, grain=30, glow=40, denoise=50)
    with_it = dataclasses.replace(others, sharpen_protect=protect)
    assert np.array_equal(effects.apply_full(rgb, others), effects.apply_full(rgb, with_it))


def test_sharpen_defaults_and_storage(tmp_path):
    """Defaults 0 and 30: nothing in the file. Moved values are kept, protection 0 too."""
    assert EditSettings().sharpen_protect == 30 and EditSettings().effects_is_default()
    assert EditSettings.from_dict({"contrast": 10}) == EditSettings(contrast=10)
    assert EditSettings.from_dict({"sharpen": 400, "sharpen_protect": -5}) == EditSettings(sharpen=100, sharpen_protect=0)
    assert EditSettings.from_dict({"sharpen": -4, "sharpen_protect": "x"}) == EditSettings()
    moved = EditSettings(sharpen=45, sharpen_protect=0)
    assert not moved.effects_is_default() and moved.with_effects(EditSettings()) == EditSettings()
    assert not EditSettings(sharpen_protect=60).effects_is_default()  # so that Reset can put it back
    assert EditSettings(contrast=5).with_look(moved) == moved
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    for settings, keys in ((EditSettings(sharpen=45), {"sharpen"}), (moved, {"sharpen", "sharpen_protect"})):
        save_edits(photo, settings)
        edits = json.loads((tmp_path / ".fotothiki" / "a.jpg.json").read_text())["edits"]
        assert {k for k in edits if k in EFFECT_FIELDS} == keys and load_edits(photo) == settings


@pytest.mark.parametrize("extra", [{}, {"texture": 40}, {"denoise": 50}, {"texture": 40, "denoise": 50, "glow": 20}])
def test_sharpened_strips_match_the_whole_picture(extra):
    rgb = _picture(900, 300)
    settings = EditSettings(sharpen=100, sharpen_protect=30, **extra)
    whole = effects.apply(rgb, settings, effects.Frame((300, 900)))
    strips = effects.apply_full(rgb, settings, rows_per_strip=128)
    off = np.abs(whole.astype(int) - strips).max()
    assert off == 0 if not extra else off <= 1


def test_protection_keeps_noise_down_and_detail_up():
    rng = np.random.default_rng(3)
    noisy = np.clip(128 + rng.normal(0, 4, (160, 160, 3)), 0, 255).astype(np.uint8)
    frame = effects.Frame((160, 160))
    added = [_spread(effects.apply(noisy, EditSettings(sharpen=100, sharpen_protect=p), frame)) / _spread(noisy) - 1
             for p in (0, 30, 100)]
    assert added[0] > 1.0 and added[1] < added[0] / 3 and added[2] < 0.02
    x = np.arange(160)
    stripes = np.repeat((128 + 40 * np.sin(x * 2.0))[None, :, None], 160, axis=0).repeat(3, axis=2).astype(np.uint8)
    assert _spread(effects.apply(stripes, EditSettings(sharpen=50, sharpen_protect=30), frame)) > 1.1 * _spread(stripes)


@pytest.mark.parametrize("soft", [0.6, 1.0, 1.6])
def test_a_hard_edge_gets_steeper_without_a_halo(soft):
    from PIL import Image, ImageFilter

    edge = np.full((60, 80, 3), 30, np.uint8)
    edge[:, 40:] = 215
    edge = np.asarray(Image.fromarray(edge).filter(ImageFilter.GaussianBlur(soft)))
    row = effects.apply(edge, EditSettings(sharpen=50), effects.Frame((80, 60)))[30, :, 0].astype(int)
    assert row.min() >= 30 - 8 and row.max() <= 215 + 8  # the plain mask would pass it by about 60
    assert np.diff(row).max() > np.diff(edge[30, :, 0].astype(int)).max()


def test_sharpen_changes_brightness_only():
    rgb = np.clip(_picture(), 40, 215)
    out = effects.apply(rgb, EditSettings(sharpen=80, sharpen_protect=0), effects.Frame((360, 240))).astype(int)
    change = out - rgb
    inside = (out > 0).all(axis=2) & (out < 255).all(axis=2)
    assert np.abs(change).max() > 10
    assert (change.max(axis=2) - change.min(axis=2))[inside].max() <= 1


def test_a_shrunk_view_looks_like_the_export_shrunk():
    """The radius is in source pixels: Fit shows what the full-size result looks like at that size, and the
    effect fades out in a thumbnail."""
    rng = np.random.default_rng(8)
    fine = np.kron(rng.uniform(40, 215, (160, 240)), np.ones((3, 3)))[..., None].repeat(3, axis=2)
    full = effects._box(fine.astype(np.float32), 1).astype(np.uint8)
    shrink = lambda img, f: (effects._down(img.astype(np.float32), f) + 0.5).astype(np.uint8)
    settings = EditSettings(sharpen=80)
    sharp = effects.apply_full(full, settings).astype(int)
    size = (full.shape[1], full.shape[0])
    strength = []
    for f in (2, 4):
        view = shrink(full, f)
        fit = effects.apply(view, settings, effects.Frame(size)).astype(int)
        wanted = shrink(sharp, f).astype(int)
        strength.append(np.abs(fit - view).mean())
        assert np.abs(fit - wanted).mean() < 0.6 * np.abs(view - wanted).mean()
        detail = lambda img: np.abs(np.diff(_luma(img), axis=1)).mean()
        assert abs(detail(fit) / detail(wanted) - 1) < 0.1
    assert strength[1] < strength[0] < np.abs(sharp - full).mean()
    tiny = shrink(full, 12)
    assert effects.apply(tiny, settings, effects.Frame(size)).tolist() == tiny.tolist()


def test_a_region_at_100_percent_matches_the_export():
    """Away from its rim, which the view keeps out of sight (REGION_MARGIN)."""
    rgb = _picture(400, 600)
    settings = EditSettings(sharpen=70)
    whole = effects.apply_full(rgb, settings, rows_per_strip=100)
    part = effects.apply(rgb[100:300, 150:450], settings, effects.Frame((600, 400), (0.25, 0.25, 0.75, 0.75)))
    assert np.array_equal(part[8:-8, 8:-8], whole[108:292, 158:442])
