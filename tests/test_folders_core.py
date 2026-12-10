import errno
import os
from pathlib import Path

import pytest

from fotothiki.core import folders
from fotothiki.core.backup_config import BackupConfig, FolderRef, FolderStats
from fotothiki.core.folders import (move_folder, move_problem, move_target, name_problem, new_folder, remap,
                                  rename_folder, rename_problem)


def touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("name, ok", [
    ("Trips 2026", True), ("Αγία Γαλήνη", True), ("", False), ("  ", False), (" lead", False),
    ("trail ", False), (".hidden", False), ("..", False), ("end.", False), ("a/b", False), ("a:b", False),
    ("what?", False), ("x" * 256, False),
])
def test_name_problem(name, ok):
    assert (name_problem(name) == "") is ok


def test_rename(tmp_path):
    touch(tmp_path / "trip" / "a.jpg")
    (tmp_path / "Other").mkdir()
    assert rename_problem(tmp_path / "trip", "other")  # taken, whatever the case
    assert rename_problem(tmp_path / "trip", "trip") == ""
    new = rename_folder(tmp_path / "trip", "Agia Galini")
    assert new == tmp_path / "Agia Galini" and (new / "a.jpg").exists() and not (tmp_path / "trip").exists()
    with pytest.raises(ValueError):
        rename_folder(new, "Other")
    assert rename_folder(new, "AGIA GALINI") == tmp_path / "AGIA GALINI"  # a change of case only


def test_new_folder_picks_a_free_name(tmp_path):
    assert new_folder(tmp_path) == tmp_path / "New folder"
    assert new_folder(tmp_path) == tmp_path / "New folder 2"
    assert new_folder(tmp_path, "Trip") == tmp_path / "Trip"
    with pytest.raises(ValueError):
        new_folder(tmp_path, "trip")
    with pytest.raises(ValueError):
        new_folder(tmp_path, "a/b")


def test_move_problem_and_target(tmp_path):
    a = tmp_path / "a"
    (a / "inner").mkdir(parents=True)
    (tmp_path / "b" / "a").mkdir(parents=True)
    assert move_problem(a, tmp_path)  # already there
    assert move_problem(a, a) and move_problem(a, a / "inner")  # into itself
    assert move_problem(a, tmp_path / "b") == ""
    assert move_target(a, tmp_path / "b") == tmp_path / "b" / "a-2"


def test_move_on_one_drive(tmp_path):
    touch(tmp_path / "a" / "x.jpg", b"1")
    touch(tmp_path / "a" / ".fotothiki" / "x.jpg.json", b"{}")
    (tmp_path / "b").mkdir()
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert result.moved and result.target == tmp_path / "b" / "a"
    assert tree(tmp_path / "b" / "a") == {"x.jpg": b"1", ".fotothiki/x.jpg.json": b"{}"}
    assert not (tmp_path / "a").exists()


def test_move_never_overwrites(tmp_path):
    touch(tmp_path / "a" / "x.jpg")
    touch(tmp_path / "b" / "a" / "y.jpg", b"theirs")
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert not result.moved and result.error
    assert (tmp_path / "a" / "x.jpg").exists() and tree(tmp_path / "b" / "a") == {"y.jpg": b"theirs"}


def cross_device(monkeypatch):
    real = os.rename

    def rename(a, b):
        if not str(a).endswith(folders.PART_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(a, b)

    monkeypatch.setattr(folders.os, "rename", rename)


def test_move_to_another_drive_copies_checks_then_removes(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    for name in ("x.jpg", "sub/y.ARW", ".fotothiki/x.jpg.json"):
        touch(tmp_path / "a" / name, name.encode() * 100)
    (tmp_path / "b").mkdir()
    before = tree(tmp_path / "a")
    seen = []
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a", progress=lambda d, t: seen.append((d, t)))
    assert result.moved and not result.left_behind
    assert tree(tmp_path / "b" / "a") == before and not (tmp_path / "a").exists()
    assert seen[-1] == (3, 3)
    assert sorted(p.name for p in (tmp_path / "b").iterdir()) == ["a"]  # no part folder left


def test_cancelled_or_failed_copy_leaves_the_folder_and_cleans_up(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    for name in ("1.jpg", "2.jpg", "3.jpg"):
        touch(tmp_path / "a" / name)
    (tmp_path / "b").mkdir()
    calls = []
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a", cancelled=lambda: len(calls) >= 1,
                         progress=lambda d, t: calls.append(d))
    assert result.cancelled and not result.moved
    assert len(tree(tmp_path / "a")) == 3 and list((tmp_path / "b").iterdir()) == []

    def short_copy(src, dst):
        Path(dst).write_bytes(b"")
        return dst

    monkeypatch.setattr(folders.shutil, "copy2", short_copy)
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert not result.moved and result.error
    assert len(tree(tmp_path / "a")) == 3 and list((tmp_path / "b").iterdir()) == []


def staging(parent):
    return [p for p in parent.iterdir() if p.name.endswith(folders.PART_SUFFIX)]


def test_cancel_midway_keeps_source_and_leaves_no_staging(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    for name in ("1.jpg", "sub/2.jpg", "sub/3.jpg"):
        touch(tmp_path / "a" / name)
    (tmp_path / "b").mkdir()
    before = tree(tmp_path / "a")
    calls = []
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a", cancelled=lambda: len(calls) >= 2,
                         progress=lambda d, t: calls.append(d))
    assert result.cancelled and not result.moved
    assert tree(tmp_path / "a") == before and list((tmp_path / "b").iterdir()) == []


def test_file_added_during_the_copy_stays_behind(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    for name in ("1.jpg", "sub/2.jpg"):
        touch(tmp_path / "a" / name, b"x")
    (tmp_path / "b").mkdir()

    def progress(done, total):
        if done == 1:
            touch(tmp_path / "a" / "new.jpg", b"new")

    result = move_folder(tmp_path / "a", tmp_path / "b" / "a", progress=progress)
    assert result.moved and result.left_behind
    assert tree(tmp_path / "a") == {"new.jpg": b"new"}
    assert tree(tmp_path / "b" / "a") == {"1.jpg": b"x", "sub/2.jpg": b"x"}
    assert staging(tmp_path / "b") == []


def test_file_modified_after_it_was_copied_stays_behind(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "1.jpg", b"one")
    touch(tmp_path / "a" / "2.jpg", b"two")
    (tmp_path / "b").mkdir()
    copied = []

    def progress(done, total):
        copied.append(done)
        if done == 2:  # both are copied now; edit the first one
            f = tmp_path / "a" / "1.jpg"
            f.write_bytes(b"one, edited")
            os.utime(f, ns=(1, 1))

    result = move_folder(tmp_path / "a", tmp_path / "b" / "a", progress=progress)
    assert result.moved and result.left_behind
    assert tree(tmp_path / "a") == {"1.jpg": b"one, edited"}
    assert tree(tmp_path / "b" / "a") == {"1.jpg": b"one", "2.jpg": b"two"}


def test_a_folder_already_named_like_the_staging_one_is_never_touched(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "x.jpg", b"x")
    (tmp_path / "b").mkdir()
    theirs = tmp_path / "b" / ("a" + folders.PART_SUFFIX)
    touch(theirs / "mine.txt", b"keep")
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert result.moved and tree(theirs) == {"mine.txt": b"keep"}
    # and after a failed move
    touch(tmp_path / "c" / "x.jpg", b"x")
    theirs2 = tmp_path / "b" / ("c" + folders.PART_SUFFIX)
    touch(theirs2 / "mine.txt", b"keep")
    (tmp_path / "c" / "l").symlink_to("x.jpg")

    def no_symlink(*args, **kwargs):
        raise OSError(errno.EPERM, "no")

    monkeypatch.setattr(folders.os, "symlink", no_symlink)
    result = move_folder(tmp_path / "c", tmp_path / "b" / "c")
    assert not result.moved and result.error
    assert tree(theirs2) == {"mine.txt": b"keep"}


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read anything")
def test_an_unreadable_subfolder_fails_the_move(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "1.jpg", b"1")
    touch(tmp_path / "a" / "locked" / "2.jpg", b"2")
    (tmp_path / "b").mkdir()
    locked = tmp_path / "a" / "locked"
    locked.chmod(0)
    try:
        result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    finally:
        locked.chmod(0o755)
    assert not result.moved and result.error
    assert tree(tmp_path / "a") == {"1.jpg": b"1", "locked/2.jpg": b"2"}
    assert list((tmp_path / "b").iterdir()) == []


def test_symlinks_arrive_as_symlinks(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "real" / "x.jpg", b"x")
    (tmp_path / "a" / "dirlink").symlink_to("real")
    (tmp_path / "a" / "filelink").symlink_to("real/x.jpg")
    (tmp_path / "b").mkdir()
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert result.moved and not result.left_behind and not (tmp_path / "a").exists()
    new = tmp_path / "b" / "a"
    assert (new / "dirlink").is_symlink() and os.readlink(new / "dirlink") == "real"
    assert (new / "filelink").is_symlink() and os.readlink(new / "filelink") == "real/x.jpg"
    assert (new / "real" / "x.jpg").read_bytes() == b"x" and not (new / "real").is_symlink()


def test_a_destination_that_cannot_hold_symlinks_fails_the_move(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "x.jpg", b"x")
    (tmp_path / "a" / "link").symlink_to("x.jpg")
    (tmp_path / "b").mkdir()

    def no_symlink(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(folders.os, "symlink", no_symlink)
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert not result.moved and "symbolic link" in result.error
    assert (tmp_path / "a" / "x.jpg").read_bytes() == b"x" and (tmp_path / "a" / "link").is_symlink()
    assert list((tmp_path / "b").iterdir()) == []


def test_empty_subfolders_arrive(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    touch(tmp_path / "a" / "x.jpg", b"x")
    (tmp_path / "a" / "empty" / "deeper").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    result = move_folder(tmp_path / "a", tmp_path / "b" / "a")
    assert result.moved and not result.left_behind and not (tmp_path / "a").exists()
    assert (tmp_path / "b" / "a" / "empty" / "deeper").is_dir()


def test_remap():
    old, new = Path("/l/Trips/Spain"), Path("/l/Spain 2026")
    assert remap(old, old, new) == new
    assert remap(old / "day1" / "a.jpg", old, new) == new / "day1" / "a.jpg"
    assert remap(Path("/l/Trips/Spain2"), old, new) is None
    assert remap(Path("/l/Trips"), old, new) is None


def test_backup_marks_follow_a_moved_folder(tmp_path):
    cfg = BackupConfig(file_path=tmp_path / "backup.json")
    lib = tmp_path / "lib"
    cfg.included = [FolderRef(lib / "Trips"), FolderRef(lib / "Other")]
    cfg.excluded = [FolderRef(lib / "Trips" / "junk")]
    cfg.stats = {str(lib / "Trips"): FolderStats(files=3)}
    assert cfg.remap(lib / "Trips", lib / "Archive" / "Trips")
    assert {r.path for r in cfg.included} == {lib / "Archive" / "Trips", lib / "Other"}
    assert [r.path for r in cfg.excluded] == [lib / "Archive" / "Trips" / "junk"]
    assert cfg.stats == {str(lib / "Archive" / "Trips"): FolderStats(files=3)}
    assert not cfg.remap(lib / "Nothing", lib / "Else")
