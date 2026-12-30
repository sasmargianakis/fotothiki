"""Restart only the publisher after a render crash."""
import signal
import subprocess
import sys
import time


def stop(*args):
    raise SystemExit(0)


signal.signal(signal.SIGTERM, stop)
children = []
try:
    children.append(subprocess.Popen([sys.executable, "jobs.py"]))
    children.append(subprocess.Popen(["gunicorn", "--no-control-socket", "-b", "0.0.0.0:8080", "-w", "1",
                                      "--timeout", "180", "server:app"]))
    started = time.monotonic()
    delay = 1
    while children[1].poll() is None:
        if children[0].poll() is not None:
            if time.monotonic() - started > 120:
                delay = 1
            time.sleep(delay)
            delay = min(60, delay * 2)
            children[0] = subprocess.Popen([sys.executable, "jobs.py"])
            started = time.monotonic()
        time.sleep(1)
    raise SystemExit(1)
finally:
    for child in children:
        child.terminate()
    for child in children:
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
