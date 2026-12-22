import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from link_support import link_dir

from fotothiki.core import held
from fotothiki.core.held import HeldError

NOW = datetime(2026, 12, 6, 22, 41, 5)


def put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def hold(root: Path, batch: str, rel: str, text: str = "held") -> Path:
    return put(root / held.HELD_DIR / batch / rel, text)


def test_batch_names():
    assert held.stamp(NOW) == "2026-12-06_224105"
    assert held.batch_time("2026-12-06_224105") == NOW
    assert held.batch_time("2026-12-06_224105-2") == NOW
    assert held.batch_time("incoming") is None
    assert held.batch_time("2026-13-06_224105") is None
    assert held.batch_time("holiday") is None


def test_seal_renames_incoming_to_a_dated_batch(tmp_path):
    put(tmp_path / ".fotothiki-held" / "incoming" / "Trip" / "a.ARW", "12345")
    assert held.seal(tmp_path, NOW) == "2026-12-06_224105"
    assert not (tmp_path / ".fotothiki-held" / "incoming").exists()
    assert (tmp_path / ".fotothiki-held" / "2026-12-06_224105" / "Trip" / "a.ARW").read_text() == "12345"


def test_seal_adds_a_number_on_a_clash(tmp_path):
    for expected in ("2026-12-06_224105", "2026-12-06_224105-2", "2026-12-06_224105-3"):
        put(tmp_path / ".fotothiki-held" / "incoming" / "a.ARW")
        assert held.seal(tmp_path, NOW) == expected


def test_seal_removes_an_empty_incoming(tmp_path):
    (tmp_path / ".fotothiki-held" / "incoming" / "Trip" / "sub").mkdir(parents=True)
    assert held.seal(tmp_path, NOW) is None
    assert not (tmp_path / ".fotothiki-held" / "incoming").exists()
    assert (tmp_path / ".fotothiki-held").is_dir()  # Unison needs the parent
    assert held.seal(tmp_path, NOW) is None  # nothing there at all


def test_ensure_held_local(tmp_path):
    path = held.ensure_held_local(tmp_path)
    assert path == tmp_path / ".fotothiki-held" and path.is_dir()
    assert held.ensure_held_local(tmp_path) == path


def test_batches_and_stats(tmp_path):
    hold(tmp_path, "2026-11-01_100000", "a/b.ARW", "12345")
    hold(tmp_path, "2026-12-06_224105", "c.jpg", "123")
    hold(tmp_path, "2026-12-06_224105", "sub/d.jpg.1.lrheld", "1")
    put(tmp_path / ".fotothiki-held" / "notes" / "keep.txt")  # not ours: not listed, not counted
    found = held.batches(tmp_path)
    assert [b.name for b in found] == ["2026-12-06_224105", "2026-11-01_100000"]
    newest = found[0]
    assert newest.held_on == NOW and newest.count == 2 and newest.size == 4
    assert {f.rel for f in newest.files} == {"c.jpg", "sub/d.jpg.1.lrheld"}
    assert {f.original for f in newest.files} == {"c.jpg", "sub/d.jpg"}
    assert held.stats(tmp_path) == (3, 9)
    put(tmp_path / ".fotothiki-held" / "incoming" / "late.jpg", "12")
    assert held.stats(tmp_path) == (4, 11)  # an unsealed incoming still counts
    assert held.stats(tmp_path / "nothing") == (0, 0)


def test_expire_removes_only_old_batches(tmp_path):
    hold(tmp_path, "2026-11-05_224105", "old.ARW", "1234")  # exactly 31 days
    hold(tmp_path, "2026-11-06_224105", "edge.ARW", "12")  # exactly 30 days: expired
    hold(tmp_path, "2026-11-06_224106", "young.ARW", "1")  # one second short
    hold(tmp_path, "2026-12-01_000000", "new.ARW")
    put(tmp_path / ".fotothiki-held" / "mine" / "keep.txt")  # unknown folder name: left alone
    put(tmp_path / "Trip" / "photo.ARW")
    assert held.expire(tmp_path, 30, NOW) == (2, 6)
    assert sorted(b.name for b in held.batches(tmp_path)) == ["2026-11-06_224106", "2026-12-01_000000"]
    assert (tmp_path / ".fotothiki-held" / "mine" / "keep.txt").exists()
    assert (tmp_path / "Trip" / "photo.ARW").exists()


def test_expire_seals_a_leftover_incoming_instead_of_expiring_it(tmp_path):
    put(tmp_path / ".fotothiki-held" / "incoming" / "late.ARW", "1")
    assert held.expire(tmp_path, 1, NOW) == (0, 0)  # sealed now, so it has its full day
    assert [b.name for b in held.batches(tmp_path)] == ["2026-12-06_224105"]
    assert held.expire(tmp_path, 1, NOW + timedelta(days=1)) == (1, 1)
    assert held.batches(tmp_path) == []


def test_expire_clamps_days(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "a.ARW")
    assert held.expire(tmp_path, 0, NOW) == (0, 0)  # 0 days would mean "delete at once": never
    assert held.expire(tmp_path, -5, NOW) == (0, 0)


def test_expire_leaves_future_batches(tmp_path):
    hold(tmp_path, "2027-01-01_000000", "a.ARW")
    assert held.expire(tmp_path, 30, NOW) == (0, 0)


def test_empty_removes_all_batches_and_incoming(tmp_path):
    hold(tmp_path, "2026-11-01_100000", "a.ARW", "12")
    hold(tmp_path, "2026-12-06_224105", "b/c.ARW", "123")
    put(tmp_path / ".fotothiki-held" / "incoming" / "d.ARW", "1")
    put(tmp_path / ".fotothiki-held" / "mine" / "keep.txt")
    put(tmp_path / "Trip" / "photo.ARW")
    assert held.empty(tmp_path) == (3, 6)
    assert held.stats(tmp_path) == (0, 0)
    assert (tmp_path / ".fotothiki-held" / "mine" / "keep.txt").exists()
    assert (tmp_path / "Trip" / "photo.ARW").exists()
    assert held.empty(tmp_path) == (0, 0)


def test_restore_a_file_and_clean_up(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "Trip/a.ARW", "mine")
    out = held.restore(tmp_path, "2026-12-06_224105", "Trip/a.ARW")
    assert out.restored == ["Trip/a.ARW"] and out.clashes == []
    assert (tmp_path / "Trip" / "a.ARW").read_text() == "mine"
    assert not (tmp_path / ".fotothiki-held" / "2026-12-06_224105").exists()  # emptied batch is removed
    assert (tmp_path / ".fotothiki-held").is_dir()


def test_restore_a_folder_never_overwrites(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "Trip/a.ARW", "held-a")
    hold(tmp_path, "2026-12-06_224105", "Trip/b.ARW", "held-b")
    hold(tmp_path, "2026-12-06_224105", "Other/c.ARW", "held-c")
    put(tmp_path / "Trip" / "b.ARW", "there now")
    out = held.restore(tmp_path, "2026-12-06_224105", "Trip")
    assert out.restored == ["Trip/a.ARW"] and out.clashes == ["Trip/b.ARW"]
    assert (tmp_path / "Trip" / "b.ARW").read_text() == "there now"
    batch = tmp_path / ".fotothiki-held" / "2026-12-06_224105"
    assert (batch / "Trip" / "b.ARW").read_text() == "held-b"  # stays held
    assert not (batch / "Trip" / "a.ARW").exists()
    assert (batch / "Other" / "c.ARW").exists()


def test_restore_strips_the_version_suffix(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "a.ARW.1.lrheld", "older")
    out = held.restore(tmp_path, "2026-12-06_224105", "a.ARW.1.lrheld")
    assert out.restored == ["a.ARW"]
    assert (tmp_path / "a.ARW").read_text() == "older"


def test_restore_whole_batch_and_missing_folders(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "x/y/z.ARW")
    out = held.restore(tmp_path, "2026-12-06_224105", "")
    assert out.restored == ["x/y/z.ARW"] and (tmp_path / "x" / "y" / "z.ARW").exists()


def test_restore_refuses_a_file_where_a_folder_is_needed(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "Trip/a.ARW")
    put(tmp_path / "Trip", "a file, not a folder")
    out = held.restore(tmp_path, "2026-12-06_224105", "Trip/a.ARW")
    assert out.clashes == ["Trip/a.ARW"] and out.restored == []
    assert (tmp_path / "Trip").read_text() == "a file, not a folder"


@pytest.mark.parametrize("rel", ["../Trip/a.ARW", "Trip/../../a.ARW", "./../x"])
def test_restore_refuses_paths_that_climb_out(tmp_path, rel):
    hold(tmp_path, "2026-12-06_224105", "Trip/a.ARW")
    put(tmp_path / "Trip" / "a.ARW", "photo")
    with pytest.raises(HeldError):
        held.restore(tmp_path, "2026-12-06_224105", rel)
    assert (tmp_path / "Trip" / "a.ARW").read_text() == "photo"


@pytest.mark.parametrize("batch", ["..", "incoming", "../Trip", "Trip", ""])
def test_restore_refuses_names_that_are_not_batches(tmp_path, batch):
    put(tmp_path / "Trip" / "a.ARW")
    with pytest.raises(HeldError):
        held.restore(tmp_path, batch, "a.ARW")


def test_restore_a_missing_file_says_so(tmp_path):
    hold(tmp_path, "2026-12-06_224105", "a.ARW")
    with pytest.raises(HeldError):
        held.restore(tmp_path, "2026-12-06_224105", "nope.ARW")


# ---------------------------------------------------------------------------
# Safety: nothing outside the holding folder is ever removed
# ---------------------------------------------------------------------------
def test_remove_tree_refuses_targets_outside_the_holding_folder(tmp_path):
    photo = put(tmp_path / "Trip" / "a.ARW")
    held.ensure_held_local(tmp_path)
    for target in (photo, tmp_path / "Trip", tmp_path, tmp_path / ".fotothiki-held", tmp_path.parent):
        with pytest.raises(HeldError):
            held._remove_tree(tmp_path, target)
    assert photo.exists()
    assert (tmp_path / ".fotothiki-held").is_dir()


def test_remove_tree_refuses_dotdot_that_climbs_out(tmp_path):
    photo = put(tmp_path / "Trip" / "a.ARW")
    held.ensure_held_local(tmp_path)
    with pytest.raises(HeldError):
        held._remove_tree(tmp_path, tmp_path / ".fotothiki-held" / ".." / "Trip")
    assert photo.exists()


def test_a_link_in_the_holding_folder_is_removed_not_followed(tmp_path):
    photos = tmp_path / "Photos"
    keep = put(photos / "Trip" / "a.ARW", "precious")
    root = tmp_path / "lib"
    hold(root, "2026-11-01_100000", "real.ARW")
    link_dir(root / ".fotothiki-held" / "2026-11-01_100000" / "link-to-photos", photos)
    links = 1
    if sys.platform != "win32":  # a link to a file needs a privilege on Windows; the link to a folder (a junction) is there
        os.symlink(keep, root / ".fotothiki-held" / "2026-11-01_100000" / "link-to-file")
        links = 2
    count, _size = held.expire(root, 30, NOW)
    assert count == 1 + links
    assert keep.read_text() == "precious" and (photos / "Trip").is_dir()
    assert held.batches(root) == []


def test_a_batch_that_is_a_link_is_ignored_and_never_followed(tmp_path):
    photos = tmp_path / "Photos"
    keep = put(photos / "a.ARW", "precious")
    root = tmp_path / "lib"
    (root / ".fotothiki-held").mkdir(parents=True)
    link_dir(root / ".fotothiki-held" / "2020-01-01_000000", photos)
    assert held.batches(root) == []
    assert held.expire(root, 1, NOW) == (0, 0)
    assert held.empty(root) == (0, 0)
    assert keep.read_text() == "precious"
    with pytest.raises(HeldError):
        held.restore(root, "2020-01-01_000000", "a.ARW")
    assert keep.exists()


def test_a_holding_folder_that_is_a_link_is_never_touched(tmp_path):
    photos = tmp_path / "Photos"
    batch = photos / "2020-01-01_000000"
    keep = put(batch / "a.ARW", "precious")
    root = tmp_path / "lib"
    root.mkdir()
    link_dir(root / ".fotothiki-held", photos)
    assert held.expire(root, 1, NOW) == (0, 0)
    assert held.empty(root) == (0, 0)
    assert held.stats(root) == (0, 0) and held.batches(root) == []
    assert keep.read_text() == "precious"
    with pytest.raises(HeldError):
        held.ensure_held_local(root)
    with pytest.raises(HeldError):
        held._remove_tree(root, root / ".fotothiki-held" / "2020-01-01_000000")
    assert keep.exists()


def test_incoming_that_is_a_link_is_not_sealed_or_followed(tmp_path):
    photos = tmp_path / "Photos"
    keep = put(photos / "a.ARW", "precious")
    root = tmp_path / "lib"
    (root / ".fotothiki-held").mkdir(parents=True)
    link_dir(root / ".fotothiki-held" / "incoming", photos)
    assert held.seal(root, NOW) is None
    assert held.stats(root) == (0, 0)
    held.empty(root)  # removes the link itself
    assert keep.read_text() == "precious"
    assert not os.path.lexists(root / ".fotothiki-held" / "incoming")


# ---------------------------------------------------------------------------
# Another computer's holding folder, through a shell
# ---------------------------------------------------------------------------
def local_shell(script: str) -> str:
    import subprocess

    done = subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True, check=False)
    return done.stdout


def test_parse_wc_skips_totals_and_strips_dot_slash():
    text = "   12 ./a/b c.ARW\n 5 incoming/x.jpg\n  17 total\n      30 2026-12-06_224105/total\nnoise\n"
    assert held.parse_wc(text) == [("a/b c.ARW", 12), ("incoming/x.jpg", 5), ("2026-12-06_224105/total", 30)]


@pytest.mark.skipif(sys.platform == "win32", reason="Needs a POSIX shell (sh) to stand in for the other computer")
def test_remote_helpers_through_a_local_shell(tmp_path):
    root = tmp_path / "my lib"  # a space: the quoting has to hold
    held.ensure_held(local_shell, root)
    assert not root.exists()  # the library folder itself is never created
    root.mkdir()
    held.ensure_held(local_shell, root)
    assert (root / ".fotothiki-held").is_dir()
    assert held.remote_seal(local_shell, root, "2026-12-06_224105") is None  # nothing incoming
    put(root / ".fotothiki-held" / "incoming" / "Trip x" / "α β.ARW", "12345")
    put(root / ".fotothiki-held" / "2026-11-01_100000" / "b.ARW", "123")
    put(root / ".fotothiki-held" / "mine" / "keep.txt", "9999999")
    assert held.remote_stats(local_shell, root) == (2, 8)
    assert held.remote_seal(local_shell, root, "2026-12-06_224105") == "2026-12-06_224105"
    put(root / ".fotothiki-held" / "incoming" / "c.ARW", "1")
    assert held.remote_seal(local_shell, root, "2026-12-06_224105") == "2026-12-06_224105-2"
    found = held.remote_batches(local_shell, root)
    assert [b.name for b in found] == ["2026-12-06_224105-2", "2026-12-06_224105", "2026-11-01_100000"]
    assert [(f.rel, f.size) for f in found[1].files] == [("Trip x/α β.ARW", 5)]
    assert held.remote_stats(local_shell, root) == (3, 9)
    # an incoming with only empty folders is removed, nothing else
    (root / ".fotothiki-held" / "incoming" / "empty dir").mkdir(parents=True)
    assert held.remote_seal(local_shell, root, "2026-12-06_224105") is None
    assert not (root / ".fotothiki-held" / "incoming").exists()
    assert (root / ".fotothiki-held" / "mine" / "keep.txt").exists()
