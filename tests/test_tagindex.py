"""The record of which photo has which tag (core.tagindex) and how it is read back from the sidecars."""

import os
from pathlib import Path

from fotothiki.core import sidecar, tagindex, tagnames
from fotothiki.core.develop import EditSettings
from fotothiki.core.tagindex import TagIndex


def make_photo(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def tag(index: TagIndex, photo: Path, *names: str) -> None:
    sidecar.save_tags(photo, list(names))
    index.set_tags(photo, names)


def test_clean_and_casefold_sameness():
    assert tagnames.clean("  kayak \t  camping\n") == "kayak camping"
    assert tagnames.clean("   ") == "" and tagnames.clean("") == ""
    assert len(tagnames.clean("x" * 100)) == 60
    assert tagnames.same("Kayak Camping", "kayak  camping") and not tagnames.same("kayak", "kayaks")
    assert tagnames.unique(["Sunset", "sunset", " ", "Sea", 3]) == ["Sunset", "Sea"]


def test_set_tags_summary_photos_and_count(tmp_path):
    index = TagIndex(tmp_path / "t.sqlite")
    a, b, c = (make_photo(tmp_path / f"{n}.jpg") for n in "abc")
    tag(index, a, "Kayak", "sunset")
    tag(index, b, "kayak", "sea")
    tag(index, c, "kayak")
    assert index.tags(a) == ["Kayak", "sunset"]
    summary = dict(index.summary())
    assert summary == {"kayak": 3, "sunset": 1, "sea": 1}  # "kayak": the spelling most used
    assert index.count("KAYAK") == 3 and index.count("nothing") == 0
    assert sorted(index.photos(["kayak"])) == [a, b, c]
    assert index.photos(["kayak", "sunset"]) == [a] and index.photos(["kayak", "sea", "sunset"]) == []
    assert index.photos([]) == []
    assert index.tags_of([a, c, tmp_path / "none.jpg"]) == {a: ["Kayak", "sunset"], c: ["kayak"]}
    version = index.version
    assert not index.set_tags(a, ["Kayak", "sunset"])  # nothing changed
    assert index.version == version
    tag(index, a)
    assert index.tags(a) == [] and index.count("sunset") == 0 and index.version > version
    index.close()


def test_the_spelling_first_seen_wins_a_tie(tmp_path):
    index = TagIndex(tmp_path / "t.sqlite")
    a, b = make_photo(tmp_path / "a.jpg"), make_photo(tmp_path / "b.jpg")
    tag(index, a, "Sea")
    tag(index, b, "sea")
    assert index.summary() == [("Sea", 2)]
    index.close()


def test_relink_relink_folder_and_forget(tmp_path):
    index = TagIndex(tmp_path / "t.sqlite")
    a = make_photo(tmp_path / "one" / "a.jpg")
    b = make_photo(tmp_path / "one" / "sub" / "b.jpg")
    tag(index, a, "x")
    tag(index, b, "x", "y")
    new = tmp_path / "two" / "a2.jpg"
    assert index.relink([(a, new)]) and index.tags(new) == ["x"] and index.tags(a) == []
    assert not index.relink([(a, tmp_path / "zzz.jpg")])  # nothing recorded there
    assert index.relink_folder(tmp_path / "one", tmp_path / "moved")
    assert index.tags(tmp_path / "moved" / "sub" / "b.jpg") == ["x", "y"]
    assert sorted(index.photos(["x"])) == [tmp_path / "moved" / "sub" / "b.jpg", new]
    assert index.forget([new]) and not index.forget([new])
    assert index.photos(["x"]) == [tmp_path / "moved" / "sub" / "b.jpg"]
    index.close()


def test_refresh_reads_what_is_new_changed_and_gone_and_nothing_else(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    a = make_photo(root / "a" / "a.jpg")
    b = make_photo(root / "a" / "deep" / "b.jpg")
    c = make_photo(root / "c.jpg")
    for p, names in ((a, ["sea", "Kayak"]), (b, ["kayak"]), (c, [])):
        if names:
            sidecar.save_tags(p, names)
    sidecar.save_edits(c, EditSettings(exposure=1.0))  # a sidecar without tags
    index = TagIndex(tmp_path / "t.sqlite")
    assert tagindex.refresh(index, [root])
    assert index.tags(a) == ["sea", "Kayak"] and sorted(index.photos(["kayak"])) == [a, b]
    assert index.tags(c) == []

    reads = []
    original = tagindex._sidecar_names
    monkeypatch.setattr(tagindex, "_sidecar_names", lambda path: reads.append(path) or original(path))
    assert not tagindex.refresh(index, [root]) and reads == []  # unchanged ones are not read

    # behind the app's back, as a Sync does: one changed, one new, one gone
    sidecar.save_tags(a, ["sea", "Kayak", "dusk"])
    sidecar.save_tags(c, ["new"])
    sidecar.sidecar_path(b).unlink()
    assert tagindex.refresh(index, [root])
    assert sorted(Path(r).name for r in reads) == ["a.jpg.json", "c.jpg.json"]
    assert index.tags(a) == ["sea", "Kayak", "dusk"] and index.tags(b) == [] and index.tags(c) == ["new"]
    assert index.photos(["kayak"]) == [a]
    index.close()


def test_refresh_ignores_orphans_hidden_and_held_folders_and_drops_vanished_folders(tmp_path):
    root = tmp_path / "lib"
    a = make_photo(root / "a" / "a.jpg")
    gone_folder = make_photo(root / "old" / "o.jpg")
    sidecar.save_tags(a, ["x"])
    sidecar.save_tags(gone_folder, ["x"])
    orphan = root / "a" / "lost.jpg"  # its photo is not there
    sidecar.save_tags(orphan, ["x"])
    held = make_photo(root / ".fotothiki-held" / "h.jpg")
    sidecar.save_tags(held, ["x"])
    hidden = make_photo(root / ".secret" / "s.jpg")
    sidecar.save_tags(hidden, ["x"])
    index = TagIndex(tmp_path / "t.sqlite")
    assert tagindex.refresh(index, [root])
    assert sorted(index.photos(["x"])) == sorted([a, gone_folder])
    import shutil

    shutil.rmtree(root / "old")
    assert tagindex.refresh(index, [root]) and index.photos(["x"]) == [a]
    index.close()


def test_refresh_leaves_rows_under_roots_that_were_not_walked(tmp_path):
    away, here = tmp_path / "away", tmp_path / "here"
    a = make_photo(away / "a.jpg")
    b = make_photo(here / "b.jpg")
    sidecar.save_tags(a, ["x"])
    sidecar.save_tags(b, ["x"])
    index = TagIndex(tmp_path / "t.sqlite")
    tagindex.refresh(index, [away, here])
    assert tagindex.refresh(index, [here]) is False  # the drive is away: its rows stay
    assert sorted(index.photos(["x"])) == [a, b]
    index.close()


def test_refresh_does_not_overwrite_a_write_made_meanwhile(tmp_path):
    root = tmp_path / "lib"
    a = make_photo(root / "a.jpg")
    index = TagIndex(tmp_path / "t.sqlite")
    sidecar.save_tags(a, ["old"])
    expected = index.stamps()
    stamp = tagindex.sidecar_stamp(a)
    sidecar.save_tags(a, ["newer"])  # the app writes while the pass is still reading
    index.set_tags(a, ["newer"])
    assert not index.apply_scan(expected, [(str(a), stamp, ["old"])], [])
    assert index.tags(a) == ["newer"]
    index.close()


def test_a_deleted_record_is_rebuilt_and_a_broken_one_replaced(tmp_path):
    root = tmp_path / "lib"
    a = make_photo(root / "a.jpg")
    sidecar.save_tags(a, ["x", "y"])
    file = tmp_path / "cache" / "t.sqlite"
    index = TagIndex(file)
    tagindex.refresh(index, [root])
    index.close()
    for suffix in ("", "-wal", "-shm"):
        Path(str(file) + suffix).unlink(missing_ok=True)
    index = TagIndex(file)
    assert index.tags(a) == []
    assert tagindex.refresh(index, [root]) and index.tags(a) == ["x", "y"]
    index.close()
    file.write_bytes(b"this is not a database at all" * 50)
    index = TagIndex(file)
    assert tagindex.refresh(index, [root]) and index.tags(a) == ["x", "y"]
    index.close()


def test_cancelled_refresh_changes_nothing(tmp_path):
    root = tmp_path / "lib"
    a = make_photo(root / "a.jpg")
    sidecar.save_tags(a, ["x"])
    index = TagIndex(tmp_path / "t.sqlite")
    assert tagindex.refresh(index, [root], lambda: True) is False and index.tags(a) == []
    index.close()
    assert os.path.exists(tmp_path / "t.sqlite")
