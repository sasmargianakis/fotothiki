"""Finding and downloading the face models (no network: the downloads are served by a fake opener)."""

import hashlib
import io
import sys
import urllib.error

import pytest

from fotothiki.core import faces, models


class FakeResponse(io.BytesIO):
    pass


def serve(monkeypatch, payloads: dict[str, bytes], wrong: bool = False):
    """Make MODELS point at ``payloads`` (name -> bytes) and return an opener that serves them."""
    table = tuple(models.Model(name, f"https://example.invalid/{name}", hashlib.sha256(data).hexdigest())
                  for name, data in payloads.items())
    monkeypatch.setattr(models, "MODELS", table)
    calls = []

    def opener(url, timeout=None):
        calls.append(url)
        name = url.rsplit("/", 1)[1]
        return FakeResponse(b"not the model" if wrong else payloads[name])

    opener.calls = calls
    return opener


@pytest.fixture
def empty_package(tmp_path, monkeypatch):
    folder = tmp_path / "package-models"
    monkeypatch.setattr(models, "package_dir", lambda: folder)
    return folder


def test_found_in_the_package_folder(empty_package):
    empty_package.mkdir()
    (empty_package / "m.onnx").write_bytes(b"x")
    assert models.find("m.onnx") == empty_package / "m.onnx"


def test_found_in_the_user_folder(empty_package):
    assert models.find("m.onnx") is None
    (models.user_dir()).mkdir(parents=True)
    (models.user_dir() / "m.onnx").write_bytes(b"x")
    assert models.find("m.onnx") == models.user_dir() / "m.onnx"


def test_package_folder_wins(empty_package):
    empty_package.mkdir()
    (empty_package / "m.onnx").write_bytes(b"a")
    models.user_dir().mkdir(parents=True)
    (models.user_dir() / "m.onnx").write_bytes(b"b")
    assert models.find("m.onnx") == empty_package / "m.onnx"


def test_missing_models_are_reported_with_the_fetch_command(empty_package):
    assert "fotothiki --fetch-models" in faces.problem()
    assert faces.available() is False


def test_models_in_the_user_folder_satisfy_faces(empty_package, monkeypatch):
    models.user_dir().mkdir(parents=True)
    for name in (faces.DETECTOR_FILE, faces.RECOGNIZER_FILE):
        (models.user_dir() / name).write_bytes(b"x")
    assert "fotothiki --fetch-models" not in faces.problem()


def test_the_pinned_list_is_complete():
    assert [m.name for m in models.MODELS] == [faces.DETECTOR_FILE, faces.RECOGNIZER_FILE]
    for m in models.MODELS:
        assert m.url.startswith(f"https://github.com/opencv/opencv_zoo/raw/{models.COMMIT}/")
        assert len(m.sha256) == 64


def test_no_network_gives_a_clear_error_and_leaves_nothing(tmp_path, monkeypatch):
    serve(monkeypatch, {"a.onnx": b"aaa"})

    def offline(url, timeout=None):
        raise urllib.error.URLError("Name or service not known")

    target = tmp_path / "out"
    with pytest.raises(models.FetchError) as caught:
        models.fetch(target, opener=offline)
    assert "internet connection" in str(caught.value) and "Name or service not known" in str(caught.value)
    assert list(target.iterdir()) == []


def test_an_http_error_is_explained(tmp_path, monkeypatch):
    serve(monkeypatch, {"a.onnx": b"aaa"})

    def missing(url, timeout=None):
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

    with pytest.raises(models.FetchError, match="404 Not Found"):
        models.fetch(tmp_path / "out", opener=missing)
    assert list((tmp_path / "out").iterdir()) == []


def test_a_wrong_hash_is_refused_and_the_temp_file_removed(tmp_path, monkeypatch):
    opener = serve(monkeypatch, {"a.onnx": b"aaa"}, wrong=True)
    target = tmp_path / "out"
    with pytest.raises(models.FetchError, match="not the expected file"):
        models.fetch(target, opener=opener)
    assert list(target.iterdir()) == []


def test_a_good_download_lands_under_its_name(tmp_path, monkeypatch):
    opener = serve(monkeypatch, {"a.onnx": b"first" * 1000, "b.onnx": b"second"})
    target = tmp_path / "out"
    lines = []
    paths = models.fetch(target, opener=opener, progress=lines.append)
    assert [p.name for p in paths] == ["a.onnx", "b.onnx"]
    assert (target / "a.onnx").read_bytes() == b"first" * 1000
    assert sorted(p.name for p in target.iterdir()) == ["a.onnx", "b.onnx"]  # no .part left
    assert any("downloading" in line for line in lines)


def test_a_verified_file_is_left_alone(tmp_path, monkeypatch):
    opener = serve(monkeypatch, {"a.onnx": b"aaa"})
    target = tmp_path / "out"
    models.fetch(target, opener=opener)
    before = (target / "a.onnx").stat().st_mtime_ns
    models.fetch(target, opener=opener)
    assert len(opener.calls) == 1 and (target / "a.onnx").stat().st_mtime_ns == before


def test_a_damaged_file_is_replaced(tmp_path, monkeypatch):
    opener = serve(monkeypatch, {"a.onnx": b"aaa"})
    target = tmp_path / "out"
    target.mkdir()
    (target / "a.onnx").write_bytes(b"damaged")
    models.fetch(target, opener=opener)
    assert (target / "a.onnx").read_bytes() == b"aaa"


def run_cli(monkeypatch, capsys, fake_fetch):
    from fotothiki import __main__ as entry

    monkeypatch.setattr(models, "fetch", fake_fetch)
    monkeypatch.setattr(sys, "argv", ["fotothiki", "--fetch-models"])
    code = entry.main()
    return code, capsys.readouterr()


def test_fetch_models_exits_zero_on_success(monkeypatch, capsys):
    def ok(folder, progress=print, **_):
        progress("a.onnx: done")

    code, out = run_cli(monkeypatch, capsys, ok)
    assert code == 0 and "a.onnx: done" in out.out and "ready" in out.out


def test_fetch_models_exits_one_on_failure(monkeypatch, capsys):
    def bad(folder, progress=print, **_):
        raise models.FetchError("a.onnx: could not download it (offline).")

    code, out = run_cli(monkeypatch, capsys, bad)
    assert code == 1 and "could not download it" in out.err
