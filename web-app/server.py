"""One private instance per owner and library."""
import os
import hmac
import secrets
from pathlib import Path

from flask import Flask

app = Flask(__name__)
root = Path(os.environ.get("DATA_DIR", "/data"))


@app.get("/healthz")
def health():
    return "ok"


import owner

app.config["MAX_CONTENT_LENGTH"] = 2_000_000
owner.install(app, root)


from functools import lru_cache
from flask import abort, request, send_file
from library_api import open_library


@lru_cache(maxsize=1)
def library():
    scratch.directory(root, "export")
    return open_library(root)


@app.post("/refresh")
def refresh():
    library().refresh()
    return {"ok": True}


from library_api import photo


@app.get("/image")
def image():
    lib = library()
    path = getattr(lib, "references", {}).get(request.args["id"])
    if path is None:
        abort(404)
    item = photo(lib, path)
    kind = request.args.get("kind", "thumb")
    if kind not in ("thumb", "display"):
        abort(400)
    local = lib.cache.fetch(lib.reader, item, kind)
    return send_file(local, mimetype="image/webp" if kind == "display" else "image/jpeg",
                     conditional=False, etag=False)


@app.get("/")
def home():
    return app.send_static_file("index.html")


import json


reference_key = secrets.token_bytes(32)


@app.route("/browse", methods=["GET", "POST"])
def browse():
    lib = library()
    data = request.json if request.method == "POST" else {}
    path = data.get("path", "")
    date = data.get("sort") == "date"
    group = data.get("group", "Folders")
    if group in ("Tags", "People"):
        items = json.loads(lib.browse_group(group, path, date))
    else:
        items = json.loads(lib.browse(path, date))
    refs = {name: hmac.digest(reference_key, name.encode(), "sha256").hex()
            for name, count in items if count == -1}
    lib.references.update({token: name for name, token in refs.items()})
    return {"items": items, "refs": refs}


from write_gate import writing


@app.post("/tags")
def tags():
    lib = library()
    path = request.json["path"]
    item = photo(lib, path)
    if "add" in request.json:
        lib.refresh()
        item = photo(lib, path)
        if (request.json.get("version") != [item.fingerprint, item.settings_hash]
                or path in lib.tags.pending() or path in lib.drafts.pending()):
            abort(409)
        with writing(lib, item):
            lib.tags.queue([item], request.json["add"], request.json["remove"])
            if lib.tags.publish(lib.store, only_path=path):
                with lib.tags.db as db:
                    db.execute("DELETE FROM queue WHERE path=? AND started=0", (path,))
                abort(409)
        lib.refresh()
        item = photo(lib, path)
    return {"names": json.loads(lib.tags.names([item])), "version": [item.fingerprint, item.settings_hash]}


import editing
from flask import Response


@app.post("/edit/start")
def start():
    return editing.begin(library(), request.json["path"], bool(request.json.get("original")))


@app.post("/edit/render")
def render():
    data = request.json
    editor = editing.active(library(), data)
    return Response(editor.render(json.dumps(data), data.get("mode", "light")), mimetype="image/jpeg")


@app.post("/edit/close")
def close():
    lib = library()
    editing.active(lib, request.json).work.cleanup()
    lib.ticket = lib.active = None
    return {"ok": True}


@app.post("/edit/auto")
def automatic():
    return {"light": json.loads(editing.active(library(), request.json).auto())}


@app.post("/edit/geometry")
def geometry():
    data = request.json
    editor = editing.active(library(), data)
    return {"crop": json.loads(editor.geometry(json.dumps(data["crop"]), data["op"],
                                              data.get("value", ""), data.get("dx", 0), data.get("dy", 0)))}


@app.post("/edit/save")
def save_edit():
    editing.save(library(), request.json)
    return {"ok": True}


@app.get("/pending")
def pending():
    lib = library()
    return {"paths": sorted(set(lib.drafts.pending() + lib.tags.pending()))}


@app.post("/retry")
def retry():
    lib = library()
    lib.refresh()
    path = request.json["path"]
    item = photo(lib, path)
    with writing(lib, item):
        if path in lib.tags.pending():
            if lib.tags.publish(lib.store, only_path=path):
                abort(409)
        elif path in lib.drafts.pending():
            if not lib.drafts.publish(lib, path):
                abort(409)
        else:
            abort(409)
    lib.refresh()
    return {"ok": True}


@app.get("/presets")
def presets():
    return {"presets": json.loads(library().export_options())}


@app.post("/export")
def export():
    lib = library()
    data = request.json
    path = data["path"]
    photo(lib, path)
    webp = data["format"] == "webp"
    lib.export_scratch = scratch.directory(root, "export")
    output = lib.export(path, data["preset"], webp, False, bool(data["border"]))
    return Response(output, mimetype="image/webp" if webp else "image/jpeg")


import jobs
import scratch


@app.post("/share")
def share():
    return jobs.enqueue(root, library(), request.json)


@app.post("/resume")
def resume():
    from werkzeug.exceptions import Conflict
    with jobs.database(root) as db:
        row = db.execute("SELECT manifest,done FROM jobs WHERE id=? AND state='failed'",
                         (request.json["id"],)).fetchone()
        if not row:
            abort(409)
        lib = library()
        lib.refresh()
        changed = []
        for frozen in json.loads(row["manifest"])["files"][row["done"]:]:
            try:
                current = photo(lib, frozen["path"])
                if (current.fingerprint, current.edits) == (frozen["hash"], frozen["edits"]):
                    continue
            except Conflict:
                pass
            changed.append(frozen["path"])
        if changed and request.json.get("confirm") != changed:
            return {"changed": changed}

        if not db.execute("UPDATE jobs SET state='queued' WHERE id=? AND state='failed'",
                          (request.json["id"],)).rowcount:
            abort(409)
        db.execute("DELETE FROM attempts WHERE job=?", (request.json["id"],))
    return {"ok": True}


@app.get("/shared")
def shared():
    client = jobs.galleries()

    with jobs.database(root) as db:
        active = db.execute("SELECT id,title,state,done,total FROM jobs WHERE state NOT IN ('complete','cancelled') ORDER BY rowid DESC")
        def details(row):
            lost = db.execute("SELECT path FROM omissions WHERE job=?", (row["id"],))
            return dict(row, skipped=[entry[0] for entry in lost])
        pending = [details(row) for row in active]
    galleries = [dict(g, url=jobs.link(client, g["slug"])) for g in client.list()]
    return {"jobs": pending, "galleries": galleries}


@app.post("/revoke")
def revoke():
    return jobs.cancel(root, request.json.get("jobs", []), request.json["slugs"])


@app.post("/desktop/share")
def desktop_share():
    return jobs.enqueue(root, library(), request.json, desktop=True), 202


@app.get("/desktop/jobs/<job>")
def desktop_status(job):
    with jobs.database(root) as db:
        row = db.execute("SELECT state,done,total,slug FROM jobs WHERE id=? AND desktop=1", (job,)).fetchone()
        if not row:
            abort(404)
        skipped = [r[0] for r in db.execute("SELECT path FROM omissions WHERE job=?", (job,))]
        return dict(state=row["state"], done=row["done"], total=row["total"], skipped=skipped,
                    url=jobs.link(jobs.galleries(), row["slug"]) if row["state"] in ("partial", "complete") else "")


@app.post("/renew")
def renew():
    from datetime import date
    from fotothiki.core.galleries import keep_longer_date
    client = jobs.galleries()
    slug = request.json["slug"]
    jobs.link(client, slug)
    expires = date.fromisoformat(client.get(slug)["expires_on"])
    client.patch(slug, expires_on=str(keep_longer_date(expires, date.today(), 30)))
    return {"ok": True}


@app.errorhandler(Exception)
def unavailable(error):
    from werkzeug.exceptions import HTTPException
    if isinstance(error, HTTPException):
        return error
    # Storage exceptions can contain paths and connection details.
    app.logger.warning("Private operation failed (%s)", type(error).__name__)
    return {"error": "Operation unavailable"}, 503


@app.after_request
def release_editor(response):
    if request.endpoint == "logout" and response.status_code == 200 and hasattr(library, "cache_info") and library.cache_info().currsize:
        lib = library()
        if getattr(lib, "active", None):
            lib.active.work.cleanup()
            lib.active = lib.ticket = None
    return response


@app.post("/discard")
def discard():
    import shutil
    from write_gate import records, settings_path

    lib = library()
    path = request.json["path"]
    db = lib.tags.db
    tag = db.execute("SELECT started FROM queue WHERE path=?", (path,)).fetchone()
    draft = db.execute("SELECT folder FROM drafts WHERE path=?", (path,)).fetchone()
    if not tag and not draft:
        abort(409)
    if (tag and tag[0]) or db.execute("SELECT 1 FROM publishing WHERE path=?", (path,)).fetchone():
        # A write may have succeeded without a log. Never erase that recovery information.
        lib.refresh()
        item = next((p for p in lib.catalogue.photos(path.rpartition("/")[0]) if p.path == path), None)
        if item and item.conflict:
            abort(409)
        target = settings_path(path)
        entry = lib.raw.stat(target)
        if entry and (entry.is_dir or entry.size > records.MAX_INLINE):
            abort(409)
        actual = records.content_hash(b"".join(lib.reader.read(target))) if entry else ""
        if actual != (item.settings_hash if item else ""):  # a photo deleted since has no settings either
            abort(409)
    with db:
        for table in ("queue", "publishing", "drafts"):
            db.execute(f"DELETE FROM {table} WHERE path=?", (path,))
    if draft and draft[0].startswith("save-") and Path(draft[0]).name == draft[0]:
        shutil.rmtree(lib.drafts.directory / draft[0], ignore_errors=True)
    lib.photos = {}
    return {"ok": True}
