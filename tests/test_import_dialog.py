import sys
import threading
from datetime import date
from pathlib import Path

import pytest
from import_support import build_card
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from conftest import wait_until
from fotothiki.core import importer
from fotothiki.core.importer import Ledger
from fotothiki.core.volumes import Volume
from fotothiki.drives import VolumeMonitor
from fotothiki.state import AppState
from fotothiki.ui.import_banner import ImportBanner
from fotothiki.ui.import_dialog import ImportDialog, progress_text, result_text
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.top_bar import TopBar

DAY1, DAY2 = date(2026, 12, 2), date(2026, 12, 3)


class Slot:
    """A list of volumes that tests change, standing in for the mount table."""

    def __init__(self, *volumes):
        self.volumes = list(volumes)

    def __call__(self):
        return list(self.volumes)


def vol(card: Path, label="Untitled") -> Volume:
    return Volume(card, label, f"uuid-{label}", True)


def make_state(tmp_path, *cards) -> tuple[AppState, Slot]:
    slot = Slot(*[vol(c, c.name) for c in cards])
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    return AppState(settings, drives=VolumeMonitor(slot, watch=False)), slot


def card_ready(qapp, state, count=1):
    wait_until(qapp, lambda: not state.cards.busy and len(state.cards.cards) == count)


_dialogs: list[ImportDialog] = []


@pytest.fixture(autouse=True)
def cleanup():
    yield
    while _dialogs:
        dialog = _dialogs.pop()
        dialog.shutdown()
        dialog.close()


@pytest.fixture
def env(qapp, tmp_path):
    card = build_card(tmp_path)  # 2 days, 2 ARW + 2 JPG per day
    state, slot = make_state(tmp_path, card)
    card_ready(qapp, state)
    state.set_import_prefs(type(state.import_prefs())(tmp_path / "Photos", "year_day", False))
    yield state, card, slot, tmp_path
    state.importer.shutdown()
    state.cards.shutdown()


def open_dialog(state) -> ImportDialog:
    dialog = ImportDialog(state)
    _dialogs.append(dialog)
    dialog.show()
    return dialog


# ---- the card is found ------------------------------------------------------------------------

def test_a_card_with_a_dcim_folder_is_found_and_counted(env):
    state, card, _slot, _tmp = env
    info = state.cards.cards[0]
    assert info.label == "Untitled" and info.mount == card
    assert len(info.files) == 8 and info.skipped == 0  # videos and PRIVATE are not photos
    assert info.first_taken.date() == DAY1 and info.last_taken.date() == DAY2


def test_a_volume_without_dcim_is_not_a_card(qapp, tmp_path):
    plain = tmp_path / "USBSTICK"
    plain.mkdir()
    (plain / "doc.txt").write_text("x")
    state, _slot = make_state(tmp_path, plain)
    wait_until(qapp, lambda: not state.cards.busy)
    qapp.processEvents()
    assert state.cards.cards == []
    state.cards.shutdown()


# ---- the dialog's form ------------------------------------------------------------------------------

def test_form_shows_counts_days_and_the_footer(qapp, env):
    state, _card, _slot, _tmp = env
    dialog = open_dialog(state)
    assert dialog.page == "form"
    assert dialog.new_row.value.text() == "8"
    assert dialog.skipped_row.value.text() == "0 · skipped"
    assert dialog.taken_row.value.text() == "2 – 3 Dec 2026"
    assert list(dialog._day_rows) == [DAY1, DAY2]
    assert dialog._day_rows[DAY1].title.text() == "2026 / 02-12-2026"
    assert dialog._day_rows[DAY1].detail.text() == "4 photos"
    assert dialog.import_button.text() == "Import 8 files" and dialog.import_button.isEnabled()
    assert dialog.summary.text().startswith("8 files · ")
    assert dialog.card_picker.currentText() == "SD card · Untitled"


def test_names_and_layout_change_the_preview_and_the_target_folders(qapp, env):
    state, _card, _slot, tmp = env
    dialog = open_dialog(state)
    assert "Photos/2026/02-12-2026" in dialog.create_text.text()
    dialog.set_day_name(DAY2, "Harbour walk")
    assert "Photos/2026/03-12-2026 Harbour walk" in dialog.create_text.text()
    assert [d.folder for d in dialog.plan().days] == [tmp / "Photos" / "2026" / "02-12-2026",
                                                      tmp / "Photos" / "2026" / "03-12-2026 Harbour walk"]
    dialog.set_layout("day")
    assert dialog._day_rows[DAY1].title.text() == "02-12-2026"
    assert dialog._day_rows[DAY2].edit.text() == "Harbour walk"  # the names survive the switch
    assert "Photos/03-12-2026 Harbour walk" in dialog.create_text.text()
    assert [d.folder for d in dialog.plan().days][0] == tmp / "Photos" / "02-12-2026"


def test_a_day_folder_that_exists_is_added_to_not_created(qapp, env):
    state, _card, _slot, tmp = env
    (tmp / "Photos" / "2026" / "02-12-2026").mkdir(parents=True)
    dialog = open_dialog(state)
    assert "02-12-2026" in dialog.exists_text.text() and dialog.exists_title.isVisibleTo(dialog)
    assert "03-12-2026" in dialog.create_text.text() and "02-12-2026" not in dialog.create_text.text()


def test_the_choices_are_remembered(qapp, env):
    state, _card, _slot, tmp = env
    dialog = open_dialog(state)
    other = tmp / "Elsewhere"
    dialog.set_base(other)
    dialog.set_layout("day")
    dialog.open_row.setChecked(True)
    dialog.start_import()
    wait_until(qapp, lambda: dialog.page == "done")
    prefs = state.import_prefs()
    assert prefs.base == other and prefs.layout == "day" and prefs.open_when_done is True
    again = AppState(state._settings, drives=VolumeMonitor(lambda: [], watch=False))
    assert again.import_prefs() == prefs


def test_default_base_folder_is_pictures(qapp, tmp_path):
    state, _ = make_state(tmp_path)
    prefs = state.import_prefs()
    assert prefs.base == Path.home() / "Pictures" and prefs.layout == "year_day" and prefs.open_when_done


def test_no_card_says_so_and_cannot_import(qapp, tmp_path):
    state, _slot = make_state(tmp_path)
    dialog = open_dialog(state)
    wait_until(qapp, lambda: not state.cards.busy)
    qapp.processEvents()
    assert dialog.summary.text() == "No card found"
    assert not dialog.import_button.isEnabled()
    assert dialog.card_picker.currentText() == "" and dialog.new_row.value.text() == "—"


def test_a_card_with_nothing_new_says_so_plainly(qapp, env):
    state, card, _slot, _tmp = env
    ledger = Ledger()
    for f in state.cards.cards[0].files:
        ledger.add(f)
    ledger.save()
    state.cards.refresh()
    wait_until(qapp, lambda: not state.cards.busy and not state.cards.cards[0].files)
    dialog = open_dialog(state)
    assert dialog.summary.text() == "No new photos on this card"
    assert dialog.empty_label.text() == "Everything on this card was imported before."
    assert not dialog.import_button.isEnabled() and dialog.import_button.text() == "Import"
    assert dialog.skipped_row.value.text() == "8 · skipped"


def test_files_already_in_the_day_folders_are_skipped(qapp, env):
    state, card, _slot, tmp = env
    folder = tmp / "Photos" / "2026" / "02-12-2026"
    folder.mkdir(parents=True)
    first = state.cards.cards[0].files[0]
    (folder / first.name).write_bytes(first.path.read_bytes())  # same name, size and contents
    dialog = open_dialog(state)
    assert dialog.new_row.value.text() == "7"
    assert dialog.skipped_row.value.text() == "1 · skipped"
    assert dialog._day_rows[DAY1].detail.text() == "3 photos · 1 already there"


def test_two_cards_can_be_chosen_between(qapp, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one = build_card(tmp_path / "a", label="CARD-A")
    two = build_card(tmp_path / "b", dates=("2026:11:30",), per_day=1, label="CARD-B")
    state, _slot = make_state(tmp_path, one, two)
    card_ready(qapp, state, 2)
    dialog = open_dialog(state)
    assert dialog.card_picker.count() == 2
    assert dialog.new_row.value.text() == "8"
    dialog.card_picker.setCurrentIndex(1)
    assert dialog.card().label == "CARD-B" and dialog.new_row.value.text() == "2"
    assert list(dialog._day_rows) == [date(2026, 11, 30)]
    state.cards.shutdown()


# ---- copying ---------------------------------------------------------------------------------------

def test_import_copies_into_day_folders_and_ends_on_the_done_page(qapp, env):
    state, card, _slot, tmp = env
    before = sorted(p.name for p in card.rglob("*") if p.is_file())
    dialog = open_dialog(state)
    dialog.set_day_name(DAY2, "Harbour walk")
    dialog.start_import()
    assert dialog.page == "copying" and dialog.stop_button.text() == "Cancel" and dialog.hide_button.text() == "Hide"
    wait_until(qapp, lambda: dialog.page == "done")
    assert "Imported 8 photos into 2 folders." in dialog.done_label.text()
    assert "The card was left as it was." in dialog.done_label.text()
    base = tmp / "Photos" / "2026"
    assert len(list((base / "02-12-2026").iterdir())) == 4
    assert len(list((base / "03-12-2026 Harbour walk").iterdir())) == 4
    assert sorted(p.name for p in card.rglob("*") if p.is_file()) == before  # the card is as it was
    assert tmp / "Photos" in state.roots  # the base folder was mapped so the result is visible
    assert state.folder is None or state.folder != base  # open-when-done was off here
    if sys.platform == "win32":  # no eject button there: the page says how to take the card out
        assert not dialog.eject_button.isVisibleTo(dialog) and dialog.show_button.isVisibleTo(dialog)
        assert importer.EJECT_HINT_WINDOWS in dialog.done_label.text()
    else:
        assert dialog.eject_button.isVisibleTo(dialog) and dialog.show_button.isVisibleTo(dialog)
    wait_until(qapp, lambda: state.cards.cards and not state.cards.cards[0].files)  # nothing new is left on it


def test_a_base_folder_inside_a_mapped_folder_is_not_added_again(qapp, env):
    state, _card, _slot, tmp = env
    (tmp / "Photos").mkdir()
    state.add_root(tmp / "Photos")
    dialog = open_dialog(state)
    dialog.set_base(tmp / "Photos" / "Cards")
    dialog.start_import()
    wait_until(qapp, lambda: dialog.page == "done")
    assert state.roots == [tmp / "Photos"]


def test_show_photos_opens_the_first_new_day_folder(qapp, env):
    state, _card, _slot, tmp = env
    dialog = open_dialog(state)
    dialog.start_import()
    wait_until(qapp, lambda: dialog.page == "done")
    dialog.show_button.click()
    assert state.folder == tmp / "Photos" / "2026" / "02-12-2026"
    assert state.import_report is None  # the result was dismissed with the dialog


def test_open_the_folder_when_done_opens_it_by_itself(qapp, env):
    state, _card, _slot, tmp = env
    dialog = open_dialog(state)
    dialog.open_row.setChecked(True)
    dialog.start_import()
    wait_until(qapp, lambda: dialog.page == "done")
    assert state.folder == tmp / "Photos" / "2026" / "02-12-2026"


def test_hide_closes_the_dialog_and_the_copy_goes_on(qapp, env, monkeypatch):
    state, _card, _slot, tmp = env
    gate = threading.Event()
    original = importer._copy_one

    def slow(src, target, cancel, on_bytes):
        gate.wait(10)
        return original(src, target, cancel, on_bytes)

    monkeypatch.setattr(importer, "_copy_one", slow)
    dialog = open_dialog(state)
    dialog.start_import()
    banner = ImportBanner(state)
    assert banner.mode() == ""  # the dialog is open: no banner yet
    dialog.hide_button.click()
    assert not dialog.isVisible() and state.import_running and state.import_hidden
    assert banner.mode() == "copying" and banner.primary.text() == "Show"
    gate.set()
    wait_until(qapp, lambda: not state.import_running)
    assert state.import_report.imported == 8
    assert banner.mode() == "done" and "Imported 8 photos into 2 folders." in banner.text.text()
    assert banner.primary.text() == "Show photos"
    banner.close_button.click()
    assert state.import_report is None and banner.mode() == ""


def test_closing_the_dialog_while_copying_stops_the_copy_and_leaves_no_partial_files(qapp, env, monkeypatch):
    state, _card, _slot, tmp = env
    gate = threading.Event()
    original = importer._copy_one

    def slow(src, target, cancel, on_bytes):
        gate.wait(10)
        return original(src, target, cancel, on_bytes)

    monkeypatch.setattr(importer, "_copy_one", slow)
    dialog = open_dialog(state)
    dialog.start_import()
    dialog.reject()  # the close button
    assert dialog.isVisible() and state.import_running  # it waits for the worker
    gate.set()
    wait_until(qapp, lambda: not dialog.isVisible())
    assert not state.import_running and state.import_report is None
    assert state.importer.report is None or state.importer.report.cancelled
    assert not [p for p in (tmp / "Photos").rglob("*") if p.is_file()]
    assert len(Ledger()) == 0  # nothing is remembered as imported that did not arrive


def test_cancel_button_stops_and_shows_what_was_imported(qapp, env, monkeypatch):
    state, _card, _slot, tmp = env
    gate, calls = threading.Event(), []
    original = importer._copy_one

    def slow(src, target, cancel, on_bytes):
        calls.append(target)
        if len(calls) == 3:
            gate.wait(10)  # stuck on the third file until cancelled
        return original(src, target, cancel, on_bytes)

    monkeypatch.setattr(importer, "_copy_one", slow)
    dialog = open_dialog(state)
    dialog.start_import()
    wait_until(qapp, lambda: len(calls) == 3)
    dialog.stop_button.click()
    assert dialog.copy_label.text() == "Stopping…" and not dialog.stop_button.isEnabled()
    gate.set()
    wait_until(qapp, lambda: dialog.page == "done")
    assert "Stopped. 2 photos imported into 1 folder." in dialog.done_label.text()
    assert not [p for p in (tmp / "Photos").rglob("*") if p.name.endswith(importer.PART_SUFFIX)]


def test_reopening_the_dialog_during_a_copy_shows_the_progress(qapp, env, monkeypatch):
    state, _card, _slot, _tmp = env
    gate = threading.Event()
    original = importer._copy_one
    monkeypatch.setattr(importer, "_copy_one", lambda *a: (gate.wait(10), original(*a))[1])
    dialog = open_dialog(state)
    dialog.start_import()
    dialog.hide_import()
    again = open_dialog(state)
    assert again.page == "copying" and not state.import_hidden
    gate.set()
    wait_until(qapp, lambda: again.page == "done")


def test_eject_reports_success_and_failure(qapp, env, monkeypatch):
    state, _card, _slot, _tmp = env
    dialog = open_dialog(state)
    dialog.start_import()
    wait_until(qapp, lambda: dialog.page == "done")
    monkeypatch.setattr(importer, "eject_card", lambda mount: (False, "Target is busy"))
    dialog.eject_button.click()
    wait_until(qapp, lambda: "Could not eject the card: Target is busy" in dialog.done_label.text())
    assert dialog.eject_button.isEnabled()
    monkeypatch.setattr(importer, "eject_card", lambda mount: (True, ""))
    dialog.eject_button.click()
    wait_until(qapp, lambda: "The card was ejected" in dialog.done_label.text())
    assert not dialog.eject_button.isVisibleTo(dialog)


def test_texts():
    assert progress_text(112, 220, 1_600_000_000, 3_100_000_000) == "Copying 112 of 220 · 1.6 of 3.1 GB"

    class R:
        imported, failed, cancelled, folders = 214, [], False, [1, 2]

    assert result_text(R()) == ("Imported 214 photos into 2 folders.", "The card was left as it was.")
    R.failed = [(Path("a"), "x")]
    assert result_text(R())[0] == "Imported 214 photos into 2 folders; 1 could not be copied."


# ---- the banner -------------------------------------------------------------------------------------

def test_banner_offers_a_card_that_is_put_in_and_not_now_hides_it_until_it_is_taken_out(qapp, tmp_path):
    card = build_card(tmp_path)
    state, slot = make_state(tmp_path)
    banner = ImportBanner(state)
    asked = []
    banner.importRequested.connect(lambda: asked.append(1))
    assert banner.mode() == ""
    slot.volumes = [vol(card, "Untitled")]
    state.drives.refresh(sync=True)
    wait_until(qapp, lambda: banner.mode() == "offer")
    assert "Card “Untitled” is in." in banner.text.text()
    assert "8 new photos, taken 2 – 3 Dec 2026." in banner.text.text()
    assert banner.primary.text() == "Import…" and banner.secondary.text() == "Not now"
    banner.primary.click()
    assert asked == [1]
    banner.secondary.click()
    assert banner.mode() == "" and not banner.isVisible()
    state.drives.refresh(sync=True)  # nothing changed: still dismissed
    qapp.processEvents()
    assert banner.mode() == ""
    slot.volumes = []
    state.drives.refresh(sync=True)
    qapp.processEvents()
    slot.volumes = [vol(card, "Untitled")]
    state.drives.refresh(sync=True)
    wait_until(qapp, lambda: banner.mode() == "offer")
    state.cards.shutdown()


def test_banner_stays_away_for_a_card_with_nothing_new(qapp, tmp_path):
    card = build_card(tmp_path)
    ledger = Ledger()
    for f in importer.scan_card(card / "DCIM"):
        ledger.add(f)
    ledger.save()
    state, slot = make_state(tmp_path)
    banner = ImportBanner(state)
    slot.volumes = [vol(card)]
    state.drives.refresh(sync=True)
    wait_until(qapp, lambda: not state.cards.busy and len(state.cards.cards) == 1)
    qapp.processEvents()
    assert banner.mode() == ""
    state.cards.shutdown()


# ---- the top bar and the window ---------------------------------------------------------------------------

def test_top_bar_has_an_import_button_left_of_export(qapp, state):
    bar = TopBar(state)
    bar.resize(1300, 56)
    bar.show()
    asked = []
    bar.importRequested.connect(lambda: asked.append(1))
    assert bar.import_button.text() == "Import"
    assert bar.import_button.x() < bar.export_button.x() < bar.export_button.geometry().right()
    QTest.mouseClick(bar.import_button, Qt.MouseButton.LeftButton)
    assert asked == [1]
    assert bar.import_button.isEnabled()  # also with no folder open


def test_the_window_opens_the_import_dialog(qapp, tmp_path, monkeypatch):
    state, _slot = make_state(tmp_path)
    window = MainWindow(state)
    seen = []
    monkeypatch.setattr(ImportDialog, "exec", lambda self: seen.append(self) or QDialog.DialogCode.Rejected)
    window.top_bar.import_button.click()
    assert len(seen) == 1 and seen[0].windowTitle() == "Import"
    window.shutdown()
