"""Connector tests: one set that runs against every backend, then what only one of them can show."""

import errno
import io
import os
import sys
import threading
import time
import unicodedata
from pathlib import Path

import pytest

from fotothiki.core import fsutil
from fotothiki.core.storage import folder as folder_module
from fotothiki.core.storage.base import (
    AREA,
    CHUNK,
    Abilities,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    NoSpace,
    NotAllowed,
    NotFound,
    Offline,
    Stamp,
    StorageError,
    clean_path,
    is_inside,
    parent_of,
)
from fotothiki.core.storage.folder import PART_SUFFIX, FolderStorage
from fotothiki.core.storage.s3 import S3Storage
from fotothiki.core.storage.sftp import SftpStorage
from fotothiki.core.storage.memory import START_TIME, Killed, MemoryStorage
from storage_servers import (  # noqa: F401  (session fixtures: S3 on MinIO, WebDAV on Apache, SFTP on OpenSSH)
    minio_server,
    sftp_server,
    webdav_server,
)

OLD_NS = 1_000_000_000 * 10**9


def dir_link(link, target):
    """A link to a folder: a symlink; on Windows a junction (a symlink there needs a privilege most users lack)."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture(params=["folder", "memory", "s3", "webdav", "sftp"])
def storage(request, tmp_path):
    if request.param == "folder":
        root = tmp_path / "store"
        root.mkdir()
        made = FolderStorage(root)
    elif request.param == "s3":
        made = request.getfixturevalue("minio_server").storage()  # its own random prefix in the bucket
        made.check_abilities()
    elif request.param == "webdav":
        made = request.getfixturevalue("webdav_server").storage()  # its own random folder on the server
        made.check_abilities()
    elif request.param == "sftp":
        made = request.getfixturevalue("sftp_server").storage()  # its own random folder on the server
        made.check_abilities()
    else:
        made = MemoryStorage()
    yield made
    made.close()


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "store"
    folder.mkdir()
    return folder


@pytest.fixture
def disk(root):
    return FolderStorage(root)


def put(store, path, data=b"data", **kwargs):
    return store.write(path, io.BytesIO(data), len(data), **kwargs)


def get(store, path, **kwargs):
    return b"".join(store.read(path, **kwargs))


def tree(store, folder="", recursive=False):
    """What a listing holds. A backend that stages its uploads in the library (WebDAV) has the empty staging
    folders of our own area (``.fotothiki-storage``) in it as soon as something was written: those are left
    out. A file left anywhere in that area is not: it stays in the result, so a test sees it."""
    found = {entry.path: entry.is_dir for entry in store.list(folder, recursive=recursive)}
    ours = [path for path in found if path == AREA or path.startswith(AREA + "/")]
    if ours and all(found[path] for path in ours):
        for path in ours:
            del found[path]
    return found


def shown(store, expected, recursive=True):
    """What a recursive listing holds: where folders are not real (S3) it holds files only."""
    if recursive and not store.abilities.real_folders:
        return {path: is_dir for path, is_dir in expected.items() if not is_dir}
    return expected


def is_folder(store, path):
    """True when ``path`` is a folder as ``stat`` says; where folders are not real it never is."""
    found = store.stat(path)
    return found is not None and found.is_dir


def age(store, path):
    """Give a file of a folder storage an old date, so that a rewrite gets a different stamp."""
    if isinstance(store, FolderStorage):
        os.utime(store._root / path, ns=(OLD_NS, OLD_NS))
    elif isinstance(store, SftpStorage):  # the server's dates are whole seconds: set an old one instead of waiting
        store._run(lambda channel: channel.utime(store._abs(path), (OLD_NS // 10**9, OLD_NS // 10**9)))
    else:  # a server's own date for the file moves in ticks of a few milliseconds (Apache's ETag is size and date)
        time.sleep(0.05)


class Breaking:
    """A source that gives ``after`` bytes and then raises ``error``."""

    def __init__(self, data, after, error):
        self.data = data
        self.after = after
        self.error = error
        self.position = 0

    def read(self, count=-1):
        if self.position >= self.after:
            raise self.error
        stop = min(self.position + count, self.after, len(self.data))
        piece = self.data[self.position : stop]
        self.position = stop
        return piece


# clean_path, is_inside, parent_of


def test_clean_path_makes_nfc():
    decomposed = "φωτοά/café.jpg"
    composed = "φωτοά/café.jpg"
    assert decomposed != composed
    assert clean_path(decomposed) == composed
    assert clean_path(composed) == composed
    assert unicodedata.is_normalized("NFC", clean_path(decomposed))


def test_clean_path_allows_the_top_folder_and_plain_paths():
    assert clean_path("") == ""
    assert clean_path("a") == "a"
    assert clean_path("a b/c d.jpg") == "a b/c d.jpg"


@pytest.mark.parametrize(
    "bad", ["/abs", "a//b", "a/./b", "a/../b", "..", ".", "a/", "a\\b", "a\x00b", "\x00", "/", None, 5, b"a"]
)
def test_clean_path_refuses(bad):
    with pytest.raises(BadPath):
        clean_path(bad)


def test_is_inside_and_parent_of():
    assert not is_inside("a", "a")
    assert not is_inside("", "")
    assert not is_inside("ab/c", "a")
    assert not is_inside("a", "a/b")
    assert is_inside("a/b", "a")
    assert is_inside("a/b/c", "a")
    assert is_inside("a", "")
    assert not is_inside("", "a")
    assert parent_of("a/b/c") == "a/b"
    assert parent_of("a") == ""
    assert parent_of("") == ""


# Shared behaviour


def test_write_then_stat(storage):
    stamp = put(storage, "a.jpg", b"hello")
    entry = storage.stat("a.jpg")
    assert entry.path == "a.jpg"
    assert entry.name == "a.jpg"
    assert not entry.is_dir
    assert entry.size == 5
    assert entry.stamp == stamp
    assert stamp.size == 5
    assert isinstance(entry.modified, float)


def test_stat_of_a_missing_file_and_of_folders(storage):
    assert storage.stat("nothing.jpg") is None
    assert storage.stat("no/such/file.jpg") is None
    put(storage, "a/b.jpg")
    if storage.abilities.real_folders:
        assert storage.stat("a").is_dir
        assert storage.stat("a").stamp is None
        assert storage.stat("").is_dir
    else:  # a folder is only the start of some names
        assert storage.stat("a") is None
        assert storage.stat("") is None
    put(storage, "plain.jpg")
    assert storage.stat("plain.jpg/inside") is None


def test_read_whole_and_ranges(storage):
    put(storage, "a.bin", b"0123456789")
    assert get(storage, "a.bin") == b"0123456789"
    assert get(storage, "a.bin", start=3) == b"3456789"
    assert get(storage, "a.bin", end=4) == b"0123"
    assert get(storage, "a.bin", start=2, end=6) == b"2345"
    assert get(storage, "a.bin", start=10) == b""
    assert get(storage, "a.bin", start=50) == b""
    assert get(storage, "a.bin", start=6, end=6) == b""
    assert get(storage, "a.bin", start=6, end=2) == b""
    assert get(storage, "a.bin", end=500) == b"0123456789"


def test_read_of_a_missing_file_is_not_found(storage):
    with pytest.raises(NotFound):
        list(storage.read("nothing.bin"))
    put(storage, "a/b.bin")
    with pytest.raises(NotFound):
        list(storage.read("a"))
    with pytest.raises(NotFound):
        list(storage.read(""))


def test_zero_byte_file(storage):
    stamp = put(storage, "empty.txt", b"")
    assert stamp.size == 0
    assert storage.stat("empty.txt").size == 0
    assert get(storage, "empty.txt") == b""


def test_big_file_comes_back_in_pieces_of_at_most_chunk(storage):
    data = bytes(range(256)) * (2 * CHUNK // 256) + bytes(17)
    put(storage, "big.bin", data)
    pieces = list(storage.read("big.bin"))
    assert len(pieces) >= 3
    assert all(0 < len(piece) <= CHUNK for piece in pieces)
    assert b"".join(pieces) == data
    middle = b"".join(storage.read("big.bin", start=CHUNK - 3, end=CHUNK + 5))
    assert middle == data[CHUNK - 3 : CHUNK + 5]


def test_write_reports_progress(storage):
    data = b"x" * (CHUNK + 10)
    seen = []
    put(storage, "p.bin", data, progress=seen.append)
    assert seen[-1] == len(data)
    assert seen == sorted(seen)
    assert all(0 < value <= len(data) for value in seen)


def test_write_reads_no_more_than_size(storage):
    source = io.BytesIO(b"0123456789")
    storage.write("a.bin", source, 4)
    assert get(storage, "a.bin") == b"0123"
    assert source.tell() == 4


def test_write_makes_the_folders_on_the_way(storage):
    put(storage, "a/b/c.jpg")
    assert is_folder(storage, "a") is storage.abilities.real_folders
    assert is_folder(storage, "a/b") is storage.abilities.real_folders
    assert storage.stat("a/b/c.jpg").size == 4


def test_list_one_level_and_recursive(storage):
    put(storage, "top.jpg")
    put(storage, "a/one.jpg")
    put(storage, "a/b/two.jpg")
    put(storage, "c/three.jpg")
    assert tree(storage) == {"top.jpg": False, "a": True, "c": True}
    assert tree(storage, "a") == {"a/one.jpg": False, "a/b": True}
    assert tree(storage, "", recursive=True) == shown(
        storage,
        {
            "top.jpg": False,
            "a": True,
            "a/one.jpg": False,
            "a/b": True,
            "a/b/two.jpg": False,
            "c": True,
            "c/three.jpg": False,
        },
    )
    assert tree(storage, "a", recursive=True) == shown(
        storage, {"a/one.jpg": False, "a/b": True, "a/b/two.jpg": False}
    )
    entry = next(e for e in storage.list("a") if e.path == "a/one.jpg")
    assert entry.size == 4 and entry.stamp.size == 4 and entry.name == "one.jpg"
    folder = next(e for e in storage.list("") if e.path == "a")
    assert folder.is_dir and folder.stamp is None


def test_list_of_a_missing_folder_or_a_file_is_empty(storage):
    assert tree(storage) == {}
    assert tree(storage, "nothing") == {}
    assert tree(storage, "nothing/deeper", recursive=True) == {}
    put(storage, "a.jpg")
    assert tree(storage, "a.jpg") == {}


def test_names_in_greek_and_with_spaces_survive(storage):
    put(storage, "Διακοπές 2024/Ηλιοβασίλεμα στη Σαντορίνη.jpg", b"sun")
    assert tree(storage, "", recursive=True) == shown(
        storage,
        {
            "Διακοπές 2024": True,
            "Διακοπές 2024/Ηλιοβασίλεμα στη Σαντορίνη.jpg": False,
        },
    )
    assert get(storage, "Διακοπές 2024/Ηλιοβασίλεμα στη Σαντορίνη.jpg") == b"sun"


def test_a_decomposed_name_is_the_same_file_as_the_composed_one(storage):
    put(storage, "café.jpg", b"one")
    assert storage.stat("café.jpg").size == 3
    assert list(tree(storage)) == ["café.jpg"]
    put(storage, "café.jpg", b"three")
    assert get(storage, "café.jpg") == b"three"


def test_only_if_absent_on_a_free_name_works(storage):
    stamp = put(storage, "a.jpg", b"first", only_if_absent=True)
    assert stamp == storage.stat("a.jpg").stamp
    assert get(storage, "a.jpg") == b"first"


def test_only_if_absent_on_a_taken_name_is_refused_and_nothing_changes(storage):
    put(storage, "a.jpg", b"first")
    before = storage.stat("a.jpg")
    with pytest.raises(AlreadyThere):
        put(storage, "a.jpg", b"second!", only_if_absent=True)
    assert get(storage, "a.jpg") == b"first"
    assert storage.stat("a.jpg") == before
    assert list(tree(storage)) == ["a.jpg"]


def test_only_if_absent_on_a_folder_name_is_refused(storage):
    put(storage, "a/b.jpg")
    if not storage.abilities.real_folders:
        # S3: "a" is no file, so the name is free; a file "a" and a file "a/b.jpg" are both allowed there.
        put(storage, "a", b"x", only_if_absent=True)
        assert get(storage, "a") == b"x"
        assert get(storage, "a/b.jpg") == b"data"
        return
    with pytest.raises(AlreadyThere):
        put(storage, "a", b"x", only_if_absent=True)
    assert storage.stat("a").is_dir


def test_a_plain_write_replaces(storage):
    put(storage, "a.jpg", b"first")
    put(storage, "a.jpg", b"second one")
    assert get(storage, "a.jpg") == b"second one"
    assert storage.stat("a.jpg").size == 10
    assert list(tree(storage)) == ["a.jpg"]


def test_only_if_stamp_with_the_right_stamp_replaces(storage):
    put(storage, "a.jpg", b"first")
    age(storage, "a.jpg")
    stamp = storage.stat("a.jpg").stamp
    new = put(storage, "a.jpg", b"second", only_if_stamp=stamp)
    assert get(storage, "a.jpg") == b"second"
    assert new == storage.stat("a.jpg").stamp
    assert new != stamp


def test_only_if_stamp_with_an_old_stamp_is_refused_and_nothing_changes(storage):
    put(storage, "a.jpg", b"first")
    age(storage, "a.jpg")
    old = storage.stat("a.jpg").stamp
    put(storage, "a.jpg", b"second")
    with pytest.raises(ChangedMeanwhile):
        put(storage, "a.jpg", b"third", only_if_stamp=old)
    assert get(storage, "a.jpg") == b"second"


def test_only_if_stamp_on_a_missing_file_is_refused(storage):
    with pytest.raises(ChangedMeanwhile):
        put(storage, "a.jpg", b"x", only_if_stamp=Stamp(1, "1"))
    assert storage.stat("a.jpg") is None
    assert tree(storage) == {}


def test_both_conditions_at_once_is_a_mistake(storage):
    with pytest.raises(ValueError):
        put(storage, "a.jpg", only_if_absent=True, only_if_stamp=Stamp(1, "1"))


def test_a_rewrite_with_the_same_size_has_another_stamp(storage):
    put(storage, "a.jpg", b"AAAA")
    age(storage, "a.jpg")
    first = storage.stat("a.jpg").stamp
    put(storage, "a.jpg", b"BBBB")
    second = storage.stat("a.jpg").stamp
    assert first.size == second.size
    assert first != second


def test_a_short_source_stores_nothing(storage):
    with pytest.raises(StorageError):
        storage.write("new/a.jpg", io.BytesIO(b"12345"), 10)
    assert storage.stat("new/a.jpg") is None
    assert [p for p in tree(storage, "", recursive=True) if not p.startswith("new")] == []
    assert not any(not is_dir for is_dir in tree(storage, "", recursive=True).values())


class OwnError(Exception):
    """An error of the caller's own, raised by its source (a file that changed while it was read)."""


def test_an_error_of_the_source_itself_comes_out_as_it_is_and_nothing_is_stored(storage):
    put(storage, "a.jpg", b"the old content")
    before = storage.stat("a.jpg")
    data = b"x" * 300_000
    for path, kwargs in (
        ("new/b.jpg", {}),
        ("c.jpg", {"only_if_absent": True}),
        ("a.jpg", {}),
        ("a.jpg", {"only_if_stamp": before.stamp}),
        ("d.jpg", {"only_if_absent": True, "resume_key": "key-1"}),
    ):
        mine = OwnError("the caller's own")
        with pytest.raises(OwnError) as caught:
            storage.write(path, Breaking(data, 200_000, mine), len(data), **kwargs)
        assert caught.value is mine
    assert get(storage, "a.jpg") == b"the old content" and storage.stat("a.jpg") == before
    assert [path for path, is_dir in tree(storage, "", recursive=True).items() if not is_dir] == ["a.jpg"]
    # a later upload with the same key still works, from wherever the storage says it stands
    other = b"y" * 300_000
    offset = storage.resume_offset("key-1", "d.jpg", len(other))
    source = io.BytesIO(other)
    source.seek(offset)
    storage.write("d.jpg", source, len(other), only_if_absent=True, resume_key="key-1")
    assert get(storage, "d.jpg")[offset:] == other[offset:]


def test_a_short_source_leaves_the_old_file_whole(storage):
    put(storage, "a.jpg", b"the old content")
    before = storage.stat("a.jpg")
    with pytest.raises(StorageError):
        storage.write("a.jpg", io.BytesIO(b"123"), 10)
    assert get(storage, "a.jpg") == b"the old content"
    assert storage.stat("a.jpg") == before
    assert list(tree(storage)) == ["a.jpg"]


def test_a_short_source_with_a_condition_stores_nothing(storage):
    put(storage, "a.jpg", b"old")
    stamp = storage.stat("a.jpg").stamp
    with pytest.raises(StorageError):
        storage.write("a.jpg", io.BytesIO(b"1"), 10, only_if_stamp=stamp)
    with pytest.raises(StorageError):
        storage.write("b.jpg", io.BytesIO(b"1"), 10, only_if_absent=True)
    assert tree(storage) == {"a.jpg": False}
    assert get(storage, "a.jpg") == b"old"


def test_a_file_cannot_be_written_to_the_top_folder_or_a_reserved_name(storage):
    with pytest.raises(BadPath):
        put(storage, "")
    with pytest.raises(BadPath):
        put(storage, f"a/x{PART_SUFFIX}")
    with pytest.raises(BadPath):
        put(storage, "../escape")
    assert tree(storage, "", recursive=True) == {}


def test_a_file_cannot_go_where_a_part_of_its_path_is_a_file(storage):
    put(storage, "a", b"file")
    if not storage.abilities.real_folders:
        put(storage, "a/b.jpg")  # S3 has no folders to be in the way: both names hold a file
        assert get(storage, "a/b.jpg") == b"data"
        assert get(storage, "a") == b"file"
        return
    with pytest.raises(StorageError):
        put(storage, "a/b.jpg")
    assert get(storage, "a") == b"file"


def test_a_plain_write_over_a_folder_is_refused(storage):
    put(storage, "a/b.jpg")
    if not storage.abilities.real_folders:
        put(storage, "a", b"x")  # S3: "a" is no file, so this makes one next to "a/b.jpg"
        assert get(storage, "a") == b"x"
        assert get(storage, "a/b.jpg") == b"data"
        return
    with pytest.raises(StorageError):
        put(storage, "a", b"x")
    assert storage.stat("a").is_dir
    assert get(storage, "a/b.jpg") == b"data"


def test_move_works_and_makes_folders(storage):
    put(storage, "a.jpg", b"content")
    stamp = storage.stat("a.jpg").stamp
    storage.move("a.jpg", "x/y/b.jpg")
    assert storage.stat("a.jpg") is None
    assert get(storage, "x/y/b.jpg") == b"content"
    assert is_folder(storage, "x/y") is storage.abilities.real_folders
    moved = storage.stat("x/y/b.jpg").stamp
    if isinstance(storage, S3Storage):
        # A copy to a free name is put together from parts, so the server can refuse a taken name in one step:
        # the object gets the tag of an upload in parts. The content and the size are what stay.
        assert moved.size == stamp.size
    else:
        assert moved == stamp
    assert tree(storage, "", recursive=True) == shown(storage, {"x": True, "x/y": True, "x/y/b.jpg": False})


def test_move_of_a_missing_source_is_not_found(storage):
    with pytest.raises(NotFound):
        storage.move("nothing.jpg", "b.jpg")
    assert storage.stat("b.jpg") is None


def test_move_onto_a_taken_name_is_refused_and_both_stay(storage):
    put(storage, "a.jpg", b"source")
    put(storage, "b.jpg", b"target")
    with pytest.raises(AlreadyThere):
        storage.move("a.jpg", "b.jpg")
    assert get(storage, "a.jpg") == b"source"
    assert get(storage, "b.jpg") == b"target"
    with pytest.raises(AlreadyThere):
        storage.move("a.jpg", "a.jpg")
    assert get(storage, "a.jpg") == b"source"


def test_move_with_overwrite_replaces(storage):
    put(storage, "a.jpg", b"source")
    put(storage, "b.jpg", b"target")
    storage.move("a.jpg", "b.jpg", overwrite=True)
    assert storage.stat("a.jpg") is None
    assert get(storage, "b.jpg") == b"source"
    storage.move("b.jpg", "b.jpg", overwrite=True)
    assert get(storage, "b.jpg") == b"source"


def test_a_folder_cannot_be_moved_or_copied(storage):
    put(storage, "a/b.jpg")
    with pytest.raises(StorageError):
        storage.move("a", "c")
    with pytest.raises(StorageError):
        storage.copy("a", "c")
    with pytest.raises(StorageError):
        storage.move("", "c")
    assert tree(storage, "", recursive=True) == shown(storage, {"a": True, "a/b.jpg": False})


def test_copy_works_and_the_source_stays(storage):
    put(storage, "a.jpg", b"content")
    stamp = storage.copy("a.jpg", "x/b.jpg")
    assert get(storage, "a.jpg") == b"content"
    assert get(storage, "x/b.jpg") == b"content"
    assert stamp == storage.stat("x/b.jpg").stamp
    assert stamp.size == 7
    assert is_folder(storage, "x") is storage.abilities.real_folders


def test_copy_of_a_missing_source_is_not_found(storage):
    with pytest.raises(NotFound):
        storage.copy("nothing.jpg", "b.jpg")
    assert storage.stat("b.jpg") is None


def test_copy_onto_a_taken_name_is_refused_and_both_stay(storage):
    put(storage, "a.jpg", b"source")
    put(storage, "b.jpg", b"target")
    with pytest.raises(AlreadyThere):
        storage.copy("a.jpg", "b.jpg")
    assert get(storage, "a.jpg") == b"source"
    assert get(storage, "b.jpg") == b"target"
    assert set(tree(storage)) == {"a.jpg", "b.jpg"}


def test_copy_with_overwrite_replaces_and_the_source_stays(storage):
    put(storage, "a.jpg", b"source")
    put(storage, "b.jpg", b"target")
    storage.copy("a.jpg", "b.jpg", overwrite=True)
    assert get(storage, "a.jpg") == b"source"
    assert get(storage, "b.jpg") == b"source"


def test_a_big_copy_is_identical(storage):
    data = os.urandom(CHUNK + 1234)
    put(storage, "a.bin", data)
    storage.copy("a.bin", "b.bin")
    assert get(storage, "b.bin") == data


def test_delete_gives_true_then_false(storage):
    put(storage, "a/b.jpg")
    assert storage.delete("a/b.jpg") is True
    assert storage.delete("a/b.jpg") is False
    assert storage.delete("never/there.jpg") is False
    assert storage.stat("a/b.jpg") is None
    assert is_folder(storage, "a") is storage.abilities.real_folders  # the folder stays; on S3 it never was one


def test_delete_never_removes_a_folder(storage):
    put(storage, "a/b.jpg")
    if storage.abilities.real_folders:
        with pytest.raises(StorageError):
            storage.delete("a")
    else:
        assert storage.delete("a") is False  # no file is called "a"
    with pytest.raises(StorageError):
        storage.delete("")
    assert get(storage, "a/b.jpg") == b"data"
    storage.delete("a/b.jpg")
    if storage.abilities.real_folders:
        with pytest.raises(StorageError):
            storage.delete("a")
    else:
        assert storage.delete("a") is False
    assert is_folder(storage, "a") is storage.abilities.real_folders


def test_remove_folder(storage):
    put(storage, "a/b/c.jpg")
    assert storage.remove_folder("a/b") is False  # something in it
    assert storage.remove_folder("a") is False  # a folder in it
    assert storage.stat("a/b/c.jpg") is not None
    storage.delete("a/b/c.jpg")
    assert storage.remove_folder("a/b") is True
    assert storage.stat("a/b") is None
    assert storage.remove_folder("a") is True
    assert storage.stat("a") is None
    assert storage.remove_folder("a") is True  # already gone
    assert storage.remove_folder("never/there") is True


def test_remove_folder_never_removes_the_top_folder(storage):
    assert storage.remove_folder("") is False
    put(storage, "a.jpg")
    assert storage.remove_folder("") is False
    assert is_folder(storage, "") is storage.abilities.real_folders
    assert storage.stat("a.jpg") is not None


def test_make_folder(storage):
    storage.make_folder("a/b/c")
    assert tree(storage, "", recursive=True) == shown(storage, {"a": True, "a/b": True, "a/b/c": True})
    if not storage.abilities.real_folders:
        assert tree(storage, "", recursive=True) == {}  # S3: making a folder makes nothing
    storage.make_folder("a/b/c")  # already there
    storage.make_folder("")
    put(storage, "file")
    if storage.abilities.real_folders:
        with pytest.raises(StorageError):
            storage.make_folder("file")
        with pytest.raises(StorageError):
            storage.make_folder("file/inside")
    else:
        storage.make_folder("file")
        storage.make_folder("file/inside")
        assert tree(storage, "", recursive=True) == {"file": False}
    assert storage.remove_folder("a/b/c") is True


def test_abort_unfinished_with_nothing_unfinished_is_zero(storage):
    put(storage, "a/b.jpg")
    assert storage.abort_unfinished() == 0
    assert storage.abort_unfinished("a") == 0
    assert storage.abort_unfinished("nothing") == 0
    assert get(storage, "a/b.jpg") == b"data"


def test_close_can_be_called(storage):
    storage.close()


def test_errors_never_carry_the_absolute_path(storage, tmp_path):
    put(storage, "taken.jpg", b"x")
    put(storage, "dir/inner.jpg", b"x")
    stamp = storage.stat("taken.jpg").stamp
    wrong_stamp = Stamp(stamp.size, stamp.tag + "0")
    attempts = [
        lambda: put(storage, "taken.jpg", b"y", only_if_absent=True),
        lambda: put(storage, "taken.jpg", b"y", only_if_stamp=wrong_stamp),
        lambda: list(storage.read("missing.jpg")),
        lambda: storage.move("missing.jpg", "x.jpg"),
        lambda: storage.move("taken.jpg", "dir/inner.jpg"),
        lambda: storage.copy("missing.jpg", "x.jpg"),
        lambda: storage.copy("taken.jpg", "dir/inner.jpg"),
        lambda: storage.write("short.jpg", io.BytesIO(b"1"), 5),
        lambda: put(storage, "/abs"),
        lambda: put(storage, "a/../b"),
        lambda: storage.move("dir", "other"),
        lambda: put(storage, f"x{PART_SUFFIX}"),
        lambda: put(storage, ""),
    ]
    if storage.abilities.real_folders:  # on S3 neither of these fails: no folders, no files in the way
        attempts += [lambda: put(storage, "taken.jpg/under"), lambda: storage.delete("dir")]
    for attempt in attempts:
        with pytest.raises(StorageError) as caught:
            attempt()
        assert str(tmp_path) not in caught.value.message
        assert str(tmp_path) not in str(caught.value)
        assert caught.value.message
        assert caught.value.__cause__ is None


def test_error_codes(storage):
    put(storage, "a.jpg")
    codes = []
    for attempt in (
        lambda: put(storage, "a.jpg", only_if_absent=True),
        lambda: put(storage, "a.jpg", only_if_stamp=Stamp(99, "x")),
        lambda: storage.move("none", "x"),
        lambda: put(storage, "../x"),
        lambda: storage.write("b", io.BytesIO(b""), 3),
    ):
        with pytest.raises(StorageError) as caught:
            attempt()
        codes.append(caught.value.code)
    assert codes == ["exists", "changed", "not_found", "bad_path", "failed"]


def test_abilities_say_what_the_backend_does(storage):
    abilities = storage.abilities
    if isinstance(storage, S3Storage):
        assert abilities.one_step_move is False  # a copy and then a delete
        assert abilities.real_folders is False
        # a move to a taken name is refused by the server itself when it refuses such a write (the test server does)
        assert abilities.refuses_existing_move is abilities.refuses_existing_write is True
        assert abilities.resumes_uploads is True
    else:
        assert abilities.one_step_move is True
        assert abilities.real_folders is True
    assert isinstance(abilities.date_step, float)


def test_eight_threads_write_the_same_new_path_and_one_wins(storage):
    if isinstance(storage, S3Storage):
        # The test server must refuse in one step (a failure here is the finding, not something to hide).
        assert storage.abilities.refuses_existing_write is True
    refuses = storage.abilities.refuses_existing_write
    if not refuses:
        # No one-step refusal here (no hard links, or a server whose check can be beaten): the backend says so
        # and looks first, which leaves a gap. What must hold all the same is below.
        assert storage.abilities.refuses_existing_move is False
    contents = [bytes([n]) * (CHUNK + 100 + n) for n in range(8)]
    barrier = threading.Barrier(8)
    outcomes = [None] * 8

    def work(n):
        barrier.wait()
        try:
            outcomes[n] = put(storage, "race/new.bin", contents[n], only_if_absent=True)
        except AlreadyThere as error:
            outcomes[n] = error
        except BaseException as error:  # a surprise is a failure, reported below
            outcomes[n] = error

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [n for n, outcome in enumerate(outcomes) if isinstance(outcome, Stamp)]
    losers = [outcome for outcome in outcomes if isinstance(outcome, AlreadyThere)]
    if refuses:
        assert len(winners) == 1, outcomes
        assert len(losers) == 7, outcomes
        assert get(storage, "race/new.bin") == contents[winners[0]]
        assert storage.stat("race/new.bin").stamp == outcomes[winners[0]]
    else:
        # Two writers may both get through the gap; then the one that came first is told that its file was
        # changed right after it was stored (a StorageError), and never that it won.
        others = [o for o in outcomes if not isinstance(o, (Stamp, AlreadyThere))]
        assert all(type(o) is StorageError for o in others), outcomes
        assert len(winners) >= 1, outcomes
        assert get(storage, "race/new.bin") in contents  # one writer's whole content, never a mix
        assert storage.stat("race/new.bin").stamp in [outcomes[n] for n in winners]
    assert list(tree(storage, "race")) == ["race/new.bin"]


def test_threads_writing_different_paths_do_not_disturb_each_other(storage):
    barrier = threading.Barrier(8)
    errors = []

    def work(n):
        try:
            barrier.wait()
            for round_ in range(5):
                put(storage, f"t{n}/f{round_}.bin", bytes([n]) * 1000)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    for n in range(8):
        for round_ in range(5):
            assert get(storage, f"t{n}/f{round_}.bin") == bytes([n]) * 1000


# FolderStorage only


def test_folder_root_that_is_missing_is_not_found(tmp_path):
    with pytest.raises(NotFound) as caught:
        FolderStorage(tmp_path / "nothing")
    assert str(tmp_path) not in caught.value.message
    (tmp_path / "file").write_text("x")
    with pytest.raises(NotFound):
        FolderStorage(tmp_path / "file")


def test_folder_init_leaves_nothing_behind_and_finds_links(root):
    store = FolderStorage(root)
    assert os.listdir(root) == []
    assert store.abilities.refuses_existing_write is True
    assert store.abilities.refuses_existing_move is True
    assert store.abilities.refuses_changed_write is False
    assert store.abilities.one_step_move is True
    assert store.abilities.real_folders is True
    assert store.abilities.resumes_uploads is False
    assert store.abilities.date_step == 1.0


def test_folder_without_hard_links_looks_first_and_says_so(root, monkeypatch):
    monkeypatch.setattr(folder_module, "_links_work", lambda _root: False)
    store = FolderStorage(root)
    assert store.abilities.refuses_existing_write is False
    assert store.abilities.refuses_existing_move is False
    put(store, "a.jpg", b"first", only_if_absent=True)
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", b"second", only_if_absent=True)
    assert get(store, "a.jpg") == b"first"
    store.move("a.jpg", "b.jpg")
    put(store, "c.jpg", b"other")
    with pytest.raises(AlreadyThere):
        store.move("c.jpg", "b.jpg")
    with pytest.raises(AlreadyThere):
        store.copy("c.jpg", "b.jpg")
    assert get(store, "b.jpg") == b"first"
    assert get(store, "c.jpg") == b"other"
    assert sorted(os.listdir(root)) == ["b.jpg", "c.jpg"]


def test_folder_whose_link_call_fails_later_still_refuses_by_looking(root, monkeypatch):
    store = FolderStorage(root)

    def no_links(*_args, **_kwargs):
        raise OSError(errno.EPERM, "not supported here")

    monkeypatch.setattr(folder_module.os, "link", no_links)
    put(store, "a.jpg", b"first", only_if_absent=True)
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", b"second", only_if_absent=True)
    store.move("a.jpg", "b.jpg")
    assert get(store, "b.jpg") == b"first"
    assert sorted(os.listdir(root)) == ["b.jpg"]


def test_folder_whose_link_call_fails_later_stops_promising(root, monkeypatch):
    store = FolderStorage(root)
    assert store.abilities.refuses_existing_write and store.abilities.refuses_existing_move

    def no_links(*_args, **_kwargs):
        raise OSError(errno.EPERM, "not supported here")

    monkeypatch.setattr(folder_module.os, "link", no_links)
    put(store, "a.jpg", b"first", only_if_absent=True)
    assert not store.abilities.refuses_existing_write
    assert not store.abilities.refuses_existing_move


def test_folder_a_move_that_cannot_leave_its_old_name_says_so_and_loses_nothing(root, monkeypatch):
    store = FolderStorage(root)
    put(store, "a.jpg", b"first")
    real_unlink = os.unlink

    def stuck(path, *args, **kwargs):
        if os.path.basename(path) == "a.jpg":
            raise OSError(errno.EIO, "stuck")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(folder_module.os, "unlink", stuck)
    with pytest.raises(StorageError):
        store.move("a.jpg", "b.jpg")
    monkeypatch.undo()
    # under both names, never under neither
    assert get(store, "a.jpg") == b"first" and get(store, "b.jpg") == b"first"


def test_resume_offset_is_zero_where_uploads_cannot_continue(root):
    assert FolderStorage(root).resume_offset("key", "a.jpg", 10) == 0


def test_folder_stamp_is_size_and_mtime_ns_and_modified_is_mtime(root, disk):
    put(disk, "a.jpg", b"12345")
    extra = 100 if sys.platform == "win32" else 123  # Windows keeps file times in steps of 100 ns
    os.utime(root / "a.jpg", ns=(OLD_NS, OLD_NS + extra))
    entry = disk.stat("a.jpg")
    assert entry.stamp == Stamp(5, str(OLD_NS + extra))
    assert entry.modified == pytest.approx((OLD_NS + extra) / 1e9)
    listed = next(iter(disk.list()))
    assert listed.stamp == entry.stamp and listed.modified == entry.modified


def test_folder_write_lives_in_a_temp_file_beside_the_target_until_done(root, disk):
    seen = []

    def look(_done):
        seen.append(sorted(os.listdir(root / "a")))

    put(disk, "a/b.jpg", b"x" * 10, progress=look)
    assert len(seen) == 1
    assert len(seen[0]) == 1 and seen[0][0].endswith(PART_SUFFIX) and seen[0][0] != "b.jpg"
    assert os.listdir(root / "a") == ["b.jpg"]


def test_folder_symlinks_inside_the_storage_are_not_seen(root, disk, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.jpg").write_bytes(b"secret")
    dir_link(root / "folder_link", outside)
    if sys.platform != "win32":  # file symlinks need a privilege on Windows
        (root / "file_link").symlink_to(outside / "secret.jpg")
        (root / "dangling").symlink_to(tmp_path / "nowhere")
    put(disk, "real.jpg")
    assert tree(disk) == {"real.jpg": False}
    assert tree(disk, "", recursive=True) == {"real.jpg": False}
    assert tree(disk, "folder_link", recursive=True) == {}
    assert disk.stat("folder_link") is None
    if sys.platform != "win32":
        assert disk.stat("file_link") is None
        assert disk.stat("dangling") is None
        with pytest.raises(NotFound):
            list(disk.read("file_link"))
        assert disk.delete("file_link") is False
    assert disk.remove_folder("folder_link") is True
    assert (outside / "secret.jpg").read_bytes() == b"secret"
    assert fsutil.is_link(root / "folder_link")


def test_folder_never_goes_out_through_a_linked_folder(root, disk, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.jpg").write_bytes(b"secret")
    dir_link(root / "link", outside)
    put(disk, "mine.jpg", b"mine")
    attempts = [
        lambda: put(disk, "link/new.jpg"),
        lambda: put(disk, "link/deeper/new.jpg"),
        lambda: put(disk, "link/secret.jpg"),
        lambda: disk.stat("link/secret.jpg"),
        lambda: list(disk.read("link/secret.jpg")),
        lambda: disk.delete("link/secret.jpg"),
        lambda: disk.move("mine.jpg", "link/moved.jpg"),
        lambda: disk.move("link/secret.jpg", "stolen.jpg"),
        lambda: disk.copy("link/secret.jpg", "stolen.jpg"),
        lambda: disk.copy("mine.jpg", "link/copied.jpg"),
        lambda: disk.make_folder("link/made"),
        lambda: disk.remove_folder("link/sub"),
        lambda: list(disk.list("link/sub")),
    ]
    for attempt in attempts:
        with pytest.raises(BadPath):
            attempt()
    assert sorted(os.listdir(outside)) == ["secret.jpg"]
    assert (outside / "secret.jpg").read_bytes() == b"secret"
    assert get(disk, "mine.jpg") == b"mine"
    assert disk.stat("stolen.jpg") is None


def test_folder_a_link_back_inside_the_root_is_also_not_listed(root, disk):
    put(disk, "a/b.jpg")
    dir_link(root / "again", root / "a")
    assert set(tree(disk, "", recursive=True)) == {"a", "a/b.jpg"}
    assert disk.stat("again") is None


@pytest.mark.skipif(sys.platform == "win32", reason="a file symlink needs a privilege on Windows")
def test_folder_writing_over_a_link_replaces_the_link_not_its_target(root, disk, tmp_path):
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"keep me")
    (root / "name.jpg").symlink_to(outside)
    put(disk, "name.jpg", b"new")
    assert outside.read_bytes() == b"keep me"
    assert get(disk, "name.jpg") == b"new"
    assert not os.path.islink(root / "name.jpg")


def test_folder_leftovers_are_not_listed_and_abort_unfinished_removes_them(root, disk):
    put(disk, "a/keep.jpg", b"keep")
    (root / "a" / f"one{PART_SUFFIX}").write_bytes(b"partial")
    (root / "a" / "deeper").mkdir()
    (root / "a" / "deeper" / f"two{PART_SUFFIX}").write_bytes(b"partial")
    (root / f"three{PART_SUFFIX}").write_bytes(b"partial")
    assert set(tree(disk, "", recursive=True)) == {"a", "a/keep.jpg", "a/deeper"}
    assert set(tree(disk, "a")) == {"a/keep.jpg", "a/deeper"}
    assert disk.abort_unfinished("a") == 2
    assert os.path.exists(root / f"three{PART_SUFFIX}")
    assert not os.path.exists(root / "a" / f"one{PART_SUFFIX}")
    assert disk.abort_unfinished("") == 1
    assert disk.abort_unfinished("") == 0
    assert get(disk, "a/keep.jpg") == b"keep"
    assert disk.remove_folder("a/deeper") is True


def test_folder_abort_unfinished_does_not_follow_links(root, disk, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / f"x{PART_SUFFIX}").write_bytes(b"not ours")
    dir_link(root / "link", outside)
    assert disk.abort_unfinished("") == 0
    assert (outside / f"x{PART_SUFFIX}").exists()


@pytest.mark.parametrize("error", [RuntimeError("boom"), KeyboardInterrupt(), Killed()])
@pytest.mark.parametrize("after", [0, 7])
def test_folder_a_source_that_raises_leaves_no_temp_file(root, disk, error, after):
    put(disk, "a/old.jpg", b"old")
    put(disk, "a/new.jpg", b"previous")
    with pytest.raises(type(error)):
        disk.write("a/new.jpg", Breaking(b"x" * 20, after, error), 20)
    with pytest.raises(type(error)):
        disk.write("a/fresh.jpg", Breaking(b"x" * 20, after, error), 20, only_if_absent=True)
    assert sorted(os.listdir(root / "a")) == ["new.jpg", "old.jpg"]
    assert get(disk, "a/new.jpg") == b"previous"


def test_folder_a_failed_write_into_a_new_folder_leaves_no_file(root, disk):
    with pytest.raises(Killed):
        disk.write("n/f.jpg", Breaking(b"x" * 20, 5, Killed()), 20)
    assert [name for _dir, _dirs, names in os.walk(root) for name in names] == []


def test_folder_a_failed_publish_leaves_no_temp_file(root, disk):
    put(disk, "a.jpg", b"first")
    with pytest.raises(AlreadyThere):
        put(disk, "a.jpg", b"second", only_if_absent=True)
    with pytest.raises(ChangedMeanwhile):
        put(disk, "a.jpg", b"second", only_if_stamp=Stamp(1, "no"))
    with pytest.raises(AlreadyThere):
        disk.copy("a.jpg", "a.jpg")
    assert os.listdir(root) == ["a.jpg"]


def test_folder_no_file_has_a_temp_name_after_many_writes(root, disk):
    for n in range(20):
        put(disk, f"d{n % 3}/f{n}.jpg", b"x" * n)
    for n in range(20):
        disk.move(f"d{n % 3}/f{n}.jpg", f"m/f{n}.jpg")
    names = [name for _dir, _dirs, files in os.walk(root) for name in files]
    assert len(names) == 20
    assert not any(name.endswith(PART_SUFFIX) for name in names)


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (errno.ENOSPC, NoSpace),
        (errno.EDQUOT, NoSpace),
        (errno.EACCES, NotAllowed),
        (errno.EPERM, NotAllowed),
        (errno.EROFS, NotAllowed),
        (errno.ENOENT, NotFound),
        (errno.EIO, StorageError),
        (errno.ENAMETOOLONG, StorageError),
    ],
)
def test_folder_file_system_errors_get_our_own_sentences(tmp_path, code, kind):
    secret = str(tmp_path / "private" / "deep")
    problem = folder_module._problem(OSError(code, "raw system text", secret), "a/b.jpg")
    assert type(problem) is kind
    assert "a/b.jpg" in problem.message
    assert secret not in problem.message
    assert "raw system text" not in problem.message
    assert str(tmp_path) not in problem.message


def test_folder_a_real_file_system_error_is_mapped(root, disk):
    put(disk, "file", b"x")
    with pytest.raises(StorageError) as caught:
        disk.make_folder("file/inside")
    if sys.platform == "win32":  # Windows says "not found" for a folder under a file
        assert isinstance(caught.value, (StorageError, NotFound))
    else:
        assert type(caught.value) is StorageError
    assert str(root) not in caught.value.message


def test_folder_a_read_only_folder_is_not_allowed(root, disk):
    put(disk, "locked/a.jpg")
    os.chmod(root / "locked", 0o500)
    try:
        if os.access(root / "locked", os.W_OK):
            pytest.skip("this account can write anywhere")
        with pytest.raises(NotAllowed) as caught:
            put(disk, "locked/b.jpg")
        assert str(root) not in caught.value.message
        assert sorted(os.listdir(root / "locked")) == ["a.jpg"]
    finally:
        os.chmod(root / "locked", 0o700)


def test_folder_a_second_storage_on_the_same_folder_sees_the_same_files(root, disk):
    put(disk, "a.jpg", b"shared")
    other = FolderStorage(root)
    assert get(other, "a.jpg") == b"shared"
    with pytest.raises(AlreadyThere):
        put(other, "a.jpg", b"x", only_if_absent=True)


def test_folder_relative_root_works(tmp_path, monkeypatch):
    (tmp_path / "rel").mkdir()
    monkeypatch.chdir(tmp_path)
    store = FolderStorage(Path("rel"))
    put(store, "a.jpg", b"x")
    assert (tmp_path / "rel" / "a.jpg").read_bytes() == b"x"


# MemoryStorage only


@pytest.fixture
def memory():
    return MemoryStorage()


def test_memory_default_abilities_and_clock(memory):
    abilities = memory.abilities
    assert abilities == Abilities(True, True, True, True, True, True, 1.0)
    put(memory, "a", b"1")
    put(memory, "b", b"1")
    put(memory, "c", b"1")
    times = [memory.stat(name).modified for name in "abc"]
    assert times == [START_TIME, START_TIME + 1.0, START_TIME + 2.0]


def test_memory_tags_differ_for_every_version(memory):
    put(memory, "a", b"AAAA")
    first = memory.stat("a").stamp
    put(memory, "a", b"AAAA")
    second = memory.stat("a").stamp
    assert first.size == second.size and first != second
    memory.copy("a", "b")
    assert memory.stat("b").stamp not in (first, second)


def test_memory_move_keeps_the_stamp_and_a_copy_gets_its_own(memory):
    put(memory, "a", b"x")
    stamp = memory.stat("a").stamp
    memory.move("a", "b")
    assert memory.stat("b").stamp == stamp
    assert memory.copy("b", "c") != stamp


def test_memory_given_clock_is_used():
    store = MemoryStorage(clock=lambda: 42.5)
    put(store, "a")
    assert store.stat("a").modified == 42.5


def test_memory_given_abilities_are_used():
    abilities = Abilities(refuses_existing_write=False, resumes_uploads=False)
    assert MemoryStorage(abilities=abilities).abilities is abilities


def test_memory_snapshot_and_folders(memory):
    put(memory, "a/b/c.jpg", b"cc")
    put(memory, "d.jpg", b"dd")
    memory.make_folder("e/f")
    assert memory.snapshot() == {"a/b/c.jpg": b"cc", "d.jpg": b"dd"}
    assert memory.folders() == {"a", "a/b", "e", "e/f"}
    memory.snapshot()["zzz"] = b"x"
    memory.folders().add("zzz")
    assert "zzz" not in memory.snapshot() and "zzz" not in memory.folders()


def test_memory_calls_record_what_was_touched(memory):
    put(memory, "a/x.jpg")
    memory.stat("a/x.jpg")
    list(memory.read("a/x.jpg"))
    list(memory.list("a", recursive=True))
    memory.copy("a/x.jpg", "b/y.jpg")
    memory.move("b/y.jpg", "c/z.jpg")
    memory.delete("c/z.jpg")
    memory.make_folder("q")
    memory.remove_folder("q")
    memory.abort_unfinished("a")
    assert memory.calls == [
        ("write", ("a/x.jpg",)),
        ("stat", ("a/x.jpg",)),
        ("read", ("a/x.jpg",)),
        ("list", ("a",)),
        ("copy", ("a/x.jpg", "b/y.jpg")),
        ("move", ("b/y.jpg", "c/z.jpg")),
        ("delete", ("c/z.jpg",)),
        ("make_folder", ("q",)),
        ("remove_folder", ("q",)),
        ("abort_unfinished", ("a",)),
    ]


def test_memory_calls_are_recorded_even_when_they_fail(memory):
    with pytest.raises(NotFound):
        list(memory.read("nothing"))
    with pytest.raises(BadPath):
        memory.stat("/abs")
    assert [name for name, _args in memory.calls] == ["read", "stat"]


def test_memory_on_call_sees_every_call_with_a_running_number(memory):
    seen = []
    memory.faults.on_call = lambda number, name, args: seen.append((number, name, args))
    put(memory, "a")
    memory.stat("a")
    list(memory.read("a"))
    list(memory.read("a"))
    memory.move("a", "b")
    assert seen == [
        (1, "write", ("a",)),
        (2, "stat", ("a",)),
        (3, "read", ("a",)),
        (4, "read", ("a",)),
        (5, "move", ("a", "b")),
    ]


def test_memory_on_call_that_raises_stops_the_call_before_it_does_anything(memory):
    def fail_third(number, name, args):
        if number == 3:
            raise Offline("down")

    memory.faults.on_call = fail_third
    put(memory, "a")
    put(memory, "b")
    with pytest.raises(Offline):
        put(memory, "c")
    assert set(memory.snapshot()) == {"a", "b"}
    put(memory, "c")  # call 4 is fine
    assert set(memory.snapshot()) == {"a", "b", "c"}


def test_memory_after_call_runs_after_the_work(memory):
    seen = []

    def after(number, name, args):
        seen.append((number, name, args, sorted(memory.snapshot())))

    memory.faults.after_call = after
    put(memory, "a")
    list(memory.read("a"))
    assert seen == [(1, "write", ("a",), ["a"]), (2, "read", ("a",), ["a"])]


def test_memory_after_call_that_raises_comes_after_the_work_is_done(memory):
    def kill(number, name, args):
        raise Killed()

    memory.faults.after_call = kill
    with pytest.raises(Killed):
        put(memory, "a", b"done")
    memory.faults.after_call = None
    assert get(memory, "a") == b"done"


def test_memory_hooks_do_not_run_for_the_chunks_of_a_read(memory):
    data = b"x" * (3 * CHUNK)
    put(memory, "a", data)
    numbers = []
    memory.faults.on_call = lambda number, name, args: numbers.append(number)
    pieces = list(memory.read("a"))
    assert len(pieces) == 3
    assert numbers == [2]  # the write was call 1


def test_memory_drop_write_after_every_byte_count_leaves_nothing_under_the_real_name(memory):
    data = b"ABCDEFGHIJ"
    for count in range(len(data) + 1):
        memory.faults.drop_write_after = count
        with pytest.raises(Offline):
            put(memory, "new/a.jpg", data)
        assert memory.faults.drop_write_after is None
        assert memory.stat("new/a.jpg") is None
        assert memory.snapshot() == {}
        assert not [e for e in memory.list("", recursive=True) if not e.is_dir]
        with pytest.raises(NotFound):
            list(memory.read("new/a.jpg"))
    put(memory, "new/a.jpg", data)  # one-shot: the next write is fine
    assert get(memory, "new/a.jpg") == data


def test_memory_drop_write_after_takes_exactly_that_many_bytes(memory):
    for count in (0, 1, 4, 10):
        source = io.BytesIO(b"ABCDEFGHIJ")
        memory.faults.drop_write_after = count
        with pytest.raises(Offline):
            memory.write("a", source, 10)
        assert source.tell() == count


def test_memory_drop_write_after_leaves_the_old_file_whole(memory):
    put(memory, "a", b"old content")
    memory.faults.drop_write_after = 3
    with pytest.raises(Offline):
        put(memory, "a", b"new content")
    assert get(memory, "a") == b"old content"
    memory.faults.drop_write_after = 3
    with pytest.raises(Offline):
        put(memory, "a", b"new content", only_if_stamp=memory.stat("a").stamp)
    assert get(memory, "a") == b"old content"


def test_memory_drop_write_after_larger_than_the_file_does_not_fire(memory):
    memory.faults.drop_write_after = 99
    put(memory, "a", b"abc")
    assert get(memory, "a") == b"abc"


def test_memory_drop_read_after_every_count(memory):
    data = b"ABCDEFGHIJ"
    put(memory, "a", data)
    for count in range(len(data) + 1):
        memory.faults.drop_read_after = count
        got = []
        with pytest.raises(Offline):
            for piece in memory.read("a"):
                got.append(piece)
        assert b"".join(got) == data[:count]
        assert memory.faults.drop_read_after is None
    assert get(memory, "a") == data  # one-shot


def test_memory_drop_read_after_with_a_range(memory):
    put(memory, "a", b"0123456789")
    memory.faults.drop_read_after = 2
    got = []
    with pytest.raises(Offline):
        for piece in memory.read("a", start=3, end=8):
            got.append(piece)
    assert b"".join(got) == b"34"


def test_memory_drop_read_after_in_the_middle_of_a_big_file(memory):
    put(memory, "a", b"x" * (3 * CHUNK))
    memory.faults.drop_read_after = CHUNK + 5
    got = []
    with pytest.raises(Offline):
        for piece in memory.read("a"):
            got.append(piece)
    assert sum(len(p) for p in got) == CHUNK + 5


def test_memory_refuse_writes(memory):
    put(memory, "a", b"keep")
    error = NotAllowed("read only today")
    memory.faults.refuse_writes = error
    for attempt in (
        lambda: put(memory, "b"),
        lambda: put(memory, "a", b"new"),
        lambda: memory.copy("a", "c"),
        lambda: memory.move("a", "d"),
        lambda: memory.make_folder("e"),
    ):
        with pytest.raises(NotAllowed) as caught:
            attempt()
        assert caught.value is error
    assert memory.snapshot() == {"a": b"keep"}
    assert memory.folders() == set()
    # what is not a write still works
    assert get(memory, "a") == b"keep"
    assert memory.stat("a").size == 4
    assert [e.path for e in memory.list()] == ["a"]
    assert memory.delete("a") is True
    memory.faults.refuse_writes = None
    put(memory, "b")
    assert "b" in memory.snapshot()


def test_memory_stale_listing(memory):
    put(memory, "a")
    memory.faults.stale_listing = True
    assert set(tree(memory)) == {"a"}  # the first list after the switch is what it holds from now on
    put(memory, "b")
    memory.delete("a")
    memory.make_folder("f")
    assert set(tree(memory)) == {"a"}
    assert set(tree(memory, "", recursive=True)) == {"a"}
    # stat and read stay truthful
    assert memory.stat("b").size == 4
    assert memory.stat("a") is None
    assert get(memory, "b") == b"data"
    with pytest.raises(NotFound):
        list(memory.read("a"))
    memory.faults.stale_listing = False
    assert set(tree(memory)) == {"b", "f"}
    memory.faults.stale_listing = True
    assert set(tree(memory)) == {"b", "f"}  # a new snapshot, taken at the first list after the new switch
    put(memory, "c")
    assert set(tree(memory)) == {"b", "f"}


def test_memory_date_step_rounds_down_in_stat_and_list():
    store = MemoryStorage(clock=lambda: 1_700_000_003.7)
    put(store, "a")
    assert store.stat("a").modified == 1_700_000_003.7
    store.faults.date_step = 2.0
    assert store.stat("a").modified == 1_700_000_002.0
    assert next(iter(store.list())).modified == 1_700_000_002.0
    store.faults.date_step = 10.0
    assert store.stat("a").modified == 1_700_000_000.0
    store.faults.date_step = 0.0
    assert store.stat("a").modified == 1_700_000_003.7
    assert next(iter(store.list())).modified == 1_700_000_003.7


def test_memory_resume_continues_and_the_content_is_exact(memory):
    data = bytes(range(100))
    memory.faults.drop_write_after = 37
    with pytest.raises(Offline):
        memory.write("big/a.bin", io.BytesIO(data), 100, resume_key="job")
    assert memory.resume_offset("job", "big/a.bin", 100) == 37
    assert memory.stat("big/a.bin") is None
    assert memory.snapshot() == {}
    assert [e for e in memory.list("", recursive=True) if not e.is_dir] == []

    class Counting(io.BytesIO):
        taken = 0

        def read(self, count=-1):
            piece = super().read(count)
            self.taken += len(piece)
            return piece

    source = Counting(data)
    source.seek(memory.resume_offset("job", "big/a.bin", 100))
    seen = []
    stamp = memory.write("big/a.bin", source, 100, resume_key="job", progress=seen.append)
    assert source.taken == 63
    assert get(memory, "big/a.bin") == data
    assert stamp == memory.stat("big/a.bin").stamp
    assert seen[-1] == 100
    assert memory.resume_offset("job", "big/a.bin", 100) == 0  # used up


def test_memory_resume_keeps_up_across_several_drops(memory):
    data = bytes(range(200))[:90]
    for _ in range(3):
        offset = memory.resume_offset("job", "a.bin", 90)
        source = io.BytesIO(data)
        source.seek(offset)
        memory.faults.drop_write_after = 20
        with pytest.raises(Offline):
            memory.write("a.bin", source, 90, resume_key="job")
    assert memory.resume_offset("job", "a.bin", 90) == 60
    source = io.BytesIO(data)
    source.seek(60)
    memory.write("a.bin", source, 90, resume_key="job")
    assert get(memory, "a.bin") == data


def test_memory_resume_only_for_the_same_key_path_and_size(memory):
    memory.faults.drop_write_after = 5
    with pytest.raises(Offline):
        memory.write("a.bin", io.BytesIO(b"0123456789"), 10, resume_key="job")
    assert memory.resume_offset("job", "a.bin", 10) == 5
    assert memory.resume_offset("other", "a.bin", 10) == 0
    assert memory.resume_offset("job", "b.bin", 10) == 0
    assert memory.resume_offset("job", "a.bin", 11) == 0


def test_memory_a_short_source_with_a_key_keeps_what_came(memory):
    with pytest.raises(StorageError):
        memory.write("a.bin", io.BytesIO(b"01234"), 10, resume_key="job")
    assert memory.stat("a.bin") is None
    assert memory.resume_offset("job", "a.bin", 10) == 5


def test_memory_without_resume_support_keeps_nothing():
    store = MemoryStorage(abilities=Abilities(resumes_uploads=False))
    store.faults.drop_write_after = 5
    with pytest.raises(Offline):
        store.write("a.bin", io.BytesIO(b"0123456789"), 10, resume_key="job")
    assert store.resume_offset("job", "a.bin", 10) == 0
    assert store.abort_unfinished() == 0


def test_memory_without_a_key_keeps_nothing(memory):
    memory.faults.drop_write_after = 5
    with pytest.raises(Offline):
        memory.write("a.bin", io.BytesIO(b"0123456789"), 10)
    assert memory.resume_offset("", "a.bin", 10) == 0
    assert memory.abort_unfinished() == 0


def test_memory_abort_unfinished_drops_kept_uploads_below_the_folder(memory):
    for name in ("one/a.bin", "one/deep/b.bin", "two/c.bin", "top.bin"):
        memory.faults.drop_write_after = 2
        with pytest.raises(Offline):
            memory.write(name, io.BytesIO(b"0123456789"), 10, resume_key="k")
    assert memory.abort_unfinished("one") == 2
    assert memory.resume_offset("k", "one/a.bin", 10) == 0
    assert memory.resume_offset("k", "two/c.bin", 10) == 2
    assert memory.abort_unfinished("nothing") == 0
    assert memory.abort_unfinished("") == 2
    assert memory.abort_unfinished("") == 0
    assert memory.snapshot() == {}


def test_memory_a_completed_write_leaves_nothing_kept(memory):
    memory.faults.drop_write_after = 4
    with pytest.raises(Offline):
        memory.write("a.bin", io.BytesIO(b"0123456789"), 10, resume_key="k")
    source = io.BytesIO(b"0123456789")
    source.seek(4)
    memory.write("a.bin", source, 10, resume_key="k")
    assert memory.abort_unfinished() == 0


SCRIPT = [
    ("write", "a/one.jpg", b"AAAA"),
    ("write_new", "a/one.jpg", b"BBBB"),  # refused: the name is taken
    ("write_new", "b/two.jpg", b"CCCCC"),
    ("copy", ("b/two.jpg", "c/three.jpg"), None),
    ("move", ("a/one.jpg", "c/four.jpg"), None),
    ("write", "c/three.jpg", b"DDDDDD"),
    ("delete", "b/two.jpg", None),
    ("make_folder", "e/f", None),
    ("remove_folder", "b", None),
]
ALL_CONTENT = {b"AAAA", b"BBBB", b"CCCCC", b"DDDDDD"}


def run_script(store):
    for action, arg, data in SCRIPT:
        try:
            if action == "write":
                put(store, arg, data)
            elif action == "write_new":
                put(store, arg, data, only_if_absent=True)
            elif action == "copy":
                store.copy(*arg)
            elif action == "move":
                store.move(*arg)
            elif action == "delete":
                store.delete(arg)
            elif action == "make_folder":
                store.make_folder(arg)
            elif action == "remove_folder":
                store.remove_folder(arg)
        except AlreadyThere:
            pass


def test_memory_the_script_without_faults_ends_as_expected(memory):
    run_script(memory)
    assert memory.snapshot() == {"c/three.jpg": b"DDDDDD", "c/four.jpg": b"AAAA"}
    assert len(memory.calls) == len(SCRIPT)


def test_memory_killed_at_every_call_number_leaves_no_partial_file():
    total = len(SCRIPT)
    for kill_at in range(1, total + 1):
        store = MemoryStorage()

        def kill(number, name, args, kill_at=kill_at):
            if number == kill_at:
                raise Killed()

        store.faults.on_call = kill
        with pytest.raises(Killed):
            run_script(store)
        assert len(store.calls) == kill_at
        for path, content in store.snapshot().items():
            assert content in ALL_CONTENT, (kill_at, path)
        assert sorted(store.snapshot()) == sorted(
            e.path for e in store.list("", recursive=True) if not e.is_dir
        )
        # and the storage is still usable
        store.faults.on_call = None
        put(store, "after.jpg", b"ok")
        assert get(store, "after.jpg") == b"ok"


def test_memory_killed_after_every_call_number_keeps_finished_work():
    total = len(SCRIPT)
    for kill_at in range(1, total + 1):
        store = MemoryStorage()

        def kill(number, name, args, kill_at=kill_at):
            if number == kill_at:
                raise Killed()

        store.faults.after_call = kill
        if kill_at == 2:  # that call is refused, so it never gets as far as after_call
            run_script(store)
            continue
        with pytest.raises(Killed):
            run_script(store)
        for content in store.snapshot().values():
            assert content in ALL_CONTENT


def test_memory_a_write_killed_part_way_leaves_no_file_under_the_real_name(memory):
    data = b"0123456789"
    put(memory, "a", b"old")
    for count in range(len(data) + 1):
        for name in ("a", "fresh/b"):
            with pytest.raises(Killed):
                memory.write(name, Breaking(data, count, Killed()), len(data) + 1)
            assert memory.snapshot() == {"a": b"old"}
    # also with a key: kept bytes are not a file
    with pytest.raises(Killed):
        memory.write("k", Breaking(data, 6, Killed()), 10, resume_key="job")
    assert "k" not in memory.snapshot()
    assert memory.resume_offset("job", "k", 10) == 6


def test_memory_a_source_that_raises_something_else_is_passed_on(memory):
    with pytest.raises(RuntimeError):
        memory.write("a", Breaking(b"0123456789", 3, RuntimeError("boom")), 10)
    assert memory.snapshot() == {}


def slip_in(store, content=b"RIVAL"):
    """A ``gap`` that lets a second device write the path in between the look and the act."""
    seen = []

    def gap(name, path):
        seen.append((name, path))
        if not getattr(gap, "busy", False):
            gap.busy = True
            try:
                store.write(path, io.BytesIO(content), len(content))
            finally:
                gap.busy = False

    store.gap = gap
    return seen


def test_memory_look_then_act_write_lets_a_second_device_slip_in():
    store = MemoryStorage(abilities=Abilities(refuses_existing_write=False))
    seen = slip_in(store)
    put(store, "a", b"mine", only_if_absent=True)  # the look found nothing, the rival came, the act overwrote
    assert seen == [("write", "a")]
    assert get(store, "a") == b"mine"


def test_memory_look_then_act_does_not_call_the_gap_when_the_name_is_taken():
    store = MemoryStorage(abilities=Abilities(refuses_existing_write=False))
    put(store, "a", b"first")
    seen = slip_in(store)
    with pytest.raises(AlreadyThere):
        put(store, "a", b"mine", only_if_absent=True)
    assert seen == []


def test_memory_one_step_write_cannot_be_slipped_into():
    store = MemoryStorage()
    seen = slip_in(store)
    put(store, "a", b"mine", only_if_absent=True)
    assert seen == []
    assert get(store, "a") == b"mine"
    with pytest.raises(AlreadyThere):
        put(store, "a", b"again", only_if_absent=True)
    assert get(store, "a") == b"mine"


def test_memory_look_then_act_replace_by_stamp_lets_a_second_device_slip_in():
    store = MemoryStorage(abilities=Abilities(refuses_changed_write=False))
    put(store, "a", b"v1")
    stamp = store.stat("a").stamp
    seen = slip_in(store)
    put(store, "a", b"v3-mine", only_if_stamp=stamp)
    assert seen == [("write", "a")]
    assert get(store, "a") == b"v3-mine"  # the rival's version is gone: this is what the flag warns about


def test_memory_one_step_replace_by_stamp_is_exact():
    store = MemoryStorage()
    put(store, "a", b"v1")
    stamp = store.stat("a").stamp
    seen = slip_in(store)
    put(store, "a", b"v2", only_if_stamp=stamp)
    assert seen == []
    with pytest.raises(ChangedMeanwhile):
        put(store, "a", b"v3", only_if_stamp=stamp)
    assert get(store, "a") == b"v2"


def test_memory_look_then_act_move_lets_a_second_device_slip_in():
    store = MemoryStorage(abilities=Abilities(refuses_existing_move=False, one_step_move=True))
    put(store, "a", b"mine")
    seen = slip_in(store)
    store.move("a", "b")
    assert seen == [("move", "b")]
    assert get(store, "b") == b"mine"
    assert store.stat("a") is None


def test_memory_one_step_move_cannot_be_slipped_into():
    store = MemoryStorage()
    put(store, "a", b"mine")
    put(store, "b", b"theirs")
    seen = slip_in(store)
    with pytest.raises(AlreadyThere):
        store.move("a", "b")
    assert seen == []
    assert get(store, "b") == b"theirs" and get(store, "a") == b"mine"


def test_memory_look_then_act_copy_lets_a_second_device_slip_in():
    store = MemoryStorage(abilities=Abilities(refuses_existing_write=False))
    put(store, "a", b"mine")
    seen = slip_in(store)
    store.copy("a", "b")
    assert seen == [("copy", "b")]
    assert get(store, "b") == b"mine"


def test_memory_look_then_act_without_a_condition_has_no_gap():
    store = MemoryStorage(abilities=Abilities())
    seen = slip_in(store)
    put(store, "a", b"x")
    put(store, "a", b"y")
    store.move("a", "b", overwrite=True)
    assert seen == []


def test_memory_a_move_whose_source_vanished_in_the_gap_is_not_found():
    store = MemoryStorage(abilities=Abilities(refuses_existing_move=False))
    put(store, "a", b"mine")
    store.gap = lambda name, path: store.delete("a")
    with pytest.raises(NotFound):
        store.move("a", "b")
    assert store.snapshot() == {}


def test_memory_threads_on_one_storage_keep_the_one_lock_discipline(memory):
    barrier = threading.Barrier(8)
    errors = []

    def work(n):
        try:
            barrier.wait()
            for round_ in range(20):
                put(memory, f"t{n}/f{round_}", bytes([n]) * 50)
                memory.stat(f"t{n}/f{round_}")
                list(memory.list(f"t{n}"))
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(memory.snapshot()) == 160
    assert len(memory.calls) == 8 * 20 * 3
