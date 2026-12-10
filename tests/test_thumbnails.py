import os
from pathlib import Path

import pytest
from PIL import Image

from fotothiki.core import paths, thumbnails


def make_asymmetric(path, size=(400, 200), exif_orientation=None):
    """Left half red, right half blue, with a green square in the top-left corner."""
    image = Image.new("RGB", size, (0, 0, 255))
    w, h = size
    image.paste((255, 0, 0), (0, 0, w // 2, h))
    image.paste((0, 255, 0), (0, 0, w // 8, h // 4))
    exif = Image.Exif()
    if exif_orientation:
        exif[0x0112] = exif_orientation
    image.save(path, "JPEG", quality=95, exif=exif)
    return path


def info(path):
    st = path.stat()
    return path, st.st_mtime_ns, st.st_size


def dominant(image, xy):
    return tuple(image.getpixel(xy))


def near(a, b, tol=40):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def test_cache_dir_honours_override(tmp_path, monkeypatch):
    target = tmp_path / "custom"
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(target))
    assert paths.cache_dir() == target and target.is_dir()


def test_long_edge_is_capped_and_aspect_kept(tmp_path):
    src = make_asymmetric(tmp_path / "big.jpg", (3000, 1500))
    image = thumbnails.render_thumbnail(src)
    assert image.mode == "RGB"
    assert max(image.size) <= thumbnails.THUMB_PX
    assert abs(image.width / image.height - 2.0) < 0.02


def test_small_images_are_not_enlarged(tmp_path):
    src = make_asymmetric(tmp_path / "small.jpg", (200, 100))
    assert thumbnails.render_thumbnail(src).size == (200, 100)


def test_png_is_supported(tmp_path):
    src = tmp_path / "a.png"
    Image.new("RGB", (50, 30), (10, 20, 30)).save(src)
    assert thumbnails.render_thumbnail(src).size == (50, 30)


@pytest.mark.parametrize("orientation, expected_size", [(6, (200, 400)), (8, (200, 400)), (3, (400, 200))])
def test_exif_orientation_is_applied(tmp_path, orientation, expected_size):
    src = make_asymmetric(tmp_path / "o.jpg", exif_orientation=orientation)
    image = thumbnails.render_thumbnail(src)
    assert image.size == expected_size
    w, h = image.size
    # Green marker is in the stored top-left; red is the stored left half, blue the right half.
    if orientation == 6:  # rotate 90 clockwise: top-left -> top-right, left half -> top half
        assert near(dominant(image, (w - 8, 6)), (0, 255, 0))
        assert near(dominant(image, (w // 2, 40 + h // 8)), (255, 0, 0))
        assert near(dominant(image, (w // 2, h - 10)), (0, 0, 255))
    elif orientation == 8:  # rotate 90 counter-clockwise: top-left -> bottom-left, left half -> bottom half
        assert near(dominant(image, (6, h - 8)), (0, 255, 0))
        assert near(dominant(image, (w // 2, h - 40)), (255, 0, 0))
        assert near(dominant(image, (w // 2, 10)), (0, 0, 255))
    else:  # 180
        assert near(dominant(image, (w - 8, h - 8)), (0, 255, 0))
        assert near(dominant(image, (w - 40, h // 2)), (255, 0, 0))


def test_thumbnail_is_cached_and_second_call_hits_the_cache(tmp_path):
    src = make_asymmetric(tmp_path / "a.jpg")
    first = thumbnails.ensure_thumbnail(*info(src))
    assert first.is_file() and first.suffix == ".jpg"
    assert first.parent.parent.name == "thumbs" and len(first.parent.name) == 2
    mtime = first.stat().st_mtime_ns
    second = thumbnails.ensure_thumbnail(*info(src))
    assert second == first and second.stat().st_mtime_ns == mtime
    assert not list(first.parent.glob("*.tmp"))
    with Image.open(first) as cached:
        assert cached.size == (400, 200)


def test_changed_source_gets_a_new_cache_path(tmp_path):
    src = make_asymmetric(tmp_path / "a.jpg")
    path, mtime, size = info(src)
    assert thumbnails.thumbnail_path(path, mtime, size) == thumbnails.thumbnail_path(path, mtime, size)
    assert thumbnails.thumbnail_path(path, mtime + 1, size) != thumbnails.thumbnail_path(path, mtime, size)
    assert thumbnails.thumbnail_path(path, mtime, size + 1) != thumbnails.thumbnail_path(path, mtime, size)
    os.utime(src, ns=(mtime + 10**9, mtime + 10**9))
    assert thumbnails.thumbnail_path(*info(src)) != thumbnails.thumbnail_path(path, mtime, size)


def test_corrupt_file_raises_and_writes_nothing(tmp_path, cache_dir):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"this is not a jpeg")
    with pytest.raises(thumbnails.ThumbnailError):
        thumbnails.ensure_thumbnail(*info(bad))
    assert not [p for p in cache_dir.rglob("*") if p.is_file()]
    assert bad.read_bytes() == b"this is not a jpeg"


def test_missing_file_raises(tmp_path):
    with pytest.raises(thumbnails.ThumbnailError):
        thumbnails.ensure_thumbnail(tmp_path / "gone.jpg", 1, 1)


RAW = os.environ.get("FOTOTHIKI_TEST_RAW")


@pytest.mark.skipif(not RAW or not Path(RAW).expanduser().is_file(), reason="FOTOTHIKI_TEST_RAW not set")
def test_real_raw_thumbnail():
    import rawpy

    path = Path(RAW).expanduser()
    image = thumbnails.render_thumbnail(path)
    assert image.mode == "RGB" and max(image.size) <= thumbnails.THUMB_PX
    with rawpy.imread(str(path)) as raw:
        flip = raw.sizes.flip
        stored_landscape = raw.sizes.width >= raw.sizes.height
    upright_landscape = stored_landscape if flip not in (5, 6) else not stored_landscape
    assert (image.width >= image.height) == upright_landscape
    cached = thumbnails.ensure_thumbnail(path, path.stat().st_mtime_ns, path.stat().st_size)
    assert cached.is_file()


def test_thumbnail_applies_the_lens_correction(tmp_path):
    import numpy as np
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.lens import LensSettings

    p = tmp_path / "g.jpg"
    img = np.zeros((200, 300, 3), np.uint8)
    img[:, ::25] = 255
    Image.fromarray(img).save(p, quality=95)
    plain = np.asarray(thumbnails.render_thumbnail(p, EditSettings(exposure=0.01))).astype(int)
    fixed = np.asarray(thumbnails.render_thumbnail(p, EditSettings(exposure=0.01, lens=LensSettings(on=True)))).astype(int)
    assert fixed.shape == plain.shape and np.abs(fixed - plain).mean() > 5
