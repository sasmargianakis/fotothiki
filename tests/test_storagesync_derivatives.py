"""Desktop generation uses existing thumbnail and editing conventions without remote I/O."""

import io

import pytest
from dng_support import scene, write_linear_dng
from PIL import Image, UnidentifiedImageError

from fotothiki.core import preview, thumbnails
from fotothiki.core.storagesync import derivatives, layout, records

HASH = "ab" * 32
EDIT = b'{"edits":{"exposure":1,"crop":{"w":0.5,"aspect":"free"}}}'


def opened(data, fmt):
    image = Image.open(io.BytesIO(data))
    image.load()
    assert image.format == fmt
    return image


def test_version_and_invalidation(tmp_path):
    path = tmp_path / "sea.jpg"
    plain = derivatives.names(path, HASH, None)
    assert plain == (layout.thumb_file(HASH), f"{layout.AREA}/display/v1/ab/{HASH}.webp")
    assert derivatives.names(path, HASH, b'{"tags":["sea"]}') == plain
    assert not set(plain).intersection(derivatives.names(path, HASH, EDIT))
    assert not set(plain).intersection(derivatives.names(path, "c" * 64, None))
    with pytest.raises(layout.LayoutError):
        layout.display_file(HASH, "../test")
    with pytest.raises(layout.LayoutError):
        layout.display_file("bad")


def test_jpeg_orientation_crop_light_and_reuse(tmp_path):
    path = tmp_path / "sea.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (2400, 1200), (90, 90, 90)).save(path, exif=exif)
    before = path.read_bytes()
    fingerprint = records.content_hash(before)
    thumb, display = derivatives.names(path, fingerprint, EDIT)
    files = derivatives.generate(path, fingerprint, EDIT)
    assert set(files) == {thumb, display}
    assert files[thumb] == thumbnails.storage_thumb(path, EDIT)
    assert opened(files[thumb], "JPEG").size == (125, 500)
    image = opened(files[display], "WEBP")
    assert image.size == (512, 2048)
    assert image.getpixel((200, 200))[0] > 105
    assert not image.getexif()
    assert derivatives.generate(path, fingerprint, EDIT, {thumb}) == {display: files[display]}
    assert path.read_bytes() == before
    path.unlink()
    assert derivatives.generate(path, fingerprint, EDIT, set(files)) == {}


def test_small_photo_and_corrupt_input(tmp_path):
    path = tmp_path / "small.jpg"
    Image.new("RGB", (80, 50)).save(path)
    files = derivatives.generate(path, HASH, None)
    assert opened(files[layout.display_file(HASH)], "WEBP").size == (80, 50)
    path.write_bytes(b"broken")
    with pytest.raises(UnidentifiedImageError):
        derivatives.generate(path, HASH, None)


def test_dng_has_one_unedited_png_across_edits(tmp_path):
    path = write_linear_dng(tmp_path / "sample.dng", scene(640, 480))
    plain = derivatives.generate(path, HASH, None)
    thumb, display, raw = derivatives.names(path, HASH, EDIT)
    assert raw == layout.preview_file(HASH)
    assert plain[raw] == preview.make(path)
    assert plain[layout.thumb_file(HASH)] == thumbnails.storage_thumb(path, None)
    for name, data in plain.items():
        assert derivatives.generate(path, HASH, None, set(plain) - {name}) == {name: data}
    assert preview.read(plain[raw]).scene_referred
    edited = derivatives.generate(path, HASH, EDIT, set(plain))
    assert set(edited) == {thumb, display}
    assert opened(edited[display], "WEBP").size == (320, 480)
