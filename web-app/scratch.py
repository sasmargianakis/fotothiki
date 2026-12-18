"""Private, per-process scratch. A lock protects concurrent and retiring workers."""
import fcntl
import os
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def workspace(root, role, pid):
    base = Path(root) / "scratch" / role
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (base / ".guard").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        for directory in base.glob("run-*"):
            if directory.is_symlink() or not directory.is_dir():
                continue
            with (directory / ".lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                shutil.rmtree(directory)
        work = Path(tempfile.mkdtemp(dir=base, prefix="run-"))
        lease = (work / ".lock").open("a")
        fcntl.flock(lease, fcntl.LOCK_EX)
        return work, lease


def directory(root, role):
    return workspace(Path(root), role, os.getpid())[0]
