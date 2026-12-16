"""WebDAV connector rules that need no server (review #32)."""
import pytest

from fotothiki.core.storage.base import StorageError
from fotothiki.core.storage.webdav import WebDavStorage


class Seen:
    """A client that records every request and answers 302 to another host."""

    def __init__(self):
        self.requests = []

    def request(self, method, url, headers, body, **kwargs):
        self.requests.append((method, url, dict(headers)))
        raise AssertionError("no request may be made here")

    def close(self):
        pass


def test_http_is_refused_without_acceptance_and_nothing_is_sent():
    seen = Seen()
    with pytest.raises(ValueError, match="http://"):
        WebDavStorage("http://nas.local/dav", "u", "pw", client=seen)
    assert seen.requests == []


def test_http_is_built_once_accepted_and_https_never_needs_it():
    WebDavStorage("http://nas.local/dav", "u", "pw", client=Seen(), allow_plain_http=True)
    storage = WebDavStorage("https://nas.local/dav", "u", "pw", client=Seen())
    assert storage._url("a").startswith("https://nas.local/")  # an https address is never rewritten to http


def test_a_redirect_is_an_error_and_is_not_followed():
    class Redirecting(Seen):
        def request(self, method, url, headers, body, **kwargs):
            self.requests.append((method, url, dict(headers)))

            class Answer:
                status = 302
                headers = {"location": "http://other.example/dav"}

                def peek(self, n):
                    return b""

                def close(self):
                    pass

            return Answer()

    client = Redirecting()
    storage = WebDavStorage("https://nas.local/dav", "u", "pw", client=client)
    with pytest.raises(StorageError):
        storage.stat("a.jpg")
    assert {url.split("/")[2] for _m, url, _h in client.requests} == {"nas.local"}
