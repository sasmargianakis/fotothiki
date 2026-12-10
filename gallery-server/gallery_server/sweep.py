"""Deletes expired galleries and stale upload leftovers."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime
from pathlib import Path

from .db import Database
from .store import remove_gallery_files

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
    if removed or stale:
        log.info("sweep: removed %d galleries, %d stale uploads", len(removed), stale)
    return {"galleries": removed, "incoming": stale, "pending": pending}


async def sweep_forever(run, interval: float = 3600):
    """Run `run()` (a blocking callable) now and then every `interval` seconds."""
    while True:
        try:
            await asyncio.to_thread(run)
        except Exception:  # never let the loop die
            log.exception("sweep failed")
        await asyncio.sleep(interval)
