"""Renaming one photo. No Qt in this module.

The new name replaces the photo's *base name* (see ``move.base_name``) in every file that belongs to it: the
photo itself and its partners in the same folder (``X.JPG`` + ``X_edited.jpg``, ``DSC1.ARW`` + ``DSC1.JPG``),
each keeping its own ending, plus each file's edit sidecar (``.fotothiki/<name>.json``). Contents never change.

Nothing is ever overwritten: a name that is taken (by a file that is not the one being renamed) is a problem
before anything starts, and is checked again right before each rename. When a file in the middle fails, the
ones already renamed are put back. A name that differs from the old one only in letter case goes through a
temporary name, so it works on case-insensitive file systems as well.

The thumbnail cache is keyed by path, so the renamed photo's thumbnail is simply made again.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

from .folders import BAD_CHARS
from .move import EDITED_SUFFIX, Step, _renamed, base_name, partners
from .sidecar import sidecar_path

TMP_SUFFIX = ".fotothiki-rename"


def plan_rename(photo: Path, new_base: str) -> list[Step]:
    """The steps that give ``photo`` and its partners ``new_base`` as their base name, sorted by name."""
    photo = Path(photo)
    base = base_name(photo)
    new_base = new_base.strip()
    return [Step(p, p.with_name(_renamed(p, base, new_base))) for p in partners(photo)]


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _taken(step: Step) -> bool:
    """True when ``step``'s target exists and is some other file than its source."""
    return os.path.lexists(step.target) and not _same_file(step.source, step.target)


def problem(photo: Path, new_base: str) -> str:
    """Why ``new_base`` will not do as the photo's new name, as a sentence ("" when it will)."""
    photo = Path(photo)
    name = new_base.strip()
    if not name:
        return "Type a name."
    if name == base_name(photo):
        return "That is already its name."
    # the same characters as a folder name refuses: exFAT (the photo drive) and Windows cannot hold them
    bad = sorted(set(name) & BAD_CHARS)
    if bad or any(ord(c) < 32 for c in name):
        shown = " ".join(bad) if bad else "control characters"
        return f"A name cannot contain {shown}."
    if name.startswith("."):
        return "A name cannot start with a dot."
    if name.endswith(EDITED_SUFFIX):
        return f"A name cannot end in {EDITED_SUFFIX}."
    for step in plan_rename(photo, name):
        if len(step.target.name.encode("utf-8")) > 255:
            return "That name is too long."
        if _taken(step):
            return f"{step.target.name} is already in this folder."
    return ""


def run(steps: list[Step]) -> list[Step]:
    """Rename the photos of ``steps`` and their sidecars. All of it or nothing: when a file fails the ones
    already renamed are put back and the ``OSError`` is raised. Returns ``steps`` when everything went."""
    done: list[tuple[Path, Path]] = []
    try:
        for step in steps:
            _rename_one(step.source, step.target)
            done.append((step.source, step.target))
            old = sidecar_path(step.source)
            if old.is_file():
                new = sidecar_path(step.target)
                _rename_one(old, new)
                done.append((old, new))
    except BaseException:
        for source, target in reversed(done):
            try:
                _rename_one(target, source)
            except OSError:
                pass  # cannot do more; the rest is still put back
        raise
    return list(steps)


def _rename_one(source: Path, target: Path) -> None:
    """Rename without overwriting: refuse when ``target`` exists, unless it is ``source`` itself under another
    letter case (then via a temporary name)."""
    if os.path.lexists(target):
        if not _same_file(source, target) or source.name == target.name:
            raise FileExistsError(errno.EEXIST, "a file with that name is already there", str(target))
        temp = source.with_name(source.name + TMP_SUFFIX)
        n = 1
        while os.path.lexists(temp):
            n += 1
            temp = source.with_name(f"{source.name}{TMP_SUFFIX}{n}")
        os.rename(source, temp)
        try:
            os.rename(temp, target)
        except BaseException:
            os.rename(temp, source)
            raise
        return
    os.rename(source, target)
