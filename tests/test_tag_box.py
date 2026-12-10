"""Tagging by hand: the tag box, T and Shift+T, the grid's mark and menu, and the bar with its Undo."""

from __future__ import annotations

from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core import sidecar
from fotothiki.ui.main_window import MainWindow
from test_tag_manager import settle

NAMES = [f"IMG_{i}.jpg" for i in range(5)]


def make_window(qapp, state, tmp_path):
    root = tmp_path / "lib"
    folder = root / "photos"
    folder.mkdir(parents=True)
    for i, name in enumerate(NAMES):
        Image.new("RGB", (80, 60), (40 + i * 20, 90, 120)).save(folder / name)
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.add_root(root)
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 5)
    state.set_sort(key="name", descending=False)
    settle(qapp, window.tags)
    window.content.grid.setFocus()
    return window, [folder / n for n in NAMES]


def open_box(window, paths):
    window.content.grid.select_paths(paths)
    box = window.tag_actions.open_box(paths)
    assert box is not None
    return box


def enter(box):
    QTest.keyClick(box.field, Qt.Key.Key_Return)


def bar_text(window):
    bar = window.content.tag_bar
    return bar.text() if not bar.isHidden() else ""


# ---- the box --------------------------------------------------------------------------------------------
def test_suggestions_start_with_the_text_then_by_count_and_end_with_the_new_row(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    tags = window.tags
    tags.add([p[0], p[1], p[2]], "kayak camping")
    tags.add([p[0]], "kayak day trip")
    tags.add([p[3]], "sea kayak rescue practice")
    tags.add([p[3], p[4]], "sea kayak day")
    tags.add([p[4]], "beach")
    box = open_box(window, [p[0], p[1]])
    box.type("kay")
    assert box.choices() == ["kayak camping", "kayak day trip", "sea kayak day", "sea kayak rescue practice",
                             "＋ New tag “kay”"]
    assert box.counts()[:4] == [3, 1, 2, 1]
    assert box.current == 0
    box.type("Kayak CAMPING")  # the same tag as typed in other letters: no New row
    assert box.choices() == ["kayak camping"]
    box.type("  new   one ")
    assert box.choices() == ["＋ New tag “new one”"]
    box.type("   ")
    assert "New" not in " ".join(box.choices())
    box.close()


def test_at_most_six_existing_tags_are_listed(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    for i in range(9):
        window.tags.add([p[3]], f"tag {i}")
    box = open_box(window, [p[0]])
    box.type("tag")
    assert len(box.choices()) == 7 and box.choices()[-1] == "＋ New tag “tag”"
    box.close()


def test_empty_field_lists_used_lately_without_the_tags_all_photos_have(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[3]], "old")
    window.tags.add([p[3]], "sunset")
    window.tags.add([p[0], p[1]], "kayak")  # the last one used
    box = open_box(window, [p[0], p[1]])
    assert box.choices() == ["sunset", "old"]  # "kayak" is on both photos already
    assert not box._lately.isHidden()
    box.type("x")
    assert box._lately.isHidden()
    box.close()


def test_enter_adds_to_all_photos_clears_the_field_and_the_box_stays_open(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[3]], "sunset")
    box = open_box(window, [p[0], p[1], p[2]])
    box.type("sun")
    enter(box)
    assert box.isVisible() and box.field.text() == ""
    assert all(window.tags.photo_tags(x) == ["sunset"] for x in p[:3])
    assert sidecar.load_tags(p[1]) == ["sunset"]
    assert bar_text(window) == "Tagged 3 photos “sunset”"
    box.type("kayak camping")
    assert box.choices() == ["＋ New tag “kayak camping”"]
    enter(box)
    assert window.tags.photo_tags(p[0]) == ["sunset", "kayak camping"]
    assert bar_text(window) == "Tagged 3 photos “kayak camping”"
    assert sorted(box.chips()) == [("kayak camping", False), ("sunset", False)]
    box.close()
    assert window.tag_actions.box is None


def test_arrows_choose_and_a_click_applies_that_row(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[3]], "kayak camping")
    window.tags.add([p[3], p[4]], "kayak day")
    box = open_box(window, [p[0]])
    box.type("kay")
    QTest.keyClick(box.field, Qt.Key.Key_Down)
    assert box.current == 1
    QTest.keyClick(box.field, Qt.Key.Key_Down)
    QTest.keyClick(box.field, Qt.Key.Key_Down)
    QTest.keyClick(box.field, Qt.Key.Key_Down)
    assert box.current == 2  # the New row is last
    QTest.keyClick(box.field, Qt.Key.Key_Up)
    enter(box)
    assert window.tags.photo_tags(p[0]) == ["kayak camping"]  # "kayak day" has more photos, so it is first
    box.type("kay")
    assert box.choices()[:2] == ["kayak camping", "kayak day"]  # two photos each now: A to Z
    QTest.mouseClick(box._rows[1], Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
    assert window.tags.photo_tags(p[0]) == ["kayak camping", "kayak day"]
    box.close()


def test_enter_on_an_empty_field_closes_without_tagging_and_escape_closes(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[3]], "sunset")
    box = open_box(window, [p[0]])
    assert box.choices() == ["sunset"]
    enter(box)
    assert window.tags.photo_tags(p[0]) == [] and window.tag_actions.box is None
    box = open_box(window, [p[0]])
    QTest.keyClick(box.field, Qt.Key.Key_Down)
    enter(box)  # a row was chosen on purpose
    assert window.tags.photo_tags(p[0]) == ["sunset"]
    QTest.keyClick(box.field, Qt.Key.Key_Escape)
    assert window.tag_actions.box is None


def test_chips_show_tags_on_all_photos_solid_and_on_some_dashed_with_the_count(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[0], p[1], p[2]], "kayak camping")
    window.tags.add([p[0]], "sunset")
    box = open_box(window, [p[0], p[1], p[2]])
    assert box.chips() == [("kayak camping", False), ("sunset", True)]
    assert box.chip_labels() == ["kayak camping", "sunset · 1 of 3"]
    # the cross takes a tag off all the photos
    chip = box._chips.chips[0]
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=QPoint(chip.width() - 12, chip.height() // 2))
    assert all(window.tags.photo_tags(x) in ([], ["sunset"]) for x in p[:3])
    assert [t for t, _n in window.tags.selection_tags(p[:3])] == ["sunset"]
    assert bar_text(window) == "Removed “kayak camping” from 3 photos"
    # a click on a dashed chip's text puts it on all of them
    chip = box._chips.chips[0]
    assert chip.partial
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=QPoint(10, chip.height() // 2))
    assert [window.tags.photo_tags(x) for x in p[:3]] == [["sunset"]] * 3
    assert bar_text(window) == "Tagged 2 photos “sunset”"
    assert box.chips() == [("sunset", False)]
    box.close()


def test_the_box_for_one_photo_and_its_heading(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    assert open_box(window, [p[0]]).heading.text() == "Tag 1 photo"
    window.tag_actions.box.close()
    assert open_box(window, p[:3]).heading.text() == "Tag 3 photos"
    window.tag_actions.box.close()


def test_the_box_stays_inside_the_window(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.content.grid.select_paths([p[0]])
    top_left = window.mapToGlobal(QPoint(0, 0))
    for anchor in (QPoint(top_left.x() + window.width() + 500, top_left.y() + window.height() + 500),
                   QPoint(top_left.x() - 300, top_left.y() - 300)):
        box = window.tag_actions.open_box([p[0]], (anchor, "tl"))
        frame = box.frameGeometry()
        assert window.frameGeometry().contains(frame) or window.geometry().contains(frame)
        box.close()


# ---- keys -------------------------------------------------------------------------------------------------
def test_t_opens_the_box_for_the_selection_and_does_nothing_without_one(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    grid.select_paths([])
    QTest.keyClick(grid, Qt.Key.Key_T)
    assert window.tag_actions.box is None
    grid.select_paths([p[1], p[2]])
    QTest.keyClick(grid, Qt.Key.Key_T)
    box = window.tag_actions.box
    assert box is not None and box.heading.text() == "Tag 2 photos" and box.paths == [p[1], p[2]]
    assert box.field.hasFocus() or box.field.isVisible()
    box.close()


def test_shift_t_puts_the_tags_of_the_last_box_on_the_selection(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    grid.select_paths([p[1]])
    QTest.keyClick(grid, Qt.Key.Key_T, Qt.KeyboardModifier.ShiftModifier)
    assert window.tags.photo_tags(p[1]) == [] and bar_text(window) == ""  # no last tags yet: nothing happens
    box = open_box(window, [p[0]])
    for name in ("a", "b"):
        box.type(name)
        enter(box)
    box.close()
    grid.select_paths([p[1], p[2]])
    QTest.keyClick(grid, Qt.Key.Key_T, Qt.KeyboardModifier.ShiftModifier)
    assert window.tag_actions.box is None
    assert window.tags.photo_tags(p[1]) == ["a", "b"] and window.tags.photo_tags(p[2]) == ["a", "b"]
    assert bar_text(window) == "Tagged 2 photos “a”, “b”"
    # one of them already has "a": only "b" is new there, the bar tells what changed
    window.tags.remove([p[3]], "a")
    window.tags.add([p[3]], "a")
    grid.select_paths([p[3]])
    QTest.keyClick(grid, Qt.Key.Key_T, Qt.KeyboardModifier.ShiftModifier)
    assert bar_text(window) == "Tagged 1 photo “b”"


def test_t_and_shift_t_in_the_single_view(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    state.open_photo(p[2])
    view = window.content.photo_view
    QTest.keyClick(view, Qt.Key.Key_T)
    box = window.tag_actions.box
    assert box is not None and box.paths == [p[2]] and box.heading.text() == "Tag 1 photo"
    box.type("sunset")
    enter(box)
    box.close()
    assert window.tags.photo_tags(p[2]) == ["sunset"]
    state.open_photo(p[4])
    QTest.keyClick(view, Qt.Key.Key_T, Qt.KeyboardModifier.ShiftModifier)
    assert window.tags.photo_tags(p[4]) == ["sunset"]
    # the box opens at the bottom left of the photo area
    box = window.tag_actions.open_box([p[4]], window.content.photo_view.tag_box_anchor())
    corner = view.mapFromGlobal(box.pos())
    assert corner.x() < view.width() // 3 and corner.y() + box.height() <= view.height()
    box.close()


def test_t_is_left_alone_while_a_tool_is_open_or_a_text_field_has_the_focus(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    state.open_photo(p[0])
    state.set_crop_mode(True)
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_T)
    assert window.tag_actions.box is None
    state.set_crop_mode(False)
    state.set_remove_mode(True)
    QTest.keyClick(window.content.photo_view, Qt.Key.Key_T)
    assert window.tag_actions.box is None
    state.set_remove_mode(False)
    state.show_grid()
    window.content.grid.select_paths([p[0]])
    window.top_bar._search.setFocus()
    qapp.processEvents()
    window.tag_actions.open_for_shown()  # the search field has the focus: its keys are its own
    assert window.tag_actions.box is None
    window.content.grid.setFocus()
    window.tag_actions.open_for_shown()
    assert window.tag_actions.box is not None
    window.tag_actions.box.close()


# ---- the grid: mark and menu ---------------------------------------------------------------------------
def test_a_tagged_photo_has_a_mark_with_the_number_of_tags_and_a_tooltip_list(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[1]], "a")
    window.tags.add([p[1]], "b")
    window.tags.add([p[2]], "a")
    grid = window.content.grid
    delegate = grid._delegate
    cell = grid.visualRect(grid.model().index(1)).adjusted(0, 0, -2, -2)
    assert delegate.tag_mark_rect(cell, p[0]) is None
    assert delegate.tag_mark_rect(cell, p[1]) is not None
    two, one = delegate.tag_mark_rect(cell, p[1]), delegate.tag_mark_rect(cell, p[2])
    assert two.width() >= one.width()
    # inside the cell, at the top right, below the file name row
    assert cell.contains(two) and two.top() >= cell.top() + 20
    assert two.right() <= cell.right()
    assert window.tags.photo_tags(p[1]) == ["a", "b"]
    # no mark on a guessed photo of a person: the ✓ and ✕ are there
    delegate.is_guess = lambda path: True
    assert delegate.tag_mark_rect(cell, p[1]) is None


def test_the_cell_repaints_when_tags_change(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    wait_until(qapp, grid.visible_thumbnails_ready)
    before = grid.viewport().grab().toImage()
    window.tags.add([p[0]], "x")
    qapp.processEvents()
    assert grid.viewport().grab().toImage() != before


def actions_of(grid, row):
    return [(a.objectName(), a.text()) for a in grid.build_context_menu(grid.model().index(row)).actions()
            if a.objectName()]


def test_menu_has_tags_after_share_and_remove_tag_only_in_a_tags_view(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[0], p[1]], "kayak camping")
    grid = window.content.grid
    grid.select_paths([p[0], p[1]])
    items = actions_of(grid, 0)
    ids = [i for i, _t in items]
    assert ids.index("share") + 1 == ids.index("tags") < ids.index("reveal")
    assert dict(items)["tags"] == "Tags…\tT"
    assert "remove_tag" not in ids
    state.show_tag("kayak camping")
    wait_until(qapp, lambda: not window.content.catalog.loading and grid.model().rowCount() == 2)
    grid.select_paths([p[0], p[1]])
    items = actions_of(grid, 0)
    assert ("remove_tag", "Remove tag “kayak camping”") in items
    menu = grid.build_context_menu(grid.model().index(0))
    next(a for a in menu.actions() if a.objectName() == "remove_tag").trigger()
    assert window.tags.photo_tags(p[0]) == [] and window.tags.photo_tags(p[1]) == []
    assert bar_text(window) == "Removed “kayak camping” from 2 photos"


def test_menu_tags_opens_the_box_and_the_filmstrip_menu_has_it_too(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    grid = window.content.grid
    grid.select_paths([p[1], p[2]])
    menu = grid.build_context_menu(grid.model().index(1))
    next(a for a in menu.actions() if a.objectName() == "tags").trigger()
    assert window.tag_actions.box is not None and window.tag_actions.box.paths == [p[1], p[2]]
    window.tag_actions.box.close()
    strip = window.content.filmstrip
    action = next(a for a in strip.build_context_menu(strip.model().index(3)).actions() if a.objectName() == "tags")
    action.trigger()
    assert window.tag_actions.box is not None and window.tag_actions.box.paths == [p[3]]
    window.tag_actions.box.close()


# ---- the bar ---------------------------------------------------------------------------------------------
def test_the_bar_tells_what_changed_and_undo_reverses_exactly_those_photos(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tags.add([p[0]], "kayak camping")  # already there: it is not "changed" and Undo must keep it
    actions = window.tag_actions
    assert actions.add([p[0], p[1], p[2]], "Kayak Camping") == [p[1], p[2]]
    bar = window.content.tag_bar
    assert not bar.isHidden() and bar_text(window) == "Tagged 2 photos “kayak camping”"
    bar.undo_button.click()
    assert bar.isHidden()
    assert window.tags.photo_tags(p[0]) == ["kayak camping"]
    assert window.tags.photo_tags(p[1]) == [] and window.tags.photo_tags(p[2]) == []
    # a removal is undone by putting the tag back where it was taken from
    actions.remove([p[0], p[3]], "kayak camping")
    assert bar_text(window) == "Removed “kayak camping” from 1 photo"
    bar.undo_button.click()
    assert window.tags.photo_tags(p[0]) == ["kayak camping"]
    assert bar.isHidden()


def test_nothing_changed_shows_no_bar_and_a_newer_action_replaces_the_text(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    actions = window.tag_actions
    assert actions.remove([p[0]], "nothing") == [] and bar_text(window) == ""
    actions.add([p[0]], "a")
    assert actions.add([p[0]], "a") == [] and bar_text(window) == "Tagged 1 photo “a”"
    actions.add([p[1], p[2]], "b")
    assert bar_text(window) == "Tagged 2 photos “b”"
    window.content.tag_bar.close_button.click()
    assert window.content.tag_bar.isHidden() and not actions.can_undo
    assert window.tags.photo_tags(p[1]) == ["b"]  # closing the bar keeps the tags


def test_the_bar_goes_when_the_folder_or_the_shown_tags_change(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    actions = window.tag_actions
    actions.add([p[0]], "a")
    assert bar_text(window)
    state.show_tag("a")
    assert bar_text(window) == ""
    actions.add([p[0]], "b")
    assert bar_text(window)
    state.close_tags()
    assert bar_text(window) == ""
    actions.add([p[0]], "c")
    assert bar_text(window)
    state.open_folder(p[0].parent.parent)
    assert bar_text(window) == ""


def test_the_bar_floats_above_the_other_bars(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.mover.cut([p[3]])
    window.tag_actions.add([p[0]], "a")
    content = window.content
    qapp.processEvents()
    assert content.tag_bar.geometry().bottom() < content.move_bar.geometry().top()
    assert content.tag_bar.geometry().bottom() < content.height()


def test_the_mark_and_tags_survive_in_the_sidecar(qapp, state, tmp_path):
    window, p = make_window(qapp, state, tmp_path)
    window.tag_actions.add([p[0]], "kayak camping")
    assert sidecar.load_tags(Path(p[0])) == ["kayak camping"]
