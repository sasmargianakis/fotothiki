import numpy as np
import pytest
from PIL import Image

from fotothiki.core.crop import CropSettings
from fotothiki.core.decode import Source
from fotothiki.editing import EditSession
from fotothiki.ui.crop_panel import CropPanel, ratio_text


@pytest.mark.parametrize("w, h, text", [
    (4000, 6000, "2 : 3"), (6000, 4000, "3 : 2"), (4, 5, "4 : 5"), (800, 800, "1 : 1"), (1920, 1080, "16 : 9"),
    (9, 16, "9 : 16"), (1.91, 1, "1.91 : 1"), (1, 1.61, "1 : 1.61"), (1, 1.37, "8 : 11"), (0.8, 1.0004, "4 : 5"),
])
def test_ratio_text(w, h, text):
    assert ratio_text(w, h) == text


def make_session(tmp_path, size=(4000, 6000)):
    path = tmp_path / "p.jpg"
    Image.new("RGB", (8, 8)).save(path)
    session = EditSession(persist=False)
    session.set_photo(path)
    return session, path


def give_source(session, path, size=(4000, 6000)):
    linear = np.zeros((size[1] // 100, size[0] // 100, 3), dtype=np.uint16)
    session.set_source(path, Source(linear, False, size))


def test_disabled_until_a_source_arrives(qapp, tmp_path):
    session, path = make_session(tmp_path)
    panel = CropPanel(session)
    assert not panel._tools.isEnabled() and not panel.reset_button.isEnabled()
    assert panel.row("original").ratio_text() == ""
    give_source(session, path)
    assert panel._tools.isEnabled()
    assert panel.row("original").ratio_text() == "2 : 3"


def test_rows_and_buttons_drive_the_session(qapp, tmp_path):
    session, path = make_session(tmp_path)
    give_source(session, path)
    panel = CropPanel(session)
    assert panel.selected_aspect() == "original" and not panel.reset_button.isEnabled()
    panel.row("ig-portrait").clicked.emit("ig-portrait")
    assert session.crop.aspect == "ig-portrait"
    assert session.crop.w == pytest.approx(1.0) and session.crop.h == pytest.approx(0.8333, abs=1e-3)
    assert panel.selected_aspect() == "ig-portrait" and panel.row("ig-portrait").selected
    assert panel.reset_button.isEnabled()
    panel.rotate_right_button.click()
    assert session.crop.turns == 1
    panel.rotate_left_button.click()
    assert session.crop.turns == 0
    panel.flip_h_button.click()
    assert session.crop.flip is True
    panel.flip_v_button.click()
    assert session.crop.turns == 2  # a vertical flip is a mirror plus a half turn
    panel.reset_button.click()
    assert session.crop.is_default() and not panel.reset_button.isEnabled()
    assert panel.selected_aspect() == "original"


def test_slider_and_session_follow_each_other_without_echo(qapp, tmp_path):
    session, path = make_session(tmp_path)
    give_source(session, path)
    panel = CropPanel(session)
    panel.angle_slider.valueChanged.emit(25)
    assert session.crop.angle == pytest.approx(2.5)
    assert panel._angle_value.text() == "+2.5°"
    calls = []
    original = session.set_crop_angle
    session.set_crop_angle = lambda v: (calls.append(v), original(v))
    session.set_crop(CropSettings(angle=-10.0, aspect="free"))
    assert panel.angle_slider.value() == -100 and panel._angle_value.text() == "-10.0°"
    assert calls == []
    panel.reset_button.click()
    assert panel.angle_slider.value() == 0 and panel._angle_value.text() == "0.0°"


def test_lock_button_mirrors_the_session(qapp, tmp_path):
    session, path = make_session(tmp_path)
    give_source(session, path)
    panel = CropPanel(session)
    assert panel.lock_button.isChecked()  # Original keeps its shape
    panel.row("free").clicked.emit("free")
    assert not panel.lock_button.isChecked()
    panel.row("ig-square").clicked.emit("ig-square")
    assert panel.lock_button.isChecked()
    panel.lock_button.click()  # unchecking a platform shape makes it Free
    assert not panel.lock_button.isChecked() and session.crop.aspect == "free"
    assert panel.selected_aspect() == "free" and panel.row("free").ratio_text() == "any shape"
    panel.lock_button.click()
    assert session.crop_locked and panel.lock_button.isChecked()
    assert panel.row("free").ratio_text() != "any shape"


def test_original_row_follows_the_turns(qapp, tmp_path):
    session, path = make_session(tmp_path)
    give_source(session, path)
    panel = CropPanel(session)
    assert panel.row("original").ratio_text() == "2 : 3"
    panel.rotate_right_button.click()
    assert panel.row("original").ratio_text() == "3 : 2"


def test_swap_button(qapp, tmp_path):
    session, path = make_session(tmp_path)
    give_source(session, path)
    panel = CropPanel(session)
    panel.row("ig-portrait").clicked.emit("ig-portrait")
    panel.swap_button.click()
    assert session.crop.aspect == "free" and session.crop_locked and panel.lock_button.isChecked()
