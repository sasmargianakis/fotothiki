"""The crop in the big photo view, in exports and in thumbnails."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core import crop as C
from fotothiki.core.crop import CropSettings
from fotothiki.core.develop import EditSettings
from fotothiki.core.export import FIT_CROP, ExportTarget, export_photo
from fotothiki.core.presets import Preset, original_preset
from fotothiki.core.sidecar import load_edits
from fotothiki.core.thumbnails import render_thumbnail
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton
SIZE = (400, 300)
RIGHT_HALF = CropSettings(cx=0.75, cy=0.5, w=0.5, h=1.0, aspect=C.FREE)


def two_tone(path: Path) -> Path:
    """Left half red, right half blue."""
    pixels = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    pixels[:, : SIZE[0] // 2] = (200, 30, 30)
    pixels[:, SIZE[0] // 2:] = (30, 30, 200)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, quality=95)
    return path


def open_photo(qapp, state, tmp_path):
    folder = tmp_path / "photos"
    photo = two_tone(folder / "IMG_0.jpg")
    two_tone(folder / "IMG_1.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    state.set_sort(key="name", descending=False)
    state.open_photo(photo)
    settled(qapp, window)
    return window, photo


def settled(qapp, window):
    wait_until(qapp, window.content.photo_view.is_settled)


def colours(image) -> np.ndarray:
    """Mean (r, g, b) of a QImage."""
    image = image.convertToFormat(image.Format.Format_RGB888)
    data = np.frombuffer(bytes(image.constBits()), np.uint8)[: image.sizeInBytes()]
    rows = data.reshape(image.height(), image.bytesPerLine())[:, : image.width() * 3]
    return rows.reshape(image.height(), image.width(), 3).reshape(-1, 3).mean(0)


# ---- what is shown -----------------------------------------------------------------------------------
def test_the_view_shows_the_cropped_picture(qapp, state, tmp_path):
    window, _photo = open_photo(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    whole = view.last_image()
    assert whole.width() / whole.height() == pytest.approx(4 / 3, rel=0.02)
    r, _g, b = colours(whole)
    assert abs(r - b) < 25  # half red, half blue

    session.set_crop(RIGHT_HALF)
    settled(qapp, window)
    cropped = view.last_image()
    assert cropped.width() / cropped.height() == pytest.approx(2 / 3, rel=0.02)
    r, _g, b = colours(cropped)
    assert b > 150 and r < 60  # only the blue half is left

    session.rotate(1)
    settled(qapp, window)
    turned = view.last_image()
    assert turned.width() / turned.height() == pytest.approx(3 / 2, rel=0.02)
    assert colours(turned)[2] > 150

    state.set_zoom_mode("100")  # a cropped picture can be looked at 1:1 too
    settled(qapp, window)
    assert (view.last_image().width(), view.last_image().height()) == (300, 200)
    window.shutdown()


def test_the_crop_tool_shows_the_whole_photo_with_the_frame(qapp, state, tmp_path):
    window, _photo = open_photo(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    session.set_crop(RIGHT_HALF)
    settled(qapp, window)
    assert view.crop_frame_rect() is None

    window.right_rail.button("crop").click()
    settled(qapp, window)
    assert state.crop_mode and not window.crop_panel.isHidden()
    r, _g, b = colours(view.last_image())
    assert abs(r - b) < 25  # the whole photo again, both halves
    frame = view.crop_frame_rect()
    assert frame.width() / frame.height() == pytest.approx(2 / 3, rel=0.02)
    assert frame.center().x() > view.width() / 2  # over the right half
    shot = view.grab().toImage()
    inside = shot.pixelColor(int(frame.center().x()) + 20, int(frame.center().y()) + 20)
    outside = shot.pixelColor(int(frame.left()) - 40, int(frame.center().y()) + 20)
    assert inside.blue() > 150 and outside.red() < 110 and outside.red() > outside.blue()  # shaded red
    window.shutdown()


# ---- dragging ------------------------------------------------------------------------------------------
def test_dragging_the_frame_changes_the_crop_without_rendering_again(qapp, state, tmp_path):
    window, photo = open_photo(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    state.set_crop_mode(True)
    settled(qapp, window)
    session.set_crop_aspect(C.FREE)
    renders = view.render_count
    frame = view.crop_frame_rect()
    scale = frame.width() / SIZE[0]  # screen px per photo px

    corner = QPoint(round(frame.right()), round(frame.bottom()))
    QTest.mousePress(view, LEFT, pos=corner)
    QTest.mouseMove(view, corner - QPoint(round(100 * scale), round(60 * scale)))
    QTest.mouseRelease(view, LEFT, pos=corner - QPoint(round(100 * scale), round(60 * scale)))
    assert C.rect_px(session.crop, SIZE) == pytest.approx((150, 120, 300, 240), abs=2)

    frame = view.crop_frame_rect()
    middle = frame.center().toPoint()
    QTest.mousePress(view, LEFT, pos=middle)
    QTest.mouseMove(view, middle + QPoint(round(40 * scale), 0))
    QTest.mouseRelease(view, LEFT, pos=middle + QPoint(round(40 * scale), 0))
    assert C.rect_px(session.crop, SIZE) == pytest.approx((190, 120, 300, 240), abs=2)

    QTest.mousePress(view, LEFT, pos=QPoint(5, 5))  # outside the frame: nothing to grab
    QTest.mouseMove(view, QPoint(80, 80))
    QTest.mouseRelease(view, LEFT, pos=QPoint(80, 80))
    assert C.rect_px(session.crop, SIZE) == pytest.approx((190, 120, 300, 240), abs=2)
    assert state.zoom_mode == "fit"  # a click does not zoom while cropping

    session.set_crop_angle(6.0)  # straightening only tilts what is already rendered
    qapp.processEvents()
    assert view.is_settled() and view.render_count == renders

    session.flush()
    assert load_edits(photo).crop == session.crop  # saved next to the photo like the sliders
    window.shutdown()


def test_a_locked_shape_is_kept_while_dragging(qapp, state, tmp_path):
    window, _photo = open_photo(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    state.set_crop_mode(True)
    settled(qapp, window)
    session.set_crop_aspect("ig-square")
    frame = view.crop_frame_rect()
    corner = QPoint(round(frame.left()), round(frame.top()))
    QTest.mousePress(view, LEFT, pos=corner)
    QTest.mouseMove(view, corner + QPoint(90, 20))
    QTest.mouseRelease(view, LEFT, pos=corner + QPoint(90, 20))
    _, _, w_px, h_px = C.rect_px(session.crop, SIZE)
    assert w_px == pytest.approx(h_px, abs=0.5) and w_px < 290
    assert session.crop.aspect == "ig-square"
    window.shutdown()


# ---- keys ------------------------------------------------------------------------------------------------
def test_escape_and_enter_close_the_crop_tool_first(qapp, state, tmp_path):
    window, _photo = open_photo(qapp, state, tmp_path)
    view = window.content.photo_view
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
        state.set_crop_mode(True)
        QTest.keyClick(view, key)
        assert not state.crop_mode and state.view_mode == "single"
    QTest.keyClick(view, Qt.Key.Key_Return)  # nothing to close: Enter does nothing here
    assert state.view_mode == "single"
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert state.view_mode == "grid"
    window.shutdown()


def test_the_crop_tool_follows_to_the_next_photo(qapp, state, tmp_path):
    window, photo = open_photo(qapp, state, tmp_path)
    view, session = window.content.photo_view, window.session
    state.set_crop_mode(True)
    session.set_crop(RIGHT_HALF)
    QTest.keyClick(view, Qt.Key.Key_Right)
    settled(qapp, window)
    assert state.crop_mode and state.current_photo != photo
    assert session.crop == CropSettings()  # each photo has its own crop
    frame = view.crop_frame_rect()
    assert frame.width() / frame.height() == pytest.approx(4 / 3, rel=0.02)
    window.shutdown()


# ---- export and thumbnails -----------------------------------------------------------------------------------
def test_export_cuts_to_the_crop_before_sizing(tmp_path):
    photo = two_tone(tmp_path / "in" / "a.jpg")
    settings = EditSettings(crop=RIGHT_HALF)
    square = Preset("sq", "", "sq", "exact", width=100, height=100)
    targets = [ExportTarget(photo, original_preset(), tmp_path / "out" / "original.jpg"),
               ExportTarget(photo, square, tmp_path / "out" / "square.jpg")]
    export_photo(photo, settings, targets, "jpeg", 92, FIT_CROP)
    with Image.open(targets[0].path) as img:
        assert img.size == (200, 300)
        r, _g, b = np.asarray(img).reshape(-1, 3).mean(0)
        assert b > 150 and r < 60
    with Image.open(targets[1].path) as img:
        assert img.size == (100, 100)
        assert np.asarray(img).reshape(-1, 3).mean(0)[2] > 150  # the square comes from the cropped picture

    turned = replace(settings, crop=C.turned(RIGHT_HALF, 1, SIZE))
    target = ExportTarget(photo, original_preset(), tmp_path / "out" / "turned.jpg")
    export_photo(photo, turned, [target], "jpeg", 92, FIT_CROP)
    with Image.open(target.path) as img:
        assert img.size == (300, 200)


def test_an_instagram_crop_exports_at_the_instagram_size_untrimmed(tmp_path):
    photo = tmp_path / "in" / "p.jpg"
    photo.parent.mkdir(parents=True)
    ramp = np.zeros((600, 400, 3), np.uint8)
    ramp[..., 1] = np.linspace(0, 255, 600, dtype=np.uint8)[:, None]  # green says which row
    Image.fromarray(ramp).save(photo, quality=95)
    crop = replace(C.with_aspect(CropSettings(), "ig-portrait", (400, 600)), cy=0.4)
    crop = C.constrain(crop, (400, 600))  # 500 of the 600 rows, moved up from the centre
    portrait = Preset("ig", "", "ig", "exact", width=1080, height=1350)
    target = ExportTarget(photo, portrait, tmp_path / "out" / "ig.jpg")
    export_photo(photo, EditSettings(crop=crop), [target], "jpeg", 92, FIT_CROP)
    with Image.open(target.path) as img:
        assert img.size == (1080, 1350)
        green = np.asarray(img)[..., 1].astype(float)
    _, cy, _, h_px = C.rect_px(crop, (400, 600))
    top, bottom = (cy - h_px / 2) / 600 * 255, (cy + h_px / 2) / 600 * 255
    assert green[:8].mean() == pytest.approx(top, abs=6)  # the very rows that were chosen, top to bottom
    assert green[-8:].mean() == pytest.approx(bottom, abs=6)


def test_thumbnails_show_the_crop(tmp_path):
    photo = two_tone(tmp_path / "a.jpg")
    plain = render_thumbnail(photo, EditSettings())
    assert plain.size == SIZE
    thumb = render_thumbnail(photo, EditSettings(crop=RIGHT_HALF))
    assert thumb.size == (200, 300)
    r, _g, b = np.asarray(thumb).reshape(-1, 3).mean(0)
    assert b > 150 and r < 60
