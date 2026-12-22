"""Taking over the other computer's look at the photos, so this one need not look again. No Qt in this module.

The other computer (the one Sync is set up with) keeps what it found in its own ``faces.sqlite``. ``download``
copies that file here over the Sync connection, ``compare`` says which of its photos are the same files here, and
``take_over`` records those in this computer's own record (``faceindex``). Nothing is written on the other computer
or in the library. Only gaps are filled: a photo this computer has already looked at keeps its record. Names are
not taken over: they are read from the sidecars here, exactly as after a look of this computer's own.
"""

from __future__ import annotations

import hashlib
import shlex
import sqlite3
import subprocess
import sys
import threading
import unicodedata
import urllib.parse
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import faceindex, facetags, sshsetup
from .faceindex import FaceIndex
from .library import PhotoInfo
from .proc import hidden_window, system_env
from .unison import RunRemote, UnisonError, make_remote_runner

UNREACHABLE, NONE, VERSION, BUSY, DAMAGED, CANCELLED = "unreachable", "none", "version", "busy", "damaged", "cancelled"


class OtherScanError(Exception):
    """``code`` is one of the constants above; ``message`` is the sentence for the user."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_SENTENCES = {
    UNREACHABLE: "{name} cannot be reached. Is it switched on?",
    NONE: "{name} has not looked at any photos yet.",
    VERSION: "{name} runs another version of Fotothiki. Update both to the same version first.",
    BUSY: "{name} is looking at photos right now. Try again when it has finished or is paused.",
    DAMAGED: "The scan that came from {name} could not be read. Try again.",
    CANCELLED: "Cancelled.",
}
_OTHER = "The other computer"
_CHUNK = 64 * 1024
_SEC = 10**9


def sentence(code: str, name: str) -> str:
    """The sentence shown for ``code``, about the computer called ``name``."""
    return _SENTENCES[code].format(name=name)


@dataclass(frozen=True)
class Source:
    """The other computer, as Sync knows it."""

    name: str  # shown to the user, e.g. "Studio PC"
    target: sshsetup.SshTarget
    remote_library: str  # its library folder as set up in Sync: absolute, or starting with "~"
    local_library: Path | None  # this computer's library folder


@dataclass(frozen=True)
class RemoteFiles:
    home: str  # $HOME there
    file: str  # its faces.sqlite, absolute; "" when it has none
    size: int = 0
    wal_size: int = 0  # of faces.sqlite-wal; 0 when there is none


@dataclass(frozen=True)
class Comparison:
    """What taking over would do. Photos the other computer could not read are left out of every number."""

    there: int  # photos the other computer has looked at
    matches: tuple[tuple[int, PhotoInfo], ...]  # (photo id in the fetched file, the same photo here): to take over
    already: int  # the same photos here that this computer has looked at itself: kept as they are
    only_there: int  # not on this computer
    only_here: int  # photos here that neither computer has looked at

    @property
    def same(self) -> int:
        return len(self.matches)


_LOCATE_SCRIPT = r"""
printf 'home=%s\n' "$HOME"
for d in "${FOTOTHIKI_CACHE_DIR:-}" "${XDG_CACHE_HOME:-$HOME/.cache}/fotothiki" "$HOME/Library/Caches/fotothiki" \
         "${LRLIGHT_CACHE_DIR:-}" "${XDG_CACHE_HOME:-$HOME/.cache}/lrlight" "$HOME/Library/Caches/lrlight"; do
    [ -n "$d" ] || continue
    if [ -f "$d/faces.sqlite" ]; then
        printf 'file=%s\n' "$d/faces.sqlite"
        printf 'size=%s\n' "$(wc -c < "$d/faces.sqlite" | tr -d ' ')"
        if [ -f "$d/faces.sqlite-wal" ]; then
            printf 'wal=%s\n' "$(wc -c < "$d/faces.sqlite-wal" | tr -d ' ')"
        else
            printf 'wal=0\n'
        fi
        break
    fi
done
exit 0
"""


def locate(run: RunRemote) -> RemoteFiles:
    """Ask the other computer (one POSIX sh script) for its home folder and its faces.sqlite."""
    try:
        out = run(_LOCATE_SCRIPT)
    except UnisonError as exc:
        raise OtherScanError(UNREACHABLE, sentence(UNREACHABLE, _OTHER)) from exc
    values: dict[str, str] = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in ("home", "file", "size", "wal") or key in values:
            raise OtherScanError(DAMAGED, sentence(DAMAGED, _OTHER))
        values[key] = value
    home = values.get("home", "")
    if not home.startswith("/"):
        raise OtherScanError(DAMAGED, sentence(DAMAGED, _OTHER))
    if "file" not in values:
        return RemoteFiles(home=home, file="")
    try:
        size, wal = int(values["size"]), int(values.get("wal", "0"))
    except (KeyError, ValueError) as exc:
        raise OtherScanError(DAMAGED, sentence(DAMAGED, _OTHER)) from exc
    if not values["file"].startswith("/") or size < 0 or wal < 0:
        raise OtherScanError(DAMAGED, sentence(DAMAGED, _OTHER))
    return RemoteFiles(home=home, file=values["file"], size=size, wal_size=wal)


def fetch_file(target: sshsetup.SshTarget, remote_file: str, dest: Path, *,
               on_bytes: Callable[[int], None] | None = None, cancel: threading.Event | None = None,
               ssh_command: str = "") -> None:
    """Copy one file from the other computer to ``dest`` (``ssh … cat``), telling ``on_bytes`` how many bytes
    have arrived so far. Raises ``unreachable``, ``damaged`` or ``cancelled``."""
    argv = [ssh_command or sshsetup.ssh_program(), *sshsetup.ssh_options(target), "-p", str(target.port),
            target.destination, "cat", shlex.quote(remote_file)]
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                env=system_env(), **hidden_window())
    except OSError as exc:
        raise OtherScanError(UNREACHABLE, sentence(UNREACHABLE, _OTHER)) from exc
    total = 0
    ok = False
    try:
        with open(dest, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise OtherScanError(CANCELLED, sentence(CANCELLED, _OTHER))
                chunk = proc.stdout.read(_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                total += len(chunk)
                if on_bytes is not None:
                    on_bytes(total)
        proc.stderr.read()
        code = proc.wait()
        if code == 255:
            raise OtherScanError(UNREACHABLE, sentence(UNREACHABLE, _OTHER))
        if code != 0:
            raise OtherScanError(DAMAGED, sentence(DAMAGED, _OTHER))
        ok = True
    except OSError as exc:
        raise OtherScanError(UNREACHABLE, sentence(UNREACHABLE, _OTHER)) from exc
    finally:
        if proc.poll() is None:
            proc.kill()
        for pipe in (proc.stdout, proc.stderr):
            pipe.close()
        proc.wait()
        if not ok:
            Path(dest).unlink(missing_ok=True)


def download(source: Source, folder: Path, *, run: RunRemote | None = None,
             fetch: Callable[..., None] | None = None,
             on_progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> tuple[Path, str]:
    """Bring the other computer's record into the empty ``folder`` and check it. Returns (the copy, the other
    computer's library folder as an absolute path). ``on_progress(bytes so far, bytes in all)``. ``run`` and
    ``fetch`` are for tests (defaults: ``unison.make_remote_runner(source.target)`` and ``fetch_file``).
    ``fetch(target, remote_file, dest, on_bytes=callable, cancel=event)`` is called like ``fetch_file``."""
    run = run or make_remote_runner(source.target)
    fetch = fetch or fetch_file
    try:
        return _download(source, Path(folder), run, fetch, on_progress, cancel)
    except OtherScanError as exc:
        raise OtherScanError(exc.code, sentence(exc.code, source.name)) from exc


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise OtherScanError(CANCELLED, "")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _remote_hashes(run: RunRemote, files: Sequence[str]) -> list[str]:
    words = " ".join(shlex.quote(f) for f in files)
    script = (
        "if command -v sha256sum >/dev/null 2>&1; then hashit() { sha256sum; }; else hashit() { shasum -a 256; }; fi\n"
        f"for f in {words}; do\n"
        "    printf 'hash=%s\\n' \"$(hashit < \"$f\" 2>/dev/null | cut -d' ' -f1)\"\n"
        "done\n"
        "exit 0\n"
    )
    try:
        out = run(script)
    except UnisonError as exc:
        raise OtherScanError(UNREACHABLE, "") from exc
    return [line[len("hash="):].strip() for line in out.splitlines() if line.startswith("hash=")]


def _download(source: Source, folder: Path, run: RunRemote, fetch: Callable[..., None],
              on_progress: Callable[[int, int], None] | None, cancel: threading.Event | None) -> tuple[Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    target_db = folder / "faces.sqlite"
    target_wal = folder / "faces.sqlite-wal"
    for attempt in (0, 1):
        _check_cancel(cancel)
        for leftover in (target_db, target_wal, folder / "faces.sqlite-shm"):
            leftover.unlink(missing_ok=True)
        remote = locate(run)
        if not remote.file:
            raise OtherScanError(NONE, "")
        _check_cancel(cancel)
        total = remote.size + remote.wal_size
        pairs = [(remote.file, target_db, 0)]
        if remote.wal_size > 0:
            pairs.append((remote.file + "-wal", target_wal, remote.size))
        for remote_file, dest, base in pairs:
            def progress(done: int, base: int = base) -> None:
                if on_progress is not None:
                    on_progress(base + done, total)

            fetch(source.target, remote_file, dest, on_bytes=progress, cancel=cancel)
            _check_cancel(cancel)
        there = _remote_hashes(run, [f for f, _d, _b in pairs])
        here = [_sha256(dest) for _f, dest, _b in pairs]
        _check_cancel(cancel)
        if there == here:
            break
        if attempt:
            raise OtherScanError(BUSY, "")
    _verify(target_db)
    library = source.remote_library
    if library == "~" or library.startswith("~/"):
        library = remote.home.rstrip("/") + library[1:]
    return target_db, library


def _verify(file: Path) -> None:
    """The copy is an Fotothiki record of this version with at least one photo looked at; left as one plain file."""
    try:
        db = sqlite3.connect(str(file))
        try:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise OtherScanError(DAMAGED, "")
            row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
            if row is None:
                raise OtherScanError(DAMAGED, "")
            if row[0] != str(faceindex.SCHEMA):
                raise OtherScanError(VERSION, "")
            count = db.execute("SELECT COUNT(*) FROM photos WHERE state = ?", (faceindex.OK,)).fetchone()[0]
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("PRAGMA journal_mode = DELETE")
        finally:
            db.close()
    except sqlite3.DatabaseError as exc:
        raise OtherScanError(DAMAGED, "") from exc
    if count == 0:
        raise OtherScanError(NONE, "")


def compare(file: Path, photos: Sequence[PhotoInfo], looked: Mapping[str, tuple[int, int, int]],
            local_library: Path | None, remote_library: str) -> Comparison:
    """Which photos of the fetched ``file`` are the same files as ``photos`` (every photo of this computer's
    mapped folders). ``looked`` is ``FaceIndex.files()``: what this computer has looked at itself."""
    resolved = Path(file).resolve()
    # Windows: "file:///C:/dir/faces.sqlite"; the path as quote() would write it ("C%3A%5C...") is not a path to SQLite
    uri = (resolved.as_uri() if sys.platform == "win32" else "file:" + urllib.parse.quote(str(resolved))) + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        rows = db.execute("SELECT id, path, size, mtime_ns FROM photos WHERE state = ? ORDER BY id",
                          (faceindex.OK,)).fetchall()
    finally:
        db.close()
    there = len(rows)

    def same_file(size: int, mtime_ns: int, photo: PhotoInfo) -> bool:
        return size == photo.size and mtime_ns // _SEC == photo.mtime_ns // _SEC

    pairs: list[tuple[int, PhotoInfo]] = []
    used: set[str] = set()
    left: list[tuple[int, str, int, int]] = []

    by_rel: dict[str, PhotoInfo | None] = {}  # None: two photos with the same normalised path
    if local_library is not None:
        for photo in photos:
            try:
                rel = photo.path.relative_to(local_library).as_posix()
            except ValueError:
                continue
            key = _nfc(rel)
            by_rel[key] = None if key in by_rel else photo
    prefix = remote_library.rstrip("/") + "/"
    for photo_id, path, size, mtime_ns in rows:
        here = by_rel.get(_nfc(path[len(prefix):])) if path.startswith(prefix) else None
        # "not in used": two names there that differ only in how their accents are stored are one name here
        if here is not None and str(here.path) not in used and same_file(size, mtime_ns, here):
            pairs.append((photo_id, here))
            used.add(str(here.path))
        else:
            left.append((photo_id, path, size, mtime_ns))

    free: dict[tuple[str, int, int], list[PhotoInfo]] = defaultdict(list)
    for photo in photos:
        if str(photo.path) not in used:
            free[(_nfc(photo.path.name), photo.size, photo.mtime_ns // _SEC)].append(photo)
    wanted: dict[tuple[str, int, int], list[int]] = defaultdict(list)
    for photo_id, path, size, mtime_ns in left:
        wanted[(_nfc(path.rsplit("/", 1)[-1]), size, mtime_ns // _SEC)].append(photo_id)
    for key, ids in wanted.items():
        candidates = free.get(key, ())
        if len(ids) == 1 and len(candidates) == 1:
            pairs.append((ids[0], candidates[0]))

    matches: list[tuple[int, PhotoInfo]] = []
    already = 0
    for photo_id, photo in sorted(pairs, key=lambda pair: pair[0]):
        seen = looked.get(str(photo.path))
        if seen is not None and seen[0] == photo.size and seen[1] == photo.mtime_ns:
            already += 1
        else:
            matches.append((photo_id, photo))
    taken = {str(photo.path) for _i, photo in matches}
    only_here = 0
    for photo in photos:
        seen = looked.get(str(photo.path))
        if (seen is not None and seen[0] == photo.size and seen[1] == photo.mtime_ns) or str(photo.path) in taken:
            continue
        only_here += 1
    return Comparison(there=there, matches=tuple(matches), already=already,
                      only_there=there - len(matches) - already, only_here=only_here)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def take_over(index: FaceIndex, file: Path, comparison: Comparison) -> int:
    """Record ``comparison.matches`` in ``index`` and bring their names in step with the sidecars here.
    Returns how many photos now have a record they did not have."""
    items: list[tuple[int, PhotoInfo, int]] = []
    sidecars: dict[Path, tuple[list[facetags.FaceTag], int]] = {}
    for photo_id, photo in comparison.matches:
        ns = facetags.tags_mtime_ns(photo.path)
        tags = facetags.load(photo.path) if ns else []
        if tags:
            sidecars[photo.path] = (tags, ns)
        items.append((photo_id, photo, 0 if tags else ns))
    taken = index.adopt_from(file, items)
    forgotten: list[Path] = []
    for path in taken:
        if path in sidecars:
            tags, ns = sidecars[path]
            if not index.retag(path, tags, ns):
                forgotten.append(path)
    if forgotten:
        index.forget(forgotten)
    return len(taken) - len(forgotten)
