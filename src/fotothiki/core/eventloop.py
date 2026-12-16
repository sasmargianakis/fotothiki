"""The few Qt pieces the storage sync manager uses, without Qt: for the phone app, which has no PySide6.

``storagesync.py`` (the manager that runs the sync core for the screens) is written against Qt's ``QObject``,
``Signal`` and ``QTimer``. On the desktop it uses Qt itself. On the phone it imports these stand-ins instead, so
both run the very same manager: one place decides when to sync, how answers are applied and what the screens
are told.

The rules follow what the manager relies on in Qt:

- Every object lives on one loop thread (``Loop``), as Qt objects live on the main thread.
- A signal emitted on the loop thread calls its slots at once; emitted on any other thread (a worker), the call
  is queued and runs on the loop thread, in order. That is Qt's automatic connection between threads.
- A timer fires on the loop thread. ``start()`` restarts a running timer, as in Qt.

Nothing here is Qt-specific beyond those names, and nothing imports Qt.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)


class Loop:
    """One thread that runs posted calls and timers, in order."""

    def __init__(self, name: str = "fotothiki-loop") -> None:
        self._lock = threading.Condition()
        self._queue: list[tuple[float, int, Callable[[], None]]] = []  # (when, order, call)
        self._order = itertools.count()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    @property
    def thread(self) -> threading.Thread:
        return self._thread

    def on_loop(self) -> bool:
        return threading.current_thread() is self._thread

    def post(self, call: Callable[[], None], delay: float = 0.0) -> None:
        with self._lock:
            if self._stopped:
                return
            heapq.heappush(self._queue, (time.monotonic() + max(0.0, delay), next(self._order), call))
            self._lock.notify()

    def call(self, fn: Callable[[], Any], timeout: float | None = None) -> Any:
        """Run ``fn`` on the loop thread and return its result (or raise its error). Right away when already there."""
        if self.on_loop():
            return fn()
        done = threading.Event()
        out: list[Any] = [None, None]

        def run() -> None:
            try:
                out[0] = fn()
            except BaseException as exc:  # handed to the caller
                out[1] = exc
            finally:
                done.set()

        self.post(run)
        if not done.wait(timeout):
            raise TimeoutError("the loop did not answer in time")
        if out[1] is not None:
            raise out[1]
        return out[0]

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._queue.clear()
            self._lock.notify()

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._stopped and (not self._queue or self._queue[0][0] > time.monotonic()):
                    wait = None if not self._queue else max(0.0, self._queue[0][0] - time.monotonic())
                    self._lock.wait(wait)
                if self._stopped:
                    return
                _, _, call = heapq.heappop(self._queue)
            try:
                call()
            except Exception:  # one failing slot must not stop the loop, as in Qt
                log.exception("a call on the loop failed")


_default: Loop | None = None
_default_lock = threading.Lock()


def default_loop() -> Loop:
    """The loop every stand-in object lives on: created on first use."""
    global _default
    with _default_lock:
        if _default is None:
            _default = Loop()
        return _default


def set_default_loop(loop: Loop | None) -> None:
    global _default
    with _default_lock:
        _default = loop


class BoundSignal:
    def __init__(self) -> None:
        self._slots: list[Callable[..., Any]] = []
        self._lock = threading.Lock()

    def connect(self, slot: Callable[..., Any]) -> None:
        with self._lock:
            self._slots.append(slot)

    def disconnect(self, slot: Callable[..., Any] | None = None) -> None:
        with self._lock:
            if slot is None:
                self._slots.clear()
            elif slot in self._slots:
                self._slots.remove(slot)

    def emit(self, *args: Any) -> None:
        with self._lock:
            slots = list(self._slots)
        loop = default_loop()
        for slot in slots:
            if loop.on_loop():
                try:
                    slot(*args)
                except Exception:  # Qt prints a failing slot's error and carries on; so does this
                    log.exception("a slot failed")
            else:
                loop.post(lambda slot=slot: slot(*args))


class Signal:
    """Declared on a class like Qt's ``Signal(...)``; each object gets its own connections."""

    def __init__(self, *_types: Any) -> None:
        self._name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = "_signal_" + name

    def __get__(self, obj: Any, owner: type | None = None) -> Any:
        if obj is None:
            return self
        bound = obj.__dict__.get(self._name)
        if bound is None:
            bound = obj.__dict__.setdefault(self._name, BoundSignal())
        return bound


class QObject:
    destroyed = Signal(object)  # never emitted: these objects are not torn down from outside Python

    def __init__(self, parent: QObject | None = None) -> None:
        self._parent = parent


class QTimer(QObject):
    timeout = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._single = False
        self._interval = 0
        self._generation = 0  # a restart or stop makes the calls already posted do nothing
        self._active = False

    def setSingleShot(self, single: bool) -> None:
        self._single = bool(single)

    def setInterval(self, ms: int) -> None:
        self._interval = max(0, int(ms))

    def interval(self) -> int:
        return self._interval

    def isActive(self) -> bool:
        return self._active

    def start(self, ms: int | None = None) -> None:
        if ms is not None:
            self.setInterval(ms)
        self._generation += 1
        self._active = True
        self._schedule(self._generation)

    def stop(self) -> None:
        self._generation += 1
        self._active = False

    def _schedule(self, generation: int) -> None:
        default_loop().post(lambda: self._fire(generation), self._interval / 1000)

    def _fire(self, generation: int) -> None:
        if generation != self._generation or not self._active:
            return
        if self._single:
            self._active = False
        else:
            self._schedule(generation)
        self.timeout.emit()
