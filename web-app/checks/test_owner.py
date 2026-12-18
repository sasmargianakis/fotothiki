import importlib

import pytest
from werkzeug.security import generate_password_hash

HEADERS = {"Origin": "https://localhost", "X-Fotothiki": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OWNER_HASH", generate_password_hash("test"))
    monkeypatch.setenv("OWNER_ORIGIN", HEADERS["Origin"])
    monkeypatch.setenv("ACCESS_MODE", "standalone")
    monkeypatch.setenv("ALLOW_STANDALONE", "yes")
    import server
    return importlib.reload(server).app.test_client()


def test_session(client, monkeypatch):
    assert client.get("/me").status_code == 401
    assert client.post("/login", json={}).status_code == 403
    assert client.post("/login", headers=HEADERS, json={"password": "test"}).status_code == 200
    assert client.get("/me").json["owner"]
    assert client.post("/logout", headers=HEADERS, json={}).status_code == 200
    assert client.get("/me").status_code == 401
    monkeypatch.delenv("ACCESS_MODE")
    assert client.get("/me").status_code == 403


def test_limit(client):
    for _ in range(6):
        assert client.post("/login", headers=HEADERS, json={}).status_code == 401
    assert client.post("/login", headers=HEADERS, json={}).status_code == 429


def test_factor(client, monkeypatch):
    import pyotp
    seed = pyotp.random_base32()
    monkeypatch.setenv("OWNER_TOTP", seed)
    def login(code):
        return client.post("/login", headers=HEADERS, json=dict(password="test", code=code)).status_code
    assert login("") == 401
    code = pyotp.TOTP(seed).now()
    assert login(code) == 200
    assert login(code) == 401
    monkeypatch.delenv("OWNER_TOTP")
    assert client.get("/me").status_code == 401
    assert login("") == 200


def test_access_claims(client, monkeypatch):
    import time
    from types import SimpleNamespace
    import jwt
    import owner
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.delenv("ACCESS_MODE")
    monkeypatch.setenv("ACCESS_ISSUER", "https://issuer.example")
    monkeypatch.setenv("ACCESS_AUD", "photos")
    monkeypatch.setenv("OWNER_EMAIL", "one@example.org")
    monkeypatch.setenv("ACCESS_SERVICE", "desktop")
    monkeypatch.setattr(owner, "keys", lambda issuer: SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())))
    now = int(time.time())
    def headers(**changes):
        claims = dict(iss="https://issuer.example", aud="photos", exp=now+120, iat=now)
        claims.update(changes)
        return {"Cf-Access-Jwt-Assertion": jwt.encode(claims, key, algorithm="RS256")}
    assert client.get("/", headers=headers(email="one@example.org")).status_code == 200
    assert client.get("/", headers=headers(email="two@example.org")).status_code == 403
    assert client.get("/", headers=headers(email="one@example.org", aud="other")).status_code == 403
    monkeypatch.setenv("OWNER_EMAIL", "one@example.org, two@example.org")
    for email, status in (("one@example.org", 200), ("two@example.org", 200), ("three@example.org", 403),
                          ("one@example.org, two@example.org", 403), ("example.org", 403), ("", 403), (" ", 403)):
        assert client.get("/", headers=headers(email=email)).status_code == status
    monkeypatch.setenv("OWNER_EMAIL", "")
    assert client.get("/", headers=headers(email="")).status_code == 403
    monkeypatch.setenv("OWNER_EMAIL", "one@example.org")
    assert client.get("/", headers=headers(common_name="desktop")).status_code == 403
    assert client.get("/me", headers=headers(email="one@example.org")).status_code == 401


def test_throttle_ignores_forwarded_headers(client, monkeypatch):
    for i in range(6):
        headers = dict(HEADERS, **{"X-Forwarded-For": f"192.0.2.{i}"})
        assert client.post("/login", headers=headers, json={}).status_code == 401
    assert client.post("/login", headers=HEADERS, json={}).status_code == 429
    assert client.post("/login", headers=HEADERS, json={"password": "test"},
                       environ_overrides={"REMOTE_ADDR": "192.0.2.8"}).status_code == 200
    monkeypatch.delenv("ALLOW_STANDALONE")
    assert client.get("/me").status_code == 403


def test_revoke_sessions(client):
    other = client.application.test_client()
    for device in (client, other):
        assert device.post("/login", headers=HEADERS, json={"password": "test"}).status_code == 200
    assert client.post("/logout", headers=HEADERS, json={}).status_code == 200
    assert other.get("/me").status_code == 200
    client.post("/login", headers=HEADERS, json={"password": "test"})
    assert other.post("/logout", headers=HEADERS, json={"everywhere": True}).status_code == 200
    assert client.get("/me").status_code == other.get("/me").status_code == 401


def test_service_audience(client, monkeypatch):
    """A path-scoped Access application signs its own audience. Neither side may use the other's."""
    import time
    from types import SimpleNamespace
    import jwt
    import owner
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.delenv("ACCESS_MODE")
    for name, value in dict(ACCESS_ISSUER="https://issuer.example", ACCESS_AUD="photos", DESKTOP_ACCESS_AUD="share",
                            OWNER_EMAIL="one@example.org", ACCESS_SERVICE="desktop", DESKTOP_KEY="d"*40).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(owner, "keys", lambda issuer: SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())))

    def status(path, bearer="d"*40, **changes):
        now = int(time.time())
        claims = dict(iss="https://issuer.example", exp=now+120, iat=now)
        claims.update(changes)
        return client.get(path, headers={"Cf-Access-Jwt-Assertion": jwt.encode(claims, key, algorithm="RS256"),
                                         "Authorization": "Bearer " + bearer}).status_code

    job = "/desktop/jobs/none"
    assert status(job, aud="share", common_name="desktop") == 404  # through every check, no such job
    assert status(job, aud="photos", common_name="desktop") == 403
    assert status(job, aud="share", common_name="other") == 403
    assert status(job, aud="share", email="one@example.org") == 403
    assert status(job, aud="share", common_name="desktop", bearer="x"*40) == 403
    assert status(job, aud="share", common_name="desktop", exp=1) == 403
    assert status("/", aud="share", common_name="desktop") == 403
    assert status("/", aud="share", email="one@example.org") == 403
    monkeypatch.delenv("DESKTOP_ACCESS_AUD")
    assert status(job, aud="photos", common_name="desktop") == 404
