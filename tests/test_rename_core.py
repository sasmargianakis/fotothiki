"""Renaming a photo: the plan (partners, sidecars), the problems, case-only changes, rollback."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fotothiki.core import noreplace, rename
from fotothiki.core.sidecar import sidecar_path


def touch(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_bytes(name.encode())


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_file())


def test_plan_covers_partners_each_with_its_own_ending(tmp_path):
    touch(tmp_path, "X.JPG", "X_edited.jpg", "X.ARW", "Y.JPG", "Xylo.jpg")
    steps = rename.plan_rename(tmp_path / "X_edited.jpg", "Kayak")
    assert {(s.source.name, s.target.name) for s in steps} == {
        ("X.ARW", "Kayak.ARW"), ("X.JPG", "Kayak.JPG"), ("X_edited.jpg", "Kayak_edited.jpg")}


def test_run_renames_photos_and_sidecars_and_undo_puts_them_back(tmp_path):
    touch(tmp_path, "X.JPG", "X_edited.jpg")
    (tmp_path / ".fotothiki").mkdir()
    sidecar_path(tmp_path / "X.JPG").write_text('{"a": 1}')
    steps = rename.plan_rename(tmp_path / "X.JPG", "Kayak")
    rename.run(steps)
    assert listing(tmp_path) == ["Kayak.JPG", "Kayak_edited.jpg"]
    assert sorted(p.name for p in (tmp_path / ".fotothiki").iterdir()) == ["Kayak.JPG.json"]
    assert (tmp_path / ".fotothiki" / "Kayak.JPG.json").read_text() == '{"a": 1}'
    from fotothiki.core.move import undo_steps
    rename.run(undo_steps(steps))
    assert listing(tmp_path) == ["X.JPG", "X_edited.jpg"]
    assert sidecar_path(tmp_path / "X.JPG").is_file()


def test_problems(tmp_path):
    touch(tmp_path, "X.JPG", "X_edited.jpg", "Taken.JPG", "Other_edited.jpg", "Hello.jpg")
    photo = tmp_path / "X_edited.jpg"
    assert rename.problem(photo, "") != ""
    assert rename.problem(photo, "   ") != ""
    assert rename.problem(photo, "X") != ""          # unchanged
    assert "/" in rename.problem(photo, "a/b")
    assert rename.problem(photo, "a\0b") != ""
    assert rename.problem(photo, ".hidden") != ""
    assert rename.problem(photo, "Pic_edited") != ""
    assert rename.problem(photo, "Fine name") == ""


def test_a_taken_name_is_named_in_the_sentence(tmp_path):
    touch(tmp_path, "X.JPG", "X_edited.jpg", "Taken_edited.jpg", "Hello.JPG")
    assert rename.problem(tmp_path / "X.JPG", "Taken") == "Taken_edited.jpg is already in this folder."
    assert rename.problem(tmp_path / "X.JPG", "Hello") == "Hello.JPG is already in this folder."


def test_characters_a_folder_name_refuses_are_refused(tmp_path):
    """The photo drive is exFAT: the names follow the folder-name rule on every platform."""
    touch(tmp_path, "X.JPG")
    assert rename.problem(tmp_path / "X.JPG", "a:b") == "A name cannot contain :."
    assert rename.problem(tmp_path / "X.JPG", "why?") == "A name cannot contain ?."
    assert rename.problem(tmp_path / "X.JPG", "a/b") == "A name cannot contain /."
    assert rename.problem(tmp_path / "X.JPG", "tab\there") == "A name cannot contain control characters."


def test_case_only_change_is_allowed_and_works(tmp_path):
    touch(tmp_path, "kayak.JPG", "kayak_edited.jpg")
    assert rename.problem(tmp_path / "kayak.JPG", "Kayak") == ""
    rename.run(rename.plan_rename(tmp_path / "kayak.JPG", "Kayak"))
    assert listing(tmp_path) == ["Kayak.JPG", "Kayak_edited.jpg"]


def test_case_only_change_on_a_case_insensitive_file_system(tmp_path, monkeypatch):
    """Simulate one: lexists and samefile see 'Kayak.JPG' as the existing 'kayak.JPG'."""
    touch(tmp_path, "kayak.JPG")
    real_lexists, real_samefile, real_rename = os.path.lexists, os.path.samefile, os.rename

    def actual(p):
        """The existing file whose name matches ``p`` ignoring case, else None."""
        p = Path(p)
        if not p.parent.is_dir():
            return None
        for q in p.parent.iterdir():
            if q.name.lower() == p.name.lower():
                return q
        return None

    monkeypatch.setattr(os.path, "lexists", lambda p: actual(p) is not None)
    monkeypatch.setattr(os.path, "samefile", lambda a, b: actual(a) is not None and actual(a) == actual(b))
    calls = []

    inside_new = []  # on Windows move_new renames by itself: that is the one call fake_new has noted already

    def fake_rename(a, b):
        if not inside_new:
            calls.append((Path(a).name, Path(b).name))
        real_rename(a, b)

    real_new = noreplace.move_new

    def fake_new(a, b, **kwargs):  # the final name is given without ever replacing, never a plain rename
        calls.append((Path(a).name, Path(b).name))
        inside_new.append(1)
        try:
            return real_new(a, b, **kwargs)
        finally:
            inside_new.pop()

    monkeypatch.setattr(os, "rename", fake_rename)
    monkeypatch.setattr(noreplace, "move_new", fake_new)
    step = rename.plan_rename(tmp_path / "kayak.JPG", "Kayak")
    assert rename.problem(tmp_path / "kayak.JPG", "Kayak") == ""
    rename.run(step)
    assert listing(tmp_path) == ["Kayak.JPG"]
    assert len(calls) == 2 and calls[0][1] != "Kayak.JPG"  # via a temporary name


def test_nothing_is_overwritten(tmp_path):
    touch(tmp_path, "X.JPG", "Z.JPG")
    steps = rename.plan_rename(tmp_path / "X.JPG", "Z")
    with pytest.raises(FileExistsError):
        rename.run(steps)
    assert (tmp_path / "Z.JPG").read_bytes() == b"Z.JPG"
    assert (tmp_path / "X.JPG").read_bytes() == b"X.JPG"


def test_a_failure_in_the_middle_rolls_back(tmp_path):
    touch(tmp_path, "X.ARW", "X.JPG", "X_edited.jpg")
    steps = rename.plan_rename(tmp_path / "X.JPG", "K")
    touch(tmp_path, "K_edited.jpg")  # appears after the plan: the third step must fail
    with pytest.raises(FileExistsError):
        rename.run(steps)
    assert listing(tmp_path) == ["K_edited.jpg", "X.ARW", "X.JPG", "X_edited.jpg"]
    assert (tmp_path / "K_edited.jpg").read_bytes() == b"K_edited.jpg"


def test_a_failing_sidecar_rolls_the_photo_back(tmp_path):
    touch(tmp_path, "X.JPG")
    (tmp_path / ".fotothiki").mkdir()
    sidecar_path(tmp_path / "X.JPG").write_text("{}")
    (tmp_path / ".fotothiki" / "K.JPG.json").write_text("other")
    steps = rename.plan_rename(tmp_path / "X.JPG", "K")
    with pytest.raises(FileExistsError):
        rename.run(steps)
    assert listing(tmp_path) == ["X.JPG"]
    assert (tmp_path / ".fotothiki" / "K.JPG.json").read_text() == "other"
    assert sidecar_path(tmp_path / "X.JPG").read_text() == "{}"


def test_a_stray_sidecar_at_the_new_name_is_a_problem_and_never_adopted(tmp_path):
    from fotothiki.core.sidecar import sidecar_path

    touch(tmp_path, "x.jpg")
    stray = sidecar_path(tmp_path / "y.jpg")
    stray.parent.mkdir()
    stray.write_text('{"version": 1, "tags": ["not mine"]}')
    assert "already in this folder" in rename.problem(tmp_path / "x.jpg", "y")
    with pytest.raises(FileExistsError):
        rename.run(rename.plan_rename(tmp_path / "x.jpg", "y"))
    assert (tmp_path / "x.jpg").exists() and not (tmp_path / "y.jpg").exists()
    assert stray.read_text() == '{"version": 1, "tags": ["not mine"]}'


def test_a_file_that_appears_before_the_rename_is_not_replaced(tmp_path, monkeypatch):
    touch(tmp_path, "x.jpg")
    steps = rename.plan_rename(tmp_path / "x.jpg", "y")
    real = noreplace.move_new

    def late(a, b, **kwargs):
        (tmp_path / "y.jpg").write_bytes(b"theirs")  # created after the check, before the final name is given
        return real(a, b, **kwargs)

    monkeypatch.setattr(noreplace, "move_new", late)
    with pytest.raises(FileExistsError):
        rename.run(steps)
    assert (tmp_path / "y.jpg").read_bytes() == b"theirs" and (tmp_path / "x.jpg").exists()
