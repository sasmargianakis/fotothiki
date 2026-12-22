import os
import sys
import threading
from pathlib import Path

import pytest
from PIL import Image

from fotothiki.core import export as ex
from fotothiki.core.develop import EditSettings
from fotothiki.core.export import (
    FIT_BORDER, FIT_CROP, ExportJob, ExportTarget, default_destination, export_photo, fit_image,
    plan_outputs, run_export, target_size,
)
from fotothiki.core.presets import Preset, custom_width_preset, default_presets, original_preset


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "cfg"))


PRESETS = default_presets()
SOURCES = {"landscape": (3000, 2000), "portrait": (2000, 3000), "square": (2000, 2000), "tiny": (300, 200)}


def _solid(size, color=(120, 100, 80)):
    return Image.new("RGB", size, color)


def _make_jpg(path: Path, size=(240, 160), color=(120, 100, 80)):
    path.parent.mkdir(parents=True, exist_ok=True)
    _solid(size, color).save(path, quality=95)
    return path


# ---- sizes -----------------------------------------------------------------
@pytest.mark.parametrize("fit", [FIT_CROP, FIT_BORDER])
@pytest.mark.parametrize("src", SOURCES.values(), ids=SOURCES.keys())
@pytest.mark.parametrize("preset", PRESETS + [custom_width_preset(1600), custom_width_preset(100), original_preset()],
                         ids=lambda p: p.id)
def test_sizes(preset, src, fit):
    img = _solid(src)
    out = fit_image(img, preset, fit)
    assert out.size == target_size(preset, src)
    if preset.mode == "exact":
        assert out.size == (preset.width, preset.height)
    else:
        assert out.width <= src[0] and out.height <= src[1]
        assert abs(out.width / out.height * src[1] - src[0]) <= src[1] / out.height + 1  # aspect within 1 px
        if preset.mode == "long_edge":
            assert max(out.size) <= preset.long_edge
        if preset.mode == "width":
            assert out.width == min(preset.width, src[0])
        if preset.mode == "original":
            assert out.size == src


def test_aspect_within_one_pixel_exact_check():
    out = fit_image(_solid((3001, 1999)), custom_width_preset(1600), FIT_CROP)
    assert out.width == 1600
    assert abs(out.height - 1999 * 1600 / 3001) <= 1


def test_never_upscale_non_exact():
    assert target_size(custom_width_preset(1600), (300, 200)) == (300, 200)
    p = Preset("x", "", "x", "long_edge", long_edge=2048)
    assert target_size(p, (300, 200)) == (300, 200)


@pytest.mark.parametrize("src", [(301, 199), (199, 301), (1001, 1000), (17, 5000)])
@pytest.mark.parametrize("fit", [FIT_CROP, FIT_BORDER])
def test_odd_sizes_exact(src, fit):
    p = Preset("e", "", "e", "exact", width=101, height=77)
    assert fit_image(_solid(src), p, fit).size == (101, 77)


# ---- crop / border ----------------------------------------------------------
def _striped(size):
    """Red left third, green middle, blue right third (wide image)."""
    img = Image.new("RGB", size)
    w, h = size
    for x in range(w):
        c = (255, 0, 0) if x < w // 3 else (0, 255, 0) if x < 2 * w // 3 else (0, 0, 255)
        for y in range(h):
            img.putpixel((x, y), c)
    return img


def test_crop_is_centred():
    p = Preset("sq", "", "sq", "exact", width=100, height=100)
    out = fit_image(_striped((300, 100)), p, FIT_CROP)
    # the centre square of a 300x100 image is the green third (100..200)
    assert out.size == (100, 100)
    assert out.getpixel((50, 50)) == (0, 255, 0)
    assert out.getpixel((2, 50)) == (0, 255, 0)
    assert out.getpixel((97, 50)) == (0, 255, 0)


def test_crop_vertical_centre():
    img = Image.new("RGB", (100, 300), (255, 0, 0))
    img.paste((0, 255, 0), (0, 100, 100, 200))
    p = Preset("sq", "", "sq", "exact", width=50, height=50)
    out = fit_image(img, p, FIT_CROP)
    for y in (2, 47):
        r, g, b = out.getpixel((25, y))
        assert r < 10 and g > 245 and b < 10


def test_border_keeps_whole_photo_and_pads_black():
    p = Preset("s", "", "s", "exact", width=100, height=100)
    out = fit_image(_striped((300, 100)), p, FIT_BORDER)
    assert out.size == (100, 100)
    assert out.getpixel((50, 5)) == (0, 0, 0) and out.getpixel((50, 95)) == (0, 0, 0)
    assert out.getpixel((2, 50)) == (255, 0, 0)    # left of photo kept
    assert out.getpixel((97, 50)) == (0, 0, 255)   # right of photo kept
    assert out.getpixel((50, 50)) == (0, 255, 0)


# ---- plan_outputs -----------------------------------------------------------
def test_plan_paths_and_collisions(tmp_path):
    photos = [Path("/a/DSC1.ARW"), Path("/a/DSC1.JPG"), Path("/b/DSC1.ARW"), Path("/a/OTHER.JPG")]
    presets = [PRESETS[0], PRESETS[1]]
    dest = tmp_path / "export"
    t = plan_outputs(photos, presets, dest, "jpeg")
    assert len(t) == 8
    names = [x.path.name for x in t if x.preset is PRESETS[0]]
    assert names == ["DSC1.jpg", "DSC1-2.jpg", "DSC1-3.jpg", "OTHER.jpg"]
    assert t[0].path == dest / "facebook-feed" / "DSC1.jpg"
    assert t[1].path == dest / "facebook-story" / "DSC1.jpg"
    assert plan_outputs(photos, presets, dest, "jpeg") == t
    assert plan_outputs(photos, presets, dest, "webp")[0].path.suffix == ".webp"


def test_plan_existing_files_are_replaced(tmp_path):
    dest = tmp_path / "export"
    (dest / "facebook-feed").mkdir(parents=True)
    (dest / "facebook-feed" / "A.jpg").write_bytes(b"old")
    t = plan_outputs([Path("/x/A.JPG")], [PRESETS[0]], dest, "jpeg")
    assert t[0].path.name == "A.jpg"


def test_default_destination(tmp_path):
    assert default_destination(tmp_path) == tmp_path / "export"


# ---- export_photo -----------------------------------------------------------
def test_export_writes_jpeg_and_webp(tmp_path):
    src = _make_jpg(tmp_path / "in" / "a.jpg", (400, 300))
    presets = [p for p in PRESETS if p.id in ("instagram-portrait", "facebook-feed")] + [custom_width_preset(200)]
    for fmt, ext in (("jpeg", ".jpg"), ("webp", ".webp")):
        dest = tmp_path / f"out-{fmt}"
        targets = plan_outputs([src], presets, dest, fmt)
        export_photo(src, EditSettings(), targets, fmt, 85, FIT_CROP)
        sizes = {}
        for t in targets:
            assert t.path.suffix == ext
            with Image.open(t.path) as im:
                sizes[t.preset.id] = im.size
                assert im.mode == "RGB"
                assert im.info.get("icc_profile")
                assert set(im.getexif()) <= {0x0131}  # nothing of the camera's; only the app's own mark (review #7)
                assert str(im.getexif().get(0x0131, "")).startswith("Fotothiki export ")
        assert sizes["instagram-portrait"] == (1080, 1350)
        assert sizes["facebook-feed"] == (400, 300)
        assert sizes["custom-200w"] == (200, 150)
        assert not [p for p in dest.rglob("*") if p.name.endswith(".tmp")]


def test_jpeg_is_progressive(tmp_path):
    src = _make_jpg(tmp_path / "a.jpg")
    t = plan_outputs([src], [original_preset()], tmp_path / "o", "jpeg")
    export_photo(src, EditSettings(), t, "jpeg", 90, FIT_CROP)
    with Image.open(t[0].path) as im:
        assert im.info.get("progressive") or im.info.get("progression")


def test_edits_applied(tmp_path):
    src = _make_jpg(tmp_path / "a.jpg", color=(90, 90, 90))
    means = {}
    for ev in (0.0, 1.0):
        t = plan_outputs([src], [original_preset()], tmp_path / f"o{ev}", "jpeg")
        export_photo(src, EditSettings(exposure=ev), t, "jpeg", 95, FIT_CROP)
        with Image.open(t[0].path) as im:
            means[ev] = im.getpixel((10, 10))[0]
    assert means[1.0] > means[0.0] + 10


def test_single_decode_for_many_targets(tmp_path, monkeypatch):
    src = _make_jpg(tmp_path / "a.jpg")
    calls = []
    real = ex.load_source
    monkeypatch.setattr(ex, "load_source", lambda p, *a, **k: (calls.append(p), real(p, *a, **k))[1])
    t = plan_outputs([src], PRESETS, tmp_path / "o", "jpeg")
    export_photo(src, EditSettings(), t, "jpeg", 80, FIT_BORDER)
    assert len(calls) == 1
    assert all(x.path.exists() for x in t)


def test_refuses_to_overwrite_source(tmp_path):
    src = _make_jpg(tmp_path / "a.jpg")
    before = src.read_bytes()
    with pytest.raises(ValueError):
        export_photo(src, EditSettings(), [ExportTarget(src, original_preset(), src)], "jpeg", 90, FIT_CROP)
    # a symlink / alternate spelling of the same file is caught too
    alt = tmp_path / "sub" / ".." / "a.jpg"
    with pytest.raises(ValueError):
        export_photo(src, EditSettings(), [ExportTarget(src, original_preset(), alt)], "jpeg", 90, FIT_CROP)
    link = tmp_path / "link.jpg"
    # (on Windows a symlink needs a privilege, so another name of the file is a hard link there)
    (os.link if sys.platform == "win32" else os.symlink)(src, link)
    with pytest.raises(ValueError):
        export_photo(src, EditSettings(), [ExportTarget(src, original_preset(), link)], "jpeg", 90, FIT_CROP)
    assert src.read_bytes() == before


def test_batch_refuses_to_overwrite_another_source(tmp_path):
    a = _make_jpg(tmp_path / "a.jpg")
    b = _make_jpg(tmp_path / "b.jpg")
    jobs = [ExportJob(a, EditSettings(), [ExportTarget(a, original_preset(), tmp_path / "ok" / "a.jpg")]),
            ExportJob(b, EditSettings(), [ExportTarget(b, original_preset(), a)])]
    before = a.read_bytes()
    report = run_export(jobs, "jpeg", 90, FIT_CROP, workers=1)
    assert a.read_bytes() == before
    assert [f[0] for f in report.failed] == [b]
    assert (tmp_path / "ok" / "a.jpg") in report.written


# ---- run_export -------------------------------------------------------------
def _jobs(tmp_path, srcs, presets, fmt="jpeg"):
    dest = tmp_path / "export"
    targets = plan_outputs(srcs, presets, dest, fmt)
    return [ExportJob(s, EditSettings(), [t for t in targets if t.photo == s]) for s in srcs]


def test_run_export_progress_and_corrupt(tmp_path):
    good = [_make_jpg(tmp_path / f"g{i}.jpg") for i in range(3)]
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not an image")
    srcs = [good[0], bad, good[1], good[2]]
    presets = [PRESETS[0], PRESETS[2]]
    events = []
    report = run_export(_jobs(tmp_path, srcs, presets), "jpeg", 85, FIT_CROP,
                        progress=lambda d, t, p: events.append((d, t, p)), workers=2)
    assert len(report.written) == 6 and not report.cancelled
    assert [f[0] for f in report.failed] == [bad] and report.failed[0][1]
    assert sorted(e[0] for e in events) == [1, 2, 3, 4, 5, 6]
    assert {e[1] for e in events} == {8}
    assert {e[2] for e in events} == set(report.written)
    assert all(p.exists() for p in report.written)


def test_run_export_cancel(tmp_path):
    srcs = [_make_jpg(tmp_path / f"g{i}.jpg") for i in range(6)]
    cancel = threading.Event()

    def progress(done, total, path):
        cancel.set()

    report = run_export(_jobs(tmp_path, srcs, [PRESETS[0], PRESETS[2]]), "jpeg", 80, FIT_CROP,
                        progress=progress, cancel=cancel, workers=1)
    assert report.cancelled
    assert 1 <= len(report.written) < 12
    assert not report.failed


def test_run_export_cancel_before_start(tmp_path):
    srcs = [_make_jpg(tmp_path / "a.jpg")]
    cancel = threading.Event()
    cancel.set()
    report = run_export(_jobs(tmp_path, srcs, [PRESETS[0]]), "jpeg", 80, FIT_CROP, cancel=cancel)
    assert report.cancelled and not report.written


# ---- real RAW ----------------------------------------------------------------
@pytest.mark.skipif(not os.environ.get("FOTOTHIKI_TEST_RAW"), reason="FOTOTHIKI_TEST_RAW not set")
def test_real_raw(tmp_path):
    raw = Path(os.environ["FOTOTHIKI_TEST_RAW"]).expanduser()
    preset = next(p for p in PRESETS if p.id == "instagram-portrait")
    t = plan_outputs([raw], [preset], tmp_path / "export", "webp")
    export_photo(raw, EditSettings(shadows=30), t, "webp", 85, FIT_CROP)
    with Image.open(t[0].path) as im:
        assert im.size == (1080, 1350) and im.mode == "RGB"


def test_export_applies_the_lens_correction(tmp_path):
    import numpy as np
    from fotothiki.core.lens import LensSettings

    src = tmp_path / "g.jpg"
    img = np.zeros((160, 240, 3), np.uint8)
    img[:, ::20] = 255  # vertical stripes: a correction moves them
    Image.fromarray(img).save(src, quality=95)
    plain = ex.render_photo(src, EditSettings())
    fixed = ex.render_photo(src, EditSettings(lens=LensSettings(on=True)))
    assert fixed.size == plain.size == (240, 160)
    assert np.abs(np.asarray(fixed).astype(int) - np.asarray(plain).astype(int)).mean() > 5
    same = ex.render_photo(src, EditSettings(lens=LensSettings(on=False, amount=40)))
    assert np.array_equal(np.asarray(same), np.asarray(plain))


# ---- review #7: a library photo at the target name is never replaced -------------------------------------------
def test_export_never_replaces_a_library_photo_at_the_target_name(tmp_path):
    src = _make_jpg(tmp_path / "x.jpg")
    other = _make_jpg(tmp_path / "lib" / "original" / "x.jpg", color=(200, 10, 10))  # an unrelated photo
    before = other.read_bytes()
    t = plan_outputs([src], [original_preset()], tmp_path / "lib", "jpeg")
    assert t[0].path == other
    seen = []
    export_photo(src, EditSettings(), t, "jpeg", 90, FIT_CROP, on_written=seen.append)
    assert other.read_bytes() == before
    assert seen == [tmp_path / "lib" / "original" / "x-2.jpg"] and seen[0].exists()


def test_re_exporting_the_same_photo_replaces_its_own_earlier_export(tmp_path):
    src = _make_jpg(tmp_path / "x.jpg")
    t = plan_outputs([src], [original_preset()], tmp_path / "out", "jpeg")
    export_photo(src, EditSettings(), t, "jpeg", 90, FIT_CROP)
    first = t[0].path.read_bytes()
    seen = []
    export_photo(src, EditSettings(exposure=1.0), t, "jpeg", 90, FIT_CROP, on_written=seen.append)
    assert seen == [t[0].path] and t[0].path.read_bytes() != first
    assert sorted(p.name for p in t[0].path.parent.iterdir()) == ["x.jpg"]  # no x-2, no leftovers


def test_another_photos_export_is_not_replaced(tmp_path):
    a = _make_jpg(tmp_path / "a" / "x.jpg")
    b = _make_jpg(tmp_path / "b" / "x.jpg", color=(1, 2, 3))
    dest = tmp_path / "out"
    export_photo(a, EditSettings(), plan_outputs([a], [original_preset()], dest, "jpeg"), "jpeg", 90, FIT_CROP)
    kept = (dest / "original" / "x.jpg").read_bytes()
    export_photo(b, EditSettings(), plan_outputs([b], [original_preset()], dest, "jpeg"), "jpeg", 90, FIT_CROP)
    assert (dest / "original" / "x.jpg").read_bytes() == kept
    assert (dest / "original" / "x-2.jpg").exists()


def test_a_file_that_appears_while_exporting_is_not_replaced(tmp_path, monkeypatch):
    import fotothiki.core.export as ex

    src = _make_jpg(tmp_path / "x.jpg")
    t = plan_outputs([src], [original_preset()], tmp_path / "out", "jpeg")
    real = ex.publish_new

    state = []

    def late(tmp, final):
        if not state:
            state.append(1)
            final.write_bytes(b"theirs")  # created after the name was checked
        return real(tmp, final)

    monkeypatch.setattr(ex, "publish_new", late)
    seen = []
    export_photo(src, EditSettings(), t, "jpeg", 90, FIT_CROP, on_written=seen.append)
    assert t[0].path.read_bytes() == b"theirs" and seen and seen[0].name == "x-2.jpg"
