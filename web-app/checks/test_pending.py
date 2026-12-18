from test_library import pair
from test_owner import client, HEADERS


def test_stale_tag_does_not_block_others(client, pair, monkeypatch):
    import server
    lib, pc = pair
    monkeypatch.setattr(server, "library", lambda: lib)
    client.post("/login", headers=HEADERS, json={"password": "test"})

    def post(path, **kw):
        return client.post("/tags", headers=HEADERS, json=dict(path=path, **kw))

    path = "A/x.jpg"
    version = post(path).json["version"]
    pc.sidecar(path, tags=["Trip"])
    pc.sync()
    assert post(path, version=version, add=["Web"], remove=[]).status_code == 409
    assert not lib.tags.pending()
    other = "keep.jpg"
    assert post(other, version=post(other).json["version"], add=["Web"], remove=[]).status_code == 200


def signed_in(client, lib, monkeypatch):
    import server
    monkeypatch.setattr(server, "library", lambda: lib)
    client.post("/login", headers=HEADERS, json={"password": "test"})
    return lambda url, **kw: client.post(url, headers=HEADERS, json=kw)


def broken(lib, monkeypatch, allowed):
    """Storage that accepts only the first ``allowed`` writes."""
    write, count = lib.raw.write, [0]

    def fail(*args, **kw):
        count[0] += 1
        if count[0] > allowed:
            raise OSError("connection lost")
        return write(*args, **kw)
    patch = monkeypatch.context()
    context = patch.__enter__()
    context.setattr(lib.raw, "write", fail)
    return lambda: patch.__exit__(None, None, None)


def test_interrupted_tag(client, pair, monkeypatch):
    lib, pc = pair
    post = signed_in(client, lib, monkeypatch)
    path, other = "A/x.jpg", "keep.jpg"
    repair = broken(lib, monkeypatch, 1)  # the sidecar arrives, its log does not
    version = post("/tags", path=path).json["version"]
    assert post("/tags", path=path, version=version, add=["Web"], remove=[]).status_code == 503
    repair()
    assert lib.tags.pending() == [path]
    # Never forget a write that reached storage without its record.
    assert post("/discard", path=path).status_code == 409
    version = post("/tags", path=other).json["version"]
    assert post("/tags", path=other, version=version, add=["Other"], remove=[]).status_code == 200
    assert post("/retry", path=path).status_code == 200
    assert not lib.tags.pending()
    pc.sync()
    from fotothiki.core import sidecar
    assert sidecar.load_tags(pc.root / path) == ["Web"] and sidecar.load_tags(pc.root / other) == ["Other"]


def test_discard_edit(client, pair, monkeypatch):
    lib, pc = pair
    post = signed_in(client, lib, monkeypatch)
    path = "A/x.jpg"
    state = post("/edit/start", path=path).json
    state["light"][1] = 50
    before = lib.raw.snapshot()
    repair = broken(lib, monkeypatch, 0)
    assert post("/edit/save", **state).status_code == 503
    repair()
    folders = [p for p in lib.drafts.directory.iterdir() if p.name.startswith("save-")]
    assert lib.drafts.pending() == [path] and folders
    assert post("/discard", path=path).status_code == 200
    assert not lib.drafts.pending() and not folders[0].exists()
    assert lib.raw.snapshot() == before
    assert post("/discard", path=path).status_code == 409


def test_discard_after_photo_is_gone(client, pair, monkeypatch):
    lib, pc = pair
    post = signed_in(client, lib, monkeypatch)
    path = "A/x.jpg"
    repair = broken(lib, monkeypatch, 0)  # started, nothing reached storage
    version = post("/tags", path=path).json["version"]
    assert post("/tags", path=path, version=version, add=["Web"], remove=[]).status_code == 503
    repair()
    pc.delete(path)
    pc.sync()
    assert post("/discard", path=path).status_code == 200
    assert not lib.tags.pending()
