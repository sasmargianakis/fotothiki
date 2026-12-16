"""A visitor is never served two editions of one photo (review #50)."""
import io
import os
import time
import zipfile

from conftest import AUTH, jpeg, new_gallery

from gallery_server.app import sweep


def put(client, slug, name, kind, data, edition=None):
    headers = dict(AUTH)
    if edition:
        headers["X-Edition"] = edition
    r = client.put(f"/api/v1/galleries/{slug}/photos/{name}/{kind}", content=data, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def share(client, slug, name, edition, tag, kinds=("thumb", "view", "full")):
    for kind in kinds:
        out = put(client, slug, name, kind, jpeg(50, tag + kind.encode()[:1]), edition)
    return out


def shown(client, slug, name):
    return {k: client.get(f"/g/{slug}/{k}/{name}").content for k in ("thumb", "view", "full")}


OLD, NEW = "a" * 16, "b" * 16


def test_an_interrupted_second_share_keeps_serving_the_first_edition_whole(client):
    slug = new_gallery(client)["slug"]
    assert share(client, slug, "a.jpg", OLD, b"o")["complete"] is True
    before = shown(client, slug, "a.jpg")
    # the new edition's thumb and view arrive, the full file never does
    share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb", "view"))
    assert shown(client, slug, "a.jpg") == before
    assert all(b"n" not in body[4:-8] for body in before.values())
    zipped = zipfile.ZipFile(io.BytesIO(client.get(f"/g/{slug}/all.zip").content))
    assert zipped.read("a.jpg") == before["full"]
    # the full file arrives: the whole new edition shows at once
    share(client, slug, "a.jpg", NEW, b"n", kinds=("full",))
    now = shown(client, slug, "a.jpg")
    assert all(now[k] != before[k] for k in now)
    zipped = zipfile.ZipFile(io.BytesIO(client.get(f"/g/{slug}/all.zip").content))
    assert zipped.read("a.jpg") == now["full"]


def test_sweep_expires_staged_files_and_a_late_full_cannot_publish_them(client, settings, clock):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o")
    before = shown(client, slug, "a.jpg")
    share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb", "view"))
    db = client.app.state.db
    assert sweep(db, settings.photos_dir, clock.d, now=time.time() + 2 * 86400)["incoming"] == 2
    with db.conn() as c:
        assert not c.execute("SELECT 1 FROM staged WHERE slug=?", (slug,)).fetchall()
    assert not share(client, slug, "a.jpg", NEW, b"n", kinds=("full",))["complete"]
    assert shown(client, slug, "a.jpg") == before
    with db.conn() as c:
        assert [r["kind"] for r in c.execute("SELECT kind FROM staged WHERE slug=?", (slug,))] == ["full"]
    assert not share(client, slug, "a.jpg", NEW, b"n", kinds=("view",))["complete"]
    assert share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb",))["complete"]
    assert all(body != before[kind] for kind, body in shown(client, slug, "a.jpg").items())


def test_publication_checks_files_even_with_stale_rows_from_an_older_server(client, settings):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o")
    before = shown(client, slug, "a.jpg")
    share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb", "view"))
    (settings.photos_dir / slug / "thumb" / f"a.jpg.g{NEW}").rename(settings.data_dir / "missing.jpg")
    assert not share(client, slug, "a.jpg", NEW, b"n", kinds=("full",))["complete"]
    assert shown(client, slug, "a.jpg") == before
    assert share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb",))["complete"]


def test_sweep_rechecks_an_edition_published_after_the_listing(client, settings, clock, monkeypatch):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o")
    share(client, slug, "a.jpg", NEW, b"n", kinds=("thumb", "view"))
    db = client.app.state.db
    real = db.editions
    published = {}

    def publish_after_listing(slug):
        snapshot = real(slug)
        assert share(client, slug, "a.jpg", NEW, b"n", kinds=("full",))["complete"]
        published.update(shown(client, slug, "a.jpg"))
        return snapshot

    monkeypatch.setattr(db, "editions", publish_after_listing)
    sweep(db, settings.photos_dir, clock.d, now=time.time() + 2 * 86400)
    assert shown(client, slug, "a.jpg") == published


def test_a_started_edition_is_replaced_by_a_newer_one(client):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o", kinds=("thumb", "view"))
    assert share(client, slug, "a.jpg", NEW, b"n")["complete"] is True  # not mixed with the old half
    assert b"o" not in shown(client, slug, "a.jpg")["thumb"][4:-8]


def test_a_photo_with_only_part_of_an_edition_is_not_shown(client):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o", kinds=("thumb", "view"))
    assert client.get(f"/g/{slug}/thumb/a.jpg").status_code == 404
    assert client.get(f"/api/v1/galleries/{slug}", headers=AUTH).json()["photos_count"] == 0


def test_an_older_client_without_the_header_still_works_and_can_overwrite_an_edition(client, settings):
    slug = new_gallery(client)["slug"]
    legacy = [put(client, slug, "a.jpg", k, jpeg(30, b"l"))["complete"] for k in ("full", "view", "thumb")]
    assert legacy == [False, False, True]
    share(client, slug, "a.jpg", NEW, b"n")
    expected = shown(client, slug, "a.jpg")
    expected["full"] = jpeg(40, b"z")
    put(client, slug, "a.jpg", "full", expected["full"])  # an older app re-shares one file
    assert shown(client, slug, "a.jpg") == expected
    assert client.app.state.db.photo(slug, "a.jpg")["full_bytes"] == len(expected["full"])
    with zipfile.ZipFile(io.BytesIO(client.get(f"/g/{slug}/all.zip").content)) as zipped:
        assert zipped.read("a.jpg") == expected["full"]
    assert (settings.photos_dir / slug / "thumb" / "a.jpg").is_file()


def test_bad_edition_header_is_400(client):
    slug = new_gallery(client)["slug"]
    r = client.put(f"/api/v1/galleries/{slug}/photos/a.jpg/full", content=jpeg(),
                   headers={**AUTH, "X-Edition": "../x"})
    assert r.status_code == 400


def test_deleting_a_photo_removes_every_edition_and_the_sweep_removes_the_replaced_one_later(client, settings):
    slug = new_gallery(client)["slug"]
    share(client, slug, "a.jpg", OLD, b"o")
    share(client, slug, "a.jpg", NEW, b"n")
    files = lambda: sorted(p.name for k in ("full", "view", "thumb") for p in (settings.photos_dir / slug / k).iterdir())
    assert len(files()) == 6  # the replaced edition is kept for a day
    from gallery_server.db import Database
    from datetime import date
    db = Database(settings.data_dir / "galleries.sqlite3")
    sweep(db, settings.photos_dir, date(2026, 12, 3))
    assert len(files()) == 6
    sweep(db, settings.photos_dir, date(2026, 12, 3), now=time.time() + 2 * 86400)
    assert files() == [f"a.jpg.g{NEW}"] * 3
    assert client.delete(f"/api/v1/galleries/{slug}/photos/a.jpg", headers=AUTH).status_code == 204
    assert files() == []
