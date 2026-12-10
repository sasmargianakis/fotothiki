import os
from datetime import date

import pytest
from starlette.testclient import TestClient

from gallery_server.app import create_app
from gallery_server.settings import Settings

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}


def jpeg(n=200, fill=b"x"):
    return b"\xff\xd8\xff\xe0" + fill * n + os.urandom(8)


class Clock:
    def __init__(self, d):
        self.d = d

    def __call__(self):
        return self.d


@pytest.fixture
def clock():
    return Clock(date(2026, 12, 3))


@pytest.fixture
def settings(tmp_path):
    return Settings(upload_key=KEY, data_dir=tmp_path / "data", site_name="Example Galleries",
                    site_tagline="Photos for our clients", contact_email="hello@example.com",
                    tz="Europe/Athens")


@pytest.fixture
def make_client(clock):
    clients = []

    def make(settings):
        c = TestClient(create_app(settings, today=clock, sweep_interval=3600))
        clients.append(c)
        return c
    yield make


@pytest.fixture
def client(settings, make_client):
    return make_client(settings)


def new_gallery(client, **kw):
    body = {"title": "Harbour walk", "date_from": "2026-12-03", "date_to": "2026-12-03",
            "expires_on": "2027-01-03"}
    body.update(kw)
    r = client.post("/api/v1/galleries", json=body, headers=AUTH)
    assert r.status_code == 201, r.text
    return r.json()


def upload(client, slug, name, taken=None, sizes=None, **kw):
    out = {}
    for kind in ("full", "view", "thumb"):
        data = jpeg((sizes or {}).get(kind, 100 + len(kind)))
        h = dict(AUTH)
        if taken:
            h["X-Taken-At"] = taken
        r = client.put(f"/api/v1/galleries/{slug}/photos/{name}/{kind}", content=data, headers=h)
        assert r.status_code == 200, r.text
        out[kind] = data
    return out
