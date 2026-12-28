"""A panorama as a file: which photos go in, its name, what it carries, and that nothing is ever replaced."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from PIL import Image

from fotothiki.core import panofile, panorama, photoinfo
from fotothiki.core.develop import EditSettings

_EXIF_IFD, _TAKEN, _DATETIME, _SOFTWARE = 0x8769, 0x9003, 0x0132, 0x0131


def shot(path: Path, taken: str | None = "2026:07:14 18:02:11", colour=(90, 120, 150)) -> Path:
    image = Image.new("RGB", (60, 40), colour)
    exif = Image.Exif()
    if taken:
        exif[_DATETIME] = taken
        exif.get_ifd(_EXIF_IFD)[_TAKEN] = taken
        exif[0x0110] = "ILCE-7C"
    image.save(path, quality=90, exif=exif.tobytes())
    return path


def gradient(w: int = 300, h: int = 120) -> np.ndarray:
    x = np.linspace(0, 255, w, dtype=np.uint8)
    return np.stack([np.tile(x, (h, 1)), np.full((h, w), 90, np.uint8), np.tile(x[::-1], (h, 1))], axis=-1)


# ---- which photos ---------------------------------------------------------------------------------
def test_a_raw_photo_and_its_jpeg_count_once(tmp_path):
    a, b = tmp_path / "A1.ARW", tmp_path / "A2.ARW"
    picked = panofile.frames([tmp_path / "A1.jpg", a, tmp_path / "A1_edited.jpg", b, tmp_path / "A3.jpg", b])
    assert picked == [a, b, tmp_path / "A3.jpg"]


def test_the_same_name_in_another_folder_is_another_photo(tmp_path):
    raw, other = tmp_path / "one" / "A1.ARW", tmp_path / "two" / "A1.jpg"
    assert panofile.frames([raw, other]) == [raw, other]


def test_the_name_is_the_first_photos_with_pano(tmp_path):
    assert panofile.target(tmp_path / "A7C01216.ARW") == tmp_path / "A7C01216-Pano.jpg"
    assert panofile.target(tmp_path / "IMG_1.jpeg").name == "IMG_1-Pano.jpg"


def test_raw_photos_are_scene_referred_and_a_mix_is_not(tmp_path):
    assert panofile.scene_referred([tmp_path / "a.ARW", tmp_path / "b.dng"])
    assert not panofile.scene_referred([tmp_path / "a.ARW", tmp_path / "b.jpg"])


# ---- reading ---------------------------------------------------------------------------------------
def test_small_and_full_copies_are_linear_and_the_photo_is_not_touched(tmp_path):
    path = tmp_path / "big.jpg"
    Image.fromarray(np.tile(gradient(), (20, 8, 1))).save(path, quality=92)  # 2400 x 2400
    before = path.read_bytes()
    copy, size = panofile.small(path)
    assert size == (2400, 2400) and copy.dtype == np.uint16
    assert copy.shape[0] * copy.shape[1] <= panofile.PREVIEW_PIXELS * 1.01
    assert panofile.full(path).shape == (2400, 2400, 3)
    assert path.read_bytes() == before


# ---- the picture -----------------------------------------------------------------------------------
def test_the_picture_is_cut_to_the_rectangle_and_left_whole_without_one():
    linear = np.full((40, 100, 3), 20000, np.uint16)
    mask = np.full((40, 100), 255, np.uint8)
    joined = panorama.Panorama(linear, mask)
    assert panofile.picture(joined, None, False).shape == (40, 100, 3)
    cut = panofile.picture(joined, (10, 5, 70, 30), False)
    assert cut.shape == (30, 70, 3) and cut.dtype == np.uint8


def test_a_panorama_starts_with_the_first_photos_sliders_only():
    from dataclasses import replace

    from fotothiki.core.crop import CropSettings

    first = replace(EditSettings(), exposure=0.7, shadows=30, crop=replace(CropSettings(), angle=3.0))
    look = panofile.look(first)
    assert look.exposure == 0.7 and look.shadows == 30
    assert look.crop == CropSettings() and look.spots == () and look.lens == EditSettings().lens
    assert panofile.look(EditSettings()).is_default()


def test_a_panorama_takes_the_first_photos_preset_colours():
    from dataclasses import replace

    from fotothiki.core.grade import Grade

    first = replace(EditSettings(), grade=replace(Grade(), saturation=-100, temp=12), preset="Soft mono")
    look = panofile.look(first)
    assert look.grade == first.grade and look.preset == "Soft mono"
    assert look == EditSettings().with_look(first)  # all that Copy and Paste carry, the lens fix apart


# ---- writing ---------------------------------------------------------------------------------------
def test_the_panorama_is_a_jpeg_next_to_the_first_photo_with_its_date(tmp_path):
    first = shot(tmp_path / "IMG_1.jpg")
    os.utime(first, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    before = first.read_bytes()
    made = panofile.write(gradient(), first)
    assert made == tmp_path / "IMG_1-Pano.jpg"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["IMG_1-Pano.jpg", "IMG_1.jpg"]  # no temporary file left
    assert first.read_bytes() == before
    with Image.open(made) as image:
        assert image.format == "JPEG" and image.size == (300, 120)
        assert image.info.get("icc_profile")
        exif = image.getexif()
        assert exif[_SOFTWARE] == panofile.SOFTWARE
        assert exif.get_ifd(_EXIF_IFD)[_TAKEN] == "2026:07:14 18:02:11"
        assert np.abs(np.asarray(image.convert("RGB")).astype(int) - gradient()).mean() < 2.0
    assert made.stat().st_mtime_ns == first.stat().st_mtime_ns  # it sorts by date next to its photos
    if os.name != "nt":
        assert made.stat().st_mode & 0o777 == first.stat().st_mode & 0o666  # readable as its photos are
    info = photoinfo.read(made)
    assert info.taken is not None and info.taken.year == 2026 and "ILCE-7C" in (info.camera or "")


def test_a_name_that_is_taken_is_never_replaced(tmp_path):
    first = shot(tmp_path / "IMG_1.jpg")
    taken = tmp_path / "IMG_1-Pano.jpg"
    taken.write_bytes(b"somebody's photo")
    second = panofile.write(gradient(), first)
    third = panofile.write(gradient(), first)
    assert (second.name, third.name) == ("IMG_1-Pano-2.jpg", "IMG_1-Pano-3.jpg")
    assert taken.read_bytes() == b"somebody's photo"


def test_a_photo_without_a_date_still_gets_its_panorama(tmp_path):
    first = shot(tmp_path / "plain.jpg", taken=None)
    made = panofile.write(gradient(), first)
    with Image.open(made) as image:
        assert image.getexif()[_SOFTWARE] == panofile.SOFTWARE


def test_nothing_is_left_behind_when_writing_fails(tmp_path, monkeypatch):
    first = shot(tmp_path / "IMG_1.jpg")

    def refuse(tmp, final):
        raise OSError("disk full")

    monkeypatch.setattr(panofile, "publish_new", refuse)
    try:
        panofile.write(gradient(), first)
    except OSError:
        pass
    else:
        raise AssertionError("the error was swallowed")
    assert [p.name for p in tmp_path.iterdir()] == ["IMG_1.jpg"]
