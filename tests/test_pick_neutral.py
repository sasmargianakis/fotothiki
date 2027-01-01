"""Pick a neutral: from the Edit panel's button to the click on the photo, and what every output then shows."""

from __future__ import annotations

import numpy as np
import pytest
from dng_support import write_linear_dng
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core import crop as C
from fotothiki.core.crop import CropSettings
from fotothiki.core.develop import EditSettings
from fotothiki.core.export import FIT_CROP, ExportTarget, export_photo
from fotothiki.core.lens import LensSettings
from lens_support import profile
from fotothiki.core.presets import original_preset
from fotothiki.core.sidecar import load_edits, save_edits
from fotothiki.core.thumbnails import render_thumbnail
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.photo_view import PICK_TEXT

LEFT = Qt.MouseButton.LeftButton
SIZE = (480, 320)
PATCH = (0.70, 0.35)              # the middle of a grey card, in the decoded photo
CARD = (142, 130, 114)            # as the camera saw it, under a slightly warm lamp
TILTED = CropSettings(cx=0.56, cy=0.5, w=0.7, h=0.7, angle=8.0, turns=1, flip=True, aspect=C.FREE)


def card_photo(path, card=CARD):
    """A saturated ground, a black and a white band, and a grey card around ``PATCH``."""
    w, h = SIZE
    pixels = np.empty((h, w, 3), np.uint8)
    pixels[:] = (40, 90, 170)
    pixels[: h // 10] = 0
    pixels[-h // 10:] = 255
    x, y = int(PATCH[0] * w), int(PATCH[1] * h)
    pixels[y - 28: y + 28, x - 28: x + 28] = card
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".dng":
        linear = np.where(pixels / 255 <= 0.04045, pixels / 255 / 12.92, ((pixels / 255 + 0.055) / 1.055) ** 2.4)
        write_linear_dng(path, (linear * 65535).astype(np.uint16))
    else:
        Image.fromarray(pixels).save(path, quality=98, subsampling=0)
    return path


@pytest.fixture
def opened(qapp, state, tmp_path):
    windows = []

    def open_photo(name="card.jpg", edits=None, card=CARD):
        photo = card_photo(tmp_path / "photos" / name, card)
        if edits is not None:
            save_edits(photo, edits)
        window = MainWindow(state)
        windows.append(window)
        window.resize(1300, 800)
        window.show()
        state.open_folder(photo.parent)
        wait_until(qapp, lambda: not window.content.catalog.loading)
        state.set_edit_panel_open(True)
        state.open_photo(photo)
        wait_until(qapp, lambda: window.session.source is not None and window.content.photo_view.is_settled())
        return window, window.content.photo_view, photo

    yield open_photo
    for window in windows:
        window.close()


def card_at(view) -> QPoint:
    return view.widget_point(*PATCH).toPoint()


def shown(view, point: QPoint) -> np.ndarray:
    colour = view.grab().toImage().pixelColor(point * view.devicePixelRatioF())
    return np.array([colour.red(), colour.green(), colour.blue()])


@pytest.mark.parametrize("name", ["card.jpg", "card.dng"])
@pytest.mark.parametrize("edits", [None, EditSettings(crop=TILTED), EditSettings(lens=LensSettings(on=True), crop=TILTED),
                                   EditSettings(lens=LensSettings(profile=profile()), crop=TILTED),
                                   EditSettings(exposure=0.4, contrast=25, shadows=20)],
                         ids=["plain", "cropped-turned-flipped", "lens", "lens-profile", "tone"])
def test_a_click_on_the_card_makes_it_grey_everywhere(qapp, state, opened, tmp_path, name, edits):
    window, view, photo = opened(name, edits)
    at = card_at(view)
    assert np.ptp(shown(view, at)) > 20
    window.edit_panel.pick_button.click()
    assert window.session.picking
    QTest.mouseClick(view, LEFT, pos=at)
    assert not window.session.picking and not window.edit_panel.pick_button.isChecked()
    assert state.zoom_mode == "fit"  # the click did not zoom
    grade = window.session.settings.grade
    assert -100 < grade.temp < 0 and abs(grade.tint) < 100
    wait_until(qapp, view.is_settled)
    on_screen = shown(view, at)
    assert np.ptp(on_screen) <= 2, on_screen
    window.session.flush()
    saved = load_edits(photo)
    assert saved == window.session.settings
    # the thumbnail and the export show the same grey
    rect = view._picture_rect()
    fx, fy = (at.x() - rect.x()) / rect.width(), (at.y() - rect.y()) / rect.height()
    target = ExportTarget(photo, original_preset(), tmp_path / "out" / "card.jpg")
    export_photo(photo, saved, [target], "jpeg", 98, FIT_CROP)
    for image in (render_thumbnail(photo, saved), Image.open(target.path)):
        pixel = np.asarray(image)[int(fy * image.height), int(fx * image.width)].astype(int)
        assert np.ptp(pixel) <= 2 and np.abs(pixel - on_screen).max() <= 2


def test_dark_and_bright_spots_are_refused_and_cancel_changes_nothing(qapp, state, opened):
    window, view, _photo = opened()
    window.edit_panel.pick_button.click()
    bar = view._pick_bar
    assert bar.isVisible() and bar.message.text() == PICK_TEXT
    for fy, why in ((0.04, "dark"), (0.97, "bright")):
        QTest.mouseClick(view, LEFT, pos=view.widget_point(0.2, fy).toPoint())
        assert window.session.picking and why in bar.message.text()
    QTest.mouseClick(view, LEFT, pos=QPoint(2, 2))  # beside the picture
    QTest.mouseClick(bar, LEFT, pos=QPoint(4, 4))   # on the bar, beside Cancel
    assert window.session.picking and window.session.settings == EditSettings()
    QTest.mouseClick(bar.cancel_button, LEFT)
    assert not window.session.picking and not bar.isVisible()
    window.edit_panel.pick_button.click()
    assert bar.message.text() == PICK_TEXT
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert not window.session.picking and state.view_mode == "single"
    assert window.session.settings == EditSettings()


def test_the_circle_follows_the_pointer_and_leaving_the_panel_ends_picking(qapp, state, opened):
    window, view, _photo = opened()
    at = card_at(view)
    before = view.grab().toImage()
    window.edit_panel.pick_button.click()
    QTest.mouseMove(view, at)
    assert view.cursor().shape() == Qt.CursorShape.BlankCursor
    assert view.grab().toImage() != before
    QTest.mouseMove(view, QPoint(2, 2))
    assert view.cursor().shape() != Qt.CursorShape.BlankCursor
    window.right_rail.button("crop").click()
    assert state.crop_mode and not window.session.picking and not view._pick_bar.isVisible()


def test_a_lamp_on_a_daylight_photo_is_within_reach(qapp, state, opened):
    window, view, photo = opened("card.dng", card=(158, 115, 68))
    window.edit_panel.pick_button.click()
    at = card_at(view)
    QTest.mouseClick(view, LEFT, pos=at)
    wait_until(qapp, view.is_settled)
    temp = window.session.settings.grade.temp
    assert -300 < temp < -200 and window.edit_panel.row("temp").slider.value() == temp
    assert np.ptp(shown(view, at)) <= 2
    window.session.flush()
    assert load_edits(photo).grade.temp == temp


def test_picking_when_zoomed_in(qapp, state, opened):
    window, view, _photo = opened("card.dng")
    view.zoom_at(view.widget_point(*PATCH), 3.0)
    wait_until(qapp, view.is_settled)
    window.edit_panel.pick_button.click()
    at = card_at(view)
    QTest.mouseClick(view, LEFT, pos=at)
    wait_until(qapp, view.is_settled)
    assert np.ptp(shown(view, at)) <= 2 and window.session.settings.grade.temp < 0
