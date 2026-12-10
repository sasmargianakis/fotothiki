"""The Remove tool in the big photo view, and its spots in exports and thumbnails."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import wait_until
from fotothiki.core import crop as C
from fotothiki.core import retouch as R
from fotothiki.core.crop import CropSettings
from fotothiki.core.develop import EditSettings
from fotothiki.core.export import FIT_CROP, ExportTarget, export_photo
from fotothiki.core.presets import original_preset
from fotothiki.core.retouch import Spot
from fotothiki.core.sidecar import load_edits
from fotothiki.core.thumbnails import render_thumbnail
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
SIZE = (400, 300)
BLOB = (0.75, 1 / 3)  # a dark mark at photo pixel (300, 100)
RIGHT_HALF = CropSettings(cx=0.75, cy=0.5, w=0.5, h=1.0, aspect=C.FREE)


def textured(path: Path, size: tuple[int, int] = SIZE, blob: bool = True) -> Path:
    """Grey with a fine texture and one dark mark."""
    w, h = size
    rng = np.random.default_rng(5)
    pixels = np.clip(rng.normal(150, 12, (h, w, 1)) + rng.normal(0, 3, (h, w, 3)), 0, 255).astype(np.uint8)
    if blob:
        yy, xx = np.mgrid[0:h, 0:w]
        pixels[(xx - BLOB[0] * w) ** 2 + (yy - BLOB[1] * h) ** 2 <= (w * 0.0175) ** 2] = 20
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, quality=95)
    return path


def two_tone(path: Path) -> Path:
    """Left half red, right half blue."""
    pixels = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    pixels[:, : SIZE[0] // 2] = (200, 30, 30)
    pixels[:, SIZE[0] // 2:] = (30, 30, 200)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, quality=95)
    return path


def open_remove(qapp, state, tmp_path, size: tuple[int, int] = SIZE):
    folder = tmp_path / "photos"
    photo = textured(folder / "IMG_0.jpg", size)
    textured(folder / "IMG_1.jpg", size, blob=False)
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    state.set_sort(key="name", descending=False)
    state.open_photo(photo)
    settled(qapp, window)
    window.right_rail.button("remove").click()
    wait_until(qapp, lambda: window.session.source is not None)
    settled(qapp, window)
    assert state.remove_mode and not window.remove_panel.isHidden()
    return window, photo


def settled(qapp, window):
    wait_until(qapp, window.content.photo_view.is_settled)


def pixels_of(image) -> np.ndarray:
    image = image.convertToFormat(image.Format.Format_RGB888)
    data = np.frombuffer(bytes(image.constBits()), np.uint8)[: image.sizeInBytes()]
    rows = data.reshape(image.height(), image.bytesPerLine())[:, : image.width() * 3]
    return rows.reshape(image.height(), image.width(), 3)


def patch(image, fx: float, fy: float, half: int = 2) -> float:
    """Mean brightness around the point at fractions (fx, fy) of the picture."""
    rgb = pixels_of(image)
    x, y = int(fx * rgb.shape[1]), int(fy * rgb.shape[0])
    return float(rgb[y - half: y + half + 1, x - half: x + half + 1].mean())


def at(view, fx: float, fy: float) -> QPoint:
    return view.widget_point(fx, fy).toPoint()


def drag(view, start: QPoint, *stops: QPoint) -> None:
    QTest.mousePress(view, LEFT, pos=start)
    for stop in stops:
        QTest.mouseMove(view, stop)
    QTest.mouseRelease(view, LEFT, pos=stops[-1])


# ---- painting ------------------------------------------------------------------------------------------
def test_painting_with_remove_fills_the_mark_and_saves_the_spot(qapp, state, tmp_path):
    window, photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    session.set_brush_tool(R.REMOVE)
    session.set_brush_size(60)
    assert patch(view.last_image(), *BLOB) < 60

    drag(view, at(view, 0.72, 0.30), at(view, 0.75, 0.33), at(view, 0.78, 0.36))
    assert len(session.spots) == 1 and session.selected_spot == 0
    spot = session.spots[0]
    assert spot.tool == R.REMOVE and spot.fill is not None and spot.source is None and spot.size == 60
    assert spot.points[0] == pytest.approx((0.72, 0.30), abs=0.01)
    assert spot.points[-1] == pytest.approx((0.78, 0.36), abs=0.01)
    settled(qapp, window)
    assert patch(view.last_image(), *BLOB) > 115  # the mark is gone from the picture
    assert state.zoom_mode == "fit"               # painting does not zoom

    session.flush()
    assert load_edits(photo).spots == session.spots  # saved next to the photo like the sliders
    with Image.open(photo) as original:
        assert np.asarray(original)[100, 300].mean() < 60  # and the photo itself is as it was
    window.shutdown()


def test_a_click_heals_a_round_spot_whose_source_and_place_can_be_dragged(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    assert session.brush_tool == R.HEAL
    session.set_brush_size(60)
    QTest.mouseClick(view, LEFT, pos=at(view, *BLOB))
    assert len(session.spots) == 1
    spot = session.spots[0]
    assert spot.tool == R.HEAL and len(spot.points) == 1 and spot.source is not None and spot.fill is None
    rect, source = view.spot_rect(0), view.spot_rect(0, source=True)
    assert rect.width() == pytest.approx(rect.height(), rel=0.02)
    assert (rect.center() - QPointF(at(view, *BLOB))).manhattanLength() < 3
    assert not rect.intersects(source)  # copied from beside it, not from itself
    settled(qapp, window)
    assert patch(view.last_image(), *BLOB) > 115
    scale = rect.width() / (2 * spot.radius * SIZE[0])  # screen px per photo px

    grip = source.center().toPoint()
    drag(view, grip, grip + QPoint(10, 5), grip + QPoint(20, 10))
    moved = session.spots[0]
    assert moved.points == spot.points
    assert moved.source[0] == pytest.approx(spot.source[0] + 20 / scale / SIZE[0], abs=1e-4)
    assert moved.source[1] == pytest.approx(spot.source[1] + 10 / scale / SIZE[1], abs=1e-4)

    grip = view.spot_rect(0).center().toPoint()
    drag(view, grip, grip + QPoint(-30, 0))
    again = session.spots[0]
    assert again.points[0][0] == pytest.approx(spot.points[0][0] - 30 / scale / SIZE[0], abs=1e-4)
    assert again.source == moved.source and len(session.spots) == 1  # the source travels along
    settled(qapp, window)
    assert patch(view.last_image(), *BLOB) < 60  # the spot was dragged off the mark: it shows again
    window.shutdown()


def test_clicks_select_a_spot_unless_the_outlines_are_hidden(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    QTest.mouseClick(view, LEFT, pos=at(view, 0.3, 0.6))
    QTest.mouseClick(view, LEFT, pos=at(view, 0.6, 0.6))
    assert len(session.spots) == 2 and session.selected_spot == 1
    QTest.mouseClick(view, LEFT, pos=at(view, 0.3, 0.6))  # on the first spot: selects it
    assert len(session.spots) == 2 and session.selected_spot == 0
    shown = pixels_of(view.grab().toImage())

    state.set_spot_outlines(False)
    qapp.processEvents()
    assert not np.array_equal(pixels_of(view.grab().toImage()), shown)  # the outlines are gone
    QTest.mouseClick(view, LEFT, pos=at(view, 0.3, 0.6))  # nothing to grab now: this paints
    assert len(session.spots) == 3
    QTest.mouseClick(view, LEFT, pos=QPoint(4, 4))  # beside the picture: nothing
    assert len(session.spots) == 3 and session.selected_spot is None
    window.shutdown()


def test_painting_lands_in_the_right_place_on_a_cropped_and_turned_picture(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    session.set_crop(RIGHT_HALF)
    session.rotate(1)
    session.flip()
    settled(qapp, window)
    for fx, fy in ((0.6, 0.2), (0.9, 0.8)):
        x, y = view.photo_point(view.widget_point(fx, fy))
        assert (x, y) == pytest.approx((fx * SIZE[0], fy * SIZE[1]), abs=1e-6)
    QTest.mouseClick(view, LEFT, pos=at(view, 0.8, 0.4))
    assert session.spots[0].points[0] == pytest.approx((0.8, 0.4), abs=0.01)
    QTest.mouseClick(view, LEFT, pos=view.widget_point(0.2, 0.5).toPoint())  # the half that is cropped away
    assert len(session.spots) == 1
    window.shutdown()


# ---- keys ------------------------------------------------------------------------------------------------
def test_brackets_resize_and_delete_removes_the_selected_spot(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    QTest.mouseClick(view, LEFT, pos=at(view, 0.3, 0.6))
    size = session.brush_size
    QTest.keyClick(view, Qt.Key.Key_BracketRight)
    assert session.brush_size == size + 5 and session.spots[0].size == size + 5
    assert int(window.remove_panel.size_slider.value()) == size + 5
    QTest.keyClick(view, Qt.Key.Key_BracketLeft)
    QTest.keyClick(view, Qt.Key.Key_BracketLeft)
    assert session.brush_size == size - 5 and session.spots[0].size == size - 5
    QTest.keyClick(view, Qt.Key.Key_Delete)
    assert session.spots == () and session.selected_spot is None
    QTest.keyClick(view, Qt.Key.Key_Delete)  # nothing selected: nothing happens
    assert state.remove_mode and state.current_photo is not None
    window.shutdown()


def test_escape_and_enter_close_the_remove_tool_first(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view = window.content.photo_view
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
        state.set_remove_mode(True)
        QTest.keyClick(view, key)
        assert not state.remove_mode and state.view_mode == "single" and window.remove_panel.isHidden()
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert state.view_mode == "grid"
    window.shutdown()


def test_the_tool_follows_to_the_next_photo_with_that_photos_spots(qapp, state, tmp_path):
    window, photo = open_remove(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    QTest.mouseClick(view, LEFT, pos=at(view, 0.3, 0.6))
    QTest.keyClick(view, Qt.Key.Key_Right)
    wait_until(qapp, lambda: session.source is not None)
    settled(qapp, window)
    assert state.remove_mode and state.current_photo != photo
    assert session.spots == () and session.selected_spot is None and view.spot_rect(0) is None
    QTest.keyClick(view, Qt.Key.Key_Left)
    settled(qapp, window)
    assert len(session.spots) == 1 and len(load_edits(photo).spots) == 1
    window.shutdown()


# ---- looking -----------------------------------------------------------------------------------------------
def test_visualize_spots_shows_black_and_white_only_inside_the_tool(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path)
    view = window.content.photo_view
    normal = pixels_of(view.last_image())
    state.set_visualize_spots(True)
    settled(qapp, window)
    marked = pixels_of(view.last_image())
    assert set(np.unique(marked)) <= {0, 255}
    x, y = int(BLOB[0] * marked.shape[1]), int(BLOB[1] * marked.shape[0])
    assert marked[y - 30: y + 30, x - 30: x + 30].max() == 255  # the mark's edge stands out
    assert not window.remove_panel.threshold_slider.isHidden()

    state.set_visualize_threshold(100)
    settled(qapp, window)
    assert pixels_of(view.last_image()).mean() > marked.mean()  # more sensitive: more white

    state.set_remove_mode(False)  # the switch stays on, but the picture is a photo again
    settled(qapp, window)
    assert state.visualize_spots and np.array_equal(pixels_of(view.last_image()), normal)
    window.shutdown()


def test_at_full_size_space_and_the_wheel_move_the_picture_and_a_drag_paints(qapp, state, tmp_path):
    window, _photo = open_remove(qapp, state, tmp_path, size=(2400, 1800))
    view, session = window.content.photo_view, window.session
    state.set_zoom_mode("100")
    settled(qapp, window)
    middle = view.rect().center()
    before = view.photo_point(QPointF(middle))

    QTest.keyPress(view, Qt.Key.Key_Space)
    drag(view, middle, middle + QPoint(-60, -30), middle + QPoint(-120, -60))
    QTest.keyRelease(view, Qt.Key.Key_Space)
    panned = view.photo_point(QPointF(middle))
    assert session.spots == ()
    assert (panned[0] - before[0], panned[1] - before[1]) == pytest.approx((120, 60), abs=1.5)

    wheel = QWheelEvent(QPointF(middle), QPointF(view.mapToGlobal(middle)), QPoint(0, 0), QPoint(0, -240),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(view, wheel)
    wheeled = view.photo_point(QPointF(middle))
    assert wheeled[1] > panned[1] + 50 and wheeled[0] == pytest.approx(panned[0], abs=1.5)

    QTest.mouseClick(view, LEFT, pos=middle)  # without Space a click paints, and does not zoom out
    assert (state.zoom_mode, state.zoom_scale) == ("scale", 1.0) and len(session.spots) == 1
    x, y = session.spots[0].points[0]
    assert (x * 2400, y * 1800) == pytest.approx(wheeled, abs=1.5)
    window.shutdown()


# ---- export and thumbnails -------------------------------------------------------------------------------
BLUE_ONTO_RED = Spot(tool=R.CLONE, points=((0.25, 0.5),), radius=0.075, feather=0.0, source=(0.5, 0.0))


def test_export_has_the_spots(tmp_path):
    photo = two_tone(tmp_path / "in" / "a.jpg")
    target = ExportTarget(photo, original_preset(), tmp_path / "out" / "a.jpg")
    export_photo(photo, EditSettings(spots=(BLUE_ONTO_RED,)), [target], "jpeg", 92, FIT_CROP)
    with Image.open(target.path) as img:
        rgb = np.asarray(img).astype(int)
    assert rgb.shape[:2] == (300, 400)
    assert rgb[150, 100, 2] > 150 and rgb[150, 100, 0] < 60   # a blue disc in the red half
    assert rgb[150, 40, 0] > 150 and rgb[60, 100, 0] > 150    # the rest of it is still red

    # spots belong to the photo, not to the cropped picture: the crop is cut afterwards
    red_onto_blue = Spot(tool=R.CLONE, points=((0.75, 0.5),), radius=0.075, feather=0.0, source=(-0.5, 0.0))
    target = ExportTarget(photo, original_preset(), tmp_path / "out" / "b.jpg")
    export_photo(photo, EditSettings(crop=RIGHT_HALF, spots=(red_onto_blue,)), [target], "jpeg", 92, FIT_CROP)
    with Image.open(target.path) as img:
        rgb = np.asarray(img).astype(int)
    assert rgb.shape[:2] == (300, 200)
    assert rgb[150, 100, 0] > 150 and rgb[150, 100, 2] < 60 and rgb[30, 100, 2] > 150


def test_thumbnails_have_the_spots(tmp_path):
    photo = two_tone(tmp_path / "a.jpg")
    plain = np.asarray(render_thumbnail(photo, EditSettings())).astype(int)
    thumb = np.asarray(render_thumbnail(photo, EditSettings(spots=(BLUE_ONTO_RED,)))).astype(int)
    assert plain[150, 100, 0] > 150 and thumb[150, 100, 2] > 150 and thumb[150, 100, 0] < 60
    assert thumb[150, 300, 2] > 150 and thumb[150, 40, 0] > 150
