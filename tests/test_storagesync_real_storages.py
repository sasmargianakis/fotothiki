"""Whole syncs through real servers: S3 (MinIO), WebDAV (Apache) and SFTP (OpenSSH), each in a throwaway
container.

The engine's own tests run on the folder and in-memory storages. This one checks that it fits the network
storages as they really behave: S3 has no folders and moves by copying; this WebDAV server cannot refuse an
existing name in one step; SFTP dates are whole seconds.
"""

import io
import json
import os

import pytest

from fotothiki.core.storage.base import AREA, HELD
from fotothiki.core.storage.memory import Killed
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync.check import check_storage

from storage_servers import minio_server, sftp_server, webdav_server  # noqa: F401  (session fixtures)
from storagesync_devices import Device, settle

RAW = b"raw photo " * 4000  # 40 kB
JPG = b"jpeg photo " * 300


SERVERS = {"s3": "minio_server", "webdav": "webdav_server", "sftp": "sftp_server"}


@pytest.fixture(params=sorted(SERVERS))
def storage(request):
    made = request.getfixturevalue(SERVERS[request.param]).storage()
    made.check_abilities()
    yield made
    made.close()


def on_storage(storage) -> dict[str, bytes]:
    return {
        entry.path: b"".join(storage.read(entry.path))
        for entry in storage.list("", recursive=True)
        if not entry.is_dir
    }


def library(storage) -> dict[str, bytes]:
    return {path: data for path, data in on_storage(storage).items() if not path.startswith(AREA + "/")}


def held(storage) -> list[bytes]:
    return [
        data
        for path, data in on_storage(storage).items()
        if path.startswith(HELD + "/") and not path.endswith("/.closed")
    ]


def test_two_devices_through_a_real_server(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    a.write("2024/Κρήτη/IMG_1.ARW", RAW)
    a.write("2024/Κρήτη/IMG_2.jpg", JPG)
    a.write("2024/Κρήτη/IMG 3 (copy).jpg", b"a name with spaces and brackets")
    a.write("2023/old/IMG_4.jpg", b"an older photo")
    side = a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea"], edits={"exposure": 0.5})
    first = a.sync()
    assert first.uploaded == 5 and first.left == [] and first.questions == 0
    assert library(storage) == a.files()

    b = Device(tmp_path, "b", storage).join()
    assert b.sync().downloaded == 5
    assert b.files() == a.files() == library(storage)

    # A day's changes on both.
    a.write("2024/Κρήτη/IMG_2.jpg", b"photo 2, retouched on a")
    a.delete("2023/old/IMG_4.jpg")
    a.move("2024/Κρήτη/IMG_1.ARW", "2025/best of/IMG_1.ARW")
    a.write("2025/new.jpg", b"a new photo from a")
    a.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea", "boat"], edits={"exposure": 0.5})
    b.write("2024/b-new.jpg", b"a new photo from b")
    b.sidecar("2024/Κρήτη/IMG_2.jpg", tags=["sea", "sunset"], edits={"exposure": 0.5})
    done = a.sync()
    assert done.moved == 1 and done.removed_there == 1 and done.left == []
    b.sync()
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert set(a.files()) == {
        "2024/Κρήτη/IMG_2.jpg", "2024/Κρήτη/IMG 3 (copy).jpg", "2025/best of/IMG_1.ARW", "2025/new.jpg",
        "2024/b-new.jpg", side,
    }  # fmt: skip
    assert sorted(json.loads(a.files()[side])["tags"]) == ["boat", "sea", "sunset"]
    kept = held(storage)
    assert JPG in kept and b"an older photo" in kept  # what was replaced and removed is in the holding folder
    assert RAW not in kept  # a moved photo was moved, not held or uploaded again
    assert a.questions() == [] and b.questions() == [] and a.leftovers() == [] and b.leftovers() == []

    # The same photo changed on both: a question, and the answer reaches the other device.
    a.write("2025/new.jpg", b"new.jpg as a changed it")
    b.write("2025/new.jpg", b"new.jpg as b changed it!")
    a.sync()
    b.sync()
    assert b.questions() == [(eng.CONFLICT, "2025/new.jpg")]
    assert library(storage)["2025/new.jpg"] == b"new.jpg as a changed it"
    b.answer(eng.CONFLICT, "2025/new.jpg", "mine")
    settle(b, a)
    assert a.files() == b.files() == library(storage)
    assert a.files()["2025/new.jpg"] == b"new.jpg as b changed it!"
    assert b"new.jpg as a changed it" in held(storage) and b"new.jpg as a changed it" in a.held()

    # A folder emptied and removed on one device goes on the other.
    for name in ("IMG_2.jpg", "IMG 3 (copy).jpg"):
        b.delete(f"2024/Κρήτη/{name}")
    b.delete(side)
    (b.root / "2024/Κρήτη/.fotothiki").rmdir()
    (b.root / "2024/Κρήτη").rmdir()
    settle(b, a)
    assert a.files() == b.files() == library(storage)
    assert not (a.root / "2024/Κρήτη").exists() and a.folders() == b.folders()

    # Nothing is out of step between the storage and the records.
    assert check_storage(a.engine).clean


def test_check_storage_through_a_real_server(tmp_path, storage):
    a = Device(tmp_path, "a", storage).join()
    b = Device(tmp_path, "b", storage).join()
    a.write("2024/IMG_1.ARW", RAW)
    a.write("2024/IMG_2.jpg", JPG)
    a.sync()
    b.sync()
    storage.write("2025/by hand/IMG_9.jpg", io.BytesIO(b"put there by hand"), 17)
    storage.delete("2024/IMG_2.jpg")  # gone from the storage, with no record of it
    report = check_storage(a.engine)
    assert report.adopted == ["2025/by hand/IMG_9.jpg"] and report.sent_again == ["2024/IMG_2.jpg"]
    assert not report.missing and not report.recorded
    settle(a, b)
    assert a.files() == b.files() == library(storage)
    assert a.files()["2025/by hand/IMG_9.jpg"] == b"put there by hand" and a.files()["2024/IMG_2.jpg"] == JPG
    assert check_storage(b.engine).clean


class Meddling:
    """The storage, with something done just before one upload starts (the owner saving the photo again)."""

    def __init__(self, inner, path, before_write):
        self._inner, self._path, self._before = inner, path, before_write

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def write(self, path, source, size, **kwargs):
        if path == self._path and self._before is not None:
            before, self._before = self._before, None
            before()
        return self._inner.write(path, source, size, **kwargs)


def test_a_photo_saved_again_while_it_is_uploaded_waits_for_the_next_sync(tmp_path, storage):
    a = Device(tmp_path, "a", Meddling(storage, "2024/IMG_1.ARW", None)).join()
    a.write("2024/IMG_1.ARW", RAW)
    a.write("2024/IMG_2.jpg", JPG)
    a.storage._before = lambda: (a.root / "2024/IMG_1.ARW").write_bytes(RAW + b" and more")
    first = a.sync()
    assert ("2024/IMG_1.ARW", "busy") in first.left and first.uploaded == 1
    assert library(storage) == {"2024/IMG_2.jpg": JPG}  # no half or mixed file under the photo's name
    second = a.sync()
    assert second.left == [] and second.uploaded == 1
    assert library(storage) == {"2024/IMG_1.ARW": RAW + b" and more", "2024/IMG_2.jpg": JPG}


class Cut:
    """A source that stops the whole app dead (as a kill would) once ``after`` bytes were handed over."""

    def __init__(self, inner, after):
        self._inner, self._left = inner, after

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def read(self, count=-1):
        if self._left <= 0:
            raise Killed()
        piece = self._inner.read(count)
        self._left -= len(piece)
        return piece


class Watching:
    """The storage; notes where each upload of ``path`` starts, and can cut one of them short."""

    def __init__(self, inner, path):
        self._inner, self._path = inner, path
        self.started, self.cut_after = [], None

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def write(self, path, source, size, **kwargs):
        if path == self._path:
            self.started.append(source.tell())
            if self.cut_after is not None:
                source, self.cut_after = Cut(source, self.cut_after), None
        return self._inner.write(path, source, size, **kwargs)


def test_a_large_upload_that_was_killed_continues_on_a_real_server(tmp_path, storage, request):
    film = os.urandom(40 * 1024 * 1024)  # more than two of the parts S3 uploads go in
    path = "2024/film.mov"
    watched = Watching(storage, path)
    a = Device(tmp_path, "a", watched).join()
    a.write(path, film)
    a.write("2024/IMG_2.jpg", JPG)
    watched.cut_after = 35 * 1024 * 1024
    with pytest.raises(Killed):
        a.sync()
    assert path not in library(storage)  # nothing under the film's name yet
    a.reopen()
    done = a.sync()
    assert done.left == [] and library(storage) == {path: film, "2024/IMG_2.jpg": JPG}
    if storage.abilities.resumes_uploads:
        assert watched.started[0] == 0 and 16 * 1024 * 1024 <= watched.started[1] <= 35 * 1024 * 1024
    else:  # this storage cannot continue an upload: it starts again, and that works too
        assert watched.started == [0, 0]
    b = Device(tmp_path, "b", storage).join()
    b.sync()
    assert b.files() == a.files()
