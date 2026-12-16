"""Pretend devices for the storage sync tests: each has its own library folder and its own database, and they
share one storage. Everything lives in the test's temporary folder."""

from __future__ import annotations

import json
import os
from pathlib import Path

from fotothiki.core.storage.base import AREA, HELD
from fotothiki.core.storagesync.engine import Engine, Stopped
from fotothiki.core.storagesync.state import State

HELD_LOCAL = ".fotothiki-held"


class Device:
    def __init__(
        self, folder: Path, name: str, storage, *, limit: int = 50, resume_from: int | None = None, **engine_kw
    ):
        self.resume_from = resume_from  # uploads from this size up continue after an interruption
        self.engine_kw = engine_kw  # more Engine options (previews)
        self.name = name
        self.home = folder / name
        self.root = self.home / "library"
        self.root.mkdir(parents=True, exist_ok=True)
        self.storage = storage
        self.limit = limit
        self.away: tuple[str, ...] = ()
        self.state = State(self.home / "state.sqlite")
        self.engine = self._engine()

    def _engine(self) -> Engine:
        more = {} if self.resume_from is None else {"resume_from": self.resume_from}
        more.update(self.engine_kw)
        return Engine(self.root, self.storage, self.state, limit=self.limit, name=self.name, away=self.away, **more)

    # -- the owner's hands ------------------------------------------------------------------------
    def keep_away(self, *folders: str) -> None:
        """The folders this device does not keep (replaces the list)."""
        self.away = tuple(folders)
        self.engine = self._engine()

    def free(self, *folders: str):
        return self.engine.free(folders)

    def write(self, rel: str, data: bytes, when: int | None = None) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if when is not None:
            os.utime(path, ns=(when * 10**9, when * 10**9))

    def delete(self, rel: str) -> None:
        os.unlink(self.root / rel)

    def move(self, old: str, new: str) -> None:
        target = self.root / new
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(self.root / old, target)

    def sidecar(self, photo: str, **parts) -> str:
        """Write the photo's settings file as the app would; returns its path."""
        folder, _, name = photo.rpartition("/")
        rel = f"{folder}/.fotothiki/{name}.json" if folder else f".fotothiki/{name}.json"
        data = {"version": 1, **{k: v for k, v in parts.items() if v}}
        self.write(rel, json.dumps(data, indent=2).encode("utf-8"))
        return rel

    # -- syncing ----------------------------------------------------------------------------------
    def join(self) -> "Device":
        self.engine.join()
        return self

    def sync(self):
        return self.engine.sync_once()

    def reopen(self) -> None:
        """The app was closed (or killed) and started again."""
        self.state.close()
        self.state = State(self.home / "state.sqlite")
        self.engine = self._engine()

    # -- looking ----------------------------------------------------------------------------------
    def files(self) -> dict[str, bytes]:
        """The library as the owner sees it: every file but the holding folder and unfinished ones."""
        found = {}
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d != HELD_LOCAL]
            for name in names:
                if name.endswith(".fotothiki-part"):
                    continue
                full = Path(folder) / name
                found[full.relative_to(self.root).as_posix()] = full.read_bytes()
        return found

    def folders(self) -> set[str]:
        found = set()
        for folder, dirs, _names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d != HELD_LOCAL]
            for name in dirs:
                found.add((Path(folder) / name).relative_to(self.root).as_posix())
        return found

    def held(self) -> list[bytes]:
        """The contents of everything in this device's holding folder."""
        found = []
        for folder, _dirs, names in os.walk(self.root / HELD_LOCAL):
            found += [(Path(folder) / name).read_bytes() for name in names]
        return found

    def leftovers(self) -> list[str]:
        """Unfinished files a sync left in the library (there should be none after a finished sync)."""
        return [
            str(Path(folder) / name)
            for folder, _dirs, names in os.walk(self.root)
            for name in names
            if name.endswith(".fotothiki-part")
        ]

    def questions(self) -> list[tuple[str, str]]:
        return [(q.kind, q.path) for q in self.state.questions()]

    def answer(self, kind: str, path: str, answer: str) -> None:
        assert self.state.answer(kind, path, answer)


def _snapshot(storage) -> dict[str, bytes]:
    """Every file on the storage by path: the memory storage's own snapshot, or read through the storage API."""
    if hasattr(storage, "snapshot"):
        return storage.snapshot()
    return {e.path: b"".join(storage.read(e.path)) for e in storage.list("", recursive=True) if not e.is_dir}


def library(storage) -> dict[str, bytes]:
    """The library files on the storage (not the sync's own area)."""
    return {path: data for path, data in _snapshot(storage).items() if not path.startswith(AREA + "/")}


def held_on_storage(storage) -> list[bytes]:
    return [data for path, data in _snapshot(storage).items() if path.startswith(HELD + "/") and not path.endswith("/.closed")]


def everywhere(storage, *devices) -> set[bytes]:
    """Every file content that exists anywhere: libraries, holding folders, the storage."""
    found = set(library(storage).values()) | set(held_on_storage(storage))
    for device in devices:
        found |= set(device.files().values()) | set(device.held())
    return found


def settle(*devices, rounds: int = 6) -> None:
    """Sync every device in turn until nothing moves any more."""
    for _ in range(rounds):
        moved = 0
        for device in devices:
            try:
                moved += device.sync().changes
            except Stopped:
                raise
        if not moved:
            return
    raise AssertionError("the devices never came to rest")
