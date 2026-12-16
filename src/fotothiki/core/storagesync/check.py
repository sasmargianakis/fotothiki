"""Check storage: everything that is really on the storage, compared with the records (design, section 11).

A sync never needs this: it only looks at the paths it works on. The check is for what a device that was lost
in the middle of a step leaves behind, and for files somebody put on the storage by hand:

- a file on the storage that no record names is written down as a new file, so every device gets it;
- a file whose content is not what its record says is written down as what it is. The device that checks
  keeps its own version until the owner has chosen; nothing is written over;
- a path the records name whose place on the storage is empty is filled again: from the storage's holding
  folder when the file sits there, else from this device when it still has exactly that version. When
  neither has it, the path is reported as missing.

The check never deletes, replaces or moves anything on the storage and changes nothing in the library
folder. What it finds reaches the devices as ordinary records, with their next sync.

A file is put back from the holding folder only out of a batch whose sync has ended (or that is older than a
day): a batch that is still open may belong to a sync that is removing that very file at this moment.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..storage.base import HELD, AlreadyThere, ChangedMeanwhile, NotFound
from . import layout, scan
from . import records as rec
from .engine import NOT_SET_UP, Engine, Stopped, _file_fields
from .records import FILE
from .scan import Busy
from .steps import CLOSED, EngineStorage

SETTLE = 86400.0  # an open batch older than this is taken for a sync that will not come back
_VERSION = re.compile(r"\.\d+\.fotothiki-held$")


@dataclass
class Report:
    files: int = 0  # library files found on the storage
    adopted: list[str] = field(default_factory=list)  # had no record: written down as new
    recorded: list[str] = field(default_factory=list)  # another content than its record said
    put_back: list[str] = field(default_factory=list)  # its place was empty: copied out of the holding folder
    sent_again: list[str] = field(default_factory=list)  # its place was empty: this device had it
    missing: list[str] = field(default_factory=list)  # its place is empty and it was found nowhere from here
    skipped: list[str] = field(default_factory=list)  # changing while it was looked at, or a name that cannot be used

    @property
    def clean(self) -> bool:
        return not (self.adopted or self.recorded or self.put_back or self.sent_again or self.missing or self.skipped)


def _held_files(engine: Engine, settle: float) -> dict[str, list[tuple[str, int]]]:
    """Library path -> the files held under that name, as (path on the storage, size): only from batches
    whose sync has ended, or that were begun more than ``settle`` seconds ago."""
    found: dict[str, list[tuple[str, int]]] = {}
    for batch in sorted(e.name for e in engine.eng.list(HELD) if e.is_dir and layout.parse_batch(e.name)):
        prefix = f"{HELD}/{batch}/"
        files = [e for e in engine.eng.list(f"{HELD}/{batch}", recursive=True) if not e.is_dir]
        closed = any(e.path == prefix + CLOSED for e in files)
        begun = layout.batch_time(batch)
        if not closed and (begun is None or begun + settle > engine.clock()):
            continue
        for entry in files:
            inside = entry.path[len(prefix) :]
            if inside == CLOSED:
                continue
            found.setdefault(_VERSION.sub("", inside), []).append((entry.path, entry.size))
    return found


def check_storage(engine: Engine, cancel: Callable[[], bool] | None = None, *, settle: float = SETTLE) -> Report:
    """Compare the whole storage with the records and repair what is described above. The findings are
    written as records before this returns; the devices act on them with their next sync."""
    with engine.alone():
        return _check(engine, cancel, settle)


def _check(engine: Engine, cancel: Callable[[], bool] | None, settle: float) -> Report:
    state = engine.state
    if not state.device or not state.library:
        raise Stopped(NOT_SET_UP, "Sync is not set up on this device.")
    engine._cancel = cancel or (lambda: False)
    engine._check_folder()
    stamp = state.get("batch") or engine._stamp()
    state.put("batch", stamp)
    engine._eng = EngineStorage(engine.storage, state.device, stamp)
    engine._check_storage()
    engine._write_records()
    engine._check_own_records()
    engine._finish_noted()
    engine._read_records()
    engine._walk()

    report = Report()
    on_storage = {}
    for entry in engine.eng.list("", recursive=True):
        if entry.is_dir or layout.is_ours(entry.path) or not scan.is_synced(entry.path):
            continue
        on_storage[entry.path] = entry
    report.files = len(on_storage)

    # 1. What is on the storage, against the records.
    for path in sorted(on_storage):
        engine._check_cancel()
        entry = on_storage[path]
        remote = state.current(path)
        versions = [version for version in remote if version.kind == FILE]
        if any(version.stamp == entry.stamp for version in versions):
            continue
        try:
            found = engine._look_at_storage(path)
        except (NotFound, ChangedMeanwhile):
            found = None
        if found is None:
            report.skipped.append(path)  # it is being written or removed right now
            continue
        stamp_now, content = found
        if any(version.hash == content for version in versions):
            continue  # the recorded content under another stamp: put back, or copied by the storage
        try:
            rec._check_path(path)  # a name the records cannot hold stays as it is
        except rec.BadRecords:
            report.skipped.append(path)
            continue
        fields = _file_fields(path, content, stamp_now.size, None, stamp_now, remote, engine.clock())
        # This device's own agreed version stays as it is: its next sync sees a change on the storage (and
        # asks, when this device has changed the file too).
        state.queue(fields, state.base(path), agree=False)
        (report.recorded if versions else report.adopted).append(path)
        engine._write_records_if_due()

    # 2. What the records name, against the storage.
    held: dict[str, list[tuple[str, int]]] | None = None
    for path in list(state.remote_paths()):
        if path in on_storage or layout.is_ours(path) or not scan.is_synced(path):
            continue
        versions = [version for version in state.current(path) if version.kind == FILE]
        if not versions:
            continue
        engine._check_cancel()
        if engine.eng.stat(path) is not None:
            continue  # it arrived while the check ran
        if held is None:
            held = _held_files(engine, settle)
        if _put_back(engine, path, versions, held.get(path, ())):
            report.put_back.append(path)
        elif _send_again(engine, path, versions):
            report.sent_again.append(path)
        else:
            report.missing.append(path)

    engine._write_records()
    return report


def _put_back(engine: Engine, path: str, versions, candidates) -> bool:
    wanted = {version.hash for version in versions}
    sizes = {version.size for version in versions}
    for held_path, size in reversed(list(candidates)):  # the newest batch first
        if size not in sizes:
            continue
        found = engine._look_at_storage(held_path)
        if found is None or found[1] not in wanted:
            continue
        try:
            engine.eng.put_back(held_path, path)
        except (AlreadyThere, NotFound):
            return engine.eng.stat(path) is not None
        return True
    return False


def _send_again(engine: Engine, path: str, versions) -> bool:
    """This device still has exactly a recorded version of ``path``: put it into the empty place. The records
    already name this content, so no new record is needed."""
    state = engine.state
    base, disk = state.base(path), state.disk(path)
    if base is None or disk is None or disk.is_dir or base.kind != FILE:
        return False
    if base.hash not in {version.hash for version in versions}:
        return False
    if disk.size != base.disk_size or disk.mtime_ns != base.disk_mtime_ns:
        return False  # changed here since: the next sync sends the new one
    try:
        source = scan.Reader(engine.root / disk.local, expect=base.hash)
    except OSError:
        return False
    try:
        if source.size != disk.size or source.mtime_ns != disk.mtime_ns:
            return False
        engine.eng.add(path, source, disk.size)
    except AlreadyThere:
        return True  # somebody filled the place meanwhile
    except (Busy, OSError):
        return False
    finally:
        source.close()
    return True


__all__ = ["Report", "check_storage"]
