"""A storage that is a folder on an SFTP server (any computer that offers SSH, a NAS, a rented server). No Qt.

Built on ``paramiko``. ``folder`` is the library's folder on the server (absolute, or relative to the login's home
folder); every storage path is below it. Key login only: the private key (without a passphrase) is read from the file
the settings code passes in; no password, no SSH agent and no key from ``~/.ssh`` is ever tried.

**Who the server is.** Only the given ``known_hosts`` file is trusted. A server that is not in it, or whose key differs
from the one in it, is refused (``HostNotTrusted``) before any login is sent. A key that was refused is ``WrongLogin``.

**Connection and sessions.** One SSH connection is kept for the whole storage. Paramiko's ``SFTPClient`` must not be
used by two threads at the same time, so the storage keeps a small pool of SFTP channels on that one connection: an
operation takes an idle channel (or opens a new one, up to ``max_channels`` at once; the server's own limit is
usually 10), and gives it back when it is done. A channel that failed in a way that leaves it in doubt is closed, not
given back. A ``read()`` iterator holds its channel until it is exhausted or closed, and gives it back in a
``finally`` when the caller abandons it.

**Lost connections.** A connection that fails or is dropped is thrown away. A call that is safe to repeat (looking,
listing, making a folder, deleting, reading from where it got to) is repeated on a new connection after 0.5, 1, 2 and
4 seconds; a call that is not (an upload, a rename) is ``Offline`` at once, with nothing published. The pauses can be
given (a test gives none). Opening the connection is repeated the same way: nothing was sent yet.

**All or nothing.** A file is first sent to a staging name (``.fotothiki-storage/staging/uploads/<name>.fotothiki-part``),
the size that arrived is checked, and only then it is given its real name, in one step where the server can do that.
The real name never holds a partial file. SFTP has no copy: a copy is read through this computer into staging and
published the same way.

**Refusing.** ``only_if_absent`` and ``move(overwrite=False)`` are a plain SFTP ``rename``, which OpenSSH refuses when
the name is taken (it makes a hard link first). Whether this server does that, and does it for eight at once, is found
out by ``check_abilities`` in a scratch folder; until then, and wherever the server overwrites, the backend looks
first and then renames, which leaves a short gap that ``abilities`` admits to. Replacing is ``posix-rename`` (an OpenSSH
extension, one step). Where the server does not have it, the old file is moved aside inside the staging folder, the
new one is renamed in, and the old one is removed; if the second step fails the old one is put back. That way is not one
step: a lost connection in the middle leaves the old file under a ``.fotothiki-old`` name in staging (never removed by
``abort_unfinished``), not gone. ``only_if_stamp`` looks at the file and then replaces (``refuses_changed_write`` is
False). A stamp is the size and the server's own date for the file (whole seconds).

**Resuming.** With a ``resume_key`` the staging file is named after the key, path and size, and a failed or dropped
upload keeps it. ``resume_offset`` says how much of it is there; ``write`` continues when the ``source`` stands exactly
there, and starts again otherwise.

**Links and odd names.** Nothing here follows a link on the server: ``lstat`` is used, a link is not a file, is never
listed and never read. Before a path is used the real location of its folder is asked of the server; one that is
outside the library's folder (a link planted in the way) is ``BadPath``. Names that are not valid UTF-8, hold a
backslash or a NUL, or are not in Unicode NFC cannot be used by the app and are left out of listings.

Nothing here logs, and paramiko's own log lines (which can name the server) are switched off for the whole app.
An error the ``source`` of a ``write`` raises by itself (the caller's own, not an ``OSError``) comes out as it is, and
nothing is stored. Errors are our own sentences: never paramiko's text, the host, the user, a key file or key
material, and they carry no chained exception that could hold one. A message may name a storage path (relative to the
library).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import secrets
import socket
import stat as stat_module
import struct
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from typing import BinaryIO

import paramiko
from paramiko.message import Message
from paramiko.sftp import CMD_CLOSE, CMD_INIT, CMD_NAME, CMD_OPENDIR, CMD_READDIR, CMD_VERSION, SFTPError
from paramiko.sftp_attr import SFTPAttributes

from .base import (
    AREA,
    CHUNK,
    DENIED,
    Abilities,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    Entry,
    NoSpace,
    NotAllowed,
    NotFound,
    Offline,
    Progress,
    Stamp,
    Storage,
    StorageError,
    WrongLogin,
    clean_path,
    is_inside,
    parent_of,
)
from .folder import PART_SUFFIX

STAGING_FOLDER = f"{AREA}/staging/uploads"
SCRATCH_FOLDER = f"{AREA}/scratch"
ASIDE_SUFFIX = ".fotothiki-old"  # an old version moved out of the way during a replace; kept, never auto-removed
PAUSES = (0.5, 1.0, 2.0, 4.0)
CONNECT_TIMEOUT = 20.0
READ_TIMEOUT = 60.0
KEEPALIVE = 15.0
MAX_CHANNELS = 8  # at once, for ordinary calls
HARD_CHANNELS = 10  # a call that already holds one (a copy) may take one more up to here; OpenSSH allows 10
IDLE_CHANNELS = 3  # kept open for the next call
WAIT_FOR_CHANNEL = 300.0  # how long a call waits for a free channel before it gives up
PING_AFTER = 10.0  # a channel that was idle this long is asked something small before it is trusted again
WINDOW = 4 * 1024 * 1024  # bytes asked for ahead of the reader, so that memory stays small
POSIX_RENAME = "posix-rename@openssh.com"

# Paramiko reports through ``logging``; its lines can hold the server's address. None of them may reach a log.
_PARAMIKO_LOG = logging.getLogger("paramiko")
_PARAMIKO_LOG.addHandler(logging.NullHandler())
_PARAMIKO_LOG.propagate = False

_LOST = "The connection to the storage was lost."
_UNREACHABLE = "The storage could not be reached."
_NETWORK_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, name, None)
        for name in (
            "ECONNRESET",
            "ECONNABORTED",
            "ECONNREFUSED",
            "EPIPE",
            "ETIMEDOUT",
            "ENETUNREACH",
            "EHOSTUNREACH",
            "ENETDOWN",
            "EHOSTDOWN",
            "ENOTCONN",
            "ESHUTDOWN",
        )
    )
    if code is not None
)


class HostNotTrusted(StorageError):
    """The server is not the one the owner trusted: its key is not known yet, or has changed."""

    code = DENIED


class _ShortSource(StorageError):
    """Private: the source ended before ``size`` bytes."""


class _SourceFailed(StorageError):
    """Private: the source raised an error of its own; ``original`` is handed on to the caller as it is."""

    def __init__(self, original: Exception):
        super().__init__("The data could not be read.")
        self.original = original


class _Retry(Exception):
    """Private: no channel could be had, nothing was sent, trying again is harmless."""


class _Unknown(Exception):
    """Private: raised by the host key policy for a server that is not in the known hosts file."""


class _BadKey(Exception):
    """Private: the key file cannot be used."""

    def __init__(self, needs_passphrase: bool = False):
        super().__init__()
        self.needs_passphrase = needs_passphrase


class _Strict(paramiko.MissingHostKeyPolicy):
    """RejectPolicy with our own exception, so that the two kinds of refusal can be told apart."""

    def missing_host_key(self, client, hostname, key):
        raise _Unknown()


def _where(path: str) -> str:
    return f"'{path}'" if path else "the library's folder"


def _tell(source) -> int | None:
    try:
        return source.tell()
    except (AttributeError, OSError, ValueError):
        return None


class _Reporter:
    """Hands ``progress`` numbers that only go up and never pass ``size``."""

    def __init__(self, progress: Progress | None, size: int):
        self._progress = progress
        self._size = size
        self._last = 0

    def __call__(self, done: int) -> None:
        done = min(done, self._size)
        if self._progress is not None and done > self._last:
            self._last = done
            self._progress(done)

    def finish(self) -> None:
        self(self._size)


class _Channel(paramiko.SFTPClient):
    """One SFTP session on the shared connection. Adds what paramiko's client does not give: the extensions the server
    named, and a directory listing that does not fall over on a name that is not valid UTF-8."""

    extensions: dict[str, bytes] = {}
    gen = 0  # the connection this channel belongs to
    dirty = False  # set while something is half done on it: it is closed, not reused, if it ends that way
    idle_since = 0.0  # when it was last given back

    def _send_version(self):
        message = Message()
        message.add_int(3)
        self._send_packet(CMD_INIT, message)
        kind, data = self._read_packet()
        if kind != CMD_VERSION:
            raise SFTPError("Incompatible sftp protocol")
        version = struct.unpack(">I", data[:4])[0]
        found: dict[str, bytes] = {}
        rest = data[4:]
        try:
            while len(rest) >= 8:  # pairs of (name, value), each a length and that many bytes
                size = struct.unpack(">I", rest[:4])[0]
                name, rest = rest[4 : 4 + size], rest[4 + size :]
                size = struct.unpack(">I", rest[:4])[0]
                value, rest = rest[4 : 4 + size], rest[4 + size :]
                found[name.decode("utf-8", "replace")] = value
        except Exception:  # an odd extension list is no reason to refuse the server
            pass
        self.extensions = found
        return version

    @property
    def has_posix_rename(self) -> bool:
        return POSIX_RENAME in self.extensions

    def scan(self, path: str) -> list[tuple[bytes, SFTPAttributes]]:
        """(raw name, attributes) of everything in the folder, without ``.`` and ``..``. Names stay bytes."""
        path = self._adjust_cwd(path)
        kind, reply = self._request(CMD_OPENDIR, path)
        handle = reply.get_binary()
        found: list[tuple[bytes, SFTPAttributes]] = []
        while True:
            try:
                kind, reply = self._request(CMD_READDIR, handle)
            except EOFError:
                break
            if kind != CMD_NAME:
                raise SFTPError("Expected name response")
            for _ in range(reply.get_int()):
                name = reply.get_string()
                reply.get_string()  # the long name
                attrs = SFTPAttributes._from_msg(reply)
                if name not in (b".", b".."):
                    found.append((name, attrs))
        self._request(CMD_CLOSE, handle)
        return found


def _kind(attrs: SFTPAttributes | None) -> str:
    """``dir``, ``file``, ``link`` or ``other`` (a device, a pipe, ...); ``""`` for nothing."""
    if attrs is None:
        return ""
    mode = attrs.st_mode
    if mode is None:
        return "other"
    if stat_module.S_ISLNK(mode):
        return "link"
    if stat_module.S_ISDIR(mode):
        return "dir"
    if stat_module.S_ISREG(mode):
        return "file"
    return "other"


def _stamp_of(attrs: SFTPAttributes) -> Stamp:
    size = int(attrs.st_size or 0)
    return Stamp(size, str(int(attrs.st_mtime or 0)))


def _entry_of(path: str, attrs: SFTPAttributes) -> Entry:
    return Entry(path, size=int(attrs.st_size or 0), stamp=_stamp_of(attrs), modified=float(attrs.st_mtime or 0))


def _usable(name: str) -> bool:
    """Whether the app can use ``name`` as the last part of a path (the same names every backend leaves out)."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        return False
    return unicodedata.is_normalized("NFC", name)


def _dead(channel: _Channel | None) -> bool:
    if channel is None:
        return True
    try:
        if channel.sock.closed:
            return True
        transport = channel.sock.get_transport()
        return transport is None or not transport.is_active()
    except Exception:
        return True


def _lost(exc: BaseException, channel: _Channel | None) -> bool:
    """Whether ``exc`` means the connection (and not just this one request) is gone."""
    if isinstance(exc, EOFError):
        # A status "end of file" (a read past the end) comes with a text; a connection that ended has none.
        return not exc.args or _settled_dead(channel)
    if isinstance(exc, (paramiko.SSHException, ConnectionError, TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, OSError):
        if exc.errno in _NETWORK_ERRNOS:
            return True
        if exc.errno is None:
            return _settled_dead(channel)  # a server's plain "Failure" has no number; a closed socket has none either
    return False


def _settled_dead(channel: _Channel | None) -> bool:
    """``_dead``, after giving a connection that was just cut a moment to notice it."""
    if _dead(channel):
        return True
    time.sleep(0.1)
    return _dead(channel)


def _translate(exc: BaseException, where: str) -> StorageError:
    """Our own sentence for a failed request. Built outside any handler: no chained exception."""
    place = _where(where)
    if isinstance(exc, OSError):
        code = exc.errno
        if code == errno.ENOENT:
            return NotFound(f"{place} is not on the storage.")
        if code in (errno.EACCES, errno.EPERM, errno.EROFS):
            return NotAllowed(f"The storage does not allow this for {place}.")
        text = str(exc).lower()
        if "space" in text or "quota" in text:
            return NoSpace(f"There is no room left on the storage for {place}.")
    return StorageError(f"The storage could not finish this for {place}.")


class SftpStorage(Storage):
    """A folder on an SFTP server; see the module text."""

    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        folder: str,
        key_file,
        known_hosts,
        *,
        connect_timeout: float = CONNECT_TIMEOUT,
        read_timeout: float = READ_TIMEOUT,
        keepalive: float = KEEPALIVE,
        pause: Callable[[float], None] = time.sleep,
        pauses: tuple[float, ...] = PAUSES,
        staging: str = STAGING_FOLDER,
        max_channels: int = MAX_CHANNELS,
        idle_channels: int = IDLE_CHANNELS,
        wait_for_channel: float = WAIT_FOR_CHANNEL,
        ping_after: float = PING_AFTER,
    ):
        if not str(host).strip():
            raise ValueError("The storage needs an address.")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("The port must be a number from 1 to 65535.")
        if not str(user).strip():
            raise ValueError("The storage needs a user name.")
        if "\x00" in folder:
            raise ValueError("The storage folder is not a valid name.")
        self._host = str(host).strip()
        self._port = port
        self._user = str(user).strip()
        text = folder.strip()
        self._base = "" if text in ("", ".") else (text.rstrip("/") or "/")
        self._key_file = str(key_file)
        self._known_hosts = str(known_hosts)
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._keepalive = keepalive
        self._pause: Callable[[float], None] = pause
        self._pauses = tuple(pauses)
        self._staging = clean_path(staging)
        if not self._staging:
            raise ValueError("The staging folder needs a name.")
        self._max = max(1, max_channels)
        self._hard = max(self._max, HARD_CHANNELS)
        self._keep_idle = max(0, idle_channels)
        self._wait_for_channel = wait_for_channel
        self._ping_after = ping_after
        self._race_rounds = 10  # how many times ``check_abilities`` lets several renames meet
        self._probed = False
        # the pool
        self._lock = threading.Condition()
        self._connect_lock = threading.Lock()
        self._ssh: paramiko.SSHClient | None = None
        self._gen = 0
        self._idle: list[_Channel] = []
        self._busy = 0
        self._cap = 10**6  # lowered when the server refuses another session
        self._real_base: tuple[int, str] | None = None
        self.abilities = Abilities(
            refuses_existing_write=False,
            refuses_changed_write=False,
            refuses_existing_move=False,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=True,
            date_step=1.0,
        )

    def __repr__(self) -> str:
        return "SftpStorage()"

    # ------------------------------------------------------------------------------------------------------------
    # The connection
    # ------------------------------------------------------------------------------------------------------------

    def _load_key(self) -> paramiko.PKey:
        try:
            return paramiko.PKey.from_path(self._key_file)
        except paramiko.PasswordRequiredException:
            raise _BadKey(True) from None
        except Exception:
            raise _BadKey() from None

    def _open_ssh(self) -> paramiko.SSHClient:
        """One new connection, host checked and logged in; a ``StorageError`` otherwise. Every error is built
        after the handler, so that nothing of paramiko's text is chained to it."""
        client = paramiko.SSHClient()
        refusal = ""
        try:
            try:
                client.load_host_keys(self._known_hosts)
            except OSError:
                pass  # no file, or an unreadable one: nothing is trusted then
            client.set_missing_host_key_policy(_Strict())
            key = self._load_key()
            client.connect(
                self._host,
                self._port,
                username=self._user,
                pkey=key,
                allow_agent=False,
                look_for_keys=False,
                timeout=self._connect_timeout,
                banner_timeout=self._connect_timeout,
                auth_timeout=self._connect_timeout,
                channel_timeout=self._read_timeout,
            )
            transport = client.get_transport()
            if transport is not None:
                transport.set_keepalive(int(self._keepalive))
        except _Unknown:
            refusal = "unknown"
        except paramiko.BadHostKeyException:
            refusal = "changed"
        except _BadKey as bad:
            refusal = "passphrase" if bad.needs_passphrase else "key"
        except paramiko.AuthenticationException:
            refusal = "auth"
        except Exception:
            refusal = "offline"
        if not refusal:
            return client
        client.close()
        if refusal == "unknown":
            raise HostNotTrusted("This storage server is not trusted yet: its identity has not been confirmed on this computer.")
        if refusal == "changed":
            raise HostNotTrusted(
                "This storage server no longer has the identity that was confirmed before. "
                "It will not be used until you confirm that this is expected."
            )
        if refusal == "passphrase":
            raise WrongLogin("The key for the storage is protected by a passphrase, which is not supported.")
        if refusal == "key":
            raise WrongLogin("The key for the storage could not be read.")
        if refusal == "auth":
            raise WrongLogin("The storage refused the key.")
        raise Offline(_UNREACHABLE)

    def _connect(self, patient: bool) -> paramiko.SSHClient:
        attempt = 0
        while True:
            problem: Offline | None = None
            try:
                return self._open_ssh()
            except Offline as error:
                problem = error
            if not patient or attempt >= len(self._pauses):
                raise problem
            self._pause(self._pauses[attempt])
            attempt += 1

    def _live_transport(self, patient: bool) -> tuple[paramiko.Transport, int]:
        """The transport of the one connection (made if there is none, or it died) and its number."""
        with self._connect_lock:
            with self._lock:
                client, gen = self._ssh, self._gen
            if client is not None:
                transport = client.get_transport()
                if transport is not None and transport.is_active():
                    return transport, gen
                self._drop(gen)
            fresh = self._connect(patient)
            transport = fresh.get_transport()
            with self._lock:
                self._ssh = fresh
                gen = self._gen
            assert transport is not None
            return transport, gen

    def _drop(self, gen: int) -> None:
        """Throw the connection numbered ``gen`` away (when it is still the current one)."""
        with self._lock:
            if gen != self._gen:
                return
            self._gen += 1
            client, self._ssh = self._ssh, None
            idle, self._idle = self._idle, []
            self._real_base = None
            self._cap = 10**6
            self._lock.notify_all()
        for channel in idle:
            with contextlib.suppress(Exception):
                channel.close()
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    def close(self) -> None:
        with self._lock:
            gen = self._gen
        self._drop(gen)

    def _open_channel(self, transport: paramiko.Transport, gen: int) -> _Channel:
        raw = transport.open_session(timeout=self._connect_timeout)
        raw.settimeout(self._read_timeout)
        raw.invoke_subsystem("sftp")
        channel = _Channel(raw)
        channel.gen = gen
        return channel

    def _take(self, patient: bool = True, extra: bool = False) -> _Channel:
        """A channel, for the caller to give back with ``_give``. Raises ``StorageError`` (cannot connect, not
        trusted, wrong login, ...) or ``_Retry`` (the connection failed before anything was sent)."""
        limit = self._hard if extra else self._max
        deadline = time.monotonic() + self._wait_for_channel
        stale: list[_Channel] = []
        found: _Channel | None = None
        waited_out = False
        with self._lock:
            while True:
                if self._busy < min(limit, self._cap):
                    while self._idle:
                        candidate = self._idle.pop()
                        if candidate.gen != self._gen or _dead(candidate):
                            stale.append(candidate)
                            continue
                        found = candidate
                        break
                    self._busy += 1
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    waited_out = True
                    break
                self._lock.wait(min(left, 5.0))
        for channel in stale:
            with contextlib.suppress(Exception):
                channel.close()
        if waited_out:
            raise StorageError("The storage is too busy right now.")
        if found is not None:
            if time.monotonic() - found.idle_since < self._ping_after or self._answers(found):
                return found
            gen = found.gen
            self._give(found, False)
            self._drop(gen)  # it did not answer: the connection is dead; start again on a new one
            return self._take(patient, extra)
        failure: BaseException | None = None
        gen: int | None = None
        channel: _Channel | None = None
        try:
            transport, gen = self._live_transport(patient)
            channel = self._open_channel(transport, gen)
        except BaseException as exc:  # given back below, outside the handler
            failure = exc
        if failure is None:
            assert channel is not None
            return channel
        refused = isinstance(failure, paramiko.ChannelException)
        with self._lock:
            self._busy -= 1
            if refused:
                self._cap = max(1, self._busy + len(self._idle))  # the server will not take more than it has
            self._lock.notify_all()
        if isinstance(failure, StorageError) or not isinstance(failure, Exception):
            raise failure
        if refused and (self._busy > 0 or self._idle):
            raise _Retry()
        if gen is not None and not refused:
            self._drop(gen)
        raise _Retry()

    @staticmethod
    def _answers(channel: _Channel) -> bool:
        """Whether a channel that has been idle for long still gets an answer."""
        try:
            channel.normalize(".")
        except Exception:
            return False
        return True

    def _give(self, channel: _Channel | None, reuse: bool = True) -> None:
        """Hand a channel back. It is kept for the next call only when all is well; otherwise it is closed."""
        if channel is None:
            return
        keep = False
        with self._lock:
            self._busy -= 1
            if (
                reuse
                and not channel.dirty
                and channel.gen == self._gen
                and len(self._idle) < self._keep_idle
                and not _dead(channel)
            ):
                channel.idle_since = time.monotonic()
                self._idle.append(channel)
                keep = True
            self._lock.notify_all()
        if not keep:
            with contextlib.suppress(Exception):
                channel.close()

    def _run(self, op, *, repeat: bool = True, patient: bool = True, where: str = ""):
        """``op(channel)`` on a channel of the pool. A lost connection is repeated on a new one (``repeat``: the
        call is safe to repeat) after the pauses, and is ``Offline`` at the end. Any other failure is a
        ``StorageError`` with our own sentence."""
        attempt = 0
        while True:
            channel: _Channel | None = None
            failure: BaseException | None = None
            value = None
            try:
                channel = self._take(patient)
                value = op(channel)
            except BaseException as exc:  # judged below, outside the handler
                failure = exc
            if failure is None:
                self._give(channel, True)
                return value
            if isinstance(failure, StorageError):
                self._give(channel, not isinstance(failure, (_ShortSource, _SourceFailed, Offline)))
                raise failure
            if not isinstance(failure, (Exception,)):
                self._give(channel, False)
                raise failure
            nothing_sent = isinstance(failure, _Retry)
            lost = nothing_sent or _lost(failure, channel)
            if lost:
                if channel is not None:
                    gen = channel.gen
                    self._give(channel, False)
                    self._drop(gen)
                if (repeat or nothing_sent) and attempt < len(self._pauses):
                    self._pause(self._pauses[attempt])
                    attempt += 1
                    continue
                raise Offline(_LOST if channel is not None else _UNREACHABLE)
            self._give(channel, False)
            raise _translate(failure, where)

    # ------------------------------------------------------------------------------------------------------------
    # Paths and looking
    # ------------------------------------------------------------------------------------------------------------

    def _abs(self, clean: str) -> str:
        if not clean:
            return self._base or "."
        if not self._base:
            return clean
        if self._base == "/":
            return "/" + clean
        return f"{self._base}/{clean}"

    @staticmethod
    def _lst(channel: _Channel, path: str) -> SFTPAttributes | None:
        """What is at ``path`` itself (a link is not followed); None when there is nothing."""
        try:
            return channel.lstat(path)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            raise

    @staticmethod
    def _followed(channel: _Channel, path: str) -> SFTPAttributes | None:
        """What is at ``path`` with links followed (only for the library's own folder, which may be a link)."""
        try:
            return channel.stat(path)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            raise

    @staticmethod
    def _real(channel: _Channel, path: str) -> str | None:
        try:
            return channel.normalize(path)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            raise

    def _base_real(self, channel: _Channel) -> str:
        with self._lock:
            cached = self._real_base
        if cached is not None and cached[0] == channel.gen:
            return cached[1]
        real = self._real(channel, self._abs(""))
        if real is None:
            raise NotFound("The library's folder is not on the storage.")
        with self._lock:
            self._real_base = (channel.gen, real)
        return real

    def _inside(self, channel: _Channel, folder: str) -> bool:
        """False when the folder is not there; ``BadPath`` when it is, but its real place (a link on the way) is
        outside the library's folder."""
        base = self._base_real(channel)
        if folder == "":
            return True
        real = self._real(channel, self._abs(folder))
        if real is None:
            return False
        if real != base and not real.startswith(base.rstrip("/") + "/"):
            raise BadPath(f"{_where(folder)} leads out of the storage folder.")
        return True

    @staticmethod
    def _try(channel: _Channel, call, *args) -> OSError | None:
        """Run a call whose refusal is information. A lost connection is raised; any other ``OSError`` is returned."""
        try:
            call(*args)
        except OSError as exc:
            if _lost(exc, channel):
                raise
            return exc
        return None

    def _name(self, path: str) -> str:
        """A clean file name for a place a file is written to, moved to or deleted from."""
        clean = clean_path(path)
        if clean == "":
            raise BadPath("A file needs a name.")
        if clean.endswith(PART_SUFFIX):  # the same names are kept back on every backend
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean

    def _readable(self, path: str) -> str:
        clean = clean_path(path)
        if clean.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean

    def _look(self, channel: _Channel, clean: str) -> tuple[str, SFTPAttributes | None]:
        """(kind, attributes) of what is at ``clean`` without following a link; ("", None) when nothing is."""
        if clean == "":
            attrs = self._followed(channel, self._abs(""))  # the library's own folder may be a link to the real one
            self._base_real(channel)
            return _kind(attrs), attrs
        if not self._inside(channel, parent_of(clean)):
            return "", None
        attrs = self._lst(channel, self._abs(clean))
        return _kind(attrs), attrs

    def stat(self, path: str) -> Entry | None:
        clean = self._readable(path)
        return self._run(lambda s: self._stat_on(s, clean), where=clean)

    def _stat_on(self, channel: _Channel, clean: str) -> Entry | None:
        kind, attrs = self._look(channel, clean)
        if kind == "dir":
            return Entry(clean, is_dir=True)
        if kind == "file":
            return _entry_of(clean, attrs)
        return None

    # ------------------------------------------------------------------------------------------------------------
    # Listing
    # ------------------------------------------------------------------------------------------------------------

    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        clean = clean_path(folder)
        return self._walk(clean, recursive)

    def _children(self, clean: str) -> list[Entry] | None:
        """What is directly in the folder, unfinished files included; None when there is no such folder."""
        return self._run(lambda s: self._children_on(s, clean), where=clean)

    def _children_on(self, channel: _Channel, clean: str) -> list[Entry] | None:
        kind, _ = self._look(channel, clean)
        if kind != "dir":
            return None
        found: list[Entry] = []
        for raw, attrs in channel.scan(self._abs(clean)):
            try:
                name = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if not _usable(name):
                continue
            path = f"{clean}/{name}" if clean else name
            kind = _kind(attrs)
            if kind == "dir":
                found.append(Entry(path, is_dir=True))
            elif kind == "file":
                found.append(_entry_of(path, attrs))
        return found

    def _walk(self, clean: str, recursive: bool) -> Iterator[Entry]:
        stack = [clean]
        while stack:
            here = stack.pop()
            for entry in self._children(here) or ():
                if entry.is_dir:
                    yield entry
                    if recursive:
                        stack.append(entry.path)
                elif not entry.path.endswith(PART_SUFFIX):
                    yield entry

    # ------------------------------------------------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------------------------------------------------

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        clean = self._readable(path)
        return self._read(clean, max(0, start), end)

    @staticmethod
    def _pump(handle, start: int, stop: int) -> Iterator[bytes]:
        """The bytes ``start`` .. ``stop`` of an open file, in pieces of at most ``CHUNK``. Requests go out a
        window at a time, so that the server is never waited for one request at a time and memory stays small."""
        position = start
        while position < stop:
            window_end = min(stop, position + WINDOW)
            handle.seek(position)
            handle.prefetch(file_size=window_end)
            while position < window_end:
                piece = handle.read(min(CHUNK, window_end - position))
                if not piece:
                    raise _ShortSource("The file got shorter while it was read.")
                position += len(piece)
                yield piece

    def _read(self, clean: str, start: int, end: int | None) -> Iterator[bytes]:
        if clean == "":
            raise NotFound(f"{_where(clean)} is not a file.")
        position = start
        attempt = 0
        channel: _Channel | None = None
        finished = False
        try:
            while True:
                failure: BaseException | None = None
                try:
                    channel = self._take()
                    for piece in self._read_on(channel, clean, position, end):
                        position += len(piece)
                        attempt = 0
                        yield piece
                    finished = True
                except GeneratorExit:
                    raise
                except BaseException as exc:  # judged below, outside the handler
                    failure = exc
                if failure is None:
                    return
                if isinstance(failure, StorageError):
                    raise failure
                if not isinstance(failure, Exception):
                    raise failure
                nothing_sent = isinstance(failure, _Retry)
                lost = nothing_sent or _lost(failure, channel)
                if not lost:
                    raise _translate(failure, clean)
                if channel is not None:
                    gen = channel.gen
                    self._give(channel, False)
                    channel = None
                    self._drop(gen)
                if attempt >= len(self._pauses):
                    raise Offline(_LOST)
                self._pause(self._pauses[attempt])
                attempt += 1
        finally:
            if channel is not None:
                self._give(channel, finished)

    def _read_on(self, channel: _Channel, clean: str, start: int, end: int | None) -> Iterator[bytes]:
        kind, _ = self._look(channel, clean)
        if kind != "file":
            raise NotFound(f"{_where(clean)} is not on the storage.")
        handle = channel.open(self._abs(clean), "rb", bufsize=0)
        channel.dirty = True  # until every answer to a request has been read
        try:
            size = int(handle.stat().st_size or 0)
            stop = size if end is None else min(end, size)
            yield from self._pump(handle, start, stop)
        finally:
            with contextlib.suppress(Exception):
                handle.close()
        channel.dirty = False

    # ------------------------------------------------------------------------------------------------------------
    # Folders
    # ------------------------------------------------------------------------------------------------------------

    def _ensure_folder(self, channel: _Channel, clean: str) -> None:
        """The folder and the ones on the way exist afterwards; the library's own folder must be there."""
        missing: list[str] = []
        current = clean
        while True:
            if current == "":
                if not self._look_base(channel):
                    raise NotFound("The library's folder is not on the storage.")
                break
            attrs = self._lst(channel, self._abs(current))
            kind = _kind(attrs)
            if kind == "":
                missing.append(current)
                current = parent_of(current)
                continue
            if kind != "dir":
                raise StorageError(f"{_where(current)} is in the way, so a folder cannot be made there.")
            self._inside(channel, current)
            break
        for name in reversed(missing):
            failure = self._try(channel, channel.mkdir, self._abs(name))
            if failure is None:
                continue
            kind = _kind(self._lst(channel, self._abs(name)))
            if kind == "dir":
                continue  # another caller just made it
            if kind != "":
                raise StorageError(f"{_where(name)} is in the way, so a folder cannot be made there.")
            raise _translate(failure, name)

    # The two calls below are for set-up only (Test connection and its "make the folder" button). Normal operation
    # and the automatic sync never make the library's own folder: ``_ensure_folder`` still raises ``NotFound``.

    def _base_parts(self) -> tuple[str, str]:
        """(the library folder's path, the path of the folder it would be made in); the latter is "" for the
        login's home folder."""
        base = self._base
        if base in ("", "/"):
            return base, base
        parent = base.rsplit("/", 1)[0] if "/" in base else ""
        return base, parent or ("/" if base.startswith("/") else "")

    def library_folder_gap(self) -> tuple[str, str, bool] | None:
        """None when the library's folder is there. Otherwise (its path, its parent's path, whether the parent is a
        folder that exists). Only looks; makes nothing."""
        base, parent = self._base_parts()

        def look(channel: _Channel):
            if base in ("", "/") or self._lst(channel, base) is not None:
                return None  # there, or something else is there: the normal checks say what
            if parent == "":
                return base, parent, True
            return base, parent, _kind(self._followed(channel, parent)) == "dir"

        return self._run(look, where=base)

    def make_library_folder(self) -> None:
        """Make the library's own folder, one level, in a parent that exists. Never makes a parent and never
        replaces anything: the plain ``mkdir`` fails when the name is taken."""
        base, parent = self._base_parts()
        if base in ("", "/"):
            raise StorageError("There is no folder to make.")

        def make(channel: _Channel) -> None:
            if self._lst(channel, base) is not None:
                raise StorageError("There is already something with that name on the server.")
            if parent != "" and _kind(self._followed(channel, parent)) != "dir":
                raise NotFound("The folder above it is not on the storage.")
            failure = self._try(channel, channel.mkdir, base)
            if failure is not None:
                raise _translate(failure, base)

        self._run(make, repeat=False, where=base)

    def _look_base(self, channel: _Channel) -> bool:
        kind, _ = self._look(channel, "")
        return kind == "dir"

    def make_folder(self, path: str) -> None:
        clean = clean_path(path)
        self._run(lambda s: self._ensure_folder(s, clean), where=clean)

    def respell_folder(self, old: str, new: str) -> bool:
        source, target = clean_path(old), clean_path(new)
        if not source or not target:
            return False
        return self._run(lambda s: self._case_only_move(s, source, target, folder=True),
                         repeat=False, where=target)

    def remove_folder(self, path: str) -> bool:
        clean = clean_path(path)
        if clean == "":
            return False
        return self._run(lambda s: self._remove_folder_on(s, clean), repeat=False, where=clean)

    def _remove_folder_on(self, channel: _Channel, clean: str) -> bool:
        kind, _ = self._look(channel, clean)
        if kind != "dir":
            return True  # never there, or not a folder as far as the storage is concerned
        failure = self._try(channel, channel.rmdir, self._abs(clean))
        if failure is None:
            return True
        if failure.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise _translate(failure, clean)
        now, _ = self._look(channel, clean)
        if now == "":
            return True  # gone meanwhile
        if now == "dir" and channel.scan(self._abs(clean)):
            return False  # something is in it, a name the app cannot use or a link included
        raise _translate(failure, clean)

    # ------------------------------------------------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------------------------------------------------

    def _staged_name(self, resume_key: str | None, clean: str, size: int) -> str:
        if resume_key is None:
            token = secrets.token_hex(16)
        else:
            token = hashlib.sha256(f"{resume_key}\n{clean}\n{size}".encode()).hexdigest()[:48]
        return f"{self._staging}/{token}{PART_SUFFIX}"

    def resume_offset(self, resume_key: str, path: str, size: int) -> int:
        clean = self._name(path)
        if not resume_key or size <= 0:
            return 0
        staged = self._staged_name(resume_key, clean, size)
        found = self._run(lambda s: self._look(s, staged), where=clean)
        kind, attrs = found
        if kind != "file":
            return 0
        have = int(attrs.st_size or 0)
        return have if have <= size else 0

    def write(
        self,
        path: str,
        source: BinaryIO,
        size: int,
        *,
        only_if_absent: bool = False,
        only_if_stamp: Stamp | None = None,
        resume_key: str | None = None,
        progress: Progress | None = None,
    ) -> Stamp:
        if only_if_absent and only_if_stamp is not None:
            raise ValueError("only_if_absent and only_if_stamp cannot be asked together")
        clean = self._name(path)
        if size < 0:
            raise ValueError("size cannot be negative")
        resume_key = resume_key or None
        staged = self._staged_name(resume_key, clean, size)
        report = _Reporter(progress, size)
        keep = resume_key is not None
        finished = False
        try:
            stamp = self._run(
                lambda s: self._write_on(
                    s, clean, staged, source, size, only_if_absent, only_if_stamp, resume_key is not None, report
                ),
                repeat=False,
                where=clean,
            )
            finished = True
            return stamp
        except _SourceFailed as failed:
            keep = False  # what was sent may not be what the caller meant to send: it is not continued
            own = failed.original
        except (AlreadyThere, ChangedMeanwhile, _ShortSource, BadPath):
            keep = False  # nothing to continue: the upload is complete but unwanted, or cannot be completed
            raise
        finally:
            if not finished and not keep:
                self._discard(staged)
        raise own

    def _write_on(
        self,
        channel: _Channel,
        clean: str,
        staged: str,
        source: BinaryIO,
        size: int,
        absent: bool,
        expected: Stamp | None,
        resumable: bool,
        report: _Reporter,
    ) -> Stamp:
        self._ensure_folder(channel, parent_of(staged))
        offset = 0
        mode = "wx"
        if resumable:
            mode = "w"
            kind, attrs = self._look(channel, staged)
            have = int(attrs.st_size or 0) if kind == "file" else 0
            where = _tell(source)
            if have > 0 and have <= size and where == have:
                offset = have
                mode = "r+"
        self._send_file(channel, self._abs(staged), source, size, offset, mode, report, clean)
        there = self._lst(channel, self._abs(staged))
        if _kind(there) != "file" or int(there.st_size or 0) != size:
            raise StorageError(f"The storage did not keep all of {_where(clean)}.")
        report.finish()
        return self._publish(channel, staged, clean, size, absent=absent, expected=expected)

    def _send_file(
        self,
        channel: _Channel,
        path: str,
        source: BinaryIO,
        size: int,
        offset: int,
        mode: str,
        report: _Reporter,
        clean: str,
    ) -> None:
        """Put bytes ``offset`` .. ``size`` of ``source`` in the file at ``path``. Requests are sent without waiting
        for each answer; the answers are all read when the file is closed, and a failure of any shows there."""
        channel.dirty = True
        handle = channel.open(path, mode, bufsize=0)
        problem = ""
        done = offset
        try:
            handle.set_pipelined(True)
            if offset:
                handle.seek(offset)
            report(done)
            while done < size:
                piece = b""
                failed = False
                own: Exception | None = None
                try:
                    piece = source.read(min(CHUNK, size - done))
                except OSError:
                    failed = True
                except Exception as error:  # the caller's own (a file that changed while it was read)
                    own = error
                if own is not None:
                    raise _SourceFailed(own)
                if failed:
                    problem = "read"
                    break
                if not piece:
                    problem = "short"
                    break
                piece = bytes(piece[: size - done])
                handle.write(piece)
                done += len(piece)
                report(done)
        except BaseException:
            with contextlib.suppress(Exception):
                handle.close()
            raise
        if problem:
            with contextlib.suppress(Exception):
                handle.close()
            if problem == "read":
                raise StorageError(f"The data for {_where(clean)} could not be read.")
            raise _ShortSource(f"The data for {_where(clean)} ended after {done} of {size} bytes.")
        handle.close()  # raises what the server answered to a write
        channel.dirty = False

    def _discard(self, staged: str) -> None:
        """Delete a staging file if that can be done at once. Never raises: it runs where another error is on its way."""
        try:
            self._run(lambda s: self._remove_quietly(s, staged), repeat=False, patient=False, where=staged)
        except StorageError:
            pass

    def _remove_quietly(self, channel: _Channel, path: str) -> None:
        if self._inside(channel, parent_of(path)):
            self._try(channel, channel.remove, self._abs(path))

    @property
    def _trusts_refusal(self) -> bool:
        return self._probed and self.abilities.refuses_existing_write

    def _confirm(self, channel: _Channel, clean: str, size: int) -> Stamp:
        attrs = self._lst(channel, self._abs(clean))
        if _kind(attrs) != "file" or int(attrs.st_size or 0) != size:
            raise StorageError(f"{_where(clean)} was changed on the storage right after it was stored.")
        return _stamp_of(attrs)

    def _publish(
        self, channel: _Channel, staged: str, clean: str, size: int, *, absent: bool, expected: Stamp | None
    ) -> Stamp:
        """Give the finished staging file its real name, as the conditions say; the Stamp of what is there."""
        self._ensure_folder(channel, parent_of(clean))
        if expected is not None:
            kind, attrs = self._look(channel, clean)
            if kind != "file" or _stamp_of(attrs) != expected:
                raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
            self._replace(channel, staged, clean)
        elif absent:
            self._place_new(channel, staged, clean, moving=False)
        else:
            self._replace(channel, staged, clean)
        return self._confirm(channel, clean, size)

    def _place_new(self, channel: _Channel, src: str, dst: str, *, moving: bool) -> None:
        """Give ``src`` the name ``dst``, which must be free (``AlreadyThere`` when it is not)."""
        if not self._trusts_refusal:
            if _kind(self._lst(channel, self._abs(dst))) != "":
                raise AlreadyThere(f"{_where(dst)} is already on the storage.")
        for round_ in range(2):
            failure = self._try(channel, channel.rename, self._abs(src), self._abs(dst))
            if failure is None:
                return
            if _kind(self._lst(channel, self._abs(dst))) != "":
                raise AlreadyThere(f"{_where(dst)} is already on the storage.")
            if _kind(self._lst(channel, self._abs(src))) == "":
                self._gone(src, moving)
            if round_ == 0 and failure.errno == errno.ENOENT:
                self._ensure_folder(channel, parent_of(dst))  # the folder went away meanwhile
                continue
            raise _translate(failure, dst)

    @staticmethod
    def _gone(src: str, moving: bool) -> None:
        if moving:
            raise NotFound(f"{_where(src)} is not on the storage.")
        raise StorageError(f"The unfinished upload of {_where(src)} was removed from the storage.")

    def _replace(self, channel: _Channel, src: str, dst: str, *, moving: bool = False) -> None:
        """Give ``src`` the name ``dst``, replacing a file that is there. A folder is never replaced."""
        if channel.has_posix_rename:
            for round_ in range(2):
                failure = self._try(channel, channel.posix_rename, self._abs(src), self._abs(dst))
                if failure is None:
                    return
                if _kind(self._lst(channel, self._abs(dst))) == "dir":
                    raise StorageError(f"{_where(dst)} is a folder; a file cannot take its place.")
                if _kind(self._lst(channel, self._abs(src))) == "":
                    self._gone(src, moving)
                if round_ == 0 and failure.errno == errno.ENOENT:
                    self._ensure_folder(channel, parent_of(dst))
                    continue
                raise _translate(failure, dst)
        else:
            self._replace_in_steps(channel, src, dst, moving)

    def _replace_in_steps(self, channel: _Channel, src: str, dst: str, moving: bool) -> None:
        """Replace without ``posix-rename``: the old file is moved aside (inside staging), the new one is renamed in,
        the old one is removed; when the second step fails the old one is put back."""
        for _ in range(3):
            kind = _kind(self._lst(channel, self._abs(dst)))
            if kind == "dir":
                raise StorageError(f"{_where(dst)} is a folder; a file cannot take its place.")
            if kind == "":
                failure = self._try(channel, channel.rename, self._abs(src), self._abs(dst))
                if failure is None:
                    return
                if _kind(self._lst(channel, self._abs(dst))) != "":
                    continue  # the name was taken after the look: look again
                if _kind(self._lst(channel, self._abs(src))) == "":
                    self._gone(src, moving)
                raise _translate(failure, dst)
            self._ensure_folder(channel, self._staging)
            aside = f"{self._staging}/{secrets.token_hex(16)}{ASIDE_SUFFIX}"
            failure = self._try(channel, channel.rename, self._abs(dst), self._abs(aside))
            if failure is not None:
                if _kind(self._lst(channel, self._abs(dst))) == "":
                    continue  # it went away meanwhile
                raise _translate(failure, dst)
            failure = self._try(channel, channel.rename, self._abs(src), self._abs(dst))
            if failure is None:
                self._try(channel, channel.remove, self._abs(aside))
                return
            back = self._try(channel, channel.rename, self._abs(aside), self._abs(dst))
            if back is None:
                if _kind(self._lst(channel, self._abs(src))) == "":
                    self._gone(src, moving)
                raise _translate(failure, dst)
            raise StorageError(
                f"{_where(dst)} could not be replaced, and its old version is kept in the storage's own folder."
            )
        raise StorageError(f"{_where(dst)} kept changing on the storage.")

    # ------------------------------------------------------------------------------------------------------------
    # Moving, copying, deleting
    # ------------------------------------------------------------------------------------------------------------

    def _file_here(self, channel: _Channel, clean: str, what: str) -> SFTPAttributes:
        kind, attrs = self._look(channel, clean) if clean else ("dir", None)
        if kind == "dir":
            raise StorageError(f"{what} a folder is not supported.")
        if kind != "file":
            raise NotFound(f"{_where(clean)} is not on the storage.")
        return attrs

    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        source = self._readable(src)
        target = self._name(dst)
        if source == target:
            self._run(lambda s: self._file_here(s, source, "Moving"), where=source)
            if overwrite:
                return
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        self._run(lambda s: self._move_on(s, source, target, overwrite), repeat=False, where=target)

    def _move_on(self, channel: _Channel, source: str, target: str, overwrite: bool) -> None:
        self._file_here(channel, source, "Moving")
        if not overwrite and self._case_only_move(channel, source, target):
            return
        self._ensure_folder(channel, parent_of(target))
        if overwrite:
            self._replace(channel, source, target, moving=True)
        else:
            self._place_new(channel, source, target, moving=True)

    def _case_only_move(self, channel: _Channel, source: str, target: str, *, folder: bool = False) -> bool:
        """A new spelling of the same name in the same folder ("Photo.jpg" to "photo.jpg") on a server whose disk
        ignores case (a Mac): there the new name looks taken, by the file itself (#41). Only when the folder's
        listing holds the old spelling and not the new one is it the same entry; then ``posix-rename`` (a plain
        SFTP rename is link-then-unlink on OpenSSH, which a case-blind disk refuses) gives it the new spelling,
        and nothing else can be at that name. True when done (also: done already, by an earlier try)."""
        if source == target or source.casefold() != target.casefold():
            return False
        if folder and self._look(channel, source)[0] != "dir":
            return False
        if self._look(channel, target)[0] != ("dir" if folder else "file"):
            return False  # a server that tells the two apart: the usual way
        # Both paths resolve. Every differing component must be a single entry, never two
        # distinct folders on a case-sensitive server. Parents are renamed after their children.
        parts = source.split("/")
        for i, (old, new) in enumerate(zip(parts, target.split("/"))):
            if old == new:
                continue
            names = {name for name, _attrs in channel.scan(self._abs("/".join(parts[:i])))}
            old_here = old.encode("utf-8", "surrogateescape") in names
            new_here = new.encode("utf-8", "surrogateescape") in names
            if old_here == new_here:
                return False
            if i == len(parts) - 1 and old_here:
                break
        else:
            return True  # only a parent differs, or already renamed
        if not channel.has_posix_rename:
            raise ChangedMeanwhile("The server cannot safely change this spelling.")
        failure = self._try(channel, channel.posix_rename, self._abs(source), self._abs(target))
        if failure is not None:
            raise _translate(failure, target)
        return True

    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        source = self._readable(src)
        target = self._name(dst)
        staged = self._staged_name(None, target, 0)
        finished = False
        try:
            stamp = self._run(
                lambda s: self._copy_on(s, source, target, staged, overwrite), repeat=False, where=target
            )
            finished = True
            return stamp
        finally:
            if not finished:
                self._discard(staged)

    def _copy_on(self, channel: _Channel, source: str, target: str, staged: str, overwrite: bool) -> Stamp:
        attrs = self._file_here(channel, source, "Copying")
        if source == target:
            if overwrite:
                return _stamp_of(attrs)
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        self._ensure_folder(channel, parent_of(staged))
        reader = self._take(extra=True)  # a second channel: one thread must not send on a channel another one reads
        reading_done = False
        try:
            handle = reader.open(self._abs(source), "rb", bufsize=0)
            reader.dirty = True
            try:
                size = int(handle.stat().st_size or 0)
                self._copy_through(channel, handle, size, staged, target)
                reading_done = True
            finally:
                with contextlib.suppress(Exception):
                    handle.close()
        finally:
            if reading_done:
                reader.dirty = False
            self._give(reader, reading_done)
        return self._publish(channel, staged, target, size, absent=not overwrite, expected=None)

    def _copy_through(self, channel: _Channel, handle, size: int, staged: str, clean: str) -> None:
        pieces = self._pump(handle, 0, size)
        source = _PieceSource(pieces)
        self._send_file(channel, self._abs(staged), source, size, 0, "wx", _Reporter(None, size), clean)
        there = self._lst(channel, self._abs(staged))
        if _kind(there) != "file" or int(there.st_size or 0) != size:
            raise StorageError(f"The storage did not keep all of {_where(clean)}.")

    def delete(self, path: str) -> bool:
        clean = self._name(path) if path != "" else ""
        if clean == "":
            raise StorageError("A folder is not deleted this way.")
        return self._run(lambda s: self._delete_on(s, clean), where=clean)

    def delete_if(self, path: str, expected: Stamp) -> bool:
        # Renamed aside first, then compared (#9): no gap in which another device's version goes with it.
        return self._delete_if_aside(path, expected, SCRATCH_FOLDER)

    def _delete_on(self, channel: _Channel, clean: str) -> bool:
        kind, _ = self._look(channel, clean)
        if kind == "":
            return False
        if kind == "dir":
            raise StorageError(f"{_where(clean)} is a folder, not a file.")
        if kind != "file":
            return False  # a link or something else: not ours, left alone
        failure = self._try(channel, channel.remove, self._abs(clean))
        if failure is None:
            return True
        if failure.errno == errno.ENOENT:
            return False
        raise _translate(failure, clean)

    def abort_unfinished(self, folder: str = "") -> int:
        clean = clean_path(folder)
        if clean != "" and clean != self._staging and not is_inside(self._staging, clean):
            return 0
        children = self._children(self._staging)
        removed = 0
        for entry in children or ():
            if entry.is_dir or not entry.path.endswith(PART_SUFFIX):
                continue
            if self._run(lambda s, p=entry.path: self._remove_part(s, p), repeat=False, where=entry.path):
                removed += 1
        return removed

    def _remove_part(self, channel: _Channel, path: str) -> bool:
        kind, _ = self._look(channel, path)
        if kind != "file":
            return False
        failure = self._try(channel, channel.remove, self._abs(path))
        if failure is None:
            return True
        if failure.errno == errno.ENOENT:
            return False
        raise _translate(failure, path)

    # ------------------------------------------------------------------------------------------------------------
    # What this server does
    # ------------------------------------------------------------------------------------------------------------

    def check_abilities(self) -> Abilities:
        """Try it for real, in a scratch folder, and set ``abilities``: does a plain ``rename`` onto a name that is
        taken fail and leave that file alone, and does it still do so when eight renames arrive together (exactly one
        winner, and the file is that winner's). The login and the right to write are tested on the way: their errors
        are raised. The scratch files are removed again."""
        scratch = f"{SCRATCH_FOLDER}/{secrets.token_hex(8)}"
        refuses = False
        try:
            self._run(lambda s: self._ensure_folder(s, scratch), where=scratch)
            refuses = self._run(lambda s: self._refuses_one(s, scratch), repeat=False, where=scratch)
            if refuses:
                refuses = not self._beaten_together(scratch)
        finally:
            self._remove_scratch(scratch)
        self._probed = True
        self.abilities = Abilities(
            refuses_existing_write=refuses,
            refuses_changed_write=False,
            refuses_existing_move=refuses,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=True,
            date_step=1.0,
        )
        return self.abilities

    def _put_small(self, channel: _Channel, clean: str, data: bytes) -> None:
        handle = channel.open(self._abs(clean), "wx", bufsize=0)
        try:
            handle.write(data)
        finally:
            handle.close()

    def _read_small(self, channel: _Channel, clean: str) -> bytes | None:
        try:
            handle = channel.open(self._abs(clean), "rb", bufsize=0)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                return None
            raise
        try:
            return handle.read(1024 * 1024)
        finally:
            handle.close()

    def _refuses_one(self, channel: _Channel, scratch: str) -> bool:
        target, other = f"{scratch}/target", f"{scratch}/other"
        self._put_small(channel, target, b"1")
        there = self._lst(channel, self._abs(target))
        if _kind(there) != "file" or int(there.st_size or 0) != 1:
            raise StorageError("The storage did not keep a test file whole.")
        self._put_small(channel, other, b"22")
        failure = self._try(channel, channel.rename, self._abs(other), self._abs(target))
        kept = self._read_small(channel, target) == b"1"
        return failure is not None and kept and _kind(self._lst(channel, self._abs(other))) == "file"

    def _beaten_together(self, scratch: str) -> bool:
        """True when several renames onto one free name arrive together and more than one of them is let through (or
        the file is not the one the winner sent), or when that could not be found out. Each round stages the files
        first, and every thread holds its channel before they all start at the same moment."""
        count = 8
        for number in range(self._race_rounds):
            names = [f"{scratch}/race-{number}-{n}" for n in range(count)]
            goal = f"{scratch}/goal-{number}"

            def stage(channel: _Channel) -> None:
                for n, name in enumerate(names):
                    self._put_small(channel, name, bytes([65 + n]))

            self._run(stage, repeat=False, where=scratch)
            gate = threading.Barrier(count)
            outcomes: list[object] = [None] * count

            def go(n: int) -> None:
                def rename(channel: _Channel) -> bool:
                    gate.wait(timeout=30)
                    return self._try(channel, channel.rename, self._abs(names[n]), self._abs(goal)) is None

                try:
                    outcomes[n] = self._run(rename, repeat=False, where=scratch)
                except BaseException as error:  # no finding about the server, but the question stays open
                    outcomes[n] = error

            threads = [threading.Thread(target=go, args=(n,)) for n in range(count)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            if any(isinstance(outcome, BaseException) for outcome in outcomes):
                return True
            winners = [n for n, outcome in enumerate(outcomes) if outcome is True]
            if len(winners) != 1:
                return True
            content = self._run(lambda s: self._read_small(s, goal), where=scratch)
            if content != bytes([65 + winners[0]]):
                return True
        return False

    def _remove_scratch(self, scratch: str) -> None:
        """Delete our own scratch folder (made a moment ago, with only our test files in it). Never raises."""
        try:
            self._run(lambda s: self._remove_scratch_on(s, scratch), repeat=False, patient=False, where=scratch)
        except StorageError:
            pass

    def _remove_scratch_on(self, channel: _Channel, scratch: str) -> None:
        if not self._inside(channel, scratch):
            return
        for raw, attrs in channel.scan(self._abs(scratch)):
            if _kind(attrs) == "file":
                self._try(channel, channel.remove, f"{self._abs(scratch)}/{raw.decode('utf-8', 'replace')}")
        self._try(channel, channel.rmdir, self._abs(scratch))


class _PieceSource:
    """A file-like ``read`` over an iterator of pieces, for ``_send_file``."""

    def __init__(self, pieces: Iterator[bytes]):
        self._pieces = pieces
        self._rest = b""

    def read(self, count: int) -> bytes:
        while len(self._rest) < count:
            try:
                self._rest += next(self._pieces)
            except StopIteration:
                break
        piece, self._rest = self._rest[:count], self._rest[count:]
        return piece


__all__ = ["HostNotTrusted", "SCRATCH_FOLDER", "STAGING_FOLDER", "SftpStorage"]
