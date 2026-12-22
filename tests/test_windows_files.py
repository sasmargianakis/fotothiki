"""The file layer where Windows differs: links and junctions that must never be followed, folders held open so
they cannot be swapped, read-only files, line ends, and a storage that holds names Windows cannot.

Most of this runs everywhere (a symlink stands in for a junction, as in ``link_support``); the parts that only
make sense on Windows are skipped elsewhere."""
from __future__ import annotations

import dataclasses
import errno
import io
import os
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest
from link_support import is_link, link_dir
from storagesync_devices import Device, everywhere, held_on_storage, library

from fotothiki.core import fsutil, held, noreplace, sidecar, winnames
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync import records as rec

WINDOWS = sys.platform == "win32"
only_windows = pytest.mark.skipif(not WINDOWS, reason="this is about how Windows treats files")

BATCH = "2026-01-01_100000"


def tree(folder) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in Path(folder).rglob("*"))


@pytest.fixture
def outside(tmp_path):
    """A folder with a photo in it that nothing below may ever reach through a link."""
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "keep.jpg").write_bytes(b"keep")
    return folder


# ---- a link or junction is a link: removed as a link, never followed -----------------------------------------

def test_a_link_to_a_folder_is_seen_as_a_link(tmp_path, outside):
    link_dir(tmp_path / "jn", outside)
    assert is_link(tmp_path / "jn") and fsutil.is_link(tmp_path / "jn")
    assert not fsutil.is_link(outside) and not fsutil.is_link(tmp_path / "missing")


def test_removing_a_link_removes_only_the_link(tmp_path, outside):
    link_dir(tmp_path / "jn", outside)
    fsutil.remove_file(tmp_path / "jn")
    assert not os.path.lexists(tmp_path / "jn")
    assert os.listdir(outside) == ["keep.jpg"]


def test_walk_does_not_enter_a_link(tmp_path, outside):
    (tmp_path / "lib" / "sub").mkdir(parents=True)
    link_dir(tmp_path / "lib" / "sub" / "jx", outside)
    seen = [(Path(d).relative_to(tmp_path).as_posix(), sorted(f)) for d, _dirs, f in fsutil.walk(tmp_path / "lib")]
    assert all("keep.jpg" not in files for _d, files in seen)
    assert not any(d.endswith("jx") for d, _ in seen)


def test_the_canary_survives_the_holding_folder_being_emptied(tmp_path, outside):
    lib = tmp_path / "lib"
    batch = held.held_dir(lib) / BATCH
    (batch / "sub").mkdir(parents=True)
    (batch / "sub" / "p.jpg").write_bytes(b"p")
    ro = batch / "sub" / "ro.jpg"
    ro.write_bytes(b"1")
    os.chmod(ro, stat.S_IREAD)
    link_dir(batch / "sub" / "jx", outside)
    link_dir(batch / "jtop", outside)
    assert held.empty(lib) == (4, 2)
    assert os.listdir(outside) == ["keep.jpg"] and (outside / "keep.jpg").read_bytes() == b"keep"
    assert not os.path.lexists(batch)


def test_the_canary_survives_the_holding_folder_expiring(tmp_path, outside):
    lib = tmp_path / "lib"
    batch = held.held_dir(lib) / BATCH
    (batch / "sub").mkdir(parents=True)
    (batch / "sub" / "p.jpg").write_bytes(b"p")
    link_dir(batch / "sub" / "jx", outside)
    assert held.expire(lib, 30, datetime(2026, 1, 20)) == (0, 0) and batch.exists()  # not yet 30 days
    assert held.expire(lib, 30, datetime(2026, 3, 1)) == (2, 1)
    assert os.listdir(outside) == ["keep.jpg"] and not os.path.lexists(batch)


def test_a_holding_folder_that_is_itself_a_link_is_left_alone(tmp_path, outside):
    lib = tmp_path / "lib"
    lib.mkdir()
    (outside / BATCH).mkdir()
    (outside / BATCH / "z.jpg").write_bytes(b"z")
    link_dir(held.held_dir(lib), outside)
    held.empty(lib)
    held.expire(lib, 1, datetime(2027, 1, 1))
    assert (outside / BATCH / "z.jpg").read_bytes() == b"z" and (outside / "keep.jpg").exists()


def test_restoring_never_writes_through_a_link(tmp_path, outside):
    lib = tmp_path / "lib"
    batch = held.held_dir(lib) / BATCH
    for rel, data in (("A/p.jpg", b"p"), ("J/q.jpg", b"q"), ("C/r.jpg", b"r")):
        (batch / rel).parent.mkdir(parents=True, exist_ok=True)
        (batch / rel).write_bytes(data)
    link_dir(lib / "J", outside)
    (lib / "C").mkdir()
    (lib / "C" / "r.jpg").write_bytes(b"orig")
    result = held.restore(lib, BATCH, "")
    assert result.restored == ["A/p.jpg"] and sorted(result.clashes) == ["C/r.jpg", "J/q.jpg"]
    assert os.listdir(outside) == ["keep.jpg"]
    assert (lib / "A" / "p.jpg").read_bytes() == b"p" and (lib / "C" / "r.jpg").read_bytes() == b"orig"


@only_windows
def test_moving_a_folder_with_a_link_inside_by_copying_is_refused(tmp_path, outside, monkeypatch):
    from fotothiki.core import folders
    src = tmp_path / "src"
    (src / "d").mkdir(parents=True)
    (src / "d" / "a.jpg").write_bytes(b"a")
    link_dir(src / "jj", outside)
    real, calls = fsutil.rename, []

    def across_drives(a, b):
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EXDEV, "different disk drive")
        return real(a, b)

    monkeypatch.setattr(fsutil, "rename", across_drives)
    result = folders.move_folder(src, tmp_path / "dst")
    assert result.target is None and "jj" in result.error and "link" in result.error
    assert (src / "d" / "a.jpg").read_bytes() == b"a" and is_link(src / "jj")
    assert os.listdir(outside) == ["keep.jpg"] and not (tmp_path / "dst").exists()


@only_windows
def test_a_junction_is_a_link_for_the_walk_and_not_for_the_standard_library(tmp_path, outside):
    link_dir(tmp_path / "jn", outside)
    assert fsutil.is_link(tmp_path / "jn") is True
    assert os.path.islink(tmp_path / "jn") is False  # why fsutil.is_link exists


# ---- a folder in use cannot be swapped for a link ----------------------------------------------------------

@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "root"
    (folder / "real").mkdir(parents=True)
    return folder


def test_a_folder_below_a_link_is_refused_and_nothing_is_made_outside(root, outside):
    link_dir(root / "junc", outside)
    for parts in (["junc"], ["junc", "new"]):
        with pytest.raises(noreplace.Blocked):
            noreplace.folder(root, parts, create=True)
    with pytest.raises(noreplace.Blocked):
        noreplace.make_folders(root, "junc/n/o")
    assert os.listdir(outside) == ["keep.jpg"]


def test_a_file_on_the_way_is_refused(root):
    (root / "file").write_bytes(b"")
    with pytest.raises(noreplace.Blocked):
        noreplace.folder(root, ["file", "s"], create=True)


def test_a_missing_folder_is_not_made_unless_asked(root):
    with pytest.raises(FileNotFoundError):
        noreplace.folder(root, ["nope"])
    with noreplace.folder(root, ["made", "deeper"], create=True):
        pass
    assert (root / "made" / "deeper").is_dir()


@only_windows
def test_a_pinned_folder_and_its_parents_cannot_be_renamed_or_removed(root):
    (root / "x" / "y").mkdir(parents=True)
    with noreplace.folder(root, ["x", "y"], create=True):
        with pytest.raises(PermissionError):
            os.rename(root / "x" / "y", root / "x" / "y2")
        with pytest.raises(PermissionError):
            os.rename(root / "x", root / "x2")
        with pytest.raises(PermissionError):
            os.rmdir(root / "x" / "y")
    os.rename(root / "x" / "y", root / "x" / "y2")  # free again once closed
    assert (root / "x" / "y2").is_dir()


@only_windows
def test_a_pinned_folder_cannot_be_swapped_for_a_junction(root, outside):
    (root / "x").mkdir()
    with noreplace.folder(root, ["x"]) as pinned:
        with pytest.raises(OSError):
            os.rename(root / "x", root / "x.old")
        with pytest.raises(OSError):
            os.rmdir(root / "x")
        pinned.create_new("inside.part").close()
    assert os.listdir(outside) == ["keep.jpg"]


def test_create_new_never_replaces(root):
    with noreplace.folder(root, ["real"]) as folder:
        with folder.create_new("t.part") as out:
            out.write(b"abc")
        with pytest.raises(FileExistsError):
            folder.create_new("t.part")
        assert folder.move_within("t.part", "T.jpg") is True
        (root / "real" / "u.part").write_bytes(b"new")
        assert folder.move_within("u.part", "T.jpg") is False  # taken
        assert (root / "real" / "T.jpg").read_bytes() == b"abc"
        assert sorted(os.listdir(root / "real")) == ["T.jpg", "u.part"]
        folder.unlink("u.part")
        with pytest.raises(FileNotFoundError):
            folder.unlink("u.part")


@only_windows
def test_a_name_that_differs_only_by_case_is_taken(root):
    with noreplace.folder(root, ["real"]) as folder:
        (root / "real" / "t.jpg").write_bytes(b"first")
        (root / "real" / "u.part").write_bytes(b"new")
        assert folder.move_within("u.part", "T.JPG") is False
        assert (root / "real" / "t.jpg").read_bytes() == b"first"


@only_windows
@pytest.mark.parametrize("name", ["a.jpg:stream", "..", "x.", "x ", "a\\b", "a/b", ""])
def test_names_windows_cannot_hold_are_refused_inside_a_folder(root, name):
    with noreplace.folder(root, ["real"]) as folder:
        with pytest.raises(ValueError):
            folder.create_new(name)
    assert os.listdir(root / "real") == []


@only_windows
@pytest.mark.parametrize("parts", [["a."], ["a "], ["x:y"], ["ok", ".."], [""]])
def test_folder_names_windows_cannot_hold_are_refused(root, parts):
    with pytest.raises(ValueError):
        noreplace.folder(root, parts, create=True)


@only_windows
def test_device_names_follow_what_this_windows_can_hold(root, monkeypatch):
    for held_here in (False, True):
        monkeypatch.setattr(winnames, "_holds_device_names", lambda held_here=held_here: held_here)
        if held_here:
            continue  # the real file system decides what a name becomes; the check itself is the point
        for bad in (["con"], ["aux.txt"], ["ok", "NUL"], ["COM1"]):
            with pytest.raises(ValueError):
                noreplace.folder(root, bad, create=True)
        with noreplace.folder(root, ["real"]) as folder:
            with pytest.raises(ValueError):
                folder.create_new("lpt3.jpg")


# ---- read-only files are removed, in-use ones keep their attributes ------------------------------------------

def test_a_read_only_file_is_removed(tmp_path):
    path = tmp_path / "ro.jpg"
    path.write_bytes(b"1")
    os.chmod(path, stat.S_IREAD)
    fsutil.remove_file(path)
    assert not path.exists()


@only_windows
def test_a_file_in_use_is_not_removed_and_is_left_as_it_was(tmp_path):
    path = tmp_path / "busy.jpg"
    path.write_bytes(b"1")
    os.chmod(path, stat.S_IREAD)
    with open(path, "rb"):
        with pytest.raises(PermissionError):
            fsutil.remove_file(path)
        assert path.exists()
        assert not os.stat(path).st_mode & stat.S_IWRITE, "the read-only mark is put back"
    fsutil.remove_file(path)
    assert not path.exists()


def test_a_folder_is_not_removed_as_a_file(tmp_path, outside):
    with pytest.raises(OSError):
        fsutil.remove_file(outside)
    assert (outside / "keep.jpg").exists()


# ---- written files have no carriage returns --------------------------------------------------------------------

def test_a_written_sidecar_has_no_carriage_return(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"jpg")
    sidecar.save_tags(photo, ["one", "two"])
    sidecar.save_faces(photo, [{"box": [0.1, 0.1, 0.2, 0.2], "name": "Maria"}])
    raw = sidecar.sidecar_path(photo).read_bytes()
    assert raw and b"\r" not in raw and b"\n" in raw
    assert sidecar.load_tags(photo) == ["one", "two"]


def test_a_sidecar_written_by_windows_tools_with_crlf_is_still_read(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"jpg")
    path = sidecar.sidecar_path(photo)
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{\r\n  "version": 1,\r\n  "tags": ["x"]\r\n}\r\n')
    assert sidecar.load_tags(photo) == ["x"]


# ---- the holding folder can give back a file called aux.jpg where Windows can hold one --------------------------

@pytest.fixture
def device_names_held():
    if WINDOWS and not winnames._holds_device_names():
        pytest.skip("this Windows cannot hold a file called aux.jpg")


def test_a_held_file_called_aux_is_restored(tmp_path, device_names_held):
    lib = tmp_path / "lib"
    incoming = held.incoming_dir(lib)
    incoming.mkdir(parents=True)
    (incoming / "aux.jpg").write_bytes(b"mine")
    name = held.seal(lib, datetime.now())
    assert held.restore(lib, name, "aux.jpg").restored == ["aux.jpg"]
    assert (lib / "aux.jpg").read_bytes() == b"mine"


# ---- a storage with names Windows cannot hold -------------------------------------------------------------------

class Proxy:
    """A storage that lets a folder on this computer play a Linux device: the Linux device writes plain names
    (``S_colon.jpg``) that are shown on the storage as the real ones (``a:b.jpg``), in the files and in the
    records."""

    def __init__(self, real, mapping):
        self.real = real
        self.out = dict(mapping)
        self.back = {v: k for k, v in mapping.items()}

    def __getattr__(self, name):
        return getattr(self.real, name)

    def o(self, p):
        return "/".join(self.out.get(c, c) for c in p.split("/"))

    def b(self, p):
        return "/".join(self.back.get(c, c) for c in p.split("/"))

    @staticmethod
    def _isrec(p):
        return p.startswith(layout.LOG + "/") or p.startswith(layout.INDEX + "/")

    @staticmethod
    def _conv(raw, f):
        header, records = rec.decode(raw)
        records = [dataclasses.replace(r, path=f(r.path), moved_from=f(r.moved_from) if r.moved_from else "",
                                       moved_to=f(r.moved_to) if r.moved_to else "") for r in records]
        return rec.encode(header, records)

    def _e(self, e):
        return None if e is None else dataclasses.replace(e, path=self.b(e.path))

    def stat(self, path):
        return self._e(self.real.stat(self.o(path)))

    def list(self, folder="", *, recursive=False):
        for e in self.real.list(self.o(folder), recursive=recursive):
            yield self._e(e)

    def read(self, path, start=0, end=None):
        if self._isrec(path):
            raw = self._conv(b"".join(self.real.read(path)), self.b)
            yield raw[start:end]
            return
        yield from self.real.read(self.o(path), start, end)

    def write(self, path, source, size, **kw):
        if self._isrec(path):
            raw = self._conv(source.read(), self.o)
            return self.real.write(path, io.BytesIO(raw), len(raw), **kw)
        return self.real.write(self.o(path), source, size, **kw)

    def resume_offset(self, key, path, size):
        return self.real.resume_offset(key, self.o(path), size)

    def move(self, src, dst, **kw):
        return self.real.move(self.o(src), self.o(dst), **kw)

    def copy(self, src, dst, **kw):
        return self.real.copy(self.o(src), self.o(dst), **kw)

    def delete(self, path):
        return self.real.delete(self.o(path))

    def delete_if(self, path, expected):
        return self.real.delete_if(self.o(path), expected)

    def make_folder(self, path):
        return self.real.make_folder(self.o(path))

    def respell_folder(self, old, new):
        return self.real.respell_folder(self.o(old), self.o(new))

    def remove_folder(self, path):
        return self.real.remove_folder(self.o(path))


def linux(device):
    """Make this device behave as a Linux one, which holds every name, where the engine asks."""
    def patch():
        device.engine.summary.stays = []
        device.engine._keep_names_on_storage = lambda: setattr(device.engine.summary, "stays", [])

    patch()
    old = device._engine

    def _engine():
        engine = old()
        device.engine = engine
        patch()
        return engine

    device._engine = _engine
    return device


def sync(device, times=1):
    for _ in range(times):
        done = device.sync()
    return done


def stays(device):
    return dict(device.engine.stays_on_storage())


DEFAULT_NAMES = {"S_colon.jpg": "a:b.jpg", "S_dot": "x.", "S_low.jpg": "photo.jpg", "S_trip": "trip",
                 "S_low.jpg.json": "photo.jpg.json", "S_colon2.jpg": "c:d.jpg", "S_sp.jpg": "end.jpg "}


def make_pair(tmp_path, mapping):
    """A Linux device ``a`` (stand-in names) and this computer's device ``b`` on one storage."""
    storage = MemoryStorage()
    a = linux(Device(tmp_path, "a", Proxy(storage, mapping)).join())
    b = Device(tmp_path, "b", storage).join()
    return storage, a, b


@pytest.fixture
def pair(tmp_path):
    return make_pair(tmp_path, DEFAULT_NAMES)


@only_windows
def test_names_windows_cannot_hold_stay_on_the_storage_over_repeated_syncs(pair, device_names_held):
    storage, a, b = pair
    for rel, data in {"aux.jpg": "aux", "S_colon.jpg": "colon", "S_dot/y.jpg": "dotdir", "Photo.JPG": "upper",
                      "S_low.jpg": "lower", "Trip/a.jpg": "tripA", "S_trip/b.jpg": "tripb", "normal.jpg": "normal",
                      "Mix/ok.jpg": "ok", "Mix/S_sp.jpg": "space"}.items():
        a.write(rel, data.encode())
    sync(a, 2)
    before = library(storage)
    assert set(before) == {"aux.jpg", "a:b.jpg", "x./y.jpg", "Photo.JPG", "photo.jpg", "Trip/a.jpg", "trip/b.jpg",
                           "normal.jpg", "Mix/ok.jpg", "Mix/end.jpg "}
    for _ in range(3):
        sync(b)
        assert library(storage) == before, "a sync on this computer must not change what the storage holds"
        assert not held_on_storage(storage)
    assert sorted(b.files()) == ["Mix/ok.jpg", "Photo.JPG", "Trip/a.jpg", "aux.jpg", "normal.jpg"]
    assert b.files()["Photo.JPG"] == b"upper" and b.files()["Trip/a.jpg"] == b"tripA"
    assert set(stays(b)) == {"Mix/end.jpg ", "a:b.jpg", "photo.jpg", "trip", "x."}
    assert "ends in a dot or a space" in stays(b)["x."]
    assert "does not allow" in stays(b)["a:b.jpg"]
    assert "upper and lower case" in stays(b)["photo.jpg"]
    assert b.engine.waiting() == 0 and not b.questions() and not b.leftovers()
    sync(a)
    assert library(storage) == before


@only_windows
def test_a_device_name_stays_on_the_storage_where_windows_cannot_hold_it(pair, monkeypatch):
    storage, a, b = pair
    monkeypatch.setattr(winnames, "_holds_device_names", lambda: False)
    a.write("aux.jpg", b"aux")
    a.write("normal.jpg", b"normal")
    sync(a, 2)
    before = library(storage)
    sync(b, 2)
    assert library(storage) == before and not held_on_storage(storage)
    assert b.files() == {"normal.jpg": b"normal"}
    assert list(stays(b)) == ["aux.jpg"] and "device" in stays(b)["aux.jpg"]


@only_windows
def test_edits_deletes_and_renames_on_the_other_device_reach_the_storage_only(pair, device_names_held):
    storage, a, b = pair
    for rel, data in {"aux.jpg": "aux", "S_colon.jpg": "colon", "S_dot/y.jpg": "dotdir", "S_low.jpg": "lower",
                      "Photo.JPG": "upper", "normal.jpg": "normal", "Mix/S_sp.jpg": "space", "tomove.jpg": "tomove",
                      "Mix/ok.jpg": "ok"}.items():
        a.write(rel, data.encode())
    sync(a, 2)
    sync(b, 2)
    # edited on a: the ones this computer cannot hold are replaced on the storage (the old one is held there)
    for rel in ("aux.jpg", "S_colon.jpg", "S_low.jpg", "S_dot/y.jpg"):
        a.write(rel, (rel + " edited").encode())
    sync(a)
    sync(b, 2)
    sync(a)
    st = library(storage)
    assert st["a:b.jpg"] == b"S_colon.jpg edited" and st["x./y.jpg"] == b"S_dot/y.jpg edited"
    assert st["photo.jpg"] == b"S_low.jpg edited" and st["aux.jpg"] == b"aux.jpg edited"
    assert b.files()["aux.jpg"] == b"aux.jpg edited"  # the safe one came down
    assert b"colon" in held_on_storage(storage) and b"dotdir" in held_on_storage(storage)
    assert "a:b.jpg" not in b.files() and not b.questions()
    # deleted on a
    a.delete("S_colon.jpg")
    a.delete("S_dot/y.jpg")
    sync(a)
    sync(b, 2)
    sync(a)
    st = library(storage)
    assert "a:b.jpg" not in st and "x./y.jpg" not in st
    assert {"Mix/end.jpg ", "photo.jpg"} <= set(stays(b)) and "a:b.jpg" not in stays(b)
    # renamed on a: an unsafe name to a safe one, a safe name to an unsafe one, a trailing space away
    a.move("aux.jpg", "safe.jpg")
    a.move("tomove.jpg", "S_colon2.jpg")
    a.move("Mix/S_sp.jpg", "Mix/sp.jpg")
    sync(a)
    sync(b, 2)
    sync(a)
    sync(b)
    st = library(storage)
    assert "safe.jpg" in st and "aux.jpg" not in st and "c:d.jpg" in st and "tomove.jpg" not in st
    assert "Mix/sp.jpg" in st and "Mix/end.jpg " not in st
    files = b.files()
    assert files["safe.jpg"] == b"aux.jpg edited" and files["Mix/sp.jpg"] == b"space"
    assert "aux.jpg" not in files and "tomove.jpg" not in files and "c:d.jpg" not in files
    assert b"tomove" in b.held()  # what the rename took away from here is held, not lost
    assert "c:d.jpg" in stays(b)
    assert b.engine.waiting() == 0 and not b.questions() and not b.leftovers()
    assert a.files().keys() >= {"safe.jpg", "S_colon2.jpg", "Mix/sp.jpg"}


@only_windows
def test_a_photo_whose_case_twin_arrives_later_keeps_what_is_here(pair):
    storage, a, b = pair
    a.write("S_low.jpg", b"lower")
    sync(a)
    sync(b)  # this computer holds photo.jpg first
    a.write("Photo.JPG", b"upper")
    a.write(".fotothiki/Photo.JPG.json", b'{"version": 1, "rating": 5}')
    a.write(".fotothiki/S_low.jpg.json", b'{"version": 1, "rating": 1}')
    sync(a)
    sync(b, 2)
    st = library(storage)
    assert st["Photo.JPG"] == b"upper" and st["photo.jpg"] == b"lower"
    assert set(stays(b)) == {"Photo.JPG", ".fotothiki/Photo.JPG.json"}
    assert sorted(b.files()) == [".fotothiki/photo.jpg.json", "photo.jpg"]
    assert b.files()[".fotothiki/photo.jpg.json"] == b'{"version": 1, "rating": 1}'
    # the owner changes the settings of the photo shown here: they go to the spelling this computer holds
    b.sidecar("photo.jpg", rating=2)
    sync(b, 2)
    sync(a, 2)
    st = library(storage)
    assert b'"rating": 2' in st[".fotothiki/photo.jpg.json"]
    assert st[".fotothiki/Photo.JPG.json"] == b'{"version": 1, "rating": 5}'
    assert b'{"version": 1, "rating": 1}' in everywhere(storage, a, b)  # replaced, not lost


@only_windows
def test_a_folder_whose_case_twin_arrives_later_keeps_what_is_here(tmp_path):
    storage, a, b = make_pair(tmp_path, {"S_Trip": "Trip"})
    a.write("trip/one.jpg", b"one")
    sync(a)
    sync(b)  # this computer holds the folder "trip"
    a.write("S_Trip/two.jpg", b"two")
    a.write("trip/three.jpg", b"three")
    a.write("trip/four.jpg", b"four")
    a.write("S_Trip/three.jpg", b"THREE")
    sync(a)
    sync(b, 2)
    st = library(storage)
    assert st["Trip/two.jpg"] == b"two" and st["Trip/three.jpg"] == b"THREE"
    assert b.files() == {"trip/one.jpg": b"one", "trip/three.jpg": b"three", "trip/four.jpg": b"four"}
    assert list(stays(b)) == ["Trip"] and "upper and lower case" in stays(b)["Trip"]


@only_windows
def test_deleting_the_kept_case_twin_elsewhere_lets_the_waiting_one_arrive(pair):
    storage, a, b = pair
    a.write("S_low.jpg", b"lower")
    sync(a)
    sync(b)
    a.write("Photo.JPG", b"upper")
    sync(a)
    sync(b)
    assert list(stays(b)) == ["Photo.JPG"]
    a.delete("S_low.jpg")
    sync(a)
    sync(b, 3)
    sync(a)
    assert library(storage) == {"Photo.JPG": b"upper"} and b.files() == {"Photo.JPG": b"upper"}
    assert held_on_storage(storage) == [b"lower"] and not stays(b)


@only_windows
def test_renaming_the_kept_twin_to_the_other_spelling_loses_nothing(pair):
    storage, a, b = pair
    a.write("S_low.jpg", b"lower")
    a.write("Photo.JPG", b"upper")
    sync(a)
    sync(b, 2)
    os.rename(b.root / "Photo.JPG", b.root / "photo.jpg")
    sync(b, 3)
    sync(a)
    assert {b"lower", b"upper"} <= everywhere(storage, a, b)


@only_windows
def test_a_device_that_keeps_only_some_folders_does_not_touch_the_storage(pair):
    storage, a, b = pair
    for rel, data in {"Away/S_colon.jpg": "c1", "Away/ok.jpg": "ok1", "Away/Photo.JPG": "u", "Away/S_low.jpg": "l",
                      "Keep/S_colon.jpg": "c2", "Keep/ok.jpg": "ok2"}.items():
        a.write(rel, data.encode())
    sync(a)
    b.keep_away("Away")
    sync(b, 3)
    before = library(storage)
    assert b.files() == {"Keep/ok.jpg": b"ok2"}
    b.keep_away()
    sync(b, 2)
    assert b.files() == {"Away/Photo.JPG": b"u", "Away/ok.jpg": b"ok1", "Keep/ok.jpg": b"ok2"}
    freed = b.free("Away")
    assert freed.files == 0  # (the folder is kept: it was just fetched)
    b.keep_away("Away")
    sync(b, 2)
    sync(a)
    assert library(storage) == before and not held_on_storage(storage)


# ---- a Windows file name is one name whatever its case --------------------------------------------------------

def test_case_twins_are_found_by_name_not_by_file_system():
    paths = ["Trip/a.jpg", "trip/b.jpg", "Photo.JPG", "photo.jpg", "normal.jpg"]
    assert winnames.case_pairs(paths) == [["Photo.JPG", "photo.jpg"]]
    assert winnames.case_pairs(["Trip", "trip", "normal.jpg", "Trip"]) == [["Trip", "trip"]]
    assert winnames.unsafe_part("Mix/end.jpg ")[0] == "Mix/end.jpg "
