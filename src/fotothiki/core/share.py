"""Sharing photos as a gallery: the three JPEGs per photo, the size estimate and the upload run. No Qt.

Each photo is rendered exactly as Export renders it (``export.render_photo``), then cut into three JPEGs
in memory: ``full`` (the file clients download), ``view`` (what the page shows) and ``thumb`` (the grid).
They carry the sRGB profile and the date the photo was taken (so phones sort them) and nothing else: no
GPS, no camera data. Rendering runs on a few threads ahead of the upload, which is one request at a time:
a slow home connection gains nothing from parallel uploads.
"""

from __future__ import annotations

import io
import threading
import uuid
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from . import cloud, galleries
from .develop import EditSettings
from .export import default_workers, render_photo, srgb_icc_profile
from .galleries import SIZE_LARGE, Record
from .galleryclient import Cancelled, GalleryClient, GalleryError
from .importer import date_taken

LARGE_PX, VIEW_PX, THUMB_PX = 3840, 2048, 640
QUALITY_FULL, QUALITY_VIEW, QUALITY_THUMB = 90, 85, 80
_BYTES_PER_PIXEL = 0.2     # a q90 trip photo (sea and sky): measured 0.14–0.21 on the user's ARW files
_EXTRA_BYTES = 450_000     # the view and thumb files of one photo (measured 0.35–0.5 MB)
_TYPICAL = (6000, 4000)    # what a photo is taken to be before its size is known

_LANCZOS = Image.Resampling.LANCZOS
_EXIF_IFD, _DATE_ORIGINAL = 0x8769, 0x9003


# ---------------------------------------------------------------------------
# Making the files
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ShareFiles:
    full: bytes
    view: bytes
    thumb: bytes
    size: tuple[int, int]  # of the full file

    @property
    def total(self) -> int:
        return len(self.full) + len(self.view) + len(self.thumb)


def fit_long_edge(image: Image.Image, px: int) -> Image.Image:
    """``image`` scaled down so its long edge is ``px``; a picture that is smaller is never enlarged."""
    long_edge = max(image.size)
    if long_edge <= px:
        return image
    scale = px / long_edge
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), _LANCZOS)


def _jpeg(image: Image.Image, quality: int, taken: datetime | None) -> bytes:
    options: dict[str, Any] = dict(format="JPEG", quality=quality, optimize=True, icc_profile=srgb_icc_profile())
    if taken is not None:
        exif = Image.Exif()
        exif[_EXIF_IFD] = {_DATE_ORIGINAL: taken.strftime("%Y:%m:%d %H:%M:%S")}
        options["exif"] = exif
    buffer = io.BytesIO()
    image.save(buffer, **options)
    return buffer.getvalue()


def make_files(image: Image.Image, size: str, taken: datetime | None) -> ShareFiles:
    """The three JPEGs of one rendered photo. ``size`` is ``large`` (3840 px long edge) or ``full``."""
    full_image = fit_long_edge(image, LARGE_PX) if size == SIZE_LARGE else image
    view_image = fit_long_edge(full_image, VIEW_PX)
    thumb_image = fit_long_edge(view_image, THUMB_PX)
    return ShareFiles(
        full=_jpeg(full_image, QUALITY_FULL, taken),
        view=_jpeg(view_image, QUALITY_VIEW, taken),
        thumb=_jpeg(thumb_image, QUALITY_THUMB, taken),
        size=full_image.size,
    )


def render_share_files(photo: Path, settings: EditSettings, size: str, taken: datetime | None) -> ShareFiles:
    return make_files(render_photo(photo, settings), size, taken)


# ---------------------------------------------------------------------------
# Estimating
# ---------------------------------------------------------------------------
def estimate_photo_bytes(source_size: tuple[int, int] | None, size: str) -> int:
    """About what one photo will upload: output pixels at 0.3 bytes each, plus the view and thumb files."""
    width, height = source_size or _TYPICAL
    if size == SIZE_LARGE and max(width, height) > LARGE_PX:
        scale = LARGE_PX / max(width, height)
        width, height = round(width * scale), round(height * scale)
    return int(width * height * _BYTES_PER_PIXEL) + _EXTRA_BYTES


def estimate_text(count: int, source_size: tuple[int, int] | None, size: str) -> str:
    """The footer of the dialog: ``6 photos · about 18 MB to upload``."""
    if count == 0:
        return "No photos to share"
    total = count * estimate_photo_bytes(source_size, size)
    return f"{galleries.plural(count, 'photo')} · about {_mb(total)} to upload"


def _mb(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1_000_000_000 else f"{max(1, round(n / 1e6))} MB"


def progress_text(done: int, total: int, bytes_done: int, bytes_total: int) -> str:
    """``Uploading 3 of 6 · 9 of 18 MB``."""
    shown = min(done + 1, total)
    unit = 1e9 if bytes_total >= 1_000_000_000 else 1e6
    suffix = "GB" if unit == 1e9 else "MB"
    fmt = "{:.1f}" if unit == 1e9 else "{:.0f}"
    return f"Uploading {shown} of {total} · {fmt.format(bytes_done / unit)} of {fmt.format(bytes_total / unit)} {suffix}"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
@dataclass
class SharePhoto:
    path: Path
    settings: EditSettings


@dataclass
class ShareRequest:
    photos: list[SharePhoto]
    size: str = SIZE_LARGE
    title: str = ""           # a new gallery
    days: int = galleries.DEFAULT_DAYS
    slug: str = ""            # add to this gallery (empty: make a new one)

    @property
    def adding(self) -> bool:
        return bool(self.slug)


DONE, STOPPED, CANCELLED, FAILED = "done", "stopped", "cancelled", "failed"


@dataclass
class ShareResult:
    state: str
    slug: str = ""
    title: str = ""
    url: str = ""
    expires_on: str = ""
    total: int = 0
    online: int = 0
    failed: list[tuple[Path, str]] = field(default_factory=list)
    message: str = ""
    adding: bool = False


Progress = Callable[[int, int, int, int], None]  # photos done, photos, bytes done, bytes expected


class ShareRun:
    """One sharing job. ``run()`` does it; after a ``STOPPED`` result, ``run()`` again carries on: it asks the
    server which photos are complete and sends only the others."""

    def __init__(
        self,
        client: GalleryClient,
        record: Record,
        request: ShareRequest,
        *,
        progress: Progress | None = None,
        workers: int | None = None,
        render: Callable[[Path, EditSettings, str, datetime | None], ShareFiles] = render_share_files,
        taken_of: Callable[[Path], datetime] = date_taken,
        today: Callable[[], date] = date.today,
    ):
        self._client, self._record, self.request = client, record, request
        self._progress, self._render, self._taken_of, self._today = progress, render, taken_of, today
        self._workers = workers or default_workers()
        self._cancel = threading.Event()
        self.slug = request.slug
        self.title = request.title.strip() or galleries.DEFAULT_TITLE
        self.url = ""
        self.expires_on = ""
        self.names: dict[Path, str] = {}
        self.done: set[Path] = set()
        self.failed: list[tuple[Path, str]] = []
        self._taken: dict[Path, datetime] = {}
        self._known: dict[Path, int] = {}  # bytes of each photo whose files have been made
        self._created = False
        self._prepared = False
        self._server_names: set[str] = set()
        self._first_size: tuple[int, int] | None = None

    # ---- control -------------------------------------------------------------------------------
    def cancel(self) -> None:
        self._cancel.set()

    @property
    def created(self) -> bool:
        """True when this run made the gallery (so it may take it away again)."""
        return self._created

    @property
    def paths(self) -> list[Path]:
        return [p.path for p in self.request.photos]

    # ---- progress ------------------------------------------------------------------------------
    def _emit(self) -> None:
        if self._progress is None:
            return
        paths = self.paths
        known = [self._known[p] for p in paths if p in self._known]
        guess = int(sum(known) / len(known)) if known else estimate_photo_bytes(self._first_size, self.request.size)
        total = sum(self._known.get(p, guess) for p in paths)
        done_bytes = sum(self._known.get(p, 0) for p in self.done)
        self._progress(len(self.done), len(paths), done_bytes, total)

    # ---- preparing ------------------------------------------------------------------------------
    def _prepare(self) -> None:
        request = self.request
        for photo in request.photos:
            if photo.path not in self._taken:
                self._taken[photo.path] = self._taken_of(cloud.original_path(photo.path))
        days = [t.date() for t in self._taken.values()] or [self._today()]
        first, last = min(days), max(days)
        if not self.slug:
            made = self._client.create(self.title, first.isoformat(), last.isoformat(),
                                       galleries.expiry_date(self._today(), request.days).isoformat())
            self.slug, self._created = made["slug"], True
            self._record.remember(made)
            self._record.save()
            self._server_names = set()
        else:
            current = self._client.get(self.slug)
            self._record.remember(current)
            self._record.save()
            self._server_names = {p["name"].lower() for p in current.get("photos", [])}
            wider = {}
            old_first = galleries.parse_day(current.get("date_from", ""))
            old_last = galleries.parse_day(current.get("date_to", ""))
            if old_first is None or first < old_first:
                wider["date_from"] = first.isoformat()
            if old_last is None or last > old_last:
                wider["date_to"] = last.isoformat()
            if wider:
                current = self._client.patch(self.slug, **wider)
                self._record.remember(current)
            made = current
        self.title, self.url = made.get("title", self.title), made.get("url", "")
        self.expires_on = made.get("expires_on", "")
        self._assign_names()
        self._prepared = True

    def _assign_names(self) -> None:
        """Each photo's uploaded name. A photo shared into this gallery before keeps its name (and so
        replaces itself); another photo with the same stem gets -2, -3 ... ."""
        mine = {str(p): p for p in self.paths}
        recorded = self._record.sources(self.slug)
        taken = {name.lower() for src, name in recorded.items() if src not in mine}
        taken |= {n for n in self._server_names if n not in {v.lower() for v in recorded.values()}}
        for src, path in mine.items():
            if src in recorded:
                self.names[path] = recorded[src]
                taken.add(recorded[src].lower())
        for path in self.paths:
            if path not in self.names:
                name = galleries.upload_name(path.stem, taken)
                self.names[path] = name
                taken.add(name.lower())

    def _drop_incomplete(self) -> None:
        """On a second run: forget the photos the server does not have complete."""
        current = self._client.get(self.slug)
        complete = {p["name"] for p in current.get("photos", []) if p.get("complete")}
        self.done = {p for p in self.done if self.names[p] in complete}

    # ---- the run ------------------------------------------------------------------------------
    def run(self) -> ShareResult:
        self._cancel.clear()
        try:
            if not self._prepared:
                self._prepare()
            else:
                self._drop_incomplete()
            return self._upload_all()
        except Cancelled:
            return self._finish(CANCELLED)
        except GalleryError as exc:
            return self._error(exc)

    def _error(self, exc: GalleryError) -> ShareResult:
        if exc.unreachable:
            return self._finish(STOPPED)
        return self._finish(FAILED, exc.message)

    def _upload_all(self) -> ShareResult:
        todo = [p for p in self.paths if p not in self.done and p not in {f[0] for f in self.failed}]
        self._emit()
        queue: deque[tuple[Path, Future]] = deque()
        pending = iter(todo)
        pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="fotothiki-share")
        settings = {p.path: p.settings for p in self.request.photos}

        def feed() -> None:
            while len(queue) < self._workers and not self._cancel.is_set():
                path = next(pending, None)
                if path is None:
                    return
                queue.append((path, pool.submit(self._make, path, settings[path])))

        try:
            feed()
            while queue:
                path, future = queue.popleft()
                try:
                    files = future.result()
                except Cancelled:
                    break
                except Exception as exc:  # noqa: BLE001 - one bad photo never stops the others
                    self.failed.append((path, str(exc) or type(exc).__name__))
                    feed()
                    continue
                self._known[path] = files.total
                self._emit()
                if self._cancel.is_set():
                    break
                try:
                    self._send(path, files)
                except Cancelled:
                    raise
                except GalleryError as exc:
                    if exc.unreachable or exc.status in (401, 403, 404):
                        raise
                    self.failed.append((path, exc.message))
                del files
                feed()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        return self._finish(CANCELLED if self._cancel.is_set() else DONE)

    def _make(self, path: Path, settings: EditSettings) -> ShareFiles:
        if self._cancel.is_set():
            raise Cancelled()
        files = self._render(path, settings, self.request.size, self._taken.get(path))
        if self._first_size is None:
            self._first_size = files.size
        return files

    def _send(self, path: Path, files: ShareFiles) -> None:
        name = self.names[path]
        taken = self._taken[path].astimezone().isoformat(timespec="seconds")
        edition = uuid.uuid4().hex  # the server shows these three files together, or keeps the old ones
        for kind in ("thumb", "view", "full"):
            data = getattr(files, kind)
            self._client.put_photo(self.slug, name, kind, data, taken, self._cancel, edition)
        self.done.add(path)
        self._record.set_source(self.slug, path, name)
        self._record.save()
        self._emit()

    # ---- the end ------------------------------------------------------------------------------
    def _finish(self, state: str, message: str = "") -> ShareResult:
        total, online = len(self.paths), len(self.done)
        if self._created and online == 0 and state in (CANCELLED, FAILED, DONE) and self.slug:
            self._discard()  # a new gallery with nothing in it is not kept
            if state == DONE:
                state, message = FAILED, "None of the photos could be shared."
        if state == DONE and self.failed and online == 0:
            state = FAILED
        result = ShareResult(state=state, slug=self.slug, title=self.title, url=self.url, expires_on=self.expires_on,
                             total=total, online=online, failed=list(self.failed), message=message,
                             adding=self.request.adding)
        if state == STOPPED:
            result.message = f"Stopped: can't reach the server. {online} of {total} photos are online."
        elif state == DONE and self.failed:
            result.message = f"{galleries.plural(len(self.failed), 'photo')} could not be shared."
        return result

    def _discard(self) -> None:
        try:
            self._client.delete(self.slug)
        except GalleryError:
            pass
        self._record.forget(self.slug)
        self._record.save()
        self.slug = ""
