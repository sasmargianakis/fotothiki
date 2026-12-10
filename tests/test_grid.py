from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.ui.main_window import MainWindow


def make_photos(folder: Path, count=30):
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        size = (300, 200) if i % 3 else (200, 300)
        Image.new("RGB", size, (i * 8 % 256, 90, 160)).save(folder / f"IMG_{i:04d}.jpg")


def open_grid(qapp, state, tmp_path, count=30):
    folder = tmp_path / "photos"
    make_photos(folder, count)
    window = MainWindow(state)
    window.resize(1200, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    return window, window.content.grid


def test_rows_thumbnails_and_select_all(qapp, state, tmp_path):
    window, grid = open_grid(qapp, state, tmp_path)
    assert grid.model().rowCount() == 30
    assert window.content.count_text() == "30 photos"
    wait_until(qapp, grid.visible_thumbnails_ready)
    first = grid.model().photo(0)
    assert grid.loader.pixmap(first.path) is not None

    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    visible_order = [window.content.catalog.photos[i].path for i in range(30)]
    assert state.selection == visible_order
    assert window.content.count_text() == "30 of 30 photos"
    window.shutdown()


def test_search_narrows_rows_and_keeps_visible_selection(qapp, state, tmp_path):
    window, grid = open_grid(qapp, state, tmp_path)
    paths = [p.path for p in window.content.catalog.photos]
    grid.select_paths([p for p in paths if p.stem in ("IMG_0003", "IMG_0004", "IMG_0020")])
    assert len(state.selection) == 3
    keep = {p for p in paths if p.stem in ("IMG_0003", "IMG_0004")}
    state.set_search("IMG_000")
    assert grid.model().rowCount() == 10
    state.set_search("IMG_0003")
    assert grid.model().rowCount() == 1
    selected = state.selection
    assert [p.stem for p in selected] == ["IMG_0003"] and set(selected) <= keep
    assert window.content.count_text() == "1 of 1 photo"
    state.set_search("IMG_000")
    assert [p.stem for p in state.selection] == ["IMG_0003"]  # kept, not re-extended
    state.set_search("IMG_0003")
    state.set_search("nothing-matches")
    assert grid.model().rowCount() == 0
    assert window.content._no_photos.text() == "No photos match “nothing-matches”"
    assert state.selection == []
    window.shutdown()


def test_column_count_follows_width_and_thumbnail_size(qapp, state, tmp_path):
    window, grid = open_grid(qapp, state, tmp_path)
    wait_until(qapp, lambda: True)
    for width in (1200, 1000, 1400):
        window.resize(width, 800)
        qapp.processEvents()
        assert grid.column_count() == max(1, grid.available_width() // state.thumbnail_size)
        cell = grid.cell_size()
        # the cells fill the viewport to within 2 px, which Qt needs as slack so it does not wrap early
        assert 0 <= grid.viewport().width() - cell.width() * grid.column_count() <= 2
        # and Qt really wraps after that many columns
        cols = grid.column_count()
        assert grid.visualRect(grid.model().index(cols - 1)).y() == grid.visualRect(grid.model().index(0)).y()
        assert grid.visualRect(grid.model().index(cols)).y() > grid.visualRect(grid.model().index(0)).y()
    before = grid.column_count()
    state.set_thumbnail_size(120)
    qapp.processEvents()
    assert grid.column_count() == grid.available_width() // 120 > before
    assert grid.column_count() == max(1, grid.available_width() // state.thumbnail_size)
    window.shutdown()


def test_folder_change_clears_selection_and_search(qapp, state, tmp_path):
    window, grid = open_grid(qapp, state, tmp_path)
    grid.select_paths([window.content.catalog.photos[0].path])
    state.set_search("IMG")
    other = tmp_path / "other"
    other.mkdir()
    state.open_folder(other)
    assert state.selection == [] and state.search == ""
    wait_until(qapp, lambda: not window.content.catalog.loading)
    assert window.content._no_photos.text() == "No photos in this folder"
    assert window.top_bar._search.text() == ""
    window.shutdown()


def test_activation_emits_photo_activated(qapp, state, tmp_path):
    window, grid = open_grid(qapp, state, tmp_path)
    seen = []
    state.photoActivated.connect(seen.append)
    grid.setCurrentIndex(grid.model().index(2))
    QTest.keyClick(grid, Qt.Key.Key_Return)
    assert seen == [grid.model().photo(2).path]
    index = grid.model().index(3)
    pos = grid.visualRect(index).center()
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTest.mouseDClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert seen[-1] == grid.model().photo(3).path
    window.shutdown()


def test_bottom_bar_binds_state(qapp, state, tmp_path):
    window = MainWindow(state)
    slider = window.bottom_bar.slider
    slider.setValue(300)
    assert state.thumbnail_size == 300
    state.set_thumbnail_size(150)
    assert slider.value() == 150
    window.bottom_bar._key_actions["name"].trigger()
    window.bottom_bar._direction_actions[False].trigger()
    assert (state.sort_key, state.sort_descending) == ("name", False)
    state.set_sort("type", True)
    assert window.bottom_bar._key_actions["type"].isChecked()
    assert window.bottom_bar._direction_actions[True].isChecked()
    window.shutdown()


def test_scrollbar_does_not_switch_on_and_off(qapp, state, tmp_path):
    """Eight photos whose two rows only just fit used to show and hide the scrollbar forever (the grid
    flickered): the cells grew when it hid. Now the cells keep the scrollbar's room either way."""
    import time

    def spin(ms):  # processEvents, as wait_until does: a nested event loop would run other tests' deletions
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            qapp.processEvents()
            time.sleep(0.002)

    window, grid = open_grid(qapp, state, tmp_path, count=8)
    bar = grid.verticalScrollBar()
    changes = [0]
    bar.rangeChanged.connect(lambda *_: changes.__setitem__(0, changes[0] + 1))
    restless = []
    for height in range(700, 800, 4):  # at 1300 wide the old layout flickered across this whole range
        window.resize(1300, height)
        spin(40)
        changes[0] = 0
        spin(40)
        if changes[0] > 2:
            restless.append(height)
    assert restless == []
    window.shutdown()
