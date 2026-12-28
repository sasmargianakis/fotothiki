"""Auto straighten: the grid menu and batch, the bar, the Crop panel's Auto button and the measured-line overlay.

``straighten.measure_photo`` and ``straighten.measure`` are replaced, so none of this depends on real photos;
the maths has its own tests in test_straighten.py.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import wait_until
from fotothiki.core import crop as cropmod
from fotothiki.core import straighten
from fotothiki.core.autostraighten import photo_size
from fotothiki.core.decode import Source
from fotothiki.core.sidecar import load_edits, sidecar_path
from fotothiki.editing import EditSession
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.straighten_bar import done_text, left_alone_text, running_text, select_text
from fotothiki.straighten_batch import Summary

HORIZON = ((0.0, 0.5, 1.0, 0.55),)


def found(angle: float, source: str = "horizon") -> straighten.Measurement:
    return straighten.Measurement(angle, source, HORIZON)


def make_photos(folder: Path, count: int = 6) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        path = folder / f"IMG_{i}.jpg"
        Image.new("RGB", (400, 300), (i * 20, 90, 160)).save(path)
        paths.append(path)
    return paths


@pytest.fixture
def env(qapp, state, tmp_path):
    folder = tmp_path / "photos"
    paths = make_photos(folder)
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 6)
    state.set_sort(key="name", descending=False)
    yield window, paths
    window.shutdown()


def measure_by_name(monkeypatch, results: dict[str, straighten.Measurement]):
    """measure_photo gives each photo the measurement chosen by its file name (not sure when absent)."""
    calls = []

    def fake(path, flip=False, turns=0, lens=None):
        calls.append((Path(path).name, flip, turns))
        return results.get(Path(path).name, straighten.NOT_SURE)

    monkeypatch.setattr(straighten, "measure_photo", fake)
    return calls


def run_batch(qapp, window, paths):
    batch = window.content.straighten
    assert batch.start(paths)
    wait_until(qapp, lambda: not batch.running)
    return batch


# ---- wording ------------------------------------------------------------------------------------------
def test_texts():
    assert running_text(2, 6) == "Straightening 3 of 6…"
    assert running_text(6, 6) == "Straightening 6 of 6…"
    done = Summary(total=6, asked=6, changed=[Path("a")] * 5, left_alone=[Path("b")])
    assert done_text(done) == "Straightened 5 of 6 photos."
    assert left_alone_text(1) == "1 had no clear horizon and was left as it was."
    assert left_alone_text(4) == "4 had no clear horizon and were left as they were."
    assert left_alone_text(0) == ""
    assert select_text(1) == "Select it" and select_text(2) == "Select them"
    assert done_text(Summary(total=6, asked=6, changed=[Path("a")] * 6)) == "Straightened 6 photos."
    assert done_text(Summary(total=1, asked=1, changed=[Path("a")])) == "Straightened 1 photo."
    assert done_text(Summary(total=2, asked=5, changed=[Path("a")], cancelled=True)) == "Stopped. Straightened 1 of 5 photos."


def test_photo_size_without_decoding(tmp_path):
    path = tmp_path / "a.jpg"
    Image.new("RGB", (400, 300)).save(path)
    assert photo_size(path) == (400, 300)
    exif = Image.Exif()
    exif[0x0112] = 6  # turned a quarter: the app shows it upright, so 300 x 400
    turned = tmp_path / "b.jpg"
    Image.new("RGB", (400, 300)).save(turned, exif=exif)
    assert photo_size(turned) == (300, 400)
    assert photo_size(tmp_path / "missing.jpg") is None


# ---- the grid menu ---------------------------------------------------------------------------------------
def test_menu_item_is_first_and_runs_the_batch_on_the_selection(qapp, env, monkeypatch):
    window, paths = env
    grid = window.content.grid
    calls = measure_by_name(monkeypatch, {"IMG_1.jpg": found(-2.0), "IMG_2.jpg": found(1.5)})
    grid.select_paths([paths[1], paths[2], paths[3]])
    menu = grid.build_context_menu(grid.model().index(1))
    actions = menu.actions()
    assert actions[0].text() == "Auto straighten" and actions[0].objectName() == "straighten"
    assert actions[0].shortcut().isEmpty()
    assert actions[1].objectName() == "apply_preset"  # Apply preset… sits next to it
    assert actions[2].objectName() == "panorama"  # three photos are selected
    assert actions[3].isSeparator()
    assert [a.objectName() for a in actions[4:]] == ["export", "share", "tags", "reveal", "", "rename", "cut", "move_new", "trash"]
    actions[0].trigger()
    batch = window.content.straighten
    wait_until(qapp, lambda: not batch.running and batch.summary.total == 3)
    assert sorted(name for name, _f, _t in calls) == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"]


# ---- the batch -----------------------------------------------------------------------------------------
def test_found_photos_get_the_angle_and_the_others_are_untouched(qapp, env, monkeypatch):
    window, paths = env
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(-2.3), "IMG_1.jpg": found(1.6, "lines"), "IMG_2.jpg": found(0.0)})
    batch = run_batch(qapp, window, paths[:4])
    assert load_edits(paths[0]).crop.angle == -2.3
    assert load_edits(paths[1]).crop.angle == 1.6
    assert sidecar_path(paths[2]).exists() is False  # 0.0 is the default: nothing to store
    assert sidecar_path(paths[3]).exists() is False  # not sure: left as it was
    assert not sidecar_path(paths[4]).exists()       # not asked
    summary = batch.summary
    assert summary.changed == paths[:3] and summary.left_alone == [paths[3]]
    # the crop was shrunk as far as the tilt needs, like the slider does
    assert load_edits(paths[0]).crop.w < 1.0
    bar = window.content.straighten_bar
    assert bar.texts() == ("Straightened 3 of 4 photos.", "1 had no clear horizon and was left as it was.")
    assert bar.undo_button.isVisibleTo(bar) and bar.select_button.text() == "Select it"


def test_edits_other_than_the_crop_are_kept(qapp, env, monkeypatch):
    window, paths = env
    session = window.session
    from dataclasses import replace
    session.apply_to(paths[0], replace(session.settings_of(paths[0]), shadows=40))
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(2.0)})
    run_batch(qapp, window, paths[:1])
    after = load_edits(paths[0])
    assert after.shadows == 40 and after.crop.angle == 2.0


def test_the_crops_flip_and_turns_are_what_is_measured(qapp, env, monkeypatch):
    window, paths = env
    from dataclasses import replace
    session = window.session
    turned = replace(session.settings_of(paths[0]).crop, turns=1, flip=True)
    session.apply_to(paths[0], replace(session.settings_of(paths[0]), crop=turned))
    calls = measure_by_name(monkeypatch, {"IMG_0.jpg": found(1.0)})
    run_batch(qapp, window, paths[:2])
    assert ("IMG_0.jpg", True, 1) in calls and ("IMG_1.jpg", False, 0) in calls
    crop = load_edits(paths[0]).crop
    assert (crop.turns, crop.flip, crop.angle) == (1, True, 1.0)


def test_undo_puts_the_previous_settings_back(qapp, env, monkeypatch):
    window, paths = env
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(-2.3), "IMG_1.jpg": found(1.6)})
    batch = run_batch(qapp, window, paths[:3])
    bar = window.content.straighten_bar
    assert sidecar_path(paths[0]).exists()
    bar.undo_button.click()
    assert not sidecar_path(paths[0]).exists() and not sidecar_path(paths[1]).exists()
    assert bar.message.text() == "Undone." and not bar.undo_button.isVisibleTo(bar)
    assert not batch.can_undo()
    bar._undone_timer.timeout.emit()  # the bar closes by itself
    assert not bar.isVisible()


def test_cancel_stops_after_the_photo_being_measured(qapp, env, monkeypatch):
    window, paths = env
    batch = window.content.straighten
    seen = []

    def fake(path, flip=False, turns=0, lens=None):
        seen.append(Path(path).name)
        if len(seen) == 2:
            batch.cancel()  # pressed while the second photo is being measured
        return found(1.0)

    monkeypatch.setattr(straighten, "measure_photo", fake)
    run_batch(qapp, window, paths)
    assert seen == ["IMG_0.jpg", "IMG_1.jpg"]
    assert batch.summary.cancelled and len(batch.summary.changed) == 2
    assert load_edits(paths[2]).crop.angle == 0.0
    assert window.content.straighten_bar.texts()[0] == "Stopped. Straightened 2 of 6 photos."


def test_progress_bar_and_buttons_while_running(qapp, env, monkeypatch):
    window, paths = env
    batch = window.content.straighten
    bar = window.content.straighten_bar
    import threading
    started = threading.Event()
    gate = threading.Event()

    def slow(path, flip=False, turns=0, lens=None):
        started.set()
        gate.wait(10)
        return found(1.0)

    monkeypatch.setattr(straighten, "measure_photo", slow)
    assert batch.start(paths[:3])
    try:
        wait_until(qapp, started.is_set)
        assert bar.isVisible() and bar.message.text() == "Straightening 1 of 3…"
        assert bar.cancel_button.isVisibleTo(bar) and bar.progress.isVisibleTo(bar)
        assert not bar.undo_button.isVisibleTo(bar) and not bar.close_button.isVisibleTo(bar)
    finally:
        gate.set()
    wait_until(qapp, lambda: not batch.running)
    assert len(batch.summary.changed) == 3
    assert not bar.cancel_button.isVisibleTo(bar) and bar.close_button.isVisibleTo(bar)
    bar.close_button.click()
    assert not bar.isVisible()


def test_all_found_hides_select_and_the_dim_line(qapp, env, monkeypatch):
    window, paths = env
    measure_by_name(monkeypatch, {p.name: found(1.0) for p in paths[:2]})
    run_batch(qapp, window, paths[:2])
    bar = window.content.straighten_bar
    assert bar.texts() == ("Straightened 2 photos.", "")
    assert not bar.select_button.isVisibleTo(bar)


def test_select_them_selects_the_photos_left_alone(qapp, env, state, monkeypatch):
    window, paths = env
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(1.0), "IMG_3.jpg": found(1.0)})
    run_batch(qapp, window, paths[:5])
    bar = window.content.straighten_bar
    assert bar.select_button.text() == "Select them"
    bar.select_button.click()
    assert state.selection == [paths[1], paths[2], paths[4]]


def test_a_new_batch_replaces_the_bar_and_the_undo(qapp, env, monkeypatch):
    window, paths = env
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(1.0)})
    batch = run_batch(qapp, window, paths[:1])
    assert batch.can_undo()
    measure_by_name(monkeypatch, {})
    run_batch(qapp, window, paths[1:3])
    assert not batch.can_undo()
    assert window.content.straighten_bar.texts() == ("Nothing straightened.",
                                                     "2 had no clear horizon and were left as they were.")
    assert load_edits(paths[0]).crop.angle == 1.0  # the first batch's result stays


def test_the_photo_being_edited_goes_through_the_session(qapp, env, state, monkeypatch):
    window, paths = env
    session = window.session
    state.open_photo(paths[1])
    wait_until(qapp, window.content.photo_view.is_settled)
    changed = []
    session.settingsChanged.connect(changed.append)
    saved = []
    session.editsSaved.connect(saved.append)
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(2.0), "IMG_1.jpg": found(-1.5)})
    batch = run_batch(qapp, window, paths[:2])
    assert session.crop.angle == -1.5 and changed  # the view's settings moved
    assert not session._dirty                      # and nothing is left unsaved
    assert load_edits(paths[1]).crop.angle == -1.5
    assert set(saved) == {paths[0], paths[1]}      # the grid refreshes both thumbnails
    batch.undo()
    assert session.crop.angle == 0.0 and load_edits(paths[1]).crop.angle == 0.0


# ---- the Crop panel's Auto button ------------------------------------------------------------------------
def make_session(tmp_path):
    path = tmp_path / "p.jpg"
    Image.new("RGB", (8, 8)).save(path)
    session = EditSession(persist=False)
    session.set_photo(path)
    linear = np.zeros((60, 40, 3), dtype=np.uint16)
    session.set_source(path, Source(linear, False, (4000, 6000)))
    return session, path


def test_auto_button_sets_the_angle_and_says_where_from(qapp, tmp_path, monkeypatch):
    from fotothiki.ui.crop_panel import CropPanel

    session, _path = make_session(tmp_path)
    panel = CropPanel(session)
    assert panel.auto_button.isEnabled() and panel.note_text() == ""
    monkeypatch.setattr(straighten, "measure", lambda rgb: found(-2.4))
    panel.auto_button.click()
    assert session.crop.angle == -2.4
    assert panel.note_text() == "Levelled from the horizon."
    monkeypatch.setattr(straighten, "measure", lambda rgb: found(1.1, "lines"))
    panel.auto_button.click()
    assert session.crop.angle == 1.1 and panel.note_text() == "Levelled from upright lines."


def test_auto_button_not_found_leaves_the_photo_and_warns(qapp, tmp_path, monkeypatch):
    from fotothiki import theme
    from fotothiki.ui.crop_panel import CropPanel

    session, _path = make_session(tmp_path)
    session.set_crop_angle(3.0)
    panel = CropPanel(session)
    monkeypatch.setattr(straighten, "measure", lambda rgb: straighten.NOT_SURE)
    panel.auto_button.click()
    assert session.crop.angle == 3.0
    assert panel.note_text() == "No clear horizon or level lines; left as it was."
    assert theme.STATUS_WARN in panel._auto_note.styleSheet()


def test_the_note_clears_when_the_slider_moves_or_the_photo_changes(qapp, tmp_path, monkeypatch):
    from fotothiki.ui.crop_panel import CropPanel

    session, path = make_session(tmp_path)
    panel = CropPanel(session)
    monkeypatch.setattr(straighten, "measure", lambda rgb: found(-2.4))
    panel.auto_button.click()
    assert panel.note_text()
    panel.angle_slider.setValue(panel.angle_slider.value() + 5)
    assert panel.note_text() == "" and session.crop.angle != -2.4
    panel.auto_button.click()
    assert panel.note_text()
    other = tmp_path / "q.jpg"
    Image.new("RGB", (8, 8)).save(other)
    session.set_photo(other)
    assert panel.note_text() == ""
    assert not panel.auto_button.isEnabled()  # no source yet for the new photo


def test_auto_measures_the_oriented_picture(qapp, tmp_path, monkeypatch):
    session, _path = make_session(tmp_path)  # source is 60 x 40 (h x w)
    session.rotate(1)
    seen = []
    monkeypatch.setattr(straighten, "measure", lambda rgb: seen.append(rgb.shape) or straighten.NOT_SURE)
    session.auto_straighten()
    assert seen == [(40, 60, 3)] and seen[0][2] == 3  # turned: now wider than tall


# ---- the overlay -----------------------------------------------------------------------------------------
def test_the_measured_line_is_shown_level_then_fades(qapp, env, state, monkeypatch):
    window, paths = env
    session = window.session
    state.open_photo(paths[0])
    wait_until(qapp, lambda: window.content.photo_view.is_settled() and session.source is not None)
    state.set_crop_mode(True)
    wait_until(qapp, window.content.photo_view.is_settled)
    view = window.content.photo_view
    t = math.radians(3.0)
    line = (0.0, 0.5, 1.0, 0.5 + math.tan(t) * 400 / 300)  # a horizon whose right end is lower
    monkeypatch.setattr(straighten, "measure", lambda rgb: straighten.Measurement(-3.0, "horizon", (line,)))
    window.crop_panel.auto_button.click()
    assert session.crop.angle == -3.0
    assert view.guide_lines() == (line,) and view._guide_timer.isActive()
    (a, b), = view.guide_segments()
    assert abs(a.y() - b.y()) < 0.5 and b.x() > a.x()  # level on screen once the angle is applied
    view.grab()  # paints it
    view._guide_timer.timeout.emit()  # the two seconds are up: it fades
    wait_until(qapp, lambda: view.guide_lines() == ())
    assert view.guide_segments() == []


def test_no_overlay_when_nothing_is_found_or_the_photo_changes(qapp, env, state, monkeypatch):
    window, paths = env
    state.open_photo(paths[0])
    wait_until(qapp, lambda: window.content.photo_view.is_settled() and window.session.source is not None)
    state.set_crop_mode(True)
    view = window.content.photo_view
    monkeypatch.setattr(straighten, "measure", lambda rgb: straighten.NOT_SURE)
    window.crop_panel.auto_button.click()
    assert view.guide_lines() == ()
    monkeypatch.setattr(straighten, "measure", lambda rgb: found(-1.0))
    window.crop_panel.auto_button.click()
    assert view.guide_lines()
    state.open_photo(paths[1])
    assert view.guide_lines() == ()


def test_crop_panel_matches_cropmod_constants():
    assert cropmod.ANGLE_MAX >= 10  # Auto never asks for more than the slider has


def test_the_result_closes_when_another_folder_opens(qapp, env, monkeypatch, tmp_path):
    window, paths = env
    measure_by_name(monkeypatch, {"IMG_0.jpg": found(-2.3)})
    run_batch(qapp, window, paths[:2])
    bar = window.content.straighten_bar
    assert bar.isVisibleTo(window)
    other = tmp_path / "empty"
    other.mkdir()
    window._state.open_folder(other)  # seen on 2026-12-06: it stayed over every folder opened after
    assert not bar.isVisibleTo(window)
