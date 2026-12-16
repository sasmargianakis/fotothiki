"""Looking at the library folder (docs/design/storage-sync.md, section 5)."""

import os
import pathlib
import sys
import unicodedata

import pytest

from fotothiki.core import neversync, unison
from fotothiki.core.storagesync import scan
from fotothiki.core.storagesync.scan import BAD_NAME, CLASH, UNREADABLE, Busy, Found, Problem, Reader


def make(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def found(root, **more):
    return [item for item in scan.walk(root, **more) if isinstance(item, Found)]


def problems(root):
    return [item for item in scan.walk(root) if isinstance(item, Problem)]


def test_the_walk_finds_files_and_folders_a_folder_before_what_is_in_it(tmp_path):
    make(tmp_path, {"2024/b.jpg": b"bb", "2024/.fotothiki/b.jpg.json": b"{}", "a.ARW": b"a", "2023/x/y/z.jpg": b"z"})
    (tmp_path / "empty").mkdir()
    got = found(tmp_path)
    assert [item.path for item in got] == [
        "2023",
        "2024",
        "a.ARW",
        "empty",
        "2023/x",
        "2023/x/y",
        "2023/x/y/z.jpg",
        "2024/.fotothiki",
        "2024/b.jpg",
        "2024/.fotothiki/b.jpg.json",
    ]
    by_path = {item.path: item for item in got}
    assert by_path["2024/b.jpg"].size == 2 and not by_path["2024/b.jpg"].is_dir
    assert by_path["empty"].is_dir and by_path["2024/.fotothiki"].is_dir
    assert by_path["a.ARW"].mtime_ns == os.stat(tmp_path / "a.ARW").st_mtime_ns
    assert problems(tmp_path) == []


def test_never_synced_names_are_passed_over(tmp_path):
    make(
        tmp_path,
        {
            "keep.jpg": b"1",
            ".fotothiki-held/2026-01-01_000000/gone.jpg": b"1",
            ".fotothiki-storage/format.json": b"1",
            ".DS_Store": b"1",
            "2024/Thumbs.db": b"1",
            "2024/._keep.jpg": b"1",
            "2024/half.jpg.fotothiki-part": b"1",
            "2024/.unison.keep.jpg.123.unison.tmp": b"1",
            ".lrlight-held/x": b"1",
            ".Trash-1000/files/x.jpg": b"1",
        },
    )
    assert [item.path for item in found(tmp_path)] == ["2024", "keep.jpg"]


def test_the_computer_to_computer_sync_keeps_its_own_list_unchanged():
    assert unison.IGNORE_NAMES is neversync.NAMES
    assert not neversync.is_never_synced("Thumbs.db") and neversync.is_never_synced("Thumbs.db", storage=True)
    assert neversync.is_never_synced(".fotothiki-held") and neversync.is_never_synced("x.fotothiki-part")
    assert scan.is_synced("2024/.fotothiki/a.jpg.json") and not scan.is_synced("2024/.fotothiki-held/a.jpg")


def test_links_are_neither_followed_nor_synced(tmp_path):
    outside = tmp_path / "outside"
    make(outside, {"secret.jpg": b"s"})
    root = tmp_path / "library"
    make(root, {"real.jpg": b"r"})
    try:
        os.symlink(outside, root / "link-to-folder")
        os.symlink(outside / "secret.jpg", root / "link.jpg")
    except OSError:
        pytest.skip("this file system has no links")
    assert [item.path for item in found(root)] == ["real.jpg"]
    with pytest.raises(OSError):
        Reader(root / "link.jpg")


def test_a_folder_inside_the_library_can_be_left_out(tmp_path):
    make(tmp_path, {"a.jpg": b"a", "cache/thumb.jpg": b"t"})
    assert [item.path for item in found(tmp_path, skip=[tmp_path / "cache"])] == ["a.jpg"]


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a folder that cannot be read")
def test_a_folder_that_cannot_be_read_is_unknown_not_empty(tmp_path):
    make(tmp_path, {"locked/a.jpg": b"a", "open/b.jpg": b"b"})
    os.chmod(tmp_path / "locked", 0)
    try:
        got = list(scan.walk(tmp_path))
    finally:
        os.chmod(tmp_path / "locked", 0o755)
    assert Problem("locked", UNREADABLE, True) in got
    assert [item.path for item in got if isinstance(item, Found)] == ["locked", "open", "open/b.jpg"]


def test_a_library_folder_that_is_not_there_is_unknown(tmp_path):
    assert list(scan.walk(tmp_path / "missing")) == [Problem("", UNREADABLE, True)]


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac cannot hold both names")
def test_names_that_differ_only_by_case_or_accent_form_clash(tmp_path):
    composed, decomposed = "Κρήτη.jpg", unicodedata.normalize("NFD", "Κρήτη.jpg")
    assert composed != decomposed
    make(tmp_path, {"IMG.JPG": b"1", "img.jpg": b"2", composed: b"3", decomposed: b"4", "Album/a.jpg": b"5"})
    make(tmp_path, {"album/b.jpg": b"6"})
    try:
        if len(os.listdir(tmp_path)) < 6:
            pytest.skip("this file system cannot hold both names")
    except OSError:
        pytest.skip("this file system cannot hold both names")
    got = list(scan.walk(tmp_path))
    names = [item.path for item in got if isinstance(item, Found)]
    assert names == ["Album", "IMG.JPG", composed, "Album/a.jpg"]
    assert [item for item in got if isinstance(item, Problem)] == [
        Problem("album", CLASH, True),
        Problem("img.jpg", CLASH, False),
        Problem(composed, CLASH, False),
    ]
    kept = next(item for item in got if isinstance(item, Found) and item.path == composed)
    assert kept.local in (composed, decomposed) and (tmp_path / kept.local).exists()
    assert scan.fold("IMG.JPG") == scan.fold("img.jpg") and scan.fold(composed) == scan.fold(decomposed)
    assert scan.fold("a/B") != scan.fold("a/c")


@pytest.mark.skipif(os.name != "posix", reason="needs a name with a backslash")
def test_a_name_the_storage_cannot_hold_is_reported_not_synced(tmp_path):
    make(tmp_path, {"ok.jpg": b"1", "back\\slash.jpg": b"2"})
    (tmp_path / "dir\\x").mkdir()
    got = list(scan.walk(tmp_path))
    assert [item.path for item in got if isinstance(item, Found)] == ["ok.jpg"]
    assert Problem("back\\slash.jpg", BAD_NAME, False) in got and Problem("dir\\x", BAD_NAME, True) in got


def test_names_are_nfc_in_the_records_and_as_the_disk_has_them_locally(tmp_path):
    decomposed = unicodedata.normalize("NFD", "Ελούντα")
    make(tmp_path, {f"{decomposed}/φωτό.jpg": b"1"})
    got = found(tmp_path)
    assert [item.path for item in got] == ["Ελούντα", "Ελούντα/φωτό.jpg"]
    assert all(unicodedata.is_normalized("NFC", item.path) for item in got)
    assert all((tmp_path / item.local).exists() for item in got)


# ---------------------------------------------------------------------------
# Reading a file
# ---------------------------------------------------------------------------
def test_the_fingerprint_is_the_sha256_of_the_content(tmp_path):
    import hashlib

    data = os.urandom(300_000)
    make(tmp_path, {"a.ARW": data, "empty.jpg": b""})
    assert scan.fingerprint(tmp_path / "a.ARW") == (
        hashlib.sha256(data).hexdigest(),
        len(data),
        os.stat(tmp_path / "a.ARW").st_mtime_ns,
    )
    assert scan.fingerprint(tmp_path / "empty.jpg")[:2] == (hashlib.sha256(b"").hexdigest(), 0)
    with pytest.raises(OSError):
        scan.fingerprint(tmp_path / "missing.jpg")
    with pytest.raises((OSError, Busy)):
        scan.fingerprint(tmp_path)


def test_a_reader_gives_the_bytes_in_pieces_and_then_the_fingerprint(tmp_path):
    data = os.urandom(100_000)
    make(tmp_path, {"a.ARW": data})
    with Reader(tmp_path / "a.ARW") as reader:
        assert reader.size == len(data) and reader.hash == ""
        got = b""
        while piece := reader.read(7919):
            got += piece
        assert got == data and reader.hash == scan.fingerprint(tmp_path / "a.ARW")[0]
        assert reader.read(10) == b""
    with Reader(tmp_path / "a.ARW") as reader:
        reader.skip(60_000)
        assert reader.tell() == 60_000 and reader.read() == data[60_000:]
        assert reader.hash == scan.fingerprint(tmp_path / "a.ARW")[0]  # the skipped part counts


@pytest.mark.parametrize("change", ["longer", "shorter", "same size", "touched"])
def test_a_file_that_changes_while_it_is_read_is_refused_at_the_last_byte(tmp_path, change):
    data = b"x" * 50_000
    path = tmp_path / "a.ARW"
    path.write_bytes(data)
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    with Reader(path) as reader:
        first = reader.read(20_000)
        assert first == data[:20_000]
        if change == "longer":
            with open(path, "ab") as out:
                out.write(b"more")
        elif change == "shorter":
            os.truncate(path, 30_000)
        elif change == "same size":
            with open(path, "r+b") as out:
                out.seek(40_000)
                out.write(b"y")
        else:
            os.utime(path, ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
        with pytest.raises(Busy):
            while reader.read(20_000):
                pass
        assert reader.hash == ""


def test_a_reader_refuses_other_content_than_the_planned_one(tmp_path):
    path = tmp_path / "a.ARW"
    path.write_bytes(b"what is there now")
    planned = scan.fingerprint(path)[0]
    with Reader(path, expect=planned) as reader:
        assert reader.read() == b"what is there now"
    with Reader(path, expect="0" * 64) as reader, pytest.raises(Busy):
        reader.read()


def test_a_date_close_to_the_moment_of_looking_is_looked_at_again():
    now = 1_700_000_000_000_000_000
    assert scan.is_racy(now - 1_000_000_000, now) and scan.is_racy(now + 2_000_000_000, now)
    assert not scan.is_racy(now - 10_000_000_000, now)


def test_the_walk_never_carries_the_apps_own_folders_even_inside_the_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(home / ".config" / "fotothiki"))
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(home / ".cache" / "fotothiki"))
    monkeypatch.setenv("FOTOTHIKI_SECRETS_FILE", str(home / "secrets.json"))
    make(home, {
        "Pictures/a.jpg": b"a", ".ssh/id_ed25519": b"key", ".config/fotothiki/secrets.json": b"{}",
        ".config/fotothiki/storage-sync/state.sqlite": b"db", ".cache/fotothiki/x": b"c", "secrets.json": b"{}",
    })
    assert sorted(item.path for item in found(home) if not item.is_dir) == ["Pictures/a.jpg"]
