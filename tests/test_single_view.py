from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton


def mean(img):
    ptr = img.constBits()
    data = bytes(ptr)[: img.sizeInBytes()]
    return sum(data[::97]) / len(data[::97])


def open_single(qapp, state, tmp_path, color=(60, 60, 60), count=4):
    folder = tmp_path / "photos"
    folder.mkdir()
    for i in range(count):
        Image.new("RGB", (400, 300), color).save(folder / f"IMG_{i}.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    state.set_sort(key="name", descending=False)
    return window, folder


def settled(qapp, window):
    wait_until(qapp, window.content.photo_view.is_settled)


def test_activate_enters_single_view(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    grid = window.content.grid
    grid.setCurrentIndex(grid.model().index(1))
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_Return)
    assert state.view_mode == "single" and state.current_photo == folder / "IMG_1.jpg"
    assert window.folder_panel.isHidden() and not window.edit_panel.isHidden()
    assert window.content.breadcrumb.text().endswith("IMG_1.jpg")
    assert state.selection == [folder / "IMG_1.jpg"]
    window.shutdown()


def test_keys_navigate_and_escape_returns(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    view = window.content.photo_view
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert state.current_photo == folder / "IMG_2.jpg"
    QTest.keyClick(view, Qt.Key.Key_Left)
    QTest.keyClick(view, Qt.Key.Key_Left)
    assert state.current_photo == folder / "IMG_0.jpg"
    QTest.keyClick(view, Qt.Key.Key_Left)
    assert state.current_photo == folder / "IMG_0.jpg"
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert state.view_mode == "grid" and state.selection == [folder / "IMG_0.jpg"]
    assert not window.folder_panel.isHidden() and window.edit_panel.isHidden()
    window.shutdown()


def test_slider_reset_auto_before(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    window.session.persist = False
    state.open_photo(folder / "IMG_0.jpg")
    view, panel = window.content.photo_view, window.edit_panel
    settled(qapp, window)
    base = mean(view.last_image())
    panel.row("exposure").slider.setValue(100)
    assert window.session.settings.exposure == 1.0
    settled(qapp, window)
    bright = mean(view.last_image())
    assert bright > base + 10
    state.set_show_before(True)
    settled(qapp, window)
    assert abs(mean(view.last_image()) - base) < 1
    state.set_show_before(False)
    settled(qapp, window)
    assert panel.reset_button.isEnabled()
    panel.reset_button.click()
    settled(qapp, window)
    assert abs(mean(view.last_image()) - base) < 1 and not panel.reset_button.isEnabled()
    assert panel.row("exposure").value.text() == "0.00"
    wait_until(qapp, lambda: panel.auto_button.isEnabled())
    panel.auto_button.click()
    assert window.session.settings.exposure > 0
    window.shutdown()


def test_zoom_round_trip(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    window.session.persist = False
    state.open_photo(folder / "IMG_0.jpg")
    view = window.content.photo_view
    settled(qapp, window)
    fit_size = view.last_image().size()
    QTest.mouseClick(view, LEFT, pos=QPoint(view.width() // 2, view.height() // 2))
    assert (state.zoom_mode, state.zoom_scale) == ("scale", 1.0)
    settled(qapp, window)
    assert view.last_image().width() <= 400 + 2 * 256
    QTest.mouseClick(view, LEFT, pos=QPoint(view.width() // 2, view.height() // 2))
    assert state.zoom_mode == "fit"
    settled(qapp, window)
    assert view.last_image().size() == fit_size
    window.shutdown()


def test_unreadable_photo_shows_message(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    (folder / "IMG_3.jpg").write_bytes(b"nope")
    state.open_photo(folder / "IMG_3.jpg")
    view = window.content.photo_view
    wait_until(qapp, lambda: view.error_text() is not None)
    assert view.error_text() == "Can't open IMG_3.jpg"
    window.shutdown()


def test_saved_edit_updates_grid_thumbnail(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    grid = window.content.grid
    p = folder / "IMG_0.jpg"
    wait_until(qapp, grid.visible_thumbnails_ready)
    before = mean(grid.loader.pixmap(p).toImage())
    state.open_photo(p)
    window.session.update(exposure=2.0)
    window.session.flush()
    wait_until(qapp, lambda: mean(grid.loader.pixmap(p).toImage()) > before + 10)
    window.shutdown()
