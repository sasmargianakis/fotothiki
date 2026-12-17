"""Where things are on the storage, and the library's format. No Qt in this module.

Everything outside ``.fotothiki-storage`` is the library as plain files. Everything of ours is inside it
(``docs/design/storage-sync.md``, section 2). This module only makes and reads names; it never touches a storage.
"""

from __future__ import annotations

import calendar
import json
import re
import secrets
import time
from dataclasses import dataclass

from ..storage.base import AREA, HELD

FORMAT = 1  # the layout this app writes and the highest one it reads

FORMAT_FILE = f"{AREA}/format.json"
DEVICES = f"{AREA}/devices"
LOG = f"{AREA}/log"
INDEX = f"{AREA}/index"
PREVIEWS = f"{AREA}/previews"
# Bump for incompatible changes to rendering or encoding. Legacy thumbnail names stay stable.
DISPLAYS = f"{AREA}/display/v1"
THUMBS = f"{AREA}/thumbs"
STAGING = f"{AREA}/staging"
SCRATCH = f"{AREA}/scratch"  # Test connection works here and cleans up after itself

LOG_SUFFIX = ".jsonl.gz"
_DEVICE_ID = re.compile(r"^[0-9a-f]{16}$")
_LIBRARY_ID = re.compile(r"^[0-9a-f]{32}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_LOG_NAME = re.compile(r"^(\d{8})\.jsonl\.gz$")
_EDITS = re.compile(r"^[0-9a-f]{1,40}$")
_BATCH = re.compile(r"^(\d{8}T\d{6}Z)_([0-9a-f]{16})$")


class LayoutError(Exception):
    """A name or a file of ours on the storage is not what this app writes."""


class NewerFormat(LayoutError):
    """The storage was written by a newer app. This app must not touch it."""


def new_library_id() -> str:
    return secrets.token_hex(16)


def new_device_id() -> str:
    return secrets.token_hex(8)


def is_device_id(text: str) -> bool:
    return isinstance(text, str) and bool(_DEVICE_ID.match(text))


def is_library_id(text: str) -> bool:
    return isinstance(text, str) and bool(_LIBRARY_ID.match(text))


def is_hash(text: str) -> bool:
    return isinstance(text, str) and bool(_HASH.match(text))


def _device(device: str) -> str:
    if not is_device_id(device):
        raise LayoutError("That is not a device id.")
    return device


def device_file(device: str) -> str:
    return f"{DEVICES}/{_device(device)}/device.json"


def log_folder(device: str) -> str:
    return f"{LOG}/{_device(device)}"


def log_file(device: str, number: int) -> str:
    """The device's record file with that number (1 is its first)."""
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 99_999_999:
        raise LayoutError("A record file's number is between 1 and 99999999.")
    return f"{log_folder(device)}/{number:08d}{LOG_SUFFIX}"


def log_number(name: str) -> int | None:
    """The number in a record file's name (``00000042.jsonl.gz`` -> 42); None for any other name."""
    match = _LOG_NAME.match(name)
    return int(match.group(1)) if match and int(match.group(1)) >= 1 else None


def index_folder(device: str) -> str:
    return f"{INDEX}/{_device(device)}"


def index_file(device: str, number: int) -> str:
    """The device's index file with that number (1 is its first; a newer one has a higher number). Its name has
    the form of a record file's; ``log_number`` reads it."""
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 99_999_999:
        raise LayoutError("An index file's number is between 1 and 99999999.")
    return f"{index_folder(device)}/{number:08d}{LOG_SUFFIX}"


def staging_folder(device: str) -> str:
    return f"{STAGING}/{_device(device)}"


def held_batch(stamp: str, device: str) -> str:
    """The storage's holding batch of one sync: ``held/20261212T101500Z_<device>`` (UTC, from the device)."""
    name = f"{stamp}_{_device(device)}"
    if not _BATCH.match(name):
        raise LayoutError("A holding batch is named after a UTC time like 20261212T101500Z.")
    return f"{HELD}/{name}"


def parse_batch(name: str) -> tuple[str, str] | None:
    """(time stamp, device id) of a holding batch's folder name; None for any other name."""
    match = _BATCH.match(name)
    return (match.group(1), match.group(2)) if match else None


def batch_time(name: str) -> float | None:
    """When a holding batch was begun, by the clock of the device that named it (seconds since 1970 UTC).
    That clock may be wrong: this is never what a batch's 30 days are counted from."""
    parsed = parse_batch(name)
    if parsed is None:
        return None
    try:
        return float(calendar.timegm(time.strptime(parsed[0], "%Y%m%dT%H%M%SZ")))
    except ValueError:
        return None


def _hashed(folder: str, fingerprint: str, suffix: str) -> str:
    if not is_hash(fingerprint):
        raise LayoutError("That is not a fingerprint.")
    return f"{folder}/{fingerprint[:2]}/{fingerprint}{suffix}"


def preview_file(fingerprint: str) -> str:
    """The unedited preview of the original with that fingerprint (``core/preview.py``)."""
    return _hashed(PREVIEWS, fingerprint, ".png")


def preview_fingerprint(path: str) -> str | None:
    """The fingerprint a path in ``PREVIEWS`` is the preview of, or None for anything else."""
    name = path.rsplit("/", 1)[-1]
    if not name.endswith(".png"):
        return None
    fingerprint = name[: -len(".png")]
    return fingerprint if is_hash(fingerprint) and path == preview_file(fingerprint) else None


def thumb_file(fingerprint: str, edits: str = "") -> str:
    """The thumbnail of that original as it looks with the edits whose short code is ``edits`` ("" = none)."""
    if edits and not _EDITS.match(edits):
        raise LayoutError("That is not an edits code.")
    return _hashed(THUMBS, fingerprint, f".{edits}.jpg" if edits else ".jpg")


def display_file(fingerprint: str, edits: str = "") -> str:
    """The edited browsing image. Never use as an unedited source."""
    if edits and not _EDITS.fullmatch(edits):
        raise LayoutError("That is not an edits code.")
    return _hashed(DISPLAYS, fingerprint, f".{edits}.webp" if edits else ".webp")


def thumb_name(path: str) -> tuple[str, str] | None:
    """(fingerprint, edits code) of a path in ``THUMBS``, or None for anything else."""
    name = path.rsplit("/", 1)[-1]
    if not name.endswith(".jpg"):
        return None
    fingerprint, _dot, edits = name[: -len(".jpg")].partition(".")
    if not is_hash(fingerprint) or (edits and not _EDITS.match(edits)):
        return None
    return (fingerprint, edits) if path == thumb_file(fingerprint, edits) else None


def is_ours(path: str) -> bool:
    """True for ``.fotothiki-storage`` itself and everything in it: never part of the library."""
    return path == AREA or path.startswith(AREA + "/")


@dataclass(frozen=True)
class FormatInfo:
    """``format.json``: written once, when the first device turns sync on."""

    library_id: str
    created: str  # UTC, ISO, for people
    format: int = FORMAT

    def encode(self) -> bytes:
        data = {"format": self.format, "library_id": self.library_id, "created": self.created}
        return (json.dumps(data, indent=2) + "\n").encode("utf-8")

    @classmethod
    def decode(cls, raw: bytes) -> "FormatInfo":
        """Read ``format.json``. ``NewerFormat`` when a newer app wrote it; ``LayoutError`` when it is not ours."""
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise LayoutError("The storage's format file cannot be read.") from exc
        if not isinstance(data, dict):
            raise LayoutError("The storage's format file cannot be read.")
        number = data.get("format")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise LayoutError("The storage's format file cannot be read.")
        if number > FORMAT:
            raise NewerFormat("This storage was set up by a newer version of the app. Update the app to use it.")
        library_id = data.get("library_id")
        if not is_library_id(library_id):
            raise LayoutError("The storage's format file cannot be read.")
        created = data.get("created")
        return cls(library_id, created if isinstance(created, str) else "", number)
