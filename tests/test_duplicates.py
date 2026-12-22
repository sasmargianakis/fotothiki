import os
from datetime import datetime

import numpy as np
import pytest
from import_support import fake_raw
from link_support import link_dir, link_file
from fotothiki.core import duplicates as dup
from PIL import Image


def picture(seed, size=(64, 48), shift=(0, 0, 0)):
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 256, (6, 8, 3)).astype(np.int16)
    img = Image.fromarray(small.astype(np.uint8)).resize(size, Image.Resampling.BILINEAR)
    arr = np.asarray(img).astype(np.int16) + np.array(shift)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def save(path, seed=1, size=(64, 48), taken=None, subsec=None, model=None, software=None, shift=(0, 0, 0), quality=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    if subsec:
        exif.get_ifd(0x8769)[0x9291] = subsec
    if model:
        exif[0x0110] = model
    if software:
        exif[0x0131] = software
    picture(seed, size, shift).save(path, quality=quality or (85 if "edit" in path.name else 92), exif=exif)
    return path


@pytest.fixture
def cache(tmp_path):
    c = dup.MetaCache(tmp_path / "dups.sqlite")
    yield c
    c.close()


def names(group):
    return group.original.name, [c.photo.name for c in group.copies]


# ---- names ---------------------------------------------------------------------------------

@pytest.mark.parametrize("stem", ["A_edited", "A_edited-1", "A_edited-2", "A-edit", "A-edit-1", "A-edit-2", "A_EDITED"])
def test_edit_names(stem):
    assert dup.is_edit_name(stem)
    assert dup.base_stem(stem) == "A"


@pytest.mark.parametrize("stem", ["credit", "edit", "A_edited_final", "IMG_edited_final", "A", "edited"])
def test_not_edit_names(stem):
    assert not dup.is_edit_name(stem)


# ---- grouping ------------------------------------------------------------------------------

def test_file_symlinks_are_excluded_from_duplicate_groups(tmp_path):
    save(tmp_path / "Z.jpg", seed=1)
    link_file(tmp_path / "A.jpg", "Z.jpg")
    assert dup.find_in_folder(tmp_path) == []
    (tmp_path / "Y.jpg").write_bytes((tmp_path / "Z.jpg").read_bytes())
    (group,) = dup.find_in_folder(tmp_path)
    assert names(group) == ("Y.jpg", ["Z.jpg"])


def test_identical_files_with_different_names(tmp_path, cache):
    save(tmp_path / "a.jpg", seed=1)
    (tmp_path / "b.jpg").write_bytes((tmp_path / "a.jpg").read_bytes())
    save(tmp_path / "c.jpg", seed=2)
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert names(g) == ("a.jpg", ["b.jpg"])
    assert g.copies[0].kind == dup.KIND_IDENTICAL
    assert g.copies[0].look == dup.LOOK_SAME
    assert g.size_of_copies == g.copies[0].photo.size


def test_edit_copy_looks(tmp_path, cache):
    save(tmp_path / "same.jpg", seed=1)
    save(tmp_path / "same_edited.jpg", seed=1, shift=(1, 0, 0), quality=92)
    save(tmp_path / "slight.jpg", seed=3)
    save(tmp_path / "slight_edited.jpg", seed=3, shift=(3, 3, 3))
    save(tmp_path / "bright.jpg", seed=4)
    save(tmp_path / "bright_edited.jpg", seed=4, shift=(40, 0, -30))
    save(tmp_path / "crop.jpg", seed=5, size=(64, 48))
    save(tmp_path / "crop_edited.jpg", seed=5, size=(40, 48))
    groups = {g.original.name: g for g in dup.find_in_folder(tmp_path, cache=cache)}
    assert len(groups) == 4
    got = {n: g.copies[0] for n, g in groups.items()}
    assert all(c.kind == dup.KIND_EDIT_COPY for c in got.values())
    assert got["same.jpg"].look == dup.LOOK_SAME
    assert got["slight.jpg"].look == dup.LOOK_SLIGHT
    assert got["bright.jpg"].look == dup.LOOK_EDITED  # a colour-only edit counts
    assert got["crop.jpg"].look == dup.LOOK_CROPPED and got["crop.jpg"].difference is None
    assert list(groups) == sorted(groups)


def test_orphan_edited_file_is_no_group(tmp_path, cache):
    save(tmp_path / "X_edited.jpg", seed=1)
    save(tmp_path / "Y.jpg", seed=2)
    assert dup.find_in_folder(tmp_path, cache=cache) == []
    photos = dup.scan_photos(tmp_path)
    assert [p.name for p in dup.edit_orphans(photos)] == ["X_edited.jpg"]


def test_two_orphans_sharing_a_base_link(tmp_path, cache):
    save(tmp_path / "X_edited.jpg", seed=1)
    save(tmp_path / "X_edited-1.jpg", seed=1)
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert {g.original.name, g.copies[0].photo.name} == {"X_edited.jpg", "X_edited-1.jpg"}


def test_two_copies_of_one_original(tmp_path, cache):
    save(tmp_path / "A.jpg", seed=1)
    save(tmp_path / "A_edited.jpg", seed=1)
    save(tmp_path / "a_edited-1.jpg", seed=1, shift=(50, 50, 50))
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert names(g) == ("A.jpg", ["a_edited-1.jpg", "A_edited.jpg"])


def test_original_prefers_raw_then_plain_name(tmp_path, cache):
    fake_raw(tmp_path / "A.ARW", "2026:01:01 10:00:00")
    save(tmp_path / "A.jpg", seed=1)
    save(tmp_path / "A_edited.jpg", seed=1)
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert g.original.name == "A.ARW"
    assert sorted(c.photo.name for c in g.copies) == ["A_edited.jpg"]  # A.jpg is the camera's pair, not a copy


def test_renamed_copy_found_by_capture_time_and_model(tmp_path, cache):
    save(tmp_path / "IMG_1.jpg", seed=1, taken="2026:05:05 12:00:00", model="ILCE-7M3", subsec="123")
    save(tmp_path / "holiday.jpg", seed=1, taken="2026:05:05 12:00:00", model="ILCE-7M3", subsec="123",
         shift=(30, 30, 30))
    save(tmp_path / "other.jpg", seed=7, taken="2026:05:05 12:00:00", model="OTHER", subsec="123")
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert names(g) == ("IMG_1.jpg", ["holiday.jpg"])
    assert g.copies[0].kind == dup.KIND_SAME_SHOT
    assert g.copies[0].look == dup.LOOK_EDITED


def test_burst_frames_are_not_a_group(tmp_path, cache):
    kw = dict(taken="2026:05:05 12:00:00", model="M", software="S")
    save(tmp_path / "f1.jpg", seed=1, **kw)
    save(tmp_path / "f2.jpg", seed=2, **kw)
    assert dup.find_in_folder(tmp_path, cache=cache, looks=False) == []
    save(tmp_path / "f3.jpg", seed=1, **kw)
    (g,) = dup.find_in_folder(tmp_path, cache=cache, looks=False)
    assert names(g) == ("f1.jpg", ["f3.jpg"])


def test_equal_subsec_links_without_a_visual_check(tmp_path, cache):
    kw = dict(taken="2026:05:05 12:00:00", model="M", software="S", subsec="42")
    save(tmp_path / "f1.jpg", seed=1, **kw)
    save(tmp_path / "f2.jpg", seed=2, **kw)
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert g.copies[0].kind == dup.KIND_SAME_SHOT


def test_camera_raw_jpg_pair_is_not_linked(tmp_path, cache):
    fake_raw(tmp_path / "DSC1.ARW", "2026:05:05 12:00:00")
    save(tmp_path / "DSC1.JPG", seed=1, taken="2026:05:05 12:00:00")
    assert dup.find_in_folder(tmp_path, cache=cache) == []
    # a raw and a jpg with different names and the same shot do link
    save(tmp_path / "DSC2.JPG", seed=1, taken="2026:05:05 12:00:00")
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert "DSC1.ARW" in {g.original.name, *(c.photo.name for c in g.copies)}


def test_nothing_links_across_folders(tmp_path, cache):
    save(tmp_path / "one" / "A.jpg", seed=1, taken="2026:05:05 12:00:00", model="M", subsec="1")
    save(tmp_path / "two" / "A.jpg", seed=1, taken="2026:05:05 12:00:00", model="M", subsec="1")
    save(tmp_path / "two" / "B_edited.jpg", seed=1)
    assert [g for _, gs in dup.find_in_tree(tmp_path, cache=cache) for g in gs] == []


def test_find_in_folder_does_not_look_below(tmp_path, cache):
    save(tmp_path / "sub" / "A.jpg", seed=1)
    save(tmp_path / "sub" / "A_edited.jpg", seed=1)
    assert dup.find_in_folder(tmp_path, cache=cache) == []


def test_find_in_tree_walks_subfolders_and_skips_hidden(tmp_path, cache):
    for d in ("a", "a/deep", ".hidden"):
        save(tmp_path / d / "P.jpg", seed=1)
        save(tmp_path / d / "P_edited.jpg", seed=1)
    seen = []
    results = dict(dup.find_in_tree(tmp_path, cache=cache, progress=lambda f, d, t: seen.append((d, t))))
    assert set(results) == {tmp_path / "a", tmp_path / "a" / "deep"}
    assert all(len(gs) == 1 for gs in results.values())
    assert seen[0] == (0, 2) and seen[-1] == (2, 2)


def test_duplicate_discovery_skips_directory_cycles(tmp_path, monkeypatch):
    save(tmp_path / "album/a.jpg")
    for name in ("back", "again"):
        link_dir(tmp_path / "album" / name, tmp_path)
    real = dup.scan_photos
    visits = []

    def bounded(folder, **kwargs):
        visits.append(folder)
        assert len(visits) <= 2
        return real(folder, **kwargs)

    monkeypatch.setattr(dup, "scan_photos", bounded)
    assert list(dup.find_in_tree(tmp_path)) == [(tmp_path / "album", [])]
    assert visits == [tmp_path, tmp_path / "album"]


def test_cancel_during_duplicate_discovery_stops_before_entering_children(tmp_path, monkeypatch):
    save(tmp_path / "album/a.jpg")
    real = dup.scan_photos
    visits = []

    def scan(folder, **kwargs):
        visits.append(folder)
        return real(folder, **kwargs)

    monkeypatch.setattr(dup, "scan_photos", scan)
    assert list(dup.find_in_tree(tmp_path, cancelled=lambda: bool(visits))) == []
    assert visits == [tmp_path]


def test_cancel_stops_the_tree(tmp_path, cache):
    for d in "ab":
        save(tmp_path / d / "P.jpg", seed=1)
    assert list(dup.find_in_tree(tmp_path, cache=cache, cancelled=lambda: True)) == []


# ---- robustness, looks off -----------------------------------------------------------------

def test_corrupt_files_do_not_raise(tmp_path, cache):
    (tmp_path / "bad.jpg").write_bytes(b"\x00" * 50)
    (tmp_path / "bad_edited.jpg").write_bytes(b"not a jpeg")
    assert dup.read_meta(tmp_path / "bad.jpg") == dup.EMPTY_META
    assert dup.fingerprint(tmp_path / "bad.jpg") is None
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert g.copies[0].look == dup.LOOK_UNKNOWN


def test_looks_off_still_groups(tmp_path, cache, monkeypatch):
    monkeypatch.setattr(dup, "_compute_fingerprint", lambda p: pytest.fail("decoded"))
    save(tmp_path / "A.jpg", seed=1)
    save(tmp_path / "A_edited.jpg", seed=1)
    (g,) = dup.find_in_folder(tmp_path, looks=False, cache=cache)
    assert g.copies[0].look == dup.LOOK_UNKNOWN and g.copies[0].difference is None


def test_metadata_read(tmp_path):
    save(tmp_path / "a.jpg", taken="2026:05:05 12:00:01", subsec="07", model=" ILCE ", software="Adobe", size=(30, 20))
    m = dup.read_meta(tmp_path / "a.jpg")
    assert m == dup.ShotMeta(datetime(2026, 5, 5, 12, 0, 1), "07", "ILCE", "Adobe", 30, 20)
    fake_raw(tmp_path / "r.ARW", "2026:05:05 12:00:02")
    assert dup.read_meta(tmp_path / "r.ARW").taken == datetime(2026, 5, 5, 12, 0, 2)
    save(tmp_path / "plain.jpg")
    assert dup.read_meta(tmp_path / "plain.jpg").taken is None  # never the mtime


def test_fingerprint_is_rgb_and_upright(tmp_path):
    save(tmp_path / "a.jpg", size=(80, 40))
    fp = dup.fingerprint(tmp_path / "a.jpg")
    assert fp.pixels.shape == (32, 32, 3) and fp.pixels.dtype == np.uint8
    assert fp.aspect == pytest.approx(2.0)


# ---- cache ---------------------------------------------------------------------------------

def test_cache_hit_then_miss_after_change(tmp_path, cache, monkeypatch):
    calls = {"meta": 0, "fp": 0}
    real_meta, real_fp = dup.read_meta, dup._compute_fingerprint

    def meta(p):
        calls["meta"] += 1
        return real_meta(p)

    def fp(p):
        calls["fp"] += 1
        return real_fp(p)

    monkeypatch.setattr(dup, "read_meta", meta)
    monkeypatch.setattr(dup, "_compute_fingerprint", fp)
    save(tmp_path / "A.jpg", seed=1)
    save(tmp_path / "A_edited.jpg", seed=1)
    first = dup.find_in_folder(tmp_path, cache=cache)
    assert calls == {"meta": 2, "fp": 2}
    second = dup.find_in_folder(tmp_path, cache=cache)
    assert calls == {"meta": 2, "fp": 2}
    assert [(g.original, g.copies) for g in first] == [(g.original, g.copies) for g in second]
    p = tmp_path / "A_edited.jpg"
    save(p, seed=1, shift=(60, 60, 60))
    (g,) = dup.find_in_folder(tmp_path, cache=cache)
    assert calls == {"meta": 3, "fp": 3}
    assert g.copies[0].look == dup.LOOK_EDITED


def test_cache_persists_between_instances(tmp_path):
    db = tmp_path / "x.sqlite"
    save(tmp_path / "p" / "A.jpg", seed=1, taken="2026:05:05 12:00:00")
    photo = dup.scan_photos(tmp_path / "p")[0]
    c = dup.MetaCache(db)
    c.put_meta(photo, dup.ShotMeta(datetime(2020, 1, 1), "1", "m", "s", 3, 4))
    c.put_sha1(photo, "abc")
    c.close()
    c = dup.MetaCache(db)
    assert c.get_meta(photo).model == "m"
    assert c.get_sha1(photo) == "abc"
    os.utime(photo.path, ns=(1, 1))
    changed = dup.scan_photos(tmp_path / "p")[0]
    assert c.get_meta(changed) is None and c.get_sha1(changed) is None
    c.close()


def test_broken_cache_degrades_to_none(tmp_path):
    bad = tmp_path / "notadir" / "x.sqlite"
    (tmp_path / "notadir").write_text("a file, not a folder")
    c = dup.MetaCache(bad)
    assert not c.enabled
    save(tmp_path / "A.jpg", seed=1)
    save(tmp_path / "A_edited.jpg", seed=1)
    assert len(dup.find_in_folder(tmp_path, cache=c)) == 1


def test_default_cache_lives_in_the_cache_dir(cache_dir):
    c = dup.MetaCache()
    c.close()
    assert (cache_dir / "duplicates.sqlite").exists()


def test_camera_pair_stays_out_of_an_edited_copys_group(tmp_path, cache):
    """A.ARW + A.jpg + A_edited.jpg: the edited copy belongs to the raw; the camera's own jpg is not a copy."""
    fake_raw(tmp_path / "A.ARW", "2026:01:01 10:00:00")
    save(tmp_path / "A.jpg", seed=3)
    save(tmp_path / "A_edited.jpg", seed=3, shift=(9, 9, 9))
    (group,) = dup.find_in_folder(tmp_path, cache=cache)
    assert group.original.name == "A.ARW"
    assert [c.photo.name for c in group.copies] == ["A_edited.jpg"]


def test_a_copy_of_the_cameras_jpg_gets_its_own_group(tmp_path, cache):
    """A.ARW + A.jpg + A_edited.jpg, and a byte-for-byte copy of A.jpg under another name: the edited copy
    belongs to the raw, and the camera's jpg and its copy are a group of their own."""
    fake_raw(tmp_path / "A.ARW", "2026:01:01 10:00:00")
    save(tmp_path / "A.jpg", seed=3)
    save(tmp_path / "A_edited.jpg", seed=3, shift=(9, 9, 9))
    (tmp_path / "other.jpg").write_bytes((tmp_path / "A.jpg").read_bytes())
    groups = dup.find_in_folder(tmp_path, cache=cache)
    assert sorted(names(g) for g in groups) == [("A.ARW", ["A_edited.jpg"]), ("A.jpg", ["other.jpg"])]
    assert groups[1].copies[0].kind == dup.KIND_IDENTICAL
