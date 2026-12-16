"""The preview format (#23): linear 16-bit through a gamma 3 curve in an 8-bit lossless PNG."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from fotothiki.core import decode, develop, preview


def test_every_code_reads_back_to_itself():
    # below code 8 two codes can share one 16-bit value (the darkest 0.003 % of the range)
    codes = np.arange(8, 256, dtype=np.uint8)
    assert np.array_equal(preview.encode(preview.decode_codes(codes)), codes)


def test_the_curve_keeps_values_close_where_the_eye_sees_them():
    linear = np.arange(0, 65536, 7, dtype=np.uint16)
    back = preview.decode_codes(preview.encode(linear)).astype(np.float64)
    # relative error shrinks as light grows: under 3 % above 1 % of full scale, under 1 % above 25 % (3 x half a code / 161)
    for floor, limit in ((655, 0.03), (16384, 0.01)):
        bright = linear >= floor
        rel = np.abs(back[bright] - linear[bright]) / linear[bright]
        assert rel.max() < limit


def _source(scene: bool, w: int = 3000, h: int = 2000) -> decode.Source:
    rng = np.random.default_rng(7)
    linear = rng.integers(0, 65535, (h, w, 3), dtype=np.uint16)
    return decode.Source(linear, scene, (w, h))


def test_a_preview_is_at_most_2000_px_and_says_what_it_is():
    data = preview.from_source(_source(True, 3000, 2000))
    back = preview.read(data)
    assert back.linear.shape == (1333, 2000, 3) and back.linear.dtype == np.uint16
    assert back.scene_referred is True and back.full_size == (3000, 2000)
    small = preview.read(preview.from_source(_source(False, 800, 600)))
    assert small.linear.shape == (600, 800, 3) and small.scene_referred is False


def test_a_reduced_panorama_reports_the_original_size():
    src = _source(True, 1000, 400)
    src = decode.Source(src.linear, True, (1000, 400), reduced=4)
    assert preview.read(preview.from_source(src)).full_size == (4000, 1600)


def test_what_is_not_a_preview_is_refused(tmp_path):
    plain = io.BytesIO()
    Image.new("RGB", (4, 4)).save(plain, "PNG")
    for data in (plain.getvalue(), b"not an image", b""):
        with pytest.raises(preview.PreviewError):
            preview.read(data)


def test_a_jpeg_photo_makes_a_preview_with_the_same_edit(tmp_path):
    # a smooth picture, as a photo is: the stored preview edits like the exact data, within 2 steps
    y, x = np.mgrid[0:1200, 0:1800]
    rgb = np.stack([x * 255 // 1800, y * 255 // 1200, (x + y) * 255 // 3000], axis=-1).astype(np.uint8)
    photo = tmp_path / "IMG.jpg"
    Image.fromarray(rgb).save(photo, "JPEG", quality=95)
    data = preview.make(photo)
    back = preview.read(data)
    exact = decode.load_source(photo)
    assert back.full_size == exact.full_size == (1800, 1200) and back.scene_referred is False
    settings = develop.EditSettings(exposure=1.0, shadows=60, highlights=-60)
    want = develop.render_full(exact.linear, settings, False).astype(np.int16)
    got = develop.render_full(back.linear, settings, False).astype(np.int16)
    assert np.abs(got - want).max() <= 2
