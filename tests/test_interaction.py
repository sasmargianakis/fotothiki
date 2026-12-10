from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QTreeView

from fotothiki.ui.main_window import MainWindow
from fotothiki.ui.widgets import ThinSlider, ToggleSwitch

LEFT = Qt.MouseButton.LeftButton


def test_chevron_expands_without_navigating_then_row_click_navigates(qapp, state, tmp_path):
    root = tmp_path / "root"
    (root / "a" / "deep").mkdir(parents=True)
    window = MainWindow(state)
    window.show()
    state.add_root(root)
    qapp.processEvents()

    tree = window.folder_panel.findChild(QTreeView)
    top = tree.model().index(0, 0)
    row = tree.visualRect(top)

    QTest.mouseClick(tree.viewport(), LEFT, pos=QPoint(row.left() + 22, row.center().y()))
    assert tree.isExpanded(top)
    assert state.folder is None
    assert tree.model().rowCount(top) == 1  # "a", loaded lazily on expand

    child = tree.model().index(0, 0, top)
    QTest.mouseClick(tree.viewport(), LEFT, pos=tree.visualRect(child).center())
    assert state.folder == root / "a"


def test_thin_slider_click_drag_and_reset(qapp):
    slider = ThinSlider(0, 100, 50, default=50)
    slider.resize(slider.sizeHint())
    slider.show()
    seen = []
    slider.valueChanged.connect(seen.append)

    QTest.mouseClick(slider, LEFT, pos=QPoint(slider.width() - 2, slider.height() // 2))
    assert slider.value() == 100

    QTest.mousePress(slider, LEFT, pos=QPoint(slider.width() - 2, slider.height() // 2))
    QTest.mouseMove(slider, QPoint(1, slider.height() // 2))
    QTest.mouseRelease(slider, LEFT, pos=QPoint(1, slider.height() // 2))
    assert slider.value() == 0

    QTest.mouseDClick(slider, LEFT, pos=QPoint(10, slider.height() // 2))
    assert slider.value() == 50
    assert seen[-1] == 50


def test_include_subfolders_switch_is_bound_both_ways(qapp, state):
    window = MainWindow(state)
    window.show()
    switch = window.content.breadcrumb.findChild(ToggleSwitch)

    QTest.mouseClick(switch, LEFT)
    assert state.include_subfolders is True

    state.set_include_subfolders(False)
    assert switch.isChecked() is False
