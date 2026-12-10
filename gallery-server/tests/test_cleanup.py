import shutil
import sqlite3
import time
from datetime import date

from conftest import AUTH, jpeg, new_gallery, upload
from gallery_server.app import create_app
from gallery_server.db import Database
from gallery_server.sweep import sweep
from starlette.testclient import TestClient


def setup_gallery(client, **kw):
    g = new_gallery(client, **kw)
    upload(client, g["slug"], "a.jpg")
    upload(client, g["slug"], "b.jpg")
    return g["slug"]


def row(db, slug):
    with db.conn() as c:
        return c.execute("SELECT * FROM galleries WHERE slug=?", (slug,)).fetchone()


def fail_rmtree(monkeypatch):
    def boom(*a, **k):
        raise PermissionError("denied")
    monkeypatch.setattr(shutil, "rmtree", boom)


def assert_invisible(client, slug):
    assert client.get(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 404
    assert client.patch(f"/api/v1/galleries/{slug}", json={"title": "x"}, headers=AUTH).status_code == 404
    assert client.put(f"/api/v1/galleries/{slug}/photos/c.jpg/full", content=jpeg(), headers=AUTH).status_code == 404
    assert client.delete(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 404
    assert client.get("/api/v1/galleries", headers=AUTH).json() == {"galleries": []}
    assert client.get("/api/v1/status", headers=AUTH).json()["galleries"] == 0
    for p in ["", "/thumb/a.jpg", "/view/a.jpg", "/full/a.jpg", "/all.zip"]:
        assert client.get(f"/g/{slug}{p}").status_code == 404, p
    assert "no longer here" in client.get(f"/g/{slug}").text


def test_delete_normal(client, settings):
    slug = setup_gallery(client)
    assert client.delete(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 204
    assert not (settings.photos_dir / slug).exists()
    assert row(client.app.state.db, slug) is None


def test_delete_with_failing_removal_then_sweep(client, settings, monkeypatch, clock):
    slug = setup_gallery(client)
    db = client.app.state.db
    with monkeypatch.context() as m:
        fail_rmtree(m)
        assert client.delete(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 204
        assert_invisible(client, slug)
        assert row(db, slug)["deleted_at"] is not None
        assert (settings.photos_dir / slug).is_dir()
        res = sweep(db, settings.photos_dir, clock.d)  # still failing
        assert res["pending"] == 1 and res["galleries"] == []
        assert row(db, slug) is not None
    res = sweep(db, settings.photos_dir, clock.d)
    assert res["galleries"] == [slug] and res["pending"] == 0
    assert not (settings.photos_dir / slug).exists()
    assert row(db, slug) is None
    assert client.get("/api/v1/status", headers=AUTH).json()["used_bytes"] == 0


def test_expiry_with_failing_removal_then_success(client, settings, monkeypatch, clock):
    slug = setup_gallery(client, expires_on="2026-12-05")
    db = client.app.state.db
    clock.d = date(2026, 12, 6)
    with monkeypatch.context() as m:
        fail_rmtree(m)
        res = sweep(db, settings.photos_dir, clock.d)
        assert res["pending"] == 1 and res["galleries"] == []
        assert row(db, slug)["deleted_at"] is not None
        assert (settings.photos_dir / slug).is_dir()
    res = sweep(db, settings.photos_dir, clock.d)
    assert res["galleries"] == [slug] and res["pending"] == 0
    assert not (settings.photos_dir / slug).exists() and row(db, slug) is None


def test_partial_failure_is_pending_then_retried(client, settings, monkeypatch, clock):
    slug = setup_gallery(client)
    db = client.app.state.db
    real = shutil.rmtree

    def partial(path, *a, **k):
        (path / "thumb" / "a.jpg").unlink()
        raise OSError("I/O error")
    with monkeypatch.context() as m:
        m.setattr(shutil, "rmtree", partial)
        assert client.delete(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 204
    assert (settings.photos_dir / slug).is_dir()
    assert not (settings.photos_dir / slug / "thumb" / "a.jpg").exists()
    assert row(db, slug) is not None
    assert_invisible(client, slug)
    assert sweep(db, settings.photos_dir, clock.d)["galleries"] == [slug]
    assert not (settings.photos_dir / slug).exists() and row(db, slug) is None


def test_restart_finishes_cleanup(settings, clock, monkeypatch):
    c1 = TestClient(create_app(settings, today=clock, sweep_interval=3600))
    slug = setup_gallery(c1)
    with monkeypatch.context() as m:
        fail_rmtree(m)
        assert c1.delete(f"/api/v1/galleries/{slug}", headers=AUTH).status_code == 204
    assert (settings.photos_dir / slug).is_dir()
    c2 = TestClient(create_app(settings, today=clock, sweep_interval=3600))  # a "restart"
    assert row(c2.app.state.db, slug)["deleted_at"] is not None
    with c2:  # lifespan runs the startup sweep
        for _ in range(100):
            if not (settings.photos_dir / slug).exists():
                break
            time.sleep(0.05)
    assert not (settings.photos_dir / slug).exists()
    assert row(c2.app.state.db, slug) is None


def test_upload_after_tombstone_is_refused_and_cleaned(client, settings, monkeypatch):
    slug = setup_gallery(client)
    db = client.app.state.db
    with monkeypatch.context() as m:
        fail_rmtree(m)
        client.delete(f"/api/v1/galleries/{slug}", headers=AUTH)
    # simulate an upload that passed its gallery check before the delete
    assert db.set_photo_kind(slug, "z.jpg", "full", 10, None) is None
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM photos WHERE slug=? AND name='z.jpg'", (slug,)).fetchone()[0] == 0


def test_migration_from_old_schema(tmp_path):
    path = tmp_path / "old" / "g.db"
    path.parent.mkdir()
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE galleries (slug TEXT PRIMARY KEY, title TEXT NOT NULL, date_from TEXT NOT NULL,
      date_to TEXT NOT NULL, expires_on TEXT NOT NULL, created_at TEXT NOT NULL,
      views INTEGER NOT NULL DEFAULT 0, zip_downloads INTEGER NOT NULL DEFAULT 0,
      photo_downloads INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE photos (slug TEXT NOT NULL REFERENCES galleries(slug) ON DELETE CASCADE,
      name TEXT NOT NULL, taken_at TEXT, taken_ts REAL, full_bytes INTEGER, view_bytes INTEGER,
      thumb_bytes INTEGER, PRIMARY KEY (slug, name));
    INSERT INTO galleries(slug,title,date_from,date_to,expires_on,created_at)
      VALUES ('abcdefghijk','Old','2026-12-01','2026-12-01','2027-01-01','2026-12-01');
    """)
    c.commit()
    c.close()
    db = Database(path)
    Database(path)  # opening twice is fine
    assert db.gallery("abcdefghijk", "2026-12-03")["title"] == "Old"
    assert db.tombstone("abcdefghijk", "now")
    assert db.gallery("abcdefghijk", None) is None
    assert db.cleanup_slugs("2026-12-03") == ["abcdefghijk"]


def test_create_survives_slug_collision(client, monkeypatch):
    slug = setup_gallery(client)
    seq = iter([slug, slug, "ZZZZZZZZZZZ"])
    monkeypatch.setattr("gallery_server.app.new_slug", lambda: next(seq))
    g = new_gallery(client)
    assert g["slug"] == "ZZZZZZZZZZZ"


def test_delete_photo_unlink_failure_keeps_record(client, settings, monkeypatch):
    slug = setup_gallery(client)
    from pathlib import Path
    real = Path.unlink

    def bad(self, *a, **k):
        if self.parent.name == "thumb":
            raise PermissionError("denied")
        return real(self, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", bad)
        assert client.delete(f"/api/v1/galleries/{slug}/photos/a.jpg", headers=AUTH).status_code == 500
    assert client.delete(f"/api/v1/galleries/{slug}/photos/a.jpg", headers=AUTH).status_code == 204
    assert not (settings.photos_dir / slug / "thumb" / "a.jpg").exists()
