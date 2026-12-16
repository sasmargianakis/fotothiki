"""The Qt stand-ins the phone app runs the storage sync manager on (core/eventloop.py)."""

import threading
import time

import pytest

from fotothiki.core import eventloop as ev


@pytest.fixture
def loop():
    loop = ev.Loop("test-loop")
    ev.set_default_loop(loop)
    yield loop
    loop.stop()
    ev.set_default_loop(None)


class Thing(ev.QObject):
    fired = ev.Signal(object)


def test_signals_belong_to_each_object(loop):
    a, b, got = Thing(), Thing(), []
    a.fired.connect(lambda v: got.append(("a", v)))
    loop.call(lambda: b.fired.emit(1))
    loop.call(lambda: a.fired.emit(2))
    assert got == [("a", 2)]


def test_emit_on_the_loop_calls_at_once(loop):
    thing, got = Thing(), []
    thing.fired.connect(lambda v: got.append((v, threading.current_thread() is loop.thread)))

    def emit_and_look():
        thing.fired.emit("x")
        return list(got)

    assert loop.call(emit_and_look) == [("x", True)]


def test_emit_from_a_worker_runs_on_the_loop_in_order(loop):
    thing, got, done = Thing(), [], threading.Event()
    thing.fired.connect(lambda v: (got.append((v, threading.current_thread() is loop.thread)), v == 9 and done.set()))
    worker = threading.Thread(target=lambda: [thing.fired.emit(i) for i in range(10)])
    worker.start()
    worker.join()
    assert done.wait(5)
    assert got == [(i, True) for i in range(10)]


def test_a_failing_slot_does_not_stop_the_others(loop):
    thing, got = Thing(), []
    thing.fired.connect(lambda v: 1 / 0)
    thing.fired.connect(got.append)
    loop.call(lambda: thing.fired.emit(5))
    assert got == [5]
    assert loop.call(lambda: "still running") == "still running"


def test_call_returns_and_raises(loop):
    assert loop.call(lambda: 41 + 1) == 42
    with pytest.raises(ZeroDivisionError):
        loop.call(lambda: 1 / 0)


def test_single_shot_timer_fires_once_and_restart_postpones(loop):
    fired = []
    timer = loop.call(ev.QTimer)
    timer.setSingleShot(True)
    timer.setInterval(80)
    timer.timeout.connect(lambda: fired.append(time.monotonic()))
    start = time.monotonic()
    loop.call(timer.start)
    time.sleep(0.04)
    loop.call(timer.start)  # restarts: fires 80 ms from now, once
    time.sleep(0.3)
    assert len(fired) == 1
    assert fired[0] - start >= 0.11
    assert not timer.isActive()


def test_repeating_timer_and_stop(loop):
    fired = []
    timer = loop.call(ev.QTimer)
    timer.setInterval(20)
    timer.timeout.connect(lambda: fired.append(1))
    loop.call(timer.start)
    time.sleep(0.15)
    loop.call(timer.stop)
    count = len(fired)
    assert count >= 3
    time.sleep(0.1)
    assert len(fired) == count


def test_stopped_loop_ignores_posts(loop):
    loop.stop()
    loop.post(lambda: pytest.fail("ran after stop"))
    time.sleep(0.05)
