"""Deletes expired galleries and stale upload leftovers."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime
from pathlib import Path

from .db import Database
from .store import KINDS, remove_gallery_files, split_file_name, valid_slug

log = logging.getLogger("gallery_server.sweep")
STALE_SECONDS = 24 * 3600


def sweep(db: Database, photos_dir: Path, today: date, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    removed = []
    pending = 0
    stamp = datetime.now().isoformat(timespec="seconds")
    # expired and already-tombstoned galleries: the row goes only once the files are gone,
    # so a failed cleanup is retried on the next sweep (and after a restart)
    for slug in db.cleanup_slugs(today.isoformat()):
        db.tombstone(slug, stamp)
        if remove_gallery_files(photos_dir, slug):
            db.delete_gallery(slug)
            removed.append(slug)
        else:
            pending += 1
            log.warning("sweep: files of gallery %s could not be removed yet; will retry", slug)
    stale = 0
    incoming = photos_dir / ".incoming"
    if incoming.is_dir():
        for f in incoming.iterdir():
            try:
                if f.is_file() and now - f.stat().st_mtime > STALE_SECONDS:
                    f.unlink()
                    stale += 1
            except OSError:
                pass
    stale += _old_editions(db, photos_dir, now)
    if removed or stale:
        log.info("sweep: removed %d galleries, %d stale uploads", len(removed), stale)
    return {"galleries": removed, "incoming": stale, "pending": pending}


def _old_editions(db: Database, photos_dir: Path, now: float) -> int:
    """Files no photo shows any more (an edition that was replaced, or one that was never finished), a day
    after they were last written or replaced (the server touches a file when its edition is replaced)."""
    gone = 0
    try:
        slugs = [d.name for d in photos_dir.iterdir() if d.is_dir() and valid_slug(d.name)]
    except OSError:
        return 0
    for slug in slugs:
        shown = db.editions(slug)
        for kind in KINDS:
            try:
                files = list((photos_dir / slug / kind).iterdir())
            except OSError:
                continue
            for f in files:
                parts = split_file_name(f.name)
                if parts is None or (parts[0] in shown and shown[parts[0]] == parts[1]):
                    continue
                try:
                    if (now - f.stat().st_mtime > STALE_SECONDS
                            and db.expire_kind(slug, parts[0], kind, parts[1], f, now - STALE_SECONDS)):
                        gone += 1
                except OSError:
                    pass
    return gone


async def sweep_forever(run, interval: float = 3600):
    """Run `run()` (a blocking callable) now and then every `interval` seconds."""
    while True:
        try:
            await asyncio.to_thread(run)
        except Exception:  # never let the loop die
            log.exception("sweep failed")
        await asyncio.sleep(interval)
