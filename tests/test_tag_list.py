"""The Tags tab of the folder panel, the chips in the header, and the tag suggestions under the search field."""

from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragMoveEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import wait_until
from fotothiki.core import sidecar
from fotothiki.state import AppState
from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.photo_grid import PHOTOS_MIME
from fotothiki.ui.tag_list import TagList

from test_tag_manager import make_photo, settle

# photo -> its tags
TAGS = {
    "a": ["beach", "sunset", "sea kayak rescue practice"],
    "b": ["beach", "sunset"],
    "c": ["beach"],
    "d": ["kayak camping"],
    "e": [],
}


class Setup:
    pass


@pytest.fixture
def setup(qapp, state, tmp_path):
    s = Setup()
    s.root = tmp_path / "lib"
    s.photos = {n: make_photo(s.root / ("one" if n in "abc" else "two") / f"{n}.jpg") for n in TAGS}
    for n, tags in TAGS.items():
        if tags:
            sidecar.save_tags(s.photos[n], tags)
    s.window = MainWindow(state)
    s.window.resize(1300, 800)
    s.window.show()
    state.add_root(s.root)
    state.open_folder(s.root / "one")
    settle(qapp, s.window.tags)
    s.state, s.qapp = state, qapp
    s.tags = s.window.tags
    s.list = s.window.folder_panel.tag_list
    s.content = s.window.content
    s.catalog = s.content.catalog
    s.top = s.window.top_bar
    return s


def click(widget, pos: QPoint, modifier=Qt.KeyboardModifier.NoModifier):
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, modifier, pos)


def click_row(s, name, modifier=Qt.KeyboardModifier.NoModifier):
    s.window.folder_panel.set_tab(s.window.folder_panel.tab_index("tags"))
    s.qapp.processEvents()
    click(s.list._list.viewport(), s.list.row_rect(name).center(), modifier)


# ---- the list ---------------------------------------------------------------------------------------
def test_the_tab_comes_last_and_the_list_shows_every_tag_with_its_count(qapp, setup):
    panel = setup.window.folder_panel
    assert panel.tab_index("tags") == panel._tabs.count() - 1
    assert setup.list.names() == ["beach", "kayak camping", "sea kayak rescue practice", "sunset"]
    assert [setup.list.count_text(n) for n in setup.list.names()] == ["3", "1", "1", "2"]
    assert setup.list.info_text() == "4 tags"


def test_the_tab_is_last_without_a_people_manager_too(qapp, state, setup):
    from fotothiki.ui.folder_panel import FolderPanel

    panel = FolderPanel(state, setup.window.backup, tags=setup.tags)
    assert panel._tabs.count() == 3 and panel.tab_index("tags") == 2 and panel.tab_index("people") is None
    panel.set_tab(2)
    assert panel._stack.currentWidget() is panel.tag_list


def test_both_orders_and_the_choice_is_remembered(qapp, state, setup, settings):
    assert setup.list.chosen_order() == "name"
    setup.list._choices["used"].clicked.emit()
    assert state.tag_sort == "used" and setup.list.chosen_order() == "used"
    assert setup.list.names() == ["beach", "sunset", "kayak camping", "sea kayak rescue practice"]  # ties A to Z
    assert AppState(settings).tag_sort == "used"
    setup.list._choices["name"].clicked.emit()
    assert setup.list.names()[0] == "beach" and setup.list.names()[1] == "kayak camping"
    state.set_tag_sort("nonsense")
    assert state.tag_sort == "name"


def test_the_filter_narrows_the_list_without_regard_to_case(qapp, setup):
    setup.list.set_filter("KAYAK")
    assert setup.list.names() == ["kayak camping", "sea kayak rescue practice"]
    assert setup.list.info_text() == "2 of 4 tags"
    setup.list.set_filter("zzz")
    assert setup.list.names() == [] and not setup.list._none.isHidden()
    assert setup.list._none.text() == "No tag matches “zzz”"
    setup.list.set_filter("")
    assert len(setup.list.names()) == 4 and setup.list._none.isHidden()


def test_an_empty_list_explains_itself(qapp, state, tmp_path):
    window = MainWindow(state)
    window.show()
    lst = window.folder_panel.tag_list
    assert lst.names() == []
    assert not lst._empty.isHidden() and lst._empty.text() == \
        "Select photos and press T to tag them. Your tags are listed here."
    assert lst._filter.isHidden() and lst._list.isHidden()


def test_the_list_follows_the_manager_and_keeps_its_scroll_position(qapp, setup):
    many = [setup.photos["e"]]
    for i in range(60):
        setup.tags.add(many, f"tag {i:02d}")
    settle(qapp, setup.tags)
    setup.window.folder_panel.set_tab(setup.window.folder_panel.tab_index("tags"))
    qapp.processEvents()
    assert len(setup.list.names()) == 64
    bar = setup.list._list.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    kept = bar.value()
    assert kept > 0
    setup.tags.add(many, "one more")
    qapp.processEvents()
    assert len(setup.list.names()) == 65 and bar.value() == kept
    setup.tags.delete("one more")
    assert "one more" not in setup.list.names()


# ---- clicking ---------------------------------------------------------------------------------------
def test_a_click_shows_the_tag_and_lights_its_row(qapp, setup):
    click_row(setup, "beach")
    assert setup.state.shown_tags == ("beach",)
    assert setup.list.highlighted() == ["beach"]
    wait_until(qapp, lambda: not setup.catalog.loading and len(setup.catalog.photos) == 3)


def test_ctrl_click_adds_and_removes_a_second_tag(qapp, setup):
    ctrl = Qt.KeyboardModifier.ControlModifier
    click_row(setup, "beach")
    click_row(setup, "sunset", ctrl)
    assert setup.state.shown_tags == ("beach", "sunset")
    assert setup.list.highlighted() == ["beach", "sunset"]  # the first is the strong one
    click_row(setup, "beach", ctrl)
    assert setup.state.shown_tags == ("sunset",)
    click_row(setup, "kayak camping")
    assert setup.state.shown_tags == ("kayak camping",)


def test_a_click_on_the_only_shown_tag_does_nothing(qapp, setup):
    ctrl = Qt.KeyboardModifier.ControlModifier
    click_row(setup, "beach")
    changed = []
    setup.state.tagsShownChanged.connect(lambda: changed.append(1))
    click_row(setup, "beach")
    click_row(setup, "beach", ctrl)
    assert setup.state.shown_tags == ("beach",) and changed == []


def test_a_row_is_lit_with_first_and_also_shades(qapp, setup):
    from fotothiki import theme

    setup.state.show_tag("sunset")
    setup.state.toggle_shown_tag("beach")
    assert setup.list.highlighted() == ["sunset", "beach"]
    assert theme.BG_HOVER < theme.TAGTAB_ALSO_BG < theme.BG_SELECTED


# ---- rename and remove ------------------------------------------------------------------------------
def test_the_menu_has_rename_and_remove(qapp, setup):
    menu = setup.list.build_context_menu("beach")
    assert [a.objectName() for a in menu.actions()] == ["rename", "remove"]
    assert [a.text() for a in menu.actions()] == ["Rename…", "Remove this tag from all photos…"]


def test_rename_a_tag(qapp, setup, monkeypatch):
    monkeypatch.setattr(TagList, "_ask_rename", lambda self, name: "  sea   shore ")
    next(a for a in setup.list.build_context_menu("beach").actions() if a.objectName() == "rename").trigger()
    settle(qapp, setup.tags)
    assert "sea shore" in setup.list.names() and "beach" not in setup.list.names()
    assert sidecar.load_tags(setup.photos["c"]) == ["sea shore"]


def test_a_cancelled_rename_changes_nothing(qapp, setup, monkeypatch):
    monkeypatch.setattr(TagList, "_ask_rename", lambda self, name: None)
    setup.list.rename("beach")
    assert "beach" in setup.list.names()


def test_renaming_to_a_name_that_exists_asks_and_merges(qapp, setup, monkeypatch):
    asked = []
    monkeypatch.setattr(TagList, "_ask_rename", lambda self, name: "SUNSET")
    monkeypatch.setattr(TagList, "_confirm_merge", lambda self, a, b: (asked.append((a, b)), False)[1])
    setup.list.rename("beach")
    assert asked == [("beach", "sunset")] and "beach" in setup.list.names()  # refused: nothing changed
    monkeypatch.setattr(TagList, "_confirm_merge", lambda self, a, b: (asked.append((a, b)), True)[1])
    setup.list.rename("beach")
    settle(qapp, setup.tags)
    assert setup.list.names() == ["kayak camping", "sea kayak rescue practice", "sunset"]
    assert setup.list.count_text("sunset") == "3"
    assert sidecar.load_tags(setup.photos["c"]) == ["sunset"]  # the spelling of the tag that existed


def test_the_merge_question_names_both_tags(qapp, setup, monkeypatch):
    seen = []
    monkeypatch.setattr(TagList, "_confirm", lambda self, text, info, button: (seen.append((text, info, button)), False)[1])
    assert not setup.list._confirm_merge("beach", "sunset")
    assert seen[0][0] == "Merge “beach” into “sunset”?" and seen[0][2] == "Merge"


def test_changing_only_the_case_is_a_rename_not_a_merge(qapp, setup, monkeypatch):
    monkeypatch.setattr(TagList, "_ask_rename", lambda self, name: "Beach")
    monkeypatch.setattr(TagList, "_confirm_merge", lambda *a: pytest.fail("no merge question for a change of case"))
    setup.list.rename("beach")
    settle(qapp, setup.tags)
    assert "Beach" in setup.list.names()


def test_remove_a_tag_asks_first_and_says_how_many(qapp, setup, monkeypatch):
    asked = []
    monkeypatch.setattr(TagList, "_confirm_remove", lambda self, name, photos: (asked.append((name, photos)), False)[1])
    setup.list.remove("beach")
    assert asked == [("beach", 3)] and "beach" in setup.list.names()
    monkeypatch.setattr(TagList, "_confirm_remove", lambda self, name, photos: (asked.append((name, photos)), True)[1])
    setup.state.show_tag("beach")
    setup.list.remove("beach")
    settle(qapp, setup.tags)
    assert "beach" not in setup.list.names() and setup.state.shown_tags == ()
    assert sidecar.load_tags(setup.photos["c"]) == []
    assert setup.photos["c"].exists()  # the photo is not touched


def test_the_remove_question_wording(qapp, setup, monkeypatch):
    seen = []
    monkeypatch.setattr(TagList, "_confirm", lambda self, text, info, button: (seen.append((text, info)), False)[1])
    setup.list._confirm_remove("beach", 3)
    setup.list._confirm_remove("snow", 1)
    assert seen[0] == ("Remove the tag “beach” from 3 photos?", "The photos themselves are not touched.")
    assert seen[1][0] == "Remove the tag “snow” from 1 photo?"


def test_the_rename_dialog_refuses_an_empty_name(qapp, setup):
    dialog = setup.list.make_rename_dialog("beach")
    dialog.edit.setText("   ")
    assert dialog.problem_text() == "The name cannot be empty." and not dialog.ok_button.isEnabled()
    dialog.edit.setText("sea shore")
    assert dialog.problem_text() == "" and dialog.ok_button.isEnabled()
    dialog.deleteLater()


# ---- dropping photos on a row -----------------------------------------------------------------------
def photos_mime(paths):
    mime = QMimeData()
    mime.setData(PHOTOS_MIME, "\n".join(str(p) for p in paths).encode())
    return mime


def drag(widget, kind, pos, mime):
    if kind == "move":
        event = QDragMoveEvent(QPoint(*pos), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
                               Qt.KeyboardModifier.NoModifier)
    else:
        event = QDropEvent(QPointF(*pos), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
    event.setAccepted(False)
    (widget.dragMoveEvent if kind == "move" else widget.dropEvent)(event)
    return event


def row_pos(s, name):
    c = s.list.row_rect(name).center()
    return c.x(), c.y()


def test_dropping_photos_on_a_row_tags_them(qapp, setup):
    setup.window.folder_panel.set_tab(setup.window.folder_panel.tab_index("tags"))
    qapp.processEvents()
    rows = setup.list._list
    mime = photos_mime([setup.photos["d"], setup.photos["e"]])
    pos = row_pos(setup, "sunset")
    assert drag(rows, "move", pos, mime).isAccepted()
    assert rows.drop_path == "sunset"  # the row lights up
    assert drag(rows, "drop", pos, mime).isAccepted()
    assert rows.drop_path is None
    assert sidecar.load_tags(setup.photos["d"]) == ["kayak camping", "sunset"]
    assert sidecar.load_tags(setup.photos["e"]) == ["sunset"]
    assert setup.list.count_text("sunset") == "4"


def test_a_row_is_no_target_when_every_photo_has_the_tag(qapp, setup):
    rows = setup.list._list
    setup.window.folder_panel.set_tab(setup.window.folder_panel.tab_index("tags"))
    qapp.processEvents()
    both = photos_mime([setup.photos["a"], setup.photos["b"]])
    assert not drag(rows, "move", row_pos(setup, "sunset"), both).isAccepted()
    assert rows.drop_path is None
    assert not drag(rows, "drop", row_pos(setup, "sunset"), both).isAccepted()
    assert drag(rows, "move", row_pos(setup, "sea kayak rescue practice"), both).isAccepted()  # only a has it
    outside = QMimeData()
    outside.setText("/some/file.jpg")
    assert not drag(rows, "move", row_pos(setup, "beach"), outside).isAccepted()


# ---- the chips in the header ------------------------------------------------------------------------
def chips(s):
    return [chip.name for chip in s.content._chips]


def test_further_tags_are_chips_after_the_title(qapp, setup):
    state, content = setup.state, setup.content
    state.show_tag("beach")
    wait_until(qapp, lambda: not setup.catalog.loading)
    assert chips(setup) == [] and not content._chip_box.isVisibleTo(content)
    state.toggle_shown_tag("sunset")
    wait_until(qapp, lambda: not setup.catalog.loading and len(setup.catalog.photos) == 2)
    assert content._title.text() == "beach" and chips(setup) == ["sunset"]
    assert content._chips[0].label.text() == "+ sunset" and content._chip_box.isVisibleTo(content)
    state.toggle_shown_tag("sea kayak rescue practice")
    assert chips(setup) == ["sunset", "sea kayak rescue practice"]


def test_the_cross_on_a_chip_takes_that_tag_out(qapp, setup):
    state = setup.state
    state.show_tag("beach")
    state.toggle_shown_tag("sunset")
    setup.content._chips[0].remove_button.click()
    assert state.shown_tags == ("beach",)
    qapp.processEvents()
    assert chips(setup) == []


def test_chips_go_with_the_tags(qapp, setup):
    state = setup.state
    state.show_tag("beach")
    state.toggle_shown_tag("sunset")
    assert chips(setup) == ["sunset"]
    state.open_folder(setup.root / "two")
    qapp.processEvents()
    assert chips(setup) == [] and not setup.content._chip_box.isVisibleTo(setup.content)


def test_the_header_still_fits_when_narrow(qapp, setup):
    state, content = setup.state, setup.content
    state.show_tag("sea kayak rescue practice")
    state.toggle_shown_tag("kayak camping")
    state.toggle_shown_tag("sunset")
    for width in (1100, 1300):
        setup.window.resize(width, 800)
        qapp.processEvents()
        header = content._header
        left = [w for w in (content._title, *content._chips) if w.isVisibleTo(content)]
        assert all(w.width() > 0 for w in left)
        assert header.layout().minimumSize().width() <= header.width()
        assert content._chips[0].width() >= 70 or content._chips[0].width() == content._chips[0].minimumSizeHint().width()


# ---- the suggestions under the search field --------------------------------------------------------
def type_in_search(s, text):
    field = s.top._search
    s.window.activateWindow()
    field.setFocus()
    wait_until(s.qapp, lambda: field.hasFocus(), 5)
    field.setText(text)
    s.qapp.processEvents()
    return field


def test_typing_lists_the_tags_that_match_with_their_counts(qapp, setup):
    type_in_search(setup, "ka")
    popup = setup.top.suggest
    assert setup.top.suggestions_open()
    assert popup.rows == [("kayak camping", 1), ("sea kayak rescue practice", 1)]  # starts with first
    assert popup.current == -1 and popup.footer == "Enter: file names with “ka” in one, as now"


def test_matches_start_first_then_most_used_and_are_at_most_six(qapp, setup):
    for i in range(8):
        setup.tags.add([setup.photos["e"]], f"x{i}")
    setup.tags.add([setup.photos["e"], setup.photos["d"]], "boxed x")
    settle(qapp, setup.tags)
    type_in_search(setup, "x")
    rows = setup.top.suggest.rows
    assert len(rows) == 6 and rows[0][0] == "x0" and "boxed x" not in [n for n, _c in rows[:1]]
    type_in_search(setup, "ach")
    assert setup.top.suggest.names() == ["beach"]


def test_no_popup_without_a_match_or_text_or_focus(qapp, setup):
    type_in_search(setup, "zzz")
    assert not setup.top.suggestions_open()
    type_in_search(setup, "")
    assert not setup.top.suggestions_open()
    setup.top._search.clearFocus()
    setup.top._search.setText("kay")
    qapp.processEvents()
    assert not setup.top.suggestions_open()


def test_the_footer_says_these_photos_for_a_tag_or_a_person(qapp, setup):
    setup.state.show_tag("beach")
    type_in_search(setup, "ka")
    assert setup.top.suggest.footer == "Enter: file names with “ka” in these photos, as now"


def test_the_file_name_search_keeps_working_while_typing(qapp, setup):
    type_in_search(setup, "a.j")
    assert setup.state.search == "a.j"
    wait_until(qapp, lambda: not setup.catalog.loading and [p.name for p in setup.catalog.photos] == ["a.jpg"])


def test_plain_enter_leaves_the_search_alone(qapp, setup):
    field = type_in_search(setup, "ka")
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert setup.state.shown_tags == () and setup.state.search == "ka" and field.text() == "ka"
    assert not setup.top.suggestions_open()


def test_down_then_enter_opens_the_tag_and_clears_the_search(qapp, setup):
    field = type_in_search(setup, "ka")
    QTest.keyClick(field, Qt.Key.Key_Down)
    assert setup.top.suggest.current == 0
    QTest.keyClick(field, Qt.Key.Key_Down)
    QTest.keyClick(field, Qt.Key.Key_Down)  # stays on the last
    assert setup.top.suggest.current == 1
    QTest.keyClick(field, Qt.Key.Key_Up)
    QTest.keyClick(field, Qt.Key.Key_Up)
    assert setup.top.suggest.current == -1  # back out of the list
    QTest.keyClick(field, Qt.Key.Key_Down)
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert setup.state.shown_tags == ("kayak camping",)
    assert field.text() == "" and setup.state.search == "" and not setup.top.suggestions_open()


def test_a_click_on_a_row_opens_that_tag(qapp, setup):
    type_in_search(setup, "su")
    popup = setup.top.suggest
    click(popup, popup.row_center(0))
    assert setup.state.shown_tags == ("sunset",) and setup.top._search.text() == ""
    assert not setup.top.suggestions_open()


def test_escape_and_losing_the_focus_close_the_popup(qapp, setup):
    field = type_in_search(setup, "ka")
    QTest.keyClick(field, Qt.Key.Key_Escape)
    assert not setup.top.suggestions_open() and field.text() == "ka"
    type_in_search(setup, "kay")
    assert setup.top.suggestions_open()
    field.clearFocus()
    qapp.processEvents()
    assert not setup.top.suggestions_open()


def test_the_popup_never_takes_the_focus(qapp, setup):
    field = type_in_search(setup, "ka")
    assert field.hasFocus() and setup.top.suggest.focusPolicy() == Qt.FocusPolicy.NoFocus
    click(setup.top.suggest, QPoint(5, 5))  # a click on its heading
    assert field.hasFocus() and setup.top.suggestions_open()


def test_a_top_bar_without_tags_offers_nothing(qapp, state):
    from fotothiki.ui.top_bar import TopBar

    bar = TopBar(state)
    bar.show()
    bar._search.setFocus()
    bar._search.setText("ka")
    assert not bar.suggestions_open() and bar.suggest is None


def test_the_popup_is_painted(qapp, setup):
    type_in_search(setup, "ka")
    image = setup.top.suggest.grab().toImage()
    assert image.width() > 100 and image.height() > 60
    assert QApplication.focusWidget() is setup.top._search
