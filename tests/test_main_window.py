from pathlib import Path

from conftest import wait_until
from fotothiki.ui.main_window import MainWindow


def settle(qapp, window):
    wait_until(qapp, lambda: not window.content.catalog.loading)


def test_open_nested_folder(qapp, state, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "Pictures"
    nested = root / "DCIM" / "10161019"
    (nested / "jpg").mkdir(parents=True)
    (root / "temp").mkdir()
    (nested / "DSC1.ARW").touch()
    (nested / "DSC2.jpg").touch()
    (nested / "jpg" / "DSC3.JPG").touch()

    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(nested)
    settle(qapp, window)

    assert window.content.breadcrumb.text() == f"{tmp_path.name} > Pictures > DCIM > 10161019"
    assert window.folder_panel.selected_folder() == nested
    assert window.content.count_text() == "2 photos"

    state.set_include_subfolders(True)
    settle(qapp, window)
    assert window.content.count_text() == "3 photos"


def test_back_selects_previous_row_without_reopening(qapp, state, tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root / "a")
    state.open_folder(root / "b")
    assert window.folder_panel.selected_folder() == root / "b"
    state.go_back()
    assert state.folder == root / "a"
    assert window.folder_panel.selected_folder() == root / "a"
    assert state.can_go_forward()


def test_removing_root_clears_selection(qapp, state, tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root / "a")
    state.remove_root(root)
    assert window.folder_panel.selected_folder() is None
    assert window.content.breadcrumb.text() == ""


def shown(widget, window):
    return widget.isVisibleTo(window)


def test_backup_rail_item_toggles_between_the_pages(qapp, state, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "p.jpg").touch()
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root)
    button = window.left_rail.button("backup")
    assert button.isCheckable() and not button.isChecked()
    assert shown(window.bottom_bar, window) and shown(window.content.breadcrumb, window)

    button.click()
    assert state.page == "backup" and button.isChecked()
    assert window.content._pages.currentWidget() is window.content.backup_page
    assert not shown(window.bottom_bar, window) and not shown(window.content.breadcrumb, window)
    assert shown(window.folder_panel, window)  # folders can be marked from the Backup page
    assert not shown(window.edit_panel, window)

    button.click()
    assert state.page == "library" and not button.isChecked()
    assert shown(window.bottom_bar, window) and shown(window.content.breadcrumb, window)


def test_backup_checked_state_follows_the_page(qapp, state, tmp_path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    window = MainWindow(state)
    state.add_root(root)
    state.set_page("backup")
    assert window.left_rail.button("backup").isChecked()
    state.open_folder(root / "a")  # picking a folder leaves the Backup page
    assert state.page == "library" and not window.left_rail.button("backup").isChecked()
    assert window.content._pages.currentIndex() == 0


def test_backup_page_from_single_view_returns_to_grid(qapp, state, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    photo = root / "p.jpg"
    photo.touch()
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root)
    settle(qapp, window)
    state.open_photo(photo)
    assert state.view_mode == "single"
    window.left_rail.button("backup").click()
    assert state.view_mode == "grid" and state.page == "backup"
    assert not shown(window.edit_panel, window)


def test_folders_button_keeps_its_own_state_on_the_backup_page(qapp, state):
    window = MainWindow(state)
    state.set_page("backup")
    assert shown(window.folder_panel, window)
    window.left_rail.button("folders").click()
    assert not shown(window.folder_panel, window)
    state.set_page("library")
    assert shown(window.folder_panel, window)  # the grid's own setting is untouched


def test_shutdown_stops_the_backup_manager(qapp, state):
    window = MainWindow(state)
    window.shutdown()
    assert window.backup._closing


def test_closing_during_a_backup_asks_first(qapp, state, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    window = MainWindow(state)
    window.show()
    monkeypatch.setattr(type(window.backup), "state", property(lambda self: "running"))
    asked = []
    monkeypatch.setattr(window, "confirm_quit_during_run", lambda: asked.append(1) or False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert asked and not event.isAccepted()  # "Keep running": the window stays

    monkeypatch.setattr(window, "confirm_quit_during_run", lambda: True)
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()


def test_closing_when_idle_does_not_ask(qapp, state, monkeypatch):
    from PySide6.QtGui import QCloseEvent

    window = MainWindow(state)
    window.show()
    monkeypatch.setattr(window, "confirm_quit_during_run", lambda: (_ for _ in ()).throw(AssertionError("asked")))
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()


def window_with_photo(qapp, state, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "p.jpg").touch()
    window = MainWindow(state)
    state.add_root(root)
    state.open_folder(root)
    settle(qapp, window)
    return window, root / "p.jpg"


def test_crop_rail_button_swaps_the_panels(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    state.set_edit_panel_open(True)
    assert shown(window.edit_panel, window) and not shown(window.crop_panel, window)
    crop_button = window.right_rail.button("crop")
    crop_button.click()
    assert state.crop_mode and crop_button.isChecked()
    assert shown(window.crop_panel, window) and not shown(window.edit_panel, window)
    assert not window.right_rail.button("edit").isChecked()
    crop_button.click()
    assert not state.crop_mode and not shown(window.crop_panel, window) and shown(window.edit_panel, window)


def test_edit_button_while_cropping_returns_to_the_edit_panel(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    state.set_edit_panel_open(False)
    window.right_rail.button("crop").click()
    window.right_rail.button("edit").click()
    assert not state.crop_mode and state.edit_panel_open
    assert shown(window.edit_panel, window) and not shown(window.crop_panel, window)
    assert window.right_rail.button("edit").isChecked() and not window.right_rail.button("crop").isChecked()


def test_crop_button_in_the_grid_opens_single_view_cropping(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    assert state.view_mode == "grid"
    window.right_rail.button("crop").click()
    assert state.view_mode == "single" and state.crop_mode and state.current_photo == photo
    assert shown(window.crop_panel, window)


def test_remove_rail_button_swaps_the_panels(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    state.set_edit_panel_open(True)
    assert shown(window.edit_panel, window) and not shown(window.remove_panel, window)
    button = window.right_rail.button("remove")
    button.click()
    assert state.remove_mode and button.isChecked()
    assert shown(window.remove_panel, window) and not shown(window.edit_panel, window)
    assert not window.right_rail.button("edit").isChecked()
    button.click()
    assert not state.remove_mode and not shown(window.remove_panel, window) and shown(window.edit_panel, window)


def test_remove_and_crop_tools_exclude_each_other(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    window.right_rail.button("crop").click()
    window.right_rail.button("remove").click()
    assert state.remove_mode and not state.crop_mode
    assert shown(window.remove_panel, window) and not shown(window.crop_panel, window)
    assert not window.right_rail.button("crop").isChecked()
    window.right_rail.button("crop").click()
    assert state.crop_mode and not state.remove_mode
    assert shown(window.crop_panel, window) and not shown(window.remove_panel, window)


def test_edit_button_while_removing_returns_to_the_edit_panel(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    state.open_photo(photo)
    state.set_edit_panel_open(False)
    window.right_rail.button("remove").click()
    window.right_rail.button("edit").click()
    assert not state.remove_mode and state.edit_panel_open
    assert shown(window.edit_panel, window) and not shown(window.remove_panel, window)
    assert window.right_rail.button("edit").isChecked() and not window.right_rail.button("remove").isChecked()


def test_remove_button_in_the_grid_opens_single_view_removing(qapp, state, tmp_path):
    window, photo = window_with_photo(qapp, state, tmp_path)
    window.show()
    assert state.view_mode == "grid"
    window.right_rail.button("remove").click()
    assert state.view_mode == "single" and state.remove_mode and state.current_photo == photo
    assert shown(window.remove_panel, window)


def test_send_then_quit_stays_open_when_the_send_failed(qapp, state, monkeypatch):
    """"Send them, then quit" closes only after a sync that went through; offline, the window stays (#51)."""
    from fotothiki import storagesync as S
    from fotothiki.ui.storage_page import QuitDialog

    window = MainWindow(state)
    window.show()
    storage = window.storage
    waiting = [3]
    monkeypatch.setattr(storage, "unsent", lambda: waiting[0])
    monkeypatch.setattr(storage, "status", lambda: S.Status(state=S.SYNCING))
    started = []
    monkeypatch.setattr(storage, "sync_now", lambda: started.append(1) or True)
    asked = []

    class Choose:
        choice = QuitDialog.SEND

        def exec(self):
            asked.append(1)

        def deleteLater(self):
            pass

    monkeypatch.setattr(window, "make_quit_dialog", lambda _n: Choose())
    window.close()
    assert started and asked == [1] and window.isVisible()
    storage.syncFinished.emit(S.Outcome(ok=False, text="The storage cannot be reached."))
    qapp.processEvents()
    assert window.isVisible() and not window._sending_then_quit  # not sent: nothing closes

    # Quitting again asks again; this time the send works and the window closes.
    window.close()
    assert asked == [1, 1] and window.isVisible()
    storage.syncFinished.emit(S.Outcome(ok=True, text="3 sent"))
    qapp.processEvents()
    assert not window.isVisible()


def test_send_then_quit_does_not_lock_the_window_when_no_sync_could_start(qapp, state, monkeypatch):
    from fotothiki import storagesync as S
    from fotothiki.ui.storage_page import QuitDialog

    window = MainWindow(state)
    window.show()
    storage = window.storage
    monkeypatch.setattr(storage, "unsent", lambda: 2)
    monkeypatch.setattr(storage, "status", lambda: S.Status(state=S.IDLE))
    monkeypatch.setattr(storage, "sync_now", lambda: False)
    choices = [QuitDialog.SEND, QuitDialog.QUIT]

    class Choose:
        def __init__(self):
            self.choice = choices.pop(0)

        def exec(self):
            pass

        def deleteLater(self):
            pass

    monkeypatch.setattr(window, "make_quit_dialog", lambda _n: Choose())
    window.close()
    assert window.isVisible() and not window._sending_then_quit
    window.close()  # asked again, and "Quit, send them next time" closes
    assert not window.isVisible()


def test_a_sync_that_changed_files_reloads_the_open_photos_settings(qapp, state, tmp_path):
    """#25: the open photo stays open across a sync's refresh, and its editor takes what the sync brought."""
    from fotothiki.core import sidecar
    from fotothiki.core.crop import CropSettings
    from fotothiki.core.develop import EditSettings

    window, photo = window_with_photo(qapp, state, tmp_path)
    state.open_photo(photo)
    assert window.session.photo == photo
    sidecar.save_edits(photo, EditSettings(crop=CropSettings(turns=1)))
    window.sync.pathsChanged.emit([str(sidecar.sidecar_path(photo))])
    assert window.session.settings.crop == CropSettings(turns=1)


def test_send_then_quit_stops_waiting_when_the_sync_ended_without_an_outcome(qapp, state, monkeypatch):
    """Another sync of this device held the data: no outcome comes, and the window does not wait for ever."""
    from fotothiki.ui.storage_page import QuitDialog

    window = MainWindow(state)
    window.show()
    storage = window.storage
    monkeypatch.setattr(storage, "unsent", lambda: 2)
    wanted = [True]
    monkeypatch.setattr(storage, "sync_wanted", lambda: wanted[0])
    monkeypatch.setattr(storage, "sync_now", lambda: True)

    class Choose:
        choice = QuitDialog.SEND

        def exec(self):
            pass

        def deleteLater(self):
            pass

    monkeypatch.setattr(window, "make_quit_dialog", lambda _n: Choose())
    window.close()
    storage.changed.emit()  # it started
    qapp.processEvents()
    assert window._sending_then_quit and window.isVisible()
    wanted[0] = False
    storage.changed.emit()  # it ended, silently
    qapp.processEvents()
    assert not window._sending_then_quit and window.isVisible()
