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
partners. Within one drive a file is given its new name without ever replacing a file that appeared there in
the meantime (``publish_new``); to another drive it is copied to a temporary name in the target folder, checked
by size, checked that the source did not change meanwhile, put into place the same way, and only then removed
from where it was. A file that fails stays where it was. A name is also taken when only its edits file is
already there (a leftover of an earlier Trash): the photo would inherit settings that are not its own.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path
from typing import Callable

from . import noreplace
from .library import is_image
from .sidecar import SIDECAR_DIR, sidecar_path
from . import fsutil

EDITED_SUFFIX = "_edited"
PART_SUFFIX = ".fotothiki-part"  # a file being copied to another drive, until it is complete


_Edits = tuple[int, int, bytes]  # device, inode and content of a detached sidecar


@dataclass(frozen=True)
class Step:
    """One photo file to move, ``source`` to ``target`` (the full new path)."""

    source: Path
    target: Path
    adopt: _Edits | None = field(default=None, compare=False)  # Undo may reunite only these edits
    left_edits: _Edits | None = field(default=None, compare=False)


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
    retry: list[Path] = field(default_factory=list)  # partners left behind if rollback itself failed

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
    try:  # an edits file with no photo (left by a Trash that could not take it) takes its photo name too
        taken |= {entry.name[: -len(".json")].lower() for entry in os.scandir(folder / SIDECAR_DIR)
                  if entry.name.endswith(".json")}
    except OSError:
        pass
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


_COMPARE_MAX = 1 << 20  # a file up to this size is compared byte for byte after a copy (edits files are far smaller)


def publish_new(tmp: Path, final: Path) -> None:
    """Give the finished file ``tmp`` the name ``final``, never replacing what is there: FileExistsError when
    the name is taken, whatever its spelling (a name a case-insensitive or normalising drive counts as the same
    is taken too). ``tmp`` is gone afterwards. The work is ``noreplace.move_new`` (a rename the system itself
    refuses over an existing name, else a hard link and an unlink, and only on a drive with neither a last look
    and a rename). EXDEV (another drive) and other errors are raised as they are."""
    if not noreplace.move_new(tmp, final):
        raise FileExistsError(errno.EEXIST, "a file with that name is already there", str(final))


def _snapshot(path: Path) -> tuple[int, int, int]:
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns, st.st_ino


def _same_bytes(a: Path, b: Path) -> bool:
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            x, y = fa.read(1 << 16), fb.read(1 << 16)
            if x != y:
                return False
            if not x:
                return True


def _check_source(source: Path, before: tuple[int, int, int], copy: Path) -> None:
    """The copy is only good while ``source`` is still the file that was copied: same size, date and file,
    and for a small file the same bytes (a saved sidecar of the same length is a different file). Raises
    OSError(EBUSY) otherwise, so the source (the newer one) is kept."""
    try:
        now = _snapshot(source)
        if now != before or (now[0] <= _COMPARE_MAX and not _same_bytes(source, copy)):
            raise OSError(errno.EBUSY, "it changed while it was being copied", str(source))
    except FileNotFoundError:
        raise OSError(errno.EBUSY, "it went away while it was being copied", str(source)) from None


def _move_file(source: Path, target: Path) -> None:
    """Move one file without ever overwriting: rename on the same drive, else copy, check, then remove."""
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "a file with that name is already there", str(target))
    try:
        publish_new(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    before = _snapshot(source)
    # Never open a pre-existing part file for writing: it may be a link to another original.
    fout = tempfile.NamedTemporaryFile(mode="wb", dir=target.parent, prefix=".", suffix=PART_SUFFIX, delete=False)
    part = Path(fout.name)
    owned = None
    published = False
    try:
        with fout:
            owned = os.fstat(fout.fileno())
            with source.open("rb") as fin:
                shutil.copyfileobj(fin, fout)
        current = part.lstat()
        if not os.path.samestat(owned, current):
            raise OSError(errno.EBUSY, "the temporary file was replaced", str(part))
        if current.st_size != before[0]:
            raise OSError(errno.EIO, "the copy is not complete", str(part))
        shutil.copystat(source, part)
        _check_source(source, before, part)
        if not os.path.samestat(owned, part.lstat()):
            raise OSError(errno.EBUSY, "the temporary file was replaced", str(part))
        publish_new(part, target)
        published = True
        try:
            _check_source(source, before, target)  # the editor's save may land between the check and now
        except OSError:
            fsutil.remove_file(target)  # our own copy, of a file that is still here and newer
            raise
    except BaseException:
        if not published:
            try:
                if owned is not None and os.path.samestat(owned, part.lstat()):
                    fsutil.remove_file(part)
            except OSError:
                pass
        raise
    try:
        fsutil.remove_file(source)
    except OSError:
        if fsutil.WINDOWS:
            # Another program has the source open, so it stays. Take our own copy away again: a move that
            # failed leaves the photo in one place, not two.
            try:
                if os.path.samestat(owned, target.lstat()):
                    fsutil.remove_file(target)
            except OSError:
                pass
        raise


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
                fsutil.remove_dir(new.parent)  # do not leave an empty .fotothiki behind
            except OSError:
                pass
        raise
    try:
        fsutil.remove_dir(old.parent)  # the .fotothiki folder, once nothing is left in it
    except OSError:
        pass


def _why(exc: OSError) -> str:
    return exc.strerror or str(exc)


def _edits_id(path: Path, expected: os.stat_result | None = None) -> _Edits | None:
    """Only a readable regular file can be recognised again when undoing a detached move."""
    def unchanged(a, b):
        return (os.path.samestat(a, b) and a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns
                and a.st_ctime_ns == b.st_ctime_ns)

    try:
        before = path.lstat()
        if expected is not None and not unchanged(before, expected):
            return None
        if stat.S_ISREG(before.st_mode):
            with path.open("rb") as stream:
                if not os.path.samestat(before, os.fstat(stream.fileno())):
                    return None
                digest = hashlib.file_digest(stream, "sha256").digest()
            if unchanged(before, path.lstat()):
                return before.st_dev, before.st_ino, digest
    except OSError:
        pass
    return None


def _check_edits(step: Step) -> None:
    target = sidecar_path(step.target)
    if step.adopt is not None:
        if _edits_id(target) != step.adopt:
            raise OSError(errno.EBUSY, "the edits left behind have changed", str(target))
    elif os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, "edits with that name are already in the folder", str(target))


def _move_one(step: Step, *, take_edits: bool = True) -> Detached | None:
    """Move a photo with its edits. Raise if it stayed at source, report a failed rollback separately."""
    _check_edits(step)
    old = sidecar_path(step.source)
    try:
        before = old.lstat()
    except FileNotFoundError:
        before = None
    _move_file(step.source, step.target)
    try:
        _check_edits(step)  # another editor may have saved during a long copy
        if take_edits:
            _move_sidecar(step.source, step.target)
    except OSError as exc:
        try:
            _move_file(step.target, step.source)
        except OSError:
            identity = _edits_id(old, before) if before is not None else None
            return Detached(replace(step, left_edits=identity), old, _why(exc))
        raise OSError(exc.errno, f"its edits could not be moved: {_why(exc)}") from exc
    return None


def _group_key(step: Step) -> tuple[Path, str, Path, str]:
    # Both plan_move and undo_steps keep partners consecutive. Separate folders can share a base name.
    return step.source.parent, base_name(step.source), step.target.parent, base_name(step.target)


_Stamp = tuple[int, int, int, int]
_Placed = tuple[_Stamp, _Stamp | None]


def _placed_files(photo: Path) -> _Placed | None:
    """Remember the files we placed, so rollback won't move a replacement."""
    def stamp(path: Path) -> _Stamp:
        st = path.lstat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    try:
        image = stamp(photo)
        try:
            edits = stamp(sidecar_path(photo))
        except FileNotFoundError:
            edits = None
        return image, edits
    except OSError:
        return None


def _rollback_group(done: list[tuple[Step, _Placed | None, bool]], result: MoveResult) -> None:
    """Reverse only completed partners. Never overwrite a new file or take edits adopted during Undo."""
    for step, placed, adopted in reversed(done):
        if placed is None or _placed_files(step.target) != placed:
            result.moved.append(step)
            continue
        try:
            detached = _move_one(Step(step.target, step.source), take_edits=not adopted and placed[1] is not None)
        except OSError:
            result.moved.append(step)  # still at the destination, so keep it in the report and Undo
        else:
            if detached:
                result.detached.append(detached)


def run(steps: list[Step], cancelled: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None) -> MoveResult:
    """Move partners as a unit. Stop between files, rolling back just the unfinished group."""
    result = MoveResult()
    total = len(steps)
    processed = 0
    for _, partners_iter in groupby(steps, _group_key):
        group = list(partners_iter)
        done = []
        before = len(result.moved)
        for step in group:
            if cancelled is not None and cancelled():
                result.cancelled = True
                break
            adopted = step.adopt is not None
            try:
                detached = _move_one(step)
            except OSError as exc:
                result.failed.append((step.source, _why(exc)))
                break
            if detached:
                result.detached.append(detached)
                result.moved.append(detached.step)
                break
            done.append((step, _placed_files(step.target) if len(group) > 1 else None, adopted))
            processed += 1
            if progress is not None:
                progress(processed, total)
        else:
            result.moved.extend(group)
            continue

        _rollback_group(done, result)
        if len(group) > 1 and len(result.moved) > before:
            stranded = set(result.moved[before:])
            result.retry.extend(s.source for s in group if s not in stranded)
        if result.cancelled:
            break
        processed += len(group) - len(done)
        if progress is not None:
            progress(processed, total)
    return result


def undo_steps(moved: list[Step]) -> list[Step]:
    """The steps that put ``moved`` back where it came from."""
    return [Step(s.target, s.source, adopt=s.left_edits) for s in reversed(moved)]
