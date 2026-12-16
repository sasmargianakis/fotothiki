"""Safe emitting of Qt signals from worker threads.

A worker thread that outlives the QObject it reports to would crash the process (a signal emitted on a
deleted relay). ``RelayGuard`` wraps a relay: ``emit`` does nothing once ``close()`` was called or the relay
has been deleted, and the check and the emit happen under one lock, so ``close()`` cannot slip in between.

The relay's ``destroyed`` signal fires from C++ while Qt tears the relay down, which can be while Python's
garbage collector is clearing the guard (they sit in one reference cycle with the object that owns them).
The slot for that signal must therefore not rely on the guard's attributes still being there: if it raised,
Python would print the error from inside the destructor and the process died with a segmentation fault
(the intermittent crash of the test suite). So it is a function over a small state object of its own.
"""

from __future__ import annotations

import threading
from functools import partial
from typing import Any

try:
    import shiboken6
    from PySide6.QtCore import QObject

    _alive = shiboken6.isValid
except ImportError:  # the phone app: core/eventloop.py's objects are never torn down from outside Python
    from .core.eventloop import QObject

    def _alive(_relay: object) -> bool:
        return True


class _State:
    __slots__ = ("lock", "closed")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.closed = False


def _close_state(state: _State) -> None:
    try:
        with state.lock:
            state.closed = True
    except AttributeError:  # cleared by the garbage collector: nothing can emit any more either
        pass


class RelayGuard:
    def __init__(self, relay: QObject):
        self.relay = relay
        self._state = _State()
        # Deleting the relay waits for an emit that is in flight, and later emits do nothing. The slot is a
        # partial over the state, not a method of this object (see the module note).
        relay.destroyed.connect(partial(_close_state, self._state))

    def emit(self, name: str, *args: Any) -> bool:
        state = self._state
        with state.lock:
            if state.closed or not _alive(self.relay):
                return False
            getattr(self.relay, name).emit(*args)
            return True

    def close(self) -> None:
        _close_state(self._state)
