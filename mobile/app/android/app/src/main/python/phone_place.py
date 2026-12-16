"""Where the phone's library lives (mockup 24): the shared folder Pictures/Fotothiki, which stays when the app is
removed, or the app's own private folder. This module only looks at folders and moves a private library to the
shared folder; it runs before phone.start and before storage sync is opened, so nothing else touches either folder.

A move copies every file into a hidden staging folder beside the destination, reads each copy back and checks it
against the original, and only then gives the staging folder its real name. Stopped or interrupted at any point
before the rename, the private library is the library and the staging folder is thrown away.

The staging folder has a new name for each move (``.Fotothiki-moving-<id>``), written down in the app's private
folder before it is made, and holds a marker with the same id until just before the rename. Only a folder that
is named in that record and carries its marker is ever cleared, and then only the files the record lists and the
folders left empty: anything else found in or beside it stays.

The private library goes file by file, and only a file that is in the shared library byte for byte (the same size
and the same SHA-256, read again from both sides at that moment) is removed; then the folders left empty. So a
shared folder that is gone, empty or different after an interrupted move never costs a private original.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
from pathlib import Path

from fotothiki.core import library

STAGING = ".Fotothiki-moving"  # beside Pictures/Fotothiki: hidden, so the gallery never shows half a library
MARKER = ".fotothiki-move"  # inside the staging folder while it is being filled: the move's id
RECORD = "place-move.json"  # in the app's private folder: the move under way
_STAGING_NAME = re.compile(r"^\.Fotothiki-moving-[0-9a-f]{16}$")
CHUNK = 1 << 20


def staging_of(dst: Path, move_id: str) -> Path:
    return Path(dst).parent / f"{STAGING}-{move_id}"


def holds_files(folder) -> bool:
    """Anything at all in ``folder`` (hidden files count: edits or held photos without their photo)."""
    folder = Path(folder)
    try:
        if not folder.is_dir():
            return False
        with os.scandir(folder) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


def count_photos(folder) -> int:
    folder = Path(folder)
    if not folder.is_dir():
        return 0
    return len(library.scan_photos(folder, recursive=True))


# ---- the record of a move, in the app's private folder ---------------------------------------
def _record_path(private) -> Path:
    return Path(private) / RECORD


def _read_record(private) -> dict | None:
    try:
        data = json.loads(_record_path(private).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not isinstance(data.get("files"), list):
        _forget_record(private)  # cut short while written: its staging folder, if any, is simply left alone
        return None
    return data


def _write_record(private, data: dict) -> None:
    path = _record_path(private)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def _forget_record(private) -> None:
    _record_path(private).unlink(missing_ok=True)


def drop_staging(dst, private) -> None:
    """A move that was stopped or cut short leaves its staging folder: it is only ever a copy. Only the files the
    record lists go, then the marker and the folders left empty. A folder without the move's marker, a link, or
    anything the record does not name is left where it is (hidden, under a name no later move uses), and the
    record is forgotten either way."""
    record = _read_record(private)
    if record is None:
        return
    name = record.get("staging", "")
    staging = Path(dst).parent / name if isinstance(name, str) and _STAGING_NAME.match(name) else None
    if staging is not None and staging.is_dir() and not staging.is_symlink():
        try:
            mine = (staging / MARKER).read_text(encoding="utf-8") == record["id"]
        except OSError:
            mine = False
        if mine:
            _clear_staging(staging, record)
        else:
            _remove_if_empty(staging)  # made, then cut short before its marker: an empty folder is all there is
    _forget_record(private)


def _clear_staging(staging: Path, record: dict) -> None:
    folders = set()
    inside = staging.resolve()
    for rel in [Path(r) for r in record["files"] + record.get("folders", []) if _plain_rel(r)]:
        folders.update(p for p in rel.parents if str(p) != ".")
    for rel in [Path(r) for r in record.get("folders", []) if _plain_rel(r)]:
        folders.add(rel)
    for rel in [Path(r) for r in record["files"] if _plain_rel(r)]:
        target = staging / rel
        try:
            # never through a link put in place of one of its folders
            if target.parent.resolve() == inside.joinpath(*rel.parent.parts) and stat.S_ISREG(target.lstat().st_mode):
                target.unlink()
        except OSError:
            pass  # it stays
    (staging / MARKER).unlink(missing_ok=True)
    for rel in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        _remove_if_empty(staging / rel)
    _remove_if_empty(staging)


def _plain_rel(rel) -> bool:
    return isinstance(rel, str) and bool(rel) and not rel.startswith("/") and ".." not in rel.split("/")


def _remove_if_empty(folder: Path) -> bool:
    try:
        if folder.is_symlink():
            return False
        folder.rmdir()
        return True
    except FileNotFoundError:
        return True
    except OSError:  # not empty, or not a folder: it stays
        return False


# ---- walking a library, strictly ---------------------------------------------------------------
def _files(src: Path):
    """(folders, files) below ``src``, relative. Anything that cannot be read, and anything that is neither a
    plain folder nor a plain file (a link, a device), stops the walk with an error: a library that cannot be seen
    whole is never moved or removed."""
    folders, files = [], []
    pending = [src]
    while pending:
        here = pending.pop()
        with os.scandir(here) as entries:  # an unreadable folder raises here
            for entry in entries:
                full = Path(entry.path)
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    folders.append(full.relative_to(src))
                    pending.append(full)
                elif stat.S_ISREG(mode):
                    files.append(full.relative_to(src))
                else:
                    raise OSError(f"{full.relative_to(src)} is not a photo or a folder; the library was not moved.")
    folders.sort()
    files.sort()
    return folders, files


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while piece := f.read(CHUNK):
            h.update(piece)
    return h.hexdigest()


def _copy_checked(source: Path, target: Path) -> int:
    h, size = hashlib.sha256(), 0
    with open(source, "rb") as fin, open(target, "xb") as fout:
        while piece := fin.read(CHUNK):
            h.update(piece)
            fout.write(piece)
            size += len(piece)
        fout.flush()
        os.fsync(fout.fileno())
    shutil.copystat(source, target)  # the same dates: the sync sees an unchanged photo
    if target.stat().st_size != size or _digest(target) != h.hexdigest():
        raise OSError(f"{source.name} was not copied correctly.")
    return size


def move(src, dst, progress=None, private=None) -> str:
    """Copy the library ``src`` to ``dst`` (which must hold nothing) and check every file. "moved" when ``dst`` is
    the whole library, "stopped" when ``progress.cancelled()`` said so; an error is raised for anything else, and
    then too ``src`` is untouched and the staging folder gone. ``progress.step(done, total, bytes_done, bytes_total)``
    is told after each file. ``private`` is the app's own folder, where the move is written down. The private
    library is still there afterwards: ``finish`` removes it."""
    src, dst = Path(src), Path(dst)
    if private is None:
        raise ValueError("The app's own folder is needed to move the library.")
    if not src.is_dir():
        raise FileNotFoundError("The library inside the app is not there.")
    if holds_files(dst):
        raise FileExistsError(f"{dst.name} already holds files.")
    drop_staging(dst, private)
    folders, files = _files(src)  # before anything is made: a library that cannot be read is not moved
    sizes = {rel: (src / rel).stat().st_size for rel in files}
    total, total_bytes = len(files), sum(sizes.values())
    move_id = secrets.token_hex(8)
    staging = staging_of(dst, move_id)
    _write_record(private, {"id": move_id, "staging": staging.name, "src": str(src), "dst": str(dst),
                            "folders": [r.as_posix() for r in folders], "files": [r.as_posix() for r in files]})
    done = done_bytes = 0
    if progress is not None:
        progress.step(done, total, done_bytes, total_bytes)
    made = False
    try:
        staging.mkdir(parents=True)  # never an existing folder: the name is new
        made = True
        (staging / MARKER).write_text(move_id, encoding="utf-8")
        for rel in folders:
            (staging / rel).mkdir(parents=True, exist_ok=True)
        for rel in files:
            if progress is not None and progress.cancelled():
                drop_staging(dst, private)
                return "stopped"
            (staging / rel).parent.mkdir(parents=True, exist_ok=True)
            done_bytes += _copy_checked(src / rel, staging / rel)
            done += 1
            if progress is not None:
                progress.step(done, total, done_bytes, total_bytes)
        if dst.is_dir():
            dst.rmdir()  # empty (checked above); a rename needs the name free
        (staging / MARKER).unlink()  # it must not come along into the library
        os.rename(staging, dst)
    except BaseException:
        if made and staging.is_dir() and not staging.is_symlink() and not (staging / MARKER).exists():
            (staging / MARKER).write_text(move_id, encoding="utf-8")  # still this move's own folder
        drop_staging(dst, private)
        raise
    _forget_record(private)
    return "moved"


def _same_file(a: Path, b: Path) -> bool:
    """True when the plain files ``a`` and ``b`` are two separate files with the same bytes."""
    sa, sb = os.lstat(a), os.lstat(b)
    if not (stat.S_ISREG(sa.st_mode) and stat.S_ISREG(sb.st_mode)):
        return False
    if os.path.samestat(sa, sb) or sa.st_size != sb.st_size:
        return False  # one file seen twice proves nothing
    return _digest(a) == _digest(b)


def finish(src, dst, private) -> bool:
    """After a move: storage sync's settings (in the app's folder ``private``, as phone.start keeps them) name
    ``dst`` instead of ``src``, then each file of ``src`` that is in ``dst`` byte for byte goes, and the folders
    left empty. Called at every start with the library in ``dst``: nothing happens when that was done already. A
    file that is not in ``dst`` as it is in ``src`` (gone, changed, never copied) stays; a part of ``src`` that
    cannot be read stops it before anything is removed. True when ``src`` is gone."""
    os.environ.setdefault("FOTOTHIKI_CONFIG_DIR", str(Path(private).resolve() / "config"))
    from fotothiki.core import storage_config as sc

    src, dst = Path(src), Path(dst)
    if not dst.is_dir():
        raise FileNotFoundError(f"{dst} is not there.")
    cfg = sc.StorageConfig.load()
    if cfg.library is not None and Path(cfg.library.path).resolve() == src.resolve():
        cfg.set_library(dst)
        cfg.save()
    if not os.path.lexists(src):
        return True
    if not src.is_dir() or src.is_symlink():
        return False
    a, b = src.resolve(), dst.resolve()
    if a == b or a.is_relative_to(b) or b.is_relative_to(a):
        return False  # the two overlap: nothing can be proven, so nothing goes
    # The library opens even when this cannot finish now; the private copy then simply stays.
    try:
        folders, files = _files(src)
    except OSError:
        return False
    for rel in files:
        try:
            if _same_file(src / rel, dst / rel):
                (src / rel).unlink()
        except OSError:
            continue  # not in the shared library as it is here, or unreadable: the private copy stays
    for rel in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        _remove_if_empty(src / rel)
    return _remove_if_empty(src)
