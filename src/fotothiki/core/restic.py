"""A thin wrapper over the ``restic`` command line. No Qt in this module.

restic is a separate install; the app finds it and drives it with ``--json`` output. The repository
password goes to the child process only, through ``RESTIC_PASSWORD``. Each call blocks, so run it on a
worker thread; ``cancel`` is a ``threading.Event`` that the worker can set from anywhere.
"""

from __future__ import annotations

import collections
import json
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import legacy
from .paths import cache_dir
from .proc import hidden_window, system_env

MIN_VERSION = (0, 17, 0)
# restic's default. Larger packs were tried (64) and dropped: on a slow home uplink the progress stood
# still for minutes at a time and a cancelled run lost up to 300 MB of upload in flight.
PACK_SIZE_MIB = 16
HELD_DIR_NAME = ".fotothiki-held"  # core/held.py; spelled out here so restic stays independent of it
BASE_TAG = "fotothiki"
LEGACY_TAG = legacy.OLD_TAG  # snapshots made before the rename carry this one
TAGS = (BASE_TAG, LEGACY_TAG)  # every place that lists snapshots accepts both
RUN_TAG_PREFIX = "run-"
_CANCEL_GRACE = 15.0  # seconds between SIGINT (CTRL_BREAK on Windows) and kill
_WINDOWS = sys.platform == "win32"

_EXIT_NO_REPO = 10
_EXIT_LOCKED = 11
_EXIT_WRONG_PASSWORD = 12
_EXIT_PARTIAL = 3  # backup finished but some files could not be read
_EXIT_INTERRUPTED = 130

_CONNECTION_HINTS = (
    "ssh:", "connection", "unable to start the sftp session", "timeout", "timed out", "no route",
    "could not resolve", "host key", "permission denied", "network is unreachable",
)  # fmt: skip


class ResticError(Exception):
    """``code`` is one of: not_installed, too_old, no_repository, wrong_password, locked, connection,
    cancelled, failed. ``message`` is a short sentence for the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Finding restic
# ---------------------------------------------------------------------------
def _usable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _windows_places() -> list[Path]:
    """Where ``restic.exe`` can be on Windows besides PATH: next to the app first (the installer puts it
    there; a PyInstaller build also keeps data files in ``_internal``), then the usual install folders."""
    places = [Path(sys.executable).parent]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        places.append(Path(bundle))
    places += [p / "restic" for p in places]
    env = os.environ
    local, profile = env.get("LOCALAPPDATA"), env.get("USERPROFILE")
    if local:
        places.append(Path(local) / "Microsoft" / "WinGet" / "Links")
        packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
        try:
            places += sorted(packages.glob("restic.restic_*"), reverse=True)
        except OSError:
            pass
        places.append(Path(local) / "Programs" / "restic")
    if profile:
        places.append(Path(profile) / "scoop" / "shims")
    for name in ("ProgramFiles", "ProgramFiles(x86)"):
        if env.get(name):
            places.append(Path(env[name]) / "restic")
    if env.get("ProgramData"):
        places.append(Path(env["ProgramData"]) / "chocolatey" / "bin")
    return places


def find_restic() -> Path | None:
    """``$FOTOTHIKI_RESTIC``, then PATH, then the usual install folders (a macOS app started from Finder
    has no Homebrew on its PATH; on Windows the copy next to the app comes before them)."""
    override = os.environ.get("FOTOTHIKI_RESTIC")
    if override and _usable(Path(override)):
        return Path(override)
    found = shutil.which("restic")
    if found:
        return Path(found)
    if _WINDOWS:
        for folder in _windows_places():
            candidate = folder / "restic.exe"
            if _usable(candidate):
                return candidate
        return None
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin"), "/usr/bin"):
        candidate = Path(folder) / "restic"
        if _usable(candidate):
            return candidate
    return None


_VERSION_RE = re.compile(r"restic\s+(\d+)\.(\d+)(?:\.(\d+))?")


def parse_version(text: str) -> tuple[int, int, int]:
    match = _VERSION_RE.search(text)
    if not match:
        raise ResticError("failed", "Could not tell which version of restic is installed.")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def restic_version(binary: Path) -> tuple[int, int, int]:
    try:
        proc = subprocess.run(
            [str(binary), "version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
            env=system_env(), **hidden_window(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ResticError("not_installed", "restic could not be started.") from exc
    return parse_version(proc.stdout or proc.stderr)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Repo:
    location: str  # a local path, or "sftp://user@host:23/fotothiki-backup"
    password: str
    ssh_options: tuple[str, ...] = ()  # from sshsetup.ssh_options(); passed as `-o sftp.args=...`
    host_name: str = ""  # value for `backup --host`; default: the machine's short hostname

    def sftp_args(self) -> str:
        """restic splits this string like a shell, and our key path can contain a space. On Windows the
        paths are written with forward slashes: OpenSSH reads them the same, and a backslash would be taken
        for an escape by ssh inside its own quotes."""
        if _WINDOWS:
            return shlex.join(o.replace("\\", "/") for o in self.ssh_options)
        return shlex.join(self.ssh_options)


def _csv_field(value: str) -> str:
    """restic reads each ``-o`` value as a line of CSV, so quotes and commas in it must be CSV-quoted."""
    if not any(c in value for c in '",\n'):
        return value
    return '"' + value.replace('"', '""') + '"'


def keep_awake_command(pid: int, why: str = "A backup is running") -> list[str] | None:
    """A helper that stops the computer from going to sleep for as long as process ``pid`` lives.

    A first backup of a large library runs for hours (a first sync as well, hence ``why``, which the
    system shows in its list of sleep blockers). None when the system has no such tool: the run then
    simply depends on the computer's own sleep settings.
    """
    if sys.platform == "win32":
        return None  # no helper program: ``start_keep_awake`` asks Windows itself
    if sys.platform == "darwin":
        tool = shutil.which("caffeinate") or "/usr/bin/caffeinate"
        return [tool, "-i", "-w", str(pid)] if Path(tool).exists() else None
    inhibit, tail = shutil.which("systemd-inhibit"), shutil.which("tail")
    if inhibit and tail:
        return [inhibit, "--what=sleep:idle", "--who=Fotothiki", f"--why={why}", "--mode=block",
                tail, f"--pid={pid}", "-f", "/dev/null"]  # fmt: skip
    return None


_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


class _WindowsAwake:
    """Stands in for the helper process on Windows (``poll``/``terminate``/``wait``/``kill`` like a Popen).

    ``SetThreadExecutionState`` holds for the thread that calls it, so one thread of our own makes the call,
    lives for the whole run and clears it again at the end (also when the run's process is gone or the
    caller forgot to stop it: the thread watches the process)."""

    def __init__(self, pid: int):
        self._pid = pid
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="keep-awake", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def _alive(self) -> bool:
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x00100000, False, self._pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel.CloseHandle(handle)

    def _run(self) -> None:
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        kernel.SetThreadExecutionState.restype = ctypes.c_uint32
        try:
            kernel.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
            self._ready.set()
            while not self._stop.wait(2.0):
                if not self._alive():
                    break
        finally:
            kernel.SetThreadExecutionState(_ES_CONTINUOUS)
            self._ready.set()

    def poll(self) -> int | None:
        return None if self._thread.is_alive() else 0

    def terminate(self) -> None:
        self._stop.set()
        self._thread.join(5)

    kill = terminate

    def wait(self, timeout: float | None = None) -> int:
        self._thread.join(timeout)
        return 0


def start_keep_awake(pid: int, why: str = "A backup is running") -> subprocess.Popen | _WindowsAwake | None:
    """Start the helper from ``keep_awake_command``; the caller terminates it when the work is done."""
    if _WINDOWS:
        return _WindowsAwake(pid)
    argv = keep_awake_command(pid, why)
    if argv is None:
        return None
    try:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=system_env())  # fmt: skip
    except OSError:
        return None


def sftp_location(user: str, host: str, port: int, directory: str) -> str:
    """``sftp://user@host:port/dir``; a single slash keeps the directory relative to the login folder."""
    shown = f"[{host}]" if ":" in host and not host.startswith("[") else host  # an IPv6 address needs brackets
    return f"sftp://{user}@{shown}:{port}/{directory.strip('/')}"


@dataclass(frozen=True)
class Progress:
    percent: float
    files_done: int
    total_files: int
    bytes_done: int
    total_bytes: int
    seconds_remaining: int | None
    current: str


@dataclass(frozen=True)
class Snapshot:
    id: str
    short_id: str
    time: datetime
    host: str
    path: Path
    tags: tuple[str, ...]
    run_id: str
    files: int
    size: int


@dataclass(frozen=True)
class BackupResult:
    snapshot_id: str
    files: int
    size: int
    added: int  # bytes uploaded (data_added_packed)
    duration: float
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class RestoreResult:
    files: int
    size: int


ProgressCallback = Callable[[Progress], None]


def _short_hostname() -> str:
    return socket.gethostname().split(".")[0] or "computer"


_TIME_FRACTION = re.compile(r"(\.\d{6})\d+")


def _parse_time(text: str) -> datetime:
    """restic writes nanoseconds and sometimes ``Z``; ``fromisoformat`` on older Pythons takes neither."""
    fixed = _TIME_FRACTION.sub(r"\1", text.strip())
    if fixed.endswith("Z"):
        fixed = fixed[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(fixed)
    except ValueError:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _escape_pattern(path: Path) -> str:
    """restic treats ``--exclude`` as a glob; keep a folder called ``[old]`` literal.

    On Windows a backslash is the path separator and cannot escape anything: the path is written with
    forward slashes and a ``[`` becomes the class ``[[]`` (``*`` and ``?`` cannot be in a Windows name)."""
    if _WINDOWS:
        return str(path).replace("\\", "/").replace("[", "[[]")
    return re.sub(r"([\\*?\[])", r"\\\1", str(path))


def snapshot_subpath(path: Path | str) -> str:
    """A folder as ``restic restore snapshot:<folder>`` wants it. Elsewhere that is the path itself; on
    Windows restic lists ``C:\\Users\\me`` as ``/C/Users/me`` and ``\\\\server\\share\\x`` as ``/\\\\server\\share/x``,
    and the subfolder syntax takes only forward slashes."""
    text = str(path)
    if not _WINDOWS:
        return text
    if text.startswith("\\\\"):  # \\server\share\rest
        parts = text[2:].split("\\")
        share = "\\\\" + "\\".join(parts[:2])
        return "/" + "/".join([share, *parts[2:]]).rstrip("/")
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        return "/" + text[0] + "/" + text[2:].replace("\\", "/").lstrip("/")
    return text.replace("\\", "/")


def _int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


# ---------------------------------------------------------------------------
# Running the process
# ---------------------------------------------------------------------------
_console_lock = threading.Lock()  # one console attach at a time: a process has only one console


def _ctrl_break(pid: int) -> bool:
    """Windows: send CTRL_BREAK to the process group ``pid`` (restic is started as its own group).

    restic runs without a window, so it has a console of its own that this process does not share.
    The event can only be sent from inside that console: this process attaches to it for a moment (leaving
    its own, if it has one, and going back to it), ignores the event itself, sends it and lets go.
    Go turns CTRL_BREAK into the same interrupt as SIGINT, so restic stops the way it does on Linux:
    it ends the snapshot run, removes its lock and exits with 130. False if the event could not be sent."""
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    with _console_lock:
        had_console = kernel.GetConsoleProcessList((ctypes.c_uint32 * 4)(), 4) > 0
        if had_console:
            kernel.FreeConsole()
        sent = False
        try:
            if kernel.AttachConsole(pid):
                try:
                    kernel.SetConsoleCtrlHandler(None, True)
                    sent = bool(kernel.GenerateConsoleCtrlEvent(1, pid))  # CTRL_BREAK_EVENT
                    time.sleep(0.1)
                finally:
                    kernel.FreeConsole()
                    kernel.SetConsoleCtrlHandler(None, False)
        finally:
            if had_console:
                kernel.AttachConsole(0xFFFFFFFF)  # ATTACH_PARENT_PROCESS
    return sent


def _interrupt(proc: subprocess.Popen) -> None:
    """Ask restic to stop cleanly: SIGINT; on Windows CTRL_BREAK, and if that cannot be sent, terminate."""
    if _WINDOWS:
        if not _ctrl_break(proc.pid):
            proc.terminate()
        return
    proc.send_signal(signal.SIGINT)


def _spawn_flags() -> dict:
    """No window, and on Windows its own process group so that CTRL_BREAK reaches restic alone."""
    flags = hidden_window()
    if _WINDOWS:
        flags["creationflags"] |= subprocess.CREATE_NEW_PROCESS_GROUP
    return flags


def _open_ssh_dir() -> Path | None:
    """Windows' own OpenSSH (an optional feature that is on by default); restic starts ``ssh`` from PATH."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    folder = Path(root) / "System32" / "OpenSSH"
    return folder if (folder / "ssh.exe").is_file() else None


@dataclass
class _Outcome:
    code: int
    lines: list[str]
    stderr: list[str]


def _json_line(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        data = json.loads(line)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class Restic:
    def __init__(self, repo: Repo, binary: Path | None = None):
        self.repo = repo
        binary = binary or find_restic()
        if binary is None:
            raise ResticError("not_installed", "restic is not installed.")
        self.binary = binary
        version = restic_version(binary)
        if version < MIN_VERSION:
            need = ".".join(map(str, MIN_VERSION))
            have = ".".join(map(str, version))
            raise ResticError("too_old", f"restic {have} is too old; version {need} or newer is needed.")

    # -- process plumbing ---------------------------------------------------
    def _argv(self, *args: str) -> list[str]:
        argv = [str(self.binary), "-r", self.repo.location]
        if self.repo.ssh_options:
            argv += ["-o", _csv_field(f"sftp.args={self.repo.sftp_args()}")]
        return [*argv, *args]

    def _env(self) -> dict[str, str]:
        env = system_env()
        for name in ("RESTIC_PASSWORD_FILE", "RESTIC_PASSWORD_COMMAND", "RESTIC_REPOSITORY",
                     "RESTIC_REPOSITORY_FILE"):  # fmt: skip
            env.pop(name, None)
        env["RESTIC_PASSWORD"] = self.repo.password
        env["RESTIC_PROGRESS_FPS"] = "2"
        if _WINDOWS and self.repo.location.startswith("sftp:"):
            ssh_dir = _open_ssh_dir()  # first, so a Git or PuTTY ssh further along PATH is never the one used
            if ssh_dir is not None:
                env["PATH"] = os.pathsep.join([str(ssh_dir), env.get("PATH", "")])
        env.setdefault("RESTIC_CACHE_DIR", str(cache_dir() / "restic"))
        return env

    def _exec(
        self,
        args: Sequence[str],
        *,
        on_line: Callable[[str], None] | None = None,
        keep: bool = True,
        cancel: threading.Event | None = None,
        keep_awake: bool = False,
    ) -> _Outcome:
        """Run restic and stream its output. A quiet restic cannot block cancellation: output is read on
        a thread and the main loop wakes every 100 ms to look at ``cancel``."""
        if cancel is not None and cancel.is_set():
            raise ResticError("cancelled", "Cancelled.")
        try:
            proc = subprocess.Popen(
                self._argv(*args),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._env(),
                text=True,
                encoding="utf-8",
                errors="replace",
                **_spawn_flags(),
            )
        except OSError as exc:
            raise ResticError("failed", f"restic could not be started: {exc.strerror or exc}") from exc

        # Both streams feed one queue so JSON lines on stderr (restic prints unreadable-file errors there)
        # are handled like those on stdout. stderr is always drained, so restic can never block on it.
        items: queue.Queue[tuple[bool, str | None]] = queue.Queue()
        err_tail: collections.deque[str] = collections.deque(maxlen=30)

        def pump(stream, is_err: bool) -> None:
            for raw in stream:
                items.put((is_err, raw.rstrip("\n")))
            items.put((is_err, None))

        threads = [
            threading.Thread(target=pump, args=(proc.stdout, False), daemon=True),
            threading.Thread(target=pump, args=(proc.stderr, True), daemon=True),
        ]
        for t in threads:
            t.start()

        awake = start_keep_awake(proc.pid) if keep_awake else None
        kept: list[str] = []
        interrupted_at: float | None = None
        open_streams = 2
        try:
            while open_streams:
                if cancel is not None and cancel.is_set() and interrupted_at is None:
                    interrupted_at = time.monotonic()
                    try:
                        _interrupt(proc)
                    except (OSError, ValueError):
                        proc.kill()
                if interrupted_at is not None and time.monotonic() - interrupted_at > _CANCEL_GRACE:
                    proc.kill()
                try:
                    is_err, line = items.get(timeout=0.1)
                except queue.Empty:
                    continue
                if line is None:
                    open_streams -= 1
                    continue
                if is_err:
                    if line.strip():
                        err_tail.append(line)
                elif keep:
                    kept.append(line)
                if on_line is not None and line.strip():
                    on_line(line)
            proc.wait()
        finally:
            if proc.poll() is None:  # the callback raised, or we were interrupted by the caller
                proc.kill()
                proc.wait()
            if awake is not None and awake.poll() is None:
                awake.terminate()
            for t in threads:
                t.join(timeout=2)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()

        if interrupted_at is not None:
            raise ResticError("cancelled", "Cancelled.")
        return _Outcome(proc.returncode, kept, list(err_tail))

    # -- errors ---------------------------------------------------------------
    @staticmethod
    def _detail(out: _Outcome) -> str:
        """restic's own explanation: an exit_error object if there is one, else the last stderr line."""
        for line in [*out.lines[::-1], *out.stderr[::-1]]:
            data = _json_line(line)
            if data and data.get("message_type") == "exit_error" and data.get("message"):
                return str(data["message"]).removeprefix("Fatal: ").strip()
        for line in reversed(out.stderr):
            if line.strip():
                return line.strip().removeprefix("Fatal: ")
        for line in reversed(out.lines):
            if line.strip() and not line.lstrip().startswith("{"):
                return line.strip().removeprefix("Fatal: ")
        return f"restic exited with code {out.code}"

    def _raise_for(self, out: _Outcome) -> None:
        code = out.code
        if code == _EXIT_NO_REPO:
            raise ResticError("no_repository", "There is no backup repository at that location yet.")
        if code == _EXIT_WRONG_PASSWORD:
            raise ResticError("wrong_password", "The repository password is wrong.")
        if code == _EXIT_LOCKED:
            raise ResticError("locked", "The repository is locked by another backup or restore.")
        if code == _EXIT_INTERRUPTED:
            raise ResticError("cancelled", "Cancelled.")
        detail = self._detail(out)
        low = detail.lower()
        if any(hint in low for hint in _CONNECTION_HINTS):
            raise ResticError("connection", f"Cannot reach the server: {detail}")
        raise ResticError("failed", detail)

    def _run_ok(self, args: Sequence[str], *, cancel: threading.Event | None = None) -> _Outcome:
        out = self._exec(args, cancel=cancel)
        if out.code != 0:
            self._raise_for(out)
        return out

    # -- repository -----------------------------------------------------------
    def exists(self) -> bool:
        out = self._exec(["cat", "config", "--json"])
        if out.code == 0:
            return True
        if out.code == _EXIT_NO_REPO:
            return False
        self._raise_for(out)
        return False  # unreachable

    def init(self) -> None:
        self._run_ok(["init", "--json"])

    def unlock(self) -> None:
        """Remove stale locks only (restic's default; ``--remove-all`` is never used)."""
        self._run_ok(["unlock"])

    def snapshots(self) -> list[Snapshot]:
        tag_args = [a for tag in TAGS for a in ("--tag", tag)]  # repeated --tag means "or"
        out = self._run_ok(["snapshots", "--json", *tag_args])
        try:
            raw = json.loads("\n".join(out.lines) or "[]") or []
        except ValueError as exc:
            raise ResticError("failed", "Could not read the list of backups.") from exc
        result = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            tags = tuple(str(t) for t in item.get("tags") or ())
            run_id = next((t[len(RUN_TAG_PREFIX):] for t in tags if t.startswith(RUN_TAG_PREFIX)), "")
            summary = item.get("summary") or {}
            paths = item.get("paths") or [""]
            result.append(
                Snapshot(
                    id=item["id"],
                    short_id=item.get("short_id") or item["id"][:8],
                    time=_parse_time(str(item.get("time", ""))),
                    host=str(item.get("hostname", "")),
                    path=Path(paths[0]),
                    tags=tags,
                    run_id=run_id,
                    files=_int(summary.get("total_files_processed")),
                    size=_int(summary.get("total_bytes_processed")),
                )
            )
        result.sort(key=lambda s: s.time, reverse=True)
        return result

    # -- backup ---------------------------------------------------------------
    def backup(
        self,
        folder: Path,
        excludes: Sequence[Path] = (),
        *,
        run_id: str,
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
    ) -> BackupResult:
        """Back up one folder as one snapshot (a drive that is unplugged cannot disturb the others)."""
        folder = Path(folder)
        if not folder.is_dir():
            raise ResticError("failed", f"{folder} is not available.")
        args = [
            "backup", "--json",
            "--tag", BASE_TAG,
            "--tag", f"{RUN_TAG_PREFIX}{run_id}",
            "--host", self.repo.host_name or _short_hostname(),
            "--pack-size", str(PACK_SIZE_MIB),
            "--compression", "off",  # measured on 2.2 GB of Sony RAW: compression saves 0.3 %
            "--exclude", ".DS_Store",
            "--exclude", HELD_DIR_NAME,  # the sync's 30-day holding folder: a copy of files already backed up
            "--exclude", legacy.OLD_HELD_DIR,  # the same folder under the name an earlier version gave it
        ]  # fmt: skip
        for path in excludes:
            args += ["--exclude", _escape_pattern(Path(path))]
        args.append(str(folder))

        summary: dict = {}
        warnings: list[str] = []

        def on_line(line: str) -> None:
            data = _json_line(line)
            if not data:
                return  # e.g. "/x does not exist, skipping"
            kind = data.get("message_type")
            if kind == "status":
                if progress is not None:
                    progress(_progress_from(data))
            elif kind == "summary":
                summary.update(data)
            elif kind == "error":
                text = _error_text(data)
                if text and text not in warnings and len(warnings) < 200:
                    warnings.append(text)

        out = self._exec(args, on_line=on_line, keep=False, cancel=cancel, keep_awake=True)
        if out.code not in (0, _EXIT_PARTIAL):
            self._raise_for(out)
        if not summary.get("snapshot_id"):
            raise ResticError("failed", "restic finished without saving a snapshot.")
        if progress is not None:  # tiny backups finish before restic's first status tick
            total_files = _int(summary.get("total_files_processed"))
            total_bytes = _int(summary.get("total_bytes_processed"))
            progress(Progress(100.0, total_files, total_files, total_bytes, total_bytes, 0, ""))
        if out.code == _EXIT_PARTIAL and not warnings:
            warnings.append("Some files could not be read.")
        return BackupResult(
            snapshot_id=str(summary["snapshot_id"]),
            files=_int(summary.get("total_files_processed")),
            size=_int(summary.get("total_bytes_processed")),
            added=_int(summary.get("data_added_packed")),
            duration=float(summary.get("total_duration") or 0.0),
            warnings=tuple(warnings),
        )

    # -- restore --------------------------------------------------------------
    def restore(
        self,
        snapshot_id: str,
        source: Path,
        target: Path,
        *,
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
    ) -> RestoreResult:
        """Restore the content of ``source`` (a folder inside the snapshot) into a new or empty ``target``."""
        target = Path(target)
        if target.exists():
            if not target.is_dir():
                raise ResticError("failed", f"{target} is not a folder.")
            if any(target.iterdir()):
                raise ResticError("failed", f"{target} is not empty. Choose a new or empty folder.")
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ResticError("failed", f"Cannot create {target}: {exc.strerror or exc}") from exc

        summary: dict = {}

        def on_line(line: str) -> None:
            data = _json_line(line)
            if not data:
                return
            kind = data.get("message_type")
            if kind == "status" and progress is not None:
                progress(_progress_from(data))
            elif kind == "summary":
                summary.update(data)

        args = ["restore", "--json", f"{snapshot_id}:{snapshot_subpath(Path(source))}", "--target", str(target)]
        out = self._exec(args, on_line=on_line, keep=False, cancel=cancel, keep_awake=True)
        if out.code != 0:
            self._raise_for(out)
        # restic's own count includes folders; what the user wants to hear is the number of files.
        files = sum(len(names) for _root, _dirs, names in os.walk(target))
        return RestoreResult(files=files, size=_int(summary.get("bytes_restored", summary.get("total_bytes"))))

    # -- maintenance ----------------------------------------------------------
    def check(self, *, cancel: threading.Event | None = None) -> None:
        out = self._exec(["check"], cancel=cancel)
        if out.code == 0:
            return
        if out.code in (_EXIT_NO_REPO, _EXIT_LOCKED, _EXIT_WRONG_PASSWORD, _EXIT_INTERRUPTED):
            self._raise_for(out)
        text = [ln.strip() for ln in [*out.lines, *out.stderr] if ln.strip()]
        picked = next((ln for ln in text if "error" in ln.lower() or "fatal" in ln.lower()), None)
        detail = (picked or (text[-1] if text else "")).removeprefix("Fatal: ")
        low = detail.lower()
        if any(hint in low for hint in _CONNECTION_HINTS):
            raise ResticError("connection", f"Cannot reach the server: {detail}")
        raise ResticError("failed", detail or "The repository check found problems.")

    def size(self) -> int:
        """Bytes the repository takes up on the server."""
        out = self._run_ok(["stats", "--mode", "raw-data", "--json"])
        for line in reversed(out.lines):
            data = _json_line(line)
            if data and "total_size" in data:
                return _int(data["total_size"])
        raise ResticError("failed", "Could not read the repository size.")


def _progress_from(data: dict) -> Progress:
    current = data.get("current_files") or []
    remaining = data.get("seconds_remaining")
    return Progress(
        percent=float(data.get("percent_done") or 0.0) * 100.0,
        files_done=_int(data.get("files_done", data.get("files_restored"))),
        total_files=_int(data.get("total_files")),
        bytes_done=_int(data.get("bytes_done", data.get("bytes_restored"))),
        total_bytes=_int(data.get("total_bytes")),
        seconds_remaining=int(remaining) if isinstance(remaining, (int, float)) else None,
        current=str(current[0]) if current else "",
    )


def _error_text(data: dict) -> str:
    err = data.get("error")
    message = err.get("message") if isinstance(err, dict) else data.get("message")
    item = data.get("item")
    if message and item:
        return f"{item}: {message}"
    return str(message or item or "")
