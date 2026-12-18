import io
import json
from urllib.error import HTTPError

import pytest

from fotothiki.core import web_share, share, sidecar


def test_references(tmp_path, monkeypatch):
    photo = tmp_path / "test.jpg"
    photo.write_bytes(b"private original")
    request = share.ShareRequest([share.SharePhoto(photo, sidecar.load_edits(photo))])
    config = json.dumps(["https://example.org", str(tmp_path), "id", "secret", "a"*40])

    class Client:
        def open(self, req, timeout):
            assert b"private original" not in req.data
            entry = json.loads(req.data)["photos"][0]
            assert entry["path"] == photo.name and entry["edits"] == ""
            assert len(entry["hash"]) == 64
            result = io.BytesIO(b'{"id":"job"}')
            result.status = 202
            return result

    monkeypatch.setattr(web_share, "build_opener", lambda handler: Client())
    assert web_share.submit(config, request) == ("job", 0)


def _answers(monkeypatch, *answers):
    """Each answer is a status, or an exception. Returns the request ids that were sent."""
    sent, queue = [], list(answers)

    class Client:
        def open(self, req, timeout):
            sent.append(json.loads(req.data)["request_id"])
            assert req.get_header("User-agent").startswith("fotothiki/")  # Cloudflare refuses Python's own
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer != 202:
                raise HTTPError(req.full_url, answer, "", {}, io.BytesIO(b'{"stale": 1}'))
            result = io.BytesIO(b'{"id":"job"}')
            result.status = 202
            return result

    monkeypatch.setattr(web_share, "build_opener", lambda handler: Client())
    return sent


def test_request_id(tmp_path, monkeypatch):
    """The same id until the server confirms, so a lost answer never publishes twice; a new one afterwards."""
    photo = tmp_path / "test.jpg"
    photo.write_bytes(b"private original")
    request = share.ShareRequest([share.SharePhoto(photo, sidecar.load_edits(photo))])
    config = json.dumps(["https://example.org", str(tmp_path), "id", "secret", "a"*40])
    sent = _answers(monkeypatch, TimeoutError(), 409, 202, 202, 410, 202)
    with pytest.raises(TimeoutError):
        web_share.submit(config, request)
    assert web_share.submit(config, request) == ("", 1)
    assert web_share.submit(config, request) == ("job", 0)
    assert sent[0] == sent[1] == sent[2]
    assert web_share.submit(config, request) == ("job", 0)  # shared again on purpose
    assert sent[3] != sent[2]
    with pytest.raises(HTTPError):  # cancelled on the web: this id is spent
        web_share.submit(config, request)
    assert web_share.submit(config, request) == ("job", 0)
    assert sent[5] != sent[4]
