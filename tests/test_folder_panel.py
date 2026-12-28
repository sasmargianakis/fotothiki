import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu

from fotothiki.backup import BackupManager
from fotothiki.core import library
from fotothiki.core.backup_config import (
    EXCLUDED,
    EXCLUDED_INHERITED,
    INCLUDED,
    INHERITED,
    NONE,
    BackupConfig,
    FolderRef,
)
from fotothiki.drives import VolumeMonitor
from fotothiki.state import AppState
from fotothiki.ui.folder_panel import FolderPanel, menu_action


@pytest.mark.parametrize(
    "status, entry, expected",
    [
        (NONE, "include", "include"),
        (EXCLUDED, "include", "include"),
        (EXCLUDED_INHERITED, "include", "include"),
        (INCLUDED, "include", "clear"),
        (INHERITED, "include", "exclude"),
        (NONE, "exclude", None),
        (INCLUDED, "exclude", "exclude"),
        (INHERITED, "exclude", "exclude"),
        (EXCLUDED, "exclude", "clear"),
        (EXCLUDED_INHERITED, "exclude", "include"),
    ],
)
def test_menu_action_table(status, entry, expected):
    assert menu_action(status, entry) == expected


def test_menu_action_rejects_unknown_entry():
    with pytest.raises(ValueError):
        menu_action(NONE, "frobnicate")


@pytest.fixture
def panel(qapp, settings, tmp_path):
    drives = VolumeMonitor(lambda: [], watch=False)
    state = AppState(settings, drives=drives)
    backup = BackupManager(drives, BackupConfig(file_path=tmp_path / "backup.json"))
    root = tmp_path / "photos"
    (root / "trips" / "spain").mkdir(parents=True)
    (root / "trips" / "italy").mkdir()
    state.add_root(root)
    widget = FolderPanel(state, backup)
    widget.resize(300, 400)
    return widget, state, backup, root


def entries(panel_widget, path):
    menu = QMenu(panel_widget)  # parented, so the actions outlive this call
    panel_widget._add_backup_actions(menu, path)
    return {a.text(): a for a in menu.actions() if a.text()}, menu


def test_menu_entries_reflect_the_status(panel):
    widget, _state, backup, root = panel
    trips = root / "trips"
    acts, _m = entries(widget, trips)
    assert not acts["Include in backup"].isChecked() and not acts["Exclude from backup"].isEnabled()

    backup.include(trips)
    acts, _m = entries(widget, trips)
    assert acts["Include in backup"].isChecked() and not acts["Exclude from backup"].isChecked()
    acts, _m = entries(widget, trips / "spain")  # inherited
    assert acts["Include in backup"].isChecked() and acts["Exclude from backup"].isEnabled()

    backup.exclude(trips / "spain")
    acts, _m = entries(widget, trips / "spain")
    assert acts["Exclude from backup"].isChecked() and not acts["Include in backup"].isChecked()


def test_menu_entries_change_the_marks(panel):
    widget, _state, backup, root = panel
    trips, spain = root / "trips", root / "trips" / "spain"
    entries(widget, trips)[0]["Include in backup"].trigger()
    assert backup.status(trips) == INCLUDED
    entries(widget, spain)[0]["Include in backup"].trigger()  # checked + inherited -> exclude
    assert backup.status(spain) == EXCLUDED
    entries(widget, spain)[0]["Exclude from backup"].trigger()  # checked + excluded -> clear
    assert backup.status(spain) == INHERITED
    entries(widget, trips)[0]["Include in backup"].trigger()  # checked + included -> clear
    assert backup.status(trips) == NONE


def test_panel_repaints_on_backup_changes(panel):
    widget, _state, backup, root = panel
    widget.show()
    before = widget.grab().toImage()
    backup.include(root)
    after = widget.grab().toImage()
    assert before != after  # the badge appeared
    widget.close()


def external_setup(qapp, settings, tmp_path, monkeypatch):
    """A state with one root on a drive that is away (not mounted) and one ordinary root."""
    away = FolderRef(Path("/Volumes/GONE/Archive"), "uuid-gone", "GONE", "Archive")
    settings.setValue("library/root_refs", __import__("json").dumps([away.to_dict()]))
    drives = VolumeMonitor(lambda: [], watch=False)
    state = AppState(settings, drives=drives)
    local = tmp_path / "local"
    (local / "sub").mkdir(parents=True)
    state.add_root(local)
    calls = []
    monkeypatch.setattr(library, "has_subfolders", lambda p: calls.append(("has", p)) or False)
    monkeypatch.setattr(library, "list_subfolders", lambda p: calls.append(("list", p)) or [])
    backup = BackupManager(drives, BackupConfig(file_path=tmp_path / "backup.json"))
    return FolderPanel(state, backup), state, away.path, local, calls


def test_away_root_row(qapp, settings, tmp_path, monkeypatch):
    widget, state, away, local, calls = external_setup(qapp, settings, tmp_path, monkeypatch)
    model = widget._model
    assert [model.item(r).data(Qt.ItemDataRole.UserRole) for r in range(2)] == [away, local]
    item = model.item(0)
    assert item.text() == "GONE / Archive"
    assert item.rowCount() == 0 and not item.isEnabled()
    assert ("has", away) not in calls and ("list", away) not in calls
    assert ("has", local) in calls  # the ordinary root is looked at as before

    # clicking it does not navigate
    widget._tree.setCurrentIndex(item.index())
    assert state.folder is None
    widget._on_current_changed(item.index(), item.index())
    assert state.folder is None


def test_away_root_menu_only_offers_remove(qapp, settings, tmp_path, monkeypatch):
    widget, state, away, _local, _calls = external_setup(qapp, settings, tmp_path, monkeypatch)
    menu = widget._build_tree_menu(widget._model.item(0).index())
    assert [x.text() for x in menu.actions()] == ["Remove folder from app", "Refresh"]


def test_ordinary_root_menu_has_backup_entries_first(qapp, settings, tmp_path, monkeypatch):
    widget, state, _away, local, _calls = external_setup(qapp, settings, tmp_path, monkeypatch)
    menu = widget._build_tree_menu(widget._model.item(1).index())
    texts = [x.text() for x in menu.actions()]
    assert texts[:3] == ["Include in backup", "Exclude from backup", ""]  # "" is a separator; nothing cut, no Paste
    assert texts[3:] == ["Add to favorites", "", "New folder…", "Apply preset to folder…", "Find duplicates…",
                         "Remove folder from app",
                         "Show in Explorer" if sys.platform == "win32" else "Show in file manager",
                         "Refresh"]


def test_panel_renders_every_kind_of_row(qapp, settings, tmp_path, monkeypatch):
    widget, state, away, local, _calls = external_setup(qapp, settings, tmp_path, monkeypatch)
    widget._backup.include(local)
    state.toggle_favorite(local)
    widget.show()
    image = widget.grab()
    assert not image.isNull()
    widget.close()


def children(item):
    return [item.child(r).text() for r in range(item.rowCount())]


def test_new_folders_appear_in_loaded_levels_and_day_folders_sort_by_date(panel):
    widget, state, _backup, root = panel
    state.open_folder(root / "trips" / "spain")  # loads root and trips
    top = widget._model.item(0)
    assert children(top) == ["trips"]
    for name in ("03-12-2026 Caves", "28-11-2026", "extra"):
        (root / name).mkdir()
    (root / "trips" / "spain" / "01-01-2027").mkdir()  # a level that had no folders
    state.foldersChanged.emit()
    assert children(top) == ["28-11-2026", "03-12-2026 Caves", "extra", "trips"]
    trips = next(top.child(r) for r in range(top.rowCount()) if top.child(r).text() == "trips")
    spain = next(trips.child(r) for r in range(trips.rowCount()) if trips.child(r).text() == "spain")
    assert children(spain) == ["01-01-2027"]
    state.open_folder(root / "28-11-2026")
    assert widget.selected_folder() == root / "28-11-2026"


def test_refresh_drops_folders_deleted_outside_the_app(panel):
    import shutil

    widget, state, _backup, root = panel
    spain = root / "trips" / "spain"
    state.toggle_favorite(spain)
    state.open_folder(root / "trips")
    state.open_folder(spain)  # loads and expands every level down to spain
    trips = next(widget._model.item(0).child(r) for r in range(widget._model.item(0).rowCount())
                 if widget._model.item(0).child(r).text() == "trips")
    assert children(trips) == ["italy", "spain"]
    shutil.rmtree(spain)  # deleted in the file manager: nothing tells the app
    (root / "new").mkdir()
    menu = widget._build_tree_menu(trips.index())
    next(a for a in menu.actions() if a.objectName() == "refresh").trigger()
    assert children(trips) == ["italy"]
    assert children(widget._model.item(0)) == ["new", "trips"]
    assert state.folder == root / "trips"  # the nearest folder still there opens
    assert widget.selected_folder() == root / "trips"
    assert not state.is_favorite(spain)
    state.go_back()
    assert state.folder != spain  # the history forgot it


def test_refresh_climbs_to_the_nearest_folder_still_there(panel):
    import shutil

    _widget, state, _backup, root = panel
    state.open_folder(root / "trips" / "spain")
    shutil.rmtree(root / "trips")
    state.refresh_folders()
    assert state.folder == root


def test_refresh_reads_the_open_folder_again(panel):
    _widget, state, _backup, root = panel
    state.open_folder(root / "trips")
    seen = []
    state.folderRefreshed.connect(lambda: seen.append(state.folder))
    changed = []
    state.folderChanged.connect(changed.append)
    state.refresh_folders()
    assert seen == [root / "trips"] and changed == []


def test_refresh_in_the_empty_space_below_the_folders(panel):
    widget, state, _backup, _root = panel
    menu = widget._build_blank_menu()
    assert [a.objectName() for a in menu.actions()] == ["refresh"]
    for root in list(state.roots):
        state.remove_root(root)
    assert widget._build_blank_menu() is None


def test_the_panel_is_dragged_wider_and_the_width_is_kept(panel, qapp, settings):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from fotothiki import theme

    widget, state, _backup, _root = panel
    widget.show()
    qapp.processEvents()
    assert widget.width() == theme.FOLDER_PANEL_W
    grip = widget._grip
    assert grip.geometry().right() == widget.width() - 1

    QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=QPoint(3, 100))
    QTest.mouseMove(grip, QPoint(123, 100))
    QTest.mouseRelease(grip, Qt.MouseButton.LeftButton, pos=QPoint(123, 100))
    qapp.processEvents()
    assert widget.width() == theme.FOLDER_PANEL_W + 120
    assert grip.geometry().right() == widget.width() - 1

    state.set_folder_panel_width(5000)
    assert widget.width() == theme.FOLDER_PANEL_W_MAX
    state.set_folder_panel_width(10)
    assert widget.width() == theme.FOLDER_PANEL_W_MIN

    state.set_folder_panel_width(410)
    assert AppState(settings, drives=VolumeMonitor(lambda: [], watch=False)).folder_panel_width == 410

    QTest.mouseDClick(grip, Qt.MouseButton.LeftButton, pos=QPoint(3, 100))
    assert widget.width() == theme.FOLDER_PANEL_W
    widget.close()
