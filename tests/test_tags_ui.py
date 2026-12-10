"""The plumbing of tags in the window: the header of a tag's photos, the folder name on cells, moving them."""

from conftest import wait_until
from fotothiki.core import sidecar
from fotothiki.ui.main_window import MainWindow

from test_tag_manager import make_photo, settle


def _window(qapp, state, tmp_path):
    root = tmp_path / "lib"
    photos = {n: make_photo(root / f"f{i}" / f"{n}.jpg") for i, n in enumerate("abc")}
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(root / "f0")
    settle(qapp, window.tags)
    return window, root, photos


def test_header_and_cells_of_a_tags_photos(qapp, state, tmp_path):
    window, root, p = _window(qapp, state, tmp_path)
    window.tags.add([p["a"], p["b"]], "Kayak")
    state.show_tag("kayak")
    catalog, content = window.content.catalog, window.content
    wait_until(qapp, lambda: not catalog.loading and len(catalog.photos) == 2)
    assert content._title.text() == "kayak" and content._count.text() == "2 photos"
    assert not content._check.isVisibleTo(content) and not content._yes.isVisibleTo(content)
    assert content._scope.isVisibleTo(content)
    assert content.grid._delegate.listing_mode() and not content.grid._delegate.person_mode()
    assert window.can_export()
    state.set_selection([p["a"]])
    assert content._count.text() == "1 of 2 photos"
    window.tags.remove([p["a"], p["b"]], "Kayak")
    wait_until(qapp, lambda: not catalog.loading and not catalog.photos)
    assert content._no_photos.text() == "No photos with this tag here"
    state.close_tags()
    assert content._title.text() == "f0"
    window.shutdown()


def test_moving_photos_keeps_their_tags(qapp, state, tmp_path):
    window, root, p = _window(qapp, state, tmp_path)
    window.tags.add([p["a"]], "Kayak")
    state.show_tag("kayak")
    catalog = window.content.catalog
    wait_until(qapp, lambda: not catalog.loading and len(catalog.photos) == 1)
    state.set_selection([p["a"]])
    window.mover._start([p["a"]], root / "f1", paste=False)
    wait_until(qapp, lambda: window.mover._job is None)
    moved = root / "f1" / "a.jpg"
    wait_until(qapp, lambda: window.tags.photos(["kayak"]) == [moved])
    assert sidecar.load_tags(moved) == ["Kayak"]
    wait_until(qapp, lambda: not catalog.loading and [x.path for x in catalog.photos] == [moved])
    window.mover.undo_last()
    wait_until(qapp, lambda: window.tags.photos(["kayak"]) == [p["a"]])
    window.shutdown()
