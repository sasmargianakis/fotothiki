"""Submit only immutable photo references to the private web app."""
import hashlib
import sqlite3
import uuid
import json
from .paths import config_dir
from .galleryclient import USER_AGENT
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import secrets
from .sidecar import settings_token

KEY = "private-web-share"


def configure(url, root, client, secret, token):
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or not root or not Path(root).is_absolute() or not Path(root).is_dir()
            or not client or not secret or len(token) < 32):
        raise ValueError("Check HTTPS origin, library folder and credentials")
    secrets.set_secret(KEY, json.dumps([url.rstrip("/"), root, client, secret, token]))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def submit(config, request):
    from .storagesync.scan import fingerprint

    url, root, client, secret, token = json.loads(config)
    base = Path(root).resolve()
    entries = [dict(path=p.path.resolve().relative_to(base).as_posix(), hash=fingerprint(p.path)[0],
                    edits=settings_token(p.settings)) for p in request.photos]
    payload = dict(title=request.title, days=request.days, size=request.size, photos=entries)
    # Retain only a digest and nonce until the server confirms durable acceptance.
    digest = hashlib.sha256(json.dumps([url, client, payload], sort_keys=True).encode()).hexdigest()
    db = sqlite3.connect(config_dir() / "web-requests.sqlite")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS pending(digest TEXT PRIMARY KEY, nonce TEXT)")
        db.execute("INSERT OR IGNORE INTO pending VALUES (?,?)", (digest, uuid.uuid4().hex))
        nonce, = db.execute("SELECT nonce FROM pending WHERE digest=?", (digest,)).fetchone()
    payload["request_id"] = nonce
    req = Request(url + "/desktop/share", json.dumps(payload).encode(),
                  {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Authorization": "Bearer " + token,
                   "CF-Access-Client-Id": client, "CF-Access-Client-Secret": secret})
    try:
        with build_opener(NoRedirect()).open(req, timeout=150) as response:
            if response.status != 202:
                raise ValueError("No acceptance")
            job = json.load(response)["id"]
            with db:
                db.execute("DELETE FROM pending WHERE digest=? AND nonce=?", (digest, nonce))
            return job, 0
    except HTTPError as exc:
        if exc.code == 410:  # cancelled on the web: sharing this again is a new request
            with db:
                db.execute("DELETE FROM pending WHERE digest=? AND nonce=?", (digest, nonce))
        if exc.code != 409:
            raise
        return "", int(json.load(exc)["stale"])
    finally:
        db.close()
