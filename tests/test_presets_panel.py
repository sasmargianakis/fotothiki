"""The Presets panel and what it asks for: the list, apply and mark, the hover preview, Remove preset, import,
export, delete with Undo, and the rail button. Every test works in its own settings folder (the config_dir fixture)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from conftest import wait_until
from presets_support import entry_named, make_library, make_photos, make_zip
from fotothiki import theme
from fotothiki.core import lrpresets as lp
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import sidecar_path
from fotothiki.editing import EditSession
from fotothiki.core.grade import Grade
from fotothiki.preset_library import PresetLibrary
from fotothiki.ui import presets_dialogs as pd
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.preset_list import APPLIED_ROLE, NOTE_ROLE
from fotothiki.ui.presets_actions import PresetActions
from fotothiki.ui.presets_panel import EMPTY_TEXT, PresetsPanel, deleted_text, not_carried_text


@pytest.fixture
def env(qapp, state, tmp_path, config_dir):
    files = make_library(config_dir)
    photos = make_photos(tmp_path / "photos")
    session = EditSession()
    session.set_photo(photos[0])
    library = PresetLibrary()
    panel = PresetsPanel(session, library, state)
    panel.resize(theme.EDIT_PANEL_W, 700)
    yield panel, session, library, photos, files
    panel.close()  # left open, it lies over the windows of later tests and takes their mouse moves
    session.shutdown()
    library.shutdown()


def entries(library):
    return library.entries


# ---- the list ----------------------------------------------------------------------------------------------
def test_groups_with_counts_and_search(env):
    panel, *_ = env
    model = panel.list.model
    assert [model.index(r, 0).data() for r in range(model.rowCount())] == ["Old", "Warm"]
    assert panel.group_text("Warm") == "Warm (2)" and panel.group_text("Old") == "Old (1)"
    panel.list.search.setText("mono")
    assert model.rowCount() == 1 and model.index(0, 0).data() == "Warm"
    assert model.rowCount(model.index(0, 0)) == 1
    assert panel.group_text("Warm") == "Warm (1)"  # the count follows the search
    panel.list.search.setText("old")  # a group's own name keeps all of its presets
    assert model.rowCount() == 1 and model.rowCount(model.index(0, 0)) == 1
    panel.list.search.setText("nothing like this")
    assert model.rowCount() == 0
    panel.list.search.setText("")
    assert model.rowCount() == 2


def test_empty_library_says_how_to_import(qapp, state, tmp_path):
    session = EditSession()
    panel = PresetsPanel(session, PresetLibrary(), state)
    panel.show()
    assert panel.empty.isVisibleTo(panel) and panel.empty.text() == EMPTY_TEXT and "Import" in EMPTY_TEXT
    assert not panel.list.isVisibleTo(panel)
    assert not panel.export_button.isEnabled()
    panel.close()
    session.shutdown()


# ---- applying ----------------------------------------------------------------------------------------------
def test_click_applies_through_the_session_and_marks_it(env):
    panel, session, library, photos, _ = env
    warm = entry_named(entries(library), "Warm film")
    panel.show()
    panel.list.expand_group("Warm")
    rect = panel.list.row_rect(warm)
    assert not rect.isEmpty()
    QTest.mouseClick(panel.list.tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert session.settings.preset == "Warm film"
    assert session.settings.exposure == pytest.approx(0.35) and not session.settings.grade.is_default()
    assert panel.applied_entries() == [warm]
    assert panel.current.text() == "On this photo: Warm film" and panel.current_row.isVisibleTo(panel)
    # saved like any edit (through the session)
    session.flush()
    assert sidecar_path(photos[0]).exists()


def test_the_note_names_what_is_not_carried_over_only_when_something_is(env):
    panel, session, library, *_ = env
    warm = entry_named(entries(library), "Warm film")
    mono = entry_named(entries(library), "Mono")
    skipped = lp.load(warm).skipped
    assert skipped and not lp.load(mono).skipped
    panel.apply_entry(warm)
    index = panel.list.model.index_of(warm)
    assert index.data(NOTE_ROLE) == not_carried_text(skipped)
    assert index.data(NOTE_ROLE).startswith("Not carried over from Lightroom: sharpening")
    panel.apply_entry(mono)
    assert panel.list.model.index_of(mono).data(NOTE_ROLE) == ""
    assert panel.list.model.index_of(warm).data(NOTE_ROLE) == "" and not panel.list.model.index_of(warm).data(APPLIED_ROLE)


def test_a_photo_that_has_a_preset_shows_it_marked(env):
    panel, session, library, photos, _ = env
    panel.apply_entry(entry_named(entries(library), "Mono"))
    session.set_photo(photos[1])
    assert panel.applied_entries() == [] and not panel.current_row.isVisibleTo(panel)
    session.set_photo(photos[0])
    assert [e.name for e in panel.applied_entries()] == ["Mono"]


def test_remove_preset_takes_off_the_colour_and_the_name(env):
    panel, session, library, *_ = env
    panel.show()
    panel.apply_entry(entry_named(entries(library), "Warm film"))
    exposure = session.settings.exposure
    panel.remove_button.click()
    assert session.settings.preset == "" and session.settings.grade.is_default()
    assert session.settings.exposure == exposure  # the sliders stay where they are
    assert not panel.current_row.isVisibleTo(panel) and panel.applied_entries() == []


def test_remove_preset_keeps_a_white_balance_set_by_hand(env):
    panel, session, library, *_ = env
    warm = entry_named(entries(library), "Warm film")  # shifts the temperature by 8
    panel.apply_entry(warm)
    session.set_white_balance(temp=-60, tint=9)
    panel.remove_button.click()
    assert session.settings.preset == "" and session.settings.grade == Grade(temp=-60, tint=9)
    panel.apply_entry(warm)  # sets the temperature again; the tint is still the user's
    assert session.settings.grade.temp == 8
    panel.remove_button.click()
    assert session.settings.grade == Grade(tint=9)
    panel.apply_entry(warm)
    warm.path.unlink()  # whose shift it is cannot be told any more: it stays
    panel.remove_button.click()
    assert session.settings.preset == "" and session.settings.grade == Grade(temp=8, tint=9)


def test_reset_takes_the_preset_off_too(env):
    panel, session, library, *_ = env
    panel.apply_entry(entry_named(entries(library), "Warm film"))
    session.reset()
    assert session.settings.preset == "" and session.settings.grade.is_default() and session.settings.exposure == 0


def test_a_preset_that_cannot_be_read_says_so(env):
    panel, session, library, *_ = env
    warm = entry_named(entries(library), "Warm film")
    warm.path.write_text("garbage")
    panel.apply_entry(warm)
    assert session.settings.preset == ""
    assert not panel.message.isHidden() and "can't be read" in panel.message.text()


# ---- the preview -----------------------------------------------------------------------------------------------
def test_pointing_at_a_preset_previews_it_without_saving_and_takes_it_back(env):
    panel, session, library, photos, _ = env
    warm = entry_named(entries(library), "Warm film")
    saved = session.settings
    seen = []
    session.previewChanged.connect(lambda: seen.append(session.preview))
    panel._on_hovered(warm)
    assert session.preview is not None and session.preview.preset == "Warm film"
    assert session.settings == saved and not session._dirty  # not an edit
    session.flush()
    assert not sidecar_path(photos[0]).exists()
    panel._on_hovered(None)
    assert session.preview is None and seen[-1] is None


def test_the_preview_waits_for_the_pointer_to_rest(env):
    panel, session, library, *_ = env
    panel.show()
    panel.list.expand_group("Warm")
    warm = entry_named(entries(library), "Warm film")
    index = panel.list.model.index_of(warm)
    panel.list.tree.entered.emit(index)  # the pointer comes onto the row
    assert session.preview is None  # nothing yet
    assert panel.list._dwell.interval() == theme.PRESET_PREVIEW_MS == 300
    wait_until_preview(panel, session)
    panel.list.tree.entered.emit(panel.list.model.index(0, 0))  # onto a group row: it goes back
    assert session.preview is None


def wait_until_preview(panel, session):
    from conftest import wait_until
    from PySide6.QtWidgets import QApplication

    wait_until(QApplication.instance(), lambda: session.preview is not None, timeout=5)


def test_leaving_the_list_and_changing_the_photo_put_it_back(env):
    panel, session, library, photos, _ = env
    panel.show()
    warm = entry_named(entries(library), "Warm film")
    panel.list.expand_group("Warm")
    panel.list.tree.entered.emit(panel.list.model.index_of(warm))
    wait_until_preview(panel, session)
    panel.list.tree.leftViewport.emit()
    assert session.preview is None
    panel._on_hovered(warm)
    session.set_photo(photos[1])
    assert session.preview is None
    panel._on_hovered(warm)
    session.update(exposure=1.0)  # a real change: the preview is gone, the photo follows its own settings
    assert session.preview is None
    panel._on_hovered(warm)
    panel.hide()
    assert session.preview is None


def test_a_click_replaces_the_preview_with_the_real_thing(env):
    panel, session, library, *_ = env
    warm = entry_named(entries(library), "Warm film")
    panel._on_hovered(warm)
    panel.apply_entry(warm)
    assert session.preview is None and session.settings.preset == "Warm film"


def test_the_photo_view_renders_the_preview(qapp, state, tmp_path, config_dir):
    make_library(config_dir)
    photos = make_photos(tmp_path / "photos")
    window = MainWindow(state)
    window.show()
    state.add_root(tmp_path / "photos")
    state.open_folder(tmp_path / "photos")
    wait_until(qapp, lambda: not window.content.catalog.loading)
    state.open_photo(photos[0])
    view = window.content.photo_view
    warm = entry_named(window.preset_library.entries, "Warm film")
    window.presets_panel._on_hovered(warm)
    assert view._effective_settings().exposure == pytest.approx(0.35)
    window.presets_panel._on_hovered(None)
    assert view._effective_settings().exposure == 0
    window.shutdown()


# ---- the rail button ------------------------------------------------------------------------------------------------
def test_presets_button_opens_the_panel_in_place_of_the_others(qapp, state, tmp_path, config_dir):
    make_library(config_dir)
    photos = make_photos(tmp_path / "photos")
    window = MainWindow(state)
    window.show()
    state.add_root(tmp_path / "photos")
    state.open_folder(tmp_path / "photos")
    wait_until(qapp, lambda: not window.content.catalog.loading)
    state.open_photo(photos[0])
    state.set_edit_panel_open(True)
    button = window.right_rail.button("presets")
    button.click()
    assert state.side_panel == "presets" and button.isChecked()
    assert window.presets_panel.isVisibleTo(window)
    assert not window.edit_panel.isVisibleTo(window) and not window.effects_panel.isVisibleTo(window)
    window.right_rail.button("effects").click()
    assert window.effects_panel.isVisibleTo(window) and not window.presets_panel.isVisibleTo(window)
    button.click()
    button.click()  # a second click closes it
    assert not state.edit_panel_open
    window.shutdown()


# ---- the right-click menus --------------------------------------------------------------------------------------------
def test_preset_menu_offers_apply_only_with_selected_photos(env, state):
    panel, _session, library, photos, _ = env
    warm = entry_named(entries(library), "Warm film")
    names = lambda menu: [a.objectName() for a in menu.actions()]  # noqa: E731
    assert names(panel.build_menu(warm, "Warm")) == ["export", "delete"]
    state.set_selection(photos[:2])
    menu = panel.build_menu(warm, "Warm")
    assert names(menu) == ["apply_selected", "export", "delete"]
    assert menu.actions()[0].text() == "Apply to the selected photos (2)"
    group = panel.build_menu(None, "Warm")
    assert names(group) == ["export_group", "delete_group"]
    assert [a.text() for a in group.actions()] == ["Export group…", "Delete group…"]
    got = []
    panel.exportRequested.connect(lambda scope, payload: got.append((scope, payload)))
    panel.deleteRequested.connect(lambda scope, payload: got.append((scope, payload)))
    group.actions()[0].trigger()
    group.actions()[1].trigger()
    assert got == [("group", "Warm"), ("group", "Warm")]


# ---- import ---------------------------------------------------------------------------------------------------------
@pytest.fixture
def actions_env(qapp, state, tmp_path, config_dir):
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    results = []
    window.preset_actions._show_result = results.append
    told = []
    window.preset_actions._tell = lambda text, info="": told.append((text, info))
    yield window, results, told, config_dir
    window.shutdown()


def test_import_a_zip_on_the_worker_and_report(actions_env, tmp_path, qapp):
    window, results, _told, config = actions_env
    zip_path = make_zip(tmp_path / "pack.zip")
    library = window.preset_library
    progress = []
    library.importProgressed.connect(progress.append)
    assert window.preset_actions.import_paths([zip_path])
    assert window.preset_actions._progress is not None  # the progress dialog shows while it runs
    wait_until(qapp, lambda: results)
    report = results[0]
    assert len(report.added) == 3 and report.groups == ["Retro", "Sunny"]
    assert report.skipped["brush"] == 1 and report.skipped["print"] == 1
    assert pd.added_text(report) == "3 presets added in 2 groups"
    assert pd.skipped_text(report) in ("Skipped: 1 brush preset, 1 print template",
                                       "Skipped: 1 print template, 1 brush preset")
    assert pd.already_text(report) == ""
    assert progress and window.preset_actions._progress is None
    assert [e.name for e in library.entries] == ["Old school", "Mono", "Warm film"]
    assert window.presets_panel.group_text("Sunny") == "Sunny (2)"  # the panel refreshed
    # again: all of it is there already
    window.preset_actions.import_paths([zip_path])
    wait_until(qapp, lambda: len(results) == 2)
    assert len(results[1].added) == 0 and results[1].already == 3
    assert pd.already_text(results[1]) == "3 were already in your presets."
    assert pd.added_text(results[1]) == "No presets were added"


def test_a_drop_on_the_panel_is_an_import(actions_env, tmp_path, qapp):
    window, results, *_ = actions_env
    zip_path = make_zip(tmp_path / "pack.zip")
    window.presets_panel.importDropped.emit([zip_path])
    wait_until(qapp, lambda: results)
    assert len(results[0].added) == 3


def test_import_can_be_cancelled_and_says_what_it_could_not_open(actions_env, tmp_path, qapp):
    window, results, *_ = actions_env
    window.preset_actions.import_paths([tmp_path / "nothing.rar", tmp_path / "x.doc"])
    wait_until(qapp, lambda: results)
    assert len(results[0].errors) == 2 and not results[0].added
    # cancel before the worker starts reading
    zip_path = make_zip(tmp_path / "pack.zip")
    window.preset_actions.import_paths([zip_path])
    window.preset_library.cancel_import()
    wait_until(qapp, lambda: len(results) == 2)
    assert results[1].cancelled or len(results[1].added) == 3  # it may have been done before the stop arrived


def test_the_result_dialog_text(qapp):
    from collections import Counter

    report = lp.ImportReport(added=[lp.Entry("A", f"p{i}", Path(f"/x/{i}")) for i in range(7332)], already=20,
                             skipped=Counter({"brush": 42, "print": 19, "unreadable": 1}),
                             errors=["Pack.rar needs an unpacker."])
    assert pd.added_text(report) == "7 332 presets added in 1 group"
    assert pd.skipped_text(report) == ("Skipped: 42 brush presets, 19 print templates, "
                                       "1 file that could not be read")
    dialog = pd.make_result_dialog(report)
    assert dialog.headline.text().startswith("7 332") and dialog.errors[0].text() == "Pack.rar needs an unpacker."
    assert pd.already_text(lp.ImportReport(already=1)) == "1 was already in your presets."


# ---- delete ----------------------------------------------------------------------------------------------------------
def test_deleting_one_preset_is_at_once_and_undo_puts_the_file_back(actions_env):
    window, _results, _told, config = actions_env
    make_library(config)
    window.preset_library.refresh()
    panel, actions = window.presets_panel, window.preset_actions
    asked = []
    actions._confirm_delete = lambda *a: asked.append(a) or True
    mono = entry_named(window.preset_library.entries, "Mono")
    before = mono.path.read_bytes()
    panel.show()
    actions.delete("preset", mono)
    assert not asked and not mono.path.exists()  # no question for a single one
    assert "Mono" not in [e.name for e in window.preset_library.entries]
    assert panel.undo_strip.isVisibleTo(panel) and panel.undo_label.text() == "Deleted “Mono”"
    panel.undo_button.click()
    assert mono.path.read_bytes() == before and not panel.undo_strip.isVisibleTo(panel)
    assert "Mono" in [e.name for e in window.preset_library.entries]


def test_deleting_a_group_asks_first(actions_env):
    window, _results, _told, config = actions_env
    make_library(config)
    window.preset_library.refresh()
    actions = window.preset_actions
    asked = []
    answer = [False]
    actions._confirm_delete = lambda count, group: asked.append((count, group)) or answer[0]
    actions.delete("group", "Warm")
    assert asked == [(2, "Warm")] and len(window.preset_library.entries) == 3  # declined: nothing went
    answer[0] = True
    actions.delete("group", "Warm")
    assert [e.name for e in window.preset_library.entries] == ["Old school"]
    assert not (config / lp.LIBRARY_DIRNAME / "Warm").exists()
    assert deleted_text(window.presets_panel._undo) == "Deleted 2 presets"
    assert pd.delete_question(20, "Uplift Lux Collection") == \
        "Delete 20 presets in “Uplift Lux Collection”? Photos that already use them keep their look."
    assert "Delete 1 preset in" in pd.delete_question(1, "X")


def test_a_deleted_preset_leaves_photos_that_use_it_alone(env):
    panel, session, library, photos, _ = env
    warm = entry_named(entries(library), "Warm film")
    panel.apply_entry(warm)
    session.flush()
    library.delete([warm])
    assert session.settings.preset == "Warm film" and not session.settings.grade.is_default()
    assert panel.applied_entries() == []  # nothing to mark any more, but the look stays


# ---- export ----------------------------------------------------------------------------------------------------------
def test_export_the_preset_the_group_or_everything(actions_env, tmp_path):
    import zipfile

    window, _results, _told, config = actions_env
    make_library(config)
    window.preset_library.refresh()
    actions = window.preset_actions
    mono = entry_named(window.preset_library.entries, "Mono")
    offered = []
    pick = ["preset"]
    actions._ask_export = lambda choices, default: offered.append((choices, default)) or pick[0]
    dest = tmp_path / "out.zip"
    actions._ask_save_path = lambda: dest
    actions.export("preset", mono)
    assert offered[0] == ([("preset", "The selected preset"), ("group", "This group (2)"), ("all", "All presets (3)")],
                          "preset")
    assert zipfile.ZipFile(dest).namelist() == ["Warm/Mono.xmp"]
    pick[0] = "group"
    actions.export("group", "Warm")
    assert sorted(zipfile.ZipFile(dest).namelist()) == ["Warm/Mono.xmp", "Warm/Warm film.lrtemplate"]
    pick[0] = "all"
    actions.export("all", None)
    assert offered[-1][0] == [("all", "All presets (3)")] and len(zipfile.ZipFile(dest).namelist()) == 3
    pick[0] = None  # cancelled
    dest.unlink()
    actions.export("all", None)
    assert not dest.exists()


def test_export_dialog_wording(qapp):
    dialog = pd.ExportPresetsDialog([("preset", "The selected preset"), ("group", "This group (20)"),
                                     ("all", "All presets (7 588)")], "group")
    assert dialog.scope() == "group" and dialog.choice_texts()[2] == "All presets (7 588)"
    assert "fotothiki-presets.zip" in dialog.findChild(QLabel, "saveAs").text()
    assert dialog.note.text() == pd.EXPORT_NOTE
