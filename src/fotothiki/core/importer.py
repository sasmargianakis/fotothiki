"""Copying photos from a camera card into day folders. No Qt in this module.

The card is only ever read: its ``DCIM`` tree is scanned for photos (everything else, videos included,
is not a photo and is ignored), each photo's date comes from its EXIF header, a plan says which day folder
every file goes to, and the copy writes to a temporary name first so a cancelled run leaves no half files.
Files imported before are remembered in a small ledger so the same card can be imported again safely.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import neversync
from .library import IMAGE_EXTENSIONS
from .move import publish_new
from .paths import config_dir
from .proc import system_env
from . import fsutil

LAYOUT_YEAR_DAY = "year_day"
LAYOUT_DAY = "day"
LAYOUTS = (LAYOUT_YEAR_DAY, LAYOUT_DAY)

LEDGER_NAME = "import_ledger.json"
PART_SUFFIX = neversync.PART_SUFFIX  # no sync ever carries a name like this; the earlier ".lrimport-part" is listed there too
_CHUNK = 2 * 1024 * 1024

_TAG_EXIF_IFD = 0x8769
_TAG_DATE_ORIGINAL = 0x9003


# ---------------------------------------------------------------------------------------------
# The card


@dataclass(frozen=True)
class CardFile:
    path: Path
    size: int
    taken: datetime  # EXIF DateTimeOriginal, else the file's modification time (local, naive)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def day(self) -> date:
        return self.taken.date()


def find_dcim(mount: Path) -> Path | None:
    """The ``DCIM`` folder at the root of ``mount`` (any capitalisation), or None."""
    try:
        with os.scandir(mount) as it:
            for entry in it:
                if entry.name.upper() == "DCIM" and entry.is_dir():
                    return Path(entry.path)
    except OSError:
        pass
    return None


def _read_ifd(f, offset: int, end: str) -> dict[int, tuple[int, int, int]]:
    """``{tag: (type, count, value-or-offset)}`` for the IFD at ``offset``; empty when it cannot be read."""
    f.seek(offset)
    raw = f.read(2)
    if len(raw) < 2:
        return {}
    (count,) = struct.unpack(end + "H", raw)
    if count > 2000:
        return {}
    data = f.read(count * 12)
    found = {}
    for i in range(len(data) // 12):
        tag, kind, n, value = struct.unpack(end + "HHII", data[i * 12:i * 12 + 12])
        found[tag] = (kind, n, value)
    return found


def _read_tiff_date(f) -> datetime | None:
    """DateTimeOriginal from a TIFF-structured file (TIFF, DNG, ARW, NEF, CR2 ...): two small reads, no pixels."""
    f.seek(0)
    head = f.read(8)
    if len(head) < 8 or head[:2] not in (b"II", b"MM") or head[2:4] not in (b"*\x00", b"\x00*"):
        return None
    end = "<" if head[:2] == b"II" else ">"
    (first,) = struct.unpack(end + "I", head[4:8])
    pointer = _read_ifd(f, first, end).get(_TAG_EXIF_IFD)
    if pointer is None or pointer[0] != 4:
        return None
    entry = _read_ifd(f, pointer[2], end).get(_TAG_DATE_ORIGINAL)
    if entry is None or entry[0] != 2 or entry[1] < 19 or entry[1] > 64:
        return None
    f.seek(entry[2])
    return _parse_exif_date(f.read(19).decode("ascii", "replace"))


def _parse_exif_date(text: str) -> datetime | None:
    try:
        return datetime.strptime(text.strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def _read_pillow_date(path: Path) -> datetime | None:
    from PIL import Image  # imported here: only JPEG and friends need it, and it is slow to import

    with Image.open(path) as im:  # reads the header only, never the pixels
        exif = im.getexif()
        text = exif.get_ifd(_TAG_EXIF_IFD).get(_TAG_DATE_ORIGINAL)
    return _parse_exif_date(text) if isinstance(text, str) else None


def date_taken(path: Path, mtime: float | None = None) -> datetime:
    """When the photo was taken: EXIF DateTimeOriginal, else the file's modification time."""
    found: datetime | None = None
    try:
        with open(path, "rb") as f:
            found = _read_tiff_date(f)
        if found is None and path.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png"):
            found = _read_pillow_date(path)
    except Exception:  # an unreadable header is not an error: the modification time is the fallback
        found = None
    if found is not None:
        return found
    if mtime is None:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
    return datetime.fromtimestamp(mtime).replace(microsecond=0)


def scan_card(dcim: Path, cancel: threading.Event | None = None) -> list[CardFile]:
    """The photos below ``dcim``, oldest first. Videos, thumbnails and anything else are ignored."""
    found: list[CardFile] = []
    stack = [Path(dcim)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if cancel is not None and cancel.is_set():
                return found
            if entry.name.startswith("."):  # macOS "._DSC01234.JPG" droppings and the like
                continue
            path = Path(entry.path)
            try:
                if entry.is_dir():
                    stack.append(path)
                elif path.suffix.lower() in IMAGE_EXTENSIONS and entry.is_file():
                    st = entry.stat()
                    found.append(CardFile(path, st.st_size, date_taken(path, st.st_mtime)))
            except OSError:
                continue
    found.sort(key=lambda c: (c.taken, c.name.lower(), str(c.path)))
    return found


# ---------------------------------------------------------------------------------------------
# What was imported before


def _ledger_key(name: str, size: int, taken: datetime) -> str:
    return f"{name}|{size}|{taken.isoformat(timespec='seconds')}"


_EDGE = 64 * 1024


def quick_digest(path: Path, size: int) -> str:
    """A cheap fingerprint of a file's contents: SHA-256 over its size, its first 64 KiB and its last 64 KiB.
    Raises OSError when the file cannot be read."""
    h = hashlib.sha256(str(size).encode("ascii") + b"\0")
    with open(path, "rb") as f:
        h.update(f.read(_EDGE))
        if size > 2 * _EDGE:
            f.seek(size - _EDGE)
            h.update(f.read(_EDGE))
        elif size > _EDGE:
            h.update(f.read(_EDGE))  # the rest of a file shorter than two edges
    return h.hexdigest()


class Ledger:
    """Files imported earlier, keyed by (original file name, size, date taken), plus a quick content
    fingerprint per import so two different photos with the same key are not mistaken for one. Lives in the
    config folder.

    File format (version 2): ``{"version": 2, "imported": [keys...], "digests": {key: [digest, ...]}}``. Every
    key stays in ``imported`` so older app versions can still read the file; a version 1 file has no
    ``digests``, and its keys count as imported on the key alone."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else config_dir() / LEDGER_NAME
        self._keys: set[str] = set()
        self._digests: dict[str, list[str]] = {}
        self._dirty = False
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            keys = {str(k) for k in data.get("imported", [])}
            digests: dict[str, list[str]] = {}
            raw = data.get("digests", {})
            if isinstance(raw, dict):
                for key, values in raw.items():
                    if isinstance(values, list) and values and str(key) in keys:
                        digests[str(key)] = [str(v) for v in values]
            self._keys, self._digests = keys, digests
        except (OSError, ValueError, AttributeError, TypeError):
            self._keys, self._digests = set(), {}  # a missing or damaged ledger only means files may be offered again

    def __len__(self) -> int:
        return len(self._keys)

    def contains(self, name: str, size: int, taken: datetime) -> bool:
        """True when some file with this name, size and date taken was imported. Says nothing about the
        contents; use ``has`` to ask about a particular card file."""
        return _ledger_key(name, size, taken) in self._keys

    def has(self, file: CardFile) -> bool:
        """Was this card file imported before? With a recorded fingerprint the file's contents must match it
        (a file that cannot be read is offered again); an old entry without one counts on the key alone."""
        key = _ledger_key(file.name, file.size, file.taken)
        with self._lock:
            if key not in self._keys:
                return False
            known = self._digests.get(key)
            known = list(known) if known else None
        if known is None:
            return True
        try:
            return quick_digest(file.path, file.size) in known
        except OSError:
            return False

    def add(self, file: CardFile) -> None:
        """Remember an imported card file. Nothing is recorded when its contents cannot be read."""
        try:
            digest = quick_digest(file.path, file.size)
        except OSError:
            return
        key = _ledger_key(file.name, file.size, file.taken)
        with self._lock:
            self._keys.add(key)
            digests = self._digests.setdefault(key, [])
            if digest not in digests:
                digests.append(digest)
            self._dirty = True

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            data = {"version": 2, "imported": sorted(self._keys), "digests": {k: self._digests[k] for k in sorted(self._digests)}}
            tmp.write_text(json.dumps(data), encoding="utf-8", newline="\n")
            fsutil.replace(tmp, self.path)
            self._dirty = False


def split_imported(files: list[CardFile], ledger: Ledger) -> tuple[list[CardFile], list[CardFile]]:
    """``(new, already imported)`` according to the ledger."""
    new, old = [], []
    for f in files:
        (old if ledger.has(f) else new).append(f)
    return new, old


# ---------------------------------------------------------------------------------------------
# The plan


@dataclass(frozen=True)
class PlannedFile:
    source: CardFile
    target: Path  # final path, after any "-2" for a name clash


@dataclass
class DayPlan:
    day: date
    folder: Path
    files: list[PlannedFile] = field(default_factory=list)
    skipped: int = 0  # photos of this day already in the folder (same name, size and contents)

    @property
    def size(self) -> int:
        return sum(p.source.size for p in self.files)

    @property
    def exists(self) -> bool:
        return self.folder.is_dir()


@dataclass
class ImportPlan:
    days: list[DayPlan]

    @property
    def files(self) -> list[PlannedFile]:
        return [p for d in self.days for p in d.files]

    @property
    def count(self) -> int:
        return sum(len(d.files) for d in self.days)

    @property
    def size(self) -> int:
        return sum(d.size for d in self.days)

    @property
    def skipped(self) -> int:
        return sum(d.skipped for d in self.days)


_BAD_NAME_CHARS = re.compile(r'[\x00-\x1f/\\:*?"<>|]')


def clean_name(text: str) -> str:
    """A day's optional name, made safe to use as part of a folder name."""
    text = _BAD_NAME_CHARS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip().strip(".")
    return text.strip()


def day_folder_name(day: date, name: str = "") -> str:
    """``03-12-2026`` or ``03-12-2026 Harbour walk``."""
    base = day.strftime("%d-%m-%Y")
    name = clean_name(name)
    return f"{base} {name}" if name else base


def day_folder(base: Path, day: date, name: str = "", layout: str = LAYOUT_YEAR_DAY) -> Path:
    folder = Path(base)
    if layout == LAYOUT_YEAR_DAY:
        folder = folder / f"{day.year:04d}"
    return folder / day_folder_name(day, name)


def _existing_files(folder: Path) -> dict[str, tuple[Path, int]]:
    """Lower-cased name -> (path, size) of the files already in ``folder`` (nothing when it does not exist)."""
    found: dict[str, tuple[Path, int]] = {}
    try:
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    if entry.is_file():
                        found[entry.name.lower()] = (Path(entry.path), entry.stat().st_size)
                except OSError:
                    continue
    except OSError:
        pass
    return found


def same_contents(a: Path, b: Path) -> bool:
    """True when both files have the same bytes (read in chunks, stops at the first difference). A file that
    cannot be read counts as different."""
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                ca, cb = fa.read(_CHUNK), fb.read(_CHUNK)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def _source_group(f: CardFile) -> tuple[Path, str]:
    return f.path.parent, f.path.stem.lower()


def _clash_free(unit: list[CardFile], taken: set[str], owners: dict[str, tuple[Path, str]]) -> list[str]:
    """Names for the files of one RAW+JPEG pair (same stem): all get the same ``-2``, ``-3`` ... if any clashes."""
    group = _source_group(unit[0])
    n = 1
    while True:
        suffix = "" if n == 1 else f"-{n}"
        stem = group[1] + suffix
        names = [f"{f.path.stem}{suffix}{f.path.suffix}" for f in unit]
        if owners.get(stem, group) == group and not any(name.lower() in taken for name in names):
            owners[stem] = group
            return names
        n += 1


def plan_import(
    files: list[CardFile],
    base: Path,
    layout: str = LAYOUT_YEAR_DAY,
    names: dict[date, str] | None = None,
) -> ImportPlan:
    """Which file goes where. Photos that already sit in their day folder (same name, size and, checked byte
    for byte, same contents) are skipped; a different file with a taken name (or the same name and size but
    other contents) gets ``-2``, ``-3`` ... (a RAW and its JPEG keep the same stem).
    Looks at the target folders but changes nothing."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}")
    names = names or {}
    by_day: dict[date, list[CardFile]] = {}
    for f in files:
        by_day.setdefault(f.day, []).append(f)
    days: list[DayPlan] = []
    for day in sorted(by_day):
        folder = day_folder(base, day, names.get(day, ""), layout)
        plan = DayPlan(day, folder)
        existing = _existing_files(folder)
        taken = set(existing)
        # Reserve stems as well as file names. Unrelated X.ARW and X.JPG would become partners after import.
        owners: dict[str, tuple[Path, str]] = {}
        units: list[list[CardFile]] = []
        open_units: dict[tuple[Path, str], list[list[CardFile]]] = {}
        for f in sorted(by_day[day], key=lambda c: (c.path.stem.lower(), c.name.lower(), str(c.path))):
            group = _source_group(f)
            there = existing.get(f.name.lower())
            if there is not None and there[1] == f.size and same_contents(f.path, there[0]):
                plan.skipped += 1
                owners.setdefault(group[1], group)
                continue
            for unit in open_units.setdefault(group, []):
                if all(u.path.suffix.lower() != f.path.suffix.lower() for u in unit):
                    unit.append(f)
                    break
            else:
                unit = [f]
                open_units[group].append(unit)
                units.append(unit)
        for unit in units:
            for f, name in zip(unit, _clash_free(unit, taken, owners)):
                taken.add(name.lower())
                plan.files.append(PlannedFile(f, folder / name))
        plan.files.sort(key=lambda p: (p.source.taken, p.target.name.lower()))
        days.append(plan)
    return ImportPlan(days)


# ---------------------------------------------------------------------------------------------
# Copying


@dataclass
class ImportReport:
    copied: list[Path] = field(default_factory=list)  # target paths, in the order they were written
    failed: list[tuple[Path, str]] = field(default_factory=list)  # (card file, reason)
    cancelled: bool = False
    folders: list[Path] = field(default_factory=list)  # day folders that received at least one file, oldest day first
    bytes: int = 0

    @property
    def imported(self) -> int:
        return len(self.copied)


# files_done, files_total, bytes_done, bytes_total, target
Progress = Callable[[int, int, int, int, Path], None]


def _discard(path: Path) -> None:
    try:
        fsutil.remove_file(path)
    except FileNotFoundError:
        pass


def _copy_one(src: Path, target: Path, cancel: threading.Event, on_bytes: Callable[[int], None]) -> bool:
    """Copy ``src`` to ``target`` through a temporary name. False when cancelled (nothing is left behind).
    A target that exists, or appears while copying, is never overwritten: FileExistsError, temp file removed.
    The final name appears only when the copy is whole (``publish_new``), never as an empty file while it
    runs, and the temporary name is one no sync carries, so a program killed in the middle leaves nothing
    that a sync would copy."""
    if os.path.lexists(target):
        raise FileExistsError(f"{target.name} is already in {target.parent.name}")
    # Create exclusively and write through that handle. Two imports must never share a partial copy.
    fout = tempfile.NamedTemporaryFile(mode="wb", dir=target.parent, prefix=".", suffix=PART_SUFFIX, delete=False)
    tmp = Path(fout.name)
    try:
        with fout, open(src, "rb") as fin:
            while True:
                if cancel.is_set():
                    break
                chunk = fin.read(_CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                on_bytes(len(chunk))
        if cancel.is_set():
            _discard(tmp)
            return False
        shutil.copystat(src, tmp)  # keeps the modification time
        try:  # fails if something took the name while we were copying
            publish_new(tmp, target)
        except FileExistsError:
            raise FileExistsError(f"{target.name} is already in {target.parent.name}") from None
        return True
    except BaseException:
        try:
            _discard(tmp)
        except OSError:
            pass
        raise


def run_import(
    plan: ImportPlan,
    ledger: Ledger | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ImportReport:
    """Copy every planned file. Never writes to the card. A file that fails is reported and the rest go on."""
    cancel = cancel or threading.Event()
    report = ImportReport()
    items = plan.files
    total_files, total_bytes = len(items), plan.size
    done_bytes = 0
    folders: dict[Path, None] = {}
    for index, item in enumerate(items):
        if cancel.is_set():
            break
        item.target.parent.mkdir(parents=True, exist_ok=True)
        base = done_bytes

        def on_bytes(n: int, item=item) -> None:
            nonlocal done_bytes
            done_bytes += n
            if progress is not None:
                progress(index, total_files, done_bytes, total_bytes, item.target)

        try:
            ok = _copy_one(item.source.path, item.target, cancel, on_bytes)
        except Exception as exc:
            done_bytes = base + item.source.size
            report.failed.append((item.source.path, str(exc) or type(exc).__name__))
            continue
        if not ok:
            break
        done_bytes = base + item.source.size
        report.copied.append(item.target)
        report.bytes += item.source.size
        folders[item.target.parent] = None
        if ledger is not None:
            ledger.add(item.source)
        if progress is not None:
            progress(index + 1, total_files, done_bytes, total_bytes, item.target)
    report.cancelled = cancel.is_set() and len(report.copied) + len(report.failed) < total_files
    report.folders = [d.folder for d in plan.days if d.folder in folders]
    if ledger is not None:
        try:
            ledger.save()
        except OSError:
            pass
    return report


# ---------------------------------------------------------------------------------------------
# Eject


def _device_for_mount(mount: Path) -> str:
    """The block device mounted at ``mount`` (Linux), "" when unknown."""
    from .volumes import _parse_mountinfo

    try:
        text = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for point, _fstype, source in _parse_mountinfo(text):
        if point == mount and source.startswith("/dev/"):
            return source
    return ""


def _run(cmd: list[str], run) -> tuple[bool, str]:
    try:
        done = run(cmd, capture_output=True, text=True, timeout=60, env=system_env())
    except FileNotFoundError:
        return False, f"{cmd[0]} is not installed"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc) or type(exc).__name__
    if done.returncode == 0:
        return True, ""
    text = (done.stderr or done.stdout or "").strip().splitlines()
    return False, text[-1] if text else f"{cmd[0]} stopped with code {done.returncode}"


def eject_card(mount: Path, platform: str | None = None, run=subprocess.run) -> tuple[bool, str]:
    """Unmount (and power off) the card at ``mount``. Returns ``(ok, message)``; never raises."""
    import sys

    platform = platform or sys.platform
    mount = Path(mount)
    if platform == "win32":
        return False, EJECT_HINT_WINDOWS
    try:
        if platform == "darwin":
            return _run(["diskutil", "eject", str(mount)], run)
        if platform.startswith("linux"):
            device = _device_for_mount(mount)
            problem = ""
            if device:
                ok, problem = _run(["udisksctl", "unmount", "-b", device], run)
                if ok:
                    off_ok, off_msg = _run(["udisksctl", "power-off", "-b", device], run)
                    if off_ok:
                        return True, ""
                    return True, f"Unmounted; it can be removed. ({off_msg})"
            ok, gio_problem = _run(["gio", "mount", "-e", str(mount)], run)
            if ok:
                return True, ""
            return False, problem or gio_problem
    except Exception as exc:  # whatever happens, the caller shows a message
        return False, str(exc) or type(exc).__name__
    return False, "Ejecting is not supported on this system"


# Windows has no eject here: the owner uses the taskbar's Safely Remove Hardware.
EJECT_HINT_WINDOWS = "Use Safely Remove Hardware in the taskbar before taking the card out."


# ---------------------------------------------------------------------------------------------
# Text for the screens

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def date_range_text(first: date, last: date) -> str:
    """``3 Dec 2026``, ``2 – 3 Dec 2026``, ``28 Nov – 3 Dec 2026`` or ``28 Dec 2025 – 3 Jan 2026``."""
    if first > last:
        first, last = last, first
    month = _MONTHS[last.month - 1]
    if first == last:
        return f"{last.day} {month} {last.year}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day} – {last.day} {month} {last.year}"
    if first.year == last.year:
        return f"{first.day} {_MONTHS[first.month - 1]} – {last.day} {month} {last.year}"
    return f"{first.day} {_MONTHS[first.month - 1]} {first.year} – {last.day} {month} {last.year}"


def size_text(size: int, unit_of: int | None = None) -> str:
    """``3.1 GB``, ``420 MB`` or ``12 KB``. With ``unit_of`` the unit is chosen for that size but not shown."""
    ref = size if unit_of is None else unit_of
    if ref >= 1_000_000_000:
        number, unit = f"{size / 1e9:.1f}", "GB"
    elif ref >= 1_000_000:
        number, unit = f"{size / 1e6:.0f}", "MB"
    else:
        number, unit = f"{size / 1e3:.0f}", "KB"
    return number if unit_of is not None else f"{number} {unit}"
