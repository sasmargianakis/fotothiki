"""The storage sync dialogs, offscreen, with a StorageSync whose methods are stand-ins: nothing is contacted."""

from datetime import datetime

import pytest
from conftest import wait_until
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from fotothiki import storagesync as ss
from fotothiki.core import held
from fotothiki.core import storage_config as sc
from fotothiki.core.storagesync import engine as eng
from fotothiki.drives import VolumeMonitor
from fotothiki.ui import backup_format as fmt
from fotothiki.ui import storage_dialogs as sd

KEEP = (ss.Choice("Keep Laptop's", eng.THEIRS), ss.Choice("Keep this computer's", eng.MINE))
LAPTOP = datetime(2026, 12, 3, 21, 14)
MINE = datetime(2026, 12, 5, 9, 2)


class ClockLaterThatMonth(datetime):
    """``datetime`` with the clock stopped in the year of LAPTOP and MINE, days after both."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 20, 12, 0)


@pytest.fixture
def make_storage(qapp, tmp_path):
    made = []

    def make(**cfg):
        config = sc.StorageConfig(file_path=tmp_path / f"storage{len(made)}.json", enabled=True, kind=sc.KIND_S3,
                                  device_name="Studio PC", **cfg)
        s = ss.StorageSync(VolumeMonitor(lambda: [], watch=False), config, autostart=False)
        s._storage = ss.StorageInfo(sc.KIND_S3, "S3", "s3.example.com · photos/library", 10, 10, None, 30, True)
        s.calls = []
        s.answer = lambda qid, answer: s.calls.append(("answer", qid, answer))
        s.restore_held = lambda batch, rels: s.calls.append(("restore_held", batch, list(rels))) or True
        s.load_held = lambda: s.calls.append(("load_held",)) or True
        s.empty_held = lambda names: s.calls.append(("empty_held", names)) or True
        s.check_storage = lambda: s.calls.append(("check_storage",)) or True
        for name in ("set_automatic", "set_gentle_previews", "set_delete_limit", "set_hold_days", "set_device_name"):
            setattr(s, name, lambda *a, name=name: s.calls.append((name, *a)))
        s.most_preview_renders = lambda: 4
        made.append(s)
        return s

    yield make
    for s in made:
        s.shutdown()


@pytest.fixture
def dialogs():
    made = []
    yield made
    for d in made:
        d.close()
        d.deleteLater()


def open_(dialogs, dialog):
    dialogs.append(dialog)
    dialog.show()
    return dialog


def photo(tmp_path, name="a.jpg"):
    path = tmp_path / name
    Image.new("RGB", (600, 400), (90, 120, 160)).save(path, "JPEG")
    return path


def texts(dialog):
    return " | ".join(label.text() for label in dialog.findChildren(sd.QLabel))


def edits_view(tmp_path, qid="a", photo_path=None):
    shot = photo_path if photo_path is not None else photo(tmp_path)
    return ss.QuestionView(
        qid, ss.Q_EDITS, "Edited on two devices", "Trips/2026/Harbour walk/.fotothiki/A7C01988.ARW.json",
        mine=ss.Side("This computer", MINE, "Black & white · Crop 3:2", shot, {"contrast": -40}),
        theirs=ss.Side("Laptop", LAPTOP, "Exposure +0.40 · Shadows +30", shot, {"exposure": 0.4}),
        choices=KEEP, footer="The other version goes to the holding folder for 30 days.",
    )


def simple(qid, kind=ss.Q_FILE, **kw):
    return ss.QuestionView(qid, kind, kw.pop("title", "Another kind of file changed on both"),
                           kw.pop("path", "Trips/2026/Crete/route.gpx"), choices=kw.pop("choices", KEEP), **kw)


def test_edits_question_shows_both_versions_and_answers(qapp, make_storage, dialogs, tmp_path, monkeypatch):
    monkeypatch.setattr(fmt, "datetime", ClockLaterThatMonth)
    s = make_storage()
    s._questions = [edits_view(tmp_path), simple("b")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert d.title_label.text() == "Edited on two devices"
    assert d.counter.text() == "Question 1 of 2"
    body = texts(d)
    assert "A7C01988.ARW" in body and "Trips/2026/Harbour walk" in body
    assert "Laptop" in body and "3 Dec, 21:14" in body and "Exposure +0.40 · Shadows +30" in body
    assert "This computer" in body and "5 Dec, 09:02" in body and "Black &amp; white" in body  # escaped
    assert "The other version goes to the holding folder for 30 days." in body
    assert [b.text() for b in d.choice_buttons] == ["Keep Laptop's", "Keep this computer's"]
    assert len(d.side_boxes) == 2
    wait_until(qapp, lambda: all(box.has_image for box in d.side_boxes))
    d.choice_buttons[1].click()
    assert s.calls == [("answer", "a", eng.MINE)]
    assert d.counter.text() == "Question 2 of 2"  # moved on, although this fake did not drop the question


def test_edits_without_a_photo_show_a_placeholder_and_the_texts(qapp, make_storage, dialogs, tmp_path):
    s = make_storage()
    view = edits_view(tmp_path, photo_path=tmp_path / "gone.jpg")
    s._questions = [view]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert [box.word for box in d.side_boxes] == ["No preview", "No preview"]
    assert "Exposure +0.40" in texts(d)
    s._questions = [ss.QuestionView("p", ss.Q_EDITS, "Edited on two devices", "x/.fotothiki/a.jpg.json",
                                    mine=ss.Side("This computer", MINE, "No edits"), theirs=ss.Side("Laptop", None, "Reset"),
                                    choices=KEEP)]
    s.questionsChanged.emit()
    assert [box.word for box in d.side_boxes] == ["No preview", "No preview"]


def test_unreadable_photo_ends_as_a_placeholder(qapp, make_storage, dialogs, tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not a picture")
    s = make_storage()
    s._questions = [edits_view(tmp_path, photo_path=bad)]
    d = open_(dialogs, sd.QuestionsDialog(s))
    wait_until(qapp, lambda: not d._previews.pending())
    assert [box.word for box in d.side_boxes] == ["No preview", "No preview"]


def test_face_question_marks_the_face_and_has_the_names_as_buttons(qapp, make_storage, dialogs, tmp_path):
    shot = photo(tmp_path)
    frame = (0.4, 0.3, 0.2, 0.3)
    s = make_storage()
    s._questions = [ss.QuestionView(
        "f", ss.Q_FACE, "One face, two names", "Family/2026/DSC04390.JPG",
        mine=ss.Side("This computer", None, "Marina", shot, None, frame), theirs=ss.Side("Laptop", None, "Maria", shot, None, frame),
        choices=(ss.Choice("Maria", eng.THEIRS), ss.Choice("Marina", eng.MINE)), footer="f")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    body = texts(d)
    assert "named this face" in body and "Maria" in body and "named it" in body and "Marina" in body
    assert [b.text() for b in d.choice_buttons] == ["Maria", "Marina"]
    wait_until(qapp, lambda: d.side_boxes[0].has_image)
    assert d.side_boxes[0]._frame is not None
    d.choice_buttons[0].click()
    assert s.calls == [("answer", "f", eng.THEIRS)]


def test_deleted_question_words_the_sides(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [ss.QuestionView(
        "d", ss.Q_DELETED, "Deleted on one, edited on the other", "Family/2026/DSC04417.JPG",
        mine=ss.Side("This computer", datetime(2026, 12, 5, 18, 40), "Edited"),
        theirs=ss.Side("Laptop", datetime(2026, 12, 4, 10, 0), "Deleted"),
        choices=(ss.Choice("Keep the photo", eng.MINE), ss.Choice("Delete it everywhere", eng.THEIRS, danger=True)),
        footer="Until you answer, the photo stays.")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    lines = [label.text() for label in d.sides_labels]
    assert lines[0].startswith("Deleted on <b>Laptop</b>") and lines[1].startswith("Edited on <b>this computer</b>")
    assert [b.objectName() for b in d.choice_buttons] == ["", "danger"]  # the warning button
    assert "Until you answer, the photo stays." in texts(d)


def test_file_and_two_places_questions(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [
        simple("f", mine=ss.Side("This computer", MINE, "51 KB"), theirs=ss.Side("Laptop", LAPTOP, "48 KB")),
        ss.QuestionView("t", ss.Q_TWO_PLACES, "Moved to two places", "Trips/2026/Crete/A7C02003.ARW",
                        mine=ss.Side("This computer", None, "Family/2026"), theirs=ss.Side("Laptop", None, "Trips/2026/Crete"),
                        choices=(ss.Choice("Keep it in Trips/2026/Crete", eng.THEIRS), ss.Choice("Keep it in Family/2026", eng.MINE))),
    ]
    d = open_(dialogs, sd.QuestionsDialog(s))
    body = texts(d)
    assert "route.gpx" in body and "Trips/2026/Crete" in body and "48 KB" in body and "51 KB" in body
    d.later()
    body = texts(d)
    assert "<b>Laptop</b> moved it to <b>Trips/2026/Crete</b>" in body
    assert "<b>This computer</b> moved it to <b>Family/2026</b>" in body
    assert [b.text() for b in d.choice_buttons] == ["Keep it in Trips/2026/Crete", "Keep it in Family/2026"]
    d.choice_buttons[1].click()
    assert s.calls == [("answer", "t", eng.MINE)]


def test_a_folder_moved_to_two_places_is_one_question(qapp, make_storage, dialogs, tmp_path):
    s = make_storage()
    s._questions = [
        ss.QuestionView("t", ss.Q_TWO_PLACES, "12 photos moved to two places", "Trips/2026/Crete", count=12,
                        some=("A7C02003.ARW", "A7C02004.ARW"),
                        mine=ss.Side("This computer", None, "Family/2026"), theirs=ss.Side("Laptop", None, "Trips/Crete"),
                        choices=(ss.Choice("Keep them in Trips/Crete", eng.THEIRS), ss.Choice("Keep them in Family/2026", eng.MINE)),
                        footer="The other place's copies go to the holding folder for 30 days."),
    ]  # fmt: skip
    d = open_(dialogs, sd.QuestionsDialog(s))
    qapp.processEvents()
    import os

    if os.environ.get("FOTOTHIKI_SHOT"):
        d.grab().save(os.environ["FOTOTHIKI_SHOT"])
    body = texts(d)
    assert "12 photos moved to two places" in body and "Crete" in body and "Trips/2026" in body
    assert "<b>Laptop</b> moved them to <b>Trips/Crete</b>" in body
    assert [b.text() for b in d.choice_buttons] == ["Keep them in Trips/Crete", "Keep them in Family/2026"]
    d.choice_buttons[0].click()
    assert s.calls == [("answer", "t", eng.THEIRS)]


@pytest.mark.parametrize("kind, title, count, some, more", [
    (ss.Q_BIG_DELETE, "A big deletion", 320, ("Trips/2024/Crete/A7C00311.ARW", "Trips/2024/Crete/A7C00312.ARW"), "… and 318 more"),
    (ss.Q_WENT_BACK, "This library looks restored from an older copy", 412, ("Trips/2026/a.ARW",), "… and 411 more"),
    (ss.Q_LOST_SETTINGS, "Edits and tags are missing", 150, ("Trips/2026/a.ARW",), "… and 149 more"),
    (ss.Q_DELETED_ELSEWHERE, "Deleted on another device", 12, ("Family/2025/DSC03100.JPG",), "… and 11 more"),
])
def test_big_questions_list_some_and_the_rest_as_a_count(qapp, make_storage, dialogs, kind, title, count, some, more):
    s = make_storage()
    choices = (ss.Choice("Delete them here too", eng.YES, danger=True), ss.Choice("No, put them back", eng.NO))
    s._questions = [ss.QuestionView("big", kind, title, text=f"{count} photos were something. Do it?", count=count,
                                    some=some, choices=choices, footer="Until you answer, they stay.")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    items = [d.big_list.item(i).text() for i in range(d.big_list.count())]
    assert items == [*some, more]
    assert f"{count} photos were something" in texts(d)
    assert [b.objectName() for b in d.choice_buttons] == ["danger", ""]
    d.choice_buttons[1].click()
    assert s.calls == [("answer", "big", eng.NO)]


def test_big_question_without_a_remainder_has_no_more_line(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [ss.QuestionView("big", ss.Q_BIG_DELETE, "A big deletion", text="2 photos. Go?", count=2,
                                    some=("a.ARW", "b.ARW"), choices=KEEP)]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert d.big_list.count() == 2


def test_later_answers_nothing_and_the_last_one_closes(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [simple("a"), simple("b"), simple("c")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert d.counter.text() == "Question 1 of 3"
    d.later_button.click()
    d.later_button.click()
    assert d.counter.text() == "Question 3 of 3"
    assert s.calls == [] and d.isVisible()
    d.later_button.click()
    assert s.calls == [] and not d.isVisible() and d.result() == QDialog.DialogCode.Accepted


def test_navigation_buttons(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [simple("a"), simple("b")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert not d.prev_button.isEnabled() and d.next_button.isEnabled()
    d.next_button.click()
    assert d.counter.text() == "Question 2 of 2" and d.prev_button.isEnabled() and not d.next_button.isEnabled()
    d.prev_button.click()
    assert d.counter.text() == "Question 1 of 2"


def test_follows_the_manager_when_questions_change(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [simple("a"), simple("b")]
    d = open_(dialogs, sd.QuestionsDialog(s))
    s._questions = [simple("a"), simple("b"), simple("c")]  # a new one is appended
    s.questionsChanged.emit()
    assert d.counter.text() == "Question 1 of 3"
    s._questions = [simple("b"), simple("c")]  # answered on another device: the next one is shown
    s.questionsChanged.emit()
    assert d.view.id == "b" and d.counter.text() == "Question 1 of 2"
    d.later()
    s._questions = [simple("b")]  # the one being looked at went away
    s.questionsChanged.emit()
    assert d.view.id == "b" and d.counter.text() == "Question 1 of 1"
    s._questions = []
    s.questionsChanged.emit()
    assert not d.isVisible()


def test_answering_through_the_real_manager_signal_moves_on_without_skipping(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [simple("a"), simple("b"), simple("c")]

    def answer(qid, value):
        s.calls.append(("answer", qid, value))
        s._questions = [v for v in s._questions if v.id != qid]
        s.questionsChanged.emit()

    s.answer = answer
    d = open_(dialogs, sd.QuestionsDialog(s))
    d.choice_buttons[0].click()
    assert d.view.id == "b" and d.counter.text() == "Question 1 of 2"
    d.choice_buttons[0].click()
    d.choice_buttons[0].click()
    assert [c[1] for c in s.calls] == ["a", "b", "c"] and not d.isVisible()


def test_no_questions_closes_by_itself(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.QuestionsDialog(s))
    wait_until(qapp, lambda: not d.isVisible())


# ---- the storage's holding folder -------------------------------------------------------------
def batches():
    walk = "Trips/2026/Harbour walk"
    new = held.Batch("20261206T224105Z_ab12", datetime(2026, 12, 6, 22, 41, 5), (
        held.HeldFile(f"{walk}/A7C01944.ARW", 46_000_000), held.HeldFile(f"{walk}/A7C01945.ARW", 47_000_000),
        held.HeldFile("Family/2026/.fotothiki/DSC1.JPG.json", 4_000)))
    old = held.Batch("20261112T090000Z_cd34", datetime(2026, 11, 12, 9, 0, 0), (
        held.HeldFile("Archives/2019/Island/X.ARW.2.fotothiki-held", 210_000_000),))
    return [new, old]


def open_held(dialogs, s):
    d = open_(dialogs, sd.StorageHeldDialog(s, now=datetime(2026, 12, 12, 14, 32)))
    return d


def test_held_loads_and_shows_the_table(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_held(dialogs, s)
    assert s.calls == [("load_held",)]
    assert d.status_label.text() == sd.HELD_LOADING and not d.restore_button.isEnabled()
    assert not d.empty_button.isEnabled()
    s.heldLoaded.emit("storage", batches(), "")
    assert d.title_label.text() == "Held on the storage · 4 files · 303 MB"
    assert [d.tree.headerItem().text(i) for i in range(5)] == ["File", "Was in", "Held since", "Goes on", "Size"]
    tops = [d.tree.topLevelItem(i) for i in range(d.tree.topLevelItemCount())]
    rows = [[t.text(c) for c in range(5)] for t in tops]
    assert ["1 file", "Archives/2019/Island", "12 Nov", "12 Dec", "210 MB"] in rows
    assert ["2 files", "Trips/2026/Harbour walk", "6 Dec", "5 Jan", "93.0 MB"] in rows
    assert "held on the storage" in d.status_label.text() and "30 days" in d.status_label.text()
    assert d.empty_button.isEnabled()


def test_held_goes_on_uses_the_storage_hold_days(qapp, make_storage, dialogs):
    s = make_storage(hold_days=10)
    d = open_held(dialogs, s)
    s.heldLoaded.emit("storage", batches(), "")
    rows = {d.tree.topLevelItem(i).text(1): d.tree.topLevelItem(i).text(3) for i in range(d.tree.topLevelItemCount())}
    assert rows["Trips/2026/Harbour walk"] == "16 Dec" and rows["Archives/2019/Island"] == "22 Nov"


def test_held_error_and_empty(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_held(dialogs, s)
    s.heldLoaded.emit("storage", [], "The storage did not answer.")
    assert d.status_label.text() == "The storage did not answer."
    s.heldLoaded.emit("storage", [], "")
    assert d.status_label.text() == "Nothing is held." and not d.empty_button.isEnabled()


def test_held_busy_when_it_cannot_start(qapp, make_storage, dialogs):
    s = make_storage()
    s.load_held = lambda: False
    d = open_held(dialogs, s)
    assert d.status_label.text() == "Busy, try again in a moment."


def test_restore_selected_files_per_batch_and_reports(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_held(dialogs, s)
    s.heldLoaded.emit("storage", batches(), "")
    d.expand_all_groups()
    by_folder = {d.tree.topLevelItem(i).text(1): d.tree.topLevelItem(i) for i in range(d.tree.topLevelItemCount())}
    walk, island = by_folder["Trips/2026/Harbour walk"], by_folder["Archives/2019/Island"]
    walk.child(0).setSelected(True)
    island.setSelected(True)
    d.tree.itemSelectionChanged.emit()
    assert d.restore_button.isEnabled()
    assert d.selected_targets() == {
        "20261206T224105Z_ab12": ["Trips/2026/Harbour walk/A7C01944.ARW"],
        "20261112T090000Z_cd34": ["Archives/2019/Island/X.ARW.2.fotothiki-held"],
    }
    s.calls.clear()
    d.restore_button.click()
    assert s.calls == [("restore_held", "20261206T224105Z_ab12", ["Trips/2026/Harbour walk/A7C01944.ARW"])]
    s.heldRestored.emit("storage", held.Restored(restored=["Trips/2026/Harbour walk/A7C01944.ARW"]))
    wait_until(qapp, lambda: len(s.calls) == 2)
    assert s.calls[1] == ("restore_held", "20261112T090000Z_cd34", ["Archives/2019/Island/X.ARW.2.fotothiki-held"])
    s.heldRestored.emit("storage", held.Restored(clashes=["Archives/2019/Island/X.ARW"]))
    wait_until(qapp, lambda: s.calls[-1] == ("load_held",))
    assert d.last_report.startswith("Restored 1 file. 1 not restored: a file with that name is there now.")
    assert "Archives/2019/Island/X.ARW" in d.last_report
    assert not d.report_label.isHidden()


def test_restore_that_could_not_start_or_failed_says_so(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_held(dialogs, s)
    s.heldLoaded.emit("storage", batches(), "")
    d.tree.topLevelItem(0).setSelected(True)
    s.restore_held = lambda batch, rels: False
    d.restore_selected()
    assert d.report_label.text() == "Busy, try again in a moment."
    s.restore_held = lambda batch, rels: True
    d.restore_selected()
    s.taskFinished.emit("restore", False, "The storage refused.")
    assert d.report_label.text() == "The storage refused." and d.restore_button.isEnabled()


def test_empty_now_only_after_the_confirmation(qapp, make_storage, dialogs, monkeypatch):
    s = make_storage()
    d = open_held(dialogs, s)
    s.heldLoaded.emit("storage", batches(), "")
    s.calls.clear()
    shown = []

    def refuse(dialog):
        shown.append(dialog)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(sd.EmptyStorageHeldDialog, "exec", refuse)
    d.empty_button.click()
    assert shown and s.calls == []
    monkeypatch.setattr(sd.EmptyStorageHeldDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    d.empty_button.click()
    assert s.calls == [("empty_held", [b.name for b in batches()])]
    s.heldEmptied.emit("storage", 4, 303_000_000)
    assert d.last_report == "Removed 4 files (303 MB) for good."
    assert s.calls[-1] == ("load_held",)


def test_empty_confirmation_default_is_cancel(qapp, dialogs):
    d = open_(dialogs, sd.EmptyStorageHeldDialog(57, "2.1 GB", 30))
    assert d.windowTitle() == "Empty the storage's holding folder?"
    assert d.cancel_button.isDefault() and not d.remove_button.isDefault()
    assert d.remove_button.text() == "Remove 57 files for good"
    assert "<b>57 files · 2.1 GB</b> held on the storage will be removed for good." == d.body_label.text()
    assert d.warning_label.text() == "This cannot be undone."
    assert "30 days" in d.later_label.text()
    assert not d.remove_button.autoDefault()


def test_turn_off_confirmation_default_is_cancel(qapp, dialogs):
    d = open_(dialogs, sd.TurnOffDialog())
    assert d.cancel_button.isDefault() and not d.turn_off_button.isDefault()
    assert "Nothing is deleted:" in d.body_label.text()
    assert d.turn_off_button.text() == "Turn off"


def test_confirm_functions_follow_the_dialog_result(qapp, monkeypatch):
    monkeypatch.setattr(sd.TurnOffDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    assert sd.confirm_turn_off(None) is True
    monkeypatch.setattr(sd.TurnOffDialog, "exec", lambda dialog: QDialog.DialogCode.Rejected)
    assert sd.confirm_turn_off(None) is False
    monkeypatch.setattr(sd.EmptyStorageHeldDialog, "exec", lambda dialog: QDialog.DialogCode.Accepted)
    assert sd.confirm_empty(None, 5, "1 MB") is True
    monkeypatch.setattr(sd.EmptyStorageHeldDialog, "exec", lambda dialog: QDialog.DialogCode.Rejected)
    assert sd.confirm_empty(None, 5, "1 MB") is False


# ---- settings ---------------------------------------------------------------------------------
def test_settings_show_the_current_values(qapp, make_storage, dialogs):
    s = make_storage(hold_days=14, delete_limit=80, automatic=False)
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    assert not d.automatic and d.manual_choice.picked and not d.auto_choice.picked
    assert d.limit.value() == 80 and d.days.value() == 14 and d.name_edit.text() == "Studio PC"
    assert d.storage_label.text() == "S3 · s3.example.com · photos/library"
    assert d.days_unit.text() == "days"
    d.days.setValue(1)
    assert d.days_unit.text() == "day"


def test_settings_apply_only_on_done(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    d.manual_choice.clicked.emit()
    d.limit.setValue(120)
    d.days.setValue(45)
    d.name_edit.setText("  Desk  ")
    assert s.calls == []  # not while typing
    d.done_button.click()
    assert s.calls == [("set_automatic", False), ("set_delete_limit", 120), ("set_hold_days", 45),
                       ("set_device_name", "Desk")]
    assert d.result() == QDialog.DialogCode.Accepted


def test_settings_unchanged_values_are_not_handed_over(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    d.done_button.click()
    assert s.calls == []


def test_settings_cancelled_changes_nothing(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    d.manual_choice.clicked.emit()
    d.limit.setValue(5)
    d.name_edit.setText("Other")
    d.reject()
    assert s.calls == [] and d.result() == QDialog.DialogCode.Rejected


def test_settings_copies_for_the_phone(qapp, make_storage, dialogs):
    s = make_storage(gentle_previews=True)
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    assert d.gentle and d.gentle_choice.picked and not d.quick_choice.picked
    assert d.quick_choice.text.text() == "<b>Quickly</b> · up to 4 photos at a time"
    assert d.gentle_choice.text.text() == "<b>Gently</b> · one photo at a time"
    d.quick_choice.clicked.emit()
    assert d.quick_choice.picked and not d.gentle_choice.picked and s.calls == []
    d.done_button.click()
    assert s.calls == [("set_gentle_previews", False)]
    s = make_storage()
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    assert d.quick_choice.picked and not d.gentle
    d.gentle_choice.clicked.emit()
    d.done_button.click()
    assert s.calls == [("set_gentle_previews", True)]


@pytest.mark.parametrize("cfg,most", [({"keep_previews": True, "previews_only": True}, 4), ({}, 1)])
def test_settings_offer_gently_only_where_copies_are_made_several_at_a_time(qapp, make_storage, dialogs, cfg, most):
    s = make_storage(**cfg)
    s.most_preview_renders = lambda: most
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    assert d.quick_choice is None and d.gentle_choice is None
    d.done_button.click()
    assert s.calls == []


def test_settings_links_emit_signals_and_open_nothing(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.StorageSettingsDialog(s))
    got = []
    for name in ("loginRequested", "testRequested", "checkRequested", "turnOffRequested"):
        getattr(d, name).connect(lambda n=name: got.append(n))
    for button in (d.login_button, d.test_button, d.check_button, d.turn_off_button):
        button.click()
    assert got == ["loginRequested", "testRequested", "checkRequested", "turnOffRequested"]
    assert [b.text() for b in (d.login_button, d.test_button, d.check_button, d.turn_off_button)] == [
        "Change the login…", "Test connection", "Check the storage…", "Turn off storage sync…"]
    assert s.calls == [] and d.isVisible()


# ---- check the storage ------------------------------------------------------------------------
def test_check_runs_on_open_and_shows_lines(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.CheckDialog(s))
    assert s.calls == [("check_storage",)]
    assert d.status_label.text() == "Checking the storage…" and not d.status_label.isHidden()
    paths = ("Family/2025/DSC03100.JPG", "Family/2025/DSC03101.JPG")
    s.checkFinished.emit(ss.CheckResult(True, "", (
        ss.CheckLine("ok", "48,105 files are where they should be"),
        ss.CheckLine("warn", "2 files are missing and are not on this computer either", paths))))
    assert d.status_label.isHidden()
    assert [row.text.text() for row in d.rows] == ["48,105 files are where they should be",
                                                    "2 files are missing and are not on this computer either"]
    assert [row.mark.text() for row in d.rows] == ["✓", "!"]
    assert d.rows[0].show_button.isHidden() and not d.rows[1].show_button.isHidden()
    assert d.rows[1].show_button.text() == "Show" and d.rows[1].paths is None
    d.rows[1].show_button.click()
    assert [d.rows[1].paths.item(i).text() for i in range(2)] == list(paths) and d.rows[1].paths.isVisible()
    assert d.rows[1].show_button.text() == "Hide"
    d.rows[1].show_button.click()
    assert not d.rows[1].paths.isVisible()


def test_check_error_and_busy(qapp, make_storage, dialogs):
    s = make_storage()
    d = open_(dialogs, sd.CheckDialog(s))
    s.checkFinished.emit(ss.CheckResult(False, "The storage did not answer."))
    assert d.status_label.text() == "The storage did not answer." and d.rows == []
    s2 = make_storage()
    s2.check_storage = lambda: False
    d2 = open_(dialogs, sd.CheckDialog(s2))
    assert d2.status_label.text() == "Busy, try again in a moment."
    d2.close_button.click()
    assert not d2.isVisible()


def test_dialogs_do_not_use_hex_literals():
    from pathlib import Path

    import re

    source = Path(sd.__file__).read_text()
    assert not re.search(r"#[0-9a-fA-F]{6}\b", source)


def test_text_is_not_selectable_markup_injection(qapp, make_storage, dialogs):
    s = make_storage()
    s._questions = [ss.QuestionView("t", ss.Q_TWO_PLACES, "Moved to two places", "a/<b>x</b>.ARW",
                                    mine=ss.Side("This computer", None, "A<i>"), theirs=ss.Side("L<b>", None, "B&C"),
                                    choices=KEEP)]
    d = open_(dialogs, sd.QuestionsDialog(s))
    assert "A&lt;i&gt;" in texts(d) and "B&amp;C" in texts(d) and "&lt;b&gt;x" in texts(d)
    assert d.windowFlags() & Qt.WindowType.FramelessWindowHint


# ---- what this computer keeps ---------------------------------------------------------------------
GB = 1_000_000_000
CHECKED, UNCHECKED, PARTLY = Qt.CheckState.Checked, Qt.CheckState.Unchecked, Qt.CheckState.PartiallyChecked


def keep_rows(kept=()):
    """Archives (not kept) with two children; Trips with 2024 (Crete, Lisbon) and 2026. ``kept`` lists the paths
    that are kept (default: all)."""
    rows = [("Archives", 4_100, 103), ("Archives/2019", 2_300, 60), ("Archives/2020", 1_800, 43),
            ("Trips", 5_000, 38), ("Trips/2024", 1_204, 4), ("Trips/2024/Crete", 880, 3),
            ("Trips/2024/Lisbon", 324, 1), ("Trips/2026", 3_600, 31)]
    return tuple(ss.FolderRow(p, f, g * GB, (not kept) or p in kept) for p, f, g in rows)


def keep_info(rows=None, **kw):
    fields = dict(total_files=9_100, total_size=141 * GB, free_space=61 * GB, here_size=44 * GB)
    fields.update(kw)
    return ss.KeepInfo(keep_rows() if rows is None else rows, **fields)


@pytest.fixture
def keep(make_storage, dialogs):
    """(manager, open KeepDialog after the manager answered ``info``)."""

    def make(info=None, set_kept=True):
        s = make_storage()
        s.load_keep = lambda: s.calls.append(("load_keep",)) or True
        s.set_kept = lambda skip: s.calls.append(("set_kept", list(skip))) or set_kept
        s.set_previews_only = lambda on, skip_folders=None: s.calls.append(
            ("set_previews_only", on) if skip_folders is None else ("set_previews_only", on, list(skip_folders))
        ) or True
        d = open_(dialogs, sd.KeepDialog(s))
        if info is not None:
            s.keepLoaded.emit(info)
        return s, d

    return make


def state(d, path):
    return d._items[path].checkState(0)


def test_keep_asks_for_the_folders_on_open_and_shows_a_busy_line_until_they_come(keep):
    s, d = keep()
    assert s.calls == [("load_keep",)]
    assert d.title_label.text() == "What this computer keeps"
    assert d.status_label.text() == "Looking at the library…" and not d.status_label.isHidden()
    assert d.everything_choice.isHidden() and d.tree.isHidden() and not d.apply_button.isEnabled()
    s.keepLoaded.emit(keep_info())
    assert d.status_label.isHidden() and not d.everything_choice.isHidden() and d.apply_button.isEnabled()


def test_keep_busy_manager_offers_only_close(keep, make_storage, dialogs):
    s = make_storage()
    s.load_keep = lambda: False
    d = open_(dialogs, sd.KeepDialog(s))
    assert d.status_label.text() == "Busy, try again in a moment." and d.apply_button.isHidden()
    assert d.cancel_button.text() == "Close" and d.everything_choice.isHidden()


def test_keep_error_is_a_sentence_with_close_only(keep):
    s, d = keep(ss.KeepInfo(error="The storage could not be read."))
    assert d.status_label.text() == "The storage could not be read."
    assert d.cancel_button.text() == "Close" and d.apply_button.isHidden() and d.everything_choice.isHidden()
    d.cancel_button.click()
    assert ("set_kept", []) not in s.calls and d.result() == d.DialogCode.Rejected


def test_keep_starts_on_everything_when_all_is_kept_and_on_chosen_otherwise(keep):
    s, d = keep(keep_info(keep_rows()))
    assert d.everything_choice.picked and not d.chosen_choice.picked and d.tree.isHidden()
    s2, d2 = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    assert d2.chosen_choice.picked and not d2.tree.isHidden() and not d2.sentence_label.isHidden()
    assert d2.sentence_label.text().startswith("Folders you don't keep are removed from this computer only after each "
                                                "photo is checked to be on the storage.")
    assert not d2.previews_choice.picked and not d.previews_choice.picked


def test_keep_previews_only_hides_the_tree_estimates_and_applies(keep):
    s, d = keep(keep_info(keep_rows()))
    d.previews_choice.click()
    assert d.previews_choice.picked and not d.chosen_choice.picked and d.tree.isHidden()
    assert d.size_label.text().startswith("Previews: about ") and d.not_kept() == []
    d.apply_button.click()
    assert s.calls[-1] == ("set_previews_only", True) and d.result() == d.DialogCode.Accepted


def test_keep_leaving_previews_only_hands_over_the_folders_in_the_same_call(keep, monkeypatch):
    """From "Previews only" to chosen folders: one call, so no sync runs with the old folder choice (#46)."""
    s, d = keep()
    monkeypatch.setattr(s, "library", lambda: ss.LibraryInfo(keeps="previews"))
    s.keepLoaded.emit(keep_info(keep_rows()))
    assert d.previews_choice.picked
    d.chosen_choice.click()
    d._items["Archives"].setCheckState(0, UNCHECKED)
    d.apply_button.click()
    assert s.calls[1:] == [("set_previews_only", False, ["Archives"])] and d.result() == d.DialogCode.Accepted


def test_keep_previews_only_is_greyed_where_chosen_folders_is(keep):
    s, d = keep(keep_info(keep_rows(), allowed=False, reason="This computer also uses Sync between computers."))
    assert not d.previews_choice.isEnabled() and not d.chosen_choice.isEnabled()
    d.previews_choice.click()
    assert d.everything_choice.picked and not d.previews_choice.picked


def test_keep_tree_is_collapsed_below_the_first_level_and_expands(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    assert d.tree.topLevelItemCount() == 2
    assert [d.tree.topLevelItem(i).text(0) for i in range(2)] == ["Archives", "Trips"]
    trips = d._items["Trips"]
    assert trips.childCount() == 2 and not trips.isExpanded() and not d._items["Trips/2024"].isExpanded()
    assert d._items["Trips/2024/Crete"].parent() is d._items["Trips/2024"]
    assert (trips.text(1), trips.text(2)) == ("5,000 files", "38.0 GB")
    trips.setExpanded(True)
    assert trips.isExpanded()


def test_keep_ticking_cascades_down_and_shows_partly_checked_above(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    assert state(d, "Archives") == UNCHECKED and state(d, "Archives/2019") == UNCHECKED
    assert state(d, "Trips/2024") == PARTLY and state(d, "Trips") == PARTLY  # Crete is not kept
    assert state(d, "Trips/2026") == CHECKED
    d._items["Trips/2024/Crete"].setCheckState(0, CHECKED)  # keep it again: everything below Trips is kept
    assert state(d, "Trips/2024") == CHECKED and state(d, "Trips") == CHECKED
    d._items["Trips"].setCheckState(0, UNCHECKED)  # a parent unchecks everything below it
    assert all(state(d, p) == UNCHECKED for p in ("Trips", "Trips/2024", "Trips/2024/Crete", "Trips/2024/Lisbon",
                                                  "Trips/2026"))
    d._items["Archives"].setCheckState(0, CHECKED)  # and a parent checks its children
    assert all(state(d, p) == CHECKED for p in ("Archives", "Archives/2019", "Archives/2020"))
    d._items["Archives/2019"].setCheckState(0, UNCHECKED)
    assert state(d, "Archives") == PARTLY and state(d, "Archives/2020") == CHECKED


def test_keep_hands_the_shortest_list_to_the_manager(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    assert d.not_kept() == ["Archives", "Trips/2024/Crete"]  # the parent alone, not also Archives/2019 and /2020
    d._items["Trips/2026"].setCheckState(0, UNCHECKED)
    d._items["Trips/2024/Lisbon"].setCheckState(0, UNCHECKED)  # Trips is now all unchecked: it goes alone
    assert state(d, "Trips") == UNCHECKED
    assert d.not_kept() == ["Archives", "Trips"]
    d.apply_button.click()
    assert s.calls[-1] == ("set_kept", ["Archives", "Trips"]) and d.result() == d.DialogCode.Accepted


def test_keep_says_so_when_an_unticked_folder_has_files_of_its_own(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    assert d.loose_note() == "" and not d.loose_label.isVisible()  # Archives has nothing outside its sub-folders
    d._items["Trips/2026"].setCheckState(0, UNCHECKED)
    assert d.loose_note() == ""  # Trips is still partly kept: its own files stay
    d._items["Trips/2024/Lisbon"].setCheckState(0, UNCHECKED)  # now every sub-folder is unticked, so Trips is too
    assert "196 files lie directly in \u201cTrips\u201d" in d.loose_note() and d.loose_label.isVisible()
    d._items["Trips/2026"].setCheckState(0, CHECKED)
    assert d.loose_note() == "" and not d.loose_label.isVisible()
    d._items["Trips"].setCheckState(0, UNCHECKED)
    d.everything_choice.clicked.emit() if hasattr(d.everything_choice, "clicked") else d._pick(True)
    assert d.loose_note() == ""


def test_keep_everything_hands_an_empty_list_even_after_ticking(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))))
    d.everything_choice.click()
    assert d.everything_choice.picked and d.tree.isHidden()
    d.apply_button.click()
    assert s.calls[-1] == ("set_kept", []) and d.result() == d.DialogCode.Accepted


def test_keep_cancel_hands_nothing(keep):
    s, d = keep(keep_info())
    d.chosen_choice.click()
    d._items["Trips"].setCheckState(0, UNCHECKED)
    d.cancel_button.click()
    assert d.result() == d.DialogCode.Rejected and [c[0] for c in s.calls] == ["load_keep"]


def test_keep_apply_while_the_manager_is_busy_stays_open_with_a_line(keep):
    s, d = keep(keep_info(), set_kept=False)
    d.apply_button.click()
    assert d.isVisible() and not d.report_label.isHidden()
    assert d.report_label.text() == "Busy, try again in a moment."
    assert d.result() != d.DialogCode.Accepted


def test_keep_line_follows_the_ticks_and_warns_when_it_would_not_fit(keep):
    s, d = keep(keep_info(keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026")),
                          free_space=20 * GB, here_size=10 * GB))
    # kept: 141 - 103 (Archives) - 3 (Crete) = 35 GB; room: 20 free + 10 already here = 30 GB
    assert d.kept_size() == 35 * GB
    assert d.size_label.text() == "Kept here: 35.0 GB of 141 GB · Free on this disk: 20.0 GB"
    assert d.warn_label.text() == "That is more than fits on this disk." and not d.warn_label.isHidden()
    d._items["Trips/2026"].setCheckState(0, UNCHECKED)  # 4 GB left
    assert d.size_label.text() == "Kept here: 4.0 GB of 141 GB · Free on this disk: 20.0 GB"
    assert d.warn_label.isHidden()
    d._items["Archives"].setCheckState(0, CHECKED)  # 107 GB
    assert d.size_label.text().startswith("Kept here: 107 GB of 141 GB") and not d.warn_label.isHidden()


def test_keep_no_warning_when_the_room_is_not_known_or_enough(keep):
    rows = keep_rows(kept=("Trips", "Trips/2024", "Trips/2024/Lisbon", "Trips/2026"))
    s, d = keep(keep_info(rows, free_space=-1))
    assert d.size_label.text() == "Kept here: 35.0 GB of 141 GB" and d.warn_label.isHidden()
    s2, d2 = keep(keep_info(rows, free_space=61 * GB, here_size=44 * GB))
    assert d2.warn_label.isHidden()


def test_keep_blocked_disables_chosen_folders_and_says_why(keep):
    reason = "This computer also uses Sync between computers for this library, so it has to keep all of it."
    s, d = keep(keep_info(allowed=False, reason=reason))
    assert not d.chosen_choice.isEnabled() and d.everything_choice.picked
    assert d.reason_label.text() == reason and not d.reason_label.isHidden()
    d.chosen_choice.click()  # nothing happens
    assert d.everything_choice.picked and d.tree.isHidden()
    d.apply_button.click()
    assert s.calls[-1] == ("set_kept", [])


def test_keep_allowed_has_no_reason_line(keep):
    s, d = keep(keep_info())
    assert d.chosen_choice.isEnabled() and d.reason_label.isHidden()
