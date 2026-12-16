"""The gallery server: the app's API and the clients' pages (see API.md)."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Callable
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route
from zipstream import ZipStream

from . import pages
from .db import Database
from .settings import Settings
from .store import KINDS, MAX_FULL_BYTES, new_slug, photo_path, remove_gallery_files, remove_photo_files, valid_edition, valid_name, valid_slug
from .sweep import STALE_SECONDS, sweep, sweep_forever  # noqa: F401

log = logging.getLogger("gallery_server.app")
API_VERSION = "1"
SHORT_CACHE = "private, max-age=3600"
NO_STORE = "no-store"
PAGE_CACHE = "private, no-cache"  # a page must show new photos and dates at once
JPEG_MAGIC = b"\xff\xd8\xff"


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def api_json(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": NO_STORE})


def api_error(status: int, message: str) -> JSONResponse:
    return api_json({"error": message}, status)


def parse_date(value, field: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ApiError(400, f"{field} must be a date like 2026-12-03.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, f"{field} must be a real date like 2026-12-03.")


def parse_title(value) -> str:
    if not isinstance(value, str) or not (1 <= len(value.strip()) <= 120):
        raise ApiError(400, "title must be 1 to 120 characters.")
    return value.strip()


class SecurityHeaders:
    """Adds the no-index and referrer headers to every answer."""

    def __init__(self, app):
        self.app = app
        self.state = app.state

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send2(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((b"x-robots-tag", b"noindex, nofollow"))
                headers.append((b"referrer-policy", b"no-referrer"))
            await send(message)

        await self.app(scope, receive, send2)


def create_app(settings: Settings | None = None, today: Callable[[], date] | None = None,
               sweep_interval: float = 3600) -> Starlette:
    s = settings or Settings.from_env()
    zone = s.zone
    today_fn = today or (lambda: datetime.now(zone).date())
    s.photos_dir.mkdir(parents=True, exist_ok=True)
    s.incoming_dir.mkdir(parents=True, exist_ok=True)
    db = Database(s.db_path)
    if not s.public_base_url:
        log.warning("PUBLIC_BASE_URL is not set: share links are built from each request's own "
                    "scheme and Host header. Set PUBLIC_BASE_URL (for example "
                    "https://galleries.example.com) so links are always correct.")

    def today_iso() -> str:
        return today_fn().isoformat()

    # ---- helpers ------------------------------------------------------
    def check_auth(request: Request) -> None:
        if not s.key_ok:
            raise ApiError(503, "The server has no upload key set (UPLOAD_KEY must be at least 32 characters).")
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        ok = scheme.lower() == "bearer" and hmac.compare_digest(
            token.strip().encode("utf-8"), s.upload_key.encode("utf-8"))
        if not ok:
            raise ApiError(401, "Missing or wrong key.")

    def origin(request: Request) -> str:
        """The address share links are built on: PUBLIC_BASE_URL, else what the request itself says.
        Starlette's request.url already reflects uvicorn's proxy handling (--forwarded-allow-ips);
        this code never reads X-Forwarded-* itself. The Host header is client-supplied, which is why
        PUBLIC_BASE_URL is recommended."""
        if s.public_base_url:
            return s.public_base_url
        netloc = request.url.netloc
        if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", netloc):
            server = request.scope.get("server") or ("localhost", None)
            netloc = f"{server[0]}:{server[1]}" if server[1] else str(server[0])
        return f"{request.url.scheme}://{netloc}"

    def gallery_json(request: Request, g: dict, photos: bool = False) -> dict:
        out = {
            "slug": g["slug"], "url": f"{origin(request)}/g/{g['slug']}", "title": g["title"],
            "date_from": g["date_from"], "date_to": g["date_to"], "expires_on": g["expires_on"],
            "created_at": g["created_at"], "photos_count": g["photos_count"], "bytes": g["bytes"],
            "views": g["views"], "zip_downloads": g["zip_downloads"],
            "photo_downloads": g["photo_downloads"], "cover": g["cover"],
        }
        if photos:
            out["photos"] = [
                {"name": p["name"], "taken_at": p["taken_at"], "bytes": p["bytes"],
                 "complete": p["complete"]} for p in db.photos(g["slug"])]
        return out

    def live_gallery(slug: str):
        g = db.gallery(slug, today_iso()) if valid_slug(slug) else None
        if g is None:
            raise ApiError(404, "No such gallery.")
        return g

    async def api(request: Request, fn):
        try:
            check_auth(request)
            return await fn(request)
        except ApiError as e:
            return api_error(e.status, e.message)

    async def read_json(request: Request) -> dict:
        try:
            data = json.loads(await request.body())
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "The body must be JSON.")
        if not isinstance(data, dict):
            raise ApiError(400, "The body must be a JSON object.")
        return data

    # ---- API ----------------------------------------------------------
    async def status(request):
        async def go(request):
            def work():
                return {"version": API_VERSION, "used_bytes": db.used_bytes(),
                        "free_bytes": shutil.disk_usage(s.data_dir).free,
                        "galleries": db.gallery_count(today_iso())}
            return api_json(await run_in_threadpool(work))
        return await api(request, go)

    async def create_gallery(request):
        async def go(request):
            data = await read_json(request)
            title = parse_title(data.get("title"))
            d_from = parse_date(data.get("date_from"), "date_from")
            d_to = parse_date(data.get("date_to"), "date_to")
            exp = parse_date(data.get("expires_on"), "expires_on")
            if d_to < d_from:
                raise ApiError(400, "date_to cannot be before date_from.")
            if exp < today_fn():
                raise ApiError(400, "expires_on cannot be in the past.")

            def work():
                created = datetime.now(zone).isoformat(timespec="seconds")
                for _ in range(10):
                    slug = new_slug()
                    if db.create_gallery(slug, title, d_from.isoformat(), d_to.isoformat(),
                                         exp.isoformat(), created):
                        return db.gallery(slug, None)
                raise ApiError(500, "Could not make a new link.")
            g = await run_in_threadpool(work)
            return api_json(gallery_json(request, g), 201)
        return await api(request, go)

    async def list_galleries(request):
        async def go(request):
            gs = await run_in_threadpool(db.galleries, today_iso())
            return api_json({"galleries": [gallery_json(request, g) for g in gs]})
        return await api(request, go)

    async def get_gallery(request):
        async def go(request):
            def work():
                g = live_gallery(request.path_params["slug"])
                return gallery_json(request, g, photos=True)
            return api_json(await run_in_threadpool(work))
        return await api(request, go)

    async def patch_gallery(request):
        async def go(request):
            slug = request.path_params["slug"]
            live_gallery(slug)
            data = await read_json(request)
            fields = {}
            if "title" in data:
                fields["title"] = parse_title(data["title"])
            for k in ("date_from", "date_to", "expires_on"):
                if k in data:
                    fields[k] = parse_date(data[k], k).isoformat()

            def work():
                g = live_gallery(slug)
                new_from = fields.get("date_from", g["date_from"])
                new_to = fields.get("date_to", g["date_to"])
                if new_to < new_from:
                    raise ApiError(400, "date_to cannot be before date_from.")
                if "expires_on" in fields and fields["expires_on"] < today_iso():
                    raise ApiError(400, "expires_on cannot be in the past.")
                db.update_gallery(slug, fields)
                return gallery_json(request, db.gallery(slug, None))
            return api_json(await run_in_threadpool(work))
        return await api(request, go)

    async def delete_gallery(request):
        async def go(request):
            slug = request.path_params["slug"]

            def work():
                live_gallery(slug)
                # tombstone first: from here on the gallery is gone for everyone
                if not db.tombstone(slug, datetime.now(zone).isoformat(timespec="seconds")):
                    raise ApiError(404, "No such gallery.")
                if remove_gallery_files(s.photos_dir, slug):
                    db.delete_gallery(slug)
                else:  # the sweep retries until the files are gone
                    log.warning("delete: files of gallery %s could not be removed; kept for retry", slug)
            await run_in_threadpool(work)
            return Response(status_code=204, headers={"Cache-Control": NO_STORE})
        return await api(request, go)

    def supersede(slug: str, name: str, old: str) -> None:
        """The files of the edition just replaced stay a day (a zip being sent may still read them), counted
        from now; the sweep removes them."""
        for kind in KINDS:
            try:
                os.utime(photo_path(s.photos_dir, slug, kind, name, old or None))
            except OSError:
                pass

    def plain_again(slug: str, name: str, edition: str) -> None:
        for kind in KINDS:
            try:
                os.replace(photo_path(s.photos_dir, slug, kind, name, edition),
                           photo_path(s.photos_dir, slug, kind, name))
            except OSError:
                pass
        db.clear_edition(slug, name)

    async def put_photo(request):
        async def go(request):
            slug = request.path_params["slug"]
            name = request.path_params["name"]
            kind = request.path_params["kind"]
            await run_in_threadpool(live_gallery, slug)
            if not valid_name(name):
                raise ApiError(400, "That photo name is not allowed.")
            if kind not in KINDS:
                raise ApiError(400, "The kind must be full, view or thumb.")
            taken = None
            raw = request.headers.get("x-taken-at")
            if raw:
                try:
                    taken = datetime.fromisoformat(raw.strip())
                    if taken.tzinfo is None:
                        taken = taken.replace(tzinfo=zone)
                except ValueError:
                    raise ApiError(400, "X-Taken-At must be an ISO 8601 time.")
            edition = request.headers.get("x-edition")
            if edition is not None and not valid_edition(edition):
                raise ApiError(400, "X-Edition must be 16 to 32 lowercase hex characters.")
            too_big = ApiError(413, "That file is over 60 MB.")
            declared = request.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > MAX_FULL_BYTES:
                raise too_big
            s.incoming_dir.mkdir(parents=True, exist_ok=True)
            tmp = s.incoming_dir / uuid.uuid4().hex
            total = 0
            head = b""
            try:
                with open(tmp, "wb") as f:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_FULL_BYTES:
                            raise too_big
                        if len(head) < 3:
                            head = (head + chunk[:3])[:3]
                        f.write(chunk)
                if head != JPEG_MAGIC:
                    raise ApiError(415, "That is not a JPEG file.")
                dest = photo_path(s.photos_dir, slug, kind, name, edition)

                def finish():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if edition is None:
                        shown = (db.photo(slug, name) or {}).get("edition")
                        if shown:
                            # Restore plain names before publishing the legacy upload, or the old file wins.
                            plain_again(slug, name, shown)
                        os.replace(tmp, dest)
                        complete = db.set_photo_kind(slug, name, kind, total, taken)
                    else:
                        with db.edition_write() as c:
                            os.replace(tmp, dest)
                            done = db.stage_kind(c, s.photos_dir, slug, name, kind, edition, total, taken)
                            if done is not None and done[0]:
                                supersede(slug, name, done[1])
                            complete = None if done is None else done[0]
                    if complete is None:  # the gallery was deleted (or tombstoned) while we uploaded
                        remove_gallery_files(s.photos_dir, slug)
                        raise ApiError(404, "No such gallery.")
                    return complete
                complete = await run_in_threadpool(finish)
            finally:
                try:
                    tmp.unlink()
                except FileNotFoundError:
                    pass
            return api_json({"name": name, "kind": kind, "bytes": total, "complete": complete})
        return await api(request, go)

    async def delete_photo(request):
        async def go(request):
            slug = request.path_params["slug"]
            name = request.path_params["name"]

            def work():
                live_gallery(slug)
                if not valid_name(name):
                    raise ApiError(400, "That photo name is not allowed.")
                if db.photo(slug, name) is None:
                    raise ApiError(404, "No such photo.")
                # files first: the record stays (so the client can retry) if one cannot be removed
                if not remove_photo_files(s.photos_dir, slug, name):
                    raise ApiError(500, "The photo's files could not be removed; try again.")
                db.delete_photo(slug, name)
            await run_in_threadpool(work)
            return Response(status_code=204, headers={"Cache-Control": NO_STORE})
        return await api(request, go)

    # ---- clients' pages -------------------------------------------------
    def gone_html() -> Response:
        return Response(pages.gone_page(s.site_name, s.site_tagline, s.contact_email), status_code=404,
                        media_type="text/html", headers={"Cache-Control": NO_STORE})

    def not_found() -> Response:
        return PlainTextResponse("Not found", status_code=404, headers={"Cache-Control": NO_STORE})

    async def gallery_page(request):
        slug = request.path_params["slug"]

        def work():
            g = db.gallery(slug, today_iso()) if valid_slug(slug) else None
            if g is None:
                return None
            if request.method == "GET":
                db.count(slug, "views")
            return g, db.photos(slug, complete_only=True)
        found = await run_in_threadpool(work)
        if found is None:
            return gone_html()
        g, photos = found
        html = pages.gallery_page(
            site_name=s.site_name, tagline=s.site_tagline, gallery=g, photos=photos,
            total_full_bytes=g["full_bytes"], expires=date.fromisoformat(g["expires_on"]),
            date_from=date.fromisoformat(g["date_from"]), date_to=date.fromisoformat(g["date_to"]))
        return Response(html, media_type="text/html", headers={"Cache-Control": PAGE_CACHE})

    def serve_photo(kind: str):
        async def handler(request):
            slug, name = request.path_params["slug"], request.path_params["name"]
            if not valid_slug(slug) or not valid_name(name):
                return not_found()

            def work():
                if db.gallery(slug, today_iso()) is None:
                    return False
                p = db.photo(slug, name)
                if p is None or not p["complete"]:
                    return False
                if kind == "full" and request.method == "GET":
                    db.count(slug, "photo_downloads")
                return p["edition"] or None
            shown = await run_in_threadpool(work)
            if shown is False:
                return not_found()
            path = photo_path(s.photos_dir, slug, kind, name, shown)
            if not path.is_file():
                return not_found()
            kw = {}
            if kind == "full":
                kw = {"filename": name, "content_disposition_type": "attachment"}
            return FileResponse(path, media_type="image/jpeg",
                                headers={"Cache-Control": SHORT_CACHE}, **kw)
        return handler

    async def all_zip(request):
        slug = request.path_params["slug"]

        def work():
            g = db.gallery(slug, today_iso()) if valid_slug(slug) else None
            if g is None:
                return None
            photos = db.photos(slug, complete_only=True)
            if photos and request.method == "GET":
                db.count(slug, "zip_downloads")
            return g, photos
        found = await run_in_threadpool(work)
        if found is None or not found[1]:
            return not_found()
        g, photos = found
        zs = build_zip([(photo_path(s.photos_dir, slug, "full", p["name"], p["edition"]), p["name"])
                       for p in photos])
        title = re.sub(r"[\x00-\x1f\x7f/\\\"]", "_", g["title"]).strip() or "photos"
        filename = f"{title} {g['date_from']}.zip"
        ascii_name = re.sub(r"[^A-Za-z0-9 ._()+-]", "_", filename)
        disposition = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename, safe="")}'
        return StreamingResponse(zs, media_type="application/zip", headers={
            "Content-Length": str(len(zs)), "Content-Disposition": disposition,
            "Cache-Control": NO_STORE})

    async def healthz(request):
        return PlainTextResponse("ok", headers={"Cache-Control": NO_STORE})

    async def robots(request):
        return PlainTextResponse("User-agent: *\nDisallow: /\n", headers={"Cache-Control": SHORT_CACHE})

    # ---- wiring ---------------------------------------------------------
    async def http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            msg = "Not found." if exc.status_code == 404 else "That method is not allowed here."
            return api_error(exc.status_code, msg)
        headers = {"Cache-Control": NO_STORE}
        if exc.headers:
            headers.update(exc.headers)
        return PlainTextResponse("Not found" if exc.status_code == 404 else exc.detail,
                                 status_code=exc.status_code, headers=headers)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(sweep_forever(
            lambda: sweep(db, s.photos_dir, today_fn()), sweep_interval))
        try:
            yield
        finally:
            task.cancel()

    P = "/api/v1/galleries/{slug}"
    routes = [
        Route("/healthz", healthz),
        Route("/robots.txt", robots),
        Route("/api/v1/status", status),
        Route("/api/v1/galleries", create_gallery, methods=["POST"]),
        Route("/api/v1/galleries", list_galleries, methods=["GET"]),
        Route(P, get_gallery, methods=["GET"]),
        Route(P, patch_gallery, methods=["PATCH"]),
        Route(P, delete_gallery, methods=["DELETE"]),
        Route(P + "/photos/{name:path}/{kind}", put_photo, methods=["PUT"]),
        Route(P + "/photos/{name:path}", delete_photo, methods=["DELETE"]),
        Route("/g/{slug}", gallery_page),
        Route("/g/{slug}/all.zip", all_zip),
        Route("/g/{slug}/thumb/{name:path}", serve_photo("thumb")),
        Route("/g/{slug}/view/{name:path}", serve_photo("view")),
        Route("/g/{slug}/full/{name:path}", serve_photo("full")),
    ]
    app = Starlette(routes=routes, lifespan=lifespan,
                    exception_handlers={HTTPException: http_error})
    app.state.settings, app.state.db = s, db
    app.state.today = today_fn
    return SecurityHeaders(app)


def build_zip(files: list[tuple]) -> ZipStream:
    """A stored (uncompressed) zip of (path, arcname) pairs whose length is known in advance.
    zipstream-ng writes ZIP64 records itself when a size or the entry count needs them."""
    zs = ZipStream(sized=True)
    for path, arcname in files:
        zs.add_path(path, arcname)
    return zs


class _LazyApp:
    """Builds the real app on first use, so importing this module touches no disk."""

    def __init__(self):
        self._app = None
        # Read (and validate) the environment at import, so a bad value stops uvicorn at start-up.
        self._settings = Settings.from_env()

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(self._settings)
        await self._app(scope, receive, send)


app = _LazyApp()
