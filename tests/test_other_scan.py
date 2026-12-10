"""Using the other computer's scan: the manager's part and the People tab's part (the core is faked)."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QPushButton

from fotothiki.core import otherscan
from fotothiki.core.otherscan import OtherScanError
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.other_scan_dialog import OtherScanDialog, OtherScanProblemDialog

from conftest import wait_until
from sync_support import World
from people_support import FakeFaces, FakeOther, make_comparison, make_people, make_photo, make_source, settle


def collect(signal) -> list:
    got: list = []
    signal.connect(lambda *args: got.append(args if len(args) != 1 else args[0]))
    return got


@pytest.fixture
def lib(tmp_path, state):
    root = tmp_path / "lib"
    for i in range(3):
        make_photo(root / "a" / f"p{i}.jpg")
    state.add_root(root)
    return root


def build(qapp, state, other, source="yes"):
    people = make_people(state, FakeFaces(), other=other)
    if source == "yes":
        people.set_scan_source(lambda: make_source())
    return people


def wait_state(qapp, people, state):
    wait_until(qapp, lambda: people.other_scan_state == state)


# ---- the offer ----------------------------------------------------------------------------------
def test_offered_only_with_a_source_and_a_look_that_is_off_or_paused(qapp, state, lib):
    people = build(qapp, state, FakeOther(), source="no")
    assert not people.other_scan_offered and people.other_scan_name == ""
    people.set_scan_source(lambda: make_source())
    assert people.other_scan_name == "Studio PC" and people.other_scan_offered
    people.start_scan()
    assert not people.other_scan_offered  # running
    settle(qapp, people)
    assert people.scan_state == "done" and not people.other_scan_offered
    people.pause_scan()
    assert people.scan_state == "paused" and not people.other_scan_offered  # a plan showed nothing is left
    people.shutdown()


def test_offered_when_paused_with_photos_left(qapp, state, lib):
    people = build(qapp, state, FakeOther())
    state.set_people_scan_pref("paused")
    assert people.other_scan_offered  # never planned: unknown, so offered
    people._planned_once, people._total, people._done = True, 10, 4
    assert people.other_scan_offered
    people._done = 10
    assert not people.other_scan_offered
    people.shutdown()


def test_not_offered_when_the_finder_is_missing(qapp, state, lib):
    people = make_people(state, FakeFaces(), other=FakeOther())
    people._problem = "The face models are missing."
    people.set_scan_source(lambda: make_source())
    assert not people.other_scan_offered
    people.shutdown()


# ---- fetch, compare, ready, use ---------------------------------------------------------------------
def test_fetch_compare_ready_use(qapp, state, lib):
    fake = FakeOther(make_comparison(same=3, there=4, only_there=1), taken=3)
    people = build(qapp, state, fake)
    changes, ready = collect(people.otherScanChanged), collect(people.otherScanReady)
    states = []
    people.otherScanChanged.connect(lambda: states.append(people.other_scan_state))
    people.fetch_other_scan()
    assert people.other_scan_state == "fetching" and people.busy() and not people.other_scan_offered
    wait_state(qapp, people, "ready")
    assert ready == [fake.comparison] and "fetching" in states and "comparing" in states
    (source, folder), = fake.downloads
    assert source.name == "Studio PC" and folder.parent == Path(people.index._file).parent / "other-scan"
    (file, photos, looked, local, remote), = fake.compares
    assert file == folder / "faces.sqlite" and remote == "/home/there/Library"
    assert sorted(p.path.name for p in photos) == ["p0.jpg", "p1.jpg", "p2.jpg"] and looked == {}
    assert people.other_scan_progress == (34_000_000, 34_000_000) or people.other_scan_progress[1] == 34_000_000
    assert folder.exists() and changes

    people.use_other_scan()
    assert people.other_scan_state == "taking"
    wait_until(qapp, lambda: people.other_scan_state == "" and people.scan_state != "off")
    settle(qapp, people)
    (index, f, comparison), = fake.takes
    assert index is people.index and f == file and comparison is fake.comparison
    assert people.other_scan_note == "3 photos taken over from Studio PC's scan"
    assert state.people_scan_pref() == "on" and not folder.exists()
    people.shutdown()


def test_the_note_is_singular_for_one_photo_and_cleared_by_the_next_fetch(qapp, state, lib):
    fake = FakeOther(make_comparison(same=1), taken=1)
    people = build(qapp, state, fake)
    people.fetch_other_scan()
    wait_state(qapp, people, "ready")
    people.use_other_scan()
    wait_until(qapp, lambda: people.other_scan_note)
    assert people.other_scan_note == "1 photo taken over from Studio PC's scan"
    settle(qapp, people)
    people.pause_scan()
    state.set_people_scan_pref("")
    people.fetch_other_scan()
    assert people.other_scan_note == ""
    wait_state(qapp, people, "ready")
    people.cancel_other_scan()
    people.shutdown()


def test_progress_is_reported(qapp, state, lib):
    fake = FakeOther(block=True)
    people = build(qapp, state, fake)
    seen = []
    people.otherScanChanged.connect(lambda: seen.append(people.other_scan_progress))
    people.fetch_other_scan()
    wait_until(qapp, lambda: people.other_scan_progress == (21_000_000, 34_000_000))
    assert people.other_scan_state == "fetching"
    fake.release.set()
    wait_state(qapp, people, "ready")
    people.cancel_other_scan()
    people.shutdown()


@pytest.mark.parametrize("code", [otherscan.UNREACHABLE, otherscan.NONE, otherscan.VERSION, otherscan.BUSY,
                                  otherscan.DAMAGED])
def test_failures_reach_the_signal_and_the_state_goes_back(qapp, state, lib, code):
    fake = FakeOther(error=OtherScanError(code, f"said {code}"))
    people = build(qapp, state, fake)
    failed = collect(people.otherScanFailed)
    people.fetch_other_scan()
    wait_until(qapp, lambda: failed)
    assert failed == [(code, f"said {code}")] and people.other_scan_state == ""
    assert people.other_scan_offered and not (Path(people.index._file).parent / "other-scan").exists()
    settle(qapp, people)
    people.shutdown()


def test_another_exception_is_a_damaged_scan(qapp, state, lib):
    people = build(qapp, state, FakeOther(compare_error=ValueError("boom")))
    failed = collect(people.otherScanFailed)
    people.fetch_other_scan()
    wait_until(qapp, lambda: failed)
    assert failed == [("damaged", "sentence damaged Studio PC")] and people.other_scan_state == ""
    people.shutdown()


@pytest.mark.parametrize("already, text", [
    (0, "None of the photos Studio PC has looked at are on this computer. Sync the two first."),
    (5, "This computer has already looked at every photo Studio PC has."),
])
def test_nothing_to_take_over(qapp, state, lib, already, text):
    people = build(qapp, state, FakeOther(make_comparison(same=0, already=already)))
    failed, ready = collect(people.otherScanFailed), collect(people.otherScanReady)
    people.fetch_other_scan()
    wait_until(qapp, lambda: failed)
    assert failed == [("nothing", text)] and not ready and people.other_scan_state == ""
    people.shutdown()


def test_taking_over_that_breaks_is_a_failure(qapp, state, lib):
    people = build(qapp, state, FakeOther(take_error=RuntimeError("x")))
    failed = collect(people.otherScanFailed)
    people.fetch_other_scan()
    wait_state(qapp, people, "ready")
    people.use_other_scan()
    wait_until(qapp, lambda: failed)
    assert failed[0][0] == "damaged" and people.other_scan_state == "" and state.people_scan_pref() == ""
    people.shutdown()


# ---- cancel and shutdown -------------------------------------------------------------------------------
def test_cancel_during_the_fetch(qapp, state, lib):
    fake = FakeOther(block=True)
    people = build(qapp, state, fake)
    failed = collect(people.otherScanFailed)
    people.fetch_other_scan()
    assert fake.started.wait(5)
    folder = Path(people.index._file).parent / "other-scan"
    people.cancel_other_scan()
    assert people.other_scan_state == "" and not folder.exists()
    settle(qapp, people)  # the thread ends on its own (the cancel reached it)
    assert people.other_scan_state == "" and not failed and not people.busy()
    people.shutdown()


def test_cancel_when_ready_declines(qapp, state, lib):
    fake = FakeOther()
    people = build(qapp, state, fake)
    people.fetch_other_scan()
    wait_state(qapp, people, "ready")
    folder = Path(people.index._file).parent / "other-scan"
    assert folder.exists()
    people.cancel_other_scan()
    assert people.other_scan_state == "" and not folder.exists() and not fake.takes
    people.use_other_scan()  # nothing to use any more
    assert people.other_scan_state == ""
    people.shutdown()


def test_a_cancelled_fetch_can_be_followed_by_a_new_one(qapp, state, lib):
    fake = FakeOther(block=True)
    people = build(qapp, state, fake)
    people.fetch_other_scan()
    assert fake.started.wait(5)
    people.cancel_other_scan()
    settle(qapp, people)
    fake.block = False
    people.fetch_other_scan()
    wait_state(qapp, people, "ready")
    # each try has a folder of its own, so a cancelled one that is still ending cannot remove the new one's files
    (_s1, first), (_s2, second) = fake.downloads
    assert first != second and first.parent == second.parent and second.exists()
    people.cancel_other_scan()
    people.shutdown()


def test_shutdown_during_a_fetch_does_not_hang(qapp, state, lib):
    fake = FakeOther(block=True)
    people = build(qapp, state, fake)
    people.fetch_other_scan()
    assert fake.started.wait(5)
    people.shutdown()
    assert not (Path(people.index._file).parent / "other-scan").exists()


# ---- SyncManager.scan_source ---------------------------------------------------------------------------
def test_scan_source_with_and_without_a_remote(qapp, tmp_path):
    bare = World(tmp_path / "a", remote=False)
    assert bare.sync.scan_source() is None
    world = World(tmp_path / "b", remote=True)
    source = world.sync.scan_source()
    assert source.name == "MacBook Pro" and source.remote_library == "~/Pictures/Photos"
    assert (source.target.host, source.target.user, source.target.port) == ("mac.local", "alex", 22)
    assert source.local_library == world.library
    world.sync.shutdown()
    bare.sync.shutdown()


# ---- the People tab -------------------------------------------------------------------------------------
@pytest.fixture
def ui(qapp, state, lib):
    class S:
        pass

    s = S()
    s.fake = FakeOther(make_comparison(same=3, there=4))
    s.people = build(qapp, state, s.fake)
    s.window = MainWindow(state, people=s.people)
    s.window.resize(1300, 800)
    s.window.show()
    s.people.set_scan_source(lambda: make_source())  # the window wired Sync's (none here)
    s.list = s.window.folder_panel.people_list
    s.asked, s.problems = [], []
    s.answer, s.retry = True, False
    s.list._ask_other_scan = lambda comparison: (s.asked.append(comparison), s.answer)[1]
    s.list._show_other_scan_problem = lambda code, text: (s.problems.append((code, text)), s.retry)[1]
    s.qapp, s.state = qapp, state
    yield s
    s.people.shutdown()


def test_off_and_offered_has_two_stacked_buttons(ui):
    lst = ui.list
    assert lst.other_button_text() == "Use Studio PC's scan" and lst.other_button_is_primary()
    assert lst.status_button_text() == "Start" and not lst.status_is_primary()
    assert lst.hint_text() == ("Studio PC may have looked at these photos already. "
                               "Using its scan takes about a minute instead of an hour.")
    assert "Nothing leaves this computer" in lst.status_text()
    ui.window.folder_panel.set_tab(ui.window.folder_panel.tab_index("people"))
    ui.qapp.processEvents()
    assert lst._other_button.width() == lst._button.width() >= 200


def test_without_a_source_the_block_is_as_before(ui):
    ui.people.set_scan_source(lambda: None)
    lst = ui.list
    assert lst.other_button_text() == "" and lst.hint_text() == ""
    assert lst.status_button_text() == "Start" and lst.status_is_primary()


def test_paused_offers_a_link_under_continue(ui):
    ui.people.start_scan()
    ui.people.pause_scan()
    lst = ui.list
    assert lst.status_button_text() == "Continue" and not lst.status_is_primary()
    assert lst.other_button_text() == "Use Studio PC's scan" and not lst.other_button_is_primary()
    assert lst.hint_text() == ""


def test_fetching_comparing_and_taking_show_their_lines(ui):
    fake, people, lst = ui.fake, ui.people, ui.list
    fake.block = True
    lst.click_other_button()
    wait_until(ui.qapp, lambda: people.other_scan_progress == (21_000_000, 34_000_000))
    assert lst.status_text() == "Getting Studio PC's scan\n21 of 34 MB"
    assert lst.cancel_link_text() == "Cancel" and lst.status_button_text() == "" and lst.other_button_text() == ""
    assert not lst.bar_is_busy()
    lst.click_cancel_link()
    assert people.other_scan_state == "" and lst.status_button_text() == "Start"
    settle(ui.qapp, people)

    people._other_state = "comparing"
    people.otherScanChanged.emit()
    assert lst.status_text() == "Comparing with the photos here" and lst.cancel_link_text() == "Cancel"
    assert lst.bar_is_busy()
    people._other_state = "taking"
    people.otherScanChanged.emit()
    assert lst.status_text() == "Taking over Studio PC's scan" and lst.cancel_link_text() == ""
    assert lst.status_button_text() == "" and lst.bar_is_busy()
    people._other_state = ""


def test_connecting_while_the_size_is_not_known(ui):
    ui.people._other_state = "fetching"
    ui.people.otherScanChanged.emit()
    assert ui.list.status_text() == "Getting Studio PC's scan\nConnecting…" and ui.list.bar_is_busy()
    ui.people._other_state = ""


def test_a_yes_takes_over_and_leaves_a_note(ui):
    ui.list.click_other_button()
    wait_until(ui.qapp, lambda: ui.people.other_scan_note)
    settle(ui.qapp, ui.people)
    (comparison,) = ui.asked
    assert comparison is ui.fake.comparison and len(ui.fake.takes) == 1
    assert ui.list.note_text() == "3 photos taken over from Studio PC's scan"
    assert ui.list.status_text().startswith("All 3 photos looked at") or "Looking for faces" in ui.list.status_text()
    assert ui.list.other_button_text() == ""


def test_a_no_cancels(ui):
    ui.answer = False
    ui.list.click_other_button()
    wait_until(ui.qapp, lambda: ui.asked)
    assert ui.people.other_scan_state == "" and not ui.fake.takes
    assert ui.list.other_button_text() == "Use Studio PC's scan"


def test_try_again_fetches_again_only_when_unreachable(ui):
    ui.fake.error = OtherScanError(otherscan.UNREACHABLE, "Studio PC cannot be reached.")
    ui.retry = True
    ui.list.click_other_button()
    wait_until(ui.qapp, lambda: len(ui.problems) == 1)
    wait_until(ui.qapp, lambda: len(ui.fake.downloads) == 2)
    ui.fake.error = OtherScanError(otherscan.NONE, "none")
    wait_until(ui.qapp, lambda: len(ui.problems) >= 2)
    n = len(ui.fake.downloads)
    ui.fake.error = OtherScanError(otherscan.BUSY, "busy")
    ui.list._on_other_failed(otherscan.BUSY, "busy")  # "Try again" is only offered for unreachable
    assert len(ui.fake.downloads) == n
    settle(ui.qapp, ui.people)


# ---- the dialogs -----------------------------------------------------------------------------------------
def texts(dialog) -> str:
    return "\n".join(dialog.texts())


def test_the_dialog_texts(qapp):
    dialog = OtherScanDialog("Studio PC", make_comparison(same=3, there=5, only_there=2, only_here=7), None)
    text = texts(dialog)
    assert "Studio PC has looked at 5 photos." in text
    assert "are the same photos here" in text and "are only on Studio PC" in text and "are only here" in text
    assert "this computer has already looked at" not in text
    assert "Names do not change" in text and "Nothing is changed on Studio PC or in the library." in text
    assert dialog.windowTitle() == "Use Studio PC's scan"
    assert [b.text() for b in dialog.findChildren(QPushButton) if b.text()] == ["Cancel", "Use it"]
    assert dialog.use_button.isDefault()


def test_the_dialog_shows_the_already_row_only_when_there_is_one(qapp):
    dialog = OtherScanDialog("Studio PC", make_comparison(same=3, already=1500, only_there=0, only_here=0), None)
    text = texts(dialog)
    assert "1,500" in text and "this computer has already looked at" in text and "Kept as they are." in text
    assert dialog.row_texts[0][0] == "3" and dialog.row_texts[1][0] == "1,500"


def test_the_dialog_buttons(qapp):
    dialog = OtherScanDialog("Studio PC", make_comparison(), None)
    dialog.use_button.click()
    assert dialog.result() == dialog.DialogCode.Accepted
    dialog = OtherScanDialog("Studio PC", make_comparison(), None)
    dialog.cancel_button.click()
    assert dialog.result() == dialog.DialogCode.Rejected


def test_the_problem_dialog(qapp):
    dialog = OtherScanProblemDialog("Studio PC", "unreachable", "Studio PC cannot be reached.", None)
    assert dialog.message_label.text() == "Studio PC cannot be reached."
    assert dialog.retry_button is not None and dialog.retry_button.text() == "Try again"
    dialog.retry_button.click()
    assert dialog.result() == dialog.DialogCode.Accepted
    other = OtherScanProblemDialog("Studio PC", "version", "Update both.", None)
    assert other.retry_button is None
    assert [b.text() for b in other.findChildren(QPushButton) if b.text()] == ["Close"]
