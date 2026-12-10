"""DNG files too big for LibRaw in one piece (stitched panoramas), with small synthetic stand-ins."""

import numpy as np
import pytest
import rawpy

from dng_support import refuse_by_path, scene, write_linear_dng
from fotothiki.core import decode, develop, export, largedng, thumbnails
from fotothiki.core.develop import EditSettings


def develop_whole(path):
    with rawpy.imread(str(path)) as raw:
        return decode._develop(raw)


@pytest.fixture
def too_big(monkeypatch):
    return refuse_by_path(monkeypatch)


def test_read_layout_finds_the_tiled_picture_behind_the_preview(tmp_path):
    path = write_linear_dng(tmp_path / "pano.dng", scene(100, 70), tile=(32, 16))
    layout = largedng.read_layout(path)
    assert (layout.width, layout.height) == (100, 70)
    assert (layout.tile_width, layout.tile_length) == (32, 16)
    assert (layout.tiles_across, layout.tile_rows) == (4, 5)
    assert len(layout.tile_offsets) == 20


@pytest.mark.parametrize("kwargs, reason", [
    ({"mosaic": True}, "mosaic"),
    ({"tiled": False}, "tiles"),
])
def test_read_layout_refuses_what_cannot_be_cut_into_bands(tmp_path, kwargs, reason):
    path = write_linear_dng(tmp_path / "x.dng", scene(64, 48), **kwargs)
    with pytest.raises(largedng.NotTiledLinearDng, match=reason):
        largedng.read_layout(path)


def test_read_layout_refuses_a_plain_tiff(tmp_path):
    from PIL import Image

    path = tmp_path / "x.tif"
    Image.new("RGB", (40, 30)).save(path)
    with pytest.raises(largedng.NotTiledLinearDng):
        largedng.read_layout(path)


@pytest.mark.parametrize("size, tile", [((100, 70), (32, 16)), ((100, 103), (32, 16)), ((90, 64), (48, 8))])
@pytest.mark.parametrize("factor", [1, 2, 3, 4])
def test_bands_put_together_match_the_whole_picture(tmp_path, size, tile, factor):
    path = write_linear_dng(tmp_path / "pano.dng", scene(*size), tile=tile)
    whole = largedng._shrink(develop_whole(path), factor)
    banded = largedng.decode(path, factor, decode._develop, band_pixels=10)  # as many bands as allowed
    assert banded.shape == (size[1] // factor, size[0] // factor, 3)
    assert np.array_equal(banded, whole)
    one_thread = largedng.decode(path, factor, decode._develop, band_pixels=10, workers=1)
    assert np.array_equal(one_thread, whole)


def test_every_band_is_tall_enough_for_libraw_and_a_whole_number_of_blocks(tmp_path):
    path = write_linear_dng(tmp_path / "pano.dng", scene(100, 103), tile=(32, 8))
    layout = largedng.read_layout(path)
    for factor in (1, 2, 3, 5):
        todo = largedng.bands(layout, factor, band_pixels=1)
        assert [first for first, _ in todo] == sorted({first for first, _ in todo})
        assert sum(rows for _, rows in todo) == layout.tile_rows
        for first, rows in todo:
            height = min(layout.height - first * 8, rows * 8)
            assert height >= 22
            if first + rows < layout.tile_rows:
                assert height % factor == 0


def test_shrink_averages_blocks_and_drops_the_part_block():
    rgb = np.arange(5 * 7 * 3, dtype=np.uint16).reshape(5, 7, 3)
    small = largedng._shrink(rgb, 2)
    assert small.shape == (2, 3, 3)
    assert small[0, 0, 0] == round(rgb[:2, :2, 0].mean())


def test_reduction_for_keeps_ordinary_photos_whole():
    assert decode.reduction_for(6048, 4024) == 1        # 24 MP
    assert decode.reduction_for(9504, 6336) == 1        # 60 MP
    assert decode.reduction_for(27200, 11015) == 3      # the 300 MP panorama: 9066 x 3671
    assert decode.reduction_for(100, 100, max_pixels=2500) == 2


def test_load_source_falls_back_to_bands_when_libraw_refuses(tmp_path, monkeypatch, too_big):
    rgb = scene(120, 80)
    path = write_linear_dng(tmp_path / "pano.dng", rgb, tile=(32, 16))
    with too_big(str(path)) as raw:
        whole = decode._develop(raw)
    monkeypatch.setattr(decode, "MAX_WORKING_PIXELS", 60 * 40)  # so the stand-in is "too big": factor 2

    full = decode.load_source(path)
    assert full.reduced == 2
    assert full.full_size == (60, 40)
    assert full.linear.shape == (40, 60, 3) and full.scene_referred
    assert np.array_equal(full.linear, largedng._shrink(whole, 2))

    half = decode.load_source(path, half_size=True)
    assert half.reduced == 2
    assert half.full_size == (60, 40)          # the same "full size" as the full decode
    assert half.linear.shape == (20, 30, 3)


def test_dark_and_bright_bands_keep_one_white_point(tmp_path, monkeypatch, too_big):
    # LibRaw would brighten a band whose brightest pixel is far below white; the bands must not
    # each be brightened on their own
    rgb = scene(64, 96)
    rgb[:48] = 60000
    rgb[48:] //= 4  # a dark lower half, every value under a third of white
    path = write_linear_dng(tmp_path / "pano.dng", rgb, tile=(32, 16))
    monkeypatch.setattr(decode, "MAX_WORKING_PIXELS", 32 * 48)
    monkeypatch.setattr(largedng, "_BAND_PIXELS", 1)  # bands of 32 rows
    with too_big(str(path)) as raw:
        whole = decode._develop(raw, adjust_maximum_thr=0.0)
    assert np.array_equal(decode.load_source(path).linear, largedng._shrink(whole, 2))


def test_load_source_still_reports_files_it_cannot_cut(tmp_path, too_big):
    path = write_linear_dng(tmp_path / "mosaic.dng", scene(64, 48), mosaic=True)
    with pytest.raises(rawpy.LibRawTooBigError):
        decode.load_source(path)


def test_ordinary_photos_are_not_reduced(tmp_path):
    path = write_linear_dng(tmp_path / "small.dng", scene(100, 70))
    source = decode.load_source(path)
    assert source.reduced == 1 and source.full_size == (100, 70)


def test_auto_ignores_the_empty_corners_of_a_panorama():
    picture = scene(300, 120).astype(np.uint16)
    with_corners = scene(300, 120, empty_corners=True)
    kept = with_corners.reshape(-1, 3)
    kept = kept[kept.any(axis=1)]
    # the corners do not drag the result towards "brighten the shadows"
    assert develop.auto_settings(with_corners) == develop.auto_settings(kept[None, :, :])
    assert develop.auto_settings(with_corners).shadows <= develop.auto_settings(picture).shadows + 10


def test_thumbnail_ignores_a_preview_of_another_shape(tmp_path):
    # the stand-in's preview is 64 x 10 (Lightroom's own crop of the panorama); the picture is 2:1
    path = write_linear_dng(tmp_path / "pano.dng", scene(160, 80), preview_size=(64, 10))
    image = thumbnails.render_thumbnail(path)
    assert image.size == (160, 80)


def test_thumbnail_of_a_too_big_panorama(tmp_path, monkeypatch, too_big):
    path = write_linear_dng(tmp_path / "pano.dng", scene(160, 80), preview_size=(64, 10))
    monkeypatch.setattr(decode, "MAX_WORKING_PIXELS", 80 * 40)
    image = thumbnails.render_thumbnail(path)
    assert image.size == (40, 20)  # half of the reduced 80 x 40


def test_export_of_a_too_big_panorama_uses_the_reduced_size(tmp_path, monkeypatch, too_big):
    path = write_linear_dng(tmp_path / "pano.dng", scene(160, 80))
    monkeypatch.setattr(decode, "MAX_WORKING_PIXELS", 80 * 40)
    image = export.render_photo(path, EditSettings(exposure=0.3))
    assert image.size == (80, 40)
