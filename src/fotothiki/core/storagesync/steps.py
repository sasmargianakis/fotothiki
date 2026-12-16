"""The only ways the sync engine can change a storage. No Qt in this module.

The engine never gets a raw ``Storage``. It gets an ``EngineStorage``, which offers the four safe steps of
``docs/design/storage-sync.md`` (section 6) for library files and nothing else:

- ``add``: put a new file, refusing when the name is taken;
- ``replace``: check the file is still the version being replaced, put that version in the storage's holding
  folder, then put the new one;
- ``remove``: check, then move the file into the holding folder;
- ``relocate``: check, then move the file to a free name.

A library file is therefore never deleted and never written over without its old version being in the holding
folder first: there is no method here that could. Inside ``.fotothiki-storage`` the engine may write and delete
its own files (records, previews, staging), except in the holding folder, where it can only add.
``Forbidden`` is raised for anything else; it is a mistake in the program, not a storage error, and nothing
catches it.

Every step can be repeated after an interruption (section 11): a step that finds its own earlier half-done work
(the old version already in this sync's holding batch) carries on from there.

``HeldStorage`` is the other half: what ``core/held.py`` gets to empty the holding folder. It can delete, but
only inside ``.fotothiki-storage/held/``.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable, Iterator
from typing import BinaryIO

from ..storage.base import (
    HELD,
    Abilities,
    AlreadyThere,
    ChangedMeanwhile,
    Entry,
    NotFound,
    Progress,
    Stamp,
    Storage,
    clean_path,
    is_inside,
)
from ..held import marker_data, marker_days
from . import layout

HELD_VERSION = ".{n}.fotothiki-held"  # a second file held under the same name in one batch
CLOSED = ".closed"  # the marker a batch gets when its sync ends; its date on the storage is the batch's age
MAX_SMALL = 64 * 1024 * 1024  # ``get`` is for our own small files


class Forbidden(Exception):
    """The program asked for something the sync must never do. Not a storage error: nothing should catch it."""


class EngineStorage:
    """What the sync engine is given in place of the storage. See the module text.

    ``batch_stamp`` is this sync's UTC time (``20261212T101500Z``); with the device id it names the holding
    batch everything this sync removes or replaces goes into. A sync that is continued after an interruption
    is given the same stamp again.
    """

    def __init__(self, inner: Storage, device: str, batch_stamp: str):
        self._inner = inner
        self.device = device
        self.batch = layout.held_batch(batch_stamp, device)
        self._held_any = False  # this sync put something into its batch

    @property
    def abilities(self) -> Abilities:
        return self._inner.abilities

    # -- looking: anything may be looked at ---------------------------------------------------

    def stat(self, path: str) -> Entry | None:
        return self._inner.stat(path)

    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        return self._inner.list(folder, recursive=recursive)

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        return self._inner.read(path, start, end)

    def resume_offset(self, resume_key: str, path: str, size: int) -> int:
        return self._inner.resume_offset(resume_key, self._library(path), size)

    # -- the library: four safe steps ---------------------------------------------------------

    @staticmethod
    def _library(path: str) -> str:
        clean = clean_path(path)
        if clean == "" or layout.is_ours(clean):
            raise Forbidden(f"{path!r} is not a library file")
        return clean

    def _expect(self, path: str, expected: Stamp) -> None:
        entry = self._inner.stat(path)
        if entry is None or entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")

    def _held_already(self, path: str, expected: Stamp) -> str | None:
        """Where this sync's batch holds a file of ``path`` with the expected size, or None. Used only to
        carry on when the path itself is empty (an earlier, interrupted try of the same step moved the file
        there); never as a reason to write over or skip keeping anything."""
        held = self._held_name(path, 1)
        entry = self._inner.stat(held)
        if entry is not None and not entry.is_dir and entry.size == expected.size:
            return held
        return None

    def _held_name(self, path: str, n: int) -> str:
        """The ``n``th name in this sync's batch for ``path``. Never the batch's own marker: a library file at
        the top called ``.closed`` is held as ``.closed.2.fotothiki-held`` (its library name comes back the same)."""
        if path.casefold() == CLOSED:
            n = max(n, 2)
        return f"{self.batch}/{path}" if n == 1 else f"{self.batch}/{path}{HELD_VERSION.format(n=n)}"

    def _free_held_name(self, path: str) -> str:
        """A name in this sync's batch for ``path`` that is not taken."""
        self._held_any = True
        n = 2 if path.casefold() == CLOSED else 1
        name = self._held_name(path, n)
        while self._inner.stat(name) is not None:
            n += 1
            name = self._held_name(path, n)
        return name

    def add(
        self,
        path: str,
        source: BinaryIO,
        size: int,
        *,
        resume_key: str | None = None,
        progress: Progress | None = None,
    ) -> Stamp:
        """Put a new library file. ``AlreadyThere`` when the name is taken: nothing is ever written over."""
        return self._inner.write(
            self._library(path), source, size, only_if_absent=True, resume_key=resume_key, progress=progress
        )

    def remove(self, path: str, expected: Stamp) -> str:
        """Move the library file into this sync's holding batch. Returns where it is held.

        ``ChangedMeanwhile`` when the file is not the version ``expected`` (and it is left alone). Repeating
        the step after an interruption is fine: a file that is gone and already held is done.
        """
        path = self._library(path)
        entry = self._inner.stat(path)
        if entry is None:
            held = self._held_already(path, expected)
            if held is not None:
                return held
        if entry is None or entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")
        # Always to a name that is free: nothing in the holding folder is ever written over. (Where a move is
        # a copy and then a delete, an interrupted earlier try may have left its copy there; then the file
        # is simply held twice.)
        held = self._free_held_name(path)
        if self.abilities.one_step_move:
            self._inner.move(path, held, overwrite=False)
            return held
        # A storage that moves by copying: the copy is made here, and the file goes only while it is still
        # the version that was copied. One that another device put there meanwhile stays where it is.
        self._inner.copy(path, held, overwrite=False)
        copy = self._inner.stat(held)
        if copy is None or copy.is_dir or copy.size != expected.size:
            raise ChangedMeanwhile(f"'{path}' changed while it was moved to the holding folder.")
        self._gone_if_still(path, expected)
        return held

    def _gone_if_still(self, path: str, expected: Stamp) -> None:
        """Take away the source of a move that was made as a copy, only while it is still the version that
        was copied (the storage compares for itself where it can). Never used on its own: the copy is safe
        at the other name first."""
        self._inner.delete_if(path, expected)

    def replace(
        self,
        path: str,
        source: BinaryIO,
        size: int,
        expected: Stamp,
        *,
        held_done: Callable[[str], None] | None = None,
        resume_key: str | None = None,
        progress: Progress | None = None,
    ) -> Stamp:
        """Put a new version of the library file; the version it replaces goes to this sync's holding batch
        first. ``held_done(where)`` is called once the old version is safe there, before the new one is put.
        ``resume_key`` as for ``add``.

        ``ChangedMeanwhile`` when the file is not the version ``expected``; then nothing of the new version is
        on the storage (the old one may already be in the holding batch if another device got in between; it
        is not lost, and the caller plans again from the records).
        """
        path = self._library(path)
        entry = self._inner.stat(path)
        if entry is None:
            # An interrupted earlier try moved the old version away and never put the new one.
            held = self._held_already(path, expected)
            if held is None:
                raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")
            if held_done is not None:
                held_done(held)
            return self._put_into_gap(path, source, size, resume_key, progress)
        if entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.")
        if self.abilities.one_step_move:
            # Move the old version aside, then put the new one into the free name.
            held = self._free_held_name(path)
            self._inner.move(path, held, overwrite=False)
            if held_done is not None:
                held_done(held)
            return self._put_into_gap(path, source, size, resume_key, progress)
        # A move would be a copy and a delete: copy the old version aside, then let the new one take its
        # place in one step, so the path is never empty. The copy always goes to a free name: nothing in the
        # holding folder is ever written over, and an interrupted earlier try only means it is held twice.
        held = self._free_held_name(path)
        self._inner.copy(path, held, overwrite=False)
        if held_done is not None:
            held_done(held)
        return self._inner.write(
            path, source, size, only_if_stamp=expected, resume_key=resume_key, progress=progress
        )

    def _put_into_gap(
        self, path: str, source: BinaryIO, size: int, resume_key: str | None, progress: Progress | None
    ) -> Stamp:
        try:
            return self._inner.write(
                path, source, size, only_if_absent=True, resume_key=resume_key, progress=progress
            )
        except AlreadyThere:
            # Another device put something here while the name was free. Its file stays; ours is not written.
            raise ChangedMeanwhile(f"'{path}' is not the version that was expected.") from None

    def relocate(self, src: str, dst: str, expected: Stamp) -> None:
        """Move the library file ``src`` to the free name ``dst``. ``ChangedMeanwhile`` when ``src`` is not the
        version ``expected``, or is not there at all; ``AlreadyThere`` when ``dst`` is taken.

        When ``src`` is gone, an earlier try may have moved it already. This step does not take that on trust
        (a file of the same size at ``dst`` may be another photo): the engine looks at the content at ``dst``
        itself before it writes the move down."""
        src, dst = self._library(src), self._library(dst)
        entry = self._inner.stat(src)
        if entry is None or entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"'{src}' is not the version that was expected.")
        if self.abilities.one_step_move:
            self._inner.move(src, dst, overwrite=False)
            return
        # A storage that moves by copying. The copy is made first; the source goes only when it is still the
        # expected version after the copy was made, so the copy is known to be that version.
        there = self._inner.stat(dst)
        copied = None
        if there is None:
            copied = self._inner.copy(src, dst, overwrite=False)
        elif there.is_dir or there.size != expected.size or not self._same(src, dst):
            raise AlreadyThere(f"'{dst}' is already there.")
        # (else: an interrupted earlier try copied it and did not get to remove the source)
        try:
            self._expect(src, expected)
            self._gone_if_still(src, expected)
        except ChangedMeanwhile:
            # Even rollback is a copy followed by a delete. Never remove a newer
            # destination just because the original source changed.
            if copied is not None:
                self.remove(dst, copied)
            raise

    def _same(self, one: str, other: str) -> bool:
        """True when the two files on the storage have the same content, byte for byte."""
        sums = []
        for path in (one, other):
            digest = hashlib.sha256()
            for piece in self._inner.read(path):
                digest.update(piece)
            sums.append(digest.digest())
        return sums[0] == sums[1]

    def put_back(self, held: str, path: str) -> Stamp:
        """Copy a file from the storage's holding folder back to the free library name ``path`` (the held
        copy stays where it is). ``AlreadyThere`` when the name is taken: nothing is ever written over."""
        clean = clean_path(held)
        if not is_inside(clean, HELD):
            raise Forbidden(f"{held!r} is not inside the storage's holding folder")
        return self._inner.copy(clean, self._library(path), overwrite=False)

    def make_folder(self, path: str) -> None:
        self._inner.make_folder(self._library(path))

    def respell_folder(self, old: str, new: str) -> bool:
        return self._inner.respell_folder(self._library(old), self._library(new))

    def remove_folder(self, path: str) -> bool:
        """Remove a library folder if it is empty (it cannot remove one that holds anything)."""
        return self._inner.remove_folder(self._library(path))

    # -- our own area -------------------------------------------------------------------------

    @staticmethod
    def _ours(path: str) -> str:
        clean = clean_path(path)
        if not is_inside(clean, layout.AREA) or clean == HELD or is_inside(clean, HELD):
            raise Forbidden(f"{path!r} is not one of the sync's own files")
        return clean

    def put(self, path: str, data: bytes, *, only_if_absent: bool = False) -> Stamp:
        """Write one of the sync's own files (a record file, an index file, a preview...). Never in the
        holding folder, never ``format.json`` over an existing one."""
        clean = self._ours(path)
        if clean == layout.FORMAT_FILE and not only_if_absent:
            raise Forbidden("the format file is written once")
        return self._inner.write(clean, io.BytesIO(data), len(data), only_if_absent=only_if_absent)

    def get(self, path: str) -> bytes:
        """One of the sync's own small files, whole. ``NotFound`` when it is not there."""
        clean = clean_path(path)
        if not is_inside(clean, layout.AREA):
            raise Forbidden(f"{path!r} is not one of the sync's own files")
        data = bytearray()
        for piece in self._inner.read(clean):
            data += piece
            if len(data) > MAX_SMALL:
                raise NotFound(f"'{clean}' is not one of the sync's small files.")
        return bytes(data)

    def drop(self, path: str) -> bool:
        """Delete one of the sync's own files. Never in the holding folder, never ``format.json``."""
        clean = self._ours(path)
        if clean == layout.FORMAT_FILE:
            raise Forbidden("the format file is never deleted by a sync")
        return self._inner.delete(clean)

    def drop_preview(self, path: str) -> bool:
        """Delete a preview (``previews/<ab>/<fingerprint>.png``) and nothing else: any other path is refused."""
        if layout.preview_fingerprint(clean_path(path)) is None:
            raise Forbidden(f"{path!r} is not a preview")
        return self._inner.delete(clean_path(path))

    def drop_thumb(self, path: str) -> bool:
        """Delete a thumbnail (``thumbs/<ab>/<fingerprint>[.<edits>].jpg``) and nothing else."""
        if layout.thumb_name(clean_path(path)) is None:
            raise Forbidden(f"{path!r} is not a thumbnail")
        return self._inner.delete(clean_path(path))

    def abort_unfinished(self) -> int:
        """Drop this device's interrupted uploads that never got their real name."""
        return self._inner.abort_unfinished("")

    def close_batch(self, keep_days: int | None = None) -> bool:
        """Mark this sync's holding batch as closed, if it holds anything. The marker's date on the storage is
        what the batch's days are counted from; ``keep_days``, this device's setting, is written in it, so that
        no other device empties the batch sooner (``held.expire_storage``). True when there was something to
        close."""
        if next(iter(self._inner.list(self.batch)), None) is None:
            return False
        marker = f"{self.batch}/{CLOSED}"
        # Written anew when this sync put something into a batch that has its marker already (another device
        # may have marked it, taking it for abandoned): the days of what is in it count from this sync's end.
        previous = self._inner.stat(marker)
        if self._held_any or previous is None:
            if previous is not None and (previous.is_dir or (previous.size and marker_days(self._inner, marker) is None)):
                return False  # a legacy payload, never replace it with a marker
            data = b"" if keep_days is None else marker_data(keep_days)
            self._inner.write(marker, io.BytesIO(data), len(data), only_if_absent=previous is None,
                              only_if_stamp=previous.stamp if previous is not None else None)
            self._held_any = False
        return True


class HeldStorage:
    """What ``core/held.py`` is given to look into and empty the storage's holding folder: it reads anything
    there, and deletes there and nowhere else."""

    folder = HELD

    def __init__(self, inner: Storage):
        self._inner = inner

    @staticmethod
    def _held(path: str) -> str:
        clean = clean_path(path)
        if not is_inside(clean, HELD):
            raise Forbidden(f"{path!r} is not inside the storage's holding folder")
        return clean

    def batches(self) -> list[str]:
        """The names of the holding batches on the storage, sorted."""
        return sorted(e.name for e in self._inner.list(HELD) if layout.parse_batch(e.name) is not None)

    def list(self, batch: str) -> Iterator[Entry]:
        return self._inner.list(self._held(f"{HELD}/{batch}"), recursive=True)

    def stat(self, path: str) -> Entry | None:
        return self._inner.stat(self._held(path))

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        return self._inner.read(self._held(path), start, end)

    def delete(self, path: str) -> bool:
        return self._inner.delete(self._held(path))

    def remove_folder(self, path: str) -> bool:
        return self._inner.remove_folder(self._held(path))

    def library_id(self) -> str | None:
        """The library this storage holds, by its format file (read now); None when it has none."""
        try:
            return layout.FormatInfo.decode(b"".join(self._inner.read(layout.FORMAT_FILE))).library_id
        except (NotFound, layout.LayoutError):
            return None

    @staticmethod
    def begun(batch: str) -> float | None:
        """When the batch was begun, by its name (the clock of the device that made it)."""
        return layout.batch_time(batch)

    def close(self, batch: str) -> None:
        """Mark a batch that its own sync never closed. Its days start now, by the storage's clock."""
        if layout.parse_batch(batch) is None:
            raise Forbidden(f"{batch!r} is not a holding batch")
        try:
            self._inner.write(self._held(f"{HELD}/{batch}/{CLOSED}"), io.BytesIO(b""), 0, only_if_absent=True)
        except AlreadyThere:
            pass


__all__ = ["CLOSED", "EngineStorage", "Forbidden", "HELD_VERSION", "HeldStorage"]
