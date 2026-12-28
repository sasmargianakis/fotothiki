"""Storage sync for the app: runs the sync core (``core/storagesync``) off the main thread, by itself a minute
after changes stop, when the app opens and every few minutes, or on "Sync now".

The screens read what this manager offers (``status()``, ``run()``, ``storage()``, ``devices()``,
``questions()``, ...) and call its methods; they never touch the sync core, the settings file or a storage.
Everything that asks the storage or reads the library runs on a worker thread and comes back through a signal.
Until ``turn_on`` nothing is contacted and no storage code runs.

A storage login never appears in a signal, a message, a log line or a ``repr`` (``Draft`` hides its secrets).
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import shutil
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from pathlib import Path
from secrets import token_hex
from typing import TYPE_CHECKING

try:
    from PySide6.QtCore import QObject, QTimer, Signal
    _DESKTOP = True
except ImportError:  # the phone app: the same manager on core/eventloop.py's stand-ins (mobile/app, phone_sync.py)
    from .core.eventloop import QObject, QTimer, Signal
    _DESKTOP = False

from .core import fsutil, held, sshsetup
from .core import storage_config as sc
from .core import cloud, storage_status as codes
from .core.sync_config import short_hostname
from .core.units import human_size
from .relay_guard import RelayGuard

if TYPE_CHECKING:
    from .core.storagesync import engine as eng
    from .core.storagesync.steps import HeldStorage
    from .drives import VolumeMonitor

log = logging.getLogger(__name__)

# ---- what the manager is doing ---------------------------------------------------------------
LOCAL_HOLD_DAYS = 30  # this computer's holding folder, when the computer-to-computer Sync has no setting for it

OFF = "off"  # storage sync is not set up on this computer
IDLE = "idle"  # on, and nothing is running
COMPARING = "comparing"  # a join is comparing this computer with the storage (nothing is copied)
SYNCING = "syncing"
STOPPING = "stopping"  # Stop or Pause was pressed; the file on its way finishes

# ---- why it cannot sync right now (Status.problem); "" = no problem ---------------------------
# The sync core's own reasons: codes.MISSING, codes.EMPTY, codes.NO_LIBRARY, codes.OTHER_LIBRARY, codes.COPIED,
# codes.OUTDATED, codes.NEWER, codes.NOT_EMPTY. And these:
P_OFFLINE = "offline"  # the storage cannot be reached: tried again by itself
P_WIFI = "wifi"  # the phone: "Wi-Fi only" is on and the network costs data; it syncs when Wi-Fi is back
P_LOGIN = "login"  # the storage did not accept the login
P_HOST = "host"  # SFTP: the server answered with another identity than the one this app knows
P_FULL = "full"  # the storage is full
P_ERROR = "error"  # anything else; Status.message says what

# ---- kinds of question, as the questions window shows them ------------------------------------
Q_EDITS = "edits"  # the same photo edited on two devices
Q_DELETED = "deleted"  # deleted on one device, changed on the other
Q_FILE = "file"  # another kind of file (or a photo file itself) changed on both
Q_TWO_PLACES = "two_places"  # moved to two different folders
Q_FACE = "face"  # one face, two names
Q_BIG_DELETE = "big_delete"  # one sync would delete more photos than the limit
Q_LOST_SETTINGS = "lost_settings"  # the settings files of more photos than the limit are gone, the photos are not
Q_WENT_BACK = "went_back"  # the library looks restored from an older copy
Q_DELETED_ELSEWHERE = "deleted_elsewhere"  # joining: photos here that were deleted on another device

HELD_STORAGE = "storage"  # the key of the storage's holding folder (this computer's is the Sync page's "local")


@dataclass(frozen=True)
class Status:
    """What the top card of the Storage view and the dot on the Sync button show."""

    state: str = OFF  # OFF, IDLE, COMPARING, SYNCING or STOPPING
    waiting: int = 0  # changes that are not synced yet, as far as this computer knows
    questions: int = 0  # questions that wait for an answer
    problem: str = ""  # "" or a reason from the list above
    message: str = ""  # the problem as one plain sentence
    last_sync: datetime | None = None  # local time; None: never
    automatic: bool = True  # False: "Only when I press Sync"
    joining: bool = False  # the first upload, or the first sync of a computer that joined, is not finished
    first_upload: bool = False  # joining, and the storage was empty when this computer turned sync on
    join_waits: bool = False  # a join was compared and waits for "Start" (``join_summary()`` has the numbers)
    paused: bool = False  # the owner paused the first upload; nothing runs until Resume or Sync now
    compare_needed: bool = False  # a join has to be compared (again) before it can start: it was stopped half way

    @property
    def dot(self) -> str:
        """The dot on the Sync button: "" (none), "white" (working or changes waiting), "orange" (it needs
        the owner: a question, a join that waits for Start, or it stopped with a problem)."""
        if self.state == OFF:
            return ""
        if self.questions or self.join_waits or (self.problem and self.problem not in (P_OFFLINE, P_WIFI)):
            return "orange"
        if self.state != IDLE or self.waiting or self.problem in (P_OFFLINE, P_WIFI):
            return "white"
        return ""


@dataclass(frozen=True)
class Run:
    """Where the running sync stands."""

    phase: str = codes.LOOKING  # codes.LOOKING, codes.READING, codes.COMPARING or codes.MOVING
    done: int = 0  # LOOKING and COMPARING: paths looked at; MOVING: transfers finished
    files: int = 0  # COMPARING: paths to look at; MOVING: transfers of this sync
    done_size: int = 0  # bytes moved (MOVING)
    size: int = 0  # bytes to move in this sync (MOVING)
    path: str = ""  # the file on its way, or being compared
    direction: str = ""  # codes.UP or codes.DOWN
    rate: float = 0.0  # bytes a second, smoothed; 0: not known yet
    seconds_left: float | None = None  # None: not known yet


@dataclass(frozen=True)
class HeldStats:
    files: int = 0
    size: int = 0
    batches: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class StorageInfo:
    """The storage row of the page."""

    kind: str = ""  # sc.KIND_S3, sc.KIND_SFTP, sc.KIND_WEBDAV (or sc.KIND_FOLDER)
    label: str = ""  # "S3", "SFTP", "WebDAV", "Folder"
    display: str = ""  # "s3.example.com · photos/library": never a login
    files: int = 0  # library files on the storage, by the records read at the last sync
    size: int = 0
    held: HeldStats | None = None  # None: not looked at yet
    hold_days: int = 30
    connected: bool = False  # the last time the storage was asked, it answered


@dataclass(frozen=True)
class DeviceRow:
    id: str
    name: str  # "" when the device has not finished a sync yet
    synced: datetime | None  # local time of its last finished sync
    this: bool = False  # this computer


@dataclass(frozen=True)
class LibraryInfo:
    """This computer's row."""

    folder: Path | None = None
    display: str = ""  # "~/Pictures/Photos"
    reachable: bool = True
    files: int = 0
    size: int = 0
    keeps: str = "everything"  # "everything", "chosen" (some folders are not kept here) or "previews" (#23)
    held: HeldStats | None = None  # this computer's holding folder (all batches in it)
    hold_days: int = LOCAL_HOLD_DAYS  # how long this computer's holding folder keeps files
    skipped: int = 0  # folders this computer does not keep


@dataclass
class Draft:
    """What the set-up window holds while the owner types: where the storage is and how to log in. The
    secrets stay in memory, are never printed, and are stored only by ``turn_on`` / ``change_login``."""

    kind: str = sc.KIND_S3
    # S3
    endpoint: str = ""
    bucket: str = ""
    prefix: str = ""
    region: str = "us-east-1"
    path_style: bool = True
    access_key: str = field(default="", repr=False)
    secret_key: str = field(default="", repr=False)
    # SFTP
    host: str = ""
    port: int = 22
    user: str = ""
    folder: str = ""
    password: str = field(default="", repr=False)  # once, to install the app's key; never stored
    # WebDAV
    url: str = ""
    dav_user: str = ""
    dav_password: str = field(default="", repr=False)
    accept_http: bool = False  # the owner accepted the warning that an http:// address does not protect the login


@dataclass(frozen=True)
class TestLine:
    level: str  # "ok", "warn" (a limit one can live with), "info" (grey), "bad" (stops here)
    text: str  # the main sentence
    detail: str = ""  # a second, greyer sentence


@dataclass(frozen=True)
class TestResult:
    ok: bool = False  # True: "Next" may be pressed
    lines: tuple[TestLine, ...] = ()
    missing_folder: str = ""  # SFTP set-up: the library's folder that can be made now ("" = nothing is offered)


@dataclass(frozen=True)
class Found:
    """What step 2 of set-up says: what the folder on the storage holds, and how large this library is."""

    kind: str = codes.STORAGE_EMPTY  # codes.STORAGE_EMPTY, codes.STORAGE_LIBRARY or codes.STORAGE_OTHER
    devices: tuple[str, ...] = ()  # names of the devices that already sync with it
    files: int = 0  # files in the chosen library folder on this computer
    size: int = 0
    error: str = ""  # could not look: one plain sentence


@dataclass(frozen=True)
class JoinSummary:
    """What a join found, before anything is copied (the "Joining the library on the storage" window)."""

    same: int = 0
    upload: int = 0
    upload_size: int = 0
    download: int = 0
    download_size: int = 0
    conflicts: int = 0
    deleted_elsewhere: int = 0
    free_space: int = field(default=-1, compare=False)  # bytes free on the disk of the library folder; -1: not known

    @property
    def fits(self) -> bool:
        """False when what would come down is larger than the room on this computer's disk."""
        return self.free_space < 0 or self.download_size <= self.free_space


@dataclass(frozen=True)
class FolderRow:
    """One folder of the library, for choosing what this computer keeps."""

    path: str  # the library path, "2024/Crete"
    files: int  # files inside it, everything below included
    size: int
    kept: bool  # this computer keeps it


@dataclass(frozen=True)
class KeepInfo:
    """What the "What this computer keeps" window shows."""

    folders: tuple[FolderRow, ...] = ()  # every folder, in name order (a parent before its children)
    total_files: int = 0  # the whole library on the storage
    total_size: int = 0
    free_space: int = -1  # bytes free on this computer's disk; -1: not known
    here_size: int = 0  # bytes of the library that are on this computer now
    allowed: bool = True  # False: it cannot be changed on this computer; ``reason`` says why
    reason: str = ""
    error: str = ""  # could not look: one plain sentence


@dataclass(frozen=True)
class FreedResult:
    """How making room ended, after the folders this computer no longer keeps were freed."""

    files: int = 0
    size: int = 0
    kept: tuple[tuple[str, str], ...] = ()  # (library path, why it stays on this computer)


@dataclass(frozen=True)
class Side:
    """One side of a question."""

    device: str = ""  # "This computer", or the other device's name ("another device" when not known)
    when: datetime | None = None  # local time of the change, when known
    note: str = ""  # "Exposure +0.40 · Shadows +30", "Deleted", "48 KB", "Trips/2026/Crete", "Maria", ...
    photo: Path | None = None  # a photo file on this computer to draw the preview from; None: no preview
    edits: dict | None = None  # the edit settings to draw it with; None: as its own settings file says
    face: tuple[float, ...] | None = None  # Q_FACE: the face's frame in the photo (x, y, w, h as 0..1)


@dataclass(frozen=True)
class Choice:
    label: str  # the button: "Keep Laptop's", "Delete them here too", ...
    answer: str  # what to hand to ``StorageSync.answer``
    danger: bool = False  # drawn as a warning button


@dataclass(frozen=True)
class QuestionView:
    """One question, with everything its window shows. "Later" is not a choice: it just closes."""

    id: str  # names the question for ``answer`` (not shown)
    kind: str  # Q_EDITS ... Q_DELETED_ELSEWHERE
    title: str  # "Edited on two devices"
    path: str = ""  # the library path of the photo or file ("" for the three big ones)
    text: str = ""  # the big ones: the sentence(s) under the title
    mine: Side | None = None
    theirs: Side | None = None
    count: int = 0  # the big ones: how many photos
    some: tuple[str, ...] = ()  # the big ones: the first paths, for the list
    choices: tuple[Choice, ...] = ()
    footer: str = ""  # "The other version goes to the holding folder for 30 days."


@dataclass(frozen=True)
class Outcome:
    """How a sync ended."""

    ok: bool = True
    cancelled: bool = False
    text: str = ""  # "12 sent, 3 received, 1 deleted (held 30 days)" or the problem
    changed_here: tuple[str, ...] = ()  # library paths on this computer the sync added, replaced, moved or removed


@dataclass(frozen=True)
class KeptName:
    """A file that stays on the storage because this computer (Windows) cannot hold its name. For a list on the
    Storage page: ``path`` as the storage has it, ``reason`` as one plain sentence."""

    path: str
    reason: str


@dataclass(frozen=True)
class CheckLine:
    level: str  # "ok" or "warn"
    text: str
    paths: tuple[str, ...] = ()  # for "Show"


@dataclass(frozen=True)
class CheckResult:
    ok: bool = True  # False: the check itself could not run; ``error`` says why
    error: str = ""
    lines: tuple[CheckLine, ...] = ()



# ---- helpers (no Qt widgets; the worker threads use these) --------------------------------------
SHUTDOWN_WAIT = 20.0  # seconds shutdown() waits for the worker threads
PROGRESS_INTERVAL = 0.2  # at most ~5 progress signals per second
FIRST_SYNC_MS = 2000  # a sync this long after the app opens
THIS_COMPUTER = "This computer"
ANOTHER_DEVICE = "another device"
KIND_LABELS = {sc.KIND_S3: "S3", sc.KIND_SFTP: "SFTP", sc.KIND_WEBDAV: "WebDAV", sc.KIND_FOLDER: "Folder"}
# After these the timers do not try again by themselves: the owner has to do something first.
NEEDS_OWNER = (
    codes.MISSING, codes.EMPTY, codes.NO_LIBRARY, codes.OTHER_LIBRARY, codes.COPIED, codes.OUTDATED, codes.NEWER, codes.NOT_EMPTY,
    P_LOGIN, P_HOST, P_ERROR,
)  # fmt: skip
NOT_EMPTY_TEXT = (
    "That folder on the storage is not empty and is not a Fotothiki library. Choose an empty folder."
)
MAX_SETTINGS_READ = 256 * 1024


class _Relay(QObject):
    """Lives on the manager's thread; worker threads emit, Qt queues the call over."""

    progress = Signal(object)  # Run
    runDone = Signal(object)  # _Done
    taskDone = Signal(str, bool, str, object)  # kind, ok, message, payload


@dataclass(frozen=True)
class _QMeta:
    """What ``answer`` needs to find the core's question again."""

    kind: str
    path: str
    part: str = ""
    parts: tuple[str, ...] = ()
    seen: str = ""
    paths: tuple[tuple[str, str], ...] = ()  # one question that answers several (a folder moved to two places)


@dataclass
class _Gathered:
    """What a worker read from the state and the storage after its sync, for the main thread to show."""

    waiting: int | None = None
    questions: list[tuple[QuestionView, _QMeta]] | None = None
    totals: tuple[int, int] | None = None  # files and bytes of the library on the storage
    devices: list[eng.DeviceInfo] | None = None
    storage_held: HeldStats | None = None
    local_held: HeldStats | None = None
    joining: bool | None = None
    library: tuple[int, int] | None = None  # files and bytes of this computer's library
    device_id: str = ""
    connected: bool = False
    kept_names: list[KeptName] | None = None  # files that stay on the storage (Windows cannot hold their names)


@dataclass
class _Done:
    mode: str  # "sync", "compare", "rejoin" or "turn_on"
    error: tuple[str, str] | None = None  # (problem, sentence)
    cancelled: bool = False
    summary: eng.Summary | None = None
    look: eng.Look | None = None
    found: str = ""  # turn_on: what the storage held before this computer joined
    gathered: _Gathered = field(default_factory=_Gathered)
    answers: list[tuple[str, str, str, str]] = field(default_factory=list)
    answers_written: bool = False
    root: Path | None = None
    host_check: object | None = None  # a sshsetup.HostCheck the owner has to answer first
    candidate: sc.StorageConfig | None = None
    draft: object | None = None
    expired_local: bool = False  # this computer's holding folder was cleared of what was held long enough
    to_free: tuple[str, ...] = ()  # folders this computer stopped keeping, to take off it after the sync
    freed: object | None = None  # eng.Freed


def _local(stamp: object) -> datetime | None:
    """A time written by a device (seconds since 1970) as local naive time."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not stamp:
        return None
    try:
        return datetime.fromtimestamp(float(stamp))
    except (OverflowError, OSError, ValueError):
        return None


def _parse_time(text: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when


def _folder_offer(storage: object) -> TestResult | None:
    """The result of a test that found the SFTP library's folder missing: None when it is not that case."""
    probe = getattr(storage, "library_folder_gap", None)
    if not callable(probe):
        return None
    try:
        gap = probe()
    except Exception:
        return None
    if gap is None:
        return None
    path, parent, parent_there = gap
    name = _last_name(path)
    if not parent_there:
        return TestResult(False, (TestLine(
            "bad", f"The folder \u201c{_last_name(parent)}\u201d is missing.",
            "Choose an existing parent folder or create it on the server first.",
        ),))  # fmt: skip
    if parent == "":
        where = "You can make it in your home folder or change the path above."
    elif parent == "/":
        where = "You can make it at the top of the server\u2019s folders or change the path above."
    else:
        where = (f"The server already has a folder called \u201c{_last_name(parent)}\u201d. "
                 f"You can make \u201c{name}\u201d inside it or change the path above.")  # fmt: skip
    return TestResult(False, (TestLine("bad", f"The folder \u201c{name}\u201d is missing.", where),), path)


def _last_name(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] or path


def _failure(exc: BaseException) -> tuple[str, str]:
    """(problem, one plain sentence) for an error. Never a traceback, never a login."""
    from .core.storage.base import NoSpace, NotAllowed, Offline, StorageError, WrongLogin
    from .core.storagesync import engine as eng
    from .core.storagesync import layout
    from .core.storagesync.state import StateError

    if isinstance(exc, eng.Stopped):
        if exc.code == codes.NOT_SET_UP:
            return P_ERROR, exc.message
        return exc.code, exc.message
    if isinstance(exc, WrongLogin):
        return P_LOGIN, "The storage did not accept the login"
    if type(exc).__name__ == "HostNotTrusted":  # by name: the SFTP code is loaded only when SFTP is used
        return P_HOST, "The server is not the one this app knows"
    if isinstance(exc, (Offline, ConnectionError, TimeoutError)):
        return P_OFFLINE, "The storage can't be reached"
    if isinstance(exc, NoSpace):
        return P_FULL, "The storage is full"
    if isinstance(exc, NotAllowed):
        return P_ERROR, exc.message or "The storage does not allow that."
    if isinstance(exc, StorageError):
        return P_ERROR, exc.message or "The storage reported a problem."
    if isinstance(exc, layout.NewerFormat):
        return codes.NEWER, str(exc)
    if isinstance(exc, (sc.StorageConfigError, StateError, layout.LayoutError)):
        return P_ERROR, str(exc)
    if isinstance(exc, (sshsetup.SshError, held.HeldError)):
        return P_ERROR, exc.message
    if isinstance(exc, OSError):
        return P_ERROR, "A file on this computer could not be read or written."
    log.warning("storage sync: an unexpected %s", type(exc).__name__)  # the type only: no text, it could hold a login
    return P_ERROR, "Something went wrong and the sync could not finish. Nothing was lost; it will try again."


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _display(cfg: sc.StorageConfig) -> str:
    """"s3.example.com · photos/library": where the storage is, never a login."""
    try:
        if cfg.kind == sc.KIND_S3:
            host = urllib.parse.urlsplit(cfg.s3.endpoint).netloc or cfg.s3.endpoint
            return f"{host} · {cfg.s3.display}" if host else cfg.s3.display
        if cfg.kind == sc.KIND_SFTP:
            host = f"[{cfg.sftp.host}]" if ":" in cfg.sftp.host else cfg.sftp.host
            host = host if cfg.sftp.port == 22 else f"{host}:{cfg.sftp.port}"
            folder = cfg.sftp.folder.strip().strip("/")
            return f"{host} · {folder}" if folder else host
        if cfg.kind == sc.KIND_WEBDAV:
            shown = cfg.webdav.display
            host, _, path = shown.partition("/")
            return f"{host} · {path}" if path else host
        if cfg.kind == sc.KIND_FOLDER and cfg.folder.folder is not None:
            return cfg.folder.folder.display
    except ValueError:
        pass
    return ""


def overlapping(a: Path | str, b: Path | str) -> bool:
    """Whether two folders are the same, or one lies inside the other (as far as the disk can tell)."""
    try:
        one, two = Path(a).resolve(), Path(b).resolve()
    except (OSError, RuntimeError):
        one, two = Path(a).absolute(), Path(b).absolute()
    return one == two or one in two.parents or two in one.parents


def _free_space(folder: Path | None) -> int:
    """Bytes free on the disk that holds ``folder``; -1 when it cannot be told."""
    if folder is None:
        return -1
    try:
        return int(shutil.disk_usage(folder).free)
    except OSError:
        return -1


def _close(thing: object) -> None:
    close = getattr(thing, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # a failed close is of no interest
            pass


class _Rate:
    """Bytes a second, smoothed, from the bytes moved so far."""

    def __init__(self) -> None:
        self.rate = 0.0
        self._at: float | None = None
        self._bytes = 0

    def update(self, done_size: int) -> float:
        now = time.monotonic()
        if self._at is None or done_size < self._bytes:
            self._at, self._bytes = now, done_size
            return self.rate
        elapsed = now - self._at
        if elapsed >= 0.5:
            instant = (done_size - self._bytes) / elapsed
            self.rate = instant if self.rate <= 0 else 0.7 * self.rate + 0.3 * instant
            self._at, self._bytes = now, done_size
        return self.rate


def _run_of(progress: eng.Progress, rate: float) -> Run:

    left = None
    if progress.phase == codes.MOVING and rate > 0 and progress.size >= progress.done_size:
        left = (progress.size - progress.done_size) / rate
    return Run(
        progress.phase, progress.done, progress.files, progress.done_size, progress.size, progress.path,
        progress.direction, rate, left,
    )  # fmt: skip


def _outcome_text(summary: eng.Summary | None, days: int, cancelled: bool) -> str:

    parts: list[str] = []
    left = questions = stays = 0
    if summary is not None:
        removed = summary.removed_here + summary.removed_there
        for count, text in (
            (summary.uploaded, "{} sent"), (summary.downloaded, "{} received"), (summary.moved, "{} moved"),
            (summary.combined, "{} combined"),
        ):  # fmt: skip
            if count:
                parts.append(text.format(f"{count:,}"))
        if removed:
            parts.append(f"{removed:,} deleted (held {days} days)")
        left, questions = len(summary.left), summary.questions
        stays = len(summary.stays)
    text = ", ".join(parts)
    if cancelled:
        return (f"Stopped after {text}. " if text else "Stopped. ") + "The rest carries on next time."
    text = text or "Everything is in sync"
    if left:
        text += f". {_plural(left, 'file is', 'files are')} left for the next sync"
    if stays:
        text += f". {_plural(stays, 'file stays', 'files stay')} on the storage: Windows cannot keep {'its name' if stays == 1 else 'their names'}"
    if questions:
        text += f". {_plural(questions, 'question waits', 'questions wait')} for your answer"
    return text


# ---- the questions ------------------------------------------------------------------------------
@dataclass
class _Ctx:
    state: object
    root: Path
    names: dict[str, str]
    this_id: str
    days: int

    def device(self, device_id: str) -> str:
        if device_id and device_id == self.this_id:
            return THIS_COMPUTER
        return self.names.get(device_id) or ANOTHER_DEVICE


def _folder_of(path: str) -> str:
    from .core.storage import base as sbase

    folder = sbase.parent_of(path)
    return folder or "the top folder"


def _json_of(raw: bytes | str | None) -> dict:
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _edits_note(edits: dict, base: dict) -> str:
    """The sliders that differ from the last synced version, in plain words: "Exposure +0.40 · Shadows +30"."""
    out = []
    for key in sorted(set(edits) | set(base)):
        label = key.replace("_", " ").strip().capitalize()
        if key not in edits:
            out.append(f"{label} off")
            continue
        value = edits[key]
        if base.get(key) == value:
            continue
        if isinstance(value, bool):
            out.append(label if value else f"{label} off")
        elif isinstance(value, int):
            out.append(f"{label} {value:+d}")
        elif isinstance(value, float):
            out.append(f"{label} {value:+.2f}")
        elif isinstance(value, str):
            out.append(f"{label} {value}")
        else:
            out.append(label)
    if not edits and base:
        return "Reset"
    return " · ".join(out) or "No edits"


def _settings_sides(ctx: _Ctx, path: str):
    """(this computer's settings, the other's, the last synced, the other's version record) for a settings file."""
    from .core.storagesync import records as rec

    state = ctx.state
    disk = state.disk(path)  # type: ignore[attr-defined]
    mine, mine_when = {}, None
    if disk is not None and not disk.is_dir and disk.size <= MAX_SETTINGS_READ:
        try:
            target = ctx.root / disk.local
            mine = _json_of(target.read_bytes())
            mine_when = _local(disk.mtime_ns / 1e9)
        except OSError:
            pass
    theirs_record = None
    for record in state.current(path):  # type: ignore[attr-defined]
        if record.kind == rec.FILE and record.inline is not None:
            if theirs_record is None or (record.at or 0) >= (theirs_record.at or 0):
                theirs_record = record
    theirs = _json_of(theirs_record.inline) if theirs_record is not None else {}
    base = state.base(path)  # type: ignore[attr-defined]
    return mine, mine_when, theirs, theirs_record, _json_of(base.content if base is not None else None)


def _photo_of(ctx: _Ctx, path: str) -> Path | None:
    """The photo file a settings file (``<folder>/.fotothiki/<photo>.json``) belongs to, when it is here."""
    parts = path.split("/")
    if len(parts) < 2 or not parts[-1].endswith(".json"):
        return None
    photo = ctx.root.joinpath(*parts[:-2], parts[-1][: -len(".json")])
    return photo if photo.is_file() else None


def _conflict_view(ctx: _Ctx, question) -> list[tuple[QuestionView, _QMeta]]:
    from .core.storagesync import records as rec

    data = question.data
    mine = data.get("mine") if isinstance(data.get("mine"), dict) else None
    theirs = [t for t in data.get("theirs") or [] if isinstance(t, dict)]
    live = [t for t in theirs if t.get("kind") != rec.GONE]
    newest = max(theirs, key=lambda t: t.get("at") or 0) if theirs else {}
    other = ctx.device(str(newest.get("device") or ""))
    mine_when = _local((mine or {}).get("date"))
    meta = _QMeta(codes.CONFLICT, question.path)
    if (mine is None and live) or (mine is not None and theirs and not live):
        mine_deleted = mine is None
        shown = max(live, key=lambda t: t.get("at") or 0) if mine_deleted else newest
        if mine_deleted:
            mine_side = Side(THIS_COMPUTER, None, "Deleted")
            theirs_side = Side(ctx.device(str(shown.get("device") or "")), _local(shown.get("at")), "Edited")
            keep, delete = codes.THEIRS, codes.MINE
        else:
            mine_side = Side(THIS_COMPUTER, mine_when, "Edited")
            theirs_side = Side(other, _local(newest.get("at")), "Deleted")
            keep, delete = codes.MINE, codes.THEIRS
        view = QuestionView(
            "", Q_DELETED, "Deleted on one, edited on the other", question.path, mine=mine_side, theirs=theirs_side,
            choices=(Choice("Keep the photo", keep), Choice("Delete it everywhere", delete, danger=True)),
            footer="Until you answer, the photo stays.",
        )  # fmt: skip
        return [(view, meta)]
    mine_note = human_size(int(mine.get("size") or 0)) if mine else ""
    theirs_note = human_size(int(newest.get("size") or 0)) if newest else ""
    view = QuestionView(
        "", Q_FILE, "Another kind of file changed on both", question.path,
        mine=Side(THIS_COMPUTER, mine_when, mine_note), theirs=Side(other, _local(newest.get("at")), theirs_note),
        choices=(Choice(f"Keep {other}'s", codes.THEIRS), Choice("Keep this computer's", codes.MINE)),
        footer=f"The other version goes to the holding folder for {ctx.days} days.",
    )  # fmt: skip
    return [(view, meta)]


def _settings_views(ctx: _Ctx, question) -> list[tuple[QuestionView, _QMeta]]:
    from .core.storagesync import records as rec

    parts = [p for p in question.data.get("parts") or [] if isinstance(p, str)]
    names = question.data.get("names") or []
    path = question.path
    mine, mine_when, theirs, theirs_record, base = _settings_sides(ctx, path)
    other = ctx.device(rec.parse_id(theirs_record.id)[0]) if theirs_record is not None else ANOTHER_DEVICE
    theirs_when = _local(theirs_record.at) if theirs_record is not None else None
    photo = _photo_of(ctx, path)
    footer = f"The other version goes to the holding folder for {ctx.days} days."
    out = []
    for number, part in enumerate(parts):
        meta = _QMeta(codes.SETTINGS, path, part, tuple(parts))
        if part == "edits":
            mine_edits = mine.get("edits") if isinstance(mine.get("edits"), dict) else {}
            theirs_edits = theirs.get("edits") if isinstance(theirs.get("edits"), dict) else {}
            base_edits = base.get("edits") if isinstance(base.get("edits"), dict) else {}
            view = QuestionView(
                "", Q_EDITS, "Edited on two devices", path,
                mine=Side(THIS_COMPUTER, mine_when, _edits_note(mine_edits, base_edits), photo, mine_edits),
                theirs=Side(other, theirs_when, _edits_note(theirs_edits, base_edits), photo, theirs_edits),
                choices=(Choice(f"Keep {other}'s", codes.THEIRS), Choice("Keep this computer's", codes.MINE)),
                footer=footer,
            )  # fmt: skip
        elif part == "faces":
            clashes = names[number] if number < len(names) and isinstance(names[number], list) else []
            frame, mine_name, theirs_name = (), "", ""
            if clashes and isinstance(clashes[0], list) and len(clashes[0]) == 3:
                frame, mine_name, theirs_name = clashes[0]
            text = ""
            if len(clashes) > 1:
                text = f"{len(clashes)} faces in this photo were named differently. Your choice applies to all of them."
            face = tuple(float(v) for v in frame) if frame else None
            view = QuestionView(
                "", Q_FACE, "One face, two names", path, text=text,
                mine=Side(THIS_COMPUTER, mine_when, str(mine_name), photo, None, face),
                theirs=Side(other, theirs_when, str(theirs_name), photo, None, face),
                choices=(Choice(str(theirs_name), codes.THEIRS), Choice(str(mine_name), codes.MINE)),
                footer=footer,
            )  # fmt: skip
        else:
            view = QuestionView(
                "", Q_FILE, "Another kind of file changed on both", path,
                mine=Side(THIS_COMPUTER, mine_when, ""), theirs=Side(other, theirs_when, ""),
                choices=(Choice(f"Keep {other}'s", codes.THEIRS), Choice("Keep this computer's", codes.MINE)),
                footer=footer,
            )  # fmt: skip
        out.append((view, meta))
    return out


def _two_places_view(ctx: _Ctx, question) -> list[tuple[QuestionView, _QMeta]]:
    from .core.storagesync import records as rec

    here, there = str(question.data.get("here") or ""), str(question.data.get("there") or "")
    if not here or not there:
        return []
    other = ANOTHER_DEVICE
    try:
        found = ctx.state.current(there)  # type: ignore[attr-defined]
        if found:
            other = ctx.device(rec.parse_id(found[0].id)[0])
    except Exception:
        pass
    mine_folder, theirs_folder = _folder_of(here), _folder_of(there)
    view = QuestionView(
        "", Q_TWO_PLACES, "Moved to two places", question.path,
        mine=Side(THIS_COMPUTER, None, mine_folder), theirs=Side(other, None, theirs_folder),
        choices=(Choice(f"Keep it in {theirs_folder}", codes.THEIRS), Choice(f"Keep it in {mine_folder}", codes.MINE)),
        footer=f"The other place's copy goes to the holding folder for {ctx.days} days.",
    )  # fmt: skip
    return [(view, _QMeta(codes.TWO_PLACES, question.path))]


def _big_view(ctx: _Ctx, question) -> list[tuple[QuestionView, _QMeta]]:
    count = int(question.data.get("count") or 0)
    some = tuple(str(p) for p in question.data.get("some") or [])
    days, meta = ctx.days, _QMeta(question.kind, question.path)
    photos = _plural(count, "photo", "photos")
    if question.kind == codes.BIG_DELETE and question.path == codes.HERE:
        view = QuestionView(
            "", Q_BIG_DELETE, "A big deletion",
            text=(
                f"{photos} {'was' if count == 1 else 'were'} deleted on another device. Delete "
                f"{'it' if count == 1 else 'them'} on this computer too? They would go to the holding folder here "
                f"for {days} days. \"No, put them back\" returns them to every other device."
            ),
            count=count, some=some,
            choices=(Choice("Delete them here too", codes.YES, danger=True), Choice("No, put them back", codes.NO)),
            footer="Until you answer, those photos stay here; everything else syncs.",
        )  # fmt: skip
    elif question.kind == codes.BIG_DELETE:
        view = QuestionView(
            "", Q_BIG_DELETE, "A big deletion",
            text=(
                f"You deleted {photos} here. Delete {'it' if count == 1 else 'them'} on the storage and every "
                f"device too? They would go to the holding folder for {days} days. \"No, put them back\" returns "
                "them to this computer."
            ),
            count=count, some=some,
            choices=(Choice("Delete them everywhere", codes.YES, danger=True), Choice("No, put them back", codes.NO)),
            footer="Until you answer, those photos stay where they are; everything else syncs.",
        )  # fmt: skip
    elif question.kind == codes.LOST_SETTINGS and question.path == codes.HERE:
        view = QuestionView(
            "", Q_LOST_SETTINGS, "Edits and tags removed",
            text=(
                f"The edits, tags and names of {photos} were removed on another device. The photos themselves stay. "
                "\"Keep them\" returns the edits, tags and names to every other device."
            ),
            count=count, some=some,
            choices=(Choice("Keep them", codes.NO), Choice("Remove them here too", codes.YES, danger=True)),
            footer=(
                "Until you answer, they stay here; everything else syncs. What is removed goes to the holding "
                f"folder for {days} days."
            ),
        )  # fmt: skip
    elif question.kind == codes.LOST_SETTINGS:
        view = QuestionView(
            "", Q_LOST_SETTINGS, "Edits and tags are missing",
            text=(
                f"The edits, tags and names of {photos} are missing on this computer. The photos themselves stay. "
                "This can happen when hidden folders are cleaned up or a disk is restored. \"Bring them back\" gets "
                "them from the storage. If you reset these photos yourself, choose \"Remove them everywhere\"."
            ),
            count=count, some=some,
            choices=(Choice("Bring them back", codes.NO), Choice("Remove them everywhere", codes.YES, danger=True)),
            footer=(
                "Until you answer, the other devices keep them; everything else syncs. What is removed goes to the "
                f"holding folder for {days} days."
            ),
        )  # fmt: skip
    elif question.kind == codes.WENT_BACK:
        view = QuestionView(
            "", Q_WENT_BACK, "This library looks restored from an older copy",
            text=(
                f"{photos} on this computer {'is' if count == 1 else 'are'} older than {'it was' if count == 1 else 'they were'} "
                "at the last sync. That happens when a library is put back from a backup. Sending them would "
                "replace newer edits on every device. \"Get the newer ones back\" brings the storage's versions to "
                "this computer instead."
            ),
            count=count, some=some,
            choices=(Choice("Get the newer ones back", codes.NO), Choice("Send the older ones", codes.YES, danger=True)),
            footer=f"Whatever is replaced, here or there, goes to a holding folder for {days} days.",
        )  # fmt: skip
    else:
        view = QuestionView(
            "", Q_DELETED_ELSEWHERE, "Deleted on another device",
            text=(
                f"{photos} on this computer {'was' if count == 1 else 'were'} deleted on another device. "
                "\"Put them back\" returns them to every device."
            ),
            count=count, some=some,
            choices=(Choice("Put them back", codes.MINE), Choice("Remove them here too", codes.THEIRS)),
            footer=f"\"Remove them here too\" moves them to this computer's holding folder for {days} days.",
        )  # fmt: skip
    return [(view, meta)]


def _question_views(state, root: Path, names: dict[str, str], days: int) -> list[tuple[QuestionView, _QMeta]]:
    """The owner's open questions as the screens show them, each with what ``answer`` needs."""
    ctx = _Ctx(state, root, names, state.device, days)
    builders = {
        codes.CONFLICT: _conflict_view, codes.SETTINGS: _settings_views, codes.TWO_PLACES: _two_places_view,
        codes.BIG_DELETE: _big_view, codes.LOST_SETTINGS: _big_view, codes.WENT_BACK: _big_view,
        codes.DELETED_ELSEWHERE: _big_view,
    }  # fmt: skip
    out: list[tuple[QuestionView, _QMeta]] = []
    for question in state.questions():
        if question.answer is not None or question.kind not in builders:
            continue
        try:
            built = builders[question.kind](ctx, question)
        except Exception as exc:  # one odd question must not hide the others
            log.warning("storage sync: a question could not be shown (%s)", type(exc).__name__)
            continue
        for view, meta in built:
            seen = question.data.get("seen", "")
            ident = f"{meta.kind}|{meta.path}|{meta.part}|{seen}"
            out.append((replace(view, id=ident), replace(meta, seen=seen)))
    return _one_per_folder(out, days)


def _one_per_folder(views: list[tuple[QuestionView, _QMeta]], days: int) -> list[tuple[QuestionView, _QMeta]]:
    """Photos of one folder that were moved to the same two places on two devices: one question for all of
    them, in the place of the first one; its answer is given to each."""
    groups: dict[tuple, list[tuple[QuestionView, _QMeta]]] = {}
    for view, meta in views:
        if view.kind == Q_TWO_PLACES and view.mine is not None and view.theirs is not None:
            key = (_folder_of(meta.path), view.mine.note, view.theirs.note, view.theirs.device)
            groups.setdefault(key, []).append((view, meta))
    out: list[tuple[QuestionView, _QMeta]] = []
    for view, meta in views:
        if view.kind != Q_TWO_PLACES or view.mine is None or view.theirs is None:
            out.append((view, meta))
            continue
        key = (_folder_of(meta.path), view.mine.note, view.theirs.note, view.theirs.device)
        group = groups.get(key, [])
        if len(group) < 2:
            out.append((view, meta))
            continue
        if group[0][1] is not meta:
            continue  # shown with the first of its folder
        paths = tuple(m.path for _v, m in group)
        versions = tuple((m.path, m.seen) for _v, m in group)
        seen = hashlib.sha256(json.dumps(versions).encode()).hexdigest()
        folder, mine, theirs = key[0], view.mine.note, view.theirs.note
        many = QuestionView(
            f"{codes.TWO_PLACES}|{folder}|folder|{seen}", Q_TWO_PLACES, f"{len(paths)} photos moved to two places", folder,
            mine=view.mine, theirs=view.theirs, count=len(paths), some=tuple(p.rsplit("/", 1)[-1] for p in paths[:5]),
            choices=(Choice(f"Keep them in {theirs}", codes.THEIRS), Choice(f"Keep them in {mine}", codes.MINE)),
            footer=f"The other place's copies go to the holding folder for {days} days.",
        )  # fmt: skip
        out.append((many, _QMeta(codes.TWO_PLACES, folder, seen=seen, paths=versions)))
    return out


# ---- set-up helpers -------------------------------------------------------------------------------
def _candidate(base: sc.StorageConfig, draft: Draft, device_name: str, library: Path | None, volumes) -> sc.StorageConfig:
    """The settings a draft stands for, as a copy: nothing is saved, no login is in it."""
    cfg = copy.deepcopy(base)
    cfg.kind = draft.kind
    cfg.s3 = sc.S3Address(draft.endpoint, draft.bucket, draft.region, draft.prefix, draft.path_style)
    cfg.sftp = sc.SftpAddress(draft.host, draft.port, draft.user, draft.folder)
    cfg.webdav = sc.WebDavAddress(draft.url, draft.dav_user, draft.accept_http)
    if draft.kind == sc.KIND_FOLDER and draft.folder.strip():
        cfg.set_storage_folder(Path(draft.folder.strip()), volumes)
    if device_name.strip():
        cfg.device_name = device_name.strip()
    if library is not None:
        cfg.set_library(library, volumes)
    cfg.normalize()
    return cfg


def _prepare_sftp(cfg: sc.StorageConfig, password: str) -> sshsetup.HostCheck | None:
    """Make the app's key, check the server's identity and log in with the key; the password (typed once) installs
    the key when the server does not accept it yet. A server that is new, or that changed, comes back as a
    ``HostCheck`` for the owner to answer: nothing was sent to it then. The password is never kept."""
    target = sshsetup.SshTarget(cfg.sftp.host, cfg.sftp.user, cfg.sftp.port)
    sshsetup.ensure_key(target.key_file)
    check = sshsetup.check_host(target)
    if check.state != sshsetup.KNOWN:
        return check
    try:
        sshsetup.test_connection(target)
    except sshsetup.HostKeyChanged:
        return sshsetup.changed_check(target)
    except sshsetup.SshError as exc:
        if not password:
            if isinstance(exc, sshsetup.KeyNotAccepted):
                raise sshsetup.SshError(
                    "The login password of that server is needed once, to install this app's key."
                ) from exc
            raise
        sshsetup.install_key(target, password)
        sshsetup.test_connection(target)
    return None


def _round_trip(storage) -> None:
    """Write a small file, read it back and remove it again, in the sync's scratch folder."""
    from .core.storage.base import StorageError
    from .core.storage import base as sbase
    from .core.storagesync import layout

    scratch = f"{layout.SCRATCH}/{token_hex(6)}"
    name = f"{scratch}/test"
    data = token_hex(16).encode()
    try:
        storage.write(name, io.BytesIO(data), len(data), only_if_absent=True)
        if b"".join(storage.read(name)) != data:
            raise StorageError("The storage did not give a test file back as it was written.")
    finally:
        for step in (
            lambda: storage.delete(name), lambda: storage.remove_folder(scratch),
            lambda: storage.remove_folder(layout.SCRATCH), lambda: storage.remove_folder(sbase.AREA),
        ):  # fmt: skip
            try:
                step()
            except Exception:  # a scratch file that stays is harmless; the first error is the one to report
                pass


def _check_lines(report) -> tuple[CheckLine, ...]:
    lines: list[CheckLine] = []
    good = max(0, report.files - len(report.adopted) - len(report.recorded) - len(report.skipped))
    lines.append(CheckLine("ok", f"{_plural(good, 'file is', 'files are')} where they should be"))
    if report.sent_again:
        lines.append(CheckLine(
            "ok",
            f"{_plural(len(report.sent_again), 'file was', 'files were')} missing on the storage and "
            f"{'was' if len(report.sent_again) == 1 else 'were'} sent again from this computer",
            tuple(report.sent_again),
        ))  # fmt: skip
    if report.put_back:
        lines.append(CheckLine(
            "ok",
            f"{_plural(len(report.put_back), 'file was', 'files were')} missing and "
            f"{'was' if len(report.put_back) == 1 else 'were'} put back from the storage's holding folder",
            tuple(report.put_back),
        ))  # fmt: skip
    if report.adopted:
        lines.append(CheckLine(
            "ok",
            f"{_plural(len(report.adopted), 'file was', 'files were')} on the storage without being written down "
            f"and {'is' if len(report.adopted) == 1 else 'are'} now part of the library",
            tuple(report.adopted),
        ))  # fmt: skip
    if report.recorded:
        lines.append(CheckLine(
            "warn",
            f"{_plural(len(report.recorded), 'file is', 'files are')} not what was written down. Each is written down "
            "as it is; you may be asked which version to keep",
            tuple(report.recorded),
        ))  # fmt: skip
    if report.missing:
        lines.append(CheckLine(
            "warn",
            f"{_plural(len(report.missing), 'file is', 'files are')} missing and "
            f"{'is' if len(report.missing) == 1 else 'are'} not on this computer either",
            tuple(report.missing),
        ))  # fmt: skip
    if report.skipped:
        lines.append(CheckLine(
            "warn",
            f"{_plural(len(report.skipped), 'file was', 'files were')} changing while they were looked at and "
            "will be looked at next time",
            tuple(report.skipped),
        ))  # fmt: skip
    return tuple(lines)


class StorageSync(QObject):
    changed = Signal()  # anything status(), storage(), library(), devices() or config say has changed
    progressChanged = Signal(object)  # Run
    questionsChanged = Signal()
    testFinished = Signal(object)  # TestResult
    hostKeyQuestion = Signal(object)  # sshsetup.HostCheck, as SyncManager.remoteKeyQuestion: nothing was sent
    foundReady = Signal(object)  # Found
    setupFinished = Signal(bool, str)  # turn_on ended: ok, message
    joinReady = Signal(object)  # JoinSummary: the join was compared and waits for start_join()
    syncFinished = Signal(object)  # Outcome
    pathsChanged = Signal(object)  # list[str]: absolute paths on this computer a sync changed or removed
    heldLoaded = Signal(str, object, str)  # HELD_STORAGE, list[held.Batch] (name, held_on, files), error text
    heldRestored = Signal(str, object)  # HELD_STORAGE, held.Restored
    heldEmptied = Signal(str, int, int)  # HELD_STORAGE, files, bytes removed for good
    checkFinished = Signal(object)  # CheckResult
    keepLoaded = Signal(object)  # KeepInfo
    freedFinished = Signal(object)  # FreedResult: after set_kept took folders off this computer
    busyChanged = Signal(bool)  # a task other than a sync is running (test, look, held, check)
    taskFinished = Signal(str, bool, str)  # kind, ok, message: for tasks without a signal of their own

    def __init__(
        self,
        drives: VolumeMonitor,
        config: sc.StorageConfig | None = None,
        parent: QObject | None = None,
        *,
        now: Callable[[], datetime] | None = None,
        open_storage: Callable[[sc.StorageConfig], object] | None = None,  # default: sc.open_storage with the drives
        open_state: Callable[[], object] | None = None,  # default: sc.open_state
        sync_library: Callable[[], Path | None] | None = None,  # the computer-to-computer Sync's library folder
        after_change_ms: int = 60_000,  # automatic: a sync this long after the last change
        every_ms: int = 300_000,  # automatic: and this often while the app is open
        count_ms: int = 3_000,  # the waiting changes are counted this long after the last change
        autostart: bool = True,  # False: no timer and no first sync (tests, screenshots)
        first_ms: int = FIRST_SYNC_MS,  # automatic: a sync this long after the app opens
        local_busy: Callable[[], bool] | None = None,  # the computer-to-computer Sync is at work in the library
        local_hold_days: Callable[[], int] | None = None,  # days this computer's holding folder keeps files
        may_sync: Callable[[], str] | None = None,  # "" or why a sync must wait now (P_WIFI); the phone only
        sync_roots: Callable[[], list[Path | None]] | None = None,  # every folder here the other Sync works on
    ):
        super().__init__(parent)
        self._drives = drives
        self._config = config if config is not None else sc.StorageConfig.load()
        self._now = now or datetime.now
        self._injected_storage = open_storage
        self._open_state = open_state or sc.open_state
        self._sync_library = sync_library
        self._sync_roots = sync_roots
        self._local_busy = local_busy or (lambda: False)
        self._may_sync = may_sync or (lambda: "")
        self._local_hold_days = local_hold_days or (lambda: LOCAL_HOLD_DAYS)
        cfg = self._config
        self._to_free = [f for f in cfg.pending_free if cfg.enabled and
                         (f in cfg.skip_folders or (cfg.keep_previews and cfg.previews_only))]
        self._expired_on = None  # the day this computer's holding folder was last cleared of what was held long enough
        self._closing = False
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.progress.connect(self._on_progress)
        self._watchdog = self._timer(60_000, True, self._warn_stalled) if _DESKTOP else None
        self._relay.runDone.connect(self._on_run_done)
        self._relay.taskDone.connect(self._on_task_done)
        self._cancel = threading.Event()
        self._run_thread: threading.Thread | None = None
        self._run_mode = ""
        self._task_thread: threading.Thread | None = None
        self._task_kind = ""
        self._queued: list[tuple[str, Callable[[], tuple[bool, str, object]]]] = []
        self._refresh_viewer = False
        self._sync_again = False  # the owner asked while something else held the state: sync as soon as it is free
        self._auto_again = False  # a change was noted while a sync ran: the automatic timer fires again
        self._check_cancel = threading.Event()
        self._pending: list[tuple[str, str, str, str]] = []  # answers (kind, path, answer, seen) written at the next sync
        self._partial: dict[tuple[str, str, str], dict[str, str]] = {}  # answers to some parts of a settings question
        self._qmeta: dict[str, _QMeta] = {}
        self._names: dict[str, str] = {}  # device id -> name, as last read from the storage
        self._this_id = ""
        # What the screens read. The accessors below return exactly these; a screenshot sets them directly.
        self._status = Status(
            state=IDLE if cfg.enabled else OFF,
            last_sync=_parse_time(cfg.last_sync) if cfg.enabled else None,
            automatic=cfg.automatic,
            joining=cfg.enabled and (cfg.first_upload or cfg.join_waits),
            first_upload=cfg.enabled and cfg.first_upload,
            compare_needed=cfg.enabled and cfg.join_waits,  # compared again shortly: the numbers are not kept
            paused=cfg.enabled and cfg.paused,
        )
        self._run: Run | None = None
        self._storage: StorageInfo | None = None
        self._library = LibraryInfo()
        self._devices: list[DeviceRow] = []
        self._questions: list[QuestionView] = []
        self._kept_names: list[KeptName] = []
        self._join: JoinSummary | None = None
        self._outcome: Outcome | None = None
        if cfg.enabled:
            self._storage = StorageInfo(cfg.kind, KIND_LABELS.get(cfg.kind, ""), _display(cfg), hold_days=cfg.hold_days)
            self._library = self._library_now(LibraryInfo())

        self._t_first = self._t_every = self._t_change = self._t_count = None
        # While sync is off no timer exists (design rule 8); turning it on makes them.
        self._timings = (first_ms, every_ms, after_change_ms, count_ms) if autostart else None
        if cfg.enabled:
            self._start_timers(first=True)

    def _start_timers(self, first: bool) -> None:
        if self._timings is None or self._closing:
            return
        first_ms, every_ms, after_change_ms, count_ms = self._timings
        if self._t_every is None:
            self._t_first = self._timer(first_ms, True, self._on_first)
            self._t_every = self._timer(every_ms, False, self._on_every)
            self._t_change = self._timer(after_change_ms, True, self._on_change)
            self._t_count = self._timer(count_ms, True, self._on_count)
        if first:
            self._t_first.start()  # type: ignore[union-attr]
        self._t_every.start()  # type: ignore[union-attr]

    def _timer(self, interval: int, single: bool, slot: Callable[[], None]) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(single)
        timer.setInterval(max(1, interval))
        timer.timeout.connect(slot)
        return timer

    def _library_now(self, previous: LibraryInfo) -> LibraryInfo:
        cfg = self._config
        shown = cfg.library.display if cfg.library is not None else ""
        try:
            folder = sc.library_folder(cfg, self._drives.volumes)
        except sc.StorageConfigError:
            return replace(previous, display=shown, reachable=False)
        try:
            days = max(1, int(self._local_hold_days()))
        except Exception:
            days = LOCAL_HOLD_DAYS
        skipped = len(cfg.skip_folders)
        keeps = "previews" if cfg.keep_previews and cfg.previews_only else "chosen" if skipped else "everything"
        return replace(
            previous, folder=folder, display=shown, reachable=True, hold_days=days, skipped=skipped, keeps=keeps,
        )

    # ---- what the screens read (main thread, never blocks) ------------------------------------
    @property
    def config(self) -> sc.StorageConfig:
        return self._config

    def status(self) -> Status:
        return self._status

    def run(self) -> Run | None:
        """Where the running sync stands; None when none runs."""
        return self._run

    def storage(self) -> StorageInfo | None:
        """None while storage sync is off."""
        return self._storage

    def library(self) -> LibraryInfo:
        return self._library

    def devices(self) -> list[DeviceRow]:
        """The devices that sync with the storage, this computer first, as last read from the storage."""
        return list(self._devices)

    def questions(self) -> list[QuestionView]:
        return list(self._questions)

    def kept_names(self) -> list[KeptName]:
        """Files that stay on the storage because this computer cannot hold their names (Windows: a reserved
        name, a character it never allows, a name that ends in a dot or space, two names that differ only by
        case). Never renamed, brought down or removed. As found by the last sync; empty on other systems."""
        return list(self._kept_names)

    def join_summary(self) -> JoinSummary | None:
        return self._join

    def last_outcome(self) -> Outcome | None:
        return self._outcome

    def sync_wanted(self) -> bool:
        """True while a sync runs, or one was asked for and starts as soon as the worker is free."""
        return self._run_thread is not None or self._sync_again

    def unsent(self) -> int:
        """Changes that are on this computer only, for the question when the app quits (0: quit quietly).
        0 while sync is off, in "Only when I press Sync" and while the first upload or a join is unfinished."""
        st = self._status
        if st.state == OFF or not st.automatic or st.joining or st.join_waits:
            return 0
        return st.waiting

    def suggested_library(self) -> Path | None:
        """The library folder to offer in set-up: the one the computer-to-computer Sync uses, if any."""
        if self._sync_library is None:
            return None
        try:
            return self._sync_library()
        except Exception:
            return None

    def suggested_name(self) -> str:
        """A name for this computer to offer in set-up (the computer's short host name)."""
        return short_hostname()

    # ---- small internals ---------------------------------------------------------------------------
    def _save(self) -> None:
        try:
            self._config.save()
        except OSError as exc:
            log.warning("could not save the storage sync settings: %s", exc.strerror or type(exc).__name__)

    def _set_status(self, **changes) -> None:
        cfg = self._config
        base = dict(
            automatic=cfg.automatic, paused=cfg.paused and cfg.enabled,
            join_waits=cfg.join_waits and cfg.enabled and self._join is not None,
            compare_needed=cfg.join_waits and cfg.enabled and self._join is None,
            first_upload=cfg.first_upload and cfg.enabled, questions=len(self._questions),
        )  # fmt: skip
        self._status = replace(self._status, **{**base, **changes})

    def _opener(self, volumes: list) -> Callable[[sc.StorageConfig], object]:
        injected = self._injected_storage
        if injected is not None:
            return injected
        return lambda cfg: sc.open_storage(cfg, volumes)

    def _open_draft(self, cfg: sc.StorageConfig, draft: Draft, volumes: list):
        """The connector for a draft: with the draft's own login, which is stored nowhere."""
        if self._injected_storage is not None:
            return self._injected_storage(cfg)
        if cfg.kind == sc.KIND_FOLDER and cfg.library is None:  # a test of the folder alone
            from .core.storage.folder import FolderStorage

            if cfg.folder.folder is None:
                raise sc.StorageConfigError("Choose the storage folder first.")
            return FolderStorage(cfg.folder.folder.path)
        return sc.open_storage(
            cfg, volumes, s3_login=(draft.access_key, draft.secret_key), webdav_password=draft.dav_password
        )

    def _state_busy(self) -> bool:
        """True while a worker holds this device's sync data (a sync, or a count or check)."""
        return self._run_thread is not None or self._task_kind in ("count", "check")

    # ---- timers ---------------------------------------------------------------------------------------
    def _on_first(self) -> None:
        cfg = self._config
        if not cfg.enabled or self._closing:
            return
        if cfg.join_waits:
            if self._run_thread is None and not self._state_busy():
                self._launch("compare")
            return
        self._auto("first")

    def _on_every(self) -> None:
        self._auto("every")

    def _on_change(self) -> None:
        self._auto("change")

    def _on_count(self) -> None:
        from .core.storagesync import engine as eng

        if not self._config.enabled or self._closing or self._state_busy() or self._task_thread is not None:
            return
        cfg, volumes, open_state = copy.deepcopy(self._config), self._drives.volumes, self._open_state

        def work() -> tuple[bool, str, object]:
            state = open_state()
            try:
                root = sc.library_folder(cfg, volumes)
                engine = eng.Engine(root, None, state, name=cfg.device_name)  # type: ignore[arg-type]
                return True, "", engine.look_here()  # never asks the storage
            finally:
                _close(state)

        self._start_task("count", work)

    def _auto(self, why: str) -> None:
        """A timer fired: sync, when that is wanted now."""
        cfg = self._config
        if not cfg.enabled or self._closing or not cfg.automatic or cfg.paused or cfg.join_waits:
            return
        allowed = ("", P_OFFLINE, P_FULL, P_WIFI) if why == "every" else ("",)
        if self._status.problem not in allowed:
            return
        if self._state_busy():
            if why == "change":
                self._auto_again = True
            return
        self._launch("sync")

    # ---- set-up ---------------------------------------------------------------------------------
    def test_connection(self, draft: Draft | None) -> bool:
        """Try the storage in ``draft`` (None: the storage this computer syncs with, with its stored login): reach it, log in, write, read back and remove a test file, and find
        out what it can do. Ends with ``testFinished``. For SFTP it first makes the app's key and installs it
        with ``draft.password`` when the key is not accepted yet; an unknown or changed server identity ends
        with ``hostKeyQuestion`` instead (call ``trust_host`` and test again). Stores nothing."""
        if self._closing:
            return False
        volumes = self._drives.volumes
        if draft is None:
            if not self._config.enabled:
                return False
            cfg, password, kind = copy.deepcopy(self._config), "", self._config.kind
            stored = self._opener(volumes)
        else:
            cfg, password, kind = _candidate(self._config, draft, "", None, volumes), draft.password, draft.kind
            stored = None

        return self._start_task("test", self._test_work(cfg, password, kind, stored, draft, volumes))

    def _test_work(self, cfg, password, kind, stored, draft, volumes) -> Callable[[], tuple[bool, str, object]]:
        from .core.storage.base import NotFound

        def work() -> tuple[bool, str, object]:
            lines: list[TestLine] = []

            def bad(exc: BaseException, storage: object = None) -> tuple[bool, str, object]:
                if draft is not None and kind == sc.KIND_SFTP and isinstance(exc, NotFound) and storage is not None:
                    offer = _folder_offer(storage)  # only in set-up: the folder is missing, and may be made
                    if offer is not None:
                        return True, "", TestResult(False, tuple(lines) + offer.lines, offer.missing_folder)
                problem, text = _failure(exc)
                detail = "Was the key or password changed?" if problem == P_LOGIN else ""
                lines.append(TestLine("bad", text, detail))
                return True, "", TestResult(False, tuple(lines))

            storage = None
            try:
                try:
                    if kind == sc.KIND_SFTP:
                        check = _prepare_sftp(cfg, password)
                        if check is not None:
                            return True, "", check
                    storage = stored(cfg) if stored is not None else self._open_draft(cfg, draft, volumes)
                    next(iter(storage.list("")), None)  # reaches the server and logs in
                except Exception as exc:
                    return bad(exc, storage)
                lines.append(TestLine("ok", "The server answers, and the login is accepted"))
                address = cfg.s3.endpoint if kind == sc.KIND_S3 else cfg.webdav.url if kind == sc.KIND_WEBDAV else ""
                if address.lower().startswith("http://"):
                    lines.append(TestLine(
                        "warn",
                        "The address starts with http://, so "
                        + ("your photos travel" if kind == sc.KIND_S3 else "the login travels") + " unprotected",
                        "Use https:// if the server offers it.",
                    ))  # fmt: skip
                try:
                    _round_trip(storage)
                except Exception as exc:
                    return bad(exc, storage)
                lines.append(TestLine("ok", "A test file can be written, read back and removed"))
                try:
                    probe = getattr(storage, "check_abilities", None)
                    abilities = probe() if callable(probe) else storage.abilities
                except Exception as exc:
                    return bad(exc)
                if abilities.refuses_existing_write:
                    lines.append(TestLine("ok", "Two devices cannot write over each other's file"))
                else:
                    lines.append(TestLine(
                        "warn", "This server lets two devices write a new file of the same name at the same moment.",
                        "The app looks first, so this only matters if two devices add a photo of the same name in "
                        "the same second.",
                    ))  # fmt: skip
                if abilities.resumes_uploads:
                    lines.append(TestLine("ok", "A large upload that is interrupted continues where it stopped"))
                else:
                    lines.append(TestLine("info", "A large upload that is interrupted starts again from the beginning"))
                return True, "", TestResult(True, tuple(lines))
            finally:
                _close(storage)

        return work

    def make_library_folder(self, draft: Draft) -> bool:
        """Set-up, SFTP only: the owner pressed "Make the folder" after a test found it missing. Makes that one
        folder (never its parents, never over something that is there), then tests again, which ends with
        ``testFinished`` as well."""
        if self._closing or draft.kind != sc.KIND_SFTP:
            return False
        volumes = self._drives.volumes
        cfg = _candidate(self._config, draft, "", None, volumes)

        test = self._test_work(cfg, draft.password, draft.kind, None, draft, volumes)

        def work() -> tuple[bool, str, object]:
            storage = None
            try:
                try:
                    check = _prepare_sftp(cfg, draft.password)
                    if check is not None:
                        return True, "", check
                    storage = self._open_draft(cfg, draft, volumes)
                    storage.make_library_folder()
                except Exception as exc:
                    text = _failure(exc)[1]
                    return True, "", TestResult(False, (TestLine("bad", text),))
            finally:
                _close(storage)
            return test()  # and test again, which says whether the folder is there now

        return self._start_task("test", work)

    def trust_host(self, check: object) -> None:
        """The owner confirmed the server's fingerprint (``hostKeyQuestion``): remember it."""
        if not isinstance(check, sshsetup.HostCheck) or check.state != sshsetup.NEW or check.found is None:
            return  # a server whose identity changed is never trusted from here
        try:
            sshsetup.confirm_host(sshsetup.SshTarget(check.host, "", check.port), check.found)
        except sshsetup.SshError as exc:
            log.warning("could not remember the server's key: %s", exc.message)

    def forget_host(self, check: object) -> None:
        """The owner says the server was replaced: forget its saved identity. The next test asks about the new
        one as for a server seen for the first time."""
        if not isinstance(check, sshsetup.HostCheck):
            return
        try:
            sshsetup.forget_host_key(sshsetup.SshTarget(check.host, "", check.port))
        except (sshsetup.SshError, OSError) as exc:
            log.warning("could not forget the server's key: %s", type(exc).__name__)

    def look_at_storage(self, draft: Draft, library: Path) -> bool:
        """What the folder on the storage holds, and how large ``library`` is. Ends with ``foundReady``."""
        from .core.storagesync import engine as eng
        from .core.storagesync import scan

        if self._closing:
            return False
        volumes = self._drives.volumes
        cfg = _candidate(self._config, draft, "", Path(library), volumes)
        library = Path(library)

        def work() -> tuple[bool, str, object]:
            storage = None
            try:
                storage = self._open_draft(cfg, draft, volumes)
                kind, found = eng.look_at_storage(storage)
            except Exception as exc:
                return True, "", Found(error=_failure(exc)[1])
            finally:
                _close(storage)
            files = size = 0
            for item in scan.walk(library):
                if isinstance(item, scan.Found) and not item.is_dir:
                    files += 1
                    size += item.size
            return True, "", Found(kind, tuple(d.name for d in found if d.name), files, size)

        return self._start_task("look", work)

    def turn_on(self, draft: Draft, device_name: str, library: Path) -> bool:
        """Store the settings and the login, and join. Ends with ``setupFinished``. An empty storage: the
        first upload starts right away. A storage that already holds the library: the comparison starts
        (COMPARING) and ends with ``joinReady``; nothing is copied until ``start_join``."""
        if self._closing or self._config.enabled or self._run_thread is not None or self._state_busy():
            return False
        volumes = self._drives.volumes
        candidate = _candidate(self._config, draft, device_name, Path(library), volumes)
        candidate.enabled = False
        return self._launch("turn_on", candidate=candidate, draft=draft)

    def start_join(self) -> bool:
        """"Start" in the join window: carry out what the comparison found."""
        cfg = self._config
        if not cfg.enabled or self._closing or not cfg.join_waits or self._join is None or self._run_thread is not None:
            return False
        cfg.join_waits = False
        self._save()
        self._join = None
        self._set_status(joining=True)
        self.changed.emit()
        return self._request_sync()

    # ---- syncing --------------------------------------------------------------------------------
    def note_change(self) -> None:
        """Something in the library changed (an edit, a tag, an import, a move, a delete). The number of
        waiting changes is counted again shortly, and, in automatic mode, a sync starts a minute after the
        last call."""
        if not self._config.enabled or self._closing:
            return
        if self._t_count is not None:
            self._t_count.start()
        if self._t_change is not None:
            self._t_change.start()

    def sync_now(self) -> bool:
        """Start a sync now ("Sync now", "Try now", "Check again", "Resume"). False when one is running."""
        cfg = self._config
        if not cfg.enabled or self._closing or self._run_thread is not None:
            return False
        self._refresh_viewer = True
        if cfg.paused:
            cfg.paused = False
            self._save()
            self._set_status()
            self.changed.emit()
        if cfg.join_waits:  # the comparison is done again (it is cheap the second time)
            if self._state_busy():
                self._sync_again = True
                return True
            return self._launch("compare")
        return self._request_sync()

    def _request_sync(self) -> bool:
        """Sync as soon as nothing else holds this device's sync data."""
        cfg = self._config
        if not cfg.enabled or self._closing or cfg.join_waits:
            return False
        if self._state_busy():
            self._sync_again = True
            return True
        return self._launch("sync")

    def stop(self) -> None:
        """Stop the running sync after the file on its way. What was done stays done."""
        self._sync_again = False
        self._auto_again = False
        if self._run_thread is not None and not self._closing and self._status.state in (SYNCING, COMPARING):
            self._cancel.set()
            self._set_status(state=STOPPING)
            self.changed.emit()

    def pause(self) -> None:
        """Pause the first upload: stop, and start nothing by itself until ``sync_now``."""
        cfg = self._config
        if not cfg.enabled:
            return
        cfg.paused = True
        self._save()
        self._set_status()
        self.stop()
        self.changed.emit()

    def answer(self, question_id: str, answer: str) -> None:
        """The owner chose (``QuestionView.id``, ``Choice.answer``). The question leaves ``questions()`` at
        once and the next sync, started right away, carries the answer out."""
        meta = self._qmeta.get(question_id)
        if meta is None or self._closing:
            return
        key = (meta.kind, meta.path, meta.seen)
        complete = True
        if meta.kind == codes.SETTINGS:
            got = self._partial.setdefault(key, {})
            got[meta.part] = answer
            if set(meta.parts) <= set(got):
                self._pending.append((meta.kind, meta.path, json.dumps({p: got[p] for p in meta.parts}), meta.seen))
                self._partial.pop(key, None)
            else:
                complete = False
        elif meta.paths:
            self._pending.extend((meta.kind, path, answer, seen) for path, seen in meta.paths)
        else:
            self._pending.append((meta.kind, meta.path, answer, meta.seen))
        self._questions = [v for v in self._questions if v.id != question_id]
        self._qmeta.pop(question_id, None)
        self._set_status()
        self.questionsChanged.emit()
        self.changed.emit()
        if complete:
            self._request_sync()

    def rejoin(self) -> bool:
        """"Join again…" after codes.COPIED or codes.OUTDATED: compare from scratch, as a new device."""
        if not self._config.enabled or self._closing or self._run_thread is not None or self._state_busy():
            return False
        # From here on nothing is copied before "Start", also when the comparison is stopped or the app quits.
        self._config.join_waits = True
        self._join = None
        self._save()
        self._set_status(joining=True)
        return self._launch("rejoin")

    # ---- the worker of a sync ---------------------------------------------------------------------
    def _launch(self, mode: str, *, candidate: sc.StorageConfig | None = None, draft: Draft | None = None) -> bool:
        from .core.storagesync import engine as eng

        if self._closing or self._run_thread is not None:
            return False
        if mode == "sync":
            wait = self._may_sync()
            if wait:  # the phone on mobile data with "Wi-Fi only" on: nothing is sent until that changes
                self._set_status(state=IDLE, problem=wait, message="")
                self.changed.emit()
                return False
        refresh_viewer = self._refresh_viewer
        if mode == "sync":
            self._refresh_viewer = False
        to_free, self._to_free = (tuple(self._to_free), []) if mode == "sync" else ((), self._to_free)
        cfg = copy.deepcopy(candidate if candidate is not None else self._config)
        storage_changed = mode == "turn_on" and cfg.address() != self._config.address()
        volumes = self._drives.volumes
        answers, self._pending = list(self._pending), []
        names, open_state, guard = dict(self._names), self._open_state, self._guard
        open_storage = self._opener(volumes)
        self._sync_again = self._auto_again = False
        self._cancel = cancel = threading.Event()
        # The folders to free travel with the run from the start: a sync that fails before it gets to them hands
        # them back for the next one (_on_run_done).
        done = _Done(mode, answers=answers, draft=draft, candidate=candidate, to_free=to_free)
        this = self
        local_busy = self._local_busy
        expire_days, expire_now = 0, self._now()
        if mode == "sync" and self._expired_on != self._now().date():
            try:
                expire_days = max(1, int(self._local_hold_days()))
            except Exception:
                expire_days = 0

        def forward(progress: eng.Progress, rate: _Rate, last: list) -> None:
            speed = rate.update(progress.done_size) if progress.phase == codes.MOVING else 0.0
            moment = time.monotonic()
            if moment - last[0] < PROGRESS_INTERVAL and progress.phase == last[1]:
                return
            last[0], last[1] = moment, progress.phase
            try:
                guard.emit("progress", _run_of(progress, speed))
            except RuntimeError:
                pass

        def work() -> None:
            storage = state = engine = None
            try:
                if cfg.library is not None:
                    try:
                        sc.library_folder(cfg, volumes)
                    except sc.StorageConfigError:
                        raise eng.Stopped(codes.MISSING, "The library folder is not there. Is its drive connected?") from None
                if mode == "turn_on" and draft is not None and draft.kind == sc.KIND_SFTP:
                    check = _prepare_sftp(cfg, draft.password)
                    if check is not None:
                        done.host_check = check
                        return
                storage = this._open_draft(cfg, draft, volumes) if draft is not None else open_storage(cfg)
                if mode == "turn_on":
                    done.found, _devices = eng.look_at_storage(storage)
                state = open_state()
                engine = sc.make_engine(cfg, storage, state, volumes=volumes)  # type: ignore[arg-type]
                # "Gently" read from the live settings, so a change made during this sync takes effect in it
                engine.preview_limit = lambda most=engine.preview_workers: 1 if this._config.gentle_previews else most
                done.root = engine.root
                rate, last = _Rate(), [0.0, ""]
                engine.on_progress = lambda p: forward(p, rate, last)
                for kind, path, text, seen in answers:
                    state.answer(kind, path, text, seen=seen)  # type: ignore[attr-defined]
                done.answers_written = True
                if mode == "sync":
                    engine.publish_viewer = _DESKTOP
                    if _DESKTOP:
                        engine.parallel_inventory = cfg.kind == sc.KIND_SFTP
                    engine.refresh_viewer = refresh_viewer
                    done.summary = engine.sync_once(cancel.is_set)
                    if expire_days and not local_busy():
                        # What this computer's holding folder held long enough leaves it, once a day: after this
                        # sync went through (its journal is done with the holding folder), holding this device's
                        # sync lock (no other sync of it is filling the folder), never while the other Sync works.
                        try:
                            with engine.alone():
                                held.expire(engine.root, expire_days, expire_now)
                            done.expired_local = True
                        except eng.Stopped:
                            pass  # another sync of this device holds it: tried again next time
                        except Exception as exc:
                            log.warning("storage sync: the holding folder could not be cleared (%s)", type(exc).__name__)
                    if to_free:
                        # After the sync, so what was only here is on the storage first. Each file is checked
                        # against the storage again before it leaves this computer.
                        done.freed = engine.free(to_free, cancel.is_set)
                    return
                if mode == "turn_on":
                    if done.found == codes.STORAGE_OTHER:
                        raise eng.Stopped(codes.NOT_EMPTY, NOT_EMPTY_TEXT)
                    if state.device:  # turned on before: what it remembered cannot be trusted
                        engine.rejoin(storage_changed=storage_changed)
                    else:
                        engine.join()
                    if done.found == codes.STORAGE_LIBRARY:
                        done.look = engine.look(cancel.is_set)
                    return
                if mode == "rejoin":
                    engine.rejoin()
                done.look = engine.look(cancel.is_set)
            except eng.Cancelled:
                done.cancelled = True
                done.summary = engine.summary if engine is not None else None
            except eng.Stopped as exc:
                done.error = _failure(exc)
                done.summary = engine.summary if engine is not None else None
            except Exception as exc:
                done.error = _failure(exc)
            finally:
                try:
                    if state is not None and engine is not None:
                        done.gathered = this._gather(done, cfg, engine, state, storage, names)
                finally:
                    _close(state)
                    _close(storage)

        def run() -> None:
            try:
                work()
            except BaseException as exc:  # never leave the page waiting
                done.error = done.error or _failure(exc)
            try:
                guard.emit("runDone", done)
            except RuntimeError:
                pass

        self._run_mode = mode
        self._run = Run()
        self._set_status(state=SYNCING if mode == "sync" else COMPARING)
        self._run_thread = threading.Thread(target=run, name=f"fotothiki-storage-{mode}", daemon=True)
        self._run_thread.start()
        if self._watchdog is not None:
            self._watchdog.start()
        self.changed.emit()
        return True

    @staticmethod
    def _gather(done: _Done, cfg: sc.StorageConfig, engine: eng.Engine, state, storage, names: dict) -> _Gathered:
        """Read, on the worker, what the screens show after a sync: the state, the storage, the holding folders."""
        from .core.storagesync import engine as eng
        from .core.storagesync.steps import HeldStorage

        g = _Gathered()
        net = done.error is None or done.error[0] not in (P_OFFLINE, P_LOGIN, P_HOST, P_FULL)

        def attempt(step: Callable[[], object]):
            try:
                return step()
            except Exception as exc:
                log.warning("storage sync: could not read something afterwards (%s)", type(exc).__name__)
                return None

        g.device_id = state.device
        g.waiting = attempt(engine.waiting)
        stays = attempt(engine.stays_on_storage)
        g.kept_names = None if stays is None else [KeptName(path, why) for path, why in stays]
        g.joining = attempt(lambda: bool(state.get("joining")))
        g.totals = attempt(state.remote_totals)
        g.library = attempt(state.disk_totals)
        stats = attempt(lambda: held.stats(engine.root))
        g.local_held = HeldStats(*stats) if stats is not None else None
        if net and storage is not None:
            g.devices = attempt(lambda: eng.devices(storage))
            g.connected = g.devices is not None
            if g.devices is not None:
                names = {**names, **{d.id: d.name for d in g.devices if d.name}}

            def storage_held() -> HeldStats:
                batches = held.storage_batches(HeldStorage(storage))
                return HeldStats(sum(b.count for b in batches), sum(b.size for b in batches),
                                 tuple(b.name for b in batches if b.count))

            g.storage_held = attempt(storage_held)
        views = attempt(lambda: _question_views(state, engine.root, names, cfg.hold_days))
        g.questions = views
        return g

    def _warn_stalled(self) -> None:
        if self._run is not None and not self._closing:
            log.warning("Storage sync has reported no progress for 60 seconds (phase=%s, count=%d)",
                        self._run.phase, self._run.done)

    def _on_progress(self, run: Run) -> None:
        if self._run_thread is not None and not self._closing:
            self._run = run
            if self._watchdog is not None:
                self._watchdog.start()
            if _DESKTOP and run.phase == codes.READING and self._storage and not self._storage.connected:
                self._storage = replace(self._storage, connected=True)
                self.changed.emit()
            self.progressChanged.emit(run)

    def _on_run_done(self, done: _Done) -> None:
        if self._watchdog is not None:
            self._watchdog.stop()
        thread, self._run_thread = self._run_thread, None
        self._run = None
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        if done.expired_local:
            self._expired_on = self._now().date()
        if done.to_free and done.freed is None and self._config.enabled:  # it did not get that far: next time
            cfg = self._config
            again = [f for f in done.to_free if (f in cfg.skip_folders or (cfg.keep_previews and cfg.previews_only))
                     and f not in self._to_free]
            self._to_free = again + self._to_free
        if done.to_free and self._config.enabled:
            # Until completion the on-disk list includes the running request. A
            # quit or a failed sync therefore cannot drop a confirmed Free.
            self._config.pending_free = list(self._to_free)
            self._save()
        if not done.answers_written and self._config.enabled:  # they did not reach the state: wait for the next sync
            self._pending = done.answers + self._pending
        if done.mode == "turn_on":
            self._finish_turn_on(done)
        elif not self._config.enabled:  # turned off while it ran
            self._set_status(state=OFF)
            self.changed.emit()
        else:
            self._finish_run(done)
        self._after_work()

    def _after_work(self) -> None:
        """Whatever waited for the worker: queued tasks, a sync somebody asked for meanwhile."""
        if self._closing:
            return
        if self._queued and self._task_thread is None:
            kind, work = self._queued.pop(0)
            self._start_task(kind, work)
        if self._sync_again and not self._state_busy():
            self._sync_again = False
            if self._config.join_waits:
                self._launch("compare")
            else:
                self._request_sync()
        elif self._auto_again and not self._state_busy():
            self._auto_again = False
            self._auto("change")

    def _apply_gathered(self, done: _Done, connected: bool) -> None:
        """Take what the worker read into the pages' data."""
        cfg, g = self._config, done.gathered
        if g.device_id:
            self._this_id = g.device_id
        if g.devices is not None:
            self._names.update({d.id: d.name for d in g.devices if d.name})
        if g.waiting is not None:
            self._set_status(waiting=g.waiting)
        if g.kept_names is not None:
            self._kept_names = g.kept_names
        if g.joining is not None:
            self._set_status(joining=g.joining)
        before = self._storage or StorageInfo(cfg.kind, KIND_LABELS.get(cfg.kind, ""), _display(cfg))
        files, size = g.totals if g.totals is not None else (before.files, before.size)
        self._storage = replace(
            before, kind=cfg.kind, label=KIND_LABELS.get(cfg.kind, ""), display=_display(cfg), files=files, size=size,
            held=g.storage_held if g.storage_held is not None else before.held, hold_days=cfg.hold_days,
            connected=connected,
        )  # fmt: skip
        lib = self._library
        if g.library is not None:
            lib = replace(lib, files=int(g.library[0]), size=int(g.library[1]))
        if g.local_held is not None:
            lib = replace(lib, held=g.local_held)
        self._library = replace(self._library_now(lib), files=lib.files, size=lib.size, held=lib.held)
        rows = [DeviceRow(self._this_id, cfg.device_name, self._status.last_sync, True)]
        if g.devices is not None:
            rows += [DeviceRow(d.id, d.name, _local(d.synced)) for d in g.devices if d.id != self._this_id]
        else:
            rows += [row for row in self._devices if not row.this]
        self._devices = rows
        if g.questions is not None:
            self._set_questions(g.questions)

    def _set_questions(self, built: list[tuple[QuestionView, _QMeta]]) -> None:
        """The questions the state holds, less the ones the owner answered and no sync has carried out yet."""
        hidden = {(kind, path, seen) for kind, path, _answer, seen in self._pending}
        visible = []
        for view, meta in built:
            key = (meta.kind, meta.path, meta.seen)
            if key in hidden or meta.part in self._partial.get(key, {}):
                continue
            visible.append((view, meta))
        for key in [k for k in self._partial if not any((m.kind, m.path, m.seen) == k for _v, m in built)]:
            del self._partial[key]  # the question is gone: so are its half answers
        self._qmeta = {view.id: meta for view, meta in visible}
        views = [view for view, _meta in visible]
        changed = views != self._questions
        self._questions = views
        self._set_status()
        if changed:
            self.questionsChanged.emit()

    def _finish_run(self, done: _Done) -> None:
        cfg = self._config
        problem, message = done.error or ("", "")
        silent = problem == codes.RUNNING  # another sync of this device held it: nothing to show
        if silent:
            problem = message = ""
        connected = done.error is None or problem not in (P_OFFLINE, P_LOGIN, P_HOST, P_FULL)
        if done.gathered.device_id or done.gathered.questions is not None:
            self._apply_gathered(done, connected and not silent)
        elif self._storage is not None and not silent:  # it never got as far as reading anything
            self._storage = replace(self._storage, connected=False)
            self._library = self._library_now(self._library)
        changes: dict = {"state": IDLE, "problem": problem, "message": message}
        now = self._now()
        finished = done.error is None
        if finished and done.mode == "sync" and not done.cancelled:
            cfg.last_sync = now.isoformat(timespec="seconds")
            changes["last_sync"] = now
            if cfg.first_upload and not done.cancelled and done.gathered.joining is False:
                cfg.first_upload = False
        if done.mode in ("compare", "rejoin") and finished and not done.cancelled and done.look is not None:
            look = done.look
            self._join = JoinSummary(
                look.same, look.upload, look.upload_size, look.download, look.download_size, look.conflicts,
                look.deleted_elsewhere, free_space=_free_space(done.root),
            )  # fmt: skip
            cfg.join_waits = True
            changes["joining"] = True
        text = ""
        if done.mode == "sync" and not silent:
            text = message if done.error else _outcome_text(done.summary, cfg.hold_days, done.cancelled)
            if finished:
                cfg.last_summary = text
        if finished and done.mode in ("sync", "compare", "rejoin"):
            self._save()
        self._set_status(**changes)
        if self._storage is not None and self._status.last_sync is not None:
            self._devices = [replace(row, synced=self._status.last_sync) if row.this else row for row in self._devices]
        self.changed.emit()
        if done.mode in ("compare", "rejoin"):
            if done.error is not None and not silent:
                self.taskFinished.emit("join", False, message)
            elif done.look is not None and not done.cancelled:
                self.joinReady.emit(self._join)
            return
        if done.mode == "sync" and not silent:
            summary = done.summary
            outcome = Outcome(
                ok=done.error is None, cancelled=done.cancelled, text=text,
                changed_here=tuple(summary.changed_here) if summary is not None else (),
            )  # fmt: skip
            self._outcome = outcome
            self.syncFinished.emit(outcome)
            if summary is not None and summary.changed_here and done.root is not None:
                self.pathsChanged.emit([str(done.root / p) for p in summary.changed_here])
            if done.freed is not None:
                freed = done.freed
                self.freedFinished.emit(FreedResult(freed.files, freed.size, tuple(freed.kept)))  # type: ignore[attr-defined]
                if freed.files and done.root is not None:  # type: ignore[attr-defined]
                    self.pathsChanged.emit([str(done.root / path) for path in freed.paths])

    def _finish_turn_on(self, done: _Done) -> None:
        draft = done.draft
        done.draft = None
        if done.host_check is not None:
            self._set_status(state=OFF)
            self.changed.emit()
            self.hostKeyQuestion.emit(done.host_check)
            self.setupFinished.emit(False, "Confirm the server's identity first.")
            return
        if done.error is not None or done.cancelled or done.candidate is None:
            self._set_status(state=OFF)
            self.changed.emit()
            self.setupFinished.emit(False, done.error[1] if done.error else "Stopped before it was finished.")
            return
        cfg = self._config
        candidate = done.candidate
        for item in fields(candidate):
            if item.name != "file_path":
                setattr(cfg, item.name, getattr(candidate, item.name))
        try:
            if isinstance(draft, Draft):
                if cfg.kind == sc.KIND_S3:
                    sc.set_s3_login(draft.access_key, draft.secret_key)
                elif cfg.kind == sc.KIND_WEBDAV:
                    sc.set_webdav_password(draft.dav_password)
        except Exception as exc:
            log.warning("could not store the storage login: %s", type(exc).__name__)
            self._set_status(state=OFF)
            self.changed.emit()
            self.setupFinished.emit(False, "The login could not be stored on this computer.")
            return
        empty = done.found == codes.STORAGE_EMPTY
        cfg.enabled, cfg.paused = True, False
        cfg.first_upload, cfg.join_waits = empty, not empty
        cfg.last_sync = cfg.last_summary = ""
        self._save()
        self._questions, self._qmeta, self._partial, self._outcome = [], {}, {}, None
        self._kept_names = []
        self._join = None
        if not empty and done.look is not None:
            look = done.look
            self._join = JoinSummary(
                look.same, look.upload, look.upload_size, look.download, look.download_size, look.conflicts,
                look.deleted_elsewhere, free_space=_free_space(done.root),
            )  # fmt: skip
        self._storage = None
        self._library = self._library_now(LibraryInfo())
        self._devices = []
        self._set_status(state=IDLE, problem="", message="", last_sync=None, waiting=0, joining=True)
        self._apply_gathered(done, True)
        self._start_timers(first=False)  # set-up starts the first sync (or the join) itself
        self.changed.emit()
        self.setupFinished.emit(True, "")
        if empty:
            self._request_sync()
        elif self._join is not None:
            self.joinReady.emit(self._join)

    # ---- settings -------------------------------------------------------------------------------
    def set_automatic(self, on: bool) -> None:
        self._config.automatic = bool(on)
        self._save()
        self._set_status()
        self.changed.emit()

    def set_gentle_previews(self, on: bool) -> None:
        """"Copies for the phone": Gently (one photo at a time) or Quickly. A running sync follows it from its next
        photo."""
        self._config.gentle_previews = bool(on)
        self._save()
        self.changed.emit()

    @staticmethod
    def most_preview_renders() -> int:
        """The "up to 4" of "Copies for the phone: Quickly" on this computer; 1: nothing to choose."""
        return sc.most_preview_renders()

    def set_delete_limit(self, photos: int) -> None:
        self._config.delete_limit = photos
        self._config.normalize()
        self._save()
        self.changed.emit()

    def set_hold_days(self, days: int) -> None:
        self._config.hold_days = days
        self._config.normalize()
        self._save()
        if self._storage is not None:
            self._storage = replace(self._storage, hold_days=self._config.hold_days)
        self.changed.emit()

    def set_device_name(self, name: str) -> None:
        self._config.device_name = name.strip()
        self._config.normalize()
        self._save()
        self._devices = [replace(row, name=self._config.device_name) if row.this else row for row in self._devices]
        self.changed.emit()

    def change_login(self, draft: Draft) -> bool:
        """Store a new login for the same storage after testing it. Ends with ``taskFinished("login", ...)``."""
        from .core.storagesync import engine as eng
        from .core.storagesync import layout

        cfg = self._config
        if self._closing or not cfg.enabled:
            return False
        if draft.kind != cfg.kind:
            self.taskFinished.emit("login", False, "That is not the kind of storage this computer syncs with.")
            return True
        volumes = self._drives.volumes
        base = copy.deepcopy(cfg)
        if draft.kind == sc.KIND_SFTP:
            base.sftp = sc.SftpAddress(draft.host or cfg.sftp.host, draft.port, draft.user or cfg.sftp.user, cfg.sftp.folder)
        password, open_state = draft.password, self._open_state

        def work() -> tuple[bool, str, object]:
            storage = None
            try:
                if base.kind == sc.KIND_SFTP:
                    check = _prepare_sftp(base, password)
                    if check is not None:
                        return True, "", check
                storage = self._open_draft(base, draft, volumes)
                kind, _found = eng.look_at_storage(storage)
                if kind != codes.STORAGE_LIBRARY:
                    return False, "The storage does not hold this library.", None
                state = open_state()
                try:
                    wanted = state.library  # type: ignore[attr-defined]
                finally:
                    _close(state)
                have = layout.FormatInfo.decode(b"".join(storage.read(layout.FORMAT_FILE))).library_id
                if wanted and have != wanted:
                    return False, "The storage holds another library than this one.", None
                return True, "The new login works.", draft
            finally:
                _close(storage)

        return self._start_task("login", work)

    def turn_off(self) -> None:
        """Stop syncing on this computer. Nothing is deleted, here or on the storage; the stored login is
        forgotten. Turning it on again joins by comparing."""
        cfg = self._config
        self._cancel.set()
        self._sync_again = self._auto_again = False
        for timer in (self._t_first, self._t_every, self._t_change, self._t_count):
            if timer is not None:
                timer.stop()
        cfg.enabled = cfg.paused = cfg.join_waits = cfg.first_upload = False
        cfg.pending_free = []
        self._save()
        try:
            sc.forget_logins()
        except Exception as exc:
            log.warning("could not forget the storage login: %s", type(exc).__name__)
        self._pending, self._partial, self._qmeta = [], {}, {}
        self._to_free = []
        self._questions, self._join, self._storage, self._devices, self._run = [], None, None, [], None
        self._library = LibraryInfo()
        self._status = Status(state=OFF, automatic=cfg.automatic)
        self.questionsChanged.emit()
        self.changed.emit()

    # ---- what this computer keeps ---------------------------------------------------------------
    def keep_blocked(self) -> str:
        """Why this computer has to keep everything, as a sentence; "" when folders can be chosen. A computer
        that also uses the Sync between computers for this library (or for a folder inside it, or around it) must
        keep it whole: that sync would read the folders that are not here as deleted and remove them on the other
        computer."""
        here = self._library.folder or self._configured_library()
        try:
            others = list(self._sync_roots()) if self._sync_roots is not None else [self.suggested_library()]
        except Exception:
            others = []
        if here is not None and any(other is not None and overlapping(other, here) for other in others):
            return ("This computer also uses Sync between computers for this library, so it has to keep "
                    "all of it. That sync would take the folders that are not here for deleted.")
        return ""

    def _configured_library(self) -> Path | None:
        """The library folder the settings name, also while sync is off or the folder cannot be checked now."""
        cfg = self._config
        if cfg.library is None:
            return None
        try:
            return sc.library_folder(cfg, self._drives.volumes)
        except sc.StorageConfigError:
            path = getattr(cfg.library, "path", None)
            return Path(path) if path else None

    def partial_library(self) -> Path | None:
        """The library folder when this computer does not hold all of it: some folders are not kept, "Previews
        only" is on, or photos show from previews. Also after Turn off, which brings nothing back. The Sync between
        computers must not run on it, or on a folder inside it or around it (design, section 14). None: whole."""
        cfg = self._config
        partial = bool(cfg.skip_folders) or (cfg.keep_previews and cfg.previews_only)
        if not partial and cfg.keep_previews:
            try:
                partial = bool(self.previews())
            except Exception:
                partial = True  # cannot tell: the safe answer
        return self._configured_library() if partial else None

    def load_keep(self) -> bool:
        """The folders of the library with their sizes, and the room on this computer. Ends with ``keepLoaded``.
        Reads what the last sync wrote down; the storage is not asked."""
        from .core.storagesync import engine as eng

        cfg = self._config
        if self._closing or not cfg.enabled:
            return False
        skip, open_state, root = tuple(cfg.skip_folders), self._open_state, self._library.folder
        blocked = self.keep_blocked()

        def work() -> tuple[bool, str, object]:
            state = None
            try:
                state = open_state()
                folders = state.remote_folders()  # type: ignore[attr-defined]
                total = state.remote_totals()  # type: ignore[attr-defined]
                here = state.disk_totals()[1]  # type: ignore[attr-defined]
            except Exception as exc:
                return True, "", KeepInfo(error=_failure(exc)[1])
            finally:
                _close(state)
            away = eng.clean_folders(skip)
            rows = tuple(
                FolderRow(path, files, size, not any(path == f or path.startswith(f + "/") for f in away))
                for path, (files, size) in sorted(folders.items())
            )
            return True, "", KeepInfo(rows, total[0], total[1], _free_space(root), here, not blocked, blocked)

        return self._start_task("keep", work)

    def set_kept(self, skip_folders: list[str]) -> bool:
        """The folders this computer does not keep (library paths; an empty list: it keeps everything). A sync
        follows. Folders that are no longer kept leave this computer after it, each file only once the storage
        is seen to hold the very same one (``freedFinished`` says what left and what stays); folders that are
        kept again come down. Nothing changes on the storage or on the other devices."""
        from .core.storagesync import engine as eng

        cfg = self._config
        if self._closing or not cfg.enabled:
            return False
        wanted = list(eng.clean_folders(tuple(skip_folders)))
        if wanted and self.keep_blocked():
            return False
        cfg.skip_folders = wanted
        if wanted:
            cfg.keep_previews = True  # what is not kept here shows from previews (never turned off by itself)
        cfg.pending_free = list(wanted)
        self._save()
        self._library = self._library_now(self._library)
        # Every folder that is not kept is looked at again: one that could not be emptied last time (a photo
        # was not on the storage yet) gets another try, and an empty one costs nothing.
        self._to_free = list(wanted)
        self.changed.emit()
        if cfg.join_waits:  # joining: compare again with the new choice; nothing is copied before Start
            self._join = None
            self._set_status()
            if self._state_busy():
                self._sync_again = True
                return True
            return self._launch("compare")
        return self._request_sync()

    def set_previews_only(self, on: bool, skip_folders: list[str] | None = None) -> bool:
        """"Previews only" (#23, a device that keeps previews): no original is kept here. A sync follows, and then
        the photos that are here leave, each only once the storage is seen to hold the very same file (as for a
        folder that is no longer kept; ``freedFinished``). Their settings files and previews stay. Off: the
        chosen folders decide again, and what is missing comes down. ``skip_folders`` with off: the folders not
        kept from now on, put in place together with it, so the one sync that follows already goes by them."""
        from .core.storagesync import engine as eng

        cfg = self._config
        if self._closing or not cfg.enabled or (on and self.keep_blocked()):
            return False
        wanted = list(eng.clean_folders(tuple(skip_folders))) if skip_folders is not None and not on else None
        if wanted and self.keep_blocked():
            return False
        if on:
            cfg.keep_previews = True
        elif not cfg.keep_previews:
            return False
        cfg.previews_only = bool(on)
        if wanted is not None:
            cfg.skip_folders = wanted
        self._library = self._library_now(self._library)
        self._to_free = self._top_folders() if on else list(wanted or [])
        cfg.pending_free = list(self._to_free)
        self._save()
        self.changed.emit()
        if cfg.join_waits:
            self._join = None
            self._set_status()
            if self._state_busy():
                self._sync_again = True
                return True
            return self._launch("compare")
        return self._request_sync()

    def free_now(self, folders: list[str]) -> bool:
        """"Free up space" with "Previews only" on: after a sync, the photos in ``folders`` leave this device, each
        only once the storage is seen to hold the very same file (``freedFinished``). Nothing else changes."""
        from .core.storagesync import engine as eng

        cfg = self._config
        if self._closing or not cfg.enabled or not (cfg.keep_previews and cfg.previews_only):
            return False
        wanted = [f for f in eng.clean_folders(tuple(folders)) if f not in self._to_free]
        self._to_free = wanted + self._to_free
        cfg.pending_free = list(dict.fromkeys(cfg.pending_free + wanted))
        self._save()
        return self._request_sync()

    def _top_folders(self) -> list[str]:
        """The library's top folders here, and the files directly in the library folder (each freed on its own)."""
        root = self._library.folder
        try:
            found = root.iterdir() if root else ()
            names = sorted(p.name for p in found if not fsutil.is_link(p) and (p.is_dir() or p.is_file()))
        except OSError:
            return []
        return [n for n in names if not n.startswith(".")]

    def previews(self) -> dict[str, str]:
        """Library path -> preview file of each photo this device shows from a preview (#23), as the last sync
        left them. Reads the local index even after Turn off, without contacting the storage."""
        cfg = self._config
        if not cfg.keep_previews:
            return {}
        return cloud.shown_from_previews(sc.previews_dir())

    def fetch_original(self, path: str, dest: Path, expect: str = "") -> bool:
        """Bring the original of ``path`` from the storage to ``dest`` (a free name: in the library to keep it
        here, anywhere else to use it once). ``expect``: the fingerprint of the version that is meant (the one
        whose preview is shown); another version is not brought. Ends with ``taskFinished("fetch", ok, message)``;
        runs beside a sync, after any other task."""
        cfg = self._config
        if self._closing or not cfg.enabled:
            return False
        snapshot, volumes, open_state = copy.deepcopy(cfg), self._drives.volumes, self._open_state
        open_storage = self._opener(volumes)

        def work() -> tuple[bool, str, object]:
            storage = state = None
            try:
                storage = open_storage(snapshot)
                state = open_state()
                engine = sc.make_engine(snapshot, storage, state, volumes=volumes)  # type: ignore[arg-type]
                return True, "", engine.fetch_original(path, Path(dest), lambda: self._closing, expect=expect)
            finally:
                _close(state)
                _close(storage)

        return self._start_task("fetch", work, queue=True)

    def check_storage(self) -> bool:
        """"Check the storage…": ends with ``checkFinished``."""
        from .core.storagesync import engine as eng
        from .core.storagesync.check import check_storage as run_check

        cfg = self._config
        if self._closing or not cfg.enabled or self._state_busy() or self._task_thread is not None:
            return False
        snapshot, volumes, open_state = copy.deepcopy(cfg), self._drives.volumes, self._open_state
        open_storage = self._opener(volumes)

        def work() -> tuple[bool, str, object]:
            storage = state = None
            try:
                storage = open_storage(snapshot)
                state = open_state()
                engine = sc.make_engine(snapshot, storage, state, volumes=volumes)  # type: ignore[arg-type]
                report = run_check(engine, self._cancel_flag)
                return True, "", CheckResult(True, "", _check_lines(report))
            except eng.Cancelled:
                return True, "", CheckResult(False, "The check was stopped.")
            except eng.Stopped as exc:
                return True, "", CheckResult(False, exc.message)
            finally:
                _close(state)
                _close(storage)

        self._check_cancel = threading.Event()
        return self._start_task("check", work)

    def _cancel_flag(self) -> bool:
        return self._check_cancel.is_set() or self._closing

    # ---- the storage's holding folder -----------------------------------------------------------
    def _held_work(self, action: Callable[[HeldStorage, Path | None], object], need_root: bool) -> Callable:
        from .core.storagesync.steps import HeldStorage

        cfg, volumes = copy.deepcopy(self._config), self._drives.volumes
        open_storage = self._opener(volumes)

        def work() -> tuple[bool, str, object]:
            storage = open_storage(cfg)
            try:
                root = sc.library_folder(cfg, volumes) if need_root else None
                return True, "", action(HeldStorage(storage), root)
            finally:
                _close(storage)

        return work

    def load_held(self) -> bool:
        """List what the storage's holding folder holds. Ends with ``heldLoaded``."""
        from .core.storagesync import layout

        if self._closing or not self._config.enabled:
            return False

        def listing(store: HeldStorage, _root: Path | None) -> list[held.Batch]:
            out = []
            for entry in held.storage_batches(store):
                files = tuple(held.storage_files(store, entry.name))
                if not files:
                    continue
                begun = layout.batch_time(entry.name)
                when = _local(begun) or _local(entry.held_at) or datetime.fromtimestamp(0)
                out.append(held.Batch(entry.name, when, files))
            self._held_shown = [batch.name for batch in out]  # what "Empty now" may remove (#21)
            return sorted(out, key=lambda batch: batch.name, reverse=True)

        return self._start_task("held_load", self._held_work(listing, False), queue=True)

    def restore_held(self, batch: str, rels: list[str]) -> bool:
        """Copy held files back to this computer's library. Ends with ``heldRestored``."""

        if self._closing or not self._config.enabled:
            return False
        wanted = list(rels)

        def restore(store: HeldStorage, root: Path | None) -> tuple[held.Restored, Path]:
            total = held.Restored()
            for rel in wanted:
                try:
                    one = held.restore_storage(store, root, batch, rel)  # type: ignore[arg-type]
                except held.HeldError as exc:
                    total.failed.append((held.storage_original(rel), exc.message))
                    continue
                total.restored.extend(one.restored)
                total.clashes.extend(one.clashes)
                total.failed.extend(one.failed)
            return total, root  # type: ignore[return-value]

        return self._start_task("held_restore", self._held_work(restore, True), queue=True)

    def empty_held(self, batches: list[str] | None = None) -> bool:
        """Remove what the storage's holding folder holds for good. Ends with ``heldEmptied``.

        Only the batches the owner was shown go: ``batches``, else the ones the last ``load_held`` listed (else,
        when nothing was listed since the last emptying, nothing), and only on the storage of this device's own library, checked on the storage opened now:
        another library there (another drive in the same place) is refused and nothing is removed."""

        if self._closing or not self._config.enabled:
            return False
        shown = list(batches) if batches is not None else getattr(self, "_held_shown", None) or []
        self._held_shown = None  # one look, one emptying
        open_state = self._open_state

        def empty(store: HeldStorage, _root: Path | None) -> tuple[int, int]:
            state = open_state()
            try:
                library = state.library  # type: ignore[attr-defined]
            finally:
                _close(state)
            if not library:
                raise held.HeldError("This device does not know its library yet. Nothing was removed.")
            return held.empty_storage(store, shown, library_id=library)

        return self._start_task("held_empty", self._held_work(empty, False), queue=True)

    # ---- short tasks ----------------------------------------------------------------------------
    def _start_task(self, kind: str, work: Callable[[], tuple[bool, str, object]], *, queue: bool = False) -> bool:
        """Run ``work`` on a thread; its ``(ok, message, payload)`` comes back as ``taskDone``. When another task is
        running and ``queue`` is set, it runs after that one. A newer listing or fetch replaces one that still waits;
        restores all run, in the order they were asked for, each with its own ``heldRestored``."""
        if self._closing:
            return False
        if self._task_thread is not None:
            if queue:
                keep = self._queued if kind == "held_restore" else [q for q in self._queued if q[0] != kind]
                self._queued = keep + [(kind, work)]
                return True
            return False
        guard = self._guard

        def run() -> None:
            try:
                ok, message, payload = work()
            except Exception as exc:  # never leave the page waiting
                ok, message, payload = False, _failure(exc)[1], None
            try:
                guard.emit("taskDone", kind, ok, message, payload)
            except RuntimeError:
                pass

        self._task_kind = kind
        self._task_thread = threading.Thread(target=run, name=f"fotothiki-storage-{kind}", daemon=True)
        self._task_thread.start()
        self.busyChanged.emit(True)
        return True

    def _on_task_done(self, kind: str, ok: bool, message: str, payload: object) -> None:
        thread, self._task_thread, self._task_kind = self._task_thread, None, ""
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        cfg = self._config
        if kind == "test":
            if isinstance(payload, sshsetup.HostCheck):
                self.hostKeyQuestion.emit(payload)
            else:
                self.testFinished.emit(payload if isinstance(payload, TestResult) else TestResult(False, (
                    TestLine("bad", message or "The test could not be finished"),
                )))
        elif kind == "keep":
            self.keepLoaded.emit(payload if isinstance(payload, KeepInfo) else KeepInfo(error=message or "Busy."))
        elif kind == "look":
            self.foundReady.emit(payload if isinstance(payload, Found) else Found(error=message))
        elif kind == "count":
            if ok and isinstance(payload, int) and payload != self._status.waiting and cfg.enabled:
                self._set_status(waiting=payload)
                self.changed.emit()
        elif kind == "login":
            self._finish_login(ok, message, payload)
        elif kind == "check":
            self.checkFinished.emit(payload if isinstance(payload, CheckResult) else CheckResult(False, message))
        elif kind == "held_load":
            self.heldLoaded.emit(HELD_STORAGE, list(payload) if ok and payload else [], "" if ok else message)
        elif kind == "held_restore":
            if ok and isinstance(payload, tuple):
                restored, root = payload
                self.heldRestored.emit(HELD_STORAGE, restored)
                if restored.restored:
                    self.pathsChanged.emit([str(root / rel) for rel in restored.restored])
                self.note_change()
            else:
                self.taskFinished.emit("restore", False, message)
        elif kind == "held_empty":
            if ok and isinstance(payload, tuple):
                files, size = payload
                if self._storage is not None:
                    self._storage = replace(self._storage, held=HeldStats(0, 0))
                    self.changed.emit()
                self.heldEmptied.emit(HELD_STORAGE, files, size)
            else:
                self.taskFinished.emit("empty", False, message)
        elif kind == "fetch":
            root = self._library.folder
            if ok and isinstance(payload, Path) and root is not None and payload.is_relative_to(root):
                self.pathsChanged.emit([str(payload)])  # kept here: the next sync finds it the same there
                self.note_change()
            self.taskFinished.emit(kind, ok, message)
        else:
            self.taskFinished.emit(kind, ok, message)
        self.busyChanged.emit(self._task_thread is not None or bool(self._queued))
        self._after_work()

    def _finish_login(self, ok: bool, message: str, payload: object) -> None:
        if isinstance(payload, sshsetup.HostCheck):
            self.hostKeyQuestion.emit(payload)
            self.taskFinished.emit("login", False, "Confirm the server's identity first.")
            return
        if not ok or not isinstance(payload, Draft):
            self.taskFinished.emit("login", False, message)
            return
        cfg = self._config
        try:
            if cfg.kind == sc.KIND_S3:
                sc.set_s3_login(payload.access_key, payload.secret_key)
            elif cfg.kind == sc.KIND_WEBDAV:
                sc.set_webdav_password(payload.dav_password)
        except Exception as exc:
            log.warning("could not store the storage login: %s", type(exc).__name__)
            self.taskFinished.emit("login", False, "The login could not be stored on this computer.")
            return
        if self._status.problem == P_LOGIN:
            self._set_status(problem="", message="")
            self.changed.emit()
        self.taskFinished.emit("login", True, message)
        self._request_sync()

    # ---- shutdown -------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """The app is closing: stop the timers, stop a running sync and wait briefly for the threads."""
        self._closing = True
        if self._watchdog is not None:
            self._watchdog.stop()
        for timer in (self._t_first, self._t_every, self._t_change, self._t_count):
            if timer is not None:
                timer.stop()
        self._guard.close()
        self._cancel.set()
        self._check_cancel.set()
        deadline = time.monotonic() + SHUTDOWN_WAIT
        for thread in (self._run_thread, self._task_thread):
            if thread is not None and thread.is_alive():
                thread.join(max(0.0, deadline - time.monotonic()))
