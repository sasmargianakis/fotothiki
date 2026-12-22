"""A thin wrapper over the ``unison`` command line, for syncing the library. No Qt in this module.

Unison is a separate install. The app writes a profile file for each run (a list of forcepartial lines can be
hundreds long) and starts ``unison <profile>`` with its own state folder, never ``~/.unison``. Every run blocks, so
run it on a worker thread; ``cancel`` is a ``threading.Event``.

Sides: ``a`` is always a folder on this computer, ``b`` is a folder on this computer too (the drive) or on another
computer reached over ssh. "To a" means a change that flows to a. The few facts that make this work, all measured:

- Held files: Unison's central backup folder is one per process, so each side gets its own through the
  ``UNISONBACKUPDIR`` variable (``<root>/.fotothiki-held/incoming``): in our environment for side a, in the
  ``servercmd`` for side b. A drive on this computer is therefore reached through a tiny "local server" script
  (``-sshcmd``), which makes it a second process with its own variables. See ``held.py``.
- ssh is started through a small script (``remote-ssh.sh``) that sends ssh's own messages to a file. ssh makes
  its stderr non-blocking, and stderr is Unison's output pipe too: once that pipe is full (a preview of thousands
  of changes) Unison stopped with "Fatal error: exception Sys_blocked_io". The file is read when a run fails.
- ``UNISONLOCALHOSTNAME`` is fixed per side, so the saved archive is the same whichever computer starts the sync.
- Unison splits ``sshargs`` and ``servercmd`` at spaces and honours only backslash (not quotes); the remote shell
  then parses the joined servercmd again. ``_unison_words`` does both layers of quoting.
- ``forcepartial "Path p -> root"`` makes ``root`` the winner for ``p``. ``p`` is a glob: ``[ ] { } * ? \\`` are escaped.

On Windows (only there; the other platforms run exactly the code above) this computer has no ``/bin/sh``: the local
server of a drive is ``local-server.cmd`` (its environment comes from ``FOTOTHIKI_SERVER_*`` variables), ssh is
Windows' own OpenSSH given to Unison as ``sshcmd`` (its messages stay on Unison's output), no program opens a
window, and a cancel is CTRL_BREAK, then the process tree is ended. The other computer's paths are always POSIX
(``PurePosixPath``), never a local ``Path``.
"""

from __future__ import annotations

import codecs
import collections
import fnmatch
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePath, PurePosixPath

from . import fsutil, held, legacy, neversync, sshsetup
from .proc import hidden_window, system_env
from .restic import keep_awake_command, start_keep_awake  # noqa: F401  (keep_awake_command re-exported)
from .restic import _interrupt, _spawn_flags  # Windows: CTRL_BREAK to the run's own process group, and no window

_WINDOWS = sys.platform == "win32"

MIN_VERSION = (2, 52, 0)
HELD_DIR = held.HELD_DIR
STATE_SUBDIR = ".fotothiki-sync/unison"
_CANCEL_GRACE = 15.0  # seconds between SIGINT and kill
_SERVER_USER = "fotothiki"  # the made-up user of the local-server trick; the script ignores it

# Names Unison leaves alone (``ignore = Name <pattern>``). The holding folder must be in it: held files are never synced.
# The list is shared with the storage sync (``core/neversync.py``).
IGNORE_NAMES = neversync.NAMES

A, B = "a", "b"
TO_A, TO_B, CONFLICT, AUTO = "to_a", "to_b", "conflict", "auto"
NEW, CHANGED, DELETED, PROPS = "new", "changed", "deleted", "props"

RunRemote = Callable[[str], str]


class UnisonError(Exception):
    """``code`` is one of: missing, too_old, unreachable, no_root, fatal, cancelled. ``message`` is a plain sentence."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Finding Unison, and its version
# ---------------------------------------------------------------------------
def _usable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def windows_places() -> list[Path]:
    """Where ``unison.exe`` can be on Windows besides PATH: next to the app first (the installer puts it there:
    ``<install folder>\\unison.exe``; a PyInstaller build also keeps data files in ``_internal``), then the usual
    install folders. Only ``unison.exe`` is needed; ``unison-fsmonitor.exe`` is for ``-repeat watch``, which the
    app does not use."""
    env = os.environ
    places = [Path(sys.executable).parent]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        places.append(Path(bundle))
    places += [p / "unison" for p in places]
    local, profile = env.get("LOCALAPPDATA"), env.get("USERPROFILE")
    if local:
        places.append(Path(local) / "Microsoft" / "WinGet" / "Links")
        places.append(Path(local) / "Programs" / "Unison")
    if profile:
        places.append(Path(profile) / "scoop" / "shims")
    for name in ("ProgramFiles", "ProgramFiles(x86)"):
        if env.get(name):
            places.append(Path(env[name]) / "Unison")
    if env.get("ProgramData"):
        places.append(Path(env["ProgramData"]) / "chocolatey" / "bin")
    return places


def find_unison() -> Path | None:
    """``$FOTOTHIKI_UNISON``, then PATH, then the usual install folders (a Mac app started from Finder has no
    Homebrew on PATH; on Windows the copy next to the app and the usual places)."""
    override = os.environ.get("FOTOTHIKI_UNISON")
    if override and _usable(Path(override)):
        return Path(override)
    found = shutil.which("unison")
    if found:
        return Path(found)
    if _WINDOWS:
        for folder in windows_places():
            candidate = folder / "unison.exe"
            if _usable(candidate):
                return candidate
        return None
    for folder in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", str(Path.home() / ".local" / "bin")):
        candidate = Path(folder) / "unison"
        if _usable(candidate):
            return candidate
    return None


_VERSION_RE = re.compile(r"unison(?:\.\w+)?\s+version\s+(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)


def parse_version(text: str) -> tuple[int, int, int]:
    """``unison version 2.53.7 (ocaml 5.2.0)`` -> (2, 53, 7)."""
    match = _VERSION_RE.search(text)
    if not match:
        raise UnisonError("fatal", "Could not tell which version of Unison is installed.")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def unison_version(binary: Path | str) -> tuple[int, int, int]:
    try:
        proc = subprocess.run(
            [str(binary), "-version"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
            env=system_env(), **hidden_window(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise UnisonError("missing", "Unison could not be started.") from exc
    return parse_version(proc.stdout or proc.stderr)


def version_text(version: tuple[int, ...]) -> str:
    return ".".join(str(n) for n in version)


def compatible(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    """Every Unison from 2.52 on talks to every other one from 2.52 on."""
    return tuple(a) >= MIN_VERSION and tuple(b) >= MIN_VERSION


def local_unison(binary: Path | str | None = None) -> tuple[Path, tuple[int, int, int]]:
    """The Unison to use here and its version; raises ``missing`` or ``too_old`` with the sentence for the page."""
    path = Path(binary) if binary else find_unison()
    if path is None:
        raise UnisonError("missing", "Unison is not installed on this computer.")
    version = unison_version(path)
    if version < MIN_VERSION:
        raise UnisonError(
            "too_old",
            f"Unison {version_text(version)} here is too old; version {version_text(MIN_VERSION[:2])} or newer is needed.",
        )
    return path, version


def state_dir() -> Path:
    """Unison's own folder (archives, profiles) for this app: ``~/.fotothiki-sync/unison``, never ``~/.unison``.
    On Windows it is ``%APPDATA%\\Fotothiki\\sync\\unison``, next to the app's settings."""
    override = os.environ.get("FOTOTHIKI_SYNC_STATE")
    if override:
        return Path(override)
    if _WINDOWS:
        return _windows_state_dir()
    legacy.migrate_sync_state(Path.home())  # ~/.lrlight-sync -> ~/.fotothiki-sync, so old archives are found
    return Path.home() / STATE_SUBDIR


def _windows_state_dir() -> Path:
    base = os.environ.get("APPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "Fotothiki" / "sync" / "unison"


# ---------------------------------------------------------------------------
# Sides and pairs
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Side:
    label: str  # shown to the user: "This computer", "MacBook Pro", "2TBnvme"
    path: PurePath  # absolute path of the library folder: a ``Path`` here, a ``PurePosixPath`` on another computer
    host_name: str  # short lower-case name for UNISONLOCALHOSTNAME; keep it the same from run to run
    ssh: sshsetup.SshTarget | None = None  # set for a folder on another computer
    unison_path: str = ""  # the unison program on that computer (full path: Homebrew is not on a non-interactive PATH)
    home: str = ""  # that computer's home folder, from the probe; "$HOME" is used when empty
    ssh_command: str = ""  # replaces "ssh" (tests; the local-server script); run through remote-ssh.sh

    def __post_init__(self) -> None:
        # Another computer's folder is a POSIX path whatever this computer is: on Windows a plain ``Path`` would
        # turn "/home/x" into "\\home\\x".
        if self.ssh is not None and not isinstance(self.path, PurePosixPath):
            object.__setattr__(self, "path", PurePosixPath(self.path.as_posix()))

    @property
    def remote(self) -> bool:
        return self.ssh is not None

    @property
    def root(self) -> str:
        """What goes after ``root =``: the path here, or ``ssh://user@host//absolute/path`` there."""
        if self.ssh is None:
            return str(self.path)
        return f"ssh://{self.ssh.user}@{self.ssh.host}/{self.path.as_posix()}"

    @property
    def held_dir(self) -> str:
        return f"{self.path.as_posix().rstrip('/')}/{HELD_DIR}"

    @property
    def incoming(self) -> str:
        return f"{self.held_dir}/{held.INCOMING}"

    @property
    def state(self) -> str:
        """Unison's state folder on that computer (a shell expression for a remote side without a known home)."""
        if not self.remote:
            return str(state_dir())
        return f"{self.home.rstrip('/')}/{STATE_SUBDIR}" if self.home else f"$HOME/{STATE_SUBDIR}"


@dataclass(frozen=True)
class Pair:
    a: Side  # always a folder on this computer
    b: Side  # a folder on this computer (the drive) or on another computer
    fat: bool = False  # True when either side is the exFAT drive: no permissions, coarse times, names without case

    def side(self, which: str) -> Side:
        return self.a if which == A else self.b

    def root(self, which: str) -> str:
        """The root string for Unison. A drive on this computer is reached as ``ssh://fotothiki@localhost//path``."""
        if which == A:
            return self.a.root
        return self._server_root() if self._local_server else self.b.root

    @property
    def _local_server(self) -> bool:
        """Both sides are folders here, so side b is run as its own process (its own UNISONBACKUPDIR)."""
        return not self.b.remote and not self.b.ssh_command

    def _server_root(self) -> str:
        return f"ssh://{_SERVER_USER}@localhost/{self.b.path.as_posix()}"


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------
def _unison_words(words: Sequence[str]) -> str:
    """Join ``words`` so Unison splits them back: it honours backslash escapes of space and backslash only."""
    return " ".join(re.sub(r"([\\\s])", r"\\\1", w) for w in words)


def glob_escape(path: str) -> str:
    """Make ``path`` a literal Unison ``Path`` pattern (``[old]`` and ``a*b`` are names, not patterns)."""
    return re.sub(r"([\\*?\[\]{}])", r"\\\1", path)


def _server_words(side: Side, program: str) -> list[str]:
    """The program and the environment the other side's Unison server starts with, as one shell command's words."""
    state = side.state
    state_word = f'UNISON="{state}"' if state.startswith("$") else f"UNISON={shlex.quote(state)}"
    return [
        f"UNISONBACKUPDIR={shlex.quote(side.incoming)}",
        state_word,
        f"UNISONLOCALHOSTNAME={shlex.quote(side.host_name)}",
        shlex.quote(program),
    ]


def local_server_script() -> str:
    """``-sshcmd`` for side b when it is a folder on this computer: runs the server words in a shell, no network."""
    return (
        "#!/bin/sh\n"
        "# Fotothiki: Unison starts this like ssh: -l USER HOST -e none COMMAND... Run COMMAND here.\n"
        'while [ $# -gt 0 ] && [ "$1" != none ]; do shift; done\n'
        "shift\n"
        'exec /bin/sh -c "$*"\n'
    )


SERVER_BACKUP_VAR = "FOTOTHIKI_SERVER_BACKUPDIR"  # Windows: what ``local-server.cmd`` hands to the drive's Unison
SERVER_HOST_VAR = "FOTOTHIKI_SERVER_HOST"
SERVER_PROGRAM_VAR = "FOTOTHIKI_SERVER_PROGRAM"


def local_server_cmd() -> str:
    """Windows form of ``local_server_script``: ``-sshcmd`` for side b when it is a folder on this computer.

    Unison starts it like ssh: ``-l USER HOST -e none PROGRAM -server ...`` (five words, then the command). The
    drive's Unison is started from here with its own variables, which come from the environment of this run: no
    shell syntax to quote, and the program's path is not read as an argument (cmd splits those at ``=`` ``,`` ``;``)."""
    return (
        "@echo off\r\n"
        "rem Fotothiki: Unison starts this like ssh. Run the command here, as its own process.\r\n"
        "shift & shift & shift & shift & shift\r\n"
        f'set "UNISONBACKUPDIR=%{SERVER_BACKUP_VAR}%"\r\n'
        f'set "UNISONLOCALHOSTNAME=%{SERVER_HOST_VAR}%"\r\n'
        'if not defined HOME set "HOME=%USERPROFILE%"\r\n'
        f'"%{SERVER_PROGRAM_VAR}%" %2 %3 %4 %5 %6 %7 %8 %9\r\n'
        "exit /b %errorlevel%\r\n"
    )


SSH_LOG_VAR = "FOTOTHIKI_SSH_LOG"
SSH_PROGRAM_VAR = "FOTOTHIKI_SSH"


def remote_ssh_script() -> str:
    """``-sshcmd`` for side b on another computer: ssh, with its own messages in a file instead of Unison's output.

    ssh sets O_NONBLOCK on its stderr, which it shares with Unison's stdout (one pipe to the app): when the app reads
    a little late and the pipe is full, Unison's next write fails with Sys_blocked_io and the run dies."""
    return (
        "#!/bin/sh\n"
        "# Fotothiki: Unison starts this in place of ssh. ssh's messages go to a file, not to Unison's output.\n"
        f'exec "${{{SSH_PROGRAM_VAR}:-ssh}}" "$@" 2>>"${{{SSH_LOG_VAR}:-/dev/null}}"\n'
    )


_CMD_UNSAFE = "&^%"  # cmd.exe reads these in the script's own path (the command line Unison builds starts with it)
_SERVER_WORD = "unison"  # servercmd on Windows: local-server.cmd ignores it, so the program's path is not on cmd's line


def _cmd_safe_folder(folder: Path) -> Path:
    """Windows: ``folder`` when cmd.exe can run a script in it; else another per-user folder whose path has none of
    ``& ^ %`` (a profile named "R&D" would otherwise end every drive run with 'Lost connection with the server')."""
    if not any(c in str(folder) for c in _CMD_UNSAFE):
        return folder
    for var in ("LOCALAPPDATA", "APPDATA", "ProgramData", "PUBLIC"):
        base = os.environ.get(var)
        if not base:
            continue
        other = Path(base) / "Fotothiki" / "sync"
        if any(c in str(other) for c in _CMD_UNSAFE):
            continue
        try:
            other.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        return other
    raise UnisonError(
        "no_server_folder",
        f"Fotothiki cannot start Unison for a drive: the folder {folder} has a & ^ or % in its name, and no other "
        "folder is free for it.",
    )


def _ensure_local_server(folder: Path) -> Path:
    if _WINDOWS:
        return _ensure_script(_cmd_safe_folder(folder) / "local-server.cmd", local_server_cmd())
    return _ensure_script(folder / "local-server.sh", local_server_script())


def _ensure_remote_ssh(folder: Path) -> Path:
    return _ensure_script(folder / "remote-ssh.sh", remote_ssh_script())


def _ensure_script(script: Path, text: str) -> Path:
    try:
        current = script.read_bytes()
    except OSError:
        current = b""
    wanted = text.encode("utf-8")
    if current != wanted:
        tmp = script.with_name(script.name + ".tmp")
        tmp.write_bytes(wanted)
        os.chmod(tmp, 0o755)
        os.replace(tmp, script)
    return script


def _ssh_prefs(side: Side, program: str, ssh_script: Path | None = None) -> list[str]:
    """``sshargs``/``sshcmd``/``servercmd`` lines for a remote side, when it is one. ``ssh_script`` is
    ``remote-ssh.sh``; it runs ``side.ssh_command`` (from ``$FOTOTHIKI_SSH``) when one is set."""
    lines = []
    if side.ssh is not None:
        options = [*sshsetup.ssh_options(side.ssh), "-p", str(side.ssh.port)]
        lines.append(f"sshargs = {_unison_words(options)}")
    if ssh_script is not None:
        lines.append(f"sshcmd = {ssh_script}")
    elif side.ssh_command:
        lines.append(f"sshcmd = {side.ssh_command}")
    lines.append(f"servercmd = {_unison_words(_server_words(side, program))}")
    return lines


def _true_case(path: str) -> str:
    """Windows: ``path`` spelled as it is on disk (``Q:/photos`` -> ``Q:/Photos``), the way Unison names a root; the
    drive letter is kept (a subst or mapped drive stays itself). ``path`` itself when it cannot be told."""
    if not _WINDOWS or sys.platform != "win32":
        return path
    try:
        import ctypes

        get_long = ctypes.windll.kernel32.GetLongPathNameW
        get_long.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        get_long.restype = ctypes.c_uint
        buf = ctypes.create_unicode_buffer(32768)
        n = get_long(str(path).replace("/", "\\"), buf, len(buf))
        if 0 < n < len(buf):
            return buf.value.replace("\\", "/")
    except (OSError, AttributeError, ValueError):
        pass
    return path


def _root_aliases(pair: Pair) -> list[str]:
    """Windows: a drive gets another letter when it is plugged in again, and Unison files its archive under the
    root's name, letter included. ``rootalias`` makes every letter one name, so the archive is found again and the
    first-sync question is not asked a second time. (The rest of the path stays in the name: another folder on the
    drive is another pair.)"""
    lines = []
    for side in (pair.a, pair.b):
        path = side.path.as_posix()
        if side.remote or len(path) < 3 or path[1] != ":":
            continue
        spellings = [path]
        true = _true_case(path)
        if true != path and len(true) > 2 and true[1] == ":":
            spellings.append(true)  # Unison names the root as it is on disk: both spellings are the same name
        for spelling in spellings:
            lines.append(
                f"rootalias = //{side.host_name}/{spelling[0].upper()}{spelling[1:]} -> //{side.host_name}/DRIVE{spelling[2:]}"
            )
    return lines


def build_profile(
    pair: Pair,
    *,
    preview: bool,
    force: str | None = None,
    choices: dict[str, str] | None = None,
    auto_paths: Iterable[str] = (),
    local_program: str = "unison",
    server_script: Path | None = None,
    ssh_script: Path | None = None,
) -> str:
    """The text of a profile file. ``preview`` adds ``no*`` for both roots so nothing is changed.

    ``force`` is the side that is right ("a" or "b") for a first sync; ``choices`` maps a path to the side whose
    version wins; ``auto_paths`` are properties-only differences, settled towards side a.
    """
    lines = [
        "# written by Fotothiki for one run; do not edit",
        f"root = {pair.a.root}",
        f"root = {pair.root(B)}",
    ]
    lines += [f"ignore = Name {name}" for name in IGNORE_NAMES]
    lines += [
        "times = true",
        "perms = 0",
        "dontchmod = true",
        "links = false",
        "batch = true",
        "log = false",
        "backup = Name *",
        "backuploc = central",
        "maxbackups = 1",
        "backupprefix =",
        "backupsuffix = .$VERSION.lrheld",
    ]
    if pair.fat:
        lines.append("fat = true")
    if _WINDOWS:
        lines += _root_aliases(pair)
    if pair.b.remote:
        lines += _ssh_prefs(pair.b, pair.b.unison_path or "unison", ssh_script)
    elif pair._local_server and _WINDOWS:
        script = server_script or state_dir() / "local-server.cmd"
        lines += [f"sshcmd = {script}", f"servercmd = {_SERVER_WORD}"]
    elif pair._local_server:
        script = server_script or state_dir() / "local-server.sh"
        lines += [f"sshcmd = {script}", f"servercmd = {_unison_words(_server_words(pair.b, local_program))}"]
    if preview:
        for which in (A, B):
            root = pair.root(which)
            lines += [f"nocreation = {root}", f"nodeletion = {root}", f"noupdate = {root}"]
    else:
        if force in (A, B):
            lines.append(f"force = {pair.root(force)}")
        for path, winner in (choices or {}).items():
            if winner in (A, B):
                lines.append(f"forcepartial = Path {glob_escape(path)} -> {pair.root(winner)}")
        for path in auto_paths:
            lines.append(f"forcepartial = Path {glob_escape(path)} -> {pair.root(A)}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Reading a preview
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SideState:
    status: str  # absent, unchanged, new, changed, deleted, props, present (no archive yet: just "there")
    size: int = 0  # bytes; for a folder its total
    mtime: datetime | None = None  # as printed by Unison, local time of that computer
    kind: str = ""  # "file", "dir" or "" when absent/deleted


@dataclass(frozen=True)
class Item:
    path: str
    a: SideState
    b: SideState
    conflict: bool  # changed on both sides: Unison's ``<-?->``
    props_only: bool = False  # only dates (or other properties) differ, the content is the same

    @property
    def is_dir(self) -> bool:
        return "dir" in (self.a.kind, self.b.kind)

    @property
    def conflict_kind(self) -> str:
        """For a conflict: ``edit_vs_delete``, ``type`` (folder on one side, file on the other), ``different``
        (no archive yet: both sides have it, not the same) or ``both_changed``."""
        if not self.conflict:
            return ""
        if DELETED in (self.a.status, self.b.status):
            return "edit_vs_delete"
        if self.a.kind and self.b.kind and self.a.kind != self.b.kind:
            return "type"
        if self.a.status == "present" and self.b.status == "present":
            return "different"
        return "both_changed"


@dataclass(frozen=True)
class Preview:
    items: list[Item]
    no_archive: bool = False  # the first sync of these two folders: Unison has nothing to compare with


# Two status columns of 8 characters around the arrow ("new file ----> " / "<=?=> deleted   "), then the path.
_ITEM_RE = re.compile(r"^(?P<left>.{8}) (?P<arrow>[<>=?-]{3,7}) (?P<right>.{8}) {3}(?P<path>.*)$")
_DETAIL_RE = re.compile(r"^\S.*?\s*: (?P<state>\S.*)$")
_MODIFIED_RE = re.compile(r"modified on (\d{4}-\d{2}-\d{2}) at\s+(\d{1,2}:\d{2}:\d{2})\s+size (\d+)")
_STATE_WORDS = {"absent": "absent", "deleted": "deleted"}


def _side_state(detail: str) -> SideState:
    text = detail.strip()
    head = re.split(r"\s{2,}|\s+modified on", text, maxsplit=1)[0].strip()
    words = head.split()
    kind = next((w for w in words if w in ("file", "dir", "symlink")), "")
    if head in _STATE_WORDS:
        status = _STATE_WORDS[head]
    elif "props" in words:
        status = PROPS
    elif words and words[0] in ("unchanged", NEW, CHANGED, DELETED):
        status = words[0]
    elif kind:
        status = "present"
    else:
        status = "absent" if "absent" in text else "present"
    size, mtime = 0, None
    match = _MODIFIED_RE.search(text)
    if match:
        size = int(match.group(3))
        try:
            mtime = datetime.strptime(f"{match.group(1)} {match.group(2).strip()}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            mtime = None
    if status in ("absent", "deleted"):
        kind = ""
    return SideState(status, size, mtime, kind)


def parse_preview(text: str) -> Preview:
    """Read Unison's textual report (a run with ``no*`` set for both roots, or a normal one).

    An item is a line with a status column, an arrow, a status column and the path, followed by two lines that
    describe root A and root B in the order the roots were given. The lines are matched by position, never by
    the (truncated) label.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    items: list[Item] = []
    i = 0
    while i < len(lines):
        match = _ITEM_RE.match(lines[i])
        if (
            match
            and i + 2 < len(lines)
            and _DETAIL_RE.match(lines[i + 1])
            and _DETAIL_RE.match(lines[i + 2])
        ):
            path = match.group("path")
            if path.endswith("  "):  # Unison pads the line with two spaces
                path = path[:-2]
            a = _side_state(_DETAIL_RE.match(lines[i + 1]).group("state"))  # type: ignore[union-attr]
            b = _side_state(_DETAIL_RE.match(lines[i + 2]).group("state"))  # type: ignore[union-attr]
            arrow = match.group("arrow")
            conflict = arrow.startswith("<") and arrow.endswith(">")
            props_only = (
                {a.status, b.status} <= {PROPS, "unchanged", "absent"}
                and PROPS in (a.status, b.status)
                and a.status != "absent"
                and b.status != "absent"
            )
            items.append(Item(path, a, b, conflict and "?" in arrow and "-" in arrow, props_only))
            i += 3
            continue
        i += 1
    no_archive = "No archive files were found" in text
    return Preview(items, no_archive)


# ---------------------------------------------------------------------------
# From a preview to a plan
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PlanItem:
    path: str
    is_dir: bool
    direction: str  # to_a, to_b, auto (properties settled towards a) or conflict
    action: str  # new, changed, deleted, props ("deleted": removed from the target side)
    size: int  # bytes copied for new/changed, bytes held for deleted, 0 for props
    item: Item
    children: tuple[tuple[str, int], ...] | None = None  # a folder's files (path from the library root, bytes), once expanded

    @property
    def file_count(self) -> int:
        if self.is_dir and self.children is not None:
            return len(self.children)
        return 1

    @property
    def expanded(self) -> bool:
        return not self.is_dir or self.children is not None

    @property
    def files(self) -> tuple[tuple[str, int], ...]:
        """(path, bytes) for each file this item stands for."""
        if self.is_dir and self.children is not None:
            return self.children
        return ((self.path, self.size),)

    @property
    def source(self) -> str | None:
        """The side whose version wins: "a" or "b" (None for a conflict)."""
        return {TO_A: B, TO_B: A, AUTO: A}.get(self.direction)


@dataclass(frozen=True)
class Plan:
    items: tuple[PlanItem, ...]
    force: str | None = None
    no_archive: bool = False

    def of(self, direction: str, action: str | None = None) -> list[PlanItem]:
        return [i for i in self.items if i.direction == direction and (action is None or i.action == action)]

    def count(self, direction: str, action: str) -> int:
        """Files (a not yet expanded folder counts as one)."""
        return sum(i.file_count for i in self.of(direction, action))

    def size(self, direction: str, action: str) -> int:
        return sum(i.size for i in self.of(direction, action))

    def bytes_to_copy(self, direction: str | None = None) -> int:
        """Bytes that cross to the other side: new and changed items, for one direction or both."""
        wanted = (direction,) if direction else (TO_A, TO_B)
        return sum(self.size(d, act) for d in wanted for act in (NEW, CHANGED))

    @property
    def conflicts(self) -> list[PlanItem]:
        return self.of(CONFLICT)

    @property
    def auto_paths(self) -> list[str]:
        return [i.path for i in self.of(AUTO)]

    @property
    def unexpanded(self) -> list[PlanItem]:
        return [i for i in self.items if not i.expanded]

    @property
    def has_work(self) -> bool:
        """Anything Unison would do without being asked about a conflict."""
        return any(i.direction != CONFLICT for i in self.items)

    @property
    def is_empty(self) -> bool:
        return not self.items

    def expand(self, listing: dict[str, list[tuple[str, int]]]) -> "Plan":
        """The same plan with folders replaced by their files: ``listing`` is the result of ``list_files``."""
        out = []
        for it in self.items:
            if it.is_dir and it.path in listing:
                children = tuple(listing[it.path])
                it = replace(it, children=children, size=it.size)
            out.append(it)
        return replace(self, items=tuple(out))


def _is_there(state: SideState) -> bool:
    return state.status not in ("absent", "deleted")


def _plan_item(item: Item, direction: str, action: str) -> PlanItem:
    flowing = item.b if direction == TO_A else item.a  # the side the content comes from
    target = item.a if direction == TO_A else item.b
    if action == DELETED:
        size = target.size
    elif action == PROPS:
        size = 0
    else:
        size = flowing.size
    return PlanItem(item.path, item.is_dir, direction, action, size, item)


def plan(preview: Preview, *, force: str | None = None) -> Plan:
    """What a sync would do. With ``force`` ("a" or "b") everything flows from that side: what only the other
    side has is deleted there (held), and what differs is overwritten (the old version held). Without it a
    one-sided change flows to the other side, properties-only differences on both sides are settled towards a,
    and every other change on both sides waits for the user."""
    if force not in (None, A, B):
        raise ValueError("force must be 'a', 'b' or None")
    result: list[PlanItem] = []
    for item in preview.items:
        if force:
            src, dst = (item.a, item.b) if force == A else (item.b, item.a)
            direction = TO_B if force == A else TO_A
            if _is_there(src):
                if not _is_there(dst):
                    result.append(_plan_item(item, direction, NEW))
                else:
                    action = PROPS if item.props_only else CHANGED
                    result.append(_plan_item(item, direction, action))
            elif _is_there(dst):
                result.append(_plan_item(item, direction, DELETED))
            continue
        if item.conflict:
            if item.props_only:
                result.append(replace(_plan_item(item, TO_B, PROPS), direction=AUTO))
            else:
                result.append(replace(_plan_item(item, TO_B, CHANGED), direction=CONFLICT, size=0))
            continue
        # One side only: the side that is not "unchanged"/"absent" is the one that moved.
        a_moved = item.a.status not in ("unchanged", "absent")
        direction = TO_B if a_moved else TO_A
        mover, other = (item.a, item.b) if a_moved else (item.b, item.a)
        if mover.status in (DELETED, PROPS):
            action = mover.status
        else:
            action = CHANGED if _is_there(other) else NEW
        result.append(_plan_item(item, direction, action))
    return Plan(tuple(result), force, preview.no_archive)


# ---------------------------------------------------------------------------
# Files inside new or deleted folders
# ---------------------------------------------------------------------------
def is_ignored(rel: str) -> bool:
    """True when any part of the relative path is a name Unison is told to ignore."""
    return any(fnmatch.fnmatchcase(part, pat) for part in rel.split("/") for pat in IGNORE_NAMES)


def _spellings(rel: str) -> list[str]:
    """Unison prints a name the way the *other* computer stores it (a Mac keeps "ί" as two characters), which
    another file system may not find; so try both forms."""
    forms = [rel, unicodedata.normalize("NFC", rel), unicodedata.normalize("NFD", rel)]
    return list(dict.fromkeys(forms))


def _list_local(root: Path, rels: Sequence[str]) -> dict[str, list[tuple[str, int]]]:
    result: dict[str, list[tuple[str, int]]] = {}
    for rel in rels:
        files: list[tuple[str, int]] = []
        top = next((root / form for form in _spellings(rel) if (root / form).is_dir()), root / rel)
        if not top.is_dir():
            result[rel] = files
            continue
        for folder, dirs, names in fsutil.walk(top):
            here = Path(folder).relative_to(root).as_posix()
            dirs[:] = sorted(d for d in dirs if not is_ignored(f"{here}/{d}"))
            for name in sorted(names):
                full = os.path.join(folder, name)
                rel_file = f"{here}/{name}"
                if is_ignored(rel_file) or fsutil.islink_quiet(full):
                    continue
                try:
                    files.append((rel_file, os.lstat(full).st_size))
                except OSError:
                    continue
        result[rel] = sorted(files)
    return result


def _list_remote(root: Path, rels: Sequence[str], run: RunRemote) -> dict[str, list[tuple[str, int]]]:
    args = " ".join(shlex.quote("./" + form) for r in rels for form in _spellings(r))
    script = f"cd {shlex.quote(root.as_posix())} || exit 1\nfind {args} -type f -exec wc -c {{}} + 2>/dev/null\nexit 0\n"
    wanted = {unicodedata.normalize("NFC", r): r for r in rels}
    result: dict[str, list[tuple[str, int]]] = {r: [] for r in rels}
    seen: set[str] = set()
    for path, size in held.parse_wc(run(script)):
        norm = unicodedata.normalize("NFC", path)
        if is_ignored(path) or norm in seen:  # a Mac finds the same folder under both spellings
            continue
        seen.add(norm)
        for key, rel in wanted.items():
            if norm.startswith(key + "/"):
                result[rel].append((path, size))
                break
    for files in result.values():
        files.sort()
    return result


def list_files(side: Side, relpaths: Sequence[str], run_remote: RunRemote | None = None) -> dict[str, list[tuple[str, int]]]:
    """The files inside each folder (``relpath`` from the library root): ``{relpath: [(file path, bytes)]}``.

    Local: ``os.walk``. Remote: one shell command (``find -type f -exec wc -c``, the same on GNU and BSD).
    Names Unison ignores are left out, links are not followed.
    """
    rels = [r for r in relpaths if r]
    if not rels:
        return {}
    if not side.remote:
        return _list_local(side.path, rels)
    run = run_remote or make_remote_runner(side.ssh)  # type: ignore[arg-type]
    return _list_remote(side.path, rels, run)


def expand_plan(plan_: Plan, pair: Pair, run_remote: RunRemote | None = None) -> Plan:
    """Replace each folder in ``plan_`` by its files. A folder that comes from a side is listed there; a folder
    that is deleted is listed on the side that loses it."""
    wanted: dict[str, list[str]] = {A: [], B: []}
    for it in plan_.items:
        if not it.is_dir or it.direction in (CONFLICT, AUTO):
            continue
        if it.action == DELETED:
            holder = B if it.direction == TO_B else A
        else:
            holder = A if it.direction in (TO_B, AUTO) else B
        wanted[holder].append(it.path)
    listing: dict[str, list[tuple[str, int]]] = {}
    for which in (A, B):
        if wanted[which]:
            listing.update(list_files(pair.side(which), wanted[which], run_remote))
    return plan_.expand(listing)


# ---------------------------------------------------------------------------
# Remote helpers: one ssh round trip each
# ---------------------------------------------------------------------------
def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _explain_ssh(stderr: str, label: str = "the other computer") -> str:
    low = stderr.lower()
    if "remote host identification has changed" in low or "host key verification failed" in low:
        return f"The identity of {label} does not match the one saved earlier. Check the address, or set it up again."
    if "permission denied" in low or "authentication failed" in low:
        return f"{_sentence(label)} did not accept this computer's key. Set it up again."
    if "timed out" in low or "timeout" in low:
        return f"{_sentence(label)} did not answer in time. Is it awake and on the network?"
    if any(s in low for s in ("could not resolve", "name or service not known", "nodename nor servname")):
        return "That computer's name cannot be found. Check the address."
    if any(s in low for s in ("connection refused", "no route", "network is unreachable", "connection closed",
                              "connection reset", "unreachable")):  # fmt: skip
        return f"Cannot reach {label}. Is it awake and on the network? Is Remote Login switched on there?"
    last = next((ln.strip() for ln in reversed(stderr.splitlines()) if ln.strip()), "")
    return f"The connection to {label} failed: {last}" if last else f"The connection to {label} failed."


def make_remote_runner(
    target: sshsetup.SshTarget, *, ssh_command: str = "", timeout: float = 600.0
) -> RunRemote:
    """``run(script) -> stdout``: feeds a POSIX sh script to ``sh -s`` over ssh, so the login shell does not matter.
    The script runs on the other computer (Linux or macOS), whatever this one is."""
    ssh_command = ssh_command or sshsetup.ssh_program()

    def run(script: str) -> str:
        argv = [ssh_command, *sshsetup.ssh_options(target), "-p", str(target.port), target.destination, "sh", "-s"]
        try:
            if _WINDOWS:  # as bytes: a text pipe would write "\r\n" for every line end, and sh there reads "\r" as text
                proc = subprocess.run(
                    argv, input=script.encode("utf-8"), capture_output=True, timeout=timeout, env=system_env(),
                    **hidden_window(),
                )  # fmt: skip
                proc.stdout = proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
                proc.stderr = proc.stderr.decode("utf-8", "replace").replace("\r\n", "\n")
            else:
                proc = subprocess.run(
                    argv, input=script, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=timeout, env=system_env(),
                )  # fmt: skip
        except subprocess.TimeoutExpired as exc:
            raise UnisonError("unreachable", _explain_ssh("timed out")) from exc
        except OSError as exc:
            raise UnisonError("unreachable", f"Could not run ssh: {exc.strerror or exc}") from exc
        if proc.returncode != 0:
            if proc.returncode == 255:
                raise UnisonError("unreachable", _explain_ssh(proc.stderr))
            last = next((ln.strip() for ln in reversed(proc.stderr.splitlines()) if ln.strip()), "")
            raise UnisonError("fatal", f"A command on the other computer failed: {last or proc.returncode}")
        return proc.stdout

    return run


@dataclass(frozen=True)
class RemoteInfo:
    host_name: str  # short, lower case
    abs_path: str  # the library folder there, absolute and resolved
    unison_path: str | None  # None: Unison is not installed there
    version: tuple[int, int, int] | None
    path_exists: bool
    home: str = ""


_PROBE = """LRL_LIB={lib}
h=$(hostname -s 2>/dev/null || hostname 2>/dev/null)
h=$(printf '%s' "$h" | tr 'A-Z' 'a-z')
case "$LRL_LIB" in
  "~") p=$HOME ;;
  "~/"*) p="$HOME/${{LRL_LIB#\\~/}}" ;;
  /*) p=$LRL_LIB ;;
  *) p="$HOME/$LRL_LIB" ;;
esac
exists=0
if [ -d "$p" ]; then exists=1; q=$(cd "$p" 2>/dev/null && pwd -P) && p=$q; fi
u=$(command -v unison 2>/dev/null)
if [ -z "$u" ] || [ ! -x "$u" ]; then
  u=
  for d in /opt/homebrew/bin /usr/local/bin /usr/bin "$HOME/.local/bin"; do
    if [ -x "$d/unison" ]; then u="$d/unison"; break; fi
  done
fi
v=
[ -n "$u" ] && v=$("$u" -version 2>&1 | head -n 1)
printf 'LRL_HOST=%s\\nLRL_HOME=%s\\nLRL_PATH=%s\\nLRL_EXISTS=%s\\nLRL_UNISON=%s\\nLRL_VERSION=%s\\n' "$h" "$HOME" "$p" "$exists" "$u" "$v"
"""


def probe_script(library_path: str) -> str:
    return _PROBE.format(lib=shlex.quote(library_path))


def parse_probe(text: str) -> RemoteInfo:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("LRL_") and "=" in line:
            key, _, value = line.partition("=")
            values[key] = value.strip()
    if "LRL_HOST" not in values:
        raise UnisonError("fatal", "The other computer gave an answer that could not be read.")
    version = None
    if values.get("LRL_VERSION"):
        try:
            version = parse_version(values["LRL_VERSION"])
        except UnisonError:
            version = None
    return RemoteInfo(
        host_name=values["LRL_HOST"],
        abs_path=values.get("LRL_PATH", ""),
        unison_path=values.get("LRL_UNISON") or None,
        version=version,
        path_exists=values.get("LRL_EXISTS") == "1",
        home=values.get("LRL_HOME", ""),
    )


def remote_probe(target: sshsetup.SshTarget, library_path: str, run_remote: RunRemote | None = None) -> RemoteInfo:
    """Ask the other computer, in one ssh round trip, for its name, where its library folder really is, and
    which Unison it has. Raises ``unreachable`` when it cannot be reached."""
    run = run_remote or make_remote_runner(target)
    return parse_probe(run(probe_script(library_path)))


def check_remote(info: RemoteInfo, local_version: tuple[int, ...], label: str = "the other computer") -> None:
    """Raise ``missing`` / ``too_old`` with the sentence for the page when the other Unison cannot be used."""
    if info.unison_path is None:
        raise UnisonError("missing", f"Unison is not installed on {label}. There: brew install unison")
    if info.version is None or not compatible(info.version, local_version):
        have = version_text(info.version) if info.version else "an unknown version"
        raise UnisonError(
            "too_old",
            f"Unison on {label} is {have}, too old to talk to {version_text(local_version)} here. "
            f"It needs {version_text(MIN_VERSION[:2])} or newer: brew upgrade unison",
        )


# ---------------------------------------------------------------------------
# Running the process
# ---------------------------------------------------------------------------
_LINE_SPLIT = re.compile(r"[\r\n]")
_SPINNER = re.compile(r"^[-\\|/] \S")


@dataclass
class _Outcome:
    code: int
    lines: list[str]
    cancelled: bool


def _run_unison(
    argv: list[str],
    env: dict[str, str],
    *,
    on_line: Callable[[str], None] | None = None,
    keep: Callable[[str], bool] | None = None,
    cancel: threading.Event | None = None,
    awake: str | None = None,
) -> _Outcome:
    """Run Unison and hand every line (progress lines end in a carriage return) to ``on_line``.

    The output is read on a thread and the main loop wakes every 100 ms to look at ``cancel``: SIGINT first (Unison
    stops after the file in flight), the whole process group killed after a grace period. ``keep`` says which lines
    are returned (default all).
    """
    if cancel is not None and cancel.is_set():
        raise UnisonError("cancelled", "Cancelled.")
    # Windows: no window, and its own process group so that CTRL_BREAK reaches this run only. Elsewhere: its own session.
    own = _spawn_flags() if _WINDOWS else {"start_new_session": True}
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, **own,
        )  # fmt: skip
    except OSError as exc:
        raise UnisonError("missing", f"Unison could not be started: {exc.strerror or exc}") from exc
    if _WINDOWS:
        # Unison reads its profile before it starts ssh / the drive's server, so these are born after the assignment
        # below and join the job; a failure to assign leaves today's behaviour (taskkill of the tree).
        _job_attach(proc)

    items: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        fd = proc.stdout.fileno()  # type: ignore[union-attr]
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            pending += decoder.decode(chunk)
            *done, pending = _LINE_SPLIT.split(pending)
            for line in done:
                items.put(line)
        pending += decoder.decode(b"", final=True)
        if pending:
            items.put(pending)
        items.put(None)
        if _WINDOWS:  # the run thread leaves the close to us while a helper still holds the pipe (a close blocks a read)
            try:
                proc.stdout.close()  # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    helper = start_keep_awake(proc.pid, awake) if awake else None
    kept: list[str] = []
    interrupted_at: float | None = None
    exited_at: float | None = None
    try:
        while True:
            if cancel is not None and cancel.is_set() and interrupted_at is None:
                interrupted_at = time.monotonic()
                try:
                    if _WINDOWS:
                        _interrupt(proc)  # CTRL_BREAK; the tree is ended after the grace period
                    else:
                        proc.send_signal(signal.SIGINT)
                except (OSError, ValueError):
                    pass
            if interrupted_at is not None and time.monotonic() - interrupted_at > _CANCEL_GRACE:
                _kill_group(proc)
            try:
                line = items.get(timeout=0.1)
            except queue.Empty:
                # A helper that outlives Unison (ssh, a hung server) may keep the pipe open: do not wait for it.
                if proc.poll() is not None:
                    exited_at = exited_at or time.monotonic()
                    if time.monotonic() - exited_at > 1.0:
                        break
                continue
            if line is None:
                break
            if not line.strip():
                continue
            if on_line is not None:
                on_line(line)
            if keep is None or keep(line):
                kept.append(line)
        proc.wait()
    finally:
        _kill_group(proc)  # anything Unison left behind in its own session
        if proc.poll() is None:
            proc.wait()
        if helper is not None and helper.poll() is None:
            helper.terminate()
        reader.join(timeout=2)
        if proc.stdout is not None and not (_WINDOWS and reader.is_alive()):
            proc.stdout.close()
    return _Outcome(proc.returncode, kept, interrupted_at is not None)


def _job_attach(proc: subprocess.Popen) -> None:
    """Windows: put the run in a Job Object that kills all its members when ended or when the handle closes.
    Kept on ``proc._fotothiki_job``; None when it could not be made (some sandboxes), which is not an error."""
    proc._fotothiki_job = None  # type: ignore[attr-defined]
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        class _Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
            ]  # fmt: skip

        class _Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")
            ]  # fmt: skip

        class _Ext(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _Basic), ("IoInfo", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]  # fmt: skip

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _Ext()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
        if ok:
            ok = k32.AssignProcessToJobObject(job, int(proc._handle))  # type: ignore[attr-defined]
        if not ok:
            k32.CloseHandle(job)
            return
        proc._fotothiki_job = int(job)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - never fail a run because of the safety net
        proc._fotothiki_job = None  # type: ignore[attr-defined]


def _job_end(proc: subprocess.Popen) -> None:
    """Windows: end everything still in the run's job (also when Unison itself has exited) and close the handle."""
    job = getattr(proc, "_fotothiki_job", None)
    if not job or sys.platform != "win32":
        return
    proc._fotothiki_job = None  # type: ignore[attr-defined]
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.TerminateJobObject(job, 1)
        k32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _kill_tree_windows(proc: subprocess.Popen) -> None:
    """Windows: end Unison and what it started (ssh, the drive's server). Only a process that is still ours:
    a finished one may have given its number to another program."""
    if proc.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15,
            stdin=subprocess.DEVNULL, **hidden_window(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _kill_group(proc: subprocess.Popen) -> None:
    if _WINDOWS:
        _kill_tree_windows(proc)
        _job_end(proc)  # whatever is left in the run's job, also when Unison is already gone
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


_FATAL_HINTS = (
    "lost connection", "connection closed", "connection reset", "connection refused", "timed out", "no route",
    "could not resolve", "name or service not known", "permission denied", "host key verification",
    "remote host identification", "network is unreachable", "unexpected end of file",
)  # fmt: skip


def _error_from(lines: Sequence[str], code: int, pair: Pair | None = None) -> UnisonError:
    """The sentence for a run that died (exit 3, or no report at all)."""
    text = "\n".join(lines)
    low = text.lower()
    fatal = next((ln.strip() for ln in reversed(lines) if "fatal error" in ln.lower()), "")
    detail = (fatal or next((ln.strip() for ln in reversed(lines) if ln.strip()), "")).replace("Fatal error: ", "")
    if any("unison" in ln.lower() and ("not found" in ln.lower() or "no such file" in ln.lower()) for ln in lines):
        return UnisonError("missing", "Unison is not installed on the other computer.")
    if ("version" in low and ("mismatch" in low or "incompatible" in low)) or "protocol" in low and "version" in low:
        return UnisonError("too_old", f"The two versions of Unison cannot work together: {detail}")
    if any(h in low for h in _FATAL_HINTS):
        who = pair.b.label if pair is not None else "the other computer"
        return UnisonError("unreachable", _explain_ssh(text, who))
    if "no such file or directory" in low or "canonical" in low or "does not exist" in low or "cannot find" in low:
        return UnisonError("no_root", f"A library folder could not be found: {detail}")
    return UnisonError("fatal", detail or f"Unison stopped with exit code {code}.")


# ---------------------------------------------------------------------------
# Getting ready: environment, profile, holding folders
# ---------------------------------------------------------------------------
@dataclass
class _Run:
    argv: list[str]
    env: dict[str, str]
    profile: Path
    run: RunRemote | None
    folder: Path
    program: Path
    ssh_log: Path | None = None
    ssh_lines: list[str] = field(default_factory=list)  # ssh's messages, read by _cleanup


def _remote_run(pair: Pair, run_remote: RunRemote | None) -> RunRemote | None:
    if not pair.b.remote:
        return None
    return run_remote or make_remote_runner(pair.b.ssh)  # type: ignore[arg-type]


def _check_roots(pair: Pair) -> None:
    for side in (pair.a, pair.b):
        if not side.remote and not side.path.is_dir():
            raise UnisonError("no_root", f"{side.label} is not available: {side.path} is not there.")


def _prepare(
    pair: Pair, *, preview: bool, force: str | None, choices, auto_paths, run_remote, binary, cancel, seal_old: bool
) -> _Run:
    if pair.a.remote:
        raise ValueError("side a must be a folder on this computer")
    if cancel is not None and cancel.is_set():
        raise UnisonError("cancelled", "Cancelled.")
    program, _version = local_unison(binary)
    _check_roots(pair)
    for side in (pair.a, pair.b):
        if not side.remote:  # the library's old ".lrlight" folders must be converted before Unison looks
            legacy.migrate_library(side.path, cancel.is_set if cancel is not None else None)
    if cancel is not None and cancel.is_set():
        raise UnisonError("cancelled", "Cancelled.")
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    run = _remote_run(pair, run_remote)
    now = datetime.now()
    for which in (A, B):
        side = pair.side(which)
        if side.remote:
            assert run is not None
            state = f'"{side.state}"' if side.state.startswith("$") else shlex.quote(side.state)
            if not legacy.disabled():
                try:  # non-fatal: rename the other computer's old state folder and library folders
                    run(legacy.remote_script(side.path.as_posix(), side.home))
                except UnisonError as exc:
                    if exc.code != "fatal":
                        raise
            # The library folder itself is never created: a missing one means a wrong path or an unmounted disk.
            made = run(
                f"[ -d {shlex.quote(side.path.as_posix())} ] || {{ echo LRL_NO_ROOT; exit 0; }}\n"
                f"mkdir -p -- {shlex.quote(side.held_dir)} {state}\n"
            )
            if "LRL_NO_ROOT" in made:
                raise UnisonError("no_root", f"{side.label} is not available: {side.path} is not there.")
            if seal_old:
                held.remote_seal(run, side.path, held.stamp(now))
        else:
            held.ensure_held_local(side.path)
            if seal_old:
                held.seal(side.path, now)
    server = _ensure_local_server(folder) if pair._local_server else None
    if not pair.b.remote:
        ssh_script = None
    elif _WINDOWS:  # no sh script: Windows' own ssh is Unison's sshcmd (a test's fake one is given as ssh_command)
        ssh_script = None if pair.b.ssh_command else Path(sshsetup.ssh_program())
    else:
        ssh_script = _ensure_remote_ssh(folder)
    text = build_profile(
        pair, preview=preview, force=force, choices=choices, auto_paths=auto_paths,
        local_program=str(program), server_script=server, ssh_script=ssh_script,
    )  # fmt: skip
    name = f"fotothiki-{os.getpid()}-{threading.get_ident()}-{int(time.time() * 1000)}"
    profile = folder / f"{name}.prf"
    profile.write_text(text, encoding="utf-8")
    variables = {
        "UNISON": str(folder),
        "UNISONBACKUPDIR": pair.a.incoming,
        "UNISONLOCALHOSTNAME": pair.a.host_name,
    }
    ssh_log = None
    if _WINDOWS:
        if pair._local_server:  # what local-server.cmd gives the drive's own Unison
            variables[SERVER_BACKUP_VAR] = pair.b.incoming
            variables[SERVER_HOST_VAR] = pair.b.host_name
            variables[SERVER_PROGRAM_VAR] = str(program)
    elif ssh_script is not None:
        ssh_log = folder / f"{name}.ssh.log"
        variables[SSH_LOG_VAR] = str(ssh_log)
        variables[SSH_PROGRAM_VAR] = pair.b.ssh_command or "ssh"
    env = system_env(variables)
    return _Run([str(program), "-ui", "text", name], env, profile, run, folder, program, ssh_log)


def _cleanup(prepared: _Run) -> None:
    try:
        prepared.profile.unlink()
    except OSError:
        pass
    if prepared.ssh_log is not None:
        try:
            text = prepared.ssh_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        prepared.ssh_lines = [ln for ln in text.splitlines()[-40:] if ln.strip()]
        try:
            prepared.ssh_log.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------
def preview(
    pair: Pair,
    *,
    cancel: threading.Event | None = None,
    on_status: Callable[[str], None] | None = None,
    run_remote: RunRemote | None = None,
    binary: Path | str | None = None,
) -> Preview:
    """Compare the two sides and list every difference. Nothing is changed (``no*`` is set for both roots)."""
    prepared = _prepare(pair, preview=True, force=None, choices=None, auto_paths=(), run_remote=run_remote,
                        binary=binary, cancel=cancel, seal_old=False)  # fmt: skip

    def status(line: str) -> None:
        if on_status is None:
            return
        text = line.strip()
        if _SPINNER.match(text):
            on_status(f"Looking at {text[2:].strip()}")
        elif "Contacting server" in text:
            on_status("Contacting the other side")
        elif text.startswith(("Looking for changes", "Reconciling")):
            on_status(text)

    try:
        out = _run_unison(
            prepared.argv, prepared.env, on_line=status, keep=lambda ln: not _SPINNER.match(ln.strip()),
            cancel=cancel, awake="A sync is being prepared",
        )  # fmt: skip
    finally:
        _cleanup(prepared)
    if out.cancelled:
        raise UnisonError("cancelled", "Cancelled.")
    text = "\n".join(out.lines)
    if out.code not in (0, 1, 2):
        raise _error_from([*out.lines, *prepared.ssh_lines], out.code, pair)
    return parse_preview(text)


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Progress:
    percent: float
    done_items: int
    total_items: int
    done_bytes: int
    total_bytes: int
    eta_seconds: int | None
    bytes_per_second: float | None
    current_path: str
    current_direction: str  # to_a, to_b (a delete is "to_a" when it deletes on a), or ""
    current_action: str  # copy, update, props, delete, or ""


@dataclass
class Result:
    transferred: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False
    copied_to_a: list[str] = field(default_factory=list)  # new or updated on a (a folder counts once)
    copied_to_b: list[str] = field(default_factory=list)
    deleted_on_a: list[str] = field(default_factory=list)
    deleted_on_b: list[str] = field(default_factory=list)
    props_on_a: list[str] = field(default_factory=list)  # only dates were set (the content was the same)
    props_on_b: list[str] = field(default_factory=list)
    fatal: str = ""
    finished: bool = False  # Unison printed its closing line
    held_a: str | None = None  # the batch each side sealed after the run
    held_b: str | None = None

    @property
    def copied(self) -> int:
        return len(self.copied_to_a) + len(self.copied_to_b)

    @property
    def deleted(self) -> int:
        return len(self.deleted_on_a) + len(self.deleted_on_b)

    @property
    def ok(self) -> bool:
        return self.finished and not self.fatal and not self.failed and not self.cancelled


_UNITS = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5}
_SIZE = r"(\d+(?:\.\d+)?)\s*([KMGTP]?)i?B"
_PROGRESS_RE = re.compile(
    rf"^\s*(\d+)%\s+(\d+)/(\d+)\s+\({_SIZE} of {_SIZE}\)(?:\s+{_SIZE}/s)?\s+(--:--|[\d:]+) ETA"
)
_BGN_RE = re.compile(r"^\[BGN\] (?P<verb>Copying properties for|Copying|Updating file|Updating|Deleting|Setting|Creating|Merging|Finishing)\b ?(?P<rest>.*)$")
_END_RE = re.compile(r"^\[END\]")
_DONE_RE = re.compile(r"Synchronization complete at \S+\s+\((\d+) items? transferred, (\d+) skipped, (\d+) failed\)")
_REASON_RE = re.compile(r"^\s+(skipped|failed): (?P<rest>.*\))\s*$")


def _split_reason(rest: str) -> tuple[str, str]:
    """``"IMG (1).jpg (contents changed on both sides)"`` -> (path, reason): the reason is the last balanced
    parenthesis, which may itself contain parentheses."""
    depth = 0
    for i in range(len(rest) - 1, -1, -1):
        if rest[i] == ")":
            depth += 1
        elif rest[i] == "(":
            depth -= 1
            if depth == 0:
                return rest[:i].rstrip(), rest[i + 1 : -1]
    return rest, ""


# Windows only: what Unison says when the other computer has a name this one cannot hold, in this app's words.
_WINDOWS_REASONS = (
    ("The name of this Unix file is not allowed under Windows",
     "Windows cannot keep this name (a character it does not allow, a dot or a space at the end, or a device name). "
     "It stays on the other computer."),
    ("Two or more files on a case-sensitive system have names identical except for case",
     "Windows does not tell this name from another one that differs only in capital letters. It stays on the other "
     "computer."),
)  # fmt: skip


def plain_reason(reason: str) -> str:
    """The reason Unison gave for leaving a file, as a sentence for the user (changed only on Windows)."""
    if _WINDOWS:
        for start, text in _WINDOWS_REASONS:
            if reason.startswith(start):
                return text
    return reason


def parse_size(number: str, unit: str) -> int:
    """``("1.2", "K")`` -> bytes. Unison prints B, KiB, MiB, GiB (and TiB) with two decimals."""
    return int(float(number) * _UNITS.get(unit.upper() or "B", 1))


def _eta(text: str) -> int | None:
    if text.startswith("--") or not text:
        return None
    seconds = 0
    for part in text.split(":"):
        try:
            seconds = seconds * 60 + int(part)
        except ValueError:
            return None
    return seconds


def parse_progress(line: str) -> tuple[float, int, int, int, int, float | None, int | None] | None:
    """(percent, done items, total items, done bytes, total bytes, bytes/s, eta) from a progress line."""
    match = _PROGRESS_RE.match(line)
    if not match:
        return None
    pct, done, total, n1, u1, n2, u2, rate_n, rate_u, eta = match.groups()
    rate = parse_size(rate_n, rate_u) if rate_n else None
    return float(pct), int(done), int(total), parse_size(n1, u1), parse_size(n2, u2), rate, _eta(eta)


def _drive_letter_forms(path: str) -> set[str]:
    """Windows: a path in the forms Unison may print it: either slash, the drive letter in capitals or not."""
    slashes = path.replace("\\", "/")
    forms = {path, slashes}
    if len(slashes) > 1 and slashes[1] == ":":
        forms |= {slashes[0].upper() + slashes[1:], slashes[0].lower() + slashes[1:]}
    return forms


def _root_forms(pair: Pair, which: str) -> list[str]:
    side = pair.side(which)
    # Unison prints a root as the path (this computer's own) or as //<host name>//<path> (a server's).
    forms = {pair.root(which), side.root, f"//{side.host_name}/{side.path.as_posix()}"}
    if not side.remote:
        forms.add(os.path.realpath(side.path))
        forms.add(str(side.path))
    if _WINDOWS and not side.remote:  # Unison writes a Windows path with forward slashes, the drive letter in capitals
        for path in {os.path.realpath(side.path), str(side.path), _true_case(str(side.path))}:
            for form in _drive_letter_forms(path):
                forms.update((form, f"//{side.host_name}/{form}"))
    return sorted((f for f in forms if f), key=len, reverse=True)


def _which_root(pair: Pair, text: str) -> tuple[str, str] | None:
    """(side, rest) when ``text`` ends with a root's name: ``<rest> <root>``."""
    for which in (A, B):
        for form in _root_forms(pair, which):
            if text.endswith(form):
                return which, text[: -len(form)]
    return None


class _ApplyReader:
    """Turns Unison's output lines into progress events and the lists in ``Result``."""

    def __init__(self, pair: Pair, on_progress: Callable[[Progress], None] | None):
        self.pair = pair
        self.on_progress = on_progress
        self.result = Result()
        self.path = ""
        self.direction = ""
        self.action = ""
        self.last: tuple | None = None

    def _emit(self) -> None:
        if self.on_progress is None:
            return
        if self.last is None:
            pct, di, ti, db, tb, rate, eta = 0.0, 0, 0, 0, 0, None, None
        else:
            pct, di, ti, db, tb, rate, eta = self.last
        self.on_progress(Progress(pct, di, ti, db, tb, eta, rate, self.path, self.direction, self.action))

    def _operation(self, verb: str, rest: str) -> None:
        pair, result = self.pair, self.result
        self.path, self.direction, self.action = rest, "", ""
        if verb == "Deleting":
            for which in (A, B):
                for form in _root_forms(pair, which):
                    suffix = f" from {form}"
                    if rest.endswith(suffix):
                        path = rest[: -len(suffix)]
                        (result.deleted_on_a if which == A else result.deleted_on_b).append(path)
                        self.path, self.direction, self.action = path, TO_A if which == A else TO_B, "delete"
                        return
            return
        if verb in ("Copying", "Updating file", "Updating", "Copying properties for"):
            for src, dst in ((A, B), (B, A)):
                for s_form in _root_forms(pair, src):
                    for d_form in _root_forms(pair, dst):
                        suffix = f" from {s_form} to {d_form}"
                        if rest.endswith(suffix):
                            path = rest[: -len(suffix)]
                            if verb == "Copying properties for":  # same content, only dates: no copy
                                (result.props_on_b if dst == B else result.props_on_a).append(path)
                            else:
                                (result.copied_to_b if dst == B else result.copied_to_a).append(path)
                            self.path, self.direction = path, TO_B if dst == B else TO_A
                            self.action = {"Copying": "copy", "Copying properties for": "props"}.get(verb, "update")
                            return

    def feed(self, line: str) -> None:
        stripped = line.strip()
        prog = parse_progress(line)
        if prog is not None:
            self.last = prog
            self._emit()
            return
        bgn = _BGN_RE.match(stripped)
        if bgn:
            self._operation(bgn.group("verb"), bgn.group("rest"))
            self._emit()
            return
        if _END_RE.match(stripped):
            self.path, self.direction, self.action = "", "", ""
            return
        done = _DONE_RE.search(stripped)
        if done:
            self.result.transferred = int(done.group(1))
            self.result.finished = True
            return
        reason = _REASON_RE.match(line)
        if reason:
            target = self.result.skipped if reason.group(1) == "skipped" else self.result.failed
            path, why = _split_reason(reason.group("rest"))
            target.append((path, plain_reason(why)))
            return
        if stripped.startswith("Fatal error"):
            self.result.fatal = stripped.removeprefix("Fatal error: ")


def apply(
    pair: Pair,
    *,
    force: str | None = None,
    choices: dict[str, str] | None = None,
    auto_paths: Iterable[str] = (),
    cancel: threading.Event | None = None,
    on_progress: Callable[[Progress], None] | None = None,
    run_remote: RunRemote | None = None,
    binary: Path | str | None = None,
) -> Result:
    """Sync for real.

    ``force`` ("a" or "b"): first sync, that side is right and the other is made to match it. ``choices``: for
    conflicts, ``{path: "a" or "b"}``, the side whose version wins; conflicts not listed are skipped by Unison and
    come up again next time. ``auto_paths``: properties-only differences, settled towards a (``Plan.auto_paths``).

    The holding folders are made before the run, and sealed afterwards on each side (also after a cancel or an
    error), so a sync's held files are in a dated batch (``Result.held_a`` / ``held_b``). A cancel returns a
    ``Result`` with ``cancelled`` set; what was copied stays, the rest comes up again next time. A run that
    could not start or died raises ``UnisonError``.
    """
    if force not in (None, A, B):
        raise ValueError("force must be 'a', 'b' or None")
    prepared = _prepare(pair, preview=False, force=force, choices=choices, auto_paths=auto_paths,
                        run_remote=run_remote, binary=binary, cancel=cancel, seal_old=True)  # fmt: skip
    reader = _ApplyReader(pair, on_progress)
    tail: collections.deque[str] = collections.deque(maxlen=60)

    def keep(line: str) -> bool:
        return parse_progress(line) is None and not _SPINNER.match(line.strip())

    def on_line(line: str) -> None:
        reader.feed(line)
        if keep(line):
            tail.append(line)

    outcome = None
    try:
        outcome = _run_unison(
            prepared.argv, prepared.env, on_line=on_line, keep=lambda _l: False, cancel=cancel,
            awake="A sync is running",
        )  # fmt: skip
    finally:
        _cleanup(prepared)
        result = reader.result
        now = datetime.now()
        for which in (A, B):
            side = pair.side(which)
            try:
                if side.remote:
                    name = held.remote_seal(prepared.run, side.path, held.stamp(now)) if prepared.run else None
                else:
                    name = held.seal(side.path, now)
            except (held.HeldError, UnisonError, OSError):
                name = None
            if which == A:
                result.held_a = name
            else:
                result.held_b = name
    result.cancelled = outcome.cancelled
    if outcome.cancelled:
        return result
    if outcome.code not in (0, 1, 2):  # 3 is fatal; a negative code is a signal
        error = _error_from([*tail, *prepared.ssh_lines], outcome.code, pair)
        result.fatal = error.message
        raise error
    if _WINDOWS and outcome.code in (1, 2) and not result.finished:
        # Windows ends a killed process with code 1 (taskkill, End task): without Unison's closing line it did not finish
        error = _error_from([*tail, *prepared.ssh_lines], outcome.code, pair)
        result.fatal = error.message
        raise error
    result.finished = True  # "Nothing to do" ends the run without a closing line
    return result


__all__ = [
    "IGNORE_NAMES", "Item", "MIN_VERSION", "Pair", "Plan", "PlanItem", "Preview", "Progress", "RemoteInfo", "Result",
    "Side", "SideState", "UnisonError", "apply", "build_profile", "check_remote", "compatible", "expand_plan",
    "find_unison", "glob_escape", "is_ignored", "list_files", "local_unison", "make_remote_runner",
    "parse_preview", "parse_probe", "parse_progress", "parse_size", "parse_version", "plan", "preview",
    "probe_script", "remote_probe", "state_dir", "unison_version", "version_text",
]  # fmt: skip
