import os
import subprocess
import sys
import time
import socket
from pathlib import Path
from datetime import date, timedelta
from urllib.request import urlopen

import pytest
import sharing
from fotothiki.core.galleryclient import GalleryClient, GalleryError


@pytest.fixture
def public(tmp_path, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("GALLERY_URL", url)
    monkeypatch.setenv("GALLERY_KEY", "g"*40)
    env = dict(os.environ, DATA_DIR=str(tmp_path / "public"), UPLOAD_KEY="g"*40, PUBLIC_BASE_URL=url)
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "gallery_server.app:app",
                                "--host", "127.0.0.1", "--port", str(port)],
                               cwd=Path(__file__).resolve().parents[2] / "gallery-server", env=env)
    try:
        for _ in range(60):
            try:
                urlopen(url + "/healthz", timeout=1).close()
                break
            except OSError:
                time.sleep(.1)
        yield sharing.galleries()
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_api(public):
    with pytest.raises(GalleryError):
        GalleryClient(public.base_url, "x"*40).list()
    today = date.today()
    gallery = public.create("Test", str(today), str(today), str(today+timedelta(days=3)))
    assert sharing.link(public, gallery["slug"]) == gallery["url"]
    assert public.list()[0]["slug"] == gallery["slug"]


from test_library import pair
import jobs


def test_publish(public, pair, tmp_path):
    lib, pc = pair
    data = dict(folder="A", title="Trip", days=7, size="large")
    jobs.enqueue(tmp_path, lib, data)
    pc.write("A/new.jpg", b"new")
    pc.sync()
    assert jobs.process(tmp_path, lib.reader)
    row = jobs.database(tmp_path).execute("SELECT * FROM jobs").fetchone()
    assert row["state"] == "complete" and row["done"] == 1
    assert public.thumb(row["slug"], "x.jpg")
    url = sharing.link(public, row["slug"])
    assert urlopen(url + "/full/x.jpg", timeout=5).read().startswith(b"\xff\xd8")
    assert urlopen(url + "/all.zip", timeout=5).read().startswith(b"PK")
    assert public.get(row["slug"])["expires_on"] == str(date.today()+timedelta(days=7))
    jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg"], title="Two", days=7, size="large"))
    pc.delete("keep.jpg")
    pc.sync()
    assert jobs.process(tmp_path, lib.reader)
    assert jobs.database(tmp_path).execute("SELECT state FROM jobs WHERE title='Two'").fetchone()[0] == "partial"


from test_owner import client, HEADERS


def test_revoke(client, public, pair):
    lib, pc = pair
    before = lib.raw.snapshot()
    client.post("/login", headers=HEADERS, json={"password": "test"})
    day = str(date.today())
    ids = [public.create(str(n), day, day, day)["slug"] for n in range(3)]
    assert len(client.get("/shared").json["galleries"]) == 3
    assert client.post("/renew", headers=HEADERS, json=dict(slug=ids[0])).status_code == 200
    for group in [ids[:1], ids[1:]]:
        assert client.post("/revoke", headers=HEADERS, json=dict(slugs=group)).status_code == 200
    assert not public.list() and before == lib.raw.snapshot()


def test_desktop(client, public, pair, monkeypatch, tmp_path):
    import server
    lib, pc = pair
    monkeypatch.setattr(server, "library", lambda: lib)
    monkeypatch.setenv("DESKTOP_KEY", "d"*40)
    headers = {"Authorization": "Bearer " + "d"*40}
    item = jobs.photo(lib, "keep.jpg")
    entry = dict(path=item.path, hash=item.fingerprint, edits="stale")
    data = dict(request_id="a"*32, photos=[entry], title="Desktop", days=5, size="large")
    assert client.post("/desktop/share", json=data).status_code == 403
    assert client.get("/browse", headers=headers).status_code == 401
    assert client.post("/desktop/share", headers=headers, json=data).json == {"stale": 1}
    entry["edits"] = item.edits
    result = client.post("/desktop/share", headers=headers, json=data)
    assert result.status_code == 202
    assert client.post("/desktop/share", headers=headers, json=data).json == result.json
    changed = dict(data, title="Different")
    assert client.post("/desktop/share", headers=headers, json=changed).status_code == 409
    status = "/desktop/jobs/" + result.json["id"]
    assert client.get(status, headers=headers).json["state"] == "queued"
    assert jobs.process(tmp_path, lib.reader)
    assert client.get(status, headers=headers).json["url"] == public.list()[0]["url"]


def test_restart(public, pair, tmp_path, monkeypatch):
    lib, pc = pair
    jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg", "A/x.jpg"], title="Resume", size="large", days=3))
    with monkeypatch.context() as patch:
        original = jobs.render
        def interrupted(reader, item, size, taken):
            if item["path"] == "A/x.jpg":
                raise SystemExit
            return original(reader, item, size, taken)
        patch.setattr(jobs, "render", interrupted)
        with pytest.raises(SystemExit):
            jobs.process(tmp_path, lib.reader)
    assert public.list()[0]["photos_count"] == 1
    assert jobs.process(tmp_path, lib.reader)
    assert [g["photos_count"] for g in public.list()] == [2]


@pytest.mark.parametrize("during", [False, True])
def test_cancel_snapshot(public, pair, tmp_path, monkeypatch, during):
    lib, _ = pair
    data = dict(paths=["keep.jpg"], title="Cancel", days=3, size="large")
    job = jobs.enqueue(tmp_path, lib, data)["id"]
    jobs.enqueue(tmp_path, lib, dict(data, title="Later"))
    if during:
        create = GalleryClient.create
        def race(client, *args):
            result = create(client, *args)
            assert jobs.cancel(tmp_path, [job], [])["unresolved"]
            return result
        with monkeypatch.context() as patch:
            patch.setattr(GalleryClient, "create", race)
            jobs.process(tmp_path, lib.reader)
    else:
        jobs.cancel(tmp_path, [job], [])
    assert not public.list()
    jobs.process(tmp_path, lib.reader)
    assert [g["title"] for g in public.list()] == ["Later"]


def test_render_crash_budget(public, pair, tmp_path, monkeypatch):
    lib, _ = pair
    for title in ("Crash", "Healthy"):
        jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg"], title=title, days=3, size="large"))
    def crash(*args):
        raise SystemExit(137)
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "render", crash)
        for _ in range(3):
            with pytest.raises(SystemExit):
                jobs.process(tmp_path, lib.reader)
        assert jobs.process(tmp_path, lib.reader)
    assert jobs.process(tmp_path, lib.reader)
    assert dict(jobs.database(tmp_path).execute("SELECT title,state FROM jobs")) == {
        "Crash": "failed", "Healthy": "complete"}


def test_changed_retry(client, public, pair, tmp_path, monkeypatch):
    import server
    lib, pc = pair
    monkeypatch.setattr(server, "library", lambda: lib)
    client.post("/login", headers=HEADERS, json={"password": "test"})
    job = jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg"], title="Retry", days=3, size="large"))
    with jobs.database(tmp_path) as db:
        db.execute("UPDATE jobs SET state='failed'")
    pc.sidecar("keep.jpg", edits={"contrast": 20})
    pc.sync()
    assert client.post("/resume", json=job, headers=HEADERS).json["changed"] == ["keep.jpg"]
    assert db.execute("SELECT state FROM jobs").fetchone()[0] == "failed"
    assert client.post("/resume", json=dict(job, confirm=["A/x.jpg"]), headers=HEADERS).json["changed"]
    assert client.post("/resume", json=dict(job, confirm=["keep.jpg"]), headers=HEADERS).json == {"ok": True}
    assert jobs.process(tmp_path, lib.reader)
    assert db.execute("SELECT state FROM jobs").fetchone()[0] == "complete"


def test_lost_create_settles_after_cancel(public, pair, tmp_path, monkeypatch):
    """A lost create response can leave an empty gallery, never photos. The warning must not stay for good."""
    lib, _ = pair
    job = jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg"], title="Lost", days=3, size="large"))["id"]
    create = GalleryClient.create
    with monkeypatch.context() as patch:
        def lost(client, *args):
            create(client, *args)
            raise GalleryError("Can't reach the server.")
        patch.setattr(GalleryClient, "create", lost)
        assert jobs.process(tmp_path, lib.reader)
    assert jobs.cancel(tmp_path, [job], [])["unresolved"] == [job]
    jobs.process(tmp_path, lib.reader)
    assert jobs.database(tmp_path).execute("SELECT state FROM jobs").fetchone()[0] == "cancelled"
    assert jobs.cancel(tmp_path, [job], []) == dict(failed=[], unresolved=[])
    assert [g["photos_count"] for g in public.list()] == [0]


def test_revoke_all_cancels_queue(client, public, pair, tmp_path):
    lib, _ = pair
    client.post("/login", headers=HEADERS, json={"password": "test"})
    for title in ("Done", "Queued"):
        jobs.enqueue(tmp_path, lib, dict(paths=["keep.jpg"], title=title, days=3, size="large"))
        if title == "Done":
            jobs.process(tmp_path, lib.reader)
    shown = client.get("/shared").json
    assert client.post("/revoke", headers=HEADERS, json=dict(
        jobs=[j["id"] for j in shown["jobs"]], slugs=[g["slug"] for g in shown["galleries"]]
    )).json == dict(failed=[], unresolved=[])
    assert not jobs.process(tmp_path, lib.reader)
    assert not public.list()


def test_cancelled_request_can_be_sent_again(client, public, pair, monkeypatch, tmp_path):
    import server
    lib, _ = pair
    monkeypatch.setattr(server, "library", lambda: lib)
    monkeypatch.setenv("DESKTOP_KEY", "d"*40)
    headers = {"Authorization": "Bearer " + "d"*40}
    item = jobs.photo(lib, "keep.jpg")
    data = dict(request_id="b"*32, title="Desktop", days=5, size="large",
                photos=[dict(path=item.path, hash=item.fingerprint, edits=item.edits)])
    job = client.post("/desktop/share", headers=headers, json=data).json["id"]
    jobs.cancel(tmp_path, [job], [])
    assert client.post("/desktop/share", headers=headers, json=data).status_code == 410
    assert client.post("/desktop/share", headers=headers, json=dict(data, request_id="c"*32)).status_code == 202
