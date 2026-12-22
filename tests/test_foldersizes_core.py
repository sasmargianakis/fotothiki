import os
import sys
import threading

import pytest
from link_support import link_dir

from fotothiki.core import foldersizes as fs


@pytest.mark.parametrize("n, text", [
    (542.7e9, "543 GB"), (6.4e9, "6.4 GB"), (42.3e6, "42 MB"), (735e6, "735 MB"), (1.5e9, "1.5 GB"),
    (0, "0 KB"), (500, "0.5 KB"), (1000, "1 KB"), (999.6e6, "1 GB"), (999.4e6, "999 MB"),
    (9.96e9, "10 GB"), (1e9, "1 GB"), (2.5e12, "2.5 TB"), (1500e12, "1500 TB"),
])
def test_format_size(n, text):
    assert fs.format_size(int(n)) == text


def test_count_tree_nested_hidden_and_symlinks(tmp_path):
    root = tmp_path / "root"
    (root / "a" / "b").mkdir(parents=True)
    (root / ".fotothiki").mkdir()
    (root / "f1").write_bytes(b"x" * 100)
    (root / "a" / "f2").write_bytes(b"x" * 200)
    (root / "a" / "b" / "f3").write_bytes(b"x" * 300)
    (root / ".fotothiki" / "side.json").write_bytes(b"x" * 7)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 5000)
    link_dir(root / "link", outside)  # a symlinked folder (a junction on Windows): not followed
    link_dir(root / "a" / "loop", root)  # a loop
    if sys.platform != "win32":  # a link to a file needs a privilege on Windows
        os.symlink(outside / "big", root / "filelink")
    sizes = fs.count_tree(root)
    assert sizes[str(root)] == 607
    assert sizes[str(root / "a")] == 500
    assert sizes[str(root / "a" / "b")] == 300
    assert sizes[str(root / ".fotothiki")] == 7
    assert str(root / "link") not in sizes


@pytest.mark.skipif(sys.platform == "win32", reason="A folder cannot be made unreadable like this on Windows")
def test_count_tree_unreadable_folder(tmp_path):
    root = tmp_path / "root"
    (root / "locked").mkdir(parents=True)
    (root / "locked" / "f").write_bytes(b"x" * 50)
    (root / "f").write_bytes(b"x" * 10)
    root.joinpath("locked").chmod(0)
    try:
        sizes = fs.count_tree(root)
    finally:
        root.joinpath("locked").chmod(0o755)
    assert sizes[str(root)] == 10 and sizes[str(root / "locked")] == 0


def test_count_tree_stop(tmp_path):
    (tmp_path / "a").mkdir()
    stop = threading.Event()
    stop.set()
    assert fs.count_tree(tmp_path, stop) is None


def test_save_load_round_trip(tmp_path):
    path = tmp_path / "sub" / "sizes.json"
    fs.save_sizes(path, {"/a": 1, "/a/b": 2})
    assert fs.load_sizes(path) == {"/a": 1, "/a/b": 2}
    assert not (tmp_path / "sub" / "sizes.json.tmp").exists()
    path.write_text("{broken")
    assert fs.load_sizes(path) == {}
    assert fs.load_sizes(tmp_path / "missing.json") == {}


def test_is_under():
    def p(path):  # the folder separator of this system
        return path.replace("/", os.sep)

    assert fs.is_under(p("/a/b"), p("/a")) and fs.is_under(p("/a"), p("/a"))
    assert not fs.is_under(p("/ab"), p("/a"))
