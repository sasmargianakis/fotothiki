"""Sharing, without Qt: the client and its retries, the local record, the files made for the server, and a
whole run against a fake gallery server (gallery_support.py)."""

from __future__ import annotations

import io
import json
from datetime import date, datetime
from pathlib import Path

import pytest
from gallery_support import KEY, FakeGalleryServer
from PIL import Image

from fotothiki.core import galleries, galleryclient, secrets, share
from fotothiki.core.develop import EditSettings
from fotothiki.core.galleries import GalleryConfig, Record
from fotothiki.core.galleryclient import Cancelled, GalleryClient, GalleryError, normalize_address
from fotothiki.core.share import ShareFiles, ShareRequest, ShareRun, SharePhoto

TODAY = date(2026, 12, 4)


@pytest.fixture
def server():
    fake = FakeGalleryServer()
    yield fake
    fake.close()


def make_client(server, sleeps=None, key=KEY, backoff=(2, 5, 10, 20, 30)):
    log = [] if sleeps is None else sleeps
    return GalleryClient(server.url, key, backoff=backoff, sleep=log.append, timeout=5, upload_timeout=5)


JPEG = b"\xff\xd8\xff" + b"x" * 50


# ---- address ---------------------------------------------------------------------------------------------
def test_address_rules():
    assert normalize_address("https://galleries.example.com/") == "https://galleries.example.com"
    assert normalize_address("galleries.example.com") == "https://galleries.example.com"
    assert normalize_address("http://localhost:8080") == "http://localhost:8080"
    assert normalize_address("http://127.0.0.1:1234/x") == "http://127.0.0.1:1234"
    with pytest.raises(ValueError, match="https"):
        normalize_address("http://galleries.example.com")
    with pytest.raises(ValueError):
        normalize_address("   ")


# ---- the client -------------------------------------------------------------------------------------------
def test_status_and_create_list_get_patch_delete(server):
    client = make_client(server)
    assert client.status()["used_bytes"] == server.used
    made = client.create("Harbour walk", "2026-12-03", "2026-12-03", "2027-01-03")
    assert made["title"] == "Harbour walk" and made["url"].endswith(made["slug"])
    assert [g["slug"] for g in client.list()] == [made["slug"]]
    assert client.get(made["slug"])["photos"] == []
    assert client.patch(made["slug"], expires_on="2027-02-01")["expires_on"] == "2027-02-01"
    client.put_photo(made["slug"], "A b.jpg", "thumb", JPEG, "2026-12-03T10:00:00+02:00")
    assert "A b.jpg" in server.photos[made["slug"]]
    client.delete(made["slug"])
    assert client.list() == []
    assert server.agents == {galleryclient.USER_AGENT}  # not Python-urllib, which Cloudflare refuses


def test_wrong_key_and_unreachable_have_plain_messages(server):
    with pytest.raises(GalleryError) as bad:
        make_client(server, key="wrong").status()
    assert bad.value.status == 401 and bad.value.message == "The key was not accepted."
    server.close()
    with pytest.raises(GalleryError) as down:
        make_client(server).status()
    assert down.value.status == 0 and down.value.message == "Can't reach the server."


def test_missing_gallery_gives_the_servers_sentence(server):
    with pytest.raises(GalleryError) as exc:
        make_client(server).get("nope")
    assert exc.value.status == 404 and exc.value.message == "No such gallery."


def test_put_retries_5xx_with_the_backoff_then_succeeds(server):
    client, sleeps = make_client(server), []
    client = make_client(server, sleeps)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    server.fail_puts = 3
    out = client.put_photo(slug, "a.jpg", "full", JPEG)
    assert out["kind"] == "full"
    assert sleeps == [2, 5, 10]


def test_put_retries_a_dropped_connection(server):
    sleeps: list[float] = []
    client = make_client(server, sleeps)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    server.drop_puts = 1
    client.put_photo(slug, "a.jpg", "full", JPEG)
    assert sleeps == [2]


def test_put_gives_up_after_the_last_pause(server):
    sleeps: list[float] = []
    client = make_client(server, sleeps)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    server.fail_puts = 99
    with pytest.raises(GalleryError) as exc:
        client.put_photo(slug, "a.jpg", "full", JPEG)
    assert exc.value.status == 503
    assert sleeps == [2, 5, 10, 20, 30]


def test_put_does_not_retry_a_4xx(server):
    sleeps: list[float] = []
    client = make_client(server, sleeps)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    with pytest.raises(GalleryError) as exc:
        client.put_photo(slug, "a.jpg", "full", b"not a jpeg")
    assert exc.value.status == 415 and sleeps == []


def test_put_stops_when_cancelled(server):
    import threading

    client = make_client(server)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        client.put_photo(slug, "a.jpg", "full", JPEG, cancel=cancel)


def test_thumb_is_fetched_without_a_key(server):
    client = make_client(server)
    slug = client.create("T", "2026-12-03", "2026-12-03", "2027-01-03")["slug"]
    for kind in ("full", "view", "thumb"):
        client.put_photo(slug, "a.jpg", kind, JPEG + kind.encode())
    assert make_client(server, key="").thumb(slug, "a.jpg") == JPEG + b"thumb"


# ---- redirects --------------------------------------------------------------------------------------------
class RedirectServer:
    """A bare local server: ``/go`` redirects to ``target``, ``/same`` to its own ``/api/v1/status``; records headers."""

    def __init__(self, target: str = ""):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.target = target
        self.seen: list[tuple[str, str | None]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/api/v1/go":
                    self.send_response(302)
                    self.send_header("Location", owner.target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/api/v1/same":
                    self.send_response(302)
                    self.send_header("Location", "/api/v1/status")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b'{"used_bytes": 1, "free_bytes": 2}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_a_redirect_to_another_origin_is_refused_and_the_key_is_not_sent(server):
    other = RedirectServer()
    first = RedirectServer(target=other.url + "/api/v1/status")
    try:
        client = GalleryClient(first.url, KEY, timeout=5)
        with pytest.raises(GalleryError) as err:
            client._json("GET", "/api/v1/go")
        assert err.value.message == galleryclient.REDIRECTED and err.value.status == 302
        assert not err.value.unreachable
        assert other.seen == []  # nothing, not even a request without the key
        assert first.seen == [("/api/v1/go", f"Bearer {KEY}")]
    finally:
        first.close()
        other.close()


def test_a_same_origin_redirect_is_followed():
    only = RedirectServer()
    try:
        client = GalleryClient(only.url, KEY, timeout=5)
        assert client._json("GET", "/api/v1/same") == {"used_bytes": 1, "free_bytes": 2}
        assert [p for p, _ in only.seen] == ["/api/v1/same", "/api/v1/status"]
    finally:
        only.close()


def test_redirect_rule_refuses_other_hosts_ports_and_an_https_to_http_change():
    allowed = galleryclient.redirect_allowed
    assert allowed("https://g.example.com/a", "https://g.example.com/b")
    assert allowed("https://g.example.com/a", "https://G.example.com:443/b")
    assert not allowed("https://g.example.com/a", "http://g.example.com/a")
    assert not allowed("https://g.example.com/a", "https://g.example.com:8443/a")
    assert not allowed("https://g.example.com/a", "https://evil.example.com/a")
    assert not allowed("http://127.0.0.1:1/a", "http://127.0.0.1:2/a")


# ---- settings and record ----------------------------------------------------------------------------------
def test_config_round_trip_keeps_the_key_out_of_the_file(config_dir):
    galleries.save_config(GalleryConfig("https://g.example.com", 60, "full"))
    galleries.set_key("https://g.example.com", "secret-key-value")
    text = (config_dir / "galleries.json").read_text()
    assert "secret-key-value" not in text
    assert galleries.load_config() == GalleryConfig("https://g.example.com", 60, "full")
    assert galleries.get_key("https://g.example.com") == "secret-key-value"
    assert secrets.get_secret("gallery-upload-key@https://g.example.com") == "secret-key-value"
    assert secrets.get_secret("gallery-upload-key") is None


def test_a_profile_with_only_the_old_unscoped_key_keeps_working(config_dir):
    galleries.save_config(GalleryConfig("https://a.example.com"))
    secrets.set_secret("gallery-upload-key", "old-key")
    assert galleries.get_key("https://a.example.com") == "old-key"
    assert galleries.get_key("a.example.com/") == "old-key"
    assert galleries.get_key("https://b.example.com") == ""  # the old key is never offered to another server
    assert galleries.get_key("https://a.example.com:8443") == ""
    galleries.set_key("https://a.example.com", "new-key")
    assert galleries.get_key("https://a.example.com") == "new-key"
    assert secrets.get_secret("gallery-upload-key") == "old-key"  # left in place


def test_two_servers_keep_separate_keys(config_dir):
    galleries.set_key("https://a.example.com", "key-a")
    galleries.set_key("https://b.example.com", "key-b")
    assert galleries.get_key("https://a.example.com") == "key-a"
    assert galleries.get_key("https://b.example.com") == "key-b"
    assert galleries.get_key("https://c.example.com") == ""
    assert galleries.get_key("not a valid address://") == ""


def test_config_ignores_nonsense_values(config_dir):
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "galleries.json").write_text(json.dumps({"address": 5, "default_days": 11, "default_size": "huge"}))
    assert galleries.load_config() == GalleryConfig()


def test_record_remembers_sources_and_survives_a_reload(config_dir):
    record = Record()
    record.remember({"slug": "abc", "title": "T", "url": "https://x/g/abc", "photos_count": 2, "created_at": "1"})
    record.set_source("abc", "/p/DSC1.ARW", "DSC1.jpg")
    record.save()
    again = Record()
    assert again.sources("abc") == {"/p/DSC1.ARW": "DSC1.jpg"}
    assert again.cached_list()[0]["title"] == "T"
    again.sync([])  # the server has no galleries any more
    assert again.slugs() == []


# ---- wording --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("folder, title", [
    ("03-12-2026 Harbour walk", "Harbour walk"),
    ("2026-12-03 - Harbour walk", "Harbour walk"),
    ("03-12-2026_Harbour walk", "Harbour walk"),
    ("03-12-2026", "Photos"),
    ("Harbour walk 03-12-2026", "Harbour walk 03-12-2026"),
    ("", "Photos"),
])
def test_title_from_folder(folder, title):
    assert galleries.title_from_folder(folder) == title


def test_dates():
    assert galleries.long_date(date(2027, 1, 3)) == "Sunday 3 January 2027"
    assert galleries.short_date(date(2026, 12, 3)) == "3 Dec 2026"
    assert galleries.expiry_date(TODAY, 30) == date(2027, 1, 3)
    assert galleries.keep_longer_date(date(2026, 12, 20), TODAY, 30) == date(2027, 1, 19)
    assert galleries.keep_longer_date(date(2026, 11, 1), TODAY, 30) == date(2027, 1, 3)  # already gone: from today


def test_details_text_leaves_out_zero_parts():
    g = {"photos_count": 128, "date_from": "2026-12-03", "date_to": "2026-12-03", "views": 5,
         "zip_downloads": 2, "photo_downloads": 14}
    assert galleries.details_text(g) == "128 photos · 3 Dec 2026 · opened 5 times, 2 zip downloads, 14 photos saved"
    assert galleries.details_text({**g, "zip_downloads": 0, "photo_downloads": 0}) == \
        "128 photos · 3 Dec 2026 · opened 5 times"
    assert galleries.details_text({**g, "views": 1, "zip_downloads": 1, "photo_downloads": 0, "photos_count": 1}) == \
        "1 photo · 3 Dec 2026 · opened 1 time, 1 zip download"
    assert galleries.details_text({**g, "views": 0}).endswith("not opened yet")


def test_expiry_texts():
    base = {"expires_on": "2027-01-03"}
    assert galleries.expiry_texts(base, TODAY) == ("Deletes on 3 Jan 2027", "in 30 days", False)
    assert galleries.expiry_texts({"expires_on": "2026-12-05"}, TODAY) == ("Deletes tomorrow", "5 Dec 2026", True)
    assert galleries.expiry_texts({"expires_on": "2026-12-04"}, TODAY)[0] == "Deletes today"
    assert galleries.expiry_texts({"expires_on": "2026-12-01"}, TODAY)[2] is True


def test_upload_names():
    assert galleries.upload_name("DSC03075", set()) == "DSC03075.jpg"
    assert galleries.upload_name("DSC03075", {"dsc03075.jpg"}) == "DSC03075-2.jpg"
    assert galleries.upload_name("DSC03075", {"dsc03075.jpg", "dsc03075-2.jpg"}) == "DSC03075-3.jpg"
    assert galleries.upload_name("a/é b", set()) == "a__ b.jpg"
    assert galleries.upload_name(".hidden", set()) == "hidden.jpg"
    assert len(galleries.upload_name("x" * 300, set())) <= 120


def test_estimate_and_progress_text():
    large = share.estimate_photo_bytes((6000, 4000), "large")
    full = share.estimate_photo_bytes((6000, 4000), "full")
    assert 2_000_000 < large < 3_000_000  # what the user's Sony files measured: 1.8–2.6 MB with view and thumb
    assert full == int(6000 * 4000 * 0.2) + 450_000
    assert share.estimate_photo_bytes((2000, 1000), "large") == int(2000 * 1000 * 0.2) + 450_000  # never upscaled
    assert share.estimate_text(6, (6000, 4000), "large") == f"6 photos · about {round(6 * large / 1e6)} MB to upload"
    assert share.estimate_text(1, None, "full").startswith("1 photo · about ")
    assert share.estimate_text(0, None, "full") == "No photos to share"
    assert share.progress_text(2, 6, 9_000_000, 18_000_000) == "Uploading 3 of 6 · 9 of 18 MB"
    assert share.progress_text(6, 6, 18_000_000, 18_000_000).startswith("Uploading 6 of 6")


# ---- the three JPEGs ----------------------------------------------------------------------------------------
def test_files_have_three_sizes_exif_date_and_no_other_metadata():
    image = Image.new("RGB", (6000, 4000), (90, 120, 160))
    taken = datetime(2026, 12, 3, 14, 5, 9)
    files = share.make_files(image, "large", taken)
    sizes = {k: Image.open(io.BytesIO(getattr(files, k))).size for k in ("full", "view", "thumb")}
    assert sizes == {"full": (3840, 2560), "view": (2048, 1365), "thumb": (640, 427)}
    assert files.size == (3840, 2560)
    for kind in ("full", "view", "thumb"):
        opened = Image.open(io.BytesIO(getattr(files, kind)))
        exif = opened.getexif()
        assert exif.get_ifd(0x8769)[0x9003] == "2026:12:03 14:05:09"
        assert 0x8825 not in exif  # no GPS
        assert set(exif) <= {0x8769}  # nothing but the exif block that holds the date
        assert opened.info.get("icc_profile")


def test_full_size_keeps_the_rendered_size_and_nothing_is_enlarged():
    image = Image.new("RGB", (5000, 3000))
    assert Image.open(io.BytesIO(share.make_files(image, "full", None).full)).size == (5000, 3000)
    small = Image.new("RGB", (1200, 800))
    files = share.make_files(small, "large", None)
    assert [Image.open(io.BytesIO(getattr(files, k))).size for k in ("full", "view", "thumb")] == \
        [(1200, 800), (1200, 800), (640, 427)]


def test_real_render_of_a_photo_matches_export(tmp_path):
    path = tmp_path / "IMG_1.jpg"
    Image.new("RGB", (800, 600), (200, 100, 50)).save(path)
    files = share.render_share_files(path, EditSettings(), "large", datetime(2026, 1, 2, 3, 4, 5))
    assert Image.open(io.BytesIO(files.full)).size == (800, 600)


# ---- a whole run ----------------------------------------------------------------------------------------------
def fake_render(path, settings, size, taken):
    data = b"\xff\xd8\xff" + path.name.encode() + b"-" + size.encode()
    return ShareFiles(full=data + b"F", view=data + b"V", thumb=data + b"T", size=(100, 80))


def make_run(server, paths, record=None, **kw):
    client = make_client(server)
    request = kw.pop("request", None) or ShareRequest([SharePhoto(Path(p), EditSettings()) for p in paths],
                                                       title=kw.pop("title", "Harbour walk"))
    taken = kw.pop("taken_of", lambda p: datetime(2026, 12, 3, 10, 0, 0))
    record = record or Record()
    return ShareRun(client, record, request, render=fake_render, taken_of=taken, today=lambda: TODAY,
                    workers=2, **kw), record


def test_new_gallery_uploads_everything(server):
    progress = []
    run, record = make_run(server, [f"/p/DSC{i}.ARW" for i in range(4)], progress=lambda *a: progress.append(a))
    result = run.run()
    assert result.state == "done" and result.online == 4 and result.total == 4
    slug = result.slug
    gallery = server.galleries[slug]
    assert gallery["title"] == "Harbour walk"
    assert (gallery["date_from"], gallery["date_to"]) == ("2026-12-03", "2026-12-03")
    assert gallery["expires_on"] == "2027-01-03"
    assert sorted(server.complete_names(slug)) == [f"DSC{i}.jpg" for i in range(4)]
    assert server.photos[slug]["DSC1.jpg"]["taken_at"].startswith("2026-12-03T10:00:00")
    assert result.url == gallery["url"] and result.expires_on == "2027-01-03"
    assert progress[-1][0] == 4 and progress[-1][1] == 4
    assert all(p[3] >= p[2] for p in progress)
    assert record.sources(slug) == {str(Path(f"/p/DSC{i}.ARW")): f"DSC{i}.jpg" for i in range(4)}


def test_date_range_is_the_earliest_and_latest_taken(server):
    days = {"/p/a.ARW": datetime(2026, 11, 28, 9), "/p/b.ARW": datetime(2026, 11, 30, 18)}
    run, _ = make_run(server, list(days), taken_of=lambda p: days[Path(p).as_posix()])
    result = run.run()
    gallery = server.galleries[result.slug]
    assert (gallery["date_from"], gallery["date_to"]) == ("2026-11-28", "2026-11-30")


def test_two_photos_with_one_stem_get_numbers(server):
    run, _ = make_run(server, ["/a/DSC1.ARW", "/b/DSC1.JPG", "/c/DSC1.ARW"])
    result = run.run()
    assert sorted(server.complete_names(result.slug)) == ["DSC1-2.jpg", "DSC1-3.jpg", "DSC1.jpg"]
    assert run.names[Path("/b/DSC1.JPG")] == "DSC1-2.jpg"


def test_sharing_the_same_photo_again_replaces_it(server):
    record = Record()
    first, _ = make_run(server, ["/p/DSC1.ARW", "/p/DSC2.ARW"], record=record)
    slug = first.run().slug
    again, _ = make_run(server, ["/p/DSC1.ARW"], record=record, request=ShareRequest(
        [SharePhoto(Path("/p/DSC1.ARW"), EditSettings())], size="full", slug=slug))
    result = again.run()
    assert result.state == "done" and result.adding
    assert sorted(server.complete_names(slug)) == ["DSC1.jpg", "DSC2.jpg"]
    assert server.photos[slug]["DSC1.jpg"]["full"].endswith(b"-full" + b"F")


def test_a_different_photo_with_a_name_in_the_gallery_gets_a_number_when_added(server):
    record = Record()
    first, _ = make_run(server, ["/day1/DSC1.ARW"], record=record)
    slug = first.run().slug
    request = ShareRequest([SharePhoto(Path("/day2/DSC1.ARW"), EditSettings())], slug=slug)
    result = make_run(server, [], record=record, request=request)[0].run()
    assert result.state == "done"
    assert sorted(server.complete_names(slug)) == ["DSC1-2.jpg", "DSC1.jpg"]


def test_adding_widens_the_date_range_but_keeps_the_expiry(server):
    record = Record()
    first, _ = make_run(server, ["/day1/a.ARW"], record=record, taken_of=lambda p: datetime(2026, 12, 3, 9))
    slug = first.run().slug
    server.galleries[slug]["expires_on"] = "2027-02-02"
    request = ShareRequest([SharePhoto(Path("/day2/b.ARW"), EditSettings())], slug=slug, days=7)
    add, _ = make_run(server, [], record=record, request=request, taken_of=lambda p: datetime(2026, 12, 4, 9))
    result = add.run()
    gallery = server.galleries[slug]
    assert (gallery["date_from"], gallery["date_to"]) == ("2026-12-03", "2026-12-04")
    assert gallery["expires_on"] == "2027-02-02" and result.expires_on == "2027-02-02"
    assert result.title == "Harbour walk"


def test_the_network_going_away_stops_the_run_and_try_again_resumes(server):
    server.fail_puts = 10_000
    sleeps: list[float] = []
    client = make_client(server, sleeps)
    paths = [Path(f"/p/DSC{i}.ARW") for i in range(5)]
    record = Record()
    run = ShareRun(client, record, ShareRequest([SharePhoto(p, EditSettings()) for p in paths], title="T"),
                   render=fake_render, taken_of=lambda p: datetime(2026, 12, 3, 10), today=lambda: TODAY, workers=1)
    # let the first two photos through (6 PUTs), then the connection fails for good
    server.fail_puts = 0
    original = client.put_photo
    count = {"n": 0}

    def flaky(slug, name, kind, data, taken_at="", cancel=None, edition=""):
        count["n"] += 1
        if count["n"] > 6:
            server.fail_puts = 10_000
        return original(slug, name, kind, data, taken_at, cancel, edition)

    client.put_photo = flaky
    stopped = run.run()
    assert stopped.state == "stopped"
    assert stopped.message == "Stopped: can't reach the server. 2 of 5 photos are online."
    slug = stopped.slug
    assert len(server.complete_names(slug)) == 2 and server.galleries[slug]
    sent_before = list(server.put_log)

    server.fail_puts = 0
    client.put_photo = original
    resumed = run.run()
    assert resumed.state == "done" and resumed.online == 5
    assert sorted(server.complete_names(slug)) == [f"DSC{i}.jpg" for i in range(5)]
    again = server.put_log[len(sent_before):]
    assert len(again) == 9 and not {n for _, n, _ in again} & {n for _, n, _ in sent_before}  # nothing sent twice


def test_resume_resends_a_photo_the_server_has_incomplete(server):
    run, _ = make_run(server, ["/p/a.ARW", "/p/b.ARW"])
    result = run.run()
    assert result.state == "done"
    del server.photos[result.slug]["a.jpg"]["view"]  # the server lost a file
    before = len(server.put_log)
    again = run.run()
    assert again.state == "done"
    assert [n for _, n, _ in server.put_log[before:]] == ["a.jpg"] * 3


def test_cancel_in_a_new_gallery_with_nothing_complete_deletes_it(server):
    import threading

    run, record = make_run(server, ["/p/a.ARW", "/p/b.ARW"])
    first_put = threading.Event()
    client = run._client
    original = client.put_photo

    def put(*args, **kw):
        run.cancel()
        first_put.set()
        return original(*args, **kw)

    client.put_photo = put
    result = run.run()
    assert result.state == "cancelled" and result.online == 0
    assert server.galleries == {} and record.slugs() == []


def test_cancel_after_a_photo_keeps_the_gallery(server):
    run, record = make_run(server, [f"/p/{i}.ARW" for i in range(3)])
    original = run._client.put_photo
    seen = []

    def put(slug, name, kind, *a, **kw):
        out = original(slug, name, kind, *a, **kw)
        seen.append(name)
        if len(seen) == 3:  # the first photo is whole
            run.cancel()
        return out

    run._client.put_photo = put
    result = run.run()
    assert result.state == "cancelled" and result.online == 1
    assert len(server.galleries) == 1 and server.complete_names(result.slug) == ["0.jpg"]


def test_a_photo_that_cannot_be_rendered_is_reported_and_the_rest_go_on(server):
    def render(path, settings, size, taken):
        if path.name == "bad.ARW":
            raise ValueError("cannot decode")
        return fake_render(path, settings, size, taken)

    run, _ = make_run(server, ["/p/a.ARW", "/p/bad.ARW", "/p/c.ARW"])
    run._render = render
    result = run.run()
    assert result.state == "done" and result.online == 2
    assert result.failed == [(Path("/p/bad.ARW"), "cannot decode")]
    assert result.message == "1 photo could not be shared."


def test_a_wrong_key_fails_plainly(server):
    client = make_client(server, key="wrong")
    run = ShareRun(client, Record(), ShareRequest([SharePhoto(Path("/p/a.ARW"), EditSettings())], title="T"),
                   render=fake_render, today=lambda: TODAY, taken_of=lambda p: datetime(2026, 12, 3))
    result = run.run()
    assert result.state == "failed" and result.message == "The key was not accepted."


def test_no_server_at_all_stops_the_run(server):
    server.close()
    run, _ = make_run(server, ["/p/a.ARW", "/p/b.ARW"])
    result = run.run()
    assert result.state == "stopped" and "0 of 2 photos are online" in result.message
