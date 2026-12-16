"""WebDAV backend tests: a scripted fake server for what a real one cannot be made to do (every error answer,
odd paths in answers, a server that ignores Range or Overwrite, cut connections), the invariant that a login never
leaks, and Apache ``mod_dav`` (in Docker) for the real thing."""

import base64
import hashlib
import io
import logging
import re
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

import pytest
from storage_servers import webdav_server  # noqa: F401  (a session fixture)

from fotothiki.core.storage import webdav as webdav_module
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
from fotothiki.core.storage.folder import PART_SUFFIX
from fotothiki.core.storage.web import HttpClient
from fotothiki.core.storage.webdav import STAGING_FOLDER, WebDavStorage

USER = "anna-" + "marker-do-not-leak"
PASSWORD = "P4SSW0RD-" + "marker-do-not-leak"
TOKEN = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
ECHO_MARKER = "SERVER-TEXT-" + "marker-do-not-show"
BASE = "/dav/lib"


def put(store, path, data=b"data", **kwargs):
    return store.write(path, io.BytesIO(data), len(data), **kwargs)


def get(store, path, **kwargs):
    return b"".join(store.read(path, **kwargs))


def names(store, folder="", recursive=False):
    return sorted(e.path for e in store.list(folder, recursive=recursive))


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


# A scripted WebDAV server


@dataclass
class Reply:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    drop_after: int | None = None  # send only this many body bytes (the head still says the full length), then close
    close: bool = False  # close the connection without answering at all


@dataclass
class Req:
    method: str
    raw_path: str  # as sent, still encoded
    path: str  # decoded and relative to the library ("" is the library's folder)
    headers: dict[str, str]  # names in lower case
    body: bytes


@dataclass
class Node:
    data: bytes
    version: int
    weak: bool = False


def _lower_hex(text: str) -> str:
    return re.sub(r"%[0-9A-F]{2}", lambda m: m.group().lower(), text)


class MiniDav:
    """A small in-memory WebDAV server below ``/dav/lib`` with knobs for the ways real ones differ."""

    def __init__(self, *, user: str = USER, password: str = PASSWORD):
        self.token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.files: dict[str, Node] = {}
        self.dirs: set[str] = {""}
        self.log: list[Req] = []
        self.hook: Callable[[Req], Reply | None] | None = None
        self.href_style = "path"  # path, absolute, lower, minimal, noslash, plus
        self.extra_hrefs: list[str] = []  # hrefs added to every Depth 1 answer (a server that says too much)
        self.skip_self = False  # leave the folder itself out of a Depth 1 answer
        self.ignore_range = False
        self.ignore_overwrite = False  # MOVE and COPY with Overwrite: F replace anyway
        self.race_gap = 0.0  # seconds between "is it there" and the rename of a MOVE (a check that can be beaten)
        self.etags = True
        self.honour_if = True
        self.weak_if_fails = False  # a server that never matches an If header against a weak ETag
        self.weak_after_write = False  # every stored file has a weak ETag (as Apache gives a file just changed)
        self.truncate_put = False  # keep half of every PUT and say it went well
        self.drop_put_after: int | None = None  # read this many bytes of a PUT body, then close the connection
        self.keep_partial = False  # a dropped PUT leaves what arrived
        self.fail_deletes = False  # DELETE answers 500
        self.connections = 0
        self.counter = 0
        self.lock = threading.RLock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                with fake.lock:
                    fake.connections += 1

            def log_message(self, *args):
                pass

            def _go(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.path
                method = self.command
                headers = {k.lower(): v for k, v in self.headers.items()}
                body = b""
                if method == "PUT" and fake.drop_put_after is not None and length:
                    body = self.rfile.read(min(length, fake.drop_put_after))
                    req = fake._request(method, raw, headers, body)
                    with fake.lock:
                        fake.log.append(req)
                        if fake.keep_partial and fake._parent_ok(req.path):
                            fake._store(req.path, body)
                    self.close_connection = True
                    self.connection.close()
                    return
                if length:
                    body = self.rfile.read(length)
                req = fake._request(method, raw, headers, body)
                with fake.lock:
                    fake.log.append(req)
                reply = fake.handle(req)
                self._send(req, reply)

            def _send(self, req, reply):
                if reply.close:
                    self.close_connection = True
                    self.connection.close()
                    return
                self.send_response_only(reply.status)
                heads = dict(reply.headers)
                heads["Content-Length"] = str(len(reply.body))
                for name, value in heads.items():
                    self.send_header(name, value)
                self.end_headers()
                body = reply.body
                if reply.drop_after is not None:
                    body = body[: reply.drop_after]
                self.wfile.write(body)
                self.wfile.flush()
                if reply.drop_after is not None:
                    self.close_connection = True
                    self.connection.close()

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = _go
            do_PROPFIND = do_MKCOL = do_MOVE = do_COPY = do_OPTIONS = _go

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):  # a test that cuts connections is no news
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = self.origin + BASE
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # Helpers

    def _request(self, method, raw, headers, body) -> Req:
        decoded = urllib.parse.unquote(raw.partition("?")[0])
        rel = decoded[len(BASE) :].strip("/") if decoded.startswith(BASE) else "\x00" + decoded
        return Req(method, raw, rel, headers, body)

    def count(self, method: str) -> int:
        return sum(1 for r in self.log if r.method == method)

    def of(self, method: str) -> list[Req]:
        return [r for r in self.log if r.method == method]

    def _parent_ok(self, rel: str) -> bool:
        return ("/".join(rel.split("/")[:-1])) in self.dirs

    def _etag(self, rel: str) -> str:
        node = self.files[rel]
        inner = f"{hashlib.md5(node.data, usedforsecurity=False).hexdigest()[:10]}-{node.version}"
        return f'W/"{inner}"' if node.weak else f'"{inner}"'

    def _store(self, rel: str, data: bytes) -> None:
        self.counter += 1
        self.files[rel] = Node(data, self.counter, weak=self.weak_after_write)

    def _exists(self, rel: str) -> bool:
        return rel in self.files or rel in self.dirs

    def seed(self, rel: str, data: bytes = b"data") -> None:
        """A file (and the folders on its way) as if it had always been there."""
        parts = rel.split("/")
        for i in range(1, len(parts)):
            self.dirs.add("/".join(parts[:i]))
        self._store(rel, data)

    def _href(self, rel: str, is_dir: bool) -> str:
        quoted = urllib.parse.quote(rel, safe="/-_.~")
        style = self.href_style
        if style == "minimal":
            quoted = urllib.parse.quote(rel, safe="/-_.~+&'(),:@=;$!*")
        elif style == "lower":
            quoted = _lower_hex(quoted)
        path = BASE + ("/" + quoted if quoted else "")
        if is_dir and style != "noslash":
            path += "/"
        if style == "absolute":
            return self.origin + path
        return path

    def _prop(self, rel: str, is_dir: bool) -> str:
        if is_dir:
            body = "<d:resourcetype><d:collection/></d:resourcetype>"
            body += f"<d:getlastmodified>{formatdate(1_700_000_000, usegmt=True)}</d:getlastmodified>"
        else:
            node = self.files[rel]
            body = f"<d:getcontentlength>{len(node.data)}</d:getcontentlength><d:resourcetype/>"
            body += f"<d:getlastmodified>{formatdate(1_700_000_000 + node.version, usegmt=True)}</d:getlastmodified>"
            if self.etags:
                body += f"<d:getetag>{escape(self._etag(rel))}</d:getetag>"
        return (
            f"<d:response><d:href>{escape(self._href(rel, is_dir))}</d:href><d:propstat><d:prop>{body}</d:prop>"
            f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        )

    def _multistatus(self, items: list[str]) -> Reply:
        body = '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">' + "".join(items) + "</d:multistatus>"
        return Reply(207, {"Content-Type": "application/xml"}, body.encode())

    # Answering

    def handle(self, req: Req) -> Reply:
        if self.hook is not None:
            custom = self.hook(req)
            if custom is not None:
                return custom
        if req.headers.get("authorization") != f"Basic {self.token}":
            return Reply(401, {"WWW-Authenticate": 'Basic realm="test"'})
        if req.path.startswith("\x00"):
            return Reply(404)
        method = req.method
        with self.lock:
            if method == "PROPFIND":
                return self._propfind(req)
            if method == "GET":
                return self._get(req)
            if method == "PUT":
                return self._put(req)
            if method == "MKCOL":
                return self._mkcol(req)
            if method == "DELETE":
                return self._delete(req)
            if method in ("MOVE", "COPY"):
                return self._move_copy(req)
        return Reply(405)

    def _propfind(self, req: Req) -> Reply:
        depth = req.headers.get("depth", "infinity")
        if depth not in ("0", "1"):
            return Reply(403)
        rel = req.path
        if rel in self.dirs:
            items = [] if self.skip_self else [self._prop(rel, True)]
            if depth == "1":
                prefix = rel + "/" if rel else ""
                for name in sorted(self.dirs):
                    if name and name.startswith(prefix) and "/" not in name[len(prefix) :]:
                        items.append(self._prop(name, True))
                for name in sorted(self.files):
                    if name.startswith(prefix) and "/" not in name[len(prefix) :]:
                        items.append(self._prop(name, False))
                for href in self.extra_hrefs:
                    items.append(
                        "<d:response><d:href>" + escape(href) + "</d:href><d:propstat><d:prop>"
                        "<d:getcontentlength>3</d:getcontentlength><d:resourcetype/></d:prop>"
                        "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                    )
            return self._multistatus(items)
        if rel in self.files:
            return self._multistatus([self._prop(rel, False)])
        return Reply(404)

    def _get(self, req: Req) -> Reply:
        rel = req.path
        if rel in self.dirs:
            return Reply(403)
        node = self.files.get(rel)
        if node is None:
            return Reply(404)
        data = node.data
        headers = {"Content-Type": "application/octet-stream"}
        if self.etags:
            headers["ETag"] = self._etag(rel)
        wanted = req.headers.get("range")
        if wanted and not self.ignore_range:
            found = re.match(r"bytes=(\d+)-(\d*)$", wanted)
            start = int(found.group(1))
            stop = int(found.group(2)) + 1 if found.group(2) else len(data)
            if start >= len(data):
                return Reply(416)
            stop = min(stop, len(data))
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{len(data)}"
            return Reply(206, headers, data[start:stop])
        return Reply(200, headers, data)

    def _put(self, req: Req) -> Reply:
        rel = req.path
        if rel in self.dirs:
            return Reply(405)
        if not self._parent_ok(rel):
            return Reply(409)
        data = req.body
        if self.truncate_put:
            data = data[: len(data) // 2]
        existed = rel in self.files
        self._store(rel, data)
        return Reply(204 if existed else 201)

    def _mkcol(self, req: Req) -> Reply:
        rel = req.path
        if self._exists(rel):
            return Reply(405)
        if not self._parent_ok(rel) or "/".join(rel.split("/")[:-1]) in self.files:
            return Reply(409)
        self.dirs.add(rel)
        return Reply(201)

    def _delete(self, req: Req) -> Reply:
        rel = req.path
        if self.fail_deletes:
            return Reply(500)
        if rel in self.files and not self._if_ok(req, rel):
            return Reply(412)
        if rel in self.files:
            del self.files[rel]
            return Reply(204)
        if rel in self.dirs and rel:
            for name in [n for n in self.files if n.startswith(rel + "/")]:
                del self.files[name]
            for name in [n for n in self.dirs if n == rel or n.startswith(rel + "/")]:
                self.dirs.discard(name)
            return Reply(204)
        return Reply(404)

    def _destination(self, req: Req) -> str | None:
        raw = req.headers.get("destination", "")
        decoded = urllib.parse.unquote(urllib.parse.urlsplit(raw).path)
        return decoded[len(BASE) :].strip("/") if decoded.startswith(BASE) else None

    def _if_ok(self, req: Req, dst: str) -> bool:
        header = req.headers.get("if")
        if not header or not self.honour_if:
            return True
        found = re.match(r'<([^>]*)>\s*\(\["([^"]*)"\]\)$', header)
        if not found:
            return False
        decoded = urllib.parse.unquote(urllib.parse.urlsplit(found.group(1)).path)
        target = decoded[len(BASE) :].strip("/") if decoded.startswith(BASE) else None
        if target is None or target not in self.files:
            return False
        node = self.files[target]
        if node.weak and self.weak_if_fails:
            return False
        return self._etag(target).replace("W/", "").strip('"') == found.group(2)

    def _move_copy(self, req: Req) -> Reply:
        src, dst = req.path, self._destination(req)
        if dst is None:
            return Reply(400)
        if src not in self.files and src not in self.dirs:
            return Reply(404)
        if src == dst:
            return Reply(403)
        if not self._parent_ok(dst):
            return Reply(409)
        overwrite = req.headers.get("overwrite", "T") == "T"
        if not self._if_ok(req, dst):
            return Reply(412)
        taken = self._exists(dst)
        if taken and not overwrite and not self.ignore_overwrite:
            return Reply(412)
        if self.race_gap and not taken:
            self.lock.release()
            try:
                time.sleep(self.race_gap)
            finally:
                self.lock.acquire()
        if dst in self.dirs:
            self._delete(Req("DELETE", "", dst, {}, b""))
        elif dst in self.files:
            del self.files[dst]
        if src in self.dirs:
            return Reply(501)
        node = self.files[src]
        self.counter += 1
        self.files[dst] = Node(node.data, node.version if req.method == "MOVE" else self.counter, node.weak)
        if req.method == "MOVE":
            del self.files[src]
        return Reply(204 if taken else 201)


@pytest.fixture
def pauses():
    return []


@pytest.fixture
def fake():
    server = MiniDav()
    yield server
    server.stop()


@pytest.fixture
def make(fake, pauses):
    clients = []

    def build(**kwargs):
        client = HttpClient(pause=pauses.append)
        clients.append(client)
        store = WebDavStorage(fake.url, USER, PASSWORD, allow_plain_http=True, client=client, **kwargs)
        store._pause = lambda seconds: None
        return store

    yield build
    for client in clients:
        client.close()


@pytest.fixture
def store(make):
    return make()


@pytest.fixture
def checked(make):
    made = make()
    made.check_abilities()
    return made


def staged(fake):
    return sorted(n for n in fake.files if n.startswith(STAGING_FOLDER))


# Addresses


def test_paths_are_percent_encoded_one_part_at_a_time(fake, store):
    name = "Διακοπές 2024/a b+c&d'e(f)%g#h?i.jpg"
    put(store, name, b"x")
    assert fake.files[name].data == b"x"
    expected = "/".join(urllib.parse.quote(p, safe="-_.~") for p in name.split("/"))
    destination = fake.of("MOVE")[0].headers["destination"]
    assert destination == f"{fake.origin}{BASE}/{expected}"
    for needle in ("%20", "%2B", "%26", "%27", "%28", "%25", "%23", "%3F"):
        assert needle in destination
    for raw in ("+", "#", "?", " ", "'", "&", "("):
        assert raw not in destination.split(BASE + "/", 1)[1]
    assert get(store, name) == b"x"
    assert store.stat(name).size == 1
    seen = [r.raw_path for r in fake.log if r.method in ("GET", "PROPFIND") and r.path == name]
    assert seen and all(raw == f"{BASE}/{expected}" for raw in seen)


def test_destination_headers_are_absolute_encoded_urls(fake, store):
    put(store, "a b.jpg", b"1")
    store.move("a b.jpg", "x y/c+d.jpg")
    moves = [r for r in fake.of("MOVE") if r.path == "a b.jpg"]
    assert moves[0].headers["destination"] == f"{fake.origin}{BASE}/x%20y/c%2Bd.jpg"
    assert moves[0].headers["overwrite"] == "F"


def test_the_base_address_is_normalised_and_the_library_folder_may_have_odd_characters(fake, pauses):
    fake.dirs.add("")
    other = MiniDav()
    try:
        store = WebDavStorage(other.origin + "/dav/lib/", USER, PASSWORD, allow_plain_http=True, client=HttpClient(pause=pauses.append))
        assert store.stat("") is not None
        assert store._url("a b") == other.origin + "/dav/lib/a%20b"
        spaced = WebDavStorage(other.origin + "/My Photos/été", USER, PASSWORD, allow_plain_http=True)
        assert spaced._url("x") == other.origin + "/My%20Photos/%C3%A9t%C3%A9/x"
        encoded = WebDavStorage(other.origin + "/My%20Photos/%C3%A9t%C3%A9", USER, PASSWORD, allow_plain_http=True)
        assert encoded._url("x") == spaced._url("x")
    finally:
        other.stop()


@pytest.mark.parametrize(
    "url",
    ["ftp://host/x", "host/x", "http:///x", "http://anna:secret@host/x", "http://anna@host/x", ""],
)
def test_a_bad_address_is_a_value_error_that_does_not_repeat_it(url):
    with pytest.raises(ValueError) as caught:
        WebDavStorage(url, "u", "p", allow_plain_http=True)
    assert "secret" not in str(caught.value) and "anna" not in str(caught.value)


def test_a_user_name_with_a_colon_is_refused():
    with pytest.raises(ValueError):
        WebDavStorage("http://127.0.0.1/x", "a:b", "p", allow_plain_http=True)


def test_every_request_carries_the_login_and_depth_is_never_infinity(fake, checked):
    put(checked, "a/b.jpg")
    checked.stat("a/b.jpg")
    list(checked.list("", recursive=True))
    get(checked, "a/b.jpg")
    checked.copy("a/b.jpg", "c.jpg")
    checked.move("c.jpg", "d.jpg")
    checked.delete("d.jpg")
    checked.remove_folder("a")
    assert fake.log
    assert all(r.headers.get("authorization") == f"Basic {TOKEN}" for r in fake.log)
    depths = {r.headers.get("depth") for r in fake.of("PROPFIND")}
    assert depths <= {"0", "1"} and depths == {"0", "1"}


def test_repr_and_abilities_do_not_show_the_login(store):
    shown = repr(store) + str(store) + str(store.abilities)
    assert USER not in shown and PASSWORD not in shown and TOKEN not in shown and "127.0.0.1" not in shown
    assert not any(TOKEN in str(v) or PASSWORD in str(v) for k, v in vars(store).items() if k != "_auth")


# stat and list


def test_stat_gives_size_and_tag_without_quotes_and_without_a_weak_mark(fake, store):
    fake.seed("a.jpg", b"hello")
    fake.files["a.jpg"].weak = True
    entry = store.stat("a.jpg")
    inner = fake._etag("a.jpg").replace("W/", "").strip('"')
    assert entry.stamp == Stamp(5, inner)
    assert entry.size == 5 and not entry.is_dir
    assert entry.modified == 1_700_000_000 + fake.files["a.jpg"].version
    fake.files["a.jpg"].weak = False
    assert store.stat("a.jpg").stamp == Stamp(5, inner)


def test_stat_of_a_folder_the_top_folder_and_a_missing_name(fake, store):
    fake.seed("a/b.jpg")
    assert store.stat("a").is_dir and store.stat("a").stamp is None
    assert store.stat("").is_dir
    assert store.stat("nothing") is None
    assert store.stat("a/b.jpg/inside") is None
    with pytest.raises(BadPath):
        store.stat(f"x{PART_SUFFIX}")


def test_without_etags_the_tag_is_the_last_modified_text(fake, store):
    fake.etags = False
    fake.seed("a.jpg", b"abc")
    entry = store.stat("a.jpg")
    assert entry.stamp.tag == formatdate(1_700_000_000 + fake.files["a.jpg"].version, usegmt=True)
    assert entry.stamp.size == 3


def test_a_file_without_a_size_is_an_error_not_a_zero(fake, store):
    def hook(req):
        if req.method == "PROPFIND":
            return fake._multistatus([
                f"<d:response><d:href>{BASE}/a.jpg</d:href><d:propstat><d:prop><d:resourcetype/></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            ])
        return None

    fake.hook = hook
    with pytest.raises(StorageError):
        store.stat("a.jpg")


@pytest.mark.parametrize("style", ["path", "absolute", "lower", "minimal", "noslash"])
def test_hrefs_in_any_style_map_back_to_the_same_paths(fake, store, style):
    fake.href_style = style
    for name in (
        "Διακοπές 2024/Ηλιοβασίλεμα.jpg",
        "plain/a b.jpg",
        "plain/a+b.jpg",
        "plain/a&b'c(d)%e#f.jpg",
        "top.jpg",
    ):
        fake.seed(name)
    found = names(store, "", recursive=True)
    assert found == sorted(
        ["Διακοπές 2024", "Διακοπές 2024/Ηλιοβασίλεμα.jpg", "plain", "plain/a b.jpg", "plain/a+b.jpg",
         "plain/a&b'c(d)%e#f.jpg", "top.jpg"]
    )
    assert names(store, "plain") == ["plain/a b.jpg", "plain/a&b'c(d)%e#f.jpg", "plain/a+b.jpg"]
    assert {e.path: e.is_dir for e in store.list("")}["plain"] is True
    assert store.stat("plain/a+b.jpg").size == 4 and store.stat("plain/a b.jpg").size == 4


def test_a_literal_plus_in_an_href_stays_a_plus_and_a_space_is_not_a_plus(fake, store):
    fake.seed("a+b.jpg", b"plus")
    fake.seed("a b.jpg", b"space")
    fake.href_style = "minimal"  # leaves + raw, encodes the space
    assert names(store) == ["a b.jpg", "a+b.jpg"]
    assert get(store, "a+b.jpg") == b"plus" and get(store, "a b.jpg") == b"space"


def test_names_are_nfc_whatever_the_server_sends(fake, store):
    decomposed = "café.jpg"
    composed = "café.jpg"
    fake.files[decomposed] = Node(b"x", 1)
    assert names(store) == [composed]


def test_hrefs_outside_the_library_are_dropped(fake, store):
    fake.seed("mine.jpg")
    fake.extra_hrefs = [
        "/dav/other/secret.jpg",
        "/dav/libx/sibling.jpg",  # a folder that only starts with the library's name
        "/dav/lib/../escape.jpg",
        "/dav/lib/a/../../escape2.jpg",
        "/dav/lib/%2e%2e/escape3.jpg",
        "/dav",
        "/",
        "/dav/lib//double.jpg",
        "/dav/lib/back\\slash.jpg",
        "/dav/lib/nul%00.jpg",
    ]
    found = names(store)
    assert "mine.jpg" in found
    for bad in ("secret.jpg", "sibling.jpg", "escape.jpg", "escape2.jpg", "escape3.jpg", "double.jpg"):
        assert not any(bad in path for path in found), found
    assert not any(".." in path or path.startswith("/") or "\\" in path or "\x00" in path for path in found)


def test_only_the_path_of_an_href_counts_not_its_host(fake, store):
    fake.seed("mine.jpg")
    fake.extra_hrefs = ["https://proxy.example:8443/dav/lib/via-proxy.jpg", "https://proxy.example/other/x.jpg"]
    assert names(store) == ["mine.jpg", "via-proxy.jpg"]


def test_only_direct_children_are_taken_from_a_depth_one_answer(fake, store):
    fake.seed("a.jpg")
    fake.extra_hrefs = [f"{BASE}/deeper/than/one.jpg", f"{BASE}/a.jpg/"]
    assert names(store) == ["a.jpg"]


def test_an_answer_that_does_not_hold_the_folder_itself_is_not_about_our_address(fake, store):
    fake.seed("a.jpg")
    fake.skip_self = True
    with pytest.raises(StorageError):
        names(store)


def test_a_listing_never_shows_unfinished_files_but_the_folder_check_sees_them(fake, store):
    fake.seed(f"a/x{PART_SUFFIX}")
    fake.seed("a/y.jpg")
    assert names(store, "a") == ["a/y.jpg"]
    assert names(store, "", recursive=True) == ["a", "a/y.jpg"]
    assert store.remove_folder("a") is False  # an unfinished file is still something in it


@pytest.mark.parametrize(
    "href",
    [
        f"{BASE}/a/back\\slash.jpg",  # a name this app cannot use, so its listings leave it out
        f"{BASE}/a/nul%00.jpg",
        f"{BASE}/a/sub/deeper.jpg",
        "/dav/other/elsewhere.jpg",  # the server says more than it was asked: not understood, so not trusted
    ],
)
def test_a_folder_is_not_removed_when_the_server_names_anything_else_in_its_answer(fake, store, href):
    """A ``DELETE`` of a folder takes everything in it along, also what a listing does not show."""
    fake.dirs.add("a")
    assert names(store, "a") == []
    fake.extra_hrefs = [href]
    assert names(store, "a") == []  # the listing still leaves it out
    assert store.remove_folder("a") is False
    assert fake.count("DELETE") == 0 and "a" in fake.dirs
    fake.extra_hrefs = []
    assert store.remove_folder("a") is True and "a" not in fake.dirs


def test_a_missing_folder_or_a_file_lists_nothing(fake, store):
    fake.seed("a.jpg")
    assert names(store, "nothing") == []
    assert names(store, "a.jpg") == []
    assert names(store, "no/such", recursive=True) == []


def test_a_very_deep_tree_is_walked_without_recursion(fake, store):
    path = ""
    for number in range(400):
        path = f"{path}/d{number}" if path else "d0"
        fake.dirs.add(path)
    fake.seed(path + "/bottom.jpg")
    found = list(store.list("", recursive=True))
    assert len(found) == 401 and sum(1 for e in found if e.path.endswith("bottom.jpg")) == 1


def test_a_big_answer_is_listed_whole(fake, store):
    for number in range(500):
        fake.seed(f"many/f{number:04}.jpg", b"x")
    assert len(names(store, "many")) == 500


def test_a_bad_xml_answer_is_a_plain_error(fake, store):
    for body in (b"<oops", b"not xml at all", b"<html></html>", b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'b'>]><d/>"):
        fake.hook = lambda req, body=body: Reply(207, {}, body) if req.method == "PROPFIND" else None
        with pytest.raises(StorageError) as caught:
            store.stat("a.jpg")
        assert caught.value.message


# read


def test_read_ranges_when_the_server_honours_them(fake, store):
    fake.seed("a.bin", b"0123456789")
    assert get(store, "a.bin", start=2, end=6) == b"2345"
    ranges = [r.headers.get("range") for r in fake.of("GET")]
    assert ranges == ["bytes=2-5"]
    assert get(store, "a.bin", start=3) == b"3456789"
    assert get(store, "a.bin", end=4) == b"0123"
    assert [r.headers.get("range") for r in fake.of("GET")][1:] == ["bytes=3-", "bytes=0-3"]
    assert get(store, "a.bin", start=10) == b""
    assert get(store, "a.bin", start=50) == b""


def test_a_server_that_ignores_range_still_gives_exactly_the_asked_bytes(fake, store):
    fake.ignore_range = True
    data = bytes(range(256)) * 10
    fake.seed("a.bin", data)
    assert get(store, "a.bin") == data
    assert get(store, "a.bin", start=300) == data[300:]
    assert get(store, "a.bin", end=7) == data[:7]
    assert get(store, "a.bin", start=5, end=9) == data[5:9]
    assert get(store, "a.bin", start=len(data)) == b""
    assert get(store, "a.bin", start=len(data) + 100) == b""
    assert get(store, "a.bin", start=6, end=6) == b""
    assert get(store, "a.bin", end=10**9) == data


def test_a_big_file_comes_back_in_pieces_of_at_most_chunk_even_without_range(fake, store):
    fake.ignore_range = True
    data = bytes(range(256)) * (2 * CHUNK // 256 + 3)
    fake.seed("a.bin", data)
    pieces = list(store.read("a.bin", start=CHUNK - 3, end=CHUNK + 5))
    assert b"".join(pieces) == data[CHUNK - 3 : CHUNK + 5]
    pieces = list(store.read("a.bin"))
    assert len(pieces) >= 3 and all(0 < len(p) <= CHUNK for p in pieces)


def test_a_partial_answer_for_the_wrong_part_is_an_error(fake, store):
    fake.seed("a.bin", b"0123456789")
    fake.hook = lambda req: Reply(206, {"Content-Range": "bytes 0-3/10"}, b"0123") if req.method == "GET" else None
    with pytest.raises(StorageError):
        get(store, "a.bin", start=5, end=9)


def test_reading_a_missing_file_or_a_folder_is_not_found(fake, store):
    fake.seed("a/b.bin")
    for path in ("nothing.bin", "a", ""):
        with pytest.raises(NotFound):
            get(store, path)
    with pytest.raises(NotFound):
        get(store, "nothing.bin", start=3, end=3)
    with pytest.raises(NotFound):
        get(store, "a", start=3, end=3)
    assert get(store, "a/b.bin", start=3, end=3) == b""


def test_a_folder_that_a_server_answers_with_an_html_index_is_still_not_found(fake, store):
    fake.seed("a/b.bin")
    fake.hook = lambda req: Reply(200, {"Content-Type": "text/html"}, b"<html>Index of /a</html>") if (
        req.method == "GET" and req.path == "a"
    ) else None
    with pytest.raises(NotFound):
        get(store, "a")
    fake.hook = None
    fake.seed("page.html", b"<html>mine</html>")
    fake.hook = lambda req: Reply(200, {"Content-Type": "text/html"}, b"<html>mine</html>") if (
        req.method == "GET" and req.path == "page.html"
    ) else None
    assert get(store, "page.html") == b"<html>mine</html>"  # a real html file is still a file


def test_a_connection_dropped_in_the_middle_of_a_download_is_offline(fake, store):
    data = bytes(100)
    fake.seed("a.bin", data)
    fake.hook = lambda req: Reply(200, {}, data, drop_after=40) if req.method == "GET" else None
    with pytest.raises(Offline):
        get(store, "a.bin")
    with pytest.raises(Offline):
        get(store, "a.bin", start=0, end=100)


# write


def test_a_write_goes_through_a_staging_name_and_leaves_nothing_behind(fake, store):
    put(store, "a/b.jpg", b"content")
    assert fake.files["a/b.jpg"].data == b"content"
    assert staged(fake) == []
    puts = [r for r in fake.of("PUT")]
    assert len(puts) == 1 and puts[0].path.startswith(STAGING_FOLDER + "/") and puts[0].path.endswith(PART_SUFFIX)
    moves = fake.of("MOVE")
    assert moves[0].path == puts[0].path and moves[0].headers["overwrite"] == "F"


def test_a_write_over_a_file_replaces_it_with_overwrite_t_and_never_over_a_folder(fake, store):
    put(store, "a.jpg", b"first")
    put(store, "a.jpg", b"second")
    assert fake.files["a.jpg"].data == b"second"
    assert [r.headers["overwrite"] for r in fake.of("MOVE")] == ["F", "T"]  # a free name is taken with F
    fake.dirs.add("dir")
    fake.seed("dir/inner.jpg")
    with pytest.raises(StorageError):
        put(store, "dir", b"x")
    assert "dir/inner.jpg" in fake.files and "dir" in fake.dirs
    assert not any(r.headers.get("overwrite") == "T" and r.headers["destination"].endswith("/dir") for r in fake.of("MOVE"))
    assert staged(fake) == []


def test_a_file_in_the_way_of_a_folder_is_an_error(fake, store):
    fake.seed("a", b"file")
    with pytest.raises(StorageError):
        put(store, "a/b.jpg")
    assert fake.files["a"].data == b"file"
    assert staged(fake) == []


def test_a_small_file_is_sent_whole_and_tried_again_after_a_busy_answer(fake, store, pauses):
    answers = [503, 503]

    def hook(req):
        if req.method == "PUT" and req.path.startswith(STAGING_FOLDER) and answers:
            return Reply(answers.pop())
        return None

    fake.hook = hook
    put(store, "a.jpg", b"small")
    assert fake.files["a.jpg"].data == b"small"
    assert pauses[:2] == [0.5, 1.0]


def test_a_big_file_is_streamed_with_its_length_and_never_held_in_memory(fake, store):
    size = 3 * CHUNK + 17
    data = bytes(range(251)) * (size // 251 + 1)
    data = data[:size]
    reads = []

    class Source(io.BytesIO):
        def read(self, count=-1):
            reads.append(count)
            return super().read(count)

    seen = []
    store.write("big/a.bin", Source(data), size, progress=seen.append)
    assert fake.files["big/a.bin"].data == data
    assert max(reads) <= CHUNK and all(r > 0 for r in reads)
    put_request = next(r for r in fake.of("PUT") if r.path.startswith(STAGING_FOLDER))
    assert put_request.headers["content-length"] == str(size)
    assert "transfer-encoding" not in put_request.headers
    assert seen == sorted(seen) and seen[-1] == size and all(0 < v <= size for v in seen)


def test_a_big_upload_is_not_repeated_after_a_busy_answer(fake, store, pauses):
    fake.hook = lambda req: Reply(503) if req.method == "PUT" and req.path.startswith(STAGING_FOLDER) else None
    size = 2 * CHUNK
    with pytest.raises(Offline):
        store.write("a.bin", io.BytesIO(bytes(size)), size)
    assert fake.count("PUT") == 1 and pauses == []
    assert "a.bin" not in fake.files


def test_a_write_reads_no_more_than_size(fake, store):
    source = io.BytesIO(b"0123456789")
    store.write("a.bin", source, 4)
    assert fake.files["a.bin"].data == b"0123"
    assert source.tell() == 4


@pytest.mark.parametrize("size", [10, 2 * CHUNK + 5])
def test_a_source_that_ends_early_stores_nothing(fake, store, size):
    put(store, "old.jpg", b"old")
    with pytest.raises(StorageError) as caught:
        store.write("new/a.jpg", io.BytesIO(b"12345"), size)
    assert "ended" in caught.value.message
    with pytest.raises(StorageError):
        store.write("old.jpg", io.BytesIO(b"12345"), size)
    assert "new/a.jpg" not in fake.files and fake.files["old.jpg"].data == b"old"
    assert staged(fake) == []


def test_a_source_that_fails_to_read_is_a_plain_error(fake, store):
    class Broken:
        def read(self, count=-1):
            raise OSError(5, "disk exploded at /secret/place")

    with pytest.raises(StorageError) as caught:
        store.write("a.bin", Broken(), 2 * CHUNK)
    assert "secret" not in texts(caught.value)
    assert "a.bin" not in fake.files and staged(fake) == []


def test_a_server_that_keeps_only_part_of_a_file_is_an_error_and_the_target_is_untouched(fake, store):
    put(store, "a.jpg", b"the old content")
    fake.truncate_put = True
    for size in (100, 2 * CHUNK):
        with pytest.raises(StorageError) as caught:
            store.write("a.jpg", io.BytesIO(bytes(size)), size)
        assert "did not keep all" in caught.value.message
    with pytest.raises(StorageError):
        store.write("b.jpg", io.BytesIO(bytes(100)), 100, only_if_absent=True)
    assert fake.files["a.jpg"].data == b"the old content" and "b.jpg" not in fake.files
    assert staged(fake) == []


def test_a_connection_dropped_in_the_middle_of_an_upload_is_offline_and_nothing_is_published(fake, store):
    put(store, "a.jpg", b"the old content")
    fake.drop_put_after = 1000
    fake.keep_partial = True
    size = 2 * CHUNK
    with pytest.raises(Offline):
        store.write("a.jpg", io.BytesIO(bytes(size)), size)
    with pytest.raises(Offline):
        store.write("new.jpg", io.BytesIO(bytes(size)), size, only_if_absent=True)
    assert fake.files["a.jpg"].data == b"the old content" and "new.jpg" not in fake.files
    assert staged(fake) == []  # the backend deleted what the server kept


def test_the_unfinished_leftovers_of_a_dropped_upload_go_with_abort_unfinished(fake, store):
    fake.drop_put_after = 1000
    fake.keep_partial = True
    fake.fail_deletes = True  # the clean-up right after the failure does not get through either
    size = 2 * CHUNK
    for name in ("a.jpg", "b.jpg"):
        with pytest.raises(Offline):
            store.write(name, io.BytesIO(bytes(size)), size)
    assert len(staged(fake)) == 2 and all(n.endswith(PART_SUFFIX) for n in staged(fake))
    assert names(store, STAGING_FOLDER) == []  # never listed
    fake.fail_deletes = False
    fake.seed("keep/me.jpg")
    fake.seed(f"{STAGING_FOLDER}/not-ours.txt")
    fake.seed(f"keep/old{PART_SUFFIX}")
    assert store.abort_unfinished("keep") == 0  # not the staging folder
    assert store.abort_unfinished() == 2
    assert staged(fake) == [f"{STAGING_FOLDER}/not-ours.txt"]
    assert f"keep/old{PART_SUFFIX}" in fake.files and "keep/me.jpg" in fake.files
    assert store.abort_unfinished() == 0
    assert store.abort_unfinished(".fotothiki-storage/staging") == 0


def test_abort_unfinished_on_a_library_without_a_staging_folder_is_zero(fake, store):
    assert store.abort_unfinished() == 0
    assert store.abort_unfinished("nothing") == 0


def test_write_to_a_library_folder_that_is_not_there_is_not_found(fake):
    other = WebDavStorage(fake.origin + "/dav/gone", USER, PASSWORD, allow_plain_http=True, client=HttpClient(pause=lambda s: None))
    with pytest.raises(NotFound):
        put(other, "a.jpg")
    with pytest.raises(NotFound):
        other.check_abilities()


def test_the_bad_names_are_refused_before_anything_is_sent(fake, store):
    for bad in ("", "../x", "/abs", "a//b", f"x{PART_SUFFIX}"):
        with pytest.raises(BadPath):
            put(store, bad)
    with pytest.raises(BadPath):
        store.delete(f"x{PART_SUFFIX}")
    with pytest.raises(BadPath):
        store.move("a", f"x{PART_SUFFIX}")
    with pytest.raises(ValueError):
        put(store, "a.jpg", only_if_absent=True, only_if_stamp=Stamp(1, "1"))
    assert fake.log == []


# Overwrite: F and the If header, as found out by check_abilities


def test_before_check_abilities_nothing_is_promised_and_every_condition_looks_first(fake, store):
    abilities = store.abilities
    assert not abilities.refuses_existing_write and not abilities.refuses_changed_write
    assert not abilities.refuses_existing_move
    assert abilities.one_step_move and abilities.real_folders and not abilities.resumes_uploads
    put(store, "a.jpg", b"first")
    fake.log.clear()
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", b"second", only_if_absent=True)
    assert fake.count("PROPFIND") >= 1 and fake.count("MOVE") == 0  # it looked, and stopped there
    assert fake.files["a.jpg"].data == b"first"


def test_check_abilities_on_a_good_server(fake, store):
    abilities = store.check_abilities()
    assert abilities == store.abilities
    assert abilities.refuses_existing_write and abilities.refuses_existing_move
    assert abilities.refuses_changed_write
    assert abilities.one_step_move and abilities.real_folders and not abilities.resumes_uploads
    assert abilities.date_step == 1.0
    assert not any(n.startswith(".fotothiki-storage/scratch/") for n in fake.files)
    assert [d for d in fake.dirs if d.startswith(".fotothiki-storage/scratch/")] == []


def test_a_server_that_overwrites_on_move_f_is_found_and_then_handled_by_looking(fake, make):
    fake.ignore_overwrite = True
    store = make()
    assert store.check_abilities().refuses_existing_write is False
    assert store.abilities.refuses_existing_move is False
    put(store, "a.jpg", b"first")
    with pytest.raises(AlreadyThere):
        put(store, "a.jpg", b"second", only_if_absent=True)
    assert fake.files["a.jpg"].data == b"first"
    put(store, "b.jpg", b"other")
    with pytest.raises(AlreadyThere):
        store.move("b.jpg", "a.jpg")
    with pytest.raises(AlreadyThere):
        store.copy("b.jpg", "a.jpg")
    assert fake.files["a.jpg"].data == b"first" and fake.files["b.jpg"].data == b"other"
    assert staged(fake) == []
    store.move("b.jpg", "a.jpg", overwrite=True)
    assert fake.files["a.jpg"].data == b"other"


def test_a_server_whose_check_can_be_beaten_by_two_calls_together_is_found_out(fake, make):
    fake.race_gap = 0.03  # "is it there?" and the rename are two steps
    store = make()
    assert store.check_abilities().refuses_existing_write is False
    assert store.abilities.refuses_existing_move is False


def test_a_server_that_refuses_atomically_keeps_its_promise_after_the_race_probe(fake, make):
    store = make()
    store._race_rounds = 8
    assert store.check_abilities().refuses_existing_write is True


def test_the_if_header_names_the_destination_and_carries_the_tag(fake, checked):
    put(checked, "a.jpg", b"first")
    stamp = checked.stat("a.jpg").stamp
    put(checked, "a.jpg", b"second!", only_if_stamp=stamp)
    move = [r for r in fake.of("MOVE") if "if" in r.headers and r.path.startswith(STAGING_FOLDER)][-1]
    assert move.headers["if"] == f'<{fake.url}/a.jpg> (["{stamp.tag}"])'
    assert move.headers["overwrite"] == "T"
    assert fake.files["a.jpg"].data == b"second!"
    with pytest.raises(ChangedMeanwhile):
        put(checked, "a.jpg", b"third", only_if_stamp=stamp)
    assert fake.files["a.jpg"].data == b"second!" and staged(fake) == []


def test_only_if_stamp_on_a_missing_a_folder_or_a_resized_file_is_refused(fake, checked):
    with pytest.raises(ChangedMeanwhile):
        put(checked, "a.jpg", b"x", only_if_stamp=Stamp(1, "1"))
    fake.seed("dir/x.jpg")
    with pytest.raises(ChangedMeanwhile):
        put(checked, "dir", b"x", only_if_stamp=Stamp(1, "1"))
    put(checked, "b.jpg", b"123")
    tag = checked.stat("b.jpg").stamp.tag
    with pytest.raises(ChangedMeanwhile):
        put(checked, "b.jpg", b"x", only_if_stamp=Stamp(4, tag))
    with pytest.raises(ChangedMeanwhile):
        put(checked, "b.jpg", b"x", only_if_stamp=Stamp(3, tag + "0"))
    assert "dir/x.jpg" in fake.files and fake.files["b.jpg"].data == b"123" and staged(fake) == []


def test_a_server_that_ignores_the_if_header_is_found_and_the_header_is_left_out(fake, make):
    fake.honour_if = False
    store = make()
    assert store.check_abilities().refuses_changed_write is False
    put(store, "a.jpg", b"first")
    stamp = store.stat("a.jpg").stamp
    fake.log.clear()
    put(store, "a.jpg", b"second", only_if_stamp=stamp)
    assert not any("if" in r.headers for r in fake.log)
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", b"third", only_if_stamp=stamp)  # it looks first, so it still refuses
    assert fake.files["a.jpg"].data == b"second"


def test_a_server_without_etags_looks_first_on_the_last_modified_text(fake, make):
    fake.etags = False
    store = make()
    assert store.check_abilities().refuses_changed_write is False
    put(store, "a.jpg", b"first")
    stamp = store.stat("a.jpg").stamp
    assert stamp.tag == formatdate(1_700_000_000 + fake.files["a.jpg"].version, usegmt=True)
    put(store, "a.jpg", b"second", only_if_stamp=stamp)
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", b"third", only_if_stamp=stamp)
    assert fake.files["a.jpg"].data == b"second"
    assert not any("if" in r.headers for r in fake.of("MOVE"))


def test_a_server_that_never_matches_a_weak_etag_costs_a_second_look_not_a_false_conflict(fake, make):
    fake.weak_after_write = True
    fake.weak_if_fails = True
    store = make()
    assert store.check_abilities().refuses_changed_write is False  # the right tag was refused too
    put(store, "a.jpg", b"first")
    stamp = store.stat("a.jpg").stamp
    put(store, "a.jpg", b"second", only_if_stamp=stamp)  # no false ChangedMeanwhile
    assert fake.files["a.jpg"].data == b"second"
    with pytest.raises(ChangedMeanwhile):
        put(store, "a.jpg", b"third", only_if_stamp=stamp)


def test_a_weak_etag_that_is_refused_before_the_abilities_are_known_is_looked_at_again(fake, store):
    fake.weak_after_write = True
    fake.weak_if_fails = True
    put(store, "a.jpg", b"first")
    stamp = store.stat("a.jpg").stamp
    put(store, "a.jpg", b"second", only_if_stamp=stamp)
    assert fake.files["a.jpg"].data == b"second"
    assert [r.headers["overwrite"] for r in fake.of("MOVE")][-2:] == ["T", "T"]  # with If, then without


def test_check_abilities_waits_a_second_when_the_right_tag_is_refused_at_first(fake, make):
    waits = []
    fake.weak_after_write = True
    fake.weak_if_fails = True
    store = make()
    store._pause = waits.append
    store.check_abilities()
    assert waits == [1.1]


def test_check_abilities_raises_a_wrong_login(make, fake):
    other = WebDavStorage(fake.url, USER, "wrong", allow_plain_http=True, client=HttpClient(pause=lambda s: None))
    with pytest.raises(WrongLogin):
        other.check_abilities()


def test_check_abilities_cleans_up_when_it_fails_half_way(fake, make):
    store = make()
    fake.hook = lambda req: Reply(500) if req.method == "PUT" and req.path.endswith("/other") else None
    with pytest.raises(Offline):
        store.check_abilities()
    fake.hook = None
    assert not any(n.startswith(".fotothiki-storage/scratch/") for n in fake.files)
    assert [d for d in fake.dirs if "/scratch/" in d] == []
    assert store._probed is False


def test_check_abilities_refuses_a_server_that_does_not_keep_a_file_whole(fake, make):
    fake.truncate_put = True
    store = make()
    with pytest.raises(StorageError):
        store.check_abilities()


# move, copy, delete, folders


def test_move_and_copy_of_a_folder_are_refused(fake, store):
    fake.seed("a/b.jpg")
    for call in (lambda: store.move("a", "c"), lambda: store.copy("a", "c"), lambda: store.move("", "c")):
        with pytest.raises(StorageError):
            call()
    assert fake.count("MOVE") == 0 and fake.count("COPY") == 0


def test_move_onto_itself(fake, store):
    fake.seed("a.jpg", b"x")
    with pytest.raises(AlreadyThere):
        store.move("a.jpg", "a.jpg")
    store.move("a.jpg", "a.jpg", overwrite=True)
    with pytest.raises(NotFound):
        store.move("nothing", "nothing", overwrite=True)
    with pytest.raises(AlreadyThere):
        store.copy("a.jpg", "a.jpg")
    assert store.copy("a.jpg", "a.jpg", overwrite=True) == store.stat("a.jpg").stamp
    assert fake.files["a.jpg"].data == b"x" and fake.count("MOVE") == 0


def test_move_and_copy_never_replace_a_folder(fake, store):
    fake.seed("a.jpg")
    fake.seed("dir/inner.jpg")
    for call in (
        lambda: store.move("a.jpg", "dir", overwrite=True),
        lambda: store.copy("a.jpg", "dir", overwrite=True),
        lambda: store.move("a.jpg", "dir"),
        lambda: store.copy("a.jpg", "dir"),
    ):
        with pytest.raises(StorageError):
            call()
    assert "dir/inner.jpg" in fake.files and "a.jpg" in fake.files and staged(fake) == []


def test_a_copy_is_made_beside_the_target_first_and_returns_the_stamp(fake, store):
    fake.seed("a.jpg", b"content")
    stamp = store.copy("a.jpg", "x/y/b.jpg")
    assert stamp == store.stat("x/y/b.jpg").stamp and stamp.size == 7
    copies = fake.of("COPY")
    assert copies[0].headers["overwrite"] == "F"
    assert urllib.parse.urlsplit(copies[0].headers["destination"]).path.startswith(BASE + "/" + STAGING_FOLDER)
    assert fake.files["a.jpg"].data == b"content" and staged(fake) == []


def test_delete_looks_first_and_never_removes_a_folder(fake, store):
    fake.seed("a/b.jpg")
    assert store.delete("a/b.jpg") is True
    assert store.delete("a/b.jpg") is False
    with pytest.raises(StorageError):
        store.delete("a")
    with pytest.raises(StorageError):
        store.delete("")
    assert "a" in fake.dirs and fake.count("DELETE") == 1


def test_delete_when_the_file_goes_away_between_look_and_delete_is_false(fake, store):
    fake.seed("a.jpg")
    fake.hook = lambda req: Reply(404) if req.method == "DELETE" else None
    assert store.delete("a.jpg") is False


def test_make_folder_makes_the_ones_on_the_way_in_order_and_knows_a_file_in_the_way(fake, store):
    store.make_folder("a/b/c")
    assert {"a", "a/b", "a/b/c"} <= fake.dirs
    assert [r.path for r in fake.of("MKCOL")] == ["a", "a/b", "a/b/c"]
    fake.log.clear()
    store.make_folder("a/b/c")
    store.make_folder("")
    assert fake.count("MKCOL") == 0
    fake.seed("file")
    with pytest.raises(StorageError):
        store.make_folder("file")
    with pytest.raises(StorageError):
        store.make_folder("file/inside")


def test_a_folder_that_another_device_made_first_is_fine(fake, store):
    real = fake._mkcol

    def beaten(req):
        fake.dirs.add(req.path)  # made by someone else a moment before
        return Reply(403)  # Apache's answer to two MKCOL that meet

    fake._mkcol = beaten
    store.make_folder("a")
    fake._mkcol = real
    assert "a" in fake.dirs


def test_remove_folder_only_when_empty_and_it_looks_again_before_deleting(fake, store):
    fake.seed("a/b/c.jpg")
    assert store.remove_folder("a/b") is False
    assert store.remove_folder("a") is False
    assert store.remove_folder("") is False
    assert fake.count("DELETE") == 0
    store.delete("a/b/c.jpg")
    fake.log.clear()
    assert store.remove_folder("a/b") is True
    assert [r.method for r in fake.log if r.method in ("PROPFIND", "DELETE")] == ["PROPFIND", "PROPFIND", "PROPFIND", "DELETE"]
    assert store.remove_folder("a/b") is True  # already gone
    assert store.remove_folder("never/there") is True
    fake.seed("plain.jpg")
    assert store.remove_folder("plain.jpg") is True and "plain.jpg" in fake.files


def test_a_file_that_appears_between_the_two_looks_stops_the_removal(fake, store):
    fake.dirs.add("a")
    calls = []

    def hook(req):
        if req.method == "PROPFIND" and req.path == "a" and req.headers.get("depth") == "1":
            calls.append(1)
            if len(calls) == 1:
                reply = fake._propfind(req)
                fake.seed("a/late.jpg")  # arrives right after the first look
                return reply
        return None

    fake.hook = hook
    assert store.remove_folder("a") is False
    assert fake.count("DELETE") == 0 and "a/late.jpg" in fake.files


# Error answers


STATUS_CLASSES = {
    401: WrongLogin,
    403: NotAllowed,
    404: NotFound,
    409: StorageError,
    412: StorageError,
    413: StorageError,
    418: StorageError,
    423: StorageError,
    429: Offline,
    500: Offline,
    501: StorageError,
    502: Offline,
    503: Offline,
    504: Offline,
    507: NoSpace,
    301: StorageError,
    307: StorageError,
}

EVERYTHING = {
    "read": lambda s: get(s, "a.jpg"),
    "write": lambda s: put(s, "a.jpg", b"abc"),
    "write big": lambda s: s.write("a.jpg", io.BytesIO(bytes(2 * CHUNK)), 2 * CHUNK),
    "write absent": lambda s: put(s, "a.jpg", b"abc", only_if_absent=True),
    "write stamp": lambda s: put(s, "a.jpg", b"abc", only_if_stamp=Stamp(3, "x")),
    "list": lambda s: list(s.list("", recursive=True)),
    "list folder": lambda s: list(s.list("x")),
    "stat": lambda s: s.stat("a.jpg"),
    "copy": lambda s: s.copy("a.jpg", "b.jpg"),
    "copy over": lambda s: s.copy("a.jpg", "b.jpg", overwrite=True),
    "move": lambda s: s.move("a.jpg", "b.jpg"),
    "move over": lambda s: s.move("a.jpg", "b.jpg", overwrite=True),
    "delete": lambda s: s.delete("a.jpg"),
    "make folder": lambda s: s.make_folder("x/y"),
    "remove folder": lambda s: s.remove_folder("x"),
    "abort unfinished": lambda s: s.abort_unfinished(),
    "check abilities": lambda s: s.check_abilities(),
}


@pytest.mark.parametrize("status", sorted(STATUS_CLASSES))
def test_every_answer_has_its_own_error_class(fake, make, status):
    fake.seed("a.jpg", b"abc")
    fake.hook = lambda req: Reply(status, {"Retry-After": "1"}, b"<h1>server text</h1>")
    store = make()
    seen = 0
    for name in ("write", "write big", "read", "copy", "move", "delete", "make folder", "check abilities"):
        try:
            EVERYTHING[name](store)
        except StorageError as error:
            seen += 1
            assert isinstance(error, STATUS_CLASSES[status]), (name, error)
            assert error.message and "server text" not in texts(error)
    assert seen >= 6


def test_a_missing_resource_is_none_for_stat_and_nothing_for_list(fake, store):
    fake.hook = lambda req: Reply(404)
    assert store.stat("a.jpg") is None
    assert list(store.list("", recursive=True)) == []
    assert store.delete("a.jpg") is False
    assert store.remove_folder("a") is True


def test_the_messages_are_our_own_sentences(fake, make):
    store = make()
    expected = {
        401: "The storage refused the login.",
        423: "The file is locked on the storage.",
    }
    for status, message in expected.items():
        fake.hook = lambda req, status=status: Reply(status)
        with pytest.raises(StorageError) as caught:
            store.make_folder("a")
        assert caught.value.message == message
    fake.hook = lambda req: Reply(403)
    with pytest.raises(NotAllowed) as caught:
        put(store, "dir/a.jpg")
    assert caught.value.message


def test_a_busy_answer_on_a_repeatable_request_is_tried_again_with_growing_pauses(fake, make, pauses):
    store = make()
    fake.hook = lambda req: Reply(503) if req.method == "PROPFIND" else None
    with pytest.raises(Offline):
        store.stat("a.jpg")
    assert pauses == [0.5, 1.0, 2.0, 4.0]
    assert fake.count("PROPFIND") == 5


def test_a_move_a_copy_and_a_delete_are_never_repeated_after_a_busy_answer(fake, make, pauses):
    fake.seed("a.jpg")
    store = make()
    fake.hook = lambda req: Reply(503) if req.method in ("MOVE", "COPY", "DELETE") else None
    for call in (lambda: store.move("a.jpg", "b.jpg"), lambda: store.copy("a.jpg", "b.jpg"), lambda: store.delete("a.jpg")):
        with pytest.raises(Offline):
            call()
    assert (fake.count("MOVE"), fake.count("COPY")) == (1, 1)
    assert fake.count("DELETE") == 2  # the copy's clean-up of its staging name, and the delete
    assert pauses == [] and "a.jpg" in fake.files


def test_a_dropped_connection_in_a_move_is_offline_and_the_file_is_still_under_its_name(fake, make):
    fake.seed("a.jpg", b"x")
    store = make()
    fake.hook = lambda req: Reply(close=True) if req.method == "MOVE" else None
    with pytest.raises(Offline):
        store.move("a.jpg", "b.jpg")
    assert "a.jpg" in fake.files


def test_a_wrong_login_is_not_retried(fake, pauses):
    store = WebDavStorage(fake.url, USER, "wrong", allow_plain_http=True, client=HttpClient(pause=pauses.append))
    with pytest.raises(WrongLogin):
        store.stat("a.jpg")
    with pytest.raises(WrongLogin):
        put(store, "a.jpg")
    assert pauses == []


def test_a_redirect_is_asked_again_for_a_folder_with_a_closing_slash(fake, store):
    fake.dirs.add("a")
    fake.seed("a/b.jpg")

    def hook(req):
        if req.method == "PROPFIND" and req.path == "a" and not req.raw_path.endswith("/"):
            return Reply(301, {"Location": req.raw_path + "/"})
        return None

    fake.hook = hook
    assert store.stat("a").is_dir


def test_connections_are_reused(fake, store):
    for number in range(10):
        store.stat(f"a{number}")
    assert fake.connections == 1


def test_many_threads_use_one_storage(fake, checked):
    errors = []

    def work(n):
        try:
            for round_ in range(4):
                put(checked, f"d{n}/f{round_}.bin", bytes([n]) * 500)
                assert get(checked, f"d{n}/f{round_}.bin") == bytes([n]) * 500
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(list(checked.list("", recursive=True))) >= 8 * 4


# A login never leaks


FORBIDDEN = (USER, PASSWORD, TOKEN, "Authorization", "authorization", "Basic ", "127.0.0.1", ECHO_MARKER, "Destination")


def echo(req: Req, status: int) -> Reply:
    """An error answer that repeats the whole request, headers included: a careless server."""
    heads = "; ".join(f"{name}: {value}" for name, value in req.headers.items())
    text = f"{ECHO_MARKER} {req.method} {req.raw_path} {heads} {USER} {PASSWORD}"
    return Reply(status, {"Content-Type": "text/plain", "X-Echo": req.headers.get("host", "")}, text.encode())


SCENARIOS = {
    "unauthorised (echoing)": lambda req: echo(req, 401),
    "forbidden (echoing)": lambda req: echo(req, 403),
    "not found (echoing)": lambda req: echo(req, 404),
    "not allowed (echoing)": lambda req: echo(req, 405),
    "conflict (echoing)": lambda req: echo(req, 409),
    "precondition (echoing)": lambda req: echo(req, 412),
    "locked (echoing)": lambda req: echo(req, 423),
    "server error (echoing)": lambda req: echo(req, 500),
    "unavailable (echoing)": lambda req: echo(req, 503),
    "quota (echoing)": lambda req: echo(req, 507),
    "teapot (echoing)": lambda req: echo(req, 418),
    "redirect (echoing)": lambda req: Reply(301, {"Location": f"http://elsewhere.example{req.raw_path}"}, echo(req, 301).body),
    "bad xml 207": lambda req: Reply(207, {}, b"<oops " + req.headers["authorization"].encode()),
    "echo in a good xml 207": lambda req: Reply(
        207,
        {},
        (
            '<d:multistatus xmlns:d="DAV:"><d:response><d:href>' + escape(ECHO_MARKER + req.headers["authorization"])
            + "</d:href></d:response></d:multistatus>"
        ).encode(),
    ),
    "dropped": lambda req: Reply(close=True),
    "cut off": lambda req: Reply(207, {}, b"<d:multistatus xmlns:d='DAV:'>" + b"x" * 100, drop_after=20),
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_a_login_never_leaks(scenario, make, fake, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="")
    store = make()
    fake.hook = SCENARIOS[scenario]
    outcomes = 0
    for name, operation in EVERYTHING.items():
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
    assert USER not in shown and PASSWORD not in shown


def test_a_login_never_leaks_from_a_server_that_fails_part_way(make, fake, caplog):
    caplog.set_level(logging.DEBUG)
    store = make()
    fake.drop_put_after = 10
    for operation in (EVERYTHING["write big"], EVERYTHING["write"], EVERYTHING["write absent"]):
        try:
            operation(store)
        except StorageError as error:
            assert not any(text in texts(error) for text in FORBIDDEN)
    assert not any(text in caplog.text for text in FORBIDDEN)


def test_a_dead_address_is_a_plain_offline_error(pauses, caplog):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # nothing listens here any more
    store = WebDavStorage(f"http://127.0.0.1:{port}/dav", USER, PASSWORD, allow_plain_http=True, client=HttpClient(pause=pauses.append))
    for operation in EVERYTHING.values():
        try:
            operation(store)
        except StorageError as error:
            assert type(error) is Offline
            assert not any(text in texts(error) for text in FORBIDDEN)
    assert not any(text in caplog.text for text in FORBIDDEN)


def test_a_certificate_that_cannot_be_checked_is_a_plain_error(pauses, tmp_path):
    import shutil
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
                    seen = b""
                    while b"\r\n\r\n" not in seen:
                        seen += secure.recv(4096)
                    head, _, rest = seen.partition(b"\r\n\r\n")
                    wanted = int(re.search(rb"(?i)content-length: (\d+)", head).group(1))
                    while len(rest) < wanted:
                        rest += secure.recv(4096)
                    secure.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    threading.Thread(target=serve, daemon=True).start()
    store = WebDavStorage(f"https://127.0.0.1:{port}/dav", USER, PASSWORD, client=HttpClient(pause=pauses.append))
    with pytest.raises(StorageError) as caught:
        store.stat("a.jpg")
    assert caught.value.message == "The storage's certificate could not be checked."
    assert pauses == []
    assert "127.0.0.1" not in texts(caught.value) and USER not in texts(caught.value)
    trusted = WebDavStorage(
        f"https://127.0.0.1:{port}/dav", USER, PASSWORD, client=HttpClient(pause=pauses.append, ca_file=str(cert))
    )
    assert trusted.stat("a.jpg") is None  # with the certificate trusted the answer comes through
    listener.close()


def test_the_module_uses_no_unexpected_libraries():
    source = open(webdav_module.__file__, encoding="utf-8").read()
    imports = set(re.findall(r"^(?:from|import) ([A-Za-z0-9_\.]+)", source, flags=re.M))
    allowed = {
        "__future__", "base64", "email.utils", "secrets", "threading", "time", "unicodedata", "urllib.parse",
        "xml.etree.ElementTree", "xml.etree", "collections.abc", "dataclasses", "typing", ".base", ".folder", ".web",
    }
    assert imports <= allowed, imports - allowed


# Apache mod_dav, the real thing


@pytest.fixture
def real(webdav_server):
    made = webdav_server.storage()
    made.check_abilities()
    yield made
    made.close()


SPECIAL_NAMES = [
    "with space.jpg",
    "Ελληνικό όνομα.jpg",
    "plus+sign.jpg",
    "amp&ersand.jpg",
    "apos'trophe.jpg",
    "(paren).jpg",
    "per%cent.jpg",
    "hash#tag.jpg",
    "question?mark.jpg",
    "all in one 'Διακοπές' (2024) #1 & 100% + more?.jpg",
    "%41.jpg",
    "a%20b.jpg",
]


def test_apache_what_it_does_for_overwrite_f_if_and_etags(real, webdav_server):
    abilities = real.abilities
    # One request at a time Apache refuses a MOVE with Overwrite: F, honours If on the destination and gives ETags.
    assert abilities.refuses_changed_write is True
    assert abilities.one_step_move and abilities.real_folders and not abilities.resumes_uploads
    put(real, "a.jpg", b"first")
    put(real, "b.jpg", b"second")
    status = real._move_call("b.jpg", "a.jpg", False)
    assert status == 412
    assert get(real, "a.jpg") == b"first" and get(real, "b.jpg") == b"second"
    entry, has_etag = real._look("a.jpg")
    assert has_etag
    assert real._move_call("b.jpg", "a.jpg", True, "0-wrong") == 412  # If with a wrong tag is refused
    assert get(real, "a.jpg") == b"first" and get(real, "b.jpg") == b"second"
    time.sleep(1.1)  # a file changed in the last second has a weak ETag, which an If header never matches
    entry, _ = real._look("a.jpg")
    assert real._move_call("b.jpg", "a.jpg", True, entry.stamp.tag) in (201, 204)
    assert get(real, "a.jpg") == b"second" and real.stat("b.jpg") is None


def test_apache_several_moves_with_overwrite_f_at_once_can_all_get_through_and_abilities_say_so(real):
    """The finding: Apache checks "is the name taken" and renames in two steps, so MOVE with Overwrite: F is
    refused one request at a time but not when several arrive together. ``check_abilities`` tries both, and what
    it says must agree with a longer try made here."""
    scratch = f".fotothiki-storage/scratch/probe-{time.time_ns()}"
    real._ensure_folder(scratch)
    real._race_rounds = 60
    try:
        together = real._beaten_together(scratch)
    finally:
        real._remove_scratch(scratch)
    assert real.abilities.refuses_existing_write is (not together)
    assert real.abilities.refuses_existing_move is (not together)


def test_apache_a_20_mib_file_round_trips_and_never_has_its_real_name_before_it_is_whole(real):
    size = 20 * 1024 * 1024
    block = bytes(range(256)) * 4096
    data = (block * (size // len(block) + 1))[:size]
    seen = []
    stop = threading.Event()
    problems = []

    def watch():
        while not stop.is_set():
            try:
                entry = real.stat("big/photo.raw")
                if entry is not None:
                    seen.append(entry.size)
                    if entry.size != size:
                        problems.append(entry.size)
                for item in real.list("big"):
                    if item.path.endswith(PART_SUFFIX):
                        problems.append(item.path)
            except StorageError as error:
                problems.append(error)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        progress = []
        real.write("big/photo.raw", io.BytesIO(data), size, progress=progress.append)
        time.sleep(0.2)
    finally:
        stop.set()
        watcher.join()
    assert problems == []
    assert set(seen) <= {size}
    assert progress[-1] == size
    assert real.stat("big/photo.raw").size == size
    got = hashlib.sha256()
    count = 0
    for piece in real.read("big/photo.raw"):
        got.update(piece)
        count += len(piece)
    assert count == size and got.digest() == hashlib.sha256(data).digest()
    assert b"".join(real.read("big/photo.raw", start=size - 10, end=size)) == data[-10:]
    assert [e.path for e in real.list(STAGING_FOLDER)] == []
    assert real.abort_unfinished() == 0


@pytest.mark.parametrize("name", SPECIAL_NAMES)
def test_apache_special_names_round_trip(real, name):
    folder = f"dir {name}"
    path = f"{folder}/{name}"
    stamp = put(real, path, b"content of " + name.encode())
    assert real.stat(path).stamp == stamp and real.stat(path).size == len(b"content of " + name.encode())
    assert [e.path for e in real.list(folder)] == [path]
    assert [e.path for e in real.list("", recursive=True) if not e.path.startswith(".fotothiki-storage")] == [
        folder,
        path,
    ]
    assert get(real, path) == b"content of " + name.encode()
    assert get(real, path, start=3, end=8) == (b"content of " + name.encode())[3:8]
    copy = f"{folder}/copy {name}"
    assert real.copy(path, copy).size == stamp.size
    moved = f"moved/{name}"
    real.move(copy, moved)
    assert real.stat(copy) is None and get(real, moved) == get(real, path)
    with pytest.raises(AlreadyThere):
        real.move(path, moved)
    assert real.delete(moved) is True and real.delete(moved) is False
    assert real.delete(path) is True
    assert real.remove_folder(folder) is True and real.stat(folder) is None


def test_apache_names_that_look_alike_stay_apart(real):
    for name in ("a b.jpg", "a+b.jpg", "a%20b.jpg", "a%2Bb.jpg"):
        put(real, name, name.encode())
    found = sorted(e.path for e in real.list("") if not e.path.startswith(".fotothiki"))
    assert found == ["a b.jpg", "a%20b.jpg", "a%2Bb.jpg", "a+b.jpg"]
    for name in ("a b.jpg", "a+b.jpg", "a%20b.jpg", "a%2Bb.jpg"):
        assert get(real, name) == name.encode()


def test_apache_deep_folders_are_made_and_listed(real):
    deep = "/".join(f"level{n}" for n in range(12))
    put(real, f"{deep}/file.jpg", b"deep")
    found = sorted(e.path for e in real.list("", recursive=True) if not e.path.startswith(".fotothiki-storage"))
    expected = ["/".join(f"level{n}" for n in range(k + 1)) for k in range(12)] + [f"{deep}/file.jpg"]
    assert found == sorted(expected)
    real.make_folder("x/y/z")
    assert real.stat("x/y/z").is_dir
    assert real.make_folder("x/y/z") is None


def test_apache_remove_folder_refuses_a_non_empty_folder_and_deletes_an_empty_one(real):
    put(real, "a/b/c.jpg", b"x")
    assert real.remove_folder("a") is False
    assert real.remove_folder("a/b") is False
    assert get(real, "a/b/c.jpg") == b"x"
    real.make_folder("a/empty")
    assert real.remove_folder("a/empty") is True
    assert real.stat("a/empty") is None and real.stat("a/b/c.jpg") is not None
    assert real.remove_folder("") is False


def test_apache_a_wrong_password_is_a_wrong_login(webdav_server):
    wrong = WebDavStorage(webdav_server.url, webdav_server.user, "not-the-password", allow_plain_http=True, client=HttpClient(pause=lambda s: None))
    for operation in (
        lambda: wrong.stat("a"),
        lambda: list(wrong.list("")),
        lambda: put(wrong, "a.jpg"),
        lambda: wrong.check_abilities(),
        lambda: get(wrong, "a.jpg"),
        lambda: wrong.make_folder("x"),
        lambda: put(wrong, "big.bin", bytes(2 * CHUNK)),
    ):
        with pytest.raises(WrongLogin):
            operation()


def test_apache_300_files_in_one_folder_are_all_listed(real):
    for number in range(300):
        put(real, f"many/photo {number:03}.jpg", b"%d" % number)
    listed = sorted(e.path for e in real.list("many"))
    assert listed == [f"many/photo {number:03}.jpg" for number in range(300)]
    assert all(e.size == len(b"%d" % int(e.name[6:9])) for e in real.list("many"))


def test_apache_a_missing_library_folder_is_not_found(webdav_server):
    missing = WebDavStorage(f"{webdav_server.url}/does-not-exist-{time.time_ns()}", webdav_server.user, webdav_server.password, allow_plain_http=True)
    assert missing.stat("a") is None
    with pytest.raises(NotFound):
        put(missing, "a.jpg")
    with pytest.raises(NotFound):
        missing.check_abilities()


def test_apache_a_login_never_leaks(webdav_server, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    secrets = (webdav_server.password, "Authorization", "Basic ", webdav_server.authorization().split()[1], "127.0.0.1")
    cases = [
        WebDavStorage(webdav_server.url, webdav_server.user, "w" * 20, allow_plain_http=True, client=HttpClient(pause=lambda s: None)),
        WebDavStorage(webdav_server.url + "/missing-folder", webdav_server.user, webdav_server.password, allow_plain_http=True),
        WebDavStorage("http://127.0.0.1:1/x", webdav_server.user, webdav_server.password, allow_plain_http=True,
                      client=HttpClient(pause=lambda s: None, connect_timeout=2)),
    ]
    for case in cases:
        for operation in EVERYTHING.values():
            try:
                operation(case)
            except StorageError as error:
                shown = texts(error)
                assert not any(s in shown for s in secrets + (webdav_server.user,))
    assert not any(s in caplog.text for s in secrets + (webdav_server.user,))
    out, err = capsys.readouterr()
    assert not any(s in out + err for s in secrets)


def test_apache_abort_unfinished_removes_only_what_is_ours(real):
    put(real, "a.jpg")
    real.make_folder(STAGING_FOLDER)
    real._put_small(f"{STAGING_FOLDER}/leftover{PART_SUFFIX}", b"half")
    real._put_small(f"{STAGING_FOLDER}/other.txt", b"not ours")
    real._put_small(f"folder-part{PART_SUFFIX}", b"in the library")
    assert real.abort_unfinished() == 1
    assert real.stat(f"{STAGING_FOLDER}/other.txt") is not None
    assert real._probe(f"folder-part{PART_SUFFIX}") is not None
    assert get(real, "a.jpg") == b"data"


# #9: a conditional delete names the ETag, so a version another device wrote after the look stays


def test_delete_if_sends_the_etag_and_keeps_a_newer_version(fake, checked):
    stamp = put(checked, "a.jpg", b"one")
    real = fake.hook

    def another_device_first(req):
        if req.method == "DELETE" and req.path == "a.jpg":
            fake.hook = real
            fake.files["a.jpg"] = Node(b"newer!", fake.files["a.jpg"].version + 1)
        return None

    fake.hook = another_device_first
    with pytest.raises(ChangedMeanwhile):
        checked.delete_if("a.jpg", stamp)
    [delete] = [r for r in fake.of("DELETE") if r.path == "a.jpg"]
    assert delete.headers["if"] == f'<{fake.url}/a.jpg> (["{stamp.tag}"])'
    assert fake.files["a.jpg"].data == b"newer!"


def test_delete_if_removes_the_expected_version(fake, checked):
    stamp = put(checked, "a.jpg", b"one")
    assert checked.delete_if("a.jpg", stamp) is True and "a.jpg" not in fake.files
    assert checked.delete_if("a.jpg", stamp) is False


def test_delete_if_on_a_server_that_ignores_if_looks_then_deletes(fake, make):
    fake.honour_if = False
    store = make()
    store.check_abilities()
    stamp = put(store, "a.jpg", b"one")
    assert store.delete_if("a.jpg", stamp) is True and "a.jpg" not in fake.files
    assert not any("if" in r.headers for r in fake.of("DELETE"))
