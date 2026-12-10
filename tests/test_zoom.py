"""Free zoom: the levels (core.zoom), the state's zoom model, the photo view and the zoom controls."""

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import wait_until
from fotothiki.core import zoom
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton


# ---- core.zoom ----------------------------------------------------------------------------------
def test_steps_go_to_the_next_level_either_way():
    assert zoom.step(0.52, up=True) == 0.67
    assert zoom.step(1.0, up=True) == 1.5
    assert zoom.step(1.0, up=False) == 0.67
    assert zoom.step(0.505, up=False) == 0.33  # 50 % is as good as where we are
    assert zoom.step(8.0, up=True) == 8.0
    assert zoom.step(0.25, up=False) == 0.25


def test_clamp_and_the_lowest_level():
    assert zoom.clamp(20, 0.5) == 8.0
    assert zoom.clamp(0.1, 0.5) == 0.25
    assert zoom.clamp(0.1, 0.15) == 0.15  # a big photo fits only below 25 %
    assert zoom.lowest(None) == 0.25


@pytest.mark.parametrize("fit", [0.12, 0.52, 2.0, None])
def test_slider_round_trip(fit):
    low, high = zoom.slider_range(fit)
    assert zoom.to_slider(low, fit, 1000) == 0 and zoom.to_slider(high, fit, 1000) == 1000
    for position in (0, 137, 500, 999, 1000):
        assert zoom.to_slider(zoom.from_slider(position, fit, 1000), fit, 1000) == position


def test_label_and_is_fit():
    assert zoom.label(1.2) == "120%" and zoom.label(0.333) == "33%"
    assert zoom.is_fit(0.5201, 0.52) and not zoom.is_fit(0.53, 0.52) and not zoom.is_fit(0.5, None)


# ---- AppState --------------------------------------------------------------------------------------
def single(state, tmp_path):
    folder = tmp_path / "s"
    folder.mkdir()
    Image.new("RGB", (40, 30)).save(folder / "a.jpg")
    state.open_photo(folder / "a.jpg")
    state.set_zoom_limits(0.52, 0.6)


def test_state_scale_is_clamped_and_fit_snaps(state, tmp_path):
    single(state, tmp_path)
    seen = []
    state.zoomModeChanged.connect(seen.append)
    state.set_zoom_scale(30)
    assert (state.zoom_mode, state.zoom_scale) == ("scale", 8.0)
    state.set_zoom_scale(0.5205)
    assert state.zoom_mode == "fit" and state.zoom_scale == 0.52
    state.set_zoom_mode("fill")
    assert state.zoom_scale == 0.6
    assert seen == ["scale", "fit", "fill"]
    with pytest.raises(ValueError):
        state.set_zoom_mode("huge")


def test_state_steps_and_toggle(state, tmp_path):
    single(state, tmp_path)
    state.zoom_in()
    assert state.zoom_scale == 0.67
    state.zoom_in()
    state.zoom_in()
    assert state.zoom_scale == 1.5
    for _ in range(9):
        state.zoom_out()
    assert state.zoom_scale == 0.25
    state.set_zoom_mode("fill")
    state.toggle_zoom()
    assert state.zoom_mode == "fit"
    state.toggle_zoom()
    assert state.zoom_mode == "fill"  # back to the last zoom used
    state.set_zoom_scale(2.0)
    state.toggle_zoom()
    state.toggle_zoom()
    assert state.zoom_scale == 2.0


def test_state_crop_tool_keeps_fit_and_a_new_photo_fits(state, tmp_path):
    single(state, tmp_path)
    state.set_zoom_scale(2.0)
    state.set_crop_mode(True)
    assert state.zoom_mode == "fit"
    state.zoom_in()
    state.set_zoom_mode("fill")
    assert state.zoom_mode == "fit"
    state.set_crop_mode(False)
    state.set_zoom_scale(2.0)
    Image.new("RGB", (40, 30)).save(tmp_path / "s" / "b.jpg")
    state.open_photo(tmp_path / "s" / "b.jpg")
    assert state.zoom_mode == "fit" and state.fit_scale is None


# ---- the photo view ----------------------------------------------------------------------------------
@pytest.fixture
def big(qapp, state, tmp_path):
    """A window showing a 3000 x 2000 photo, a gradient so every point differs."""
    folder = tmp_path / "photos"
    folder.mkdir()
    x = np.linspace(0, 255, 3000, dtype=np.float32)
    y = np.linspace(0, 255, 2000, dtype=np.float32)
    rgb = np.stack([np.broadcast_to(x, (2000, 3000)), np.broadcast_to(y[:, None], (2000, 3000)),
                    np.full((2000, 3000), 90, np.float32)], axis=2).astype(np.uint8)
    Image.fromarray(rgb).save(folder / "IMG_0.jpg", quality=90)
    Image.fromarray(rgb[::-1]).save(folder / "IMG_1.jpg", quality=90)
    window = MainWindow(state)
    window.session.persist = False
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    state.set_sort(key="name", descending=False)
    state.open_photo(folder / "IMG_0.jpg")
    view = window.content.photo_view
    wait_until(qapp, view.is_settled)
    yield window, view, folder
    window.shutdown()


def test_view_reports_fit_and_fill(qapp, state, big):
    window, view, _ = big
    dpr = view.devicePixelRatioF()
    assert state.fit_scale is not None and state.fit_scale < 1
    vw, vh = view.width() * dpr, view.height() * dpr
    assert state.zoom_scale == state.fit_scale
    state.set_zoom_mode("fill")
    wait_until(qapp, view.is_settled)
    rect = view._picture_rect()
    assert rect.left() <= 0.5 and rect.top() <= 0.5
    assert rect.right() >= view.width() - 0.5 and rect.bottom() >= view.height() - 0.5
    assert abs(state.zoom_scale - max(vw / 3000, vh / 2000)) < 1e-9


def test_view_renders_any_scale_pixel_for_pixel(qapp, state, big):
    window, view, _ = big
    state.set_zoom_scale(2.0)
    wait_until(qapp, view.is_settled)
    geometry = view._image_geometry
    assert geometry.mode == "region" and geometry.scale == 2.0
    x0, y0, x1, y1 = geometry.box
    assert view.last_image().width() == round((x1 - x0) * 2)
    rect = view._picture_rect()
    dpr = view.devicePixelRatioF()
    assert abs(rect.width() - 3000 * 2 / dpr) < 1e-6
    # the middle of the photo is in the middle of the view
    point = view.photo_point(QPointF(view.width() / 2, view.height() / 2))
    assert abs(point[0] - 1500) < 2 and abs(point[1] - 1000) < 2


def test_ctrl_wheel_zooms_around_the_pointer(qapp, state, big):
    window, view, _ = big
    state.set_zoom_scale(1.0)
    wait_until(qapp, view.is_settled)
    at = QPointF(view.width() * 0.3, view.height() * 0.7)
    before = view.photo_point(at)
    event = QWheelEvent(at, view.mapToGlobal(at), QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(view, event)
    assert state.zoom_mode == "scale" and abs(state.zoom_scale - 2 ** 0.25) < 1e-9
    after = view.photo_point(at)
    assert abs(after[0] - before[0]) < 1.5 and abs(after[1] - before[1]) < 1.5


def test_plain_wheel_moves_a_zoomed_photo(qapp, state, big):
    window, view, _ = big
    middle = QPointF(view.width() / 2, view.height() / 2)
    event = QWheelEvent(middle, view.mapToGlobal(middle), QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(view, event)  # fitted: nothing to move
    assert view.photo_point(middle) is not None and state.zoom_mode == "fit"
    state.set_zoom_scale(2.0)
    before = view.photo_point(middle)
    QApplication.sendEvent(view, event)
    after = view.photo_point(middle)
    assert after[1] > before[1] and abs(after[0] - before[0]) < 1e-6


def test_click_toggles_between_fit_and_the_last_zoom(qapp, state, big):
    window, view, _ = big
    state.set_zoom_scale(3.0)
    state.set_zoom_mode("fit")
    at = QPoint(round(view.width() * 0.25), round(view.height() * 0.25))
    before = view.photo_point(QPointF(at))
    QTest.mouseClick(view, LEFT, pos=at)
    assert state.zoom_scale == 3.0
    after = view.photo_point(QPointF(at))
    assert abs(after[0] - before[0]) < 2 and abs(after[1] - before[1]) < 2  # the clicked point stays put
    QTest.mouseClick(view, LEFT, pos=at)
    assert state.zoom_mode == "fit"


def test_drag_moves_by_the_scale(qapp, state, big):
    window, view, _ = big
    state.set_zoom_scale(2.0)
    middle = QPoint(view.width() // 2, view.height() // 2)
    before = view.photo_point(QPointF(middle))
    QTest.mousePress(view, LEFT, pos=middle)
    QTest.mouseMove(view, middle + QPoint(100, 0))
    QTest.mouseRelease(view, LEFT, pos=middle + QPoint(100, 0))
    after = view.photo_point(QPointF(middle))
    dpr = view.devicePixelRatioF()
    assert abs((before[0] - after[0]) - 100 * dpr / 2) < 1.5
    assert state.zoom_scale == 2.0  # a drag is not a click


def test_zoom_keys(qapp, state, big):
    window, view, _ = big
    fit = state.fit_scale
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
    assert state.zoom_scale == zoom.step(fit, up=True)
    QTest.keyClick(view, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(view, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
    assert state.zoom_scale < fit
    QTest.keyClick(view, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    assert state.zoom_mode == "fit"


def test_zoom_controls_follow_and_drive_the_state(qapp, state, big):
    window, view, _ = big
    controls = window.bottom_bar.zoom
    assert controls.fit_button.isChecked() and controls.level.text() == "Fit" and controls.slider.value() == 0
    controls.in_button.click()
    assert controls.level.text() == zoom.label(state.zoom_scale) and not controls.fit_button.isChecked()
    assert controls.slider.value() > 0
    controls.zoom_100_button.click()
    assert controls.zoom_100_button.isChecked() and controls.level.text() == "100%"
    controls.slider.setValue(1000)
    assert state.zoom_scale == 8.0
    controls.slider.setValue(0)
    assert state.zoom_mode == "fit"
    labels = [a.text().split("\t")[0] for a in controls.menu.actions() if not a.isSeparator()]
    assert labels == ["Fit", "Fill", "25%", "50%", "100%", "150%", "200%", "400%", "800%"]
    controls.menu.actions()[1].trigger()
    assert state.zoom_mode == "fill" and controls.fill_button.isChecked()
    state.set_crop_mode(True)
    assert not controls.slider.isEnabled() and not controls.in_button.isEnabled()
    assert controls.fit_button.isChecked()


def test_full_decode_only_when_the_zoom_needs_it(qapp, state, big, monkeypatch):
    window, view, folder = big
    entry = view._entries[folder / "IMG_0.jpg"]
    # a JPEG's first decode is already full size, so no zoom needs another one
    assert entry.full is entry.half
    state.set_zoom_scale(4.0)
    wait_until(qapp, view.is_settled)
    assert not entry.full_pending and view._image_geometry.kind == "full"
