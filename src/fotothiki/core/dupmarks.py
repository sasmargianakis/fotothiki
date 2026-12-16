"""Which photos of a duplicate scan are marked to go to the Trash. No widgets, no Qt: the Find duplicates page
only shows what is decided here.

A *row* is one copy next to its original. Rows are listed by kind (``KEYS``), each kind in its own list.
What is marked is a photo, not a row: an original that has several copies is one photo, so marking it marks
it in every row it is in. One rule holds always: in every group (the original and all its copies, whatever
kind they are listed under) at least one photo stays. A change that would break it is not applied to that row.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import duplicates as dup
from .library import PhotoInfo, is_raw

KEY_IDENTICAL = "identical"
KEY_SAME = "same"
KEY_SLIGHT = "slight"
KEY_EDITED = "edited"
KEY_CROPPED = "cropped"
KEY_SHOT = "same_shot"
KEY_UNKNOWN = "unknown"
KEYS = (KEY_IDENTICAL, KEY_SAME, KEY_SLIGHT, KEY_EDITED, KEY_CROPPED, KEY_SHOT, KEY_UNKNOWN)

LABELS = {
    KEY_IDENTICAL: "Identical files",
    KEY_SAME: "Edited copy, looks the same",
    KEY_SLIGHT: "Edited copy, slight change",
    KEY_EDITED: "Edited copy, clearly edited",
    KEY_CROPPED: "Edited copy, cropped",
    KEY_SHOT: "Same shot, other name",
    KEY_UNKNOWN: "Edited copy, not compared",
}

CHOICE_ORIGINALS = "originals"  # keep the originals: the copies are marked
CHOICE_COPIES = "copies"  # keep the copies: the originals are marked
CHOICE_BOTH = "both"  # keep both: nothing is marked
CHOICES = (CHOICE_ORIGINALS, CHOICE_COPIES, CHOICE_BOTH)

ORIGINAL, COPY = "original", "copy"  # the two sides of a row

# what a row shows
STAY = "stay"  # both stay
COPY_GOES = "copy"
ORIGINAL_GOES = "original"
BOTH_GO = "both"  # only reachable through a shared original: another photo of the group is the one that stays

_LOOK_KEYS = {
    dup.LOOK_SAME: KEY_SAME,
    dup.LOOK_SLIGHT: KEY_SLIGHT,
    dup.LOOK_EDITED: KEY_EDITED,
    dup.LOOK_CROPPED: KEY_CROPPED,
    dup.LOOK_UNKNOWN: KEY_UNKNOWN,
}


def key_of(copy: dup.Copy) -> str:
    """The list a copy belongs to."""
    if copy.kind == dup.KIND_IDENTICAL:
        return KEY_IDENTICAL
    if copy.kind == dup.KIND_SAME_SHOT:
        return KEY_SHOT
    return _LOOK_KEYS.get(copy.look, KEY_UNKNOWN)


def default_choice(key: str) -> str:
    """Identical files and "looks the same" start with the copy marked; every other kind starts on Both."""
    return CHOICE_ORIGINALS if key in (KEY_IDENTICAL, KEY_SAME) else CHOICE_BOTH


@dataclass(eq=False)
class Row:
    key: str
    group: int
    original: PhotoInfo
    copy: dup.Copy
    folder: Path

    @property
    def copy_photo(self) -> PhotoInfo:
        return self.copy.photo


class Marks:
    def __init__(self) -> None:
        self.going: set[Path] = set()
        self._rows: dict[str, list[Row]] = {k: [] for k in KEYS}
        self._by_photo: dict[Path, list[Row]] = {}
        self._members: dict[int, set[Path]] = {}
        self._size: dict[Path, int] = {}
        self._next_group = 0
        self._chosen: dict[str, str] = {}
        self._agree: dict[str, dict[str, int]] = {k: dict.fromkeys(CHOICES, 0) for k in KEYS}
        self._marked: dict[str, list[int]] = {k: [0, 0] for k in KEYS}  # photos marked in a kind, their bytes
        self._copies: dict[str, list[int]] = {k: [0, 0] for k in KEYS}  # copies listed under a kind, their bytes

    # ---- reading ----------------------------------------------------------------------------------
    def rows(self, key: str) -> list[Row]:
        return self._rows[key]

    def count(self) -> int:
        return sum(len(r) for r in self._rows.values())

    def stats(self, key: str) -> tuple[int, int]:
        """The copies listed under ``key`` (the chip): how many and their size."""
        return self._copies[key][0], self._copies[key][1]

    def total_copies(self) -> tuple[int, int]:
        return sum(self._copies[k][0] for k in KEYS), sum(self._copies[k][1] for k in KEYS)

    def first_key(self) -> str | None:
        return next((k for k in KEYS if self._rows[k]), None)

    def is_going(self, photo: PhotoInfo | Path) -> bool:
        return (photo.path if isinstance(photo, PhotoInfo) else photo) in self.going

    def sides(self, row: Row) -> tuple[bool, bool]:
        """(the original goes, the copy goes)."""
        return row.original.path in self.going, row.copy.photo.path in self.going

    def state(self, row: Row) -> str:
        original, copy = self.sides(row)
        if original and copy:
            return BOTH_GO
        return ORIGINAL_GOES if original else COPY_GOES if copy else STAY

    def freed(self, row: Row) -> int:
        original, copy = self.sides(row)
        return (row.original.size if original else 0) + (row.copy.photo.size if copy else 0)

    def marked(self, key: str) -> tuple[int, int]:
        """The photos marked in the rows of ``key`` (a shared original once): how many and their size."""
        return self._marked[key][0], self._marked[key][1]

    def marked_photos(self, key: str) -> list[PhotoInfo]:
        """The marked photos of ``key`` in list order, each once."""
        seen: set[Path] = set()
        out: list[PhotoInfo] = []
        for row in self._rows[key]:
            for photo in (row.original, row.copy.photo):
                if photo.path in self.going and photo.path not in seen:
                    seen.add(photo.path)
                    out.append(photo)
        return out

    def keepers(self, photos: Iterable[PhotoInfo]) -> dict[Path, tuple[list[PhotoInfo], bool]]:
        """For each marked photo, return its unmarked group members and whether a keeper must match its bytes.
        Either side of an identical-files row needs a match, even if the group also contains edits.
        Read before the Trash starts, so a photo can be checked against what it was compared with."""
        wanted = {p.path for p in photos}
        groups = {row.group for path in wanted for row in self._by_photo.get(path, ())}
        stay: dict[int, dict[Path, PhotoInfo]] = {g: {} for g in groups}
        for key in KEYS:
            for row in self._rows[key]:
                if row.group not in stay:
                    continue
                for photo in (row.original, row.copy.photo):
                    if photo.path not in self.going:
                        stay[row.group][photo.path] = photo
        out: dict[Path, tuple[list[PhotoInfo], bool]] = {}
        for path in wanted:
            rows = self._by_photo.get(path, ())
            keep: dict[Path, PhotoInfo] = {}
            for row in rows:
                keep.update(stay[row.group])
            out[path] = (list(keep.values()), any(row.key == KEY_IDENTICAL for row in rows))
        return out

    def choice(self, key: str) -> str | None:
        """What the bar above the list shows: the last choice made for ``key`` while every row still agrees
        with it, else the first one every row agrees with, else nothing (the rows were changed by hand)."""
        total = len(self._rows[key])
        agree = self._agree[key]
        chosen = self._chosen.get(key)
        if total == 0:
            return chosen or default_choice(key)
        if chosen is not None and agree[chosen] == total:
            return chosen
        return next((c for c in CHOICES if agree[c] == total), None)

    # ---- adding -----------------------------------------------------------------------------------
    def add_groups(self, groups: Iterable[dup.DuplicateGroup]) -> list[Row]:
        """Rows for new groups, with their starting marks. New rows of a kind follow the kind's choice while
        every row before them still agrees with it, otherwise the kind's starting marks."""
        added: list[Row] = []
        for group in groups:
            gid = self._next_group
            self._next_group += 1
            members = {group.original.path}
            for copy in group.copies:
                key = key_of(copy)
                row = Row(key, gid, group.original, copy, group.folder)
                members.add(copy.photo.path)
                self._rows[key].append(row)
                self._by_photo.setdefault(group.original.path, []).append(row)
                self._by_photo.setdefault(copy.photo.path, []).append(row)
                self._size[group.original.path] = group.original.size
                self._size[copy.photo.path] = copy.photo.size
                self._copies[key][0] += 1
                self._copies[key][1] += copy.photo.size
                added.append(row)
            self._members[gid] = members
        # agreement counts and starting marks, kind by kind
        by_key: dict[str, list[Row]] = {}
        for row in added:
            by_key.setdefault(row.key, []).append(row)
        for key, rows in by_key.items():
            before = len(self._rows[key]) - len(rows)
            follow = self._chosen.get(key)
            if before and (follow is None or self._agree[key][follow] != before):
                follow = None
            want = follow or default_choice(key)
            for row in rows:
                self._tally(row, +1)  # not marked yet: agrees with Both, and with Copies when raw
            for row in rows:
                self._put(row, want)
            if before == 0:
                self._chosen[key] = want
        return added

    # ---- changing ---------------------------------------------------------------------------------
    def _agrees(self, row: Row, choice: str) -> bool:
        original, copy = self.sides(row)
        if choice == CHOICE_ORIGINALS:
            return copy and not original
        if choice == CHOICE_COPIES:
            return not copy and (original or is_raw(row.original.path))
        return not copy and not original

    def _tally(self, row: Row, sign: int) -> None:
        agree = self._agree[row.key]
        for choice in CHOICES:
            if self._agrees(row, choice):
                agree[choice] += sign

    def _set_going(self, path: Path, flag: bool) -> None:
        if (path in self.going) == flag:
            return
        rows = self._by_photo[path]
        for row in rows:
            self._tally(row, -1)
        sign = 1 if flag else -1
        if flag:
            self.going.add(path)
        else:
            self.going.discard(path)
        size = self._size[path]
        for key in {row.key for row in rows}:
            self._marked[key][0] += sign
            self._marked[key][1] += sign * size
        for row in rows:
            self._tally(row, +1)

    def _group_ok(self, row: Row) -> bool:
        return any(p not in self.going for p in self._members[row.group])

    def _apply(self, row: Row, original: bool, copy: bool) -> bool:
        """Mark or unmark the two photos of ``row`` as asked. Not applied (False) when it would leave the
        group with no photo that stays."""
        was = self.sides(row)
        self._set_going(row.original.path, original)
        self._set_going(row.copy.photo.path, copy)
        if self._group_ok(row):
            return True
        self._set_going(row.original.path, was[0])
        self._set_going(row.copy.photo.path, was[1])
        return False

    def _put(self, row: Row, choice: str) -> bool:
        """Set one row as the bar's ``choice`` says (a raw original is never marked by Copies, and is left as
        it is: only a click marks or unmarks it)."""
        original, copy = self.sides(row)
        if choice == CHOICE_ORIGINALS:
            return self._apply(row, False, True)
        if choice == CHOICE_COPIES:
            if is_raw(row.original.path):
                return self._apply(row, original, False)
            return self._apply(row, True, False)
        return self._apply(row, False, False)

    def apply_choice(self, key: str, choice: str) -> None:
        """The bar above the list: Originals marks the copies, Copies the originals, Both clears. Rows where
        that would leave a group with nothing are skipped."""
        if choice not in CHOICES:
            raise ValueError(choice)
        self._chosen[key] = choice
        for row in self._rows[key]:
            self._put(row, choice)

    def click(self, row: Row, side: str) -> bool:
        """A click on one of the two pictures flips it: a photo that goes stays (its partner is left as it is),
        a photo that stays goes, and a partner that was going then stays (a swap). One photo of the pair, and
        so of the group, always stays."""
        original, copy = self.sides(row)
        clicked = original if side == ORIGINAL else copy
        if clicked:
            return self._apply(row, False if side == ORIGINAL else original, False if side == COPY else copy)
        return self.keep_only(row, COPY if side == ORIGINAL else ORIGINAL)

    def set_sides(self, row: Row, original: bool, copy: bool) -> bool:
        """Put a row back as it was (what ``sides`` returned)."""
        return self._apply(row, original, copy)

    def keep_only(self, row: Row, side: str) -> bool:
        """Keep this side, the other one goes."""
        return self._apply(row, side != ORIGINAL, side != COPY)

    def keep_both(self, row: Row) -> bool:
        return self._apply(row, False, False)

    # ---- after the Trash --------------------------------------------------------------------------
    def remove_gone(self, gone: Iterable[Path]) -> int:
        """Drop the rows of photos that left (the Trash, or not there any more). A row goes when its copy or its
        original did, so a group left with one photo disappears, and so do all rows of an original that went.
        Returns how many rows went."""
        gone = set(gone)
        if not gone:
            return 0
        keep: dict[str, list[Row]] = {}
        dropped = 0
        for key in KEYS:
            keep[key] = [r for r in self._rows[key] if r.original.path not in gone and r.copy.photo.path not in gone]
            dropped += len(self._rows[key]) - len(keep[key])
        going = self.going - gone
        chosen = self._chosen
        self.__init__()
        self._chosen = chosen
        groups: dict[int, list[Row]] = {}
        for key in KEYS:
            for row in keep[key]:
                groups.setdefault(row.group, []).append(row)
        for gid, rows in groups.items():
            self._members[gid] = {rows[0].original.path, *(r.copy.photo.path for r in rows)}
            self._next_group = max(self._next_group, gid + 1)
        for key in KEYS:
            for row in keep[key]:
                self._rows[key].append(row)
                for photo in (row.original, row.copy.photo):
                    self._size[photo.path] = photo.size
                self._by_photo.setdefault(row.original.path, []).append(row)
                self._by_photo.setdefault(row.copy.photo.path, []).append(row)
                self._copies[key][0] += 1
                self._copies[key][1] += row.copy.photo.size
                self._tally(row, +1)
        for path in going:
            if path in self._by_photo:
                self._set_going(path, True)
        return dropped


def size_text(n: int) -> str:
    """File sizes as the Duplicates page shows them: ``"14.2 GB"``, ``"2.7 MB"``, ``"310 KB"`` (decimal units)."""
    n = max(0, int(n))
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f} GB"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    return f"{round(n / 1000)} KB"
