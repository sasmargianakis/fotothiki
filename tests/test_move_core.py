import errno
import os
from pathlib import Path

import pytest

from fotothiki.core import move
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
    real = os.rename

    def rename(a, b):
        if not str(a).endswith(move.PART_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(a, b)

    monkeypatch.setattr(move.os, "rename", rename)


def test_to_another_drive_copies_then_removes(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo" * 1000)
    result = run(plan_move([photo], dst))
    assert result.moved and not photo.exists()
    assert (dst / "X.jpg").read_bytes() == b"photo" * 1000
    assert names(dst) == ["X.jpg"]  # no part file left


def test_a_failed_copy_leaves_the_photo_and_no_part_file(tmp_path, monkeypatch):
    cross_device(monkeypatch)
    src, dst = tmp_path / "a", tmp_path / "b"
    dst.mkdir()
    photo = touch(src / "X.jpg", b"photo")

    def broken_copy(a, b):
        Path(b).write_bytes(b"ph")  # short: the disk filled up
        return b

    monkeypatch.setattr(move.shutil, "copy2", broken_copy)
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
    result = run(plan_move([photo], dst))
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
    real = move.shutil.copy2

    def copy(a, b):
        if Path(a).parent.name == ".fotothiki":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(a, b)

    monkeypatch.setattr(move.shutil, "copy2", copy)
    result = run(plan_move([photo], dst))
    assert not result.moved and result.failed[0][1] == "its edits could not be moved: No space left on device"
    assert photo.read_bytes() == b"photo" * 100 and sidecar_path(photo).read_bytes() == b"{}"
    assert list(dst.iterdir()) == []  # no photo, no part file
    assert not any(p.name.endswith(move.PART_SUFFIX) for p in dst.rglob("*"))
