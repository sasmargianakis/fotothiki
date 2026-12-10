from pathlib import Path

from conftest import wait_until
from fotothiki.catalog import PhotoCatalog


def make_folder(root: Path, *names, mtimes=None):
    root.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(names):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        if mtimes:
            import os

            os.utime(path, (mtimes[i], mtimes[i]))


def loaded(qapp, catalog):
    wait_until(qapp, lambda: not catalog.loading)


def test_scan_emits_changed(qapp, state, tmp_path):
    make_folder(tmp_path / "f", "b.jpg", "a.jpg", "note.txt")
    catalog = PhotoCatalog(state)
    changes = []
    catalog.changed.connect(lambda: changes.append(catalog.loading))
    state.open_folder(tmp_path / "f")
    assert catalog.loading
    loaded(qapp, catalog)
    assert changes[-1] is False
    assert catalog.total == 2
    catalog.shutdown()


def test_search_filters_without_rescanning(qapp, state, tmp_path, monkeypatch):
    make_folder(tmp_path / "f", "DSC0341.jpg", "DSC0342.jpg", "other.jpg")
    catalog = PhotoCatalog(state)
    state.open_folder(tmp_path / "f")
    loaded(qapp, catalog)

    from fotothiki.core import library

    def boom(*a, **k):
        raise AssertionError("rescanned")

    monkeypatch.setattr(library, "scan_photos", boom)
    state.set_search("0341")
    assert [p.name for p in catalog.photos] == ["DSC0341.jpg"]
    assert catalog.total == 3
    state.set_search("")
    assert len(catalog.photos) == 3
    catalog.shutdown()


def test_sort_changes_order(qapp, state, tmp_path):
    make_folder(tmp_path / "f", "a.jpg", "b.jpg", "c.jpg", mtimes=[300, 100, 200])
    catalog = PhotoCatalog(state)
    state.open_folder(tmp_path / "f")
    loaded(qapp, catalog)
    assert [p.name for p in catalog.photos] == ["a.jpg", "c.jpg", "b.jpg"]  # default: date, newest first
    state.set_sort(descending=False)
    assert [p.name for p in catalog.photos] == ["b.jpg", "c.jpg", "a.jpg"]
    state.set_sort(key="name")
    assert [p.name for p in catalog.photos] == ["a.jpg", "b.jpg", "c.jpg"]
    catalog.shutdown()


def test_include_subfolders_rescans(qapp, state, tmp_path):
    make_folder(tmp_path / "f", "a.jpg", "sub/b.jpg")
    catalog = PhotoCatalog(state)
    state.open_folder(tmp_path / "f")
    loaded(qapp, catalog)
    assert catalog.total == 1
    state.set_include_subfolders(True)
    loaded(qapp, catalog)
    assert catalog.total == 2
    catalog.shutdown()


def test_stale_scan_is_dropped(qapp, state, tmp_path):
    make_folder(tmp_path / "one", *[f"a{i}.jpg" for i in range(50)])
    make_folder(tmp_path / "two", "only.jpg")
    catalog = PhotoCatalog(state)
    state.open_folder(tmp_path / "one")
    state.open_folder(tmp_path / "two")
    loaded(qapp, catalog)
    wait_until(qapp, lambda: True)
    catalog._pool.waitForDone()
    qapp.processEvents()
    assert [p.name for p in catalog.photos] == ["only.jpg"]
    assert catalog.total == 1
    catalog.shutdown()


def test_refresh_reads_the_open_folder_again(qapp, state, tmp_path):
    make_folder(tmp_path / "f", "a.jpg")
    catalog = PhotoCatalog(state)
    state.open_folder(tmp_path / "f")
    loaded(qapp, catalog)
    make_folder(tmp_path / "f", "b.jpg")  # copied in outside the app
    state.refresh_folders()
    loaded(qapp, catalog)
    assert catalog.total == 2
    catalog.shutdown()


def _tagged(qapp, state, tmp_path):
    """A library of two folders with a TagManager; returns (catalog, tags, photos by name)."""
    from fotothiki.core import sidecar
    from fotothiki.tags import TagManager

    root = tmp_path / "lib"
    make_folder(root / "one", "a.jpg", "b.jpg", "c.jpg", mtimes=[300, 100, 200])
    make_folder(root / "two", "d.jpg", "e.jpg", mtimes=[400, 50])
    state.add_root(root)
    tags = TagManager(state)
    wait_until(qapp, lambda: not tags.busy)
    paths = {p.name: p for p in root.rglob("*.jpg")}
    catalog = PhotoCatalog(state, tags=tags)
    state.open_folder(root / "one")
    loaded(qapp, catalog)
    return catalog, tags, paths, sidecar


def test_catalog_lists_the_photos_with_a_tag_from_every_folder(qapp, state, tmp_path):
    catalog, tags, p, _sidecar = _tagged(qapp, state, tmp_path)
    tags.add([p["a.jpg"], p["b.jpg"], p["d.jpg"], p["e.jpg"]], "Kayak")
    tags.add([p["a.jpg"], p["d.jpg"]], "sea")
    assert not catalog.listing and catalog.tags == () and catalog.person is None
    state.show_tag("kayak")
    assert catalog.listing and catalog.tags == ("kayak",) and catalog.loading
    loaded(qapp, catalog)
    assert [x.name for x in catalog.photos] == ["d.jpg", "a.jpg", "b.jpg", "e.jpg"]  # newest first, like a folder
    assert catalog.total == 4 and catalog.guess_count == 0
    state.set_search("e")  # searched like a folder's photos
    assert [x.name for x in catalog.photos] == ["e.jpg"]
    state.set_search("")

    state.toggle_shown_tag("sea")  # both tags: the photos with all of them
    loaded(qapp, catalog)
    assert [x.name for x in catalog.photos] == ["d.jpg", "a.jpg"]
    state.set_person_scope("folder")  # the open folder and below
    wait_until(qapp, lambda: [x.name for x in catalog.photos] == ["a.jpg"])
    state.set_person_scope("library")
    wait_until(qapp, lambda: len(catalog.photos) == 2)
    state.close_tags()
    loaded(qapp, catalog)
    assert not catalog.listing and sorted(x.name for x in catalog.photos) == ["a.jpg", "b.jpg", "c.jpg"]
    catalog.shutdown()
    tags.shutdown()


def test_catalog_lists_again_when_the_tags_change_without_emptying_the_grid(qapp, state, tmp_path):
    catalog, tags, p, _sidecar = _tagged(qapp, state, tmp_path)
    tags.add([p["a.jpg"]], "x")
    state.show_tag("x")
    wait_until(qapp, lambda: not catalog.loading and len(catalog.photos) == 1)
    seen = []
    catalog.changed.connect(lambda: seen.append(len(catalog.photos)))
    tags.add([p["d.jpg"]], "x")
    wait_until(qapp, lambda: len(catalog.photos) == 2)
    assert 0 not in seen  # the grid was never empty meanwhile
    tags.changed.emit()  # nothing differs: no new scan
    seen.clear()
    qapp.processEvents()
    assert seen == []
    tags.remove([p["a.jpg"], p["d.jpg"]], "x")
    wait_until(qapp, lambda: len(catalog.photos) == 0 and not catalog.loading)
    catalog.shutdown()
    tags.shutdown()


def test_catalog_reports_photos_gone_from_the_disk_and_remove_tells_the_tags(qapp, state, tmp_path):
    catalog, tags, p, _sidecar = _tagged(qapp, state, tmp_path)
    tags.add([p["a.jpg"], p["b.jpg"]], "x")
    p["b.jpg"].unlink()
    state.show_tag("x")
    wait_until(qapp, lambda: not catalog.loading and len(catalog.photos) == 1)
    wait_until(qapp, lambda: tags.photos(["x"]) == [p["a.jpg"]])  # forgotten, found gone
    catalog.remove([p["a.jpg"]])
    assert catalog.photos == [] and tags.photos(["x"]) == []
    catalog.shutdown()
    tags.shutdown()
