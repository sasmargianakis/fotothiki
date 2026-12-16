"""A storage that is a bucket on an S3 server (Amazon, MinIO, Backblaze B2, Wasabi, Cloudflare R2, ...). No Qt.

Built on ``web.HttpClient`` and the standard library only: every request is signed with AWS Signature Version 4
and the SHA-256 of its payload, so it works over plain HTTP as well as HTTPS.

S3 has objects and no folders. A "folder" is only the start of some names, so: ``stat`` of a folder gives None,
``make_folder`` does nothing, ``remove_folder`` is True when no name starts with it, ``delete`` of a folder is
False, and a file ``a`` and a file ``a/b`` can both exist. A listing that is not recursive still shows the
folder-like starts of names as ``is_dir`` entries.

All or nothing is S3's own behaviour: an object appears when its PUT, or the call that completes an upload in
parts, succeeds, and not before. Files up to ``part_size`` go in one PUT; larger ones in parts, each part held in
memory while it is sent. With a ``resume_key`` an interrupted upload in parts is kept, together with a small
marker object ``.fotothiki-storage/staging/uploads/<hash>.json`` that says which upload it is, and a later
``write`` with the same key continues it; without a key the unfinished upload is cancelled at once.

Not every provider honours ``If-None-Match: *`` and ``If-Match`` on a write. ``check_abilities`` finds out, in
``.fotothiki-storage/scratch/``; where the storage does not refuse, ``write`` looks first (a HEAD) and then
writes, which leaves a short gap that ``abilities`` admits to. Until it has run, both are done: the header is
sent and the look comes first.

Copies to a free name require a verified destination condition. Non-empty objects use server-side part
copy and conditional completion, even for one part. A provider can honour conditional PUT but ignore
the same header on CopyObject.

A login is never put in an error, a log or a ``repr``: errors here are our own sentences, built from the HTTP
status and S3's error code, never from the server's text, a URL or a header.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import hmac
import json
import secrets
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO, NoReturn
from xml.sax.saxutils import escape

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
)
from .folder import PART_SUFFIX
from .web import HttpClient, Response

ALGORITHM = "AWS4-HMAC-SHA256"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MIB = 1024 * 1024
MIN_PART = 5 * MIB  # S3 takes no smaller part than this, except the last one
MAX_PARTS = 10_000
COPY_LIMIT = 5 * 1024 * MIB  # the largest object one CopyObject call can copy
COPY_PART = 256 * MIB
UPLOADS_FOLDER = f"{AREA}/staging/uploads"  # the markers of uploads in parts that can be continued
SCRATCH_FOLDER = f"{AREA}/scratch"
CONFLICT_PAUSES = (0.2, 0.5, 1.0)  # a 409 on a conditional write is tried again, then it counts as a refusal
LISTING_LIMIT = 64 * MIB

_AUTH_CODES = frozenset(
    {
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "InvalidToken",
        "ExpiredToken",
        "InvalidSecurity",
        "MissingSecurityHeader",
        "InvalidClientTokenId",
        "XMinioInvalidAccessKeyId",
    }
)
_NO_SPACE_CODES = frozenset({"QuotaExceeded", "EntityTooLarge", "XMinioStorageFull", "InsufficientStorage"})
_BUSY_CODES = frozenset(
    {"SlowDown", "RequestTimeout", "ServiceUnavailable", "InternalError", "Throttling", "ThrottlingException"}
)


# Signature Version 4


def quote(text: str) -> str:
    """Percent-encode as S3's signature wants it: everything but letters, digits and ``-_.~``."""
    return urllib.parse.quote(text, safe="-_.~")


def encode_path(path: str) -> str:
    """A path (parts separated by ``/``) with each part encoded once."""
    return "/".join(quote(part) for part in path.split("/"))


def canonical_query(params: dict[str, str] | list[tuple[str, str]]) -> str:
    items = params.items() if isinstance(params, dict) else params
    pairs = sorted((quote(name), quote(value)) for name, value in items)
    return "&".join(f"{name}={value}" for name, value in pairs)


def canonical_request(method: str, uri: str, query: str, headers: dict[str, str], payload_hash: str) -> tuple[str, str]:
    """(the canonical request, the signed header names)."""
    lowered = {name.lower(): " ".join(value.split()) for name, value in headers.items()}
    names = sorted(lowered)
    block = "".join(f"{name}:{lowered[name]}\n" for name in names)
    signed = ";".join(names)
    return f"{method}\n{uri}\n{query}\n{block}\n{signed}\n{payload_hash}", signed


def signing_key(secret_key: str, day: str, region: str, service: str = "s3") -> bytes:
    key = hmac.new(("AWS4" + secret_key).encode(), day.encode(), hashlib.sha256).digest()
    for part in (region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


def sign_v4(
    method: str,
    uri: str,
    query: str,
    headers: dict[str, str],
    payload_hash: str,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    when: dt.datetime,
    service: str = "s3",
) -> tuple[str, str]:
    """(the signature, the ``Authorization`` header value). ``headers`` are all the headers to sign; they must
    hold ``x-amz-date`` equal to ``when`` (``YYYYMMDDTHHMMSSZ``)."""
    request, signed = canonical_request(method, uri, query, headers, payload_hash)
    stamp = when.strftime("%Y%m%dT%H%M%SZ")
    day = when.strftime("%Y%m%d")
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = f"{ALGORITHM}\n{stamp}\n{scope}\n{hashlib.sha256(request.encode()).hexdigest()}"
    signature = hmac.new(signing_key(secret_key, day, region, service), to_sign.encode(), hashlib.sha256).hexdigest()
    auth = f"{ALGORITHM} Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
    return signature, auth


# Small helpers


def _where(path: str) -> str:
    return f"'{path}'" if path else "the top folder of the library"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_xml(body: bytes) -> ET.Element:
    root = None
    try:
        root = ET.fromstring(body.strip())
    except ET.ParseError:
        pass
    if root is None:
        raise StorageError("The storage gave an answer that could not be understood.")
    return root


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if _local(child.tag) == name:
            return child
    return None


def _text(element: ET.Element, name: str, default: str = "") -> str:
    child = _child(element, name)
    return default if child is None or child.text is None else child.text


def _children(element: ET.Element, name: str) -> Iterator[ET.Element]:
    return (child for child in element if _local(child.tag) == name)


def _error_code(body: bytes) -> str | None:
    """The ``<Code>`` of an S3 error answer; None when the answer is not one."""
    if not body.strip():
        return None
    root = None
    try:
        root = ET.fromstring(body.strip())
    except ET.ParseError:
        pass
    if root is None or _local(root.tag) != "Error":
        return None
    return _text(root, "Code") or None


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


def _iso_time(value: str) -> float | None:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def _tell(source) -> int | None:
    try:
        return source.tell()
    except (AttributeError, OSError, ValueError):
        return None


class _Conflict(StorageError):
    """Private: a 409 on a conditional write. Tried again, and then it counts as a refusal."""


class _DestinationExists(AlreadyThere):
    """The server actually failed the absence precondition, as distinct from repeated 409 conflicts."""


class _Unsupported(StorageError):
    """Private: the server does not know this call or header."""


class _UploadGone(StorageError):
    """Private: the unfinished upload is not there (any more)."""


class _ShortSource(StorageError):
    """Private: the source ended before ``size`` bytes."""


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


@dataclass
class _Upload:
    """An upload in parts as the server holds it: the leading run of complete parts."""

    upload_id: str
    done: list[tuple[int, str]]  # (number, etag)
    offset: int  # bytes in those parts


class S3Storage(Storage):
    """A bucket (below ``prefix``) on an S3 server; see the module text."""

    def __init__(
        self,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        prefix: str = "",
        region: str = "us-east-1",
        path_style: bool = True,
        part_size: int = 16 * MIB,
        client: HttpClient | None = None,
    ):
        parts = urllib.parse.urlsplit(endpoint)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("The storage address must start with http:// or https:// and name a host.")
        if not bucket or "/" in bucket:
            raise ValueError("The bucket name is missing or not valid.")
        if part_size < 1:
            raise ValueError("The part size must be positive.")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port
        self._base = parts.path.rstrip("/")
        self._bucket = bucket
        self._access_key = access_key
        self._secret_key = secret_key
        self._region = region
        self._path_style = path_style
        self.part_size = part_size
        self.copy_limit = COPY_LIMIT  # objects above this are copied in parts (tests set it low)
        self.copy_part_size = COPY_PART
        text = unicodedata.normalize("NFC", prefix.strip("/"))
        self._prefix = clean_path(text) if text else ""
        self._owns_client = client is None
        self._client = client if client is not None else HttpClient()
        self._now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)
        self._bucket_seen = False
        self._verified_creates: set[str] = set()
        self.abilities = Abilities(
            refuses_existing_write=False,
            refuses_changed_write=False,
            refuses_existing_move=False,
            one_step_move=False,
            real_folders=False,
            resumes_uploads=True,
            date_step=1.0,
        )

    def __repr__(self) -> str:
        return f"S3Storage(bucket={self._bucket!r}, prefix={self._prefix!r})"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # Names and requests

    def _file_name(self, path: str) -> str:
        clean = clean_path(path)
        if clean == "":
            raise BadPath("A file needs a name.")
        if clean.endswith(PART_SUFFIX):  # the same names are kept back on every backend
            raise BadPath(f"A name ending in {PART_SUFFIX} is kept for unfinished files.")
        return clean

    def _key(self, path: str) -> str:
        """The object name in the bucket for a clean storage path (``""`` is the library's own start)."""
        if self._prefix and path:
            return f"{self._prefix}/{path}"
        return self._prefix or path

    def _folder_start(self, folder: str) -> str:
        """What the names inside ``folder`` start with."""
        key = self._key(folder)
        return f"{key}/" if key else ""

    def _relative(self, key: str) -> str | None:
        """``key`` as a path inside the library; None when it is outside."""
        start = f"{self._prefix}/" if self._prefix else ""
        if not key.startswith(start):
            return None
        return unicodedata.normalize("NFC", key[len(start) :])

    def _marker_key(self, resume_key: str, path: str, size: int) -> str:
        digest = hashlib.sha256(f"{resume_key}\n{path}\n{size}".encode()).hexdigest()
        return self._key(f"{UPLOADS_FOLDER}/{digest}.json")

    def _send(
        self,
        method: str,
        key: str | None,
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        repeatable: bool = True,
        progress: Callable[[int], None] | None = None,
    ) -> Response:
        """Sign and send one request; ``key`` None is the bucket itself."""
        payload_hash = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256
        host = self._host if self._path_style else f"{self._bucket}.{self._host}"
        default_port = 443 if self._scheme == "https" else 80
        netloc = host if self._port in (None, default_port) else f"{host}:{self._port}"
        if self._path_style:
            uri = f"{self._base}/{quote(self._bucket)}"
            if key:
                uri += "/" + encode_path(key)
        else:
            uri = f"{self._base}/" + (encode_path(key) if key else "")
        text = canonical_query(query or {})
        when = self._now()
        signed = {
            "host": netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": when.strftime("%Y%m%dT%H%M%SZ"),
        }
        signed.update(headers or {})
        _, auth = sign_v4(
            method,
            uri,
            text,
            signed,
            payload_hash,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self._region,
            when=when,
        )
        response = self._client.request(
            method,
            f"{self._scheme}://{netloc}{uri}" + (f"?{text}" if text else ""),
            {**signed, "Authorization": auth},
            body,
            repeatable=repeatable,
            progress=progress,
        )
        if response.status < 300:
            self._bucket_seen = True
        return response

    # Errors

    def _problem(self, status: int, code: str | None, path: str, condition: str | None) -> StorageError:
        """Our own sentence for an answer that was not a success."""
        where = _where(path)
        if code == "ConditionalRequestConflict" or (status == 409 and condition is not None):
            return _Conflict("The storage was busy with the same file.")
        if status == 501 or code == "NotImplemented":
            return _Unsupported("The storage does not support this.")
        if code == "RequestTimeTooSkewed":
            return StorageError("This computer's clock is too far from the storage's.")
        if code == "NoSuchBucket":
            return NotFound("The bucket is not there.")
        if code == "NoSuchUpload":
            return _UploadGone("The unfinished upload is not there any more.")
        if code in _AUTH_CODES or status == 401:
            return WrongLogin("The storage refused the login.")
        if code in ("AuthorizationHeaderMalformed", "AuthorizationQueryParametersError"):
            return StorageError("The storage did not accept the region setting.")
        if code in ("PermanentRedirect", "TemporaryRedirect") or status in (301, 307):
            return StorageError("The bucket is at another address or in another region.")
        if code in _NO_SPACE_CODES or status == 507:
            return NoSpace(f"There is no room left on the storage for {where}.")
        if code == "AccessDenied" or status == 403:
            return NotAllowed(f"The storage does not allow this for {where}.")
        if status == 412 or code == "PreconditionFailed":
            if condition == "absent":
                return _DestinationExists(f"{where} is already on the storage.")
            if condition == "stamp":
                return ChangedMeanwhile(f"{where} is not the version that was expected.")
            return StorageError(f"The storage could not finish this for {where}.")
        if code == "NoSuchKey" or status == 404:
            if condition == "stamp":
                return ChangedMeanwhile(f"{where} is not the version that was expected.")
            return NotFound(f"{where} is not on the storage.")
        if code in _BUSY_CODES or status == 429 or status >= 500:
            return Offline("The storage is busy or is not answering. Try again later.")
        if code == "InvalidBucketName":
            return StorageError("The bucket name is not valid.")
        return StorageError(f"The storage could not finish this for {where}.")

    def _fail(self, response: Response, path: str = "", condition: str | None = None) -> NoReturn:
        body = response.peek(256 * 1024)
        raise self._problem(response.status, _error_code(body), path, condition)

    def _check_body(self, body: bytes, path: str = "", condition: str | None = None) -> None:
        """S3 can answer 200 and put an error in the body of a copy or a completed upload."""
        code = _error_code(body)
        if code is not None:
            raise self._problem(200, code, path, condition)

    # Looking

    def _head(self, key: str, path: str) -> Entry | None:
        response = self._send("HEAD", key)
        status = response.status
        if status == 200:
            return self._entry_of(path, response)
        if status == 404:
            self._make_sure_of_bucket()
            return None
        if status in (401, 403):
            self._diagnose(key, path)
        raise self._problem(status, None, path, None)

    def _entry_of(self, path: str, response: Response) -> Entry:
        try:
            size = int(response.headers.get("content-length", "0"))
        except ValueError:
            size = 0
        return Entry(
            path,
            size=size,
            stamp=Stamp(size, _etag(response.headers.get("etag"))),
            modified=_http_time(response.headers.get("last-modified")),
        )

    def _diagnose(self, key: str, path: str) -> NoReturn:
        """A HEAD answer has no body to say why it was refused; ask for one byte to get the reason."""
        response = self._send("GET", key, headers={"Range": "bytes=0-0"})
        if response.status >= 400:
            self._fail(response, path)
        response.close()
        raise NotAllowed(f"The storage does not allow this for {_where(path)}.")

    def _make_sure_of_bucket(self) -> None:
        """A 404 for a file may really be a 404 for the bucket; a HEAD cannot say which."""
        if self._bucket_seen:
            return
        response = self._send("GET", None, query={"list-type": "2", "max-keys": "1"})
        if response.status < 300:
            response.read(MIB)
            return
        body = response.peek(256 * 1024)
        problem = self._problem(response.status, _error_code(body), "", None)
        if isinstance(problem, (NotFound, WrongLogin, Offline)):
            raise problem
        self._bucket_seen = True  # refused to list, but the bucket answered

    def stat(self, path: str) -> Entry | None:
        clean = clean_path(path)
        if clean == "":
            return None
        return self._head(self._key(clean), clean)

    def _pages(self, query: dict[str, str]) -> Iterator[ET.Element]:
        """The pages of a ListObjectsV2 answer."""
        token = None
        while True:
            asked = dict(query)
            if token is not None:
                asked["continuation-token"] = token
            response = self._send("GET", None, query=asked)
            if response.status != 200:
                self._fail(response)
            root = _parse_xml(response.read(LISTING_LIMIT))
            yield root
            if _text(root, "IsTruncated").lower() != "true":
                return
            following = _text(root, "NextContinuationToken")
            if not following or following == token:
                raise StorageError("The storage's list of files did not end properly.")
            token = following

    @staticmethod
    def _decoder(root: ET.Element) -> Callable[[str], str]:
        if _text(root, "EncodingType").lower() == "url":
            return urllib.parse.unquote_plus
        return lambda text: text

    def list(self, folder: str = "", *, recursive: bool = False) -> Iterator[Entry]:
        clean = clean_path(folder)
        return self._list(clean, recursive)

    def _list(self, folder: str, recursive: bool) -> Iterator[Entry]:
        start = self._folder_start(folder)
        query = {"list-type": "2", "encoding-type": "url"}
        if start:
            query["prefix"] = start
        if not recursive:
            query["delimiter"] = "/"
        for root in self._pages(query):
            decode = self._decoder(root)
            for item in _children(root, "Contents"):
                key = decode(_text(item, "Key"))
                if not key.startswith(start) or key.endswith("/"):
                    continue  # outside, or a placeholder some other tool made for a folder
                path = self._clean_listed(key)
                if path is None or is_inside(path, UPLOADS_FOLDER):
                    continue
                try:
                    size = int(_text(item, "Size", "0"))
                except ValueError:
                    size = 0
                yield Entry(
                    path,
                    size=size,
                    stamp=Stamp(size, _etag(_text(item, "ETag"))),
                    modified=_iso_time(_text(item, "LastModified")),
                )
            if recursive:
                continue
            for item in _children(root, "CommonPrefixes"):
                key = decode(_text(item, "Prefix"))
                if not key.startswith(start) or not key.endswith("/"):
                    continue
                path = self._clean_listed(key[:-1])
                if path is None or path == UPLOADS_FOLDER or not is_inside(path, folder):
                    continue
                yield Entry(path, is_dir=True)

    def _clean_listed(self, key: str) -> str | None:
        """The path of a listed name, or None for one that cannot be a path here."""
        path = self._relative(key)
        if path is None:
            return None
        try:
            return clean_path(path) or None
        except BadPath:
            return None

    # Reading

    def read(self, path: str, start: int = 0, end: int | None = None) -> Iterator[bytes]:
        clean = clean_path(path)
        return self._read(clean, max(0, start), end)

    def _read(self, clean: str, start: int, end: int | None) -> Iterator[bytes]:
        if clean == "":
            raise NotFound(f"{_where(clean)} is not a file.")
        key = self._key(clean)
        if end is not None and end <= start:
            if self._head(key, clean) is None:
                raise NotFound(f"{_where(clean)} is not on the storage.")
            return
        headers = {}
        if start or end is not None:
            headers["Range"] = f"bytes={start}-" + ("" if end is None else str(end - 1))
        response = self._send("GET", key, headers=headers)
        try:
            if response.status == 416:
                return  # the range starts past the end of the file
            if response.status not in (200, 206):
                self._fail(response, clean)
            skip = start if (response.status == 200 and headers) else 0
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

    # Writing

    @staticmethod
    def _take(source: BinaryIO, count: int) -> bytes:
        """Exactly ``count`` bytes from ``source``."""
        pieces: list[bytes] = []
        left = count
        while left > 0:
            piece = source.read(min(CHUNK, left))
            if not piece:
                raise _ShortSource("The data ended before its full size was read.")
            piece = bytes(piece[:left])
            pieces.append(piece)
            left -= len(piece)
        return b"".join(pieces)

    def _part_size_for(self, size: int) -> int:
        """The part size for a file of ``size`` bytes: ``part_size``, or more where it would be over 10,000 parts."""
        needed = -(-size // MAX_PARTS)
        if needed <= self.part_size:
            return self.part_size
        return -(-needed // MIB) * MIB

    def _precheck(self, key: str, path: str, condition: str | None, stamp: Stamp | None, *, force: bool) -> None:
        """Look first: a HEAD that refuses early where the storage is not trusted to refuse itself, and always for
        a replacement (a different size or no file is then known without sending the file)."""
        if condition == "absent":
            if not force and self.abilities.refuses_existing_write:
                return
            if self._head(key, path) is not None:
                raise AlreadyThere(f"{_where(path)} is already on the storage.")
        elif condition == "stamp" and stamp is not None:
            current = self._head(key, path)
            if (
                current is None
                or current.size != stamp.size
                or (stamp.tag and current.stamp is not None and current.stamp.tag != stamp.tag)
            ):
                raise ChangedMeanwhile(f"{_where(path)} is not the version that was expected.")

    @staticmethod
    def _condition_headers(condition: str | None, stamp: Stamp | None) -> dict[str, str]:
        if condition == "absent":
            return {"If-None-Match": "*"}
        if condition == "stamp" and stamp is not None and stamp.tag:
            return {"If-Match": f'"{stamp.tag}"'}
        return {}

    def _put(
        self,
        key: str,
        path: str,
        data: bytes,
        *,
        condition: str | None = None,
        stamp: Stamp | None = None,
        send_condition: bool = True,
        progress: Callable[[int], None] | None = None,
    ) -> str:
        """One PUT of a whole object. Returns its etag."""
        headers = self._condition_headers(condition, stamp) if send_condition else {}
        for pause in (*CONFLICT_PAUSES, None):
            response = self._send("PUT", key, headers=headers, body=data, progress=progress)
            if response.status == 200:
                response.read(1 * MIB)
                return _etag(response.headers.get("etag"))
            try:
                self._fail(response, path, condition)
            except _Conflict:
                if pause is None:
                    break
                self._client.pause(pause)
        raise self._refusal(condition, path)

    @staticmethod
    def _refusal(condition: str | None, path: str) -> StorageError:
        if condition == "absent":
            return AlreadyThere(f"{_where(path)} is already on the storage.")
        return ChangedMeanwhile(f"{_where(path)} is not the version that was expected.")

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
        if size < 0:
            raise ValueError("size cannot be negative")
        clean = self._file_name(path)
        key = self._key(clean)
        condition = "absent" if only_if_absent else ("stamp" if only_if_stamp is not None else None)
        report = _Reporter(progress, size)
        if size <= self.part_size:
            stamp = self._write_whole(key, clean, source, size, condition, only_if_stamp, report)
        else:
            stamp = self._write_parts(key, clean, source, size, condition, only_if_stamp, resume_key, report)
        report.finish()
        return stamp

    def _write_whole(self, key, clean, source, size, condition, stamp, report) -> Stamp:
        data = self._take(source, size)
        self._precheck(key, clean, condition, stamp, force=False)
        try:
            etag = self._put(key, clean, data, condition=condition, stamp=stamp, progress=report)
        except _Unsupported:
            if condition is None:
                raise
            self._precheck(key, clean, condition, stamp, force=True)
            etag = self._put(key, clean, data, condition=condition, stamp=stamp, send_condition=False, progress=report)
        if not etag:  # a server that does not send the tag with its answer: ask for it
            found = self._head(key, clean)
            etag = "" if found is None or found.stamp is None else found.stamp.tag
        return Stamp(size, etag)

    # Uploads in parts

    def _create_upload(self, key: str, path: str) -> str:
        response = self._send("POST", key, query={"uploads": ""})
        if response.status != 200:
            self._fail(response, path)
        upload_id = _text(_parse_xml(response.read(MIB)), "UploadId")
        if not upload_id:
            raise StorageError("The storage gave an answer that could not be understood.")
        return upload_id

    def _upload_part(self, key, path, upload_id, number, data, progress) -> str:
        response = self._send(
            "PUT",
            key,
            query={"partNumber": str(number), "uploadId": upload_id},
            body=data,
            progress=progress,
        )
        if response.status != 200:
            self._fail(response, path)
        response.read(MIB)
        etag = _etag(response.headers.get("etag"))
        if not etag:
            raise StorageError("The storage gave an answer that could not be understood.")
        return etag

    def _complete(
        self,
        key: str,
        path: str,
        upload_id: str,
        parts: list[tuple[int, str]],
        condition: str | None,
        stamp: Stamp | None,
        send_condition: bool = True,
    ) -> None:
        body = (
            "<CompleteMultipartUpload>"
            + "".join(
                f'<Part><PartNumber>{number}</PartNumber><ETag>"{escape(etag)}"</ETag></Part>'
                for number, etag in parts
            )
            + "</CompleteMultipartUpload>"
        ).encode()
        headers = {"Content-Type": "application/xml"}
        if send_condition:
            headers.update(self._condition_headers(condition, stamp))
        for pause in (*CONFLICT_PAUSES, None):
            response = self._send("POST", key, query={"uploadId": upload_id}, headers=headers, body=body)
            if response.status == 200:
                self._check_body(response.read(MIB), path, condition)
                return
            try:
                self._fail(response, path, condition)
            except _Conflict:
                if pause is None:
                    break
                self._client.pause(pause)
        raise self._refusal(condition, path)

    def _abort(self, key: str, upload_id: str) -> bool:
        """Cancel an upload. True when it was there."""
        response = self._send("DELETE", key, query={"uploadId": upload_id})
        if response.status in (200, 204):
            response.read(MIB)
            return True
        try:
            self._fail(response, "")
        except _UploadGone:
            return False
        return False

    def _quietly(self, action: Callable[[], object]) -> None:
        try:
            action()
        except StorageError:
            pass

    def _list_parts(self, key: str, upload_id: str) -> dict[int, tuple[str, int]]:
        """{part number: (etag, size)} of what the server holds. ``_UploadGone`` when the upload is not there."""
        found: dict[int, tuple[str, int]] = {}
        marker = None
        while True:
            query = {"uploadId": upload_id, "max-parts": "1000"}
            if marker is not None:
                query["part-number-marker"] = marker
            response = self._send("GET", key, query=query)
            if response.status != 200:
                self._fail(response, "")
            root = _parse_xml(response.read(LISTING_LIMIT))
            for item in _children(root, "Part"):
                try:
                    found[int(_text(item, "PartNumber"))] = (_etag(_text(item, "ETag")), int(_text(item, "Size")))
                except ValueError:
                    continue
            if _text(root, "IsTruncated").lower() != "true":
                return found
            following = _text(root, "NextPartNumberMarker")
            if not following or following == marker:
                raise StorageError("The storage's list of parts did not end properly.")
            marker = following

    def _read_marker(self, marker_key: str) -> dict | None:
        response = self._send("GET", marker_key)
        if response.status == 404:
            response.peek(1024)
            return None
        if response.status != 200:
            self._fail(response, "")
        data = None
        try:
            data = json.loads(response.read(MIB))
        except ValueError:
            pass
        return data if isinstance(data, dict) else None

    def _delete_object(self, key: str) -> None:
        response = self._send("DELETE", key)
        if response.status in (200, 204, 404):
            response.read(MIB)
            return
        self._fail(response, "")

    def _find_upload(self, resume_key: str, path: str, size: int, part_size: int) -> tuple[str | None, _Upload | None]:
        """(the upload a marker names, that upload when it can be continued)."""
        marker = self._read_marker(self._marker_key(resume_key, path, size))
        if marker is None:
            return None, None
        upload_id = marker.get("upload_id")
        if not isinstance(upload_id, str) or not upload_id:
            return None, None
        if marker.get("part_size") != part_size or marker.get("size") != size or marker.get("path") != path:
            return upload_id, None
        try:
            held = self._list_parts(self._key(path), upload_id)
        except _UploadGone:
            return None, None
        total = -(-size // part_size)
        done: list[tuple[int, str]] = []
        offset = 0
        for number in range(1, total + 1):
            expected = min(part_size, size - (number - 1) * part_size)
            have = held.get(number)
            if have is None or have[1] != expected:
                break
            done.append((number, have[0]))
            offset += expected
        return upload_id, _Upload(upload_id, done, offset)

    def resume_offset(self, resume_key: str, path: str, size: int) -> int:
        clean = self._file_name(path)
        if size <= self.part_size:
            return 0
        _, upload = self._find_upload(resume_key, clean, size, self._part_size_for(size))
        return 0 if upload is None else upload.offset

    def _write_parts(self, key, clean, source, size, condition, stamp, resume_key, report) -> Stamp:
        part_size = self._part_size_for(size)
        self._precheck(key, clean, condition, stamp, force=condition == "absent")
        marker_key = self._marker_key(resume_key, clean, size) if resume_key is not None else None
        upload = None
        if resume_key is not None:
            old_id, upload = self._find_upload(resume_key, clean, size, part_size)
            if upload is not None and upload.offset > 0 and _tell(source) != upload.offset:
                old_id, upload = upload.upload_id, None  # not where the parts end: the caller did not use resume_offset
            if upload is None and old_id is not None:
                self._quietly(lambda: self._abort(key, old_id))
        if upload is None:
            upload = _Upload(self._create_upload(key, clean), [], 0)
            if marker_key is not None:
                marker = json.dumps(
                    {"upload_id": upload.upload_id, "part_size": part_size, "path": clean, "size": size}
                ).encode()
                try:
                    self._put(marker_key, "", marker)
                except BaseException:
                    self._quietly(lambda: self._abort(key, upload.upload_id))
                    raise
        done = list(upload.done)
        position = upload.offset
        try:
            report(position)
            while position < size:
                count = min(part_size, size - position)
                data = self._take(source, count)
                base = position
                etag = self._upload_part(
                    key, clean, upload.upload_id, len(done) + 1, data, lambda sent, base=base: report(base + sent)
                )
                done.append((len(done) + 1, etag))
                position += count
                report(position)
            if condition is not None and not self._trusts_complete(condition):
                self._precheck(key, clean, condition, stamp, force=True)
            try:
                self._complete(key, clean, upload.upload_id, done, condition, stamp)
            except _Unsupported:
                if condition is None:
                    raise
                self._precheck(key, clean, condition, stamp, force=True)
                self._complete(key, clean, upload.upload_id, done, condition, stamp, send_condition=False)
            finished = self._head(key, clean)
            if finished is None or finished.size != size:
                raise StorageError(f"The storage does not hold all of {_where(clean)} after the upload.")
        except BaseException as exc:
            gone = isinstance(exc, _UploadGone)
            keep = marker_key is not None and not isinstance(exc, (AlreadyThere, ChangedMeanwhile, _ShortSource)) and not gone
            if not keep:
                if not gone:
                    self._quietly(lambda: self._abort(key, upload.upload_id))
                if marker_key is not None:
                    self._quietly(lambda: self._delete_object(marker_key))
            raise
        if marker_key is not None:
            self._quietly(lambda: self._delete_object(marker_key))
        return Stamp(size, finished.stamp.tag)

    def _trusts_complete(self, condition: str) -> bool:
        if condition == "absent":
            return self.abilities.refuses_existing_write
        return self.abilities.refuses_changed_write

    def abort_unfinished(self, folder: str = "") -> int:
        clean = clean_path(folder)
        start = self._folder_start(clean)
        found: list[tuple[str, str]] = []
        key_marker = None
        id_marker = None
        while True:
            # No ``prefix`` here: MinIO answers a prefix that is not a whole object name with nothing at all. The
            # unfinished uploads of a bucket are few; the names are filtered below.
            query = {"uploads": "", "encoding-type": "url"}
            if key_marker is not None:
                query["key-marker"] = key_marker
            if id_marker is not None:
                query["upload-id-marker"] = id_marker
            response = self._send("GET", None, query=query)
            if response.status != 200:
                self._fail(response, "")
            root = _parse_xml(response.read(LISTING_LIMIT))
            decode = self._decoder(root)
            for item in _children(root, "Upload"):
                key = decode(_text(item, "Key"))
                upload_id = _text(item, "UploadId")
                if key.startswith(start) and upload_id:
                    found.append((key, upload_id))
            if _text(root, "IsTruncated").lower() != "true":
                break
            next_key, next_id = _text(root, "NextKeyMarker"), _text(root, "NextUploadIdMarker")
            if (next_key, next_id) == (key_marker, id_marker) or not (next_key or next_id):
                raise StorageError("The storage's list of unfinished uploads did not end properly.")
            key_marker, id_marker = next_key, next_id
        cancelled = {upload_id for key, upload_id in found if self._abort(key, upload_id)}
        self._forget_markers(clean, cancelled)
        return len(cancelled)

    def _forget_markers(self, folder: str, cancelled: set[str]) -> None:
        """Delete the markers of the uploads just cancelled, and those whose file is below ``folder``."""
        query = {"list-type": "2", "prefix": self._key(UPLOADS_FOLDER) + "/", "encoding-type": "url"}
        keys: list[str] = []
        for root in self._pages(query):
            decode = self._decoder(root)
            keys.extend(decode(_text(item, "Key")) for item in _children(root, "Contents"))
        for key in keys:
            data = self._read_marker(key)
            if data is None:
                continue
            path = data.get("path")
            if data.get("upload_id") in cancelled or (isinstance(path, str) and is_inside(path, folder)):
                self._delete_object(key)

    # Copying and moving

    def _copy_headers(self, source_key: str, entry: Entry) -> dict[str, str]:
        headers = {"x-amz-copy-source": f"/{quote(self._bucket)}/{encode_path(source_key)}"}
        if entry.stamp is not None and entry.stamp.tag:
            headers["x-amz-copy-source-if-match"] = f'"{entry.stamp.tag}"'
        return headers

    def copy(self, src: str, dst: str, *, overwrite: bool = False) -> Stamp:
        source = self._file_name(src)
        target = self._file_name(dst)
        found = self._head(self._key(source), source)
        if found is None:
            raise NotFound(f"{_where(source)} is not on the storage.")
        return self._copy(source, target, found, overwrite)

    def _copy(self, source: str, target: str, found: Entry, overwrite: bool) -> Stamp:
        if source == target:
            if overwrite:
                return found.stamp
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        source_key, target_key = self._key(source), self._key(target)
        if not overwrite and self._head(target_key, target) is not None:
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        if not overwrite:
            self._require_conditional_create(empty=found.size == 0)
        if overwrite and found.size <= self.copy_limit:
            response = self._send("PUT", target_key, headers=self._copy_headers(source_key, found))
            if response.status != 200:
                self._fail(response, source, "stamp")
            self._check_body(response.read(MIB), source, "stamp")
        elif not found.size:
            # There is no byte range to copy for an empty object.
            self._put(target_key, target, b"", condition="absent")
        else:
            self._copy_parts(source, source_key, target_key, target, found, overwrite)
        copied = self._head(target_key, target)
        if copied is None or copied.stamp is None:
            raise StorageError(f"The copy of {_where(source)} did not arrive.")
        return copied.stamp

    def _require_conditional_create(self, *, empty: bool) -> None:
        """Check the operation on this connector. Only an explicit precondition failure proves support."""
        operation = "put" if empty else "complete"
        if operation in self._verified_creates:
            return
        path = f"{SCRATCH_FOLDER}/{secrets.token_hex(16)}"
        key = self._key(path)
        self._put(key, path, b"1")
        try:
            if empty:
                self._put(key, path, b"", condition="absent")
            else:
                self._probe_complete(key, path, "absent", None)
        except _DestinationExists:
            self._verified_creates.add(operation)
        else:
            raise StorageError("The storage cannot safely copy a file without overwriting another one.")
        finally:
            self._quietly(lambda: self._delete_object(key))

    def _copy_parts(self, source, source_key, target_key, target, found, overwrite) -> None:
        size = found.size
        part_size = max(self.copy_part_size, -(-size // MAX_PARTS))
        upload_id = self._create_upload(target_key, target)
        try:
            done: list[tuple[int, str]] = []
            for number, begin in enumerate(range(0, size, part_size), start=1):
                last = min(begin + part_size, size) - 1
                headers = self._copy_headers(source_key, found)
                if size > part_size:
                    headers["x-amz-copy-source-range"] = f"bytes={begin}-{last}"
                response = self._send("PUT", target_key, query={"partNumber": str(number), "uploadId": upload_id}, headers=headers)
                if response.status != 200:
                    self._fail(response, source, "stamp")
                body = response.read(MIB)
                self._check_body(body, target)
                etag = _etag(_text(_parse_xml(body), "ETag"))
                if not etag:
                    raise StorageError("The storage gave an answer that could not be understood.")
                done.append((number, etag))
            condition = None if overwrite else "absent"
            self._complete(target_key, target, upload_id, done, condition, None)
        except BaseException:
            self._quietly(lambda: self._abort(target_key, upload_id))
            raise

    def move(self, src: str, dst: str, *, overwrite: bool = False) -> None:
        source = self._file_name(src)
        target = self._file_name(dst)
        found = self._head(self._key(source), source)
        if found is None:
            raise NotFound(f"{_where(source)} is not on the storage.")
        if source == target:
            if overwrite:
                return
            raise AlreadyThere(f"{_where(target)} is already on the storage.")
        self._copy(source, target, found, overwrite)
        arrived = self._head(self._key(target), target)
        if arrived is None or arrived.size != found.size:
            raise StorageError(f"The copy of {_where(source)} is not complete; the original stays where it is.")
        now = self._head(self._key(source), source)
        if now is None:
            return
        if now.stamp != found.stamp:
            raise ChangedMeanwhile(f"{_where(source)} changed while it was moved; it stays under both names.")
        self._delete_object(self._key(source))

    # The rest

    def delete(self, path: str) -> bool:
        clean = clean_path(path)
        if clean == "":
            raise StorageError("A folder is not deleted this way.")
        key = self._key(clean)
        if self._head(key, clean) is None:
            return False
        self._delete_object(key)
        return True

    def delete_if(self, path: str, expected: Stamp) -> bool:
        """Remove the file only while it is still the version ``expected``. The storage is asked to compare
        for itself (``If-Match`` on the DELETE), so a version another device wrote after this device's last
        look is refused, not removed. Refuse a move if the server rejects the condition."""
        clean = clean_path(path)
        if clean == "":
            raise StorageError("A folder is not deleted this way.")
        key = self._key(clean)

        def look() -> bool:
            found = self._head(key, clean)
            if found is None:
                return False
            if found.is_dir or found.stamp != expected:
                raise ChangedMeanwhile(f"{_where(clean)} is not the version that was expected.")
            return True

        if not look():
            return False
        headers = self._condition_headers("stamp", expected)
        if not headers:
            raise ChangedMeanwhile("The storage gave no version to check before removal.")
        response = self._send("DELETE", key, headers=headers)
        if response.status in (200, 204, 404):
            response.read(MIB)
            return True
        if response.status in (400, 501):
            response.read(MIB)
            raise ChangedMeanwhile("The storage refused to check the version before removal.")
        self._fail(response, clean, "stamp")

    def make_folder(self, path: str) -> None:
        clean_path(path)  # folders are not real here: nothing to make

    def remove_folder(self, path: str) -> bool:
        clean = clean_path(path)
        if clean == "":
            return False
        query = {"list-type": "2", "max-keys": "1", "prefix": self._folder_start(clean)}
        for root in self._pages(query):
            if _child(root, "Contents") is not None or _child(root, "CommonPrefixes") is not None:
                return False
            break
        return True

    # Finding out what the storage can do

    def check_abilities(self) -> Abilities:
        """Try it for real, in a scratch folder, and set ``abilities``: does the storage refuse a second
        ``If-None-Match: *`` write and an ``If-Match`` write with the wrong tag, both on a plain PUT and on the
        call that completes an upload in parts. The login, the bucket and the right to write are tested on the
        way: their errors are raised."""
        path = f"{SCRATCH_FOLDER}/{secrets.token_hex(8)}"
        key = self._key(path)
        wrong = Stamp(1, "0" * 32)
        try:
            self._put(key, path, b"1", condition="absent")  # must work
            put_absent = self._refused(lambda: self._put(key, path, b"2", condition="absent"))
            put_wrong = self._refused(lambda: self._put(key, path, b"3", condition="stamp", stamp=wrong))
            put_right = self._goes_through(lambda: self._put(key, path, b"4", condition="stamp", stamp=self._now_stamp(key, path)))
            complete_absent = self._refused(lambda: self._probe_complete(key, path, "absent", None))
            complete_wrong = self._refused(lambda: self._probe_complete(key, path, "stamp", wrong))
            complete_right = self._goes_through(
                lambda: self._probe_complete(key, path, "stamp", self._now_stamp(key, path))
            )
        finally:
            self._quietly(lambda: self._delete_object(key))
        self._verified_creates = {op for op, verified in (("put", put_absent), ("complete", complete_absent)) if verified}
        self.abilities = Abilities(
            refuses_existing_write=put_absent and complete_absent,
            refuses_changed_write=put_wrong and put_right and complete_wrong and complete_right,
            refuses_existing_move=put_absent and complete_absent,
            one_step_move=False,
            real_folders=False,
            resumes_uploads=True,
            date_step=1.0,
        )
        return self.abilities

    def _now_stamp(self, key: str, path: str) -> Stamp:
        found = self._head(key, path)
        if found is None or found.stamp is None:
            raise StorageError("The storage lost a test file it had just been given.")
        return found.stamp

    def _probe_complete(self, key: str, path: str, condition: str, stamp: Stamp | None) -> None:
        upload_id = self._create_upload(key, path)
        try:
            etag = self._upload_part(key, path, upload_id, 1, b"5", None)
            self._complete(key, path, upload_id, [(1, etag)], condition, stamp)
        finally:
            self._quietly(lambda: self._abort(key, upload_id))

    @staticmethod
    def _refused(action: Callable[[], object]) -> bool:
        """True when ``action`` was refused because its condition failed."""
        try:
            action()
        except (_DestinationExists, ChangedMeanwhile):
            return True
        except StorageError:
            return False
        return False

    @staticmethod
    def _goes_through(action: Callable[[], object]) -> bool:
        try:
            action()
        except StorageError:
            return False
        return True
