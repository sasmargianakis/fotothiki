import errno
import os
import sys

import pytest
from link_support import is_link, link_dir

from fotothiki.core import noreplace
from fotothiki.core.noreplace import Blocked


def test_move_new_gives_a_free_name(tmp_path):
    (tmp_path / "a").write_text("one")
    assert noreplace.move_new(tmp_path / "a", tmp_path / "b") is True
    assert not (tmp_path / "a").exists() and (tmp_path / "b").read_text() == "one"


def test_move_new_never_replaces(tmp_path):
    (tmp_path / "a").write_text("new")
    (tmp_path / "b").write_text("there first")
    assert noreplace.move_new(tmp_path / "a", tmp_path / "b") is False
    assert (tmp_path / "a").read_text() == "new" and (tmp_path / "b").read_text() == "there first"


def test_move_new_never_replaces_a_link_or_an_empty_folder(tmp_path):
    (tmp_path / "a").write_text("new")
    if sys.platform == "win32":  # a junction can only point at a folder that is there
        (tmp_path / "nowhere").mkdir()
        link_dir(tmp_path / "link", tmp_path / "nowhere")
    else:
        os.symlink(tmp_path / "nowhere", tmp_path / "link")
    (tmp_path / "folder").mkdir()
    assert noreplace.move_new(tmp_path / "a", tmp_path / "link") is False
    assert noreplace.move_new(tmp_path / "a", tmp_path / "folder") is False
    assert is_link(tmp_path / "link") and (tmp_path / "folder").is_dir()


@pytest.mark.parametrize("way", ["link", "rename"])
def test_the_fallbacks_never_replace(tmp_path, monkeypatch, way):
    monkeypatch.setattr(noreplace, "_native", lambda *a: None)
    if way == "rename":  # a file system without hard links
        def no_link(*a, **k):
            raise OSError(errno.EPERM, "no links")

        monkeypatch.setattr(noreplace.os, "link", no_link)
    (tmp_path / "a").write_text("new")
    (tmp_path / "b").write_text("there first")
    assert noreplace.move_new(tmp_path / "a", tmp_path / "b") is False
    assert (tmp_path / "b").read_text() == "there first"
    assert noreplace.move_new(tmp_path / "a", tmp_path / "c") is True
    assert not (tmp_path / "a").exists() and (tmp_path / "c").read_text() == "new"


WIN_FD = "Windows has no open folders to work relative to; its Folder does the same (the Windows test beside it)"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_folder_moves_within_itself_and_never_replaces(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a").write_text("one")
    with noreplace.folder(tmp_path, ["x"]) as folder:
        assert folder.move_within("a", "b") is True
        (tmp_path / "x" / "c").write_text("other")
        assert folder.move_within("b", "c") is False
    assert (tmp_path / "x" / "b").read_text() == "one" and (tmp_path / "x" / "c").read_text() == "other"


@pytest.mark.skipif(sys.platform == "win32", reason=WIN_FD)
def test_move_new_relative_to_open_folders(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a").write_text("one")
    fd = os.open(tmp_path / "x", os.O_RDONLY)
    try:
        assert noreplace.move_new("a", "b", src_dir_fd=fd, dst_dir_fd=fd) is True
        (tmp_path / "x" / "c").write_text("other")
        assert noreplace.move_new("b", "c", src_dir_fd=fd, dst_dir_fd=fd) is False
    finally:
        os.close(fd)
    assert (tmp_path / "x" / "b").read_text() == "one" and (tmp_path / "x" / "c").read_text() == "other"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_folder_creates_and_refuses_links(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    noreplace.folder(root, ["a", "b"], create=True).close()
    assert (root / "a" / "b").is_dir()
    link_dir(root / "a" / "link", outside)
    with pytest.raises(Blocked):
        noreplace.folder(root, ["a", "link", "c"], create=True)
    (root / "file").write_text("x")
    with pytest.raises(Blocked):
        noreplace.make_folders(root, "file/c")
    with pytest.raises(FileNotFoundError):
        noreplace.folder(root, ["missing"])
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason=WIN_FD)
def test_open_folder_creates_and_refuses_links(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    fd = noreplace.open_folder(root, ["a", "b"], create=True)
    os.close(fd)
    assert (root / "a" / "b").is_dir()
    os.symlink(outside, root / "a" / "link")
    with pytest.raises(Blocked):
        noreplace.open_folder(root, ["a", "link", "c"], create=True)
    (root / "file").write_text("x")
    with pytest.raises(Blocked):
        noreplace.make_folders(root, "file/c")
    with pytest.raises(FileNotFoundError):
        noreplace.open_folder(root, ["missing"])
    assert list(outside.iterdir()) == []


def test_root_itself_may_be_a_link(tmp_path):
    (tmp_path / "real").mkdir()
    link_dir(tmp_path / "root", tmp_path / "real")
    noreplace.make_folders(tmp_path / "root", "a/b")
    assert (tmp_path / "real" / "a" / "b").is_dir()
