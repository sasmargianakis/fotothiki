"""Combining a photo's settings file when two devices changed it. No Qt in this module.

A settings file (``core/sidecar.py``) holds three separate things: ``edits``, ``faces`` and ``tags``. When the
file changed on this device and on the storage since the last sync, the parts are compared one by one with the
content from that last sync (``docs/design/storage-sync.md``, section 8):

- a part changed on one side only: that side's part;
- **tags** changed on both: tags added on either side are kept, tags removed on either side are removed;
- **faces** changed on both: combined face by face (two entries are the same face when their frames overlap
  enough); only the same face given two different names is a clash;
- **edits** changed on both, differently: a clash;
- "the file is gone" is simply all parts empty (that is how the app resets a photo).

A clash is never decided here. ``merge`` reports it, and is called again with the owner's answer.

The result does not depend on which side is called "mine": two devices that combine the same two versions at
the same moment write the same bytes, so they agree. That is why new tags and faces of both sides are put in a
fixed order rather than "mine first".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

EDITS, FACES, TAGS, OTHER, FILE = "edits", "faces", "tags", "other", "file"
MINE, THEIRS = "mine", "theirs"
SAME_FACE = 0.4  # two frames are the same face from this overlap on (``facetags.MATCH_IOU``)
_KNOWN = ("version", EDITS, FACES, TAGS)
_BOTH = object()  # what ``_three_way`` gives when both sides changed a value, differently


@dataclass(frozen=True)
class Clash:
    """Something only the owner can decide. ``part`` is EDITS, FACES, OTHER (a part this app does not know,
    written by a newer one) or FILE (one side's file cannot be read). For FACES, ``names`` lists each face
    that got two names: (its frame, the name here, the name on the storage)."""

    part: str
    names: tuple[tuple[tuple[float, ...], str, str], ...] = ()


@dataclass(frozen=True)
class Merged:
    """``content``: the combined file's bytes, or None when the combined file holds nothing (no file).
    Only meaningful when ``clashes`` is empty."""

    content: bytes | None
    clashes: tuple[Clash, ...] = ()


class _Unreadable(Exception):
    pass


def _parse(raw: bytes | None) -> dict:
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _Unreadable from exc
    if not isinstance(data, dict):
        raise _Unreadable
    return data


def encode(data: Mapping) -> bytes | None:
    """The file's bytes for these parts, written the way ``sidecar._write`` writes them; None when there is
    nothing worth a file."""
    content: dict = {}
    for name in (EDITS, FACES, TAGS):
        if data.get(name):
            content[name] = data[name]
    others = {name: data[name] for name in sorted(data) if name not in _KNOWN and data[name] not in (None, {}, [], "")}
    if not content and not others:
        return None
    version = data.get("version")
    out = {"version": version if isinstance(version, int) and not isinstance(version, bool) else 1}
    out.update(content)
    out.update(others)
    return json.dumps(out, indent=2).encode("utf-8")


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------
def _tag_key(name: str) -> str:
    return " ".join(name.split()).casefold()  # ``tagnames.key``


def _tags(data: Mapping) -> list[str]:
    found = data.get(TAGS)
    if not isinstance(found, list):
        return []
    out, seen = [], set()
    for name in found:
        if isinstance(name, str) and _tag_key(name) and _tag_key(name) not in seen:
            seen.add(_tag_key(name))
            out.append(name)
    return out


def _both_orders(first: list, second: list, key) -> list:
    """Two lists of new things, one after the other, in an order that does not depend on which is which."""
    a, b = [key(item) for item in first], [key(item) for item in second]
    return [*first, *second] if a <= b else [*second, *first]


def merge_tags(base: list[str], mine: list[str], theirs: list[str]) -> list[str]:
    """Added on either side: kept. Removed on either side: removed. The tags the last sync knew keep their
    order and spelling; new ones follow."""
    base_keys = {_tag_key(t) for t in base}
    mine_keys = {_tag_key(t) for t in mine}
    theirs_keys = {_tag_key(t) for t in theirs}
    kept = [t for t in base if _tag_key(t) in mine_keys and _tag_key(t) in theirs_keys]
    new_mine = [t for t in mine if _tag_key(t) not in base_keys]
    new_theirs = [t for t in theirs if _tag_key(t) not in base_keys]
    out, seen = [], set()
    for name in [*kept, *_both_orders(new_mine, new_theirs, lambda t: (_tag_key(t), t))]:
        if _tag_key(name) not in seen:
            seen.add(_tag_key(name))
            out.append(name)
    # the same new tag spelled two ways: one spelling, the same whichever side asks
    spellings: dict[str, str] = {}
    for name in [*new_mine, *new_theirs]:
        k = _tag_key(name)
        spellings[k] = min(spellings.get(k, name), name)
    return [spellings.get(_tag_key(name), name) if _tag_key(name) not in base_keys else name for name in out]


# ---------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Face:
    box: tuple[float, ...]
    name: str = ""
    rejected: tuple[str, ...] = ()
    hidden: bool = False
    manual: bool = False

    def what(self) -> tuple:
        """What was said about the face, without its frame (two computers find slightly different frames)."""
        return (self.name.casefold(), tuple(sorted(n.casefold() for n in self.rejected)), self.hidden, self.manual)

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

    def sort_key(self) -> tuple:
        return (tuple(round(float(v), 5) for v in self.box), self.what())


def _clean_name(name: object) -> str:
    return " ".join(str(name).split())[:60] if isinstance(name, str) else ""


def _face(entry: object) -> _Face | None:
    """As ``facetags.FaceTag.from_dict``; None for an entry that cannot be used."""
    try:
        box = tuple(float(v) for v in entry["box"])  # type: ignore[index]
        if len(box) != 4 or not all(0.0 <= v <= 1.0 for v in box) or box[2] <= 0 or box[3] <= 0:
            return None
        rejected = entry.get("not") or ()  # type: ignore[union-attr]
        if isinstance(rejected, str):
            rejected = (rejected,)
        names = tuple(dict.fromkeys(_clean_name(n) for n in rejected if _clean_name(n)))
        face = _Face(box, _clean_name(entry.get("name") or ""), names, bool(entry.get("hidden")), bool(entry.get("manual")))  # type: ignore[union-attr]
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return face if (face.name or face.rejected or face.hidden or face.manual) else None


def _faces(data: Mapping) -> list[_Face]:
    found = data.get(FACES)
    if not isinstance(found, list):
        return []
    return [face for face in (_face(entry) for entry in found) if face is not None]


def _overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """How much two frames (x, y, w, h) cover each other: 0 apart, 1 identical."""
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    if right <= left or bottom <= top:
        return 0.0
    shared = (right - left) * (bottom - top)
    return shared / (a[2] * a[3] + b[2] * b[3] - shared)


def _pair(first: list[_Face], second: list[_Face]) -> dict[int, int]:
    """Which entry of ``second`` is the same face as each entry of ``first``: best overlaps first, each once."""
    pairs = sorted(
        ((_overlap(a.box, b.box), i, j) for i, a in enumerate(first) for j, b in enumerate(second)),
        # ties are broken the same way whichever list is called first
        key=lambda p: (-p[0], *sorted((first[p[1]].sort_key(), second[p[2]].sort_key()))),
    )
    out: dict[int, int] = {}
    taken: set[int] = set()
    for overlap, i, j in pairs:
        if overlap < SAME_FACE:
            break
        if i not in out and j not in taken:
            out[i] = j
            taken.add(j)
    return out


def _three_way(base, mine, theirs):
    """One value changed on one side only: that side's. The same on both: that. Else ``_BOTH``."""
    if mine == theirs or theirs == base:
        return mine
    if mine == base:
        return theirs
    return _BOTH


def _one_face(base: _Face | None, mine: _Face | None, theirs: _Face | None, answer: str | None):
    """The combined entry for one face (None = no entry), and a clash (frame, name here, name there) or None."""
    b_what = base.what() if base else None
    m_what = mine.what() if mine else None
    t_what = theirs.what() if theirs else None
    if m_what == t_what:
        if mine is None or theirs is None:
            return None, None
        return _blend(base, mine, theirs, _spelling(base.name if base else None, mine.name, theirs.name)), None
    if t_what == b_what:
        return mine, None
    if m_what == b_what:
        return theirs, None
    # Both sides said something new about this face.
    if mine is None or theirs is None:
        return mine or theirs, None  # removed here, changed there: the change is kept
    b_name = base.name if base else ""
    name = _three_way(b_name.casefold(), mine.name.casefold(), theirs.name.casefold())
    if name is _BOTH:
        if answer == MINE:
            chosen = mine.name
        elif answer == THEIRS:
            chosen = theirs.name
        else:
            return None, (_frame_of(mine, theirs, base).box, mine.name, theirs.name)
    else:
        chosen = mine.name if name == mine.name.casefold() else theirs.name
        if mine.name.casefold() == theirs.name.casefold():
            chosen = _spelling(b_name if base else None, mine.name, theirs.name)
    return _blend(base, mine, theirs, chosen), None


def _spelling(base: str | None, a: str | None, b: str | None) -> str:
    """One spelling for a name both sides have, the same whichever side is ``a``: the one that changed since
    the last sync, else the smaller."""
    if a is None or b is None:
        return a if b is None else b  # type: ignore[return-value]
    if a == b or b == base:
        return a
    if a == base:
        return b
    return min(a, b)


def _blend(base: _Face | None, mine: _Face, theirs: _Face, name: str) -> _Face:
    """One entry for a face both sides have, called ``name``: refusals added on either side stay, refusals
    taken back on either side go, hidden on either side is hidden."""
    b_rej = {n.casefold(): n for n in base.rejected} if base else {}
    m_rej = {n.casefold(): n for n in mine.rejected}
    t_rej = {n.casefold(): n for n in theirs.rejected}
    keys = sorted(k for k in set(m_rej) | set(t_rej) if (k in m_rej and k in t_rej) or k not in b_rej)
    rejected = tuple(_spelling(b_rej.get(k), m_rej.get(k), t_rej.get(k)) for k in keys if k != name.casefold())
    b_hidden = base.hidden if base else False
    hidden = _three_way(b_hidden, mine.hidden, theirs.hidden)
    frame = _frame_of(mine, theirs, base)
    return _Face(frame.box, name, rejected, bool(hidden), mine.manual or theirs.manual)


def _frame_of(mine: _Face | None, theirs: _Face | None, base: _Face | None) -> _Face | None:
    """Which entry's frame the combined face keeps: the last sync's when it had one, else the smaller of the
    two by a fixed order, so both sides choose the same."""
    if mine is None or theirs is None:
        return mine or theirs
    if base is not None:
        if mine.box == base.box:
            return mine
        if theirs.box == base.box:
            return theirs
    return min(mine, theirs, key=_Face.sort_key)


def merge_faces(base: list, mine: list, theirs: list, answer: str | None = None):
    """The combined ``faces`` list (as the sidecar stores it), and the faces that got two different names."""
    b, m, t = (_faces({FACES: side}) for side in (base, mine, theirs))
    mine_of, theirs_of = _pair(b, m), _pair(b, t)
    used_m, used_t = set(mine_of.values()), set(theirs_of.values())
    rows: list[tuple[_Face | None, _Face | None, _Face | None]] = []
    for i, face in enumerate(b):
        rows.append((face, m[mine_of[i]] if i in mine_of else None, t[theirs_of[i]] if i in theirs_of else None))
    new_m = [face for j, face in enumerate(m) if j not in used_m]
    new_t = [face for j, face in enumerate(t) if j not in used_t]
    twins = _pair(new_m, new_t)  # the same new face, touched on both sides
    twin_t = set(twins.values())
    both_new = [(None, new_m[i], new_t[j]) for i, j in twins.items()]
    only_m = [(None, face, None) for i, face in enumerate(new_m) if i not in twins]
    only_t = [(None, None, face) for j, face in enumerate(new_t) if j not in twin_t]

    def row_key(row) -> tuple:
        return min(face.sort_key() for face in row if face is not None)

    rows += sorted([*both_new, *only_m, *only_t], key=row_key)
    out, clashes = [], []
    for base_face, mine_face, theirs_face in rows:
        face, clash = _one_face(base_face, mine_face, theirs_face, answer)
        if clash is not None:
            clashes.append(clash)
        elif face is not None:
            out.append(face.to_dict())
    return out, tuple(clashes)


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------
def merge(
    base: bytes | None,
    mine: bytes | None,
    theirs: bytes | None,
    answers: Mapping[str, str] | None = None,
) -> Merged:
    """Combine this device's settings file (``mine``) and the storage's (``theirs``), both changed since the
    last sync (``base``; None when there was no file then, or no last sync). None stands for "no file".

    ``answers`` holds the owner's choices for earlier clashes: ``{part: MINE or THEIRS}``. With every clash
    answered the result has none.
    """
    answers = answers or {}
    if mine == theirs or theirs == base:
        return Merged(mine)
    if mine == base:
        return Merged(theirs)
    try:
        b = _parse(base)
    except _Unreadable:
        b = {}  # a damaged last-synced copy says nothing: compare as if there had been none
    try:
        m, t = _parse(mine), _parse(theirs)
    except _Unreadable:
        chosen = answers.get(FILE)
        if chosen in (MINE, THEIRS):
            return Merged(mine if chosen == MINE else theirs)
        return Merged(None, (Clash(FILE),))

    out: dict = {}
    clashes: list[Clash] = []

    def decide(part: str, value_b, value_m, value_t) -> object:
        value = _three_way(value_b, value_m, value_t)
        if value is not _BOTH:
            return value
        chosen = answers.get(part)
        if chosen in (MINE, THEIRS):
            return value_m if chosen == MINE else value_t
        clashes.append(Clash(part))
        return None

    def edits_of(data: Mapping):
        found = data.get(EDITS)
        return found if isinstance(found, dict) and found else None

    out[EDITS] = decide(EDITS, edits_of(b), edits_of(m), edits_of(t))

    tags_b, tags_m, tags_t = _tags(b), _tags(m), _tags(t)
    out[TAGS] = merge_tags(tags_b, tags_m, tags_t)

    faces, named_twice = merge_faces(b.get(FACES) or [], m.get(FACES) or [], t.get(FACES) or [], answers.get(FACES))
    out[FACES] = faces
    if named_twice:
        clashes.append(Clash(FACES, named_twice))

    # Parts a newer app wrote: carried along, never dropped; changed on both sides is a clash of its own.
    other_clash = False
    for name in sorted((set(b) | set(m) | set(t)) - set(_KNOWN)):
        value = _three_way(b.get(name), m.get(name), t.get(name))
        if value is _BOTH:
            chosen = answers.get(OTHER)
            value = (m if chosen == MINE else t).get(name) if chosen in (MINE, THEIRS) else None
            other_clash = other_clash or chosen not in (MINE, THEIRS)
        out[name] = value
    if other_clash:
        clashes.append(Clash(OTHER))

    versions = [v for v in (m.get("version"), t.get("version")) if isinstance(v, int) and not isinstance(v, bool)]
    out["version"] = max(versions, default=1)
    if clashes:
        return Merged(None, tuple(clashes))
    return Merged(encode(out))


__all__ = [
    "Clash",
    "EDITS",
    "FACES",
    "FILE",
    "MINE",
    "Merged",
    "OTHER",
    "TAGS",
    "THEIRS",
    "encode",
    "merge",
    "merge_faces",
    "merge_tags",
]
