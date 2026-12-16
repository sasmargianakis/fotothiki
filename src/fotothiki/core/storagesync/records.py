"""Change records: who changed what, and what it replaced. No Qt in this module.

Every device writes its changes to the storage as numbered record files that never change afterwards, and only
that device writes them (``docs/design/storage-sync.md``, sections 1 and 2). A record names the versions it
replaces in ``prev``. The **current versions** of a path are the records for it that no other record names:
one in the normal case, several when two devices changed it without knowing of each other.

This module is the file format and that one rule. It touches no storage and no disk.

- ``Record`` and ``Header``; ``encode`` and ``decode`` (a compressed file, one JSON object per line, the header
  first; the same bytes for the same content, so "is this the file I wrote?" is a comparison of bytes).
- ``supersede``: the current versions of one path after one more record.
- ``agreed``: the single version a path has, or None while its versions differ.
- ``ready``: whether a record file can be taken into account yet (everything its writer had read is here).
- ``Versions``: the rule applied to whole files, in memory. The device's database does the same with
  ``supersede``; this class is the reference the tests compare it with.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from ..storage.base import BadPath, Stamp, clean_path
from .layout import FORMAT, LayoutError, NewerFormat, is_device_id, is_hash, is_ours

FILE, FOLDER, GONE = "file", "folder", "gone"
KINDS = (FILE, FOLDER, GONE)
LOG, INDEX = "log", "index"

MAX_INLINE = 256 * 1024  # bytes of a settings file carried inside its record
MAX_LINE = 2 * 1024 * 1024  # no line of ours is longer; a longer one is not ours
KEEP_GONE = 365 * 24 * 3600.0  # seconds a deleted path stays in the index

_ID = re.compile(r"^([0-9a-f]{16}):(\d{1,8}):(\d{1,9})$")


class BadRecords(LayoutError):
    """A record or index file is damaged, or is not what its name says."""


def make_id(device: str, number: int, line: int) -> str:
    """The id of line ``line`` (1 is the first record) of ``device``'s record file ``number``."""
    return f"{device}:{number}:{line}"


def parse_id(record_id: str) -> tuple[str, int, int]:
    """(device, record file number, line) of a record id. ``BadRecords`` for anything else."""
    match = _ID.match(record_id) if isinstance(record_id, str) else None
    if not match or int(match.group(2)) < 1 or int(match.group(3)) < 1:
        raise BadRecords("That is not a record id.")
    return match.group(1), int(match.group(2)), int(match.group(3))


def _order(record: "Record") -> tuple[str, int, int]:
    return parse_id(record.id)


def content_hash(data: bytes) -> str:
    """The fingerprint of a file's content."""
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Record:
    """One change to one path. See the module text; the fields are the table in the design, section 2."""

    id: str
    path: str
    kind: str
    hash: str = ""  # FILE: the content's fingerprint
    size: int = 0  # FILE: its size in bytes
    mtime: float | None = None  # FILE: the file's own date, carried to the other devices
    at: float = 0.0  # when the change was made, by the device's own clock: shown to people, never compared
    prev: tuple[str, ...] = ()  # the ids of the versions this one replaces
    moved_from: str = ""  # FILE or FOLDER: the path it had before a move
    moved_to: str = ""  # GONE: the path it has after a move ("" when it was deleted)
    stamp: Stamp | None = None  # FILE: what the storage reported right after it was written
    inline: str | None = None  # FILE: a settings file's content

    def __post_init__(self) -> None:
        parse_id(self.id)
        _check_path(self.path)
        if self.kind not in KINDS:
            raise BadRecords("A record is a file, a folder or gone.")
        if not _is_number(self.at) or (self.mtime is not None and not _is_number(self.mtime)):
            raise BadRecords("A record's dates are numbers.")
        if not isinstance(self.prev, tuple):
            raise BadRecords("A record's earlier versions are a list of ids.")
        for earlier in self.prev:
            parse_id(earlier)
        if self.id in self.prev or len(set(self.prev)) != len(self.prev):
            raise BadRecords("A record cannot replace itself, or the same version twice.")
        if self.kind == FILE:
            if not is_hash(self.hash) or not _is_count(self.size):
                raise BadRecords("A file record needs a fingerprint and a size.")
        elif self.hash or self.size or self.mtime is not None or self.stamp is not None or self.inline is not None:
            raise BadRecords("Only a file record has content.")
        if self.moved_from:
            _check_path(self.moved_from)
            if self.kind == GONE or self.moved_from == self.path:
                raise BadRecords("Only something that is there can have come from another path.")
        if self.moved_to:
            _check_path(self.moved_to)
            if self.kind != GONE or self.moved_to == self.path:
                raise BadRecords("Only something that is gone can have moved to another path.")
        if self.stamp is not None and not (isinstance(self.stamp, Stamp) and _is_count(self.stamp.size)):
            raise BadRecords("A record's stamp is the storage's size and tag.")
        if self.inline is not None:
            if not isinstance(self.inline, str):
                raise BadRecords("A settings file's content is text.")
            raw = self.inline.encode("utf-8")
            if len(raw) > MAX_INLINE or len(raw) != self.size or content_hash(raw) != self.hash:
                raise BadRecords("A settings file's content does not match its fingerprint.")

    def to_json(self) -> dict:
        data: dict = {"id": self.id, "path": self.path, "kind": self.kind}
        if self.kind == FILE:
            data["hash"] = self.hash
            data["size"] = self.size
            if self.mtime is not None:
                data["mtime"] = self.mtime
            if self.stamp is not None:
                data["stamp"] = {"size": self.stamp.size, "tag": self.stamp.tag}
            if self.inline is not None:
                data["inline"] = self.inline
        if self.at:
            data["at"] = self.at
        if self.prev:
            data["prev"] = list(self.prev)
        if self.moved_from:
            data["from"] = self.moved_from
        if self.moved_to:
            data["to"] = self.moved_to
        return data

    @classmethod
    def from_json(cls, data: object) -> "Record":
        if not isinstance(data, dict):
            raise BadRecords("A record is one JSON object.")
        stamp = data.get("stamp")
        if stamp is not None:
            if not isinstance(stamp, dict) or not isinstance(stamp.get("tag", ""), str):
                raise BadRecords("A record's stamp is the storage's size and tag.")
            stamp = Stamp(stamp.get("size"), stamp.get("tag", ""))
        prev = data.get("prev", [])
        if not isinstance(prev, list):
            raise BadRecords("A record's earlier versions are a list of ids.")
        try:
            return cls(
                id=data.get("id"),
                path=data.get("path"),
                kind=data.get("kind"),
                hash=data.get("hash", ""),
                size=data.get("size", 0),
                mtime=data.get("mtime"),
                at=data.get("at", 0.0),
                prev=tuple(prev),
                moved_from=data.get("from", ""),
                moved_to=data.get("to", ""),
                stamp=stamp,
                inline=data.get("inline"),
            )
        except TypeError as exc:  # a field of the wrong type that got past the checks above
            raise BadRecords("A record has a field of the wrong kind.") from exc


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) < 1e15


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_path(path: object) -> None:
    """A record's path is a clean library path: not empty, and never inside ``.fotothiki-storage``."""
    try:
        clean = clean_path(path)  # type: ignore[arg-type]
    except BadPath as exc:
        raise BadRecords("A record's path is not a library path.") from exc
    if clean != path or clean == "" or is_ours(clean):
        raise BadRecords("A record's path is not a library path.")


def _check_seen(seen: object) -> dict[str, int]:
    if not isinstance(seen, Mapping):
        raise BadRecords("What a file's writer had read is a number per device.")
    for device, number in seen.items():
        if not is_device_id(device) or not _is_count(number):
            raise BadRecords("What a file's writer had read is a number per device.")
    return dict(seen)


@dataclass(frozen=True)
class Header:
    """The first line of a record file or an index file.

    ``seen``: for a record file, the highest record file number of each *other* device its writer had read when
    it wrote this one. For an index file, the highest number of *every* device (its writer included) that the
    index covers. ``number``: the record file's number; 0 for an index file.
    """

    device: str
    number: int
    seen: Mapping[str, int] = field(default_factory=dict)
    written: float = 0.0  # by the writer's own clock: shown to people, never compared
    kind: str = LOG
    format: int = FORMAT

    def __post_init__(self) -> None:
        if not is_device_id(self.device):
            raise BadRecords("A file's writer is a device id.")
        if self.kind not in (LOG, INDEX):
            raise BadRecords("That is neither a record file nor an index file.")
        if not _is_count(self.number) or (self.kind == LOG) != (self.number >= 1):
            raise BadRecords("A record file has a number from 1; an index file has none.")
        object.__setattr__(self, "seen", _check_seen(self.seen))
        if self.kind == LOG and self.device in self.seen:
            raise BadRecords("A record file does not list its own writer among the devices it had read.")
        if not _is_number(self.written):
            raise BadRecords("A file's date is a number.")
        if not isinstance(self.format, int) or isinstance(self.format, bool) or self.format < 1:
            raise BadRecords("A file's format is a number from 1.")

    def to_json(self) -> dict:
        return {
            "format": self.format,
            "kind": self.kind,
            "device": self.device,
            "number": self.number,
            "seen": dict(sorted(self.seen.items())),
            "written": self.written,
        }

    @classmethod
    def from_json(cls, data: object) -> "Header":
        if not isinstance(data, dict):
            raise BadRecords("The file's first line is not a header.")
        number = data.get("format")
        if isinstance(number, int) and not isinstance(number, bool) and number > FORMAT:
            raise NewerFormat("This storage was written by a newer version of the app. Update the app to use it.")
        try:
            return cls(
                device=data.get("device"),
                number=data.get("number"),
                seen=data.get("seen", {}),
                written=data.get("written", 0.0),
                kind=data.get("kind"),
                format=number,
            )
        except TypeError as exc:
            raise BadRecords("The file's first line is not a header.") from exc


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def _line(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"


def _check_log_ids(header: Header, line: int, record: Record) -> None:
    """In a record file every record is its writer's own, numbered by its line."""
    if header.kind == LOG and record.id != make_id(header.device, header.number, line):
        raise BadRecords("A record file holds only its own device's records, numbered by line.")


def encode(header: Header, records: Iterable[Record]) -> bytes:
    """The file's bytes. The same header and records always give the same bytes."""
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="") as packed:
        packed.write(_line(header.to_json()))
        for line, record in enumerate(records, start=1):
            _check_log_ids(header, line, record)
            packed.write(_line(record.to_json()))
    return out.getvalue()


def iter_decode(pieces: Iterable[bytes]) -> Iterator[Header | Record]:
    """The header, then every record, read from the file's bytes as they come: memory stays flat however
    large an index file is. ``BadRecords`` (or ``NewerFormat``) as soon as something is wrong; a file that
    ends early is wrong."""
    unpack = zlib.decompressobj(wbits=31)
    waiting = b""
    header: Header | None = None
    line = 0

    def take(raw: bytes) -> Header | Record:
        nonlocal header, line
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise BadRecords("A line of the file cannot be read.") from exc
        if header is None:
            header = Header.from_json(data)
            return header
        line += 1
        record = Record.from_json(data)
        _check_log_ids(header, line, record)
        return record

    try:
        for piece in pieces:
            waiting += unpack.decompress(piece)
            while True:
                end = waiting.find(b"\n")
                if end < 0:
                    if len(waiting) > MAX_LINE:
                        raise BadRecords("A line of the file is too long.")
                    break
                raw, waiting = waiting[:end], waiting[end + 1 :]
                yield take(raw)
        waiting += unpack.flush()
    except zlib.error as exc:
        raise BadRecords("The file is damaged.") from exc
    if not unpack.eof or unpack.unused_data or waiting:
        raise BadRecords("The file is cut short or has something after its end.")
    if header is None:
        raise BadRecords("The file is empty.")


def decode(raw: bytes) -> tuple[Header, list[Record]]:
    """The whole file at once (record files are small; for an index file use ``iter_decode``)."""
    items = iter_decode([raw])
    header = next(items)
    assert isinstance(header, Header)
    return header, [item for item in items if isinstance(item, Record)]


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
def supersede(current: Sequence[Record], incoming: Record) -> list[Record]:
    """The current versions of one path once ``incoming`` is taken into account, in a fixed order.

    ``incoming`` replaces the versions it names. A version it does not name stays: the two were made without
    knowing of each other. A record that is already among the current versions changes nothing.
    """
    if any(record.path != incoming.path for record in current):
        raise ValueError("supersede works on the versions of one path")
    if any(record.id == incoming.id for record in current):
        return sorted(current, key=_order)
    kept = [record for record in current if record.id not in incoming.prev]
    return sorted([*kept, incoming], key=_order)


def same_content(a: Record, b: Record) -> bool:
    """True when two versions are the same thing: both gone, both a folder, or files with the same content."""
    if a.kind != b.kind:
        return False
    return a.kind != FILE or (a.hash == b.hash and a.size == b.size)


def agreed(current: Sequence[Record]) -> Record | None:
    """The version a path has: its only current version, or, when several say the same, the first of them.
    None while the current versions differ (a conflict), and for a path with no version at all."""
    if not current:
        return None
    first = min(current, key=_order)
    return first if all(same_content(first, other) for other in current) else None


def ready(header: Header, cursors: Mapping[str, int]) -> bool:
    """Whether this record file can be taken into account now: it is its device's next one, and every record
    file its writer had read is already in (``cursors``: the highest number taken in per device, an index file
    counting for everything it covers)."""
    if header.kind != LOG:
        raise ValueError("ready is asked of a record file")
    if cursors.get(header.device, 0) != header.number - 1:
        return False
    return all(cursors.get(device, 0) >= number for device, number in header.seen.items())


class Versions:
    """The current versions of every path, kept in memory. The reference for the device's database.

    ``apply`` takes one record file. Files of one device go in by number; a file whose writer had read
    something that is not in yet is refused (``ready``) and tried again later, so a version is never seen
    before what it was made from.
    """

    def __init__(self) -> None:
        self.paths: dict[str, list[Record]] = {}
        self.cursors: dict[str, int] = {}

    def apply(self, header: Header, records: Iterable[Record]) -> bool:
        """Take the record file in. False (and nothing changes) when it is not ready, or was taken in before."""
        if header.kind != LOG:
            raise ValueError("apply takes a record file; an index file goes to load_index")
        if header.number <= self.cursors.get(header.device, 0) or not ready(header, self.cursors):
            return False
        for record in records:
            self.paths[record.path] = supersede(self.paths.get(record.path, ()), record)
        self.cursors[header.device] = header.number
        return True

    def load_index(self, header: Header, records: Iterable[Record]) -> None:
        """Start from an index file: replaces everything held."""
        if header.kind != INDEX:
            raise ValueError("load_index takes an index file")
        paths: dict[str, list[Record]] = {}
        for record in records:
            paths.setdefault(record.path, []).append(record)
        self.paths = {path: sorted(found, key=_order) for path, found in paths.items()}
        self.cursors = dict(header.seen)

    def current(self, path: str) -> list[Record]:
        return list(self.paths.get(path, ()))

    def conflicts(self) -> list[str]:
        """The paths whose current versions differ, sorted."""
        return sorted(path for path, found in self.paths.items() if agreed(found) is None)

    def index(self, device: str, now: float, keep_gone: float = KEEP_GONE) -> tuple[Header, list[Record]]:
        """An index file of everything held, as ``device`` would write it at ``now`` (its own clock).

        A path that is plainly gone (one version, or several that agree) and was removed longer ago than
        ``keep_gone`` is left out. A path in conflict is always kept.
        """
        header = Header(device, 0, dict(self.cursors), now, INDEX)
        records: list[Record] = []
        for path in sorted(self.paths):
            found = self.paths[path]
            one = agreed(found)
            if one is not None and one.kind == GONE and max(r.at for r in found) < now - keep_gone:
                continue
            records.extend(found)
        return header, records


def covers(index_seen: Mapping[str, int], cursors: Mapping[str, int]) -> bool:
    """True when an index file holds at least everything ``cursors`` has taken in, so a device can start from
    it without losing sight of a record it already knows."""
    return all(index_seen.get(device, 0) >= number for device, number in cursors.items())


__all__ = [
    "BadRecords",
    "FILE",
    "FOLDER",
    "GONE",
    "Header",
    "INDEX",
    "KEEP_GONE",
    "LOG",
    "Record",
    "Versions",
    "agreed",
    "content_hash",
    "covers",
    "decode",
    "encode",
    "iter_decode",
    "make_id",
    "parse_id",
    "ready",
    "same_content",
    "supersede",
]
