import io
import re
import zipfile
from datetime import date

import pytest

from conftest import AUTH, jpeg, new_gallery, upload
from gallery_server import pages
from gallery_server.app import build_zip
from gallery_server.sweep import sweep
from zipstream import ZipStream


def make(client, n=3, **kw):
    g = new_gallery(client, **kw)
    files = {}
    for i in range(n):
        name = f"IMG_{i}.jpg"
        files[name] = upload(client, g["slug"], name, taken=f"2026-12-03T10:0{i}:00+02:00",
                             sizes={"full": 3000 + i * 777})
    return g, files


def test_headers_on_everything(client):
    g, files = make(client, 1)
    slug = g["slug"]
    for path in [f"/g/{slug}", f"/g/{slug}/thumb/IMG_0.jpg", f"/g/{slug}/all.zip", "/healthz", "/robots.txt",
                 "/g/unknownslug", "/nothing", "/api/v1/status"]:
        r = client.get(path, headers=AUTH)
        assert r.headers["x-robots-tag"] == "noindex, nofollow", path
        assert r.headers["referrer-policy"] == "no-referrer", path
    assert "Disallow: /" in client.get("/robots.txt").text
    assert 'name="robots" content="noindex,nofollow"' in client.get(f"/g/{slug}").text


def test_cache_control(client):
    g, _ = make(client, 1)
    s = g["slug"]
    assert client.get(f"/g/{s}").headers["cache-control"] == "private, no-cache"
    assert client.get(f"/g/{s}/thumb/IMG_0.jpg").headers["cache-control"] == "private, max-age=3600"
    assert client.get(f"/g/{s}/view/IMG_0.jpg").headers["cache-control"] == "private, max-age=3600"
    assert client.get(f"/g/{s}/full/IMG_0.jpg").headers["cache-control"] == "private, max-age=3600"
    assert client.get("/g/zzzzzzzzzzz").headers["cache-control"] == "no-store"
    assert client.get("/api/v1/status", headers=AUTH).headers["cache-control"] == "no-store"
    assert client.get("/g/zzzzzzzzzzz/thumb/a.jpg").headers["cache-control"] == "no-store"


def test_images_and_download_headers(client):
    g, files = make(client, 2)
    s = g["slug"]
    r = client.get(f"/g/{s}/thumb/IMG_1.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content == files["IMG_1.jpg"]["thumb"]
    assert client.get(f"/g/{s}/view/IMG_1.jpg").content == files["IMG_1.jpg"]["view"]
    r = client.get(f"/g/{s}/full/IMG_1.jpg")
    assert r.content == files["IMG_1.jpg"]["full"]
    assert r.headers["content-disposition"] == 'attachment; filename="IMG_1.jpg"'
    assert "attachment" not in client.get(f"/g/{s}/view/IMG_1.jpg").headers.get("content-disposition", "")
    for p in ["/thumb/nope.jpg", "/thumb/..%2Fx.jpg", "/full/.hidden.jpg", "/view/x.png"]:
        r = client.get(f"/g/{s}{p}")
        assert r.status_code == 404 and r.headers["content-type"].startswith("text/plain")


def test_incomplete_photo_not_shown(client):
    g = new_gallery(client)
    client.put(f"/api/v1/galleries/{g['slug']}/photos/p.jpg/full", content=jpeg(), headers=AUTH)
    assert client.get(f"/g/{g['slug']}/full/p.jpg").status_code == 404
    html = client.get(f"/g/{g['slug']}").text
    assert "p.jpg" not in html and "0 photos" in html


def test_counts(client):
    g, _ = make(client, 2)
    s = g["slug"]
    client.get(f"/g/{s}")
    client.get(f"/g/{s}")
    client.head(f"/g/{s}")
    client.get(f"/g/{s}/thumb/IMG_0.jpg")
    client.get(f"/g/{s}/view/IMG_0.jpg")
    client.get(f"/g/{s}/full/IMG_0.jpg")
    client.head(f"/g/{s}/full/IMG_0.jpg")
    client.get(f"/g/{s}/all.zip")
    client.get(f"/g/{s}/all.zip")
    client.get(f"/g/{s}/all.zip")
    j = client.get(f"/api/v1/galleries/{s}", headers=AUTH).json()
    assert (j["views"], j["photo_downloads"], j["zip_downloads"]) == (2, 1, 3)


def test_zip_exact_length_and_contents(client):
    g, files = make(client, 4)
    r = client.get(f"/g/{g['slug']}/all.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert int(r.headers["content-length"]) == len(r.content)
    assert r.headers["content-disposition"].startswith('attachment; filename="Harbour walk 2026-12-03.zip"')
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    assert z.namelist() == [f"IMG_{i}.jpg" for i in range(4)]
    for info in z.infolist():
        assert info.compress_type == zipfile.ZIP_STORED
        assert z.read(info) == files[info.filename]["full"]


def test_zip_filename_unicode_title(client):
    g, _ = make(client, 1, title="Σφακιά \"caves\"/x")
    cd = client.get(f"/g/{g['slug']}/all.zip").headers["content-disposition"]
    assert cd.isascii() and "filename*=UTF-8''" in cd and "%CE%A3" in cd and '"caves"' not in cd


def test_zip_empty_gallery_404(client):
    g = new_gallery(client)
    assert client.get(f"/g/{g['slug']}/all.zip").status_code == 404


def test_zip_size_known_without_reading_and_zip64():
    # ZIP64 is handled by zipstream-ng; check that the predicted length accounts for it and that
    # no file is read to work it out (the iterables below are never iterated).
    def never():
        raise AssertionError("read")
        yield b""
    small = ZipStream(sized=True)
    small.add(never(), "a.jpg", size=1000)
    big = ZipStream(sized=True)
    big.add(never(), "a.jpg", size=5 * 1024**3)
    assert len(small) < 1000 + 300
    assert len(big) > 5 * 1024**3
    assert len(big) - 5 * 1024**3 > len(small) - 1000  # more overhead than a plain entry
    many = ZipStream(sized=True)
    for i in range(65536 + 1):
        many.add(b"", f"{i}.jpg")
    assert len(many) > 0
    # build_zip on real files
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "x.jpg"
        p.write_bytes(b"\xff\xd8\xff" + b"a" * 100)
        zs = build_zip([(p, "x.jpg")])
        assert len(b"".join(zs)) == len(zs)


# ---- page contents ---------------------------------------------------------
def test_page_content(client):
    g, files = make(client, 3)
    r = client.get(f"/g/{g['slug']}")
    h = r.text
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "EXAMPLE GALLERIES" in h and "Photos for our clients" in h
    assert "Harbour walk" in h and "Thursday </span>3 December 2026" in h
    assert "3 photos" in h
    assert "These photos are here until 3 January 2027. Download the ones you want to keep." in h
    total = sum(len(f["full"]) for f in files.values())
    assert f"Download all · {max(1, round(total / 1e6))} MB" in h
    assert f"/g/{g['slug']}/all.zip" in h
    assert h.count('loading="lazy"') == 3 and 'width="640" height="427"' in h
    assert 'name="viewport"' in h and "Save to Photos" in h
    assert "http://" not in h.replace("http://www.w3.org", "") and "https://" not in h


def test_page_title_escaped(client):
    g, _ = make(client, 1, title="<script>alert(1)</script> & \"q\"")
    h = client.get(f"/g/{g['slug']}").text
    assert "<script>alert(1)</script>" not in h
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;q&quot;" in h
    assert h.count("<script>") == 1  # only our own


def test_site_name_escaped(settings, make_client):
    settings.site_name = "<b>X</b>"
    settings.site_tagline = "a<i>"
    c = make_client(settings)
    h = c.get("/g/zzzzzzzzzzz").text
    assert "<b>X</b>" not in h and "&lt;B&gt;X&lt;/B&gt;" in h and "a&lt;i&gt;" in h


def test_empty_gallery_page(client):
    g = new_gallery(client)
    h = client.get(f"/g/{g['slug']}").text
    assert "no photos here yet" in h and "Download all" not in h


def test_date_formats():
    d = date
    assert pages.fmt_range(d(2026, 12, 3), d(2026, 12, 3)) == "Thursday 3 December 2026"
    assert pages.fmt_range(d(2026, 11, 28), d(2026, 11, 30)) == "28–30 November 2026"
    assert pages.fmt_range(d(2026, 11, 30), d(2026, 12, 2)) == "30 November – 2 December 2026"
    assert pages.fmt_range(d(2026, 12, 30), d(2027, 1, 2)) == "30 December 2026 – 2 January 2027"
    assert pages.fmt_size(380_000_000) == "380 MB" and pages.fmt_size(1_500_000_000) == "1.5 GB"
    assert pages.fmt_size(10) == "1 MB"


def test_range_in_page(client):
    g, _ = make(client, 1, date_from="2026-11-28", date_to="2026-11-30")
    assert "28–30 November 2026 · 1 photo<" in client.get(f"/g/{g['slug']}").text


# ---- expiry -----------------------------------------------------------------
def test_expiry_day_boundaries(client, clock, settings):
    g, _ = make(client, 1, expires_on="2026-12-10")
    s = g["slug"]
    clock.d = date(2026, 12, 10)  # the day itself: still visible
    assert client.get(f"/g/{s}").status_code == 200
    assert client.get(f"/g/{s}/thumb/IMG_0.jpg").status_code == 200
    assert client.get(f"/api/v1/galleries/{s}", headers=AUTH).status_code == 200
    clock.d = date(2026, 12, 11)  # gone, even before the sweep
    assert (settings.photos_dir / s).is_dir()
    for p in ["", "/thumb/IMG_0.jpg", "/view/IMG_0.jpg", "/full/IMG_0.jpg", "/all.zip"]:
        r = client.get(f"/g/{s}{p}")
        assert r.status_code == 404, p
    assert "no longer here" in client.get(f"/g/{s}").text
    assert client.get(f"/api/v1/galleries/{s}", headers=AUTH).status_code == 404
    assert client.get("/api/v1/galleries", headers=AUTH).json() == {"galleries": []}
    assert client.get("/api/v1/status", headers=AUTH).json()["galleries"] == 0
    assert client.put(f"/api/v1/galleries/{s}/photos/n.jpg/full", content=jpeg(), headers=AUTH).status_code == 404
    assert client.patch(f"/api/v1/galleries/{s}", json={"title": "x"}, headers=AUTH).status_code == 404


def test_sweep_deletes_files_rows_and_old_incoming(settings, client, clock):
    import os
    a, _ = make(client, 2, expires_on="2026-12-05")
    b, _ = make(client, 1, expires_on="2027-01-01")
    inc = settings.incoming_dir
    old, new = inc / "old", inc / "new"
    old.write_bytes(b"x"); new.write_bytes(b"x")
    os.utime(old, (1000, 1000))
    db = client.app.state.db
    clock.d = date(2026, 12, 6)
    res = sweep(db, settings.photos_dir, clock.d)
    assert res == {"galleries": [a["slug"]], "incoming": 1, "pending": 0}
    assert not (settings.photos_dir / a["slug"]).exists()
    assert (settings.photos_dir / b["slug"]).exists()
    assert not old.exists() and new.exists()
    assert db.gallery(a["slug"], None) is None
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM photos WHERE slug=?", (a["slug"],)).fetchone()[0] == 0
    assert db.gallery(b["slug"], None) is not None


def test_sweep_runs_at_startup(settings, clock, make_client):
    c = make_client(settings)
    g, _ = make(c, 1, expires_on="2026-12-04")
    clock.d = date(2026, 12, 20)
    assert (settings.photos_dir / g["slug"]).exists()
    with c:  # runs the lifespan: sweep at start-up
        import time
        for _ in range(50):
            if not (settings.photos_dir / g["slug"]).exists():
                break
            time.sleep(0.05)
    assert not (settings.photos_dir / g["slug"]).exists()


# ---- the "no longer here" page -------------------------------------------------
def test_gone_page_with_contact(client):
    r = client.get("/g/zzzzzzzzzzz")
    assert r.status_code == 404
    h = r.text
    assert "These photos are no longer here" in h and "EXAMPLE GALLERIES" in h
    assert "write to us and we will send a new link." in h
    assert 'href="mailto:hello@example.com"' in h and ">Email us<" in h


def test_gone_page_without_contact(settings, make_client):
    settings.contact_email = ""
    h = make_client(settings).get("/g/zzzzzzzzzzz").text
    assert "please get in touch with us." in h and "Email us" not in h and "mailto" not in h
    assert "write to us" not in h


def test_gone_page_escapes_contact(settings, make_client):
    settings.contact_email = 'a"><script>@x.y'
    h = make_client(settings).get("/g/zzzzzzzzzzz").text
    assert '"><script>' not in h


def test_bad_slugs_are_gone_pages(client):
    for s in ["short", "has space!!", "x" * 40]:
        assert client.get(f"/g/{s}").status_code == 404


def test_slug_generation():
    from gallery_server.store import new_slug
    slugs = {new_slug() for _ in range(200)}
    assert len(slugs) == 200 and all(len(s) == 11 and s.isalnum() for s in slugs)


def test_name_validation():
    from gallery_server.store import valid_name
    assert valid_name("DSC03075.jpg") and valid_name("a (1)+b-c_d.jpg".replace("_", "."))
    assert not valid_name("a.jpeg") and not valid_name("") and not valid_name("a/b.jpg")
    assert valid_name("a" * 116 + ".jpg") and not valid_name("a" * 117 + ".jpg")
