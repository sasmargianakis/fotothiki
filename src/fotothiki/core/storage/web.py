"""A small HTTP client for the storage backends that talk over the web (S3 now, WebDAV later). No Qt.

Standard library only (``http.client`` and ``ssl``). What it adds to those:

- **Connections.** One idle connection is kept per thread and host and used again for the next request; a
  connection that is busy (a download still being read) is never shared, so a second request in the same thread
  opens another one. HTTPS checks the certificate with ``ssl.create_default_context()`` (and an extra
  ``ca_file`` when given); plain HTTP is allowed.
- **Time limits.** 20 seconds to connect, 60 seconds of silence while reading or writing; both can be set.
- **Retries.** A connection that fails, or an answer of 429, 500, 502, 503 or 504, is tried again after 0.5, 1, 2
  and 4 seconds, but only when the caller says the request may be repeated and its body can be sent again (no
  body, or bytes). After the last try a failed connection is ``Offline``; an answer is handed back as it is.
- **Whole answers only.** A body shorter than its announced length is a lost connection (``Offline``): the
  standard library alone would hand over the short body without a word.

Nothing here logs. An exception it raises is built from fixed sentences: never a URL, a query string, a header
value or part of an answer, and it carries no chained exception that could hold one.
"""

from __future__ import annotations

import http.client
import ssl
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Iterator
from urllib.parse import urlsplit

from .base import CHUNK, Offline, StorageError

PAUSES = (0.5, 1.0, 2.0, 4.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
CONNECT_TIMEOUT = 20.0
READ_TIMEOUT = 60.0

_LOST = "The connection to the storage was lost."
_FAILURES = (OSError, http.client.HTTPException)
_READ_FAILURES = (*_FAILURES, ValueError)  # a read on a connection that was closed is a ValueError


class _Idle:
    """The idle connections of one thread, by (scheme, host, port)."""

    __slots__ = ("__weakref__", "by_host")

    def __init__(self):
        self.by_host: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}


class Response:
    """An answer. ``status`` and ``headers`` (names in lower case) are there at once; the body is read whole with
    ``read`` or in pieces with ``iter_content``. Read it to the end or ``close`` it, so that the connection is
    given back (or dropped)."""

    def __init__(self, client: HttpClient, key, conn, raw: http.client.HTTPResponse, method: str, reused: bool):
        self._client = client
        self._key = key
        self._conn = conn
        self._raw = raw
        self._done = False
        self._received = 0
        self.reused = reused
        self.status: int = raw.status
        self.headers: dict[str, str] = {name.lower(): value for name, value in raw.headers.items()}
        self._expected: int | None = None
        if method != "HEAD" and self.status not in (204, 304) and not 100 <= self.status < 200:
            if "chunked" not in self.headers.get("transfer-encoding", "").lower():
                try:
                    self._expected = int(self.headers["content-length"])
                except (KeyError, ValueError):
                    self._expected = None
        else:
            self._expected = 0
        if self._expected == 0:
            self._finish(read_first=True)

    def header(self, name: str, default: str | None = None) -> str | None:
        return self.headers.get(name.lower(), default)

    # Giving the connection back

    def _finish(self, *, read_first: bool = False) -> None:
        if self._done:
            return
        self._done = True
        reusable = False
        if read_first:
            try:
                self._raw.read()
            except _READ_FAILURES:
                pass
        try:
            reusable = self._raw.isclosed() and not self._raw.will_close
        except _READ_FAILURES:
            reusable = False
        if reusable:
            self._client._release(self._key, self._conn)
        else:
            self._conn.close()

    def close(self) -> None:
        """Stop reading. The connection is dropped unless the whole body was already read."""
        if not self._done:
            self._done = True
            self._conn.close()

    def _drop(self) -> Offline:
        self._done = True
        self._conn.close()
        return Offline(_LOST)

    # Reading

    def _read_piece(self, count: int) -> bytes:
        """At most ``count`` bytes; ``b""`` at the end. A body that ends early is ``Offline``."""
        if self._done:
            return b""
        failed = False
        try:
            piece = self._raw.read(count)
        except _READ_FAILURES:
            failed = True
            piece = b""
        if failed:
            raise self._drop()
        self._received += len(piece)
        if not piece:
            if self._expected is not None and self._received != self._expected:
                raise self._drop()
            self._finish()
        elif self._expected is not None and self._received >= self._expected:
            self._finish()
        return piece

    def iter_content(self, size: int = CHUNK) -> Iterator[bytes]:
        """The body in pieces of at most ``min(size, CHUNK)`` bytes."""
        size = max(1, min(size, CHUNK))
        try:
            while True:
                piece = self._read_piece(size)
                if not piece:
                    return
                yield piece
        finally:
            self.close()

    def read(self, max_bytes: int = 16 * 1024 * 1024) -> bytes:
        """The whole body. More than ``max_bytes`` of it is a ``StorageError`` (and the connection is dropped)."""
        parts: list[bytes] = []
        total = 0
        while True:
            piece = self._read_piece(CHUNK)
            if not piece:
                return b"".join(parts)
            total += len(piece)
            if total > max_bytes:
                self.close()
                raise StorageError("The storage's answer is too big.")
            parts.append(piece)

    def peek(self, max_bytes: int = 256 * 1024) -> bytes:
        """The first ``max_bytes`` of the body at most (an error text, say); the rest is dropped."""
        parts: list[bytes] = []
        total = 0
        try:
            while total < max_bytes:
                piece = self._read_piece(min(CHUNK, max_bytes - total))
                if not piece:
                    break
                parts.append(piece)
                total += len(piece)
        except Offline:
            pass
        finally:
            self.close()
        return b"".join(parts)


class HttpClient:
    """Sends requests; see the module text. One client can be used from many threads at once."""

    def __init__(
        self,
        *,
        ca_file: str | None = None,
        connect_timeout: float = CONNECT_TIMEOUT,
        read_timeout: float = READ_TIMEOUT,
        pause: Callable[[float], None] = time.sleep,
        pauses: tuple[float, ...] = PAUSES,
    ):
        self.ca_file = ca_file
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.pause = pause
        self.pauses = tuple(pauses)
        self._local = threading.local()
        self._lock = threading.Lock()
        self._idles: weakref.WeakSet[_Idle] = weakref.WeakSet()
        self._context: ssl.SSLContext | None = None

    # Connections

    def _my_idle(self) -> _Idle:
        idle = getattr(self._local, "idle", None)
        if idle is None:
            idle = _Idle()
            self._local.idle = idle
            with self._lock:
                self._idles.add(idle)
        return idle

    def _release(self, key, conn) -> None:
        idle = self._my_idle()
        with self._lock:
            idle.by_host.setdefault(key, []).append(conn)

    def _take_idle(self, key) -> http.client.HTTPConnection | None:
        idle = self._my_idle()
        with self._lock:
            spare = idle.by_host.get(key)
            return spare.pop() if spare else None

    def _drop_idle(self, key) -> None:
        idle = self._my_idle()
        with self._lock:
            spare = idle.by_host.pop(key, [])
        for conn in spare:
            conn.close()

    def _ssl_context(self) -> ssl.SSLContext:
        if self._context is None:
            context = ssl.create_default_context()
            if self.ca_file:
                context.load_verify_locations(cafile=self.ca_file)
            self._context = context
        return self._context

    def _connect(self, key) -> http.client.HTTPConnection:
        scheme, host, port = key
        if scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                host, port, timeout=self.connect_timeout, context=self._ssl_context()
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=self.connect_timeout)
        try:
            conn.connect()
            if conn.sock is not None:
                conn.sock.settimeout(self.read_timeout)
        except BaseException:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        """Close every idle connection of every thread. The client can still be used afterwards."""
        with self._lock:
            conns = [conn for idle in list(self._idles) for spare in idle.by_host.values() for conn in spare]
            for idle in list(self._idles):
                idle.by_host.clear()
        for conn in conns:
            conn.close()

    # Requests

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | Iterable[bytes] | None = None,
        *,
        length: int | None = None,
        repeatable: bool = True,
        progress: Callable[[int], None] | None = None,
    ) -> Response:
        """Send one request and give back its ``Response`` (any status: the caller decides what it means).

        ``body`` is None, bytes, or an iterable of bytes whose total ``length`` is given. ``repeatable`` says that
        sending the request again is harmless; only then, and only with no body or bytes, is it retried.
        ``progress`` is called with the number of body bytes sent so far in the current try.
        """
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("A storage address must start with http:// or https:// and name a host.")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        key = (parts.scheme, parts.hostname, port)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

        data: bytes | None = None
        stream: Iterable[bytes] | None = None
        if body is None:
            size = None
        elif isinstance(body, (bytes, bytearray, memoryview)):
            data = bytes(body)
            size = len(data)
        else:
            if length is None:
                raise ValueError("A streamed body needs its length.")
            stream = body
            size = length
        can_repeat = repeatable and stream is None

        head = {name: value for name, value in (headers or {}).items() if name.lower() != "content-length"}
        if size is not None:
            head["Content-Length"] = str(size)

        attempt = 0
        while True:
            outcome = self._attempt(method, key, target, head, data, stream, progress, can_repeat)
            final = attempt >= len(self.pauses)
            if isinstance(outcome, Response):
                if outcome.status not in RETRY_STATUSES or not can_repeat or final:
                    return outcome
                outcome.peek(64 * 1024)
            elif not can_repeat or final:
                raise Offline(_LOST)
            self.pause(self.pauses[attempt])
            attempt += 1

    def _attempt(self, method, key, target, head, data, stream, progress, can_repeat) -> Response | None:
        """One try (and one more at once when a connection kept from before turns out to be dead).
        None when the connection failed."""
        for round_ in range(2):
            conn = self._take_idle(key)
            reused = conn is not None
            problem = None
            response = None
            try:
                if conn is None:
                    conn = self._connect(key)
                if stream is not None:
                    payload = stream
                elif data is not None and progress is not None:
                    payload = _counted(data, progress)
                else:
                    payload = data
                conn.request(method, target, body=payload, headers=head)
                raw = conn.getresponse()
                response = Response(self, key, conn, raw, method, reused)
            except ssl.SSLCertVerificationError:
                problem = "certificate"
            except _FAILURES:
                problem = "lost"
            except ValueError:
                problem = "invalid"
            except BaseException:
                if conn is not None:
                    conn.close()
                raise
            if problem is None:
                return response
            if conn is not None:
                conn.close()
            if problem == "certificate":
                raise StorageError("The storage's certificate could not be checked.")
            if problem == "invalid":
                raise StorageError("The request to the storage could not be sent.")
            if reused and can_repeat and round_ == 0:
                self._drop_idle(key)
                continue
            return None
        return None


def _counted(data: bytes, progress: Callable[[int], None]) -> Iterator[bytes]:
    sent = 0
    for start in range(0, len(data), CHUNK):
        piece = data[start : start + CHUNK]
        yield piece
        sent += len(piece)
        progress(sent)
