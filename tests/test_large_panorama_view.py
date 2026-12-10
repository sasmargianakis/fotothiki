"""The single view of a photo too big to be worked on whole says so."""

from PIL import Image

from conftest import wait_until
from dng_support import refuse_by_path, scene, write_linear_dng
from fotothiki.core import decode
from fotothiki.ui.main_window import MainWindow


def test_the_view_notes_a_reduced_panorama(qapp, state, tmp_path, monkeypatch):
    refuse_by_path(monkeypatch)
    monkeypatch.setattr(decode, "MAX_WORKING_PIXELS", 80 * 40)  # the 160 x 80 stand-in is worked on at 1/2
    folder = tmp_path / "photos"
    folder.mkdir()
    write_linear_dng(folder / "A_pano.dng", scene(160, 80))
    Image.new("RGB", (400, 300), (60, 60, 60)).save(folder / "B_photo.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    state.set_sort(key="name", descending=False)
    view = window.content.photo_view

    state.open_photo(folder / "A_pano.dng")
    wait_until(qapp, view.is_settled)
    assert view.error_text() is None
    assert view.size_note() == "Large panorama: worked on at 1/2 size, 80 × 40"
    view.grab()  # paints with the note

    state.open_photo(folder / "B_photo.jpg")
    wait_until(qapp, view.is_settled)
    assert view.size_note() is None
    window.shutdown()
