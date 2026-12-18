"""One owner. Server-side session revocation and Cloudflare Access verification."""
import hashlib
import os
import secrets
import sqlite3
import time
from functools import lru_cache

import pyotp
import jwt
from flask import abort, request, g
from werkzeug.security import check_password_hash

from fotothiki import __version__

COOKIE = "__Host-fotothiki"


@lru_cache(maxsize=1)
def keys(issuer):
    return jwt.PyJWKClient(issuer + "/cdn-cgi/access/certs", timeout=5, headers={"User-Agent": "Fotothiki/Access"})


def edge():
    if os.getenv("ACCESS_MODE") == "standalone":
        if os.getenv("ALLOW_STANDALONE") != "yes":
            abort(403)
        g.login_source = digest("direct:" + (request.remote_addr or "unknown"))
        return
    issuer, audience = os.getenv("ACCESS_ISSUER", ""), os.getenv("ACCESS_AUD", "")
    if request.path.startswith("/desktop/"):
        audience = os.getenv("DESKTOP_ACCESS_AUD", audience)
    token = request.headers.get("Cf-Access-Jwt-Assertion", "")
    if not token or not issuer.startswith("https://") or not audience:
        abort(403)
    try:
        key = keys(issuer).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=audience,
                            issuer=issuer, options={"require": ["exp", "iat", "aud", "iss"]})
    except Exception:
        abort(403)
    if request.path.startswith("/desktop/"):
        if not claims.get("common_name") or claims["common_name"] != os.getenv("ACCESS_SERVICE"):
            abort(403)
    elif not claims.get("email") or claims["email"] not in [e.strip() for e in os.getenv("OWNER_EMAIL", "").split(",")]:
        abort(403)
    else:
        g.login_source = digest("edge:" + str(claims.get("identity_nonce") or claims.get("sub") or claims["email"]))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def install(app, root):
    def database():
        root.mkdir(exist_ok=True, parents=True)
        db = sqlite3.connect(root / "owner.sqlite")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, expires INTEGER, password TEXT);
        CREATE TABLE IF NOT EXISTS factors(step INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS login_attempts(at INTEGER, source TEXT);
        """)
        return db

    @app.after_request
    def headers(response):
        response.headers.update({
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                                       "base-uri 'none'; img-src 'self' blob:; form-action 'self'",
        })
        return response

    def sid():
        return digest(request.cookies.get(COOKIE, ""))

    @app.before_request
    def protect():
        if request.path == "/healthz":
            return
        edge()
        if request.path.startswith("/desktop/"):
            secret = os.getenv("DESKTOP_KEY", "")
            if len(secret) < 32 or not secrets.compare_digest(
                    request.headers.get("Authorization", "").encode(), ("Bearer " + secret).encode()):
                abort(403)
            return
        if request.method not in ("GET", "HEAD"):
            if request.headers.get("Origin") != os.getenv("OWNER_ORIGIN", "") or not request.is_json:
                abort(403)
            if not request.headers.get("Origin") or request.headers.get("X-Fotothiki") != "1":
                abort(403)
        if request.endpoint in ("home", "static", "login"):
            return
        with database() as db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=? AND expires>? AND password=?",
                              (sid(), time.time(), credentials())).fetchone():
                abort(401)

    @app.post("/login")
    def login():
        now = int(time.time())
        password = os.getenv("OWNER_HASH")
        if not password:
            abort(503)
        db = database()
        with db:
            db.execute("DELETE FROM login_attempts WHERE at<?", (now - 300,))
            total, local = db.execute("SELECT COUNT(*),COUNT(CASE WHEN source=? THEN 1 END) FROM login_attempts",
                                      (g.login_source,)).fetchone()
            if total >= 60 or local >= 6:
                abort(429)
            db.execute("INSERT INTO login_attempts VALUES(?,?)", (now, g.login_source))
        if not check_password_hash(password, str(request.json.get("password", ""))[:512]):
            abort(401)
        seed = os.getenv("OWNER_TOTP")
        if seed:
            step = now // 30
            if not pyotp.TOTP(seed).verify(str(request.json.get("code", "")), for_time=now):
                abort(401)
            with db:
                db.execute("DELETE FROM factors WHERE step<?", (step,))
                if not db.execute("INSERT OR IGNORE INTO factors VALUES(?)", (step,)).rowcount:
                    abort(401)
        token = secrets.token_urlsafe(32)
        with db:
            db.execute("DELETE FROM login_attempts WHERE source=?", (g.login_source,))
            db.execute("DELETE FROM sessions WHERE expires<=? OR id=?", (now, sid()))
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), now+43200, credentials()))
        response = app.json.response(ok=True)
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="Strict", max_age=43200)
        return response

    @app.post("/logout")
    def logout():
        with database() as db:
            if request.json.get("everywhere") is True:
                db.execute("DELETE FROM sessions")
            else:
                db.execute("DELETE FROM sessions WHERE id=?", (sid(),))
        response = app.json.response(ok=True)
        response.headers["Clear-Site-Data"] = '"cache", "storage"'
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="Strict")
        return response

    @app.get("/me")
    def identity():
        return {"owner": True, "version": __version__, "access": os.getenv("ACCESS_MODE") != "standalone"}

def credentials():
    return digest(os.getenv("OWNER_HASH", "") + ":" + os.getenv("OWNER_TOTP", ""))


if __name__ == "__main__":
    from getpass import getpass
    from werkzeug.security import generate_password_hash

    password = getpass("New owner password (16+ characters): ")
    if len(password) < 16 or password != getpass("Repeat password: "):
        raise SystemExit("Password short or mismatched")
    print("OWNER_HASH=" + generate_password_hash(password))
    if input("Generate optional authenticator seed? [y/N] ").lower() == "y":
        print("OWNER_TOTP=" + pyotp.random_base32())
