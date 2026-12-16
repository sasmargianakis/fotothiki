"""A small client for the gallery server's API (gallery-server/API.md). No Qt, standard library only.

One class, ``GalleryClient``; every failure is a ``GalleryError`` with a plain-English message and the HTTP
status (0 when the server could not be reached at all). Uploading a photo file retries network errors and
5xx answers with a growing pause; 4xx answers never retry, because asking again gives the same answer.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from .. import __version__

KINDS = ("full", "view", "thumb")
BACKOFF = (2.0, 5.0, 10.0, 20.0, 30.0)  # seconds to wait before each retry of a PUT
TIMEOUT = 15.0  # seconds for a call with a small body
UPLOAD_TIMEOUT = 90.0  # seconds without any progress on a photo file
CANT_REACH = "Can't reach the server."
BAD_KEY = "The key was not accepted."
# Cloudflare in front of the server refuses Python's own "Python-urllib/3.x" with 403.
USER_AGENT = f"fotothiki/{__version__}"


class GalleryError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status

    @property
    def unreachable(self) -> bool:
        """True when nothing came back (no connection, timeout) or the server itself failed (5xx)."""
        return self.status == 0 or self.status >= 500


class Cancelled(GalleryError):
    def __init__(self) -> None:
        super().__init__("Cancelled.", 0)

    @property
    def unreachable(self) -> bool:
        return False


def normalize_address(text: str) -> str:
    """The server's address as ``https://host[:port]``. Raises ``ValueError`` with a plain sentence.

    Only https is accepted, except for http on this computer (localhost, 127.0.0.1), for testing."""
    text = text.strip()
    if not text:
        raise ValueError("Type the server's address.")
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host = parts.hostname or ""
    if parts.scheme not in ("https", "http") or not host:
        raise ValueError("The address should look like https://galleries.example.com")
    if parts.scheme == "http" and host not in ("localhost", "127.0.0.1"):
        raise ValueError("The address must start with https://")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("The address has a port that is not a number.") from None
    shown_host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown_host}" + (f":{port}" if port else "")


REDIRECTED = "The server sent the app to another address; nothing was sent there."


def _origin_of(url: str) -> tuple[str, str, int]:
    parts = urllib.parse.urlsplit(url)
    scheme = (parts.scheme or "").lower()
    try:
        port = parts.port or {"http": 80, "https": 443}.get(scheme, 0)
    except ValueError:
        port = -1
    return scheme, (parts.hostname or "").lower(), port


def redirect_allowed(from_url: str, to_url: str) -> bool:
    """A redirect may be followed only when it stays on the same origin (scheme, host, port); so an https
    address never turns into http and the key never goes to another host."""
    return _origin_of(from_url) == _origin_of(to_url)


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        target = urllib.parse.urljoin(req.full_url, newurl)
        if not redirect_allowed(req.full_url, target):
            raise GalleryError(REDIRECTED, code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class GalleryClient:
    def __init__(
        self,
        base_url: str,
        key: str,
        *,
        timeout: float = TIMEOUT,
        upload_timeout: float = UPLOAD_TIMEOUT,
        backoff: tuple[float, ...] = BACKOFF,
        sleep: Callable[[float], None] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._key = key
        self._timeout = timeout
        self._upload_timeout = upload_timeout
        self._backoff = tuple(backoff)
        self._opener = urllib.request.build_opener(_SameOriginRedirects)
        self._sleep = sleep  # tests pass a no-op; the default waits on the cancel event

    # ---- plumbing -------------------------------------------------------------------------------
    def _request(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None,
                 timeout: float | None = None, auth: bool = True) -> bytes:
        request = urllib.request.Request(self.base_url + path, data=body, method=method)
        request.add_header("User-Agent", USER_AGENT)
        if auth:
            request.add_header("Authorization", f"Bearer {self._key}")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with self._opener.open(request, timeout=timeout or self._timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
            raise GalleryError(CANT_REACH, 0) from None

    @staticmethod
    def _http_error(exc: urllib.error.HTTPError) -> GalleryError:
        message = ""
        try:
            data = json.loads(exc.read().decode("utf-8"))
            if isinstance(data, dict) and isinstance(data.get("error"), str):
                message = data["error"]
        except (OSError, ValueError, http.client.HTTPException):
            pass
        if exc.code == 401:
            message = BAD_KEY
        elif not message:
            message = "The server had a problem." if exc.code >= 500 else f"The server refused the request ({exc.code})."
        return GalleryError(message, exc.code)

    def _json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if payload is not None else None
        raw = self._request(method, path, body, headers)
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise GalleryError("The server's answer was not understood.", 0) from None

    @staticmethod
    def _quote(name: str) -> str:
        return urllib.parse.quote(name, safe="")

    # ---- the API ----------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return self._json("GET", "/api/v1/status")

    def list(self) -> list[dict[str, Any]]:
        return self._json("GET", "/api/v1/galleries")["galleries"]

    def get(self, slug: str) -> dict[str, Any]:
        return self._json("GET", f"/api/v1/galleries/{self._quote(slug)}")

    def create(self, title: str, date_from: str, date_to: str, expires_on: str) -> dict[str, Any]:
        return self._json("POST", "/api/v1/galleries", {
            "title": title, "date_from": date_from, "date_to": date_to, "expires_on": expires_on})

    def patch(self, slug: str, **fields: str) -> dict[str, Any]:
        return self._json("PATCH", f"/api/v1/galleries/{self._quote(slug)}", fields)

    def delete(self, slug: str) -> None:
        self._json("DELETE", f"/api/v1/galleries/{self._quote(slug)}")

    def delete_photo(self, slug: str, name: str) -> None:
        self._json("DELETE", f"/api/v1/galleries/{self._quote(slug)}/photos/{self._quote(name)}")

    def put_photo(self, slug: str, name: str, kind: str, data: bytes, taken_at: str = "",
                  cancel: threading.Event | None = None, edition: str = "") -> dict[str, Any]:
        """Send one file of a photo. Network errors and 5xx answers are tried again after the pauses in
        ``backoff``; the last error is raised when they run out. A set ``cancel`` stops between attempts.
        ``edition``: the same token on all three files of one version of the photo; a server that knows it shows
        the new files only once all three are there (an older server ignores it)."""
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        path = f"/api/v1/galleries/{self._quote(slug)}/photos/{self._quote(name)}/{kind}"
        headers = {"Content-Type": "image/jpeg"}
        if taken_at:
            headers["X-Taken-At"] = taken_at
        if edition:
            headers["X-Edition"] = edition
        attempt = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                raw = self._request("PUT", path, data, headers, timeout=self._upload_timeout)
                return json.loads(raw.decode("utf-8")) if raw else {}
            except GalleryError as exc:
                if not exc.unreachable or attempt >= len(self._backoff):
                    raise
            self._pause(self._backoff[attempt], cancel)
            attempt += 1

    def _pause(self, seconds: float, cancel: threading.Event | None) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
        elif cancel is not None:
            cancel.wait(seconds)
        else:
            time.sleep(seconds)

    # ---- the public pages (no key) ---------------------------------------------------------------------
    def thumb(self, slug: str, name: str) -> bytes:
        """The cover picture's small JPEG, from the clients' page (no key needed)."""
        return self._request("GET", f"/g/{self._quote(slug)}/thumb/{self._quote(name)}", auth=False)
