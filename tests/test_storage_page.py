from datetime import datetime

import pytest
from PySide6.QtCore import QTimer

from fotothiki import storagesync as ss
from fotothiki.core import storage_config as sc
from fotothiki.core.storagesync import engine as eng
from fotothiki.ui import storage_format as fmt
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.rails import Rail, RailItem
from fotothiki.ui.storage_page import QuitDialog, StoragePage
from fotothiki.ui.sync_page import SyncPage
from fotothiki.sync import SyncManager

TODAY = datetime(2026, 12, 12, 14, 32)


@pytest.fixture
def make_storage(qapp, state, tmp_path):
    made = []

    def make(enabled=True, **status):
        cfg = sc.StorageConfig(file_path=tmp_path / f"storage{len(made)}.json", enabled=enabled,
                               kind=sc.KIND_S3 if enabled else "", device_name="Studio PC")
        s = ss.StorageSync(state.drives, cfg, autostart=False)
        s._status = ss.Status(state=ss.IDLE if enabled else ss.OFF, last_sync=TODAY, **status)
        if enabled:
            s._storage = ss.StorageInfo(sc.KIND_S3, "S3", "s3.example.com · photos/library", 48_112, 205_000_000_000,
                                        ss.HeldStats(57, 2_100_000_000, ("shown",)), 30, True)
            s._library = ss.LibraryInfo(None, "~/Pictures/Photos", True, 48_112, 205_000_000_000, "everything",
                                        ss.HeldStats(312, 7_400_000_000))
            s._devices = [ss.DeviceRow("a", "Studio PC", TODAY, True),
                          ss.DeviceRow("b", "Laptop", datetime(2026, 12, 12, 13, 50)),
                          ss.DeviceRow("c", "Phone", datetime(2026, 12, 9, 22, 14))]
        s.calls = []
        for name in ("sync_now", "stop", "pause", "rejoin"):
            setattr(s, name, lambda name=name: s.calls.append(name) or True)
        s.note_change = lambda: s.calls.append("note_change")
        s.unsent = lambda: s._status.waiting
        made.append(s)
        return s

    yield make
    for s in made:
        s.shutdown()


def change(s, **fields):
    for k, v in fields.items():
        setattr(s, "_" + k, v)
    s.changed.emit()


def record(page):
    got = []
    for name in ("setupRequested", "joinRequested", "questionsRequested", "settingsRequested", "loginRequested",
                 "keepRequested"):
        getattr(page, name).connect(lambda n=name: got.append(n))
    page.heldRequested.connect(lambda k: got.append(("held", k)))
    page.emptyRequested.connect(lambda k: got.append(("empty", k)))
    return got


def test_off_view(qapp, make_storage):
    s = make_storage(enabled=False)
    page = StoragePage(s)
    got = record(page)
    assert page.top_title.text() == "Storage sync is off"
    assert page.top_button.text() == "Set up…"
    assert page.top_sub.text().startswith("Keeps this library the same on your computers and your phone")
    assert page.off_label.text() == "Until you set it up, nothing is contacted and nothing is uploaded."
    assert not page.warning_label.isHidden() and "not encrypted" in page.warning_label.text()
    assert page.on_box.isHidden() and not page.settings_button.isEnabled()
    page.top_button.click()
    assert got == ["setupRequested"] and s.calls == []


def test_on_view_lists_the_storage_and_this_computer_first(qapp, make_storage):
    s = make_storage()
    page = StoragePage(s, now=lambda: datetime(2026, 12, 12, 15, 0))
    assert page.top_title.text() == "Everything is in sync"
    assert page.off_label.isHidden() and page.warning_label.isHidden() and page.settings_button.isEnabled()
    assert len(page.storage_rows) == 1 and len(page.device_rows) == 3
    assert page.storage_rows[0].line_labels[0].text() == "48,112 files · 205 GB"
    assert page.storage_rows[0].held_label.text() == "Held for 30 days: 57 files · 2.1 GB"
    assert page.storage_rows[0].status_label.text() == "Connected"
    names = [r.name_label.text() for r in page.device_rows]
    assert names[0].startswith("This computer") and "Studio PC" in names[0]
    assert names[1:] == ["Laptop", "Phone"]
    assert page.device_rows[1].line_labels[0].text() == "Last synced today, 13:50"


def test_this_computers_row_has_a_change_link_and_its_own_holding_days(qapp, make_storage):
    s = make_storage()
    page = StoragePage(s)
    got = record(page)
    row = page.device_rows[0]
    assert row.line_labels[0].text() == "~/Pictures/Photos · keeps everything · 205 GB"
    assert row.link_button is not None and row.link_button.text() == "Change…"
    assert all(r.link_button is None for r in page.device_rows[1:]) and page.storage_rows[0].link_button is None
    row.link_button.click()
    assert got == ["keepRequested"]
    change(s, library=ss.LibraryInfo(None, "~/Pictures/Photos", True, 100, 41_000_000_000, "chosen",
                                     ss.HeldStats(3, 1_000_000), hold_days=14, skipped=2))
    row = page.device_rows[0]
    assert row.line_labels[0].text() == "~/Pictures/Photos · keeps chosen folders · 41.0 GB"
    assert row.held_label.text() == "Held for 14 days: 3 files · 1.0 MB"  # not the storage's 30 days
    assert page.storage_rows[0].held_label.text() == "Held for 30 days: 57 files · 2.1 GB"


def test_the_top_button_does_what_its_state_says(qapp, make_storage):
    s = make_storage(waiting=12)
    page = StoragePage(s)
    got = record(page)
    assert page.top_title.text() == "12 changes waiting"
    page.top_button.click()
    assert s.calls == ["sync_now"]
    change(s, status=ss.Status(state=ss.SYNCING, waiting=12))
    assert page.top_button.text() == "Stop"
    page.top_button.click()
    change(s, status=ss.Status(state=ss.IDLE, joining=True, first_upload=True, paused=True))
    assert page.top_button.text() == "Resume"
    page.top_button.click()
    change(s, status=ss.Status(state=ss.SYNCING, joining=True, first_upload=True))
    assert page.top_button.text() == "Pause"
    page.top_button.click()
    change(s, status=ss.Status(state=ss.IDLE, problem=eng.OUTDATED))
    assert page.top_button.text() == "Join again…"
    page.top_button.click()
    assert s.calls == ["sync_now", "stop", "sync_now", "pause", "rejoin"]
    for status, text, signal in (
        (ss.Status(state=ss.IDLE, questions=3), "Answer…", "questionsRequested"),
        (ss.Status(state=ss.IDLE, joining=True, join_waits=True), "Show…", "joinRequested"),
        (ss.Status(state=ss.IDLE, problem=eng.OTHER_LIBRARY), "Settings…", "settingsRequested"),
        (ss.Status(state=ss.IDLE, problem=ss.P_HOST), "Log in again…", "loginRequested"),
        (ss.Status(state=ss.IDLE, problem=ss.P_LOGIN), "Log in again…", "loginRequested"),
    ):
        change(s, status=status)
        assert page.top_button.text() == text
        got.clear()
        page.top_button.click()
        assert got == [signal]
    change(s, status=ss.Status(state=ss.IDLE, problem=eng.NEWER))
    assert page.top_button.isHidden()


def test_progress_updates_the_card_without_a_full_refresh(qapp, make_storage):
    s = make_storage(waiting=12)
    page = StoragePage(s)
    s._status = ss.Status(state=ss.SYNCING, joining=True, first_upload=True)
    run = ss.Run(eng.MOVING, 3180, 48_112, 12_800_000_000, 205_000_000_000, "Trips/a.ARW", eng.UP, 10_900_000.0, 17_400.0)
    s._run = run
    s.progressChanged.emit(run)
    assert page.top_title.text() == "First upload to the storage"
    assert page.top_bar.value() == 6 and not page.top_bar.isHidden()
    assert page.top_sub.text().startswith("12.8 of 205 GB · 3,180 of 48,112 files")
    assert page.top_current.text() == "↑ Trips/a.ARW"
    assert page.note_label.text().startswith("You can keep working")


def test_view_and_empty_now_name_the_holding_folder(qapp, make_storage):
    s = make_storage()
    page = StoragePage(s)
    got = record(page)
    page.storage_rows[0].view_button.click()
    page.storage_rows[0].empty_button.click()
    page.device_rows[0].view_button.click()
    page.device_rows[0].empty_button.click()
    assert got == [("held", "storage"), ("empty", "storage"), ("held", "local"), ("empty", "local")]
    assert page.device_rows[1].view_button.isHidden()


def test_nothing_held_shows_no_links(qapp, make_storage):
    s = make_storage()
    s._storage = ss.StorageInfo(sc.KIND_S3, "S3", "x", 1, 1, ss.HeldStats(0, 0), 30, True)
    page = StoragePage(s)
    assert page.storage_rows[0].view_button.isHidden() and page.storage_rows[0].empty_button.isHidden()
    assert page.storage_rows[0].held_label.text() == "Held for 30 days: nothing"


# ---- the switch in the Sync page ---------------------------------------------------------------------
@pytest.fixture
def sync_page(qapp, state, make_storage):
    pages = []

    def make(storage):
        page = SyncPage(state, SyncManager(state.drives), storage=storage)
        page.resize(900, 800)
        pages.append(page)
        return page

    yield make
    for page in pages:
        page.close_dialogs()
        page.deleteLater()


def test_the_switch_defaults_to_computers_while_off_and_to_storage_once_on(qapp, make_storage, sync_page):
    off = sync_page(make_storage(enabled=False))
    off.show()
    assert off.view() == "computers" and not off.main.isHidden() and off.storage_page.isHidden()
    on = sync_page(make_storage())
    on.show()
    assert on.view() == "storage" and on.main.isHidden() and not on.storage_page.isHidden()
    assert on.switch.view() == "storage" and on.storage_page.switch.view() == "storage"


def test_turning_it_on_moves_to_the_storage_view_until_the_owner_chose(qapp, make_storage, sync_page):
    s = make_storage(enabled=False)
    page = sync_page(s)
    page.show()
    assert page.view() == "computers"
    s.config.enabled = True
    change(s, status=ss.Status(state=ss.IDLE, last_sync=TODAY))
    assert page.view() == "storage"
    page.storage_page.switch.buttons["computers"].click()
    assert page.view() == "computers" and not page.main.isHidden()
    s.changed.emit()
    assert page.view() == "computers"  # the owner's choice stays
    page.switch.buttons["storage"].click()
    assert page.view() == "storage" and page.main.isHidden()


def test_the_page_without_a_storage_manager_is_as_before(qapp, state):
    page = SyncPage(state, SyncManager(state.drives))
    assert page.storage_page is None and page.switch is None and page.view() == "computers"
    page.set_view("storage")
    assert page.view() == "computers"


def test_the_storage_pages_signals_reach_the_sync_page_and_local_held_opens_the_known_window(
        qapp, make_storage, sync_page, monkeypatch):
    s = make_storage()
    page = sync_page(s)
    got = []
    page.heldRequested.connect(lambda k: got.append(("held", k)))
    page.setupRequested.connect(lambda: got.append("setup"))
    page.questionsRequested.connect(lambda: got.append("questions"))
    opened = []
    monkeypatch.setattr(page, "show_held_dialog", lambda key, name: opened.append(("held", key, name)))
    monkeypatch.setattr(page, "show_empty_dialog", lambda key, name: opened.append(("empty", key, name)))
    windows = []
    monkeypatch.setattr(page, "show_storage_dialog", windows.append)
    sp = page.storage_page
    sp.heldRequested.emit("storage")
    sp.heldRequested.emit("local")
    sp.emptyRequested.emit("local")
    sp.emptyRequested.emit("storage")
    sp.setupRequested.emit()
    sp.questionsRequested.emit()
    sp.joinRequested.emit()
    sp.settingsRequested.emit()
    sp.loginRequested.emit()
    assert got == [("held", "storage"), "setup", "questions"]
    assert windows == ["held", "empty", "setup", "questions", "join", "settings", "login"]
    assert opened == [("held", "local", "this computer"), ("empty", "local", "this computer")]


# ---- the dot on the Sync button ---------------------------------------------------------------------
def test_rail_dot(qapp):
    rail = Rail([RailItem("sync", "arrows-clockwise", "Sync", checkable=True)], side="right")
    assert rail.dot("sync") == "" and rail.button("sync").toolTip() == "Sync"
    rail.set_dot("sync", "white", "12 changes waiting")
    assert rail.dot("sync") == "white" and rail.button("sync").toolTip() == "12 changes waiting"
    rail.set_dot("sync", "orange", "3 questions wait for your answer")
    assert rail.dot("sync") == "orange"
    rail.set_dot("sync", "", "ignored")
    assert rail.dot("sync") == "" and rail.button("sync").toolTip() == "Sync"
    assert not rail._dots["sync"].isVisibleTo(rail)


@pytest.fixture
def window(qapp, state, make_storage):
    made = []

    def make(storage):
        w = MainWindow(state, storage=storage)
        made.append(w)
        return w

    yield make
    for w in made:
        w.shutdown()


def test_the_main_window_shows_the_status_as_a_dot(qapp, make_storage, window):
    s = make_storage()
    w = window(s)
    rail = w.left_rail
    assert rail.dot("sync") == "" and rail.button("sync").toolTip() == "Sync"
    change(s, status=ss.Status(state=ss.IDLE, waiting=12, last_sync=TODAY))
    assert rail.dot("sync") == "white" and rail.button("sync").toolTip() == "12 changes waiting"
    change(s, status=ss.Status(state=ss.IDLE, questions=3, last_sync=TODAY))
    assert rail.dot("sync") == "orange" and rail.button("sync").toolTip() == "3 questions wait for your answer"
    change(s, status=ss.Status(state=ss.IDLE, problem=ss.P_LOGIN))
    assert rail.dot("sync") == "orange"
    run = ss.Run(eng.MOVING, 4, 12, 1, 2)
    s._status = ss.Status(state=ss.SYNCING, waiting=12)
    s._run = run
    s.progressChanged.emit(run)
    assert rail.dot("sync") == "white" and rail.button("sync").toolTip() == "Syncing · 5 of 12"
    change(s, status=ss.Status())
    assert rail.dot("sync") == ""


def test_library_changes_tell_the_storage_sync(qapp, state, tmp_path, make_storage, window):
    s = make_storage()
    w = window(s)
    w.session.editsSaved.emit(tmp_path / "a.xmp")
    w.tags.changed.emit()
    state.folderMoved.emit(tmp_path / "a", tmp_path / "b")
    w.duplicates.photosGone.emit([tmp_path / "a.jpg"])
    w.content.grid.trashRequested.emit()
    assert s.calls.count("note_change") == 5
    s.calls.clear()
    s.pathsChanged.emit([str(tmp_path / "x.jpg")])  # what its own sync brought is not a change to send back
    assert "note_change" not in s.calls
    w.sync.pathsChanged.emit([str(tmp_path / "y.jpg")])  # what the Sync between computers brought is
    assert "note_change" in s.calls


# ---- quitting with changes waiting -----------------------------------------------------------------
def pick(monkeypatch, choice):
    seen = []

    def fake_exec(self):
        seen.append(self.windowTitle())
        self.choice = choice
        return 0

    monkeypatch.setattr(QuitDialog, "exec", fake_exec)
    return seen


def test_quit_dialog_words(qapp):
    d = QuitDialog(12)
    assert d.windowTitle() == "12 changes are not on the storage yet"
    assert d.body_label.text() == "They are safe on this computer and go up the next time Fotothiki is open."
    assert [b.text() for b in (d.cancel_button, d.quit_button, d.send_button)] == [
        "Cancel", "Quit, send them next time", "Send them, then quit"]
    assert d.choice == "cancel"
    d.quit_button.click()
    assert d.choice == "quit"
    d2 = QuitDialog(1)
    d2.send_button.click()
    assert d2.choice == "send"
    d3 = QuitDialog(1)
    d3.reject()
    assert d3.choice == "cancel"


def test_closing_with_nothing_waiting_asks_nothing(qapp, make_storage, window, monkeypatch):
    s = make_storage()
    w = window(s)
    seen = pick(monkeypatch, "cancel")
    w.show()
    assert w.close() and seen == []


def test_closing_with_changes_waiting_cancel_stays_quit_goes(qapp, make_storage, window, monkeypatch):
    s = make_storage(waiting=12)
    w = window(s)
    w.show()
    seen = pick(monkeypatch, "cancel")
    assert not w.close() and seen == ["12 changes are not on the storage yet"] and w.isVisible()
    pick(monkeypatch, "quit")
    assert w.close() and not w.isVisible()
    assert "sync_now" not in s.calls


def test_send_them_then_quit_waits_for_the_sync_to_finish(qapp, make_storage, window, monkeypatch):
    s = make_storage(waiting=12)
    w = window(s)
    w.show()
    pick(monkeypatch, "send")
    assert not w.close()
    assert s.calls == ["sync_now"] and w.isVisible()
    assert not w.close() and w.isVisible()  # pressing close again does not ask again or quit
    QTimer.singleShot(0, lambda: s.syncFinished.emit(ss.Outcome(True, False, "12 sent")))
    from conftest import wait_until

    wait_until(qapp, lambda: not w.isVisible())
    assert s.calls == ["sync_now"]


# ---------------------------------------------------------------------------------------------
# The windows behind the buttons
# ---------------------------------------------------------------------------------------------
def test_every_button_of_the_storage_view_has_its_window(qapp, make_storage, sync_page):
    from fotothiki.ui import storage_dialogs as sd
    from fotothiki.ui import storage_setup as su

    s = make_storage()
    s.load_held = lambda: True
    s.check_storage = lambda: True
    s._questions = [ss.QuestionView("big_delete|here|", ss.Q_BIG_DELETE, "A big deletion", text="x", count=1,
                                    choices=(ss.Choice("No, put them back", "no"),))]
    page = sync_page(s)
    wanted = {"setup": su.SetupDialog, "login": su.LoginDialog, "join": su.JoinDialog, "questions": sd.QuestionsDialog,
              "held": sd.StorageHeldDialog, "check": sd.CheckDialog, "turn-off": sd.TurnOffDialog,
              "empty": sd.EmptyStorageHeldDialog, "settings": sd.StorageSettingsDialog}
    for which, kind in wanted.items():
        dialog = page.make_storage_dialog(which)
        assert isinstance(dialog, kind), which
        dialog.reject()
        dialog.deleteLater()
    s._questions = []
    assert page.make_storage_dialog("questions") is None
    s._storage = ss.StorageInfo(sc.KIND_S3, "S3", "x", 1, 1, ss.HeldStats(0, 0), 30, True)
    assert page.make_storage_dialog("empty") is None  # nothing is held: nothing to empty


def test_turn_off_and_empty_now_act_only_after_their_confirmation(qapp, make_storage, sync_page, monkeypatch):
    from PySide6.QtWidgets import QDialog

    s = make_storage()
    calls = []
    s.turn_off = lambda: calls.append("off")
    s.empty_held = lambda names: calls.append(names) or True
    page = sync_page(s)
    answer = [QDialog.DialogCode.Rejected]
    monkeypatch.setattr(QDialog, "exec", lambda self: answer[0])
    page.show_storage_dialog("turn-off")
    page.show_storage_dialog("empty")
    assert calls == []
    answer[0] = QDialog.DialogCode.Accepted
    page.show_storage_dialog("turn-off")
    page.show_storage_dialog("empty")
    assert calls == ["off", ["shown"]]


def test_a_link_in_the_settings_opens_its_window_after_the_settings_close(qapp, make_storage, sync_page, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from fotothiki.ui import storage_dialogs as sd

    s = make_storage()
    s.check_storage = lambda: True
    page = sync_page(s)
    opened = []

    def fake_exec(self):
        opened.append(type(self).__name__)
        if isinstance(self, sd.StorageSettingsDialog):
            self.check_button.click()
            return self.result()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    page.show_storage_dialog("settings")
    assert opened == ["StorageSettingsDialog", "CheckDialog"]


def test_the_keep_window_is_made_and_the_join_window_opens_it_after_it_closes(qapp, make_storage, sync_page, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from fotothiki.ui import storage_dialogs as sd
    from fotothiki.ui import storage_setup as su

    s = make_storage()
    s.load_keep = lambda: True
    s.join_summary = lambda: ss.JoinSummary(1, 0, 0, 5, 20_000, 0, 0, free_space=100)
    page = sync_page(s)
    dialog = page.make_storage_dialog("keep")
    assert isinstance(dialog, sd.KeepDialog)
    dialog.reject()
    dialog.deleteLater()
    opened = []

    def fake_exec(self):
        opened.append(type(self).__name__)
        if isinstance(self, su.JoinDialog):
            self.choose_button.click()
        return self.result()

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    page.show_storage_dialog("join")
    assert opened == ["JoinDialog", "KeepDialog"]
    opened.clear()
    page.storage_page.keepRequested.emit()  # "Change…" on this computer's row
    assert opened == ["KeepDialog"]


def test_files_that_could_not_leave_are_said_once(qapp, make_storage, sync_page, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from fotothiki.ui import storage_dialogs as sd

    s = make_storage()
    page = sync_page(s)
    page.show()
    shown = []
    monkeypatch.setattr(QDialog, "exec", lambda self: shown.append(self.body_label.text()) or 0)
    s.freedFinished.emit(ss.FreedResult(10, 1000, ()))  # everything left: nothing to say
    assert shown == []
    s.freedFinished.emit(ss.FreedResult(10, 1000, (("Trips/a.jpg", "not on the storage yet"),) * 12))
    assert shown == ["12 files stay on this computer because they are not on the storage yet. They go after the next sync."]
    assert sd.kept_note_text(1).startswith("1 file stays on this computer because it is not on")
