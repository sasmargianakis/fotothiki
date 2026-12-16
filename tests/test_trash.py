"""Delete: photos and folders go to the (fake) Trash after a question; nothing is ever deleted for good."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QMessageBox

from conftest import wait_until
from fotothiki import trash
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import save_edits, sidecar_path
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.trash_actions import TrashActions

REAL_MOVE_TO_TRASH = trash.move_to_trash  # the autouse fake replaces it in every test
DELETE_KEYS = (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)


@pytest.fixture
def asked(monkeypatch):
    """Answers the confirmation (``asked.answer``) and records the texts; failures are recorded in ``told``."""

    class Log:
        answer = True
        questions: list = []
        told: list = []

    log = Log()
    log.questions, log.told = [], []
    monkeypatch.setattr(TrashActions, "_ask", lambda self, text, info: (log.questions.append((text, info)), log.answer)[1])
    monkeypatch.setattr(TrashActions, "_tell", lambda self, text, info: log.told.append((text, info)))
    return log


def make_window(qapp, state, tmp_path, count=4):
    folder = tmp_path / "photos"
    folder.mkdir()
    for i in range(count):
        Image.new("RGB", (80, 60), (40 * i, 90, 120)).save(folder / f"IMG_{i}.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    state.set_sort(key="name", descending=False)
    return window, folder


def names(window):
    return [p.path.name for p in window.content.catalog.photos]


def select(window, *files):
    window.content.grid.select_paths([f for f in files])


def test_real_helper_reports_failure_and_never_deletes(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(trash.QFile, "moveToTrash", staticmethod(lambda p: (seen.append(p), False)[1]))
    victim = tmp_path / "keep.txt"
    victim.write_text("x")
    assert REAL_MOVE_TO_TRASH(victim) is False
    assert victim.exists() and seen == [str(victim)]


@pytest.mark.parametrize("key", DELETE_KEYS)
def test_keys_in_the_grid_trash_the_selection_and_select_the_next(qapp, state, tmp_path, asked, fake_trash, key):
    window, folder = make_window(qapp, state, tmp_path, count=5)
    grid = window.content.grid
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg")
    grid.setFocus()
    QTest.keyClick(grid, key)
    assert asked.questions[-1][0] == "Move 2 photos to the Trash?"
    assert names(window) == ["IMG_0.jpg", "IMG_3.jpg", "IMG_4.jpg"]
    assert not (folder / "IMG_1.jpg").exists() and (folder / "IMG_3.jpg").exists()
    assert state.selection == [folder / "IMG_3.jpg"]
    assert len(fake_trash.moved) == 2
    window.shutdown()


def test_deleting_the_last_photo_selects_the_one_before(qapp, state, tmp_path, asked):
    window, folder = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_3.jpg")
    window.content.grid.setFocus()
    QTest.keyClick(window.content.grid, Qt.Key.Key_Delete)
    assert asked.questions[-1][0] == "Move IMG_3.jpg to the Trash?"
    assert state.selection == [folder / "IMG_2.jpg"]
    window.shutdown()


def test_cancel_does_nothing(qapp, state, tmp_path, asked, fake_trash):
    asked.answer = False
    window, folder = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_1.jpg")
    window.content.grid.setFocus()
    QTest.keyClick(window.content.grid, Qt.Key.Key_Delete)
    assert asked.questions and fake_trash.moved == []
    assert len(names(window)) == 4 and state.selection == [folder / "IMG_1.jpg"]
    window.shutdown()


def test_nothing_selected_does_nothing(qapp, state, tmp_path, asked):
    window, _folder = make_window(qapp, state, tmp_path)
    window.content.grid.clearSelection()
    window.content.grid.setFocus()
    QTest.keyClick(window.content.grid, Qt.Key.Key_Delete)
    assert asked.questions == []
    window.shutdown()


def test_the_sidecar_goes_with_the_photo(qapp, state, tmp_path, asked, fake_trash):
    window, folder = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=20))
    side = sidecar_path(folder / "IMG_1.jpg")
    assert side.exists()
    select(window, folder / "IMG_1.jpg")
    window.trash.delete_selection()
    assert fake_trash.moved == [folder / "IMG_1.jpg", side]
    assert not side.exists() and not side.parent.exists()  # the emptied .fotothiki folder is tidied away
    assert "edits" in asked.questions[-1][1]
    window.shutdown()


def test_partial_failure_keeps_the_failed_photo_and_says_so(qapp, state, tmp_path, asked, fake_trash):
    window, folder = make_window(qapp, state, tmp_path)
    fake_trash.refuse.add("IMG_1.jpg")
    select(window, folder / "IMG_0.jpg", folder / "IMG_1.jpg")
    window.trash.delete_selection()
    assert names(window) == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"]
    assert (folder / "IMG_1.jpg").exists()
    assert len(asked.told) == 1 and "IMG_1.jpg" in asked.told[0][1] and "1 photo " in asked.told[0][0]
    window.shutdown()


def test_single_view_advances_and_leaves_when_empty(qapp, state, tmp_path, asked):
    window, folder = make_window(qapp, state, tmp_path, count=2)
    state.open_photo(folder / "IMG_0.jpg")
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_Backspace)
    assert asked.questions[-1][0] == "Move IMG_0.jpg to the Trash?"
    assert state.view_mode == "single" and state.current_photo == folder / "IMG_1.jpg"
    state.set_full_view(True)
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_Delete)
    assert state.view_mode == "grid" and not state.full_view
    assert names(window) == [] and state.selection == []
    window.shutdown()


def test_single_view_last_photo_steps_back(qapp, state, tmp_path, asked):
    window, folder = make_window(qapp, state, tmp_path, count=3)
    state.open_photo(folder / "IMG_2.jpg")
    window.trash.delete_shown_or_selected()
    assert state.current_photo == folder / "IMG_1.jpg"
    window.shutdown()


def test_remove_tool_keeps_deleting_spots(qapp, state, tmp_path, asked, fake_trash):
    window, folder = make_window(qapp, state, tmp_path)
    state.open_photo(folder / "IMG_1.jpg")
    state.set_remove_mode(True)
    for key in DELETE_KEYS:
        QTest.keyClick(window.content.photo_view, key)
    assert asked.questions == [] and fake_trash.moved == []
    assert state.current_photo == folder / "IMG_1.jpg"
    state.set_remove_mode(False)
    state.set_crop_mode(True)
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_Delete)
    assert asked.questions == []
    window.shutdown()


def test_a_text_field_keeps_the_key(qapp, state, tmp_path, asked):
    window, folder = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_1.jpg")
    field = window.findChildren(QLineEdit)[0]
    field.setFocus()
    qapp.processEvents()
    assert qapp.focusWidget() is field
    QTest.keyClick(field, Qt.Key.Key_Backspace)
    assert asked.questions == []
    window.shutdown()


def test_context_menu_has_move_to_trash(qapp, state, tmp_path, asked, fake_trash):
    window, folder = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    select(window, folder / "IMG_2.jpg")
    menu = grid.build_context_menu(grid.model().index(2))
    action = next(a for a in menu.actions() if a.objectName() == "trash")
    assert action.text() == "Move to Trash…"
    action.trigger()
    assert fake_trash.moved == [folder / "IMG_2.jpg"]
    window.shutdown()


def test_the_question_is_a_message_box_with_move_to_trash_as_default(qapp, state, tmp_path, monkeypatch):
    window, _folder = make_window(qapp, state, tmp_path)
    seen = {}

    def fake_exec(self):
        seen["default"] = self.defaultButton().text()
        seen["buttons"] = sorted(b.text() for b in self.buttons())
        seen["text"] = self.text()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    assert window.trash._ask("Move X to the Trash?", "info") is False
    assert seen == {"default": "Move to Trash", "buttons": ["Cancel", "Move to Trash"], "text": "Move X to the Trash?"}
    window.shutdown()


# ---- folders ------------------------------------------------------------------------------------
def make_tree(qapp, state, tmp_path):
    root = tmp_path / "lib"
    (root / "trip" / "day1").mkdir(parents=True)
    (root / "other").mkdir()
    for where in (root / "trip", root / "trip" / "day1", root / "other"):
        Image.new("RGB", (40, 30)).save(where / "a.jpg")
    Image.new("RGB", (40, 30)).save(root / "trip" / "day1" / "b.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    qapp.processEvents()
    return window, root


def menu_for(window, path):
    panel = window.folder_panel
    item = panel._item_for(path)
    return panel._build_tree_menu(item.index())


def test_folder_menu_item_is_for_subfolders_only(qapp, state, tmp_path):
    window, root = make_tree(qapp, state, tmp_path)
    assert "Move to Trash…" in [a.text() for a in menu_for(window, root / "trip").actions()]
    assert "Move to Trash…" not in [a.text() for a in menu_for(window, root).actions()]
    window.shutdown()


def test_folder_delete_goes_to_the_trash_and_opens_the_parent(qapp, state, tmp_path, asked, fake_trash):
    window, root = make_tree(qapp, state, tmp_path)
    trip, day1 = root / "trip", root / "trip" / "day1"
    state.open_folder(day1)
    state.toggle_favorite(day1)
    state.toggle_favorite(root / "other")
    state.open_folder(root / "other")
    state.open_folder(day1)
    action = next(a for a in menu_for(window, trip).actions() if a.objectName() == "trash")
    action.trigger()
    question, info = asked.questions[-1]
    assert "trip" in question and "3 photos" in info and "subfolders" in info
    assert fake_trash.moved == [trip] and not trip.exists()
    assert state.folder == root
    assert state.favorites == [root / "other"]
    assert all(trip != p and trip not in p.parents for p in state._back + state._forward)
    assert window.folder_panel._item_for(trip) is None  # the row is gone from the tree
    assert [p.name for p in window.folder_panel._model.item(0) and
            [window.folder_panel._model.item(0).child(r).data(Qt.ItemDataRole.UserRole)
             for r in range(window.folder_panel._model.item(0).rowCount())]] == ["other"]
    window.shutdown()


def test_folder_delete_cancel_and_failure(qapp, state, tmp_path, asked, fake_trash):
    window, root = make_tree(qapp, state, tmp_path)
    state.open_folder(root / "trip")
    asked.answer = False
    window.trash.delete_folder(root / "trip")
    assert fake_trash.moved == [] and (root / "trip").exists() and state.folder == root / "trip"
    asked.answer = True
    fake_trash.refuse.add("trip")
    window.trash.delete_folder(root / "trip")
    assert (root / "trip").exists() and state.folder == root / "trip" and len(asked.told) == 1
    window.trash.delete_folder(root)  # a mapped root is never offered, and never trashed
    assert root.exists() and len(asked.questions) == 2
    window.shutdown()


def test_photos_and_folders_on_the_storage_only_are_never_trashed_or_moved(qapp, state, tmp_path, asked, fake_trash,
                                                                          monkeypatch):
    """A photo shown from its preview, or a folder holding one: nothing of it is here, and moving its settings
    files would undo its edits on every device. Each action says why and changes nothing."""
    from fotothiki.core import cloud, preview
    from fotothiki.ui.folder_actions import FolderActions
    from fotothiki.ui.move_actions import MoveActions

    window, folder = make_window(qapp, state, tmp_path, count=2)
    original = tmp_path / "away.jpg"
    Image.new("RGB", (80, 60), (200, 10, 10)).save(original)
    (tmp_path / "p.png").write_bytes(preview.make(original))
    cloud.set_shown(tmp_path, {"photos/away.jpg": str(tmp_path / "p.png"), "Elsewhere/far.jpg": str(tmp_path / "p.png")})
    try:
        told = []
        monkeypatch.setattr(MoveActions, "_tell", lambda self, text, info: told.append(text))
        monkeypatch.setattr(FolderActions, "_tell", lambda self, text, info: told.append(text))
        away = folder / "away.jpg"
        window.trash.delete_photos([folder / "IMG_0.jpg", away])
        assert asked.told[-1][0] == "away.jpg is on the storage only, so it cannot be moved to the Trash here."
        assert asked.questions == [] and fake_trash.moved == [] and (folder / "IMG_0.jpg").exists()
        window.trash.delete_folder(folder)
        assert asked.told[-1][0].startswith("“photos” holds photos that are on the storage only")
        window.mover.cut([away])
        window.mover.rename_photo(away)
        window.mover.move_to([folder / "IMG_1.jpg"], tmp_path / "Elsewhere")  # a folder that is not here
        window.folder_actions.rename(folder)
        assert told == [
            "away.jpg is on the storage only, so it cannot be moved here.",
            "away.jpg is on the storage only, so it cannot be renamed here.",
            "“Elsewhere” is on the storage only, so nothing can be moved into it here.",
            "“photos” holds photos that are on the storage only, so it cannot be renamed here.",
        ]
        assert state.cut_paths == [] and sorted(p.name for p in folder.iterdir()) == ["IMG_0.jpg", "IMG_1.jpg"]
    finally:
        cloud.set_shown(None, {})
