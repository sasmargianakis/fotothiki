"""The storage sync dialogs: set up, log in again, joining. Offscreen; nothing is contacted: the methods of the
manager that the dialogs call are replaced by stand-ins that record the call and answer through the signals."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel, QLineEdit, QWidget

from fotothiki.core import sshsetup
from fotothiki.core import storage_config as sc
from fotothiki.core.storagesync import engine as eng
from fotothiki.drives import VolumeMonitor
from fotothiki.storagesync import (
    COMPARING,
    Draft,
    Found,
    JoinSummary,
    Status,
    StorageSync,
    TestLine as Line,
    TestResult as Result,
)
from fotothiki.ui import storage_setup as mod
from fotothiki.ui.storage_setup import JoinDialog, LoginDialog, SetupDialog

SECRET = "zq" + "Vw" * 6  # a made-up secret that must never show up anywhere but in its masked field
PASSWORD = "pw" + "Rt" * 5
OK_LINES = (Line("ok", "The server answers, and the login is accepted"),
            Line("warn", "A limit one can live with", "A detail"),
            Line("info", "Something grey"))


@pytest.fixture
def storage(qapp, tmp_path):
    s = StorageSync(VolumeMonitor(lambda: [], watch=False), sc.StorageConfig(file_path=tmp_path / "storage.json"),
                    autostart=False)
    s.calls = []
    s.suggested_name = lambda: "Studio PC"
    s.suggested_library = lambda: tmp_path / "Photos"
    s.answers = {"test": Result(True, OK_LINES), "look": Found(eng.STORAGE_EMPTY, (), 3, 3000),
                 "turn_on": (True, ""), "login": (True, ""), "start_join": True}

    def test_connection(draft):
        s.calls.append(("test", draft))
        s.testFinished.emit(s.answers["test"])
        return True

    def look(draft, library):
        s.calls.append(("look", draft, library))
        s.foundReady.emit(s.answers["look"])
        return True

    def turn_on(draft, name, library):
        s.calls.append(("turn_on", draft, name, library))
        s.setupFinished.emit(*s.answers["turn_on"])
        return True

    def change_login(draft):
        s.calls.append(("login", draft))
        s.taskFinished.emit("login", *s.answers["login"])
        return True

    def start_join():
        s.calls.append(("start_join",))
        return s.answers["start_join"]

    s.test_connection, s.look_at_storage, s.turn_on = test_connection, look, turn_on
    s.change_login, s.start_join = change_login, start_join
    s.trust_host = lambda check: s.calls.append(("trust", check))
    yield s
    s.shutdown()


@pytest.fixture
def made():
    items = []
    yield items
    for d in items:
        d.close()
        d.deleteLater()


def setup_dialog(storage, made) -> SetupDialog:
    d = SetupDialog(storage)
    made.append(d)
    d.show()
    return d


def fill_s3(d: SetupDialog) -> None:
    d.s3_endpoint.setText("https://s3.example.com")
    d.s3_bucket.setText("photos")
    d.s3_prefix.setText("library")
    d.s3_access.setText("accessid")
    d.s3_secret.setText(SECRET)


def passed(d: SetupDialog) -> SetupDialog:
    fill_s3(d)
    d.start_test()
    return d


def calls(storage, name):
    return [c for c in storage.calls if c[0] == name]


# ---- step 1 ---------------------------------------------------------------------------------
def test_next_waits_for_a_passing_test_of_these_values(storage, made):
    d = setup_dialog(storage, made)
    assert not d.test_button.isEnabled() and not d.next_button.isEnabled()
    fill_s3(d)
    assert d.test_button.isEnabled() and not d.next_button.isEnabled()
    d.start_test()
    assert d.next_button.isEnabled()
    assert d.results.texts == [line.text for line in OK_LINES]
    assert d.results.levels == ["ok", "warn", "info"]


def test_a_failed_test_keeps_next_off(storage, made):
    storage.answers["test"] = Result(False, (Line("bad", "The storage did not accept the login"),))
    d = passed(setup_dialog(storage, made))
    assert not d.next_button.isEnabled()
    assert d.results.levels == ["bad"]


def test_editing_a_field_clears_the_result(storage, made):
    d = passed(setup_dialog(storage, made))
    d.s3_bucket.setText("photos2")
    assert not d.next_button.isEnabled() and not d.results.isVisible()
    d.start_test()
    assert d.next_button.isEnabled()
    d.s3_secret.setText(SECRET + "x")  # a secret counts too
    assert not d.next_button.isEnabled()
    d.start_test()
    d.s3_style.setCurrentIndex(1)  # and so does an option under "More"
    assert not d.next_button.isEnabled()


def test_the_draft_carries_what_was_typed(storage, made):
    d = passed(setup_dialog(storage, made))
    draft = calls(storage, "test")[0][1]
    assert (draft.kind, draft.endpoint, draft.bucket, draft.prefix) == (sc.KIND_S3, "https://s3.example.com", "photos", "library")
    assert (draft.access_key, draft.secret_key, draft.region, draft.path_style) == ("accessid", SECRET, "us-east-1", True)
    d2 = setup_dialog(storage, made)
    d2.kind_control.setCurrentIndex(1)
    d2.sftp_host.setText("files.example.com")
    d2.sftp_port.setValue(2222)
    d2.sftp_user.setText("alex")
    d2.sftp_folder.setText("photos/library")
    d2.sftp_password.setText(PASSWORD)
    d2.start_test()
    draft = calls(storage, "test")[-1][1]
    assert (draft.kind, draft.host, draft.port, draft.user, draft.folder, draft.password) == (
        sc.KIND_SFTP, "files.example.com", 2222, "alex", "photos/library", PASSWORD)
    d3 = setup_dialog(storage, made)
    d3.kind_control.setCurrentIndex(2)
    d3.dav_url.setText("https://cloud.example.com/dav")
    d3.dav_user.setText("alex")
    d3.dav_password.setText(PASSWORD)
    d3.start_test()
    draft = calls(storage, "test")[-1][1]
    assert (draft.kind, draft.url, draft.dav_user, draft.dav_password) == (
        sc.KIND_WEBDAV, "https://cloud.example.com/dav", "alex", PASSWORD)


def test_the_http_warning_shows_for_an_unprotected_address(storage, made):
    d = setup_dialog(storage, made)
    d.s3_endpoint.setText("http://s3.example.com")
    assert d.s3_http.isVisible()
    d.s3_endpoint.setText("https://s3.example.com")
    assert not d.s3_http.isVisible()


def test_32_an_http_webdav_address_is_tested_only_once_the_owner_ticks_the_box(storage, made):
    d = setup_dialog(storage, made)
    d.kind_control.setCurrentIndex(2)
    d.dav_url.setText("http://nas.local/dav")
    d.dav_user.setText("alex")
    d.dav_password.setText(PASSWORD)
    assert d.dav_http.isVisible() and d.dav_accept.isVisible() and not d.dav_accept.isChecked()
    assert not d.test_button.isEnabled() and d._draft().accept_http is False
    d.dav_accept.setChecked(True)
    assert d.test_button.isEnabled()
    d.start_test()
    assert calls(storage, "test")[-1][1].accept_http is True
    d.dav_url.setText("https://nas.local/dav")  # ticked, but an https address never carries it
    assert not d.dav_accept.isVisible() and d._draft().accept_http is False and d.test_button.isEnabled()


def test_while_testing_the_button_says_so_and_fields_stay_editable(storage, made):
    storage.test_connection = lambda draft: storage.calls.append(("test", draft)) or True  # no answer yet
    d = setup_dialog(storage, made)
    fill_s3(d)
    d.start_test()
    assert d.test_button.text() == "Testing…" and not d.test_button.isEnabled()
    assert d.s3_bucket.isEnabled()
    d.s3_bucket.setText("other")  # edited meanwhile: the answer says nothing about the new values
    storage.testFinished.emit(Result(True, OK_LINES))
    assert not d.next_button.isEnabled() and not d.results.isVisible()
    assert d.test_button.text() == "Test connection"


def test_a_busy_manager_is_said_plainly(storage, made):
    storage.test_connection = lambda draft: False
    d = setup_dialog(storage, made)
    fill_s3(d)
    d.start_test()
    assert d.status1.text() == "Busy, try again in a moment"
    assert d.test_button.isEnabled()


# ---- no secret anywhere but in its masked field ------------------------------------------------
def all_texts(widget: QWidget):
    for w in [widget, *widget.findChildren(QWidget)]:
        yield w.toolTip()
        yield w.objectName()
        yield w.windowTitle()
        if isinstance(w, QLabel):
            yield w.text()
        if isinstance(w, QLineEdit) and w.echoMode() == QLineEdit.EchoMode.Normal:
            yield w.text()


def test_secrets_stay_in_masked_fields(storage, made):
    d = passed(setup_dialog(storage, made))
    fill = [d.s3_secret, d.sftp_password, d.dav_password]
    for edit in fill:
        assert edit.echoMode() == QLineEdit.EchoMode.Password
    d.sftp_password.setText(PASSWORD)
    d.dav_password.setText(PASSWORD)
    for text in all_texts(d):
        assert SECRET not in text and PASSWORD not in text
    draft = calls(storage, "test")[0][1]
    assert SECRET not in repr(draft) and PASSWORD not in repr(draft)
    assert SECRET not in repr(Draft(kind=sc.KIND_S3, secret_key=SECRET, password=PASSWORD, dav_password=PASSWORD))


def test_closing_clears_the_fields(storage, made):
    d = passed(setup_dialog(storage, made))
    d.reject()
    assert d.s3_secret.text() == "" and d.s3_access.text() == ""


# ---- step 2 -----------------------------------------------------------------------------------
def at_step2(storage, made) -> SetupDialog:
    d = passed(setup_dialog(storage, made))
    d.go_next()
    return d


def test_step_two_starts_with_the_suggestions_and_looks_at_the_storage(storage, made, tmp_path):
    d = at_step2(storage, made)
    assert d.current_page() is d.step2_page
    assert d.name_edit.text() == "Studio PC"
    assert d.library() == tmp_path / "Photos"
    look = calls(storage, "look")[0]
    assert look[2] == tmp_path / "Photos" and look[1].secret_key == SECRET


def test_step_two_for_an_empty_storage(storage, made):
    d = at_step2(storage, made)
    assert d.main_button.isVisible() and d.main_button.text() == "Turn on and start the upload"
    assert "The storage is empty." in d.found_title.text()
    assert "3 files" in d.found_text.text()
    assert not d.retry_button.isVisible()


def test_step_two_for_a_library(storage, made):
    storage.answers["look"] = Found(eng.STORAGE_LIBRARY, ("Laptop", "Phone"), 3, 3000)
    d = at_step2(storage, made)
    assert d.main_button.text() == "Turn on and compare"
    assert "from Laptop and Phone" in d.found_title.text()
    assert "never deletes or replaces" in d.found_note.text()


def test_step_two_for_other_files_has_no_main_button(storage, made):
    storage.answers["look"] = Found(eng.STORAGE_OTHER, (), 3, 3000)
    d = at_step2(storage, made)
    assert not d.main_button.isVisible()
    assert d.found_title.text() == "That folder on the storage is not empty and is not a Fotothiki library."


def test_step_two_for_an_error_offers_try_again(storage, made):
    storage.answers["look"] = Found(error="The storage can't be reached")
    d = at_step2(storage, made)
    assert not d.main_button.isVisible() and d.retry_button.isVisible()
    assert d.found_title.text() == "The storage can't be reached"
    storage.answers["look"] = Found(eng.STORAGE_EMPTY, (), 3, 3000)
    d.retry_button.click()
    assert d.main_button.isVisible() and not d.retry_button.isVisible()
    assert len(calls(storage, "look")) == 2


def test_choosing_another_folder_looks_again(storage, made, monkeypatch, tmp_path):
    other = tmp_path / "Other"
    monkeypatch.setattr(mod, "pick_folder", lambda parent, title, start: str(other))
    d = at_step2(storage, made)
    d.choose_button.click()
    assert d.library() == other
    assert calls(storage, "look")[-1][2] == other
    monkeypatch.setattr(mod, "pick_folder", lambda parent, title, start: "")  # cancelled: nothing changes
    d.choose_button.click()
    assert d.library() == other and len(calls(storage, "look")) == 2


def test_back_keeps_the_fields_and_the_test(storage, made):
    d = at_step2(storage, made)
    d.back_button.click()
    assert d.current_page() is d.step1_page
    assert d.s3_bucket.text() == "photos" and d.next_button.isEnabled()


def test_turn_on_hands_over_name_and_library_and_accepts(storage, made, tmp_path):
    d = at_step2(storage, made)
    d.name_edit.setText("Desk")
    d.main_button.click()
    (_, draft, name, library), = calls(storage, "turn_on")
    assert (name, library, draft.secret_key, draft.bucket) == ("Desk", tmp_path / "Photos", SECRET, "photos")
    assert d.result() == d.DialogCode.Accepted


def test_turn_on_failure_stays_open_with_the_message(storage, made):
    storage.answers["turn_on"] = (False, "The login could not be stored on this computer.")
    d = at_step2(storage, made)
    d.main_button.click()
    assert d.isVisible() and d.status2.text() == "The login could not be stored on this computer."
    assert d.main_button.isEnabled() and d.main_button.text() == "Turn on and start the upload"
    assert d.name_edit.isEnabled()


def test_main_button_needs_a_name(storage, made):
    d = at_step2(storage, made)
    d.name_edit.setText("  ")
    assert not d.main_button.isEnabled()


# ---- "Is this the right server?" -----------------------------------------------------------------
def host_check(state=sshsetup.NEW):
    found = sshsetup.HostKey("files.example.com ssh-ed25519 AAAA", "SHA256:" + "abc" * 14)
    return sshsetup.HostCheck(state, "files.example.com", 22, "SHA256:old" if state == sshsetup.CHANGED else "", found)


def sftp_dialog(storage, made) -> SetupDialog:
    d = setup_dialog(storage, made)
    d.kind_control.setCurrentIndex(1)
    d.sftp_host.setText("files.example.com")
    d.sftp_user.setText("alex")
    d.sftp_folder.setText("photos/library")
    d.sftp_password.setText(PASSWORD)
    return d


def test_the_server_question_in_a_test_then_yes_tests_again(storage, made):
    check = host_check()
    asked = []

    def test_connection(draft):
        storage.calls.append(("test", draft))
        if not asked:
            asked.append(1)
            storage.hostKeyQuestion.emit(check)
        else:
            storage.testFinished.emit(Result(True, OK_LINES))
        return True

    storage.test_connection = test_connection
    d = sftp_dialog(storage, made)
    d.start_test()
    assert d.showing_key_page() and d.title_label.text() == "Is this the right server?"
    d.key_continue.click()
    assert ("trust", check) in storage.calls
    assert len(calls(storage, "test")) == 2
    assert d.current_page() is d.step1_page and d.next_button.isEnabled()
    assert d.title_label.text().startswith("Storage sync · 1 of 2")


def test_no_to_the_server_question_goes_back_and_sends_nothing_more(storage, made):
    storage.test_connection = lambda draft: storage.calls.append(("test", draft)) or storage.hostKeyQuestion.emit(host_check()) or True
    d = sftp_dialog(storage, made)
    d.start_test()
    d.key_back.click()
    assert d.current_page() is d.step1_page and not calls(storage, "trust")
    assert d.test_button.isEnabled() and not d.next_button.isEnabled()


def test_a_changed_server_is_never_trusted_from_here(storage, made):
    storage.test_connection = lambda draft: storage.hostKeyQuestion.emit(host_check(sshsetup.CHANGED)) or True
    d = sftp_dialog(storage, made)
    d.start_test()
    assert d.current_page() is d.changed_page
    d.changed_close.click()
    assert d.current_page() is d.step1_page and not calls(storage, "trust")


def test_the_server_question_while_turning_on(storage, made):
    answers = []

    def turn_on(draft, name, library):
        storage.calls.append(("turn_on", draft, name, library))
        if not answers:
            answers.append(1)
            storage.hostKeyQuestion.emit(host_check())
            storage.setupFinished.emit(False, "Confirm the server's identity first.")
        else:
            storage.setupFinished.emit(True, "")
        return True

    storage.turn_on = turn_on
    d = sftp_dialog(storage, made)
    d.start_test()
    d.go_next()
    d.main_button.click()
    assert d.showing_key_page() and d.status2.text() == ""
    d.key_continue.click()
    assert len(calls(storage, "turn_on")) == 2
    assert d.result() == d.DialogCode.Accepted


# ---- log in again --------------------------------------------------------------------------------
def login_dialog(storage, made, kind) -> LoginDialog:
    cfg = storage.config
    cfg.kind = kind
    cfg.s3 = sc.S3Address("https://s3.example.com", "photos", "eu-west-1", "library", False)
    cfg.sftp = sc.SftpAddress("files.example.com", 2222, "alex", "photos/library")
    cfg.webdav = sc.WebDavAddress("https://cloud.example.com/dav", "alex")
    d = LoginDialog(storage)
    made.append(d)
    d.show()
    return d


def test_login_for_s3_asks_only_for_the_keys(storage, made):
    d = login_dialog(storage, made, sc.KIND_S3)
    assert not d.login_button.isEnabled()
    d.access_edit.setText("newaccess")
    d.secret_edit.setText(SECRET)
    d.login_button.click()
    (_, draft), = calls(storage, "login")
    assert (draft.kind, draft.endpoint, draft.bucket, draft.prefix, draft.region, draft.path_style) == (
        sc.KIND_S3, "https://s3.example.com", "photos", "library", "eu-west-1", False)
    assert (draft.access_key, draft.secret_key) == ("newaccess", SECRET)
    assert d.result() == d.DialogCode.Accepted
    assert d.secret_edit.text() == ""


def test_login_for_webdav_and_sftp_asks_for_one_password(storage, made):
    d = login_dialog(storage, made, sc.KIND_WEBDAV)
    assert d.access_edit is None
    d.password_edit.setText(PASSWORD)
    d.login_button.click()
    draft = calls(storage, "login")[0][1]
    assert (draft.kind, draft.url, draft.dav_user, draft.dav_password) == (
        sc.KIND_WEBDAV, "https://cloud.example.com/dav", "alex", PASSWORD)
    d2 = login_dialog(storage, made, sc.KIND_SFTP)
    assert any("once" in w.text() for w in d2.findChildren(QLabel))
    d2.password_edit.setText(PASSWORD)
    d2.login_button.click()
    draft = calls(storage, "login")[1][1]
    assert (draft.kind, draft.host, draft.port, draft.user, draft.password) == (
        sc.KIND_SFTP, "files.example.com", 2222, "alex", PASSWORD)
    for text in all_texts(d2):
        assert PASSWORD not in text


def test_login_failure_shows_the_message_and_stays(storage, made):
    storage.answers["login"] = (False, "The storage did not accept the login")
    d = login_dialog(storage, made, sc.KIND_WEBDAV)
    d.password_edit.setText(PASSWORD)
    d.login_button.click()
    assert d.isVisible() and d.status.text() == "The storage did not accept the login"
    assert d.login_button.isEnabled() and d.password_edit.isEnabled()


def test_login_title_follows_the_problem(storage, made):
    storage._status = Status(state="idle", problem="login")
    assert login_dialog(storage, made, sc.KIND_S3).title_label.text() == "Log in again"
    storage._status = Status(state="idle")
    assert login_dialog(storage, made, sc.KIND_S3).title_label.text() == "Change the login"


def test_login_with_the_server_question(storage, made):
    answers = []

    def change_login(draft):
        storage.calls.append(("login", draft))
        if not answers:
            answers.append(1)
            storage.hostKeyQuestion.emit(host_check())
            storage.taskFinished.emit("login", False, "Confirm the server's identity first.")
        else:
            storage.taskFinished.emit("login", True, "")
        return True

    storage.change_login = change_login
    d = login_dialog(storage, made, sc.KIND_SFTP)
    d.password_edit.setText(PASSWORD)
    d.login_button.click()
    assert d.showing_key_page() and d.status.text() == ""
    d.key_continue.click()
    assert len(calls(storage, "login")) == 2 and d.result() == d.DialogCode.Accepted


# ---- joining ------------------------------------------------------------------------------------
SUMMARY = JoinSummary(47875, 222, 1_100_000_000, 4040, 26_000_000_000, 3, 12)


def join_dialog(storage, made) -> JoinDialog:
    d = JoinDialog(storage)
    made.append(d)
    d.show()
    return d


def test_join_rows_and_start(storage, made):
    storage.join_summary = lambda: SUMMARY
    d = join_dialog(storage, made)
    assert d.rows == [
        ("The same here and on the storage", "47,875 files", "nothing to copy"),
        ("Only on this computer", "222 files · 1.1 GB", "will be uploaded"),
        ("Only on the storage", "4,040 files · 26 GB", "will be downloaded"),
        ("Different here and on the storage", "3 files", "you are asked, photo by photo"),
        ("Here, but deleted on another device", "12 files", "you are asked once"),
    ]
    texts = [w.text() for w in d.findChildren(QLabel)]
    assert "Nothing on this computer is deleted or replaced by joining." in texts
    assert d.close_button.text() == "Not now" and d.start_button.text() == "Start"
    d.start_button.click()
    assert calls(storage, "start_join") and d.result() == d.DialogCode.Accepted


def test_join_hides_empty_question_rows(storage, made):
    storage.join_summary = lambda: JoinSummary(10, 0, 0, 0, 0, 0, 0)
    d = join_dialog(storage, made)
    assert len(d.rows) == 3


def test_join_start_refused_stays_open(storage, made):
    storage.join_summary = lambda: SUMMARY
    storage.answers["start_join"] = False
    d = join_dialog(storage, made)
    d.start_button.click()
    assert d.isVisible() and d.status.text() == "Busy, try again in a moment"


def test_join_without_a_summary_offers_only_close(storage, made):
    storage.join_summary = lambda: None
    d = join_dialog(storage, made)
    assert d.start_button is None and d.close_button.text() == "Close"
    assert "has to run again" in d.message.text()
    storage._status = Status(state=COMPARING)
    d2 = join_dialog(storage, made)
    assert "still running" in d2.message.text()
    storage.join_summary = lambda: SUMMARY
    storage.joinReady.emit(SUMMARY)  # the comparison ended while it was open
    assert d2.start_button is not None and len(d2.rows) == 5
    d2.close_button.click()
    assert d2.result() == d2.DialogCode.Rejected


def test_a_replaced_server_can_be_forgotten_and_is_then_asked_about_as_new(storage, made):
    changed, fresh = host_check(sshsetup.CHANGED), host_check()
    answers = [changed, fresh]
    storage.forget_host = lambda check: storage.calls.append(("forget", check))

    def test_connection(draft):
        storage.calls.append(("test", draft))
        storage.hostKeyQuestion.emit(answers.pop(0))
        return True

    storage.test_connection = test_connection
    d = sftp_dialog(storage, made)
    d.start_test()
    assert d.title_label.text() == "This is not the server you connected to before"
    assert not calls(storage, "trust")  # a changed server is never trusted with one press
    d.forget_button.click()
    assert not calls(storage, "forget")  # it asks first
    d.forget_yes.click()
    assert ("forget", changed) in storage.calls and len(calls(storage, "test")) == 2
    assert d.title_label.text() == "Is this the right server?"


def test_join_that_does_not_fit_warns_asks_for_folders_and_cannot_start(storage, made):
    storage.join_summary = lambda: JoinSummary(47875, 222, 1_100_000_000, 4040, 26_000_000_000, 3, 12,
                                               free_space=18_000_000_000)
    d = join_dialog(storage, made)
    asked = []
    d.keepRequested.connect(lambda: asked.append(1))
    assert d.too_big_label.text() == ("This computer has 18 GB free, and the photos to download need 26 GB. "
                                      "Choose which folders to keep here.")
    assert not d.start_button.isEnabled()
    d.start_button.click()
    assert not calls(storage, "start_join")
    assert d.choose_button.text() == "Choose folders…"
    d.choose_button.click()
    assert asked == [1] and d.result() == d.DialogCode.Rejected and not calls(storage, "start_join")


def test_join_that_fits_or_whose_room_is_not_known_shows_nothing_new(storage, made):
    for free in (-1, 26_000_000_000, 90_000_000_000):
        storage.join_summary = lambda free=free: JoinSummary(1, 0, 0, 4040, 26_000_000_000, 0, 0, free_space=free)
        d = join_dialog(storage, made)
        assert d.too_big_label is None and d.choose_button is None and d.start_button.isEnabled()


# ---- making the library's folder on an SFTP server ---------------------------------------------
OFFER = Result(False, (Line("bad", "The folder “library” is missing.", "You can make it."),), "photos/library")


def test_an_offered_folder_shows_a_button_that_makes_it_and_tests_again(storage, made):
    storage.answers["test"] = OFFER
    d = sftp_dialog(storage, made)
    storage.make = []

    def make(draft):
        storage.make.append(draft)
        storage.testFinished.emit(Result(True, OK_LINES))
        return True

    storage.make_library_folder = make
    d.start_test()
    assert d.make_button.isVisible() and not d.next_button.isEnabled()
    assert d.make_button.text() == "Make the folder “library” on the server"
    d.make_button.click()
    assert len(storage.make) == 1 and storage.make[0].folder == "photos/library"
    assert not d.make_button.isVisible() and d.next_button.isEnabled()


def test_editing_a_field_takes_the_offer_away(storage, made):
    storage.answers["test"] = OFFER
    d = sftp_dialog(storage, made)
    d.start_test()
    assert d.make_button.isVisible()
    d.sftp_folder.setText("photos/other")
    assert not d.make_button.isVisible() and not d.results.isVisible()
