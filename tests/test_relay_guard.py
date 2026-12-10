import gc
import sys
import threading

import shiboken6
from PySide6.QtCore import QObject, Signal

from fotothiki.relay_guard import RelayGuard


class Relay(QObject):
    ping = Signal(int)


class Owner(QObject):
    """Built like ``CardMonitor``: the relay is its child, the guard is one of its attributes and a signal of the
    relay is connected to one of its methods, so owner, guard and relay form a reference cycle."""

    def __init__(self):
        super().__init__()
        self.seen = []
        self.relay = Relay(self)
        self.guard = RelayGuard(self.relay)
        self.relay.ping.connect(self._on_ping)

    def _on_ping(self, n):
        self.seen.append(n)


def test_emits_until_closed(qapp):
    relay = Relay()
    guard = RelayGuard(relay)
    seen = []
    relay.ping.connect(seen.append)
    assert guard.emit("ping", 1)
    guard.close()
    assert not guard.emit("ping", 2)
    assert seen == [1]


def test_emit_after_the_relay_is_deleted_does_nothing(qapp):
    relay = Relay()
    guard = RelayGuard(relay)
    shiboken6.delete(relay)
    assert not guard.emit("ping", 1)


def test_collecting_a_guard_and_its_relay_together_raises_nothing(qapp, monkeypatch):
    """The relay's ``destroyed`` slot runs while the garbage collector clears the guard. If that slot raised,
    Python printed the error from inside Qt's destructor and the whole process crashed (a segmentation fault)."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: errors.append(args[1]))
    monkeypatch.setattr(sys, "unraisablehook", lambda args: errors.append(args.exc_value))
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(200):
            Owner()
            gc.collect()
    finally:
        if was_enabled:
            gc.enable()
    assert errors == []


def test_a_worker_thread_emitting_while_the_owner_goes_away_is_safe(qapp):
    for _ in range(100):
        owner = Owner()
        guard = owner.guard
        go = threading.Event()
        thread = threading.Thread(target=lambda: (go.wait(), guard.emit("ping", 1)))
        thread.start()
        del owner
        go.set()
        thread.join()
        gc.collect()


def test_deleting_the_relay_after_the_guard_was_cleared_raises_nothing(qapp, monkeypatch):
    """What the garbage collector does to a guard it is breaking up (it empties the instance), followed by Qt
    deleting the relay: the ``destroyed`` slot must cope, not raise from inside the C++ destructor."""
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: errors.append(args[1]))
    relay = Relay()
    guard = RelayGuard(relay)
    guard.__dict__.clear()
    shiboken6.delete(relay)
    assert errors == []
