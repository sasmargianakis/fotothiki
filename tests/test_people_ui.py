"""The People tab of the folder panel, a person's photos in the grid, and moving them."""

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from fotothiki.core import facetags, sidecar
from fotothiki.people import PeopleManager
from fotothiki.ui.folder_panel import FolderPanel
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.move_actions import MoveActions
from fotothiki.ui.people_list import PeopleList, time_left_text
from fotothiki.ui.trash_actions import TrashActions

from conftest import wait_until
from people_support import BOX_A, BOX_B, FakeFaces, make_people, make_photo, settle

# a.jpg is named Maria; b, c (folder one) and d (folder two) look like her; e is someone else
FACES = {
    "a.jpg": [(BOX_A, 1, 0)],
    "b.jpg": [(BOX_A, 1, 1)],
    "c.jpg": [(BOX_A, 1, 1)],
    "d.jpg": [(BOX_A, 1, 1)],
    "e.jpg": [(BOX_B, 2, 0)],
}


class Setup:
    pass


@pytest.fixture
def setup(qapp, state, tmp_path):
    s = Setup()
    s.root = tmp_path / "lib"
    s.one, s.two = s.root / "one", s.root / "two"
    for folder, names in ((s.one, "abce"), (s.two, "d")):
        for i, n in enumerate(names):
            make_photo(folder / f"{n}.jpg", colour=(40 * i + 30, 90, 120))
    s.fake = FakeFaces(FACES)
    s.people = make_people(state, s.fake)
    s.window = MainWindow(state, people=s.people)
    s.window.resize(1300, 800)
    s.window.show()
    state.add_root(s.root)
    state.open_folder(s.one)
    s.people.start_scan()
    settle(qapp, s.people)
    s.people.name_face(s.people.faces(s.one / "a.jpg")[0].id, "Maria")
    settle(qapp, s.people)
    s.state = state
    s.qapp = qapp
    s.catalog = s.window.content.catalog
    s.grid = s.window.content.grid
    s.content = s.window.content
    s.list = s.window.folder_panel.people_list
    return s


def show_maria(s, scope="library"):
    s.state.set_person_scope(scope)
    s.state.show_person("Maria")
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading
               and len(s.catalog.photos) == (4 if scope == "library" else 3))


def names(s):
    return [p.path.name for p in s.catalog.photos]


def click_at(widget, pos: QPoint):
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos)


def select(s, *files):
    s.grid.select_paths([s.root / f for f in files])


# ---- the tabs ---------------------------------------------------------------------------------------
def test_four_tabs_with_people_and_tags_and_two_without(qapp, state, setup):
    panel = setup.window.folder_panel
    assert panel._tabs.count() == 4
    assert [panel.tab_index(k) for k in ("favorites", "browse", "people", "tags")] == [0, 1, 2, 3]
    plain = FolderPanel(state, setup.window.backup)
    assert plain._tabs.count() == 2 and plain.people_list is None and plain.tag_list is None


def test_dragging_photos_over_the_tabs_never_switches_to_people_but_may_to_tags(qapp, setup):
    from PySide6.QtCore import QEvent, QMimeData, QPointF
    from PySide6.QtGui import QDragMoveEvent
    from fotothiki.ui.photo_grid import PHOTOS_MIME

    panel = setup.window.folder_panel
    tabs = panel._tabs
    mime = QMimeData()
    mime.setData(PHOTOS_MIME, str(setup.one / "a.jpg").encode())

    def hover(fraction):
        pos = QPointF(tabs.width() * fraction, 5)
        event = QDragMoveEvent(pos.toPoint(), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
                               Qt.KeyboardModifier.NoModifier)
        panel.eventFilter(tabs, event)

    hover(0.1)
    assert tabs.currentIndex() == 0
    hover(0.4)
    assert tabs.currentIndex() == 1
    tabs.setCurrentIndex(2)
    hover(0.6)
    assert tabs.currentIndex() == 2  # People: stays where it was
    hover(0.1)
    assert tabs.currentIndex() == 0
    hover(0.6)
    assert tabs.currentIndex() == 0  # People again: not switched to
    hover(0.9)
    assert tabs.currentIndex() == 3  # Tags: a drag may switch to it


# ---- the list ---------------------------------------------------------------------------------------
def test_the_list_shows_people_with_their_counts(qapp, setup):
    assert setup.list.names() == ["Maria"]
    assert setup.list.count_text("Maria") == "1 · 3 ?"
    setup.people.confirm_photos([setup.one / "b.jpg", setup.one / "c.jpg", setup.two / "d.jpg"], "Maria")
    settle(setup.qapp, setup.people)
    assert setup.list.count_text("Maria") == "4"


def test_an_empty_list_explains_itself(qapp, state, tmp_path):
    people = make_people(state, FakeFaces())
    window = MainWindow(state, people=people)
    window.show()
    lst = window.folder_panel.people_list
    assert lst.names() == []
    assert not lst._empty.isHidden() and "People tool" in lst._empty.text()
    people.shutdown()


def test_clicking_a_person_shows_their_photos_named_first_then_guesses(qapp, setup):
    s = setup
    s.window.folder_panel.set_tab(2)
    wait_until(s.qapp, lambda: s.list._list.count() == 1)
    item = s.list._list.item(0)
    rect = s.list._list.visualItemRect(item)
    click_at(s.list._list.viewport(), rect.center())
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading and len(s.catalog.photos) == 4)
    assert s.state.person == "Maria"
    assert names(s)[0] == "a.jpg" and set(names(s)[1:]) == {"b.jpg", "c.jpg", "d.jpg"}
    assert not s.catalog.is_guess(s.one / "a.jpg") and s.catalog.is_guess(s.one / "b.jpg")
    assert s.list.selected_name() == "Maria"
    # header
    assert s.content._title.text() == "Maria"
    assert s.content.count_text() == "1 photo · 3 to check"
    assert not s.content._scope.isHidden() and s.content._scope._labels[0] == "In one"
    assert not s.content._check.isHidden()
    # the guess's folder name is what the cell shows
    assert s.grid.guess_button_rects(1) is not None and s.grid.guess_button_rects(0) is None


def test_the_header_with_a_selection_and_the_scope_switch(qapp, setup):
    s = setup
    show_maria(s)
    select(s, "one/a.jpg", "one/b.jpg")
    assert s.content.count_text() == "2 selected"
    s.content._scope.setCurrentIndex(0)
    wait_until(s.qapp, lambda: s.state.person_scope == "folder" and len(s.catalog.photos) == 3)
    assert "two" not in {p.path.parent.name for p in s.catalog.photos}
    s.content._scope.setCurrentIndex(1)
    wait_until(s.qapp, lambda: s.state.person_scope == "library" and len(s.catalog.photos) == 4)


def test_no_scope_switch_without_an_open_folder(qapp, setup):
    s = setup
    s.state._set_folder(None)  # no folder open: a person is still shown, from the whole library
    s.state.show_person("Maria")
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading and len(s.catalog.photos) == 4)
    assert not s.content._header.isHidden() and s.content._title.text() == "Maria"
    assert s.content._scope.isHidden()
    assert s.state.person_scope == "library"


def test_to_check_shows_only_the_guesses(qapp, setup):
    s = setup
    show_maria(s)
    s.content._check.setCurrentIndex(1)
    wait_until(s.qapp, lambda: s.state.person_check_only and len(s.catalog.photos) == 3)
    assert all(s.catalog.is_guess(p.path) for p in s.catalog.photos)
    s.content._check.setCurrentIndex(0)
    wait_until(s.qapp, lambda: not s.state.person_check_only and len(s.catalog.photos) == 4)


def test_no_to_check_switch_when_there_are_no_guesses(qapp, setup):
    s = setup
    s.people.reject_photos([s.one / "b.jpg", s.one / "c.jpg", s.two / "d.jpg"], "Maria")
    settle(s.qapp, s.people)
    s.state.show_person("Maria")
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading and len(s.catalog.photos) == 1)
    assert s.content._check.isHidden()
    assert s.content.count_text() == "1 photo"


# ---- the buttons on a guess -----------------------------------------------------------------------------
def cell_of(s, name):
    row = next(i for i, p in enumerate(s.catalog.photos) if p.path.name == name)
    return row


def test_the_check_on_a_guess_confirms_it(qapp, setup):
    s = setup
    show_maria(s)
    row = cell_of(s, "b.jpg")
    check, cross = s.grid.guess_button_rects(row)
    click_at(s.grid.viewport(), check.center())
    wait_until(s.qapp, lambda: not s.catalog.is_guess(s.one / "b.jpg") and s.catalog.confirmed_count == 2)
    assert facetags.load(s.one / "b.jpg")[0].name == "Maria"
    assert s.state.selection == []  # the press was consumed


def test_the_cross_on_a_guess_refuses_it(qapp, setup):
    s = setup
    show_maria(s)
    row = cell_of(s, "c.jpg")
    check, cross = s.grid.guess_button_rects(row)
    click_at(s.grid.viewport(), cross.center())
    wait_until(s.qapp, lambda: "c.jpg" not in names(s))
    assert facetags.load(s.one / "c.jpg")[0].rejected == ("Maria",)


def test_a_click_beside_the_buttons_still_selects(qapp, setup):
    s = setup
    show_maria(s)
    row = cell_of(s, "b.jpg")
    rect = s.grid.visualRect(s.grid.model().index(row))
    click_at(s.grid.viewport(), rect.center())
    assert s.state.selection == [s.one / "b.jpg"]


def test_yes_this_is_and_not_for_the_selection(qapp, setup):
    s = setup
    show_maria(s)
    assert s.content._yes.isHidden() and s.content._not.isHidden()
    select(s, "one/a.jpg")
    assert not s.content._yes.isHidden() and not s.content._yes.isEnabled()  # nothing in it is a guess
    select(s, "one/b.jpg", "one/c.jpg")
    assert s.content._yes.text() == "Yes, this is Maria" and s.content._not.text() == "Not Maria"
    assert s.content._yes.isEnabled()
    s.content._yes.click()
    wait_until(s.qapp, lambda: not s.catalog.is_guess(s.one / "b.jpg") and not s.catalog.is_guess(s.one / "c.jpg"))
    assert s.catalog.confirmed_count == 3
    select(s, "two/d.jpg")
    s.content._not.click()
    wait_until(s.qapp, lambda: "d.jpg" not in names(s))


# ---- the grid's menu ------------------------------------------------------------------------------------
def test_the_menu_of_a_persons_photo(qapp, setup):
    s = setup
    show_maria(s)
    select(s, "two/d.jpg")
    menu = s.grid.build_context_menu(s.grid.model().index(cell_of(s, "d.jpg")))
    ids = [a.objectName() for a in menu.actions() if a.objectName()]
    assert ids.index("reveal") + 1 == ids.index("show_folder")
    assert ids.index("not_person") < ids.index("cut")
    texts = [a.text() for a in menu.actions()]
    assert "This is not Maria" in texts
    next(a for a in menu.actions() if a.objectName() == "show_folder").trigger()
    assert s.state.folder == s.two and s.state.selection == [s.two / "d.jpg"]
    assert s.state.person is None
    wait_until(s.qapp, lambda: names(s) == ["d.jpg"])


def test_this_is_not_refuses_the_selection(qapp, setup):
    s = setup
    show_maria(s)
    select(s, "one/b.jpg", "one/c.jpg")
    menu = s.grid.build_context_menu(s.grid.model().index(cell_of(s, "b.jpg")))
    next(a for a in menu.actions() if a.objectName() == "not_person").trigger()
    wait_until(s.qapp, lambda: set(names(s)) == {"a.jpg", "d.jpg"})


def test_the_menu_outside_person_mode_is_unchanged(qapp, setup):
    s = setup
    wait_until(s.qapp, lambda: not s.catalog.loading and len(s.catalog.photos) == 4)
    menu = s.grid.build_context_menu(s.grid.model().index(0))
    ids = [a.objectName() for a in menu.actions()]
    assert "show_folder" not in ids and "not_person" not in ids


# ---- the list's right-click menu --------------------------------------------------------------------------
def test_the_list_menu_has_rename_and_remove(qapp, setup):
    menu = setup.list.build_context_menu("Maria")
    assert [a.objectName() for a in menu.actions()] == ["rename", "remove"]


def test_rename_a_person(qapp, setup, monkeypatch):
    s = setup
    monkeypatch.setattr(PeopleList, "_ask_rename", lambda self, name: "Mary")
    next(a for a in s.list.build_context_menu("Maria").actions() if a.objectName() == "rename").trigger()
    settle(s.qapp, s.people)
    assert s.list.names() == ["Mary"]
    assert facetags.load(s.one / "a.jpg")[0].name == "Mary"


def test_rename_to_a_name_that_is_taken_asks_and_merges(qapp, setup, monkeypatch):
    s = setup
    s.people.name_face(s.people.faces(s.one / "e.jpg")[0].id, "Nikos")
    settle(s.qapp, s.people)
    assert s.list.names() == ["Maria", "Nikos"]
    asked = []
    monkeypatch.setattr(PeopleList, "_ask_rename", lambda self, name: "nikos")
    monkeypatch.setattr(PeopleList, "_confirm_merge", lambda self, a, b: (asked.append((a, b)), False)[1])
    s.list.rename("Maria")
    assert asked == [("Maria", "Nikos")] and s.list.names() == ["Maria", "Nikos"]
    monkeypatch.setattr(PeopleList, "_confirm_merge", lambda self, a, b: (asked.append((a, b)), True)[1])
    s.list.rename("Maria")
    settle(s.qapp, s.people)
    assert s.list.names() == ["Nikos"]
    assert s.list.count_text("Nikos").startswith("2")


def test_remove_a_name(qapp, setup, monkeypatch):
    s = setup
    asked = []
    monkeypatch.setattr(PeopleList, "_confirm_forget", lambda self, name, photos: (asked.append((name, photos)), True)[1])
    show_maria(s)
    next(a for a in s.list.build_context_menu("Maria").actions() if a.objectName() == "remove").trigger()
    settle(s.qapp, s.people)
    assert asked == [("Maria", 1)]
    assert s.list.names() == [] and s.state.person is None
    assert facetags.load(s.one / "a.jpg") == []


def test_a_cancelled_remove_keeps_the_name(qapp, setup, monkeypatch):
    monkeypatch.setattr(PeopleList, "_confirm_forget", lambda self, name, photos: False)
    setup.list.remove("Maria")
    assert setup.list.names() == ["Maria"]


# ---- the look through the library -------------------------------------------------------------------------
def test_the_status_when_all_is_looked_at(qapp, setup):
    assert setup.list.status_text() == "All 5 photos looked at"
    assert setup.list.status_button_text() == ""


def test_start_pause_and_continue(qapp, state, tmp_path):
    root = tmp_path / "lib"
    for n in "ab":
        make_photo(root / f"{n}.jpg")
    people = make_people(state, FakeFaces())
    window = MainWindow(state, people=people)
    window.show()
    state.add_root(root)
    lst = window.folder_panel.people_list
    assert people.scan_state == "off"
    assert "Nothing leaves this computer" in lst.status_text() and lst.status_button_text() == "Start"
    lst.click_status_button()
    settle(qapp, people)
    assert lst.status_text() == "All 2 photos looked at" and lst.status_button_text() == ""
    people.pause_scan()
    assert lst.status_text() == "Paused · 2 of 2 photos" and lst.status_button_text() == "Continue"
    lst.click_status_button()
    assert people.scan_state != "paused"


def test_the_running_status(qapp, setup, monkeypatch):
    s = setup
    monkeypatch.setattr(PeopleManager, "scan_state", property(lambda self: "running"))
    monkeypatch.setattr(PeopleManager, "scan_progress", property(lambda self: (31200, 48112)))
    monkeypatch.setattr(PeopleManager, "scan_folder", property(lambda self: "Gavdos"))
    monkeypatch.setattr(PeopleManager, "seconds_left", property(lambda self: 35 * 60 - 20))
    s.people.scanChanged.emit()
    assert s.list.status_text() == "Looking for faces · Gavdos\n31,200 of 48,112 photos · about 35 min left"
    assert s.list.status_button_text() == "Pause"
    assert not s.list._bar.isHidden()
    paused = []
    monkeypatch.setattr(PeopleManager, "pause_scan", lambda self: paused.append(1))
    s.list.click_status_button()
    assert paused == [1]
    monkeypatch.setattr(PeopleManager, "seconds_left", property(lambda self: None))
    s.people.scanChanged.emit()
    assert s.list.status_text().endswith("31,200 of 48,112 photos")


def test_an_unavailable_look_shows_why(qapp, setup, monkeypatch):
    s = setup
    monkeypatch.setattr(PeopleManager, "scan_state", property(lambda self: "unavailable"))
    monkeypatch.setattr(PeopleManager, "problem", lambda self: "The face models are missing.")
    s.people.scanChanged.emit()
    assert s.list.status_text() == "The face models are missing." and s.list.status_button_text() == ""


def test_time_left_wording():
    assert time_left_text(None) == ""
    assert time_left_text(30) == "under a minute left"
    assert time_left_text(35 * 60) == "about 35 min left"
    assert time_left_text(90 * 60) == "about 90 min left"
    assert time_left_text(125 * 60) == "about 2 h 5 min left"
    assert time_left_text(180 * 60) == "about 3 h left"


# ---- empty text -------------------------------------------------------------------------------------------
def test_a_person_with_no_photos_here(qapp, setup):
    s = setup
    s.state.set_person_scope("folder")
    s.state.open_folder(s.two)
    s.state.show_person("Maria")
    s.people.reject_photos([s.two / "d.jpg"], "Maria")
    settle(s.qapp, s.people)
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading and not s.catalog.photos)
    assert s.content._no_photos.text() == "No photos of Maria here"


# ---- moving and deleting from a person's photos -----------------------------------------------------------------
def test_move_to_new_folder_from_a_persons_photos(qapp, setup, monkeypatch):
    s = setup
    show_maria(s)
    asked = []
    monkeypatch.setattr(MoveActions, "_ask_new_folder",
                        lambda self, parent, count: (asked.append((parent, count)), (s.two, "Maria 2026"))[1])
    select(s, "one/a.jpg", "one/b.jpg")
    s.window.mover.move_selection_to_new_folder()
    target = s.two / "Maria 2026"
    wait_until(s.qapp, lambda: (target / "a.jpg").exists() and not s.window.mover.busy)
    assert asked == [(s.one, 2)]
    assert not (s.one / "a.jpg").exists() and (target / "b.jpg").exists()
    assert sidecar.sidecar_path(target / "a.jpg").exists()
    assert facetags.load(target / "a.jpg")[0].name == "Maria"
    assert not sidecar.sidecar_path(s.one / "a.jpg").exists()
    wait_until(s.qapp, lambda: target / "a.jpg" in [p.path for p in s.catalog.photos] and not s.catalog.loading)
    assert s.state.person == "Maria" and s.state.folder == s.one
    assert s.state.selection == [target / "a.jpg", target / "b.jpg"]
    assert s.list.count_text("Maria").startswith("1")


def test_move_to_new_folder_starts_in_the_first_root_with_no_folder_open(qapp, setup, monkeypatch):
    s = setup
    s.state._set_folder(None)
    s.state.show_person("Maria")
    wait_until(s.qapp, lambda: s.catalog.person == "Maria" and not s.catalog.loading and len(s.catalog.photos) == 4)
    asked = []
    monkeypatch.setattr(MoveActions, "_ask_new_folder", lambda self, parent, count: (asked.append(parent), None)[1])
    select(s, "one/a.jpg")
    s.window.mover.move_selection_to_new_folder()
    assert asked == [s.root]


def test_the_dialog_asks_where_and_refuses_a_folder_outside_the_roots(qapp, setup, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog

    s = setup
    show_maria(s)
    told = []
    monkeypatch.setattr(MoveActions, "_tell", lambda self, text, info: told.append((text, info)))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    picks = [str(elsewhere), str(s.two)]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: picks.pop(0)))
    shown = {}
    from fotothiki.ui import move_actions as module

    def fake_make(*args, **kwargs):
        dialog = real_make(*args, **kwargs)
        shown["dialog"] = dialog
        monkeypatch.setattr(type(dialog), "exec", lambda self: dialog.DialogCode.Accepted)
        return dialog

    real_make = module.make_name_dialog
    monkeypatch.setattr(module, "make_name_dialog", fake_make)
    (s.two / "Taken").mkdir()
    result = s.window.mover._ask_new_folder(s.one, 2)
    dialog = shown["dialog"]
    assert dialog.location_text() == "lib › one" or dialog.location_text().endswith("one")
    dialog.edit.setText("Taken")
    dialog.change_button.click()  # outside every root: refused, the place stays
    assert told and dialog.location_text().endswith("one") and dialog.problem_text() == ""
    dialog.change_button.click()  # inside: taken, and the name is checked against the new place
    assert dialog.location_text().endswith("two")
    assert "already" in dialog.problem_text() and not dialog.ok_button.isEnabled()


def test_move_to_trash_from_a_persons_photos(qapp, setup, monkeypatch, fake_trash):
    s = setup
    show_maria(s)
    monkeypatch.setattr(TrashActions, "_ask", lambda self, text, info: True)
    select(s, "one/b.jpg", "two/d.jpg")
    s.window.trash.delete_selection()
    wait_until(s.qapp, lambda: set(names(s)) == {"a.jpg", "c.jpg"} and not s.catalog.loading)
    assert len(fake_trash.moved) == 2
    settle(s.qapp, s.people)
    assert s.list.count_text("Maria") == "1 · 1 ?"
