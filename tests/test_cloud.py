"""Photos shown from their previews on a computer that does not keep their originals (core/cloud.py)."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from fotothiki.core import cloud, decode, export, library, preview, thumbnails
from fotothiki.core.develop import EditSettings


@pytest.fixture(autouse=True)
def nothing_shown():
    cloud.set_shown(None, {})
    yield
    cloud.set_shown(None, {})


def a_photo(path, colour=(200, 120, 40), size=(64, 48)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path, quality=95)
    return path


@pytest.fixture
def scene(tmp_path):
    """A library with one photo here and two shown from previews (one in a folder that does not exist here)."""
    root = tmp_path / "lib"
    a_photo(root / "Trips/here.jpg")
    previews = tmp_path / "previews"
    previews.mkdir()
    shown = {}
    for rel, colour in (("Trips/away.jpg", (10, 200, 30)), ("Archive/2019/old.jpg", (30, 30, 220))):
        original = a_photo(tmp_path / "originals" / rel, colour)
        file = previews / (rel.replace("/", "_") + ".png")
        file.write_bytes(preview.make(original))
        shown[rel] = str(file)
    assert cloud.set_shown(root, shown)
    return root, tmp_path / "originals"


def test_the_folder_lists_what_is_here_and_what_shows_from_previews(scene):
    root, _ = scene
    assert [p.name for p in library.scan_photos(root / "Trips")] == ["away.jpg", "here.jpg"]
    assert [p.name for p in library.scan_photos(root, recursive=True)] == ["away.jpg", "here.jpg", "old.jpg"]
    assert [p.name for p in library.list_subfolders(root)] == ["Archive", "Trips"]  # Archive is not here at all
    assert library.has_subfolders(root / "Archive") and cloud.is_cloud_folder(root / "Archive/2019")
    assert cloud.is_cloud(root / "Trips/away.jpg") and not cloud.is_cloud(root / "Trips/here.jpg")


def test_a_photo_shown_from_its_preview_decodes_and_renders(scene):
    root, originals = scene
    source = decode.load_source(root / "Trips/away.jpg")
    real = decode.load_source(originals / "Trips/away.jpg")
    assert source.full_size == real.full_size
    assert np.abs(source.linear.astype(int).mean(axis=(0, 1)) - real.linear.astype(int).mean(axis=(0, 1))).max() < 400
    for settings in (None, EditSettings(exposure=1.0)):
        image = thumbnails.render_thumbnail(root / "Trips/away.jpg", settings)
        assert image.size[0] > 0


def test_export_refuses_a_preview_and_uses_the_original_once_it_came(scene, tmp_path):
    root, originals = scene
    with pytest.raises(ValueError, match="on the storage only"):
        export.render_photo(root / "Trips/away.jpg", EditSettings())
    cloud.set_fetched(root / "Trips/away.jpg", originals / "Trips/away.jpg")
    image = export.render_photo(root / "Trips/away.jpg", EditSettings())
    assert image.size == (64, 48)


def test_a_file_at_the_path_always_wins(scene):
    root, _ = scene
    a_photo(root / "Trips/away.jpg", (255, 255, 255))  # the original came back into the library
    assert not cloud.is_cloud(root / "Trips/away.jpg")
    assert cloud.source_of(root / "Trips/away.jpg") is None
    assert decode.load_source(root / "Trips/away.jpg").linear.min() > 60000
    assert [p.name for p in library.scan_photos(root / "Trips")] == ["away.jpg", "here.jpg"]  # once, not twice


def test_nothing_outside_the_library_or_hidden_is_ever_shown(tmp_path):
    root = tmp_path / "lib"
    cloud.set_shown(root, {"../x.jpg": "p.png", ".fotothiki/y.jpg": "p.png", "a/./b.jpg": "p.png", "": "p.png"})
    assert cloud.photos_in(tmp_path, recursive=True) == [] and cloud.subfolders(root) == []


def test_turning_it_off_forgets_everything(scene):
    root, originals = scene
    cloud.set_fetched(root / "Trips/away.jpg", originals / "Trips/away.jpg")
    assert cloud.set_shown(None, {})
    assert cloud.photos_in(root, recursive=True) == [] and cloud.fetched(root / "Trips/away.jpg") is None
    assert not cloud.set_shown(None, {})  # nothing changed the second time


def test_opening_a_photo_shown_from_its_preview_brings_its_original(scene, tmp_path, monkeypatch):
    """The window's original queue with a stand-in storage."""
    import shutil
    from types import SimpleNamespace

    from fotothiki.originals import Originals

    root, originals = scene
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(tmp_path / "cache"))
    asked, reread = [], []

    def fetch_original(rel, dest, expect=""):
        dest.parent.mkdir(parents=True, exist_ok=True)
        asked.append((rel, dest))
        return True

    storage = SimpleNamespace(library=lambda: SimpleNamespace(folder=root), fetch_original=fetch_original,
                              config=SimpleNamespace(enabled=True), taskFinished=SimpleNamespace(connect=lambda fn: None))
    queue = Originals(storage, reread.append)
    photo = root / "Trips/away.jpg"
    queue.open(photo)
    queue.open(photo)  # asked once only while it is on its way
    queue.open(root / "Trips/here.jpg")  # a photo that is here is never fetched
    assert [rel for rel, _ in asked] == ["Trips/away.jpg"]
    dest = asked[0][1]
    assert dest == tmp_path / "cache" / "fetched" / cloud.preview_of(photo).stem / "Trips/away.jpg"
    # a newer version of the photo (another preview) is never mistaken for the copy fetched before
    assert dest.parent.name != "fetched"
    shutil.copyfile(originals / "Trips/away.jpg", dest)  # the storage brought it
    queue.finished("check", True, "")  # another task: nothing happens
    assert reread == []
    queue.finished("fetch", True, "")
    assert reread == [photo] and cloud.fetched(photo) == dest
    assert decode.load_source(photo).full_size == (64, 48)
    queue.open(photo)  # already here: not asked again
    assert len(asked) == 1


def test_an_original_brought_before_is_used_after_turning_sync_off(scene, tmp_path, monkeypatch):
    """Turn off empties the sync's status, but the photos stay shown from previews: an original already in
    the cache is still used for exporting and sharing, and nothing is asked of the storage."""
    import shutil
    from types import SimpleNamespace

    from fotothiki.originals import Batch, Originals

    root, originals = scene
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(tmp_path / "cache"))
    photo, other = root / "Trips/away.jpg", root / "Archive/2019/old.jpg"
    asked, reread, ready = [], [], []
    storage = SimpleNamespace(library=lambda: SimpleNamespace(folder=None),
                              fetch_original=lambda rel, dest, expect="": asked.append(rel) or True,
                              config=SimpleNamespace(enabled=False), taskFinished=SimpleNamespace(connect=lambda fn: None))
    dest = tmp_path / "cache" / "fetched" / cloud.preview_of(photo).stem / "Trips/away.jpg"
    dest.parent.mkdir(parents=True)
    shutil.copyfile(originals / "Trips/away.jpg", dest)
    Originals(storage, reread.append).start(Batch([photo, other], lambda text: None, ready.append))
    assert asked == [] and reread == [photo] and cloud.fetched(photo) == dest
    assert ready == [{other: "storage sync is off"}]


def test_changed_preview_forgets_the_cached_original(scene):
    root, originals = scene
    photo = root / "Trips/away.jpg"
    cloud.set_fetched(photo, originals / "Trips/away.jpg")
    assert cloud.set_shown(root, {"Trips/away.jpg": "other.png"})
    assert cloud.fetched(photo) is None


def test_a_fetched_original_of_another_version_is_never_cached(scene, tmp_path, monkeypatch):
    """#53: the storage got a newer version after the preview shown here; what a fetch brings is checked against
    the preview's fingerprint, and a copy that is not that version is thrown away, never cached or exported."""
    import hashlib
    import shutil
    from types import SimpleNamespace

    from fotothiki.originals import Batch, Originals

    root, originals = scene
    monkeypatch.setenv("FOTOTHIKI_CACHE_DIR", str(tmp_path / "cache"))
    rel = "Trips/away.jpg"
    photo = root / rel
    red = originals / rel
    fingerprint = hashlib.sha256(red.read_bytes()).hexdigest()
    named = tmp_path / "previews" / f"{fingerprint}.png"  # as the sync names it
    shutil.copyfile(cloud.preview_of(photo), named)
    assert cloud.set_shown(root, {rel: str(named)})
    blue = a_photo(tmp_path / "newer.jpg", (0, 0, 255))
    asked, ready = [], []

    def fetch_original(rel_, dest, expect=""):
        dest.parent.mkdir(parents=True, exist_ok=True)
        asked.append(dest)
        return True

    storage = SimpleNamespace(library=lambda: SimpleNamespace(folder=root), fetch_original=fetch_original,
                              config=SimpleNamespace(enabled=True), taskFinished=SimpleNamespace(connect=lambda fn: None))
    queue = Originals(storage, lambda p: None)
    queue.start(Batch([photo], lambda text: None, ready.append))
    shutil.copyfile(blue, asked[0])  # the storage sent the newer version
    queue.finished("fetch", True, "")
    assert cloud.fetched(photo) is None and not asked[0].exists()
    assert ready == [{photo: "the storage could not provide the original photos"}]
    # a wrong copy left in the cache earlier is not used either: it is fetched again
    shutil.copyfile(blue, asked[0])
    queue.start(Batch([photo], lambda text: None, ready.append))
    assert len(asked) == 2 and not asked[0].exists()
    shutil.copyfile(red, asked[1])
    queue.finished("fetch", True, "")
    assert cloud.fetched(photo) == asked[1] and asked[1].read_bytes() == red.read_bytes()


def _brought(folder, name, size, age):
    """A brought original of ``size`` bytes, last used ``age`` seconds ago."""
    import os
    import time

    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    when = time.time() - age
    os.utime(path, (when, 1_000_000))  # used then; the photo's own date is far older
    return path


def test_the_cache_of_brought_originals_stays_within_its_limit(tmp_path):
    """The ones unused for longest go first; nothing outside the folder is touched."""
    from fotothiki.originals import trim_fetched

    folder = tmp_path / "cache" / "fetched"
    oldest = _brought(folder, "a/Trips/one.jpg", 400, 300)
    middle = _brought(folder, "b/Trips/two.jpg", 400, 200)
    newest = _brought(folder, "b/Trips/three.jpg", 400, 100)
    outside = _brought(tmp_path / "cache", "thumbs/t.jpg", 4000, 900)
    cloud.set_shown(None, {})
    assert trim_fetched(1200, folder) == 0  # within the limit: nothing goes
    assert trim_fetched(900, folder) == 400
    assert not oldest.exists() and middle.is_file() and newest.is_file() and outside.is_file()
    assert not (folder / "a").exists()  # its emptied folders go with it
    assert trim_fetched(0, folder) == 800
    assert folder.is_dir() and not any(folder.iterdir()) and outside.is_file()
    assert trim_fetched(0, tmp_path / "nothing-here") == 0


def test_a_brought_original_in_use_is_never_removed(scene, tmp_path):
    from fotothiki.originals import trim_fetched

    root, _ = scene
    folder = tmp_path / "cache" / "fetched"
    used = _brought(folder, "a/Trips/away.jpg", 500, 900)  # the oldest, but shown now
    idle = _brought(folder, "b/idle.jpg", 500, 10)
    link = folder / "c" / "link.jpg"
    link.parent.mkdir()
    try:
        link.symlink_to(root / "Trips/here.jpg")
    except OSError:
        link = None  # no links on this system
    cloud.set_fetched(root / "Trips/away.jpg", used)
    try:
        assert trim_fetched(0, folder) == 500
        assert used.is_file() and not idle.exists()
        assert (root / "Trips/here.jpg").is_file()  # a link is neither followed nor counted
        assert link is None or link.is_symlink()
    finally:
        cloud.set_fetched(root / "Trips/away.jpg", None)


def test_using_a_brought_original_keeps_its_own_date(tmp_path):
    from fotothiki import originals

    path = _brought(tmp_path, "one.jpg", 10, 5000)
    before = path.stat()
    originals._used(path)
    after = path.stat()
    assert after.st_mtime == before.st_mtime == 1_000_000 and after.st_atime > before.st_atime
