"""Moving photos to another folder. No Qt in this module.

A move never changes a file's contents, only its folder (and, on a name clash, its name). Each photo takes
along the files that belong to it:

- its partners: files in the same folder with the same base name, where the base name is the name without
  the extension and without a trailing ``_edited`` (Lightroom's rendered copy, ``X_edited.jpg`` next to
  ``X.jpg``), so a RAW + JPEG pair or a photo and its render always move together;
- the edit sidecar of each of those files (``.fotothiki/<name>.json``). That one JSON file also holds the
  photo's named faces and its tags, so they travel with it. (The app's people and tag indexes are keyed by
  photo path; the callers relink them from ``MoveResult.moved``, minus ``detached``.)

A photo and its sidecar are never left apart without saying so. If the sidecar cannot move (or a sidecar
with that name already sits at the target, which is never overwritten), the photo is moved back and the step
is recorded in ``failed``: photo and edits stay together at the source. Only when putting the photo back
fails too is the step recorded in ``detached`` (the photo is at its target, the edits file where it was); it
still counts in ``moved``, so Undo brings the photo back to its edits. A photo without a sidecar is normal.

Nothing is ever overwritten. When a name is taken in the target folder the whole group gets ``-2`` (``-3``,
…) after its base name, so ``X.jpg`` and ``X_edited.jpg`` become ``X-2.jpg`` and ``X-2_edited.jpg`` and stay
partners. Within one drive a file is renamed; to another drive it is copied to a temporary name in the
target folder, checked by size, renamed into place, and only then removed from where it was. A file that
fails stays where it was.
"""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .library import is_image
from .sidecar import sidecar_path

EDITED_SUFFIX = "_edited"
PART_SUFFIX = ".fotothiki-part"  # a file being copied to another drive, until it is complete


@dataclass(frozen=True)
class Step:
    """One photo file to move, ``source`` to ``target`` (the full new path)."""

    source: Path
    target: Path


@dataclass(frozen=True)
class Detached:
    """A photo that moved while its edits could not, and could not be put back: ``step.target`` has the
    photo, ``sidecar`` is where its edits file still is."""

    step: Step
    sidecar: Path
    why: str


@dataclass
class MoveResult:
    moved: list[Step] = field(default_factory=list)  # what really moved (detached ones included)
    failed: list[tuple[Path, str]] = field(default_factory=list)  # (source, why); still at the source
    detached: list[Detached] = field(default_factory=list)  # moved, but without their edits
    cancelled: bool = False

    @property
    def renamed(self) -> int:
        return sum(1 for s in self.moved if s.source.name != s.target.name)


def base_name(path: Path) -> str:
    """The name a photo's partners share: no extension and no trailing ``_edited``."""
    stem = path.stem
    if stem.endswith(EDITED_SUFFIX) and len(stem) > len(EDITED_SUFFIX):
        stem = stem[: -len(EDITED_SUFFIX)]
    return stem


def _renamed(path: Path, base: str, new_base: str) -> str:
    """``path``'s name with its base name replaced (``X_edited.jpg`` with X → X-2 is ``X-2_edited.jpg``)."""
    return new_base + path.name[len(base):]


def partners(photo: Path) -> list[Path]:
    """``photo`` and the photos in its folder that share its base name, sorted by name."""
    photo = Path(photo)
    base = base_name(photo)
    found = {photo}
    try:
        with os.scandir(photo.parent) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                path = Path(entry.path)
                if is_image(path) and base_name(path) == base and entry.is_file():
                    found.add(path)
    except OSError:
        pass
    return sorted(found, key=lambda p: p.name)


def plan_move(photos: list[Path], folder: Path) -> list[Step]:
    """The steps that move ``photos`` (with their partners) into ``folder``. Photos already in ``folder`` are
    left out. Each group keeps its base name unless one of its names is taken there (or by an earlier group of
    this plan); then the group gets the first free ``-2``, ``-3``, …"""
    folder = Path(folder)
    try:
        taken = {entry.name.lower() for entry in os.scandir(folder)}
    except OSError:
        taken = set()
    seen: set[Path] = set()
    steps: list[Step] = []
    for photo in photos:
        photo = Path(photo)
        if photo in seen or photo.parent == folder:
            continue
        group = [p for p in partners(photo) if p not in seen]
        seen.update(group)
        if not group:
            continue
        base = base_name(photo)
        new_base, n = base, 1
        while any(_renamed(p, base, new_base).lower() in taken for p in group):
            n += 1
            new_base = f"{base}-{n}"
        for p in group:
            name = _renamed(p, base, new_base)
            taken.add(name.lower())
            steps.append(Step(p, folder / name))
    return steps


def _move_file(source: Path, target: Path) -> None:
    """Move one file without ever overwriting: rename on the same drive, else copy, check, then remove."""
    if target.exists():
        raise FileExistsError(errno.EEXIST, "a file with that name is already there", str(target))
    try:
        os.rename(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    part = target.with_name(target.name + PART_SUFFIX)
    try:
        shutil.copy2(source, part)
        if part.stat().st_size != source.stat().st_size:
            raise OSError(errno.EIO, "the copy is not complete", str(part))
        if target.exists():
            raise FileExistsError(errno.EEXIST, "a file with that name is already there", str(target))
        os.rename(part, target)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    os.unlink(source)


def _move_sidecar(source: Path, target: Path) -> None:
    """Move ``source``'s sidecar to go with ``target``. No sidecar is fine; a failure raises OSError."""
    old = sidecar_path(source)
    if not old.is_file():
        return
    new = sidecar_path(target)
    made = not new.parent.exists()
    new.parent.mkdir(exist_ok=True)
    try:
        _move_file(old, new)  # never overwrites a sidecar already there
    except OSError:
        if made:
            try:
                new.parent.rmdir()  # do not leave an empty .fotothiki behind
            except OSError:
                pass
        raise
    try:
        old.parent.rmdir()  # the .fotothiki folder, once nothing is left in it
    except OSError:
        pass


def _why(exc: OSError) -> str:
    return exc.strerror or str(exc)


def run(steps: list[Step], cancelled: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None) -> MoveResult:
    """Carry out ``steps`` in order. ``cancelled`` is asked before each file; ``progress(done, total)`` is
    called after each."""
    result = MoveResult()
    total = len(steps)
    for i, step in enumerate(steps):
        if cancelled is not None and cancelled():
            result.cancelled = True
            break
        try:
            _move_file(step.source, step.target)
        except OSError as exc:
            result.failed.append((step.source, _why(exc)))
        else:
            try:
                _move_sidecar(step.source, step.target)
            except OSError as exc:
                why = _why(exc)
                try:
                    _move_file(step.target, step.source)  # put the photo back with its edits
                except OSError:
                    result.moved.append(step)
                    result.detached.append(Detached(step, sidecar_path(step.source), why))
                else:
                    result.failed.append((step.source, f"its edits could not be moved: {why}"))
            else:
                result.moved.append(step)
        if progress is not None:
            progress(i + 1, total)
    return result


def undo_steps(moved: list[Step]) -> list[Step]:
    """The steps that put ``moved`` back where it came from."""
    return [Step(s.target, s.source) for s in reversed(moved)]
