"""The Find duplicates page: the menu entry, the scan, the lists, clicks, the compare view and moving to the (fake)
Trash. Everything runs off-screen on folders of generated pictures; ``trash.move_to_trash`` is conftest's fake."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from duplicates_support import make_scene, save
from import_support import fake_raw
from link_support import link_file
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki import duplicates as dupmod
from fotothiki.core import dupmarks as dm
from fotothiki.core.sidecar import sidecar_path
from fotothiki.duplicates import DuplicateManager
from fotothiki.ui.duplicates_page import DuplicatesPage
from fotothiki.ui.main_window import MainWindow


@pytest.fixture
def asked(monkeypatch):
    class Log:
        answer = True
        questions: list = []
        told: list = []

    log = Log()
    log.questions, log.told = [], []
    monkeypatch.setattr(DuplicatesPage, "_ask",
                        lambda self, text, info: (log.questions.append((text, info)), log.answer)[1])
    monkeypatch.setattr(DuplicatesPage, "_tell", lambda self, text, info: log.told.append((text, info)))
    return log


@pytest.fixture
def make_window(qapp, state):
    made = []

    def build(folder: Path):
        window = MainWindow(state)
        window.resize(1300, 800)
        window.show()
        state.add_root(folder)
        state.open_folder(folder)
        made.append(window)
        return window

    yield build


def scan_via_menu(qapp, window, state, index=0):
    """Right-click the root folder, choose Find duplicates…, and wait for the scan."""
    menu = window.folder_panel._build_tree_menu(window.folder_panel._model.item(index).index())
    next(a for a in menu.actions() if a.objectName() == "duplicates").trigger()
    manager = window.duplicates
    wait_until(qapp, lambda: not manager.scanning)
    window.content.duplicates_page.refresh()
    return window.content.duplicates_page, manager


@pytest.fixture
def scene(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    pairs = make_scene(lib)
    save(lib / "sub" / "p.jpg", seed=20)
    (lib / "sub" / "p_copy.jpg").write_bytes((lib / "sub" / "p.jpg").read_bytes())
    window = make_window(lib)
    page, manager = scan_via_menu(qapp, window, state)
    return window, page, manager, lib, pairs


def press(widget, key):
    QTest.keyClick(widget, key)


def click_picture(page, row, side):
    QTest.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton, pos=page.list.picture_center(row, side))


def state_of(page, key, copy_name):
    marks = page._manager.marks
    return marks.state(next(r for r in marks.rows(key) if r.copy.photo.name == copy_name))


# ---- entry and scan ---------------------------------------------------------------------------------

def test_menu_entry_sits_above_remove_and_trash(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    save(lib / "sub" / "a.jpg")
    window = make_window(lib)
    panel = window.folder_panel
    root = panel._model.item(0)
    texts = [a.text() for a in panel._build_tree_menu(root.index()).actions()]
    assert texts[texts.index("Find duplicates…") + 1] == "Remove folder from app"
    panel._tree.expand(root.index())
    qapp.processEvents()
    wait_until(qapp, lambda: root.rowCount() > 0 and root.child(0) is not None)
    texts = [a.text() for a in panel._build_tree_menu(root.child(0).index()).actions()]
    assert texts[texts.index("Find duplicates…") + 1] == "Move to Trash…"


def test_the_entry_opens_the_page_and_scans(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    assert state.page == "duplicates" and window.content._pages.currentWidget() is page
    assert state.duplicates_folder == lib
    assert page.title_text() == "Duplicates in lib"
    assert page.sub_text().startswith("7 photos with a copy · ")
    assert page.progress.isHidden()
    for key in dm.KEYS[:-1]:
        count = 2 if key == dm.KEY_IDENTICAL else 1
        assert page.chip(key).detail_text().startswith(f"{count} · ")
        assert not page.chip(key).is_empty()
    assert page.chip(dm.KEY_UNKNOWN).isHidden()
    assert page.current_key == dm.KEY_IDENTICAL and page.chip(dm.KEY_IDENTICAL).is_current()
    assert page.model.rowCount() == 2
    assert not window.bottom_bar.isVisible() and window.folder_panel.isVisible()


def test_a_folder_without_copies_says_so(qapp, state, tmp_path, make_window):
    lib = tmp_path / "quiet"
    save(lib / "a.jpg", seed=1)
    save(lib / "b.jpg", seed=2)
    page, _manager = scan_via_menu(qapp, make_window(lib), state)
    assert page.sub_text() == "No duplicates found in quiet"
    assert page.empty_text() == "No duplicates found in quiet"
    assert page.list.isHidden()


def test_results_fill_in_while_the_scan_runs(qapp, state, tmp_path, make_window, monkeypatch):
    lib = tmp_path / "lib"
    for d in "abc":
        save(lib / d / "x.jpg", seed=1)
        (lib / d / "x_copy.jpg").write_bytes((lib / d / "x.jpg").read_bytes())
    gate = threading.Event()
    real = dupmod.dup.find_in_tree

    def slow(root, **kw):
        for i, item in enumerate(real(root, **kw)):
            if i == 1:
                gate.wait(10)
            yield item

    monkeypatch.setattr(dupmod.dup, "find_in_tree", slow)
    window = make_window(lib)
    state.find_duplicates(lib)
    page, manager = window.content.duplicates_page, window.duplicates
    wait_until(qapp, lambda: manager.marks.count() == 1)
    page.refresh()
    assert manager.scanning and not page.progress.isHidden()
    assert page.sub_text() == "Looking through 1 of 3 folders · 1 photo with a copy so far"
    assert page.model.rowCount() == 1
    gate.set()
    wait_until(qapp, lambda: not manager.scanning)
    page.refresh()
    assert page.model.rowCount() == 3
    assert page.sub_text().startswith("3 photos with a copy · ")


def _failing_after(first: int):
    real = dupmod.dup.find_in_tree

    def broken(root, **kw):
        for i, item in enumerate(real(root, **kw)):
            if i == first:
                raise KeyError("boom")
            yield item

    return broken


def test_a_scan_that_ends_on_an_error_says_so(qapp, state, tmp_path, make_window, monkeypatch, capsys):
    lib = tmp_path / "lib"
    for d in "abc":
        save(lib / d / "x.jpg", seed=1)
        (lib / d / "x_copy.jpg").write_bytes((lib / d / "x.jpg").read_bytes())
    monkeypatch.setattr(dupmod.dup, "find_in_tree", _failing_after(1))
    window = make_window(lib)
    state.find_duplicates(lib)
    page, manager = window.content.duplicates_page, window.duplicates
    wait_until(qapp, lambda: not manager.scanning)
    page.refresh()
    assert manager.scan_failed and page.progress.isHidden()
    assert page.model.rowCount() == 1  # what was found before the error stays
    assert page.sub_text().startswith("The search stopped on an error before the last folder · 1 photo with a copy · ")
    assert "KeyError" in capsys.readouterr().err

    monkeypatch.undo()  # the next scan runs to the end, and the message is gone
    state.find_duplicates(lib)
    wait_until(qapp, lambda: not manager.scanning and manager.marks.count() == 3)
    page.refresh()
    assert not manager.scan_failed
    assert page.sub_text().startswith("3 photos with a copy · ")


def test_a_scan_that_fails_before_finding_anything_does_not_say_no_duplicates(qapp, state, tmp_path, make_window,
                                                                               monkeypatch, capsys):
    lib = tmp_path / "lib"
    save(lib / "x.jpg", seed=1)
    (lib / "x_copy.jpg").write_bytes((lib / "x.jpg").read_bytes())
    monkeypatch.setattr(dupmod.dup, "find_in_tree", _failing_after(0))
    window = make_window(lib)
    state.find_duplicates(lib)
    page, manager = window.content.duplicates_page, window.duplicates
    wait_until(qapp, lambda: not manager.scanning)
    page.refresh()
    assert page.sub_text() == "The search stopped on an error before the last folder"
    assert page.empty_text() == "The search stopped on an error before the last folder. Nothing was found up to there."
    assert page.list.isHidden()
    capsys.readouterr()


def test_a_new_scan_stops_the_one_running(qapp, state, tmp_path, make_window, monkeypatch):
    one, two = tmp_path / "one", tmp_path / "two"
    save(two / "y.jpg", seed=2)
    (two / "y_copy.jpg").write_bytes((two / "y.jpg").read_bytes())
    save(one / "x.jpg", seed=1)
    stopped = threading.Event()
    started = threading.Event()
    real = dupmod.dup.find_in_tree

    def fake(root, cancelled=None, **kw):
        if Path(root) == one:
            started.set()
            while not cancelled():
                time.sleep(0.01)
            stopped.set()
            return
        yield from real(root, cancelled=cancelled, **kw)

    monkeypatch.setattr(dupmod.dup, "find_in_tree", fake)
    window = make_window(one)
    state.find_duplicates(one)
    wait_until(qapp, started.is_set)
    state.find_duplicates(two)
    wait_until(qapp, stopped.is_set)
    manager = window.duplicates
    wait_until(qapp, lambda: not manager.scanning)
    assert manager.folder == two and manager.marks.count() == 1
    assert window.content.duplicates_page.title_text() == "Duplicates in two"


def test_closing_the_window_cancels_the_scan(qapp, state, tmp_path, make_window, monkeypatch):
    lib = tmp_path / "lib"
    save(lib / "x.jpg", seed=1)
    stopped = threading.Event()
    started = threading.Event()

    def fake(root, cancelled=None, **kw):
        started.set()
        while not cancelled():
            time.sleep(0.01)
        stopped.set()
        return
        yield

    monkeypatch.setattr(dupmod.dup, "find_in_tree", fake)
    window = make_window(lib)
    state.find_duplicates(lib)
    wait_until(qapp, started.is_set)
    window.shutdown()
    assert stopped.is_set()


def test_done_goes_back_to_the_library(qapp, state, scene):
    window, page, manager, lib, _pairs = scene
    page.done_button.click()
    assert state.page == "library" and window.content._pages.currentWidget() is not page
    assert window.bottom_bar.isVisible()


# ---- the lists --------------------------------------------------------------------------------------

def test_chips_choose_the_list_and_empty_ones_cannot_be_chosen(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    save(lib / "a.jpg", seed=3)
    save(lib / "a_edited.jpg", seed=3, shift=(3, 3, 3))  # slight
    page, _m = scan_via_menu(qapp, make_window(lib), state)
    assert page.current_key == dm.KEY_SLIGHT  # the first chip with something in it
    assert page.chip(dm.KEY_IDENTICAL).is_empty() and page.chip(dm.KEY_IDENTICAL).detail_text() == "0"
    page.select_key(dm.KEY_IDENTICAL)
    assert page.current_key == dm.KEY_SLIGHT and page.model.rowCount() == 1
    QTest.mouseClick(page.chip(dm.KEY_SAME), Qt.MouseButton.LeftButton)
    assert page.current_key == dm.KEY_SLIGHT


def test_choosing_a_chip_shows_its_list_and_the_choice_sticks(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    QTest.mouseClick(page.chip(dm.KEY_EDITED), Qt.MouseButton.LeftButton)
    assert page.current_key == dm.KEY_EDITED and page.chip(dm.KEY_EDITED).is_current()
    assert not page.chip(dm.KEY_IDENTICAL).is_current()
    assert page.model.row_at(0).copy.photo.name == pairs["edited"][1]
    page.refresh()
    assert page.current_key == dm.KEY_EDITED


def test_the_not_compared_chip_is_there_only_with_entries(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    (lib).mkdir()
    (lib / "bad.jpg").write_bytes(b"\x00" * 50)
    (lib / "bad_edited.jpg").write_bytes(b"not a jpeg")
    page, _m = scan_via_menu(qapp, make_window(lib), state)
    assert not page.chip(dm.KEY_UNKNOWN).isHidden() and page.current_key == dm.KEY_UNKNOWN
    assert page.chip(dm.KEY_UNKNOWN).detail_text().startswith("1 · ")
    assert dm.LABELS[dm.KEY_UNKNOWN] == "Edited copy, not compared"


def test_starting_marks_show_in_the_bar_and_the_button(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    assert page.seg.currentIndex() == 0
    assert page.move_button.text().startswith("Move 2 to Trash · ")
    assert page.move_button.isEnabled()
    page.select_key(dm.KEY_SLIGHT)
    assert page.seg.currentIndex() == 2
    assert page.move_button.text() == "Move to Trash" and not page.move_button.isEnabled()


def test_the_bar_sets_every_row_of_the_list(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    page.seg.setCurrentIndex(1)  # Copies: the originals go
    assert {r.original.name for r in manager.marks.rows(dm.KEY_IDENTICAL) if manager.marks.is_going(r.original)} == \
        {"ident.jpg", "p.jpg"}
    assert page.move_button.text().startswith("Move 2 to Trash")
    page.seg.setCurrentIndex(2)
    assert manager.marks.going == {p.path for r in manager.marks.rows(dm.KEY_SAME) for p in [r.copy.photo]}
    assert page.move_button.text() == "Move to Trash"


def test_the_bar_shows_nothing_after_a_hand_change(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    click_picture(page, 0, dm.COPY)  # the copy of the first row stays after all
    assert page.seg.currentIndex() == -1
    assert page.move_button.text().startswith("Move 1 to Trash")


# ---- clicks and the compare view ----------------------------------------------------------------------

def test_clicks_flip_a_pair(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    page.select_key(dm.KEY_SAME)
    name = pairs["same"][1]
    assert state_of(page, dm.KEY_SAME, name) == dm.COPY_GOES
    click_picture(page, 0, dm.ORIGINAL)  # the kept one of a Keep / Trash pair: they swap
    assert state_of(page, dm.KEY_SAME, name) == dm.ORIGINAL_GOES
    click_picture(page, 0, dm.ORIGINAL)  # a Trash one becomes Keep: both stay
    assert state_of(page, dm.KEY_SAME, name) == dm.STAY
    click_picture(page, 0, dm.COPY)
    assert state_of(page, dm.KEY_SAME, name) == dm.COPY_GOES
    assert page.move_button.text().startswith("Move 1 to Trash")


def test_a_double_click_opens_the_pair_without_flipping_it(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    page.select_key(dm.KEY_SAME)
    pos = page.list.picture_center(0, dm.COPY)
    viewport = page.list.viewport()
    before = manager.marks.sides(page.model.row_at(0))
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=pos)
    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=pos)
    assert page.in_compare
    assert manager.marks.sides(page.model.row_at(0)) == before


def test_enter_opens_compare_and_the_keys_work(qapp, state, scene):
    window, page, manager, lib, pairs = scene
    page.select_key(dm.KEY_SLIGHT)
    page.list.setFocus()
    page.list.setCurrentIndex(page.model.index(0))
    press(page.list, Qt.Key.Key_Return)
    assert page.in_compare and page.compare.row() is page.model.row_at(0)
    row = page.compare.row()
    marks = manager.marks
    press(page.compare, Qt.Key.Key_1)
    assert marks.state(row) == dm.COPY_GOES  # keep the left one only
    press(page.compare, Qt.Key.Key_2)
    assert marks.state(row) == dm.ORIGINAL_GOES
    press(page.compare, Qt.Key.Key_B)
    assert marks.state(row) == dm.STAY
    page.compare.grab()  # paints without trouble


def test_compare_arrows_walk_the_list_and_escape_comes_back_to_that_row(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    for i in range(4):
        save(lib / f"p{i}.jpg", seed=i + 10)
        save(lib / f"p{i}_edited.jpg", seed=i + 10, shift=(3, 3, 3))
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    assert page.model.rowCount() == 4
    page.show_compare(1)
    press(page.compare, Qt.Key.Key_Right)
    assert page.compare.row() is page.model.row_at(2)
    press(page.compare, Qt.Key.Key_Right)
    press(page.compare, Qt.Key.Key_Right)  # no further than the last
    assert page.compare.row() is page.model.row_at(3)
    press(page.compare, Qt.Key.Key_Left)
    press(page.compare, Qt.Key.Key_Left)
    press(page.compare, Qt.Key.Key_Left)
    press(page.compare, Qt.Key.Key_Left)
    assert page.compare.row() is page.model.row_at(0)
    press(page.compare, Qt.Key.Key_Right)
    press(page.compare, Qt.Key.Key_Escape)
    assert not page.in_compare and page.list.currentIndex().row() == 1


def test_the_compare_keys_obey_the_group_rule_and_allow_a_raw_by_hand(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    fake_raw(lib / "A.ARW", "2026:01:01 10:00:00")
    save(lib / "A_edited.jpg", seed=1)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    key = page.current_key
    row = manager.marks.rows(key)[0]
    assert row.original.name == "A.ARW"
    page.show_compare(0)
    press(page.compare, Qt.Key.Key_2)  # keep the right one: the raw goes, by hand
    assert manager.marks.state(row) == dm.ORIGINAL_GOES
    press(page.compare, Qt.Key.Key_1)
    assert manager.marks.state(row) == dm.COPY_GOES


def test_a_raw_original_is_not_marked_by_the_bar(qapp, state, tmp_path, make_window):
    lib = tmp_path / "lib"
    fake_raw(lib / "A.ARW", "2026:01:01 10:00:00")
    save(lib / "A_edited.jpg", seed=1)
    save(lib / "B.jpg", seed=2)
    save(lib / "B_edited.jpg", seed=2, shift=(3, 3, 3))
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    marks = manager.marks
    keys = {r.original.name: r.key for k in dm.KEYS for r in marks.rows(k)}
    assert set(keys) == {"A.ARW", "B.jpg"}
    page.select_key(keys["B.jpg"])
    page.seg.setCurrentIndex(1)  # keep the copies
    assert [marks.state(r) for r in marks.rows(keys["B.jpg"]) if r.original.name == "B.jpg"] == [dm.ORIGINAL_GOES]
    page.select_key(keys["A.ARW"])
    page.seg.setCurrentIndex(1)
    (raw_row,) = [r for r in marks.rows(keys["A.ARW"]) if r.original.name == "A.ARW"]
    assert marks.state(raw_row) == dm.STAY  # a raw only goes when clicked by hand
    assert page.seg.currentIndex() == 1


# ---- moving to the Trash ------------------------------------------------------------------------------

def identical_folder(tmp_path, folders=2, per=3):
    lib = tmp_path / "lib"
    for f in range(folders):
        for i in range(per):
            save(lib / f"f{f}" / f"x{i}.jpg", seed=f * 10 + i)
            (lib / f"f{f}" / f"x{i}_copy.jpg").write_bytes((lib / f"f{f}" / f"x{i}.jpg").read_bytes())
    return lib


def test_the_question_and_the_move(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path)
    window = make_window(lib)
    page, manager = scan_via_menu(qapp, window, state)
    page.move_button.click()
    (text, info), = asked.questions
    assert text == "Move 6 photos to the Trash?"
    size = info.split(",")[0]
    assert size.endswith(" KB")
    assert info == (f"{size}, from 2 folders in lib. Each one has another copy that stays. "
                    "They can be put back from the Trash.")
    wait_until(qapp, lambda: not manager.moving)
    assert sorted(p.name for p in fake_trash.moved) == sorted([f"x{i}_copy.jpg" for i in range(3)] * 2)
    assert not any((lib / f / f"x{i}_copy.jpg").exists() for f in ("f0", "f1") for i in range(3))
    assert all((lib / f / f"x{i}.jpg").exists() for f in ("f0", "f1") for i in range(3))
    assert page.model.rowCount() == 0 and page.chip(dm.KEY_IDENTICAL).is_empty()
    assert page.sub_text() == "No duplicates found in lib"
    assert asked.told == []


def test_one_photo_and_one_folder_are_worded_in_the_singular(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=1)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    (text, info), = asked.questions
    assert text == "Move x0_copy.jpg to the Trash?"
    assert "from 1 folder in lib" in info and "folders" not in info
    wait_until(qapp, lambda: not manager.moving)


def test_cancel_moves_nothing(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=2)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    asked.answer = False
    page.move_button.click()
    assert len(asked.questions) == 1 and fake_trash.moved == [] and not manager.moving
    assert page.model.rowCount() == 2


def test_what_is_asked_for_follows_the_marks(qapp, state, scene, asked, fake_trash):
    window, page, manager, lib, pairs = scene
    page.select_key(dm.KEY_SLIGHT)
    click_picture(page, 0, dm.ORIGINAL)  # the original of the slight pair goes
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert fake_trash.moved == [lib / pairs["slight"][0]]
    assert (lib / pairs["slight"][1]).exists()
    assert page.chip(dm.KEY_SLIGHT).is_empty()
    assert manager.marks.stats(dm.KEY_IDENTICAL)[0] == 2  # the other lists are as they were


def test_a_photos_edits_go_with_it(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=1)
    victim = lib / "f0" / "x0_copy.jpg"
    side = sidecar_path(victim)
    side.parent.mkdir(parents=True, exist_ok=True)
    side.write_text("{}")
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert victim in fake_trash.moved and side in fake_trash.moved
    assert not side.exists()


def test_the_grid_and_the_sizes_hear_about_it(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=2)
    window = make_window(lib)
    state.open_folder(lib / "f0")
    wait_until(qapp, lambda: not window.content.catalog.loading and len(window.content.catalog.photos) == 4)
    recounts = []
    window.sizes.recount = lambda: recounts.append(1)
    state.find_duplicates(lib)
    wait_until(qapp, lambda: not window.duplicates.scanning)
    page = window.content.duplicates_page
    page.refresh()
    page.move_button.click()
    wait_until(qapp, lambda: not window.duplicates.moving)
    assert sorted(p.path.name for p in window.content.catalog.photos) == ["x0.jpg", "x1.jpg"]
    assert recounts


def test_stop_halts_the_move_and_what_went_stays_moved(qapp, state, tmp_path, make_window, asked, fake_trash,
                                                      monkeypatch):
    lib = identical_folder(tmp_path, folders=1, per=12)
    monkeypatch.setattr(dupmod, "MOVE_SLICE_MAX", 2)
    window = make_window(lib)
    page, manager = scan_via_menu(qapp, window, state)
    seen = []

    def watch(done, total):
        seen.append((done, total))
        if done >= 4:
            page.stop_button.click()

    manager.moveProgress.connect(watch)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    moved = len(fake_trash.moved)
    assert 4 <= moved < 12
    assert seen[0] == (0, 12) and seen[-1][1] == 12
    assert page.model.rowCount() == 12 - moved  # the moved ones are gone from the list, the others still there
    assert page.move_button.text().startswith(f"Move {12 - moved} to Trash")
    assert page.strip.isHidden() and not page.bar.isHidden()
    assert asked.told == []


def test_the_progress_bar_says_how_far_it_is(qapp, state, tmp_path, make_window, asked, fake_trash, monkeypatch):
    lib = identical_folder(tmp_path, folders=1, per=6)
    monkeypatch.setattr(dupmod, "MOVE_SLICE_MAX", 2)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    labels = []
    manager.moveProgress.connect(lambda *_a: labels.append((page._moving_label.text(), page.strip.isHidden(),
                                                           page.bar.isHidden())))
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert ("Moving 2 of 6…", False, True) in labels and ("Moving 6 of 6…", False, True) in labels


def test_a_failing_move_is_told_once_and_the_photo_stays(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=8)
    fake_trash.refuse = {f"x{i}_copy.jpg" for i in range(7)}
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    (text, info), = asked.told
    assert text == "7 photos could not be moved to the Trash."
    assert info.endswith("\n\nThey are still where they were.")
    assert info.startswith("x0_copy.jpg, x1_copy.jpg, x2_copy.jpg, x3_copy.jpg, x4_copy.jpg and 2 more")
    assert [p.name for p in fake_trash.moved] == ["x7_copy.jpg"]
    assert page.model.rowCount() == 7 and all((lib / "f0" / f"x{i}_copy.jpg").exists() for i in range(7))


def test_one_failure_is_worded_in_the_singular(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=1)
    fake_trash.refuse = {"x0_copy.jpg"}
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert asked.told == [("1 photo could not be moved to the Trash.",
                           "x0_copy.jpg\n\nThey are still where they were.")]


def test_a_photo_that_changed_since_the_scan_is_skipped_silently(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=3)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    with open(lib / "f0" / "x0_copy.jpg", "ab") as f:
        f.write(b"more")  # another size now
    (lib / "f0" / "x1_copy.jpg").unlink()  # gone
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["x2_copy.jpg"]
    assert (lib / "f0" / "x0_copy.jpg").exists()
    assert asked.told == []
    assert page.model.rowCount() == 0  # all three rows are off the page


def test_rows_of_a_moved_shared_original_all_go(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = tmp_path / "lib"
    save(lib / "A.jpg", seed=1)
    save(lib / "A_edited.jpg", seed=1, shift=(3, 3, 3))
    save(lib / "A_edited-1.jpg", seed=1, shift=(4, 4, 4))
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    assert page.model.rowCount() == 2
    page.seg.setCurrentIndex(1)  # keep the copies: the one original goes
    assert page.move_button.text().startswith("Move 1 to Trash")  # counted once, not once per row
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["A.jpg"]
    assert page.model.rowCount() == 0 and manager.marks.count() == 0


def test_nothing_changes_while_photos_are_being_moved(qapp, state, tmp_path, make_window, asked, fake_trash, monkeypatch):
    lib = identical_folder(tmp_path, folders=1, per=6)
    monkeypatch.setattr(dupmod, "MOVE_SLICE_MAX", 1)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    assert manager.moving and not page.done_button.isEnabled() and not page.list.isEnabled()
    row = page.model.row_at(5)
    before = manager.marks.sides(row)
    manager.click(row, dm.ORIGINAL)
    assert manager.marks.sides(row) == before
    assert manager.start(lib) is None and manager.moving  # no new scan under a move
    wait_until(qapp, lambda: not manager.moving)
    assert page.done_button.isEnabled()


# ---- many rows ----------------------------------------------------------------------------------------

def test_fifty_thousand_rows_only_ask_for_what_is_visible(qapp, state, tmp_path, make_window, monkeypatch):
    from fotothiki.core import duplicates as dup
    from fotothiki.core.library import PhotoInfo

    window = make_window(tmp_path)
    manager, page = window.duplicates, window.content.duplicates_page
    base = tmp_path / "many"
    groups = []
    for i in range(50_000):
        o = PhotoInfo(base / f"{i}.jpg", str(i), "JPG", 0, 1000)
        c = PhotoInfo(base / f"{i}_edited.jpg", f"{i}_edited", "JPG", 0, 500)
        groups.append(dup.DuplicateGroup(base, o, (dup.Copy(c, dup.KIND_EDIT_COPY, dup.LOOK_SAME, 0.0),)))
    manager.folder = base
    started = time.monotonic()
    manager.marks.add_groups(groups)
    page.refresh()
    assert time.monotonic() - started < 20
    assert page.model.rowCount() == 50_000
    assert page.move_button.text().startswith("Move 50,000 to Trash")
    requested = []
    monkeypatch.setattr(page.loader, "request", lambda photo: requested.append(photo.path))
    state.set_page("duplicates")
    page.resize(900, 700)
    page.show()
    page.grab()
    assert 0 < len(requested) <= 40
    page.list.scrollToBottom()
    page.grab()
    assert len(requested) <= 80
    page.seg.setCurrentIndex(1)
    assert page.move_button.text().startswith("Move 50,000 to Trash")


def test_a_start_with_a_missing_folder_does_not_break(qapp, state, tmp_path, make_window):
    window = make_window(tmp_path)
    state.find_duplicates(tmp_path / "nowhere")
    wait_until(qapp, lambda: not window.duplicates.scanning)
    page = window.content.duplicates_page
    page.refresh()
    assert page.sub_text() == "No duplicates found in nowhere"


def test_the_manager_alone(qapp, tmp_path):
    lib = tmp_path / "lib"
    save(lib / "a.jpg", seed=1)
    (lib / "a_copy.jpg").write_bytes((lib / "a.jpg").read_bytes())
    manager = DuplicateManager()
    manager.start(lib)
    wait_until(qapp, lambda: not manager.scanning)
    assert manager.folders_done == manager.folders_total == 1
    (row,) = manager.marks.rows(dm.KEY_IDENTICAL)
    assert manager.dims(row.original) == (64, 48)
    manager.shutdown()


# ---- the keeper is checked again at the moment of trashing (review #26) ------------------------------------

def test_a_symlink_is_not_a_copy_of_its_target(qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = tmp_path / "lib"
    target = lib / "Z.jpg"
    save(target, seed=1)
    link_file(lib / "A.jpg", target.name)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert not fake_trash.moved and not asked.questions
    assert target.is_file() and (lib / "A.jpg").is_file()
    assert page.model.rowCount() == 0


@pytest.mark.parametrize("replace_keeper", [True, False])
def test_symlink_substitution_after_scanning_spares_the_photo_and_edits(
        qapp, state, tmp_path, make_window, asked, fake_trash, replace_keeper):
    lib = identical_folder(tmp_path, folders=1, per=2)
    keeper, marked = lib / "f0/x0.jpg", lib / "f0/x0_copy.jpg"
    # Preserve the scanned size, timestamp and hash even when following the replacement.
    stamp = keeper.stat().st_mtime_ns
    os.utime(marked, ns=(stamp, stamp))
    side = sidecar_path(marked)
    side.parent.mkdir(exist_ok=True)
    side.write_bytes(b"edits")
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    link, target = (keeper, marked) if replace_keeper else (marked, keeper)
    link.rename(tmp_path / "saved.jpg")
    link_file(link, target.name)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert fake_trash.moved == [lib / "f0/x1_copy.jpg"]
    assert link.is_symlink() and link.is_file() and target.is_file()
    assert side.read_bytes() == b"edits"


def test_a_symlink_swapped_in_during_the_final_hash_cannot_be_a_keeper(
        qapp, state, tmp_path, make_window, asked, fake_trash, monkeypatch):
    lib = identical_folder(tmp_path, folders=1, per=1)
    link_file(tmp_path / "probe.lnk", lib / "f0/x0.jpg")  # skips here when links cannot be made (the swap runs on a worker)
    (tmp_path / "probe.lnk").unlink()
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    keeper, marked = lib / "f0/x0.jpg", lib / "f0/x0_copy.jpg"
    sha1 = dupmod.dup._sha1

    def swap(path):
        digest = sha1(path)
        if path == keeper:
            keeper.rename(tmp_path / "saved.jpg")
            link_file(keeper, marked.name)
        return digest

    monkeypatch.setattr(dupmod.dup, "_sha1", swap)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert keeper.is_symlink() and marked.is_file() and not fake_trash.moved


@pytest.mark.parametrize("keep_copy", [False, True])
@pytest.mark.parametrize("missing", [True, False])
def test_an_edit_cannot_stand_in_for_an_identical_keeper(
        qapp, state, tmp_path, make_window, asked, fake_trash, keep_copy, missing):
    lib = tmp_path / "lib"
    original = save(lib / "A.jpg", seed=1)
    copy = lib / "B.jpg"
    copy.write_bytes(original.read_bytes())
    edit = save(lib / "A_edited.jpg", seed=2)
    keeper, marked = (copy, original) if keep_copy else (original, copy)
    side = sidecar_path(marked)
    side.parent.mkdir(exist_ok=True)
    side.write_bytes(b"edits")
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    assert page.current_key == dm.KEY_IDENTICAL
    if keep_copy:
        page.seg.setCurrentIndex(1)
    assert manager.marks.going == {marked}
    assert manager.marks.rows(dm.KEY_EDITED)[0].original.path == original
    if missing:
        keeper.rename(tmp_path / "away.jpg")
    else:
        stamp = keeper.stat()
        keeper.write_bytes(b"\0" * stamp.st_size)
        os.utime(keeper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert asked.questions and not fake_trash.moved
    assert marked.is_file() and edit.is_file() and side.read_bytes() == b"edits"


def test_a_copy_is_kept_when_its_original_was_deleted_after_the_scan(qapp, state, tmp_path, make_window, asked,
                                                                      fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=2)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    (lib / "f0" / "x0.jpg").unlink()  # the keeper is gone: the copy is the last one
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["x1_copy.jpg"]
    assert (lib / "f0" / "x0_copy.jpg").exists()


def test_a_copy_is_kept_when_its_original_was_replaced_by_other_bytes_of_the_same_length(
        qapp, state, tmp_path, make_window, asked, fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=2)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    keeper = lib / "f0" / "x0.jpg"
    stat = keeper.stat()
    keeper.write_bytes(b"\0" * stat.st_size)
    os.utime(keeper, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # even with the date put back
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["x1_copy.jpg"]
    assert (lib / "f0" / "x0_copy.jpg").exists()


def test_a_copy_is_kept_when_its_original_was_edited_since_the_scan(qapp, state, tmp_path, make_window, asked,
                                                                    fake_trash):
    lib = identical_folder(tmp_path, folders=1, per=2)
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    stat = (lib / "f0" / "x0.jpg").stat()
    os.utime(lib / "f0" / "x0.jpg", ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["x1_copy.jpg"]


def test_an_edits_file_that_cannot_go_to_the_trash_is_told(qapp, state, tmp_path, make_window, asked, fake_trash):
    from fotothiki.core.develop import EditSettings
    from fotothiki.core.sidecar import save_edits

    lib = identical_folder(tmp_path, folders=1, per=1)
    save_edits(lib / "f0" / "x0_copy.jpg", EditSettings(exposure=0.5))
    fake_trash.refuse = {"x0_copy.jpg.json"}
    page, manager = scan_via_menu(qapp, make_window(lib), state)
    page.move_button.click()
    wait_until(qapp, lambda: not manager.moving)
    assert [p.name for p in fake_trash.moved] == ["x0_copy.jpg"]
    assert asked.told and asked.told[0][0] == "The edits of 1 photo could not be moved to the Trash."
