"""Moving photos: Cut and Paste, drag and drop onto folders, Undo, the bar and the keys.

``MoveActions._tell`` is replaced where a message would open, and nothing here starts a real drag or opens
a real menu; drops are delivered to the folder panel as events.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from conftest import wait_until
from fotothiki.core import move
from fotothiki.core.backup_config import FolderRef
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import save_edits, sidecar_path
from fotothiki.state import AppState
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.move_actions import MoveActions
from fotothiki.ui.photo_grid import PHOTOS_MIME

CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture
def told(monkeypatch):
    log: list = []
    monkeypatch.setattr(MoveActions, "_tell", lambda self, text, info: log.append((text, info)))
    return log


def make_window(qapp, state, tmp_path, count=5):
    """Photos IMG_0.. in ``tmp_path/photos``, empty folders ``dest`` and ``other`` next to them under one root."""
    root = tmp_path / "lib"
    folder = root / "photos"
    folder.mkdir(parents=True)
    (root / "dest").mkdir()
    (root / "other").mkdir()
    for i in range(count):
        Image.new("RGB", (80, 60), (40 * i, 90, 120)).save(folder / f"IMG_{i}.jpg")
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    state.set_sort(key="name", descending=False)
    return window, folder, root


def names(window):
    return [p.path.name for p in window.content.catalog.photos]


def select(window, *files):
    window.content.grid.select_paths(list(files))


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_file())


# ---- cut ----------------------------------------------------------------------------------------------
def test_cut_marks_the_selection_and_the_grid_dims_it(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg")
    cell = grid.visualRect(grid.model().index(1))
    before = grid.viewport().grab().toImage().pixelColor(cell.left() + 2, cell.top() + 2)
    seen = []
    state.cutChanged.connect(lambda: seen.append(state.cut_paths))
    menu = grid.build_context_menu(grid.model().index(1))
    next(a for a in menu.actions() if a.objectName() == "cut").trigger()
    assert state.cut_paths == [folder / "IMG_1.jpg", folder / "IMG_2.jpg"] and len(seen) == 1
    delegate = grid.itemDelegate()
    assert delegate.is_dimmed(folder / "IMG_1.jpg") and not delegate.is_dimmed(folder / "IMG_0.jpg")
    qapp.processEvents()
    after = grid.viewport().grab().toImage().pixelColor(cell.left() + 2, cell.top() + 2)
    assert after != before  # the dimmed cell is painted fainter
    assert names(window) == [f"IMG_{i}.jpg" for i in range(5)]  # nothing moved yet
    assert window.content.move_bar.texts()[0] == "2 photos cut"
    assert "Paste" in window.content.move_bar.texts()[1]


def test_menu_text_counts_the_photos_and_shows_the_key(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    key = "\t" + QKeySequence(QKeySequence.StandardKey.Cut).toString(QKeySequence.SequenceFormat.NativeText)
    select(window, folder / "IMG_1.jpg")
    cut = next(a for a in grid.build_context_menu(grid.model().index(1)).actions() if a.objectName() == "cut")
    assert cut.text() == "Cut" + key
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg", folder / "IMG_3.jpg")
    cut = next(a for a in grid.build_context_menu(grid.model().index(1)).actions() if a.objectName() == "cut")
    assert cut.text() == "Cut 3 photos" + key


def test_cutting_again_replaces_and_cancel_clears(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    window.mover.cut([folder / "IMG_0.jpg"])
    window.mover.cut([folder / "IMG_3.jpg", folder / "IMG_4.jpg"])
    assert state.cut_paths == [folder / "IMG_3.jpg", folder / "IMG_4.jpg"]
    window.content.move_bar.cancel_button.click()
    assert state.cut_paths == [] and window.content.move_bar.isHidden()


def test_ctrl_x_cuts_the_selection_and_the_open_photo(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    select(window, folder / "IMG_2.jpg")
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_X, CTRL)
    assert state.cut_paths == [folder / "IMG_2.jpg"]
    state.open_photo(folder / "IMG_3.jpg")
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_X, CTRL)
    assert state.cut_paths == [folder / "IMG_3.jpg"]


def test_ctrl_x_is_not_ours_in_a_text_field_or_while_a_tool_is_open(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_2.jpg")
    field = window.findChild(QLineEdit)
    field.setFocus()
    qapp.processEvents()
    if isinstance(QApplication.focusWidget(), QLineEdit):
        window.mover.cut_shown_or_selected()
        assert state.cut_paths == []
    field.clearFocus()
    state.open_photo(folder / "IMG_1.jpg")
    state.set_crop_mode(True)
    assert not window.mover._cut_shortcut.isEnabled()
    window.mover.cut_shown_or_selected()
    assert state.cut_paths == []
    state.set_crop_mode(False)
    assert window.mover._cut_shortcut.isEnabled()


def test_escape_cancels_a_cut_in_the_grid_only(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    window.mover.cut([folder / "IMG_0.jpg"])
    assert window.mover._esc_shortcut.isEnabled()
    state.open_photo(folder / "IMG_1.jpg")
    assert not window.mover._esc_shortcut.isEnabled()  # the photo's own Esc leaves the single view
    state.show_grid()
    assert window.mover._esc_shortcut.isEnabled()
    window.mover._escape()
    assert state.cut_paths == []
    assert not window.mover._esc_shortcut.isEnabled()


# ---- the folder menus ----------------------------------------------------------------------------------
def index_of(window, folder):
    return window.folder_panel._item_for(folder).index()


def test_paste_in_the_tree_menu(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    panel = window.folder_panel
    menu = panel._build_tree_menu(index_of(window, root / "dest"))
    assert "paste" not in [a.objectName() for a in menu.actions()]  # nothing is cut: no Paste at all
    window.mover.cut([folder / "IMG_1.jpg", folder / "IMG_2.jpg"])
    menu = panel._build_tree_menu(index_of(window, root / "dest"))
    assert menu.actions()[0].text() == "Paste 2 photos here" and menu.actions()[0].isEnabled()
    assert menu.actions()[1].isSeparator()
    menu = panel._build_tree_menu(index_of(window, folder))
    assert not menu.actions()[0].isEnabled()  # the folder they are in
    asked = []
    panel.pasteRequested.connect(asked.append)
    panel._build_tree_menu(index_of(window, root / "dest")).actions()[0].trigger()
    assert asked == [root / "dest"]


def test_paste_in_the_favorites_menu(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    state.toggle_favorite(root / "dest")
    panel = window.folder_panel
    menu = panel._build_favorites_menu(root / "dest")
    assert [a.text() for a in menu.actions()] == ["Remove from favorites", "Rename…", "Cut folder"]
    window.mover.cut([folder / "IMG_1.jpg"])
    assert panel._build_favorites_menu(root / "dest").actions()[0].isEnabled()
    assert panel._build_favorites_menu(root / "dest").actions()[0].text() == "Paste 1 photo here"


def test_no_paste_on_a_drive_that_is_away(qapp, settings, tmp_path):
    away = FolderRef(Path("/Volumes/GONE/Archive"), "uuid-gone", "GONE", "Archive")
    settings.setValue("library/root_refs", json.dumps([away.to_dict()]))
    state = AppState(settings, drives=state_drives())
    window = MainWindow(state)
    menu = window.folder_panel._build_tree_menu(window.folder_panel._model.item(0).index())
    assert all(a.objectName() != "paste" for a in menu.actions())
    window.mover.move_to([tmp_path / "x.jpg"], away.path)  # nothing happens, nothing is looked at
    assert window.mover.mode == ""


def state_drives():
    from fotothiki.drives import VolumeMonitor

    return VolumeMonitor(lambda: [], watch=False)


# ---- paste ----------------------------------------------------------------------------------------------
def test_paste_moves_files_and_sidecars_and_the_selection_moves_on(qapp, state, tmp_path, told):
    window, folder, root = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg")
    window.mover.cut_selection()
    window.mover.paste_into(root / "dest")
    assert listing(root / "dest") == ["IMG_1.jpg", "IMG_2.jpg"]
    assert listing(folder) == ["IMG_0.jpg", "IMG_3.jpg", "IMG_4.jpg"]
    assert sidecar_path(root / "dest" / "IMG_1.jpg").exists() and not sidecar_path(folder / "IMG_1.jpg").exists()
    assert names(window) == ["IMG_0.jpg", "IMG_3.jpg", "IMG_4.jpg"]
    assert state.selection == [folder / "IMG_3.jpg"]
    assert state.cut_paths == [] and told == []
    assert window.mover.mode == "done"
    bar = window.content.move_bar
    assert bar.texts() == ("Moved 2 photos", "to dest")
    assert not bar.undo_button.isHidden() and not bar.show_button.isHidden() and not bar.close_button.isHidden()


def test_pasting_into_the_folder_they_are_in_does_nothing(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    window.mover.cut([folder / "IMG_1.jpg"])
    window.mover.paste_into(folder)
    assert names(window) == [f"IMG_{i}.jpg" for i in range(5)]
    assert window.mover.report is None and state.cut_paths == [folder / "IMG_1.jpg"]
    window.mover.paste_into(folder / "no-such-folder")
    assert window.mover.report is None


def test_names_that_are_taken_are_renamed_and_the_bar_says_so(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    Image.new("RGB", (10, 10)).save(root / "dest" / "IMG_1.jpg")
    window.mover.move_to([folder / "IMG_1.jpg", folder / "IMG_2.jpg"], root / "dest")
    assert listing(root / "dest") == ["IMG_1-2.jpg", "IMG_1.jpg", "IMG_2.jpg"]
    assert window.content.move_bar.texts() == ("Moved 2 photos", "to dest · 1 renamed because its name was taken")


def test_the_bar_names_the_folder_below_its_mapped_root(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    (root / "dest" / "Holiday2026").mkdir()
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest" / "Holiday2026")
    assert window.content.move_bar.texts() == ("Moved 1 photo", "to dest / Holiday2026")


def test_show_opens_the_target_folder(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    window.content.move_bar.show_button.click()
    assert state.folder == root / "dest"
    wait_until(qapp, lambda: not window.content.catalog.loading and names(window) == ["IMG_1.jpg"])


def test_single_view_opens_the_neighbour_or_goes_back_to_the_grid(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path, count=3)
    state.open_photo(folder / "IMG_1.jpg")
    window.mover.cut_shown_or_selected()
    assert state.cut_paths == [folder / "IMG_1.jpg"]
    window.mover.paste_into(root / "dest")
    assert state.view_mode == "single" and state.current_photo == folder / "IMG_2.jpg"
    window.mover.move_to([folder / "IMG_0.jpg", folder / "IMG_2.jpg"], root / "dest")
    assert state.view_mode == "grid" and state.selection == []


def test_paste_into_the_open_folder_reads_it_again_and_selects_the_photos(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    window.mover.cut([folder / "IMG_1.jpg", folder / "IMG_2.jpg"])
    state.open_folder(root / "dest")
    wait_until(qapp, lambda: not window.content.catalog.loading and names(window) == [])
    window.mover.paste_into_open()
    wait_until(qapp, lambda: not window.content.catalog.loading and names(window) == ["IMG_1.jpg", "IMG_2.jpg"])
    assert sorted(state.selection) == [root / "dest" / "IMG_1.jpg", root / "dest" / "IMG_2.jpg"]


def test_with_subfolders_on_a_move_inside_the_open_folder_reads_it_again(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    state.open_folder(root)
    state.set_include_subfolders(True)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.catalog.total == 5)
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    wait_until(qapp, lambda: not window.content.catalog.loading
               and sorted(p.path for p in window.content.catalog.photos).count(root / "dest" / "IMG_1.jpg") == 1)
    assert window.content.catalog.total == 5  # still all there, one under its new folder


def test_failures_are_listed_and_the_files_stay(qapp, state, tmp_path, told, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path, count=8)
    real = move._move_file

    def refuse(source, target):
        if source.name in {f"IMG_{i}.jpg" for i in range(1, 7)}:
            raise PermissionError(13, "denied", str(source))
        real(source, target)

    monkeypatch.setattr(move, "_move_file", refuse)
    window.mover.move_to([folder / f"IMG_{i}.jpg" for i in range(8)], root / "dest")
    assert listing(root / "dest") == ["IMG_0.jpg", "IMG_7.jpg"]
    (text, info), = told
    assert text == "6 photos could not be moved."
    assert info == "IMG_1.jpg, IMG_2.jpg, IMG_3.jpg, IMG_4.jpg, IMG_5.jpg and 1 more\n\nThey are still where they were."
    assert names(window) == [f"IMG_{i}.jpg" for i in range(1, 7)]


def test_a_photo_whose_edits_cannot_move_stays_and_the_message_says_why(qapp, state, tmp_path, told, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    real = move._move_file

    def refuse(source, target):
        if source.parent.name == ".fotothiki":
            raise PermissionError(13, "Permission denied", str(source))
        real(source, target)

    monkeypatch.setattr(move, "_move_file", refuse)
    window.mover.move_to([folder / "IMG_1.jpg", folder / "IMG_2.jpg"], root / "dest")
    assert listing(root / "dest") == ["IMG_2.jpg"]
    assert sidecar_path(folder / "IMG_1.jpg").is_file() and (folder / "IMG_1.jpg").is_file()
    (text, info), = told
    assert text == "1 photo could not be moved."
    assert "IMG_1.jpg: its edits could not be moved: Permission denied" in info
    assert window.mover.report is not None and len(window.mover.report.moved) == 1  # Undo covers IMG_2 only


def test_a_photo_that_moved_without_its_edits_is_named_with_where_they_are(qapp, state, tmp_path, told, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    real = move._move_file

    def refuse(source, target):
        if source.parent.name == ".fotothiki" or target == folder / "IMG_1.jpg":
            raise PermissionError(13, "Permission denied", str(source))
        real(source, target)

    monkeypatch.setattr(move, "_move_file", refuse)
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    (text, info), = told
    assert text == "1 photo moved without its edits."
    assert f"IMG_1.jpg is now in {root / 'dest'}" in info
    assert str(sidecar_path(folder / "IMG_1.jpg")) in info
    assert window.mover.report is not None and window.mover.can_undo


def test_nothing_moves_when_everything_fails(qapp, state, tmp_path, told, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    monkeypatch.setattr(move, "_move_file", lambda s, t: (_ for _ in ()).throw(PermissionError(13, "no", str(s))))
    window.mover.cut([folder / "IMG_1.jpg"])
    window.mover.paste_into(root / "dest")
    assert told and window.mover.report is None
    assert state.cut_paths == [folder / "IMG_1.jpg"]  # still cut: it can be pasted again
    assert len(names(window)) == 5


# ---- keys -------------------------------------------------------------------------------------------------
def test_ctrl_v_pastes_the_photos_while_a_cut_waits_else_the_edit_settings(qapp, state, tmp_path, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    edits = []
    monkeypatch.setattr(window.bottom_bar, "paste_edits", lambda: edits.append(1))
    grid = window.content.grid
    grid.setFocus()
    QTest.keyClick(grid, Qt.Key.Key_V, CTRL)
    assert edits == [1]
    window.mover.cut([folder / "IMG_1.jpg"])
    state.open_folder(root / "dest")
    wait_until(qapp, lambda: not window.content.catalog.loading)
    QTest.keyClick(window.content.grid, Qt.Key.Key_V, CTRL)
    assert edits == [1] and listing(root / "dest") == ["IMG_1.jpg"] and state.cut_paths == []
    QTest.keyClick(window.content.grid, Qt.Key.Key_V, CTRL)
    assert edits == [1, 1]  # the cut is used up: edit settings again


def test_ctrl_v_means_the_edits_while_the_crop_tool_is_open(qapp, state, tmp_path, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    edits = []
    monkeypatch.setattr(window.bottom_bar, "paste_edits", lambda: edits.append(1))
    window.mover.cut([folder / "IMG_1.jpg"])
    state.open_photo(folder / "IMG_2.jpg")
    state.set_crop_mode(True)
    window._paste_shortcut()
    assert edits == [1] and state.cut_paths == [folder / "IMG_1.jpg"]


# ---- undo -----------------------------------------------------------------------------------------------------
def test_undo_puts_everything_back(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    window.mover.move_to([folder / "IMG_1.jpg", folder / "IMG_2.jpg"], root / "dest")
    assert names(window) == ["IMG_0.jpg", "IMG_3.jpg", "IMG_4.jpg"]
    window.content.move_bar.undo_button.click()
    assert listing(root / "dest") == [] and listing(folder) == [f"IMG_{i}.jpg" for i in range(5)]
    assert sidecar_path(folder / "IMG_1.jpg").exists()
    wait_until(qapp, lambda: not window.content.catalog.loading and len(names(window)) == 5)
    bar = window.content.move_bar
    assert bar.texts()[0] == "Moved back 2 photos" and bar.undo_button.isHidden()
    assert not window.mover.can_undo


def test_ctrl_z_undoes_only_while_the_done_bar_shows(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    assert not window.mover._undo_shortcut.isEnabled()
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    assert window.mover._undo_shortcut.isEnabled()
    window.mover._undo_shortcut.activated.emit()
    assert (folder / "IMG_1.jpg").exists()
    window.mover.move_to([folder / "IMG_2.jpg"], root / "dest")
    window.content.move_bar.close_button.click()
    assert window.content.move_bar.isHidden() and not window.mover._undo_shortcut.isEnabled()
    window.mover.undo_last()
    assert not (folder / "IMG_2.jpg").exists()


def test_a_new_cut_ends_the_done_bar(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    window.mover.cut([folder / "IMG_2.jpg"])
    assert window.mover.report is None and window.content.move_bar.texts()[0] == "1 photo cut"
    assert not window.mover.can_undo


# ---- a move to another drive -----------------------------------------------------------------------------------
def test_another_drive_runs_on_a_thread_with_progress(qapp, state, tmp_path, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    monkeypatch.setattr(MoveActions, "_same_device", staticmethod(lambda steps: False))
    modes = []
    window.mover.changed.connect(lambda: modes.append((window.mover.mode, window.mover.progress)))
    window.mover.move_to([folder / "IMG_1.jpg", folder / "IMG_2.jpg", folder / "IMG_3.jpg"], root / "dest")
    assert window.mover.mode == "running"
    bar = window.content.move_bar
    assert not bar.progress.isHidden() and not bar.cancel_button.isHidden() and bar.undo_button.isHidden()
    assert bar.message.text().startswith("Moving 1 of 3")
    wait_until(qapp, lambda: window.mover.mode == "done")
    assert listing(root / "dest") == ["IMG_1.jpg", "IMG_2.jpg", "IMG_3.jpg"]
    assert ("running", (3, 3)) in modes
    assert names(window) == ["IMG_0.jpg", "IMG_4.jpg"]
    assert window.content.move_bar.texts()[0] == "Moved 3 photos"


def test_cancel_stops_a_running_move_and_keeps_what_moved(qapp, state, tmp_path, monkeypatch):
    import threading

    window, folder, root = make_window(qapp, state, tmp_path)
    monkeypatch.setattr(MoveActions, "_same_device", staticmethod(lambda steps: False))
    gate = threading.Event()
    real = move._move_file

    def slow(source, target):
        if source.name == "IMG_2.jpg":
            gate.wait(10)
        real(source, target)

    monkeypatch.setattr(move, "_move_file", slow)
    window.mover.move_to([folder / f"IMG_{i}.jpg" for i in (1, 2, 3)], root / "dest")
    wait_until(qapp, lambda: window.mover.progress[0] >= 1)
    window.content.move_bar.cancel_button.click()
    gate.set()
    wait_until(qapp, lambda: window.mover.mode == "done")
    assert listing(root / "dest") == ["IMG_1.jpg", "IMG_2.jpg"]  # the one being moved finished, the last did not
    assert (folder / "IMG_3.jpg").exists()


@pytest.mark.parametrize("rollback_blocked", [False, True])
def test_failed_paste_keeps_unfinished_partners_cut_for_retry(
        qapp, state, tmp_path, monkeypatch, told, rollback_blocked):
    window, folder, root = make_window(qapp, state, tmp_path)
    raw, jpeg = folder / "IMG_1.ARW", folder / "IMG_1.jpg"
    raw.write_bytes(b"raw")
    dst = root / "dest"
    window.mover.cut([raw])
    real = move._move_file

    def fail_jpeg(source, target):
        if source == jpeg or (rollback_blocked and target == raw):
            raise OSError("copy failed")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(move, "_move_file", fail_jpeg)
        window.mover.paste_into(dst)
    assert told and jpeg.exists()
    if rollback_blocked:
        assert state.cut_paths == [jpeg] and listing(dst) == [raw.name]
        assert window.mover.can_undo
    else:
        assert state.cut_paths == [raw] and raw.exists() and not listing(dst)
    window.mover.paste_into(dst)
    assert listing(dst) == [raw.name, jpeg.name] and not state.cut_paths


def test_the_real_device_check(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    steps = [move.Step(tmp_path / "a" / "x.jpg", tmp_path / "b" / "x.jpg")]
    assert MoveActions._same_device(steps) is True
    assert MoveActions._same_device([move.Step(tmp_path / "gone" / "x.jpg", tmp_path / "b" / "x.jpg")]) is False


# ---- drag and drop -----------------------------------------------------------------------------------------------
def photos_mime(paths, private=True):
    mime = QMimeData()
    from PySide6.QtCore import QUrl

    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    if private:
        mime.setData(PHOTOS_MIME, "\n".join(str(p) for p in paths).encode())
    return mime


def drag(widget, kind, pos, mime):
    """Deliver a drag event to ``widget`` (a view's viewport receives it through the view). Returns the event."""
    cls = {"enter": QDragEnterEvent, "move": QDragMoveEvent, "drop": QDropEvent}[kind]
    event = cls(QPoint(*pos), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier) \
        if kind != "drop" else QDropEvent(QPointF(*pos), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
                                          Qt.KeyboardModifier.NoModifier)
    event.setAccepted(False)
    handler = {"enter": widget.dragEnterEvent, "move": widget.dragMoveEvent, "drop": widget.dropEvent}[kind]
    handler(event)
    return event


def row_pos(window, folder):
    tree = window.folder_panel._tree
    rect = tree.visualRect(index_of(window, folder))
    return rect.center().x(), rect.center().y()


def test_grid_drag_carries_every_selected_photo(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    paths = [folder / "IMG_1.jpg", folder / "IMG_2.jpg", folder / "IMG_3.jpg", folder / "IMG_4.jpg"]
    drag_object = grid.build_drag(paths)
    mime = drag_object.mimeData()
    assert [u.toLocalFile() for u in mime.urls()] == [str(p) for p in paths]
    from fotothiki.ui.photo_grid import photos_from_mime

    assert photos_from_mime(mime) == paths
    assert not drag_object.pixmap().isNull()
    assert photos_from_mime(photos_mime(paths, private=False)) == []
    assert grid.dragEnabled() and grid.movement() == grid.Movement.Static


def test_dropping_on_a_folder_row_moves_the_photos(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    window.show()
    window.folder_panel._item_for(root / "dest")
    qapp.processEvents()
    tree = window.folder_panel._tree
    mime = photos_mime([folder / "IMG_1.jpg", folder / "IMG_2.jpg"])
    pos = row_pos(window, root / "dest")
    assert drag(tree, "enter", pos, mime).isAccepted()
    assert drag(tree, "move", pos, mime).isAccepted()
    assert tree.drop_path == root / "dest"  # the row lights up
    dropped = []
    window.folder_panel.photosDropped.connect(lambda paths, target: dropped.append((paths, target)))
    assert drag(tree, "drop", pos, mime).isAccepted()
    assert dropped == [([folder / "IMG_1.jpg", folder / "IMG_2.jpg"], root / "dest")]
    assert tree.drop_path is None
    assert listing(root / "dest") == ["IMG_1.jpg", "IMG_2.jpg"]  # main_window connects the signal to move_to
    assert window.mover.mode == "done"


def test_dropping_on_the_folder_they_are_in_or_from_outside_is_ignored(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    tree = window.folder_panel._tree
    dropped = []
    window.folder_panel.photosDropped.connect(lambda paths, target: dropped.append(target))
    mime = photos_mime([folder / "IMG_1.jpg"])
    pos = row_pos(window, folder)
    assert not drag(tree, "move", pos, mime).isAccepted()
    assert tree.drop_path is None
    assert not drag(tree, "drop", pos, mime).isAccepted()
    outside = photos_mime([folder / "IMG_1.jpg"], private=False)
    assert not drag(tree, "enter", row_pos(window, root / "dest"), outside).isAccepted()
    assert not drag(tree, "drop", row_pos(window, root / "dest"), outside).isAccepted()
    assert dropped == [] and len(names(window)) == 5


def test_the_favorites_list_takes_drops_too(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    state.toggle_favorite(root / "dest")
    state.toggle_favorite(folder)
    panel = window.folder_panel
    panel.set_tab(0)
    window.show()
    qapp.processEvents()
    favorites = panel._favorites
    dropped = []
    panel.photosDropped.connect(lambda paths, target: dropped.append(target))
    mime = photos_mime([folder / "IMG_1.jpg"])
    row = {favorites.item(r).data(Qt.ItemDataRole.UserRole): r for r in range(favorites.count())}
    own = favorites.visualItemRect(favorites.item(row[folder])).center()
    dest = favorites.visualItemRect(favorites.item(row[root / "dest"])).center()
    assert not drag(favorites, "drop", (own.x(), own.y()), mime).isAccepted()
    assert drag(favorites, "move", (dest.x(), dest.y()), mime).isAccepted()
    assert favorites.drop_path == root / "dest"
    assert drag(favorites, "drop", (dest.x(), dest.y()), mime).isAccepted()
    assert dropped == [root / "dest"]


def test_hovering_a_closed_folder_opens_it_and_the_favorites_tab_switches(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    (root / "other" / "deeper").mkdir()
    state.toggle_favorite(root / "dest")
    panel = window.folder_panel
    panel._on_current_changed  # noqa: B018 - the tree is built; re-read the level that now has a subfolder
    state.foldersChanged.emit()
    qapp.processEvents()
    tree = panel._tree
    other = panel._model.item(0).child(1)
    assert other.data(Qt.ItemDataRole.UserRole) == root / "other" and not tree.isExpanded(other.index())
    mime = photos_mime([folder / "IMG_1.jpg"])
    rect = tree.visualRect(other.index())  # (not through the helper: it would expand the row)
    pos = (rect.center().x(), rect.center().y())
    drag(tree, "move", pos, mime)
    assert tree._open_timer.isActive() and tree._open_timer.interval() == 800
    tree._open_timer.stop()
    tree._open_hovered()  # the timer fired with the pointer still on the row
    assert tree.isExpanded(other.index())
    assert [other.child(r).text() for r in range(other.rowCount())] == ["deeper"]
    drag(tree, "move", row_pos(window, root / "other" / "deeper"), mime)
    assert not tree._open_timer.isActive()  # nothing to open below it
    drag(tree, "move", (5, 5000), mime)  # off every row: nothing waits any more
    assert not tree._open_timer.isActive()

    tabs = panel._tabs
    assert tabs.currentIndex() == 1
    event = QDragMoveEvent(QPoint(5, 5), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
    assert panel.eventFilter(tabs, event) is True
    assert tabs.currentIndex() == 0


def test_a_drag_starts_only_from_a_selected_photo(qapp, state, tmp_path, monkeypatch):
    from fotothiki.ui.photo_grid import PhotoGrid

    window, folder, _root = make_window(qapp, state, tmp_path, count=4)
    grid = window.content.grid
    started = []
    monkeypatch.setattr(PhotoGrid, "startDrag", lambda self, actions: started.append(self._selected_paths()))
    wait_until(qapp, lambda: not grid.visualRect(grid.model().index(0)).isEmpty())
    first = grid.visualRect(grid.model().index(0)).center()
    second = grid.visualRect(grid.model().index(1)).center()
    viewport = grid.viewport()
    # a click and a small wobble selects and does not drag
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=first)
    assert state.selection == [folder / "IMG_0.jpg"] and started == []
    # pressing on a selected photo and moving away starts a drag of the whole selection
    select(window, folder / "IMG_0.jpg", folder / "IMG_1.jpg")
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseMove(viewport, first + QPoint(3, 3))
    QTest.mouseMove(viewport, first + QPoint(40, 40))
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=first + QPoint(40, 40))
    assert started == [[folder / "IMG_0.jpg", folder / "IMG_1.jpg"]]
    # a rubber band from the empty space selects instead of dragging
    started.clear()
    empty = QPoint(grid.viewport().width() - 3, grid.viewport().height() - 3)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=empty)
    QTest.mouseMove(viewport, second)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=second)
    assert started == []


def test_the_result_closes_when_another_folder_opens_but_show_keeps_it(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    bar = window.content.move_bar
    window.mover.move_to([folder / "IMG_1.jpg"], root / "dest")
    bar.show_button.click()  # opens dest: the result and its Undo stay
    assert state.folder == root / "dest" and window.mover.can_undo and bar.isVisibleTo(window)
    state.open_folder(root / "other")  # seen on 2026-12-06: it stayed over every folder opened after
    assert window.mover.report is None and not window.mover.can_undo and not bar.isVisibleTo(window)


def test_a_waiting_cut_follows_to_other_folders(qapp, state, tmp_path):
    window, folder, root = make_window(qapp, state, tmp_path)
    window.mover.move_to([folder / "IMG_0.jpg"], root / "dest")
    window.mover.cut([folder / "IMG_1.jpg"])
    state.open_folder(root / "other")
    assert window.mover.mode == "cut" and window.content.move_bar.isVisibleTo(window)


# ---- move to a new folder -----------------------------------------------------------------------------------
def _menu_ids(window, row=1):
    grid = window.content.grid
    return grid.build_context_menu(grid.model().index(row)).actions()


def test_move_new_entry_sits_after_cut_before_trash_and_counts_the_photos(qapp, state, tmp_path):
    window, folder, _root = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_1.jpg")
    actions = _menu_ids(window)
    ids = [a.objectName() for a in actions if a.objectName()]
    assert ids.index("move_new") == ids.index("cut") + 1 and ids.index("trash") == ids.index("move_new") + 1
    assert next(a for a in actions if a.objectName() == "move_new").text() == "Move to new folder…"
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg", folder / "IMG_3.jpg")
    move_new = next(a for a in _menu_ids(window) if a.objectName() == "move_new")
    assert move_new.text() == "Move 3 photos to new folder…"


def test_move_to_new_folder_makes_it_moves_the_photos_and_undo_brings_them_back(qapp, state, tmp_path, told, monkeypatch):
    window, folder, root = make_window(qapp, state, tmp_path)
    save_edits(folder / "IMG_1.jpg", EditSettings(exposure=0.5))
    select(window, folder / "IMG_1.jpg", folder / "IMG_2.jpg")
    asked = []
    monkeypatch.setattr(MoveActions, "_ask_new_folder_name", lambda self, parent, count: asked.append((parent, count)) or "Day 1")
    changed = []
    state.foldersChanged.connect(lambda: changed.append(1))
    next(a for a in _menu_ids(window) if a.objectName() == "move_new").trigger()
    new = folder / "Day 1"
    assert asked == [(folder, 2)] and new.is_dir() and changed
    assert listing(new) == ["IMG_1.jpg", "IMG_2.jpg"] and sidecar_path(new / "IMG_1.jpg").exists()
    assert not sidecar_path(folder / "IMG_1.jpg").exists()
    assert state.folder == folder and told == []
    assert names(window) == ["IMG_0.jpg", "IMG_3.jpg", "IMG_4.jpg"]
    bar = window.content.move_bar
    assert bar.texts()[0] == "Moved 2 photos" and not bar.undo_button.isHidden()
    bar.undo_button.click()
    assert listing(new) == [] and listing(folder) == [f"IMG_{i}.jpg" for i in range(5)]
    assert sidecar_path(folder / "IMG_1.jpg").exists()
    wait_until(qapp, lambda: not window.content.catalog.loading and len(names(window)) == 5)
    assert state.folder == folder


def test_cancelling_the_new_folder_name_makes_nothing_and_moves_nothing(qapp, state, tmp_path, told, monkeypatch):
    window, folder, _root = make_window(qapp, state, tmp_path)
    select(window, folder / "IMG_1.jpg")
    monkeypatch.setattr(MoveActions, "_ask_new_folder_name", lambda self, parent, count: None)
    window.mover.move_selection_to_new_folder()
    assert sorted(p.name for p in folder.iterdir() if p.is_dir()) == []
    assert listing(folder) == [f"IMG_{i}.jpg" for i in range(5)] and window.mover.mode != "done"


def test_move_to_new_folder_does_nothing_without_a_selection(qapp, state, tmp_path, monkeypatch):
    window, folder, _root = make_window(qapp, state, tmp_path)
    asked = []
    monkeypatch.setattr(MoveActions, "_ask_new_folder_name", lambda self, parent, count: asked.append(1) or "X")
    window.content.grid.clearSelection()
    assert state.selection == []
    window.mover.move_selection_to_new_folder()
    assert asked == [] and listing(folder) == [f"IMG_{i}.jpg" for i in range(5)]


def test_new_folder_dialog_refuses_a_taken_name_and_proposes_a_free_one(qapp, state, tmp_path, monkeypatch):
    from fotothiki.ui.folder_dialogs import NameDialog

    window, folder, _root = make_window(qapp, state, tmp_path)
    (folder / "Best").mkdir()
    (folder / "New folder").mkdir()
    seen = {}

    def fake_exec(self):
        seen["title"], seen["prompt"], seen["initial"] = self.windowTitle(), self.prompt.text(), self.name()
        seen["button"] = self.ok_button.text()
        self.edit.setText("Best")
        seen["problem"], seen["enabled"] = self.problem_text(), self.ok_button.isEnabled()
        self.edit.setText("Day 1")
        seen["ok"] = self.ok_button.isEnabled()
        return NameDialog.DialogCode.Accepted

    monkeypatch.setattr(NameDialog, "exec", fake_exec)
    assert window.mover._ask_new_folder_name(folder, 3) == "Day 1"
    assert seen["title"] == "Move to new folder" and seen["button"] == "Create and move"
    assert seen["prompt"] == "New folder in “photos” for 3 photos:" and seen["initial"] == "New folder 2"
    assert "already" in seen["problem"] and not seen["enabled"] and seen["ok"]
    assert window.mover._ask_new_folder_name(folder, 1) == "Day 1" and seen["prompt"].endswith("for 1 photo:")
