"""Applying one preset to many photos: the batch, its bar, the grid's and the folder's "Apply preset…" and the dialog."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from conftest import wait_until
from presets_support import entry_named, make_library, make_photos
from fotothiki import presets_batch
from fotothiki.core import lrpresets as lp
from fotothiki.core.crop import CropSettings
from fotothiki.core.sidecar import load_edits, sidecar_path
from fotothiki.editing import EditSession
from fotothiki.presets_batch import PresetsBatch, Summary
from fotothiki.ui import presets_dialogs as pd
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.preset_bar import done_text, left_alone_text, running_text


@pytest.fixture
def batch_env(qapp, tmp_path, config_dir):
    make_library(config_dir)
    photos = make_photos(tmp_path / "photos", 6)
    session = EditSession()
    batch = PresetsBatch(session)
    preset = lp.load(entry_named(lp.list_presets(), "Warm film"))
    yield batch, session, photos, preset
    batch.shutdown()
    session.shutdown()


def run(qapp, batch, preset, paths):
    assert batch.start(preset, paths)
    wait_until(qapp, lambda: not batch.running)
    return batch.summary


def test_the_preset_goes_into_every_sidecar_and_undo_takes_it_off(qapp, batch_env):
    batch, session, photos, preset = batch_env
    # one photo has a crop and its own look: both survive the preset, and the look comes back with Undo
    own = replace(load_edits(photos[1]), contrast=33, crop=CropSettings(w=0.5, h=0.5))
    session.apply_to(photos[1], own)
    started, progress = [], []
    batch.started.connect(started.append)
    batch.progressed.connect(lambda done, total: progress.append((done, total)))
    summary = run(qapp, batch, preset, photos)
    assert started == [6] and progress[0] == (0, 6) and progress[-1] == (6, 6)
    assert len(summary.changed) == 6 and summary.total == 6 and not summary.cancelled
    for path in photos:
        edits = load_edits(path)
        assert edits.preset == "Warm film" and edits.exposure == pytest.approx(0.35) and not edits.grade.is_default()
    assert load_edits(photos[1]).crop == own.crop  # the crop stays
    assert batch.can_undo()
    undone = []
    batch.undone.connect(lambda: undone.append(1))
    session.apply_to(photos[1], replace(load_edits(photos[1]), crop=CropSettings(w=0.25, h=0.25)))  # changed since
    batch.undo()
    assert undone == [1] and not batch.can_undo()
    assert load_edits(photos[1]).contrast == 33 and load_edits(photos[1]).preset == ""
    assert load_edits(photos[1]).crop == CropSettings(w=0.25, h=0.25)  # the crop is the one it has now
    for path in photos[2:]:
        assert load_edits(path).preset == "" and load_edits(path).grade.is_default() and load_edits(path).exposure == 0
        assert not sidecar_path(path).exists() or load_edits(path) == load_edits(photos[5])


def test_the_open_photo_goes_through_the_session(qapp, batch_env):
    batch, session, photos, preset = batch_env
    session.set_photo(photos[0])
    changed = []
    session.settingsChanged.connect(changed.append)
    run(qapp, batch, preset, photos[:2])
    assert session.settings.preset == "Warm film" and changed  # the view follows
    assert not session._dirty  # written at once, nothing waiting
    batch.undo()
    assert session.settings.preset == "" and session.settings.exposure == 0


def test_cancel_keeps_what_was_done(qapp, batch_env, monkeypatch):
    batch, session, photos, preset = batch_env
    monkeypatch.setattr(presets_batch, "CHUNK_MS", 0)  # one photo a step
    assert batch.start(preset, photos)
    wait_until(qapp, lambda: batch.summary.total >= 2)
    batch.cancel()
    summary = batch.summary
    assert summary.cancelled and not batch.running and 2 <= summary.total < 6 and summary.stopped_early
    assert len(summary.changed) == summary.total
    assert load_edits(photos[0]).preset == "Warm film" and load_edits(photos[5]).preset == ""
    batch.undo()
    assert load_edits(photos[0]).preset == ""


def test_photos_that_already_look_like_it_are_left_alone(qapp, batch_env):
    batch, session, photos, preset = batch_env
    run(qapp, batch, preset, photos[:3])
    summary = run(qapp, batch, preset, photos[:4])
    assert len(summary.changed) == 1 and len(summary.left_alone) == 3
    assert not batch.start(preset, [])  # nothing to do


def test_only_one_batch_at_a_time(qapp, batch_env):
    batch, _session, photos, preset = batch_env
    assert batch.start(preset, photos)
    assert not batch.start(preset, photos)
    wait_until(qapp, lambda: not batch.running)


def test_bar_words():
    summary = Summary(preset="Uplift GOLD", total=12, asked=12, changed=[Path("a")] * 12)
    assert done_text(summary) == "Uplift GOLD applied to 12 photos."
    assert done_text(Summary(preset="X", total=1, asked=1, changed=[Path("a")])) == "X applied to 1 photo."
    assert done_text(Summary(preset="X", total=3, asked=3, left_alone=[Path("a")] * 3)) == "Nothing changed."
    stopped = Summary(preset="X", total=2, asked=6, changed=[Path("a")] * 2, cancelled=True)
    assert done_text(stopped) == "Stopped. X applied to 2 of 6 photos."
    assert running_text(0, 12) == "Applying 1 of 12…"
    assert left_alone_text(3) == "3 already looked like this."


# ---- the window: the bar, the grid menu, the folder menu --------------------------------------------------------
@pytest.fixture
def window_env(qapp, state, tmp_path, config_dir):
    make_library(config_dir)
    root = tmp_path / "lib"
    photos = make_photos(root / "Trip", 4)
    make_photos(root / "Trip" / "Day 1", 3)
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(root / "Trip")
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 4)
    yield window, photos, root
    window.shutdown()


def test_the_bar_over_the_grid_with_undo(qapp, window_env, state):
    window, photos, _root = window_env
    state.set_selection(photos[:3])
    warm = entry_named(window.preset_library.entries, "Warm film")
    assert window.preset_actions.apply_to_selection(warm)
    wait_until(qapp, lambda: not window.content.presets_batch.running)
    bar = window.content.preset_bar
    assert bar.isVisibleTo(window) and bar.texts()[0] == "Warm film applied to 3 photos."
    assert bar.undo_button.isVisibleTo(bar) and not bar.select_button.isVisibleTo(bar)
    assert load_edits(photos[0]).preset == "Warm film"
    bar.undo_button.click()
    assert load_edits(photos[0]).preset == "" and bar.message.text() == "Undone."


def test_grid_menu_has_apply_preset_next_to_auto_straighten(qapp, window_env, state):
    window, photos, _root = window_env
    state.set_selection(photos[:2])
    grid = window.content.grid
    menu = grid.build_context_menu(grid.model().index(1))
    names = [a.objectName() for a in menu.actions()]
    assert names.index("straighten") + 1 == names.index("apply_preset")
    assert next(a for a in menu.actions() if a.objectName() == "apply_preset").text() == "Apply preset…"
    asked = []
    window.preset_actions._run_apply_dialog = lambda title, entries, photo, counts: asked.append(
        (title, photo, counts)) or (entry_named(entries, "Mono"), False)
    next(a for a in menu.actions() if a.objectName() == "apply_preset").trigger()
    assert asked == [("Apply a preset to 2 photos", photos[0], (2, None))]
    wait_until(qapp, lambda: not window.content.presets_batch.running)
    assert window.content.presets_batch.summary.preset == "Mono"
    assert load_edits(photos[1]).preset == "Mono" and load_edits(photos[2]).preset == ""


def test_folder_menu_and_the_count_with_and_without_subfolders(qapp, window_env, state):
    window, photos, root = window_env
    panel = window.folder_panel
    trip = root / "Trip"
    seen = []
    mode = [False]
    actions = window.preset_actions
    actions._run_apply_dialog = lambda title, entries, photo, counts: seen.append((title, counts, photo)) or (
        entry_named(entries, "Warm film"), mode[0])
    # the menu entry sits with the folder actions and asks for the dialog on that folder
    menu = panel._build_tree_menu(panel._model.item(0).index())
    action = next(a for a in menu.actions() if a.objectName() == "apply_preset")
    assert action.text() == "Apply preset to folder…"
    got = []
    panel.applyPresetRequested.connect(got.append)
    action.trigger()
    assert got == [root]
    assert seen[0][1] == (0, 7)  # the root holds no photo of its own: only the subfolders count (the dialog ticks them)
    wait_until(qapp, lambda: not window.content.presets_batch.running)
    window.content.presets_batch.undo()
    actions.apply_dialog_for_folder(trip)
    wait_until(qapp, lambda: not window.content.presets_batch.running)
    assert seen[-1][:2] == ("Apply a preset to the 4 photos in “Trip”", (4, 7))
    assert window.content.presets_batch.summary.asked == 4
    assert load_edits(trip / "Day 1" / "IMG_0.jpg").preset == ""
    window.content.presets_batch.undo()
    mode[0] = True
    actions.apply_dialog_for_folder(trip)
    wait_until(qapp, lambda: not window.content.presets_batch.running)
    assert window.content.presets_batch.summary.asked == 7
    assert load_edits(trip / "Day 1" / "IMG_0.jpg").preset == "Warm film"


def test_the_apply_dialog_counts_and_buttons(qapp, config_dir):
    make_library(config_dir)
    entries = lp.list_presets()
    from fotothiki.core.develop import EditSettings

    dialog = pd.ApplyPresetDialog("Apply a preset to the 148 photos in “Wedding 2026”", entries, None, EditSettings(),
                                  (148, 212))
    assert dialog.apply_button.text() == "Apply to 148 photos" and not dialog.apply_button.isEnabled()
    assert dialog.include.text() == "Include subfolders (212 photos)"
    dialog.list.clicked.emit(entry_named(entries, "Mono"))
    assert dialog.apply_button.isEnabled() and dialog.selected_entry().name == "Mono"
    dialog.include.setChecked(True)
    assert dialog.apply_button.text() == "Apply to 212 photos" and dialog.include_subfolders()
    nothing_here = pd.ApplyPresetDialog("t", entries, None, EditSettings(), (0, 7))
    assert nothing_here.include.isChecked() and nothing_here.apply_button.text() == "Apply to 7 photos"
    selection = pd.ApplyPresetDialog("Apply a preset to 12 photos", entries, None, EditSettings(), (12, None))
    assert selection.include is None and selection.apply_button.text() == "Apply to 12 photos"
    single = pd.ApplyPresetDialog("t", entries, None, EditSettings(), (1, None))
    assert single.apply_button.text() == "Apply to 1 photo"


def test_the_apply_dialog_draws_before_and_after_of_the_first_photo(qapp, tmp_path, config_dir):
    make_library(config_dir)
    entries = lp.list_presets()
    photo = tmp_path / "p.jpg"
    Image.new("RGB", (300, 200), (200, 120, 60)).save(photo)
    from fotothiki.core.develop import EditSettings

    dialog = pd.ApplyPresetDialog("t", entries, photo, EditSettings(), (1, None))
    dialog.show()
    wait_until(qapp, lambda: not dialog.before_box.pixmap().isNull())
    dialog.list.clicked.emit(entry_named(entries, "Warm film"))
    assert dialog.after_caption.text() == "After: Warm film"
    first = dialog.after_box.pixmap().toImage().pixelColor(10, 10)  # until the preset is drawn: the same as Before
    assert first == dialog.before_box.pixmap().toImage().pixelColor(10, 10)
    wait_until(qapp, lambda: dialog.after_box.pixmap().toImage().pixelColor(10, 10) != first)  # the preset changed it
    dialog.list.hovered.emit(entry_named(entries, "Old school"))
    assert dialog.after_caption.text() == "After: Old school"
    dialog.list.hovered.emit(None)  # back to the chosen one
    assert dialog.after_caption.text() == "After: Warm film"
    dialog.reject()
