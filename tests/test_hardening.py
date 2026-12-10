"""Interaction tests for phases 3 to 5: real mouse and keyboard events on the real widgets."""

import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication, QImage, QKeyEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import wait_until
from fotothiki.core import sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.ui import photo_grid
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
CTRL = Qt.KeyboardModifier.ControlModifier


def mean(img):
    ptr = img.constBits()
    data = bytes(ptr)[: img.sizeInBytes()]
    return sum(data[::97]) / len(data[::97])


def make_folder(tmp_path, count, size=(400, 300), color=(60, 60, 60), pattern=False):
    folder = tmp_path / "photos"
    folder.mkdir()
    for i in range(count):
        if pattern:
            w, h = size
            x = np.arange(w)[None, :].repeat(h, 0)
            y = np.arange(h)[:, None].repeat(w, 1)
            arr = np.stack([(x * 7) % 256, (y * 5) % 256, (x + y) % 256], axis=2).astype(np.uint8)
            Image.fromarray(arr).save(folder / f"IMG_{i:03d}.png")
        else:
            Image.new("RGB", size, color).save(folder / f"IMG_{i:03d}.jpg", quality=95)
    return folder


def open_window(qapp, state, folder, count):
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    window.activateWindow()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    state.set_sort(key="name", descending=False)
    wait_until(qapp, window.isActiveWindow)
    return window


def settled(qapp, window):
    wait_until(qapp, window.content.photo_view.is_settled)


def key_event(kind, key, text="", auto=False):
    return QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, text, auto)


def assert_shows_region(view, path, origin):
    """At 100% the widget shows the image pixel for pixel: compare it with the source's crop."""
    ox, oy = (int(v) for v in origin)
    grab = view.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)
    w, h = grab.width(), grab.height()
    shown = np.frombuffer(bytes(grab.constBits())[: grab.sizeInBytes()], np.uint8).reshape(h, grab.bytesPerLine())[:, : 3 * w]
    shown = shown.reshape(h, w, 3).astype(int)
    with Image.open(path) as image:
        source = np.asarray(image.convert("RGB"))[oy:oy + h, ox:ox + w].astype(int)
    assert source.shape == shown.shape
    assert np.abs(shown - source).mean() < 2.0


# ---- 1. panning at 100% ------------------------------------------------------------------
def test_pan_at_100_moves_clamps_and_rerenders(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 1, size=(2400, 1800), pattern=True)
    window = open_window(qapp, state, folder, 1)
    window.session.persist = False
    view = window.content.photo_view
    state.open_photo(folder / "IMG_000.png")
    state.set_zoom_mode("100")
    settled(qapp, window)
    dims = (2400, 1800)
    x0, y0, x1, y1 = view._visible_box(dims)
    assert (x1 - x0, y1 - y0) == (view.width(), view.height())
    first_render, first_grab = view.last_image().copy(), view.grab().toImage()
    assert_shows_region(view, folder / "IMG_000.png", (x0, y0))
    renders = view.render_count

    mid = QPoint(view.width() // 2, view.height() // 2)
    QTest.mousePress(view, LEFT, pos=mid)
    QTest.mouseMove(view, mid + QPoint(-120, -60))
    QTest.mouseMove(view, mid + QPoint(-200, -100))
    assert (state.zoom_mode, state.zoom_scale) == ("scale", 1.0)  # a drag is not a click
    QTest.mouseRelease(view, LEFT, pos=mid + QPoint(-200, -100))
    assert (state.zoom_mode, state.zoom_scale) == ("scale", 1.0)
    nx0, ny0, nx1, ny1 = view._visible_box(dims)
    assert (nx0 - x0, ny0 - y0) == (200, 100)  # dragging left/up reveals what is right/below
    assert view.grab().toImage() != first_grab  # what is on screen changed
    settled(qapp, window)
    assert_shows_region(view, folder / "IMG_000.png", (nx0, ny0))  # the right pixels, not just different ones

    # a long drag runs into the image's edge and stops there
    far = QPoint(10, 10)
    QTest.mousePress(view, LEFT, pos=QPoint(view.width() - 10, view.height() - 10))
    QTest.mouseMove(view, far)
    QTest.mouseRelease(view, LEFT, pos=far)
    QTest.mousePress(view, LEFT, pos=QPoint(view.width() - 10, view.height() - 10))
    QTest.mouseMove(view, far)
    QTest.mouseRelease(view, LEFT, pos=far)
    QTest.mousePress(view, LEFT, pos=QPoint(view.width() - 10, view.height() - 10))
    QTest.mouseMove(view, far)
    QTest.mouseRelease(view, LEFT, pos=far)
    fx0, fy0, fx1, fy1 = view._visible_box(dims)
    assert (fx1, fy1) == (2400, 1800) and fx0 == 2400 - view.width() and fy0 == 1800 - view.height()
    settled(qapp, window)
    assert view.render_count > renders and view.last_image() != first_render  # a new region was rendered
    corner = view.grab().toImage()
    assert corner != first_grab
    assert_shows_region(view, folder / "IMG_000.png", (fx0, fy0))

    # and the other way round
    for _ in range(4):
        QTest.mousePress(view, LEFT, pos=far)
        QTest.mouseMove(view, QPoint(view.width() - 10, view.height() - 10))
        QTest.mouseRelease(view, LEFT, pos=QPoint(view.width() - 10, view.height() - 10))
    assert view._visible_box(dims)[:2] == (0, 0)
    settled(qapp, window)
    assert view.grab().toImage() != corner
    assert_shows_region(view, folder / "IMG_000.png", (0, 0))
    window.shutdown()


# ---- 2. hold backslash for the unedited render --------------------------------------------------
def test_backslash_hold_shows_before_without_flicker(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 2)
    window = open_window(qapp, state, folder, 2)
    window.session.persist = False
    view = window.content.photo_view
    state.open_photo(folder / "IMG_000.jpg")
    settled(qapp, window)
    base = mean(view.last_image())
    window.session.update(exposure=1.0)
    settled(qapp, window)
    edited = mean(view.last_image())
    assert edited > base + 10
    changes = []
    state.showBeforeChanged.connect(changes.append)

    QTest.keyPress(view, Qt.Key.Key_Backslash)
    assert state.show_before
    settled(qapp, window)
    assert abs(mean(view.last_image()) - base) < 1
    for _ in range(6):  # the OS repeats the key while it is held
        QApplication.sendEvent(view, key_event(QEvent.Type.KeyRelease, Qt.Key.Key_Backslash, "\\", auto=True))
        QApplication.sendEvent(view, key_event(QEvent.Type.KeyPress, Qt.Key.Key_Backslash, "\\", auto=True))
        qapp.processEvents()
    assert state.show_before and changes == [True]
    QTest.keyRelease(view, Qt.Key.Key_Backslash)
    assert not state.show_before and changes == [True, False]
    settled(qapp, window)
    assert abs(mean(view.last_image()) - edited) < 1
    window.shutdown()


def test_backslash_works_with_a_slider_focused_but_not_in_the_search_field(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 1)
    window = open_window(qapp, state, folder, 1)
    window.session.persist = False
    state.open_photo(folder / "IMG_000.jpg")
    settled(qapp, window)
    slider = window.edit_panel.row("exposure").slider
    slider.setFocus()
    assert qapp.focusWidget() is slider
    QTest.keyPress(slider, Qt.Key.Key_Backslash)
    assert state.show_before
    QTest.keyRelease(slider, Qt.Key.Key_Backslash)
    assert not state.show_before

    search = window.top_bar._search
    search.setFocus()
    QTest.keyClick(search, Qt.Key.Key_Backslash)
    assert not state.show_before and search.text() == "\\"
    window.shutdown()


def test_losing_the_window_while_holding_backslash_releases_it(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 1)
    window = open_window(qapp, state, folder, 1)
    window.session.persist = False
    state.open_photo(folder / "IMG_000.jpg")
    QTest.keyPress(window.content.photo_view, Qt.Key.Key_Backslash)
    assert state.show_before
    QApplication.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
    assert not state.show_before
    window.shutdown()


# ---- 3. copy and paste at window level ------------------------------------------------------------------
def test_copy_paste_in_grid_view_onto_every_selected_photo(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 4)
    a, b, c, d = (folder / f"IMG_{i:03d}.jpg" for i in range(4))
    want = EditSettings(exposure=0.7, shadows=30)
    sidecar.save_edits(a, want)
    window = open_window(qapp, state, folder, 4)
    grid = window.content.grid
    grid.select_paths([a])
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_C, CTRL)
    assert window.session.can_paste()
    grid.select_paths([b, c])
    QTest.keyClick(grid, Qt.Key.Key_V, CTRL)
    assert sidecar.load_edits(b) == want and sidecar.load_edits(c) == want
    assert sidecar.load_edits(d) == EditSettings() and sidecar.load_edits(a) == want
    window.shutdown()


def test_copy_paste_in_single_view_onto_the_current_photo(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 3)
    a, b, c = (folder / f"IMG_{i:03d}.jpg" for i in range(3))
    window = open_window(qapp, state, folder, 3)
    state.open_photo(a)
    window.session.update(contrast=25, whites=-10)
    want = window.session.settings
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_C, CTRL)
    state.open_photo(b)
    assert window.session.settings == EditSettings()
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_V, CTRL)
    assert window.session.settings == want
    assert sidecar.load_edits(b) == want  # saved at once
    assert sidecar.load_edits(c) == EditSettings()
    window.shutdown()


def test_copy_paste_keys_belong_to_the_search_field_when_it_has_focus(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 3)
    a, b, c = (folder / f"IMG_{i:03d}.jpg" for i in range(3))
    sidecar.save_edits(a, EditSettings(exposure=1.0))
    window = open_window(qapp, state, folder, 3)
    grid = window.content.grid
    grid.select_paths([a])
    window.bottom_bar.copy_edits()  # something to paste
    grid.select_paths([b])
    search = window.top_bar._search
    search.setFocus()
    assert qapp.focusWidget() is search
    QTest.keyClicks(search, "IMG")
    search.selectAll()
    QTest.keyClick(search, Qt.Key.Key_C, CTRL)
    assert QGuiApplication.clipboard().text() == "IMG"
    search.clear()
    QTest.keyClick(search, Qt.Key.Key_V, CTRL)
    assert search.text() == "IMG"  # text pasted into the field ...
    assert sidecar.load_edits(b) == EditSettings()  # ... and no edit settings pasted onto the photo
    window.shutdown()


# ---- 4. filmstrip ------------------------------------------------------------------------------------------
def test_filmstrip_follows_the_current_photo_far_along(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 60, size=(120, 80))
    window = open_window(qapp, state, folder, 60)
    window.session.persist = False
    strip, view = window.content.filmstrip, window.content.photo_view
    state.open_photo(folder / "IMG_000.jpg")
    wait_until(qapp, lambda: strip.isVisible())
    assert strip.horizontalScrollBar().maximum() > 0

    def visible(i):
        return strip.viewport().rect().contains(strip.visualRect(strip.model().index(i)))

    for step in range(1, 46):
        QTest.keyClick(view, Qt.Key.Key_Right)
        assert state.current_photo == folder / f"IMG_{step:03d}.jpg"
        wait_until(qapp, lambda: visible(step), timeout=3)
    assert strip.horizontalScrollBar().value() > 0
    for step in range(44, 9, -1):
        QTest.keyClick(view, Qt.Key.Key_Left)
        wait_until(qapp, lambda: visible(step), timeout=3)
    window.shutdown()


def test_filmstrip_wheel_scrolls_horizontally(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 60, size=(120, 80))
    window = open_window(qapp, state, folder, 60)
    window.session.persist = False
    strip = window.content.filmstrip
    state.open_photo(folder / "IMG_000.jpg")
    wait_until(qapp, lambda: strip.isVisible() and strip.horizontalScrollBar().maximum() > 0)
    bar = strip.horizontalScrollBar()
    start = bar.value()

    def wheel(dx, dy):
        pos = QPointF(50, 40)
        event = QWheelEvent(pos, strip.viewport().mapToGlobal(pos), QPoint(0, 0), QPoint(dx, dy),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(strip.viewport(), event)

    wheel(0, -120)  # a notch of the usual mouse wheel: forward along the strip
    assert bar.value() == start + 120
    wheel(0, 120)
    assert bar.value() == start
    wheel(-240, 0)  # a sideways swipe
    assert bar.value() == start + 240
    assert state.view_mode == "single"
    window.shutdown()


# ---- 5. a thumbnail decoded while its edits change ---------------------------------------------------------
def test_edit_during_thumbnail_decode_ends_with_the_edited_thumbnail(qapp, state, tmp_path, monkeypatch):
    folder = make_folder(tmp_path, 3, size=(300, 200), color=(100, 100, 100))
    real = photo_grid.ensure_thumbnail
    started, gate = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        started.set()
        gate.wait(10)  # the settings were read before this call: they are stale once the gate opens
        return real(*args, **kwargs)

    monkeypatch.setattr(photo_grid, "ensure_thumbnail", slow)
    window = MainWindow(state)
    window.resize(1200, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: started.is_set())
    paths = [folder / f"IMG_{i:03d}.jpg" for i in range(3)]
    for p in paths:
        sidecar.save_edits(p, EditSettings(exposure=2.0))
        window.session.editsSaved.emit(p)  # what the edit session does after a save
    gate.set()
    grid = window.content.grid
    wait_until(qapp, lambda: all(grid.loader.pixmap(p) is not None and mean(grid.loader.pixmap(p).toImage()) > 160
                                 for p in paths))
    wait_until(qapp, grid.loader.idle)
    window.shutdown()


# ---- 6. the normal quit path ----------------------------------------------------------------------------------
def test_close_with_pending_decode_render_and_save_is_clean(qapp, state, tmp_path, capfd):
    folder = make_folder(tmp_path, 8, size=(2400, 1800), pattern=True)
    messages = []
    qInstallMessageHandler(lambda mode, ctx, msg: messages.append(msg))
    try:
        window = MainWindow(state)
        window.resize(1300, 800)
        window.show()
        state.open_folder(folder)
        wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 8)
        first = folder / "IMG_000.png"
        state.open_photo(first)
        state.set_zoom_mode("100")  # a full decode and a region render
        window.session.update(exposure=0.5, shadows=20)  # a save waiting out its debounce
        view = window.content.photo_view
        assert window.session._timer.isActive() or view._rendering or view._dirty
        window.close()
        assert sidecar.load_edits(first) == EditSettings(exposure=0.5, shadows=20)
        view_pools = (view._decode_pool, view._render_pool)
        assert all(pool.activeThreadCount() == 0 for pool in view_pools)
        assert window.content.grid.loader._pool.activeThreadCount() == 0
        assert window.content.catalog._pool.activeThreadCount() == 0
        deadline = time.monotonic() + 0.5  # let the queued signals of the stopped workers arrive
        while time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        window.shutdown()  # aboutToQuit calls it a second time
    finally:
        qInstallMessageHandler(None)
    assert messages == []
    assert capfd.readouterr().err == ""


# ---- 7. the Folders button reflects the panel -----------------------------------------------------------------------
def test_folders_button_matches_the_panel(qapp, state, tmp_path):
    folder = make_folder(tmp_path, 2)
    window = open_window(qapp, state, folder, 2)
    button = window.left_rail.button("folders")
    assert button.isChecked() and window.folder_panel.isVisibleTo(window)
    state.open_photo(folder / "IMG_000.jpg")
    assert window.folder_panel.isHidden() and not button.isChecked()  # hidden in single view: unchecked
    QTest.mouseClick(button, LEFT)
    assert window.folder_panel.isVisibleTo(window) and button.isChecked()
    QTest.mouseClick(button, LEFT)
    assert window.folder_panel.isHidden() and not button.isChecked()
    state.show_grid()
    assert window.folder_panel.isVisibleTo(window) and button.isChecked()  # the grid keeps its own setting
    QTest.mouseClick(button, LEFT)
    assert window.folder_panel.isHidden() and not button.isChecked()
    state.open_photo(folder / "IMG_001.jpg")
    assert window.folder_panel.isHidden() and not button.isChecked()
    state.show_grid()
    assert window.folder_panel.isHidden() and not button.isChecked()
    window.shutdown()


def test_key_filter_copes_with_a_view_the_garbage_collector_is_emptying(qapp, state, tmp_path, monkeypatch):
    """The view's application-wide key filter can be called after Python cleared the view but before Qt deleted
    it. It must then step aside, not raise from inside Qt's event delivery."""
    folder = make_folder(tmp_path, 1)
    window = open_window(qapp, state, folder, 1)
    view = window.content.photo_view
    state.open_photo(folder / "IMG_000.jpg")
    settled(qapp, window)
    press = key_event(QEvent.Type.KeyPress, Qt.Key.Key_Backslash, "\\")
    monkeypatch.delattr(view, "_closed")
    assert view.eventFilter(view, press) is False
    monkeypatch.undo()
    window.shutdown()
