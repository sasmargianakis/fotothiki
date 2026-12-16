"""A storage that is a folder on a WebDAV server (Nextcloud, ownCloud, Apache ``mod_dav``, a NAS, ...). No Qt.

Built on ``web.HttpClient`` and the standard library only. ``url`` is the library's folder on the server; every
storage path is below it. Every request carries the login in a Basic ``Authorization`` header that is built once
and kept nowhere else; HTTPS checks the certificate.

**Plain http://** is refused unless the caller says the owner accepted the warning (``allow_plain_http``); then
the login still goes only to the address's own host. Redirects are never followed (``HttpClient`` does not, and a
3xx answer is an error), so the login is never sent to another host or from https down to http, and an
``https://`` address is never tried as ``http://``.

What is used: ``PROPFIND`` (``Depth: 0`` for ``stat``, ``Depth: 1`` for ``list``: ``Depth: infinity`` is refused by
many servers, so a recursive listing walks folder by folder), ``GET`` with ``Range``, ``PUT``, ``MOVE``, ``COPY``,
``DELETE`` and ``MKCOL``.

**All or nothing.** A file is first sent to a staging name (``.fotothiki-storage/staging/uploads/<random>.fotothiki-part``),
its size is checked there, and only then it is given its real name with one ``MOVE``. The real name never holds a
partial file. A copy is made the same way (``COPY`` to the staging name, then ``MOVE``). A file of up to ``CHUNK``
bytes is sent from memory (and may be sent again after a failure); a bigger one is streamed from ``source`` and is
not repeatable, so a connection that fails in the middle is ``Offline`` with nothing published.

**Refusing.** ``only_if_absent`` is a ``MOVE`` with ``Overwrite: F``. ``only_if_stamp`` is a look at the target
and then a ``MOVE`` with ``Overwrite: T`` and an ``If`` header that names the destination and its ETag. Servers
differ in how much of this they honour, so ``check_abilities`` tries each in a scratch folder and sets
``abilities``; where a server does not refuse by itself the backend looks first and then acts, which leaves a short
gap that ``abilities`` admits to. Until ``check_abilities`` has run the "refuses" flags are False and every
conditional step looks first as well as asking the server to refuse.

A ``MOVE`` or ``COPY`` onto a folder would remove the folder with everything in it, so these never run with
``Overwrite: T`` on a name that is a folder: the target is looked at first (a small gap remains between the look
and the call, as with every WebDAV client).

**No resuming.** A dropped upload starts again from the beginning: ``resumes_uploads`` is False and
``resume_offset`` is always 0.

A login is never put in an error, a log or a ``repr``: errors here are our own sentences, built from the HTTP
status, never from the server's text, a URL or a header. A message may name a storage path (relative to the
library).
"""

from __future__ import annotations

import base64
import email.utils
import secrets
import threading
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO, NoReturn

from .base import (
    AREA,
    CHUNK,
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
from .web import HttpClient, Response

STAGING_FOLDER = f"{AREA}/staging/uploads"
SCRATCH_FOLDER = f"{AREA}/scratch"
LISTING_LIMIT = 64 * 1024 * 1024
DAV = "{DAV:}"
REDIRECTS = frozenset({301, 302, 307, 308})
OK_WRITE = frozenset({200, 201, 204})

PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop>'
    b"<d:getcontentlength/><d:getetag/><d:getlastmodified/><d:resourcetype/>"
    b"</d:prop></d:propfind>"
)
_SAFE = "-_.~"
PLAIN_HTTP_REFUSED = (
    "The address starts with http://, so the login would travel unprotected. Use https://, "
    "or accept the warning first."
)


def _where(path: str) -> str:
    return f"'{path}'" if path else "the library's folder"


def _quote(part: str) -> str:
    return urllib.parse.quote(part, safe=_SAFE)


def _etag(value: str | None) -> str:
    text = (value or "").strip()
    if text.startswith("W/"):
        text = text[2:]
    return text.strip('"')


def _http_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError, IndexError):
        return None


def _tell(source) -> int | None:
    try:
        return source.tell()
    except (AttributeError, OSError, ValueError):
        return None


class _ShortSource(StorageError):
    """Private: the source ended before ``size`` bytes."""


@dataclass(frozen=True)
class _Item:
    """One resource of a ``PROPFIND`` answer."""

    path: str
    is_dir: bool
    size: int | None
    etag: str  # without quotes and without ``W/``; "" when the server gave none
    modified_text: str
    modified: float | None

    def entry(self) -> Entry:
        if self.is_dir:
            return Entry(self.path, is_dir=True)
        if self.size is None:
            raise StorageError(f"The storage did not say how big {_where(self.path)} is.")
        tag = self.etag or self.modified_text
        return Entry(self.path, size=self.size, stamp=Stamp(self.size, tag), modified=self.modified)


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


class WebDavStorage(Storage):
    """A folder on a WebDAV server; see the module text."""

    def __init__(
        self,
        url: str,
        user: str,
        password: str,
        *,
        client: HttpClient | None = None,
        staging: str = STAGING_FOLDER,
        allow_plain_http: bool = False,
    ):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("The storage address must start with http:// or https:// and name a host.")
        if parts.scheme == "http" and not allow_plain_http:
            # Nothing is built, so no request (not even a test) can carry the login over an open connection.
            raise ValueError(PLAIN_HTTP_REFUSED)
        if "@" in parts.netloc:
            raise ValueError("The storage address must not hold a login; it is given separately.")
        if ":" in user:
            raise ValueError("A user name cannot contain a colon.")
        self._origin = f"{parts.scheme}://{parts.netloc}"
        segments = [urllib.parse.unquote(part) for part in parts.path.split("/") if part]
        self._base_path = "".join(f"/{_quote(part)}" for part in segments)  # encoded, no trailing slash
        self._base_decoded = "".join(f"/{part}" for part in segments)
        self._staging = clean_path(staging)
        if not self._staging:
            raise ValueError("The staging folder needs a name.")
        self._auth: str | None = None
        if user or password:
            self._auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
        self._owns_client = client is None
        self._client = client if client is not None else HttpClient()
        self._pause: Callable[[float], None] = time.sleep
        self._race_rounds = 20  # how many times ``check_abilities`` lets several MOVEs meet
        self._probed = False
        self.abilities = Abilities(
            refuses_existing_write=False,
            refuses_changed_write=False,
            refuses_existing_move=False,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=False,
            date_step=1.0,
        )

    def __repr__(self) -> str:
        return "WebDavStorage()"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # Addresses and requests

    def _name(self, path: str) -> str:
        """A clean file name for a place a file is written to or deleted from."""
        clean = clean_path(path)
        if clean == "":
            raise BadPath("A file needs a name.")
        if clean.endswith(PART_SUFFIX):  # the same names are kept back on every backend
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean

    def _path_of(self, clean: str, slash: bool = False) -> str:
        text = self._base_path + "".join(f"/{_quote(part)}" for part in clean.split("/") if part)
        if slash or not text:
            text += "/"
        return text

    def _url(self, clean: str, slash: bool = False) -> str:
        return self._origin + self._path_of(clean, slash)

    def _send(
        self,
        method: str,
        clean: str,
        *,
        headers: dict[str, str] | None = None,
        body=None,
        length: int | None = None,
        repeatable: bool = True,
        slash: bool = False,
    ) -> Response:
        head = dict(headers or {})
        if self._auth is not None:
            head["Authorization"] = self._auth
        return self._client.request(
            method, self._url(clean, slash), head, body, length=length, repeatable=repeatable
        )

    def _plain(self, method: str, clean: str, **kwargs) -> tuple[int, dict[str, str]]:
        """Send a request whose answer's body does not matter; (status, headers)."""
        response = self._send(method, clean, **kwargs)
        status, headers = response.status, response.headers
        response.peek(64 * 1024)
        return status, headers

    def _destination(self, clean: str) -> str:
        return self._url(clean)

    # Errors

    @staticmethod
    def _problem(status: int, path: str) -> StorageError:
        """Our own sentence for an answer that was not a success."""
        where = _where(path)
        if status == 401:
            return WrongLogin("The storage refused the login.")
        if status == 403:
            return NotAllowed(f"The storage does not allow this for {where}.")
        if status in (404, 410):
            return NotFound(f"{where} is not on the storage.")
        if status == 409:
            return StorageError(f"The folder for {where} is not there, or a file is in the way.")
        if status == 412:
            return StorageError(f"{where} is not in the state that was expected.")
        if status == 413:
            return StorageError(f"The storage will not take a file as big as {where}.")
        if status == 423:
            return StorageError("The file is locked on the storage.")
        if status == 507:
            return NoSpace(f"There is no room left on the storage for {where}.")
        if status == 501:
            return StorageError("The storage does not support this.")
        if status == 429 or status >= 500:
            return Offline("The storage is not answering properly right now.")
        if 300 <= status < 400:
            return StorageError("The storage sent this address somewhere else; check the web address.")
        return StorageError(f"The storage could not finish this for {where} (answer {status}).")

    def _fail(self, status: int, path: str) -> NoReturn:
        raise self._problem(status, path)

    # Looking

    def _propfind(
        self, clean: str, depth: int, *, folder: bool, loose: list[_Item] | None = None
    ) -> list[_Item] | None:
        """The resources the storage lists for ``clean``; None when it is not there. ``loose`` is given
        what the answer named that is no usable path inside the library."""
        head = {"Depth": str(depth), "Content-Type": "application/xml; charset=utf-8"}
        slash = folder
        for _ in range(2):
            response = self._send("PROPFIND", clean, headers=head, body=PROPFIND_BODY, slash=slash)
            status = response.status
            if status == 207:
                raw = response.read(LISTING_LIMIT)
                return self._parse(raw, self._url(clean, slash), clean, depth, loose)
            response.peek(64 * 1024)
            if status in (404, 409, 410):
                return None
            if status in REDIRECTS and not slash:
                slash = True  # some servers want the closing slash on a folder
                continue
            self._fail(status, clean)
        self._fail(301, clean)

    def _probe(self, clean: str) -> Entry | None:
        found = self._look(clean)
        return None if found is None else found[0]

    def _look(self, clean: str) -> tuple[Entry, bool] | None:
        """(the entry, whether the storage gave an ETag for it); None when it is not there."""
        items = self._propfind(clean, 0, folder=False)
        if not items:
            return None
        item = next((i for i in items if i.path == clean), items[0])
        entry = item.entry()
        if entry.is_dir:
            return Entry(clean, is_dir=True), bool(item.etag)
        return Entry(clean, size=entry.size, stamp=entry.stamp, modified=entry.modified), bool(item.etag)

    def _parse(
        self, raw: bytes, request_url: str, clean: str, depth: int, loose_out: list[_Item] | None = None
    ) -> list[_Item]:
        """The resources of a 207 answer, as paths inside the library. Anything that points elsewhere is
        dropped. For ``Depth: 1`` the answer must hold the folder itself, or it was not about our address."""
        if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:  # no answer of a WebDAV server has either; one with them is a trick
            raise StorageError("The storage gave an answer that could not be understood.")
        root = None
        try:
            root = ET.fromstring(raw.strip())
        except ET.ParseError:
            pass
        if root is None or root.tag != f"{DAV}multistatus":
            raise StorageError("The storage gave an answer that could not be understood.")
        found: dict[str, _Item] = {}
        loose: list[_Item] = []
        for response in root.iter(f"{DAV}response"):
            href_node = response.find(f"{DAV}href")
            if href_node is None or not (href_node.text or "").strip():
                continue
            props = self._props(response)
            if props is None:
                continue
            path = self._relative(request_url, href_node.text.strip())
            item = _Item(path if path is not None else "", *props)
            if path is None:
                loose.append(item)
            else:
                found.setdefault(path, item)
        if loose_out is not None:
            loose_out.extend(loose)
        if depth == 0:
            if clean in found:
                return [found[clean]]
            if len(found) + len(loose) == 1:  # the one answer of a Depth 0 request is about our resource
                only = next(iter(found.values()), None) or loose[0]
                return [_Item(clean, *_fields(only))]
            return []
        if clean not in found:
            if found or loose:
                raise StorageError("The storage's answer does not fit the web address; check the address.")
            return []
        return list(found.values())

    @staticmethod
    def _props(response: ET.Element):
        """(is_dir, size, etag, modified_text, modified) from the properties the server found; None when it
        found none."""
        size = None
        etag = ""
        modified_text = ""
        is_dir = False
        seen = False
        for propstat in response.findall(f"{DAV}propstat"):
            status = (propstat.findtext(f"{DAV}status") or "HTTP/1.1 200 OK").split()
            code = int(status[1]) if len(status) > 1 and status[1].isdigit() else 200
            if not 200 <= code < 300:
                continue
            prop = propstat.find(f"{DAV}prop")
            if prop is None:
                continue
            seen = True
            length = (prop.findtext(f"{DAV}getcontentlength") or "").strip()
            if length.isdigit():
                size = int(length)
            etag = _etag(prop.findtext(f"{DAV}getetag")) or etag
            modified_text = (prop.findtext(f"{DAV}getlastmodified") or "").strip() or modified_text
            kind = prop.find(f"{DAV}resourcetype")
            if kind is not None and kind.find(f"{DAV}collection") is not None:
                is_dir = True
        if not seen:
            return None
        return is_dir, size, etag, modified_text, _http_time(modified_text)

    def _relative(self, request_url: str, href: str) -> str | None:
        """``href`` (an absolute URL, an absolute path or a relative one, percent-encoded in whatever way the
        server likes) as a clean path inside the library; None when it is outside or not a usable name."""
        try:
            joined = urllib.parse.urljoin(request_url, href)
            path = urllib.parse.unquote(urllib.parse.urlsplit(joined).path)
        except ValueError:
            return None
        base = self._base_decoded
        if path.rstrip("/") != base and not path.startswith(base + "/"):
            return None
        rest = path[len(base) :]
        if rest.startswith("/"):
            rest = rest[1:]
        if rest.endswith("/"):
            rest = rest[:-1]
        if "\x00" in rest or "\\" in rest:
            return None
        rest = unicodedata.normalize("NFC", rest)
        if rest == "":
            return ""
        if any(part in ("", ".", "..") for part in rest.split("/")):
            return None
        return rest

    def stat(self, path: str) -> Entry | None:
        clean = clean_path(path)
        if clean.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return self._probe(clean)

    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        clean = clean_path(folder)
        return self._walk(clean, recursive)

    def _children(self, clean: str) -> list[Entry] | None:
        """What is directly in the folder, unfinished files included; None when there is no such folder."""
        items = self._propfind(clean, 1, folder=True)
        if items is None:
            return None
        return [
            item.entry()
            for item in items
            if item.path != clean and item.path and parent_of(item.path) == clean
        ]

    def _holds_something(self, clean: str) -> bool | None:
        """Whether the storage names anything at all besides the folder itself when asked what is in it; None
        when there is no such folder. This counts what a listing leaves out, too: a file whose name this app
        cannot use is still a file, and a ``DELETE`` of the folder would take it along."""
        loose: list[_Item] = []
        items = self._propfind(clean, 1, folder=True, loose=loose)
        if items is None:
            return None
        return bool(loose) or any(item.path != clean for item in items)

    def _walk(self, clean: str, recursive: bool) -> Iterator[Entry]:
        stack = [clean]
        while stack:
            here = stack.pop()
            children = self._children(here)
            for entry in children or ():
                if entry.is_dir:
                    yield entry
                    if recursive:
                        stack.append(entry.path)
                elif not entry.path.endswith(PART_SUFFIX):
                    yield entry

    # Reading

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        clean = self._readable(path)
        return self._read(clean, max(0, start), end)

    def _readable(self, path: str) -> str:
        clean = clean_path(path)
        if clean.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean

    def _read(self, clean: str, start: int, end: int | None) -> Iterator[bytes]:
        if clean == "":
            raise NotFound(f"{_where(clean)} is not a file.")
        if end is not None and end <= start:
            entry = self._probe(clean)
            if entry is None or entry.is_dir:
                raise NotFound(f"{_where(clean)} is not on the storage.")
            return
        headers = {}
        if start or end is not None:
            headers["Range"] = f"bytes={start}-" + ("" if end is None else str(end - 1))
        response = self._send("GET", clean, headers=headers)
        try:
            status = response.status
            if status == 416:
                return  # the range starts past the end of the file
            if status not in (200, 206):
                response.peek(64 * 1024)
                if status in (403, 405, *REDIRECTS):
                    entry = self._probe(clean)  # a folder is no file, however the server answers a GET of it
                    if entry is not None and entry.is_dir:
                        raise NotFound(f"{_where(clean)} is not on the storage.")
                self._fail(status, clean)
            kind = (response.header("content-type") or "").lower()
            if kind.startswith(("httpd/unix-directory", "text/html")):
                entry = self._probe(clean)
                if entry is None or entry.is_dir:
                    raise NotFound(f"{_where(clean)} is not on the storage.")
            skip = 0
            if status == 206:
                if not self._range_starts_at(response.header("content-range"), start):
                    raise StorageError(f"The storage sent the wrong part of {_where(clean)}.")
            elif headers:
                skip = start  # the server ignored Range and sent the whole file
            left = None if end is None else end - start
            for piece in response.iter_content(CHUNK):
                if skip:
                    cut = min(skip, len(piece))
                    piece = piece[cut:]
                    skip -= cut
                if left is not None:
                    piece = piece[:left]
                    left -= len(piece)
                if piece:
                    yield piece
                if left == 0:
                    break
        finally:
            response.close()

    @staticmethod
    def _range_starts_at(value: str | None, start: int) -> bool:
        if not value:
            return True  # a 206 without it: take the server's word
        text = value.strip().lower()
        if not text.startswith("bytes "):
            return False
        first = text[6:].split("-", 1)[0].strip()
        return first.isdigit() and int(first) == start

    # Writing

    @staticmethod
    def _take(source: BinaryIO, count: int, clean: str) -> bytes:
        """Exactly ``count`` bytes from ``source``."""
        pieces: list[bytes] = []
        left = count
        while left > 0:
            piece = source.read(min(CHUNK, left))
            if not piece:
                raise _ShortSource(f"The data for {_where(clean)} ended after {count - left} of {count} bytes.")
            piece = bytes(piece[:left])
            pieces.append(piece)
            left -= len(piece)
        return b"".join(pieces)

    @staticmethod
    def _stream(source: BinaryIO, size: int, clean: str, report: _Reporter) -> Iterator[bytes]:
        done = 0
        while done < size:
            failed = False
            piece = b""
            try:
                piece = source.read(min(CHUNK, size - done))
            except OSError:
                failed = True
            if failed:  # raised here, outside the handler, so that nothing of the system's text is chained
                raise StorageError(f"The data for {_where(clean)} could not be read.")
            if not piece:
                raise _ShortSource(f"The data for {_where(clean)} ended after {done} of {size} bytes.")
            piece = bytes(piece[: size - done])
            yield piece
            done += len(piece)
            report(done)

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
        staged: str | None = f"{self._staging}/{secrets.token_hex(16)}{PART_SUFFIX}"
        try:
            self._upload(staged, clean, source, size, progress)
            stamp = self._publish(staged, clean, size, absent=only_if_absent, expected=only_if_stamp)
            staged = None
            return stamp
        finally:
            if staged is not None:
                self._discard(staged)

    def _upload(self, staged: str, clean: str, source: BinaryIO, size: int, progress: Progress | None) -> None:
        """Put the content in the staging file and check that all of it is there."""
        self._ensure_folder(parent_of(staged))
        report = _Reporter(progress, size)
        if size <= CHUNK:
            data = self._take(source, size, clean)
            for attempt in range(2):
                status, _ = self._plain(
                    "PUT",
                    staged,
                    headers={"Content-Type": "application/octet-stream"},
                    body=data,
                    repeatable=True,
                )
                if status in OK_WRITE:
                    break
                if status == 409 and attempt == 0:
                    self._ensure_folder(parent_of(staged))  # the staging folder went away meanwhile
                    continue
                self._fail(status, clean)
        else:
            status, _ = self._plain(
                "PUT",
                staged,
                headers={"Content-Type": "application/octet-stream"},
                body=self._stream(source, size, clean, report),
                length=size,
                repeatable=False,
            )
            if status not in OK_WRITE:
                self._fail(status, clean)
        report.finish()
        there = self._probe(staged)
        if there is None or there.is_dir or there.size != size:
            raise StorageError(f"The storage did not keep all of {_where(clean)}.")

    def _discard(self, clean: str) -> None:
        """Delete a staging file, if possible. Never raises: it runs where another error is on its way."""
        try:
            self._plain("DELETE", clean, repeatable=False)
        except StorageError:
            pass

    @property
    def _trusts_overwrite_no(self) -> bool:
        return self._probed and self.abilities.refuses_existing_write

    def _move_call(
        self, src: str, dst: str, overwrite: bool, tag: str | None = None, *, copy: bool = False
    ) -> int:
        """One ``MOVE`` (or ``COPY``) with the folders for ``dst`` made when they are missing. The status."""
        head = {"Destination": self._destination(dst), "Overwrite": "T" if overwrite else "F"}
        if tag is not None:
            head["If"] = f'<{self._destination(dst)}> (["{tag}"])'
        method = "COPY" if copy else "MOVE"
        for attempt in range(2):
            status, _ = self._plain(method, src, headers=head, repeatable=False)
            if attempt == 0 and status in (409, 500):
                # A folder missing on the way is a 409 by the book; some servers (Apache with several levels
                # missing) say 500. Make the folder (nothing happens if it is there, as when another device just
                # made it) and try once more; a second failure is the answer.
                self._ensure_folder(parent_of(dst))
                continue
            return status
        return 409

    @staticmethod
    def _tag_ok(tag: str) -> bool:
        return bool(tag) and tag.isascii() and tag.isprintable() and '"' not in tag and "\\" not in tag

    def _publish(
        self,
        staged: str,
        clean: str,
        size: int,
        *,
        absent: bool,
        expected: Stamp | None,
    ) -> Stamp:
        """Give the finished staging file its real name, as the conditions say; the Stamp of what is there."""
        if expected is not None:
            self._replace_expected(staged, clean, expected)
        elif absent:
            if not self._trusts_overwrite_no:
                if self._probe(clean) is not None:
                    raise AlreadyThere(f"{_where(clean)} is already on the storage.")
            status = self._move_call(staged, clean, False)
            if status == 412:
                raise AlreadyThere(f"{_where(clean)} is already on the storage.")
            self._check_moved(status, clean, staged)
        else:
            self._replace_plain(staged, clean)
        entry = self._probe(clean)
        if entry is None or entry.is_dir or entry.stamp is None or entry.size != size:
            raise StorageError(f"{_where(clean)} was changed on the storage right after it was stored.")
        return entry.stamp

    def _check_moved(self, status: int, clean: str, staged: str) -> None:
        if status in OK_WRITE:
            return
        if status == 404:
            raise StorageError(f"The unfinished upload of {_where(clean)} was removed from the storage.")
        self._fail(status, clean)

    def _replace_plain(self, staged: str, clean: str) -> None:
        """Replace whatever file is there. A folder is never replaced."""
        if self._trusts_overwrite_no:
            status = self._move_call(staged, clean, False)
            if status != 412:
                self._check_moved(status, clean, staged)
                return
        for _ in range(2):
            there = self._probe(clean)
            if there is not None and there.is_dir:
                raise StorageError(f"{_where(clean)} is a folder; a file cannot take its place.")
            # Overwrite: T only for a file that was just seen; a name that is free is taken with F.
            status = self._move_call(staged, clean, there is not None)
            if status == 412:
                continue  # the name was taken after the look: look again
            self._check_moved(status, clean, staged)
            return
        raise StorageError(f"{_where(clean)} kept changing on the storage.")

    def _replace_expected(self, staged: str, clean: str, expected: Stamp) -> None:
        """Replace the file only if it still has the stamp ``expected``."""
        found = self._look(clean)
        if found is None or found[0].is_dir or found[0].stamp != expected:
            raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
        _, has_etag = found
        honoured = (not self._probed) or self.abilities.refuses_changed_write
        tag = expected.tag if has_etag and honoured and self._tag_ok(expected.tag) else None
        status = self._move_call(staged, clean, True, tag)
        if status == 412 and tag is not None:
            # Either the file changed, or the server compares ETags strictly and ours was a weak one (Apache
            # gives weak ETags to files changed in the last second). Look again: the same stamp means the
            # second, and then it is look-then-act.
            again = self._probe(clean)
            if again is None or again.is_dir or again.stamp != expected:
                raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
            status = self._move_call(staged, clean, True)
        if status == 412:
            raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
        self._check_moved(status, clean, staged)

    # Folders

    def _ensure_folder(self, clean: str) -> None:
        """The folder and the ones on the way exist afterwards (the library's own folder must be there)."""
        missing: list[str] = []
        cur = clean
        while True:
            found = self._probe(cur)
            if found is None:
                if cur == "":
                    raise NotFound("The library's folder is not on the storage.")
                missing.append(cur)
                cur = parent_of(cur)
                continue
            if not found.is_dir:
                raise StorageError(f"{_where(cur)} is a file, so a folder cannot be made in it.")
            break
        for name in reversed(missing):
            self._mkcol(name)

    def _mkcol(self, clean: str) -> None:
        status, _ = self._plain("MKCOL", clean)
        if status in (200, 201):
            return
        # Whatever the answer, another device (or thread) may just have made it: 405 is the book's "there
        # already", Apache says 403 when two MKCOLs meet. Look.
        there = self._probe(clean)
        if there is not None:
            if there.is_dir:
                return
            raise StorageError(f"{_where(clean)} is a file, so it cannot be a folder.")
        if status == 409:
            parent = self._probe(parent_of(clean)) if clean else None
            if parent is not None and not parent.is_dir:
                raise StorageError(f"{_where(parent_of(clean))} is a file, so a folder cannot be made in it.")
        self._fail(status, clean)

    def make_folder(self, path: str) -> None:
        clean = clean_path(path)
        self._ensure_folder(clean)

    def remove_folder(self, path: str) -> bool:
        clean = clean_path(path)
        if clean == "":
            return False
        there = self._probe(clean)
        if there is None or not there.is_dir:
            return True  # never there, or not a folder as far as the storage is concerned
        for _ in range(2):  # the second look is the one just before the DELETE
            holds = self._holds_something(clean)
            if holds is None:
                return True
            if holds:
                return False
        # A ``DELETE`` of a folder removes everything in it. Nothing can make this call conditional on "still
        # empty" over WebDAV, so a file another device puts into the folder between the look above and this
        # call would go with it. The gap is a few milliseconds; the folder is one this device meant to remove.
        status, _ = self._plain("DELETE", clean, repeatable=False)
        if status in (200, 202, 204, 404):
            return True
        self._fail(status, clean)

    # Moving, copying, deleting

    def _file_here(self, path: str, what: str) -> tuple[str, Entry]:
        clean = clean_path(path)
        entry = self._probe(clean)
        if entry is None:
            raise NotFound(f"{_where(clean)} is not on the storage.")
        if entry.is_dir:
            raise StorageError(f"{what} a folder is not supported.")
        return clean, entry

    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        source = clean_path(src)
        target = self._name(dst)
        if source.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        source, _ = self._file_here(source, "Moving")
        if source == target:
            if overwrite:
                return
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        if overwrite:
            there = self._probe(target)
            if there is not None and there.is_dir:
                raise StorageError(f"{_where(target)} is a folder; a file cannot take its place.")
            status = self._move_call(source, target, True)
        else:
            if not self._trusts_overwrite_no and self._probe(target) is not None:
                raise AlreadyThere(f"{_where(target)} is already on the storage.")
            status = self._move_call(source, target, False)
            if status == 412:
                raise AlreadyThere(f"{_where(target)} is already on the storage.")
        if status == 404:
            raise NotFound(f"{_where(source)} is not on the storage.")
        if status not in OK_WRITE:
            self._fail(status, target)

    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        source = clean_path(src)
        target = self._name(dst)
        if source.endswith(PART_SUFFIX):
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        source, entry = self._file_here(source, "Copying")
        if source == target:
            if overwrite:
                assert entry.stamp is not None
                return entry.stamp
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        staged: str | None = f"{self._staging}/{secrets.token_hex(16)}{PART_SUFFIX}"
        try:
            self._ensure_folder(parent_of(staged))
            status, _ = self._plain(
                "COPY", source, headers={"Destination": self._destination(staged), "Overwrite": "F"}, repeatable=False
            )
            if status == 404:
                raise NotFound(f"{_where(source)} is not on the storage.")
            if status not in OK_WRITE:
                self._fail(status, source)
            stamp = self._publish(staged, target, entry.size, absent=not overwrite, expected=None)
            staged = None
            return stamp
        finally:
            if staged is not None:
                self._discard(staged)

    def delete(self, path: str) -> bool:
        clean = self._name(path) if path != "" else ""
        if clean == "":
            raise StorageError("A folder is not deleted this way.")
        there = self._probe(clean)
        if there is None:
            return False
        if there.is_dir:
            raise StorageError(f"{_where(clean)} is a folder, not a file.")
        # A folder put in the file's place between the look and this call would be deleted with everything in
        # it; WebDAV has no way to say "only if it is a file". The gap is a few milliseconds.
        status, _ = self._plain("DELETE", clean, repeatable=False)
        if status == 404:
            return False
        if status in (200, 202, 204):
            return True
        self._fail(status, clean)

    def delete_if(self, path: str, expected: Stamp) -> bool:
        """Removed with ``If`` naming the expected ETag where the server compares for itself (#9); otherwise,
        and where it gives no ETag, look and then delete (the base)."""
        clean = self._name(path)
        found = self._look(clean)
        if found is None:
            return False
        entry, has_etag = found
        if entry.is_dir or entry.stamp != expected:
            raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
        honoured = (not self._probed) or self.abilities.refuses_changed_write
        if not (has_etag and honoured and self._tag_ok(expected.tag)):
            return super().delete_if(path, expected)
        head = {"If": f'<{self._destination(clean)}> (["{expected.tag}"])'}
        status, _ = self._plain("DELETE", clean, headers=head, repeatable=False)
        if status == 412:
            # The file changed, or the server compares strictly and the ETag was a weak one (see
            # _replace_expected). Look again: the same stamp means the second, and then it is look-then-delete.
            again = self._probe(clean)
            if again is None:
                return False
            if again.is_dir or again.stamp != expected:
                raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
            return super().delete_if(path, expected)
        if status == 404:
            return False
        if status in (200, 202, 204):
            return True
        self._fail(status, clean)

    def abort_unfinished(self, folder: str = "") -> int:
        clean = clean_path(folder)
        if clean != "" and clean != self._staging and not is_inside(self._staging, clean):
            return 0
        children = self._children(self._staging)
        removed = 0
        for entry in children or ():
            if entry.is_dir or not entry.path.endswith(PART_SUFFIX):
                continue
            status, _ = self._plain("DELETE", entry.path, repeatable=False)
            if status in (200, 202, 204):
                removed += 1
            elif status != 404:
                self._fail(status, entry.path)
        return removed

    # What this server does

    def check_abilities(self) -> Abilities:
        """Try it for real, in a scratch folder, and set ``abilities``: does ``MOVE`` with ``Overwrite: F``
        refuse a name that is taken (and leave it alone), does a ``PUT`` keep the exact size, does the server
        give ETags, and does it honour an ``If`` header on the destination of a ``MOVE`` (a wrong tag must be
        refused and leave the file alone; the right one must go through). The login and the right to write are
        tested on the way: their errors are raised."""
        scratch = f"{SCRATCH_FOLDER}/{secrets.token_hex(8)}"
        self._ensure_folder(scratch)
        refuses_existing = refuses_changed = False
        try:
            target, other, third = f"{scratch}/target", f"{scratch}/other", f"{scratch}/third"
            self._put_small(target, b"1")
            there = self._probe(target)
            if there is None or there.size != 1:
                raise StorageError("The storage did not keep a test file whole.")
            self._put_small(other, b"22")
            status = self._move_call(other, target, False)
            refuses_existing = status == 412 and self._read_small(target) == b"1"
            # A server that overwrote after all has put "22" in the target; it is only a scratch file.
            if not refuses_existing:
                self._put_small(target, b"1")
            else:
                # Refusing one request at a time is not refusing: some servers check "is it there" and then
                # rename, and two requests that arrive together both get through. Try it with several.
                refuses_existing = not self._beaten_together(scratch)
            self._put_small(third, b"333")
            found = self._look(target)
            if found is not None and found[1] and found[0].stamp is not None and self._tag_ok(found[0].stamp.tag):
                wrong = self._move_call(third, target, True, "0" * 8 + "-wrong")
                kept = self._read_small(target) == b"1"
                refused_wrong = wrong == 412 and kept
                right_ok = False
                if refused_wrong:
                    for attempt in range(2):
                        again = self._look(target)
                        if again is None or again[0].stamp is None:
                            break
                        right = self._move_call(third, target, True, again[0].stamp.tag)
                        if right in OK_WRITE:
                            right_ok = self._read_small(target) == b"333"
                            break
                        if attempt == 0:
                            self._pause(1.1)  # a fresh file may carry a weak ETag for a second
                refuses_changed = refused_wrong and right_ok
        finally:
            self._remove_scratch(scratch)
        self._probed = True
        self.abilities = Abilities(
            refuses_existing_write=refuses_existing,
            refuses_changed_write=refuses_changed,
            refuses_existing_move=refuses_existing,
            one_step_move=True,
            real_folders=True,
            resumes_uploads=False,
            date_step=1.0,
        )
        return self.abilities

    def _beaten_together(self, scratch: str) -> bool:
        """True when several ``MOVE`` calls with ``Overwrite: F`` to one free name arrive together and more than
        one of them is let through. Each round stages the files first, so the calls start at the same moment."""
        count = 6
        for number in range(self._race_rounds):
            names = [f"{scratch}/race-{number}-{n}" for n in range(count)]
            goal = f"{scratch}/goal-{number}"
            for n, name in enumerate(names):
                self._put_small(name, bytes([65 + n]))
            gate = threading.Barrier(count)
            statuses: list[int] = [0] * count
            failures: list[BaseException] = []

            def go(n: int) -> None:
                try:
                    gate.wait(timeout=30)
                    statuses[n] = self._move_call(names[n], goal, False)
                except BaseException as error:  # a lost connection here is no finding about the server
                    failures.append(error)

            threads = [threading.Thread(target=go, args=(n,)) for n in range(count)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            if sum(1 for status in statuses if status in OK_WRITE) > 1:
                return True
        return False

    def _put_small(self, clean: str, data: bytes) -> None:
        status, _ = self._plain("PUT", clean, body=data, headers={"Content-Type": "application/octet-stream"})
        if status not in OK_WRITE:
            self._fail(status, clean)

    def _read_small(self, clean: str) -> bytes | None:
        response = self._send("GET", clean)
        if response.status != 200:
            response.peek(1024)
            return None
        return response.read(1024 * 1024)

    def _remove_scratch(self, scratch: str) -> None:
        """Delete our own scratch folder (a folder we made a moment ago, with only our test files in it)."""
        try:
            self._plain("DELETE", scratch, repeatable=False)
        except StorageError:
            pass


def _fields(item: _Item):
    return item.is_dir, item.size, item.etag, item.modified_text, item.modified


__all__ = ["STAGING_FOLDER", "SCRATCH_FOLDER", "WebDavStorage"]
