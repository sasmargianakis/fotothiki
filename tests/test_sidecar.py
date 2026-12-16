import json
import os
import sys

import pytest
from PIL import Image

from fotothiki.core import sidecar, thumbnails
from fotothiki.core.develop import EditSettings


def photo(tmp_path, name="a.jpg", color=(90, 90, 90)):
    path = tmp_path / name
    Image.new("RGB", (300, 200), color).save(path)
    return path


def test_round_trip_and_layout(tmp_path):
    p = photo(tmp_path)
    other = photo(tmp_path, "b.jpg")
    before = sorted(x.name for x in tmp_path.iterdir())
    s = EditSettings(exposure=0.5, shadows=40)
    sidecar.save_edits(p, s)
    assert sidecar.sidecar_path(p) == tmp_path / ".fotothiki" / "a.jpg.json"
    assert json.loads(sidecar.sidecar_path(p).read_text())["version"] == 1
    assert sidecar.load_edits(p) == s
    assert sidecar.load_edits(other) == EditSettings()
    assert sorted(x.name for x in tmp_path.iterdir()) == sorted(before + [".fotothiki"])
    assert [x.name for x in (tmp_path / ".fotothiki").iterdir()] == ["a.jpg.json"]


def test_default_removes_file_and_empty_folder(tmp_path):
    p = photo(tmp_path)
    sidecar.save_edits(p, EditSettings(contrast=10))
    sidecar.save_edits(p, EditSettings())
    assert not (tmp_path / ".fotothiki").exists()
    sidecar.save_edits(p, EditSettings())  # nothing there: no error


def test_default_keeps_folder_with_other_sidecars(tmp_path):
    a, b = photo(tmp_path), photo(tmp_path, "b.jpg")
    sidecar.save_edits(a, EditSettings(contrast=10))
    sidecar.save_edits(b, EditSettings(contrast=20))
    sidecar.save_edits(a, EditSettings())
    assert sidecar.load_edits(b).contrast == 20


@pytest.mark.parametrize("text", ["{not json", "[]", '{"edits": 3}', ""])
def test_malformed_gives_defaults(tmp_path, text):
    p = photo(tmp_path)
    sidecar.sidecar_path(p).parent.mkdir()
    sidecar.sidecar_path(p).write_text(text)
    assert sidecar.load_edits(p) == EditSettings()


def test_token_changes_with_edits(tmp_path):
    p = photo(tmp_path)
    assert sidecar.edits_token(p) == ""
    sidecar.save_edits(p, EditSettings(exposure=1.0))
    t1 = sidecar.edits_token(p)
    sidecar.save_edits(p, EditSettings(exposure=1.5))
    t2 = sidecar.edits_token(p)
    assert t1 and t2 and t1 != t2


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="cannot make a folder read-only")
def test_read_only_folder_raises(tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    p = photo(folder)
    folder.chmod(0o555)
    try:
        with pytest.raises(OSError):
            sidecar.save_edits(p, EditSettings(contrast=5))
    finally:
        folder.chmod(0o755)


def test_edited_thumbnail_differs_and_both_are_cached(tmp_path):
    p = photo(tmp_path, color=(60, 60, 60))
    st = p.stat()
    plain = thumbnails.ensure_thumbnail(p, st.st_mtime_ns, st.st_size)
    edited = thumbnails.ensure_thumbnail(p, st.st_mtime_ns, st.st_size, EditSettings(exposure=1.5))
    assert plain != edited and plain.exists() and edited.exists()
    mean = lambda f: Image.open(f).convert("L").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    assert mean(edited) > mean(plain) + 10


def test_tags_edits_and_faces_survive_each_other(tmp_path):
    p = photo(tmp_path)
    face = {"box": [0.1, 0.1, 0.2, 0.2], "name": "Maria"}
    sidecar.save_edits(p, EditSettings(exposure=0.5))
    sidecar.save_faces(p, [face])
    sidecar.save_tags(p, ["kayak camping", "sunset"])
    assert sidecar.load_tags(p) == ["kayak camping", "sunset"]  # in the order added
    assert sidecar.load_edits(p).exposure == 0.5 and sidecar.load_faces(p) == [face]
    sidecar.save_edits(p, EditSettings(exposure=1.0))
    assert sidecar.load_tags(p) == ["kayak camping", "sunset"] and sidecar.load_faces(p) == [face]
    sidecar.save_faces(p, [])
    assert sidecar.load_tags(p) == ["kayak camping", "sunset"] and sidecar.load_edits(p).exposure == 1.0
    sidecar.save_tags(p, [])
    assert sidecar.load_tags(p) == [] and sidecar.load_edits(p).exposure == 1.0
    assert "tags" not in json.loads(sidecar.sidecar_path(p).read_text())


def test_the_file_goes_only_when_edits_faces_and_tags_are_all_gone(tmp_path):
    p = photo(tmp_path)
    sidecar.save_tags(p, ["a"])
    sidecar.save_edits(p, EditSettings(contrast=10))
    sidecar.save_edits(p, EditSettings())  # the tag keeps the file
    assert sidecar.sidecar_path(p).exists() and sidecar.load_tags(p) == ["a"]
    sidecar.save_faces(p, [])
    assert sidecar.sidecar_path(p).exists()
    sidecar.save_tags(p, [])
    assert not (tmp_path / ".fotothiki").exists()
    sidecar.save_tags(p, [])  # nothing there: no error


def test_malformed_tags_read_as_none_or_skip_the_bad_ones(tmp_path):
    p = photo(tmp_path)
    sidecar.sidecar_path(p).parent.mkdir()
    for text, expected in (('{"tags": "sunset"}', []), ('{"tags": {"a": 1}}', []), ('{"tags": 3}', []),
                           ('{"tags": ["a", 3, null, "", "b"]}', ["a", "b"]), ("{not json", []), ("[]", [])):
        sidecar.sidecar_path(p).write_text(text)
        assert sidecar.load_tags(p) == expected


def test_lens_is_saved_and_a_default_lens_adds_nothing(tmp_path):
    from fotothiki.core.lens import LensSettings

    p = photo(tmp_path)
    plain = EditSettings(exposure=0.5)
    sidecar.save_edits(p, plain)
    assert "lens" not in json.loads(sidecar.sidecar_path(p).read_text())["edits"]
    token = sidecar.settings_token(plain)
    lensed = EditSettings(exposure=0.5, lens=LensSettings(on=True, amount=80, trim=False))
    sidecar.save_edits(p, lensed)
    assert json.loads(sidecar.sidecar_path(p).read_text())["edits"]["lens"] == {"on": True, "amount": 80, "trim": False}
    assert sidecar.load_edits(p) == lensed
    assert sidecar.settings_token(lensed) != token
    sidecar.save_edits(p, EditSettings(lens=LensSettings(on=True)))  # only the lens: still a sidecar
    assert sidecar.sidecar_path(p).exists()


# ---- a sidecar that cannot be read is never written over (review #10) ------------------------------------
def _written(tmp_path):
    p = photo(tmp_path)
    sidecar.save_edits(p, EditSettings(exposure=0.5))
    sidecar.save_tags(p, ["holiday"])
    return p, sidecar.sidecar_path(p)


def test_a_damaged_sidecar_is_not_written_over(tmp_path):
    p, path = _written(tmp_path)
    path.write_text('{"version": 1, "edits": {"exposure": 0.5', encoding="utf-8")  # cut off
    damaged = path.read_bytes()
    for save in (lambda: sidecar.save_tags(p, ["x"]), lambda: sidecar.save_faces(p, [{"name": "A"}]),
                 lambda: sidecar.save_edits(p, EditSettings(contrast=5)), lambda: sidecar.save_edits(p, EditSettings())):
        with pytest.raises(sidecar.SidecarError):
            save()
    assert path.read_bytes() == damaged
    assert isinstance(sidecar.SidecarError(0, "x"), OSError)  # callers that handle a failed save handle it


def test_a_sidecar_that_is_not_an_object_is_not_written_over(tmp_path):
    p, path = _written(tmp_path)
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(sidecar.SidecarError):
        sidecar.save_tags(p, ["x"])
    assert path.read_text(encoding="utf-8") == "[1, 2]"


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs file permissions that bind the user")
def test_an_unreadable_sidecar_is_not_written_over(tmp_path):
    p, path = _written(tmp_path)
    before = path.read_bytes()
    path.chmod(0)
    try:
        with pytest.raises(sidecar.SidecarError):
            sidecar.save_tags(p, ["x"])
        with pytest.raises(sidecar.SidecarError):
            sidecar.save_edits(p, EditSettings())  # a default save must not unlink it either
    finally:
        path.chmod(0o644)
    assert path.read_bytes() == before


def test_a_missing_sidecar_is_no_settings(tmp_path):
    p = photo(tmp_path)
    sidecar.save_tags(p, ["a"])
    assert sidecar.load_tags(p) == ["a"]


def test_a_save_keeps_the_keys_it_does_not_own(tmp_path):
    p, path = _written(tmp_path)
    data = json.loads(path.read_text())
    data["rating"] = 4
    data["version"] = 7
    path.write_text(json.dumps(data), encoding="utf-8")
    sidecar.save_tags(p, ["a", "b"])
    sidecar.save_edits(p, EditSettings(contrast=3))
    sidecar.save_faces(p, [{"name": "A"}])
    after = json.loads(path.read_text())
    assert after["rating"] == 4 and after["version"] == 7 and after["tags"] == ["a", "b"]
    sidecar.save_edits(p, EditSettings())
    sidecar.save_tags(p, [])
    sidecar.save_faces(p, [])
    assert json.loads(path.read_text()) == {"version": 7, "rating": 4}  # still holds something of the owner's
