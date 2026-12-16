"""Storage sync on the phone: the desktop's own manager (``fotothiki/storagesync.py``), unchanged, running on the
Qt stand-ins of ``fotothiki/core/eventloop.py``. The Kotlin side (``RealSync.kt``) calls the functions below from
its worker thread; each one runs on the loop thread, as the desktop's screens run on the main thread. What the
manager reports comes back as JSON, and every signal becomes one ``event(name)`` call on the Kotlin object, which
then reads what it needs.

A login travels only in the draft handed to ``test_connection``, ``look_at_storage``, ``turn_on`` and
``change_login``. It is never part of anything returned here (``Draft`` is not returned) and never logged.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
from datetime import datetime
from pathlib import Path

from fotothiki import storagesync as S
from fotothiki.core import eventloop as ev
from fotothiki.core import library as photos
from fotothiki.core import storage_config as sc

log = logging.getLogger("fotothiki.phone_sync")

# The manager speaks of "this computer"; the phone says "this phone". Only these fields are words for people;
# paths, ids and answers are left exactly as they are.
TEXT_FIELDS = frozenset({"title", "text", "note", "footer", "label", "message", "device", "reason", "error",
                         "detail", "display"})  # fmt: skip
WORDS = (
    ("This computer's", "This phone's"), ("this computer's", "this phone's"),
    ("This computer", "This phone"), ("this computer", "this phone"),
    ("computer-to-computer", "computer-to-computer"),  # the other kind of Sync keeps its name
)  # fmt: skip
RESULTS = ("testFinished", "foundReady", "setupFinished", "joinReady", "syncFinished", "heldLoaded",
           "heldRestored", "heldEmptied", "checkFinished", "keepLoaded", "freedFinished", "taskFinished",
           "hostKeyQuestion")  # fmt: skip
EVENTS = ("changed", "progressChanged", "questionsChanged", "busyChanged", "pathsChanged") + RESULTS

_lock = threading.Lock()
_loop: ev.Loop | None = None
_m: S.StorageSync | None = None
_events = None  # the Kotlin object: event(name)
_last: dict[str, str] = {}  # the latest payload of each result signal, as JSON
_host = None  # the server identity the last test asked about (sshsetup.HostCheck)
_library: Path | None = None
# The one original being fetched into the cache: (where the engine writes it, its place in the cache, the
# fingerprint that was asked for). Kotlin never starts a second fetch before the first one ends.
_fetching: tuple[Path, Path, str] | None = None


class _NoDrives:
    """The phone has no external drives: its library is in the app's own folder."""

    volumes: list = []


def phone_words(text: str) -> str:
    for old, new in WORDS:
        text = text.replace(old, new)
    return text


def _plain(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _plain({f.name: getattr(value, f.name) for f in dataclasses.fields(value)})
    if isinstance(value, dict):
        return {str(k): (phone_words(v) if k in TEXT_FIELDS and isinstance(v, str) else _plain(v))
                for k, v in value.items()}  # fmt: skip
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_plain(v) for v in value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return phone_words(str(value))


def to_json(value) -> str:
    return json.dumps(_plain(value), ensure_ascii=False)


def _status_json(status: S.Status) -> str:
    out = _plain(status)
    out["dot"] = status.dot
    return json.dumps(out, ensure_ascii=False)


def draft_of(text: str) -> S.Draft:
    """A draft from the set-up screen's JSON. Unknown keys are refused, so a typo cannot drop a login quietly."""
    data = json.loads(text)
    names = {f.name for f in dataclasses.fields(S.Draft)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown draft fields: {sorted(unknown)}")
    return S.Draft(**data)


def _on_loop(fn):
    if _loop is None:
        raise RuntimeError("storage sync is not open")
    return _loop.call(fn, timeout=60)


# ---- opening ------------------------------------------------------------------------------------
def open(library: str, events, *, autostart: bool = True) -> None:  # noqa: A001 - the Kotlin side's name
    """Make the manager for the library folder ``library``. Nothing is contacted while storage sync is off."""
    global _loop, _m, _events, _library
    with _lock:
        if _m is not None:
            _events = events
            return
        _library = Path(library)
        _events = events
        _loop = ev.default_loop()

        def make() -> S.StorageSync:
            cfg = sc.StorageConfig.load()
            cfg.keep_previews = True  # a phone shows what it does not keep from previews (#23)
            m = S.StorageSync(_NoDrives(), cfg, autostart=autostart, may_sync=_must_wait)
            for name in EVENTS:
                getattr(m, name).connect(lambda *args, n=name: _signal(n, args))
            return m

        _m = _loop.call(make, timeout=60)


def _must_wait() -> str:
    """Asked before each sync: "wifi" while "Wi-Fi only" is on and the phone is on a network that costs data."""
    events = _events
    if events is None:
        return ""
    try:
        return str(events.mustWait() or "")
    except Exception as exc:  # the phone could not say: sync, as the desktop would
        log.warning("could not read the network: %s", type(exc).__name__)
        return ""


def index_photos(paths) -> None:
    """Scan both sides of a rename. A missing file tells Android to remove its old entry."""
    if _events is None or _library is None:
        return
    files = []
    for path in dict.fromkeys(map(Path, paths)):
        if not path.is_relative_to(_library) or not photos.is_image(path):
            continue
        if not any(part.startswith(".") for part in path.relative_to(_library).parts):
            files.append(str(path))
    if files:
        try:
            _events.indexPhotos(json.dumps(files, ensure_ascii=False))
        except Exception as exc:
            log.warning("could not update the media index: %s", type(exc).__name__)


def _signal(name: str, args: tuple) -> None:
    global _host
    if name == "taskFinished" and args and args[0] == "fetch":
        args = _fetched(tuple(args))
    if name == "pathsChanged":
        index_photos(args[0])
    elif name == "hostKeyQuestion":
        _host = args[0] if args else None
        check = _host
        found = getattr(check, "found", None)
        _last[name] = to_json({"state": getattr(check, "state", ""), "host": getattr(check, "host", ""),
                               "port": getattr(check, "port", 0), "saved": getattr(check, "saved", ""),
                               "found": getattr(found, "fingerprint", "") if found is not None else ""})  # fmt: skip
    elif name in RESULTS:
        _last[name] = to_json(list(args))
    events = _events
    if events is not None:
        try:
            # The payload travels with its own event: a later result of the same kind cannot stand in for it.
            events.event(name, _last.get(name) if name in RESULTS else None)
        except Exception:  # the screen may be gone; the next read gets the state anyway
            pass


def last(name: str) -> str | None:
    """The payload of the latest ``name`` signal, as a JSON list of its arguments (None: not yet)."""
    return _last.get(name)


def forget(name: str) -> None:
    _last.pop(name, None)


# ---- what the screens read --------------------------------------------------------------------
def status() -> str:
    return _status_json(_on_loop(lambda: _m.status()))


def run() -> str | None:
    value = _on_loop(lambda: _m.run())
    return None if value is None else to_json(value)


def questions() -> str:
    return to_json(_on_loop(lambda: _m.questions()))


def join_summary() -> str | None:
    value = _on_loop(lambda: _m.join_summary())
    return None if value is None else to_json(value)


def storage() -> str | None:
    value = _on_loop(lambda: _m.storage())
    return None if value is None else to_json(value)


def library() -> str:
    return to_json(_on_loop(lambda: _m.library()))


def devices() -> str:
    return to_json(_on_loop(lambda: _m.devices()))


def settings() -> str:
    def read():
        cfg = _m.config
        return {"enabled": cfg.enabled, "automatic": cfg.automatic, "limit": cfg.delete_limit,
                "days": cfg.hold_days, "name": cfg.device_name, "kind": cfg.kind, "sftp_port": cfg.sftp.port}  # fmt: skip

    return to_json(_on_loop(read))


# ---- what the screens do ----------------------------------------------------------------------
def test_connection(draft: str) -> bool:
    """Test ``draft`` (JSON), or with "" the storage this phone syncs with and its stored login."""
    forget("testFinished")
    d = draft_of(draft) if draft else None
    return _on_loop(lambda: _m.test_connection(d))


def make_library_folder(draft: str) -> bool:
    """Set-up, SFTP: make the library's folder that a test found missing, then test again (``testFinished``)."""
    forget("testFinished")
    d = draft_of(draft)
    return _on_loop(lambda: _m.make_library_folder(d))


def trust_host() -> None:
    check = _host
    if check is not None:
        _on_loop(lambda: _m.trust_host(check))


def forget_host() -> None:
    """The owner says the SFTP server was replaced: forget its saved key, so the next test asks as for a new one."""
    check = _host
    if check is not None:
        _on_loop(lambda: _m.forget_host(check))


def look_at_storage(draft: str) -> bool:
    forget("foundReady")
    d = draft_of(draft)
    return _on_loop(lambda: _m.look_at_storage(d, _library))


def turn_on(draft: str, name: str, previews_only: bool = True) -> bool:
    """Set up storage sync. "Previews only" is a phone's first choice (mockups/mobile.html, approved)."""
    forget("setupFinished")
    d = draft_of(draft)

    def go() -> bool:
        _m.config.previews_only = bool(previews_only)
        return _m.turn_on(d, name, _library)

    return _on_loop(go)


def change_login(draft: str) -> bool:
    d = draft_of(draft)
    return _on_loop(lambda: _m.change_login(d))


def start_join() -> bool:
    return _on_loop(lambda: _m.start_join())


def sync_now() -> bool:
    return _on_loop(lambda: _m.sync_now())


def pause() -> None:
    _on_loop(lambda: _m.pause())


def stop() -> None:
    _on_loop(lambda: _m.stop())


def note_change() -> None:
    """The phone changed something in the library (added, edited, deleted): sync a little later."""
    if _m is not None:
        _on_loop(lambda: _m.note_change())


def answer(question_id: str, answer_: str) -> None:
    _on_loop(lambda: _m.answer(question_id, answer_))


def note_deleted(rels) -> None:
    """The owner is deleting these library files with the app (a photo and its settings file). It is written
    down for the sync before they are moved away: on a phone that shows previews a photo that is simply not here
    counts as "not kept", and only its settings would be deleted on every device (#19). Nothing happens while
    sync is off. Raises when it could not be written down; the files then stay where they are."""
    if not enabled():
        return
    from fotothiki.core.storagesync.state import note_owner_deleted

    note_owner_deleted(sc.state_file(), list(rels))


def load_keep() -> bool:
    forget("keepLoaded")
    return _on_loop(lambda: _m.load_keep())


def set_kept(skip_folders: str) -> bool:
    skip = list(json.loads(skip_folders))
    return _on_loop(lambda: _m.set_kept(skip))


def set_previews_only(on: bool) -> bool:
    forget("freedFinished")
    return _on_loop(lambda: _m.set_previews_only(bool(on)))


def free_folder(folder: str) -> bool:
    """"Free up space" for one folder: with "Previews only" its photos leave after the next sync; otherwise the
    folder stops being kept here (as in "Keep chosen folders"). Ends with the event ``freedFinished``."""
    forget("freedFinished")

    def go() -> bool:
        cfg = _m.config
        if cfg.keep_previews and cfg.previews_only:
            return _m.free_now([folder])
        return _m.set_kept(list(cfg.skip_folders) + [folder])

    return _on_loop(go)


def previews() -> str:
    """{library path: preview file} of the photos this phone shows from a preview, as the last sync left them."""
    if _m is None:
        return "{}"
    return json.dumps(_on_loop(lambda: _m.previews()))


def enabled() -> bool:
    return _m is not None and _on_loop(lambda: _m.config.enabled)


def _digest(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with Path(path).open("rb") as f:  # this module's own open() is the Kotlin side's
        while piece := f.read(1 << 20):
            h.update(piece)
    return h.hexdigest()


def _fetched(args: tuple) -> tuple:
    """A fetch into the cache ended: its bytes go to their place only if they are the version that was asked for
    (the storage may have a newer one by now). Otherwise they are thrown away and the fetch counts as failed."""
    global _fetching
    pending, _fetching = _fetching, None
    if pending is None:
        return args
    temp, dest, expected = pending
    ok = len(args) > 1 and bool(args[1])
    try:
        if ok and temp.is_file() and _digest(temp) == expected:
            temp.replace(dest)  # the app's cache, named by that fingerprint
            return args
        if ok:
            args = (args[0], False, "The photo changed on the storage. Try again after the next sync.")
    except OSError:
        args = (args[0], False, "")
    finally:
        temp.unlink(missing_ok=True)
    return args


def fetched_path(rel: str) -> Path | None:
    """Where an original fetched to be used once (export, 100 %) is kept: the app's cache, never the library."""
    import os

    # Two libraries (or two revisions) can have different originals under the same name.
    preview = _on_loop(lambda: _m.previews().get(rel)) if _m is not None else None
    if not preview:
        return None
    return Path(os.environ.get("FOTOTHIKI_CACHE_DIR", "/tmp")) / "fetched" / Path(preview).stem / rel


def fetch(rel: str, keep: bool) -> str:
    """Bring the original of ``rel`` from the storage: into the library when ``keep`` (then it is simply kept
    here), else into the cache. Ends with the event ``taskFinished`` ("fetch"). Returns where it will be, or ""
    when it cannot start (sync off). A copy already in the cache is used as it is."""
    global _fetching
    if not enabled() or not rel or rel.startswith("/") or ".." in rel.split("/") or _fetching is not None:
        return ""
    dest = (_library / rel) if keep else fetched_path(rel)
    if dest is None:
        return ""
    if keep:
        # Into the library: the storage's current version is the right one to keep (the next sync agrees).
        if dest.is_file():
            return str(dest)
        forget("taskFinished")
        return str(dest) if _on_loop(lambda: _m.fetch_original(rel, dest)) else ""
    expected = dest.parts[-len(Path(rel).parts) - 1]  # the fingerprint of the version shown: fetched_path's folder
    if dest.is_file():
        try:
            if _digest(dest) == expected:
                return str(dest)
        except OSError:
            pass
        dest.unlink(missing_ok=True)  # a cached copy of another version: never used, fetched again
    import secrets

    temp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}.fetching")
    forget("taskFinished")
    _fetching = (temp, dest, expected)
    if _on_loop(lambda: _m.fetch_original(rel, temp, expect=expected)):
        return str(dest)
    _fetching = None
    return ""


def check_storage() -> bool:
    forget("checkFinished")
    return _on_loop(lambda: _m.check_storage())


def load_held() -> bool:
    forget("heldLoaded")
    return _on_loop(lambda: _m.load_held())


def restore_held(batch: str, rels: str) -> bool:
    wanted = list(json.loads(rels))
    return _on_loop(lambda: _m.restore_held(batch, wanted))


def empty_held(batches: str = "") -> bool:
    """Empty the storage's holding folder: only the batches the owner was shown (JSON list), when given."""
    shown = list(json.loads(batches)) if batches else None
    return _on_loop(lambda: _m.empty_held(shown))


def set_automatic(on: bool) -> None:
    _on_loop(lambda: _m.set_automatic(bool(on)))


def set_delete_limit(photos: int) -> None:
    _on_loop(lambda: _m.set_delete_limit(int(photos)))


def set_hold_days(days: int) -> None:
    _on_loop(lambda: _m.set_hold_days(int(days)))


def set_device_name(name: str) -> None:
    _on_loop(lambda: _m.set_device_name(str(name)))


def turn_off() -> None:
    _on_loop(lambda: _m.turn_off())


def close() -> None:
    global _m
    with _lock:
        if _m is not None and _loop is not None:
            _loop.call(_m.shutdown, timeout=60)
        _m = None
