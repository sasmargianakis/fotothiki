import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from fotothiki.core import develop as d
from fotothiki.core.decode import load_source


def gradient(h=64, w=256) -> np.ndarray:
    """Linear ramp from black to white, as linear 16-bit RGB."""
    ramp = np.linspace(0, 65535, w).astype(np.uint16)
    return np.repeat(np.repeat(ramp[None, :, None], h, 0), 3, 2)


def two_tone(dark=1500, bright=40000, h=120, w=160) -> np.ndarray:
    img = np.full((h, w, 3), dark, dtype=np.uint16)
    img[:, w // 2:] = bright
    return img


def render(linear, settings, scene_referred=True):
    local = d.local_luminance(linear, d.build_local_model(linear))
    return d.render(linear, local, settings, scene_referred).astype(np.float64)


def test_settings_round_trip_and_clamping():
    s = d.EditSettings(exposure=1.25, contrast=10, highlights=-40, shadows=35, whites=5, blacks=-7)
    assert d.EditSettings.from_dict(s.to_dict()) == s
    loose = d.EditSettings.from_dict({"exposure": 99, "contrast": "abc", "shadows": 250.7, "blacks": None, "x": 1})
    assert loose == d.EditSettings(exposure=5.0, shadows=100)
    assert d.EditSettings().is_default() and not s.is_default()


def test_default_render_of_a_jpeg_is_the_jpeg(tmp_path):
    rng = np.random.default_rng(1)
    original = rng.integers(0, 256, (40, 60, 3), dtype=np.uint8)
    path = tmp_path / "a.png"
    Image.fromarray(original).save(path)
    src = load_source(path)
    assert src.linear.dtype == np.uint16 and not src.scene_referred and src.full_size == (60, 40)
    out = d.render(src.linear, None, d.EditSettings(), scene_referred=False)
    assert np.abs(out.astype(int) - original.astype(int)).max() <= 1


def test_decode_applies_exif_orientation(tmp_path):
    img = Image.new("RGB", (40, 20), "black")
    img.putpixel((0, 0), (255, 255, 255))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to display
    path = tmp_path / "rot.jpg"
    img.save(path, exif=exif, quality=100, subsampling=0)
    src = load_source(path)
    assert src.linear.shape[:2] == (40, 20)
    assert src.linear[0, -1].min() > 40000  # the white corner moved to the top right


def test_exposure_and_contrast_directions():
    g = gradient()
    base = render(g, d.EditSettings())
    assert render(g, d.EditSettings(exposure=1)).mean() > base.mean() + 10
    assert render(g, d.EditSettings(exposure=-1)).mean() < base.mean() - 10
    assert render(g, d.EditSettings(contrast=60)).std() > base.std() + 3
    assert render(g, d.EditSettings(contrast=-60)).std() < base.std() - 3


def test_every_slider_is_monotonic_along_a_ramp():
    g = gradient()
    for field in ("exposure", "contrast", "highlights", "shadows", "whites", "blacks"):
        for value in (-100, 100):
            s = d.EditSettings(**{field: value / 20 if field == "exposure" else value})
            row = render(g, s)[32, :, 1]
            assert np.all(np.diff(row) >= -1), (field, value)


def test_whites_and_blacks_move_their_own_end():
    g = gradient()
    base = render(g, d.EditSettings(), scene_referred=False)[32, :, 0]
    whites = render(g, d.EditSettings(whites=-100), scene_referred=False)[32, :, 0]
    blacks = render(g, d.EditSettings(blacks=100), scene_referred=False)[32, :, 0]
    assert whites[-1] < base[-1] - 30 and abs(whites[20] - base[20]) <= 2
    assert blacks[0] > base[0] + 25 and abs(blacks[-20] - base[-20]) <= 2


def test_shadows_lift_the_dark_side_and_highlights_pull_the_bright_side():
    img = two_tone()
    base = render(img, d.EditSettings())
    dark, bright = (slice(None), slice(10, 60)), (slice(None), slice(100, 150))

    lifted = render(img, d.EditSettings(shadows=100))
    assert lifted[dark].mean() > base[dark].mean() * 1.5
    assert abs(lifted[bright].mean() - base[bright].mean()) < 3

    pulled = render(img, d.EditSettings(highlights=-100))
    assert pulled[bright].mean() < base[bright].mean() - 20
    assert abs(pulled[dark].mean() - base[dark].mean()) < 3


def test_pure_black_and_pure_white_stay_put():
    img = np.zeros((40, 40, 3), dtype=np.uint16)
    assert render(img, d.EditSettings(shadows=100)).max() == 0
    img[:] = 65535
    assert render(img, d.EditSettings(highlights=-100)).min() == 255


def test_local_luminance_keeps_edges_and_flattens_texture():
    img = two_tone()
    rng = np.random.default_rng(2)
    noisy = np.clip(img.astype(np.float64) * rng.uniform(0.8, 1.25, img.shape[:2])[..., None], 0, 65535).astype(np.uint16)
    local = d.local_luminance(noisy, d.build_local_model(noisy)).astype(np.float64)
    lum = d.luminance(noisy) * 65535
    # texture inside each half is smoothed away...
    assert local[:, 10:60].std() < lum[:, 10:60].std() * 0.5
    # ...but the big step between the halves survives, right up to the edge
    assert local[:, 82:90].mean() > 10 * local[:, 70:78].mean()


def test_local_luminance_of_a_crop_matches_the_crop_of_the_whole():
    rng = np.random.default_rng(3)
    img = two_tone(h=200, w=300)
    img = np.clip(img * rng.uniform(0.9, 1.1, (200, 300, 1)), 0, 65535).astype(np.uint16)
    model = d.build_local_model(img)
    whole = d.local_luminance(img, model).astype(np.float64)
    crop = d.local_luminance(img[50:150, 30:180], model, box=(0.1, 0.25, 0.6, 0.75)).astype(np.float64)
    ref = whole[50:150, 30:180]
    assert np.median(np.abs(crop - ref) / (ref + 1)) < 0.02


def test_render_needs_local_map_only_for_shadows_and_highlights():
    g = gradient()
    d.render(g, None, d.EditSettings(exposure=1, contrast=20, whites=10, blacks=-10))
    with pytest.raises(ValueError):
        d.render(g, None, d.EditSettings(shadows=10))


def test_auto_brightens_dark_photos_and_tames_bright_ones():
    rng = np.random.default_rng(4)
    dark = (rng.uniform(0.0, 0.04, (120, 160, 3)) * 65535).astype(np.uint16)
    bright = (rng.uniform(0.45, 1.0, (120, 160, 3)) * 65535).astype(np.uint16)
    a_dark, a_bright = d.auto_settings(dark), d.auto_settings(bright)
    assert a_dark.exposure > 0.5 and a_dark.shadows > 0
    assert a_bright.exposure <= 0 and a_bright.highlights < 0
    for s in (a_dark, a_bright):
        assert d.EditSettings.from_dict(s.to_dict()) == s  # in range, right types
    assert render(dark, a_dark).mean() > render(dark, d.EditSettings()).mean()


@pytest.mark.skipif(not os.environ.get("FOTOTHIKI_TEST_RAW"), reason="set FOTOTHIKI_TEST_RAW to a RAW file")
def test_raw_decode_and_render():
    src = load_source(Path(os.environ["FOTOTHIKI_TEST_RAW"]).expanduser(), half_size=True)
    assert src.scene_referred and src.linear.dtype == np.uint16
    assert src.full_size == (src.linear.shape[1] * 2, src.linear.shape[0] * 2)
    out = d.render(src.linear, None, d.EditSettings())
    assert out.shape == src.linear.shape and 40 < out.mean() < 200


def test_resample_whole_and_box():
    img = two_tone(h=100, w=200)
    small = d.resample(img, (50, 25))
    assert small.shape == (25, 50, 3) and small.dtype == np.uint16
    assert abs(int(small[10, 5, 0]) - 1500) <= 2 and abs(int(small[10, 45, 0]) - 40000) <= 2
    right = d.resample(img, (40, 40), box=(120, 20, 160, 60))
    assert np.abs(right.astype(int) - 40000).max() <= 2


def test_render_full_matches_single_pass_render():
    rng = np.random.default_rng(5)
    img = np.clip(two_tone(h=300, w=200) * rng.uniform(0.8, 1.2, (300, 200, 1)), 0, 65535).astype(np.uint16)
    s = d.EditSettings(exposure=0.3, contrast=15, shadows=70, highlights=-60, whites=5, blacks=-5)
    whole = render(img, s)
    strips = d.render_full(img, s, rows_per_strip=64).astype(np.float64)
    assert np.abs(strips - whole).max() <= 2


def test_lens_settings_in_edit_settings():
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.lens import LensSettings

    s = EditSettings(lens=LensSettings(on=True, amount=70, trim=False))
    assert EditSettings.from_dict(s.to_dict()) == s
    assert EditSettings.from_dict({"lens": "junk"}).lens == LensSettings()
    assert EditSettings().lens_is_default() and not s.lens_is_default()
    # the look (Copy / Paste) carries the lens correction but not the crop
    assert EditSettings(exposure=0.4).with_look(s).lens == s.lens
    assert s.with_look(EditSettings()).lens == LensSettings()
