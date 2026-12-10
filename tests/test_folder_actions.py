"""Renaming, creating and cutting / pasting folders: the state, the menus, the dialog and the bar.

``FolderActions._ask_name`` and the ``_tell`` methods are replaced where a dialog would open; nothing here
opens a real menu or dialog.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from conftest import wait_until
from fotothiki.core import folders
from fotothiki.core.backup_config import INCLUDED, NONE
from fotothiki.core.sidecar import sidecar_path
from fotothiki.ui.folder_actions import FolderActions
from fotothiki.ui.folder_dialogs import NameDialog
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.move_actions import MoveActions


@pytest.fixture
def told(monkeypatch):
    log: list = []
    monkeypatch.setattr(MoveActions, "_tell", lambda self, text, info: log.append((text, info)))
    monkeypatch.setattr(FolderActions, "_tell", lambda self, text, info: log.append((text, info)))
    return log


def make_window(qapp, state, tmp_path):
    """root ``lib`` with ``Trip`` (2 photos, a sidecar, ``Day 1`` with a photo), ``dest`` (empty) and ``other``."""
    root = tmp_path / "lib"
    trip = root / "Trip"
    (trip / "Day 1").mkdir(parents=True)
    (root / "dest").mkdir()
    (root / "other").mkdir()
    for folder, count in ((trip, 2), (trip / "Day 1", 1)):
        for i in range(count):
            Image.new("RGB", (80, 60), (40 * i, 90, 120)).save(folder / f"IMG_{i}.jpg")
    (trip / ".fotothiki").mkdir()
    (trip / ".fotothiki" / "IMG_0.jpg.json").write_text("{}")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(trip)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    return window, root, trip


def row_paths(window):
    panel = window.folder_panel
    out = []

    def walk(item):
        for r in range(item.rowCount()):
            child = item.child(r)
            path = child.data(Qt.ItemDataRole.UserRole)  # the panel's path role
            out.append(path)
            walk(child)

    for r in range(panel._model.rowCount()):
        walk(panel._model.item(r))
    return [p for p in out if p is not None]


def index_of(window, folder):
    return window.folder_panel._item_for(folder).index()


def menu_for(window, folder):
    return window.folder_panel._build_tree_menu(index_of(window, folder))


def entry(menu, name):
    return next((a for a in menu.actions() if a.objectName() == name), None)


def ask(monkeypatch, answer, seen=None):
    def fake(self, title, text, initial, check):
        if seen is not None:
            seen.append((title, text, initial, check))
        return answer

    monkeypatch.setattr(FolderActions, "_ask_name", fake)


# ---- AppState: a folder renamed or moved -----------------------------------------------------------------
def test_state_follows_a_renamed_folder(qapp, state, settings, tmp_path):
    window, root, trip = make_window(qapp, state, tmp_path)
    day = trip / "Day 1"
    state.open_folder(day)
    state.open_folder(root / "other")
    state.toggle_favorite(trip)
    state.toggle_favorite(day)
    state.toggle_favorite(root / "dest")
    state.set_cut([day / "IMG_0.jpg", root / "dest" / "x.jpg"])
    new = root / "Spain"
    trip.rename(new)
    state.folder_moved(trip, new)
    assert state.favorites == [new, new / "Day 1", root / "dest"]
    assert state.cut_paths == [new / "Day 1" / "IMG_0.jpg", root / "dest" / "x.jpg"]
    state.go_back()
    assert state.folder == new / "Day 1"
    state.go_back()
    assert state.folder == new  # the history followed too (the first entry was Trip itself)
    assert Path(settings.value("library/last_folder")) == new
    assert [Path(p) for p in settings.value("library/favorites")][0] == new


def test_open_folder_inside_is_reopened_without_history(qapp, state, tmp_path):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_folder(trip / "Day 1")
    back_before = list(state._back)
    seen = []
    state.folderChanged.connect(seen.append)
    new = root / "Spain"
    trip.rename(new)
    state.folder_moved(trip, new)
    assert seen == [new / "Day 1"] and state.folder == new / "Day 1"
    assert state._back == [new if p == trip else p for p in back_before]
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 1)
    assert window.folder_panel.selected_folder() == new / "Day 1"
    paths = row_paths(window)
    assert new in paths and trip not in paths


def test_the_cut_folder_is_replaced_by_a_photo_cut_and_back(qapp, state, tmp_path):
    window, root, trip = make_window(qapp, state, tmp_path)
    seen = []
    state.cutChanged.connect(lambda: seen.append((state.cut_folder, state.cut_paths)))
    state.set_cut_folder(root / "dest")
    assert seen == [(root / "dest", [])]
    state.set_cut([trip / "IMG_0.jpg"])
    assert state.cut_folder is None and seen[-1] == (None, [trip / "IMG_0.jpg"]) and len(seen) == 2
    state.set_cut_folder(root / "other")
    assert state.cut_paths == [] and state.cut_folder == root / "other" and len(seen) == 3
    state.set_cut_folder(None)
    assert state.cut_folder is None and len(seen) == 4


def test_a_trashed_or_vanished_folder_is_no_longer_cut(qapp, state, tmp_path):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.set_cut_folder(root / "dest")
    state.folder_trashed(root / "dest")
    assert state.cut_folder is None
    state.set_cut_folder(root / "other")
    (root / "other").rmdir()
    state.refresh_folders()
    assert state.cut_folder is None


# ---- the dialog -----------------------------------------------------------------------------------------
def test_the_dialog_shows_problems_live_and_guards_its_button(qapp, tmp_path):
    (tmp_path / "Trip").mkdir()
    (tmp_path / "Taken").mkdir()
    dialog = NameDialog("Rename folder", "Rename “Trip” to:", "Trip", lambda n: folders.rename_problem(tmp_path / "Trip", n))
    assert dialog.edit.selectedText() == "Trip" and dialog.ok_button.text() == "Rename"
    assert dialog.problem_text() == "" and dialog.ok_button.isEnabled()
    dialog.edit.setText("Taken")
    assert "already" in dialog.problem_text() and not dialog.ok_button.isEnabled()
    dialog.edit.setText("a/b")
    assert "/" in dialog.problem_text() and not dialog.ok_button.isEnabled()
    dialog.edit.setText("")
    assert dialog.problem_text() == "Type a name." and not dialog.ok_button.isEnabled()
    dialog.edit.setText("Spain")
    assert dialog.problem_text() == "" and dialog.ok_button.isEnabled() and dialog.name() == "Spain"
    dialog.edit.setText("Taken")
    dialog._accept()  # a refused name never closes the dialog
    assert dialog.result() != dialog.DialogCode.Accepted


# ---- rename ---------------------------------------------------------------------------------------------
def test_rename_from_the_menu(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    window.backup.include(trip)
    state.toggle_favorite(trip)
    seen = []
    ask(monkeypatch, "Spain", seen)
    rename = entry(menu_for(window, trip), "rename")
    assert rename.text() == "Rename…"
    rename.trigger()
    new = root / "Spain"
    assert seen[0][:3] == ("Rename folder", "Rename “Trip” to:", "Trip")
    assert new.is_dir() and not trip.exists() and (new / ".fotothiki" / "IMG_0.jpg.json").exists()
    assert state.folder == new and window.folder_panel.selected_folder() == new
    assert state.favorites == [new]
    assert window.backup.status(new) == INCLUDED and window.backup.status(trip) == NONE
    paths = row_paths(window)
    assert new in paths and trip not in paths
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    assert told == []


def test_rename_cancelled_or_unchanged_does_nothing(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    for answer in (None, "Trip"):
        ask(monkeypatch, answer)
        window.folder_actions.rename(trip)
        assert trip.is_dir() and state.folder == trip


def test_rename_refused_on_roots_and_error_reported(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    assert entry(menu_for(window, root), "rename") is None and entry(menu_for(window, root), "cut_folder") is None
    ask(monkeypatch, "Spain")
    window.folder_actions.rename(root)
    assert root.is_dir()

    def broken(a, b):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(folders.os, "rename", broken)
    window.folder_actions.rename(trip)
    assert trip.is_dir() and state.folder == trip and not (root / "Spain").exists()
    assert told[0][0] == "The folder Trip could not be renamed." and "Permission denied" in told[0][1]


def test_rename_in_single_view_returns_to_the_grid(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_photo(trip / "IMG_0.jpg")
    ask(monkeypatch, "Spain")
    window.folder_actions.rename(trip)
    assert state.view_mode == "grid" and state.folder == root / "Spain"


# ---- new folder -----------------------------------------------------------------------------------------
def test_new_folder_gets_a_free_name_and_opens(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    (root / "other" / "New folder").mkdir()
    seen = []
    ask(monkeypatch, "New folder 2", seen)
    new_action = entry(menu_for(window, root / "other"), "new_folder")
    assert new_action.text() == "New folder…"
    new_action.trigger()
    assert seen[0][0] == "New folder" and seen[0][1] == "New folder in “other”:" and seen[0][2] == "New folder 2"
    assert seen[0][3]("New folder") and not seen[0][3]("Fine")
    new = root / "other" / "New folder 2"
    assert new.is_dir() and state.folder == new and window.folder_panel.selected_folder() == new
    assert new in row_paths(window)


def test_new_folder_is_offered_on_roots_too(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    assert entry(menu_for(window, root), "new_folder") is not None
    ask(monkeypatch, "Fresh")
    window.folder_actions.new_folder(root)
    assert (root / "Fresh").is_dir() and state.folder == root / "Fresh"
    ask(monkeypatch, None)
    window.folder_actions.new_folder(root)
    assert sorted(p.name for p in root.iterdir()) == ["Fresh", "Trip", "dest", "other"]


# ---- cut ------------------------------------------------------------------------------------------------
def test_cut_folder_dims_the_row_and_shows_the_bar(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    tree = window.folder_panel._tree
    rect = tree.visualRect(index_of(window, trip))
    qapp.processEvents()
    def row_image():
        return tree.viewport().grab().toImage().copy(rect)

    before = row_image()
    seen = []
    state.cutChanged.connect(lambda: seen.append(1))
    cut = entry(menu_for(window, trip), "cut_folder")
    assert cut.text() == "Cut folder"
    cut.trigger()
    assert state.cut_folder == trip and seen
    qapp.processEvents()
    bar = window.content.move_bar
    assert bar.texts()[0] == "Folder Trip cut" and "Paste" in bar.texts()[1] and not bar.cancel_button.isHidden()
    assert row_image() != before  # the row is painted fainter
    bar.cancel_button.click()
    assert state.cut_folder is None and bar.isHidden()


def test_a_photo_cut_replaces_a_folder_cut_in_the_ui(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    window.mover.cut_folder_at(root / "dest")
    window.mover.cut([trip / "IMG_0.jpg"])
    assert state.cut_folder is None and window.content.move_bar.texts()[0] == "1 photo cut"
    window.mover.cut_folder_at(root / "dest")
    assert state.cut_paths == [] and window.content.move_bar.texts()[0] == "Folder dest cut"
    window.mover.cut_folder_at(root)  # a mapped folder cannot be cut
    assert state.cut_folder == root / "dest"


# ---- paste ----------------------------------------------------------------------------------------------
def test_paste_menu_entry_for_a_folder(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    window.mover.cut_folder_at(trip)
    paste = entry(menu_for(window, root / "dest"), "paste")
    assert paste.text() == "Paste folder Trip here" and paste.isEnabled()
    for folder in (trip, trip / "Day 1", root):  # itself, its child, its own parent
        paste = entry(menu_for(window, folder), "paste")
        assert not paste.isEnabled() and paste.toolTip()
    assert "inside itself" in entry(menu_for(window, trip), "paste").toolTip()
    assert "already there" in entry(menu_for(window, root), "paste").toolTip()
    favorites = window.folder_panel._build_favorites_menu(root / "dest")
    assert favorites.actions()[0].text() == "Paste folder Trip here" and favorites.actions()[0].isEnabled()
    asked = []
    window.folder_panel.pasteRequested.connect(asked.append)
    entry(menu_for(window, root / "dest"), "paste").trigger()  # (the window moves it)
    assert asked == [root / "dest"] and (root / "dest" / "Trip").is_dir()


def test_paste_moves_the_folder_and_the_open_folder_follows(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_folder(trip / "Day 1")
    state.toggle_favorite(trip)
    window.backup.include(trip)
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    new = root / "dest" / "Trip"
    assert new.is_dir() and not trip.exists()
    assert (new / ".fotothiki" / "IMG_0.jpg.json").exists() and (new / "Day 1" / "IMG_0.jpg").exists()
    assert state.folder == new / "Day 1" and state.cut_folder is None and state.favorites == [new]
    assert window.backup.status(new) == INCLUDED and window.backup.status(trip) == NONE
    assert window.folder_panel.selected_folder() == new / "Day 1"
    paths = row_paths(window)
    assert new in paths and trip not in paths
    bar = window.content.move_bar
    assert bar.texts() == ("Moved folder Trip", "to dest")
    assert not bar.undo_button.isHidden() and not bar.show_button.isHidden()
    assert told == []


def test_paste_with_ctrl_v_goes_into_the_open_folder(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_folder(root / "dest")
    window.mover.cut_folder_at(trip)
    window._paste_shortcut()
    assert (root / "dest" / "Trip").is_dir() and not trip.exists()


def test_a_taken_name_gets_a_number_and_the_bar_says_so(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    (root / "dest" / "Trip").mkdir()
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    assert (root / "dest" / "Trip-2" / "IMG_0.jpg").exists()
    assert window.content.move_bar.texts() == ("Moved folder Trip-2", "to dest · named Trip-2 because Trip was taken")


def test_show_opens_the_moved_folder_and_keeps_the_report(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_folder(root / "other")
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    bar = window.content.move_bar
    assert not bar.isHidden()
    bar.show_button.click()
    assert state.folder == root / "dest" / "Trip" and not bar.isHidden() and not bar.undo_button.isHidden()


def test_undo_moves_the_folder_back(qapp, state, tmp_path, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    state.open_folder(trip / "Day 1")
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    window.content.move_bar.undo_button.click()
    assert trip.is_dir() and not (root / "dest" / "Trip").exists()
    assert state.folder == trip / "Day 1"
    bar = window.content.move_bar
    assert bar.texts()[0] == "Moved back folder Trip" and bar.undo_button.isHidden()
    assert told == []


def test_a_folder_rename_drops_the_photo_undo(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    window.mover.cut([trip / "IMG_0.jpg"])
    window.mover.paste_into(root / "dest")
    assert window.mover.can_undo
    ask(monkeypatch, "Spain")
    window.folder_actions.rename(root / "other")
    assert not window.mover.can_undo and window.content.move_bar.isHidden()


def test_a_failed_move_says_so_and_leaves_the_folder(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)

    def broken(a, b):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(folders.os, "rename", broken)
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    assert trip.is_dir() and state.folder == trip and window.mover.mode == "cut"
    assert told == [("The folder Trip could not be moved.", "Permission denied\n\nIt is still where it was.")]


def test_something_left_behind_is_reported(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    result = folders.FolderMoveResult(trip, root / "dest" / "Trip", left_behind=True)
    monkeypatch.setattr(folders, "move_folder", lambda *a, **k: result)
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    assert "moved, but" in told[0][0] and str(trip) in told[0][1]


def cross_device(monkeypatch):
    real = os.rename

    def rename(a, b):
        if not str(a).endswith(folders.PART_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(a, b)

    monkeypatch.setattr(folders.os, "rename", rename)
    monkeypatch.setattr(folders, "same_drive", lambda a, b: False)


def test_another_drive_runs_on_the_thread_with_progress(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    cross_device(monkeypatch)
    window.mover.cut_folder_at(trip)
    window.mover.paste_into(root / "dest")
    assert window.mover.busy and window.mover.mode == "running"
    bar = window.content.move_bar
    seen = []
    window.mover.changed.connect(lambda: seen.append(bar.texts()))
    wait_until(qapp, lambda: not window.mover.busy)
    assert (root / "dest" / "Trip" / "Day 1" / "IMG_0.jpg").exists() and not trip.exists()
    assert state.folder == root / "dest" / "Trip"
    assert any(t[0] == "Moving Trip…" and "files" in t[1] for t in seen) or bar.texts()[0] == "Moved folder Trip"
    assert bar.texts()[0] == "Moved folder Trip" and told == []


def test_another_drive_can_be_cancelled(qapp, state, tmp_path, monkeypatch, told):
    window, root, trip = make_window(qapp, state, tmp_path)
    cross_device(monkeypatch)
    window.mover.cut_folder_at(trip)
    real_copy = folders.shutil.copy2

    def slow(src, dst):
        window.mover.cancel()  # Cancel is pressed during the first file
        return real_copy(src, dst)

    monkeypatch.setattr(folders.shutil, "copy2", slow)
    window.mover.paste_into(root / "dest")
    assert window.mover.busy
    assert window.content.move_bar.cancel_button.isHidden() is False
    wait_until(qapp, lambda: not window.mover.busy)
    assert trip.is_dir() and list((root / "dest").iterdir()) == []
    assert state.cut_folder == trip and state.folder == trip and told == []
    assert sidecar_path(trip / "IMG_0.jpg").parent.exists()
