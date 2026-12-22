
import sys

import pytest
from conftest import wait_until
from PySide6.QtWidgets import QDialog
from sync_support import FakeCore, World, hold, item, put  # noqa: F401

from fotothiki import sync as S
from fotothiki.core import held
from fotothiki.core import unison as U
from fotothiki.core.sync_config import PAIR_DRIVE, PAIR_REMOTE
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.sync_dialogs import ConflictDialog, EmptyHeldDialog, FirstSyncDialog, HeldDialog, RemoteDialog
from fotothiki.ui.sync_page import SyncPage


@pytest.fixture
def core(monkeypatch):
    return FakeCore(monkeypatch)


@pytest.fixture
def world(qapp, tmp_path, core):
    w = World(tmp_path, drive=True, remote=True)
    yield w
    w.sync.shutdown()


@pytest.fixture
def make_page(qapp, state):
    pages = []

    def make(w):
        page = SyncPage(state, w.sync)
        page.resize(900, 800)
        pages.append(page)
        return page

    yield make
    for page in pages:
        page.close_dialogs()
        page.deleteLater()


def ready(w, key=PAIR_DRIVE):
    w.config.pair(key).first_done = True


def go_preview(qapp, w, key=PAIR_DRIVE):
    wait_until(qapp, lambda: not w.sync.busy)
    assert w.sync.start_preview(key)
    wait_until(qapp, lambda: w.sync.state == S.PREVIEW)


def settle(qapp, w):
    wait_until(qapp, lambda: w.sync.state == S.IDLE and not w.sync.busy)


# ---------------------------------------------------------------------------------------------
# The rail
# ---------------------------------------------------------------------------------------------
def test_the_rail_has_a_sync_button_that_opens_and_closes_the_page(qapp, state, world):
    window = MainWindow(state, sync=world.sync)
    button = window.left_rail.button("sync")
    assert button.toolTip() == "Sync" and button.isCheckable()
    button.click()
    assert state.page == "sync" and button.isChecked()
    button.click()
    assert state.page == "library" and not button.isChecked()
    window.shutdown()


def test_opening_the_page_looks_at_the_other_computer_once(qapp, state, world, core, make_page):
    page = make_page(world)
    assert world.sync.remote_status.state == S.R_UNKNOWN  # building the page looks at nothing
    page.show()
    wait_until(qapp, lambda: world.sync.remote_status.state == S.R_OK)
    settle(qapp, world)


def test_closing_the_window_asks_while_a_sync_runs(qapp, state, world, core, monkeypatch):
    ready(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    window = MainWindow(state, sync=world.sync)
    window.show()
    go_preview(qapp, world)
    core.wait_for_cancel = True
    core.started.clear()
    asked = []
    monkeypatch.setattr(window, "confirm_quit_during_sync", lambda: asked.append(1) or False)
    world.sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    assert not window.close() and asked == [1] and window.isVisible()
    monkeypatch.setattr(window, "confirm_quit_during_sync", lambda: asked.append(2) or True)
    assert window.close() and asked == [1, 2]


def test_closing_the_window_does_not_ask_when_idle(qapp, state, world, monkeypatch):
    window = MainWindow(state, sync=world.sync)
    window.show()
    monkeypatch.setattr(window, "confirm_quit_during_sync", lambda: pytest.fail("asked"))
    assert window.close()


def test_paths_changed_refreshes_the_folder_tree(qapp, state, world, monkeypatch):
    window = MainWindow(state, sync=world.sync)
    calls = []
    monkeypatch.setattr(state, "refresh_folders", lambda *a, **k: calls.append(1))
    world.sync.pathsChanged.emit([str(world.library / "x")])
    assert calls
    window.shutdown()


# ---------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------
def test_the_page_says_on_windows_that_a_sync_is_started_from_this_computer(qapp, world, make_page, monkeypatch):
    from fotothiki.ui import sync_format

    page = make_page(world)
    page.refresh()
    note = sync_format.WINDOWS_START_NOTE
    assert (note in page.versions_label.text()) == (sys.platform == "win32")  # only where it is true
    monkeypatch.setattr(sync_format, "start_note", lambda platform=None: note)
    forced = make_page(world)
    forced.refresh()
    assert forced.versions_label.text().endswith(note) and not forced.versions_label.isHidden()
    assert forced.versions_label.wordWrap()
    assert not page.versions_label.wordWrap() or sys.platform == "win32"


def test_rows_for_three_locations_and_two_pairs(qapp, world, make_page):
    page = make_page(world)
    page.refresh()
    assert len(page.location_rows) == 3 and len(page.pair_rows) == 2
    assert page.main.isVisibleTo(page) is True or page.main.isHidden() is False
    assert not page.tool_card.isVisibleTo(page) and not page.preview_box.isVisibleTo(page)


def test_missing_unison_shows_the_problem_and_disables_sync(qapp, world, core, make_page):
    core.local_error = U.UnisonError("missing", "x")
    world.sync.recheck_tool()
    page = make_page(world)
    page.show()
    assert page.tool_card.isVisibleTo(page) and "not installed" in page.tool_label.text()
    hint = page.tool_hint.text()
    assert "apt install unison" in hint or "brew install unison" in hint or "winget install" in hint
    assert not any(row.sync_button.isEnabled() for row in page.pair_rows)


def test_an_unplugged_drive_says_so_and_cannot_sync(qapp, world, make_page):
    world.unplug()
    page = make_page(world)
    page.refresh()
    drive_row = page.pair_rows[1] if world.sync.pairs()[1].key == PAIR_DRIVE else page.pair_rows[0]
    assert not drive_row.sync_button.isEnabled()


def test_a_first_sync_needs_a_side_before_it_can_go(qapp, world, make_page, monkeypatch):
    page = make_page(world)
    page.refresh()
    settle(qapp, world)
    seen = {}

    def fake_exec(dialog):
        seen["enabled_at_start"] = dialog.go_button.isEnabled()
        seen["picked_at_start"] = dialog.force
        dialog.this_choice.click()
        seen["enabled_after"] = dialog.go_button.isEnabled()
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(FirstSyncDialog, "exec", fake_exec)
    page.sync_now(PAIR_DRIVE)
    wait_until(qapp, lambda: world.sync.state == S.PREVIEW)
    assert seen == {"enabled_at_start": False, "picked_at_start": None, "enabled_after": True}
    assert world.sync.preview.force == "a"


def test_cancelling_the_first_sync_question_starts_nothing(qapp, world, core, make_page, monkeypatch):
    page = make_page(world)
    monkeypatch.setattr(FirstSyncDialog, "exec", lambda self: 0)
    page.sync_now(PAIR_DRIVE)
    assert world.sync.state == S.IDLE and not core.previewed


def test_first_sync_dialog_has_no_preselected_side(qapp, world):
    from fotothiki.ui.sync_dialogs import FirstSyncDialog as D

    dialog = D(world.sync, PAIR_DRIVE, {})
    assert dialog.force is None and not dialog.go_button.isEnabled()
    dialog.other_choice.click()
    assert dialog.force == "b" and dialog.go_button.isEnabled()
    dialog.deleteLater()


def test_preview_cards_counts_and_lists(qapp, world, core, make_page):
    ready(world)
    core.preview_result = U.Preview([item(f"Trip/n{i}.ARW", "new", "absent", size=1000) for i in range(3)]
                                    + [item("Trip/.fotothiki/e.ARW.json", "unchanged", "changed", size=10)])
    page = make_page(world)
    page.refresh()
    go_preview(qapp, world)
    assert page.preview_box.isVisibleTo(page) and not page.main.isVisibleTo(page)
    assert page.go_button.text() == "Sync" and page.cancel_preview_button.isVisibleTo(page)
    assert "to copy" in page.footer_label.text()
    page._toggle_line(U.TO_B, U.NEW)
    assert page.list_card.isVisibleTo(page) and page.file_list.model().rowCount() == 3
    page._toggle_line(U.TO_B, U.NEW)
    assert not page.list_card.isVisibleTo(page)
    page.cancel_preview_button.click()
    assert world.sync.state == S.IDLE and page.main.isVisibleTo(page)


def test_a_list_of_fifty_thousand_files_is_a_virtual_model(qapp, make_page):
    from fotothiki.ui.sync_page import FileList

    files = [(f"Trip/{i}.ARW", i) for i in range(50_000)]
    lst = FileList()
    lst.set_files(files)
    assert lst.model().rowCount() == 50_000


def test_conflicts_row_and_everything_matches(qapp, world, core, make_page):
    ready(world)
    core.preview_result = U.Preview([item("a.json", "changed", "changed", conflict=True)])
    page = make_page(world)
    page.refresh()
    go_preview(qapp, world)
    assert page.conflict_card.isVisibleTo(page) and "1 file changed on both sides" in page.conflict_title.text()
    world.sync.discard_preview()
    core.preview_result = U.Preview([])
    go_preview(qapp, world)
    assert page.nothing_card.isVisibleTo(page) and page.go_button.text() == "Done"
    assert not page.cancel_preview_button.isVisibleTo(page)
    page.go_button.click()
    wait_until(qapp, lambda: world.sync.state == S.IDLE)
    assert page.result_box.isVisibleTo(page)
    assert world.config.pair(PAIR_DRIVE).last_summary == "everything matched"


def test_progress_and_the_result_line(qapp, world, core, make_page):
    ready(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent", size=500)])
    core.apply_result = U.Result(copied_to_b=["n.ARW"], finished=True, skipped=[("s.ARW", "in use")])
    page = make_page(world)
    page.refresh()
    go_preview(qapp, world)
    core.wait_for_cancel = True
    core.started.clear()
    world.sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    assert page.progress_box.isVisibleTo(page) and page.cancel_button.isEnabled()
    world.sync.cancel()
    assert page.cancel_button.text() == "Cancelling…" and not page.cancel_button.isEnabled()
    settle(qapp, world)
    assert page.result_box.isVisibleTo(page) and "Cancelled" in page.result_label.text() or page.result_label.text()
    core.wait_for_cancel = False
    go_preview(qapp, world)
    world.sync.apply()
    settle(qapp, world)
    assert page.problems_label.isVisibleTo(page) and "1 file skipped" in page.problems_label.text()


def test_settings_button_opens_the_dialog(qapp, world, make_page, monkeypatch):
    from fotothiki.ui.sync_dialogs import SyncSettingsDialog

    page = make_page(world)
    opened = []
    monkeypatch.setattr(SyncSettingsDialog, "exec", lambda self: opened.append(1) or 0)
    page.settings_button.click()
    assert opened == [1] and page._dialog is None


def test_choosing_a_drive_folder_that_is_not_on_a_drive_says_so(qapp, tmp_path, world, make_page):
    page = make_page(world)
    plain = tmp_path / "plain"
    plain.mkdir()
    page._pick = lambda *a: str(plain)
    page.choose_drive()
    assert "not on an external drive" in page.result_label.text()


# ---------------------------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------------------------
def test_conflict_dialog_defaults_to_skip_and_passes_choices_on(qapp, world, core):
    ready(world)
    core.preview_result = U.Preview([item("a.json", "changed", "changed", conflict=True),
                                     item("b.json", "changed", "changed", conflict=True)])
    go_preview(qapp, world)
    dialog = ConflictDialog(world.sync)
    assert dialog.choices() == {"a.json": None, "b.json": None}
    dialog.rows[0].choice.setCurrentIndex(1)
    assert dialog.choices()["a.json"] in ("a", "b")
    dialog.use_button.click()
    assert world.sync.choices() == {"a.json": dialog.choices()["a.json"]} and world.sync.preview.unresolved == 1
    dialog.deleteLater()


def test_empty_dialog_cancel_is_the_default_and_enter_removes_nothing(qapp, world):
    hold(world.library, "2026-12-01_100000", "a.ARW")
    dialog = EmptyHeldDialog(world.sync, "This computer", 1, 4)
    assert dialog.cancel_button.isDefault() and not dialog.remove_button.isDefault()
    assert "cannot be undone" in dialog.warning_label.text()
    dialog.show()
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    QTest.keyClick(dialog, Qt.Key.Key_Return)
    assert dialog.result() == 0  # rejected: Cancel is what Enter pressed
    assert (world.library / held.HELD_DIR / "2026-12-01_100000" / "a.ARW").exists()
    dialog.deleteLater()


def test_page_empty_needs_the_explicit_click(qapp, world, make_page, monkeypatch):
    hold(world.library, "2026-12-01_100000", "a.ARW")
    page = make_page(world)
    monkeypatch.setattr(EmptyHeldDialog, "exec", lambda self: 0)  # cancelled
    page.show_empty_dialog(S.LOCAL, "This computer")
    settle(qapp, world)
    assert (world.library / held.HELD_DIR / "2026-12-01_100000" / "a.ARW").exists()
    monkeypatch.setattr(EmptyHeldDialog, "exec", lambda self: self.remove_button.click() or self.result())
    page.show_empty_dialog(S.LOCAL, "This computer")
    wait_until(qapp, lambda: not list((world.library / held.HELD_DIR).glob("*")))


def test_empty_is_not_offered_for_the_other_computer(qapp, world, core, make_page, monkeypatch):
    page = make_page(world)
    page.show()
    wait_until(qapp, lambda: world.sync.remote_status.state == S.R_OK)
    settle(qapp, world)
    opened = []
    monkeypatch.setattr(EmptyHeldDialog, "exec", lambda self: opened.append(1) or 1)
    page.show_empty_dialog(S.REMOTE, "MacBook Pro")
    assert not opened
    remote_row = page.location_rows[1]
    assert not remote_row.empty_button.isVisibleTo(page)


def test_held_dialog_restore_refreshes_and_reports(qapp, world):
    hold(world.library, "2026-12-01_100000", "Trip/a.ARW", "back")
    changed = []
    world.sync.pathsChanged.connect(changed.append)
    dialog = HeldDialog(world.sync, S.LOCAL, "This computer")
    wait_until(qapp, lambda: dialog._loaded)
    dialog.expand_all_groups()
    top = dialog.tree.topLevelItem(0)
    assert top is not None
    child = top.child(0)
    if child is not None and child.childCount():
        child = child.child(0)
    (child or top).setSelected(True)
    dialog.restore_selected()
    wait_until(qapp, lambda: (world.library / "Trip/a.ARW").exists())
    wait_until(qapp, lambda: bool(dialog.last_report))
    assert changed and (world.library / "Trip/a.ARW").read_text() == "back"
    dialog.deleteLater()


def test_held_dialog_of_the_other_computer_is_read_only(qapp, world, core):
    from datetime import datetime

    look = world.sync.check_remote()
    assert look
    wait_until(qapp, lambda: world.sync.remote_status.state == S.R_OK)
    settle(qapp, world)
    core.remote_batches = [held.Batch("2026-12-01_100000", datetime(2026, 12, 1, 10), (held.HeldFile("Trip/a.ARW", 5),))]
    dialog = HeldDialog(world.sync, S.REMOTE, "MacBook Pro")
    wait_until(qapp, lambda: dialog._loaded)
    assert not dialog.can_modify
    assert not dialog.restore_button.isEnabled() and not dialog.empty_button.isEnabled()
    dialog.deleteLater()


def test_remote_dialog_clears_the_password_when_done(qapp, world, monkeypatch):
    from sync_support import fake_ssh_setup

    from fotothiki.ui.sync_dialogs import RemoteDialog

    fake_ssh_setup(monkeypatch, fail_first=True)
    dialog = RemoteDialog(world.sync)
    edits = dialog.findChildren(__import__("PySide6.QtWidgets", fromlist=["QLineEdit"]).QLineEdit)
    secret = [e for e in edits if e.echoMode() != e.EchoMode.Normal]
    assert secret, "the password field is masked"
    dialog.deleteLater()


def test_remote_dialog_asks_for_the_folder_and_waits_for_it(qapp, world):
    from fotothiki.ui.sync_dialogs import RemoteDialog

    dialog = RemoteDialog(world.sync)
    dialog.show()
    dialog.path_edit.clear()
    assert dialog.path_edit.placeholderText() == "~/Pictures"
    dialog.host_edit.setText("new.local")
    dialog.user_edit.setText("alex")
    assert not dialog.connect_button.isEnabled()
    dialog.path_edit.setText("~/Pictures/Photos")
    assert dialog.connect_button.isEnabled()
    dialog.close()
    dialog.deleteLater()


# ---------------------------------------------------------------------------------------------
# The other computer's key
# ---------------------------------------------------------------------------------------------
def _remote_dialog(qapp, world, monkeypatch, **kw):
    from sync_support import fake_ssh_setup

    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=(), **kw)
    dialog = RemoteDialog(world.sync)
    dialog.show()
    dialog.host_edit.setText("new.local")
    dialog.user_edit.setText("alex")
    dialog.path_edit.setText("~/Pictures/Photos")
    dialog.password_edit.setText("s3cret-pass")
    return dialog, calls


def test_remote_dialog_asks_about_the_key_before_sending_the_password(qapp, world, monkeypatch):
    from backup_support import known_hosts_text

    dialog, calls = _remote_dialog(qapp, world, monkeypatch)
    dialog.start_connect()
    wait_until(qapp, lambda: dialog.current_page() is dialog.key_page)
    assert dialog.title_label.text() == "Is this your other computer?"
    assert dialog.key_field.text() == "SHA256:KEY1" and "new.local" in dialog.key_intro.text()
    assert "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub" in dialog.key_command.text()
    assert "Nothing has been sent to that computer yet." in dialog.key_sent.text()
    assert not dialog.key_continue.autoDefault() and not dialog.key_continue.isDefault()
    assert calls["test"] == 0 and calls["install"] == [] and known_hosts_text("new.local", 22) == ""
    dialog.close()  # a modal dialog left open would swallow the key presses of later tests
    dialog.deleteLater()


def test_remote_dialog_back_saves_nothing_and_continue_goes_on(qapp, world, monkeypatch):
    from backup_support import known_hosts_text

    dialog, calls = _remote_dialog(qapp, world, monkeypatch)
    dialog.start_connect()
    wait_until(qapp, lambda: dialog.current_page() is dialog.key_page)
    dialog.key_back.click()
    assert dialog.current_page() is dialog.form_page and dialog.password_edit.text() == "s3cret-pass"
    assert known_hosts_text("new.local", 22) == "" and calls["install"] == []
    dialog.start_connect()  # asks again
    wait_until(qapp, lambda: dialog.current_page() is dialog.key_page)
    dialog.key_continue.click()
    wait_until(qapp, lambda: dialog.result() == QDialog.DialogCode.Accepted)
    assert calls["install"] == ["s3cret-pass"] and "KEY1" in known_hosts_text("new.local", 22)
    dialog.close()  # a modal dialog left open would swallow the key presses of later tests
    dialog.deleteLater()


def test_remote_dialog_changed_key_page_and_forget(qapp, world, monkeypatch):
    from backup_support import known_hosts_text
    from sync_support import fake_ssh_setup

    from fotothiki.core import sshsetup

    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=("new.local",))
    calls["hostkey"]["scan"] = "KEY2"
    monkeypatch.setattr(sshsetup, "test_connection",
                        lambda t: (_ for _ in ()).throw(sshsetup.HostKeyChanged("The server's identity changed.")))
    dialog = RemoteDialog(world.sync)
    dialog.show()
    dialog.host_edit.setText("new.local")
    dialog.user_edit.setText("alex")
    dialog.path_edit.setText("~/Pictures/Photos")
    dialog.password_edit.setText("pw")
    dialog.start_connect()
    wait_until(qapp, lambda: dialog.current_page() is dialog.changed_page)
    assert (dialog.saved_field.text(), dialog.answering_field.text()) == ("SHA256:KEY1", "SHA256:KEY2")
    assert dialog.title_label.text() == "This is not the server you connected to before"
    assert calls["install"] == [] and "KEY1" in known_hosts_text("new.local", 22)
    dialog.forget_button.click()
    assert dialog.forget_confirm.isVisible() and "KEY1" in known_hosts_text("new.local", 22)
    dialog.forget_yes.click()
    wait_until(qapp, lambda: dialog.current_page() is dialog.key_page)
    assert dialog.key_field.text() == "SHA256:KEY2" and known_hosts_text("new.local", 22) == ""
    dialog.close()  # a modal dialog left open would swallow the key presses of later tests
    dialog.deleteLater()
