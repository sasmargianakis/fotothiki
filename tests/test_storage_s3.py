"""S3 backend tests: Signature V4 against published examples, a tiny fake server for what a real one cannot be
made to do, the invariant that a login never leaks, and MinIO (in Docker) for the real thing."""

import datetime as dt
import hashlib
import hmac
import io
import logging
import os
import re
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
from storage_servers import minio_server  # noqa: F401  (a session fixture)

from fotothiki.core.storage import s3 as s3_module
from fotothiki.core.storage.base import (
    CHUNK,
    AlreadyThere,
    BadPath,
    ChangedMeanwhile,
    NoSpace,
    NotAllowed,
    NotFound,
    Offline,
    Stamp,
    StorageError,
    WrongLogin,
)
from fotothiki.core.storage.s3 import (
    MIB,
    UPLOADS_FOLDER,
    S3Storage,
    canonical_query,
    canonical_request,
    encode_path,
    sign_v4,
)
from fotothiki.core.storage.web import HttpClient

ACCESS = "ACCESSKEY-" + "marker-do-not-leak"
SECRET = "S3CR3T-" + "marker-do-not-leak"
EXAMPLE_ACCESS = "AKIA" + "IOSFODNN7EXAMPLE"  # AWS's documented example login; built in two pieces on purpose
EXAMPLE_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
EMPTY = hashlib.sha256(b"").hexdigest()
DAY = dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc)


def put(store, path, data=b"data", **kwargs):
    return store.write(path, io.BytesIO(data), len(data), **kwargs)


def get(store, path, **kwargs):
    return b"".join(store.read(path, **kwargs))


# Signature Version 4: the examples published in the S3 documentation


def example(method, uri, query, headers, payload_hash):
    return sign_v4(
        method,
        uri,
        query,
        headers,
        payload_hash,
        access_key=EXAMPLE_ACCESS,
        secret_key=EXAMPLE_SECRET,
        region="us-east-1",
        when=DAY,
    )


def test_aws_example_get_object_with_a_range():
    headers = {
        "host": "examplebucket.s3.amazonaws.com",
        "range": "bytes=0-9",
        "x-amz-content-sha256": EMPTY,
        "x-amz-date": "20130524T000000Z",
    }
    request, signed = canonical_request("GET", "/test.txt", "", headers, EMPTY)
    assert signed == "host;range;x-amz-content-sha256;x-amz-date"
    assert hashlib.sha256(request.encode()).hexdigest() == (
        "7344ae5b7ee6c3e7e6b0fe0640412a37625d1fbfff95c48bbb2dc43964946972"
    )
    signature, auth = example("GET", "/test.txt", "", headers, EMPTY)
    assert signature == "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    assert auth == (
        f"AWS4-HMAC-SHA256 Credential={EXAMPLE_ACCESS}/20130524/us-east-1/s3/aws4_request,"
        f" SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, Signature={signature}"
    )


def test_aws_example_put_object():
    body = b"Welcome to Amazon S3."
    digest = hashlib.sha256(body).hexdigest()
    headers = {
        "date": "Fri, 24 May 2013 00:00:00 GMT",
        "host": "examplebucket.s3.amazonaws.com",
        "x-amz-content-sha256": digest,
        "x-amz-date": "20130524T000000Z",
        "x-amz-storage-class": "REDUCED_REDUNDANCY",
    }
    # The name in that example is "test$file.text": the dollar sign is encoded once in the path.
    assert encode_path("test$file.text") == "test%24file.text"
    signature, _ = example("PUT", "/test%24file.text", "", headers, digest)
    assert signature == "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"


def test_aws_example_get_bucket_lifecycle():
    headers = {
        "host": "examplebucket.s3.amazonaws.com",
        "x-amz-content-sha256": EMPTY,
        "x-amz-date": "20130524T000000Z",
    }
    signature, _ = example("GET", "/", canonical_query({"lifecycle": ""}), headers, EMPTY)
    assert signature == "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"


def test_aws_example_list_objects_with_sorted_query():
    headers = {
        "host": "examplebucket.s3.amazonaws.com",
        "x-amz-content-sha256": EMPTY,
        "x-amz-date": "20130524T000000Z",
    }
    query = canonical_query({"prefix": "J", "max-keys": "2"})
    assert query == "max-keys=2&prefix=J"
    signature, _ = example("GET", "/", query, headers, EMPTY)
    assert signature == "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"


def test_the_signing_key_and_header_values_are_normalised():
    request, _ = canonical_request("GET", "/", "", {"Host": "h", "X-Amz-Meta": "  a   b  "}, EMPTY)
    assert "host:h\nx-amz-meta:a b\n" in request


@pytest.mark.parametrize(
    ("path", "encoded"),
    [
        ("a b/c d.jpg", "a%20b/c%20d.jpg"),
        ("Διακοπές/ήλιος.jpg", "%CE%94%CE%B9%CE%B1%CE%BA%CE%BF%CF%80%CE%AD%CF%82/%CE%AE%CE%BB%CE%B9%CE%BF%CF%82.jpg"),
        ("a+b&c'd(e)f.jpg", "a%2Bb%26c%27d%28e%29f.jpg"),
        ("100%.jpg", "100%25.jpg"),
        ("already%20encoded", "already%2520encoded"),  # never encoded twice by us, and never taken as encoded
        ("tilde~dot._dash-", "tilde~dot._dash-"),
        ("q?x=1#f;,@$!*[]", "q%3Fx%3D1%23f%3B%2C%40%24%21%2A%5B%5D"),
    ],
)
def test_encode_path_for_tricky_names(path, encoded):
    assert encode_path(path) == encoded


def test_canonical_query_is_sorted_and_encoded_the_same_way():
    assert canonical_query({"uploads": ""}) == "uploads="
    assert canonical_query({"prefix": "a b/é+&", "list-type": "2", "delimiter": "/"}) == (
        "delimiter=%2F&list-type=2&prefix=a%20b%2F%C3%A9%2B%26"
    )
    assert canonical_query([("b", "2"), ("a", "z"), ("a", "1")]) == "a=1&a=z&b=2"


# The fake server
#
# A tiny S3 server for tests, on 127.0.0.1: for what a real server cannot be made to do on demand.
#
# It keeps objects in memory, checks every request's Signature Version 4 itself (so a wrong canonical request is a
# 403, as on a real server), and has switches for the ways real providers differ: ignoring ``If-None-Match`` and
# ``If-Match`` on a PUT or on completing an upload, ignoring ``Range``, listing without URL encoding, small pages,
# and a copy that treats ``If-None-Match`` as unsupported or as a failed condition. A test can also set ``hook``: a
# function called first with every request; whatever ``Reply`` it returns is sent instead of the normal answer.

@dataclass
class Reply:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    drop_after: int | None = None  # send only this many body bytes (the head still says the full length), then close
    close: bool = False  # close the connection without answering at all
    silent_close: bool = False  # answer, then close the connection without saying so (a keep-alive that dies)
    length: int | None = None  # the Content-Length to announce when it is not len(body) (a HEAD answer)


@dataclass
class Req:
    method: str
    path: str  # as sent, still encoded
    raw_query: str
    query: dict[str, str]
    headers: dict[str, str]  # names in lower case
    body: bytes
    key: str  # the object name, decoded ("" for the bucket)
    bucket: str


def error(status: int, code: str, text: str = "", **headers: str) -> Reply:
    body = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>{code}</Code><Message>{escape(text or code)}</Message>'
        f"</Error>"
    ).encode()
    return Reply(status, {"Content-Type": "application/xml", **headers}, body)


def echo_error(req: Req, status: int = 403, code: str = "SignatureDoesNotMatch") -> Reply:
    """An error answer that repeats the whole request, headers included: a careless server."""
    heads = "; ".join(f"{name}: {value}" for name, value in req.headers.items())
    return error(status, code, f"Request was {req.method} {req.path}?{req.raw_query} with {heads}")


def _etag(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class MiniS3:
    def __init__(self, *, bucket: str = "bkt", access_key: str = "fake-access", secret_key: str = "fake-secret-key",
                 region: str = "us-east-1", listen: bool = True):
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region
        self.objects: dict[str, tuple[bytes, str]] = {}  # key -> (data, etag)
        self.uploads: dict[str, dict] = {}
        self.log: list[Req] = []
        self.hook: Callable[[Req], Reply | None] | None = None
        self.honour_put = True
        self.honour_complete = True
        self.verify = True
        self.page = 1000
        self.encode_listing = True
        self.ignore_range = False
        self.extra_keys: list[str] = []  # names added to every listing page (a server that lists too much)
        self.copy_none_match = "ignore"  # "ignore", "honour", "501", "400" or "412"
        self.connections = 0
        self._lock = threading.RLock()
        self._counter = 0
        if not listen:
            return
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                with fake._lock:
                    fake.connections += 1

            def log_message(self, *args):
                pass

            def _go(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length else b""
                raw = self.path
                path, _, raw_query = raw.partition("?")
                query = dict(urllib.parse.parse_qsl(raw_query, keep_blank_values=True))
                parts = urllib.parse.unquote(path).lstrip("/").split("/", 1)
                req = Req(
                    self.command, path, raw_query, query, {k.lower(): v for k, v in self.headers.items()}, body,
                    parts[1] if len(parts) > 1 else "", parts[0],
                )
                with fake._lock:
                    fake.log.append(req)
                    reply = fake.handle(req)
                self._send(req, reply)

            def _send(self, req: Req, reply: Reply):
                if reply.close:
                    self.close_connection = True
                    self.connection.close()
                    return
                self.send_response_only(reply.status)
                heads = dict(reply.headers)
                heads["Content-Length"] = str(reply.length if reply.length is not None else len(reply.body))
                for name, value in heads.items():
                    self.send_header(name, value)
                self.end_headers()
                body = b"" if req.method == "HEAD" else reply.body
                if reply.drop_after is not None:
                    body = body[: reply.drop_after]
                self.wfile.write(body)
                self.wfile.flush()
                if reply.drop_after is not None or reply.silent_close:
                    self.close_connection = True
                    self.connection.close()

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = _go

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):  # a test that cuts connections is no news
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.endpoint = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def count(self, method: str, **query: str) -> int:
        return sum(1 for r in self.log if r.method == method and all(k in r.query and (v == "*" or r.query[k] == v) for k, v in query.items()))

    # Answering

    def handle(self, req: Req) -> Reply:
        if self.hook is not None:
            custom = self.hook(req)
            if custom is not None:
                return custom
        if self.verify and not self._signature_ok(req):
            return error(403, "SignatureDoesNotMatch")
        if req.bucket != self.bucket:
            return error(404, "NoSuchBucket")
        method = req.method
        if not req.key:
            if method == "GET":
                return self._list(req)
            if method == "PUT":
                return Reply(200)
            return error(405, "MethodNotAllowed")
        if method == "HEAD":
            item = self.objects.get(req.key)
            if item is None:
                return Reply(404)
            return Reply(200, {"ETag": f'"{item[1]}"', "Last-Modified": "Wed, 01 Jan 2025 00:00:00 GMT"}, length=len(item[0]))
        if method == "GET":
            return self._get(req)
        if method == "DELETE":
            if "uploadId" in req.query:
                return Reply(204) if self.uploads.pop(req.query["uploadId"], None) is not None else error(404, "NoSuchUpload")
            self.objects.pop(req.key, None)
            return Reply(204)
        if method == "PUT":
            return self._put(req)
        if method == "POST":
            return self._post(req)
        return error(405, "MethodNotAllowed")

    def _signature_ok(self, req: Req) -> bool:
        auth = req.headers.get("authorization", "")
        found = re.match(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/s3/aws4_request, SignedHeaders=([^,]+), Signature=([0-9a-f]+)$", auth)
        if not found or found.group(1) != self.access_key:
            return False
        _, day, region, signed, signature = found.groups()
        if req.headers.get("x-amz-content-sha256") != hashlib.sha256(req.body).hexdigest():
            return False
        headers = {name: req.headers[name] for name in signed.split(";") if name in req.headers}
        when = dt.datetime.strptime(req.headers["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        query = canonical_query(urllib.parse.parse_qsl(req.raw_query, keep_blank_values=True))
        expected, _ = sign_v4(
            req.method, req.path, query, headers, req.headers["x-amz-content-sha256"],
            access_key=self.access_key, secret_key=self.secret_key, region=region, when=when,
        )
        return hmac.compare_digest(expected, signature)

    def _conditions(self, req: Req, honour: bool) -> Reply | None:
        if not honour:
            return None
        item = self.objects.get(req.key)
        if req.headers.get("if-none-match") == "*" and item is not None:
            return error(412, "PreconditionFailed")
        wanted = req.headers.get("if-match")
        if wanted is not None and (item is None or f'"{item[1]}"' != wanted):
            return error(412, "PreconditionFailed")
        return None

    def _store(self, key: str, data: bytes, etag: str | None = None) -> str:
        etag = etag or _etag(data)
        self.objects[key] = (data, etag)
        return etag

    def _get(self, req: Req) -> Reply:
        if "uploadId" in req.query:
            upload = self.uploads.get(req.query["uploadId"])
            if upload is None:
                return error(404, "NoSuchUpload")
            parts = "".join(
                f'<Part><PartNumber>{n}</PartNumber><ETag>"{e}"</ETag><Size>{len(d)}</Size></Part>'
                for n, (e, d) in sorted(upload["parts"].items())
            )
            return Reply(200, {}, f"<ListPartsResult><IsTruncated>false</IsTruncated>{parts}</ListPartsResult>".encode())
        item = self.objects.get(req.key)
        if item is None:
            return error(404, "NoSuchKey")
        data, etag = item
        headers = {"ETag": f'"{etag}"', "Last-Modified": "Wed, 01 Jan 2025 00:00:00 GMT"}
        wanted = req.headers.get("range")
        if wanted and not self.ignore_range:
            found = re.match(r"bytes=(\d+)-(\d*)$", wanted)
            start = int(found.group(1))
            stop = int(found.group(2)) + 1 if found.group(2) else len(data)
            if start >= len(data):
                return error(416, "InvalidRange")
            return Reply(206, headers, data[start : min(stop, len(data))])
        return Reply(200, headers, data)

    def _list(self, req: Req) -> Reply:
        q = req.query
        if q.get("list-type") != "2":
            return error(400, "NotImplemented", "only list-type=2")
        prefix = q.get("prefix", "")
        delimiter = q.get("delimiter")
        names = sorted(k for k in self.objects if k.startswith(prefix))
        after = q.get("continuation-token")
        if after:
            names = [k for k in names if k > after]
        encoded = self.encode_listing and q.get("encoding-type") == "url"
        files, prefixes, taken = [], [], 0
        last = None
        truncated = False
        seen = set()
        for name in names:
            rest = name[len(prefix) :]
            common = prefix + rest.split(delimiter, 1)[0] + delimiter if delimiter and delimiter in rest else None
            if common is not None and common in seen:
                last = name
                continue
            if taken >= min(self.page, int(q.get("max-keys", "1000"))):
                truncated = True
                break
            taken += 1
            last = name
            if common is None:
                files.append(name)
            else:
                seen.add(common)
                prefixes.append(common)
        quote = urllib.parse.quote_plus if encoded else (lambda t: t)
        contents = "".join(
            f"<Contents><Key>{escape(quote(k))}</Key><Size>{len(self.objects.get(k, (b'1',))[0])}</Size>"
            f'<ETag>"{self.objects.get(k, (b"", "e"))[1]}"</ETag><LastModified>2024-01-02T03:04:05.000Z</LastModified></Contents>'
            for k in files + self.extra_keys
        )
        common = "".join(f"<CommonPrefixes><Prefix>{escape(quote(p))}</Prefix></CommonPrefixes>" for p in prefixes)
        more = f"<IsTruncated>true</IsTruncated><NextContinuationToken>{escape(last)}</NextContinuationToken>" if truncated else "<IsTruncated>false</IsTruncated>"
        enc = "<EncodingType>url</EncodingType>" if encoded else ""
        body = f'<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{enc}{contents}{common}{more}</ListBucketResult>'
        return Reply(200, {"Content-Type": "application/xml"}, body.encode())

    def _put(self, req: Req) -> Reply:
        query = req.query
        if "partNumber" in query:
            upload = self.uploads.get(query["uploadId"])
            if upload is None:
                return error(404, "NoSuchUpload")
            if "x-amz-copy-source" in req.headers:
                source = urllib.parse.unquote(req.headers["x-amz-copy-source"]).lstrip("/").split("/", 1)[1]
                if source not in self.objects:
                    return error(404, "NoSuchKey")
                data, source_tag = self.objects[source]
                wanted = req.headers.get("x-amz-copy-source-if-match")
                if wanted and wanted != f'"{source_tag}"':
                    return error(412, "PreconditionFailed")
                if "x-amz-copy-source-range" in req.headers:
                    start, stop = re.match(r"bytes=(\d+)-(\d+)$", req.headers["x-amz-copy-source-range"]).groups()
                    data = data[int(start) : int(stop) + 1]
                tag = _etag(data)
                upload["parts"][int(query["partNumber"])] = (tag, data)
                return Reply(200, {}, f'<CopyPartResult><ETag>"{tag}"</ETag></CopyPartResult>'.encode())
            tag = _etag(req.body)
            upload["parts"][int(query["partNumber"])] = (tag, req.body)
            return Reply(200, {"ETag": f'"{tag}"'})
        if "x-amz-copy-source" in req.headers:
            source = urllib.parse.unquote(req.headers["x-amz-copy-source"]).lstrip("/").split("/", 1)[1]
            if source not in self.objects:
                return error(404, "NoSuchKey")
            wanted = req.headers.get("x-amz-copy-source-if-match")
            if wanted and wanted != f'"{self.objects[source][1]}"':
                return error(412, "PreconditionFailed")
            if req.headers.get("if-none-match") == "*":
                if self.copy_none_match == "501":
                    return error(501, "NotImplemented")
                if self.copy_none_match == "400":
                    return error(400, "InvalidArgument")
                if self.copy_none_match == "412":
                    return error(412, "PreconditionFailed")
                if self.copy_none_match == "honour" and req.key in self.objects:
                    return error(412, "PreconditionFailed")
            data = self.objects[source][0]
            tag = self._store(req.key, data)
            return Reply(200, {}, f'<CopyObjectResult><ETag>"{tag}"</ETag></CopyObjectResult>'.encode())
        refused = self._conditions(req, self.honour_put)
        if refused is not None:
            return refused
        tag = self._store(req.key, req.body)
        return Reply(200, {"ETag": f'"{tag}"'})

    def _post(self, req: Req) -> Reply:
        if "uploads" in req.query:
            self._counter += 1
            upload_id = f"upload-{self._counter}"
            self.uploads[upload_id] = {"key": req.key, "parts": {}}
            return Reply(200, {}, f"<InitiateMultipartUploadResult><UploadId>{upload_id}</UploadId></InitiateMultipartUploadResult>".encode())
        upload = self.uploads.get(req.query.get("uploadId", ""))
        if upload is None:
            return error(404, "NoSuchUpload")
        refused = self._conditions(req, self.honour_complete)
        if refused is not None:
            return refused
        numbers = [int(n) for n in re.findall(rb"<PartNumber>(\d+)</PartNumber>", req.body)]
        tags = [t.decode() for t in re.findall(rb'<ETag>"([^"]*)"</ETag>', req.body)]
        data = b""
        for number, tag in zip(numbers, tags, strict=True):
            have = upload["parts"].get(number)
            if have is None or have[0] != tag:
                return error(400, "InvalidPart")
            data += have[1]
        etag = _etag(b"".join(bytes.fromhex(t) for t in tags)) + f"-{len(tags)}"
        self._store(upload["key"], data, etag)
        del self.uploads[req.query["uploadId"]]
        return Reply(200, {}, f"<CompleteMultipartUploadResult><ETag>\"{etag}\"</ETag></CompleteMultipartUploadResult>".encode())




def direct_store(fake, **kwargs):
    """Deliver signed requests to MiniS3 synchronously so another device can run inside a request."""
    def request(method, url, headers, body, **options):
        parsed = urllib.parse.urlsplit(url)
        bucket, _, key = urllib.parse.unquote(parsed.path).lstrip("/").partition("/")
        query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        req = Req(method, parsed.path, parsed.query, query, {k.lower(): v for k, v in headers.items()}, body or b"", key, bucket)
        fake.log.append(req)
        reply = fake.handle(req)
        heads = {k.lower(): v for k, v in reply.headers.items()}
        heads["content-length"] = str(reply.length if reply.length is not None else len(reply.body))
        return SimpleNamespace(status=reply.status, headers=heads, read=lambda n: reply.body,
                               peek=lambda n: reply.body[:n], iter_content=lambda n: iter([reply.body]), close=lambda: None)

    client = SimpleNamespace(request=request, pause=lambda seconds: None)
    return S3Storage("https://test.invalid", fake.bucket, fake.access_key, fake.secret_key,
                     client=client, prefix="lib", **kwargs)


@pytest.fixture
def pauses():
    return []


@pytest.fixture
def fake():
    server = MiniS3(access_key=ACCESS, secret_key=SECRET)
    yield server
    server.stop()


@pytest.fixture
def make(fake, pauses):
    clients = []

    def build(**kwargs):
        client = HttpClient(pause=pauses.append)
        clients.append(client)
        kwargs.setdefault("prefix", "lib")
        return S3Storage(fake.endpoint, fake.bucket, ACCESS, SECRET, client=client, **kwargs)

    yield build
    for client in clients:
        client.close()


@pytest.fixture
def store(make):
    return make()


def test_requests_are_signed_so_the_fake_server_accepts_tricky_names(store, fake):
    names = ["a b.jpg", "Ηλιοβασίλεμα.jpg", "plus+and&amp'q(1).jpg", "100%.jpg", "q?x=1#f.jpg", "x/y z/<t>.jpg"]
    for name in names:
        put(store, name, name.encode())
        assert store.stat(name).size == len(name.encode())
        assert get(store, name) == name.encode()
        store.copy(name, name + ".copy")
        store.move(name + ".copy", name + ".moved")
        assert get(store, name + ".moved") == name.encode()
        assert store.delete(name + ".moved") is True
    assert sorted(fake.objects) == sorted("lib/" + n for n in names)


def test_a_wrong_secret_is_refused_by_the_signature_check(fake, pauses):
    store = S3Storage(fake.endpoint, fake.bucket, ACCESS, "another-secret", client=HttpClient(pause=pauses.append))
    with pytest.raises(WrongLogin):
        store.stat("a.jpg")


def test_the_prefix_and_names_in_requests(store, fake):
    put(store, "a b/ü.jpg")
    request = next(r for r in fake.log if r.method == "PUT")
    assert request.path == "/bkt/lib/a%20b/%C3%BC.jpg"
    assert request.key == "lib/a b/ü.jpg"
    assert request.headers["x-amz-content-sha256"] == hashlib.sha256(b"data").hexdigest()


def test_prefix_is_cleaned_and_must_be_clean(make):
    assert make(prefix="/a/b/")._prefix == "a/b"
    assert make(prefix="")._key("x") == "x"
    with pytest.raises(BadPath):
        make(prefix="a/../b")
    with pytest.raises(ValueError):
        S3Storage("ftp://host", "b", "k", "s")
    with pytest.raises(ValueError):
        S3Storage("http://host", "", "k", "s")
    with pytest.raises(ValueError):
        S3Storage("http://host", "a/b", "k", "s")


def test_virtual_host_style_addressing():
    seen = []

    class Recorder:
        pause = staticmethod(lambda seconds: None)

        def request(self, method, url, headers, body, **kwargs):
            seen.append((method, url, headers))
            raise Offline("stop")

    store = S3Storage("https://s3.example.com", "photos", "k", "s", prefix="lib", path_style=False, client=Recorder())
    with pytest.raises(Offline):
        store.stat("a b.jpg")
    method, url, headers = seen[0]
    assert (method, url) == ("HEAD", "https://s3.example.com".replace("//", "//photos.") + "/lib/a%20b.jpg")
    assert headers["host"] == "photos.s3.example.com"
    style = S3Storage("http://127.0.0.1:9000", "photos", "k", "s", client=Recorder())
    with pytest.raises(Offline):
        style.stat("x")
    assert seen[1][1] == "http://127.0.0.1:9000/photos/x"
    assert seen[1][2]["host"] == "127.0.0.1:9000"


# What each answer means


def refusing(status, code):
    return lambda req: error(status, code) if req.method != "HEAD" else Reply(status)


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (403, "InvalidAccessKeyId", WrongLogin),
        (403, "SignatureDoesNotMatch", WrongLogin),
        (400, "InvalidToken", WrongLogin),
        (401, "Whatever", WrongLogin),
        (403, "AccessDenied", NotAllowed),
        (403, "Odd", NotAllowed),
        (404, "NoSuchBucket", NotFound),
        (404, "NoSuchKey", NotFound),
        (400, "EntityTooLarge", NoSpace),
        (403, "QuotaExceeded", NoSpace),
        (507, "Whatever", NoSpace),
        (503, "SlowDown", Offline),
        (400, "RequestTimeout", Offline),
        (500, "InternalError", Offline),
        (403, "RequestTimeTooSkewed", StorageError),
        (400, "InvalidArgument", StorageError),
    ],
)
def test_each_error_answer_maps_to_the_right_class(store, fake, status, code, kind):
    fake.hook = refusing(status, code)
    with pytest.raises(kind) as caught:
        b"".join(store.read("a.jpg"))
    assert type(caught.value) is kind or kind is StorageError
    if kind is StorageError:
        assert caught.value.code == "failed"


def test_the_messages_are_our_own_sentences(store, fake):
    expected = {
        (403, "SignatureDoesNotMatch"): "The storage refused the login.",
        (404, "NoSuchBucket"): "The bucket is not there.",
        (404, "NoSuchKey"): "'a.jpg' is not on the storage.",
        (403, "RequestTimeTooSkewed"): "This computer's clock is too far from the storage's.",
        (403, "AccessDenied"): "The storage does not allow this for 'a.jpg'.",
    }
    for (status, code), sentence in expected.items():
        fake.hook = refusing(status, code)
        with pytest.raises(StorageError) as caught:
            b"".join(store.read("a.jpg"))
        assert caught.value.message == sentence


def test_a_412_is_already_there_or_changed_by_what_was_asked(store, fake):
    fake.hook = lambda req: error(412, "PreconditionFailed") if req.method == "PUT" else None
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", only_if_absent=True)
    put_stamp = Stamp(4, "x")
    fake.objects["lib/a.jpg"] = (b"data", "x")
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", only_if_stamp=put_stamp)
    with pytest.raises(StorageError) as caught:
        put(store, "a.jpg")  # nothing was asked, so a 412 is not "already there"
    assert caught.value.code == "failed"


def test_a_conditional_write_to_a_missing_file_is_changed_meanwhile(store, fake):
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", only_if_stamp=Stamp(4, "x"))
    assert fake.count("PUT") == 0  # found out by looking, without sending the file


def test_503_twice_then_success_is_retried_without_sleeping(store, fake, pauses):
    answers = [error(503, "SlowDown"), error(503, "SlowDown")]
    fake.hook = lambda req: answers.pop(0) if req.method == "PUT" and answers else None
    stamp = put(store, "a.jpg", b"hello")
    assert fake.count("PUT") == 3
    assert pauses == [0.5, 1.0]
    assert stamp == store.stat("a.jpg").stamp
    assert get(store, "a.jpg") == b"hello"


def test_a_server_that_keeps_failing_ends_in_offline_after_all_the_pauses(store, fake, pauses):
    fake.hook = lambda req: error(500, "InternalError") if req.method == "GET" else None
    with pytest.raises(Offline):
        b"".join(store.read("a.jpg"))
    assert fake.count("GET") == 5
    assert pauses == [0.5, 1.0, 2.0, 4.0]


def test_a_connection_that_is_closed_on_every_try_is_offline_after_the_pauses(store, fake, pauses):
    fake.hook = lambda req: Reply(close=True)
    with pytest.raises(Offline):
        store.stat("a.jpg")
    assert len(fake.log) == 5
    assert pauses == [0.5, 1.0, 2.0, 4.0]


def test_429_is_retried_too(store, fake, pauses):
    answers = [error(429, "SlowDown")]
    fake.hook = lambda req: answers.pop(0) if answers and req.method == "GET" else None
    fake.objects["lib/a"] = (b"x", "e")
    assert get(store, "a") == b"x"
    assert pauses == [0.5]


def test_a_request_that_cannot_be_repeated_is_not_retried(fake, pauses):
    client = HttpClient(pause=pauses.append)
    fake.verify = False
    fake.hook = lambda req: error(503, "SlowDown")
    reply = client.request("PUT", fake.endpoint + "/bkt/x", {}, iter([b"abc", b"def"]), length=6, repeatable=True)
    assert reply.status == 503
    assert fake.count("PUT") == 1
    reply = client.request("PUT", fake.endpoint + "/bkt/x", {}, b"abc", repeatable=False)
    assert reply.status == 503
    assert fake.count("PUT") == 2
    fake.hook = lambda req: Reply(close=True)
    with pytest.raises(Offline):
        client.request("PUT", fake.endpoint + "/bkt/x", {}, iter([b"abc"]), length=3)
    with pytest.raises(Offline):
        client.request("PUT", fake.endpoint + "/bkt/x", {}, b"abc", repeatable=False)
    assert fake.count("PUT") == 4
    assert pauses == []
    client.close()


def test_a_409_conflict_on_a_conditional_write_is_tried_again_then_counts_as_a_refusal(store, fake, pauses):
    fake.hook = lambda req: error(409, "ConditionalRequestConflict") if req.method == "PUT" else None
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", only_if_absent=True)
    assert fake.count("PUT") == 4
    assert pauses == [0.2, 0.5, 1.0]
    fake.objects["lib/b.jpg"] = (b"data", "e")
    with pytest.raises(ChangedMeanwhile):
        put(store, "b.jpg", only_if_stamp=Stamp(4, "e"))


def test_a_409_conflict_that_goes_away_is_a_success(store, fake, pauses):
    answers = [error(409, "ConditionalRequestConflict")]
    fake.hook = lambda req: answers.pop(0) if answers and req.method == "PUT" else None
    put(store, "a.jpg", b"x", only_if_absent=True)
    assert get(store, "a.jpg") == b"x"
    assert pauses == [0.2]


def test_a_server_that_does_not_know_conditional_headers_gets_a_look_instead(store, fake):
    fake.hook = lambda req: error(501, "NotImplemented") if req.headers.get("if-none-match") else None
    put(store, "new.jpg", b"1", only_if_absent=True)
    assert get(store, "new.jpg") == b"1"
    with pytest.raises(AlreadyThere):
        put(store, "new.jpg", b"2", only_if_absent=True)
    assert get(store, "new.jpg") == b"1"


# What a server that ignores conditional writes is detected as


@pytest.mark.parametrize("put_honours", [True, False])
@pytest.mark.parametrize("complete_honours", [True, False])
def test_check_abilities_finds_out_for_real(make, fake, put_honours, complete_honours):
    fake.honour_put = put_honours
    fake.honour_complete = complete_honours
    store = make()
    assert store.abilities.refuses_existing_write is False  # not known yet
    assert store.abilities.refuses_changed_write is False
    found = store.check_abilities()
    assert found is store.abilities
    both = put_honours and complete_honours
    assert found.refuses_existing_write is both
    assert found.refuses_changed_write is both
    assert found.refuses_existing_move is both
    assert found.one_step_move is False
    assert found.real_folders is False
    assert found.resumes_uploads is True
    assert found.date_step == 1.0
    assert fake.objects == {}  # the probes are gone
    assert fake.uploads == {}
    assert all(r.key.startswith("lib/.fotothiki-storage/scratch/") for r in fake.log if r.key)


def test_check_abilities_raises_a_wrong_login_and_a_missing_bucket(fake, pauses):
    wrong = S3Storage(fake.endpoint, fake.bucket, ACCESS, "nope", client=HttpClient(pause=pauses.append))
    with pytest.raises(WrongLogin):
        wrong.check_abilities()
    missing = S3Storage(fake.endpoint, "no-such", ACCESS, SECRET, client=HttpClient(pause=pauses.append))
    with pytest.raises(NotFound):
        missing.check_abilities()


def test_a_wrong_if_match_that_the_server_ignores_is_not_a_refusal_even_when_the_right_one_works(make, fake):
    fake.honour_put = False
    store = make()
    store.check_abilities()
    assert store.abilities.refuses_changed_write is False


def test_before_check_abilities_the_header_is_sent_and_the_look_comes_first(store, fake):
    put(store, "a.jpg", b"1", only_if_absent=True)
    methods = [(r.method, r.headers.get("if-none-match")) for r in fake.log if r.key == "lib/a.jpg"]
    assert methods == [("HEAD", None), ("PUT", "*")]
    stamp = store.stat("a.jpg").stamp
    fake.log.clear()
    put(store, "a.jpg", b"2", only_if_stamp=stamp)
    methods = [(r.method, r.headers.get("if-match")) for r in fake.log if r.key == "lib/a.jpg"]
    assert methods == [("HEAD", None), ("PUT", f'"{stamp.tag}"')]


def test_where_the_storage_refuses_by_itself_there_is_no_look_for_a_new_file(make, fake):
    store = make()
    store.check_abilities()
    assert store.abilities.refuses_existing_write
    fake.log.clear()
    put(store, "a.jpg", b"1", only_if_absent=True)
    assert [r.method for r in fake.log] == ["PUT"]


def test_a_storage_that_ignores_conditions_is_handled_by_looking_first(make, fake):
    fake.honour_put = False
    fake.honour_complete = False
    store = make(part_size=10)
    store.check_abilities()
    assert not store.abilities.refuses_existing_write and not store.abilities.refuses_changed_write
    put(store, "a.jpg", b"first")
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", b"second", only_if_absent=True)
    assert get(store, "a.jpg") == b"first"
    stamp = store.stat("a.jpg").stamp
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", b"third", only_if_stamp=Stamp(stamp.size, "0" * 32))
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", b"third!", only_if_stamp=Stamp(stamp.size + 1, stamp.tag))
    assert get(store, "a.jpg") == b"first"
    with pytest.raises(ChangedMeanwhile):
        put(store, "gone.jpg", b"x", only_if_stamp=stamp)
    put(store, "a.jpg", b"fourth", only_if_stamp=stamp)
    assert get(store, "a.jpg") == b"fourth"
    # and the same for a file in parts, refused before a single part is sent
    big = bytes(range(35))
    before = fake.count("POST")
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", big, only_if_absent=True)
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", big, only_if_stamp=stamp)
    assert fake.count("POST") == before
    put(store, "b.jpg", big, only_if_absent=True)
    assert get(store, "b.jpg") == big


@pytest.mark.parametrize("data", [b"first", b"first in several parts", b""])
def test_fresh_s3_move_cannot_replace_a_racing_copy(data):
    from fotothiki.core.storagesync.steps import EngineStorage

    fake = MiniS3(listen=False)
    a, b = direct_store(fake), direct_store(fake)
    a.copy_limit = a.copy_part_size = 8
    expected = put(a, "old.jpg", data)
    other = b"other"
    put(b, "other.jpg", other)
    sync = EngineStorage(a, "0123456789abcdef", "20261212T101500Z")
    winners = []

    def race(req):
        publishing = (req.method == "PUT" and "uploadId" not in req.query) or (
            req.method == "POST" and "uploadId" in req.query)
        if req.key == "lib/new.jpg" and publishing:
            fake.hook = None
            b.copy("other.jpg", "new.jpg")
            winners.append("b")

    fake.hook = race
    with pytest.raises(AlreadyThere):
        sync.relocate("old.jpg", "new.jpg", expected)
    assert winners == ["b"]
    assert fake.objects["lib/new.jpg"][0] == other
    assert fake.objects["lib/old.jpg"][0] == data
    assert not fake.uploads


@pytest.mark.parametrize("data", [b"photo", b""])
def test_s3_refuses_a_move_when_the_server_ignores_destination_conditions(data):
    fake = MiniS3(listen=False)
    fake.honour_complete = not data
    fake.honour_put = bool(data)
    store = direct_store(fake)
    put(store, "old.jpg", data)
    with pytest.raises(StorageError):
        store.move("old.jpg", "new.jpg")
    assert list(fake.objects) == ["lib/old.jpg"] and fake.objects["lib/old.jpg"][0] == data
    assert not fake.uploads


def test_s3_a_busy_probe_is_not_proof_of_conditional_copy_support():
    fake = MiniS3(listen=False)
    store = direct_store(fake)
    fake.honour_complete = False
    put(store, "old.jpg", b"first")

    def busy(req):
        if "/scratch/" in req.key and req.method == "POST" and "if-none-match" in req.headers:
            return error(409, "ConditionalRequestConflict")

    fake.hook = busy
    assert not store.check_abilities().refuses_existing_move
    fake.hook = None
    with pytest.raises(StorageError):
        store.move("old.jpg", "new.jpg")
    assert list(fake.objects) == ["lib/old.jpg"] and not fake.uploads


def test_s3_never_retries_a_refused_multipart_copy_without_its_condition():
    fake = MiniS3(listen=False)
    store = direct_store(fake)
    assert store.check_abilities().refuses_existing_move
    store.copy_limit = store.copy_part_size = 3
    put(store, "old.jpg", b"photo")

    def reject(req):
        if req.key == "lib/new.jpg" and req.method == "POST" and "if-none-match" in req.headers:
            return error(501, "NotImplemented")

    fake.hook = reject
    with pytest.raises(StorageError):
        store.move("old.jpg", "new.jpg")
    assert list(fake.objects) == ["lib/old.jpg"] and not fake.uploads


def test_a_server_without_conditional_copy_uses_conditional_completion(make, fake):
    store = make()
    store.check_abilities()
    assert store.abilities.refuses_existing_write
    put(store, "a.jpg", b"1")
    fake.copy_none_match = "501"
    store.copy("a.jpg", "b.jpg")
    assert get(store, "b.jpg") == b"1"
    with pytest.raises(AlreadyThere):
        store.copy("a.jpg", "b.jpg")
    fake.copy_none_match = "400"
    store.copy("a.jpg", "c.jpg")
    assert get(store, "c.jpg") == b"1"
    finishes = [r for r in fake.log if r.key in ("lib/b.jpg", "lib/c.jpg") and r.method == "POST" and "uploadId" in r.query]
    assert len(finishes) == 2 and all(r.headers.get("if-none-match") == "*" for r in finishes)
    with pytest.raises(AlreadyThere):
        store.copy("a.jpg", "c.jpg")


def test_a_put_answer_without_a_tag_is_asked_for(store, fake):
    original = fake.handle

    def without_etag(req):
        reply = original(req)
        if req.method == "PUT" and "partNumber" not in req.query:
            reply.headers.pop("ETag", None)
        return reply

    fake.handle = without_etag
    stamp = put(store, "a.jpg", b"1")
    assert stamp.tag and stamp == store.stat("a.jpg").stamp


def test_copy_never_needs_a_plain_copyobject_retry(make, fake):
    store = make()
    store.check_abilities()
    put(store, "a.jpg", b"1")
    fake.copy_none_match = "412"
    store.copy("a.jpg", "b.jpg")
    assert get(store, "b.jpg") == b"1"
    fake.copy_none_match = "honour"
    with pytest.raises(AlreadyThere):
        store.copy("a.jpg", "b.jpg")
    assert not any("x-amz-copy-source" in r.headers and "uploadId" not in r.query for r in fake.log)


def test_a_copy_of_a_source_that_changed_is_refused_and_the_move_keeps_both(store, fake):
    put(store, "a.jpg", b"one")
    original = fake.hook
    changed = []

    def hook(req):
        if req.method == "PUT" and "x-amz-copy-source" in req.headers and not changed:
            changed.append(True)
            fake.objects["lib/a.jpg"] = (b"two!", "changed")
        return original(req) if original else None

    fake.hook = hook
    with pytest.raises(ChangedMeanwhile):
        store.move("a.jpg", "b.jpg")
    assert "lib/b.jpg" not in fake.objects
    assert fake.objects["lib/a.jpg"][0] == b"two!"


def test_a_move_that_finds_its_source_changed_before_the_delete_keeps_both(store, fake):
    put(store, "a.jpg", b"one")

    def hook(req):
        copied = any("x-amz-copy-source" in r.headers for r in fake.log)
        if req.method == "HEAD" and req.key == "lib/a.jpg" and copied:
            fake.objects["lib/a.jpg"] = (b"two!", "changed")  # changed after it was copied, before the delete
        return None

    fake.hook = hook
    with pytest.raises(ChangedMeanwhile):
        store.move("a.jpg", "b.jpg")
    assert fake.objects["lib/a.jpg"][0] == b"two!"
    assert fake.objects["lib/b.jpg"][0] == b"one"
    assert not any(r.method == "DELETE" and r.key in ("lib/a.jpg", "lib/b.jpg") for r in fake.log)


def test_a_move_whose_delete_fails_leaves_the_file_under_both_names(store, fake):
    put(store, "a.jpg", b"one")
    fake.hook = lambda req: error(403, "AccessDenied") if req.method == "DELETE" else None
    with pytest.raises(NotAllowed):
        store.move("a.jpg", "b.jpg")
    assert fake.objects["lib/a.jpg"][0] == b"one"
    assert fake.objects["lib/b.jpg"][0] == b"one"


def test_a_move_onto_itself_with_overwrite_deletes_nothing(store, fake):
    put(store, "a.jpg", b"one")
    store.move("a.jpg", "a.jpg", overwrite=True)
    assert store.copy("a.jpg", "a.jpg", overwrite=True) == store.stat("a.jpg").stamp
    assert get(store, "a.jpg") == b"one"


def test_a_copy_that_answers_200_with_an_error_inside_is_an_error(store, fake):
    put(store, "a.jpg", b"one")

    def hook(req):
        if req.method == "PUT" and "x-amz-copy-source" in req.headers:
            return error(200, "InternalError")
        return None

    fake.hook = hook
    with pytest.raises(Offline):
        store.copy("a.jpg", "b.jpg")
    assert "lib/b.jpg" not in fake.objects


# Reading and listing


def test_a_server_that_ignores_range_still_gives_the_right_bytes(store, fake):
    fake.ignore_range = True
    put(store, "a.bin", b"0123456789")
    assert get(store, "a.bin", start=3) == b"3456789"
    assert get(store, "a.bin", start=2, end=6) == b"2345"
    assert get(store, "a.bin", end=4) == b"0123"
    assert get(store, "a.bin", start=10) == b""
    assert get(store, "a.bin", start=3, end=500) == b"3456789"


def test_a_range_is_asked_with_inclusive_ends_and_416_is_empty(store, fake):
    put(store, "a.bin", b"0123456789")
    assert get(store, "a.bin", start=2, end=6) == b"2345"
    assert [r.headers["range"] for r in fake.log if "range" in r.headers] == ["bytes=2-5"]
    assert get(store, "a.bin", start=50) == b""
    assert fake.log[-1].headers["range"] == "bytes=50-"
    assert get(store, "a.bin", start=4, end=4) == b""
    with pytest.raises(NotFound):
        get(store, "missing.bin", start=4, end=4)


def test_a_connection_that_drops_in_the_middle_of_a_download_is_offline(store, fake):
    data = os.urandom(2 * CHUNK + 5)
    put(store, "big.bin", data)
    fake.hook = lambda req: Reply(200, {}, data, drop_after=CHUNK + 100) if req.method == "GET" else None
    got = []
    with pytest.raises(Offline):
        for piece in store.read("big.bin"):
            assert 0 < len(piece) <= CHUNK
            got.append(piece)
    assert b"".join(got) == data[: sum(map(len, got))]
    assert sum(map(len, got)) < len(data)


def test_a_body_shorter_than_it_says_is_offline_even_when_small(store, fake):
    put(store, "a.bin", b"0123456789")
    fake.hook = lambda req: Reply(200, {}, b"0123456789", drop_after=4) if req.method == "GET" else None
    with pytest.raises(Offline):
        get(store, "a.bin")


def test_listing_follows_continuation_tokens_and_decodes_names(store, fake):
    fake.page = 2
    names = [
        "a b.jpg",
        "Ηλιοβασίλεμα.jpg",
        "plus+sign.jpg",
        "amp&lt;.jpg",
        "<tag>&'\".jpg",
        "pct%41.jpg",
        "new\nline.jpg",
        "x/y/z.jpg",
        "x/ünï.jpg",
    ]
    for n in names:
        fake.objects["lib/" + n] = (b"12", "e")
    fake.objects["lib/dir/"] = (b"", "e")  # a placeholder made by another tool
    found = {e.path: e for e in store.list("", recursive=True)}
    assert sorted(found) == sorted(names)
    assert all(not e.is_dir and e.size == 2 and e.stamp == Stamp(2, "e") for e in found.values())
    assert found["a b.jpg"].modified == dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc).timestamp()
    assert fake.count("GET", **{"list-type": "2"}) >= 5
    top = {e.path: e.is_dir for e in store.list("")}
    assert top == {n: False for n in names if "/" not in n} | {"x": True, "dir": True}
    assert {e.path: e.is_dir for e in store.list("x")} == {"x/y": True, "x/ünï.jpg": False}


def test_listing_without_url_encoding_in_the_answer_keeps_plus_and_percent(store, fake):
    fake.encode_listing = False
    for n in ["plus+sign.jpg", "pct%41.jpg", "a b.jpg", "amp&.jpg"]:
        fake.objects["lib/" + n] = (b"1", "e")
    assert sorted(e.path for e in store.list("", recursive=True)) == ["a b.jpg", "amp&.jpg", "pct%41.jpg", "plus+sign.jpg"]


def test_a_listing_never_yields_anything_outside_the_prefix_or_the_marker_folder(store, fake):
    fake.objects["lib/a.jpg"] = (b"1", "e")
    fake.objects["lib2/b.jpg"] = (b"1", "e")
    fake.objects[f"lib/{UPLOADS_FOLDER}/abc.json"] = (b"{}", "e")
    fake.extra_keys = ["other/zzz.jpg", "lib", "lib2/c.jpg", "libx"]
    assert [e.path for e in store.list("", recursive=True)] == ["a.jpg"]
    assert [e.path for e in store.list("")] == ["a.jpg", ".fotothiki-storage"]
    assert [e.path for e in store.list(".fotothiki-storage/staging")] == []


def test_a_listing_that_never_ends_is_an_error_not_a_loop(store, fake):
    page = (
        b'<ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>same</NextContinuationToken>'
        b"</ListBucketResult>"
    )
    fake.hook = lambda req: Reply(200, {}, page) if req.method == "GET" and "list-type" in req.query else None
    with pytest.raises(StorageError):
        list(store.list(""))


def test_listing_names_are_nfc(store, fake):
    fake.objects["lib/café.jpg"] = (b"1", "e")
    assert [e.path for e in store.list("")] == ["café.jpg"]


# Uploads in parts


def test_a_file_in_parts_is_cut_and_completed(make, fake):
    store = make(part_size=10)
    data = bytes(range(35))
    seen = []
    stamp = put(store, "a.bin", data, progress=seen.append)
    assert fake.objects["lib/a.bin"][0] == data
    assert stamp == store.stat("a.bin").stamp and stamp.size == 35 and stamp.tag.endswith("-4")
    assert [len(r.body) for r in fake.log if r.method == "PUT" and "partNumber" in r.query] == [10, 10, 10, 5]
    assert fake.uploads == {}
    assert seen == sorted(seen) and seen[-1] == 35 and len(set(seen)) == len(seen)
    complete = next(r for r in fake.log if r.method == "POST" and "uploadId" in r.query)
    assert complete.body.count(b"<Part>") == 4
    assert fake.count("POST", uploads="") == 1


def test_a_file_of_exactly_one_part_is_one_put(make, fake):
    store = make(part_size=10)
    put(store, "a.bin", bytes(10))
    assert fake.count("POST") == 0
    put(store, "b.bin", bytes(11))
    assert fake.count("POST") == 2


def test_a_failed_upload_in_parts_without_a_key_is_aborted(make, fake):
    store = make(part_size=10)
    fake.hook = lambda req: error(400, "InvalidArgument") if req.query.get("partNumber") == "3" else None
    with pytest.raises(StorageError):
        put(store, "a.bin", bytes(35))
    assert fake.uploads == {}
    assert fake.objects == {}
    assert fake.count("DELETE", uploadId="*") == 1


def test_a_source_that_ends_early_stores_nothing_and_aborts_even_with_a_key(make, fake):
    store = make(part_size=10)
    with pytest.raises(StorageError) as caught:
        store.write("a.bin", io.BytesIO(bytes(25)), 35, resume_key="k")
    assert caught.value.code == "failed"
    assert fake.uploads == {} and fake.objects == {}


def test_an_interrupted_upload_with_a_key_continues_where_the_parts_end(make, fake):
    store = make(part_size=10)
    data = bytes(range(100, 135))
    fail = [True]
    fake.hook = lambda req: error(400, "InvalidArgument") if fail and req.query.get("partNumber") == "3" else None
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(data), 35, resume_key="key")
    assert len(fake.uploads) == 1
    assert [k for k in fake.objects if "/staging/uploads/" in k]  # the marker
    assert store.resume_offset("key", "a.bin", 35) == 20
    assert store.resume_offset("other", "a.bin", 35) == 0
    assert store.resume_offset("key", "a.bin", 36) == 0
    assert store.resume_offset("key", "b.bin", 35) == 0
    fail.clear()
    source = io.BytesIO(data)
    source.seek(20)
    seen = []
    stamp = store.write("a.bin", source, 35, resume_key="key", progress=seen.append)
    assert fake.objects["lib/a.bin"][0] == data and stamp.size == 35
    assert seen[0] == 20 and seen[-1] == 35
    assert [k for k in fake.objects if "/staging/uploads/" in k] == []
    assert fake.uploads == {}
    assert fake.count("PUT", partNumber="1") == 1  # sent once: the second run kept it
    assert store.resume_offset("key", "a.bin", 35) == 0


def test_a_resume_with_the_source_in_the_wrong_place_starts_again_exactly(make, fake):
    store = make(part_size=10)
    data = bytes(range(100, 135))
    fake.hook = lambda req: error(400, "InvalidArgument") if req.query.get("partNumber") == "3" else None
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(data), 35, resume_key="key")
    fake.hook = None
    store.write("a.bin", io.BytesIO(data), 35, resume_key="key")  # not moved to 20: the old upload is dropped
    assert fake.objects["lib/a.bin"][0] == data
    assert fake.uploads == {}


def test_a_resume_with_another_part_size_starts_again(make, fake):
    first = make(part_size=10)
    data = bytes(range(35))
    fake.hook = lambda req: error(400, "InvalidArgument") if req.query.get("partNumber") == "3" else None
    with pytest.raises(StorageError):
        first.write("a.bin", io.BytesIO(data), 35, resume_key="key")
    fake.hook = None
    second = make(part_size=15)
    assert second.resume_offset("key", "a.bin", 35) == 0
    second.write("a.bin", io.BytesIO(data), 35, resume_key="key")
    assert fake.objects["lib/a.bin"][0] == data
    assert fake.uploads == {}


def test_an_upload_that_is_gone_means_nothing_to_resume(make, fake):
    store = make(part_size=10)
    fake.hook = lambda req: error(400, "InvalidArgument") if req.query.get("partNumber") == "3" else None
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(bytes(35)), 35, resume_key="key")
    fake.uploads.clear()
    assert store.resume_offset("key", "a.bin", 35) == 0


def test_completing_an_upload_that_is_gone_is_an_error_and_forgets_the_marker(make, fake):
    store = make(part_size=10)
    fake.hook = lambda req: error(404, "NoSuchUpload") if req.method == "POST" and "uploadId" in req.query else None
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(bytes(35)), 35, resume_key="key")
    assert [k for k in fake.objects if "/staging/uploads/" in k] == []
    assert "lib/a.bin" not in fake.objects


def test_completing_with_a_refused_condition_aborts_the_upload(make, fake):
    store = make(part_size=10)
    store.check_abilities()
    assert store.abilities.refuses_existing_write
    fake.hook = lambda req: error(412, "PreconditionFailed") if req.method == "POST" and "uploadId" in req.query else None
    with pytest.raises(AlreadyThere):
        store.write("a.bin", io.BytesIO(bytes(35)), 35, only_if_absent=True, resume_key="key")
    assert fake.uploads == {}
    assert [k for k in fake.objects if "/staging/uploads/" in k] == []


def test_an_error_inside_a_200_answer_to_complete_is_an_error(make, fake):
    store = make(part_size=10)
    fake.hook = lambda req: error(200, "InternalError") if req.method == "POST" and "uploadId" in req.query else None
    with pytest.raises(Offline):
        put(store, "a.bin", bytes(35))
    assert fake.uploads == {} and fake.objects == {}


def test_an_unfinished_part_keeps_nothing_visible(make, fake):
    store = make(part_size=10)
    fake.hook = lambda req: error(400, "InvalidArgument") if req.query.get("partNumber") == "2" else None
    with pytest.raises(StorageError):
        store.write("a.bin", io.BytesIO(bytes(35)), 35, resume_key="key")
    assert store.stat("a.bin") is None
    assert list(store.list("", recursive=True)) == []


def test_the_part_size_grows_to_stay_under_10000_parts(make):
    store = make(part_size=5 * MIB)
    assert store._part_size_for(5 * MIB * 10_000) == 5 * MIB
    assert store._part_size_for(5 * MIB * 10_000 + 1) == 6 * MIB
    assert store._part_size_for(10) == 5 * MIB


def test_a_copy_of_a_big_object_is_made_in_parts(make, fake):
    store = make()
    store.copy_limit = 20
    store.copy_part_size = 10
    data = bytes(range(35))
    fake.objects["lib/a.bin"] = (data, "e")
    stamp = store.copy("a.bin", "b.bin")
    assert fake.objects["lib/b.bin"][0] == data
    assert stamp.size == 35
    assert fake.uploads == {}
    ranges = [r.headers["x-amz-copy-source-range"] for r in fake.log if "x-amz-copy-source-range" in r.headers]
    assert ranges == ["bytes=0-9", "bytes=10-19", "bytes=20-29", "bytes=30-34"]
    with pytest.raises(AlreadyThere):
        store.copy("a.bin", "b.bin")
    store.copy("a.bin", "b.bin", overwrite=True)
    store.move("b.bin", "c.bin")
    assert fake.objects["lib/c.bin"][0] == data and "lib/b.bin" not in fake.objects


def test_a_failed_copy_in_parts_is_aborted(make, fake):
    store = make()
    store.copy_limit = 20
    store.copy_part_size = 10
    fake.objects["lib/a.bin"] = (bytes(35), "e")
    fake.hook = lambda req: error(500, "InternalError") if req.query.get("partNumber") == "2" else None
    with pytest.raises(Offline):
        store.copy("a.bin", "b.bin")
    assert fake.uploads == {} and "lib/b.bin" not in fake.objects


# Other small things


def test_delete_and_remove_folder_and_make_folder(store, fake):
    put(store, "a/b.jpg")
    assert store.delete("a") is False
    assert store.delete("a/b.jpg") is True
    assert store.delete("a/b.jpg") is False
    with pytest.raises(StorageError):
        store.delete("")
    put(store, "x/y/z.jpg")
    assert store.remove_folder("x") is False
    assert store.remove_folder("x/y") is False
    store.delete("x/y/z.jpg")
    assert store.remove_folder("x/y") is True
    assert store.remove_folder("") is False
    store.make_folder("m/n")
    assert fake.count("PUT") == 2
    with pytest.raises(BadPath):
        store.make_folder("../x")
    assert store.remove_folder("m") is True


def test_stat_of_a_missing_file_in_a_missing_bucket_is_not_found_not_none(fake, pauses):
    missing = S3Storage(fake.endpoint, "no-such", ACCESS, SECRET, client=HttpClient(pause=pauses.append))
    with pytest.raises(NotFound) as caught:
        missing.stat("a.jpg")
    assert caught.value.message == "The bucket is not there."


def test_a_head_that_is_refused_says_why(store, fake):
    fake.hook = lambda req: Reply(403) if req.method == "HEAD" else error(403, "SignatureDoesNotMatch")
    with pytest.raises(WrongLogin):
        store.stat("a.jpg")
    fake.hook = lambda req: Reply(403) if req.method == "HEAD" else error(403, "AccessDenied")
    with pytest.raises(NotAllowed):
        store.stat("a.jpg")


def test_names_ending_in_the_unfinished_suffix_are_refused_as_on_the_other_backends(store):
    with pytest.raises(BadPath):
        put(store, "x.fotothiki-part")
    with pytest.raises(BadPath):
        put(store, "")


def test_thread_safety_many_threads_one_storage(store, fake):
    barrier = threading.Barrier(8)
    errors = []

    def work(n):
        try:
            barrier.wait()
            for i in range(10):
                put(store, f"t{n}/f{i}.bin", bytes([n]) * 100)
                assert get(store, f"t{n}/f{i}.bin") == bytes([n]) * 100
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(fake.objects) == 80
    assert fake.connections <= 10  # one kept connection per thread, used again


# The web client by itself


def test_connections_are_kept_per_thread_and_a_busy_one_is_not_shared(fake, pauses):
    fake.verify = False
    fake.objects["bkt-x"] = (b"x", "e")
    fake.objects["a"] = (b"A" * (3 * CHUNK), "e")
    client = HttpClient(pause=pauses.append)
    url = fake.endpoint + "/bkt/a"
    for _ in range(3):
        client.request("GET", url).read(4 * CHUNK)
    assert fake.connections == 1
    first = client.request("GET", url)  # still being read
    pieces = first.iter_content()
    next(pieces)
    second = client.request("GET", url)  # needs a connection of its own
    assert len(second.read(4 * CHUNK)) == 3 * CHUNK
    assert fake.connections == 2
    assert all(0 < len(p) <= CHUNK for p in pieces)
    client.close()


def test_a_kept_connection_that_died_is_replaced_at_once_without_a_pause(fake, pauses):
    fake.verify = False
    client = HttpClient(pause=pauses.append)
    fake.hook = lambda req: Reply(200, {}, b"one", silent_close=True)
    assert client.request("GET", fake.endpoint + "/bkt/a").read() == b"one"
    fake.hook = None
    fake.objects["a"] = (b"two", "e")
    assert client.request("GET", fake.endpoint + "/bkt/a").read() == b"two"
    assert pauses == []
    assert fake.connections == 2
    client.close()


def test_the_size_cap_of_a_whole_read(fake, pauses):
    fake.verify = False
    fake.objects["a"] = (b"x" * 100, "e")
    client = HttpClient(pause=pauses.append)
    assert len(client.request("GET", fake.endpoint + "/bkt/a").read(100)) == 100
    with pytest.raises(StorageError):
        client.request("GET", fake.endpoint + "/bkt/a").read(99)
    assert len(client.request("GET", fake.endpoint + "/bkt/a").peek(10)) == 10
    client.close()


def test_a_closed_port_is_offline_after_the_pauses_and_says_nothing_about_the_address(pauses):
    client = HttpClient(pause=pauses.append, connect_timeout=2)
    with pytest.raises(Offline) as caught:
        client.request("GET", "http://127.0.0.1:1/secret-path?token=" + SECRET)
    assert pauses == [0.5, 1.0, 2.0, 4.0]
    assert "127.0.0.1" not in str(caught.value) and SECRET not in str(caught.value) and "secret-path" not in str(caught.value)
    with pytest.raises(ValueError):
        client.request("GET", "ftp://x/y")


def test_a_body_that_is_an_iterator_is_sent_with_its_length(fake, pauses):
    fake.verify = False
    client = HttpClient(pause=pauses.append)
    reply = client.request("PUT", fake.endpoint + "/bkt/x", {}, iter([b"abc", b"", b"defg"]), length=7)
    assert reply.status == 200
    assert fake.objects["x"][0] == b"abcdefg"
    with pytest.raises(ValueError):
        client.request("PUT", fake.endpoint + "/bkt/x", {}, iter([b"abc"]))
    seen = []
    client.request("PUT", fake.endpoint + "/bkt/y", {}, b"x" * (CHUNK + 5), progress=seen.append).read()
    assert seen == [CHUNK, CHUNK + 5]
    client.close()


# A login never leaks


FORBIDDEN = (ACCESS, SECRET, "Signature=", "Authorization", "authorization", "AWS4-HMAC", "127.0.0.1")

SCENARIOS = {
    "wrong login (echoing)": lambda req: echo_error(req, 403, "SignatureDoesNotMatch"),
    "unknown key (echoing)": lambda req: echo_error(req, 403, "InvalidAccessKeyId"),
    "no bucket (echoing)": lambda req: echo_error(req, 404, "NoSuchBucket"),
    "denied (echoing)": lambda req: echo_error(req, 403, "AccessDenied"),
    "precondition (echoing)": lambda req: echo_error(req, 412, "PreconditionFailed"),
    "conflict (echoing)": lambda req: echo_error(req, 409, "ConditionalRequestConflict"),
    "server error (echoing)": lambda req: echo_error(req, 500, "InternalError"),
    "slow down (echoing)": lambda req: echo_error(req, 503, "SlowDown"),
    "quota (echoing)": lambda req: echo_error(req, 507, "QuotaExceeded"),
    "clock (echoing)": lambda req: echo_error(req, 403, "RequestTimeTooSkewed"),
    "unknown code (echoing)": lambda req: echo_error(req, 400, "SomethingNew"),
    "unsupported (echoing)": lambda req: echo_error(req, 501, "NotImplemented"),
    "plain text echo": lambda req: Reply(
        403, {}, ("; ".join(f"{k}: {v}" for k, v in req.headers.items()) + f" {SECRET}").encode()
    ),
    "bad xml 200": lambda req: Reply(200, {}, b"<oops " + req.headers["authorization"].encode()),
    "bad xml error": lambda req: Reply(400, {}, b"<Error><Code>" + req.headers["authorization"].encode()),
    "redirect": lambda req: Reply(301, {"Location": f"http://elsewhere.example{req.path}?{req.raw_query}"}),
    "dropped": lambda req: Reply(close=True),
    "cut off": lambda req: Reply(200, {}, b"<ListBucketResult>" + b"x" * 100, drop_after=20),
}

OPERATIONS = {
    "stat": lambda s: s.stat("a.jpg"),
    "list": lambda s: list(s.list("", recursive=True)),
    "list folders": lambda s: list(s.list("x")),
    "read": lambda s: b"".join(s.read("a.jpg")),
    "read range": lambda s: b"".join(s.read("a.jpg", 2, 5)),
    "write": lambda s: put(s, "a.jpg", b"abc"),
    "write absent": lambda s: put(s, "a.jpg", b"abc", only_if_absent=True),
    "write stamp": lambda s: put(s, "a.jpg", b"abc", only_if_stamp=Stamp(3, "x")),
    "write parts": lambda s: s.write("a.jpg", io.BytesIO(bytes(25)), 25, resume_key="k"),
    "write parts absent": lambda s: s.write("a.jpg", io.BytesIO(bytes(25)), 25, only_if_absent=True),
    "copy": lambda s: s.copy("a.jpg", "b.jpg"),
    "copy over": lambda s: s.copy("a.jpg", "b.jpg", overwrite=True),
    "move": lambda s: s.move("a.jpg", "b.jpg"),
    "delete": lambda s: s.delete("a.jpg"),
    "remove folder": lambda s: s.remove_folder("x"),
    "abort unfinished": lambda s: s.abort_unfinished("x"),
    "resume offset": lambda s: s.resume_offset("k", "a.jpg", 25),
    "check abilities": lambda s: s.check_abilities(),
}


def texts(error):
    """Everything an exception and the exceptions chained to it can show."""
    seen, found, pending = set(), [], [error]
    while pending:
        item = pending.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        found += [str(item), repr(item), repr(item.args), str(getattr(item, "message", ""))]
        pending += [item.__cause__, item.__context__]
    return "\n".join(found)


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_a_login_never_leaks(scenario, make, fake, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="")
    store = make(part_size=10)
    fake.hook = SCENARIOS[scenario]
    outcomes = 0
    for name, operation in OPERATIONS.items():
        try:
            operation(store)
        except StorageError as error:
            outcomes += 1
            shown = texts(error)
            for text in FORBIDDEN:
                assert text not in shown, (scenario, name, text)
            assert isinstance(error.message, str) and error.message
    assert outcomes > 0
    for text in FORBIDDEN:
        assert text not in caplog.text, (scenario, text)
    out, err = capsys.readouterr()
    assert not any(text in out + err for text in FORBIDDEN)
    shown = repr(store) + str(store.abilities)
    assert ACCESS not in shown and SECRET not in shown


def test_an_unusable_login_does_not_even_leak_through_the_probe_of_a_missing_bucket(fake, pauses, caplog):
    store = S3Storage(fake.endpoint, "no-such-bucket", ACCESS, SECRET, client=HttpClient(pause=pauses.append))
    for operation in OPERATIONS.values():
        try:
            operation(store)
        except StorageError as error:
            assert ACCESS not in texts(error) and SECRET not in texts(error)
    assert ACCESS not in caplog.text and SECRET not in caplog.text


def test_a_certificate_that_cannot_be_checked_is_a_plain_error(pauses, tmp_path):
    import shutil
    import socket
    import ssl
    import subprocess

    if shutil.which("openssl") is None:
        pytest.skip("openssl is needed to make a certificate for this test")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    made = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert),
         "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
        capture_output=True,
        check=False,
    )
    if made.returncode != 0:
        pytest.skip("openssl could not make a certificate")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]

    def serve():
        for _ in range(3):
            try:
                connection, _ = listener.accept()
                with context.wrap_socket(connection, server_side=True) as secure:
                    secure.recv(1024)
                    secure.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    store = S3Storage(f"https://127.0.0.1:{port}", "b", ACCESS, SECRET, client=HttpClient(pause=pauses.append))
    with pytest.raises(StorageError) as caught:
        store.stat("a.jpg")
    assert caught.value.code == "failed"
    assert caught.value.message == "The storage's certificate could not be checked."
    assert pauses == []  # not retried: waiting does not make a certificate valid
    assert texts(caught.value).count("127.0.0.1") == 0 and ACCESS not in texts(caught.value)
    trusted = S3Storage(
        f"https://127.0.0.1:{port}", "b", ACCESS, SECRET, client=HttpClient(pause=pauses.append, ca_file=str(cert))
    )
    assert trusted.stat("a.jpg").size == 0  # with the certificate trusted the answer comes through
    listener.close()


# MinIO, the real thing


@pytest.fixture
def real(minio_server):
    made = minio_server.storage()
    made.check_abilities()
    yield made
    made.close()


def unfinished(store, folder=""):
    answer = store._send("GET", None, query={"uploads": ""})  # MinIO lists by whole names only: filter here
    assert answer.status == 200
    root = ET.fromstring(answer.read())
    start = store._folder_start(folder)
    return [
        (child.find("{*}Key").text, child.find("{*}UploadId").text)
        for child in root
        if child.tag.endswith("Upload") and child.find("{*}Key").text.startswith(start)
    ]


class Dropping:
    """A source that gives ``after`` bytes and then fails as a lost connection would."""

    def __init__(self, data, after):
        self.data = data
        self.after = after
        self.position = 0

    def read(self, count=-1):
        if self.position >= self.after:
            raise Offline("The connection to the storage was lost.")
        stop = min(self.position + count, self.after, len(self.data))
        piece = self.data[self.position : stop]
        self.position = stop
        return piece


def test_minio_refuses_in_one_step_on_put_and_on_complete(real):
    assert real.abilities.refuses_existing_write is True
    assert real.abilities.refuses_changed_write is True
    assert real.abilities.real_folders is False
    path = "probe/x.bin"
    key = real._key(path)
    real._put(key, path, b"one", condition="absent")
    with pytest.raises(AlreadyThere):
        real._put(key, path, b"two", condition="absent")
    with pytest.raises(ChangedMeanwhile):
        real._put(key, path, b"two", condition="stamp", stamp=Stamp(3, "0" * 32))
    right = real._head(key, path).stamp
    real._put(key, path, b"three", condition="stamp", stamp=right)
    assert get(real, path) == b"three"
    with pytest.raises(ChangedMeanwhile):
        real._put(key, path, b"four", condition="stamp", stamp=right)
    for condition, stamp, kind in (("absent", None, AlreadyThere), ("stamp", Stamp(5, "0" * 32), ChangedMeanwhile)):
        with pytest.raises(kind):
            real._probe_complete(key, path, condition, stamp)
    assert get(real, path) == b"three"
    real._probe_complete(key, path, "stamp", real._head(key, path).stamp)
    assert get(real, path) == b"5"


def test_minio_a_wrong_secret_is_a_wrong_login_and_a_missing_bucket_is_not_found(minio_server):
    wrong = S3Storage(minio_server.endpoint, minio_server.bucket, minio_server.access_key, "x" * 20, prefix="p")
    for operation in (
        lambda: wrong.stat("a.jpg"),
        lambda: list(wrong.list("")),
        lambda: put(wrong, "a.jpg"),
        lambda: wrong.check_abilities(),
        lambda: get(wrong, "a.jpg"),
        lambda: wrong.delete("a.jpg"),
        lambda: wrong.abort_unfinished(),
    ):
        with pytest.raises(WrongLogin) as caught:
            operation()
        assert caught.value.message == "The storage refused the login."
        assert minio_server.secret_key not in texts(caught.value)
    unknown = S3Storage(minio_server.endpoint, minio_server.bucket, "nobody-" + "x" * 8, "y" * 20)
    with pytest.raises(WrongLogin):
        unknown.stat("a.jpg")
    nobucket = S3Storage(minio_server.endpoint, "no-such-bucket-here", minio_server.access_key, minio_server.secret_key)
    for operation in (
        lambda: nobucket.stat("a.jpg"),
        lambda: list(nobucket.list("")),
        lambda: put(nobucket, "a.jpg"),
        lambda: get(nobucket, "a.jpg"),
        lambda: nobucket.check_abilities(),
        lambda: nobucket.delete("a.jpg"),
    ):
        with pytest.raises(NotFound) as caught:
            operation()
        assert caught.value.message == "The bucket is not there."


def test_minio_an_upload_in_parts_comes_back_identical(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    store.check_abilities()
    data = os.urandom(12 * MIB)
    seen = []
    stamp = put(store, "big/photo.raw", data, progress=seen.append)
    assert stamp.size == len(data) and stamp.tag.endswith("-3")  # three parts
    assert stamp == store.stat("big/photo.raw").stamp
    assert get(store, "big/photo.raw") == data
    assert get(store, "big/photo.raw", start=5 * MIB - 3, end=5 * MIB + 7) == data[5 * MIB - 3 : 5 * MIB + 7]
    assert seen == sorted(seen) and seen[-1] == len(data) and len(seen) >= 3
    assert unfinished(store) == []
    assert [e.path for e in store.list("", recursive=True)] == ["big/photo.raw"]  # no marker, nothing left


def test_minio_an_upload_in_parts_honours_the_conditions(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    store.check_abilities()
    data = os.urandom(6 * MIB)
    put(store, "a.raw", data, only_if_absent=True)
    with pytest.raises(AlreadyThere):
        put(store, "a.raw", os.urandom(6 * MIB), only_if_absent=True)
    stamp = store.stat("a.raw").stamp
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.raw", os.urandom(6 * MIB), only_if_stamp=Stamp(stamp.size, "0" * 32))
    assert get(store, "a.raw") == data
    new = os.urandom(7 * MIB)
    put(store, "a.raw", new, only_if_stamp=stamp)
    assert get(store, "a.raw") == new
    assert unfinished(store) == []


def test_minio_a_dropped_upload_with_a_key_continues_and_the_result_is_exact(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    store.check_abilities()
    data = os.urandom(12 * MIB)
    with pytest.raises(Offline):
        store.write("big.raw", Dropping(data, 11 * MIB), len(data), resume_key="job-1")
    assert len(unfinished(store)) == 1
    assert store.stat("big.raw") is None and list(store.list("", recursive=True)) == []  # nothing visible
    marker = store._read_marker(store._marker_key("job-1", "big.raw", len(data)))
    assert marker["part_size"] == 5 * MIB
    offset = store.resume_offset("job-1", "big.raw", len(data))
    assert offset == 10 * MIB and offset % (5 * MIB) == 0
    assert store.resume_offset("job-2", "big.raw", len(data)) == 0
    source = io.BytesIO(data)
    source.seek(offset)
    stamp = store.write("big.raw", source, len(data), resume_key="job-1")
    assert stamp.size == len(data)
    assert get(store, "big.raw") == data
    assert unfinished(store) == []
    assert store._read_marker(store._marker_key("job-1", "big.raw", len(data))) is None
    assert store.resume_offset("job-1", "big.raw", len(data)) == 0


def test_minio_a_resume_when_every_part_is_already_there_only_completes(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    data = os.urandom(10 * MIB + 1)
    # the last byte fails: both full parts are stored and the third part (one byte) is not
    with pytest.raises(Offline):
        store.write("a.raw", Dropping(data, 10 * MIB), len(data), resume_key="k")
    assert store.resume_offset("k", "a.raw", len(data)) == 10 * MIB
    source = io.BytesIO(data)
    source.seek(10 * MIB)
    store.write("a.raw", source, len(data), resume_key="k")
    assert get(store, "a.raw") == data


def test_minio_without_a_key_nothing_unfinished_is_left_behind(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    data = os.urandom(12 * MIB)
    with pytest.raises(Offline):
        store.write("big.raw", Dropping(data, 11 * MIB), len(data))
    assert unfinished(store) == []
    assert store.stat("big.raw") is None
    with pytest.raises(StorageError):  # a source that ends early
        store.write("big.raw", io.BytesIO(data[: 7 * MIB]), len(data), resume_key="short")
    assert unfinished(store) == []
    assert store.resume_offset("short", "big.raw", len(data)) == 0


def test_minio_abort_unfinished_clears_them(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    data = os.urandom(8 * MIB)
    for path, key in (("a/one.raw", "k1"), ("a/b/two.raw", "k2"), ("c/three.raw", "k3")):
        with pytest.raises(Offline):
            store.write(path, Dropping(data, 6 * MIB), len(data), resume_key=key)
    assert len(unfinished(store)) == 3
    assert store.resume_offset("k1", "a/one.raw", len(data)) == 5 * MIB
    assert store.abort_unfinished("nothing") == 0
    assert store.abort_unfinished("a") == 2
    assert len(unfinished(store)) == 1
    assert store.resume_offset("k1", "a/one.raw", len(data)) == 0
    assert store.resume_offset("k3", "c/three.raw", len(data)) == 5 * MIB
    assert store._read_marker(store._marker_key("k1", "a/one.raw", len(data))) is None
    assert store._read_marker(store._marker_key("k3", "c/three.raw", len(data))) is not None
    assert store.abort_unfinished() == 1
    assert unfinished(store) == []
    assert store._read_marker(store._marker_key("k3", "c/three.raw", len(data))) is None
    assert store.abort_unfinished() == 0


def test_minio_abort_unfinished_does_not_touch_another_library_in_the_bucket(minio_server):
    mine = minio_server.storage(part_size=5 * MIB)
    other = minio_server.storage(part_size=5 * MIB)
    data = os.urandom(7 * MIB)
    for store in (mine, other):
        with pytest.raises(Offline):
            store.write("a.raw", Dropping(data, 6 * MIB), len(data), resume_key="k")
    assert mine.abort_unfinished() == 1
    assert len(unfinished(other)) == 1
    assert other.resume_offset("k", "a.raw", len(data)) == 5 * MIB


TRICKY = [
    "a b.jpg",
    "Διακοπές 2024/Ηλιοβασίλεμα στη Σαντορίνη.jpg",
    "plus+sign.jpg",
    "amp&ersand.jpg",
    "it's.jpg",
    "paren(1).jpg",
    "100%.jpg",
    "pct%20encoded%2Fslash.jpg",
    "q?x=1#frag.jpg",
    "semi;colon,comma=eq@at$dollar!bang*star.jpg",
    "[brackets]{braces}.jpg",
    "<tag> \"quoted\".jpg",
    "tilde~dot._dash-.jpg",
    "café ☃ 日本.jpg",
    "deep/er/and deeper/ü ö.jpg",
]


@pytest.mark.parametrize("name", TRICKY)
def test_minio_names_with_special_characters_round_trip(real, name):
    data = name.encode() * 3
    stamp = put(real, name, data)
    assert real.stat(name).stamp == stamp
    assert get(real, name) == data
    assert get(real, name, start=1, end=4) == data[1:4]
    assert name in {e.path for e in real.list("", recursive=True)}
    folder = name.rsplit("/", 1)[0] if "/" in name else ""
    assert name in {e.path for e in real.list(folder)}
    copied = real.copy(name, name + ".copy")
    assert copied == real.stat(name + ".copy").stamp and copied.size == stamp.size
    assert get(real, name + ".copy") == data
    real.move(name + ".copy", name + ".moved")
    assert real.stat(name + ".copy") is None
    assert get(real, name + ".moved") == data
    with pytest.raises(AlreadyThere):
        real.copy(name, name + ".moved")
    with pytest.raises(AlreadyThere):
        real.move(name, name + ".moved")
    assert real.delete(name + ".moved") is True
    assert real.delete(name) is True
    assert real.stat(name) is None
    assert real.delete(name) is False
    assert sorted(e.path for e in real.list("", recursive=True)) == []


def test_minio_move_leaves_the_file_under_the_new_name_only(real):
    data = os.urandom(CHUNK + 5)
    put(real, "from/a.bin", data)
    before = real.stat("from/a.bin").stamp
    real.move("from/a.bin", "to/b.bin")
    assert real.stat("from/a.bin") is None
    assert [e.path for e in real.list("", recursive=True)] == ["to/b.bin"]
    assert get(real, "to/b.bin") == data
    assert real.stat("to/b.bin").stamp.size == before.size  # multipart completion can change the tag
    with pytest.raises(NotFound):
        real.move("from/a.bin", "to/c.bin")
    assert real.stat("to/c.bin") is None
    put(real, "to/c.bin", b"other")
    with pytest.raises(AlreadyThere):
        real.move("to/b.bin", "to/c.bin")
    assert get(real, "to/c.bin") == b"other" and get(real, "to/b.bin") == data
    real.move("to/b.bin", "to/c.bin", overwrite=True)
    assert real.stat("to/b.bin") is None and get(real, "to/c.bin") == data


def test_minio_a_copy_in_parts_is_identical_and_refuses_a_taken_name(real):
    data = os.urandom(12 * MIB)
    real.part_size = 16 * MIB
    put(real, "src.raw", data)
    real.copy_limit = 6 * MIB
    real.copy_part_size = 5 * MIB
    stamp = real.copy("src.raw", "dst.raw")
    assert stamp.size == len(data) and stamp.tag.endswith("-3")
    assert get(real, "dst.raw") == data
    with pytest.raises(AlreadyThere):
        real.copy("src.raw", "dst.raw")
    real.copy("src.raw", "dst.raw", overwrite=True)
    real.move("dst.raw", "moved.raw")
    assert get(real, "moved.raw") == data and real.stat("dst.raw") is None
    assert unfinished(real) == []


def test_minio_a_copy_of_a_taken_name_leaves_it_untouched_even_when_raced(real):
    put(real, "a.bin", b"source")
    put(real, "b.bin", b"target")
    barrier = threading.Barrier(2)
    outcomes = []

    def work(name):
        barrier.wait()
        try:
            real.copy(name, "c.bin")
            outcomes.append(name)
        except AlreadyThere:
            outcomes.append("refused")

    threads = [threading.Thread(target=work, args=(name,)) for name in ("a.bin", "b.bin")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(outcomes) == 2 and outcomes.count("refused") == 1
    winner = next(name for name in outcomes if name != "refused")
    assert get(real, "c.bin") == get(real, winner)
    with pytest.raises(AlreadyThere):
        real.copy("a.bin", "b.bin")
    assert get(real, "b.bin") == b"target"


def test_minio_an_empty_and_a_one_byte_file_and_the_edges_of_the_part_size(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    for size in (0, 1, 5 * MIB - 1, 5 * MIB, 5 * MIB + 1, 10 * MIB):
        data = os.urandom(size)
        put(store, f"e/{size}.bin", data)
        assert get(store, f"e/{size}.bin") == data
        assert store.stat(f"e/{size}.bin").size == size
    assert unfinished(store) == []


def test_minio_listing_2500_objects_follows_the_pages(real):
    names = [f"bulk/{n:05d}.txt" for n in range(2500)]

    def one(name):
        return put(real, name, name.encode())

    with ThreadPoolExecutor(16) as pool:
        stamps = list(pool.map(one, names))
    assert len(stamps) == 2500
    put(real, "bulk/sub/x.txt")
    put(real, "top.txt")
    found = list(real.list("bulk", recursive=True))
    assert sorted(e.path for e in found) == sorted(names + ["bulk/sub/x.txt"])
    assert len({e.path for e in found}) == len(found)
    one_level = list(real.list("bulk"))
    assert len(one_level) == 2501
    assert {e.path for e in one_level if e.is_dir} == {"bulk/sub"}
    assert all(e.size == len(e.path.encode()) for e in found if e.path in set(names))
    assert len(list(real.list("", recursive=True))) == 2502
    assert {e.path for e in real.list("")} == {"bulk", "top.txt"}


def test_minio_prefixes_do_not_see_each_other(minio_server):
    one = minio_server.storage(prefix="same")
    two = minio_server.storage(prefix="same2")
    three = minio_server.storage(prefix="same/inner")
    put(one, "a.txt")
    put(two, "b.txt")
    put(three, "c.txt")
    assert {e.path for e in one.list("", recursive=True)} == {"a.txt", "inner/c.txt"}
    assert {e.path for e in two.list("", recursive=True)} == {"b.txt"}
    assert {e.path for e in three.list("", recursive=True)} == {"c.txt"}
    assert one.stat("b.txt") is None and two.stat("a.txt") is None
    assert one.remove_folder("inner") is False and three.remove_folder("") is False


def test_minio_check_abilities_cleans_up_after_itself(minio_server):
    store = minio_server.storage()
    store.check_abilities()
    store.check_abilities()
    assert list(store.list("", recursive=True)) == []
    raw = store._send("GET", None, query={"list-type": "2", "prefix": store._folder_start("")})
    assert b"<Key>" not in raw.read()
    assert unfinished(store) == []


def test_minio_folder_placeholders_made_by_other_tools_are_not_files(real):
    real._put(real._key("photos/"), "photos/", b"")
    put(real, "photos/a.jpg")
    assert [e.path for e in real.list("", recursive=True)] == ["photos/a.jpg"]
    assert {e.path: e.is_dir for e in real.list("")} == {"photos": True}
    assert [e.path for e in real.list("photos")] == ["photos/a.jpg"]


def test_minio_reading_ranges_and_missing_files(real):
    put(real, "a.bin", b"0123456789")
    assert get(real, "a.bin", start=10) == b""
    assert get(real, "a.bin", start=1000, end=2000) == b""
    assert get(real, "a.bin", start=8, end=1000) == b"89"
    with pytest.raises(NotFound):
        get(real, "nope.bin")
    with pytest.raises(NotFound):
        get(real, "nope.bin", start=3)
    put(real, "empty.bin", b"")
    assert get(real, "empty.bin") == b"" and get(real, "empty.bin", start=0, end=5) == b""


def test_minio_a_login_never_leaks_from_a_real_server(minio_server, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    secrets = (minio_server.secret_key, "Signature=", "Authorization")
    cases = [
        S3Storage(minio_server.endpoint, minio_server.bucket, minio_server.access_key, "w" * 20),
        S3Storage(minio_server.endpoint, "missing-bucket-xx", minio_server.access_key, minio_server.secret_key),
        S3Storage("http://127.0.0.1:1", minio_server.bucket, minio_server.access_key, minio_server.secret_key,
                  client=HttpClient(pause=lambda seconds: None, connect_timeout=2)),
    ]
    for store in cases:
        for operation in OPERATIONS.values():
            try:
                operation(store)
            except StorageError as error:
                shown = texts(error)
                assert not any(s in shown for s in secrets + (minio_server.access_key,))
    assert not any(s in caplog.text for s in secrets + (minio_server.access_key,))
    out, err = capsys.readouterr()
    assert not any(s in out + err for s in secrets)


def test_minio_the_thread_test_with_big_files_has_one_winner(minio_server):
    store = minio_server.storage(part_size=5 * MIB)
    store.check_abilities()
    assert store.abilities.refuses_existing_write
    contents = [bytes([n]) * (5 * MIB + 100 + n) for n in range(6)]  # all in parts
    barrier = threading.Barrier(6)
    outcomes = [None] * 6

    def work(n):
        barrier.wait()
        try:
            outcomes[n] = put(store, "race/new.bin", contents[n], only_if_absent=True)
        except StorageError as error:
            outcomes[n] = error

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [n for n, o in enumerate(outcomes) if isinstance(o, Stamp)]
    assert len(winners) == 1, outcomes
    assert all(isinstance(o, AlreadyThere) for o in outcomes if not isinstance(o, Stamp)), outcomes
    assert get(store, "race/new.bin") == contents[winners[0]]
    assert unfinished(store) == []


def test_minio_a_conditional_replace_by_stamp_has_one_winner(minio_server):
    store = minio_server.storage()
    store.check_abilities()
    assert store.abilities.refuses_changed_write
    put(store, "doc.txt", b"base")
    stamp = store.stat("doc.txt").stamp
    barrier = threading.Barrier(6)
    outcomes = [None] * 6

    def work(n):
        barrier.wait()
        try:
            outcomes[n] = put(store, "doc.txt", f"writer {n}".encode(), only_if_stamp=stamp)
        except StorageError as error:
            outcomes[n] = error

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [n for n, o in enumerate(outcomes) if isinstance(o, Stamp)]
    assert len(winners) == 1, outcomes
    assert all(isinstance(o, ChangedMeanwhile) for o in outcomes if not isinstance(o, Stamp)), outcomes
    assert get(store, "doc.txt") == f"writer {winners[0]}".encode()


def test_module_constants_are_sane():
    assert s3_module.MIN_PART == 5 * MIB
    assert s3_module.UPLOADS_FOLDER == ".fotothiki-storage/staging/uploads"
