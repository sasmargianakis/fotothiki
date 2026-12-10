import threading
from pathlib import Path

import pytest
from backup_support import KeyFlow, known_hosts_text, collect, live, make_manager, make_photos, managers, snap, stamp, stub_connected  # noqa: F401
from backup_support import existing_repo, ready_repo, template_repo  # noqa: F401
from conftest import wait_until
from PySide6.QtCore import QEvent, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeyEvent
from PySide6.QtWidgets import QLineEdit

from fotothiki import backup as backup_mod
from fotothiki.backup import ProbeResult, Run
from fotothiki.core import secrets
from fotothiki.core.restic import ResticError
from fotothiki.ui.backup_dialogs import BackupDestinationDialog, RestoreDialog


@pytest.fixture
def dialogs():
    made = []
    yield made
    for d in made:
        d.close()
        d.deleteLater()


@pytest.fixture
def destination(dialogs):
    def make(manager):
        d = BackupDestinationDialog(manager)
        dialogs.append(d)
        d.show()
        return d

    return make


def fake_probe(manager, monkeypatch, result: ProbeResult):
    """Make ``manager.probe`` answer with ``result`` without any network; records what it was given."""
    calls = []

    def probe(host, user, port=22, storage_password=""):
        calls.append((host, user, port, storage_password))
        manager._task_thread = type("T", (), {"join": lambda self, timeout=None: None, "is_alive": lambda self: False})()
        manager.busyChanged.emit(True)
        QTimer.singleShot(0, lambda: manager._on_task_done("probe", result.ok, result.message, result))

    monkeypatch.setattr(manager, "probe", probe)
    return calls


# ---------------------------------------------------------------------------
# Connect: step 1 with fields (no network)
# ---------------------------------------------------------------------------
def test_step_one_fields_are_prefilled_and_masked(make_manager, destination):
    m = make_manager()
    m.config.host, m.config.user = "box.example", "u1"
    d = destination(m)
    assert d.mode() == "connect"
    assert d.host_edit.text() == "box.example" and d.user_edit.text() == "u1"
    assert d.host_edit.placeholderText() == "storage.example.com"
    assert d.storage_edit.echoMode() == QLineEdit.EchoMode.Password
    assert "not saved" in d.storage_note.text()
    assert d.connect_button.isEnabled()
    d.host_edit.clear()
    assert not d.connect_button.isEnabled()


def test_failed_probe_stays_on_step_one(qapp, make_manager, destination, monkeypatch):
    m = make_manager()
    calls = fake_probe(m, monkeypatch, ProbeResult(False, "Could not reach the server.", "", ""))
    d = destination(m)
    d.host_edit.setText(" box.example ")
    d.user_edit.setText("u1")
    d.storage_edit.setText("s3cret")
    d.connect_button.click()
    qapp.processEvents()
    assert calls[0][1:] == ("u1", 22, "s3cret") and calls[0][0].strip() == "box.example"
    assert d.current_page() is d.connect_page
    assert d.connect_status.isVisibleTo(d) and d.connect_status.text() == "Could not reach the server."
    assert d.connect_status.property("role") == "warn"
    assert d.connect_button.isEnabled() and d.connect_button.text() == "Connect"
    assert d.storage_edit.text() == "s3cret"  # kept so a retry does not need typing again


def test_probe_ok_goes_to_the_password_step(qapp, make_manager, destination, monkeypatch):
    for repository, page, text in (("missing", "new_page", "No backup on this storage yet"),
                                   ("present", "existing_page", "already exists")):
        m = make_manager()
        fake_probe(m, monkeypatch, ProbeResult(True, "ok", "SHA256:abc", repository))
        d = destination(m)
        d.host_edit.setText("box.example")
        d.user_edit.setText("u1")
        d.storage_edit.setText("s3cret")
        d.connect_button.click()
        qapp.processEvents()
        assert d.current_page() is getattr(d, page)
        assert d.new_fingerprint.text() == "Server key: SHA256:abc"
        assert d.storage_edit.text() == ""  # no longer needed, gone from the field
        if repository == "missing":
            assert "No backup on this storage yet. Choose a backup password." in d.new_intro.text()


def test_busy_state_while_connecting(qapp, make_manager, destination, monkeypatch):
    m = make_manager()
    monkeypatch.setattr(m, "probe", lambda *a, **k: setattr(m, "_task_thread", object()))
    d = destination(m)
    d.host_edit.setText("h")
    d.user_edit.setText("u")
    d.connect_button.click()
    assert d.connect_button.text() == "Connecting…" and not d.connect_button.isEnabled()
    assert not d.host_edit.isEnabled() and not d.storage_edit.isEnabled()
    m._task_thread = None
    m.probeFinished.emit(ProbeResult(False, "nope", "", ""))
    assert d.host_edit.isEnabled() and d.connect_button.text() == "Connect"


def test_new_password_validation(make_manager, destination):
    d = destination(make_manager())
    d.show_password_step("missing", "SHA256:abc")
    assert not d.create_button.isEnabled()
    d.new_edit.setText("short")
    assert "at least 8" in d.new_hint.text() and not d.create_button.isEnabled()
    d.new_edit.setText("longenough")
    d.repeat_edit.setText("different1")
    assert "match" in d.new_hint.text() and not d.create_button.isEnabled()
    d.repeat_edit.setText("longenough")
    assert d.new_hint.text() == "" and d.create_button.isEnabled()
    assert d.new_edit.echoMode() == QLineEdit.EchoMode.Password and d.repeat_edit.echoMode() == QLineEdit.EchoMode.Password


def test_passwords_are_cleared_when_the_dialog_closes(make_manager, destination):
    d = destination(make_manager())
    d.show_password_step("missing", "")
    d.new_edit.setText("longenough")
    d.repeat_edit.setText("longenough")
    d.storage_edit.setText("s3cret")
    d.reject()
    assert d.new_edit.text() == d.repeat_edit.text() == d.storage_edit.text() == ""


# ---------------------------------------------------------------------------
# Connect end to end against a local repository
# ---------------------------------------------------------------------------
@live
def test_connect_and_create_a_new_backup(qapp, make_manager, destination, tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(tmp_path / "newrepo"))
    m = make_manager()
    d = destination(m)
    assert d.local_label.isVisibleTo(d) and not d.host_edit.isVisibleTo(d)
    assert d.connect_button.isEnabled()
    d.connect_button.click()
    wait_until(qapp, lambda: d.current_page() is d.new_page)
    d.new_edit.setText("longenough")
    d.repeat_edit.setText("nope-nope1")
    assert not d.create_button.isEnabled()
    d.repeat_edit.setText("longenough")
    accepted = collect(d.accepted)
    assert not m.connected
    d.create_button.click()
    assert d.create_button.text() == "Creating…"
    wait_until(qapp, lambda: accepted, 30)
    assert m.connected and secrets.get_secret("repository-password") == "longenough"
    assert d.new_edit.text() == ""  # cleared when it closed
    wait_until(qapp, lambda: not m.busy)


@live
def test_connect_to_an_existing_backup_with_a_wrong_then_right_password(qapp, make_manager, destination, existing_repo):
    m = make_manager()
    d = destination(m)
    d.connect_button.click()
    wait_until(qapp, lambda: d.current_page() is d.existing_page)
    d.existing_edit.setText("wrong-password")
    d.open_button.click()
    wait_until(qapp, lambda: d.existing_status.isVisibleTo(d))
    assert d.existing_status.text() == "That is not the backup's password."
    assert d.existing_status.property("role") == "warn"
    assert d.isVisible() and not m.connected and d.existing_edit.text() == ""
    accepted = collect(d.accepted)
    d.existing_edit.setText("hunter2")
    d.open_button.click()
    wait_until(qapp, lambda: accepted, 30)
    assert m.connected
    wait_until(qapp, lambda: not m.busy)


def test_the_server_field_takes_an_optional_port(qapp, make_manager, destination, monkeypatch):
    m = make_manager()
    calls = fake_probe(m, monkeypatch, ProbeResult(False, "Could not reach the server.", "", ""))
    d = destination(m)
    assert d.host_note.text() == "Add :port if your server does not use 22."
    assert d.host_note.property("role") == "note"
    for typed, expected in (("box.example", ("box.example", 22)), ("box.example:23", ("box.example", 23)),
                            ("[2001:db8::1]:2222", ("2001:db8::1", 2222))):
        d.host_edit.setText(typed)
        d.user_edit.setText("u1")
        d._probing = False
        d.connect_button.click()
        qapp.processEvents()
        assert calls[-1][:3] == (expected[0], "u1", expected[1])
        wait_until(qapp, lambda: not d._probing)


def test_a_bad_port_is_said_and_nothing_is_sent(qapp, make_manager, destination, monkeypatch):
    m = make_manager()
    calls = fake_probe(m, monkeypatch, ProbeResult(False, "x", "", ""))
    d = destination(m)
    d.host_edit.setText("box.example:abc")
    d.user_edit.setText("u1")
    d.connect_button.click()
    qapp.processEvents()
    assert calls == [] and d.connect_status.isVisibleTo(d)
    assert d.connect_status.text() == "The port must be a number from 1 to 65535."
    assert d.connect_button.isEnabled() and d.host_edit.isEnabled()


def test_a_saved_port_other_than_22_is_shown_in_both_pages(make_manager, destination):
    m = make_manager()
    m.config.host, m.config.user, m.config.port = "box.example", "u1", 23
    assert destination(m).host_edit.text() == "box.example:23"  # reconnecting keeps meaning the same port
    m = make_manager()
    m.config.host, m.config.user = "box.example", "u1"
    assert destination(m).host_edit.text() == "box.example"


# ---------------------------------------------------------------------------
# Connected mode
# ---------------------------------------------------------------------------
def test_connected_summary_and_disconnect(qapp, stub_connected, destination, monkeypatch):
    m = stub_connected()
    monkeypatch.setattr(m, "fingerprint", lambda: "SHA256:xyz")
    d = destination(m)
    assert d.mode() == "connected"
    assert d.server_value.text() == "u123-sub1.storage.example.com" and d.user_value.text() == "u123-sub1"
    m.config.port = 23
    d._fill_connected()
    assert d.server_value.text() == "u123-sub1.storage.example.com:23"  # the port shows when it is not 22
    m.config.port = 22
    d._fill_connected()
    assert d.key_value.text() == "SHA256:xyz"
    assert d.password_note.text() == f"The backup password is kept in {secrets.backend_label()}."
    d.disconnect_button.click()
    assert d.confirm.isVisibleTo(d) and not d.actions.isVisibleTo(d)
    d.confirm_no.click()
    assert m.connected and d.actions.isVisibleTo(d) and not d.confirm.isVisibleTo(d)
    d.disconnect_button.click()
    d.confirm_yes.click()
    assert not m.connected and m.config.host == ""
    assert d.mode() == "connect" and d.host_edit.text() == "u123-sub1.storage.example.com"
    assert secrets.get_secret("repository-password") is None


@live
def test_verify_backup(qapp, ready_repo, make_manager, destination):
    m = make_manager()
    d = destination(m)
    assert d.mode() == "connected" and d.server_value.text() == "Local test repository"
    d.verify_button.click()
    assert d.verify_button.text() == "Checking…" and not d.verify_button.isEnabled()
    wait_until(qapp, lambda: d.verify_status.isVisibleTo(d), 60)
    assert "checks out" in d.verify_status.text() and d.verify_status.property("role") == "ok"
    assert d.verify_button.isEnabled() and d.verify_button.text() == "Verify backup"


def test_verify_failure_is_orange(qapp, stub_connected, destination, monkeypatch):
    m = stub_connected()
    d = destination(m)
    monkeypatch.setattr(m, "verify", lambda: setattr(m, "_task_thread", object()))
    d.verify_button.click()
    m._task_thread = None
    m.taskFinished.emit("verify", False, "The server did not answer.")
    assert d.verify_status.text() == "The server did not answer." and d.verify_status.property("role") == "warn"


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------
def backed_up_run(qapp, m, tmp_path):
    photos = make_photos(tmp_path / "photos", **{"c/c.jpg": b"C" * 500})
    m.include(photos)
    results = collect(m.runFinished)
    m.start()
    wait_until(qapp, lambda: results, 60)
    assert results[0].ok, results[0]
    wait_until(qapp, lambda: len(m.runs()) == 1 and not m.busy)
    return photos, m.runs()[0]


@pytest.fixture
def restore_dialog(dialogs):
    def make(manager, run):
        d = RestoreDialog(manager, run)
        dialogs.append(d)
        d.show()
        return d

    return make


@live
def test_restore_end_to_end(qapp, ready_repo, make_manager, restore_dialog, tmp_path, monkeypatch):
    m = make_manager()
    photos, run = backed_up_run(qapp, m, tmp_path)
    d = restore_dialog(m, run)
    assert d.windowTitle().startswith("Restore from ") and d.snapshot_list.count() == 1
    assert d.selected_snapshot() == run.snapshots[0]
    assert d.target().name.startswith("photos ") and not d.target().exists()  # not created until the restore runs
    target = tmp_path / "restored"
    d.set_target(target)
    assert d.restore_button.isEnabled() and not d.target_problem.isVisibleTo(d)
    d.restore_button.click()
    wait_until(qapp, lambda: d.current_page() is d.done_page, 60)
    assert d.result().ok
    assert d.done_label.text().startswith("Restored ") and d.done_label.text().endswith(f" files to {target}")
    assert (target / "a.jpg").read_bytes() == b"A" * 2000 and (target / "c" / "c.jpg").exists()
    assert d.reveal_button.isVisibleTo(d)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url) or True))
    d.reveal_button.click()
    assert opened == [QUrl.fromLocalFile(str(target))]
    wait_until(qapp, lambda: m.state == "idle")
    d.done_button.click()
    assert not d.isVisible()


@live
def test_restore_refuses_a_photo_folder_and_a_non_empty_target(qapp, ready_repo, make_manager, restore_dialog, tmp_path):
    m = make_manager()
    photos, run = backed_up_run(qapp, m, tmp_path)
    d = restore_dialog(m, run)
    full = tmp_path / "full"
    full.mkdir()
    (full / "x").write_text("x")
    d.set_target(full)
    assert not d.restore_button.isEnabled()
    assert d.target_problem.isVisibleTo(d) and "not empty" in d.target_problem.text()
    d.set_target(tmp_path / "fresh")
    assert d.restore_button.isEnabled() and not d.target_problem.isVisibleTo(d)
    d.set_target(photos / "restored-inside")  # inside an included folder: only the manager can tell
    d.restore_button.click()
    wait_until(qapp, lambda: d.current_page() is d.done_page)
    assert not d.result().ok and "never writes over your photos" in d.done_label.text()
    assert d.done_label.property("role") == "headlinewarn"
    assert not (photos / "restored-inside").exists() and d.back_button.isVisibleTo(d)
    d.back_button.click()
    assert d.current_page() is d.form_page


class SlowRestic:
    """Restores nothing, and takes until it is cancelled."""

    started = threading.Event()

    def __init__(self, repo):
        pass

    def unlock(self):
        pass

    def restore(self, snapshot_id, source, target, *, progress=None, cancel=None):
        SlowRestic.started.set()
        cancel.wait(20)
        raise ResticError("cancelled", "Restore cancelled.")


def test_closing_the_restore_dialog_mid_run_cancels(qapp, stub_connected, restore_dialog, tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(tmp_path / "nowhere"))
    monkeypatch.setattr(backup_mod, "Restic", SlowRestic)
    SlowRestic.started.clear()
    m = stub_connected()
    run = Run("r1", stamp(), "mac", (snap("aaaa", stamp(), "/p/a"),))
    d = restore_dialog(m, run)
    d.set_target(tmp_path / "out")
    d.restore_button.click()
    assert d.current_page() is d.running_page and m.state == "running" and m.run_kind == "restore"
    assert SlowRestic.started.wait(10)
    d.reject()
    assert m.state == "cancelling" and not d.isVisible()
    wait_until(qapp, lambda: m.state == "idle")
    assert m.last_result is not None and m.last_result.cancelled


def test_cancel_button_in_the_running_page(qapp, stub_connected, restore_dialog, tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_BACKUP_REPO", str(tmp_path / "nowhere"))
    monkeypatch.setattr(backup_mod, "Restic", SlowRestic)
    SlowRestic.started.clear()
    m = stub_connected()
    d = restore_dialog(m, Run("r1", stamp(), "mac", (snap("aaaa", stamp(), "/p/a"),)))
    d.set_target(tmp_path / "out")
    d.restore_button.click()
    assert SlowRestic.started.wait(10)
    d.stop_button.click()
    assert d.stop_button.text() == "Cancelling…" and not d.stop_button.isEnabled()
    wait_until(qapp, lambda: d.current_page() is d.done_page)
    assert d.result().cancelled and not d.reveal_button.isVisibleTo(d)


# ---------------------------------------------------------------------------
# The server's key: "Is this your server?" and the changed-key page
# ---------------------------------------------------------------------------
HOST = "u1.storage.example.com"


def _fill(d, password="s3cret"):
    d.host_edit.setText(HOST)
    d.user_edit.setText("u1")
    d.storage_edit.setText(password)


def test_first_use_shows_the_key_page_and_sends_nothing(qapp, make_manager, destination, monkeypatch):
    flow = KeyFlow(monkeypatch)
    d = destination(make_manager())
    _fill(d)
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.key_page)
    assert d.title_label.text() == "Is this your server?"
    assert d.key_field.text() == "SHA256:KEY1" and d.key_field.isReadOnly()
    assert HOST in d.key_intro.text() and "Nothing has been sent to the server yet." in d.key_sent.text()
    assert d.key_back.text() == "Back" and d.key_continue.text() == "It matches, continue"
    assert flow.sent() == [] and known_hosts_text(HOST) == ""
    d.copy_button.click()
    assert QGuiApplication.clipboard().text() == "SHA256:KEY1"


def test_continue_trusts_the_shown_key_then_goes_on_with_the_password(qapp, make_manager, destination, monkeypatch):
    flow = KeyFlow(monkeypatch)
    d = destination(make_manager())
    _fill(d)
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.key_page)
    flow.hostkey["scan"] = "EVIL"
    d.key_continue.click()
    wait_until(qapp, lambda: d.current_page() is d.new_page)
    assert flow.calls == ["test", ("install", "s3cret"), "test"]
    assert "KEY1" in known_hosts_text(HOST) and "EVIL" not in known_hosts_text(HOST)
    assert d.storage_edit.text() == ""  # not kept once used


def test_back_returns_to_the_connect_page_saving_nothing_and_asks_again(qapp, make_manager, destination, monkeypatch):
    flow = KeyFlow(monkeypatch)
    d = destination(make_manager())
    _fill(d)
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.key_page)
    d.key_back.click()
    assert d.current_page() is d.connect_page and d.storage_edit.text() == "s3cret"
    assert known_hosts_text(HOST) == "" and flow.sent() == []
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.key_page)  # asks again
    assert flow.sent() == []


def test_enter_does_not_confirm_the_key(qapp, make_manager, destination, monkeypatch):
    flow = KeyFlow(monkeypatch)
    d = destination(make_manager())
    _fill(d)
    d.storage_edit.setFocus()
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.key_page)
    assert not d.key_continue.autoDefault() and not d.key_continue.isDefault()
    assert d.key_back.hasFocus() or d.focusWidget() is d.key_back
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QGuiApplication.sendEvent(d, QKeyEvent(kind, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    qapp.processEvents()
    assert d.current_page() is d.key_page and flow.sent() == [] and known_hosts_text(HOST) == ""


def _changed_dialog(qapp, make_manager, destination, monkeypatch):
    flow = KeyFlow(monkeypatch, saved={(HOST, 22): "KEY1"}, scan="KEY2")
    def mismatch(target):
        flow.calls.append("test")
        raise backup_mod.HostKeyChanged("The server's identity does not match the one saved earlier.")

    monkeypatch.setattr(backup_mod.sshsetup, "test_connection", mismatch)
    d = destination(make_manager())
    _fill(d)
    d.start_probe()
    wait_until(qapp, lambda: d.current_page() is d.changed_page)
    return d, flow


def test_changed_key_page_shows_both_and_has_no_way_on(qapp, make_manager, destination, monkeypatch):
    d, flow = _changed_dialog(qapp, make_manager, destination, monkeypatch)
    assert d.title_label.text() == "This is not the server you connected to before"
    assert (d.saved_field.text(), d.answering_field.text()) == ("SHA256:KEY1", "SHA256:KEY2")
    assert d.forget_button.text() == "Forget the saved key…" and d.changed_close.text() == "Close"
    assert not d.changed_close.isDefault() and not d.changed_close.autoDefault()
    before = known_hosts_text(HOST)
    assert flow.calls == ["test"] and "install" not in str(flow.calls) and before.count("KEY1") == 1


def test_forget_asks_once_then_goes_to_the_confirmation_page(qapp, make_manager, destination, monkeypatch):
    d, flow = _changed_dialog(qapp, make_manager, destination, monkeypatch)
    d.forget_button.click()
    assert d.forget_confirm.isVisible() and not d.changed_actions.isVisible()
    assert "KEY1" in known_hosts_text(HOST)  # still saved: only asked
    d.forget_no.click()
    assert d.changed_actions.isVisible() and not d.forget_confirm.isVisible() and "KEY1" in known_hosts_text(HOST)
    d.forget_button.click()
    d.forget_yes.click()
    wait_until(qapp, lambda: d.current_page() is d.key_page)
    assert d.key_field.text() == "SHA256:KEY2" and known_hosts_text(HOST) == ""
    assert flow.sent() == ["test"]  # still nothing sent besides the failed key login
