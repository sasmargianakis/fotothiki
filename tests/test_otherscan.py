import sys
"""Taking over the other computer's record: comparing, copying, downloading. No Qt, no network."""

import os
import sqlite3
import threading
import unicodedata
from pathlib import Path, PurePath, PurePosixPath

import pytest

from fotothiki.core import faceindex, facetags, otherscan, sshsetup, unison
from fotothiki.core.faces import Face
from fotothiki.core.facetags import FaceTag
from fotothiki.core.library import PhotoInfo
from fotothiki.core.otherscan import OtherScanError, Source

from fake_exe import fake_program
from people_support import BOX_A, BOX_B, make_photo, vector


THERE = "/home/x/Pictures/Lib"
SEC = 10**9
T = 1_700_000_000 * SEC


def info(path: Path, size: int = 100, mtime_ns: int = T + 123) -> PhotoInfo:
    path = path if isinstance(path, PurePath) else Path(path)  # the other computer's photo: a POSIX path, also on Windows
    return PhotoInfo(path=path, stem=path.stem, format="JPG", mtime_ns=mtime_ns, size=size)


def face(box=BOX_A, person=1, variant=0) -> Face:
    return Face(box=box, score=0.9, points=(), embedding=vector(person, variant))


def make_other(folder: Path, entries) -> Path:
    """The other computer's record: entries are (path below THERE, size, mtime_ns, faces, readable)."""
    folder.mkdir(parents=True, exist_ok=True)
    index = faceindex.FaceIndex(folder / "faces.sqlite")
    for rel, size, mtime_ns, faces, readable in entries:
        index.put(info(PurePosixPath(THERE) / rel, size, mtime_ns), [(f, None) for f in faces], 0, readable=readable)
    index.close()
    db = sqlite3.connect(str(folder / "faces.sqlite"))
    db.execute("PRAGMA journal_mode = DELETE")
    db.close()
    return folder / "faces.sqlite"


def ids(file: Path) -> dict[str, int]:
    db = sqlite3.connect(str(file))
    try:
        return {p: i for i, p in db.execute("SELECT id, path FROM photos")}
    finally:
        db.close()


def e(rel, size=100, mtime_ns=T + 123, faces=(), readable=True):
    return (rel, size, mtime_ns, list(faces) or [face()], readable)


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    return root


def compare(file, photos, lib, looked=None):
    return otherscan.compare(file, photos, looked or {}, lib, THERE)


# ---- compare ----------------------------------------------------------------------------------
def test_same_place_matches(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("2024/a.jpg"), e("b.jpg", size=7)])
    photos = [info(lib / "2024/a.jpg"), info(lib / "b.jpg", size=7), info(lib / "c.jpg", size=9)]
    result = compare(file, photos, lib)
    assert result.there == 2 and result.same == 2 and result.already == 0
    assert result.only_there == 0 and result.only_here == 1
    other = ids(file)
    assert {(i, p.path.name) for i, p in result.matches} == {(other[f"{THERE}/2024/a.jpg"], "a.jpg"),
                                                             (other[f"{THERE}/b.jpg"], "b.jpg")}


def test_sub_second_date_difference_still_matches(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg", mtime_ns=T + 987_654_321)])
    result = compare(file, [info(lib / "a.jpg", mtime_ns=T)], lib)
    assert result.same == 1


def test_another_second_or_size_does_not_match(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg"), e("b.jpg", size=5)])
    photos = [info(lib / "a.jpg", size=101), info(lib / "b.jpg", size=5, mtime_ns=T + 2 * SEC)]
    result = compare(file, photos, lib)
    assert result.same == 0 and result.only_there == 2 and result.only_here == 2


def test_greek_names_match_in_either_normal_form(tmp_path, lib):
    nfd = unicodedata.normalize("NFD", "Καλημέρα/φωτογραφία.jpg")
    nfc = unicodedata.normalize("NFC", nfd)
    assert nfd != nfc
    file = make_other(tmp_path / "o", [e(nfd)])
    assert compare(file, [info(lib / nfc)], lib).same == 1
    file2 = make_other(tmp_path / "o2", [e(nfc)])
    assert compare(file2, [info(lib / nfd)], lib).same == 1


def test_moved_photo_found_by_name_size_and_second(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("old/a.jpg")])
    result = compare(file, [info(lib / "new/a.jpg", mtime_ns=T)], lib)
    assert result.same == 1 and result.matches[0][1].path == lib / "new/a.jpg"


def test_moved_photo_outside_the_library_and_without_one_still_found(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg")])
    elsewhere = info(tmp_path / "elsewhere" / "a.jpg")
    assert compare(file, [elsewhere], lib).same == 1
    assert compare(file, [elsewhere], None).same == 1


def test_ambiguous_moves_are_not_matched(tmp_path, lib):
    two_there = make_other(tmp_path / "o", [e("x/a.jpg"), e("y/a.jpg")])
    assert compare(two_there, [info(lib / "z/a.jpg")], lib).same == 0
    one_there = make_other(tmp_path / "o2", [e("x/a.jpg")])
    assert compare(one_there, [info(lib / "p/a.jpg"), info(lib / "q/a.jpg")], lib).same == 0


def test_a_photo_here_is_matched_once(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg"), e("moved/a.jpg")])
    result = compare(file, [info(lib / "a.jpg")], lib)
    assert result.same == 1 and result.only_there == 1


def test_already_looked_at_here_is_kept_and_counted(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg"), e("b.jpg")])
    a, b = info(lib / "a.jpg"), info(lib / "b.jpg")
    looked = {str(a.path): (a.size, a.mtime_ns, 0)}
    result = compare(file, [a, b], lib, looked)
    assert result.already == 1 and result.same == 1 and result.only_there == 0 and result.only_here == 0
    assert [p.path for _i, p in result.matches] == [b.path]
    # looked at, but the file has changed since: not "the same file looked at", so it is taken over again
    stale = {str(a.path): (a.size + 1, a.mtime_ns, 0)}
    assert compare(file, [a], lib, stale).same == 1


def test_unreadable_photos_of_the_other_record_are_ignored(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg"), ("bad.jpg", 100, T, [], False)])
    result = compare(file, [info(lib / "a.jpg"), info(lib / "bad.jpg", mtime_ns=T)], lib)
    assert result.there == 1 and result.same == 1 and result.only_there == 0 and result.only_here == 1


def test_a_library_that_is_only_a_prefix_of_another_name_is_not_the_same_place(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg")])
    db = sqlite3.connect(str(file))
    db.execute("UPDATE photos SET path = '/home/x/Pictures/Lib2/a.jpg'")
    db.commit()
    db.close()
    assert compare(file, [info(lib / "a.jpg")], lib).same == 1  # found by name, not by place


# ---- adopt_from -------------------------------------------------------------------------------
def test_adopt_copies_faces_bit_for_bit_and_clears_names(tmp_path, lib):
    other = faceindex.FaceIndex(tmp_path / "o" / "faces.sqlite")
    src = info(PurePosixPath(THERE) / "a.jpg", 100, T + 5)
    other.put(src, [(face(BOX_A, 1), FaceTag(BOX_A, "Ann", ("Bob",), True)), (face(BOX_B, 2), None),
                    (face((0.4, 0.4, 0.1, 0.1), 3), FaceTag((0.4, 0.4, 0.1, 0.1), "Cy", manual=True))], 77)
    other.set_avatar("Ann", 1, b"jpeg")
    other.close()
    file = tmp_path / "o" / "faces.sqlite"
    other_id = ids(file)[f"{THERE}/a.jpg"]

    index = faceindex.FaceIndex(tmp_path / "mine" / "faces.sqlite")
    here = info(lib / "a.jpg", 100, T)
    version = index.version
    assert index.adopt_from(file, [(other_id, here, 5)]) == [here.path]
    assert index.version > version
    assert index.tags_stamp(here.path) == 5
    rows = index.faces(here.path, hidden=True)
    assert len(rows) == 2 and not any(r.manual for r in rows)
    assert all(r.name == "" and r.rejected == () and not r.hidden for r in rows)
    assert {r.box for r in rows} == {BOX_A, BOX_B}
    assert index.avatar("Ann") is None
    db = sqlite3.connect(str(tmp_path / "mine" / "faces.sqlite"))
    stored = {bytes(b) for (b,) in db.execute("SELECT embedding FROM faces")}
    assert stored == {vector(1).tobytes(), vector(2).tobytes()}
    assert db.execute("SELECT name, size, mtime_ns, state FROM photos").fetchall() == [("a.jpg", 100, T, faceindex.OK)]
    assert [r[0] for r in db.execute("SELECT score FROM faces")] == [0.9, 0.9]
    db.close()
    # the other file is untouched and the attachment is gone: a second call works
    assert index.adopt_from(file, []) == []
    index.close()


def test_adopt_gives_new_ids_and_fills_only_gaps(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg", faces=[face(BOX_A, 1)]), e("b.jpg", faces=[face(BOX_B, 2)])])
    other = ids(file)
    index = faceindex.FaceIndex(tmp_path / "mine" / "faces.sqlite")
    a, b = info(lib / "a.jpg", 100, T + 123), info(lib / "b.jpg", 100, T + 123)
    index.put(a, [(face(BOX_B, 9), FaceTag(BOX_B, "Mine"))], 3)  # looked at here already
    index.put(info(lib / "b.jpg", 55, T), [], 0)  # a stale record of another file at that path
    taken = index.adopt_from(file, [(other[f"{THERE}/a.jpg"], a, 0), (other[f"{THERE}/b.jpg"], b, 0)])
    assert taken == [b.path]
    mine = index.faces(a.path)
    assert [(r.box, r.name) for r in mine] == [(BOX_B, "Mine")]  # untouched
    assert index.tags_stamp(a.path) == 3
    assert [r.box for r in index.faces(b.path)] == [BOX_B]
    assert index.files()[str(b.path)][:2] == (100, T + 123)
    new_ids = {r.id for r in index.faces(b.path)}
    assert new_ids and all(i is not None for i in new_ids)
    index.close()


def test_adopt_rolls_back_and_detaches_on_error(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg")])
    index = faceindex.FaceIndex(tmp_path / "mine" / "faces.sqlite")
    other_id = ids(file)[f"{THERE}/a.jpg"]
    good = info(lib / "a.jpg")
    broken = info(lib / "b.jpg", size=object())  # cannot be stored: fails after the first photo went in
    with pytest.raises(sqlite3.Error):
        index.adopt_from(file, [(other_id, good, 0), (other_id, broken, 0)])
    assert index.photo_count() == 0
    assert index.adopt_from(file, [(other_id, good, 0)]) == [good.path]  # nothing left attached
    index.close()


# ---- take_over --------------------------------------------------------------------------------
def test_take_over_puts_a_sidecar_name_on_the_right_face(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg", faces=[face(BOX_A, 1), face(BOX_B, 2)]), e("b.jpg", faces=[face(BOX_A, 3)])])
    a = make_photo(lib / "a.jpg")
    b = make_photo(lib / "b.jpg")
    facetags.save(a, [FaceTag(BOX_B, "Bea")])
    photos = [info(a), info(b)]
    result = compare(file, photos, lib)
    assert result.same == 2
    index = faceindex.FaceIndex(tmp_path / "mine" / "faces.sqlite")
    assert otherscan.take_over(index, file, result) == 2
    named = {r.box: r.name for r in index.faces(a)}
    assert named == {BOX_A: "", BOX_B: "Bea"}
    assert index.tags_stamp(a) == facetags.tags_mtime_ns(a) != 0
    assert index.tags_stamp(b) == 0
    assert index.people() == {"Bea": 1}
    index.close()


def test_take_over_forgets_a_photo_with_a_hand_drawn_frame(tmp_path, lib):
    file = make_other(tmp_path / "o", [e("a.jpg"), e("b.jpg")])
    a = make_photo(lib / "a.jpg")
    b = make_photo(lib / "b.jpg")
    facetags.save(a, [FaceTag((0.7, 0.7, 0.2, 0.2), "Drawn", manual=True)])
    result = compare(file, [info(a), info(b)], lib)
    index = faceindex.FaceIndex(tmp_path / "mine" / "faces.sqlite")
    assert otherscan.take_over(index, file, result) == 1
    assert index.tags_stamp(a) is None  # this computer looks at it itself
    assert index.tags_stamp(b) is not None
    index.close()


# ---- sentence ---------------------------------------------------------------------------------
def test_sentences():
    assert otherscan.sentence(otherscan.UNREACHABLE, "PC") == "PC cannot be reached. Is it switched on?"
    assert otherscan.sentence(otherscan.NONE, "PC") == "PC has not looked at any photos yet."
    assert otherscan.sentence(otherscan.VERSION, "PC") == "PC runs another version of Fotothiki. Update both to the same version first."
    assert otherscan.sentence(otherscan.BUSY, "PC") == "PC is looking at photos right now. Try again when it has finished or is paused."
    assert otherscan.sentence(otherscan.DAMAGED, "PC") == "The scan that came from PC could not be read. Try again."
    assert otherscan.sentence(otherscan.CANCELLED, "PC") == "Cancelled."


# ---- locate -----------------------------------------------------------------------------------
def test_locate_parses_the_answer():
    out = "home=/home/x\nfile=/home/x/.cache/fotothiki/faces.sqlite\nsize=1234\nwal=56\n"
    got = otherscan.locate(lambda script: out)
    assert got == otherscan.RemoteFiles("/home/x", "/home/x/.cache/fotothiki/faces.sqlite", 1234, 56)
    assert otherscan.locate(lambda s: "home=/home/x\n") == otherscan.RemoteFiles("/home/x", "")


@pytest.mark.skipif(sys.platform == "win32", reason="the script runs in the other computer's sh; this Windows has none")
def test_locate_script_runs_in_plain_sh(tmp_path):
    import subprocess

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "faces.sqlite").write_bytes(b"x" * 10)
    (cache / "faces.sqlite-wal").write_bytes(b"y" * 3)
    env = {"HOME": str(tmp_path / "home"), "FOTOTHIKI_CACHE_DIR": str(cache), "PATH": os.environ["PATH"]}
    out = subprocess.run(["sh", "-s"], input=otherscan._LOCATE_SCRIPT, capture_output=True, text=True, env=env).stdout
    assert otherscan.locate(lambda s: out) == otherscan.RemoteFiles(str(tmp_path / "home"), str(cache / "faces.sqlite"), 10, 3)
    (cache / "faces.sqlite-wal").unlink()
    env = {"HOME": str(tmp_path / "home"), "XDG_CACHE_HOME": str(tmp_path / "xdg"), "PATH": os.environ["PATH"]}
    (tmp_path / "xdg" / "fotothiki").mkdir(parents=True)
    (tmp_path / "xdg" / "fotothiki" / "faces.sqlite").write_bytes(b"zz")
    out = subprocess.run(["sh", "-s"], input=otherscan._LOCATE_SCRIPT, capture_output=True, text=True, env=env).stdout
    assert otherscan.locate(lambda s: out).size == 2


@pytest.mark.parametrize("out", ["", "nonsense\n", "home=relative\n", "home=/h\nfile=/h/f\nsize=abc\n",
                                 "home=/h\nhome=/i\n", "home=/h\nfile=/h/f\n"])
def test_locate_refuses_what_it_cannot_parse(out):
    with pytest.raises(OtherScanError) as err:
        otherscan.locate(lambda s: out)
    assert err.value.code == otherscan.DAMAGED


def test_locate_unreachable():
    def run(script):
        raise unison.UnisonError("unreachable", "no route")

    with pytest.raises(OtherScanError) as err:
        otherscan.locate(run)
    assert err.value.code == otherscan.UNREACHABLE


# ---- download ---------------------------------------------------------------------------------
class FakeRemote:
    """Stands in for the other computer: files by remote path, hashes computed from them."""

    def __init__(self, tmp: Path, files: dict[str, Path | None], home="/home/x"):
        self.files = files
        self.home = home
        self.hash_rounds: list[list[str]] = []
        self.fetches: list[str] = []

    def run(self, script):
        import hashlib

        if "hash=" in script:
            words = script.split("for f in ")[1].split("; do")[0].split()
            self.hash_rounds.append(words)
            return "".join(f"hash={hashlib.sha256(self.files[w].read_bytes()).hexdigest()}\n" for w in words)
        main = next(iter(self.files))
        wal = self.files.get(main + "-wal")
        out = f"home={self.home}\n"
        if self.files.get(main) is not None:
            out += f"file={main}\nsize={self.files[main].stat().st_size}\nwal={wal.stat().st_size if wal else 0}\n"
        return out

    def fetch(self, target, remote_file, dest, on_bytes=None, cancel=None):
        self.fetches.append(remote_file)
        data = self.files[remote_file].read_bytes()
        Path(dest).write_bytes(data)
        if on_bytes:
            on_bytes(len(data))


@pytest.fixture
def target():
    return sshsetup.SshTarget(host="pc", user="u", port=22)


def source(target, remote="~/Pictures/Lib"):
    return Source(name="PC", target=target, remote_library=remote, local_library=None)


def test_download_success(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    remote = FakeRemote(tmp_path, {"/home/x/.cache/fotothiki/faces.sqlite": original})
    progress = []
    file, library = otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch,
                                       on_progress=lambda d, t: progress.append((d, t)))
    assert file == tmp_path / "dl" / "faces.sqlite" and library == "/home/x/Pictures/Lib"
    assert file.read_bytes() == original.read_bytes()
    assert progress[-1] == (original.stat().st_size, original.stat().st_size)
    assert compare(file, [info(tmp_path / "lib" / "a.jpg")], tmp_path / "lib").same == 1


def test_download_absolute_and_bare_tilde_library(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    remote = FakeRemote(tmp_path, {"/h/f.sqlite": original}, home="/home/x")
    assert otherscan.download(source(target, "/srv/lib"), tmp_path / "d1", run=remote.run, fetch=remote.fetch)[1] == "/srv/lib"
    assert otherscan.download(source(target, "~"), tmp_path / "d2", run=remote.run, fetch=remote.fetch)[1] == "/home/x"


def test_download_without_a_file_is_none(tmp_path, target):
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": None})
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch)
    assert err.value.code == otherscan.NONE
    assert err.value.message == otherscan.sentence(otherscan.NONE, "PC")


def test_download_of_a_record_without_photos_is_none(tmp_path, target):
    empty = make_other(tmp_path / "o", [("bad.jpg", 1, T, [], False)])
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": empty})
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch)
    assert err.value.code == otherscan.NONE


def test_download_retries_once_when_the_file_changed_meanwhile(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    good = original.read_bytes()
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": original})
    # the copy the first fetch made differs from what the remote has once the hash is taken
    real_fetch = remote.fetch

    def fetch(target, remote_file, dest, on_bytes=None, cancel=None):
        real_fetch(target, remote_file, dest, on_bytes, cancel)
        if len(remote.fetches) == 1:
            Path(dest).write_bytes(good + b"\0")  # torn copy

    file, _ = otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=fetch)
    assert len(remote.fetches) == 2 and len(remote.hash_rounds) == 2
    assert file.read_bytes() == good


def test_download_is_busy_when_the_copy_differs_twice(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": original})
    real_fetch = remote.fetch

    def fetch(target, remote_file, dest, on_bytes=None, cancel=None):
        real_fetch(target, remote_file, dest, on_bytes, cancel)
        Path(dest).write_bytes(Path(dest).read_bytes() + b"\0")

    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=fetch)
    assert err.value.code == otherscan.BUSY
    assert err.value.message == otherscan.sentence(otherscan.BUSY, "PC")
    assert len(remote.fetches) == 2


def test_download_wrong_schema_is_version(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    db = sqlite3.connect(str(original))
    db.execute("UPDATE meta SET value = '999' WHERE key = 'schema'")
    db.commit()
    db.close()
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": original})
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch)
    assert err.value.code == otherscan.VERSION


def test_download_not_sqlite_is_damaged(tmp_path, target):
    junk = tmp_path / "junk"
    junk.write_bytes(b"this is not a database" * 100)
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": junk})
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch)
    assert err.value.code == otherscan.DAMAGED
    other = tmp_path / "other.sqlite"
    db = sqlite3.connect(str(other))
    db.execute("CREATE TABLE t (x)")
    db.commit()
    db.close()
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": other})
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl2", run=remote.run, fetch=remote.fetch)
    assert err.value.code == otherscan.DAMAGED


def test_download_applies_a_wal_and_leaves_one_plain_file(tmp_path, target):
    live = tmp_path / "live"
    live.mkdir()
    index = faceindex.FaceIndex(live / "faces.sqlite")
    index.put(info(PurePosixPath(THERE) / "a.jpg"), [(face(), None)], 0)  # still in the -wal: the app is running
    main, wal = live / "faces.sqlite", live / "faces.sqlite-wal"
    assert wal.stat().st_size > 0
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "faces.sqlite").write_bytes(main.read_bytes())
    (snapshot / "faces.sqlite-wal").write_bytes(wal.read_bytes())
    index.close()
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": snapshot / "faces.sqlite",
                                   "/h/faces.sqlite-wal": snapshot / "faces.sqlite-wal"})
    progress = []
    file, _ = otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch,
                                 on_progress=lambda d, t: progress.append((d, t)))
    assert remote.fetches == ["/h/faces.sqlite", "/h/faces.sqlite-wal"]
    assert sorted(p.name for p in file.parent.iterdir()) == ["faces.sqlite"]
    assert progress[-1][0] == progress[-1][1] == (snapshot / "faces.sqlite").stat().st_size + (snapshot / "faces.sqlite-wal").stat().st_size
    assert compare(file, [info(tmp_path / "lib" / "a.jpg")], tmp_path / "lib").same == 1


def test_download_cancelled(tmp_path, target):
    original = make_other(tmp_path / "o", [e("a.jpg")])
    remote = FakeRemote(tmp_path, {"/h/faces.sqlite": original})
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=remote.run, fetch=remote.fetch, cancel=cancel)
    assert err.value.code == otherscan.CANCELLED and err.value.message == "Cancelled."
    cancel.clear()
    real_fetch = remote.fetch

    def fetch(*args, **kwargs):
        real_fetch(*args, **kwargs)
        cancel.set()

    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl2", run=remote.run, fetch=fetch, cancel=cancel)
    assert err.value.code == otherscan.CANCELLED


def test_download_unreachable(tmp_path, target):
    def run(script):
        raise unison.UnisonError("unreachable", "no route")

    with pytest.raises(OtherScanError) as err:
        otherscan.download(source(target), tmp_path / "dl", run=run, fetch=lambda *a, **k: None)
    assert err.value.code == otherscan.UNREACHABLE
    assert err.value.message == otherscan.sentence(otherscan.UNREACHABLE, "PC")


# ---- fetch_file -------------------------------------------------------------------------------
def script(tmp_path: Path, name: str, body: str, py: str) -> str:
    """A stand-in for ssh: ``body`` is its shell script, ``py`` the same promise as Python for Windows."""
    return str(fake_program(tmp_path / name, sh="#!/bin/sh\n" + body, py=py))


def test_fetch_file_copies_and_reports_bytes(tmp_path, target):
    data = os.urandom(200_000)
    (tmp_path / "src.bin").write_bytes(data)
    ssh = script(tmp_path, "fake_ssh", f'cat "{tmp_path}/src.bin"\n',
                 f"import sys\nsys.stdout.buffer.write(open({str(tmp_path / 'src.bin')!r}, 'rb').read())\n")
    seen = []
    dest = tmp_path / "out.bin"
    otherscan.fetch_file(target, "/x", dest, on_bytes=seen.append, ssh_command=ssh)
    assert dest.read_bytes() == data
    assert seen == sorted(seen) and seen[-1] == len(data) and len(seen) >= 2


def test_fetch_file_passes_the_remote_file_quoted(tmp_path, target):
    ssh = script(tmp_path, "fake_ssh", f'for a in "$@"; do echo "$a"; done > "{tmp_path}/args"\n',
                 f"import sys\nopen({str(tmp_path / 'args')!r}, 'w').write(''.join(a + '\\n' for a in sys.argv[1:]))\n")
    otherscan.fetch_file(target, "/a b/faces.sqlite", tmp_path / "o", ssh_command=ssh)
    args = (tmp_path / "args").read_text().splitlines()
    assert args[-3:] == [target.destination, "cat", "'/a b/faces.sqlite'"]
    assert "-p" in args


def test_fetch_file_unreachable_and_damaged(tmp_path, target):
    dest = tmp_path / "out"
    for body, py, code in (("echo no route >&2\nexit 255\n", "import sys\nsys.stderr.write('no route\\n')\nsys.exit(255)\n",
                            otherscan.UNREACHABLE),
                           ("echo x\nexit 1\n", "import sys\nprint('x')\nsys.exit(1)\n", otherscan.DAMAGED)):
        ssh = script(tmp_path, "fake_ssh", body, py)
        with pytest.raises(OtherScanError) as err:
            otherscan.fetch_file(target, "/x", dest, ssh_command=ssh)
        assert err.value.code == code
        assert not dest.exists()
    with pytest.raises(OtherScanError) as err:
        otherscan.fetch_file(target, "/x", dest, ssh_command=str(tmp_path / "missing"))
    assert err.value.code == otherscan.UNREACHABLE


def test_fetch_file_cancel_kills_and_removes_the_partial_file(tmp_path, target):
    ssh = script(tmp_path, "fake_ssh", "while :; do echo xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; done\n",
                 "import sys\nwhile True:\n    sys.stdout.write('x' * 46 + '\\n')\n    sys.stdout.flush()\n")
    cancel = threading.Event()
    dest = tmp_path / "out"

    def on_bytes(total):
        if total > 200_000:
            cancel.set()

    with pytest.raises(OtherScanError) as err:
        otherscan.fetch_file(target, "/x", dest, on_bytes=on_bytes, cancel=cancel, ssh_command=ssh)
    assert err.value.code == otherscan.CANCELLED
    assert not dest.exists()
