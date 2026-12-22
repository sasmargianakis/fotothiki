"""What the outside review of the storage sync engine found (its numbers are in the test names), each as the
case that went wrong. Pretend devices, a made-up storage, everything in the test's temporary folder."""

from __future__ import annotations

import errno
import io
import hashlib
import json
import os
import sys
import time

import pytest
from storagesync_devices import Device, held_on_storage, library, settle

from fotothiki.core.storage.base import Offline, Stamp
from fotothiki.core.storage.folder import FolderStorage
from fotothiki.core.storage.memory import MemoryStorage, _File
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout, scan
from fotothiki.core.storagesync import records as rec
from fotothiki.core.storagesync.engine import Stopped
from fotothiki.core.storagesync.state import State

OLD = 1_700_000_000


def _case_matters(folder) -> bool:
    (folder / "CaseProbe").write_bytes(b"")
    found = not (folder / "caseprobe").exists()
    (folder / "CaseProbe").unlink()
    return found


# ---------------------------------------------------------------------------------------------
# 1: freeing needs the storage's content, not only its stamp
# ---------------------------------------------------------------------------------------------
def _kept_elsewhere(tmp_path, storage):
    """``b`` has ``trip/p.jpg`` synced and stops keeping ``trip``."""
    a = Device(tmp_path, "a", storage).join()
    a.write("trip/p.jpg", b"the good bytes", when=OLD)
    a.write("top.jpg", b"top", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    b.keep_away("trip")
    return b


def test_1_free_keeps_the_file_when_the_storage_has_other_bytes_under_the_same_stamp_folder(tmp_path):
    (tmp_path / "the-storage").mkdir()
    b = _kept_elsewhere(tmp_path, FolderStorage(tmp_path / "the-storage"))
    there = tmp_path / "the-storage/trip/p.jpg"
    before = os.stat(there)
    there.write_bytes(b"the evil bytes")  # the same size
    os.utime(there, ns=(before.st_atime_ns, before.st_mtime_ns))  # and the same date: the same stamp
    freed = b.free("trip")
    assert freed.files == 0 and [path for path, _why in freed.kept] == ["trip/p.jpg"]
    assert (b.root / "trip/p.jpg").read_bytes() == b"the good bytes"


def test_1_free_keeps_the_file_when_the_storage_has_other_bytes_under_the_same_stamp_memory(tmp_path):
    storage = MemoryStorage()
    b = _kept_elsewhere(tmp_path, storage)
    item = storage._files["trip/p.jpg"]
    storage._files["trip/p.jpg"] = _File(b"the evil bytes", item.modified, item.tag)
    freed = b.free("trip")
    assert freed.files == 0 and (b.root / "trip/p.jpg").read_bytes() == b"the good bytes"
    # and with the right bytes there it is freed
    storage._files["trip/p.jpg"] = item
    assert b.free("trip").files == 1 and not (b.root / "trip/p.jpg").exists()


class _Md5Tags(MemoryStorage):
    """A storage whose tag is the MD5 of the content, as S3 gives it for a file sent in one piece."""

    def _stamp(self, item) -> Stamp:
        return Stamp(len(item.data), hashlib.md5(item.data).hexdigest())  # noqa: S324


def test_1_a_tag_that_is_the_content_s_md5_frees_without_reading_the_file_back(tmp_path):
    storage = _Md5Tags()
    b = _kept_elsewhere(tmp_path, storage)
    storage.calls.clear()
    assert b.free("trip").files == 1
    assert ("read", ("trip/p.jpg",)) not in [(name, args[:1]) for name, args in storage.calls]


def test_1_an_md5_tag_of_other_bytes_keeps_the_file(tmp_path):
    storage = _Md5Tags()
    b = _kept_elsewhere(tmp_path, storage)
    item = storage._files["trip/p.jpg"]
    storage._files["trip/p.jpg"] = _File(b"the evil bytes", item.modified, item.tag)
    assert b.free("trip").files == 0 and (b.root / "trip/p.jpg").exists()


# ---------------------------------------------------------------------------------------------
# 13: a folder that cannot be looked at is unknown with everything in it
# ---------------------------------------------------------------------------------------------
def test_13_an_album_that_cannot_be_looked_at_is_unknown_with_all_that_is_in_it(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("top.jpg", b"top", when=OLD)
    a.sync()
    album = str(a.root / "album")
    real = os.lstat

    def failing(path, *args, **kwargs):
        if str(path) == album or str(path).startswith(album + os.sep):
            raise OSError(errno.EIO, "Input/output error")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing)
    done = a.sync()
    monkeypatch.undo()
    assert done.removed_there == 0 and done.problems == 1 and a.questions() == []
    assert library(storage) == {"album/p.jpg": b"photo", "top.jpg": b"top"} and held_on_storage(storage) == []
    assert a.state.is_unknown("album/p.jpg")


def test_13_the_walk_marks_what_it_cannot_look_at_as_a_folder(tmp_path, monkeypatch):
    (tmp_path / "album").mkdir()
    (tmp_path / "album/p.jpg").write_bytes(b"x")
    real = os.lstat

    def failing(path, *args, **kwargs):
        if str(path) == str(tmp_path / "album"):
            raise OSError(errno.EIO, "Input/output error")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing)
    found = list(scan.walk(tmp_path))
    monkeypatch.undo()
    assert found == [scan.Problem("album", scan.UNREADABLE, True)]


# ---------------------------------------------------------------------------------------------
# 14: a library that lost every photo is asked about, also when a folder is left
# ---------------------------------------------------------------------------------------------
def test_14_losing_every_photo_asks_even_when_an_empty_album_is_left(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/1.jpg", b"one", when=OLD)
    a.write("album/2.jpg", b"two", when=OLD)
    a.sidecar("album/1.jpg", tags=["sea"])
    a.sync()
    everything = dict(library(storage))
    a.delete("album/1.jpg")
    a.delete("album/2.jpg")  # the album folder, and a settings file, are still there
    done = a.sync()
    assert done.removed_there == 0 and a.questions() == [(eng.BIG_DELETE, eng.THERE)]
    assert library(storage) == everything and held_on_storage(storage) == []
    # the owner can still say that it was meant
    a.answer(eng.BIG_DELETE, eng.THERE, eng.YES)
    assert a.sync().removed_there == 2 and len(held_on_storage(storage)) == 2


def test_14_a_few_deletions_that_leave_photos_do_not_ask(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    for n in range(3):
        a.write(f"album/{n}.jpg", b"photo %d" % n, when=OLD)
    a.sync()
    a.delete("album/1.jpg")
    a.delete("album/2.jpg")
    assert a.sync().removed_there == 2 and a.questions() == []


# ---------------------------------------------------------------------------------------------
# 15: settings files that went back in time are asked about too
# ---------------------------------------------------------------------------------------------
def test_15_many_older_settings_files_ask_before_they_replace_newer_edits(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage, limit=3).join()
    names = [f"album/{n}.jpg" for n in range(4)]
    sides = []
    for name in names:
        a.write(name, name.encode(), when=OLD)
        sides.append(a.sidecar(name, tags=["new work"]))
    a.sync()
    current = dict(library(storage))
    for side in sides:  # an old backup of the settings is put back; the photos are untouched
        a.write(side, json.dumps({"version": 1, "tags": ["old"]}).encode(), when=OLD - 1000)
    done = a.sync()
    assert done.uploaded == 0 and a.questions() == [(eng.WENT_BACK, "")]
    assert library(storage) == current
    question = a.state.question(eng.WENT_BACK, "")
    assert question.data["count"] == 4 and question.data["some"] == names  # counted and shown as photos
    a.answer(eng.WENT_BACK, "", eng.NO)  # "Get the newer ones back"
    a.sync()
    assert a.files() == current and a.questions() == []


# ---------------------------------------------------------------------------------------------
# 18: a file missing from a folder this device does not keep is not the old place of a move
# ---------------------------------------------------------------------------------------------
def test_18_a_copy_added_here_is_not_a_move_out_of_a_folder_that_is_not_kept(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("old/a.jpg", b"the very same bytes", when=OLD)
    a.write("top.jpg", b"top", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    b.keep_away("old")
    b.delete("old/a.jpg")  # not kept here any more
    b.write("new/copy.jpg", b"the very same bytes", when=OLD)
    done = b.sync()
    assert done.moved == 0 and done.uploaded == 1
    assert library(storage) == {
        "old/a.jpg": b"the very same bytes", "new/copy.jpg": b"the very same bytes", "top.jpg": b"top",
    }  # fmt: skip
    assert held_on_storage(storage) == []


# ---------------------------------------------------------------------------------------------
# 34: an empty file, and a waiting change that is no record
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["memory", "folder"])
def test_34_an_empty_file_syncs_like_any_other(tmp_path, kind):
    if kind == "memory":
        storage = MemoryStorage()
    else:
        (tmp_path / "the-storage").mkdir()
        storage = FolderStorage(tmp_path / "the-storage")
    a = Device(tmp_path, "a", storage).join()
    a.write("album/empty.jpg", b"", when=OLD)
    a.write("album/p.jpg", b"photo", when=OLD)
    assert a.sync().uploaded == 2
    assert a.sync().changes == 0
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.files() == {"album/empty.jpg": b"", "album/p.jpg": b"photo"}


def test_34_a_waiting_change_that_is_no_record_is_refused_before_it_is_kept(tmp_path):
    state = State(tmp_path / "state.sqlite")
    state.put("device", layout.new_device_id())
    with pytest.raises(rec.BadRecords):
        state.queue({"path": "album/empty.jpg", "kind": "file", "hash": "", "size": 0, "at": 1.0, "prev": []}, None)
    assert state.waiting() == 0


def test_34_a_queue_poisoned_by_an_older_version_heals(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.sync()
    # What the older code left: the empty file is on the storage, and its record, which has no fingerprint,
    # waits to be written and never can be.
    a.write("album/empty.jpg", b"", when=OLD)
    storage.write("album/empty.jpg", __import__("io").BytesIO(b""), 0)
    bad = {"path": "album/empty.jpg", "kind": "file", "hash": "", "size": 0, "at": 1.0, "prev": []}
    note = {"path": "album/empty.jpg", "agree": True, "base": None}
    a.state._db.execute(
        "INSERT INTO outbox (record, base, content) VALUES (?, ?, NULL)", (json.dumps(bad), json.dumps(note))
    )
    a.reopen()
    done = a.sync()  # no BadRecords: the bad entry is dropped and the file is written down from what is there
    assert done.left == [] and a.state.waiting() == 0
    one = rec.agreed(a.state.current("album/empty.jpg"))
    assert one is not None and one.hash == hashlib.sha256(b"").hexdigest()
    assert a.sync().changes == 0
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.files() == a.files()


# ---------------------------------------------------------------------------------------------
# 37: a sync stopped by an error closes what its other transfers had open
# ---------------------------------------------------------------------------------------------
def test_37_a_failed_parallel_transfer_leaves_no_file_open(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage, transfers=4).join()
    for n in range(4):
        a.write(f"album/{n}.jpg", b"photo %d " % n * 1000, when=OLD)
    opened = []
    real = scan.Reader

    class Watched(real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr(scan, "Reader", Watched)

    def offline(_number, method, args):
        if method == "write" and args and args[0] == "album/2.jpg":
            raise Offline("The storage cannot be reached.")

    storage.faults.on_call = offline
    with pytest.raises(Offline):
        a.sync()
    assert len(opened) == 4 and [reader._fd for reader in opened] == [-1] * 4
    storage.faults.on_call = None
    a.sync()
    assert library(storage) == a.files() and a.leftovers() == []


# ---------------------------------------------------------------------------------------------
# 38: a "join again" that fails can be tried again
# ---------------------------------------------------------------------------------------------
def test_38_a_rejoin_that_fails_keeps_what_is_needed_to_try_again(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.sync()
    device = a.state.device

    def offline(_number, method, args):
        if method == "read" and args and args[0] == layout.FORMAT_FILE:
            raise Offline("The storage cannot be reached.")

    storage.faults.on_call = offline
    with pytest.raises(Offline):
        a.engine.rejoin()
    storage.faults.on_call = None
    assert a.state.device == device and a.state.library  # nothing was forgotten
    a.reopen()
    for attempt in (a.engine.look, a.sync, lambda: a.free("album")):
        with pytest.raises(Stopped) as stopped:
            attempt()
        assert stopped.value.code == eng.OUTDATED  # "join again", never "not set up"
    a.engine.rejoin()
    assert a.state.device and a.state.device != device and a.state.get("joining") == "1"
    done = a.sync()
    assert done.uploaded == 0 and done.left == [] and library(storage) == a.files()


# ---------------------------------------------------------------------------------------------
# 39: a joining device sends nothing up while some device's changes cannot be read
# ---------------------------------------------------------------------------------------------
def test_39_a_joining_device_does_not_bring_back_a_photo_whose_deletion_it_could_not_read(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/q.jpg", b"stays", when=OLD)
    a.sync()
    a.delete("album/p.jpg")
    a.sync()
    assert "album/p.jpg" not in library(storage)
    first = layout.log_file(a.state.device, 1)
    good = storage._files[first]
    storage._files[first] = _File(b"not a record file", good.modified, good.tag)

    c = Device(tmp_path, "c", storage).join()
    c.write("album/p.jpg", b"photo", when=OLD)  # an old copy of the library
    c.write("album/q.jpg", b"stays", when=OLD)
    done = c.sync()
    assert done.uploaded == 0 and "album/p.jpg" not in library(storage)
    assert "album/p.jpg" in [path for path, _why in done.left] and c.state.get("joining") == "1"
    assert (c.root / "album/p.jpg").exists()  # and nothing was taken from the device either

    storage._files[first] = good  # readable again: now the device learns of the deletion, and asks
    c.sync()
    assert c.questions() == [(eng.DELETED_ELSEWHERE, "")] and "album/p.jpg" not in library(storage)


def test_39_a_device_that_joined_long_ago_still_sends_new_photos_when_a_log_cannot_be_read(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.state.get("joining") is None
    a.write("album/q.jpg", b"more", when=OLD)
    a.sync()
    second = layout.log_file(a.state.device, 2)
    good = storage._files[second]
    storage._files[second] = _File(b"not a record file", good.modified, good.tag)
    b.write("album/new.jpg", b"new on b", when=OLD)
    assert b.sync().uploaded == 1


# ---------------------------------------------------------------------------------------------
# 40: other bytes under the old size and date
# ---------------------------------------------------------------------------------------------
def test_40_other_bytes_under_the_same_size_and_date_are_seen(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"the first bytes", when=OLD)
    a.sync()
    assert a.sync().changes == 0
    before = os.stat(a.root / "album/p.jpg")
    a.write("album/p.jpg", b"some other byte", when=OLD)  # the same size, and its old date put back
    after = os.stat(a.root / "album/p.jpg")
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    if after.st_ctime_ns == before.st_ctime_ns:
        pytest.skip("this file system does not keep a change time")
    assert a.sync().uploaded == 1 and library(storage)["album/p.jpg"] == b"some other byte"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no change time (scan.change_time is 0 there)")
def test_40_a_change_time_that_moved_alone_is_read_once_and_sends_nothing(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"the first bytes", when=OLD)
    a.sync()
    photo, mode = a.root / "album/p.jpg", 0o600
    os.chmod(photo, mode)  # moves the change time, not the content
    while os.stat(photo).st_ctime_ns == a.state.base("album/p.jpg").disk_ctime_ns:
        # a file system whose change times move only with a coarse clock tick (tmpfs on Linux): try again
        time.sleep(0.002)
        mode ^= 0o040
        os.chmod(photo, mode)
    read = []
    real = scan.fingerprint
    monkeypatch.setattr(scan, "fingerprint", lambda path: read.append(path) or real(path))
    assert a.sync().changes == 0 and len(read) == 1
    assert a.sync().changes == 0 and len(read) == 1  # remembered: not read again


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no change time (scan.change_time is 0 there)")
def test_40_a_database_from_before_change_times_is_taken_over_without_reading_every_file(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"the first bytes", when=OLD)
    a.sync()
    # as an older version of the app left it: no change times, schema 1
    db = a.state._db
    for table, column in (("base", "disk_ctime_ns"), ("disk", "ctime_ns"), ("seen", "ctime_ns")):
        db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.execute("UPDATE meta SET value = '1' WHERE key = 'schema'")
    a.reopen()
    read = []
    real = scan.fingerprint
    monkeypatch.setattr(scan, "fingerprint", lambda path: read.append(path) or real(path))
    assert a.sync().changes == 0 and read == []
    assert a.state.base("album/p.jpg").disk_ctime_ns == os.stat(a.root / "album/p.jpg").st_ctime_ns


# ---------------------------------------------------------------------------------------------
# 41: a rename that changes only the case of a name
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["memory", "folder", "sftp"])
def test_41_a_rename_that_only_changes_case_goes_up_and_comes_down(tmp_path, kind, request):
    """"folder" and "sftp" keep their files on this computer's disk: on a Mac that disk ignores case."""
    (tmp_path / "store").mkdir()
    if kind == "sftp":
        storage = request.getfixturevalue("rig").storage()  # the in-process SFTP server (test_storage_sftp.py)
    else:
        storage = MemoryStorage() if kind == "memory" else FolderStorage(tmp_path / "store")
    a = Device(tmp_path, "a", storage).join()
    a.write("album/Photo.jpg", b"photo", when=OLD)
    a.write("album/other.jpg", b"other", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    os.rename(a.root / "album/Photo.jpg", a.root / "album/photo.jpg")
    assert sorted(os.listdir(a.root / "album")) == ["other.jpg", "photo.jpg"]
    done = a.sync()
    assert done.left == [] and done.moved == 1
    assert library(storage) == {"album/photo.jpg": b"photo", "album/other.jpg": b"other"}
    got = b.sync()
    assert got.left == [] and got.moved == 1
    assert sorted(os.listdir(b.root / "album")) == ["other.jpg", "photo.jpg"]
    assert b.held() == [] and a.sync().changes == 0 and b.sync().changes == 0


@pytest.mark.parametrize("kind", ["memory", "folder"])
def test_parent_case_rename_reaches_storage_and_another_device(tmp_path, kind):
    (tmp_path / "store").mkdir()
    storage = MemoryStorage() if kind == "memory" else FolderStorage(tmp_path / "store")
    a = Device(tmp_path, "a", storage).join()
    a.write("Trips/A.jpg", b"photo", when=OLD)
    a.write("Trips/Day/B.jpg", b"other", when=OLD)
    (a.root / "Trips/Empty").mkdir()
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    os.rename(a.root / "Trips", a.root / "trips")
    up = a.sync()
    assert up.left == [] and up.moved == 2
    expected = {"trips/A.jpg": b"photo", "trips/Day/B.jpg": b"other"}
    assert library(storage) == expected
    down = b.sync()
    assert down.left == [] and down.moved == 2
    assert b.files() == expected and b.folders() == a.folders()
    assert not b.held() and not held_on_storage(storage)
    for device in (a, b):
        again = device.sync()
        assert not again.left and not again.changes


def test_41_the_other_spelling_of_a_name_is_not_the_name_itself(tmp_path):
    if _case_matters(tmp_path):
        pytest.skip("this file system tells Photo.jpg from photo.jpg")
    a = Device(tmp_path, "a", MemoryStorage()).join()
    a.write("album/photo.jpg", b"photo", when=OLD)
    assert a.engine._is_here("album/photo.jpg") and not a.engine._is_here("album/Photo.jpg")
    assert os.path.lexists(a.root / "album/Photo.jpg")  # which is why asking the file system is not enough


def test_41_a_removal_is_sent_when_only_another_spelling_of_the_name_is_left(tmp_path):
    """Renamed and edited at once, so it is not found as a move: the old name goes, the new one comes."""
    if _case_matters(tmp_path):
        pytest.skip("this file system tells Photo.jpg from photo.jpg")
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/Photo.jpg", b"photo", when=OLD)
    a.write("album/other.jpg", b"other", when=OLD)
    a.sync()
    os.rename(a.root / "album/Photo.jpg", a.root / "album/photo.jpg")
    a.write("album/photo.jpg", b"edited too", when=OLD + 100)
    done = a.sync()
    assert done.left == []
    assert library(storage) == {"album/photo.jpg": b"edited too", "album/other.jpg": b"other"}


# ---------------------------------------------------------------------------------------------
# 2 and 17: a save that lands between the sync's look at a file and its replacement
# ---------------------------------------------------------------------------------------------
def _two_with_tags(tmp_path, storage):
    """``a`` and ``b`` have ``album/p.jpg`` with the tag "sea"; ``a`` then adds "sun" and syncs."""
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/q.jpg", b"other", when=OLD)
    side = a.sidecar("album/p.jpg", tags=["sea"])
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.sidecar("album/p.jpg", tags=["sea", "sun"])
    a.sync()
    return a, b, side


def _tags(device, side) -> list[str]:
    return json.loads((device.root / side).read_text())["tags"]


def test_2_a_save_just_before_the_move_to_holding_is_not_written_over(tmp_path, monkeypatch):
    from fotothiki.core import sidecar

    storage = MemoryStorage()
    a, b, side = _two_with_tags(tmp_path, storage)
    photo = b.root / "album/p.jpg"
    real = os.rename
    saved = []

    def rename(src, dst, *args, **kwargs):
        if str(src) == str(b.root / side) and ".fotothiki-held" in str(dst) and not saved:
            saved.append(True)
            sidecar.save_tags(photo, ["sea", "mine"])  # the owner tags the photo in this very moment
        real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)
    done = b.sync()
    monkeypatch.undo()
    assert saved and done.downloaded == 0 and side in [path for path, _why in done.left]
    assert _tags(b, side) == ["sea", "mine"]  # the save is what is there; nothing was put over it
    b.sync()  # and the next sync combines the two
    assert sorted(_tags(b, side)) == ["mine", "sea", "sun"] and b.leftovers() == []
    a.sync()
    assert sorted(_tags(a, side)) == ["mine", "sea", "sun"]


def test_2_the_app_s_own_saves_wait_while_a_settings_file_is_replaced(tmp_path, monkeypatch):
    import threading

    from fotothiki.core import sidecar

    storage = MemoryStorage()
    _a, b, side = _two_with_tags(tmp_path, storage)
    photo = b.root / "album/p.jpg"
    real = os.rename
    seen = {}

    def rename(src, dst, *args, **kwargs):
        real(src, dst, *args, **kwargs)
        if str(src) == str(b.root / side) and "saver" not in seen:
            # (a save on the screen's thread: it reads the file, changes one part and writes it back)
            saver = threading.Thread(target=lambda: sidecar.save_faces(photo, [{"name": "Ann", "box": [0.1, 0.1, 0.2, 0.2]}]))
            seen["saver"] = saver
            saver.start()
            saver.join(0.3)
            seen["waited"] = saver.is_alive()  # it has to wait for the replacement

    monkeypatch.setattr(os, "rename", rename)
    done = b.sync()
    monkeypatch.undo()
    seen["saver"].join(5)
    assert seen["waited"] and done.downloaded == 1
    # saved on top of what came down, not on top of what was there before and not lost under it
    assert sidecar.load_tags(photo) == ["sea", "sun"] and len(sidecar.load_faces(photo)) == 1


def test_2_a_photo_replaced_by_another_program_in_that_moment_stays(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/q.jpg", b"other", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("album/p.jpg", b"edited on a", when=OLD + 50)
    a.sync()
    target = b.root / "album/p.jpg"
    real = os.rename
    done_once = []

    def rename(src, dst, *args, **kwargs):
        if str(src) == str(target) and ".fotothiki-held" in str(dst) and not done_once:
            done_once.append(True)
            new = target.with_name("p.jpg.new")
            new.write_bytes(b"saved")  # same size and date as the original
            os.utime(new, (OLD, OLD))
            os.replace(new, target)
        real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)
    done = b.sync()
    monkeypatch.undo()
    assert done_once and done.downloaded == 0 and target.read_bytes() == b"saved"
    # Even on a drive whose change clock did not tick between the two saves.
    monkeypatch.setattr(scan, "same_change", lambda before, now: True)
    b.sync()
    assert b.questions() == [(eng.CONFLICT, "album/p.jpg")]  # two versions now: the owner says which
    assert target.read_bytes() == b"saved" and library(storage)["album/p.jpg"] == b"edited on a"


@pytest.mark.parametrize("links", [True, False])
def test_editor_save_at_final_download_publication_survives_and_conflicts(tmp_path, monkeypatch, links):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"first", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("album/p.jpg", b"remote", when=OLD + 50)
    a.sync()
    target = b.root / "album/p.jpg"
    replace = os.replace
    saves = []

    def at_publication(operation):
        def publish(src, dst, *args, **kwargs):
            if operation is link and not links:
                raise OSError(errno.EPERM, "no hard links on this drive")
            if str(dst) == str(target) and str(src).endswith(".fotothiki-part") and not saves:
                editor = target.with_suffix(".new")
                editor.write_bytes(b"editor")
                replace(editor, target)
                saves.append(True)
            return operation(src, dst, *args, **kwargs)
        return publish

    link = os.link
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", at_publication(os.replace))
        patch.setattr(os, "link", at_publication(link))
        patch.setattr(eng.noreplace, "move_new", at_publication(eng.noreplace.move_new))
        done = b.sync()
    assert saves and target.read_bytes() == b"editor"
    assert done.downloaded == 0 and b.held() == [b"first"]
    assert b.leftovers() == [] and b.state.noted() == []
    b.reopen()
    b.sync()
    assert b.questions() == [(eng.CONFLICT, "album/p.jpg")]
    assert target.read_bytes() == b"editor" and library(storage)["album/p.jpg"] == b"remote"


def test_failed_download_publication_puts_the_original_back_before_sealing(tmp_path, monkeypatch):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("p.jpg", b"first", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("p.jpg", b"remote", when=OLD + 50)
    a.sync()
    link = os.link

    def fail_download(src, dst, *args, **kwargs):
        if str(src).endswith(".fotothiki-part") and str(dst) == str(b.root / "p.jpg"):
            raise OSError(errno.ENOSPC, "disk full")
        return link(src, dst, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail_download)
        done = b.sync()
    assert done.left and b.files() == {"p.jpg": b"first"}
    assert not b.leftovers() and not b.state.noted()
    b.sync()
    assert b.files() == {"p.jpg": b"remote"} and b.held() == [b"first"]


def test_17_a_save_made_while_settings_are_combined_is_not_published_over(tmp_path, monkeypatch):
    from fotothiki.core import sidecar
    from fotothiki.core.storagesync import merge

    storage = MemoryStorage()
    a, b, side = _two_with_tags(tmp_path, storage)
    b.sidecar("album/p.jpg", tags=["sea", "hill"])  # changed on both: combined
    photo = b.root / "album/p.jpg"
    real = merge.merge
    saved = []

    def slow_merge(*args, **kwargs):
        if not saved:
            saved.append(True)
            sidecar.save_tags(photo, ["sea", "hill", "late"])  # saved after the sync read the file
        return real(*args, **kwargs)

    monkeypatch.setattr(merge, "merge", slow_merge)
    done = b.sync()
    monkeypatch.undo()
    assert saved and done.combined == 0 and done.uploaded == 0
    assert _tags(b, side) == ["sea", "hill", "late"]
    assert json.loads(library(storage)[side])["tags"] == ["sea", "sun"]  # nothing stale was sent
    b.sync()
    assert sorted(_tags(b, side)) == ["hill", "late", "sea", "sun"]
    assert sorted(json.loads(library(storage)[side])["tags"]) == ["hill", "late", "sea", "sun"]


# ---------------------------------------------------------------------------------------------
# 36: a placement that was cut short is finished before anything else is judged
# ---------------------------------------------------------------------------------------------
def _killed_between_the_two_renames(b) -> None:
    """Run ``b.sync()`` in a child process that dies, without any tidying up, right after the file in place
    was moved to the holding folder and before the downloaded one got its name (a drive without hard links)."""
    pid = os.fork()
    if pid == 0:
        try:
            real_rename = os.rename

            def no_link(*_args, **_kwargs):
                raise OSError(errno.EPERM, "no hard links on this drive")

            def rename(src, dst, *args, **kwargs):
                real_rename(src, dst, *args, **kwargs)
                if ".fotothiki-held" in str(dst):
                    os._exit(0)

            os.link = no_link
            os.rename = rename
            b.sync()
        finally:
            os._exit(1)
    _pid, status = os.waitpid(pid, 0)
    assert os.WEXITSTATUS(status) == 0, "the sync did not get to the placement"
    b.reopen()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs a process that can be killed")
@pytest.mark.parametrize("spare", [False, True])
def test_36_a_killed_placement_is_finished_first_also_for_the_only_photo(tmp_path, spare):
    (tmp_path / "the-storage").mkdir()
    storage = FolderStorage(tmp_path / "the-storage")
    a = Device(tmp_path, "a", storage).join()
    a.write("p.jpg", b"first", when=OLD)
    if spare:
        a.write("spare.jpg", b"spare", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("p.jpg", b"second, longer", when=OLD + 50)
    a.sync()
    _killed_between_the_two_renames(b)
    assert not (b.root / "p.jpg").exists() and b.leftovers() != [] and b.held() == [b"first"]
    done = b.sync()  # no "the library is empty", no question: the download gets its name
    assert (b.root / "p.jpg").read_bytes() == b"second, longer"
    assert b.questions() == [] and done.left == [] and b.leftovers() == []
    assert done.removed_there == 0 and (tmp_path / "the-storage/p.jpg").read_bytes() == b"second, longer"
    assert b.held() == [b"first"] and b.sync().changes == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no change time; only it tells the editor's save from the synced file here")
def test_recovery_restores_an_editor_save_moved_to_holding_before_verification(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("p.jpg", b"first", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("p.jpg", b"remote", when=OLD + 50)
    a.sync()

    # The editor saved after the last check. Sync moved its save aside and died before checking it.
    temp = "p.jpg.1234.fotothiki-part"
    kept = ".fotothiki-held/incoming-storage/p.jpg"
    b.write(temp, b"remote")
    b.state.note("place", "p.jpg", {
        "temp": temp, "local": "p.jpg", "held": kept,
        "hash": rec.content_hash(b"remote"), "previous": rec.content_hash(b"first"),
    })
    synced = b.state.base("p.jpg").disk_ctime_ns
    b.write("p.jpg", b"saved", when=OLD)
    while os.stat(b.root / "p.jpg").st_ctime_ns == synced:
        # the same size and date as the synced version: only the change time tells them apart, and on Linux it
        # moves with a coarse clock tick (4 ms), which this test can beat. An editor's save cannot.
        time.sleep(0.002)
        b.write("p.jpg", b"saved", when=OLD)
    b.move("p.jpg", kept)
    b.reopen()
    b.sync()
    assert b.files() == {"p.jpg": b"saved"} and library(storage)["p.jpg"] == b"remote"
    assert b.questions() == [(eng.CONFLICT, "p.jpg")]
    assert not b.leftovers() and not b.state.noted()


def test_36_a_placement_whose_files_are_both_gone_brings_the_photo_down_again(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("p.jpg", b"first", when=OLD)
    a.write("spare.jpg", b"spare", when=OLD)
    a.sync()
    # as a killed sync left it, with the holding folder sealed or emptied since: the place is empty
    a.state.note("place", "p.jpg", {"temp": "p.jpg.1234.fotothiki-part", "held": ".fotothiki-held/incoming-storage/p.jpg",
                                    "local": "p.jpg", "hash": "0" * 64})  # fmt: skip
    a.delete("p.jpg")
    done = a.sync()
    assert done.removed_there == 0 and library(storage)["p.jpg"] == b"first"  # never taken for a deletion
    assert (a.root / "p.jpg").read_bytes() == b"first"


# ---------------------------------------------------------------------------------------------
# 53 and 54: bringing an original
# ---------------------------------------------------------------------------------------------
def _phone_and_desktop(tmp_path, storage):
    a = Device(tmp_path, "a", storage, make_preview=lambda path: b"PREVIEW:" + path.read_bytes()).join()
    a.write("album/p.jpg", b"the red photo", when=OLD)
    a.write("album/q.jpg", b"another", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage, previews_dir=tmp_path / "b-previews", away_all=True).join()
    b.sync()
    a.sync()  # makes the previews
    b.sync()
    return a, b


def test_53_an_original_is_not_brought_as_another_version_than_the_one_meant(tmp_path):
    storage = MemoryStorage()
    a, b = _phone_and_desktop(tmp_path, storage)
    red = hashlib.sha256(b"the red photo").hexdigest()
    a.write("album/p.jpg", b"the blue photo", when=OLD + 50)
    a.sync()
    b.sync()  # the phone knows of the blue version now; the screen still asks for the red one
    dest = tmp_path / "cache" / red / "album/p.jpg"
    with pytest.raises(eng.StorageError):
        b.engine.fetch_original("album/p.jpg", dest, expect=red)
    assert not dest.exists() and not dest.parent.exists()  # nothing was started
    blue = hashlib.sha256(b"the blue photo").hexdigest()
    assert b.engine.fetch_original("album/p.jpg", dest, expect=blue).read_bytes() == b"the blue photo"


def test_54_a_kept_photo_deleted_elsewhere_is_a_deletion_not_a_new_photo(tmp_path):
    storage = MemoryStorage()
    a, b = _phone_and_desktop(tmp_path, storage)
    b.engine.fetch_original("album/p.jpg", b.root / "album/p.jpg")  # "Keep on this phone"
    a.delete("album/p.jpg")
    a.sync()
    assert "album/p.jpg" not in library(storage)
    done = b.sync()
    assert done.uploaded == 0 and done.removed_here == 1
    assert "album/p.jpg" not in library(storage) and not (b.root / "album/p.jpg").exists()
    assert b.held() == [b"the red photo"]
    a.sync()
    assert "album/p.jpg" not in a.files()


def test_54_a_keep_that_cannot_place_its_file_leaves_nothing_remembered(tmp_path):
    storage = MemoryStorage()
    _a, b = _phone_and_desktop(tmp_path, storage)
    (b.root / "album").mkdir(exist_ok=True)
    (b.root / "album/p.jpg").write_bytes(b"something else got here first")
    with pytest.raises(eng.StorageError):
        b.engine.fetch_original("album/p.jpg", b.root / "album/p.jpg")
    assert b.state.base("album/p.jpg") is None
    assert (b.root / "album/p.jpg").read_bytes() == b"something else got here first"


def test_54_a_keep_made_while_a_sync_plans_is_not_forgotten(tmp_path):
    storage = MemoryStorage()
    a, b = _phone_and_desktop(tmp_path, storage)
    real = b.engine._plan

    def plan():
        b.engine.fetch_original("album/p.jpg", b.root / "album/p.jpg")  # after the walk, before the plan
        return real()

    b.engine._plan = plan
    b.sync()
    del b.engine._plan
    assert b.state.base("album/p.jpg") is not None
    a.delete("album/p.jpg")
    a.sync()
    done = b.sync()
    assert done.uploaded == 0 and done.removed_here == 1 and "album/p.jpg" not in library(storage)


# ---------------------------------------------------------------------------------------------
# 9: a storage that moves by copying removes the source only while it is still the copied version
# ---------------------------------------------------------------------------------------------
def _copying_storage() -> MemoryStorage:
    """A storage where a move is a copy and then a delete, as on S3."""
    from fotothiki.core.storage.base import Abilities

    return MemoryStorage(
        abilities=Abilities(
            refuses_existing_write=True, refuses_changed_write=True, refuses_existing_move=True, one_step_move=False,
            real_folders=True, resumes_uploads=True, date_step=1.0,
        )  # fmt: skip
    )


def _another_device_writes_before_the_source_goes(storage, path: str, data: bytes) -> list:
    """Right before the storage is asked to remove ``path``, another device puts a new version there."""
    wrote = []

    def on_call(_number, method, args):
        if method in ("delete", "delete_if") and args and args[0] == path and not wrote:
            wrote.append(True)
            storage._store(path, data)

    storage.faults.on_call = on_call
    return wrote


def test_9_a_move_on_the_storage_does_not_remove_a_version_that_came_after_the_copy(tmp_path):
    storage = _copying_storage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/a.jpg", b"the old version", when=OLD)
    a.write("album/other.jpg", b"other", when=OLD)
    a.sync()
    a.move("album/a.jpg", "album/z.jpg")
    wrote = _another_device_writes_before_the_source_goes(storage, "album/a.jpg", b"newer, from another device")
    done = a.sync()
    storage.faults.on_call = None
    assert wrote and done.moved == 0
    assert library(storage)["album/a.jpg"] == b"newer, from another device"  # it was not removed
    assert b"newer, from another device" in everywhere_on(storage)


def test_9_a_removal_on_the_storage_does_not_take_a_version_that_came_after_the_copy(tmp_path):
    storage = _copying_storage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/a.jpg", b"the old version", when=OLD)
    a.write("album/other.jpg", b"other", when=OLD)
    a.sync()
    a.delete("album/a.jpg")
    wrote = _another_device_writes_before_the_source_goes(storage, "album/a.jpg", b"newer, from another device")
    done = a.sync()
    storage.faults.on_call = None
    assert wrote and done.removed_there == 0
    assert library(storage)["album/a.jpg"] == b"newer, from another device"


def test_9_a_copying_storage_still_moves_and_removes_when_nobody_gets_in_between(tmp_path):
    storage = _copying_storage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/a.jpg", b"one", when=OLD)
    a.write("album/b.jpg", b"two", when=OLD)
    a.write("album/c.jpg", b"three", when=OLD)
    a.sync()
    a.move("album/a.jpg", "album/z.jpg")
    a.delete("album/b.jpg")
    done = a.sync()
    assert done.moved == 1 and done.removed_there == 1 and done.left == []
    assert library(storage) == {"album/z.jpg": b"one", "album/c.jpg": b"three"}
    assert held_on_storage(storage) == [b"two"]


def everywhere_on(storage) -> set[bytes]:
    return set(storage.snapshot().values())


from test_storage_s3 import fake, make, pauses, put, store  # noqa: E402, F401 (the pretend S3 server and its fixtures)
from test_storage_sftp import keys, rig  # noqa: E402, F401 (the in-process SFTP server, for #41)


def test_9_s3_asks_the_storage_itself_to_remove_only_the_version_that_was_copied(store, fake):  # noqa: F811
    from fotothiki.core.storage.base import ChangedMeanwhile
    from test_storage_s3 import error

    stamp = put(store, "a.jpg", b"one")
    asked = []

    def hook(req):
        if req.method != "DELETE" or req.key != "lib/a.jpg":
            return None
        asked.append(req.headers.get("if-match"))
        if not fake.objects["lib/a.jpg"][1] == "changed":
            fake.objects["lib/a.jpg"] = (b"two!", "changed")  # another device wrote it after this one's last look
        if req.headers.get("if-match", "").strip('"') != fake.objects["lib/a.jpg"][1]:
            return error(412, "PreconditionFailed")
        return None

    fake.hook = hook
    with pytest.raises(ChangedMeanwhile):
        store.delete_if("a.jpg", stamp)
    assert asked == [f'"{stamp.tag}"'] and fake.objects["lib/a.jpg"][0] == b"two!"


def test_9_s3_removes_only_when_the_condition_is_supported(store, fake):  # noqa: F811
    from test_storage_s3 import error

    stamp = put(store, "a.jpg", b"one")
    assert store.delete_if("a.jpg", stamp) is True and "lib/a.jpg" not in fake.objects
    assert store.delete_if("a.jpg", stamp) is False  # not there
    stamp = put(store, "b.jpg", b"two")
    fake.hook = lambda req: error(501, "NotImplemented") if req.method == "DELETE" and "if-match" in req.headers else None
    from fotothiki.core.storage.base import ChangedMeanwhile

    with pytest.raises(ChangedMeanwhile):
        store.delete_if("b.jpg", stamp)
    assert fake.objects["lib/b.jpg"][0] == b"two"


# ---------------------------------------------------------------------------------------------
# 16: an answer counts for the versions it was given for, and for no others
# ---------------------------------------------------------------------------------------------
def _conflict(tmp_path, storage):
    """``b`` is asked about ``album/p.jpg``: its own version, or the one ``a`` sent."""
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"start", when=OLD)
    a.write("album/other.jpg", b"other", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.write("album/p.jpg", b"from a, version 1", when=OLD + 10)
    a.sync()
    b.write("album/p.jpg", b"b's own", when=OLD + 20)
    b.sync()
    assert b.questions() == [(eng.CONFLICT, "album/p.jpg")]
    return a, b


def test_16_mine_does_not_replace_a_version_the_owner_never_saw(tmp_path):
    storage = MemoryStorage()
    a, b = _conflict(tmp_path, storage)
    b.answer(eng.CONFLICT, "album/p.jpg", eng.MINE)  # chosen against version 1
    a.write("album/p.jpg", b"from a, version 2", when=OLD + 30)
    a.sync()  # and before the answer is carried out, version 2 is there
    done = b.sync()
    assert done.uploaded == 0 and library(storage)["album/p.jpg"] == b"from a, version 2"
    assert held_on_storage(storage) == [b"start", b"from a, version 1"]  # only what ``a`` itself replaced
    question = b.state.question(eng.CONFLICT, "album/p.jpg")
    assert question is not None and question.answer is None  # asked again, with version 2
    b.answer(eng.CONFLICT, "album/p.jpg", eng.MINE)
    assert b.sync().uploaded == 1 and library(storage)["album/p.jpg"] == b"b's own" and b.questions() == []


def test_16_theirs_does_not_put_aside_a_version_of_mine_the_owner_never_saw(tmp_path):
    storage = MemoryStorage()
    _a, b = _conflict(tmp_path, storage)
    b.answer(eng.CONFLICT, "album/p.jpg", eng.THEIRS)
    b.write("album/p.jpg", b"b's own, worked on some more", when=OLD + 40)
    done = b.sync()
    assert done.downloaded == 0 and (b.root / "album/p.jpg").read_bytes() == b"b's own, worked on some more"
    assert b.held() == [] and b.state.question(eng.CONFLICT, "album/p.jpg").answer is None


def test_16_an_answer_kept_by_an_older_version_of_the_app_is_asked_again(tmp_path):
    storage = MemoryStorage()
    _a, b = _conflict(tmp_path, storage)
    question = b.state.question(eng.CONFLICT, "album/p.jpg")
    old = {k: v for k, v in question.data.items() if k != "seen"}  # as it was stored before answers were bound
    b.state._db.execute("UPDATE questions SET data = ?, answer = 'mine' WHERE path = 'album/p.jpg'", (json.dumps(old),))
    assert b.sync().uploaded == 0
    assert b.state.question(eng.CONFLICT, "album/p.jpg").answer is None
    b.answer(eng.CONFLICT, "album/p.jpg", eng.MINE)  # the same answer, given again, goes through
    assert b.sync().uploaded == 1 and b.questions() == []


def test_16_an_answer_about_edits_does_not_reach_edits_the_owner_never_saw(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    side = a.sidecar("album/p.jpg", edits={"exposure": 0.1})
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.sidecar("album/p.jpg", edits={"exposure": 0.5})
    a.sync()
    b.sidecar("album/p.jpg", edits={"exposure": -0.5})
    b.sync()
    assert b.questions() == [(eng.SETTINGS, side)]
    b.answer(eng.SETTINGS, side, json.dumps({"edits": "mine"}))
    a.sidecar("album/p.jpg", edits={"exposure": 0.9})  # edits the owner was never shown
    a.sync()
    done = b.sync()
    assert done.uploaded == 0 and json.loads(library(storage)[side])["edits"] == {"exposure": 0.9}
    assert b.state.question(eng.SETTINGS, side).answer is None
    b.answer(eng.SETTINGS, side, json.dumps({"edits": "mine"}))
    b.sync()
    assert json.loads(library(storage)[side])["edits"] == {"exposure": -0.5} and b.questions() == []


def test_16_deleted_elsewhere_is_asked_again_when_other_files_are_meant(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    for name in ("p", "q", "keep"):
        a.write(f"album/{name}.jpg", name.encode(), when=OLD)
    a.sync()
    a.delete("album/p.jpg")
    a.sync()
    c = Device(tmp_path, "c", storage).join()
    for name in ("p", "q", "keep"):
        c.write(f"album/{name}.jpg", name.encode(), when=OLD)  # an old copy of the library
    c.sync()
    assert c.questions() == [(eng.DELETED_ELSEWHERE, "")] and c.state.questions()[0].data["count"] == 1
    c.answer(eng.DELETED_ELSEWHERE, "", eng.THEIRS)  # "remove it here too": said about that deletion
    a.write("album/p.jpg", b"p, taken again", when=OLD + 10)  # meanwhile it came back there as another photo
    a.sync()
    a.delete("album/p.jpg")
    a.sync()
    done = c.sync()
    assert done.removed_here == 0 and (c.root / "album/p.jpg").exists()
    question = c.state.question(eng.DELETED_ELSEWHERE, "")
    assert question.answer is None and question.data["count"] == 1
    c.answer(eng.DELETED_ELSEWHERE, "", eng.THEIRS)
    assert c.sync().removed_here == 1 and not (c.root / "album/p.jpg").exists()
    c.sync()
    assert c.questions() == []


# ---------------------------------------------------------------------------------------------
# 19: the owner's Delete on a device that shows previews is a deletion of the photo and its settings
# ---------------------------------------------------------------------------------------------
def _kept_on_the_phone(tmp_path, storage):
    from fotothiki.core.storagesync import state as st

    a, b = _phone_and_desktop(tmp_path, storage)
    side = a.sidecar("album/p.jpg", tags=["sea"])
    a.sync()
    b.sync()
    b.engine.fetch_original("album/p.jpg", b.root / "album/p.jpg")  # "Keep on this phone"
    b.sync()
    assert (b.root / side).exists() and b.state.base("album/p.jpg") is not None
    return a, b, side, st


def test_19_a_kept_photo_deleted_on_the_phone_goes_with_its_settings_everywhere(tmp_path):
    storage = MemoryStorage()
    a, b, side, st = _kept_on_the_phone(tmp_path, storage)
    # the phone's Delete: it says so first, then moves the photo and its settings to its holding folder
    st.note_owner_deleted(b.home / "state.sqlite", ["album/p.jpg", side])
    b.delete("album/p.jpg")
    b.delete(side)
    done = b.sync()
    assert done.removed_there == 2 and b.questions() == []
    assert "album/p.jpg" not in library(storage) and side not in library(storage)
    assert b"the red photo" in held_on_storage(storage) and len(held_on_storage(storage)) == 2
    b.sync()
    assert "album/p.jpg" not in b.engine.shown_from_previews()  # it does not come back as a preview
    assert b.state.owner_deletions() == [] and not b.state.owner_deleted("album/p.jpg")
    a.sync()
    assert "album/p.jpg" not in a.files() and side not in a.files() and len(a.held()) == 2


def test_19_freeing_space_is_still_not_a_deletion(tmp_path):
    storage = MemoryStorage()
    a, b, side, _st = _kept_on_the_phone(tmp_path, storage)
    assert b.free("album").files == 1 and not (b.root / "album/p.jpg").exists()
    done = b.sync()
    assert done.removed_there == 0 and library(storage)["album/p.jpg"] == b"the red photo"
    assert side in library(storage) and "album/p.jpg" in b.engine.shown_from_previews()
    a.sync()
    assert "album/p.jpg" in a.files()


def test_19_a_mark_for_a_photo_that_was_put_back_never_turns_freeing_into_a_deletion(tmp_path):
    storage = MemoryStorage()
    _a, b, side, st = _kept_on_the_phone(tmp_path, storage)
    st.note_owner_deleted(b.home / "state.sqlite", ["album/p.jpg", side])  # Delete, then Restore: the files are here
    b.sync()
    assert not b.state.owner_deleted("album/p.jpg")
    assert b.free("album").files == 1
    assert b.sync().removed_there == 0 and library(storage)["album/p.jpg"] == b"the red photo"


def test_19_a_mark_made_while_a_sync_looks_at_the_library_is_kept_for_the_next_one(tmp_path):
    storage = MemoryStorage()
    _a, b, side, st = _kept_on_the_phone(tmp_path, storage)
    real = b.engine._plan

    def plan():  # the walk saw the photo; the owner deletes it before the plan is made
        st.note_owner_deleted(b.home / "state.sqlite", ["album/p.jpg", side])
        b.delete("album/p.jpg")
        b.delete(side)
        return real()

    b.engine._plan = plan
    assert b.sync().removed_there == 0
    del b.engine._plan
    assert b.state.owner_deleted("album/p.jpg")
    assert b.sync().removed_there == 2 and "album/p.jpg" not in library(storage)


# ---------------------------------------------------------------------------------------------
# 11 and 12: a photo and its settings file are one thing
# ---------------------------------------------------------------------------------------------
def _side(photo: str) -> str:
    folder, _, name = photo.rpartition("/")
    return f"{folder}/.fotothiki/{name}.json"


def _tags_at(files: dict, photo: str) -> list[str]:
    return sorted(json.loads(files[_side(photo)])["tags"])


def _rename_with_settings(device, old: str, new: str) -> None:
    """As the app's Rename does it: the photo, and its settings file when it has one."""
    device.move(old, new)
    if (device.root / _side(old)).exists():
        device.move(_side(old), _side(new))


@pytest.mark.parametrize("first", ["the one that renamed", "the one that edited"])
def test_11_an_edit_follows_its_own_photo_when_two_photos_with_the_same_settings_are_renamed(tmp_path, first):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/A.jpg", b"photo a", when=OLD)
    a.write("album/B.jpg", b"photo b", when=OLD)
    a.write("album/keep.jpg", b"keep", when=OLD)
    a.sidecar("album/A.jpg", tags=["trip"])
    a.sidecar("album/B.jpg", tags=["trip"])  # the very same settings
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    _rename_with_settings(a, "album/A.jpg", "album/Z.jpg")
    _rename_with_settings(a, "album/B.jpg", "album/C.jpg")
    b.sidecar("album/A.jpg", tags=["trip", "best"])  # meanwhile, A is tagged on the other device
    order = (a, b) if first == "the one that renamed" else (b, a)
    order[0].sync()
    order[1].sync()
    settle(a, b)
    assert a.questions() == [] and b.questions() == []
    assert a.files() == b.files() == library(storage)
    files = a.files()
    assert files["album/Z.jpg"] == b"photo a" and files["album/C.jpg"] == b"photo b"
    assert _tags_at(files, "album/Z.jpg") == ["best", "trip"]  # the edit is on A's photo, under its new name
    assert _tags_at(files, "album/C.jpg") == ["trip"]  # and not on B's
    assert _side("album/A.jpg") not in files and _side("album/B.jpg") not in files


def _deleted_here_tagged_there(tmp_path, storage, first):
    """``a`` deletes a photo that has no settings while ``b`` tags it; ``first`` syncs first."""
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/keep.jpg", b"keep", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.delete("album/p.jpg")
    b.sidecar("album/p.jpg", tags=["best"])
    (a if first == "a" else b).sync()
    (b if first == "a" else a).sync()
    return a, b


@pytest.mark.parametrize("answer", [eng.MINE, eng.THEIRS])
def test_12_a_photo_deleted_elsewhere_and_tagged_here_asks(tmp_path, answer):
    storage = MemoryStorage()
    a, b = _deleted_here_tagged_there(tmp_path, storage, "a")
    side = _side("album/p.jpg")
    assert b.questions() == [(eng.CONFLICT, "album/p.jpg")]
    assert (b.root / "album/p.jpg").exists() and (b.root / side).exists() and b.held() == []  # both stay
    assert side not in library(storage)  # and no settings file goes up without its photo
    b.sync()
    assert b.questions() == [(eng.CONFLICT, "album/p.jpg")] and side not in library(storage)
    b.answer(eng.CONFLICT, "album/p.jpg", answer)
    settle(b, a)
    assert a.questions() == [] and b.questions() == [] and a.files() == b.files() == library(storage)
    if answer == eng.MINE:  # "keep my photo": it is back for everyone, with its tag
        assert a.files()["album/p.jpg"] == b"photo" and _tags_at(a.files(), "album/p.jpg") == ["best"]
    else:  # "it stays deleted": the photo and the settings made for it are put aside together
        assert "album/p.jpg" not in b.files() and side not in b.files()
        assert b"photo" in b.held() and len(b.held()) == 2


@pytest.mark.parametrize("answer", [eng.MINE, eng.THEIRS])
def test_12_a_photo_deleted_here_and_tagged_elsewhere_asks(tmp_path, answer):
    storage = MemoryStorage()
    a, b = _deleted_here_tagged_there(tmp_path, storage, "b")
    side = _side("album/p.jpg")
    assert a.questions() == [(eng.CONFLICT, "album/p.jpg")]
    assert library(storage)["album/p.jpg"] == b"photo" and held_on_storage(storage) == []  # it stays there
    assert side not in a.files()  # and no settings file comes down without its photo
    a.answer(eng.CONFLICT, "album/p.jpg", answer)
    settle(a, b)
    assert a.questions() == [] and b.questions() == [] and a.files() == b.files() == library(storage)
    if answer == eng.MINE:  # "it stays deleted": photo and settings leave together, held where they were
        assert "album/p.jpg" not in a.files() and side not in a.files()
        assert len(held_on_storage(storage)) == 2 and b"photo" in held_on_storage(storage)
        assert len(b.held()) == 2 and b"photo" in b.held()
    else:  # "keep the photo": it is back here, with the tag made there
        assert a.files()["album/p.jpg"] == b"photo" and _tags_at(a.files(), "album/p.jpg") == ["best"]
        assert held_on_storage(storage) == []


@pytest.mark.parametrize("first", ["a", "b"])
def test_12_settings_made_for_a_photo_follow_it_when_it_was_renamed_elsewhere(tmp_path, first):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/keep.jpg", b"keep", when=OLD)
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.move("album/p.jpg", "album/q.jpg")  # it had no settings yet
    b.sidecar("album/p.jpg", tags=["best"])
    (a if first == "a" else b).sync()
    (b if first == "a" else a).sync()
    settle(a, b)
    assert a.questions() == [] and b.questions() == [] and a.files() == b.files() == library(storage)
    files = a.files()
    assert files["album/q.jpg"] == b"photo" and _tags_at(files, "album/q.jpg") == ["best"]
    assert _side("album/p.jpg") not in files and "album/p.jpg" not in files
    assert a.held() == [] and b.held() == [] and held_on_storage(storage) == []  # nothing had to be put aside


def test_12_a_reset_of_the_settings_alone_still_goes_through(tmp_path):
    """Removing a settings file is how the app resets a photo: not a deletion of the photo, no question."""
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/keep.jpg", b"keep", when=OLD)
    side = a.sidecar("album/p.jpg", tags=["best"])
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.delete(side)
    a.sync()
    b.sync()
    assert b.questions() == [] and side not in b.files() and "album/p.jpg" in b.files()


def test_12_a_photo_deleted_with_its_unchanged_settings_goes_without_a_question(tmp_path):
    storage = MemoryStorage()
    a = Device(tmp_path, "a", storage).join()
    a.write("album/p.jpg", b"photo", when=OLD)
    a.write("album/keep.jpg", b"keep", when=OLD)
    side = a.sidecar("album/p.jpg", tags=["best"])
    a.sync()
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    a.delete("album/p.jpg")
    a.delete(side)
    a.sync()
    done = b.sync()
    assert b.questions() == [] and done.removed_here == 2 and b.files() == {"album/keep.jpg": b"keep"}


# #9 on storages that cannot be asked to compare for themselves: SFTP and a folder rename the file aside first,
# then compare; WebDAV sends DELETE with an If header naming the ETag.


def _aside_storage(kind, tmp_path, request):
    if kind == "sftp":
        return request.getfixturevalue("rig").storage()
    (tmp_path / "store").mkdir()
    return FolderStorage(tmp_path / "store")


def _all(storage, path) -> bytes:
    return b"".join(storage.read(path))


def _asides(storage) -> list[str]:
    return [e.path for e in storage.list("", recursive=True) if e.path.endswith(".aside")]


@pytest.mark.parametrize("kind", ["folder", "sftp"])
def test_9_a_version_written_in_the_gap_is_renamed_back_not_removed(tmp_path, kind, request):
    from fotothiki.core.storage.base import ChangedMeanwhile

    storage = _aside_storage(kind, tmp_path, request)
    stamp = storage.write("album/a.jpg", io.BytesIO(b"the old version"), 15)
    real_move = storage.move

    def another_device_first(src, dst, **kwargs):
        if src == "album/a.jpg":
            time.sleep(1.1)  # SFTP dates are whole seconds: the newer version must not look the same
            storage.write("album/a.jpg", io.BytesIO(b"newer, from another"), 19)
        return real_move(src, dst, **kwargs)

    storage.move = another_device_first
    with pytest.raises(ChangedMeanwhile):
        storage.delete_if("album/a.jpg", stamp)
    storage.move = real_move
    assert _all(storage, "album/a.jpg") == b"newer, from another" and _asides(storage) == []


@pytest.mark.parametrize("kind", ["folder", "sftp"])
def test_9_the_expected_version_is_removed_and_nothing_is_left_aside(tmp_path, kind, request):
    storage = _aside_storage(kind, tmp_path, request)
    stamp = storage.write("album/a.jpg", io.BytesIO(b"one"), 3)
    assert storage.delete_if("album/a.jpg", stamp) is True
    assert storage.stat("album/a.jpg") is None and _asides(storage) == []
    assert storage.delete_if("album/a.jpg", stamp) is False


@pytest.mark.parametrize("kind", ["folder", "sftp"])
def test_9_when_the_name_is_taken_again_the_renamed_version_is_kept_aside(tmp_path, kind, request):
    from fotothiki.core.storage.base import ChangedMeanwhile, StorageError

    storage = _aside_storage(kind, tmp_path, request)
    stamp = storage.write("album/a.jpg", io.BytesIO(b"the old version"), 15)
    real_move = storage.move
    calls = []

    def twice(src, dst, **kwargs):
        calls.append(src)
        if len(calls) == 1:
            time.sleep(1.1)
            storage.write("album/a.jpg", io.BytesIO(b"second version"), 14)
        elif len(calls) == 2:
            storage.write("album/a.jpg", io.BytesIO(b"third version"), 13)
        return real_move(src, dst, **kwargs)

    storage.move = twice
    with pytest.raises(StorageError) as caught:
        storage.delete_if("album/a.jpg", stamp)
    storage.move = real_move
    assert not isinstance(caught.value, ChangedMeanwhile)
    assert _all(storage, "album/a.jpg") == b"third version"
    [aside] = _asides(storage)
    assert _all(storage, aside) == b"second version"  # nothing removed
