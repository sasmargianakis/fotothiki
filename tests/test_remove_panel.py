import numpy as np
import pytest
from PIL import Image

from fotothiki.core import retouch
from fotothiki.core.decode import load_source
from fotothiki.editing import EditSession
from fotothiki.ui.remove_panel import ABOUT, RemovePanel


def make_session(tmp_path, with_source=True):
    path = tmp_path / "p.jpg"
    noise = np.random.default_rng(1).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    Image.fromarray(noise).save(path, quality=95)
    session = EditSession(persist=False)
    session.set_photo(path)
    if with_source:
        session.set_source(path, load_source(path))
    return session


@pytest.fixture
def parts(qapp, state, tmp_path):
    session = make_session(tmp_path)
    session.set_brush_tool(retouch.REMOVE)  # the session starts with Heal
    return RemovePanel(state, session), session, state


def test_starts_on_the_sessions_tool(qapp, state, tmp_path):
    session = make_session(tmp_path)
    panel = RemovePanel(state, session)
    assert session.brush_tool == retouch.HEAL and panel.tool_control.currentIndex() == 1


def test_disabled_without_a_photo(qapp, state):
    panel = RemovePanel(state, EditSession(persist=False))
    assert not panel._tools.isEnabled() and not panel.reset_button.isEnabled()


def test_disabled_until_the_source_arrives(qapp, state, tmp_path):
    session = make_session(tmp_path, with_source=False)
    panel = RemovePanel(state, session)
    assert not panel._tools.isEnabled()
    session.set_source(session.photo, load_source(session.photo))
    assert panel._tools.isEnabled()


def test_tool_control_drives_the_session_and_back(parts):
    panel, session, _ = parts
    assert panel.tool_control.currentIndex() == 0 and session.brush_tool == retouch.REMOVE
    panel.tool_control.setCurrentIndex(1)
    assert session.brush_tool == retouch.HEAL
    assert panel.about_label.text() == ABOUT[retouch.HEAL]
    panel.tool_control.setCurrentIndex(2)
    assert session.brush_tool == retouch.CLONE
    session.set_brush_tool(retouch.REMOVE)
    assert panel.tool_control.currentIndex() == 0
    assert panel.about_label.text() == ABOUT[retouch.REMOVE]


def test_feather_row_is_hidden_for_remove(parts):
    panel, session, _ = parts
    assert panel._feather_row.isHidden()
    session.set_brush_tool(retouch.HEAL)
    assert not panel._feather_row.isHidden()
    session.set_brush_tool(retouch.REMOVE)
    assert panel._feather_row.isHidden()


def test_size_and_feather_sliders_both_ways(parts):
    panel, session, _ = parts
    panel.size_slider.setValue(55)
    assert session.brush_size == 55
    session.set_brush_size(20)
    assert panel.size_slider.value() == 20 and panel._size_row.value_label.text() == "20"
    panel.feather_slider.setValue(70)
    assert session.brush_feather == 70
    session.set_brush_feather(10)
    assert panel.feather_slider.value() == 10


def test_switches_and_threshold_both_ways(parts):
    panel, _, state = parts
    assert panel.outlines_switch.isChecked() and not panel.visualize_switch.isChecked()
    panel.outlines_switch.setChecked(False)
    assert not state.spot_outlines
    state.set_spot_outlines(True)
    assert panel.outlines_switch.isChecked()
    assert panel._threshold_row.isHidden()
    panel.visualize_switch.setChecked(True)
    assert state.visualize_spots and not panel._threshold_row.isHidden()
    panel.threshold_slider.setValue(75)
    assert state.visualize_threshold == 75
    state.set_visualize_threshold(30)
    assert panel.threshold_slider.value() == 30
    state.set_visualize_spots(False)
    assert not panel.visualize_switch.isChecked() and panel._threshold_row.isHidden()


def test_selected_spot_row_and_counts(parts):
    panel, session, _ = parts
    assert panel.count_label.text() == "No spots on this photo"
    assert not panel.delete_button.isEnabled() and not panel.reset_button.isEnabled()
    session.add_spot([(0.5, 0.5)])
    assert session.selected_spot == 0
    assert panel.count_label.text() == "1 spot on this photo"
    assert panel.delete_button.isEnabled() and not panel.refill_button.isHidden()
    session.set_brush_tool(retouch.HEAL)
    session.add_spot([(0.2, 0.3)])
    assert panel.count_label.text() == "2 spots on this photo"
    assert session.spots[session.selected_spot].tool == retouch.HEAL
    assert panel.refill_button.isHidden() and panel.delete_button.isEnabled()
    session.select_spot(None)
    assert not panel.delete_button.isEnabled()


def test_delete_and_reset(parts):
    panel, session, _ = parts
    session.add_spot([(0.5, 0.5)])
    session.add_spot([(0.2, 0.3)])
    panel.delete_button.click()
    assert len(session.spots) == 1 and panel.count_label.text() == "1 spot on this photo"
    assert panel.reset_button.isEnabled()
    panel.reset_button.click()
    assert session.spots == () and not panel.reset_button.isEnabled()
    assert panel.count_label.text() == "No spots on this photo"


def test_refill_button_refills_a_remove_spot(parts):
    panel, session, _ = parts
    session.add_spot([(0.5, 0.5)])
    before = session.spots[0].fill.seed
    panel.refill_button.click()
    assert session.spots[0].fill.seed == before + 1
