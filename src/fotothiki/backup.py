"""The one object every backup widget talks to.

It owns the backup settings (marks, connection), finds out whether the server and repository
can be used, runs backups and restores on worker threads, and keeps the list of earlier backups.
Nothing here touches the network or runs restic at construction or at app start.

Worker threads never touch Qt objects or the config: they emit signals of a small relay that lives on
the manager's thread, and the manager applies the results there.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .core import restic as restic_mod
from .core import legacy, secrets, sshsetup
from .core.backup_config import BackupConfig, FolderRef, FolderStats, resolve
from .core.restic import Repo, Restic, ResticError, Snapshot
from .core.sshsetup import HostCheck, HostKey, HostKeyChanged, SshError, SshTarget
from .drives import VolumeMonitor
from .relay_guard import RelayGuard

log = logging.getLogger(__name__)

SECRET_NAME = "repository-password"
OVERRIDE_ENV = "FOTOTHIKI_BACKUP_REPO"
SHUTDOWN_WAIT = 20.0  # seconds shutdown() waits for the worker threads
PROGRESS_INTERVAL = 0.2  # at most ~5 progress signals per second
_PROBE_PASSWORD = "fotothiki-probe"  # never a real password: only tells "no repository" from "wrong password"

IDLE, RUNNING, CANCELLING = "idle", "running", "cancelling"


# ---------------------------------------------------------------------------------------------
# Data


@dataclass(frozen=True)
class FolderEntry:
    ref: FolderRef
    path: Path | None  # where it is now; None while the drive is away
    available: bool
    stats: FolderStats
    excluded_count: int


@dataclass(frozen=True)
class RunProgress:
    folder_index: int  # 1-based, among the folders this run backs up
    folder_count: int
    folder: str  # display name of the current folder
    percent: float  # 0..100 over the whole run
    files_done: int  # the file and byte numbers are for the current folder
    total_files: int
    bytes_done: int
    total_bytes: int
    seconds_remaining: int | None


@dataclass(frozen=True)
class RunResult:
    kind: str  # "backup" | "restore"
    ok: bool
    cancelled: bool
    message: str  # one sentence for the user
    backed_up: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()  # display names of folders that were not connected
    warnings: tuple[str, ...] = ()
    added: int = 0  # bytes uploaded


@dataclass(frozen=True)
class Run:
    run_id: str
    time: datetime
    host: str
    snapshots: tuple[Snapshot, ...]


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str
    fingerprint: str
    repository: str  # "missing" | "present" | ""
    key: HostCheck | None = None  # set when the server's key needs the user's eyes: state "new" or "changed"


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{n} B"


def group_runs(snapshots: Iterable[Snapshot]) -> list[Run]:
    """Snapshots of one run grouped by run id, newest run first. A snapshot without a run id is a run."""
    groups: dict[str, list[Snapshot]] = {}
    for snap in snapshots:
        groups.setdefault(snap.run_id or snap.id, []).append(snap)
    runs = []
    for run_id, snaps in groups.items():
        snaps.sort(key=lambda s: str(s.path))
        runs.append(Run(run_id, max(s.time for s in snaps), snaps[0].host, tuple(snaps)))
    runs.sort(key=lambda r: r.time, reverse=True)
    return runs


def overall_percent(done: int, current_done: int, current_total: int, later: list[int], fallback: float) -> float:
    """Percent of a whole run, by bytes. ``later`` holds the sizes of the folders still to come as
    they were at their last backup (0 = never backed up: assumed to be as large as the average)."""
    sizes = [s for s in [current_total, *later] if s > 0]
    if current_total <= 0 or not sizes:
        return max(0.0, min(100.0, fallback / (1 + len(later))))
    average = sum(sizes) / len(sizes)
    total = done + current_total + sum(s if s > 0 else average for s in later)
    return max(0.0, min(100.0, (done + min(current_done, current_total)) / total * 100.0))


def _overlaps(a: Path, b: Path) -> bool:
    """True when ``a`` equals, is inside, or contains ``b`` (pure path comparison)."""
    return a == b or b in a.parents or a in b.parents


class _Relay(QObject):
    """Lives on the manager's thread; worker threads emit, Qt queues the call over."""

    progress = Signal(object)  # RunProgress
    folderDone = Signal(object, object)  # FolderRef, FolderStats
    runDone = Signal(object)  # RunResult
    taskDone = Signal(str, bool, str, object)  # kind, ok, message, payload


# ---------------------------------------------------------------------------------------------


class BackupManager(QObject):
    changed = Signal()
    runStateChanged = Signal(str)
    progressChanged = Signal(object)
    runFinished = Signal(object)
    historyChanged = Signal()
    probeFinished = Signal(object)
    taskFinished = Signal(str, bool, str)
    busyChanged = Signal(bool)

    def __init__(
        self,
        drives: VolumeMonitor,
        config: BackupConfig | None = None,
        parent: QObject | None = None,
        protected: Callable[[], Iterable[Path]] | None = None,
    ):
        """``protected`` returns folders a restore must never write into (the app's mapped photo roots)."""
        super().__init__(parent)
        self._drives = drives
        self._config = config if config is not None else BackupConfig.load()
        self._protected = protected or (lambda: ())
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.progress.connect(self._on_progress)
        self._relay.folderDone.connect(self._on_folder_done)
        self._relay.runDone.connect(self._on_run_done)
        self._relay.taskDone.connect(self._on_task_done)

        self._tool_problem: str | None = None  # None = not looked at yet
        self._has_password: bool | None = None
        self._fingerprint: tuple[tuple[str, int], str] | None = None
        self._probed: tuple[str, str, int] | None = None  # host, user, port of the last good probe
        self._probe_args: tuple[str, str, int] = ("", "", 23)

        self._state = IDLE
        self._run_kind = "backup"
        self._last_result: RunResult | None = None
        self._cancel = threading.Event()
        self._run_thread: threading.Thread | None = None
        self._task_thread: threading.Thread | None = None
        self._snapshots: list[Snapshot] = []
        self._runs: list[Run] = []
        self._stored_size: int | None = None
        self._closing = False

        drives.changed.connect(self.changed)

    # ---- settings and marks -----------------------------------------------------------------
    @property
    def config(self) -> BackupConfig:
        return self._config

    def status(self, path) -> str:
        return self._config.status(Path(path))

    def include(self, path) -> None:
        self._mark(lambda: self._config.include(Path(path), self._drives.volumes))

    def exclude(self, path) -> None:
        self._mark(lambda: self._config.exclude(Path(path), self._drives.volumes))

    def clear(self, path) -> None:
        self._mark(lambda: self._config.clear(Path(path)))

    def folder_moved(self, old, new) -> None:
        """A folder was renamed or moved: its backup marks follow it."""
        if self._config.remap(Path(old), Path(new), self._drives.volumes):
            self._save()
            self.changed.emit()

    def _mark(self, action: Callable[[], None]) -> None:
        before = (list(self._config.included), list(self._config.excluded))
        action()
        if (self._config.included, self._config.excluded) == before:
            return
        self._save()
        self.changed.emit()

    def _save(self) -> None:
        try:
            self._config.save()
        except OSError as exc:
            log.warning("could not save the backup settings: %s", exc)

    def folders(self) -> list[FolderEntry]:
        volumes = self._drives.volumes
        entries = []
        for ref in self._config.included:
            path = resolve(ref, volumes)
            entries.append(
                FolderEntry(ref, path, path is not None, self._config.stats_for(ref), self._config.excluded_count(ref))
            )
        return entries

    # ---- tool ---------------------------------------------------------------------------------
    def restic_problem(self) -> str:
        """"" when restic is usable, else a sentence saying what is wrong."""
        if self._tool_problem is None:
            self._tool_problem = self._look_for_tool()
        return self._tool_problem

    @staticmethod
    def _look_for_tool() -> str:
        binary = restic_mod.find_restic()
        if binary is None:
            return "restic is not installed."
        try:
            version = restic_mod.restic_version(binary)
        except ResticError as exc:
            return exc.message
        if version < restic_mod.MIN_VERSION:
            have = ".".join(map(str, version[:2]))
            need = ".".join(map(str, restic_mod.MIN_VERSION[:2]))
            return f"restic {have} is too old; {need} or newer is needed."
        return ""

    def recheck_tool(self) -> None:
        self._tool_problem = self._look_for_tool()
        self.changed.emit()

    # ---- connection ---------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        located = self._config.connected or bool(os.environ.get(OVERRIDE_ENV))
        return located and self._password_stored()

    def _password_stored(self) -> bool:
        if self._has_password is None:
            try:
                self._has_password = bool(secrets.get_secret(SECRET_NAME))
            except Exception:
                self._has_password = False
        return self._has_password

    def fingerprint(self) -> str:
        cfg = self._config
        if not cfg.host or os.environ.get(OVERRIDE_ENV):
            return ""
        key = (cfg.host, cfg.port)
        if self._fingerprint is None or self._fingerprint[0] != key:
            try:
                found = sshsetup.host_fingerprint(SshTarget(cfg.host, cfg.user, cfg.port)) or ""
            except SshError:
                found = ""
            self._fingerprint = (key, found)
        return self._fingerprint[1]

    def disconnect(self) -> None:
        """Forget the server and the password on this computer. Nothing is deleted remotely."""
        self._config.host = ""
        self._config.user = ""
        self._config.port = sshsetup.DEFAULT_PORT
        self._save()
        try:
            secrets.delete_secret(SECRET_NAME)
        except Exception as exc:
            log.warning("could not remove the stored password: %s", exc)
        self._has_password = False
        self._fingerprint = None
        self._probed = None
        self._snapshots, self._runs, self._stored_size = [], [], None
        self.changed.emit()
        self.historyChanged.emit()

    def _location_and_ssh(self, host: str, user: str, port: int) -> tuple[str, tuple[str, ...]]:
        override = os.environ.get(OVERRIDE_ENV)
        if override:
            return override, ()
        target = SshTarget(host, user, port)
        location = restic_mod.sftp_location(user, host, port, self._config.repo_dir)
        return location, tuple(sshsetup.ssh_options(target))

    def _repo(self) -> Repo:
        """The repository this computer is connected to. Reads the keychain: call from a worker thread."""
        cfg = self._config
        location, ssh = self._location_and_ssh(cfg.host, cfg.user, cfg.port)
        password = secrets.get_secret(SECRET_NAME) or ""
        return Repo(location, password, ssh, cfg.host_name)

    # ---- short tasks --------------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._task_thread is not None

    def _start_task(self, kind: str, work: Callable[[], tuple[bool, str, object]], *, needs_idle: bool) -> bool:
        """Run ``work`` on a thread; its ``(ok, message, payload)`` comes back as ``taskDone``."""
        if self._closing or self._task_thread is not None or (needs_idle and self._state != IDLE):
            return False
        guard = self._guard

        def run() -> None:
            try:
                ok, message, payload = work()
            except ResticError as exc:
                ok, message, payload = False, exc.message, None
            except SshError as exc:
                ok, message, payload = False, exc.message, None
            except Exception as exc:  # never leave the page waiting
                ok, message, payload = False, str(exc) or type(exc).__name__, None
            try:
                guard.emit("taskDone", kind, ok, message, payload)
            except RuntimeError:
                pass

        self._task_thread = threading.Thread(target=run, name=f"fotothiki-backup-{kind}", daemon=True)
        self._task_thread.start()
        self.busyChanged.emit(True)
        return True

    def _on_task_done(self, kind: str, ok: bool, message: str, payload: object) -> None:
        thread, self._task_thread = self._task_thread, None
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        self.busyChanged.emit(False)
        if kind == "probe":
            result: ProbeResult = payload if isinstance(payload, ProbeResult) else ProbeResult(False, message, "", "")
            if result.ok:
                self._probed = self._probe_args
                self._fingerprint = None
            self.probeFinished.emit(result)
        elif kind == "open":
            self._finish_open(ok, message, payload)
        elif kind == "history":
            if ok:
                snaps, size = payload  # type: ignore[misc]
                self._snapshots = list(snaps)
                self._runs = group_runs(self._snapshots)
                if size is not None:
                    self._stored_size = size
                self.historyChanged.emit()
                self.changed.emit()
            self.taskFinished.emit("history", ok, message)
        else:
            self.taskFinished.emit(kind, ok, message)

    # -- probe
    def probe(self, host: str, user: str, port: int = sshsetup.DEFAULT_PORT, storage_password: str = "",
              trusted: HostKey | None = None) -> None:
        """Check the server and look for a repository. The password is used once, not kept.

        A server this computer has not used before is not contacted with the password: the result carries
        ``key`` (state "new") and the dialog asks the user, then calls ``probe_confirmed`` with that key. A
        saved key that no longer matches comes back as state "changed". Nothing is saved without the user."""
        host, user = host.strip(), user.strip()
        repo_dir = self._config.repo_dir

        def work() -> tuple[bool, str, object]:
            fingerprint = ""
            override = os.environ.get(OVERRIDE_ENV)
            target = SshTarget(host, user, port)
            try:
                if override:
                    location, ssh = override, ()
                else:
                    sshsetup.ensure_key(target.key_file)
                    check = sshsetup.confirm_host(target, trusted) if trusted else sshsetup.check_host(target)
                    if check.state != sshsetup.KNOWN:
                        return False, "", ProbeResult(False, "", "", "", check)
                    fingerprint = check.saved
                    try:
                        sshsetup.test_connection(target)
                    except HostKeyChanged:
                        raise
                    except SshError as exc:
                        if not storage_password:
                            if isinstance(exc, sshsetup.KeyNotAccepted):
                                raise SshError(
                                    "The password is needed once to install this computer's key."
                                ) from exc
                            raise
                        sshsetup.install_key(target, storage_password)
                        sshsetup.test_connection(target)
                    location = restic_mod.sftp_location(user, host, port, repo_dir)
                    ssh = tuple(sshsetup.ssh_options(target))
                tool = Restic(Repo(location, _PROBE_PASSWORD, ssh))
                try:
                    state = "present" if tool.exists() else "missing"
                except ResticError as exc:
                    if exc.code != "wrong_password":
                        raise
                    state = "present"
            except HostKeyChanged as exc:
                try:
                    check = sshsetup.changed_check(target)
                except SshError:
                    return False, exc.message, ProbeResult(False, exc.message, fingerprint, "")
                return False, "", ProbeResult(False, "", "", "", check)
            except (SshError, ResticError) as exc:
                return False, exc.message, ProbeResult(False, exc.message, fingerprint, "")
            message = "Found a backup repository." if state == "present" else "No backup repository there yet."
            return True, message, ProbeResult(True, message, fingerprint, state)

        if self._start_task("probe", work, needs_idle=False):
            self._probe_args = (host, user, port)

    def probe_confirmed(self, host: str, user: str, port: int, storage_password: str, key: HostKey) -> None:
        """The user checked ``key`` (exactly the one the dialog showed): save it, then connect as ``probe`` does."""
        self.probe(host, user, port, storage_password, trusted=key)

    def forget_host_key(self, host: str, user: str, port: int = sshsetup.DEFAULT_PORT) -> None:
        """Drop the saved key of this server (the user asked); the next ``probe`` asks about it again."""
        sshsetup.forget_host_key(SshTarget(host.strip(), user.strip(), port))
        self._fingerprint = None

    # -- open or create the repository
    def open_repository(self, password: str, create: bool) -> None:
        if not password:
            self.taskFinished.emit("open", False, "Enter the backup's password.")
            return
        if self._closing or self._task_thread is not None or self._state != IDLE:
            return
        host, user, port = self._probed or (self._config.host, self._config.user, self._config.port)
        if not os.environ.get(OVERRIDE_ENV) and not (host and user):
            self.taskFinished.emit("open", False, "Check the connection to the server first.")
            return
        location, ssh = self._location_and_ssh(host, user, port)
        repo = Repo(location, password, ssh, self._config.host_name)

        def work() -> tuple[bool, str, object]:
            tool = Restic(repo)
            if create:
                tool.init()
            else:
                try:
                    found = tool.exists()
                except ResticError as exc:
                    if exc.code == "wrong_password":
                        return False, "That is not the backup's password.", None
                    raise
                if not found:
                    return False, "There is no backup repository there yet.", None
            return True, "Connected.", (host, user, port, password)

        self._start_task("open", work, needs_idle=True)

    def _finish_open(self, ok: bool, message: str, payload: object) -> None:
        if ok:
            host, user, port, password = payload  # type: ignore[misc]
            try:
                secrets.set_secret(SECRET_NAME, password)
            except Exception as exc:
                self.taskFinished.emit("open", False, f"Could not keep the password safe: {exc}")
                return
            self._has_password = True
            self._config.host, self._config.user, self._config.port = host, user, port
            self._save()
            self._fingerprint = None
            self.changed.emit()
        self.taskFinished.emit("open", ok, message)
        if ok:
            self.refresh_history()

    # -- verify and history
    def verify(self) -> None:
        if not self._ready_for_repo("verify"):
            return

        def work() -> tuple[bool, str, object]:
            Restic(self._repo()).check()
            return True, "The backup checks out: nothing is damaged or missing.", None

        self._start_task("verify", work, needs_idle=True)

    def refresh_history(self) -> None:
        if not self._ready_for_repo("history"):
            return

        def work() -> tuple[bool, str, object]:
            tool = Restic(self._repo())
            snaps = tool.snapshots()
            try:
                size: int | None = tool.size()
            except ResticError:
                size = None  # the list is still worth showing
            return True, "", (snaps, size)

        self._start_task("history", work, needs_idle=True)

    def _ready_for_repo(self, kind: str) -> bool:
        if self._closing or self._task_thread is not None or self._state != IDLE:
            return False
        problem = self.restic_problem() or ("" if self.connected else "Not connected to a backup.")
        if problem:
            self.taskFinished.emit(kind, False, problem)
            return False
        return True

    def runs(self) -> list[Run]:
        return list(self._runs)

    @property
    def stored_size(self) -> int | None:
        return self._stored_size

    # ---- runs ---------------------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def run_kind(self) -> str:
        """What the current run is, "backup" or "restore" ("" while idle)."""
        return "" if self._state == IDLE else self._run_kind

    @property
    def last_result(self) -> RunResult | None:
        return self._last_result

    def can_start(self) -> bool:
        return (
            not self._closing
            and self._state == IDLE
            and self._task_thread is None
            and self.connected
            and not self.restic_problem()
            and any(f.available for f in self.folders())
        )

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.runStateChanged.emit(state)

    def start(self) -> None:
        if not self.can_start():
            return
        plan = [(ref, self._config.excludes_for(ref), self._config.stats_for(ref).size)
                for ref in self._config.included]  # fmt: skip
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._begin("backup", lambda: self._backup_worker(plan, run_id))

    def cancel(self) -> None:
        if self._state == RUNNING:
            self._cancel.set()
            self._set_state(CANCELLING)

    def _begin(self, kind: str, worker: Callable[[], RunResult]) -> None:
        self._cancel.clear()
        self._run_kind = kind
        guard = self._guard

        def run() -> None:
            try:
                result = worker()
            except ResticError as exc:
                result = RunResult(kind, False, exc.code == "cancelled", exc.message)
            except Exception as exc:
                result = RunResult(kind, False, False, str(exc) or type(exc).__name__)
            try:
                guard.emit("runDone", result)
            except RuntimeError:
                pass

        self._run_thread = threading.Thread(target=run, name=f"fotothiki-{kind}", daemon=True)
        self._set_state(RUNNING)
        self._run_thread.start()

    def _throttled_progress(self, make: Callable[[restic_mod.Progress], RunProgress]):
        last = [0.0]
        guard = self._guard

        def callback(p: restic_mod.Progress) -> None:
            now = time.monotonic()
            if now - last[0] < PROGRESS_INTERVAL:
                return
            last[0] = now
            guard.emit("progress", make(p))

        return callback

    def _backup_worker(self, plan: list[tuple[FolderRef, list[Path], int]], run_id: str) -> RunResult:
        """Runs on the worker thread: touches no Qt object and no config, only emits relay signals."""
        tool = Restic(self._repo())
        tool.unlock()
        volumes = self._drives.volumes
        to_do = sum(1 for ref, _, _ in plan if resolve(ref, volumes) is not None)
        if to_do == 0:
            return RunResult("backup", False, False, "None of the folders to back up are connected.",
                             skipped=tuple(ref.display for ref, _, _ in plan))  # fmt: skip
        backed_up: list[str] = []
        skipped: list[str] = []
        warnings: list[str] = []
        added = 0
        done = 0
        done_bytes = 0
        # Sizes from the last backup tell how much is still to come, so the bar follows the amount of
        # data rather than the number of folders (one folder may hold nearly everything).
        ahead = [size for ref, _, size in plan if resolve(ref, volumes) is not None]
        for ref, excludes, _known in plan:
            if self._cancel.is_set():
                return self._backup_result(backed_up, skipped, warnings, added, cancelled=True)
            current = resolve(ref, self._drives.volumes)
            if current is None:
                skipped.append(ref.display)
                continue
            mapped = [current / e.relative_to(ref.path) for e in excludes]
            index = done
            known, later = ahead[index], ahead[index + 1:]

            def make(p: restic_mod.Progress, ref=ref, index=index, base=done_bytes, known=known,
                     later=later) -> RunProgress:  # fmt: skip
                percent = overall_percent(base, p.bytes_done, p.total_bytes or known, later, p.percent)
                return RunProgress(index + 1, to_do, ref.display, percent, p.files_done, p.total_files,
                                   p.bytes_done, p.total_bytes, p.seconds_remaining)  # fmt: skip

            legacy.migrate_library(current, self._cancel.is_set)  # old ".lrlight" folders, before restic reads them
            try:
                result = tool.backup(
                    current, mapped, run_id=run_id, progress=self._throttled_progress(make), cancel=self._cancel
                )
            except ResticError as exc:
                if exc.code == "cancelled":
                    return self._backup_result(backed_up, skipped, warnings, added, cancelled=True)
                return self._backup_result(backed_up, skipped, warnings, added, error=exc.message)
            done += 1
            done_bytes += result.size
            backed_up.append(ref.display)
            warnings.extend(result.warnings)
            added += result.added
            stats = FolderStats(
                datetime.now().astimezone().isoformat(timespec="seconds"), result.files, result.size, result.snapshot_id
            )
            self._guard.emit("folderDone", ref, stats)
        return self._backup_result(backed_up, skipped, warnings, added)

    @staticmethod
    def _backup_result(backed_up, skipped, warnings, added, *, cancelled: bool = False, error: str = "") -> RunResult:
        if cancelled:
            message = "Backup cancelled. What was uploaded is kept and the next backup continues from there."
        elif error:
            message = error
        else:
            count = len(backed_up)
            message = f"Backed up {count} folder{'s' if count != 1 else ''}"
            message += f", {human_size(added)} uploaded." if added else "; nothing new to upload."
            if skipped:
                message += f" Not backed up because not connected: {', '.join(skipped)}."
        return RunResult("backup", not cancelled and not error, cancelled, message,
                         tuple(backed_up), tuple(skipped), tuple(warnings), added)  # fmt: skip

    def _on_progress(self, progress: RunProgress) -> None:
        if self._state != IDLE and not self._closing:
            self.progressChanged.emit(progress)

    def _on_folder_done(self, ref: FolderRef, stats: FolderStats) -> None:
        if any(r.path == ref.path for r in self._config.included):  # not if it was unmarked meanwhile
            self._config.set_stats(ref, stats)
            self._save()
            self.changed.emit()

    def _on_run_done(self, result: RunResult) -> None:
        thread, self._run_thread = self._run_thread, None
        if thread is not None:
            thread.join(timeout=2)
        if self._closing:
            return
        if result.kind == "backup" and result.ok and result.backed_up:
            self._config.last_run = datetime.now().astimezone().isoformat(timespec="seconds")
            self._save()
        self._last_result = result
        self._set_state(IDLE)
        self.changed.emit()
        self.runFinished.emit(result)
        if result.kind == "backup":
            self.refresh_history()

    # ---- restore ------------------------------------------------------------------------------
    def restore(self, snapshot: Snapshot, target: Path) -> None:
        if self._closing or self._state != IDLE or self._task_thread is not None:
            return
        target = Path(target).absolute()
        problem = self._restore_problem(target)
        if problem:
            self._last_result = RunResult("restore", False, False, problem)
            self.runFinished.emit(self._last_result)
            return
        label = snapshot.path.name or str(snapshot.path)

        def work() -> RunResult:
            tool = Restic(self._repo())
            tool.unlock()

            def make(p: restic_mod.Progress) -> RunProgress:
                return RunProgress(1, 1, label, p.percent, p.files_done, p.total_files, p.bytes_done,
                                   p.total_bytes, p.seconds_remaining)  # fmt: skip

            result = tool.restore(snapshot.id, snapshot.path, target, progress=self._throttled_progress(make),
                                  cancel=self._cancel)  # fmt: skip
            return RunResult("restore", True, False, f"Restored {result.files} files to {target}.", (label,))

        self._begin("restore", work)

    def _restore_problem(self, target: Path) -> str:
        problem = self.restic_problem() or ("" if self.connected else "Not connected to a backup.")
        if problem:
            return problem
        protected: list[Path] = [Path(p) for p in self._protected()]
        volumes = self._drives.volumes
        for ref in self._config.included:
            protected.append(ref.path)
            current = resolve(ref, volumes)
            if current is not None:
                protected.append(current)
        candidates = {target, Path(os.path.realpath(target))}
        if any(_overlaps(t, p) for t in candidates for p in protected):
            return "Restoring never writes over your photos. Choose a new or empty folder somewhere else."
        return ""

    # ---- shutdown -----------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Cancel a run and wait (bounded) for the worker threads."""
        self._closing = True
        self._guard.close()
        self._cancel.set()
        deadline = time.monotonic() + SHUTDOWN_WAIT
        for thread in (self._run_thread, self._task_thread):
            if thread is not None and thread.is_alive():
                thread.join(max(0.0, deadline - time.monotonic()))
