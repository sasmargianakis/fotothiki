"""One sync of one library folder with its storage (``docs/design/storage-sync.md``, section 6).
No Qt in this module.

``Engine.sync_once`` does, in order: the checks that stop a sync before it changes anything; reading the other
devices' records; one walk over the library folder; the plan (for every path where something happened: the last
agreed version, the file on disk, the storage's current versions); carrying the plan out; writing this device's
records.

What keeps it safe:

- It can change the storage only through ``steps.EngineStorage``: nothing there deletes or writes over a file.
- On this device, what it removes or replaces goes to ``.fotothiki-held/incoming-storage`` first, and a file
  it brings down gets its real name only when it is whole and has the recorded fingerprint.
- A missing or empty library folder, a missing format file or another library stop the sync (``Stopped``).
  What the walk could not see is unknown, never deleted.
- Many removals at once, or many files that got older, are held back as one question.
- Every step looks again right before it acts; what changed since the plan is left for the next sync.
- ``base`` (what this device and the storage agreed on) moves only together with a written record file, and
  the plan heals whatever a killed sync left: the same comparison simply finds "both sides already agree".

When a sync starts is decided elsewhere; this module offers "sync once".
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import secrets
import threading
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import fsutil, held, legacy, neversync, noreplace, winnames
from ..storage_status import (
    CHECKING_PREVIEWS, CHECKING_THUMBS, CHECKING_DISPLAYS, FINALIZING,
    PREVIEWING, NOT_SET_UP, MISSING, EMPTY, NO_LIBRARY, OTHER_LIBRARY, COPIED,
    OUTDATED, NEWER, RUNNING, NOT_EMPTY, CONFLICT, SETTINGS, BIG_DELETE,
    LOST_SETTINGS, WENT_BACK, DELETED_ELSEWHERE, TWO_PLACES, PLACE_MINE, PLACE_THEIRS, HERE, THERE,
    MINE, THEIRS, YES, NO, LOOKING, READING, COMPARING,
    MOVING, UP, DOWN, STORAGE_EMPTY, STORAGE_LIBRARY, STORAGE_OTHER,
)  # fmt: skip
from ..cloud import PREVIEW_INDEX, shown_from_previews
from ..library import is_image
from ..storage.base import (
    AlreadyThere,
    ChangedMeanwhile,
    NotFound,
    Stamp,
    Storage,
    StorageError,
    parent_of,
)
from . import layout, merge, scan
from . import records as rec
from .records import FILE, FOLDER, GONE, Record
from .scan import Busy
from .state import PREVIEW_BAD, PREVIEW_THERE, PREVIEW_UNUSED, Base, Disk, Running, State
from .steps import EngineStorage, HeldStorage

# what the plan can say about one path
(UPLOAD, REPLACE_UP, REMOVE_UP, FOLDER_UP, FOLDER_GONE_UP, MOVE_UP, DOWNLOAD, REPLACE_DOWN, REMOVE_DOWN,
 FOLDER_DOWN, FOLDER_GONE_DOWN, MOVE_DOWN, AGREE, COMBINE, ASK, KEEP_MINE, KEEP_THEIRS, SKIP, NOTHING) = (
    "upload", "replace_up", "remove_up", "folder_up", "folder_gone_up", "move_up", "download", "replace_down",
    "remove_down", "folder_down", "folder_gone_down", "move_down", "agree", "combine", "ask", "keep_mine",
    "keep_theirs", "skip", "nothing",
)  # fmt: skip
# a settings file goes after its photo, which was moved on the other side (the photo's old path's settings, the new one's)
FOLLOW_DOWN, FOLLOW_UP = "follow_down", "follow_up"

PREVIEW_UNUSED_DAYS = 30  # at least: the holding days when they are longer
TRANSFERS = 4  # files moved at the same time


def _windows_memory() -> int:
    """The computer's memory in bytes (Windows has no ``os.sysconf``)."""
    import ctypes

    class Status(ctypes.Structure):  # MEMORYSTATUSEX
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free", "virtual_total",
                                                    "virtual_free", "extended")]

    status = Status()
    status.length = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("the memory size could not be read")
    return status.total


def _preview_workers() -> int:
    """Photos whose browsing copies are rendered at the same time (#25): half the cores, at most four, and one for
    every 4 GB of memory (a 24 MP photo takes about 450 MB while it renders)."""
    workers = min(4, max(1, (os.cpu_count() or 2) // 2))
    try:
        memory = _windows_memory() if fsutil.WINDOWS else os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        return workers
    return max(1, min(workers, memory // (4 * 1024**3)))


PREVIEW_WORKERS = _preview_workers()
# Their uploads at the same time on the desktop (``storage_config.make_engine``): the copies are small, so a
# storage far away keeps more of them busy (at 52 ms a request, eight go twice as fast as four). Within the SFTP
# connector's own channels (eight).
PREVIEW_UPLOADS = 8
PREVIEW_QUEUE = 8  # at least this many rendered photos may wait for an upload worker (more with more transfers)
PREVIEW_QUEUE_BYTES = 64 * 1024 * 1024  # and their copies together hold no more than this, give or take a photo
INDEX_EVERY = 20  # record files read or written since this device's last index file: time for a new one
KEEP_INDEXES = 2  # this device's newest index files stay; older ones go
AWAY_DAYS = 90  # a device that has not synced for this long no longer holds back the cleaning up of record files
BEHIND_TEXT = (
    "This device was away so long that some changes it missed are no longer on the storage one by one. It has to "
    "join again: it compares its library with the storage, and nothing is deleted or replaced by that."
)
LIST_PREVIEWS_FROM = 20  # more previews not known than this: one listing of the storage's previews, not one look each
THUMBS_DIR = "thumbs"  # in ``previews_dir``: the thumbnails with edits of the photos shown from previews
REJOIN = "rejoin"  # in the device's small values: a "join again" was begun and has not got to its end
LIMIT = 50  # more removals than this in one sync are asked about first
WRITE_EVERY = 200  # records are written after this many changes, so a long upload keeps its place
WRITE_SECONDS = 60.0
RESUME_FROM = 16 * 1024 * 1024  # an interrupted upload of a file this large continues where it stopped
KEEP_WAITS = 60.0  # seconds "Keep on this device" waits for a running sync to let go of the database
MAX_SETTINGS = rec.MAX_INLINE

_NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EMLINK, errno.EACCES}
# Windows says "no hard links on this drive" (FAT, exFAT, SMB shares, cloud folders) with these.
_WIN_NO_LINKS = {1, 50}  # winerror: ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED
_WIN_NO_LINK_ERRNO = {errno.EINVAL, errno.ENOSYS, errno.EACCES}


def _no_hard_links(exc: OSError) -> bool:
    """Whether ``exc``, from ``os.link``, says this drive cannot make a hard link (not that the name is taken)."""
    if exc.errno in _NO_LINKS:
        return True
    return fsutil.WINDOWS and (getattr(exc, "winerror", None) in _WIN_NO_LINKS or exc.errno in _WIN_NO_LINK_ERRNO)


class Stopped(Exception):
    """The sync did not start, and changed nothing. ``code`` says why; ``message`` is a plain sentence."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Cancelled(Exception):
    """The owner stopped the sync. What was done stays done; the next sync carries on."""


class _Left(Exception):
    """This step is left for the next sync (the file changed since the plan, or is busy)."""


class _BadResume(Exception):
    """An upload that was continued did not arrive as the file is. It was moved to the holding folder; the file
    is sent again from its start."""


class _Foreign(ChangedMeanwhile):
    """The file at that path on the storage is no version this device knows of."""

    def __init__(self, stamp: Stamp, content_hash: str):
        super().__init__("The file on the storage is not a version this device knows.")
        self.stamp = stamp
        self.hash = content_hash


@dataclass(eq=False)
class _ViewerPhoto:
    """One fingerprint on its way through ``Engine._backfill_together``."""

    content: str
    paths: deque  # its library paths not looked at yet
    path: str = ""  # the one rendered last
    data: bytes | None = None  # that path's settings file, as rendered
    wanted: tuple[str, ...] = ()  # the names its copies have (``derivatives.names``)
    files: deque = field(default_factory=deque)  # (name, bytes): rendered, not sent yet, in order


@dataclass
class Summary:
    uploaded: int = 0
    downloaded: int = 0
    removed_here: int = 0
    removed_there: int = 0
    moved: int = 0
    combined: int = 0
    left: list[tuple[str, str]] = field(default_factory=list)  # (path, why): tried again next time
    questions: int = 0
    expired: int = 0  # files that left the storage's holding folder for good: their days were over
    previews_made: int = 0  # previews this device made and put on the storage
    previews_fetched: int = 0  # previews brought to this device
    previews_removed: int = 0  # previews no photo uses any more, removed from the storage
    displays_made: int = 0  # edited WebP copies published for mobile viewers
    thumbs_made: int = 0  # thumbnails with edits this device made and put on the storage
    thumbs_fetched: int = 0
    thumbs_removed: int = 0
    problems: int = 0  # paths the walk could not use (unreadable, name clash, bad name)
    stays: list[tuple[str, str]] = field(default_factory=list)  # (path, why): left on the storage, Windows cannot hold it
    notes: list[str] = field(default_factory=list)
    changed_here: list[str] = field(default_factory=list)  # library paths this sync added, replaced, moved or removed on this device

    @property
    def changes(self) -> int:
        return (
            self.uploaded + self.downloaded + self.removed_here + self.removed_there + self.moved + self.combined
        )


@dataclass(frozen=True)
class Progress:
    """Where a sync stands. ``files`` and ``size`` count the transfers of this sync only (uploads and
    downloads); ``done_size`` moves while a large file is on its way."""

    phase: str  # LOOKING, READING, COMPARING, MOVING or PREVIEWING
    done: int = 0  # LOOKING and COMPARING: paths looked at; MOVING: transfers finished
    files: int = 0
    done_size: int = 0
    size: int = 0
    path: str = ""  # the file on its way
    direction: str = ""  # UP or DOWN


@dataclass
class Look:
    """What a sync would do, found without doing it (``Engine.look``): for the summary a device shows before
    it joins a library that is already on the storage."""

    same: int = 0  # files that are the same here and on the storage
    upload: int = 0
    upload_size: int = 0
    download: int = 0
    download_size: int = 0
    conflicts: int = 0  # differ here and there: asked one by one
    deleted_elsewhere: int = 0  # here, but deleted on another device: asked once
    remove_here: int = 0
    remove_there: int = 0
    left: int = 0  # could not be looked at this time
    problems: int = 0
    stays: int = 0  # left on the storage because this system cannot hold the name (Windows)


@dataclass
class Freed:
    """What ``Engine.free`` did."""

    files: int = 0
    size: int = 0
    kept: list[tuple[str, str]] = field(default_factory=list)  # (path, why it stays)
    paths: list[str] = field(default_factory=list)  # actual removals for the media index


def clean_folders(folders: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Library folders as the sync names them: no slash at either end, nothing that points outside. A name
    that is not a plain folder inside the library is dropped, so it can never match everything."""
    out = []
    for folder in folders:
        text = str(folder).replace("\\", "/").strip("/")
        parts = text.split("/")
        if not text or any(part in ("", ".", "..") for part in parts) or text in out:
            continue
        out.append(text)
    return tuple(out)


@dataclass(frozen=True)
class DeviceInfo:
    id: str
    name: str
    synced: float | None  # when its last sync ended, by its own clock


def look_at_storage(storage: Storage) -> tuple[str, list[DeviceInfo]]:
    """What the folder on the storage holds, before a device joins: STORAGE_EMPTY, STORAGE_LIBRARY (with the
    devices that sync with it) or STORAGE_OTHER (files that are not a library of this app: sync is not set up
    there, so that it never takes in or touches files that are not its own). Reads only."""
    try:
        raw = b"".join(storage.read(layout.FORMAT_FILE))
    except NotFound:
        for entry in storage.list(""):
            if entry.name != layout.AREA:  # what Test connection or a join that was cut short left behind
                return STORAGE_OTHER, []
        return STORAGE_EMPTY, []
    layout.FormatInfo.decode(raw)  # LayoutError when it cannot be used; NewerFormat when a newer app wrote it
    return STORAGE_LIBRARY, devices(storage)


def devices(storage: Storage) -> list[DeviceInfo]:
    """The devices that sync with the library on the storage, by the small file each writes when a sync ends."""
    found = []
    for entry in storage.list(layout.DEVICES):
        if not entry.is_dir or not layout.is_device_id(entry.name):
            continue
        try:
            about = json.loads(b"".join(storage.read(layout.device_file(entry.name))).decode("utf-8"))
            name, synced = str(about.get("name") or ""), about.get("synced")
            synced = float(synced) if isinstance(synced, (int, float)) else None
        except (StorageError, ValueError, AttributeError):
            name, synced = "", None  # it has joined and not finished a sync yet
        found.append(DeviceInfo(entry.name, name, synced))
    return sorted(found, key=lambda device: (device.name.casefold(), device.id))


def is_settings(path: str) -> bool:
    """True for a photo's settings file (``<folder>/.fotothiki/<photo>.json``)."""
    parts = path.split("/")
    return len(parts) >= 2 and parts[-2] == legacy.SIDECAR_DIR and parts[-1].endswith(".json")


def _counts(path: str) -> bool:
    """Whether a removal of ``path`` counts toward the big-deletion limit (settings files do not)."""
    return not is_settings(path)


def _photo_of(path: str) -> str:
    """The photo a settings file belongs to; any other path is its own."""
    if not is_settings(path):
        return path
    parts = path.split("/")
    return "/".join([*parts[:-2], parts[-1][: -len(".json")]])


def _settings_path(photo: str) -> str:
    """Where the settings file of the photo at ``photo`` is."""
    folder, _slash, name = photo.rpartition("/")
    return f"{folder}/{legacy.SIDECAR_DIR}/{name}.json" if folder else f"{legacy.SIDECAR_DIR}/{name}.json"


class Engine:
    """Syncs ``root`` (the library folder) with ``storage``, remembering in ``state``."""

    def __init__(
        self,
        root: Path | str,
        storage: Storage,
        state: State,
        *,
        clock: Callable[[], float] = time.time,
        limit: int = LIMIT,
        skip: tuple[Path | str, ...] = (),
        name: str = "",
        keep_days: int = 30,
        resume_from: int = RESUME_FROM,
        away: tuple[str, ...] = (),
        away_all: bool = False,
        previews_dir: Path | str | None = None,
        make_preview: Callable[[Path], bytes] | None = None,
        transfers: int = TRANSFERS,
        make_thumb: Callable[..., bytes] | None = None,
        preview_workers: int = PREVIEW_WORKERS,
        preview_uploads: int | None = None,
    ):
        # Folders of the library this device does not keep (library paths). What is inside them on the
        # storage is not brought here, and a file that is not here is never read as deleted.
        self.away = clean_folders(away)
        # "Previews only": no original is kept here, only what this device has itself (until it is freed).
        self.away_all = away_all
        # Previews (#23). A device with ``previews_dir`` shows the photos it does not keep from previews kept
        # there (outside the library), and keeps the settings files of the whole library so their edits, faces
        # and tags can be seen and changed. ``make_preview`` makes the preview of an original that is here; it
        # is used only while some device of the library keeps previews.
        self.previews_dir = Path(previews_dir) if previews_dir is not None else None
        self.make_preview = make_preview
        # Thumbnails with edits (#4): ``make_thumb(path, settings bytes, is_preview=...)`` makes one from an
        # original here, or from a preview here; made and brought only while some device keeps previews.
        self.make_thumb = make_thumb
        self.parallel_inventory = False
        self.publish_viewer = False  # enabled by the desktop manager only
        self.refresh_viewer = False
        self._thumbs_wanted: dict[str, tuple[str, str]] | None = None  # this sync's: name -> (fingerprint, code)
        # Files moved at the same time. Only the bytes move on other threads; every check, every change to the
        # library folder and every write to the database stays on the sync's own thread (``_carry_out``).
        self.transfers = max(1, int(transfers))
        # Browsing copies rendered (``preview_workers``) and sent (``preview_uploads``; None: as many as
        # ``transfers``) at the same time by ``_backfill_viewer``. With one of each they are made and sent one
        # after the other on the sync's own thread, as before #25.
        self.preview_workers = max(1, int(preview_workers))
        self.preview_uploads = max(1, int(preview_uploads)) if preview_uploads is not None else None
        # How many may render at once right now, at most ``preview_workers``; asked before each render starts, so
        # a change takes effect during a sync. Set by the desktop manager from the owner's "Gently" (1). None: all.
        self.preview_limit: Callable[[], int] | None = None
        self.resume_from = resume_from
        self.root = Path(root)
        self.storage = storage
        self.state = state
        self.clock = clock
        self.limit = limit
        self.skip = skip
        self.name = name
        self.keep_days = keep_days
        self.summary = Summary()
        self._eng: EngineStorage | None = None
        self._cancel: Callable[[], bool] = lambda: False
        self._wrote = 0.0
        self._again = False
        self.on_progress: Callable[[Progress], None] | None = None  # called from the sync's own thread
        self._told = 0.0
        self._moving = Progress(MOVING)
        self._holding_lock = False
        self._records_complete = False  # every record file on the storage was read (``_read_records``)

    # ------------------------------------------------------------------------------------------
    # Turning sync on
    # ------------------------------------------------------------------------------------------
    def join(self) -> None:
        """Turn sync on for this device: take a device id, and the library id of the storage (an empty
        storage becomes this library's). Changes nothing else, here or there; the first sync compares."""
        with self.alone():
            self._join()

    def _join(self, previous_library: str = "", had: str = "", *, again: bool = False) -> None:
        if self.state.device and not again:
            raise ValueError("this device has already joined")
        self._check_folder()
        device = layout.new_device_id()
        eng = EngineStorage(self.storage, device, self._stamp())
        try:
            info = layout.FormatInfo.decode(eng.get(layout.FORMAT_FILE))
        except NotFound:
            if look_at_storage(self.storage)[0] == STORAGE_OTHER:
                raise Stopped(
                    NOT_EMPTY,
                    "That folder on the storage is not empty and is not a Fotothiki library. "
                    "Choose an empty folder.",
                ) from None
            created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))
            info = layout.FormatInfo(layout.new_library_id(), created)
            try:
                eng.put(layout.FORMAT_FILE, info.encode(), only_if_absent=True)
            except AlreadyThere:  # another device turned sync on in the same moment
                info = layout.FormatInfo.decode(eng.get(layout.FORMAT_FILE))
        except layout.NewerFormat as exc:
            raise Stopped(NEWER, str(exc)) from None
        # Do this before recording the new identity. A comparison can leave the phone
        # waiting for Start indefinitely, and the previous library must not show meanwhile.
        if self.previews_dir is not None and info.library_id != previous_library:
            _forget(self.previews_dir / PREVIEW_INDEX)
            self._prune_previews(set())
            self._prune_thumbs(set())
        if self.previews_dir is not None and had and info.library_id != had:
            self._hold_settings_of_absent_photos()
        with self.state:
            if again:
                # Only now, with the storage's library read: what this device remembered goes and its new
                # identity comes in one change, so a join that fails before this point can be tried again.
                self.state.forget()
            self.state.put("library", info.library_id)
            self.state.put("device", device)
            self.state.put("joining", "1")

    def rejoin(self, *, storage_changed: bool = False) -> None:
        """Start over as a new device after ``Stopped`` with ``COPIED`` or ``OUTDATED``: what this device
        remembered cannot be trusted, so it is dropped and the next sync compares file by file. Nothing is
        deleted or replaced by that, here or on the storage."""
        with self.alone():
            had = self.state.library
            # Remembered before anything else: if this does not get to its end (the storage drops out), no
            # sync runs on what this device remembered; it stops and offers to join again.
            storage_changed = storage_changed or self.state.get(REJOIN) == "changed"
            self.state.put(REJOIN, "changed" if storage_changed else "again")
            previous = "" if storage_changed else had
            self._join(previous, had=had, again=True)

    def _check_joined(self) -> None:
        state = self.state
        if not state.device or not state.library:
            raise Stopped(NOT_SET_UP, "Sync is not set up on this device.")
        if state.get(REJOIN):
            raise Stopped(
                OUTDATED,
                "This device was joining the library again and did not get to the end. It has to join again; "
                "nothing was changed.",
            )

    @contextmanager
    def alone(self, *, wait: float = 0) -> Iterator[None]:
        """One sync of this device at a time: ``Stopped`` with ``RUNNING`` when another one is at work."""
        try:
            with self.state.alone(wait=wait):
                self._holding_lock = True
                try:
                    yield
                finally:
                    self._holding_lock = False
        except Running as exc:
            raise Stopped(RUNNING, str(exc)) from None

    # ------------------------------------------------------------------------------------------
    # One sync
    # ------------------------------------------------------------------------------------------
    def sync_once(self, cancel: Callable[[], bool] | None = None) -> Summary:
        with self.alone():
            return self._sync_once(cancel)

    def _sync_once(self, cancel: Callable[[], bool] | None) -> Summary:
        steps = self._prepare(cancel)
        self._again = False
        self._carry_out(steps)
        if self._again:  # a move met an edit made elsewhere: bring that edit to the new place right away
            self._write_records()
            self._carry_out(self._plan())
        if self.publish_viewer:
            self._report(Progress(CHECKING_PREVIEWS), now=True)
        self._write_records()
        self._previews()
        if self.publish_viewer:
            self._backfill_viewer()
            self._report(Progress(FINALIZING), now=True)
        self._finish()
        return self.summary

    def _prepare(self, cancel: Callable[[], bool] | None) -> list[tuple[str, str, str]]:
        """Everything a sync does before it changes a library file: the checks, the records of the other
        devices, the look at the library, and the plan."""
        state = self.state
        self._check_joined()
        self._cancel = cancel or (lambda: False)
        self.summary = Summary()
        self._check_folder()
        stamp = state.get("batch") or self._stamp()
        state.put("batch", stamp)
        self._eng = EngineStorage(self.storage, state.device, stamp)
        self._check_storage()
        if self.publish_viewer:
            self._report(Progress(READING), now=True)
        self._write_records()  # what a killed sync did and had not written down yet
        self._check_own_records()
        self._read_records()
        self._walk()
        return self._plan()

    def look(self, cancel: Callable[[], bool] | None = None) -> Look:
        """What a sync would do now, found without doing it: no library file is copied, replaced or removed,
        here or on the storage. For the summary a device shows before it joins a library that is already
        there. The questions it finds are asked as a sync would ask them, and the fingerprints it takes are
        kept, so the sync that follows does not read the files again."""
        with self.alone():
            steps = self._prepare(cancel)
            state, found = self.state, Look()
            previews_only = self.previews_dir is not None and self.away_all
            for action, path, _other in steps:
                disk = state.disk(path)
                count = not previews_only or is_image(Path(path))
                if action == AGREE:
                    found.same += int(count and disk is not None and not disk.is_dir)
                elif action in (UPLOAD, REPLACE_UP, KEEP_MINE):
                    found.upload += int(count)
                    found.upload_size += disk.size if disk is not None else 0
                elif action in (DOWNLOAD, REPLACE_DOWN, KEEP_THEIRS):
                    one = rec.agreed(state.current(path))
                    found.download += 1
                    found.download_size += one.size if one is not None else 0
                elif action == REMOVE_DOWN:
                    found.remove_here += 1
                elif action == REMOVE_UP:
                    found.remove_there += 1
            # A previews-only join has no download steps for originals. Count the remote photos
            # instead of their settings files. Only the settings bytes are known before previews exist.
            if previews_only:
                found.download = len(self._shown_from_previews(self._photos()))
            for question in state.questions():
                if question.answer is not None:
                    continue
                if question.kind == CONFLICT:
                    found.conflicts += 1
                elif question.kind == DELETED_ELSEWHERE:
                    found.deleted_elsewhere += int(question.data.get("count") or 0)
            found.left, found.problems = len(self.summary.left), self.summary.problems
            found.stays = len(self.summary.stays)
            return found

    def free(self, folders: tuple[str, ...] | list[str], cancel: Callable[[], bool] | None = None) -> Freed:
        """Remove from this device the files inside ``folders`` (folders it does not keep) that are safely on
        the storage, and nothing else. A file is removed only when it is exactly the version this device and
        the storage agreed on, and the storage's content, checked just then, is that very file: by the storage's
        own tag where that is the content's MD5, else by reading the storage's file back (``held.free_local``
        then asks the storage once more by itself). Whatever cannot be shown to be safe stays, with the reason. Nothing changes
        on the storage or on any other device."""
        with self.alone():
            state = self.state
            self._check_joined()
            self._cancel = cancel or (lambda: False)
            self.summary = Summary()
            self._check_folder()
            stamp = state.get("batch") or self._stamp()
            self._eng = EngineStorage(self.storage, state.device, stamp)
            self._check_storage()
            self._read_records()
            self._walk()
            freed = Freed()
            for folder in clean_folders(tuple(folders)):
                if not self.is_away(folder):
                    freed.kept.append((folder, "kept on this device"))
                    continue
                single = state.disk(folder)  # a file directly in the library folder, named on its own
                for disk in [single] if single is not None and not single.is_dir else state.disk_files_under(folder):
                    self._check_cancel()
                    if not self.is_away(disk.path):  # a settings file, kept for the whole library
                        continue
                    try:
                        freed.size += self._free_one(disk.path)
                        freed.files += 1
                        freed.paths.append(disk.local)
                    except _Left as why:
                        freed.kept.append((disk.path, str(why)))
                    except held.HeldError as exc:
                        freed.kept.append((disk.path, exc.message))
                self._remove_empty(folder)
            if freed.files:
                # What left now shows from its preview: the index the sync wrote before still had it here.
                try:
                    self._previews()
                except (StorageError, OSError, Cancelled):  # the files are freed all the same; the next sync writes it
                    pass
            return freed

    def _free_one(self, path: str) -> int:
        state = self.state
        if state.is_unknown(path) or not scan.is_synced(path):
            raise _Left("not a file the sync looks after")
        base, remote = state.base(path), state.current(path)
        one = rec.agreed(remote)
        if base is None or base.kind != FILE or one is None or one.kind != FILE or not self._remote_same(base, remote):
            raise _Left("not on the storage yet")
        disk, target = self._still(path)
        if disk.hash is None:
            disk = self._read_disk(disk)
        if disk.hash != base.hash or disk.hash != one.hash or disk.size != one.size:
            raise _Left("not on the storage yet")
        there = self.eng.stat(path)
        if there is None or there.is_dir or there.size != one.size:
            raise _Left("missing on the storage")
        # The file here leaves without a holding copy, so a stamp that still matches is not enough: a date or
        # a size says nothing about the bytes. The storage's content has to be shown to be this content now.
        stamp = there.stamp
        if not self._tag_is_content(stamp, target, one.hash):
            found = self._look_at_storage(path, stoppable=True)  # reads the storage's whole file
            if found is None or found[1] != one.hash:
                raise _Left("the storage has another file there")
            stamp = found[0]
        size = held.free_local(self.eng.stat, self.root, disk.local, path, one.hash, one.size, stamp)
        with state:
            state.drop_base(path)
            state.drop_disk(path)
        return size

    @staticmethod
    def _tag_is_content(stamp: Stamp | None, target: Path, content_hash: str) -> bool:
        """True when the storage's own tag for its file is the MD5 of the file here, read just now (and that
        file has the fingerprint ``content_hash``). Some storages (S3 and the like, for a file sent in one
        piece) give the MD5 of the content as the tag; a tag that is anything else never equals it, so this
        only ever says yes for the very same bytes, and spares reading the whole file back."""
        tag = stamp.tag.lower() if stamp is not None else ""
        if len(tag) != 32 or any(c not in "0123456789abcdef" for c in tag):
            return False
        md5, sha = hashlib.md5(), hashlib.sha256()  # noqa: S324 (compared with the storage's tag, not a secret)
        try:
            with open(target, "rb") as handle:
                for piece in iter(lambda: handle.read(1 << 20), b""):
                    md5.update(piece)
                    sha.update(piece)
        except OSError:
            return False
        return sha.hexdigest() == content_hash and md5.hexdigest() == tag

    def _remove_empty(self, folder: str) -> None:
        """Folders that are empty after their files left go too, deepest first. A folder with anything in it
        stays (``rmdir`` removes only an empty one)."""
        top = self._target(folder)
        if fsutil.is_link(top) or not top.is_dir():
            return
        for current, _dirs, _files in fsutil.walk(top, topdown=False):
            try:
                fsutil.remove_dir(current)
            except OSError:
                pass

    def look_here(self, cancel: Callable[[], bool] | None = None) -> int:
        """Look at the library folder only, without asking the storage, and say how many paths differ from
        the last sync (the "changes waiting" number). Changes nothing but what this device remembers."""
        with self.alone():
            self._cancel = cancel or (lambda: False)
            self.summary = Summary()
            self._check_folder()
            self._walk()
            return self.waiting()

    def waiting(self) -> int:
        """How many paths differ from the last sync, by the last walk (the "changes waiting" number)."""
        state = self.state
        paths = state.changed_paths()
        if fsutil.WINDOWS:  # what stays on the storage on purpose is not a change waiting
            paths = (path for path in paths if not state.is_kept_on_storage(path))
        if not self.away and not self.away_all:
            return sum(1 for _ in paths)
        return sum(1 for path in paths if not (self.is_away(path) and state.disk(path) is None))

    def is_away(self, path: str) -> bool:
        """True for a path inside a folder this device does not keep. A device that keeps previews keeps the
        settings files everywhere."""
        if self.previews_dir is not None and is_settings(path):
            return False
        return self.away_all or any(path == folder or path.startswith(folder + "/") for folder in self.away)

    def _report(self, progress: Progress, *, now: bool = False) -> None:
        """Tell whoever watches where the sync stands: at most a few times a second, unless ``now``."""
        if self.on_progress is None:
            return
        moment = time.monotonic()
        if not now and moment - self._told < 0.2:
            return
        self._told = moment
        self.on_progress(progress)

    def _moved(self, so_far: int) -> None:
        """Bytes of the file on its way, for the progress."""
        at = self._moving
        self._report(Progress(MOVING, at.done, at.files, at.done_size + max(0, so_far), at.size, at.path, at.direction))

    # -- small helpers ----------------------------------------------------------------------------

    def _stamp(self) -> str:
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(self.clock()))

    def _now_ns(self) -> int:
        return int(self.clock() * 1_000_000_000)

    def _check_cancel(self) -> None:
        if self._cancel():
            raise Cancelled()

    @property
    def eng(self) -> EngineStorage:
        assert self._eng is not None
        return self._eng

    # ------------------------------------------------------------------------------------------
    # Checks: a missing or empty side is never "everything was deleted"
    # ------------------------------------------------------------------------------------------
    def _check_folder(self) -> None:
        root = self.root
        if fsutil.is_link(root) or not root.is_dir():
            raise Stopped(MISSING, "The library folder is not there. Is its drive connected?")
        # First of all, what a killed sync left half done: a photo it had put aside and not yet replaced is
        # back in its place before anything asks whether the library is empty or what is missing from it.
        self._finish_noted()
        try:
            with os.scandir(root) as listing:
                empty = not any(not neversync.is_never_synced(entry.name, storage=True) for entry in listing)
        except OSError:
            raise Stopped(MISSING, "The library folder cannot be read.") from None
        if empty and self.state.base_count(FILE) > 0:
            raise Stopped(
                EMPTY,
                "The library folder is empty, but it had photos at the last sync. Nothing was changed. "
                "If the photos are on a drive that is not connected, connect it and sync again.",
            )

    def _check_storage(self) -> None:
        try:
            info = layout.FormatInfo.decode(self.eng.get(layout.FORMAT_FILE))
        except NotFound:
            raise Stopped(
                NO_LIBRARY, "The storage does not hold this library (any more). Nothing was changed."
            ) from None
        except layout.NewerFormat as exc:
            raise Stopped(NEWER, str(exc)) from None
        except layout.LayoutError as exc:
            raise Stopped(NO_LIBRARY, str(exc)) from None
        if info.library_id != self.state.library:
            raise Stopped(OTHER_LIBRARY, "The storage holds another library than this one. Nothing was changed.")

    def _check_own_records(self) -> None:
        """This device's record files on the storage must be the ones it remembers writing (invariant 12)."""
        device = self.state.device
        highest = 0
        for entry in self.eng.list(layout.log_folder(device)):
            number = None if entry.is_dir else layout.log_number(entry.name)
            highest = max(highest, number or 0)
        own_index = 0
        for entry in self.eng.list(layout.index_folder(device)):
            number = None if entry.is_dir else layout.log_number(entry.name)
            own_index = max(own_index, number or 0)
        if highest > self.state.cursors().get(device, 0) or own_index > int(self.state.get("index_number") or 0):
            raise Stopped(
                OUTDATED,
                "This device's sync data is older than what it has already sent to the storage "
                "(restored from a backup, or copied from another computer). It has to join again.",
            )

    # ------------------------------------------------------------------------------------------
    # Records
    # ------------------------------------------------------------------------------------------
    def _write_records(self) -> None:
        state, device = self.state, self.state.device
        while (item := state.next_log(self.clock())) is not None:
            number, raw = item
            name = layout.log_file(device, number)
            try:
                self.eng.put(name, raw, only_if_absent=True)
            except AlreadyThere:
                if self.eng.get(name) != raw:
                    raise Stopped(
                        COPIED,
                        "Another copy of this device is syncing with the same storage. This one has to join again.",
                    ) from None
            state.log_written()
        self._wrote = self.clock()

    def _write_records_if_due(self) -> None:
        if self.state.waiting() >= WRITE_EVERY or (
            self.state.waiting() and self.clock() - self._wrote >= WRITE_SECONDS
        ):
            self._write_records()

    def _read_records(self) -> None:
        state = self.state
        have: dict[str, set[int]] = {}
        for entry in self.eng.list(layout.LOG, recursive=True):
            parts = entry.path.split("/")
            if entry.is_dir or len(parts) != 4:
                continue
            number = layout.log_number(parts[3])
            if layout.is_device_id(parts[2]) and number:
                have.setdefault(parts[2], set()).add(number)
        indexes = self._list_indexes()
        if not state.cursors():  # joining: start from an index file rather than from every record file
            self._start_from_index(indexes, have)
        have.pop(state.device, None)
        self._records_complete = False
        fetched: dict[tuple[str, int], tuple] = {}
        bad: set[str] = set()
        moved = True
        while moved:
            moved = False
            cursors = state.cursors()
            for device in sorted(have):
                number = cursors.get(device, 0) + 1
                while device not in bad and number in have[device]:
                    self._check_cancel()
                    key = (device, number)
                    if key not in fetched:
                        try:
                            header, found = rec.decode(self.eng.get(layout.log_file(device, number)))
                            if header.device != device or header.number != number or header.kind != rec.LOG:
                                raise rec.BadRecords("not that device's file")
                        except layout.NewerFormat as exc:
                            raise Stopped(NEWER, str(exc)) from None
                        except (layout.LayoutError, NotFound):
                            bad.add(device)
                            self.summary.notes.append("The changes of one device could not be read this time.")
                            break
                        fetched[key] = (header, found)
                    if not state.apply(*fetched[key]):
                        break  # it builds on a file of another device that is not in yet
                    del fetched[key]
                    moved = True
                    number += 1
        self._check_not_behind(have, indexes, bad)
        cursors = state.cursors()
        self._records_complete = not bad and all(max(numbers) <= cursors.get(d, 0) for d, numbers in have.items())

    def _list_indexes(self) -> dict[str, list[int]]:
        """Device -> the numbers of its index files on the storage, newest first."""
        found: dict[str, list[int]] = {}
        for entry in self.eng.list(layout.INDEX, recursive=True):
            parts = entry.path.split("/")
            if entry.is_dir or len(parts) != 4 or not layout.is_device_id(parts[2]):
                continue
            number = layout.log_number(parts[3])
            if number:
                found.setdefault(parts[2], []).append(number)
        return {device: sorted(numbers, reverse=True) for device, numbers in found.items()}

    def _read_index(self, device: str, number: int) -> tuple[rec.Header, list[Record]] | None:
        try:
            items = rec.iter_decode(self.eng.read(layout.index_file(device, number)))
            header = next(items)
            records = []
            for item in items:
                self._check_cancel()
                records.append(item)
        except layout.NewerFormat as exc:
            raise Stopped(NEWER, str(exc)) from None
        except (layout.LayoutError, NotFound, StopIteration):
            return None  # cleaned up meanwhile, or damaged: another index, or the record files, will do
        if not isinstance(header, rec.Header) or header.kind != rec.INDEX or header.device != device:
            return None
        return header, records

    def _index_covers(self, other: str, indexes: dict[str, list[int]], device: str) -> int:
        """How many of ``device``'s record files the newest index file of ``other`` covers (0: none, or it
        cannot be read)."""
        for number in indexes.get(other, [])[:1]:
            try:
                header = next(rec.iter_decode(self.eng.read(layout.index_file(other, number))))
            except (layout.LayoutError, NotFound, StopIteration):
                return 0
            if isinstance(header, rec.Header) and header.kind == rec.INDEX:
                return int(header.seen.get(device, 0))
        return 0

    def _start_from_index(self, indexes: dict[str, list[int]], have: dict[str, set[int]]) -> None:
        """Load the index file that covers the most and after which every device's record files are all still
        there. None fits (or there is none): the record files are read from the first, as before."""
        best: tuple[int, rec.Header, list[Record]] | None = None
        for device, numbers in sorted(indexes.items()):
            found = self._read_index(device, numbers[0])
            if found is None:
                continue
            header, records = found
            if not self._follows(header.seen, have):
                continue
            weight = sum(header.seen.values())
            if best is None or weight > best[0]:
                best = (weight, header, records)
        if best is not None:
            self.state.load_index(best[1], best[2])

    @staticmethod
    def _follows(seen: dict[str, int], have: dict[str, set[int]]) -> bool:
        """Whether every record file after ``seen`` is still on the storage, for every device."""
        for device, numbers in have.items():
            after = [n for n in numbers if n > seen.get(device, 0)]
            if after and set(range(seen.get(device, 0) + 1, max(after) + 1)) - numbers:
                return False
        return True

    def _check_not_behind(self, have: dict[str, set[int]], indexes: dict[str, list[int]], bad: set[str]) -> None:
        """A device whose next record file is gone (cleaned up after an index covered it) cannot read on: it
        joins again (``OUTDATED``). That happens only to a device that was away longer than ``AWAY_DAYS``."""
        cursors = self.state.cursors()
        for device, numbers in have.items():
            if device in bad:
                continue
            nxt = cursors.get(device, 0) + 1
            if nxt not in numbers and any(n > nxt for n in numbers):
                raise Stopped(OUTDATED, BEHIND_TEXT)

    # ------------------------------------------------------------------------------------------
    # The walk
    # ------------------------------------------------------------------------------------------
    def _walk(self) -> None:
        state = self.state
        now = self._now_ns()
        before = state.start_walk(now)  # when the last look began: its fingerprints of older files still hold
        count = 0
        state.__enter__()
        try:
            for item in scan.walk(self.root, skip=self.skip):
                count += 1
                if count % 2000 == 0:
                    state.__exit__(None, None, None)
                    self._check_cancel()
                    self._report(Progress(LOOKING, count))
                    state.__enter__()
                if isinstance(item, scan.Problem):
                    state.add_problem(item)
                    self.summary.problems += 1
                    continue
                if item.is_dir:
                    state.add_found(item, None)
                    continue
                base = state.base(item.path)
                known = base is not None and base.kind == FILE
                content: str | None = None
                if (
                    known
                    and base.disk_size == item.size
                    and base.disk_mtime_ns == item.mtime_ns
                    and not base.racy
                    and scan.same_change(base.disk_ctime_ns, item.ctime_ns)
                ):
                    content = base.hash
                    if not base.disk_ctime_ns and item.ctime_ns:  # agreed on before change times were kept
                        state.set_base(_with_disk(base, item.size, item.mtime_ns, False, item.local, item.ctime_ns))
                else:
                    # The fingerprint the last look took still holds for a file that was already old when
                    # that look began and has the same size and date now.
                    prior = state.seen(item.path) if before else None
                    if (
                        prior is not None
                        and prior[0] == item.size
                        and prior[1] == item.mtime_ns
                        and item.mtime_ns + scan.RACY_NS <= before
                        and scan.same_change(prior[3], item.ctime_ns)
                    ):
                        content = prior[2]
                    elif known:
                        try:
                            content, size, mtime_ns = scan.fingerprint(self.root / item.local)
                        except (Busy, OSError):
                            state.add_problem(scan.Problem(item.path, scan.UNREADABLE, False))
                            self.summary.problems += 1
                            continue
                        same = (size, mtime_ns) == (item.size, item.mtime_ns)
                        item = scan.Found(item.path, False, size, mtime_ns, item.local, item.ctime_ns if same else 0)
                    if known and content == base.hash:  # only the date moved, or it was looked at too soon last time
                        state.set_base(
                            _with_disk(
                                base, item.size, item.mtime_ns, scan.is_racy(item.mtime_ns, now), item.local,
                                item.ctime_ns,
                            )  # fmt: skip
                        )
                state.add_found(item, content)
        finally:
            state.__exit__(None, None, None)
        self._keep_names_on_storage()
        if state.is_unknown(""):
            raise Stopped(MISSING, "The library folder cannot be read.")

    def _keep_names_on_storage(self) -> None:
        """Windows only. A path the storage has that Windows cannot hold as it is (a reserved name, a character
        it never allows, a trailing dot or space), or that differs only by case from another one, stays on the
        storage: it is marked as a problem of the look, like a folder that could not be read. Such a path is
        then "unknown": nothing is brought down, moved or removed for it here or on the storage, and its absence
        here is never a deletion (``_decide`` leaves unknown paths alone before it looks at anything else).
        Of two paths that differ only by case the one this device already has is kept (else the first in name
        order); a folder counts like a file, so everything inside the other spelling stays on the storage.
        Marked again at every look, because the look starts by forgetting its problems."""
        self.summary.stays = []
        if not fsutil.WINDOWS:
            return
        state = self.state
        with state:
            last = ""
            for path in state.remote_live_paths():
                found = winnames.unsafe_part(path)
                if found is None:
                    continue
                prefix, reason = found
                if prefix != last:
                    # (marked as a folder in any case: whatever lies inside it stays on the storage too)
                    state.add_problem(scan.Problem(prefix, f"{scan.WINDOWS_NAME}:{reason}", True))
                    last = prefix
            groups = state.remote_case_groups(lambda path: winnames.unsafe_part(path) is not None)
            # Top down (a folder is decided before what is inside it), and photos before their settings files.
            groups.sort(key=lambda g: (g[0][0].count("/"), any(is_settings(p) for p, _d in g)))
            marked: list[str] = []
            marked_photos: list[str] = []

            def inside(path: str) -> bool:
                return any(path == m or path.startswith(m + "/") for m in marked)

            def photo_here(path: str) -> bool:  # a settings file whose photo is the spelling that is kept
                photo = _photo_of(path)
                return not inside(photo) and any(r.kind != GONE for r in state.current(photo))

            for group in groups:
                group = [item for item in group if not inside(item[0])]  # (already stays with its folder)
                if len(group) < 2:
                    continue
                have = [item for item in group if state.disk(item[0]) is not None or state.base(item[0]) is not None]
                follow = [item for item in group if is_settings(item[0]) and photo_here(item[0])]
                keep = (follow or have or group)[0][0]  # (the groups come sorted)
                for path, is_dir in group:
                    if path != keep:
                        state.add_problem(scan.Problem(path, f"{scan.WINDOWS_CASE}:{keep}", is_dir))
                        marked.append(path)
                        if not is_dir and not is_settings(path):
                            marked_photos.append(path)
            for photo in marked_photos:  # the settings of a photo that stays on the storage stay with it
                path = _settings_path(photo)
                if not inside(path) and any(r.kind != GONE for r in state.current(path)):
                    state.add_problem(scan.Problem(path, f"{scan.WINDOWS_CASE}:{photo}", False))
                    marked.append(path)
        self.summary.stays = [(path, scan.why_stays(path, code)) for path, code in state.stays_on_storage()]

    def stays_on_storage(self) -> list[tuple[str, str]]:
        """(path, reason) of what the last look left on the storage because this system cannot hold it. Empty
        on every system but Windows."""
        return [(path, scan.why_stays(path, code)) for path, code in self.state.stays_on_storage()]

    def _read_disk(self, disk: Disk) -> Disk:
        """Fingerprint a file the walk only looked at."""
        try:
            content, size, mtime_ns = scan.fingerprint(self.root / disk.local)
        except (Busy, OSError):
            raise _Left("busy") from None
        if size != disk.size or mtime_ns != disk.mtime_ns:
            raise _Left("changed")
        self.state.set_disk_hash(disk.path, content)
        return Disk(disk.path, False, size, mtime_ns, content, disk.local, disk.ctime_ns)

    # ------------------------------------------------------------------------------------------
    # The plan
    # ------------------------------------------------------------------------------------------
    def _remote_same(self, base: Base | None, remote: list[Record]) -> bool:
        if base is None:
            one = rec.agreed(remote)
            return not remote or (one is not None and one.kind == GONE)
        return any(r.id == base.entry for r in remote) and rec.agreed(remote) is not None

    def _decide(self, path: str) -> tuple[str, str]:
        """What to do about one path: the table of the design, section 6."""
        state = self.state
        if state.is_unknown(path) or not scan.is_synced(path):
            return SKIP, "unknown"
        base, disk, remote = state.base(path), state.disk(path), state.current(path)
        one = rec.agreed(remote)
        here = None if disk is None else (FOLDER if disk.is_dir else FILE)
        if here is None and self.is_away(path):
            known = base is not None and base.kind == FILE
            if known and self._here_now(path):
                return NOTHING, ""  # put here after the walk ("Keep on this device"): the next sync looks at it
            if not (known and state.owner_deleted(path)):
                # Not kept on this device and not here: nothing comes down, and its absence deletes nothing
                # anywhere. What this device remembered of it is dropped, so it stays that way.
                if base is not None:
                    state.drop_base(path)
                return NOTHING, ""
            # Else the owner deleted it here with the app: a deletion like on any device, for the photo as for
            # its settings file. (Freeing space never leaves such a mark, and takes ``base`` away itself.)
        before = base.kind if base is not None else None
        if here == FILE and disk.hash is None and (before == FILE or any(r.kind == FILE for r in remote)):
            try:
                disk = self._read_disk(disk)
            except _Left as why:
                return SKIP, str(why)
        local_same = here == before and (here != FILE or disk.hash == base.hash)
        remote_same = self._remote_same(base, remote)
        if local_same and remote_same:
            return NOTHING, ""
        if remote_same:  # only this device changed it: send it up
            if here == FILE:
                if before is None:
                    if state.get("joining") == "1":
                        if remote:
                            return ASK, DELETED_ELSEWHERE
                        if not self._records_complete:
                            # Some device's changes could not be read: one of them may be the deletion of
                            # this very photo. A joining device sends nothing up until it has read them all.
                            return SKIP, "the changes of the other devices are not all read yet"
                    return UPLOAD, ""
                if before == FILE:
                    return REPLACE_UP, ("older" if disk.mtime_ns < base.disk_mtime_ns else "")
                return SKIP, "kind"
            if here == FOLDER:
                return (FOLDER_UP, "") if before is None else (SKIP, "kind")
            return (REMOVE_UP, "") if before == FILE else (FOLDER_GONE_UP, "")
        settings = is_settings(path)
        if local_same:  # only the storage changed: bring it down
            if one is None:
                return (COMBINE, "") if settings else (ASK, CONFLICT)
            if one.kind == FILE:
                return {None: (DOWNLOAD, ""), FILE: (REPLACE_DOWN, "")}.get(here, (SKIP, "kind"))
            if one.kind == FOLDER:
                return {None: (FOLDER_DOWN, ""), FOLDER: (AGREE, "")}.get(here, (SKIP, "kind"))
            return {FILE: (REMOVE_DOWN, ""), FOLDER: (FOLDER_GONE_DOWN, "")}.get(here, (AGREE, ""))
        # both changed
        if one is not None:
            if (
                (one.kind == GONE and here is None)
                or (one.kind == FOLDER and here == FOLDER)
                or (one.kind == FILE and here == FILE and disk.hash == one.hash and disk.size == one.size)
            ):
                return AGREE, ""
        if here == FOLDER or any(r.kind == FOLDER for r in remote):
            return SKIP, "kind"
        return (COMBINE, "") if settings else (ASK, CONFLICT)

    def _plan(self) -> list[tuple[str, str, str]]:
        """The steps of this sync as (action, path, other path or note), and the questions it leaves open."""
        state = self.state
        # A mark "the owner deleted this" counts only while the file is missing and still remembered: restored,
        # or already written down as deleted, it is dropped, so it can never turn a later freeing into a deletion.
        state.forget_owner_deleted(
            [p for p in state.owner_deletions() if state.disk(p) is not None or state.base(p) is None]
        )
        paths = list(state.changed_paths())
        steps: list[tuple[str, str, str] | None] = []
        at: dict[str, int] = {}  # path -> where its step is, for the paths a later move may take over
        taken: set[str] = set()
        open_questions: set[tuple[str, str]] = set()
        deleted_elsewhere: list[str] = []
        came_from: dict[str, str] | None = None  # (looked up when a file that was moved twice comes along)

        # Moves made on this device: a file that is gone and a new one with the same content. The photos
        # first: a settings file moves only with its photo, from that photo's old place and no other. Two
        # photos can have the very same settings, and pairing those by content alone would hand one photo's
        # settings (and whatever another device changed in them meanwhile) to the other photo.
        moved_from: dict[str, str] = {}  # new path -> old path, of the moves found here
        unsure: set[str] = set()  # new paths with several old places of the same content
        if state.base_count(FILE):
            new_here = [
                path for path in paths
                if (disk := state.disk(path)) is not None and not disk.is_dir and state.base(path) is None
            ]  # fmt: skip
            for path in sorted(new_here, key=is_settings):
                disk = state.disk(path)
                if state.is_unknown(path) or not self._remote_same(None, state.current(path)):
                    continue
                candidates = [
                    old
                    for old in state.gone_from_disk(disk.size)
                    # A file inside a folder this device does not keep is not here on purpose: its absence
                    # is never the old place of a move (a copy made here would take the original off the storage).
                    if old.path not in taken and not state.is_unknown(old.path) and not self.is_away(old.path)
                ]
                if is_settings(path):
                    photo = _photo_of(path)
                    source = moved_from.get(photo) or self._moved_from(photo)
                    if not source or photo in unsure:
                        continue  # its photo did not move (or it cannot be told from where): a new file
                    candidates = [old for old in candidates if old.path == _settings_path(source)]
                if not candidates:
                    continue
                self._check_cancel()
                if disk.hash is None:  # (an earlier plan of this same sync may have read it already)
                    try:
                        disk = self._read_disk(disk)
                    except _Left:
                        continue
                candidates = [old for old in candidates if old.hash == disk.hash]
                for old in candidates:
                    there = rec.agreed(state.current(old.path))
                    if there is None:
                        continue  # several versions there: the conflict comes first
                    if there.kind == FILE:
                        # Moved here; there it is unchanged, or was edited meanwhile. The storage's file moves
                        # too, and an edit made there then arrives at the new place: both apply.
                        steps.append((MOVE_UP, old.path, path))
                        taken.update((old.path, path))
                        moved_from[path] = old.path
                        if len(candidates) > 1:
                            unsure.add(path)
                        break
                    elsewhere = there.moved_to
                    target = rec.agreed(state.current(elsewhere)) if elsewhere else None
                    if (
                        elsewhere
                        and elsewhere != path
                        and elsewhere not in taken
                        and target is not None
                        and target.kind == FILE
                        and target.hash == old.hash
                        and state.disk(elsewhere) is None
                        and state.base(elsewhere) is None
                        # (a name Windows cannot hold stays on the storage: the file is never put there)
                        and not (fsutil.WINDOWS and state.is_unknown(elsewhere))
                    ):
                        # Moved here to one place and on another device to another: the owner says which.
                        taken.update((old.path, path, elsewhere))
                        moved_from[path] = old.path
                        seen = self._seen(old.path, path, elsewhere)
                        answer = self._answer(TWO_PLACES, old.path, seen)
                        if answer == MINE:
                            steps.append((PLACE_MINE, elsewhere, path))
                        elif answer == THEIRS:
                            steps.append((PLACE_THEIRS, path, elsewhere))
                        else:
                            data = {"here": path, "there": elsewhere, "seen": seen}
                            state.ask(TWO_PLACES, old.path, data, self.clock())
                        open_questions.add((TWO_PLACES, old.path))
                        break

        for number, path in enumerate(paths):
            if path in taken:
                continue
            if number % 50 == 0:
                self._check_cancel()
            self._report(Progress(COMPARING, number, len(paths), path=path))
            action, other = self._decide(path)
            if action == NOTHING:
                continue
            if action == SKIP:
                if other != "unknown":
                    self.summary.left.append((path, other))
                continue
            if action == ASK and other == DELETED_ELSEWHERE:
                deleted_elsewhere.append(path)
                continue
            if action == ASK:
                seen = self._seen(path)
                answer = self._answer(CONFLICT, path, seen)
                if answer in (MINE, THEIRS):
                    action = KEEP_MINE if answer == MINE else KEEP_THEIRS
                else:
                    state.ask(CONFLICT, path, {**self._describe(path), "seen": seen}, self.clock())
                    open_questions.add((CONFLICT, path))
                    continue
            if action == COMBINE:
                open_questions.add((SETTINGS, path))  # dropped again when the files combine without one
            # A move made on another device: the file gone at one path and new at another, same content.
            if action == DOWNLOAD:
                version = rec.agreed(state.current(path))
                old = version.moved_from
                if old and state.base(old) is None:
                    # Moved more than once since this device last looked: its file is where the first move began.
                    if came_from is None:
                        came_from = self._came_from(paths)
                    old = came_from.get(path, "")
                if old and old not in taken and (base := state.base(old)) is not None and base.hash == version.hash:
                    if self._decide(old)[0] == REMOVE_DOWN:
                        if old in at:
                            steps[at[old]] = None
                        taken.add(old)
                        action, other = MOVE_DOWN, path
                        path = old
            at[path] = len(steps)
            steps.append((action, path, other))

        found = [step for step in steps if step is not None]
        found = self._together(found, open_questions)
        found = self._ask_deleted_elsewhere(found, deleted_elsewhere, open_questions)
        found = self._guards(found, open_questions)
        state.close_questions_except(open_questions)
        return found

    # -- a photo and its settings file are one thing (design, sections 7 and 8) -------------------

    def _moved_from(self, path: str) -> str:
        """Where the records say the file at ``path`` was moved from ("" when they say nothing of the kind)."""
        one = rec.agreed(self.state.current(path))
        return one.moved_from if one is not None and one.kind == FILE else ""

    def _moved_to(self, path: str) -> str:
        """Where the records say the file that was at ``path`` was moved to."""
        one = rec.agreed(self.state.current(path))
        return one.moved_to if one is not None and one.kind == GONE else ""

    def _now_at(self, path: str, moving: dict[str, str], going: set[str] | frozenset = frozenset()) -> str:
        """Where the file that was at ``path`` is now, however often it was moved: along the moves of this plan
        (``moving``) and of the records, to the place where this device or the storage has a file. "" when it
        is nowhere any more, or goes with this plan (``going``)."""
        state, been = self.state, set()
        while path and path not in been:
            been.add(path)
            if path in going:
                return ""
            if path not in moving and (
                state.disk(path) is not None or any(one.kind == FILE for one in state.current(path))
            ):
                return path
            path = moving.get(path) or self._moved_to(path)
        return ""

    def _came_from(self, paths: list[str]) -> dict[str, str]:
        """Of the files this device knows that were moved elsewhere: the place they are at now -> the place this
        device knows them at."""
        found = {}
        for path in paths:
            base = self.state.base(path)
            if base is not None and base.kind == FILE and (new := self._moved_to(path)):
                if now := self._now_at(new, {}):
                    found[now] = path
        return found

    def _edited_here(self, side: str) -> bool:
        """Whether this device has a settings file at ``side`` that the storage does not know as it is: made
        or changed here since the last sync."""
        disk, base = self.state.disk(side), self.state.base(side)
        if disk is None or disk.is_dir:
            return False
        return base is None or base.kind != FILE or disk.hash is None or disk.hash != base.hash

    def _edited_there(self, side: str) -> bool:
        """Whether the storage has a settings file at ``side`` that this device does not know as it is: made
        or changed on another device since the last sync."""
        remote, base = self.state.current(side), self.state.base(side)
        files = [version for version in remote if version.kind == FILE]
        if not files:
            return False
        if base is None or base.kind != FILE:
            return True
        return not any(version.id == base.entry for version in remote) and any(v.hash != base.hash for v in files)

    def _together(self, steps, open_questions):
        """Look at each photo together with its settings file, where the plan (made path by path) would pull
        them apart:

        - **Photo deleted on one side, its settings made or changed on the other.** Asked, as one question
          about the photo; until it is answered the photo and its settings stay everywhere. "Keep the photo"
          keeps both; "it stays deleted" puts both aside, on this device and on the storage.
        - **Photo moved on one side, settings made on the other under the old name.** The settings go after
          the photo, here (``FOLLOW_DOWN``) or on the storage (``FOLLOW_UP``); the next plan of this same sync
          then treats them as usual at the new place.
        """
        state = self.state
        at = {step[1]: number for number, step in enumerate(steps)}
        out: list[tuple[str, str, str] | None] = list(steps)
        more: list[tuple[str, str, str]] = []
        moving_down = {step[1]: step[2] for step in steps if step[0] == MOVE_DOWN}
        moving_up = {step[1]: step[2] for step in steps if step[0] == MOVE_UP}

        def drop(path: str) -> None:
            if path in at:
                out[at[path]] = None

        def put(path: str, *new: tuple[str, str, str]) -> None:
            drop(path)
            more.extend(new)

        for action, path, _other in steps:
            if is_settings(path):
                # Settings made here for a photo that was moved on another device: they go to its new place.
                photo = _photo_of(path)
                if action in (UPLOAD, REPLACE_UP, COMBINE, KEEP_MINE) and self._edited_here(path):
                    new = moving_down.get(photo) or (self._moved_to(photo) if state.disk(photo) is None else "")
                    new = self._now_at(new, moving_down)  # moved again since? (gone since: settings like any other)
                    side = _settings_path(new) if new else ""
                    if new and state.disk(side) is None and not state.is_unknown(side):
                        put(path, (FOLLOW_DOWN, path, side))
                        drop(side)
                # Settings made on another device for a photo that was moved here: the same, on the storage.
                elif action == DOWNLOAD and state.base(path) is None:
                    new = self._now_at(moving_up.get(photo) or self._moved_to(photo), moving_up)
                    side = _settings_path(new) if new else ""
                    if (
                        new
                        and state.disk(side) is None
                        and not state.is_unknown(side)
                        and not any(version.kind == FILE for version in state.current(side))
                    ):
                        put(path, (FOLLOW_UP, path, side))
                continue
            if action not in (REMOVE_DOWN, REMOVE_UP):
                continue
            side = _settings_path(path)
            if state.is_unknown(side):
                drop(path)  # cannot rule out a concurrent edit
                continue
            edited = self._edited_here(side) if action == REMOVE_DOWN else self._edited_there(side)
            if not edited:
                continue
            seen = self._seen(path, side)
            answer = self._answer(CONFLICT, path, seen)
            open_questions.add((CONFLICT, path))  # (closed by the step that carries the answer out)
            if answer not in (MINE, THEIRS):
                # Nothing about this photo moves until the owner has said: neither it nor its settings.
                state.ask(CONFLICT, path, {**self._describe(path), "settings": side, "seen": seen}, self.clock())
                drop(path)
                drop(side)
                continue
            here = state.disk(side) is not None
            there = any(version.kind == FILE for version in state.current(side))
            deleted = (action == REMOVE_UP) == (answer == MINE)  # the answer is "the photo stays deleted"
            if deleted:
                # Photo and settings are put aside together: the settings only once the photo is gone from
                # that side (a photo that could not be removed this time keeps its settings).
                # The photo's own step runs before them (the steps added here keep their order).
                if action == REMOVE_DOWN:
                    put(path, (REMOVE_DOWN, path, ""))
                both = ([(REMOVE_DOWN, side, path)] if here else []) + ([(REMOVE_UP, side, path)] if there else [])
                put(side, *both)
            elif action == REMOVE_DOWN:  # keep this device's photo, with its settings as they are here
                put(path, (KEEP_MINE, path, ""))
                if here and not there:
                    put(side, (KEEP_MINE, side, ""))
            else:  # bring the photo back from the storage, with the settings made there
                put(path, (KEEP_THEIRS, path, ""))
                if there and not here and rec.agreed(state.current(side)) is not None:
                    put(side, (KEEP_THEIRS, side, ""))
        return [step for step in out if step is not None] + more

    def _do_follow_down(self, old: str, new: str) -> None:
        """This device's settings file at ``old`` belongs to a photo that another device moved: rename it to
        ``new``, next to the photo. What the two sides last agreed on goes along as the starting point, so the
        plan that follows combines it with whatever the storage has at the new place, part by part. A file that
        was not changed here (the owner said to keep it, ``_guard_settings``) has nothing to combine: it starts
        as a new file there, and goes up."""
        state = self.state
        photo_old, photo_new = _photo_of(old), _photo_of(new)
        if self._here_now(photo_old) or (not self._here_now(photo_new) and not self.is_away(photo_new)):
            raise _Left("its photo has not moved yet")
        disk, source = self._still(old)
        target = self._target(new)
        if self._is_here(new) or state.disk(new) is not None or state.disk_with_fold(new):
            raise _Left("a file with that name is in the way")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._no_save(old):
            self._look_again(source, disk)
            _rename_free(source, target)
        base = state.base(old)
        with state:
            state.drop_disk(old)
            if base is not None and base.kind == FILE and base.hash != disk.hash:
                local = target.relative_to(self.root).as_posix()
                state.set_base(
                    Base(new, FILE, base.entry, base.hash, base.size, base.disk_size, base.disk_mtime_ns, True,
                         "" if local == new else local, base.content)
                )  # fmt: skip
            self._refresh_disk(new, target, disk.hash)
        self.summary.changed_here += [old, new]
        self._again = True

    def _do_follow_up(self, old: str, new: str) -> None:
        """The storage's settings file at ``old`` (made on another device, not here yet) belongs to a photo
        this device moved: it moves on the storage to ``new``; the plan that follows brings it down there."""
        state = self.state
        if self.eng.stat(_photo_of(old)) is not None:
            raise _Left("its photo has not moved yet")
        remote_old, remote_new = state.current(old), state.current(new)
        version = rec.agreed(remote_old)
        if version is None or version.kind != FILE or state.disk(new) is not None or self._is_here(new):
            raise _Left("changed")
        stamp, content_hash = self._move_there(old, new, remote_old, version)
        fields = self._moved_fields(old, new, version, stamp, content_hash, remote_new)
        with state:
            state.queue({"path": old, "kind": GONE, "at": self.clock(), "prev": [r.id for r in remote_old], "to": new}, None)
            state.queue(fields, None)  # not here yet: nothing is agreed on, so it is compared and comes down
        self.summary.moved += 1
        self._again = True

    def _describe(self, path: str) -> dict:
        """What a conflict question shows: this device's version and the storage's."""
        disk = self.state.disk(path)
        mine = None if disk is None else {"size": disk.size, "date": disk.mtime_ns / 1e9}
        theirs = [
            {"id": r.id, "kind": r.kind, "size": r.size, "at": r.at, "device": rec.parse_id(r.id)[0]}
            for r in self.state.current(path)
        ]
        return {"mine": mine, "theirs": theirs}

    def _ask_deleted_elsewhere(self, steps, paths, open_questions):
        """Joining with an older copy: files that are here but were deleted on another device. One question."""
        if not paths:
            return steps
        seen = self._seen(*sorted(paths))
        answer = self._answer(DELETED_ELSEWHERE, "", seen)
        open_questions.add((DELETED_ELSEWHERE, ""))  # closed by the plan that finds none of them left
        if answer in (MINE, THEIRS):
            # (A sync that is stopped halfway asks again for the files that are left: they are another list.)
            action = UPLOAD if answer == MINE else REMOVE_DOWN
            return steps + [(action, path, "") for path in paths]
        self.state.ask(DELETED_ELSEWHERE, "", {"count": len(paths), "some": paths[:20], "seen": seen}, self.clock())
        return steps

    def _seen(self, *paths: str) -> str:
        """A fingerprint of exactly what a question about ``paths`` shows: for each path this device's file
        and the storage's current versions. An answer counts only while this is what is there; when either
        side has moved on, the question is asked again with what is there now."""
        digest = hashlib.sha256()
        for path in paths:
            disk = self.state.disk(path)
            if disk is None:
                mine = "-"
            elif disk.is_dir:
                mine = "folder"
            else:
                try:
                    mine = disk.hash or self._read_disk(disk).hash
                except _Left:
                    # No stable version to approve. Never reuse an earlier answer.
                    mine = secrets.token_hex(32)
            theirs = ",".join(sorted(r.id for r in self.state.current(path)))
            digest.update(f"{path}\0{mine}\0{theirs}\0".encode("utf-8", "surrogateescape"))
        return digest.hexdigest()

    def _answer(self, kind: str, path: str, seen: str) -> str | None:
        """The owner's answer to a question, if it was given for exactly what is there now (``_seen``). An
        answer given for other versions (or kept by a version of the app that did not write down which) is
        dropped: the question is asked again."""
        question = self.state.question(kind, path)
        if question is None or question.answer is None:
            return None
        if question.data.get("seen") != seen:
            self.state.answer(kind, path, None)
            return None
        return question.answer

    def _guards(self, steps, open_questions):
        """Big deletions, the settings files of many photos gone at once, and a library that went back in time
        wait for the owner (invariants 10 and 11)."""
        state = self.state
        steps, asked = self._guard_settings(steps, open_questions)
        for kinds, where in (((REMOVE_DOWN,), HERE), ((REMOVE_UP,), THERE)):
            # (Settings files with a question of their own are no part of this one, whatever its answer.)
            removals = [step for step in steps if step[0] in kinds and step[1] not in asked]
            counted = [step[1] for step in removals if _counts(step[1])]
            # However few they are, removals that leave this device without a single photo are asked about:
            # folders alone are not a library, and a library that lost every file at once (a drive that is
            # not there, a folder emptied by mistake) is never just "everything was deleted".
            # (What the owner deleted with the app on a device that keeps no originals is not that: such a
            # device has no photo files to begin with, and each of these was asked for by name.)
            everything = (
                where == THERE
                and any(not state.owner_deleted(path) for path in counted)
                and not state.disk_has_file_but(f"{legacy.SIDECAR_DIR}/%.json")
            )
            if len(counted) <= self.limit and not everything:
                continue
            seen = self._seen(*sorted(step[1] for step in removals))
            answer = self._answer(BIG_DELETE, where, seen)
            if answer == YES:
                open_questions.add((BIG_DELETE, where))  # allowed for exactly this sync; closed at its end
                continue
            if answer == NO:
                # "No, put them back": what was deleted on one side returns from the other, for every device.
                # The photos' settings files go back with them.
                open_questions.add((BIG_DELETE, where))
                back = KEEP_MINE if where == HERE else KEEP_THEIRS
                steps = [
                    (back, step[1], "") if step[0] in kinds and step[1] not in asked else step for step in steps
                ]
                continue
            state.answer(BIG_DELETE, where, None)
            state.ask(
                BIG_DELETE, where, {"count": len(counted), "some": counted[:20], "seen": seen}, self.clock()
            )
            open_questions.add((BIG_DELETE, where))
            steps = [step for step in steps if step[0] not in kinds or step[1] in asked]
        # Settings files count here (unlike for a big deletion): an older one sent up replaces newer edits. The
        # question counts photos: a photo and its settings file are one.
        older = [step[1] for step in steps if step[0] == REPLACE_UP and step[2] == "older"]
        photos = sorted({_photo_of(path) for path in older})
        if len(photos) > self.limit:
            seen = self._seen(*sorted(older))
            open_questions.add((WENT_BACK, ""))
            answer = self._answer(WENT_BACK, "", seen)
            if answer == NO:
                # "Get the newer ones back": the storage's versions come down; the older ones here are held.
                steps = [
                    (KEEP_THEIRS, step[1], "") if step[0] == REPLACE_UP and step[2] == "older" else step
                    for step in steps
                ]
            elif answer != YES:
                state.answer(WENT_BACK, "", None)
                state.ask(
                    WENT_BACK, "", {"count": len(photos), "some": photos[:20], "seen": seen}, self.clock()
                )
                steps = [step for step in steps if not (step[0] == REPLACE_UP and step[2] == "older")]
        return steps

    def _guard_settings(self, steps, open_questions):
        """A settings file that is gone while its photo stays looks like a photo the owner reset. For more photos
        than the limit in one sync it may as well be a hidden folder that was cleaned up or a disk that was
        partly restored, and the edits, tags and names of all of them would go from every device: asked first.
        Those that were changed on the other side meanwhile (``COMBINE``, which takes "gone" for a reset) are
        part of the same question.

        Returns the steps, and the settings files this question is about (the big deletion leaves them alone)."""
        state = self.state
        going = {step[1] for step in steps if step[0] in (REMOVE_DOWN, REMOVE_UP)}
        moving = {step[1]: step[2] for step in steps if step[0] in (MOVE_DOWN, MOVE_UP)}
        asked: set[str] = set()
        for kind, where in ((REMOVE_DOWN, HERE), (REMOVE_UP, THERE)):
            lost = {}  # the settings file -> the photo it belongs to, where that photo is now
            for action, path, _other in steps:
                if not is_settings(path) or (action != kind and not (action == COMBINE and self._gone_on(path) == where)):
                    continue
                if photo := self._left_without(path, going, moving):
                    lost[path] = photo
            if len(lost) <= self.limit:
                continue
            asked |= lost.keys()
            open_questions.add((LOST_SETTINGS, where))
            seen = self._seen(*sorted(lost))
            answer = self._answer(LOST_SETTINGS, where, seen)
            if answer == YES:
                continue  # allowed for exactly this sync; the question is closed at its end
            if answer == NO:
                # "Bring them back" / "Keep them": the side that still has them gives them to every device. The
                # settings of a photo that was moved meanwhile go to its new place, not back to the old one.
                stay, follow = (KEEP_MINE, FOLLOW_DOWN) if where == HERE else (KEEP_THEIRS, FOLLOW_UP)
                steps = [
                    step if step[1] not in lost
                    else (stay, step[1], "") if _settings_path(lost[step[1]]) == step[1]
                    else (follow, step[1], _settings_path(lost[step[1]]))
                    for step in steps
                ]  # fmt: skip
                continue
            photos = sorted(lost.values())
            state.answer(LOST_SETTINGS, where, None)
            state.ask(LOST_SETTINGS, where, {"count": len(photos), "some": photos[:20], "seen": seen}, self.clock())
            steps = [step for step in steps if step[1] not in lost]
        return steps, asked

    def _gone_on(self, side: str) -> str:
        """Where a settings file that changed on both sides is gone: ``THERE`` when this device lost it and would
        remove it there, ``HERE`` the other way round, "" when both sides have one (or the storage several)."""
        one = rec.agreed(self.state.current(side))
        if one is None:
            return ""
        here = self.state.disk(side) is not None
        if here == (one.kind == FILE):
            return ""
        return HERE if here else THERE

    def _left_without(self, side: str, going: set[str], moving: dict[str, str]) -> str:
        """The photo that stays and loses its settings when the settings file ``side`` is removed, as the path
        it has now. "" when the photo goes too or is gone already, or has other settings at its new place."""
        state = self.state
        photo = self._now_at(_photo_of(side), moving, going)
        if not photo:
            return ""
        now = _settings_path(photo)
        if now != side and (state.disk(now) is not None or any(one.kind == FILE for one in state.current(now))):
            return ""
        return photo

    # ------------------------------------------------------------------------------------------
    # Carrying the plan out
    # ------------------------------------------------------------------------------------------
    def _carry_out(self, steps: list[tuple[str, str, str]]) -> None:
        state = self.state
        transfers = {UPLOAD, REPLACE_UP, DOWNLOAD, REPLACE_DOWN, KEEP_MINE, KEEP_THEIRS}
        last = {FOLDER_GONE_DOWN, FOLDER_GONE_UP}

        def size_of(step) -> int:
            disk = state.disk(step[1])
            if step[0] in (UPLOAD, REPLACE_UP, KEEP_MINE):
                return disk.size if disk is not None else 0
            one = rec.agreed(state.current(step[1]))
            return one.size if one is not None else 0

        first = [step for step in steps if step[0] not in transfers and step[0] not in last]
        middle = sorted((step for step in steps if step[0] in transfers), key=size_of)  # small files first
        # A case-only folder rename is planned as make + remove. On a case-blind disk these
        # refer to the same entry. Change its spelling after the descendants, even for empty folders.
        replacements = {(action, scan.fold(path)): path for action, path, _ in first
                        if action in (FOLDER_UP, FOLDER_DOWN)}
        creates = {FOLDER_GONE_UP: FOLDER_UP, FOLDER_GONE_DOWN: FOLDER_DOWN}
        end = [(action, path, replacements.get((creates[action], scan.fold(path)), ""))
               for action, path, _ in steps if action in last]
        end.sort(key=lambda step: step[1], reverse=True)
        do = {
            UPLOAD: self._do_send, REPLACE_UP: self._do_send, KEEP_MINE: self._do_keep_mine,
            REMOVE_UP: self._do_remove_there, FOLDER_UP: self._do_folder_up, FOLDER_GONE_UP: self._do_folder_gone_up,
            MOVE_UP: self._do_move_up, DOWNLOAD: self._do_bring, REPLACE_DOWN: self._do_bring,
            KEEP_THEIRS: self._do_bring, REMOVE_DOWN: self._do_remove_here, FOLDER_DOWN: self._do_folder_down,
            FOLDER_GONE_DOWN: self._do_folder_gone_down, MOVE_DOWN: self._do_move_down, AGREE: self._do_agree,
            COMBINE: self._do_combine, PLACE_MINE: self._do_place_mine, PLACE_THEIRS: self._do_place_theirs,
            FOLLOW_DOWN: self._do_follow_down, FOLLOW_UP: self._do_follow_up,
        }  # fmt: skip
        sizes = [size_of(step) for step in middle]
        ups = {UPLOAD, REPLACE_UP, KEEP_MINE}
        files, total, done, done_size = len(middle), sum(sizes), 0, 0
        moving = dict(zip((id(step) for step in middle), sizes))
        counted = [0, 0]  # files and bytes moved so far

        def one(step) -> None:
            action, path, other = step
            self._check_cancel()
            size = moving.get(id(step))
            if size is not None:
                self._moving = Progress(
                    MOVING, counted[0], files, counted[1], total, path, UP if action in ups else DOWN
                )
                self._report(self._moving, now=True)
                counted[0], counted[1] = counted[0] + 1, counted[1] + size
            self._step(path, lambda: do[action](path, other))

        for step in first:
            one(step)
        if self.transfers > 1 and len(middle) > 1:
            self._carry_out_together(middle, moving, files, total, ups, do)
        else:
            for step in middle:
                one(step)
        for step in end:
            one(step)
        if files:
            self._report(Progress(MOVING, files, files, total, total), now=True)

    def _step(self, path: str, work: Callable[[], None]) -> None:
        """Do one step of the plan; a step that cannot be done now is left for the next sync."""
        try:
            work()
        except _Left as why:
            self.summary.left.append((path, str(why)))
        except NotFound:
            self.summary.left.append((path, "missing on the storage"))  # never a reason to delete it here
        except (ChangedMeanwhile, AlreadyThere):
            self.summary.left.append((path, "changed on the storage"))  # read the records and plan again
        except (Busy, OSError):
            self.summary.left.append((path, "busy"))
        self._write_records_if_due()

    # -- several files at a time ----------------------------------------------------------------
    #
    # Each upload and download is split in three: getting ready (checks, the journal note, the temporary name)
    # and finishing (the real name, the database, the record) happen here, on the sync's own thread, one step
    # at a time; only moving the bytes in between (reading the file and writing it to the storage, or reading
    # the storage into the temporary file) runs on a worker. No worker touches the database or a library file
    # under its real name. A step that cannot be split this way (an upload that continues an interrupted one,
    # a "keep theirs" that is a deletion) is done whole here, as before.

    def _carry_out_together(self, middle, moving, files, total, ups, do) -> None:
        lock = threading.Lock()
        running: dict[Future, tuple] = {}
        so_far: dict[int, int] = {}
        done_files, done_size = 0, 0

        def tell(now: bool = False) -> None:
            with lock:
                busy = sum(so_far.values())
            first = next(iter(running.values()), None)
            path = first[0][1] if first else ""
            direction = (UP if first[0][0] in ups else DOWN) if first else ""
            self._report(Progress(MOVING, done_files, files, done_size + busy, total, path, direction), now=now)

        def settle(future: Future) -> None:
            nonlocal done_files, done_size
            step, finish = running.pop(future)
            with lock:
                so_far.pop(id(step), None)
            done_files, done_size = done_files + 1, done_size + moving.get(id(step), 0)

            def end() -> None:
                finish(future.result)

            self._step(step[1], end)

        def drain(commit: bool) -> None:
            """Let every running transfer end. ``commit``: finish them as usual; else (the sync is being
            stopped by an error) only wait, so no worker is left touching the storage."""
            while running:
                finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in finished:
                    if commit:
                        settle(future)
                    else:
                        # Its bytes are not written down (the next sync finds them), but what getting ready
                        # opened is closed and its temporary file removed, whatever stopped the sync.
                        _step, finish = running.pop(future)
                        try:
                            finish(_stopped)
                        except BaseException:  # noqa: BLE001 (the error that stopped the sync is the one raised)
                            pass

        pool = ThreadPoolExecutor(max_workers=self.transfers, thread_name_prefix="storage-sync")
        try:
            queue = list(middle)
            while queue or running:
                while queue and len(running) < self.transfers:
                    step = queue.pop(0)
                    try:
                        self._check_cancel()
                    except Cancelled:
                        drain(True)
                        raise
                    action, path, other = step
                    job: list = []
                    # A large upload is done whole in "getting ready" and tells its bytes itself (``_moved``):
                    # it counts on from here.
                    with lock:
                        busy = sum(so_far.values())
                    self._moving = Progress(
                        MOVING, done_files, files, done_size + busy, total, path, UP if action in ups else DOWN
                    )
                    if moving.get(id(step), 0) >= self.resume_from:
                        self._report(self._moving, now=True)  # (reading it for its fingerprint may take a while)

                    def ready(step=step, job=job) -> None:
                        job.append(self._get_ready(step, do))

                    self._step(path, ready)
                    if not job or job[0] is None:
                        done_files, done_size = done_files + 1, done_size + moving.get(id(step), 0)
                        continue  # done whole here, or left

                    move, finish = job[0]
                    key = id(step)

                    def progress(n: int, key=key) -> None:
                        with lock:
                            so_far[key] = max(0, n)

                    running[pool.submit(move, progress)] = (step, finish)
                tell(now=True)
                if running:
                    finished, _ = wait(list(running), timeout=0.2, return_when=FIRST_COMPLETED)
                    for future in finished:
                        settle(future)
                    tell()
        except BaseException:
            drain(False)
            raise
        finally:
            pool.shutdown(wait=True)

    def _get_ready(self, step, do):
        """``(move, finish)`` for a step whose bytes can move on a worker, or None when it was done whole here.
        ``move(progress)`` returns what ``finish`` takes; ``finish`` raises what the step would have raised and
        undoes what getting ready did when ``move`` failed."""
        action, path, other = step
        if action in (UPLOAD, REPLACE_UP) or (action == KEEP_MINE and self.state.disk(path) is not None):
            return self._send_ready(path)
        if action in (DOWNLOAD, REPLACE_DOWN, KEEP_THEIRS):
            return self._bring_ready(path)
        do[action](path, other)
        return None

    # -- local files ----------------------------------------------------------------------------

    def _local_of(self, path: str) -> str:
        """``path`` as this device's file system spells it (it may keep names in another accent form)."""
        disk = self.state.disk(path)
        if disk is not None:
            return disk.local
        base = self.state.base(path)
        if base is not None and base.local:
            return base.local
        parent = parent_of(path)
        name = path.rsplit("/", 1)[-1]
        return f"{self._local_of(parent)}/{name}" if parent else name

    def _target(self, path: str) -> Path:
        """Where ``path`` is on this device. Refuses a place reached through a link: that could be outside
        the library."""
        local = self._local_of(path)
        current = self.root
        for part in local.split("/")[:-1]:
            current = current / part
            if fsutil.is_link(current):
                raise _Left("link")
        return self.root / local

    def _is_here(self, path: str) -> bool:
        """Whether something is at ``path`` under exactly that name. On a file system that takes "Photo.jpg"
        and "photo.jpg" for one name, a file that only answers to the other spelling is not at ``path``: it
        was renamed, and the old name must not look as if it were still taken."""
        target = self._target(path)
        if not os.path.lexists(target):
            return False
        try:
            parent = self.root
            for part in target.relative_to(self.root).parts:
                want = unicodedata.normalize("NFC", part)
                if not any(unicodedata.normalize("NFC", name) == want for name in os.listdir(parent)):
                    return False
                parent /= part
        except OSError:
            return True  # cannot tell: it counts as there, and the step waits
        return True

    def _here_now(self, path: str) -> bool:
        try:
            return self._is_here(path)
        except _Left:
            return False

    def _still(self, path: str) -> tuple[Disk, Path]:
        """The file at ``path`` if it is still exactly what the walk saw; else the step is left."""
        disk = self.state.disk(path)
        if disk is None or disk.is_dir:
            raise _Left("changed")
        target = self._target(path)
        try:
            info = os.lstat(target)
        except OSError:
            raise _Left("changed") from None
        if not _as_seen(info, disk):
            raise _Left("changed")
        return disk, target

    @contextmanager
    def _no_save(self, path: str) -> Iterator[None]:
        """For the moment a settings file is replaced or put aside: the app's own saves of it (tags, faces,
        edits) wait, so none can fall between the last look at the file and the change. They run in this
        same process, on another thread; ``core/sidecar.py`` holds the same lock around each of its
        read-change-write."""
        if not is_settings(path):
            yield
            return
        from .. import sidecar  # here, not at the top: it brings the image code along

        with sidecar.saving:
            yield

    def _look_again(self, target: Path, seen: Disk) -> os.stat_result:
        """The file in place right now, if it is still the one the plan looked at; else the step is left."""
        try:
            info = os.lstat(target)
        except OSError:
            raise _Left("changed") from None
        if not _as_seen(info, seen):
            raise _Left("changed")
        return info

    def _held_name(self, local: str) -> Path:
        held.ensure_held_local(self.root)
        name = held.incoming_dir(self.root, held.INCOMING_STORAGE) / local
        # One folder at a time, never through a link: what is put aside must stay inside the holding folder.
        folders = f"{held.INCOMING_STORAGE}/{Path(local).parent.as_posix()}"
        noreplace.make_folders(held.held_dir(self.root), folders)
        n, free = 1, name
        while os.path.lexists(free):
            n += 1
            free = name.with_name(f"{name.name}.{n}.lrheld")
        return free

    def _hold_settings_of_absent_photos(self) -> None:
        """Joining another library: the settings files this device kept for photos it showed from previews
        belong to the library it left. Sent on, they would land on whatever photo of the new library has the same
        path, so they go to the holding folder instead (30 days, like everything a sync sets aside). A settings
        file whose photo is here stays with it."""
        for current, dirs, files in fsutil.walk(self.root):
            here = Path(current)
            dirs[:] = [d for d in dirs if d == legacy.SIDECAR_DIR or not d.startswith(".")]
            if here.name != legacy.SIDECAR_DIR or here == self.root:
                continue
            dirs[:] = []
            for name in files:
                if not name.endswith(".json") or name.startswith("."):
                    continue
                if os.path.lexists(here.parent / name[: -len(".json")]):
                    continue
                local = (here / name).relative_to(self.root).as_posix()
                fsutil.rename(here / name, self._held_name(local))

    def _hold(self, path: str, target: Path, seen: Disk) -> None:
        """Move this device's file into the holding folder: the file the plan looked at (``seen``), checked
        right before, and what arrived there checked again. Another file that got in between goes back."""
        with self._no_save(path):
            before = self._look_again(target, seen)
            kept = self._held_name(self._local_of(path))
            fsutil.rename(target, kept)
            if not _same_file(kept, before, by_identity=False):
                noreplace.move_new(kept, target)  # (a name taken again meanwhile: it stays held, nothing is lost)
                raise _Left("changed")

    def _fetch(self, path: str, version: Record) -> tuple[Path, int, bytes | None]:
        """Bring the recorded version down under a temporary name next to its place. It gets no real name
        unless it is whole and has the recorded fingerprint."""
        temp, seq, inline = self._fetch_start(path, version)
        try:
            content = self._fetch_bytes(path, temp, version, inline, self._moved)
        except BaseException:
            _unlink(temp)
            self.state.done(seq)
            raise
        return temp, seq, content

    def _fetch_start(self, path: str, version: Record) -> tuple[Path, int, bytes | None]:
        """The temporary name, noted in the journal first (a killed sync removes it next time)."""
        target = self._target(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}")
        seq = self.state.note("temp", path, {"temp": temp.relative_to(self.root).as_posix()})
        return temp, seq, self._inline_of(path, version)

    def _fetch_bytes(self, path: str, temp: Path, version: Record, inline: bytes | None, progress) -> bytes | None:
        """Write the version into ``temp`` and check it. Touches only ``temp`` and the storage, so a worker may
        do it. Returns a settings file's content."""
        digest, size = hashlib.sha256(), 0
        kept = []
        with open(temp, "xb") as out:
            pieces = [inline] if inline is not None else self._read_version(path, version)
            for piece in pieces:
                size += len(piece)
                if size > version.size:
                    break
                digest.update(piece)
                out.write(piece)
                progress(size)
                if is_settings(path):
                    kept.append(piece)
            out.flush()
            os.fsync(out.fileno())
        if size != version.size or digest.hexdigest() != version.hash:
            raise _Left("the storage's copy is not the recorded version")
        if version.mtime is not None:
            when = int(version.mtime * 1_000_000_000)
            os.utime(temp, ns=(when, when))
        return b"".join(kept) if is_settings(path) and size <= MAX_SETTINGS else None

    def _inline_of(self, path: str, version: Record) -> bytes | None:
        """The version's content when a record carries it (a settings file): its own, or that of another
        current record for the very same content."""
        for other in [version, *self.state.current(path)]:
            if other.kind == FILE and other.hash == version.hash and other.inline is not None:
                return other.inline.encode("utf-8")
        return None

    def _read_version(self, path: str, version: Record):
        """The storage's file at ``path``, piece by piece. ``NotFound`` when the path is empty although the
        records name a file: another device is replacing or removing it right now (its record follows), or
        was lost halfway. Either way this device waits; it never takes that for a deletion. Putting such a
        file back from the storage's holding folder is "Check storage"'s job, not a sync's: done here, it
        could undo a removal that is just being made.
        """
        return self.eng.read(path)

    def _place(self, temp: Path, target: Path) -> None:
        """Give a finished file its real name, never over an existing one."""
        try:
            os.link(temp, target)
        except FileExistsError:
            raise _Left("a file appeared there") from None
        except OSError as exc:
            if not _no_hard_links(exc) or os.path.lexists(target):
                raise _Left("a file appeared there") from None
            if not noreplace.move_new(temp, target):
                raise _Left("a file appeared there")
            return
        _unlink(temp)

    def _swap(self, path: str, temp: Path, target: Path, content_hash: str, seen: Disk) -> None:
        """Put a finished file in the place of the current one; the current one goes to the holding folder
        first.

        The file in place must be the one the plan looked at (``seen``) at the very last moment, and what was
        put into the holding folder must be that same file: a save that got in between (the app's own, or
        another program's) is never replaced. The step is left then, and the next sync plans with the new file.
        A settings file is replaced while the app's own saves wait (``_no_save``)."""
        with self._no_save(path):
            previous = seen.hash or self._read_disk(seen).hash
            self._look_again(target, seen)
            kept = self._held_name(self._local_of(path))
            # Move the old name away even on drives with hard links. Linking it and then replacing
            # the live name would overwrite a save that landed after the last identity check.
            data = {
                "temp": temp.relative_to(self.root).as_posix(),
                "held": kept.relative_to(self.root).as_posix(),
                "local": target.relative_to(self.root).as_posix(),
                "hash": content_hash,
                "previous": previous,
            }
            seq = self.state.note("place", path, data)
            try:
                fsutil.rename(target, kept)
            except OSError:
                self.state.done(seq)
                raise
            try:
                if not _matches_hash(kept, previous):
                    raise _Left("changed")
                self._place(temp, target)
            except (_Left, OSError):
                self.state.invalidate_fingerprint(path)
                # Restore before the batch is sealed. A newer save keeps the name and the old file stays held.
                if not os.path.lexists(target):
                    noreplace.move_new(kept, target)
                self.state.done(seq)
                raise
            self.state.done(seq)

    def _finish_noted(self) -> None:
        """Finish the local steps a killed sync left half done. The placements first: the note of a download's
        temporary file is older than the note of its placement, and must not remove the file the placement
        is about to give its name."""
        noted = self.state.noted()
        for seq, action, path, data in sorted(noted, key=lambda note: (note[1] != "place", note[0])):
            temp = self.root / data["temp"]
            if action == "place":
                target, kept = self.root / data["local"], self.root / data["held"]
                if not os.path.lexists(target):
                    # A crash can land before the moved file was checked. Older notes have no previous hash.
                    expected = "previous" not in data or _matches_hash(kept, data["previous"])
                    if expected and _matches_hash(temp, data["hash"]):
                        noreplace.move_new(temp, target)
                    elif os.path.lexists(kept):
                        noreplace.move_new(kept, target)  # back to how it was; the next plan brings the new one again
                    else:
                        # Neither is where it was left (the holding folder was sealed or emptied meanwhile).
                        # The place is empty because of this sync, not because the owner deleted the photo:
                        # forgotten, it is compared with the storage anew and comes down again.
                        self.state.drop_base(path)
            if temp.name.endswith(neversync.PART_SUFFIX):
                _unlink(temp)
            self.state.done(seq)

    def _base_of(self, path: str, target: Path, entry: str, content_hash: str, content: bytes | None) -> Base:
        info = os.lstat(target)
        local = target.relative_to(self.root).as_posix()
        return Base(
            path, FILE, entry, content_hash, info.st_size, info.st_size, info.st_mtime_ns,
            scan.is_racy(info.st_mtime_ns, self._now_ns()), "" if local == path else local, content,
            scan.change_time(info),
        )  # fmt: skip

    def _refresh_disk(self, path: str, target: Path, content_hash: str) -> None:
        info = os.lstat(target)
        local = target.relative_to(self.root).as_posix()
        self.state.add_found(
            scan.Found(path, False, info.st_size, info.st_mtime_ns, local, scan.change_time(info)), content_hash
        )

    # -- bringing down ----------------------------------------------------------------------------

    def _version_in_place(self, path: str) -> Record:
        """The storage's version of ``path`` to bring down: the agreed one, or among several the one that is
        in place there."""
        remote = self.state.current(path)
        one = rec.agreed(remote)
        if one is not None:
            return one
        # Several versions. What this device has may be one of them: then "theirs" is the others.
        disk = self.state.disk(path)

        def mine(version: Record) -> bool:
            if version.kind == GONE:
                return disk is None
            return (
                version.kind == FILE and disk is not None and not disk.is_dir
                and disk.hash == version.hash and disk.size == version.size
            )  # fmt: skip

        others = [version for version in remote if not mine(version)]
        if others and len(others) < len(remote):
            one = rec.agreed(others)
            if one is not None:
                return one
        # Else the one that is in place on the storage: by its stamp, or by its content.
        there = self.eng.stat(path)
        if there is None:
            for version in remote:
                if version.kind == GONE:
                    return version
            raise _Left("missing on the storage")
        for version in remote:
            if version.kind == FILE and version.stamp == there.stamp:
                return version
        found = self._look_at_storage(path)
        for version in remote:
            if version.kind == FILE and found is not None and version.hash == found[1]:
                return version
        raise _Left("the storage's version is not known yet")

    def _do_bring(self, path: str, _other: str) -> None:
        state = self.state
        remote = state.current(path)
        version = self._version_in_place(path)
        if version.kind == GONE:  # the answer was "theirs", and theirs is "deleted"
            if rec.agreed(remote) is None:
                # Several versions were current: "deleted" stays, for every device. The storage first (a
                # file that is in place there goes to its holding folder), then this device's own file.
                expected = self._known_stamp(path, remote)
                if expected is not None:
                    self.eng.remove(path, expected)
                gone = {"path": path, "kind": GONE, "at": self.clock(), "prev": [r.id for r in remote]}
                state.queue(gone, state.base(path), agree=False)
            if state.disk(path) is not None:
                self._do_remove_here(path, "")
            else:
                state.drop_base(path)
            state.close_question(CONFLICT, path)
            return
        if version.kind != FILE:
            raise _Left("kind")
        move, finish = self._bring_parts(path, remote, version)
        finish(lambda: move(self._moved))

    def _bring_ready(self, path: str):
        """For ``_carry_out_together``: the download split in two, or None when it was done whole here."""
        version = self._version_in_place(path)
        if version.kind != FILE:
            self._do_bring(path, "")
            return None
        return self._bring_parts(path, self.state.current(path), version)

    def _bring_parts(self, path: str, remote: list[Record], version: Record):
        """Get the download ready (here: checks, the journal note, the temporary name); ``move(progress)``
        fills the temporary file; ``finish(get)`` gives it its real name and writes it down."""
        state = self.state
        target = self._target(path)
        exists = state.disk(path) is not None
        if exists:
            self._still(path)
        elif os.path.lexists(target) or state.disk_with_fold(path):
            raise _Left("a file with that name, or one that differs only by case, is in the way")
        temp, seq, inline = self._fetch_start(path, version)

        def move(progress):
            return self._fetch_bytes(path, temp, version, inline, progress)

        def finish(get) -> None:
            try:
                content = get()
                if exists:
                    seen, _target = self._still(path)
                    self._swap(path, temp, target, version.hash, seen)
                else:
                    self._place(temp, target)
            except BaseException:
                _unlink(temp)
                state.done(seq)
                raise
            with state:
                state.done(seq)
                state.set_base(self._base_of(path, target, version.id, version.hash, content))
                self._refresh_disk(path, target, version.hash)
            self.summary.downloaded += 1
            self.summary.changed_here.append(path)
            if rec.agreed(remote) is None:  # several versions were current: say which one stays, for every device
                fields = _file_fields(path, version.hash, version.size, version.mtime, version.stamp, remote, self.clock())
                if version.inline is not None:
                    fields["inline"] = version.inline
                state.queue(fields, state.base(path))
            state.close_question(CONFLICT, path)

        return move, finish

    def _do_remove_here(self, path: str, photo: str) -> None:
        """``photo``: for a settings file that goes with its photo; it waits while the photo is still here."""
        if photo and self._here_now(photo):
            raise _Left("its photo is still here")
        disk, target = self._still(path)
        self._hold(path, target, disk)
        with self.state:
            self.state.drop_base(path)
            self.state.drop_disk(path)
        self.summary.removed_here += 1
        self.summary.changed_here.append(path)

    def _do_move_down(self, old: str, new: str) -> None:
        state = self.state
        version = rec.agreed(state.current(new))
        _disk, source = self._still(old)
        target = self._target(new)
        if self._is_here(new) or any(other != old for other in state.disk_with_fold(new)):
            raise _Left("a file with that name is in the way")
        target.parent.mkdir(parents=True, exist_ok=True)
        base = state.base(old)
        if os.path.lexists(target):
            # Only the spelling of the name changes ("Photo.jpg" to "photo.jpg") and this file system takes
            # both for one name: the new name already leads to the file itself. One rename, nothing in its way.
            if not os.path.samestat(os.lstat(source), os.lstat(target)):
                raise _Left("a file with that name is in the way")
            fsutil.rename(source, target)
        else:
            _rename_free(source, target)
        with state:
            state.drop_base(old)
            state.drop_disk(old)
            state.set_base(self._base_of(new, target, version.id, base.hash, base.content))
            self._refresh_disk(new, target, base.hash)
        self.summary.moved += 1
        self.summary.changed_here += [old, new]

    def _do_folder_down(self, path: str, _other: str) -> None:
        version = rec.agreed(self.state.current(path))
        target = self._target(path)
        if os.path.lexists(target) and not target.is_dir():
            raise _Left("a file with that name is in the way")
        target.mkdir(parents=True, exist_ok=True)
        local = target.relative_to(self.root).as_posix()
        with self.state:
            self.state.set_base(Base(path, FOLDER, version.id, local="" if local == path else local))
            # known to be here without another walk, so it does not count as a change that waits
            self.state.add_found(scan.Found(path, True, 0, 0, local), None)

    def _do_folder_gone_down(self, path: str, other: str) -> None:
        """A folder deleted elsewhere goes here only once it is empty. What the system itself dropped into
        it (``.DS_Store``, ``Thumbs.db``) does not keep it: those files go to the holding folder."""
        target = self._target(path)
        if other and noreplace.respell_folder(target, self._target(other)):
            self.state.drop_base(path)
            self.state.drop_disk(path)
            return
        try:
            fsutil.remove_dir(target)
        except OSError:
            if not self._hold_junk(target):
                return  # it still holds something: it stays, and is looked at again next time
            try:
                fsutil.remove_dir(target)
            except OSError:
                return
        self.state.drop_base(path)
        self.state.drop_disk(path)

    def _hold_junk(self, folder: Path) -> bool:
        """Move the system's own files out of ``folder`` into the holding folder, when it holds nothing but
        those. False (and nothing moved) when anything else is in it, or it cannot be read."""
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return False
        if not entries or not all(e.is_file(follow_symlinks=False) and neversync.is_junk(e.name) for e in entries):
            return False
        for entry in entries:
            fsutil.rename(entry.path, self._held_name(Path(entry.path).relative_to(self.root).as_posix()))
        return True

    def _do_agree(self, path: str, _other: str) -> None:
        """Both sides already have the same: only remember it."""
        state = self.state
        disk, one = state.disk(path), rec.agreed(state.current(path))
        if disk is None or one is None or one.kind == GONE:
            state.drop_base(path)
        elif disk.is_dir:
            state.set_base(Base(path, FOLDER, one.id, local="" if disk.local == path else disk.local))
        else:
            _disk, target = self._still(path)
            content = one.inline.encode("utf-8") if one.inline is not None else None
            if content is None and is_settings(path) and disk.size <= MAX_SETTINGS:
                content = _read_small(target, disk)
            state.set_base(self._base_of(path, target, one.id, one.hash, content))

    # -- sending up -------------------------------------------------------------------------------

    def _known_stamp(self, path: str, remote: list[Record]) -> Stamp | None:
        """The stamp of the file that is at ``path`` on the storage now, when it is a version this device
        knows; None when nothing is there. A file that is no known version raises ``_Foreign``.

        A version is known by the stamp in its record, or else by its content: a file that was put back from
        the holding folder, or copied by the storage, has the same content under another stamp.
        """
        there = self.eng.stat(path)
        if there is None:
            return None
        if there.is_dir:
            raise _Left("kind")
        files = [version for version in remote if version.kind == FILE]
        if any(version.stamp == there.stamp for version in files):
            return there.stamp
        found = self._look_at_storage(path)
        if found is None:
            raise ChangedMeanwhile(f"'{path}' changed while it was looked at.")
        stamp, content_hash = found
        if any(version.hash == content_hash for version in files):
            return stamp
        raise _Foreign(stamp, content_hash)

    def _look_at_storage(self, path: str, *, stoppable: bool = False) -> tuple[Stamp, str] | None:
        """The stamp and fingerprint of the file that is at ``path`` on the storage, read just now; None when
        nothing is there or it changed while it was read. ``stoppable``: the owner's Stop ends the read (only
        where nothing was changed yet that this look has to confirm)."""
        there = self.eng.stat(path)
        if there is None or there.is_dir:
            return None
        digest = hashlib.sha256()
        for piece in self.eng.read(path):
            if stoppable:
                self._check_cancel()
            digest.update(piece)
        again = self.eng.stat(path)
        if again is None or again.stamp != there.stamp:
            return None
        return there.stamp, digest.hexdigest()

    def _do_send(self, path: str, _other: str) -> None:
        """Put this device's file on the storage, in place of the versions that are current there."""
        try:
            self._send(path, True)
        except _BadResume:
            self._send(path, False)

    # -- continuing an upload ---------------------------------------------------------------------
    #
    # A large file whose upload was interrupted (the connection dropped, the app was closed) continues from the
    # bytes the storage still has. Those bytes are only as good as the promise that they came from this very
    # content, so:
    #   * the name the storage keeps them under is made from this device, the file's fingerprint and its date:
    #     another content, or the same file saved again, never continues an older upload;
    #   * that name changes for every file of this device once any upload ended because the file changed while
    #     it was read;
    #   * an upload that was continued is read back from the storage and compared before it counts. One that
    #     is not the file goes to the holding folder and the file is sent again from its start.

    def _resume_key(self, content_hash: str, mtime_ns: int) -> str:
        salt = self.state.get("resume_salt", "0")
        return hashlib.sha256(f"{self.state.device}\n{content_hash}\n{mtime_ns}\n{salt}".encode()).hexdigest()

    def _distrust_uploads(self) -> None:
        """No unfinished upload of this device is continued from here on."""
        self.state.put("resume_salt", str(int(self.state.get("resume_salt", "0") or 0) + 1))

    def _put(
        self, path: str, source: scan.Reader, size: int, expected: Stamp | None, key: str | None, progress=None
    ) -> Stamp:
        """Upload the file (new, or in place of the version with the stamp ``expected``). Without ``key`` it
        only writes to the storage, so a worker may do it (``_send_parts``)."""
        progress = progress or self._moved
        offset = 0
        try:
            if key is not None:
                offset = self.eng.resume_offset(key, path, size)
                if offset:
                    source.skip(offset)
            if expected is None:
                stamp = self.eng.add(path, source, size, resume_key=key, progress=progress)
            else:
                stamp = self.eng.replace(path, source, size, expected, resume_key=key, progress=progress)
        except Busy:
            if key is not None:
                self._distrust_uploads()  # what the storage kept of this upload may hold the changed bytes
            raise
        if not offset:
            return stamp
        found = self._look_at_storage(path)
        if found is None:
            raise ChangedMeanwhile(f"'{path}' changed while it was looked at.")
        if found[1] == source.hash and found[0].size == size:
            return found[0]
        self._distrust_uploads()
        try:
            self.eng.remove(path, found[0])  # not the file: out of the way, into the holding folder
        except (ChangedMeanwhile, NotFound):
            raise ChangedMeanwhile(f"'{path}' changed while it was looked at.") from None
        raise _BadResume()

    def _send(self, path: str, resume: bool) -> None:
        parts = self._send_parts(path, resume)
        if parts is not None:
            move, finish = parts
            finish(lambda: move(self._moved))

    def _send_ready(self, path: str):
        """For ``_carry_out_together``: the upload split in two, or None when it was done whole here (one that
        may continue an interrupted upload: that needs the database while it moves)."""
        disk = self.state.disk(path)
        if (
            disk is not None
            and not (is_settings(path) and disk.size <= MAX_SETTINGS)
            and disk.size >= self.resume_from
            and self.eng.abilities.resumes_uploads
        ):
            self._do_send(path, "")
            return None
        return self._send_parts(path, False)

    def _send_parts(self, path: str, resume: bool):
        """Get the upload ready (here), and return ``(move, finish)``: ``move(progress)`` only writes to the
        storage; ``finish(get)`` writes down what ``get()`` (move's result) says. None when nothing has to move."""
        state = self.state
        remote = state.current(path)
        disk, target = self._still(path)
        settings = is_settings(path) and disk.size <= MAX_SETTINGS
        content: bytes | None = None
        key: str | None = None
        if settings:
            content = _read_small(target, disk)
            source, known_hash = io.BytesIO(content), rec.content_hash(content)
            if disk.hash is not None and disk.hash != known_hash:
                raise _Left("changed")
        else:
            if resume and disk.hash is None and disk.size >= self.resume_from and self.eng.abilities.resumes_uploads:
                disk = self._read_disk(disk)  # the fingerprint first: it names the upload that can be continued
            source, known_hash = scan.Reader(target, expect=disk.hash or ""), disk.hash
            if source.size != disk.size or source.mtime_ns != disk.mtime_ns:
                source.close()
                raise _Left("changed")
            if resume and known_hash and disk.size >= self.resume_from and self.eng.abilities.resumes_uploads:
                key = self._resume_key(known_hash, disk.mtime_ns)

        def finish(get) -> None:
            try:
                stamp, content_hash = get()
            finally:
                if not settings:
                    source.close()
            fields = _file_fields(path, content_hash, disk.size, disk.mtime_ns / 1e9, stamp, remote, self.clock())
            kept = content
            if kept is not None:
                try:
                    fields["inline"] = kept.decode("utf-8")
                except UnicodeDecodeError:
                    kept = None
            base = Base(
                path, FILE, "", content_hash, disk.size, disk.size, disk.mtime_ns,
                scan.is_racy(disk.mtime_ns, self._now_ns()), "" if disk.local == path else disk.local, kept,
                disk.ctime_ns,
            )  # fmt: skip
            with state:
                state.queue(fields, base)
                state.set_disk_hash(path, content_hash)
                state.close_question(CONFLICT, path)
            self.summary.uploaded += 1

        try:
            expected = self._known_stamp(path, remote)
        except _Foreign as there:
            # A file nobody wrote a record for. Perhaps it is this very file (an earlier sync of this
            # device put it and was killed before it could write that down).
            try:
                if known_hash is None:
                    known_hash = scan.fingerprint(target)[0]
                if there.hash != known_hash:
                    # Another file. Record it as it is: the next sync then sees two versions of this path
                    # and asks which one stays. Nothing is written over.
                    state.queue(_file_fields(path, there.hash, there.stamp.size, None, there.stamp, remote, self.clock()), None)
                    raise
            except BaseException:
                if not settings:
                    source.close()
                raise
            finish(lambda: (there.stamp, known_hash))
            return None
        except BaseException:
            if not settings:
                source.close()
            raise

        def move(progress):
            if settings:
                self._look_again(target, disk)  # the storage lookup may have taken a while
                if expected is None:
                    return self.eng.add(path, source, disk.size), known_hash
                return self.eng.replace(path, source, disk.size, expected), known_hash
            stamp = self._put(path, source, disk.size, expected, key, progress)
            if not source.hash:
                source.read(0)  # an empty file: the storage had nothing to ask for, so nothing finished it
            if not source.hash:
                raise Busy("the file was not read to its end")
            return stamp, source.hash

        return move, finish

    def _do_keep_mine(self, path: str, _other: str) -> None:
        """The owner chose this device's version: it replaces every version on the storage."""
        if self.state.disk(path) is None:
            self._do_remove_there(path, "")  # this device's version is "deleted"
        else:
            self._do_send(path, "")

    def _do_remove_there(self, path: str, photo: str) -> None:
        """``photo``: for a settings file that goes with its photo; it waits while the photo is still there."""
        state = self.state
        if state.disk(path) is not None or self._is_here(path):
            raise _Left("changed")
        if photo and self.eng.stat(photo) is not None:
            raise _Left("its photo is still on the storage")
        remote = state.current(path)
        expected = self._known_stamp(path, remote)
        if expected is not None:
            self.eng.remove(path, expected)
        with state:
            state.queue({"path": path, "kind": GONE, "at": self.clock(), "prev": [r.id for r in remote]}, None)
            state.close_question(CONFLICT, path)
        self.summary.removed_there += 1

    def _move_there(self, old: str, new: str, remote_old: list[Record], version: Record) -> tuple[Stamp, str]:
        """Move the storage's file from ``old`` to ``new``. Returns the stamp and the fingerprint of what is
        at the new place afterwards, which is what gets written down, whatever was expected."""
        expected = self._known_stamp(old, remote_old)
        if expected is None:
            # Not at its old place any more. An earlier sync of this device may have moved it and been killed
            # before it could write that down: then the very same content is at the new place.
            found = self._look_at_storage(new)
            if found is None or found[1] != version.hash:
                raise ChangedMeanwhile(f"'{old}' is not on the storage.")
            return found
        self.eng.relocate(old, new, expected)
        there = self.eng.stat(new)
        if there is None or there.is_dir:
            raise ChangedMeanwhile(f"'{new}' changed while it was moved.")
        if not self.eng.abilities.one_step_move or there.stamp == expected:
            return there.stamp, version.hash  # copied: the step made sure of it; renamed: the very same file
        # A renamed file that carries another stamp. Either this storage stamps a moved file anew, or another
        # device replaced the file between this device's look and the move. Reading it tells.
        found = self._look_at_storage(new)
        if found is None:
            raise ChangedMeanwhile(f"'{new}' changed while it was moved.")
        return found

    def _moved_fields(self, old: str, new: str, version: Record, stamp: Stamp, content_hash: str, remote_new) -> dict:
        if content_hash == version.hash:
            fields = _file_fields(new, version.hash, version.size, version.mtime, stamp, remote_new, self.clock())
            if version.inline is not None:
                fields["inline"] = version.inline
        else:  # not the version that was expected: written down as what it is
            fields = _file_fields(new, content_hash, stamp.size, None, stamp, remote_new, self.clock())
        fields["from"] = old
        return fields

    def _do_move_up(self, old: str, new: str) -> None:
        state = self.state
        disk, _target = self._still(new)
        base, remote_old, remote_new = state.base(old), state.current(old), state.current(new)
        version = rec.agreed(remote_old)
        if self._is_here(old):
            raise _Left("changed")
        stamp, content_hash = self._move_there(old, new, remote_old, version)
        fields = self._moved_fields(old, new, version, stamp, content_hash, remote_new)
        # Was the file edited on another device meanwhile? Then the storage's file at the new place is that
        # edit, not this device's file: ``base`` keeps saying what this device has, so the plan that follows
        # sees a change on the storage and brings the edit down to the new place.
        same = content_hash == base.hash
        moved = Base(
            new, FILE, "" if same else base.entry, base.hash, base.size, disk.size, disk.mtime_ns,
            scan.is_racy(disk.mtime_ns, self._now_ns()), "" if disk.local == new else disk.local, base.content,
            disk.ctime_ns,
        )  # fmt: skip
        with state:
            state.queue({"path": old, "kind": GONE, "at": self.clock(), "prev": [r.id for r in remote_old], "to": new}, None)
            state.queue(fields, moved, agree=same)
            state.set_disk_hash(new, base.hash)
        self.summary.moved += 1
        if not same:
            self._again = True

    def _do_place_mine(self, theirs: str, mine: str) -> None:
        """Moved to two places, and the owner chose this device's: the storage's file moves there."""
        state = self.state
        disk, _target = self._still(mine)
        remote_theirs, remote_mine = state.current(theirs), state.current(mine)
        version = rec.agreed(remote_theirs)
        stamp, content_hash = self._move_there(theirs, mine, remote_theirs, version)
        fields = self._moved_fields(theirs, mine, version, stamp, content_hash, remote_mine)
        same = content_hash == version.hash  # (this device's file is that version: the plan made sure)
        placed = Base(
            mine, FILE, "", version.hash, version.size, disk.size, disk.mtime_ns,
            scan.is_racy(disk.mtime_ns, self._now_ns()), "" if disk.local == mine else disk.local,
            version.inline.encode("utf-8") if version.inline is not None else None, disk.ctime_ns,
        )  # fmt: skip
        with state:
            state.queue({"path": theirs, "kind": GONE, "at": self.clock(), "prev": [r.id for r in remote_theirs], "to": mine}, None)
            state.queue(fields, placed, agree=same)
            state.set_disk_hash(mine, version.hash)
        self.summary.moved += 1
        if not same:
            self._again = True

    def _do_place_theirs(self, mine: str, theirs: str) -> None:
        """Moved to two places, and the owner chose the other device's: this device's file is renamed."""
        state = self.state
        version = rec.agreed(state.current(theirs))
        disk, source = self._still(mine)
        target = self._target(theirs)
        if os.path.lexists(target) or state.disk_with_fold(theirs):
            raise _Left("a file with that name is in the way")
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename_free(source, target)
        content = version.inline.encode("utf-8") if version.inline is not None else None
        with state:
            state.drop_disk(mine)
            state.set_base(self._base_of(theirs, target, version.id, version.hash, content))
            self._refresh_disk(theirs, target, version.hash)
        self.summary.moved += 1
        self.summary.changed_here += [mine, theirs]

    def _do_folder_up(self, path: str, _other: str) -> None:
        state = self.state
        disk = state.disk(path)
        if disk is None or not disk.is_dir:
            raise _Left("changed")
        self.eng.make_folder(path)
        fields = {"path": path, "kind": FOLDER, "at": self.clock(), "prev": [r.id for r in state.current(path)]}
        state.queue(fields, Base(path, FOLDER, "", local="" if disk.local == path else disk.local))

    def _do_folder_gone_up(self, path: str, other: str) -> None:
        state = self.state
        if state.disk(path) is not None:
            raise _Left("changed")
        if not other or not self.eng.respell_folder(path, other):
            try:
                self.eng.remove_folder(path)  # only if it is empty there; what it still holds has its own records
            except StorageError:
                pass
        state.queue({"path": path, "kind": GONE, "at": self.clock(), "prev": [r.id for r in state.current(path)]}, None)

    # -- a settings file changed on both sides ----------------------------------------------------

    def _do_combine(self, path: str, _other: str) -> None:
        state = self.state
        base, disk, remote = state.base(path), state.disk(path), state.current(path)
        mine: bytes | None = None
        target = self._target(path)
        if disk is not None:
            _disk, target = self._still(path)
            if disk.size > MAX_SETTINGS:
                raise _Left("too large to combine")
            mine = _read_small(target, disk)
        theirs: list[bytes | None] = []
        for version in remote:
            if version.kind == GONE:
                theirs.append(None)
            elif (inline := self._inline_of(path, version)) is not None:
                theirs.append(inline)
            elif version.size <= MAX_SETTINGS:
                data = b"".join(self._read_version(path, version))
                if rec.content_hash(data) != version.hash:
                    raise _Left("the storage's version is not known yet")
                theirs.append(data)
            else:
                raise _Left("too large to combine")
        # The answer counts for the two contents it was given for: this device's file as it is now and the
        # storage's current versions. A newer edit on either side is shown first.
        seen = hashlib.sha256(
            f"{rec.content_hash(mine) if mine is not None else '-'}\0{','.join(sorted(r.id for r in remote))}".encode()
        ).hexdigest()
        answer = self._answer(SETTINGS, path, seen)
        answers = json.loads(answer) if answer else {}
        result = mine
        for other in theirs:
            combined = merge.merge(base.content if base is not None else None, result, other, answers)
            if combined.clashes:
                data = {"parts": [c.part for c in combined.clashes], "names": [list(c.names) for c in combined.clashes]}
                state.ask(SETTINGS, path, {**data, "seen": seen}, self.clock())
                return
            result = combined.content
        state.close_question(SETTINGS, path)
        # 1. This device's file becomes the combined one.
        if result != mine:
            if result is None:
                self._hold(path, target, disk)
                state.drop_disk(path)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(f"{target.name}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}")
                seq = state.note("temp", path, {"temp": temp.relative_to(self.root).as_posix()})
                try:
                    with open(temp, "xb") as out:
                        out.write(result)
                        out.flush()
                        os.fsync(out.fileno())
                    if mine is None:
                        self._place(temp, target)
                    else:
                        self._swap(path, temp, target, rec.content_hash(result), disk)
                except BaseException:
                    _unlink(temp)
                    state.done(seq)
                    raise
                state.done(seq)
                self._refresh_disk(path, target, rec.content_hash(result))
            self.summary.changed_here.append(path)
        self.summary.combined += 1
        # 2. The storage gets it too, unless it already has exactly that.
        one = rec.agreed(remote)
        if one is not None and (
            (result is None and one.kind == GONE) or (result is not None and one.kind == FILE and one.hash == rec.content_hash(result))
        ):
            self._do_agree(path, "")
        elif result is None:
            self._do_remove_there(path, "")
            self.summary.removed_there -= 1
        else:
            self._do_send(path, "")
            self.summary.uploaded -= 1

    # ------------------------------------------------------------------------------------------
    # The end of a sync
    # ------------------------------------------------------------------------------------------
    # ------------------------------------------------------------------------------------------
    # Previews (#23)
    # ------------------------------------------------------------------------------------------
    def _previews_wanted(self) -> bool:
        """Whether any device of this library keeps previews: until one does, none are made."""
        if self.previews_dir is not None:
            return True
        if self.make_preview is None:
            return False
        for entry in self.eng.list(layout.DEVICES, recursive=True):
            if entry.is_dir or not entry.path.endswith("/device.json"):
                continue
            try:
                about = json.loads(self.eng.get(entry.path).decode("utf-8"))
            except (NotFound, ValueError, UnicodeDecodeError):
                continue
            if isinstance(about, dict) and about.get("previews") is True:
                return True
        return False

    def _photos(self) -> dict[str, list[str]]:
        """Fingerprint -> library paths, for every photo the records name (settings files and other files have
        no preview)."""
        photos: dict[str, list[str]] = {}
        for path, content in self.state.remote_files():
            if is_settings(path) or not is_image(Path(path)) or not layout.is_hash(content):
                continue
            photos.setdefault(content, []).append(path)
        return photos

    def _backfill_viewer(self) -> None:
        """Publish missing browsing copies independently of legacy preview device declarations.

        Manual sync checks the storage again even if no record changed. Idle background
        polls can skip the inventory after a completed pass over these same records.
        """
        checkpoint = layout.DISPLAYS
        cursors = json.dumps(self.state.cursors(), sort_keys=True)
        if not self.refresh_viewer and self.state.get(checkpoint) == cursors:
            return
        self.state.put(checkpoint, None)
        photos = self._photos()
        if not photos:
            return
        from ..library import is_raw

        folders = [layout.THUMBS, layout.DISPLAYS]
        if any(is_raw(Path(path)) for paths in photos.values() for path in paths):
            folders.append(layout.PREVIEWS)
        # Only desktop publishing uses this inventory. Never use it to remove files or
        # decide whether a library original is safe. Manual sync still repairs lost copies.
        available: set[str] = set()
        self._cached_folders: set[str] = set()
        # A batch timestamp has only second precision. Use a separate id so two
        # manual syncs in the same second cannot share an incomplete repair pass.
        self._inventory_id = self.state.get("inventory_id") or secrets.token_hex(8)
        self.state.put("inventory_id", self._inventory_id)
        inventory = {}
        for folder in folders:
            names, checked = self._viewer_inventory(folder)
            inventory[folder] = (names, checked)
            available.update(names)

        if self.preview_workers > 1 or (self.preview_uploads or self.transfers) > 1:
            failed = self._backfill_together(photos, available)
        else:
            failed = self._backfill_one_at_a_time(photos, available)
        # Include successful uploads and copies confirmed on another device. Do not
        # extend the lifetime of an older listing when adding individual names.
        for folder, (names, checked) in inventory.items():
            current = {name for name in available if name.startswith(folder + "/")}
            if current != names:
                self._save_inventory(folder, current, checked)
        self.state.put("inventory_id", None)
        self.state.put("inventory_partial", None)
        if failed:
            self.summary.notes.append(f"Could not make viewing copies for {failed} items.")
        if self._records_complete and not self.summary.left:
            self.state.put(checkpoint, cursors)

    def _save_inventory(self, folder: str, names: set[str], checked: float) -> None:
        self.state.put("inventory:" + folder, json.dumps([checked, self._inventory_id, sorted(names)]))

    def _viewer_inventory(self, folder: str) -> tuple[set[str], float]:
        """Checkpoint each completed tree. An interrupted listing never replaces a good one."""
        phase = {layout.THUMBS: CHECKING_THUMBS, layout.DISPLAYS: CHECKING_DISPLAYS,
                 layout.PREVIEWS: CHECKING_PREVIEWS}[folder]
        self._report(Progress(phase), now=True)
        self._check_cancel()
        now = self.clock()
        cached = self.state.get("inventory:" + folder)
        if cached:
            checked, batch, names = json.loads(cached)
            resume = batch == self._inventory_id
            if (resume or not self.refresh_viewer) and 0 <= now - checked < held.DAY:
                self._cached_folders.add(folder)
                return set(names), checked
        if self.parallel_inventory:
            found, checked = self._list_viewer_shards(folder, phase, now)
            with self.state:
                self._save_inventory(folder, found, checked)
                self.state.put("inventory_partial", None)
            return found, checked
        found = set()
        for entry in self.eng.list(folder, recursive=True):
            self._check_cancel()
            if not entry.is_dir and entry.size > 0:
                found.add(entry.path)
                self._report(Progress(phase, len(found)))
        self._save_inventory(folder, found, now)
        return found, now

    def _list_viewer_shards(self, folder: str, phase: str, now: float) -> tuple[set[str], float]:
        """SFTP has a channel pool. List hash folders concurrently, keeping SQLite
        and progress on the owner thread. Only two hex digits are valid here."""
        completed: set[str] = set()
        found: set[str] = set()
        checked = now
        partial = self.state.get("inventory_partial")
        if partial:
            token, tree, started, paths, names = json.loads(partial)
            if token == self._inventory_id and tree == folder and 0 <= now - started < held.DAY:
                completed.update(paths)
                found.update(names)
                checked = started
                self._report(Progress(phase, len(found)), now=True)
        pending = deque()
        for entry in self.eng.list(folder):
            self._check_cancel()
            prefix = entry.path.rsplit("/", 1)[-1]
            if entry.is_dir and len(prefix) == 2 and all(c in "0123456789abcdef" for c in prefix):
                if entry.path not in completed:
                    pending.append(entry.path)

        def fetch(path: str) -> tuple[str, set[str]]:
            return path, {e.path for e in self.eng.list(path) if not e.is_dir and e.size > 0}

        running = set()
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="storage-inventory") as pool:
            while pending or running:
                self._check_cancel()
                while pending and len(running) < 4:
                    running.add(pool.submit(fetch, pending.popleft()))
                ready, running = wait(running, return_when=FIRST_COMPLETED)
                for future in ready:
                    path, names = future.result()
                    completed.add(path)
                    found.update(names)
                    self._report(Progress(phase, len(found)))
                    # At most eight checkpoints per tree. A directory only counts
                    # after a complete listing, even when other workers fail.
                    if len(completed) % 32 == 0:
                        snapshot = [self._inventory_id, folder, checked, sorted(completed), sorted(found)]
                        self.state.put("inventory_partial", json.dumps(snapshot))
        return found, checked

    def _viewer_job(self, path: str, content: str, available: set[str]) -> tuple[Path, bytes | None, tuple[str, ...]] | None:
        """What the photo at ``path`` still needs: ``(original, settings, the names it should have)``, or None
        when every one is on the storage already or the file is not this content here. ``_Left``: not now."""
        from . import derivatives

        disk, source = self._still(path)
        if disk.hash != content or fsutil.is_link(source):
            return None
        data = self._viewer_settings(path)
        wanted = derivatives.names(source, content, data)
        # A cached miss may already have been published by a different desktop.
        for name in wanted:
            if name not in available and name.rsplit("/", 2)[0] in self._cached_folders:
                if self._viewer_there(name):
                    available.add(name)
        if all(name in available for name in wanted):
            return None
        return source, data, wanted

    @staticmethod
    def _render_viewer(source: Path, content: str, data: bytes | None, have: frozenset[str]) -> dict[str, bytes] | None:
        """Render the missing copies (no database, no storage: a worker may do this). None when the original no
        longer has the fingerprint it was rendered for. What ``derivatives.generate`` raises comes out as it is."""
        from . import derivatives

        files = derivatives.generate(source, content, data, have)
        return files if _matches_hash(source, content) else None

    def _viewer_still(self, path: str, data: bytes | None) -> None:
        """Right before one copy goes up: the original and its edits are still the ones it was rendered from."""
        self._still(path)
        if data != self._viewer_settings(path):
            raise _Left("changed")

    def _viewer_there(self, name: str) -> bool:
        """After a refused create-only upload: whether a usable copy is there (another device made it). An empty
        or odd object stays as it is: never written over, even then."""
        entry = self.eng.stat(name)
        return entry is not None and not entry.is_dir and bool(entry.size)

    def _viewer_made(self, name: str, wanted: tuple[str, ...]) -> None:
        if name == wanted[0]:
            self.summary.thumbs_made += 1
        elif name == wanted[1]:
            self.summary.displays_made += 1
        else:
            self.summary.previews_made += 1

    def _backfill_one_at_a_time(self, photos: dict[str, list[str]], available: set[str]) -> int:
        """Render and send each photo's copies in turn, on the sync's own thread. Returns how many failed."""
        failed = 0
        for number, (content, paths) in enumerate(photos.items()):
            for path in paths:
                self._check_cancel()
                try:
                    job = self._viewer_job(path, content, available)
                    if job is None:
                        continue
                    source, data, wanted = job
                    self._report(Progress(PREVIEWING, number, len(photos), path=path, direction=UP))
                    try:
                        files = self._render_viewer(source, content, data, frozenset(available & set(wanted)))
                    except Exception:  # corrupt or unsupported image, leave it for a later pass
                        failed += 1
                        continue
                    if files is None:
                        raise _Left("changed")
                    for name, payload in files.items():
                        self._check_cancel()
                        self._viewer_still(path, data)
                        try:
                            self.eng.put(name, payload, only_if_absent=True)
                        except AlreadyThere:
                            # Never overwrite a racing writer, even for an empty object.
                            if not self._viewer_there(name):
                                failed += 1
                                continue
                        else:
                            self._viewer_made(name, wanted)
                        available.add(name)
                except _Left:
                    continue  # no local original or a concurrent change
        return failed

    # -- several photos at a time (#25) ---------------------------------------------------------
    #
    # Rendering runs on ``preview_workers`` threads and uploads on ``preview_uploads`` threads, so photos are rendered
    # on several cores while earlier ones go up. Each photo goes through the same steps as above, in the same
    # order: the paths of one fingerprint one after the other (they share names: nothing is rendered twice), and
    # the copies of one path one after the other, each looked at again on this thread right before its upload is
    # handed to a free worker. Only different photos overlap. Waiting work is bounded: at most PREVIEW_QUEUE
    # rendered photos (and PREVIEW_QUEUE_BYTES) wait for an upload, so memory stays bounded and a Pause loses
    # little. On Pause or an error nothing new starts; running uploads end and count, running renders end and
    # are dropped, and no worker is left behind. ``preview_limit`` can lower the renders at any moment: renders
    # already running finish, and new ones start only while fewer than the limit run.

    def _backfill_together(self, photos: dict[str, list[str]], available: set[str]) -> int:
        renders, sends = max(1, self.preview_workers), max(1, self.preview_uploads or self.transfers)

        def renders_now() -> int:
            limit = self.preview_limit
            return renders if limit is None else max(1, min(renders, int(limit())))

        queue_photos = max(PREVIEW_QUEUE, 2 * sends)
        total = len(photos)
        todo = iter(photos.items())
        ready: deque[_ViewerPhoto] = deque()  # photos whose next path is to be looked at
        waiting: deque[_ViewerPhoto] = deque()  # photos whose next copy waits for an upload worker
        rendering: dict[Future, _ViewerPhoto] = {}
        sending: dict[Future, tuple[_ViewerPhoto, str, int]] = {}
        state = {"done": 0, "failed": 0, "held": 0, "rendered": 0}  # rendered: photos with copies not all sent
        last_path = [""]
        exhausted = [False]  # every photo was taken from ``todo``

        def tell() -> None:
            # "previews 5 of 12" shows done + 1: the photo being worked on, never one past the last.
            if last_path[0]:
                done = min(state["done"], total - 1)
                self._report(Progress(PREVIEWING, done, total, path=last_path[0], direction=UP))

        def next_path(photo: _ViewerPhoto) -> None:
            if photo.paths:
                ready.append(photo)
            else:
                state["done"] += 1
                tell()

        def drop_files(photo: _ViewerPhoto) -> None:
            if photo.files:
                state["held"] -= sum(len(payload) for _name, payload in photo.files)
                photo.files.clear()
                state["rendered"] -= 1

        def take_next() -> _ViewerPhoto | None:
            if ready:
                return ready.popleft()
            if not exhausted[0]:
                for content, paths in todo:
                    return _ViewerPhoto(content, deque(paths))
                exhausted[0] = True
            return None

        def start_render() -> bool:
            """Look at photos (on this thread) until one needs rendering and hand it to a worker. False when no
            photo is left to look at."""
            while True:
                photo = take_next()
                if photo is None:
                    return False
                path = photo.paths.popleft()
                self._check_cancel()
                try:
                    job = self._viewer_job(path, photo.content, available)
                except _Left:
                    job = None  # no local original or a concurrent change
                if job is None:
                    next_path(photo)
                    continue
                photo.path, (source, photo.data, photo.wanted) = path, job
                last_path[0] = path
                tell()
                have = frozenset(available & set(photo.wanted))
                rendering[render_pool.submit(self._render_viewer, source, photo.content, photo.data, have)] = photo
                return True

        def start_send() -> None:
            photo = waiting.popleft()
            name, payload = photo.files[0]
            try:
                self._viewer_still(photo.path, photo.data)
            except _Left:
                drop_files(photo)
                next_path(photo)
                return
            sending[send_pool.submit(self.eng.put, name, payload, only_if_absent=True)] = (photo, name, len(payload))

        def rendered(future: Future) -> None:
            photo = rendering.pop(future)
            try:
                files = future.result()
            except Exception:  # corrupt or unsupported image, leave it for a later pass
                state["failed"] += 1
                next_path(photo)
                return
            if not files:  # changed while it was read (None), or nothing was missing after all
                next_path(photo)
                return
            photo.files = deque(files.items())
            state["held"] += sum(len(payload) for payload in files.values())
            state["rendered"] += 1
            waiting.append(photo)

        def sent(future: Future) -> None:
            photo, name, size = sending.pop(future)
            state["held"] -= size
            photo.files.popleft()
            try:
                future.result()
            except AlreadyThere:
                if self._viewer_there(name):
                    available.add(name)
                else:
                    state["failed"] += 1  # never written over, even an empty object
            else:
                self._viewer_made(name, photo.wanted)
                available.add(name)
            if photo.files:
                waiting.appendleft(photo)  # its next copy before other photos' first ones
            else:
                state["rendered"] -= 1
                next_path(photo)

        render_pool = ThreadPoolExecutor(max_workers=renders, thread_name_prefix="storage-sync-render")
        send_pool = ThreadPoolExecutor(max_workers=sends, thread_name_prefix="storage-sync-send")
        try:
            while True:
                self._check_cancel()
                while waiting and len(sending) < sends:
                    start_send()
                while (
                    (ready or not exhausted[0])
                    and len(rendering) < renders_now()
                    and state["rendered"] + len(rendering) < queue_photos
                    and state["held"] < PREVIEW_QUEUE_BYTES
                ):
                    if not start_render():
                        break
                if not rendering and not sending:
                    if not waiting and not ready and exhausted[0]:
                        break  # every photo went through
                    continue  # a copy was left (its worker is free again) or a path waits for its turn
                finished, _ = wait([*rendering, *sending], timeout=0.2, return_when=FIRST_COMPLETED)
                for future in finished:
                    if future in sending:
                        sent(future)  # a failed upload raises here, as one at a time it does
                    else:
                        rendered(future)
        except BaseException:
            # Paused, or an upload or a check failed: start nothing more. Uploads that are running end, and what
            # they did is written down (a failing one adds nothing); renders end and are dropped.
            render_pool.shutdown(wait=True, cancel_futures=True)
            for future in list(sending):
                try:
                    sent(future)
                except BaseException:  # noqa: BLE001 (the error that stopped it is the one raised)
                    pass
            raise
        finally:
            render_pool.shutdown(wait=True)
            send_pool.shutdown(wait=True)
        return state["failed"]

    def _viewer_settings(self, path: str) -> bytes | None:
        """Only render edits agreed in the records and still present on disk."""
        name = _settings_path(path)
        versions = self.state.current(name)
        agreed = rec.agreed(versions)
        if versions and agreed is None:
            raise _Left("conflicting edits")
        if agreed is None or agreed.kind == GONE:
            if os.path.lexists(self._target(name)):
                raise _Left("new edits")
            return None
        data = self._settings_of(path)
        if data is None or rec.content_hash(data) != agreed.hash:
            raise _Left("changed edits")
        return data

    def _previews(self) -> None:
        """After the library is in sync: put the previews this device can make on the storage, and bring the
        ones this device shows. Previews are never library files: nothing here touches the library or its
        holding folders, on this device or on the storage."""
        if not self._previews_wanted():
            return
        state = self.state
        photos = self._photos()
        known = state.previews_known()
        there = {h for h, k in known.items() if k == PREVIEW_THERE}
        unknown = [h for h in photos if h not in there]
        if unknown:
            if len(unknown) > LIST_PREVIEWS_FROM:
                listed = (layout.preview_fingerprint(e.path) for e in self.eng.list(layout.PREVIEWS, recursive=True))
                found = {h for h in listed if h is not None}
            else:
                found = set()
                for h in unknown:
                    entry = self.eng.stat(layout.preview_file(h))
                    if entry is not None and not entry.is_dir and entry.size > 0:
                        found.add(h)
            found &= set(unknown)
            state.know_previews(found, PREVIEW_THERE)
            there |= found
        if self.make_preview is not None:
            missing = [h for h in photos if h not in there and known.get(h) != PREVIEW_BAD]
            for number, h in enumerate(missing):
                self._check_cancel()
                original = self._original_here(h)
                if original is None:
                    continue  # not here: the device that has it makes it
                self._report(Progress(PREVIEWING, number, len(missing), path=photos[h][0], direction=UP))
                made = self._make_one(h, *original)
                if made:
                    there.add(h)
        if self.previews_dir is not None:
            self._bring_previews(photos, there)
        if self.publish_viewer:
            self._report(Progress(CHECKING_THUMBS), now=True)
        self._thumbs(photos)

    def _original_here(self, content: str) -> tuple[Disk, Path] | None:
        """A file of this library that has that content and is still what the walk saw, or None."""
        for base in self.state.bases_with_hash(content):
            disk = self.state.disk(base.path)
            if disk is None or disk.is_dir or disk.hash != content:
                continue
            try:
                return self._still(base.path)
            except _Left:
                continue
        return None

    def _make_one(self, content: str, disk: Disk, target: Path) -> bool:
        """Make the preview of the original at ``target`` and put it on the storage. False when the photo
        cannot be read (remembered, so it is not tried again every sync) or changed while it was read."""
        try:
            data = self.make_preview(target)
        except Exception:  # an odd or damaged photo has no preview; the sync carries on
            self.state.know_previews([content], PREVIEW_BAD)
            return False
        try:
            info = os.lstat(target)
        except OSError:
            return False
        if info.st_size != disk.size or info.st_mtime_ns != disk.mtime_ns:
            return False  # changed while it was read: the preview may show the new content; tried again later
        try:
            self.eng.put(layout.preview_file(content), data, only_if_absent=True)
            self.summary.previews_made += 1
        except AlreadyThere:  # another device made it meanwhile: the same photo, so the same picture
            pass
        self.state.know_previews([content], PREVIEW_THERE)
        return True

    def _shown_from_previews(self, photos: dict[str, list[str]]) -> dict[str, str]:
        """Library path -> fingerprint of every photo this device does not have and shows from a preview."""
        shown: dict[str, str] = {}
        for content, paths in photos.items():
            for path in paths:
                if self.is_away(path) and self.state.disk(path) is None:
                    shown[path] = content
        return shown

    def _local_preview(self, content: str) -> Path:
        assert self.previews_dir is not None
        return self.previews_dir / content[:2] / f"{content}.png"

    def _bring_previews(self, photos: dict[str, list[str]], there: set[str]) -> None:
        """Bring the previews of the photos this device shows from previews; remove the ones no photo uses any
        more (they are this app's own copies, never a photo). Writes the index the screens read."""
        assert self.previews_dir is not None
        shown = self._shown_from_previews(photos)
        needed = set(shown.values())
        to_bring = [h for h in sorted(needed) if h in there and not self._local_preview(h).is_file()]
        for number, h in enumerate(to_bring):
            self._check_cancel()
            self._report(Progress(PREVIEWING, number, len(to_bring), path=photos[h][0], direction=DOWN))
            try:
                self._bring_one(h)
            except NotFound:  # removed meanwhile, or never there: looked for again next time
                self.state.know_previews([h], "")
        self._prune_previews(needed)
        index = {path: h for path, h in shown.items() if self._local_preview(h).is_file()}
        self.previews_dir.mkdir(parents=True, exist_ok=True)
        temp = self.previews_dir / f"{PREVIEW_INDEX}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}"
        temp.write_bytes(json.dumps(index, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        fsutil.replace(temp, self.previews_dir / PREVIEW_INDEX)

    def _prune_previews(self, needed: set[str]) -> None:
        """Remove only this app's local preview copies and unfinished downloads."""
        assert self.previews_dir is not None
        if self.previews_dir.is_dir():
            for sub in self.previews_dir.iterdir():
                if not sub.is_dir() or fsutil.is_link(sub):
                    continue
                for item in sub.iterdir():
                    name = item.name
                    if name.endswith(".png") and layout.is_hash(name[:-4]) and name[:-4] not in needed:
                        _forget(item)
                    elif name.endswith(neversync.PART_SUFFIX):
                        _forget(item)

    # Thumbnails with edits (#4) ----------------------------------------------------------------
    def _settings_of(self, path: str) -> bytes | None:
        """The bytes of the settings file of the photo at ``path`` as this device has it, or None."""
        settings = _settings_path(path)
        disk = self.state.disk(settings)
        if disk is None or disk.is_dir:
            return None
        try:
            return self._target(settings).read_bytes()
        except (OSError, _Left):
            return None

    def _local_thumb(self, content: str, code: str) -> Path:
        assert self.previews_dir is not None
        return self.previews_dir / THUMBS_DIR / content[:2] / (f"{content}.{code}.jpg" if code else f"{content}.jpg")

    def _thumbs(self, photos: dict[str, list[str]]) -> None:
        """Put on the storage the thumbnails, with their current edits, of the photos this device can make them
        of (the original here, or its preview), and bring the ones of the photos this device shows from
        previews. The settings files this device does not have are another device's to make."""
        if self.make_thumb is None and self.previews_dir is None:
            return
        from ..thumbnails import edits_code

        state = self.state
        wanted: dict[str, tuple[str, str]] = {}
        per_path: dict[str, str] = {}
        settings: dict[str, bytes | None] = {}
        for h, paths in photos.items():
            for path in paths:
                data = self._settings_of(path)
                code = edits_code(data)
                name = f"{h}.{code}"
                per_path[path] = name
                if name not in wanted:
                    wanted[name] = (h, code)
                    settings[name] = data
        self._thumbs_wanted = wanted
        known = state.thumbs_known()
        there = {n for n, k in known.items() if k == PREVIEW_THERE}
        unknown = [n for n in wanted if n not in there]
        if unknown:
            if len(unknown) > LIST_PREVIEWS_FROM:
                listed = (layout.thumb_name(e.path) for e in self.eng.list(layout.THUMBS, recursive=True))
                found = {f"{t[0]}.{t[1]}" for t in listed if t is not None}
            else:
                found = set()
                for n in unknown:
                    entry = self.eng.stat(layout.thumb_file(*wanted[n]))
                    if entry is not None and not entry.is_dir and entry.size > 0:
                        found.add(n)
            found &= set(unknown)
            state.know_thumbs(found, PREVIEW_THERE)
            there |= found
        if self.make_thumb is not None:
            missing = [n for n in wanted if n not in there and known.get(n) != PREVIEW_BAD]
            for number, n in enumerate(missing):
                self._check_cancel()
                h, code = wanted[n]
                if self._make_thumb(n, h, code, settings[n], photos[h][0], number, len(missing)):
                    there.add(n)
        if self.previews_dir is not None:
            shown = self._shown_from_previews(photos)
            needed = {per_path[path] for path in shown}
            to_bring = [n for n in sorted(needed) if n in there and not self._local_thumb(*wanted[n]).is_file()]
            for number, n in enumerate(to_bring):
                self._check_cancel()
                h, code = wanted[n]
                self._report(Progress(PREVIEWING, number, len(to_bring), path=photos[h][0], direction=DOWN))
                try:
                    self._fetch_small(layout.thumb_file(h, code), self._local_thumb(h, code))
                    self.summary.thumbs_fetched += 1
                except NotFound:
                    state.forget_thumbs([n])
            self._prune_thumbs(needed)

    def _make_thumb(self, name: str, h: str, code: str, data: bytes | None, path: str, number: int, of: int) -> bool:
        original = self._original_here(h)
        if original is not None:
            disk, source = original
            is_preview = False
        elif self.previews_dir is not None and self._local_preview(h).is_file():
            disk, source, is_preview = None, self._local_preview(h), True
        else:
            return False  # neither here: a device that has one makes it
        self._report(Progress(PREVIEWING, number, of, path=path, direction=UP))
        try:
            thumb = self.make_thumb(source, data, is_preview=is_preview)
        except Exception:  # an odd or damaged photo has no thumbnail; the sync carries on
            self.state.know_thumbs([name], PREVIEW_BAD)
            return False
        if disk is not None:
            try:
                info = os.lstat(source)
            except OSError:
                return False
            if info.st_size != disk.size or info.st_mtime_ns != disk.mtime_ns:
                return False  # changed while it was read: tried again later
        try:
            self.eng.put(layout.thumb_file(h, code), thumb, only_if_absent=True)
            self.summary.thumbs_made += 1
        except AlreadyThere:  # another device made it meanwhile: the same photo and edits
            pass
        self.state.know_thumbs([name], PREVIEW_THERE)
        return True

    def _prune_thumbs(self, needed: set[str]) -> None:
        """Remove this app's local thumbnails that no photo shown here uses with its current edits."""
        assert self.previews_dir is not None
        folder = self.previews_dir / THUMBS_DIR
        if not folder.is_dir():
            return
        for sub in folder.iterdir():
            if not sub.is_dir() or fsutil.is_link(sub):
                continue
            for item in sub.iterdir():
                name = item.name
                if name.endswith(neversync.PART_SUFFIX):
                    _forget(item)
                elif name.endswith(".jpg"):
                    stem = name[: -len(".jpg")]
                    key = stem if "." in stem else stem + "."
                    if key not in needed:
                        _forget(item)

    def _fetch_small(self, path: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}")
        try:
            with open(temp, "xb") as out:
                for piece in self.eng.read(path):
                    out.write(piece)
            fsutil.replace(temp, target)
        finally:
            _forget(temp)

    def _bring_one(self, content: str) -> None:
        target = self._local_preview(content)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}")
        try:
            with open(temp, "xb") as out:
                for piece in self.eng.read(layout.preview_file(content)):
                    out.write(piece)
            fsutil.replace(temp, target)
            self.summary.previews_fetched += 1
        finally:
            _forget(temp)

    def shown_from_previews(self) -> dict[str, str]:
        """What the last sync left for the screens: library path -> the preview file of every photo this device
        shows from a preview."""
        return shown_from_previews(self.previews_dir) if self.previews_dir is not None else {}

    def fetch_original(
        self, path: str, dest: Path, cancel: Callable[[], bool] | None = None, *, expect: str = ""
    ) -> Path:
        """Bring the original of ``path`` from the storage to ``dest`` (a new file, outside the library or a free
        name in it), checked against its recorded fingerprint. ``expect``: the fingerprint of the version the
        caller means (the one whose preview it shows); when the records name another version by now, nothing is
        brought. Changes nothing on the storage. It reads what this device remembers and does not wait for a
        sync that runs.

        When ``dest`` is the photo's own place in the library ("Keep on this device"), the version brought is
        written down as the one this device and the storage agree on, before the file gets its name: if it is
        deleted on another device afterwards, that is a deletion of this file, not a new photo found here."""
        with nullcontext():
            self._cancel = cancel or (lambda: False)
            state = self.state
            if not state.device or not state.library:
                raise Stopped(NOT_SET_UP, "Sync is not set up on this device.")
            self._eng = EngineStorage(self.storage, state.device, state.get("batch") or self._stamp())
            one = rec.agreed(state.current(path))
            if one is None or one.kind != FILE:
                raise StorageError("This photo is not on the storage as one file.")
            if fsutil.WINDOWS and (winnames.unsafe_reason(path) or state.is_kept_on_storage(path)):
                raise StorageError("Windows cannot keep a file with this name, so it stays on the storage.")
            if expect and one.hash != expect:
                raise StorageError("This photo was changed on another device. Try again after the next sync.")
            dest = Path(dest)
            keeping = dest.is_relative_to(self.root)
            if keeping:
                if dest != self.root / path or ".." in dest.parts or fsutil.is_link(self.root):
                    raise StorageError("Invalid library destination.")
                noreplace.make_folders(self.root, dest.parent.relative_to(self.root))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
            temp = dest.with_name(f"{dest.name}.{secrets.token_hex(4)}{neversync.PART_SUFFIX}")
            try:
                digest, size = hashlib.sha256(), 0
                with open(temp, "xb") as out:
                    for piece in self.eng.read(path):
                        self._check_cancel()
                        size += len(piece)
                        if size > one.size:
                            break
                        digest.update(piece)
                        out.write(piece)
                    out.flush()
                    os.fsync(out.fileno())
                if size != one.size or digest.hexdigest() != one.hash:
                    raise StorageError("The storage's copy of this photo is not the recorded one. Try again later.")
                if one.mtime is not None:
                    when = int(one.mtime * 1_000_000_000)
                    os.utime(temp, ns=(when, when))
                if not keeping:
                    self._place(temp, dest)
                    return dest
                # Allow the long transfer beside a sync. Serialize only publication with
                # planning, so a walk cannot drop the durable base before the file appears.
                with nullcontext() if self._holding_lock else self.alone(wait=KEEP_WAITS):
                    if rec.agreed(state.current(path)) != one or self._target(path) != dest:
                        raise StorageError("This photo changed during the download. Try again.")
                    if os.path.lexists(dest):
                        raise _Left("a file appeared there")
                    info = os.lstat(temp)
                    content = one.inline.encode("utf-8") if one.inline is not None else None
                    before = state.base(path)
                    state.set_base(Base(path, FILE, one.id, one.hash, one.size, info.st_size,
                                        info.st_mtime_ns, True, "", content))
                    try:
                        self._place(temp, dest)
                    except BaseException:
                        if before is None:
                            state.drop_base(path)
                        else:
                            state.set_base(before)
                        raise
            except _Left as why:
                raise StorageError("A file is already there.") from why
            finally:
                _forget(temp)
            return dest

    # ------------------------------------------------------------------------------------------
    # Index files and cleaning up (design section 2, "The index")
    # ------------------------------------------------------------------------------------------
    def _write_index_if_due(self) -> None:
        """After enough record files, write the whole state as an index file: a device that joins starts there."""
        state = self.state
        if state.waiting():
            return  # this device's own changes are not all in record files yet
        cursors = state.cursors()
        last = json.loads(state.get("index_seen") or "{}")
        since = sum(max(0, n - int(last.get(device, 0))) for device, n in cursors.items())
        if since < INDEX_EVERY:
            return
        now = self.clock()
        header = rec.Header(state.device, 0, cursors, now, rec.INDEX)
        records = []
        by_path: dict[str, list[Record]] = {}
        for record in state.remote_records():
            by_path.setdefault(record.path, []).append(record)
        for path in sorted(by_path):
            found = by_path[path]
            one = rec.agreed(found)
            if one is not None and one.kind == GONE and max(r.at for r in found) < now - rec.KEEP_GONE:
                continue  # deleted more than a year ago: a device joining now has no use for it
            records.extend(found)
        raw = rec.encode(header, records)
        number = int(state.get("index_number") or 0) + 1
        # The number is kept before the file is written: a sync killed in between leaves a gap in the numbers,
        # never an index file of its own that it does not remember (which would look like a restored backup).
        with state:
            state.put("index_number", str(number))
        try:
            self.eng.put(layout.index_file(state.device, number), raw, only_if_absent=True)
        except AlreadyThere:
            raise Stopped(
                COPIED, "Another copy of this device is syncing with the same storage. This one has to join again."
            ) from None
        with state:
            state.put("index_seen", json.dumps(cursors, sort_keys=True))

    def _clean_up_records(self, there_now: float) -> None:
        """Remove this device's own record files that every device that synced in the last ``AWAY_DAYS`` (by the
        storage's clock) has read AND that the newest index file of each of them covers (this device's own
        included), and its older index files. So the newest index of any such device is a good place for a
        joining device to start: every record file after it is still there. Never another device's file, never
        anything outside ``log/`` and ``index/`` of this device."""
        state, device = self.state, self.state.device
        covered = json.loads(state.get("index_seen") or "{}").get(device, 0)
        if not covered:
            return
        floor = covered
        indexes = self._list_indexes()
        for entry in self.eng.list(layout.DEVICES, recursive=True):
            parts = entry.path.split("/")
            if entry.is_dir or len(parts) != 4 or parts[3] != "device.json" or parts[2] == device:
                continue
            if entry.modified is not None and entry.modified < there_now - AWAY_DAYS * held.DAY:
                continue  # away for long: it joins again when it comes back
            try:
                about = json.loads(self.eng.get(entry.path).decode("utf-8"))
                read = int((about.get("read") or {}).get(device, 0))
            except (NotFound, ValueError, UnicodeDecodeError, AttributeError, TypeError):
                read = 0  # cannot tell (or an older app): keep everything
            floor = min(floor, read, self._index_covers(parts[2], indexes, device))
        own = [n for e in self.eng.list(layout.log_folder(device)) if not e.is_dir and (n := layout.log_number(e.name))]
        # The newest record file always stays: a device that was away sees the gap before it and joins again,
        # instead of missing changes without knowing.
        floor = min(floor, max(own, default=0) - 1)
        for number in own:
            if number <= floor:
                self.eng.drop(layout.log_file(device, number))
        newest = int(state.get("index_number") or 0)
        for entry in list(self.eng.list(layout.index_folder(device))):
            number = None if entry.is_dir else layout.log_number(entry.name)
            if number is not None and number <= newest - KEEP_INDEXES:
                self.eng.drop(layout.index_file(device, number))

    def _clean_up_previews(self, there_now: float) -> None:
        """Once a day, remove from the storage the previews no photo uses any more. A preview goes only when
        this device has read every record file there is, has seen no current version use it for the holding
        days (so an original held when it fell out of use has left the holding folder by then), and the file
        itself is that old (the storage's own clock), which covers a photo another device added that this
        device does not know of yet. A preview needed again later is simply made again from the original."""
        state = self.state
        last = state.get("previews_cleaned_at")
        if not getattr(self, "_records_complete", False):
            return
        if last is not None and abs(there_now - float(last)) < held.DAY:
            return
        wait = max(PREVIEW_UNUSED_DAYS, self.keep_days) * held.DAY
        photos = self._photos()
        known = state.previews_known()
        since: dict[str, float] = {}
        for h, k in known.items():
            if k.startswith(PREVIEW_UNUSED):
                try:
                    since[h] = float(k[len(PREVIEW_UNUSED) :])
                except ValueError:
                    pass
        newly: list[str] = []
        gone: list[str] = []
        for entry in self.eng.list(layout.PREVIEWS, recursive=True):
            h = None if entry.is_dir else layout.preview_fingerprint(entry.path)
            if h is None or h in photos:
                continue
            self._check_cancel()
            if h not in since:
                newly.append(h)
            elif there_now - since[h] >= wait and entry.modified is not None and entry.modified <= there_now - wait:
                self.eng.drop_preview(entry.path)
                gone.append(h)
        with state:
            for h in newly:
                state.know_previews([h], PREVIEW_UNUSED + repr(there_now))
            state.forget_previews(gone)
            state.forget_previews([h for h in since if h in photos])  # used again: looked for as any other
            state.put("previews_cleaned_at", repr(there_now))
        self.summary.previews_removed += len(gone)
        self._clean_up_thumbs(there_now, wait)

    def _clean_up_thumbs(self, there_now: float, wait: float) -> None:
        """Remove from the storage the thumbnails no photo shows with its current edits, as the previews above.
        Only a device that keeps previews does it: it alone has the settings file of every photo."""
        wanted = self._thumbs_wanted
        if self.previews_dir is None or wanted is None:
            return
        state = self.state
        since: dict[str, float] = {}
        for n, k in state.thumbs_known().items():
            if k.startswith(PREVIEW_UNUSED):
                try:
                    since[n] = float(k[len(PREVIEW_UNUSED) :])
                except ValueError:
                    pass
        newly: list[str] = []
        gone: list[str] = []
        for entry in self.eng.list(layout.THUMBS, recursive=True):
            t = None if entry.is_dir else layout.thumb_name(entry.path)
            if t is None:
                continue
            n = f"{t[0]}.{t[1]}"
            if n in wanted:
                continue
            self._check_cancel()
            if n not in since:
                newly.append(n)
            elif there_now - since[n] >= wait and entry.modified is not None and entry.modified <= there_now - wait:
                self.eng.drop_thumb(entry.path)
                gone.append(n)
        with state:
            for n in newly:
                state.know_thumbs([n], PREVIEW_UNUSED + repr(there_now))
            state.forget_thumbs(gone)
            state.forget_thumbs([n for n in since if n in wanted])
        self.summary.thumbs_removed += len(gone)

    def _finish(self) -> None:
        state = self.state
        self.eng.close_batch(self.keep_days)  # its days are written with it: no device keeps it fewer
        held.seal(self.root, datetime.fromtimestamp(self.clock()), held.INCOMING_STORAGE)
        about = {"name": self.name, "synced": self.clock(), "read": state.cursors()}
        if self.previews_dir is not None:
            about["previews"] = True  # the other devices make the previews of what they add
        self.eng.put(layout.device_file(state.device), (json.dumps(about, ensure_ascii=False) + "\n").encode("utf-8"))
        # Batches in the storage's holding folder whose days are over go for good: counted by the storage's own
        # clock (the date it just gave the file above), never by this device's.
        written = self.eng.stat(layout.device_file(state.device))
        there_now = written.modified if written is not None else None
        last = state.get("expired_at")
        self._write_index_if_due()
        if there_now is not None:
            self._clean_up_records(there_now)
            self._clean_up_previews(there_now)
        if there_now is not None and (last is None or abs(there_now - float(last)) >= held.DAY):  # once a day
            removed, _size = held.expire_storage(HeldStorage(self.storage), self.keep_days, there_now)
            state.put("expired_at", repr(there_now))
            self.summary.expired = removed
        big = ((BIG_DELETE, HERE), (BIG_DELETE, THERE), (LOST_SETTINGS, HERE), (LOST_SETTINGS, THERE), (WENT_BACK, ""))
        for kind, where in big:
            question = state.question(kind, where)
            if question is not None and question.answer in (YES, NO):
                state.close_question(kind, where)  # what the owner answered was done
        with state:
            state.put("batch", None)
            if not self.summary.left and not state.questions() and self._records_complete:
                state.put("joining", None)
        self.summary.questions = len(state.questions())


def _with_disk(base: Base, size: int, mtime_ns: int, racy: bool, local: str, ctime_ns: int = 0) -> Base:
    return Base(
        base.path, base.kind, base.entry, base.hash, base.size, size, mtime_ns, racy,
        "" if local == base.path else local, base.content, ctime_ns,
    )  # fmt: skip


def _file_fields(path, content_hash, size, mtime, stamp, remote, now) -> dict:
    fields = {"path": path, "kind": FILE, "hash": content_hash, "size": size, "at": now}
    if mtime is not None:
        fields["mtime"] = mtime
    if stamp is not None:
        fields["stamp"] = {"size": stamp.size, "tag": stamp.tag}
    fields["prev"] = [r.id for r in remote]
    return fields


def _read_small(target: Path, disk: Disk) -> bytes:
    """A settings file's content, if the file is still what the walk saw."""
    with open(target, "rb") as source:
        data = source.read(MAX_SETTINGS + 1)
        info = os.fstat(source.fileno())
    if len(data) != disk.size or not _as_seen(info, disk):
        raise _Left("changed")
    return data


def _as_seen(info: os.stat_result, disk: Disk) -> bool:
    """Whether the file is still what the walk saw: its size, its date and (where the file system keeps one)
    its change time, which no program can set back."""
    return (
        info.st_size == disk.size
        and info.st_mtime_ns == disk.mtime_ns
        and scan.same_change(disk.ctime_ns, scan.change_time(info))  # Windows: no usable change time
    )


def _matches_hash(path: Path, expected: str) -> bool:
    try:
        return path.is_file() and scan.fingerprint(path)[0] == expected
    except (Busy, OSError):
        return False


def _same_file(path: Path, before: os.stat_result, *, by_identity: bool) -> bool:
    """Whether ``path`` is the file ``before`` was taken of. ``by_identity``: the very same file on the drive,
    not only one with the same size and date (asked where the drive has hard links, so its files have an
    identity that can be trusted)."""
    try:
        now = os.lstat(path)
    except OSError:
        return False
    if now.st_size != before.st_size or now.st_mtime_ns != before.st_mtime_ns:
        return False
    return not by_identity or (now.st_dev, now.st_ino) == (before.st_dev, before.st_ino)


def _rename_free(source: Path, target: Path) -> None:
    """Rename a file to a name that must be free; it is never put over another file."""
    try:
        os.link(source, target)
    except FileExistsError:
        raise _Left("a file appeared there") from None
    except OSError as exc:
        if not _no_hard_links(exc) or os.path.lexists(target):
            raise _Left("a file appeared there") from None
        if not noreplace.move_new(source, target):
            raise _Left("a file appeared there")
        return
    fsutil.remove_file(source)  # the same file under its old name; its content stays at the new one


def _forget(path) -> None:
    """Remove a file of this app's own, when it is there (what ``Path.unlink(missing_ok=True)`` does)."""
    try:
        fsutil.remove_file(path)
    except FileNotFoundError:
        pass


def _stopped():
    """Stands for the result of a transfer whose sync was stopped by an error elsewhere."""
    raise _Left("stopped")


def _unlink(path: Path) -> None:
    """Remove one of this app's own unfinished files (``*.fotothiki-part``), nothing else."""
    if path.name.endswith(neversync.PART_SUFFIX):
        try:
            fsutil.remove_file(path)
        except OSError:
            pass


__all__ = ["Cancelled", "Engine", "Stopped", "Summary", "is_settings", "shown_from_previews"]
