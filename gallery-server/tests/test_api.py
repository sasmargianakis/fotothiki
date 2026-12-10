import os

import pytest

from conftest import AUTH, KEY, jpeg, new_gallery, upload
from gallery_server.settings import Settings, SettingsError


def test_auth_none_wrong_right(client):
    assert client.get("/api/v1/status").status_code == 401
    assert client.get("/api/v1/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/status", headers={"Authorization": "Bearer " + KEY[:-1]}).status_code == 401
    assert client.get("/api/v1/status", headers={"Authorization": KEY}).status_code == 401
    r = client.get("/api/v1/status", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    j = r.json()
    assert j["version"] == "1" and j["galleries"] == 0 and j["free_bytes"] > 0 and j["used_bytes"] == 0
    assert "error" in client.get("/api/v1/status").json()


@pytest.mark.parametrize("key", ["", "short", "k" * 31])
def test_bad_key_setting_gives_503_but_pages_work(settings, make_client, key):
    settings.upload_key = key
    c = make_client(settings)
    r = c.get("/api/v1/status", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 503 and "UPLOAD_KEY" in r.json()["error"]
    assert c.post("/api/v1/galleries", json={}, headers=AUTH).status_code == 503
    assert c.get("/healthz").text == "ok"
    assert c.get("/g/abcdefghijk").status_code == 404


def test_create_list_get_patch_delete(client):
    g = new_gallery(client)
    assert len(g["slug"]) == 11 and g["slug"].isalnum()
    assert g["url"] == f"http://testserver/g/{g['slug']}"
    assert g["photos_count"] == 0 and g["bytes"] == 0 and g["cover"] is None
    assert g["views"] == g["zip_downloads"] == g["photo_downloads"] == 0
    assert "T" in g["created_at"] and ("+" in g["created_at"])
    g2 = new_gallery(client, title="Second")
    lst = client.get("/api/v1/galleries", headers=AUTH).json()["galleries"]
    assert [x["title"] for x in lst] == ["Second", "Harbour walk"]
    assert "photos" not in lst[0]
    got = client.get(f"/api/v1/galleries/{g['slug']}", headers=AUTH).json()
    assert got["photos"] == []
    r = client.patch(f"/api/v1/galleries/{g['slug']}", json={"title": "New", "expires_on": "2027-02-01"},
                     headers=AUTH)
    assert r.status_code == 200 and r.json()["title"] == "New" and r.json()["expires_on"] == "2027-02-01"
    assert r.json()["date_from"] == "2026-12-03"
    assert client.delete(f"/api/v1/galleries/{g2['slug']}", headers=AUTH).status_code == 204
    assert client.get(f"/api/v1/galleries/{g2['slug']}", headers=AUTH).json() == {"error": "No such gallery."}
    assert client.get(f"/api/v1/galleries/{g2['slug']}", headers=AUTH).status_code == 404
    assert client.delete(f"/api/v1/galleries/{g2['slug']}", headers=AUTH).status_code == 404
    assert client.patch("/api/v1/galleries/zzzzzzzzzzz", json={}, headers=AUTH).status_code == 404


@pytest.mark.parametrize("body", [
    {}, {"title": "", "date_from": "2026-12-03", "date_to": "2026-12-03", "expires_on": "2027-01-03"},
    {"title": "x" * 121, "date_from": "2026-12-03", "date_to": "2026-12-03", "expires_on": "2027-01-03"},
    {"title": "x", "date_from": "03/12/2026", "date_to": "2026-12-03", "expires_on": "2027-01-03"},
    {"title": "x", "date_from": "2026-12-05", "date_to": "2026-12-03", "expires_on": "2027-01-03"},
    {"title": "x", "date_from": "2026-12-03", "date_to": "2026-12-03", "expires_on": "2026-12-02"},
    {"title": "x", "date_from": "2026-13-03", "date_to": "2026-12-03", "expires_on": "2027-01-03"},
])
def test_create_validation(client, body):
    r = client.post("/api/v1/galleries", json=body, headers=AUTH)
    assert r.status_code == 400 and "error" in r.json()


def test_create_bad_json(client):
    assert client.post("/api/v1/galleries", content=b"{nope", headers=AUTH).status_code == 400
    assert client.post("/api/v1/galleries", content=b"[1]", headers=AUTH).status_code == 400


def test_patch_validation(client):
    g = new_gallery(client)
    url = f"/api/v1/galleries/{g['slug']}"
    assert client.patch(url, json={"date_to": "2026-12-01"}, headers=AUTH).status_code == 400
    assert client.patch(url, json={"title": " "}, headers=AUTH).status_code == 400
    assert client.patch(url, json={"expires_on": "2020-01-01"}, headers=AUTH).status_code == 400
    assert client.patch(url, json={}, headers=AUTH).status_code == 200


BODY = {"title": "t", "date_from": "2026-12-03", "date_to": "2026-12-03", "expires_on": "2027-01-03"}


def test_url_without_public_base_url_uses_request_host_and_ignores_forwarded_headers(client):
    # No proxy middleware here: a spoofed X-Forwarded-Proto must have no effect.
    r = client.post("/api/v1/galleries", json=BODY, headers={
        **AUTH, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example.net",
        "Host": "galleries.example.com"})
    assert r.json()["url"] == f"http://galleries.example.com/g/{r.json()['slug']}"
    g = client.get("/api/v1/galleries", headers={**AUTH, "X-Forwarded-Proto": "https, http",
                                                 "Host": "galleries.example.com"}).json()
    assert g["galleries"][0]["url"].startswith("http://galleries.example.com/g/")


def _proxied(settings, make_client, trusted):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from starlette.testclient import TestClient
    from gallery_server.app import create_app
    return TestClient(ProxyHeadersMiddleware(create_app(settings), trusted_hosts=trusted))


def test_forwarded_proto_honoured_only_from_trusted_proxy(settings, make_client):
    hdr = {**AUTH, "X-Forwarded-Proto": "https", "Host": "galleries.example.com"}
    trusted = _proxied(settings, make_client, "testclient")
    assert trusted.post("/api/v1/galleries", json=BODY, headers=hdr).json()["url"].startswith(
        "https://galleries.example.com/g/")
    untrusted = _proxied(settings, make_client, "10.9.9.9")
    assert untrusted.post("/api/v1/galleries", json=BODY, headers=hdr).json()["url"].startswith(
        "http://galleries.example.com/g/")


def test_public_base_url_used_everywhere(settings, make_client):
    settings.public_base_url = "https://photos.example.org"
    c = make_client(settings)
    spoof = {**AUTH, "X-Forwarded-Proto": "http", "Host": "evil.example.net"}
    g = c.post("/api/v1/galleries", json=BODY, headers=spoof).json()
    assert g["url"] == f"https://photos.example.org/g/{g['slug']}"
    assert c.get("/api/v1/galleries", headers=spoof).json()["galleries"][0]["url"] == g["url"]
    assert c.get(f"/api/v1/galleries/{g['slug']}", headers=spoof).json()["url"] == g["url"]
    assert c.patch(f"/api/v1/galleries/{g['slug']}", json={"title": "x"}, headers=spoof).json()["url"] == g["url"]
    page = c.get(f"/g/{g['slug']}", headers={"Host": "evil.example.net"}).text
    assert "evil.example.net" not in page


def test_unset_public_base_url_warns_once_at_startup(settings, caplog):
    import logging
    from gallery_server.app import create_app
    with caplog.at_level(logging.WARNING, logger="gallery_server.app"):
        create_app(settings)
    assert sum("PUBLIC_BASE_URL" in r.message for r in caplog.records) == 1
    caplog.clear()
    settings.public_base_url = "https://photos.example.org"
    with caplog.at_level(logging.WARNING, logger="gallery_server.app"):
        create_app(settings)
    assert not caplog.records


@pytest.mark.parametrize("value,expected", [
    ("https://photos.example.org", "https://photos.example.org"),
    ("https://photos.example.org/", "https://photos.example.org"),
    ("  https://photos.example.org:8443/ ", "https://photos.example.org:8443"),
    ("http://localhost:8080", "http://localhost:8080"),
    ("http://127.0.0.1:9000/", "http://127.0.0.1:9000"),
    ("", ""),
])
def test_public_base_url_valid(value, expected):
    assert Settings.from_env({"PUBLIC_BASE_URL": value}).public_base_url == expected


@pytest.mark.parametrize("value", [
    "photos.example.org", "ftp://photos.example.org", "https://", "http://photos.example.org",
    "https://photos.example.org/galleries", "https://photos.example.org?x=1",
    "https://photos.example.org/#top", "https://user:pw@photos.example.org", "https://host:notaport",
])
def test_public_base_url_invalid_is_rejected(value):
    with pytest.raises(SettingsError, match="PUBLIC_BASE_URL"):
        Settings.from_env({"PUBLIC_BASE_URL": value})


def test_bad_public_base_url_stops_import_of_the_app(monkeypatch):
    import importlib
    import gallery_server.app as module
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://photos.example.org")
    with pytest.raises(SettingsError, match="https"):
        importlib.reload(module)
    monkeypatch.delenv("PUBLIC_BASE_URL")
    importlib.reload(module)


def test_default_time_zone_is_utc():
    assert Settings().tz == "UTC"
    assert Settings.from_env({}).tz == "UTC"
    assert Settings.from_env({"TZ": "Europe/Athens"}).tz == "Europe/Athens"


def test_entrypoint_passes_trusted_proxy_ips(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path
    script = Path(__file__).resolve().parent.parent / "entrypoint.sh"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uvicorn").write_text('#!/bin/sh\nfor a in "$@"; do echo "ARG:$a"; done\n')
    (fake / "uvicorn").chmod(0o755)
    (fake / "setpriv").write_text('#!/bin/sh\nwhile [ "$1" != uvicorn ]; do shift; done; exec "$@"\n')
    (fake / "setpriv").chmod(0o755)
    sh = shutil.which("sh")

    def run(**env):
        e = {"PATH": f"{fake}:/usr/bin:/bin", "DATA_DIR": str(tmp_path / "d"), **env}
        out = subprocess.run([sh, str(script)], env=e, capture_output=True, text=True, check=True).stdout
        return [l[4:] for l in out.splitlines() if l.startswith("ARG:")]
    args = run()
    assert args[args.index("--forwarded-allow-ips") + 1] == "127.0.0.1"
    assert "*" not in args
    args = run(TRUSTED_PROXY_IPS="10.0.0.0/8, 172.30.10.5")
    assert args[args.index("--forwarded-allow-ips") + 1] == "10.0.0.0/8, 172.30.10.5"


def test_upload_three_kinds_and_complete(client, settings):
    g = new_gallery(client)
    slug = g["slug"]
    base = f"/api/v1/galleries/{slug}/photos/DSC 001(a)+b.jpg"
    data = jpeg(500)
    r = client.put(base + "/full", content=data, headers={**AUTH, "X-Taken-At": "2026-12-03T10:00:00+02:00"})
    assert r.json() == {"name": "DSC 001(a)+b.jpg", "kind": "full", "bytes": len(data), "complete": False}
    r = client.put(base + "/view", content=jpeg(50), headers=AUTH)
    assert r.json()["complete"] is False
    lst = client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()
    assert lst["photos_count"] == 0 and lst["cover"] is None
    assert lst["photos"][0]["complete"] is False
    r = client.put(base + "/thumb", content=jpeg(20), headers=AUTH)
    assert r.json()["complete"] is True
    j = client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()
    assert j["photos_count"] == 1 and j["cover"] == "DSC 001(a)+b.jpg"
    p = j["photos"][0]
    assert p["complete"] and p["taken_at"].startswith("2026-12-03T10:00:00") and p["bytes"] == j["bytes"]
    for kind in ("full", "view", "thumb"):
        assert (settings.photos_dir / slug / kind / "DSC 001(a)+b.jpg").is_file()
    assert list(settings.incoming_dir.iterdir()) == []
    # replace
    data2 = jpeg(900)
    client.put(base + "/full", content=data2, headers=AUTH)
    path = settings.photos_dir / slug / "full" / "DSC 001(a)+b.jpg"
    assert path.read_bytes() == data2
    assert client.get("/api/v1/status", headers=AUTH).json()["used_bytes"] > 900
    # delete the photo
    assert client.delete(base, headers=AUTH).status_code == 204
    assert not path.exists()
    assert client.delete(base, headers=AUTH).status_code == 404
    assert client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()["photos"] == []


def test_upload_rejections(client, settings, monkeypatch):
    g = new_gallery(client)
    base = f"/api/v1/galleries/{g['slug']}/photos"
    assert client.put(base + "/a.jpg/full", content=b"\x89PNG....", headers=AUTH).status_code == 415
    assert client.put(base + "/a.jpg/full", content=b"\xff\xd8", headers=AUTH).status_code == 415
    assert client.put(base + "/a.jpg/full", content=b"", headers=AUTH).status_code == 415
    assert client.put(base + "/a.jpg/full", content=jpeg(), headers={**AUTH, "X-Taken-At": "yesterday"}
                      ).status_code == 400
    assert client.put(base + "/a.jpg/huge", content=jpeg(), headers=AUTH).status_code == 400
    assert client.put(base + "/a.jpg/full", content=jpeg()).status_code == 401
    assert client.put(f"/api/v1/galleries/zzzzzzzzzzz/photos/a.jpg/full", content=jpeg(), headers=AUTH
                      ).status_code == 404
    assert list(settings.incoming_dir.iterdir()) == []
    assert client.get(f"/api/v1/galleries/{g['slug']}", headers=AUTH).json()["photos"] == []


def test_upload_too_big_declared_and_streamed(client, settings, monkeypatch):
    g = new_gallery(client)
    url = f"/api/v1/galleries/{g['slug']}/photos/big.jpg/full"
    monkeypatch.setattr("gallery_server.app.MAX_FULL_BYTES", 1000)
    big = b"\xff\xd8\xff" + b"0" * 2000
    r = client.put(url, content=big, headers=AUTH)
    assert r.status_code == 413
    # streamed body without Content-Length
    def gen():
        yield b"\xff\xd8\xff"
        for _ in range(30):
            yield b"0" * 100
    r = client.put(url, content=gen(), headers=AUTH)
    assert r.status_code == 413
    assert list(settings.incoming_dir.iterdir()) == []
    ok = client.put(url, content=b"\xff\xd8\xff" + b"0" * 500, headers=AUTH)
    assert ok.status_code == 200


def test_exactly_60mb_is_the_limit():
    from gallery_server.store import MAX_FULL_BYTES
    assert MAX_FULL_BYTES == 60 * 1024 * 1024


@pytest.mark.parametrize("name", [".hidden.jpg", "x.png", "x.JPG", "a/b.jpg", "badé.jpg", "a" * 118 + ".jpg",
                                  "x$.jpg", ".jpg", "..jpg", "x.jpg.jpg.", "%2E%2E%2Fx.jpg", "..%2Fx.jpg",
                                  "..%5Cx.jpg"])
def test_bad_names_400(client, name):
    g = new_gallery(client)
    r = client.put(f"/api/v1/galleries/{g['slug']}/photos/{name}/full", content=jpeg(), headers=AUTH)
    assert r.status_code == 400, name
    assert "error" in r.json()


def test_traversal_name_does_not_write_outside(client, settings):
    g = new_gallery(client)
    r = client.put(f"/api/v1/galleries/{g['slug']}/photos/%2e%2e%2f%2e%2e%2fgalleries.jpg/full",
                   content=jpeg(), headers=AUTH)
    assert r.status_code == 400
    assert not (settings.photos_dir / "galleries.jpg").exists()
    r = client.delete(f"/api/v1/galleries/{g['slug']}/photos/..%2Fx.jpg", headers=AUTH)
    assert r.status_code == 400


def test_order_by_taken_at_then_name(client):
    g = new_gallery(client)
    slug = g["slug"]
    upload(client, slug, "b.jpg", taken="2026-12-03T09:00:00+02:00")
    upload(client, slug, "a.jpg", taken="2026-12-03T09:00:00+02:00")
    upload(client, slug, "z.jpg", taken="2026-12-03T07:00:00+00:00")  # 09:00 +02:00 -> same instant
    upload(client, slug, "early.jpg", taken="2026-12-03T06:00:00+00:00")
    upload(client, slug, "none.jpg")
    names = [p["name"] for p in client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()["photos"]]
    assert names == ["early.jpg", "a.jpg", "b.jpg", "z.jpg", "none.jpg"]
    assert client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()["cover"] == "early.jpg"
    html = client.get(f"/g/{slug}").text
    assert html.index("early.jpg") < html.index("/a.jpg") < html.index("none.jpg")


def test_delete_gallery_removes_files(client, settings):
    g = new_gallery(client)
    upload(client, g["slug"], "a.jpg")
    assert (settings.photos_dir / g["slug"]).is_dir()
    client.delete(f"/api/v1/galleries/{g['slug']}", headers=AUTH)
    assert not (settings.photos_dir / g["slug"]).exists()
    assert client.get("/api/v1/status", headers=AUTH).json()["used_bytes"] == 0


def test_unknown_api_path_is_json(client):
    r = client.get("/api/v1/nothing", headers=AUTH)
    assert r.status_code == 404 and "error" in r.json()


def test_settings_from_env():
    s = Settings.from_env({"UPLOAD_KEY": "x", "SITE_NAME": "A", "CONTACT_EMAIL": " a@b.c "})
    assert s.site_name == "A" and s.contact_email == "a@b.c" and s.tz == "UTC" and s.public_base_url == ""
    assert str(s.data_dir) == "/data" and not s.key_ok
