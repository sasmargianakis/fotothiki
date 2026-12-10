"""What a person said about the faces in a photo, kept in the photo's sidecar. No Qt in this module.

The sidecar's ``"faces"`` list has one entry per face somebody touched; faces nobody named are not in it::

    {"box": [x, y, w, h], "name": "Maria"}              named (or a guess confirmed)
    {"box": [x, y, w, h], "not": ["Maria"]}             "this is not Maria": never offered as her again
    {"box": [x, y, w, h], "hidden": true}               not a face, or nobody to name: no frame is drawn
    {"box": [x, y, w, h], "name": "Nikos", "manual": true}   a frame the person drew, where none was found

``box`` is in fractions of the upright, uncropped photo. A tag belongs to the found face its box overlaps
most (:func:`match`), so the same file gives the same answer on another computer. Because the sidecar
moves, is renamed and is synced with its photo, the names do too.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from . import sidecar
from .faces import Box, iou

MATCH_IOU = 0.4  # a tag and a found face are the same face from this overlap on
NAME_MAX = 60


@dataclass(frozen=True)
class FaceTag:
    box: Box
    name: str = ""
    rejected: tuple[str, ...] = ()  # names this face was refused for
    hidden: bool = False
    manual: bool = False

    @property
    def empty(self) -> bool:
        """Nothing worth keeping: a found face that is not named, refused or hidden."""
        return not (self.name or self.rejected or self.hidden or self.manual)

    def to_dict(self) -> dict:
        data: dict = {"box": [round(float(v), 5) for v in self.box]}
        if self.name:
            data["name"] = self.name
        if self.rejected:
            data["not"] = list(self.rejected)
        if self.hidden:
            data["hidden"] = True
        if self.manual:
            data["manual"] = True
        return data

    @classmethod
    def from_dict(cls, data) -> FaceTag | None:
        """The tag an entry describes; None for one that cannot be used."""
        try:
            box = tuple(float(v) for v in data["box"])
            if len(box) != 4 or not all(0.0 <= v <= 1.0 for v in box) or box[2] <= 0 or box[3] <= 0:
                return None
            rejected = data.get("not") or ()
            if isinstance(rejected, str):
                rejected = (rejected,)
            return cls(box=box, name=clean_name(str(data.get("name") or "")),
                       rejected=tuple(dict.fromkeys(clean_name(str(n)) for n in rejected if clean_name(str(n)))),
                       hidden=bool(data.get("hidden")), manual=bool(data.get("manual")))
        except (KeyError, TypeError, ValueError, AttributeError):
            return None


def clean_name(name: str) -> str:
    """A person's name as it is kept: one line, single spaces, no more than NAME_MAX characters."""
    return " ".join(name.split())[:NAME_MAX]


def same_name(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def load(photo: Path) -> list[FaceTag]:
    tags = (FaceTag.from_dict(entry) for entry in sidecar.load_faces(photo))
    return [t for t in tags if t is not None and not t.empty]


def save(photo: Path, tags: list[FaceTag]) -> None:
    """Write the tags worth keeping (the edits in the same file stay). Raises ``OSError``."""
    sidecar.save_faces(photo, [t.to_dict() for t in tags if not t.empty])


def tags_mtime_ns(photo: Path) -> int:
    """When the photo's sidecar last changed; 0 when it has none."""
    try:
        return sidecar.read_path(photo).stat().st_mtime_ns
    except OSError:
        return 0


def match(tags: list[FaceTag], boxes: list[Box]) -> dict[int, int]:
    """Which found face each tag is about: {tag index: box index}, best overlaps first, each face once.
    A tag without a face (a hand-drawn frame, or a face not found this time) is left out."""
    pairs = sorted(((iou(tag.box, box), t, b) for t, tag in enumerate(tags) for b, box in enumerate(boxes)),
                   reverse=True)
    result: dict[int, int] = {}
    taken: set[int] = set()
    for overlap, t, b in pairs:
        if overlap < MATCH_IOU:
            break
        if t not in result and b not in taken:
            result[t] = b
            taken.add(b)
    return result


def renamed(tags: list[FaceTag], old: str, new: str) -> list[FaceTag]:
    """``tags`` with the person ``old`` called ``new`` everywhere (also in the refusals)."""
    out = []
    for tag in tags:
        name = new if same_name(tag.name, old) else tag.name
        rejected = tuple(dict.fromkeys(new if same_name(n, old) else n for n in tag.rejected))
        if name and any(same_name(name, n) for n in rejected):
            rejected = tuple(n for n in rejected if not same_name(name, n))
        out.append(replace(tag, name=name, rejected=rejected))
    return out
