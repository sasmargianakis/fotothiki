"""A small stand-in for the gallery server (the subset of gallery-server/API.md the app uses), on a local port.

``FakeGalleryServer`` keeps galleries in memory. Tests can make it fail on purpose: ``fail_puts`` answers the
next PUTs with 503, ``drop_puts`` closes the connection instead, ``gate`` holds PUTs until it is set.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

KEY = "k" * 40


class FakeGalleryServer:
    def __init__(self, key: str = KEY, used: int = 2_100_000_000, free: int = 412_000_000_000):
        self.key = key
        self.used, self.free = used, free
        self.galleries: dict[str, dict] = {}
        self.photos: dict[str, dict[str, dict]] = {}  # slug -> name -> {kind: bytes, "taken_at": str}
        self.fail_puts = 0
        self.drop_puts = 0
        self.put_log: list[tuple[str, str, str]] = []  # slug, name, kind
        self.calls: list[tuple[str, str]] = []
        self.gate: threading.Event | None = None
        self.gate_after = 0  # PUTs let through before the gate closes
        self._lock = threading.Lock()
        self._counter = 0
        self.today = date.today()
        self.agents: set[str] = set()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # silence
                pass

            def _send(self, status: int, payload=None, raw: bytes | None = None, ctype="application/json"):
                owner.agents.add(self.headers.get("User-Agent", ""))
                body = raw if raw is not None else (b"" if payload is None else json.dumps(payload).encode())
                self.send_response(status)
                if body or status != 204:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _authed(self) -> bool:
                if self.headers.get("User-Agent", "").startswith("Python-urllib"):  # as Cloudflare does
                    self._send(403, {"error": "Forbidden."})
                    return False
                if self.headers.get("Authorization") != f"Bearer {owner.key}":
                    self._send(401, {"error": "The key is wrong."})
                    return False
                return True

            def handle_any(self):
                owner.calls.append((self.command, self.path))
                body = self._body()
                path = self.path
                m = re.fullmatch(r"/g/([^/]+)/thumb/(.+)", path)
                if self.command == "GET" and m:
                    slug, name = m.group(1), unquote(m.group(2))
                    data = owner.photos.get(slug, {}).get(name, {}).get("thumb")
                    if data is None:
                        return self._send(404, raw=b"", ctype="text/plain")
                    return self._send(200, raw=data, ctype="image/jpeg")
                if not path.startswith("/api/v1/") or not self._authed():
                    if not path.startswith("/api/v1/"):
                        self._send(404, {"error": "Not found."})
                    return
                route = path[len("/api/v1"):]
                try:
                    self._route(route, body)
                except KeyError:
                    self._send(404, {"error": "No such gallery."})

            def _route(self, route: str, body: bytes):
                cmd = self.command
                if route == "/status" and cmd == "GET":
                    return self._send(200, {"version": "1", "used_bytes": owner.used, "free_bytes": owner.free,
                                            "galleries": len(owner.galleries)})
                if route == "/galleries" and cmd == "POST":
                    data = json.loads(body)
                    return self._send(201, owner.add_gallery(**data))
                if route == "/galleries" and cmd == "GET":
                    items = sorted(owner.galleries.values(), key=lambda g: g["created_at"], reverse=True)
                    return self._send(200, {"galleries": [owner.public(g) for g in items]})
                m = re.fullmatch(r"/galleries/([^/]+)", route)
                if m:
                    slug = m.group(1)
                    gallery = owner.galleries[slug]
                    if cmd == "GET":
                        out = owner.public(gallery)
                        out["photos"] = [{"name": n, "taken_at": p.get("taken_at", ""), "bytes": 1,
                                          "complete": all(k in p for k in ("full", "view", "thumb"))}
                                         for n, p in owner.photos[slug].items()]
                        return self._send(200, out)
                    if cmd == "PATCH":
                        gallery.update(json.loads(body))
                        return self._send(200, owner.public(gallery))
                    if cmd == "DELETE":
                        del owner.galleries[slug]
                        del owner.photos[slug]
                        return self._send(204)
                m = re.fullmatch(r"/galleries/([^/]+)/photos/([^/]+)/(full|view|thumb)", route)
                if m and cmd == "PUT":
                    slug, name, kind = m.group(1), unquote(m.group(2)), m.group(3)
                    owner.galleries[slug]
                    gate = owner.gate
                    if gate is not None and len(owner.put_log) >= owner.gate_after:
                        gate.wait(60)
                    if owner.drop_puts > 0:
                        owner.drop_puts -= 1
                        self.close_connection = True
                        return
                    if owner.fail_puts > 0:
                        owner.fail_puts -= 1
                        return self._send(503, {"error": "Try again later."})
                    if not body.startswith(b"\xff\xd8\xff"):
                        return self._send(415, {"error": "That is not a JPEG."})
                    entry = owner.photos[slug].setdefault(name, {})
                    entry[kind] = body
                    entry["taken_at"] = self.headers.get("X-Taken-At", "")
                    owner.put_log.append((slug, name, kind))
                    return self._send(200, {"name": name, "kind": kind, "bytes": len(body),
                                            "complete": all(k in entry for k in ("full", "view", "thumb"))})
                m = re.fullmatch(r"/galleries/([^/]+)/photos/([^/]+)", route)
                if m and cmd == "DELETE":
                    owner.photos[m.group(1)].pop(unquote(m.group(2)), None)
                    return self._send(204)
                self._send(404, {"error": "Not found."})

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    # ---- state ---------------------------------------------------------------------------------
    def add_gallery(self, title: str, date_from: str, date_to: str, expires_on: str, **extra) -> dict:
        with self._lock:
            self._counter += 1
            slug = f"Gal{self._counter:08d}"
        gallery = {"slug": slug, "url": f"{self.url}/g/{slug}", "title": title, "date_from": date_from,
                   "date_to": date_to, "expires_on": expires_on, "created_at": f"2026-12-0{self._counter % 9 + 1}T10:00:00+02:00",
                   "views": 0, "zip_downloads": 0, "photo_downloads": 0}
        gallery.update(extra)
        self.galleries[slug] = gallery
        self.photos[slug] = {}
        return self.public(gallery)

    def public(self, gallery: dict) -> dict:
        photos = self.photos.get(gallery["slug"], {})
        complete = [n for n, p in photos.items() if all(k in p for k in ("full", "view", "thumb"))]
        out = {k: v for k, v in gallery.items()}
        out["photos_count"] = out.get("photos_count", len(complete))
        out["bytes"] = sum(len(v) for p in photos.values() for k, v in p.items() if k != "taken_at")
        out["cover"] = out.get("cover", complete[0] if complete else None)
        return out

    def complete_names(self, slug: str) -> list[str]:
        return [n for n, p in self.photos[slug].items() if all(k in p for k in ("full", "view", "thumb"))]

    def days_from_today(self, n: int) -> str:
        return (self.today + timedelta(days=n)).isoformat()

    def close(self) -> None:
        if self.gate is not None:
            self.gate.set()
        self.httpd.shutdown()
        self.httpd.server_close()
