"""Full view (F): the photo alone in the window, with a bar that fades out when the mouse rests."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from conftest import wait_until
from test_single_view import open_single

CHROME = ("top_bar", "left_rail", "right_rail", "folder_panel", "edit_panel", "crop_panel", "remove_panel",
          "bottom_bar")


def press_f(window):
    QTest.keyClick(window, Qt.Key.Key_F)


def chrome_hidden(window) -> bool:
    return all(getattr(window, name).isHidden() for name in CHROME)


def test_f_in_single_view_hides_the_chrome_and_shows_the_bar(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    assert not window.top_bar.isHidden() and not window.bottom_bar.isHidden()
    press_f(window)
    assert state.full_view and chrome_hidden(window)
    assert window.content.breadcrumb.isHidden() and window.content.filmstrip.isHidden()
    assert not window.content.full_view_bar.isHidden() and not window.content.full_view_hint.isHidden()
    assert window.isFullScreen() is False
    window.shutdown()


def test_f_and_esc_leave_and_restore_the_layout(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")  # folder panel hidden by default in single view
    assert window.folder_panel.isHidden()
    for leave in (lambda: press_f(window), lambda: QTest.keyClick(window.content.photo_view, Qt.Key.Key_Escape)):
        press_f(window)
        assert state.full_view
        leave()
        assert not state.full_view and state.view_mode == "single"
        assert window.folder_panel.isHidden()  # stays hidden
        for name in ("top_bar", "left_rail", "right_rail", "bottom_bar", "edit_panel"):
            assert not getattr(window, name).isHidden(), name
        assert not window.content.breadcrumb.isHidden() and not window.content.filmstrip.isHidden()
        assert window.content.full_view_bar.isHidden()
    window.shutdown()


def test_open_folder_panel_comes_back(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    window.left_rail.button("folders").click()
    assert not window.folder_panel.isHidden()
    press_f(window)
    assert window.folder_panel.isHidden()
    press_f(window)
    assert not window.folder_panel.isHidden()
    window.shutdown()


def test_f_from_the_grid_opens_the_selected_photo_in_full_view(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    window.content.grid.setFocus()
    qapp.processEvents()
    press_f(window)  # nothing selected: nothing happens
    assert state.view_mode == "grid" and not state.full_view
    state.set_selection([folder / "IMG_2.jpg"])
    press_f(window)
    assert state.view_mode == "single" and state.full_view and state.current_photo == folder / "IMG_2.jpg"
    assert chrome_hidden(window)
    state.show_grid()
    assert not state.full_view and not window.top_bar.isHidden()
    window.shutdown()


def test_f_does_nothing_while_the_search_field_has_focus(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    field = window.top_bar.findChildren(QLineEdit)[0]
    field.setFocus()
    qapp.processEvents()
    assert QApplication.focusWidget() is field
    press_f(window)
    assert not state.full_view
    window.shutdown()


def test_leave_button_and_next_button(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    press_f(window)
    bar = window.content.full_view_bar
    bar.next_button.click()
    assert state.current_photo == folder / "IMG_2.jpg" and state.full_view
    bar.previous_button.click()
    bar.previous_button.click()
    bar.previous_button.click()
    assert state.current_photo == folder / "IMG_0.jpg"
    bar.leave_button.click()
    assert not state.full_view and bar.isHidden()
    window.shutdown()


def test_no_tool_can_be_opened_from_full_view(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    state.set_crop_mode(True)
    press_f(window)
    assert not state.crop_mode and window.crop_panel.isHidden() and window.right_rail.isHidden()
    state.set_crop_mode(True)  # even by code, opening a tool leaves full view
    assert not state.full_view and not window.crop_panel.isHidden()
    window.shutdown()


def test_bar_fades_out_when_idle_and_returns_on_mouse_move(qapp, state, tmp_path):
    window, folder = open_single(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    press_f(window)
    bar = window.content.full_view_bar
    bar._on_idle()
    wait_until(qapp, bar.isHidden)  # hidden completely, so it takes no clicks
    view = window.content.photo_view
    move = QMouseEvent(QEvent.Type.MouseMove, QPointF(50, 50), QPointF(50, 50), Qt.MouseButton.NoButton,
                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view, move)
    assert not bar.isHidden()
    wait_until(qapp, lambda: bar.opacity() == 1.0)
    window.shutdown()
