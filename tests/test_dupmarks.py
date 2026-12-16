"""What is marked on the Duplicates page, with no widgets."""

from pathlib import Path

import pytest

from fotothiki.core import duplicates as dup
from fotothiki.core import dupmarks as dm
from fotothiki.core.dupmarks import Marks
from fotothiki.core.library import PhotoInfo

FOLDER = Path("/photos/trip")


def photo(name, size=1000, folder=FOLDER):
    return PhotoInfo(folder / name, Path(name).stem, Path(name).suffix.lstrip(".").upper(), 0, size)


def copy(name, kind=dup.KIND_EDIT_COPY, look=dup.LOOK_SAME, size=500):
    return dup.Copy(photo(name, size), kind, look, 0.0)


def group(original, *copies, folder=FOLDER, size=1000):
    return dup.DuplicateGroup(folder, photo(original, size, folder), tuple(copies))


def row_of(marks, key, copy_name):
    return next(r for r in marks.rows(key) if r.copy.photo.name == copy_name)


@pytest.fixture
def marks():
    m = Marks()
    m.add_groups([
        group("a.jpg", copy("a_edited.jpg", dup.KIND_IDENTICAL, dup.LOOK_SAME)),
        group("b.jpg", copy("b_edited.jpg", look=dup.LOOK_SAME)),
        group("c.jpg", copy("c_edited.jpg", look=dup.LOOK_SLIGHT)),
        group("d.jpg", copy("d_edited.jpg", look=dup.LOOK_EDITED)),
        group("e.jpg", copy("e_edited.jpg", look=dup.LOOK_CROPPED)),
        group("f.jpg", copy("g.jpg", dup.KIND_SAME_SHOT, dup.LOOK_EDITED)),
    ])
    return m


# ---- the lists ---------------------------------------------------------------------------------

def test_kinds_and_chips(marks):
    assert [marks.stats(k)[0] for k in dm.KEYS] == [1, 1, 1, 1, 1, 1, 0]
    assert marks.stats(dm.KEY_SAME) == (1, 500)
    assert marks.total_copies() == (6, 3000)
    assert marks.first_key() == dm.KEY_IDENTICAL


@pytest.mark.parametrize("kind,look,key", [
    (dup.KIND_IDENTICAL, dup.LOOK_SAME, dm.KEY_IDENTICAL),
    (dup.KIND_IDENTICAL, dup.LOOK_UNKNOWN, dm.KEY_IDENTICAL),
    (dup.KIND_EDIT_COPY, dup.LOOK_SAME, dm.KEY_SAME),
    (dup.KIND_EDIT_COPY, dup.LOOK_SLIGHT, dm.KEY_SLIGHT),
    (dup.KIND_EDIT_COPY, dup.LOOK_EDITED, dm.KEY_EDITED),
    (dup.KIND_EDIT_COPY, dup.LOOK_CROPPED, dm.KEY_CROPPED),
    (dup.KIND_EDIT_COPY, dup.LOOK_UNKNOWN, dm.KEY_UNKNOWN),
    (dup.KIND_SAME_SHOT, dup.LOOK_SAME, dm.KEY_SHOT),
    (dup.KIND_SAME_SHOT, dup.LOOK_CROPPED, dm.KEY_SHOT),
])
def test_key_of(kind, look, key):
    assert dm.key_of(copy("x.jpg", kind, look)) == key


def test_first_key_skips_empty_lists():
    m = Marks()
    assert m.first_key() is None
    m.add_groups([group("a.jpg", copy("a_edited.jpg", look=dup.LOOK_EDITED))])
    assert m.first_key() == dm.KEY_EDITED


# ---- starting marks ----------------------------------------------------------------------------

def test_starting_marks(marks):
    assert marks.going == {Path("/photos/trip/a_edited.jpg"), Path("/photos/trip/b_edited.jpg")}
    for key, state in ((dm.KEY_IDENTICAL, dm.COPY_GOES), (dm.KEY_SAME, dm.COPY_GOES), (dm.KEY_SLIGHT, dm.STAY),
                       (dm.KEY_EDITED, dm.STAY), (dm.KEY_CROPPED, dm.STAY), (dm.KEY_SHOT, dm.STAY)):
        assert marks.state(marks.rows(key)[0]) == state
    assert marks.choice(dm.KEY_IDENTICAL) == dm.CHOICE_ORIGINALS
    assert marks.choice(dm.KEY_SAME) == dm.CHOICE_ORIGINALS
    assert marks.choice(dm.KEY_SLIGHT) == dm.CHOICE_BOTH
    assert marks.marked(dm.KEY_SAME) == (1, 500)
    assert marks.marked(dm.KEY_SLIGHT) == (0, 0)


def test_freed_is_the_size_of_what_goes(marks):
    row = marks.rows(dm.KEY_SAME)[0]
    assert marks.freed(row) == 500
    marks.click(row, dm.ORIGINAL)  # swap: the original goes instead
    assert marks.freed(row) == 1000
    marks.keep_both(row)
    assert marks.freed(row) == 0


# ---- the bar above the list --------------------------------------------------------------------

def test_bar_choices(marks):
    key = dm.KEY_SLIGHT
    row = marks.rows(key)[0]
    marks.apply_choice(key, dm.CHOICE_ORIGINALS)
    assert marks.state(row) == dm.COPY_GOES and marks.choice(key) == dm.CHOICE_ORIGINALS
    marks.apply_choice(key, dm.CHOICE_COPIES)
    assert marks.state(row) == dm.ORIGINAL_GOES and marks.choice(key) == dm.CHOICE_COPIES
    assert marks.going == {Path("/photos/trip/a_edited.jpg"), Path("/photos/trip/b_edited.jpg"),
                           Path("/photos/trip/c.jpg")}
    marks.apply_choice(key, dm.CHOICE_BOTH)
    assert marks.state(row) == dm.STAY and marks.choice(key) == dm.CHOICE_BOTH
    with pytest.raises(ValueError):
        marks.apply_choice(key, "nothing")


def test_bar_only_touches_the_shown_list(marks):
    before = set(marks.going)
    marks.apply_choice(dm.KEY_EDITED, dm.CHOICE_ORIGINALS)
    assert marks.going == before | {Path("/photos/trip/d_edited.jpg")}


def test_bar_shows_nothing_after_a_mix():
    m = Marks()
    m.add_groups([group(f"{c}.jpg", copy(f"{c}_edited.jpg", look=dup.LOOK_SLIGHT)) for c in "abc"])
    m.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_ORIGINALS)
    assert m.choice(dm.KEY_SLIGHT) == dm.CHOICE_ORIGINALS
    m.click(m.rows(dm.KEY_SLIGHT)[1], dm.COPY)  # one copy put back by hand
    assert m.choice(dm.KEY_SLIGHT) is None
    m.click(m.rows(dm.KEY_SLIGHT)[1], dm.COPY)  # ... and marked again: the choice is shown again
    assert m.choice(dm.KEY_SLIGHT) == dm.CHOICE_ORIGINALS


def test_marked_totals_follow_every_change(marks):
    key = dm.KEY_SLIGHT
    assert marks.marked(key) == (0, 0) and marks.marked_photos(key) == []
    marks.apply_choice(key, dm.CHOICE_COPIES)
    assert marks.marked(key) == (1, 1000)
    assert [p.name for p in marks.marked_photos(key)] == ["c.jpg"]
    marks.apply_choice(key, dm.CHOICE_ORIGINALS)
    assert marks.marked(key) == (1, 500)


def test_empty_list_has_a_default_choice():
    m = Marks()
    assert m.choice(dm.KEY_IDENTICAL) == dm.CHOICE_ORIGINALS
    assert m.choice(dm.KEY_SLIGHT) == dm.CHOICE_BOTH


# ---- raw originals -----------------------------------------------------------------------------

@pytest.fixture
def raws():
    m = Marks()
    m.add_groups([
        group("r1.ARW", copy("r1_edited.jpg", look=dup.LOOK_SLIGHT)),
        group("r2.jpg", copy("r2_edited.jpg", look=dup.LOOK_SLIGHT)),
    ])
    return m


def test_copies_never_marks_a_raw_original(raws):
    raw_row, jpg_row = raws.rows(dm.KEY_SLIGHT)
    raws.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)
    assert raws.state(raw_row) == dm.STAY
    assert raws.state(jpg_row) == dm.ORIGINAL_GOES
    assert raws.choice(dm.KEY_SLIGHT) == dm.CHOICE_COPIES  # the raw row still agrees with the choice


def test_a_raw_goes_only_when_clicked(raws):
    raw_row = raws.rows(dm.KEY_SLIGHT)[0]
    raws.click(raw_row, dm.ORIGINAL)
    assert raws.state(raw_row) == dm.ORIGINAL_GOES
    raws.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)  # a raw that was marked by hand stays as it was
    assert raws.state(raw_row) == dm.ORIGINAL_GOES
    raws.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_BOTH)
    assert raws.state(raw_row) == dm.STAY


def test_originals_choice_marks_the_copy_of_a_raw(raws):
    raws.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_ORIGINALS)
    assert all(raws.state(r) == dm.COPY_GOES for r in raws.rows(dm.KEY_SLIGHT))


def test_keys_may_keep_only_the_copy_of_a_raw(raws):
    raw_row = raws.rows(dm.KEY_SLIGHT)[0]
    raws.keep_only(raw_row, dm.COPY)
    assert raws.state(raw_row) == dm.ORIGINAL_GOES


# ---- clicks ------------------------------------------------------------------------------------

def test_clicks_flip_a_picture(marks):
    row = marks.rows(dm.KEY_SAME)[0]  # original stays, copy goes
    marks.click(row, dm.ORIGINAL)  # the kept one of a Keep / Trash pair: swap
    assert marks.state(row) == dm.ORIGINAL_GOES
    marks.click(row, dm.ORIGINAL)  # a Trash one: Keep, so both stay
    assert marks.state(row) == dm.STAY
    marks.click(row, dm.COPY)  # both stay: the clicked one goes
    assert marks.state(row) == dm.COPY_GOES
    marks.click(row, dm.COPY)
    assert marks.state(row) == dm.STAY
    marks.click(row, dm.ORIGINAL)
    assert marks.state(row) == dm.ORIGINAL_GOES
    marks.click(row, dm.COPY)  # swap the other way
    assert marks.state(row) == dm.COPY_GOES


def test_keys_one_two_and_b(marks):
    row = marks.rows(dm.KEY_SLIGHT)[0]
    marks.keep_only(row, dm.ORIGINAL)
    assert marks.state(row) == dm.COPY_GOES
    marks.keep_only(row, dm.COPY)
    assert marks.state(row) == dm.ORIGINAL_GOES
    marks.keep_both(row)
    assert marks.state(row) == dm.STAY


def test_a_pair_never_loses_both(marks):
    row = marks.rows(dm.KEY_SLIGHT)[0]
    assert marks.set_sides(row, True, True) is False  # the only two photos of the group
    assert marks.state(row) == dm.STAY and marks.marked(dm.KEY_SLIGHT) == (0, 0)


# ---- an original with several copies -----------------------------------------------------------

@pytest.fixture
def shared():
    """a.jpg has three copies: two in the same list and one in another."""
    m = Marks()
    m.add_groups([group("a.jpg",
                        copy("a_edited.jpg", look=dup.LOOK_SLIGHT),
                        copy("a_edited-1.jpg", look=dup.LOOK_SLIGHT),
                        copy("a_edited-2.jpg", look=dup.LOOK_EDITED))])
    return m


def test_a_shared_original_is_marked_in_every_row(shared):
    shared.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)
    assert shared.going == {Path("/photos/trip/a.jpg")}
    assert [shared.state(r) for r in shared.rows(dm.KEY_SLIGHT)] == [dm.ORIGINAL_GOES] * 2
    assert shared.state(shared.rows(dm.KEY_EDITED)[0]) == dm.ORIGINAL_GOES  # the other list shows it too
    assert shared.marked(dm.KEY_SLIGHT) == (1, 1000)  # counted once, not once per row
    assert shared.marked(dm.KEY_EDITED) == (1, 1000)
    assert [p.name for p in shared.marked_photos(dm.KEY_SLIGHT)] == ["a.jpg"]


def test_one_photo_of_the_group_always_stays(shared):
    shared.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_ORIGINALS)  # both copies of the list go
    shared.click(shared.rows(dm.KEY_EDITED)[0], dm.COPY)  # and the third copy
    assert len(shared.going) == 3  # a.jpg is the one left
    shared.click(shared.rows(dm.KEY_EDITED)[0], dm.ORIGINAL)  # a.jpg clicked: a swap, a_edited-2 comes back
    assert Path("/photos/trip/a.jpg") in shared.going
    members = {Path(f"/photos/trip/{n}") for n in ("a.jpg", "a_edited.jpg", "a_edited-1.jpg", "a_edited-2.jpg")}
    assert members - shared.going, "something must stay"


def test_every_change_leaves_something_in_every_group(shared):
    import itertools
    members = {r.copy.photo.path for k in dm.KEYS for r in shared.rows(k)} | {Path("/photos/trip/a.jpg")}
    rows = [r for k in dm.KEYS for r in shared.rows(k)]
    for steps in itertools.product(range(6), repeat=4):
        for step, r in zip(steps, itertools.cycle(rows)):
            row = rows[step % len(rows)]
            if step < 3:
                shared.click(row, dm.ORIGINAL if step % 2 else dm.COPY)
            elif step == 3:
                shared.keep_only(row, dm.ORIGINAL)
            elif step == 4:
                shared.apply_choice(row.key, dm.CHOICES[step % 3])
            else:
                shared.apply_choice(row.key, dm.CHOICE_COPIES)
            assert members - shared.going, f"nothing stays after {steps}"


def test_a_group_with_two_kinds_of_copy():
    m = Marks()
    m.add_groups([group("a.jpg", copy("a_copy.jpg", dup.KIND_IDENTICAL, dup.LOOK_SAME),
                        copy("a_edited.jpg", look=dup.LOOK_SLIGHT))])
    # the identical copy starts marked; choosing Copies for the other list marks a.jpg: two photos go, one stays
    m.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)
    ident = m.rows(dm.KEY_IDENTICAL)[0]
    assert m.state(ident) == dm.BOTH_GO  # shown as Trash / Trash: the edited copy is the one that stays
    assert m.state(m.rows(dm.KEY_SLIGHT)[0]) == dm.ORIGINAL_GOES
    assert m.marked(dm.KEY_IDENTICAL) == (2, 1500)
    assert m.choice(dm.KEY_IDENTICAL) is None
    m.click(ident, dm.ORIGINAL)  # a Trash one: Keep
    assert m.state(ident) == dm.COPY_GOES


def test_only_photos_in_identical_rows_need_a_byte_match_in_a_mixed_group():
    m = Marks()
    ident, edit, shot = m.add_groups([group("a.jpg", copy("b.jpg", dup.KIND_IDENTICAL, size=1000),
                                            copy("a_edited.jpg"), copy("c.jpg", dup.KIND_SAME_SHOT))])
    m.apply_choice(dm.KEY_SHOT, dm.CHOICE_ORIGINALS)
    keepers = m.keepers([row.copy_photo for row in (ident, edit, shot)])
    assert keepers[ident.copy_photo.path] == ([ident.original], True)
    assert keepers[edit.copy_photo.path] == ([ident.original], False)
    assert keepers[shot.copy_photo.path] == ([ident.original], False)


# ---- rows arriving later ------------------------------------------------------------------------

def test_new_rows_follow_the_choice_while_the_list_agrees():
    m = Marks()
    m.add_groups([group("a.jpg", copy("a_edited.jpg", look=dup.LOOK_SLIGHT))])
    m.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)
    m.add_groups([group("b.jpg", copy("b_edited.jpg", look=dup.LOOK_SLIGHT))])
    assert m.choice(dm.KEY_SLIGHT) == dm.CHOICE_COPIES
    assert Path("/photos/trip/b.jpg") in m.going


def test_new_rows_start_as_usual_after_a_hand_change():
    m = Marks()
    m.add_groups([group(f"{c}.jpg", copy(f"{c}_edited.jpg")) for c in "ab"])  # "looks the same": copies marked
    m.click(m.rows(dm.KEY_SAME)[0], dm.COPY)
    assert m.choice(dm.KEY_SAME) is None
    m.add_groups([group("c.jpg", copy("c_edited.jpg"))])
    assert m.state(m.rows(dm.KEY_SAME)[2]) == dm.COPY_GOES  # the starting mark of the kind


def test_a_kind_set_to_both_stays_on_both():
    m = Marks()
    m.add_groups([group("a.jpg", copy("a_edited.jpg"))])
    m.apply_choice(dm.KEY_SAME, dm.CHOICE_BOTH)
    m.add_groups([group("b.jpg", copy("b_edited.jpg"))])
    assert m.going == set() and m.choice(dm.KEY_SAME) == dm.CHOICE_BOTH


# ---- after the Trash ---------------------------------------------------------------------------

def test_rows_of_moved_photos_vanish(marks):
    gone = {Path("/photos/trip/a_edited.jpg"), Path("/photos/trip/b_edited.jpg")}
    assert marks.remove_gone(gone) == 2
    assert marks.stats(dm.KEY_IDENTICAL) == (0, 0) and marks.stats(dm.KEY_SAME) == (0, 0)
    assert marks.stats(dm.KEY_SLIGHT) == (1, 500)
    assert marks.going == set()
    assert marks.marked(dm.KEY_SAME) == (0, 0)
    assert marks.first_key() == dm.KEY_SLIGHT
    assert marks.total_copies() == (4, 2000)


def test_a_shared_original_that_went_takes_all_its_rows(shared):
    shared.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_COPIES)
    assert shared.remove_gone({Path("/photos/trip/a.jpg")}) == 3
    assert shared.count() == 0 and shared.going == set()


def test_a_copy_that_went_leaves_the_other_rows(shared):
    shared.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_ORIGINALS)
    assert shared.remove_gone({Path("/photos/trip/a_edited.jpg")}) == 1
    assert [r.copy.photo.name for r in shared.rows(dm.KEY_SLIGHT)] == ["a_edited-1.jpg"]
    assert shared.going == {Path("/photos/trip/a_edited-1.jpg")}
    assert shared.marked(dm.KEY_SLIGHT) == (1, 500)
    assert shared.choice(dm.KEY_SLIGHT) == dm.CHOICE_ORIGINALS
    shared.remove_gone({Path("/photos/trip/a_edited-1.jpg"), Path("/photos/trip/a_edited-2.jpg")})
    assert shared.count() == 0  # a.jpg alone is no group


def test_the_group_rule_still_holds_after_rows_vanish(shared):
    shared.remove_gone({Path("/photos/trip/a_edited-2.jpg")})
    shared.apply_choice(dm.KEY_SLIGHT, dm.CHOICE_ORIGINALS)
    shared.click(shared.rows(dm.KEY_SLIGHT)[0], dm.ORIGINAL)
    rows = shared.rows(dm.KEY_SLIGHT)
    assert any(not shared.is_going(p) for r in rows for p in (r.original, r.copy.photo))


def test_nothing_to_remove(marks):
    assert marks.remove_gone(set()) == 0
    assert marks.remove_gone({Path("/elsewhere/x.jpg")}) == 0
    assert marks.count() == 6


# ---- sizes shown --------------------------------------------------------------------------------

@pytest.mark.parametrize("n,text", [(0, "0 KB"), (310_000, "310 KB"), (2_700_000, "2.7 MB"),
                                    (14_200_000_000, "14.2 GB"), (300_000_000, "300.0 MB")])
def test_size_text(n, text):
    assert dm.size_text(n) == text
