import errno
import os
import sys
from pathlib import Path

import pytest
from link_support import is_link, link_file

from fotothiki.core import move, noreplace
from fotothiki.core.move import Step, base_name, partners, plan_move, run, undo_steps
from fotothiki.core.sidecar import sidecar_path


def touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if not p.name.startswith("."))


@pytest.mark.parametrize("name, base", [
    ("A7300880.jpg", "A7300880"),
    ("A7300880_edited.jpg", "A7300880"),
    ("X_edited-1.jpg", "X_edited-1"),  # an original whose name has "_edited" inside, not a render
    ("_edited.jpg", "_edited"),
    ("DSC001.ARW", "DSC001"),
])
def test_base_name(name, base):
    assert base_name(Path(name)) == base


def test_partners_are_the_render_and_raw_jpeg_pair(tmp_path):
    for n in ("X.ARW", "X.JPG", "X_edited.jpg", "X-2.jpg", "Y.jpg", "X.txt", ".X.jpg"):
        touch(tmp_path / n)
    assert [p.name for p in partners(tmp_path / "X_edited.jpg")] == ["X.ARW", "X.JPG", "X_edited.jpg"]
    assert [p.name for p in partners(tmp_path / "Y.jpg")] == ["Y.jpg"]


def test_plan_takes_partners_once_and_skips_the_same_folder(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    for n in ("X.jpg", "X_edited.jpg", "Y.jpg"):
        touch(src / n)
    touch(dst / "Z.jpg")
    steps = plan_move([src / "X.jpg", src / "X_edited.jpg", src / "Y.jpg", dst / "Z.jpg"], dst)
    assert [(s.source.name, s.target) for s in steps] == [
        ("X.jpg", dst / "X.jpg"), ("X_edited.jpg", dst / "X_edited.jpg"), ("Y.jpg", dst / "Y.jpg")]


def test_a_name_clash_renames_the_whole_group(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    for n in ("X.jpg", "X_edited.jpg"):
        touch(src / n)
    touch(dst / "x_EDITED.JPG")  # taken, whatever the case (exFAT and macOS ignore it)
    touch(dst / "X-2.jpg")
    steps = plan_move([src / "X.jpg"], dst)
    assert [s.target.name for s in steps] == ["X-3.jpg", "X-3_edited.jpg"]


def test_two_groups_with_one_name_in_one_plan(tmp_path):
    touch(tmp_path / "a" / "IMG.jpg")
    touch(tmp_path / "b" / "IMG.jpg")
    steps = plan_move([tmp_path / "a" / "IMG.jpg", tmp_path / "b" / "IMG.jpg"], tmp_path / "c")
    assert [s.target.name for s in steps] == ["IMG.jpg", "IMG-2.jpg"]


def test_run_moves_files_and_sidecars(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")
    touch(sidecar_path(photo), b"{}")
    result = run(plan_move([photo], dst))
    assert [s.target for s in result.moved] == [dst / "X.jpg"] and not result.failed
    assert (dst / "X.jpg").read_bytes() == b"photo" and not photo.exists()
    assert sidecar_path(dst / "X.jpg").read_bytes() == b"{}"
    assert not (src / ".fotothiki").exists()  # emptied, so removed


def test_renamed_photo_takes_its_sidecar_under_the_new_name(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg")
    touch(sidecar_path(photo), b"{}")
    touch(dst / "X.jpg", b"other")
    result = run(plan_move([photo], dst))
    assert result.renamed == 1
    assert (dst / "X.jpg").read_bytes() == b"other"  # never overwritten
    assert sidecar_path(dst / "X-2.jpg").read_bytes() == b"{}"


def test_never_overwrites_a_file_that_appeared_after_planning(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg", b"mine")
    dst.mkdir()
    steps = plan_move([photo], dst)
    touch(dst / "X.jpg", b"theirs")
    result = run(steps)
    assert not result.moved and result.failed[0][0] == photo
    assert photo.read_bytes() == b"mine" and (dst / "X.jpg").read_bytes() == b"theirs"


def cross_device(monkeypatch):
    """Every rename or link of a file that is not a part file fails as it does between two drives."""
    real_move_new = noreplace.move_new

    def move_new(a, b, **kwargs):
        if not str(a).endswith(move.PART_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_move_new(a, b, **kwargs)

    monkeypatch.setattr(noreplace, "move_new", move_new)


def test_to_another_drive_copies_then_removes(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo" * 1000)
    result = run(plan_move([photo], dst))
    assert result.moved and not photo.exists()
    assert (dst / "X.jpg").read_bytes() == b"photo" * 1000
    assert names(dst) == ["X.jpg"]  # no part file left


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "file"])
@pytest.mark.parametrize("sidecar", [False, True])
def test_cross_drive_move_leaves_existing_part_names_alone(tmp_path, monkeypatch, kind, sidecar):
    cross_device(monkeypatch)
    photo = touch(tmp_path / "src" / "X.jpg", b"moving")
    touch(sidecar_path(photo), b"edits")
    dst = tmp_path / "dst"
    original = touch(dst / "other.jpg", b"original")
    target = dst / photo.name
    copied = sidecar_path(target) if sidecar else target
    old_part = copied.with_name(copied.name + move.PART_SUFFIX)
    old_part.parent.mkdir(exist_ok=True)
    if kind == "symlink":
        link_file(old_part, original)
    elif kind == "hardlink":
        old_part.hardlink_to(original)
    else:
        old_part.write_bytes(b"unfinished")

    result = run(plan_move([photo], dst))
    assert original.read_bytes() == b"original"
    if kind == "file":
        assert old_part.read_bytes() == b"unfinished"
    else:
        assert old_part.samefile(original) and is_link(old_part) == (kind == "symlink")
    assert result.moved and not result.failed and not photo.exists()
    assert not is_link(copied)
    assert target.read_bytes() == b"moving" and sidecar_path(target).read_bytes() == b"edits"
    assert list(dst.rglob("*" + move.PART_SUFFIX)) == [old_part]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot delete a file that is open, so nothing can replace the part during the copy")
def test_part_replaced_during_copy_is_neither_published_nor_removed(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    photo = touch(tmp_path / "src" / "X.jpg", b"moving")
    dst = tmp_path / "dst"
    original = touch(dst / "other.jpg", b"moving")
    real = move.shutil.copyfileobj

    def replace_part(fin, fout):
        real(fin, fout)
        part = Path(fout.name)
        part.unlink()
        part.symlink_to(original)

    monkeypatch.setattr(move.shutil, "copyfileobj", replace_part)
    result = run(plan_move([photo], dst))
    assert result.failed and not result.moved
    assert photo.read_bytes() == b"moving" and not (dst / photo.name).exists()
    link, = dst.glob("*" + move.PART_SUFFIX)
    assert link.is_symlink() and link.samefile(original)


def test_a_failed_copy_leaves_the_photo_and_no_part_file(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")

    def broken_copy(fin, fout):
        fout.write(b"ph")  # short: the disk filled up

    monkeypatch.setattr(move.shutil, "copyfileobj", broken_copy)
    result = run(plan_move([photo], dst))
    assert not result.moved and result.failed
    assert photo.read_bytes() == b"photo" and list(dst.iterdir()) == []


def test_cancel_stops_before_the_next_file(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photos = [touch(src / f"{n}.jpg") for n in "ABC"]
    seen = []
    result = run(plan_move(photos, dst), cancelled=lambda: len(seen) >= 2,
                 progress=lambda done, total: seen.append((done, total)))
    assert result.cancelled and len(result.moved) == 2 and seen == [(1, 3), (2, 3)]
    assert names(src) == ["C.jpg"]


@pytest.mark.parametrize("stop", ["cancel", "X.JPG", "X_edited.jpg.json"])
def test_interrupted_cross_drive_group_goes_back_with_its_edits(tmp_path, monkeypatch, stop):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    first = touch(src / "first.jpg")
    group = [touch(src / name, name.encode()) for name in ("X.ARW", "X.JPG", "X_edited.jpg")]
    for photo in group:
        touch(sidecar_path(photo), b"edits " + photo.read_bytes())
    real = move.shutil.copyfileobj

    def copy(fin, fout):
        if Path(fin.name).name == stop:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(fin, fout)

    monkeypatch.setattr(move.shutil, "copyfileobj", copy)
    seen = []
    result = run(plan_move([first, group[0]], dst), cancelled=lambda: stop == "cancel" and len(seen) == 2,
                 progress=lambda done, total: seen.append(done))
    assert result.cancelled == (stop == "cancel")
    assert bool(result.failed) == (stop != "cancel")
    assert result.moved == [Step(first, dst / first.name)] and not result.detached
    assert list(dst.iterdir()) == [dst / first.name]
    for photo in group:
        assert photo.read_bytes() == photo.name.encode()
        assert sidecar_path(photo).read_bytes() == b"edits " + photo.read_bytes()


def test_group_rollback_does_not_move_a_replacement_sidecar(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    raw = touch(src / "X.ARW")
    jpeg = touch(src / "X.JPG")
    touch(sidecar_path(raw), b"edits")
    new = sidecar_path(dst / raw.name)

    def interrupt(done, total):
        if done == 1:
            new.rename(tmp_path / "saved.json")
            touch(new, b"other edits")

    result = run(plan_move([raw], dst), cancelled=lambda: (tmp_path / "saved.json").exists(), progress=interrupt)
    assert result.cancelled and result.moved == [Step(raw, dst / raw.name)]
    assert result.retry == [jpeg] and new.read_bytes() == b"other edits"
    assert not sidecar_path(raw).exists()


def test_undo_puts_everything_back(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg", b"p")
    touch(src / "X_edited.jpg", b"r")
    touch(sidecar_path(photo), b"{}")
    touch(dst / "X.jpg", b"other")
    result = run(plan_move([photo], dst))
    back = run(undo_steps(result.moved))
    assert len(back.moved) == 2 and not back.failed
    assert names(src) == ["X.jpg", "X_edited.jpg"] and sidecar_path(photo).read_bytes() == b"{}"
    assert names(dst) == ["X.jpg"] and (dst / "X.jpg").read_bytes() == b"other"


def test_undo_steps_reverse_the_order():
    a, b = Step(Path("/s/1"), Path("/t/1")), Step(Path("/s/2"), Path("/t/2"))
    assert undo_steps([a, b]) == [Step(Path("/t/2"), Path("/s/2")), Step(Path("/t/1"), Path("/s/1"))]


# ---- a sidecar that cannot move: photo and edits stay together --------------------------------------------
def break_sidecar_move(monkeypatch, also_rollback=False):
    """Moving a ``.fotothiki`` file fails; with ``also_rollback`` putting a photo back fails too."""
    real = move._move_file

    def fake(source, target):
        if source.parent.name == ".fotothiki":
            raise PermissionError(errno.EACCES, "Permission denied", str(source))
        if also_rollback and target.parent.name == "a":
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        real(source, target)

    monkeypatch.setattr(move, "_move_file", fake)


def test_a_sidecar_that_cannot_move_puts_the_photo_back(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")
    touch(sidecar_path(photo), b"{}")
    break_sidecar_move(monkeypatch)
    result = run(plan_move([photo], dst))
    assert not result.moved and not result.detached
    assert result.failed == [(photo, "its edits could not be moved: Permission denied")]
    assert photo.read_bytes() == b"photo" and sidecar_path(photo).read_bytes() == b"{}"
    assert not (dst / "X.jpg").exists()


def test_a_sidecar_already_at_the_target_is_never_overwritten(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg", b"photo")
    touch(sidecar_path(photo), b"mine")
    touch(sidecar_path(dst / "X.jpg"), b"stale")
    result = run([Step(photo, dst / "X.jpg")])  # a plan would pick X-2; forced onto the name it is refused
    assert not result.moved and len(result.failed) == 1 and "edits" in result.failed[0][1]
    assert photo.exists() and not (dst / "X.jpg").exists()
    assert sidecar_path(photo).read_bytes() == b"mine" and sidecar_path(dst / "X.jpg").read_bytes() == b"stale"


def test_a_photo_that_cannot_go_back_is_detached_and_still_moved(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")
    touch(sidecar_path(photo), b"{}")
    break_sidecar_move(monkeypatch, also_rollback=True)
    result = run(plan_move([photo], dst))
    step = Step(photo, dst / "X.jpg")
    assert result.moved == [step] and not result.failed
    (d,) = result.detached
    assert d.step == step and d.sidecar == sidecar_path(photo) and d.why == "Permission denied"
    assert (dst / "X.jpg").exists() and sidecar_path(photo).read_bytes() == b"{}"
    monkeypatch.undo()  # the folder is writable again: Undo reunites them
    back = run(undo_steps(result.moved))
    assert back.moved and not back.failed and not back.detached
    assert photo.read_bytes() == b"photo" and sidecar_path(photo).read_bytes() == b"{}"


def test_undo_after_a_partial_failure_restores_only_what_moved(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    good = touch(src / "G.jpg", b"g")
    bad = touch(src / "B.jpg", b"b")
    touch(sidecar_path(good), b"good")
    touch(sidecar_path(bad), b"bad")
    real = move._move_file

    def fake(source, target):
        if source.name == "B.jpg.json":
            raise PermissionError(errno.EACCES, "Permission denied", str(source))
        real(source, target)

    monkeypatch.setattr(move, "_move_file", fake)
    result = run(plan_move([bad, good], dst))
    assert [s.source for s in result.moved] == [good] and [p for p, _ in result.failed] == [bad]
    assert names(dst) == ["G.jpg"] and sidecar_path(dst / "G.jpg").read_bytes() == b"good"
    assert sidecar_path(bad).read_bytes() == b"bad" and bad.exists()
    back = run(undo_steps(result.moved))
    assert len(back.moved) == 1 and not back.failed
    assert names(src) == ["B.jpg", "G.jpg"] and sidecar_path(good).read_bytes() == b"good"
    assert names(dst) == []


def test_to_another_drive_a_sidecar_failure_keeps_photo_and_edits_together(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo" * 100)
    touch(sidecar_path(photo), b"{}")
    real = move.shutil.copyfileobj

    def copy(a, b):
        if Path(a.name).parent.name == ".fotothiki":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(a, b)

    monkeypatch.setattr(move.shutil, "copyfileobj", copy)
    result = run(plan_move([photo], dst))
    assert not result.moved and result.failed[0][1] == "its edits could not be moved: No space left on device"
    assert photo.read_bytes() == b"photo" * 100 and sidecar_path(photo).read_bytes() == b"{}"
    assert list(dst.iterdir()) == []  # no photo, no part file
    assert not any(p.name.endswith(move.PART_SUFFIX) for p in dst.rglob("*"))


# ---- review #42: settings left at the destination are never adopted -------------------------------------------
def test_a_photo_without_edits_does_not_inherit_a_stray_sidecar(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg", b"photo")  # no edits of its own
    touch(sidecar_path(dst / "X.jpg"), b'{"version": 1, "tags": ["not mine"]}')  # left by a Trash that failed
    result = run(plan_move([photo], dst))
    assert [s.target.name for s in result.moved] == ["X-2.jpg"]  # the name is taken as a pair
    assert not sidecar_path(dst / "X-2.jpg").exists()
    assert sidecar_path(dst / "X.jpg").exists()


@pytest.mark.parametrize("when", ["before", "during"])
def test_undo_refuses_a_stray_sidecar_at_the_original_name(tmp_path, monkeypatch, when):
    photo = touch(tmp_path / "a/X.jpg", b"mine")
    dst = tmp_path / "b"
    dst.mkdir()
    moved = run(plan_move([photo], dst)).moved
    edits = sidecar_path(photo)
    real = move._move_file

    def arrive(source, target):
        real(source, target)
        if target == photo:
            touch(edits, b"other")

    if when == "before":
        touch(edits, b"other")
    else:
        monkeypatch.setattr(move, "_move_file", arrive)
    back = run(undo_steps(moved))
    assert back.failed and not back.moved
    assert edits.read_bytes() == b"other" and not photo.exists()
    assert (dst / photo.name).read_bytes() == b"mine"


@pytest.mark.parametrize("change", ["rewrite", "replace", "link", "during_move"])
def test_detached_undo_refuses_changed_edits(tmp_path, monkeypatch, change):
    photo = touch(tmp_path / "a/X.jpg", b"mine")
    edits = touch(sidecar_path(photo), b"first")
    dst = tmp_path / "b"
    dst.mkdir()
    with monkeypatch.context() as patch:
        break_sidecar_move(patch, also_rollback=True)
        if change == "during_move":
            def changed(source, target):
                edits.write_bytes(b"other edits")
                raise OSError("edits changed")

            patch.setattr(move, "_move_sidecar", changed)
        result = run(plan_move([photo], dst))
    assert result.detached
    steps = undo_steps(result.moved)
    stamp = edits.stat().st_mtime_ns
    if change == "link":
        edits.rename(tmp_path / "other.json")
        link_file(edits, tmp_path / "other.json")
    elif change == "replace":
        touch(tmp_path / "other.json", b"first").replace(edits)
    elif change == "rewrite":
        edits.write_bytes(b"other")
    expected = edits.read_bytes()
    os.utime(edits, ns=(stamp, stamp))
    back = run(steps)
    assert back.failed and not back.moved and not photo.exists()
    assert (dst / photo.name).read_bytes() == b"mine"
    assert edits.read_bytes() == expected


def test_a_forced_move_onto_a_stray_sidecar_is_refused(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    photo = touch(src / "X.jpg", b"photo")
    touch(sidecar_path(dst / "X.jpg"), b"stray")
    result = run([Step(photo, dst / "X.jpg")])
    assert not result.moved and result.failed[0][0] == photo
    assert photo.exists() and not (dst / "X.jpg").exists()


# ---- review #23: the destination is never replaced, also when it appears during the move ----------------------
def test_a_file_that_appears_while_the_photo_is_renamed_is_not_replaced(tmp_path, monkeypatch):
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"mine")
    steps = plan_move([photo], dst)
    real = noreplace.move_new

    def late(a, b, **kwargs):  # the other writer wins the race after the existence check
        touch(Path(b), b"theirs")
        return real(a, b, **kwargs)

    monkeypatch.setattr(noreplace, "move_new", late)
    result = run(steps)
    assert not result.moved and photo.read_bytes() == b"mine" and (dst / "X.jpg").read_bytes() == b"theirs"


def test_a_file_that_appears_during_a_long_copy_is_not_replaced(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"mine" * 100)
    steps = plan_move([photo], dst)
    real = move.shutil.copyfileobj

    def slow(a, b):
        out = real(a, b)
        touch(dst / "X.jpg", b"theirs")  # arrives while the big file is being copied
        return out

    monkeypatch.setattr(move.shutil, "copyfileobj", slow)
    result = run(steps)
    assert not result.moved and photo.read_bytes() == b"mine" * 100
    assert (dst / "X.jpg").read_bytes() == b"theirs" and names(dst) == ["X.jpg"]


# ---- review #8: a source that changed during the copy is kept ---------------------------------------------------
def test_a_sidecar_saved_during_the_copy_is_not_lost(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")
    old = sidecar_path(photo)
    touch(old, b'{"edits": {"a": 1}}')
    real = move.shutil.copyfileobj

    def save():  # the editor saves, same length, between copy and removal
        tmp = old.with_name("new.tmp")
        tmp.write_bytes(b'{"edits": {"a": 2}}')
        os.replace(tmp, old)

    def copy(a, b):
        out = real(a, b)
        if Path(a.name).parent.name == ".fotothiki":
            save()
        return out

    if sys.platform == "win32":  # the file being copied is open, and Windows does not let a save replace it
        real_stat = move.shutil.copystat

        def copy_stat(a, b):  # called once the copy is closed
            real_stat(a, b)
            if Path(a).parent.name == ".fotothiki":
                save()

        monkeypatch.setattr(move.shutil, "copystat", copy_stat)
    else:
        monkeypatch.setattr(move.shutil, "copyfileobj", copy)
    result = run(plan_move([photo], dst))
    assert not result.moved and "changed" in result.failed[0][1]
    assert old.read_bytes() == b'{"edits": {"a": 2}}'  # the newer one is still there
    assert photo.read_bytes() == b"photo" and not (dst / "X.jpg").exists()
    assert not sidecar_path(dst / "X.jpg").exists()  # no older copy left over
    assert not any(p.name.endswith(move.PART_SUFFIX) for p in dst.rglob("*"))


def test_a_source_saved_after_the_copy_is_placed_is_kept(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")
    real = move.publish_new
    state = {}

    def publish(tmp, final):
        real(tmp, final)
        if tmp.name.endswith(move.PART_SUFFIX) and not state:
            state["done"] = True
            touch(photo, b"PHOTO")  # same length, saved in the last instant

    monkeypatch.setattr(move, "publish_new", publish)
    result = run(plan_move([photo], dst))
    assert not result.moved and photo.read_bytes() == b"PHOTO" and not (dst / "X.jpg").exists()
