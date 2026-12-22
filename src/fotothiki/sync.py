"""The one object every Sync widget talks to.

It owns the sync settings, finds out whether Unison, the other computer and the external drive can be used,
compares and syncs one pair at a time on worker threads, and looks after the holding folders. Nothing here
runs Unison or touches the network at construction; the page asks for a look at the other computer when it
is first shown.

Which machine is "this computer" never matters: the same code runs on every computer. Side ``a`` of a
pair is always a folder here, side ``b`` is the drive (a folder here too) or the other computer over ssh.

Worker threads never touch Qt objects or the config: they emit signals of a small relay that lives on the
manager's thread, and the manager applies the results there. The computer is kept awake by ``core.unison``
itself while Unison runs (``restic.start_keep_awake``).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from PySide6.QtCore import QObject, Signal

from .backup import human_size
from .core import held, otherscan, sshsetup, unison
from .core.sshsetup import HostCheck, HostKey, HostKeyChanged, SshError, SshTarget
from .core.sync_config import PAIR_DRIVE, PAIR_REMOTE, SyncConfig
from .core.volumes import Volume, find_volume, volume_for
from .drives import VolumeMonitor
from .relay_guard import RelayGuard

log = logging.getLogger(__name__)

SHUTDOWN_WAIT = 20.0  # seconds shutdown() waits for the worker threads
PROGRESS_INTERVAL = 0.2  # at most ~5 progress signals per second
PROBE_TIMEOUT = 45.0  # seconds for one ssh round trip that only asks a question
DEFAULT_RATE = 11_000_000  # bytes per second assumed for the other computer until a sync has measured one
SSH_PORT = 22
MIN_RATE_BYTES = 20_000_000  # a run must have copied this much, over MIN_RATE_SECONDS, to count as a measurement
MIN_RATE_SECONDS = 3.0
AWAY_TEXT = "Can't be reached. Is it switched on and on the network?"

IDLE, CHECKING, PREVIEW, RUNNING, CANCELLING = "idle", "checking", "preview", "running", "cancelling"

# Locations
LOCAL, REMOTE, DRIVE = "local", "remote", "drive"
# What a location is like now
CONNECTED, AWAY, ABSENT, UNSET, UNKNOWN, PROBLEM = "connected", "away", "absent", "unset", "unknown", "problem"
# The other computer, as the last look found it
R_UNKNOWN, R_CHECKING, R_OK, R_AWAY, R_MISSING, R_TOO_OLD, R_NO_LIBRARY, R_ERROR = (
    "unknown", "checking", "connected", "away", "missing", "too_old", "no_library", "error"
)


# ---------------------------------------------------------------------------------------------
# Data


@dataclass(frozen=True)
class Location:
    key: str  # LOCAL | REMOTE | DRIVE
    name: str  # "This computer", "MacBook Pro", "2TBnvme"
    detail: str  # "studio-pc", "alex-laptop", "external drive"
    path_text: str  # "~/Pictures/Photos"; "" when none is chosen yet
    path: Path | None  # the folder on this computer now; None for the other computer and a drive that is away
    status: str  # connected | away | absent | unset | unknown | problem
    message: str  # a sentence for the row when something is wrong, else ""
    last_seen: str = ""
    holder: bool = False  # True: its holding folder is on this computer (Restore and Empty now work)


@dataclass(frozen=True)
class RemoteStatus:
    state: str  # R_*
    message: str = ""
    version: tuple[int, ...] | None = None  # Unison there
    host_name: str = ""
    abs_path: str = ""  # its library folder as the other computer resolved it
    home: str = ""
    unison_path: str = ""

    @property
    def usable(self) -> bool:
        return self.state == R_OK


@dataclass(frozen=True)
class PairInfo:
    key: str
    title: str  # "MacBook Pro ↔ This computer"
    other: str  # the other side's name
    first_done: bool
    last_sync: str  # ISO time or ""
    last_summary: str
    rate: float  # bytes per second measured last time, 0 = not known
    blocker: str  # why Sync now cannot be used right now ("" = it can), as a short phrase


@dataclass(frozen=True)
class _Root:
    path: Path
    volume: Volume | None
    device: int
    inode: int

    @classmethod
    def capture(cls, path: Path, volumes: list[Volume]) -> _Root:
        info = path.stat()
        return cls(path, volume_for(path, volumes), info.st_dev, info.st_ino)


def _same_roots(roots: tuple[_Root, ...], volumes: list[Volume]) -> bool:
    # Check the mounts first: never probe an absent drive through its old path.
    if any(volume_for(root.path, volumes) != root.volume for root in roots):
        return False
    try:
        return all(_Root.capture(root.path, volumes) == root for root in roots)
    except OSError:
        return False


def _check_roots(roots: tuple[_Root, ...], volumes: list[Volume]) -> None:
    if not _same_roots(roots, volumes):
        raise unison.UnisonError("no_root", "A library folder changed. Compare again.")


@dataclass
class PreviewData:
    pair_key: str
    pair: unison.Pair
    plan: unison.Plan
    force: str | None
    other: str  # the other side's name
    compared_at: datetime
    rate: float
    roots: tuple[_Root, ...]
    choices: dict[str, str | None] = field(default_factory=dict)

    @property
    def conflicts(self) -> list[unison.PlanItem]:
        return self.plan.conflicts

    @property
    def unresolved(self) -> int:
        return sum(1 for c in self.conflicts if not self.choices.get(c.path))

    @property
    def nothing_to_do(self) -> bool:
        """No change at all to show (a forced first sync is still applied, so Unison saves what it saw)."""
        return not [i for i in self.plan.items if i.direction != unison.AUTO] and not self.plan.conflicts


@dataclass(frozen=True)
class SyncOutcome:
    kind: str  # "preview" (the look failed) | "sync"
    pair_key: str
    ok: bool
    cancelled: bool
    message: str  # one sentence for the user
    summary: str = ""  # what the pair's row says after "Last synced ...": "698 copied, 80 deleted (held 30 days)"
    copied: int = 0
    deleted: int = 0
    skipped: tuple[tuple[str, str], ...] = ()
    failed: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class HeldStats:
    files: int
    size: int


class _Relay(QObject):
    """Lives on the manager's thread; worker threads emit, Qt queues the call over."""

    progress = Signal(object)  # unison.Progress
    phase = Signal(str)  # what the comparison is doing
    runDone = Signal(object)  # _Done
    taskDone = Signal(str, bool, str, object)  # kind, ok, message, payload


@dataclass
class _Done:
    phase: str  # "preview" | "apply"
    pair_key: str
    cancelled: bool = False
    error: tuple[str, str] | None = None  # (code, message)
    preview: PreviewData | None = None
    first_choice: bool = False
    matched: bool = False
    result: unison.Result | None = None
    remote: RemoteStatus | None = None
    held: dict[str, HeldStats] = field(default_factory=dict)
    seconds: float = 0.0
    done_bytes: int = 0


# ---------------------------------------------------------------------------------------------
# Pure helpers (no Qt, no threads)


def _overlapping(a: Path | str, b: Path | str) -> bool:
    """Whether two folders are the same, or one lies inside the other."""
    try:
        one, two = Path(a).resolve(), Path(b).resolve()
    except (OSError, RuntimeError):
        one, two = Path(a).absolute(), Path(b).absolute()
    return one == two or one in two.parents or two in one.parents


def safe_host_name(text: str) -> str:
    """A short lower-case name for Unison's archives, from a drive's label."""
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-")
    return f"drive-{cleaned}" if cleaned else "drive"


def summarise(result: unison.Result, hold_days: int) -> str:
    """"698 copied, 80 deleted (held 30 days), 1 skipped" or "everything matched"."""
    parts = []
    if result.copied:
        parts.append(f"{result.copied:,} copied")
    if result.deleted:
        parts.append(f"{result.deleted:,} deleted (held {hold_days} days)")
    if result.skipped:
        parts.append(f"{len(result.skipped):,} skipped")
    if result.failed:
        parts.append(f"{len(result.failed):,} failed")
    return ", ".join(parts) if parts else "everything matched"


def away_message(message: str) -> str:
    """The sentence for an unreachable computer: the usual one, unless ssh said something more useful."""
    low = message.lower()
    if any(s in low for s in ("did not accept", "identity", "cannot be found", "set it up")):
        return message
    return AWAY_TEXT


def probe_remote(
    target: SshTarget,
    library_path: str,
    local_version: tuple[int, ...],
    label: str,
    run=None,
) -> tuple[RemoteStatus, HeldStats | None]:
    """One look at the other computer: reachable, Unison there, its library folder, what it holds.
    No Qt, no config: safe on a worker thread. ``run`` is for tests."""
    runner = run or unison.make_remote_runner(target, timeout=PROBE_TIMEOUT)
    try:
        info = unison.remote_probe(target, library_path, runner)
    except unison.UnisonError as exc:
        if exc.code == "unreachable":
            return RemoteStatus(R_AWAY, away_message(exc.message)), None
        return RemoteStatus(R_ERROR, exc.message), None
    common = dict(version=info.version, host_name=info.host_name, abs_path=info.abs_path, home=info.home,
                  unison_path=info.unison_path or "")  # fmt: skip
    state, message = R_OK, ""
    try:
        unison.check_remote(info, local_version, label)
    except unison.UnisonError as exc:
        state, message = (R_MISSING if exc.code == "missing" else R_TOO_OLD), exc.message
    if state == R_OK and not info.path_exists:
        state, message = R_NO_LIBRARY, f"The library folder {library_path} was not found on {label}."
    stats = None
    try:
        files, size = held.remote_stats(runner, info.abs_path)
        stats = HeldStats(files, size)
    except (unison.UnisonError, held.HeldError, OSError):
        pass
    return RemoteStatus(state, message, **common), stats


# ---------------------------------------------------------------------------------------------


class SyncManager(QObject):
    changed = Signal()  # settings, locations or the other computer's status changed
    stateChanged = Signal(str)  # idle | checking | preview | running | cancelling
    phaseChanged = Signal(str)  # what the comparison is doing ("Looking at ...")
    progressChanged = Signal(object)  # unison.Progress
    previewChanged = Signal()  # a preview arrived or a conflict choice changed
    firstChoiceNeeded = Signal(str)  # pair key: ask "Which side is right?" and call start_preview with force
    syncFinished = Signal(object)  # SyncOutcome (also when the comparison itself failed)
    pathsChanged = Signal(object)  # list[str]: paths on this computer that a sync changed or removed
    heldChanged = Signal()  # holding folder numbers changed
    heldLoaded = Signal(str, object, str)  # location key, list[held.Batch], error text
    heldRestored = Signal(str, object)  # location key, held.Restored
    heldEmptied = Signal(str, int, int)  # location key, files, bytes removed
    remoteSetupFinished = Signal(bool, str)
    remoteKeyQuestion = Signal(object)  # sshsetup.HostCheck: state "new" (ask) or "changed" (stop); nothing was sent
    busyChanged = Signal(bool)
    taskFinished = Signal(str, bool, str)

    def __init__(
        self,
        drives: VolumeMonitor,
        config: SyncConfig | None = None,
        parent: QObject | None = None,
        now: Callable[[], datetime] | None = None,
    ):
        super().__init__(parent)
        self._drives = drives
        self._config = config if config is not None else SyncConfig.load()
        self._now = now or datetime.now
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.progress.connect(self._on_progress)
        self._relay.phase.connect(self._on_phase)
        self._relay.runDone.connect(self._on_run_done)
        self._relay.taskDone.connect(self._on_task_done)

        self._tool: tuple[str, tuple[int, ...] | None, str] | None = None  # (problem, version, code); None = not looked at yet
        self._remote = RemoteStatus(R_UNKNOWN)
        self._remote_looked = False
        self._held: dict[str, HeldStats] = {}
        self._state = IDLE
        self._phase = ""  # "preview" | "apply" while a run is going
        self._pair_key = ""
        self._phase_text = ""
        self._preview: PreviewData | None = None
        self._progress: unison.Progress | None = None
        self._last_result: SyncOutcome | None = None
        self._cancel = threading.Event()
        self._run_thread: threading.Thread | None = None
        self._task_thread: threading.Thread | None = None
        self._queued: list[tuple[str, Callable[[], tuple[bool, str, object]]]] = []
        self._closing = False
        self.expire_hold_off: Callable[[], bool] = lambda: False  # set by the window: a storage sync is at work
        self.fallback_library: Callable[[], Path | None] = lambda: None  # set by the window: the storage sync's library
        # Set by the window: the library folder when storage sync keeps only part of it on this computer.
        self.partly_kept_library: Callable[[], Path | None] = lambda: None

        drives.changed.connect(self._on_drives_changed)
        if self._config.drive_connected(self._drives.volumes):
            self._config.mark_drive_seen()

    # ---- settings -------------------------------------------------------------------------
    @property
    def config(self) -> SyncConfig:
        return self._config

    def _save(self) -> None:
        try:
            self._config.save()
        except OSError as exc:
            log.warning("could not save the sync settings: %s", exc)

    def _idle_for_settings(self) -> bool:
        return not self._closing and self._state in (IDLE, PREVIEW) and self._run_thread is None

    def set_library(self, path) -> bool:
        """This computer's library folder. A different one forgets that either pair was ever synced."""
        if not self._idle_for_settings():
            return False
        path = Path(path)
        old = self._config.library.path if self._config.library else None
        self._config.set_library(path, self._drives.volumes)
        if old != path:
            for key in (PAIR_REMOTE, PAIR_DRIVE):
                self._config.reset_pair(key)
        self._after_settings()
        return True

    def set_drive(self, path) -> bool:
        """The library folder on the external drive (it must be on a removable volume)."""
        if not self._idle_for_settings():
            return False
        before = self._config.drive
        self._config.set_drive(Path(path), self._drives.volumes)  # ValueError when it is not on a drive
        after = self._config.drive
        if (before.volume_uuid, before.volume_label, before.rel_path) != (after.volume_uuid, after.volume_label,
                                                                          after.rel_path):
            self._config.reset_pair(PAIR_DRIVE)
        self._config.mark_drive_seen()
        self._after_settings()
        return True

    def set_hold_days(self, days: int) -> None:
        """How long held files are kept. Takes effect at the next check (app start or after a sync)."""
        self._config.hold_days = days
        self._config.normalize()
        self._after_settings()

    def _after_settings(self) -> None:
        self._config.normalize()
        self._save()
        self._held.pop(LOCAL, None)
        self._held.pop(DRIVE, None)
        self.changed.emit()
        self.refresh_held()

    @property
    def hold_days(self) -> int:
        return self._config.hold_days

    def _on_drives_changed(self) -> None:
        if self._state == PREVIEW and self._preview and not _same_roots(self._preview.roots, self._drives.volumes):
            self.discard_preview()
        if self._config.drive_connected(self._drives.volumes):
            self._config.mark_drive_seen()
            self._save()
            self.refresh_held()
        self.changed.emit()

    # ---- tool -----------------------------------------------------------------------------
    @staticmethod
    def _look_for_tool() -> tuple[str, tuple[int, ...] | None, str]:
        try:
            _path, version = unison.local_unison()
        except unison.UnisonError as exc:
            return exc.message, None, exc.code
        return "", version, ""

    def unison_problem(self) -> str:
        """"" when Unison can be used here, else a sentence saying what is wrong."""
        if self._tool is None:
            self._tool = self._look_for_tool()
        return self._tool[0]

    @property
    def unison_version(self) -> tuple[int, ...] | None:
        self.unison_problem()
        return self._tool[1] if self._tool else None

    @property
    def tool_state(self) -> str:
        """"ok", "missing" or "too_old" (or "error": Unison is there but could not be asked)."""
        problem = self.unison_problem()
        return "ok" if not problem else (self._tool[2] if self._tool and self._tool[2] else "error")  # type: ignore[index]

    def recheck_tool(self) -> None:
        self._tool = self._look_for_tool()
        self.changed.emit()

    # ---- locations --------------------------------------------------------------------------
    def library_path(self) -> Path | None:
        return self._config.library_path(self._drives.volumes)

    def drive_path(self) -> Path | None:
        return self._config.drive_path(self._drives.volumes)

    def holder_path(self, key: str) -> Path | None:
        """The folder whose holding folder is on this computer: the library here, or the drive when it is plugged in."""
        if key == LOCAL:  # without a Sync between computers: the library the storage sync keeps, if any
            return self.library_path() or self.fallback_library()
        return self.drive_path() if key == DRIVE else None

    def other_name(self, pair_key: str) -> str:
        if pair_key == PAIR_DRIVE:
            return self._drive_name()
        return self._config.remote.display or "The other computer"

    def _drive_name(self) -> str:
        drive = self._config.drive
        return drive.volume_label or drive.volume_uuid or "The drive"

    def locations(self) -> list[Location]:
        cfg = self._config
        out = []
        lib = self.library_path()
        if cfg.library is None:
            out.append(Location(LOCAL, "This computer", cfg.machine_name, "", None, UNSET,
                                "Choose the library folder.", holder=True))
        elif lib is None:
            out.append(Location(LOCAL, "This computer", cfg.machine_name, cfg.library.display, None, PROBLEM,
                                "The library folder is not there.", holder=True))
        else:
            out.append(Location(LOCAL, "This computer", cfg.machine_name, cfg.library.display, lib, CONNECTED, "",
                                holder=True))
        out.append(self._remote_location())
        out.append(self._drive_location())
        return out

    def _remote_location(self) -> Location:
        cfg, status = self._config, self._remote
        remote = cfg.remote
        if not remote.configured:
            return Location(REMOTE, "The other computer", "", "", None, UNSET,
                            "Not set up yet. Set it up to sync with it.")
        detail = remote.host_name or remote.host
        name = remote.display
        if status.state in (R_UNKNOWN, R_CHECKING):
            state = UNKNOWN
            return Location(REMOTE, name, detail, remote.path, None, state,
                            "Looking…" if status.state == R_CHECKING else "", remote.last_seen)
        if status.state == R_AWAY:
            return Location(REMOTE, name, detail, remote.path, None, AWAY, status.message, remote.last_seen)
        if status.state == R_ERROR:
            return Location(REMOTE, name, detail, remote.path, None, PROBLEM, status.message, remote.last_seen)
        message = status.message if status.state in (R_MISSING, R_TOO_OLD, R_NO_LIBRARY) else ""
        return Location(REMOTE, name, detail, remote.path, None, CONNECTED, message, remote.last_seen)

    def _drive_location(self) -> Location:
        cfg = self._config
        drive = cfg.drive
        if not drive.configured:
            return Location(DRIVE, "The drive", "external drive", "", None, UNSET,
                            "Choose the library folder on the drive.", holder=True)
        name = self._drive_name()
        path_text = f"{name}/{drive.rel_path}" if drive.rel_path else name
        volume = find_volume(drive.volume_uuid, drive.volume_label, self._drives.volumes)
        if volume is None:
            return Location(DRIVE, name, "external drive", path_text, None, ABSENT, "Not connected",
                            drive.last_seen, holder=True)
        path = cfg.drive_path(self._drives.volumes)
        if path is None:
            return Location(DRIVE, name, "external drive", path_text, None, PROBLEM,
                            "The library folder is not on the drive.", drive.last_seen, holder=True)
        return Location(DRIVE, name, "external drive", path_text, path, CONNECTED, "", drive.last_seen, holder=True)

    def held_stats(self, key: str) -> HeldStats | None:
        """What a holding folder keeps, as last counted; None while not known (never counted, or away)."""
        return self._held.get(key)

    # ---- pairs ------------------------------------------------------------------------------
    def pair_title(self, key: str) -> str:
        return f"{self.other_name(key)} ↔ This computer"

    def pairs(self) -> list[PairInfo]:
        out = []
        for key in (PAIR_REMOTE, PAIR_DRIVE):
            state = self._config.pair(key)
            out.append(PairInfo(key, self.pair_title(key), self.other_name(key), state.first_done, state.last_sync,
                                state.last_summary, state.rate, self.blocker(key)))
        return out

    def _partly_kept(self, pair_key: str) -> bool:
        """True when storage sync keeps only part of a library on this computer (chosen folders, previews only,
        also after it was turned off) and this pair's folder here is that library, or lies inside or around it."""
        try:
            other = self.partly_kept_library()
        except Exception:
            return True  # cannot tell: the safe answer
        if other is None:
            return False
        roots = [self.library_path()] + ([self.drive_path()] if pair_key == PAIR_DRIVE else [])
        return any(root is not None and _overlapping(other, root) for root in roots)

    def blocker(self, key: str) -> str:
        """Why Sync now cannot be used for this pair right now, as a short phrase; "" when it can."""
        if self._state != IDLE:
            return "busy"
        if self.unison_problem():
            return "Unison is not installed here" if self._tool[2] == "missing" else "Unison here is too old"  # type: ignore[index]
        if self._config.library is None:
            return "choose the library folder first"
        if self.library_path() is None:
            return "the library folder is not there"
        if self._partly_kept(key):
            # Unison would read the folders that are not kept here as deleted and remove them on the other side.
            return "this computer keeps only part of the library (Storage sync)"
        if key == PAIR_DRIVE:
            if not self._config.drive.configured:
                return "choose the library folder on the drive in Settings"
            drive = self._drive_location()
            if drive.status == ABSENT:
                return "plug the drive in to sync"
            if drive.status != CONNECTED:
                return "the library folder is not on the drive"
            return ""
        remote = self._config.remote
        if not remote.configured:
            return "set up the other computer first"
        state = self._remote.state
        if state == R_CHECKING:
            return "looking at the other computer"
        if state == R_AWAY:
            return "can't be reached"
        if state == R_MISSING:
            return "Unison is missing there"
        if state == R_TOO_OLD:
            return "Unison there is too old"
        if state == R_NO_LIBRARY:
            return "its library folder was not found"
        if state == R_ERROR:
            return "the other computer gave an error"
        return ""

    def needs_first_choice(self, key: str) -> bool:
        return not self._config.pair(key).first_done

    # ---- state ------------------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def running(self) -> bool:
        """A sync is changing files (the comparison alone does not count)."""
        return self._state in (RUNNING, CANCELLING) and self._phase == "apply"

    @property
    def pair_key(self) -> str:
        return "" if self._state == IDLE else self._pair_key

    @property
    def phase_text(self) -> str:
        return self._phase_text

    @property
    def preview(self) -> PreviewData | None:
        return self._preview

    @property
    def progress(self) -> unison.Progress | None:
        return self._progress

    @property
    def last_result(self) -> SyncOutcome | None:
        return self._last_result

    @property
    def remote_status(self) -> RemoteStatus:
        return self._remote

    @property
    def busy(self) -> bool:
        return self._task_thread is not None

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.stateChanged.emit(state)

    # ---- short tasks --------------------------------------------------------------------------
    def _start_task(self, kind: str, work: Callable[[], tuple[bool, str, object]], *, queue: bool = False) -> bool:
        """Run ``work`` on a thread; its ``(ok, message, payload)`` comes back as ``taskDone``. When another task is
        running and ``queue`` is set, it runs after that one (a queued task of the same kind is replaced, except a
        restore: every restore asked for runs, in order)."""
        if self._closing:
            return False
        if self._task_thread is not None:
            if queue:
                keep = self._queued if kind == "restore" else [q for q in self._queued if q[0] != kind]
                self._queued = keep + [(kind, work)]
                return True
            return False
        guard = self._guard

        def run() -> None:
            try:
                ok, message, payload = work()
            except unison.UnisonError as exc:
                ok, message, payload = False, exc.message, None
            except (SshError, held.HeldError) as exc:
                ok, message, payload = False, exc.message, None
            except Exception as exc:  # never leave the page waiting
                ok, message, payload = False, str(exc) or type(exc).__name__, None
            try:
                guard.emit("taskDone", kind, ok, message, payload)
            except RuntimeError:
                pass

        self._task_thread = threading.Thread(target=run, name=f"fotothiki-sync-{kind}", daemon=True)
        self._task_thread.start()
        self.busyChanged.emit(True)
        return True

    def _on_task_done(self, kind: str, ok: bool, message: str, payload: object) -> None:
        thread, self._task_thread = self._task_thread, None
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        if kind == "remote":
            self._finish_remote(ok, payload)
        elif kind in ("stats", "expire"):
            if ok and isinstance(payload, dict):
                self._held.update(payload)
                self.heldChanged.emit()
        elif kind == "load":
            key, batches = payload if ok else (message.partition("\n")[0], [])
            error = "" if ok else message.partition("\n")[2]
            self.heldLoaded.emit(key, list(batches), error)
        elif kind == "restore":
            if ok:
                key, restored = payload  # type: ignore[misc]
                self._after_restore(key, restored)
            else:
                self.taskFinished.emit("restore", False, message)
        elif kind == "empty":
            if ok:
                key, files, size = payload  # type: ignore[misc]
                self._held[key] = HeldStats(0, 0)
                self.heldEmptied.emit(key, files, size)
                self.heldChanged.emit()
            else:
                self.taskFinished.emit("empty", False, message)
        elif kind == "setup":
            self._finish_setup(ok, message, payload)
        else:
            self.taskFinished.emit(kind, ok, message)
        self.busyChanged.emit(self._task_thread is not None)
        if self._queued and self._task_thread is None:
            next_kind, work = self._queued.pop(0)
            self._start_task(next_kind, work)

    # ---- the other computer -------------------------------------------------------------------
    def _target(self) -> SshTarget | None:
        remote = self._config.remote
        return SshTarget(remote.host, remote.user, remote.port or SSH_PORT) if remote.configured else None

    def scan_source(self) -> otherscan.Source | None:
        """The other computer as the People tab's "use its scan" button needs it; None without one."""
        remote = self._config.remote
        if not remote.configured:
            return None
        return otherscan.Source(name=remote.display, target=self._target(), remote_library=remote.path,
                                local_library=self.library_path())

    def check_remote(self) -> bool:
        """Look at the other computer on a worker thread: reachable, Unison there, its holding folder."""
        target = self._target()
        version = self.unison_version
        if target is None or self._closing or version is None:
            return False
        if self._state in (CHECKING, RUNNING, CANCELLING):
            return False  # the run's own probe reports instead
        path, label = self._config.remote.path, self._config.remote.display

        def work() -> tuple[bool, str, object]:
            status, stats = probe_remote(target, path, version, label)
            return True, "", (status, stats)

        self._remote_looked = True
        self._remote = RemoteStatus(R_CHECKING)
        started = self._start_task("remote", work, queue=True)
        self.changed.emit()
        return started

    def look_at_remote_once(self) -> None:
        """The page asks this when it is shown: one look per session unless it is asked again."""
        if not self._remote_looked:
            self.check_remote()

    def _finish_remote(self, ok: bool, payload: object) -> None:
        if not ok or not isinstance(payload, tuple):
            self._remote = RemoteStatus(R_ERROR, "The other computer could not be checked.")
        else:
            self._apply_remote(*payload)
        self.changed.emit()
        self.heldChanged.emit()

    def _apply_remote(self, status: RemoteStatus, stats: HeldStats | None) -> None:
        self._remote = status
        if status.state in (R_OK, R_MISSING, R_TOO_OLD, R_NO_LIBRARY):
            remote = self._config.remote
            remote.host_name = status.host_name or remote.host_name
            self._config.mark_remote_seen()
            self._save()
        if stats is not None:
            self._held[REMOTE] = stats
        elif status.state in (R_AWAY, R_ERROR):
            self._held.pop(REMOTE, None)

    def set_remote(self, host: str, user: str, path: str, name: str = "", password: str = "",
                   trusted: HostKey | None = None) -> None:
        """Set up the other computer: make this app's key, install it with the login password (typed once, not
        kept), then look at the other computer. The answer is ``remoteSetupFinished``.

        A computer this one has not used before is not contacted with the password: ``remoteKeyQuestion`` carries
        its key (state "new"); the dialog asks the user and calls this again with ``trusted`` set to that key.
        A saved key that no longer matches comes back as state "changed". Nothing is saved without the user."""
        host, user = host.strip(), user.strip()
        path = path.strip() or self._config.remote.path
        name = name.strip()
        if self._closing or self._state not in (IDLE, PREVIEW):
            self.remoteSetupFinished.emit(False, "Wait until the sync is finished.")
            return
        version = self.unison_version
        if not host or not user:
            self.remoteSetupFinished.emit(False, "Enter the other computer's name or address and your user name there.")
            return
        if not path:
            self.remoteSetupFinished.emit(False, "Enter the folder that holds the photos on that computer.")
            return
        target = SshTarget(host, user, SSH_PORT)
        label = name or host

        def work() -> tuple[bool, str, object]:
            sshsetup.ensure_key(target.key_file)
            try:
                check = sshsetup.confirm_host(target, trusted) if trusted else sshsetup.check_host(target)
                if check.state != sshsetup.KNOWN:
                    return False, "", check
                try:
                    sshsetup.test_connection(target)
                except HostKeyChanged:
                    raise
                except SshError as exc:
                    if not password:
                        if isinstance(exc, sshsetup.KeyNotAccepted):
                            raise SshError("The login password of that computer is needed once, to install this "
                                           "app's key.") from exc
                        raise
                    sshsetup.install_key(target, password)
                    sshsetup.test_connection(target)
            except HostKeyChanged as exc:
                try:
                    return False, "", sshsetup.changed_check(target)
                except SshError:
                    raise exc from None
            status, stats = probe_remote(target, path, version or unison.MIN_VERSION, label)
            if status.state in (R_AWAY, R_ERROR):
                return False, status.message, None
            return True, "", (host, user, path, name, status, stats)

        self._start_task("setup", work)

    def forget_host_key(self, host: str, user: str) -> None:
        """Drop the saved key of that computer (the user asked); the next ``set_remote`` asks about it again."""
        sshsetup.forget_host_key(SshTarget(host.strip(), user.strip(), SSH_PORT))

    def _finish_setup(self, ok: bool, message: str, payload: object) -> None:
        if isinstance(payload, HostCheck):
            self.remoteKeyQuestion.emit(payload)
            return
        if ok:
            host, user, path, name, status, stats = payload  # type: ignore[misc]
            remote = self._config.remote
            changed_machine = (remote.host, remote.user, remote.path) != (host, user, path)
            remote.host, remote.user, remote.path, remote.name, remote.port = host, user, path, name, SSH_PORT
            if changed_machine:
                if self._preview is not None and self._preview.pair_key == PAIR_REMOTE:
                    self.discard_preview()
                self._config.reset_pair(PAIR_REMOTE)
                self._held.pop(REMOTE, None)
            self._remote_looked = True
            self._apply_remote(status, stats)
            self._save()
            self.changed.emit()
            self.heldChanged.emit()
            message = status.message
        self.remoteSetupFinished.emit(ok, message)

    # ---- preview --------------------------------------------------------------------------------
    def can_start(self, pair_key: str) -> bool:
        return not self._closing and self._state == IDLE and self._task_thread is None and not self.blocker(pair_key)

    def start_preview(self, pair_key: str, force: str | None = None) -> bool:
        """Compare this pair's two sides and show what a sync would do. Nothing is changed. A pair that was
        never synced is first asked about (``firstChoiceNeeded``) and then started with ``force`` "a" (this
        computer is right) or "b" (the other side is right)."""
        if force not in (None, unison.A, unison.B) or pair_key not in (PAIR_REMOTE, PAIR_DRIVE):
            return False
        if not self.can_start(pair_key):
            return False
        if force is None and self.needs_first_choice(pair_key):
            self.firstChoiceNeeded.emit(pair_key)
            return False
        library = self.library_path()
        drive_path = self.drive_path() if pair_key == PAIR_DRIVE else None
        if library is None or (pair_key == PAIR_DRIVE and drive_path is None):
            return False
        volumes = self._drives.volumes
        try:
            roots = tuple(_Root.capture(path, volumes) for path in (library, drive_path) if path is not None)
        except OSError:
            return False
        read_volumes = self._drives.read_current
        a = unison.Side("This computer", library, self._config.machine_name)
        other = self.other_name(pair_key)
        target = self._target() if pair_key == PAIR_REMOTE else None
        drive_host = safe_host_name(self._drive_name())
        remote_path = self._config.remote.path
        version = self.unison_version or unison.MIN_VERSION
        rate = self._config.pair(pair_key).rate
        now = self._now
        self._cancel.clear()
        self._pair_key, self._phase, self._phase_text = pair_key, "preview", ""
        self._preview, self._progress = None, None
        guard = self._guard
        cancel = self._cancel
        last = [0.0]

        def on_status(text: str) -> None:
            moment = time.monotonic()
            if moment - last[0] >= PROGRESS_INTERVAL:
                last[0] = moment
                guard.emit("phase", text)

        def work() -> _Done:
            done = _Done("preview", pair_key)
            run = None
            if target is not None:
                status, stats = probe_remote(target, remote_path, version, other)
                done.remote = status
                if stats is not None:
                    done.held[REMOTE] = stats
                if not status.usable:
                    code = {R_AWAY: "unreachable", R_MISSING: "missing", R_TOO_OLD: "too_old"}.get(status.state, "fatal")
                    done.error = (code, status.message or AWAY_TEXT)
                    return done
                b = unison.Side(other, PurePosixPath(status.abs_path), status.host_name, target, status.unison_path,
                                status.home)
                pair = unison.Pair(a, b)
                run = unison.make_remote_runner(target)
            else:
                assert drive_path is not None
                pair = unison.Pair(a, unison.Side(other, drive_path, drive_host), fat=True)
            if cancel.is_set():
                done.cancelled = True
                return done
            guard.emit("phase", "Contacting the other side" if target is not None else "Looking at the folders")
            _check_roots(roots, read_volumes())
            pv = unison.preview(pair, cancel=cancel, on_status=on_status, run_remote=run)
            if pv.no_archive and force is None:
                done.first_choice = True
                return done
            plan = unison.expand_plan(unison.plan(pv, force=force), pair, run)
            done.preview = PreviewData(pair_key, pair, plan, force, other, now(), rate, roots)
            return done

        self._begin_run(work)
        self._set_state(CHECKING)
        return True

    def _begin_run(self, work: Callable[[], _Done]) -> None:
        guard = self._guard
        phase, pair_key = self._phase, self._pair_key

        def run() -> None:
            started = time.monotonic()
            try:
                done = work()
            except unison.UnisonError as exc:
                done = _Done(phase, pair_key, cancelled=exc.code == "cancelled", error=(exc.code, exc.message))
            except Exception as exc:
                done = _Done(phase, pair_key, error=("fatal", str(exc) or type(exc).__name__))
            done.seconds = time.monotonic() - started
            try:
                guard.emit("runDone", done)
            except RuntimeError:
                pass

        self._run_thread = threading.Thread(target=run, name=f"fotothiki-sync-{phase}", daemon=True)
        self._run_thread.start()

    def cancel(self) -> None:
        """Stop the comparison or the sync. What was copied stays; the rest comes up again next time."""
        if self._state in (CHECKING, RUNNING):
            self._cancel.set()
            self._set_state(CANCELLING)

    def discard_preview(self) -> None:
        if self._state == PREVIEW:
            self._preview = None
            self._set_state(IDLE)
            self.previewChanged.emit()

    # ---- conflicts -------------------------------------------------------------------------------
    def set_choice(self, path: str, side: str | None) -> None:
        """For a file changed on both sides: ``side`` ("a" this computer, "b" the other) whose version wins, or
        None to leave it for the next sync."""
        data = self._preview
        if self._state != PREVIEW or data is None or side not in (None, unison.A, unison.B):
            return
        if path not in {c.path for c in data.conflicts}:
            return
        data.choices[path] = side
        self.previewChanged.emit()

    def choices(self) -> dict[str, str]:
        data = self._preview
        return {p: s for p, s in data.choices.items() if s} if data else {}

    # ---- apply ----------------------------------------------------------------------------------
    def apply(self) -> bool:
        """Do what the preview shows (and the conflicts that were decided)."""
        data = self._preview
        if self._closing or self._state != PREVIEW or data is None or self._run_thread is not None:
            return False
        if (not _same_roots(data.roots, self._drives.volumes)
                or self.library_path() != data.pair.a.path
                or (data.pair_key == PAIR_DRIVE and self.drive_path() != data.pair.b.path)):
            self.discard_preview()
            return False
        if self._task_thread is not None or self._partly_kept(data.pair_key):  # changed since the comparison
            return False
        read_volumes = self._drives.read_current
        pair, plan = data.pair, data.plan
        choices = {p: s for p, s in data.choices.items() if s}
        roots = self._local_roots()
        days = self._config.hold_days
        remote = (pair.b.ssh, pair.b.path.as_posix()) if pair.b.ssh is not None else None
        guard = self._guard
        cancel = self._cancel
        cancel.clear()
        self._pair_key, self._phase, self._progress = data.pair_key, "apply", None
        last = [0.0]
        newest: list[unison.Progress] = []

        def on_progress(p: unison.Progress) -> None:
            newest[:] = [p]
            moment = time.monotonic()
            if moment - last[0] < PROGRESS_INTERVAL:
                return
            last[0] = moment
            guard.emit("progress", p)

        def work() -> _Done:
            done = _Done("apply", data.pair_key)
            # Refuse before both Unison and holding-folder maintenance on a replacement drive.
            _check_roots(data.roots, read_volumes())
            if plan.is_empty and not plan.force and not plan.no_archive:
                done.cancelled = cancel.is_set()
                done.matched = not done.cancelled
                return done
            try:
                result = unison.apply(pair, force=plan.force, choices=choices, auto_paths=plan.auto_paths,
                                      cancel=cancel, on_progress=on_progress)
            finally:
                self._housekeeping(done, roots, days, remote)
            done.result = result
            done.cancelled = result.cancelled
            done.done_bytes = newest[0].done_bytes if newest else 0
            return done

        self._begin_run(work)
        self._set_state(RUNNING)
        return True

    def _local_roots(self) -> dict[str, Path]:
        roots = {}
        for key in (LOCAL, DRIVE):
            path = self.holder_path(key)
            if path is not None:
                roots[key] = path
        return roots

    @staticmethod
    def _housekeeping(done: _Done, roots: dict[str, Path], days: int, remote: tuple[SshTarget, str] | None) -> None:
        """After a sync (any way it ended): remove what has been held long enough here, count what is held
        (here and, read-only, on the other computer)."""
        now = datetime.now()
        for key, root in roots.items():
            try:
                held.expire(root, days, now, storage_incoming=False)  # the storage sync's own is its to seal
                files, size = held.stats(root)
                done.held[key] = HeldStats(files, size)
            except (OSError, held.HeldError):
                continue
        if remote is not None:
            try:
                target, path = remote
                files, size = held.remote_stats(unison.make_remote_runner(target, timeout=PROBE_TIMEOUT), path)
                done.held[REMOTE] = HeldStats(files, size)
            except (unison.UnisonError, held.HeldError, OSError):
                pass

    # ---- run finished -----------------------------------------------------------------------------
    def _on_progress(self, progress: unison.Progress) -> None:
        if self._state in (RUNNING, CANCELLING) and not self._closing:
            self._progress = progress
            self.progressChanged.emit(progress)

    def _on_phase(self, text: str) -> None:
        if self._state in (CHECKING, CANCELLING) and not self._closing:
            self._phase_text = text
            self.phaseChanged.emit(text)

    def _on_run_done(self, done: _Done) -> None:
        thread, self._run_thread = self._run_thread, None
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        if done.remote is not None:
            self._apply_remote(done.remote, done.held.get(REMOTE))
        self._held.update({k: v for k, v in done.held.items() if k != REMOTE or done.remote is None})
        if done.phase == "preview":
            self._finish_preview(done)
        else:
            self._finish_apply(done)
        self.changed.emit()
        self.heldChanged.emit()
        if self._queued and self._task_thread is None:
            kind, work = self._queued.pop(0)
            self._start_task(kind, work)

    def _finish_preview(self, done: _Done) -> None:
        self._phase_text = ""
        if done.cancelled:
            self._set_state(IDLE)
            return
        if done.error is not None:
            _code, message = done.error
            self._last_result = SyncOutcome("preview", done.pair_key, False, False, message)
            self._set_state(IDLE)
            self.syncFinished.emit(self._last_result)
            return
        if done.first_choice:
            self._set_state(IDLE)
            self.firstChoiceNeeded.emit(done.pair_key)
            return
        if done.preview is not None and not _same_roots(done.preview.roots, self._drives.volumes):
            self._set_state(IDLE)
            return
        self._preview = done.preview
        self._last_result = None
        self._set_state(PREVIEW)
        self.previewChanged.emit()

    def _finish_apply(self, done: _Done) -> None:
        data, self._preview = self._preview, None
        pair_key = done.pair_key
        result = done.result
        days = self._config.hold_days
        paths: list[str] = []
        if done.error is not None:
            outcome = SyncOutcome("sync", pair_key, False, False, done.error[1])
        elif done.matched and data is not None:
            outcome = SyncOutcome("sync", pair_key, True, False, f"{data.pair.b.label}: everything matched.",
                                  "everything matched")
            self._config.mark_synced(pair_key, outcome.summary, self._now())
            self._save()
        elif result is None:
            outcome = SyncOutcome("sync", pair_key, False, done.cancelled, "The sync did not run.")
        else:
            outcome = self._outcome(pair_key, result, days, data)
            paths = self._changed_paths(data, result)
            if outcome.ok or (result.finished and not result.fatal and not result.cancelled):
                self._config.mark_synced(pair_key, outcome.summary, self._now())
                self._remember_rate(pair_key, done)
                self._save()
        self._last_result = outcome
        self._set_state(IDLE)
        self.syncFinished.emit(outcome)
        if paths:
            self.pathsChanged.emit(paths)

    def _outcome(self, pair_key: str, result: unison.Result, days: int, data: PreviewData | None) -> SyncOutcome:
        other = data.other if data else self.other_name(pair_key)
        summary = summarise(result, days)
        skipped, failed = tuple(result.skipped), tuple(result.failed)
        counts = dict(copied=result.copied, deleted=result.deleted, skipped=skipped, failed=failed)
        if result.cancelled:
            message = f"Sync with {other} stopped. What was copied stays; the rest comes up again next time."
            return SyncOutcome("sync", pair_key, False, True, message, summary, **counts)
        if result.fatal or not result.finished:
            return SyncOutcome("sync", pair_key, False, False, result.fatal or "The sync did not finish.", summary,
                               **counts)
        message = f"Synced {other}: {summary}."
        return SyncOutcome("sync", pair_key, not failed, False, message, summary, **counts)

    def _remember_rate(self, pair_key: str, done: _Done) -> None:
        if done.done_bytes >= MIN_RATE_BYTES and done.seconds >= MIN_RATE_SECONDS:
            self._config.set_rate(pair_key, done.done_bytes / done.seconds)

    def _changed_paths(self, data: PreviewData | None, result: unison.Result) -> list[str]:
        """Absolute paths on this computer (this library, and the drive when it is a side) that a sync changed."""
        if data is None:
            return []
        out: list[str] = []
        pair = data.pair

        def add(side: unison.Side, rels: list[str]) -> None:
            if side.remote:
                return
            out.extend(str(side.path / rel) for rel in rels)

        add(pair.a, [*result.copied_to_a, *result.deleted_on_a, *result.props_on_a])
        add(pair.b, [*result.copied_to_b, *result.deleted_on_b, *result.props_on_b])
        return out

    # ---- the holding folders ------------------------------------------------------------------------
    def start_maintenance(self) -> None:
        """At app start: remove what was held long enough, and count what is held. Off the UI thread, never during
        a sync."""
        self.refresh_held(expire=True)

    def refresh_held(self, expire: bool = False) -> None:
        if self._closing or self._state in (CHECKING, RUNNING, CANCELLING):
            return
        if expire and self.expire_hold_off():  # a storage sync is filling the holding folder: only count
            expire = False
        roots = self._local_roots()
        if not roots:
            return
        days = self._config.hold_days
        kind = "expire" if expire else "stats"

        def work() -> tuple[bool, str, object]:
            counted: dict[str, HeldStats] = {}
            for key, root in roots.items():
                try:
                    if expire:
                        held.expire(root, days, datetime.now(), storage_incoming=False)
                    files, size = held.stats(root)
                    counted[key] = HeldStats(files, size)
                except (OSError, held.HeldError):
                    continue
            return True, "", counted

        self._start_task(kind, work, queue=True)

    def load_held(self, key: str) -> bool:
        """List a holding folder's batches (``heldLoaded``). For the other computer this reads over ssh."""
        if self._closing:
            return False
        remote_path = self._remote.abs_path
        target = self._target()
        root = self.holder_path(key)

        def work() -> tuple[bool, str, object]:
            try:
                if key == REMOTE:
                    if target is None or not remote_path:
                        raise held.HeldError("The other computer has not been reached yet.")
                    batches = held.remote_batches(unison.make_remote_runner(target, timeout=PROBE_TIMEOUT),
                                                  remote_path)
                else:
                    if root is None:
                        raise held.HeldError("That location is not available now.")
                    batches = held.batches(root)
            except (unison.UnisonError, held.HeldError, OSError) as exc:
                text = getattr(exc, "message", "") or str(exc)
                return False, f"{key}\n{text}", None
            return True, "", (key, batches)

        return self._start_task("load", work, queue=True)

    def can_modify_held(self, key: str) -> bool:
        """Restore and Empty now exist only where the files are: this computer, and the drive when it is here."""
        return key in (LOCAL, DRIVE) and self.holder_path(key) is not None and self._state == IDLE

    def restore_held(self, key: str, batch: str, rels: list[str]) -> bool:
        """Put held files back where they were (never over a file that is there now). ``heldRestored`` follows."""
        root = self.holder_path(key)
        if self._closing or not self.can_modify_held(key) or root is None:
            return False

        def work() -> tuple[bool, str, object]:
            total = held.Restored()
            for rel in rels:
                one = held.restore(root, batch, rel)
                total.restored.extend(one.restored)
                total.clashes.extend(one.clashes)
                total.failed.extend(one.failed)
            return True, "", (key, total)

        return self._start_task("restore", work, queue=True)

    def _after_restore(self, key: str, restored: held.Restored) -> None:
        root = self.holder_path(key)
        self.heldRestored.emit(key, restored)
        if restored.restored and root is not None:
            self.pathsChanged.emit([str(root / rel) for rel in restored.restored])
        self.refresh_held()  # the numbers are recounted on a worker

    def empty_held(self, key: str) -> bool:
        """Remove everything a holding folder keeps, for good. Only for the folders on this computer."""
        root = self.holder_path(key)
        if self._closing or not self.can_modify_held(key) or root is None:
            return False

        def work() -> tuple[bool, str, object]:
            files, size = held.empty(root)
            return True, "", (key, files, size)

        return self._start_task("empty", work, queue=True)

    # ---- shutdown -----------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Cancel a sync and wait (bounded) for the worker threads."""
        self._closing = True
        self._guard.close()
        self._cancel.set()
        deadline = time.monotonic() + SHUTDOWN_WAIT
        for thread in (self._run_thread, self._task_thread):
            if thread is not None and thread.is_alive():
                thread.join(max(0.0, deadline - time.monotonic()))


__all__ = [
    "ABSENT", "AWAY", "CANCELLING", "CHECKING", "CONNECTED", "DEFAULT_RATE", "DRIVE", "HeldStats", "IDLE", "LOCAL",
    "Location", "PAIR_DRIVE", "PAIR_REMOTE", "PREVIEW", "PairInfo", "PreviewData", "PROBLEM", "REMOTE", "RUNNING",
    "RemoteStatus", "SyncManager", "SyncOutcome", "UNKNOWN", "UNSET", "human_size", "probe_remote", "summarise",
]  # fmt: skip
