"""The Keyboard shortcuts dialog, its rail button, and the grid claims its list makes."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.ui.help_dialog import OR, PLUS, HelpDialog, Shade, shortcut_groups
from fotothiki.ui.main_window import MainWindow


def groups(mod: str):
    left = (
        ("Everywhere", (
            (("F1",), "Show this list"),
            ((mod, PLUS, "Shift", PLUS, "E"), "Export the open photo, the selection or the folder"),
            ((mod, PLUS, "C"), "Copy the six sliders of the open or selected photo"),
            ((mod, PLUS, "X"), "Cut the selected or open photos (to move them)"),
            ((mod, PLUS, "V"), "Paste cut photos or a folder into the open folder, otherwise edit settings"),
            (("F2",), "Rename the photo"),
            (("F",), "Full view: the photo alone in the window (from the grid too)"),
            (("T",), "Tag the selected photos, or the open photo"),
            (("Shift", PLUS, "T"), "Put the same tags as last time on them"),
        )),
        ("Grid", (
            (("←", "↑", "→", "↓"), "Move to another photo"),
            (("Shift", PLUS, "arrows"), "Select several photos"),
            ((mod, PLUS, "A"), "Select all photos"),
            (("Enter",), "Open the photo, like a double-click"),
            (("Delete", OR, "Backspace"), "Move the photo or photos to the Trash"),
        )),
        ("Photo", (
            (("←", "→"), "Previous / next photo"),
            (("Esc", OR, "G"), "Back to the grid"),
            (("Click",), "Switch between Fit and the last zoom"),
            (("Drag",), "Move the picture when zoomed in"),
            (("\\",), "Hold to see the photo before edits"),
        )),
        ("People tool", (
            (("Click",), "Name the face in the frame"),
            (("Enter", OR, "Esc"), "Close the tool; the names are kept"),
        )),
    )
    right = (
        ("Sliders", (
            (("Double-click",), "Put the slider back"),
            (("←", "→"), "One step, after clicking an Edit slider"),
            (("Shift", PLUS, "←", "→"), "Ten steps, like Page Down / Up"),
        )),
        ("Crop tool", (
            (("Enter", OR, "Esc"), "Close the tool; the crop is kept"),
        )),
        ("Remove tool", (
            (("[", "]"), "Smaller / larger brush and selected spot"),
            (("Delete", OR, "Backspace"), "Delete the selected spot"),
            (("Space", PLUS, "Drag"), "Move the picture when zoomed in"),
            (("Wheel", OR, "two fingers"), "Move the picture when zoomed in"),
            (("Enter", OR, "Esc"), "Close the tool; the spots are kept"),
        )),
        ("Zoom", (
            ((mod, PLUS, "＋"), "Zoom in, one step"),
            ((mod, PLUS, "−"), "Zoom out, one step"),
            ((mod, PLUS, "0"), "Fit the photo in the window"),
            ((mod, PLUS, "Wheel"), "Zoom around the pointer (or pinch)"),
        )),
        ("Find duplicates", (
            (("Double-click", OR, "Enter"), "Look at a pair side by side"),
            (("1", OR, "2"), "Keep only the left / right photo"),
            (("B",), "Keep both"),
            (("←", "→"), "Previous / next pair"),
            (("Esc",), "Back to the list"),
        )),
    )
    return left, right


def flat(columns):
    return [(title, keys, text) for column in columns for title, rows in column for keys, text in rows]


def test_groups_are_exactly_the_list():
    assert shortcut_groups(mac=False) == groups("Ctrl")


def test_mac_only_swaps_the_modifier():
    win, mac = flat(shortcut_groups(mac=False)), flat(shortcut_groups(mac=True))
    assert len(win) == len(mac)
    swapped = 0
    for (t1, k1, d1), (t2, k2, d2) in zip(win, mac):
        assert (t1, d1) == (t2, d2)
        assert tuple("⌘" if k == "Ctrl" else k for k in k1) == k2
        swapped += k1 != k2
    assert swapped == 9
    assert not any("Ctrl" in keys for _, keys, _ in flat(shortcut_groups(mac=True)))


def test_rows_match_and_nothing_is_clipped(qapp):
    dialog = HelpDialog(mac=False)
    assert dialog.rows == flat(shortcut_groups(mac=False))
    dialog.show()
    qapp.processEvents()
    labels = dialog.descriptions()
    assert len(labels) == len(dialog.rows)
    for label in labels:
        assert label.height() >= label.heightForWidth(label.width()), label.text()
        needed = label.fontMetrics().boundingRect(0, 0, label.width(), 10_000, Qt.TextFlag.TextWordWrap, label.text())
        assert label.height() >= needed.height()
    dialog.close()


def test_esc_f1_and_close_button_close_it(qapp):
    for close in (lambda d: QTest.keyClick(d, Qt.Key.Key_Escape),
                  lambda d: QTest.keyClick(d, Qt.Key.Key_F1),
                  lambda d: d.close_button.click()):
        dialog = HelpDialog()
        dialog.show()
        assert dialog.isVisible()
        close(dialog)
        assert not dialog.isVisible()


@pytest.fixture
def window(qapp, state):
    win = MainWindow(state)
    win.resize(1300, 800)
    win.show()
    qapp.processEvents()
    yield win
    win.shutdown()


def test_help_button_is_at_the_bottom_of_the_left_rail(window):
    rail = window.left_rail
    help_button, backup = rail.button("help"), rail.button("backup")
    assert not help_button.isCheckable()
    assert help_button.y() > backup.y() + backup.height()
    assert rail.height() - (help_button.y() + help_button.height()) < 24


def _stub_exec(monkeypatch, window, seen):
    def fake_exec(self):
        seen.append(len(window.findChildren(Shade)))
        return 0
    monkeypatch.setattr(HelpDialog, "exec", fake_exec)


def test_button_opens_the_dialog_and_the_shade_goes_away(qapp, window, monkeypatch):
    seen = []
    _stub_exec(monkeypatch, window, seen)
    window.left_rail.button("help").click()
    assert seen == [1]
    qapp.processEvents()
    assert [s for s in window.findChildren(Shade) if s.isVisible()] == []
    assert window._help_dialog is None


def test_f1_opens_the_dialog(qapp, window, monkeypatch):
    seen = []
    _stub_exec(monkeypatch, window, seen)
    QTest.keyClick(window, Qt.Key.Key_F1)
    assert seen == [1]
    assert [s for s in window.findChildren(Shade) if s.isVisible()] == []


def test_dialog_is_centred_over_the_window(qapp, window):
    dialog = window.make_help_dialog()
    window._centre_over_window(dialog)
    offset = dialog.geometry().center() - window.mapToGlobal(window.rect().center())
    assert abs(offset.x()) <= 1 and abs(offset.y()) <= 1
    dialog.deleteLater()


# ---- the two claims the list makes about the grid -----------------------------------------------
def make_jpegs(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        Image.new("RGB", (60, 40), (40 * i, 80, 120)).save(folder / f"IMG_{i}.jpg")


@pytest.fixture
def grid_window(qapp, state, tmp_path):
    folder = tmp_path / "photos"
    make_jpegs(folder)
    win = MainWindow(state)
    win.resize(1300, 800)
    win.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not win.content.catalog.loading and win.content.grid.model().rowCount() == 3)
    state.set_sort(key="name", descending=False)
    yield win
    win.shutdown()


def click_first(qapp, grid):
    wait_until(qapp, lambda: grid.visualRect(grid.model().index(0, 0)).isValid()
               and not grid.visualRect(grid.model().index(0, 0)).isEmpty())
    rect = grid.visualRect(grid.model().index(0, 0))
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    qapp.processEvents()


def test_ctrl_a_selects_all_photos(qapp, grid_window):
    grid = grid_window.content.grid
    click_first(qapp, grid)
    assert len(grid.selectionModel().selectedIndexes()) == 1
    QTest.keyClick(grid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert len(grid.selectionModel().selectedIndexes()) == 3


def test_shift_right_extends_the_selection(qapp, grid_window):
    grid = grid_window.content.grid
    click_first(qapp, grid)
    QTest.keyClick(grid, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert len(grid.selectionModel().selectedIndexes()) == 2


def test_the_version_is_shown_and_matches_the_package(qapp):
    import tomllib
    from pathlib import Path

    from fotothiki import __version__
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == __version__
    from PySide6.QtGui import QTextDocument

    from fotothiki import COPYRIGHT_URL
    dialog = HelpDialog(mac=False)
    html = dialog.version_label.text()
    document = QTextDocument()
    document.setHtml(html)
    text = document.toPlainText()  # what is shown: "Guru-host" is a link since b298f47
    assert __version__ in text and "Fotothiki" in text and "GPL-3.0-or-later" in text
    assert "© 2026 Stylianos Asmargianakis, Guru-host" in text
    assert f'href="{COPYRIGHT_URL}"' in html and dialog.version_label.openExternalLinks()


def test_the_window_title_names_the_version(window):
    from fotothiki import __version__
    assert window.windowTitle().endswith(__version__)
