"""One queue for opening, exporting and sharing. StorageSync reports a fetch without a path,
and only keeps the last queued task of a kind, so only one fetch may be outstanding here.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable
from pathlib import Path

from .core import cloud
from .core.paths import cache_dir
from .core import fsutil

OFF = "storage sync is off"
FAILED = "the storage could not provide the original photos"


def left_out(missing: dict[Path, str]) -> str:
    if not missing:
        return ""
    counts = Counter(p.name for p in missing)
    reasons = []
    for reason in dict.fromkeys(missing.values()):
        names = ", ".join(p.name if counts[p.name] == 1 else str(p) for p, why in missing.items() if why == reason)
        reasons.append(f"{names} because {reason}")
    return "Left out " + " and ".join(reasons) + "."


_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")


def is_version(file: Path, preview: Path) -> bool:
    """True when ``file`` holds the original that ``preview`` was made from: a preview is named by its original's
    SHA-256. The storage may hold a newer version by the time a fetch runs; that one is never cached under the
    older preview's name. (A preview not named by a fingerprint cannot be checked, and is taken as it is.)"""
    if not _FINGERPRINT.match(preview.stem):
        return True
    h = hashlib.sha256()
    try:
        with open(file, "rb") as f:
            while piece := f.read(1 << 20):
                h.update(piece)
    except OSError:
        return False
    return h.hexdigest() == preview.stem


def _discard(path: Path) -> None:
    try:
        fsutil.remove_file(path)
    except FileNotFoundError:
        pass


FETCHED_LIMIT = 4 * 1024**3  # bytes of brought originals the cache keeps from one session to the next


def _used(path: Path) -> None:
    """Mark a brought original as used now: the ones unused for longest leave the cache first. Only its
    access time is set: its modified time is the photo's own, and stands in for a missing date taken."""
    try:
        os.utime(path, (time.time(), os.lstat(path).st_mtime))
    except OSError:
        pass


def trim_fetched(limit: int = FETCHED_LIMIT, folder: Path | None = None) -> int:
    """Keep the originals brought from the storage within ``limit`` bytes: remove the ones unused for longest,
    never one that is in use now. Returns the bytes removed. These are cache copies in the cache folder only;
    the originals stay on the storage, and a removed one is brought again when it is needed."""
    folder = cache_dir() / "fetched" if folder is None else folder
    in_use = cloud.fetched_files()
    found: list[tuple[float, int, Path]] = []
    total = 0
    for top, dirs, names in os.walk(folder, followlinks=False):
        for name in names:
            path = Path(top) / name
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            total += info.st_size
            if path not in in_use:
                found.append((info.st_atime, info.st_size, path))
    removed = 0
    for _, size, path in sorted(found, key=lambda item: (item[0], str(item[2]))):
        if total - removed <= limit:
            break
        try:
            fsutil.remove_file(path)
        except OSError:
            continue
        removed += size
        parent = path.parent
        while parent != folder and folder in parent.parents:
            try:
                parent.rmdir()  # only when empty
            except OSError:
                break
            parent = parent.parent
    return removed


class Batch:
    def __init__(self, paths: Iterable[Path], progress: Callable[[str], None],
                 ready: Callable[[dict[Path, str]], None]):
        self.paths = deque(p for p in dict.fromkeys(paths) if cloud.is_cloud(p) and not cloud.fetched(p))
        self.total = len(self.paths)
        self.progress = progress
        self.ready = ready
        self.missing: dict[Path, str] = {}
        self.cancelled = False


class Originals:
    def __init__(self, storage, changed: Callable[[Path], None]):
        self.storage = storage
        self.changed = changed
        self.queue: deque[Batch] = deque()
        self.pending: tuple[Path, Path, Path] | None = None
        storage.taskFinished.connect(self.finished)
        trim_fetched()

    def start(self, batch: Batch) -> None:
        if not batch.paths:
            batch.ready({})
            return
        self.queue.append(batch)
        if len(self.queue) == 1:
            self._next()

    def open(self, path: Path | None) -> None:
        if path is not None and cloud.is_cloud(path) and not (self.pending and self.pending[0] == path):
            self.start(Batch([path], lambda text: None, lambda missing: None))

    def _next(self) -> None:
        while self.queue and self.pending is None:
            batch = self.queue[0]
            if batch.cancelled or not batch.paths:
                self.queue.popleft()
                if not batch.cancelled:
                    batch.ready(batch.missing)
                continue
            path = batch.paths.popleft()
            preview = cloud.preview_of(path)
            if preview is None or cloud.fetched(path):
                continue
            # The folder the photo is shown under: it stays known after Turn off, when the sync's own
            # status is empty, so an original brought before can still be used.
            root = cloud.root() or self.storage.library().folder
            if root is None or not path.is_relative_to(root):
                batch.missing[path] = FAILED if self.storage.config.enabled else OFF
                continue
            rel = path.relative_to(root).as_posix()
            dest = cache_dir() / "fetched" / preview.stem / rel
            if dest.is_file() and not is_version(dest, preview):
                _discard(dest)  # a cached copy of another version: brought again
            if dest.is_file():
                _used(dest)
                cloud.set_fetched(path, dest)
                self.changed(path)
            elif not self.storage.config.enabled:
                batch.missing[path] = OFF
            else:
                batch.progress(f"Bringing {batch.total - len(batch.paths)} of {batch.total} from the storage…")
                if batch.cancelled:
                    continue
                meant = preview.stem if _FINGERPRINT.match(preview.stem) else ""  # the version that is shown
                if self.storage.fetch_original(rel, dest, expect=meant):
                    self.pending = path, preview, dest
                    return
                batch.missing[path] = FAILED

    def finished(self, kind: str, ok: bool, message: str) -> None:
        if kind != "fetch" or self.pending is None:
            return
        path, preview, dest = self.pending
        self.pending = None
        if ok and dest.is_file() and not is_version(dest, preview):
            _discard(dest)  # the storage had another version by then: never cached as this one
            ok = False
        if ok and dest.is_file() and cloud.preview_of(path) == preview:
            _used(dest)
            cloud.set_fetched(path, dest)
            self.changed(path)
            trim_fetched()
        elif not path.is_file():
            self.queue[0].missing[path] = FAILED
        self._next()
