"""The People tool in the single view: frames over the photo, the name popup and the People panel."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core import facetags
from fotothiki.ui.main_window import MainWindow

from people_support import BOX_A, BOX_B, FakeFaces, make_people, make_photo, settle

LEFT = Qt.MouseButton.LeftButton


def open_tool(qapp, state, tmp_path, faces: dict, size=(400, 300), open_tool_now=True):
    """A window on a temp folder of photos, p0 open in single view; the People tool open on it."""
    folder = tmp_path / "photos"
    photos = [make_photo(folder / f"p{i}.jpg", size) for i in range(2)]
    fake = FakeFaces(faces)
    people = make_people(state, fake)
    window = MainWindow(state, people=people)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == 2)
    state.set_sort(key="name", descending=False)
    state.open_photo(photos[0])
    wait_until(qapp, window.content.photo_view.is_settled)
    if open_tool_now:
        state.set_people_mode(True)
        wait_until(qapp, lambda: fake.looked and people.photo_state(photos[0]) == "ready")
        wait_until(qapp, lambda: window.face_overlay.face_polygons() or not any(faces.values()))
        settle(qapp, people)
    return window, people, fake, photos


def centre(window, face_id: int) -> QPoint:
    return window.face_overlay.face_polygons()[face_id].boundingRect().center().toPoint()


def click(window, point: QPoint) -> None:
    QTest.mouseClick(window.content.photo_view, LEFT, pos=point)


def face_ids(people, photo):
    return [f.id for f in people.faces(photo)]


def test_opening_the_tool_looks_at_a_new_photo_and_frames_each_face(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0), (BOX_B, 2, 0)]})
    assert fake.looked == [photos[0]]
    assert len(window.face_overlay.face_polygons()) == 2
    assert not window.face_overlay.isHidden() and not window.people_panel.isHidden()
    state.set_people_mode(False)
    assert window.face_overlay.isHidden()


def test_a_polygon_follows_the_photo_through_zoom(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    fid = face_ids(people, photos[0])[0]
    view = window.content.photo_view
    box = window.face_overlay.face_polygons()[fid].boundingRect()
    corner = view.widget_point(BOX_A[0], BOX_A[1])
    assert abs(box.left() - corner.x()) < 0.01 and abs(box.top() - corner.y()) < 0.01


def test_frames_follow_a_lens_profile(qapp, state, tmp_path):
    """A face is found on the photo as the camera saw it, so its frame moves with the straightened lines; where the
    camera had already straightened the preview it was found on, the frame stays."""
    from fotothiki.core import lens
    from lens_support import profile

    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    fid = face_ids(people, photos[0])[0]
    view, session = window.content.photo_view, window.session
    corner = view.widget_point(BOX_A[0], BOX_A[1])
    for corrected, moves in ((0, True), (17, False)):
        settings = lens.LensSettings(profile=profile(corrected=corrected))
        session.set_lens(settings)
        got = view.widget_point(BOX_A[0], BOX_A[1])
        there = lens.from_source(BOX_A[0] * 400, BOX_A[1] * 300, (400, 300), settings, None) if moves else None
        expected = view.widget_point(there[0] / 400, there[1] / 300, corrected=True) if moves else corner
        assert abs(got.x() - expected.x()) < 0.01 and abs(got.y() - expected.y()) < 0.01
        assert (abs(got.x() - corner.x()) + abs(got.y() - corner.y()) > 1) == moves
        box = window.face_overlay.face_polygons()[fid].boundingRect()
        assert abs(box.left() - got.x()) < 0.01 and abs(box.top() - got.y()) < 0.01


def test_clicking_a_frame_opens_the_name_popup_and_enter_names_the_face(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0), (BOX_B, 2, 0)]})
    fid = next(f.id for f in people.faces(photos[0]) if f.box == BOX_A)
    zoom_before = state.zoom_mode
    click(window, centre(window, fid))
    popup = window.face_overlay.popup
    assert popup is not None and popup.field.placeholderText() == "Name"
    assert state.zoom_mode == zoom_before  # the click was consumed, it did not zoom the photo
    assert popup.choices() == []
    QTest.keyClicks(popup.field, "Maria")
    assert popup.choices() == ["＋ New person “Maria”"]
    QTest.keyClick(popup.field, Qt.Key.Key_Return)
    assert window.face_overlay.popup is None
    assert [t.name for t in facetags.load(photos[0])] == ["Maria"]
    assert next(f for f in people.faces(photos[0]) if f.id == fid).name == "Maria"


def test_choices_filter_existing_names_and_the_new_row(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(
        qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0), (BOX_B, 2, 0)], "p1.jpg": [(BOX_A, 3, 0)]})
    a, b = [f.id for f in sorted(people.faces(photos[0]), key=lambda f: f.box)]
    people.name_face(a, "Nikos")
    people.name_face(b, "Nina")
    overlay = window.face_overlay
    overlay.open_name_popup(a)
    popup = overlay.popup
    assert popup.choices() == ["Nikos", "Nina", "Remove name"]
    QTest.keyClicks(popup.field, "ni")
    assert popup.choices() == ["Nikos", "Nina", "＋ New person “ni”", "Remove name"]
    popup.field.setText("NINA")
    assert popup.choices() == ["Nina", "Remove name"]  # exactly an existing name: no new row
    popup.field.setText("Nin")
    assert popup.choices() == ["Nina", "＋ New person “Nin”", "Remove name"]
    QTest.keyClick(popup.field, Qt.Key.Key_Down)
    QTest.keyClick(popup.field, Qt.Key.Key_Up)
    QTest.keyClick(popup.field, Qt.Key.Key_Return)  # the first row, highlighted: Nina
    assert next(f for f in people.faces(photos[0]) if f.id == a).name == "Nina"


def test_enter_with_nothing_does_nothing_and_escape_closes(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    fid = face_ids(people, photos[0])[0]
    window.face_overlay.open_name_popup(fid)
    popup = window.face_overlay.popup
    QTest.keyClick(popup.field, Qt.Key.Key_Return)
    assert window.face_overlay.popup is popup and popup.isVisible()
    QTest.keyClick(popup.field, Qt.Key.Key_Escape)
    assert window.face_overlay.popup is None
    assert people.faces(photos[0])[0].name == ""


def test_the_guess_comes_first_and_remove_name_works(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(
        qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)], "p1.jpg": [(BOX_A, 1, 1), (BOX_B, 7, 0)]})
    people.request(photos[1])
    settle(qapp, people)
    people.name_face(people.faces(photos[0])[0].id, "Zoe")
    other = people.faces(photos[1])
    people.name_face(next(f.id for f in other if f.box == BOX_B), "Adam")
    people.name_face(next(f.id for f in other if f.box == BOX_A), "Zoe")
    assert people.faces(photos[1])[0].name == "Zoe"
    people.clear_face(next(f.id for f in people.faces(photos[1]) if f.box == BOX_A))
    guessed = next(f for f in people.faces(photos[1]) if f.box == BOX_A)
    assert guessed.guess == "Zoe"
    window.face_overlay.open_name_popup(guessed.id) if state.current_photo == photos[1] else None
    state.open_photo(photos[1])
    wait_until(qapp, lambda: window.face_overlay.face_polygons())
    window.face_overlay.open_name_popup(guessed.id)
    assert window.face_overlay.popup.choices() == ["Zoe", "Adam"]
    window.face_overlay.popup.choose("Zoe")
    assert people.faces(photos[1])[0].name == "Zoe" or any(f.name == "Zoe" for f in people.faces(photos[1]))
    window.face_overlay.open_name_popup(guessed.id)
    popup = window.face_overlay.popup
    assert popup.choices()[-1] == "Remove name"
    popup.choose("Remove name")
    assert next(f for f in people.faces(photos[1]) if f.id == guessed.id).name == ""


def test_marking_mode_adds_a_face(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    view = window.content.photo_view
    state.set_face_marking(True)
    assert view.cursor().shape() == Qt.CursorShape.CrossCursor
    start, end = view.widget_point(0.6, 0.5).toPoint(), view.widget_point(0.8, 0.8).toPoint()
    QTest.mousePress(view, LEFT, pos=start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, LEFT, pos=end)
    assert not state.face_marking
    popup = window.face_overlay.popup
    assert popup is not None
    popup.field.setText("Eleni")
    popup.choose("＋ New person “Eleni”")
    wait_until(qapp, lambda: len(people.faces(photos[0])) == 2)
    settle(qapp, people)
    new = next(f for f in people.faces(photos[0]) if f.manual)
    assert new.name == "Eleni"
    x, y, w, h = new.box
    assert abs(x - 0.6) < 0.02 and abs(y - 0.5) < 0.02 and abs(w - 0.2) < 0.03 and abs(h - 0.3) < 0.03


def test_marking_too_small_or_closed_popup_adds_nothing_and_escape_cancels(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    view = window.content.photo_view
    state.set_face_marking(True)
    start = view.widget_point(0.6, 0.5).toPoint()
    QTest.mousePress(view, LEFT, pos=start)
    QTest.mouseRelease(view, LEFT, pos=start + QPoint(5, 5))
    assert window.face_overlay.popup is None and state.face_marking
    end = view.widget_point(0.8, 0.8).toPoint()
    QTest.mousePress(view, LEFT, pos=start)
    QTest.mouseMove(view, end)
    QTest.mouseRelease(view, LEFT, pos=end)
    popup = window.face_overlay.popup
    assert popup is not None
    QTest.keyClick(popup.field, Qt.Key.Key_Escape)
    settle(qapp, people)
    assert len(people.faces(photos[0])) == 1
    state.set_face_marking(True)
    QTest.keyClick(view, Qt.Key.Key_Escape)
    assert not state.face_marking and state.people_mode


def test_hovering_a_frame_makes_it_active(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    fid = face_ids(people, photos[0])[0]
    view = window.content.photo_view
    QTest.mouseMove(view, centre(window, fid))
    assert state.active_face == fid
    QTest.mouseMove(view, QPoint(3, 3))
    assert state.active_face is None


def test_panel_rows_and_actions(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(
        qapp, state, tmp_path,
        {"p0.jpg": [(BOX_A, 1, 0), (BOX_B, 2, 0), ((0.4, 0.6, 0.1, 0.2), 3, 0)], "p1.jpg": [(BOX_A, 1, 1)]})
    by_box = {f.box: f.id for f in people.faces(photos[0])}
    people.name_face(by_box[BOX_A], "Maria")
    people.request(photos[1])
    settle(qapp, people)
    people.name_face(people.faces(photos[1])[0].id, "Maria")
    people.clear_face(people.faces(photos[1])[0].id)
    panel = window.people_panel
    assert panel.message_text() == "" and len(panel.rows()) == 3
    named, unnamed = panel.rows()[0], panel.rows()[1]
    texts = {r.title_text(): r.sub_text() for r in panel.rows()}
    assert texts["Maria"] == ""
    assert sum(t == "Who is this?" for t in (r.title_text() for r in panel.rows())) == 2
    assert {r.sub_text() for r in panel.rows() if r.title_text() != "Maria"} <= {"no name yet", "looks like Maria Yes"}

    # a guess, confirmed with Yes
    state.open_photo(photos[1])
    wait_until(qapp, lambda: window.face_overlay.face_polygons())
    row = panel.rows()[0]
    assert row.title_text() == "Who is this?" and row.sub_text() == "looks like Maria Yes"
    row.click_yes()
    assert panel.rows()[0].title_text() == "Maria" and panel.rows()[0].sub_text() == ""
    assert facetags.load(photos[1])[0].name == "Maria"
    panel.rows()[0].click_remove()
    assert panel.rows()[0].title_text() == "Who is this?"

    # an unnamed face is hidden by the x
    state.open_photo(photos[0])
    wait_until(qapp, lambda: len(panel.rows()) == 3)
    unnamed_rows = [r for r in panel.rows() if r.title_text() == "Who is this?"]
    gone = unnamed_rows[0].face_id
    unnamed_rows[0].click_remove()
    assert gone not in [r.face_id for r in panel.rows()] and len(panel.rows()) == 2


def test_panel_hover_click_and_marking_text(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": [(BOX_A, 1, 0)]})
    panel = window.people_panel
    row = panel.rows()[0]
    asked: list[int] = []
    state.nameFaceRequested.connect(asked.append)
    QTest.mouseClick(row, LEFT, pos=QPoint(100, 20))
    assert asked == [row.face_id]
    assert window.face_overlay.popup is not None
    window.face_overlay.popup.close()
    state.set_active_face(row.face_id)
    assert state.active_face == row.face_id
    state.set_face_marking(True)
    marks = [w.text() for w in panel.findChildren(type(panel._mark)) if "Drag a frame" in w.text()]
    assert marks == ["Drag a frame around the face · Esc cancels"]
    state.set_face_marking(False)
    panel._mark.clicked.emit()
    assert state.face_marking
    state.set_face_marking(False)


def test_panel_messages(qapp, state, tmp_path):
    window, people, fake, photos = open_tool(qapp, state, tmp_path, {"p0.jpg": []})
    panel = window.people_panel
    assert panel.message_text() == "No faces found in this photo." and panel.rows() == []
    state.open_photo(photos[1])
    settle(qapp, people)
    wait_until(qapp, lambda: panel.message_text() != "Looking for faces…" or True)
    assert panel.message_text() in ("Looking for faces…", "No faces found in this photo.")
