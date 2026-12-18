"""One publisher per data volume. A manifest freezes membership and edits at confirmation."""
import hashlib
import json
import os
import sqlite3
import tempfile
import scratch
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import abort, jsonify
from werkzeug.exceptions import Conflict
from fotothiki.core.galleries import upload_name
from fotothiki.core.storage.base import NotFound
from fotothiki.core.share import render_share_files
from fotothiki.core.thumbnails import settings_from
from library_api import ViewerReader, _open, photo
from sharing import galleries, link


def database(root):
    db = sqlite3.connect(root / "jobs.sqlite")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, title TEXT, state TEXT, done INTEGER, total INTEGER,
        slug TEXT, desktop INTEGER, manifest TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS omissions(job TEXT, path TEXT, PRIMARY KEY(job,path))")
    db.execute("CREATE TABLE IF NOT EXISTS attempts(job TEXT PRIMARY KEY, position INTEGER, count INTEGER)")
    db.execute("""CREATE TABLE IF NOT EXISTS receipts(
        caller TEXT, nonce TEXT, digest TEXT, job TEXT, PRIMARY KEY(caller,nonce))""")
    return db


def snapshot(lib, data, desktop=False):
    lib.refresh()
    if desktop:
        items = []
        stale = 0
        for expected in data["photos"]:
            try:
                item = photo(lib, expected["path"])
            except Conflict:
                stale += 1
                continue
            if (item.fingerprint, item.edits) != (expected["hash"], expected["edits"]):
                stale += 1
            items.append(item)
        if stale:
            response = jsonify(stale=stale)
            response.status_code = 409
            abort(response)
    elif "paths" in data:
        items = [photo(lib, path) for path in data["paths"]]
    elif data.get("folder"):
        items = lib.catalogue.subtree(data["folder"])
    else:
        items = lib.tags.groups()["Tags"].get(data["tag"].casefold(), ("", []))[1]
    names, files = set(), []
    for item in items:
        if item.edits is None or item.conflict:
            abort(409)
        name = upload_name(Path(item.path).stem, names)
        names.add(name.lower())
        files.append(dict(path=item.path, hash=item.fingerprint, edits=item.edits, size=item.size,
                          settings=item.settings.hex() if item.settings else "", name=name, date=item.mtime))
    if not files:
        abort(409)
    return files


def enqueue(root, lib, data, desktop=False):
    db = database(root)
    if desktop:
        nonce = data.get("request_id", "")
        if not isinstance(nonce, str) or len(nonce) != 32 or any(c not in "0123456789abcdef" for c in nonce):
            abort(400)
        caller = os.getenv("ACCESS_SERVICE") or "single-desktop"
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        receipt = db.execute("""SELECT digest,job,total,state FROM receipts JOIN jobs ON job=id
                                WHERE caller=? AND nonce=?""", (caller, nonce)).fetchone()
        if receipt:
            if receipt["digest"] != digest:
                abort(409)
            if receipt["state"] in ("cancelled", "revoking", "check cancellation"):
                abort(410)  # the id is spent: the desktop makes a new one if the owner shares again
            return {"id": receipt["job"], "total": receipt["total"]}
    files = snapshot(lib, data, desktop)
    title, size, days = data["title"].strip(), data["size"], int(data["days"])
    if not 1 <= days <= 365 or size not in ("large", "full") or not 1 <= len(title) <= 120:
        abort(400)
    job = uuid.uuid4().hex
    manifest = dict(files=files, size=size, expires=str(date.today()+timedelta(days=days)),
                    library=lib.reader.library_id, origin=galleries().base_url)
    with db:
        if desktop:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (caller, nonce, digest, job))
        db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)",
                   (job, title, "queued", 0, len(files), "", desktop, json.dumps(manifest)))
    return {"id": job, "total": len(files)}


class Changed(Exception):
    pass


def render(reader, item, size, taken):
    with tempfile.TemporaryDirectory(dir=scratch.directory(os.environ["DATA_DIR"], "publisher") if __name__ == "__main__" else None) as work:
        source = Path(work) / ("photo" + Path(item["path"]).suffix)
        digest = hashlib.sha256()
        with source.open("wb") as stream:
            for chunk in reader.read(item["path"]):
                if stream.tell()+len(chunk) > item["size"]:
                    raise Changed("Source grew")
                digest.update(chunk)
                stream.write(chunk)
        if digest.hexdigest() != item["hash"] or source.stat().st_size != item["size"]:
            raise Changed("Source changed")
        return render_share_files(source, settings_from(bytes.fromhex(item["settings"]) or None), size, taken)


def remove_public(db, client, slug):
    from fotothiki.core.galleryclient import GalleryError
    link(client, slug)
    try:
        client.delete(slug)
    except GalleryError as error:
        if error.status != 404:
            return False
    with db:
        db.execute("DELETE FROM omissions WHERE job IN (SELECT id FROM jobs WHERE slug=?)", (slug,))
        db.execute("UPDATE jobs SET state='cancelled',manifest=NULL WHERE slug=?", (slug,))
    return True


def cancel(root, ids, slugs):
    db = database(root)
    targets = set(slugs)
    unresolved = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        for job in set(ids):
            row = db.execute("SELECT slug,state FROM jobs WHERE id=?", (job,)).fetchone()
            if not row or row["state"] == "cancelled":
                continue
            if row["slug"]:
                targets.add(row["slug"])
            elif row["state"] in ("check galleries", "check cancellation"):
                unresolved.append(job)
                db.execute("UPDATE jobs SET state='check cancellation',manifest=NULL WHERE id=?", (job,))
            else:
                db.execute("UPDATE jobs SET state='cancelled',manifest=NULL WHERE id=?", (job,))
        for slug in targets:
            db.execute("UPDATE jobs SET state='revoking',manifest=NULL WHERE slug=?", (slug,))
    client = galleries()
    return dict(failed=[slug for slug in targets if not remove_public(db, client, slug)],
                unresolved=unresolved)


def process(root, reader=None):
    db = database(root)
    with db:
        # One publisher per volume, so none of these is being created any more. No photo is sent before
        # the link is known: at most an empty gallery is left, and Shared lists it for the owner to revoke.
        db.execute("UPDATE jobs SET state='cancelled' WHERE state='check cancellation'")
    row = db.execute("SELECT * FROM jobs WHERE state IN ('queued','running') ORDER BY rowid LIMIT 1").fetchone()
    if not row:
        return False
    job, slug = row["id"], row["slug"]

    def update(state, done):
        with db:
            return db.execute("""UPDATE jobs SET state=?,done=?,slug=? WHERE id=?
                                 AND state IN ('queued','running','check galleries')""",
                              (state, done, slug, job)).rowcount

    done = row["done"]
    store = None
    try:
        plan = json.loads(row["manifest"])
        client = galleries()
        if reader is None:
            store = _open(json.loads(os.environ["STORAGE_JSON"]))
            reader = ViewerReader(store, os.environ["LIBRARY_ID"])
        if plan["library"] != reader.library_id or plan["origin"] != client.base_url:
            raise ValueError("Destination changed")
        dates = [datetime.fromtimestamp(f["date"]).astimezone() if f["date"] else None for f in plan["files"]]
        days = [d.date() for d in dates if d] or [date.today()]
        if not slug:
            # Create isn't idempotent. Never blindly repeat it after a lost response.
            if not update("check galleries", done):
                return True
            slug = client.create(row["title"], str(min(days)), str(max(days)), plan["expires"])["slug"]
            link(client, slug)
        if not update("running", done):
            if slug:
                with db:
                    db.execute("UPDATE jobs SET slug=?,state='revoking' WHERE id=? AND state='check cancellation'",
                               (slug, job))
                remove_public(db, client, slug)
            return True
        while done < row["total"]:
            if not db.execute("SELECT 1 FROM jobs WHERE state='running' AND id=?", (job,)).fetchone():
                return True
            with db:
                attempts = db.execute("""INSERT INTO attempts VALUES(?,?,1)
                    ON CONFLICT(job) DO UPDATE SET position=excluded.position,
                    count=CASE WHEN position=excluded.position THEN count+1 ELSE 1 END
                    RETURNING count""", (job, done)).fetchone()[0]
            if attempts > 3:
                update("failed", done)
                return True
            item, taken = plan["files"][done], dates[done]
            try:
                files = render(reader, item, plan["size"], taken)
            except (Changed, NotFound):
                with db:
                    db.execute("INSERT OR IGNORE INTO omissions VALUES(?,?)", (job, item["path"]))
                    done += 1
                    db.execute("UPDATE jobs SET done=? WHERE id=?", (done, job))
                continue
            edition = uuid.uuid5(uuid.UUID(job), str(done)).hex
            for kind in ("thumb", "view", "full"):
                if not db.execute("SELECT 1 FROM jobs WHERE state='running' AND id=?", (job,)).fetchone():
                    return True
                client.put_photo(slug, item["name"], kind, getattr(files, kind),
                                 taken.isoformat(timespec="seconds") if taken else "", edition=edition)
            done += 1
            update("running", done)
        with db:
            missing = db.execute("SELECT COUNT(*) FROM omissions WHERE job=?", (job,)).fetchone()[0]
            state = "partial" if missing else "complete"
            db.execute("UPDATE jobs SET state=?,manifest=NULL WHERE id=? AND state='running'", (state, job))
    except Exception:
        status = db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
        if status and status[0] != "check galleries":
            update("failed", done)
    finally:
        if store:
            store.close()
    return True


if __name__ == "__main__":
    root = Path(os.environ["DATA_DIR"])
    import signal
    def terminate(*args):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
    scratch.directory(root, "publisher")
    while True:
        if not process(root):
            time.sleep(2)
