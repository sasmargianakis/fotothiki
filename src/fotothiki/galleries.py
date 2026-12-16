"""The one object every shared-gallery widget talks to.

It owns the server settings, the list of galleries, and the one upload job at a time. Network work runs on
worker threads that only emit signals of a small relay living on the GUI thread; the manager applies the
results there. Nothing touches the network at construction: the Shared galleries page asks for a refresh
when it is first shown.
"""

from __future__ import annotations

import hashlib
import itertools
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from .core import galleries as g
from .core import share
from .core.galleries import GalleryConfig, Record
from .core.galleryclient import GalleryClient, GalleryError, normalize_address
from .core.paths import cache_dir
from .relay_guard import RelayGuard
from .originals import Batch, Originals, left_out
from .core.share import ShareRequest, ShareResult, ShareRun

SHUTDOWN_WAIT = 20.0

NONE, UNKNOWN, OK, UNREACHABLE, BAD_KEY = "none", "unknown", "ok", "unreachable", "badkey"
IDLE, RUNNING, FINISHED = "idle", "running", "finished"

ClientFactory = Callable[[str, str], Any]


class _Relay(QObject):
    task = Signal(str, bool, str, object)  # kind, ok, message, payload
    progress = Signal(int, int, int, int)
    finished = Signal(int, object)         # job serial, ShareResult


class GalleryManager(QObject):
    changed = Signal()                      # settings, connection or the list changed
    jobChanged = Signal()                   # the job started, moved on, finished or was cleared
    progressChanged = Signal(int, int, int, int)  # photos done, photos, bytes done, bytes expected
    checkFinished = Signal(object, bool, str, object)  # token, ok, message, status dict (the Connect dialog's test)
    taskFinished = Signal(str, bool, str)         # "keep", "delete": kind, ok, message
    thumbReady = Signal(str)                      # slug

    def __init__(self, parent: QObject | None = None, client_factory: ClientFactory | None = None,
                 record: Record | None = None, today: Callable[[], date] = date.today):
        super().__init__(parent)
        self._factory = client_factory or (lambda address, key: GalleryClient(address, key))
        self.record = record or Record()
        self.today = today
        self._config = g.load_config()
        self._relay = _Relay(self)
        self._guard = RelayGuard(self._relay)
        self._relay.task.connect(self._on_task)
        self._relay.progress.connect(self._on_progress)
        self._relay.finished.connect(self._on_finished)
        self._galleries: list[dict[str, Any]] = self.record.cached_list()
        self._stale = True
        self._used_bytes: int | None = None
        self._connection = UNKNOWN if self.configured else NONE
        self._refreshing = False
        self._refresh_again = False
        self._threads: list[threading.Thread] = []
        self._serial = itertools.count(1)
        self._job_serial = 0
        self.originals: Originals | None = None
        self._batch: Batch | None = None
        self.bringing = ""
        self._missing: dict[Path, str] = {}
        self._job: ShareRun | None = None
        self._state = IDLE
        self._result: ShareResult | None = None
        self._progress = (0, 0, 0, 0)
        self._request: ShareRequest | None = None
        self._thumbs: set[str] = set()
        self._check_tokens: dict[str, Any] = {}
        self._dialog_open = False

    def _emit(self, name: str, *args: Any) -> None:
        """Emit a relay signal from a worker thread; nothing happens after shutdown or once the relay is gone."""
        self._guard.emit(name, *args)

    # ---- settings ---------------------------------------------------------------------------------
    @property
    def config(self) -> GalleryConfig:
        return self._config

    @property
    def configured(self) -> bool:
        return bool(self._config.address and g.get_key(self._config.address))

    def client(self) -> Any:
        return self._factory(self._config.address, g.get_key(self._config.address))

    def set_defaults(self, days: int | None = None, size: str | None = None) -> None:
        self._config = g.with_defaults(self._config, days=days, size=size)
        g.save_config(self._config)
        self.changed.emit()

    def save_server(self, address: str, key: str) -> None:
        """Remember a server that has just been tested; its key goes to the keychain, not the settings file."""
        address = normalize_address(address)
        if address != self._config.address:
            self.record.clear()  # another server: the old record's galleries are not on it
            self.record.save()
            self._galleries = []
        g.set_key(address, key.strip())
        self._config = g.with_defaults(self._config, address=address)
        g.save_config(self._config)
        self._connection = UNKNOWN
        self.changed.emit()

    # ---- state for the widgets ---------------------------------------------------------------------------
    @property
    def connection(self) -> str:
        return self._connection

    @property
    def galleries(self) -> list[dict[str, Any]]:
        return list(self._galleries)

    @property
    def stale(self) -> bool:
        """True while the list shown is the local record's, not the server's."""
        return self._stale

    @property
    def used_bytes(self) -> int | None:
        return self._used_bytes

    @property
    def refreshing(self) -> bool:
        return self._refreshing

    def gallery(self, slug: str) -> dict[str, Any] | None:
        return next((x for x in self._galleries if x.get("slug") == slug), None)

    # ---- threads ------------------------------------------------------------------------------------------
    def _spawn(self, work: Callable[[], None], name: str) -> None:
        self._threads = [t for t in self._threads if t.is_alive()]
        thread = threading.Thread(target=work, name=f"fotothiki-gallery-{name}", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _task(self, kind: str, fn: Callable[[], Any]) -> None:
        def work() -> None:
            try:
                out = fn()
            except GalleryError as exc:
                self._emit("task", kind, False, exc.message, exc)
            except Exception as exc:  # noqa: BLE001 - never leave the UI waiting
                self._emit("task", kind, False, str(exc) or type(exc).__name__, exc)
            else:
                self._emit("task", kind, True, "", out)

        self._spawn(work, kind)

    def _on_task(self, kind: str, ok: bool, message: str, payload: Any) -> None:
        if kind.startswith("check:"):
            token = self._check_tokens.pop(kind, None)
            self.checkFinished.emit(token, ok, message if not ok else f"Connected: {g.server_summary(payload)}",
                                    payload if ok else None)
        elif kind == "refresh":
            self._on_refreshed(ok, payload)
        elif kind in ("keep", "delete"):
            self.taskFinished.emit(kind, ok, message)
            self.refresh()
        elif kind == "thumb":
            if ok and payload:
                self.thumbReady.emit(payload)
        elif kind == "discard":
            self.refresh()

    # ---- connecting ---------------------------------------------------------------------------------------
    def check_server(self, address: str, key: str, token: Any = None) -> None:
        """Ask the server for its status with this address and key; ``checkFinished`` tells how it went and
        carries back the caller's ``token``, so a caller can tell its own check from another's."""
        try:
            address = normalize_address(address)
        except ValueError as exc:
            self.checkFinished.emit(token, False, str(exc), None)
            return
        if not key.strip():
            self.checkFinished.emit(token, False, "Paste the key the server printed.", None)
            return
        client = self._factory(address, key.strip())
        kind = f"check:{next(self._serial)}"
        self._check_tokens[kind] = token
        self._task(kind, client.status)

    # ---- the list -----------------------------------------------------------------------------------------
    def refresh(self) -> None:
        if not self.configured:
            self._connection = NONE
            self.changed.emit()
            return
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing = True
        client = self.client()

        def fetch() -> dict[str, Any]:
            status = client.status()
            return {"status": status, "list": client.list()}

        self._task("refresh", fetch)
        self.changed.emit()

    def _on_refreshed(self, ok: bool, payload: Any) -> None:
        self._refreshing = False
        if ok:
            self._galleries = list(payload["list"])
            self._used_bytes = int(payload["status"].get("used_bytes", 0))
            self._stale, self._connection = False, OK
            running = self._job.slug if self._job is not None and self._state == RUNNING else None
            self.record.sync(self._galleries, keep=[running] if running else ())
            self.record.save()
            self._fetch_thumbs()
        else:
            self._stale = True
            self._connection = BAD_KEY if isinstance(payload, GalleryError) and payload.status == 401 else UNREACHABLE
            self._galleries = self.record.cached_list()
        self.changed.emit()
        if self._refresh_again:
            self._refresh_again = False
            self.refresh()

    # ---- cover pictures -------------------------------------------------------------------------------------
    def thumb_path(self, gallery: dict[str, Any]) -> Path | None:
        """The cached cover picture of ``gallery`` when it is already here."""
        cover = gallery.get("cover")
        if not cover:
            return None
        path = self._thumb_file(gallery["slug"], cover)
        return path if path.is_file() else None

    @staticmethod
    def _thumb_file(slug: str, cover: str) -> Path:
        digest = hashlib.sha1(cover.encode("utf-8")).hexdigest()[:10]
        folder = cache_dir() / "galleries"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{slug}-{digest}.jpg"

    def _fetch_thumbs(self) -> None:
        client = self.client()
        for gallery in self._galleries:
            cover, slug = gallery.get("cover"), gallery.get("slug", "")
            if not cover or slug in self._thumbs:
                continue
            path = self._thumb_file(slug, cover)
            if path.is_file():
                continue
            self._thumbs.add(slug)

            def fetch(client=client, slug=slug, cover=cover, path=path) -> str:
                data = client.thumb(slug, cover)
                path.write_bytes(data)
                return slug

            self._task("thumb", fetch)

    # ---- changing galleries ---------------------------------------------------------------------------------
    def keep_longer(self, slug: str) -> None:
        gallery = self.gallery(slug)
        current = g.parse_day(gallery.get("expires_on", "")) if gallery else None
        if current is None:
            return
        new = g.keep_longer_date(current, self.today(), self._config.default_days)
        client = self.client()
        self._task("keep", lambda: client.patch(slug, expires_on=new.isoformat()))

    def delete(self, slug: str) -> None:
        client = self.client()

        def work() -> None:
            client.delete(slug)

        self._task("delete", work)
        self.record.forget(slug)
        self.record.save()

    # ---- the upload job -------------------------------------------------------------------------------------
    @property
    def job_state(self) -> str:
        return self._state

    @property
    def result(self) -> ShareResult | None:
        return self._result

    @property
    def progress(self) -> tuple[int, int, int, int]:
        return self._progress

    @property
    def request(self) -> ShareRequest | None:
        return self._request

    @property
    def dialog_open(self) -> bool:
        """True while the Share dialog is on screen (the bar at the bottom of the grid keeps quiet then)."""
        return self._dialog_open

    def set_dialog_open(self, on: bool) -> None:
        if on != self._dialog_open:
            self._dialog_open = on
            self.jobChanged.emit()

    @property
    def busy(self) -> bool:
        return self._state == RUNNING

    def start_share(self, request: ShareRequest) -> bool:
        """Start sharing. False when there is nothing to share, no server is set up, or a job is on."""
        if self._state == RUNNING or not request.photos or not self.configured:
            return False
        self._request = request
        self._progress = (0, len(request.photos), 0, 0)
        self._job = None
        self._missing = {}
        self._prepare_originals()
        return True

    def _prepare_originals(self) -> None:
        self._result = None
        self._state = RUNNING
        if self.originals is None:
            self._ready({})
        else:
            assert self._request is not None
            if self._job is None:
                paths = [p.path for p in self._request.photos]
            else:
                finished = self._job.done | {path for path, _ in self._job.failed}
                paths = [path for path in self._job.paths if path not in finished]
            self._batch = Batch(paths, self._bringing, self._ready)
            self.originals.start(self._batch)
            if self._batch is not None:
                self.jobChanged.emit()

    def _bringing(self, text: str) -> None:
        self.bringing = text
        self.progressChanged.emit(*self._progress)

    def _ready(self, missing: dict[Path, str]) -> None:
        self._batch = None
        self.bringing = ""
        self._missing.update(missing)
        assert self._request is not None
        request = replace(self._request, photos=[p for p in self._request.photos if p.path not in self._missing])
        if not request.photos:
            self._result = ShareResult(state=share.FAILED, message=left_out(self._missing),
                                       failed=list(self._missing.items()), total=len(self._missing))
            self._state = FINISHED
            self.jobChanged.emit()
            return
        if self._job is None:
            self._job = ShareRun(self.client(), self.record, request, progress=lambda *a: self._emit("progress", *a),
                                 today=self.today)
        else:
            # Keep the gallery, assigned names and completed uploads across Try again.
            self._job.request = request
        self._begin()

    def resume(self) -> bool:
        """Carry on a stopped job: the server is asked which photos are whole, and only the rest is sent."""
        if self._state != FINISHED or self._job is None or self._result is None or self._result.state != share.STOPPED:
            return False
        self._prepare_originals()
        return True

    def _begin(self) -> None:
        job = self._job
        assert job is not None
        self._state = RUNNING
        self._job_serial = serial = next(self._serial)
        def work() -> None:
            try:
                result = job.run()
            except Exception as exc:  # noqa: BLE001
                result = ShareResult(state=share.FAILED, message=str(exc) or type(exc).__name__)
            self._emit("finished", serial, result)

        self._spawn(work, "job")
        self.jobChanged.emit()

    def cancel(self) -> None:
        """Stop after the request that is on its way."""
        if self._batch is not None:
            self._batch.cancelled = True
            self._batch = None
            self.bringing = ""
            self._state = IDLE
            self.jobChanged.emit()
        elif self._state == RUNNING and self._job is not None:
            self._job.cancel()

    def _on_progress(self, done: int, total: int, bytes_done: int, bytes_total: int) -> None:
        if self._state == RUNNING:
            self._progress = (done, total, bytes_done, bytes_total)
            self.progressChanged.emit(done, total, bytes_done, bytes_total)

    def _on_finished(self, serial: int, result: ShareResult) -> None:
        if serial != self._job_serial:
            return
        if self._missing:
            result.total += len(self._missing)
            result.failed.extend(self._missing.items())
            result.message = (result.message + " " + left_out(self._missing)).strip()
        self._result = result
        if result.state == share.CANCELLED:
            self._state, self._job = IDLE, None
        else:
            self._state = FINISHED
        self.jobChanged.emit()
        self.refresh()

    def dismiss(self) -> None:
        """The result has been seen. A stopped new gallery that has no photo online is taken off the server."""
        result, job = self._result, self._job
        if self._state != FINISHED:
            return
        self._state, self._result, self._job = IDLE, None, None
        if result is not None and result.state == share.STOPPED and job is not None and job.created and result.online == 0 \
                and job.slug:
            client, slug = self.client(), job.slug
            self.record.forget(slug)
            self.record.save()
            self._task("discard", lambda: client.delete(slug))
        self.jobChanged.emit()

    # ---- quitting -------------------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Stop emitting, stop the job and wait for the worker threads (safe to call twice)."""
        self._guard.close()
        if self._batch is not None:
            self._batch.cancelled = True
        if self._job is not None and self._state == RUNNING:
            self._job.cancel()
        for thread in list(self._threads):
            thread.join(SHUTDOWN_WAIT if thread.name.endswith("job") else 2.0)
