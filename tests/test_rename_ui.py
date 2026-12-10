"""Renaming one photo: the menu, F2, the dialog, the bar and Undo.

``MoveActions._ask_rename`` and ``_tell`` are replaced where a dialog would open.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import load_edits, save_edits, sidecar_path
from fotothiki.ui.folder_dialogs import NameDialog
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.move_actions import MoveActions

CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture
def told(monkeypatch):
    log: list = []
    monkeypatch.setattr(MoveActions, "_tell", lambda self, text, info: log.append((text, info)))
    return log


def make_window(qapp, state, tmp_path):
    """IMG_0.jpg .. IMG_2.jpg, with IMG_1_edited.jpg and a sidecar for IMG_1.jpg."""
    root = tmp_path / "lib"
    folder = root / "photos"
    folder.mkdir(parents=True)
    for name in ("IMG_0.jpg", "IMG_1.jpg", "IMG_1_edited.jpg", "IMG_2.jpg"):
        Image.new("RGB", (80, 60), (40, 90, 120)).save(folder / name)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 4)
    state.set_sort(key="name", descending=False)
    return window, folder


def names(window):
    return [p.path.name for p in window.content.catalog.photos]


def answer(monkeypatch, value):
    asked = []
    monkeypatch.setattr(MoveActions, "_ask_rename", lambda self, photo: asked.append(photo) or value)
    return asked


def settle(qapp, window, expected):
    try:
        wait_until(qapp, lambda: not window.content.catalog.loading and names(window) == expected, timeout=3)
    except AssertionError:
        raise AssertionError(f"got {names(window)}")


def rename_action(window, row):
    grid = window.content.grid
    menu = grid.build_context_menu(grid.model().index(row))
    return next(a for a in menu.actions() if a.objectName() == "rename"), menu


def test_menu_item_sits_before_cut_and_is_greyed_for_several_photos(qapp, state, tmp_path):
    window, folder = make_window(qapp, state, tmp_path)
    window.content.grid.select_paths([folder / "IMG_0.jpg"])
    action, menu = rename_action(window, 0)
    ids = [a.objectName() for a in menu.actions() if a.objectName()]
    assert ids.index("reveal") < ids.index("rename") < ids.index("cut")
    assert action.text().startswith("Rename…") and "F2" in action.text() and action.isEnabled()
    window.content.grid.select_paths([folder / "IMG_0.jpg", folder / "IMG_2.jpg"])
    assert not rename_action(window, 0)[0].isEnabled()


def test_the_dialog_shows_the_suffix_and_the_files_live(qapp, state, tmp_path):
    window, folder = make_window(qapp, state, tmp_path)
    mover = window.mover
    seen = {}

    def fake_exec(self):
        seen["suffix"] = self.suffix.text()
        seen["name"] = self.name()
        seen["prompt"] = self.prompt.text()
        seen["selected"] = self.edit.selectedText()
        seen["first"] = self.files_text()
        self.edit.setText("Kayak")
        seen["typed"] = self.files_text()
        self.edit.setText("IMG_2")
        seen["problem"] = self.problem_text()
        seen["enabled"] = self.ok_button.isEnabled()
        self.edit.setText("Kayak")
        return self.DialogCode.Accepted

    NameDialog.exec = fake_exec
    try:
        mover.rename_photo(folder / "IMG_1_edited.jpg")
    finally:
        del NameDialog.exec
    assert seen["suffix"] == "_edited.jpg" and seen["name"] == "IMG_1" and seen["selected"] == "IMG_1"
    assert seen["prompt"] == "Rename “IMG_1_edited.jpg” to:"
    assert seen["first"].splitlines()[0] == "These files are renamed:"
    assert seen["typed"].splitlines()[1:] == ["IMG_1.jpg → Kayak.jpg", "IMG_1_edited.jpg → Kayak_edited.jpg"]
    assert seen["problem"] == "IMG_2.jpg is already in this folder." and not seen["enabled"]
    assert sorted(p.name for p in folder.glob("*.jpg")) == ["IMG_0.jpg", "IMG_2.jpg", "Kayak.jpg", "Kayak_edited.jpg"]


def test_rename_moves_partners_and_sidecar_keeps_selection_and_shows_the_bar(qapp, state, tmp_path, monkeypatch, told):
    window, folder = make_window(qapp, state, tmp_path)
    window.content.grid.select_paths([folder / "IMG_1.jpg"])
    answer(monkeypatch, "Kayak")
    window.mover.rename_selected()
    settle(qapp, window, ["IMG_0.jpg", "IMG_2.jpg", "Kayak.jpg", "Kayak_edited.jpg"])
    assert not told
    assert sidecar_path(folder / "IMG_1.jpg").exists() is False
    assert load_edits(folder / "Kayak.jpg").exposure == 0.5
    assert state.selection == [folder / "Kayak.jpg"]
    bar = window.content.move_bar
    assert bar.texts() == ("Renamed 2 files", "to Kayak")
    assert bar.undo_button.isVisibleTo(bar) and not bar.show_button.isVisibleTo(bar)


def test_undo_renames_everything_back(qapp, state, tmp_path, monkeypatch, told):
    window, folder = make_window(qapp, state, tmp_path)
    window.content.grid.select_paths([folder / "IMG_1.jpg"])
    answer(monkeypatch, "Kayak")
    window.mover.rename_selected()
    settle(qapp, window, ["IMG_0.jpg", "IMG_2.jpg", "Kayak.jpg", "Kayak_edited.jpg"])
    QTest.keyClick(window.content.grid, Qt.Key.Key_Z, CTRL)
    settle(qapp, window, ["IMG_0.jpg", "IMG_1.jpg", "IMG_1_edited.jpg", "IMG_2.jpg"])
    assert load_edits(folder / "IMG_1.jpg").exposure == 0.5 and not sidecar_path(folder / "Kayak.jpg").exists()
    assert state.selection == [folder / "IMG_1.jpg"]
    assert window.content.move_bar.texts()[0] == "Renamed back 2 files"
    assert not window.mover.can_undo


def test_f2_in_the_grid_needs_exactly_one_photo(qapp, state, tmp_path, monkeypatch):
    window, folder = make_window(qapp, state, tmp_path)
    asked = answer(monkeypatch, None)
    grid = window.content.grid
    grid.select_paths([folder / "IMG_0.jpg", folder / "IMG_2.jpg"])
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_F2)
    assert asked == []
    grid.select_paths([folder / "IMG_2.jpg"])
    QTest.keyClick(grid, Qt.Key.Key_F2)
    assert asked == [folder / "IMG_2.jpg"]
    assert (folder / "IMG_2.jpg").exists()  # cancelled: nothing changed


def test_f2_in_the_single_view_renames_the_open_photo_and_it_stays_open_with_its_edits(
        qapp, state, tmp_path, monkeypatch, told):
    window, folder = make_window(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    window.session.update(contrast=25)  # pending: not saved yet
    answer(monkeypatch, "Kayak")
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_F2)
    settle(qapp, window, ["IMG_0.jpg", "IMG_2.jpg", "Kayak.jpg", "Kayak_edited.jpg"])
    assert state.view_mode == "single" and state.current_photo == folder / "Kayak.jpg"
    assert window.session.photo == folder / "Kayak.jpg" and window.session.settings.contrast == 25
    window.session.flush()
    assert load_edits(folder / "Kayak.jpg").contrast == 25 and load_edits(folder / "Kayak.jpg").exposure == 0.5
    assert not sidecar_path(folder / "IMG_1.jpg").exists()


def test_f2_is_not_ours_in_a_text_field_or_while_a_tool_is_open(qapp, state, tmp_path, monkeypatch):
    window, folder = make_window(qapp, state, tmp_path)
    asked = answer(monkeypatch, None)
    state.open_photo(folder / "IMG_1.jpg")
    state.set_crop_mode(True)
    window.mover.rename_shown_or_selected()
    assert asked == [] and not window.mover._rename_shortcut.isEnabled()
    state.set_crop_mode(False)
    monkeypatch.setattr(MoveActions, "_typing", staticmethod(lambda: True))
    window.mover.rename_shown_or_selected()
    assert asked == []


def test_filmstrip_menu_offers_rename(qapp, state, tmp_path, monkeypatch):
    window, folder = make_window(qapp, state, tmp_path)
    asked = answer(monkeypatch, None)
    state.open_photo(folder / "IMG_0.jpg")
    strip = window.content.filmstrip
    menu = strip.build_context_menu(strip.model().index(3))
    action = next(a for a in menu.actions() if a.objectName() == "rename")
    action.trigger()
    assert asked == [window.content.catalog.photos[3].path]


def test_a_failure_tells_the_user_and_changes_nothing(qapp, state, tmp_path, monkeypatch, told):
    window, folder = make_window(qapp, state, tmp_path)
    window.content.grid.select_paths([folder / "IMG_1.jpg"])
    answer(monkeypatch, "Kayak")
    (folder / "Kayak_edited.jpg").write_bytes(b"x")  # appeared after the dialog checked
    monkeypatch.setattr("fotothiki.core.rename.problem", lambda photo, name: "")
    window.mover.rename_selected()
    assert told and told[0][0] == "The photo could not be renamed."
    assert (folder / "IMG_1.jpg").exists() and (folder / "IMG_1_edited.jpg").exists()
    assert (folder / "Kayak_edited.jpg").read_bytes() == b"x"
    assert not (folder / "Kayak.jpg").exists()
