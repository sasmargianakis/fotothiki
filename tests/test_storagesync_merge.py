"""Combining a settings file changed on two devices (docs/design/storage-sync.md, section 8)."""

import json
import random

import pytest

from fotothiki.core import sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.core.storagesync import merge as m
from fotothiki.core.storagesync.merge import EDITS, FACES, FILE, MINE, OTHER, THEIRS, Clash, Merged, merge


def doc(edits=None, faces=None, tags=None, **more) -> bytes:
    data = {"version": 1}
    if edits:
        data["edits"] = edits
    if faces:
        data["faces"] = faces
    if tags:
        data["tags"] = tags
    data.update(more)
    return json.dumps(data, indent=2).encode("utf-8")


def parts(merged: Merged) -> dict:
    assert merged.clashes == ()
    return {} if merged.content is None else json.loads(merged.content)


def face(x, name="", **more) -> dict:
    data = {"box": [x, 0.1, 0.1, 0.1]}
    if name:
        data["name"] = name
    data.update(more)
    return data


BRIGHT = {"exposure": 1.0}
DARK = {"exposure": -1.0}


# ---------------------------------------------------------------------------
# Whole files
# ---------------------------------------------------------------------------
def test_one_side_unchanged_gives_the_other_sides_bytes_untouched():
    base, new = doc(BRIGHT, tags=["a"]), b'{"version": 1,   "tags": ["a", "b"]}'  # odd spacing must survive
    assert merge(base, base, new) == Merged(new)
    assert merge(base, new, base) == Merged(new)
    assert merge(base, new, new) == Merged(new)
    assert merge(base, None, base) == Merged(None)
    assert merge(None, None, new) == Merged(new)


def test_edits_on_one_side_and_tags_on_the_other_combine_without_a_question():
    base = doc(BRIGHT, tags=["sea"])
    mine = doc(DARK, tags=["sea"])
    theirs = doc(BRIGHT, tags=["sea", "boat"])
    assert parts(merge(base, mine, theirs)) == {"version": 1, "edits": DARK, "tags": ["sea", "boat"]}


def test_edits_changed_on_both_is_a_clash_until_answered():
    base, mine, theirs = doc(BRIGHT), doc(DARK, tags=["x"]), doc({"exposure": 2.0}, tags=["y"])
    assert merge(base, mine, theirs) == Merged(None, (Clash(EDITS),))
    assert parts(merge(base, mine, theirs, {EDITS: MINE})) == {"version": 1, "edits": DARK, "tags": ["x", "y"]}
    assert parts(merge(base, mine, theirs, {EDITS: THEIRS}))["edits"] == {"exposure": 2.0}


def test_the_same_edit_on_both_sides_is_no_clash():
    assert parts(merge(doc(BRIGHT), doc(DARK, tags=["x"]), doc(DARK, tags=["y"])))["edits"] == DARK


def test_resetting_the_edits_on_one_side_is_a_change_like_any_other():
    base = doc(BRIGHT, tags=["sea"])
    assert parts(merge(base, doc(tags=["sea"]), doc(BRIGHT, tags=["sea", "boat"]))) == {
        "version": 1,
        "tags": ["sea", "boat"],
    }
    # reset here, edited there: both changed the edits
    assert merge(base, doc(tags=["sea"]), doc(DARK, tags=["sea", "boat"])).clashes == (Clash(EDITS),)


def test_a_file_that_is_gone_means_every_part_is_empty():
    base = doc(BRIGHT, tags=["sea"])
    assert parts(merge(base, None, doc(BRIGHT, tags=["sea", "boat"]))) == {"version": 1, "tags": ["boat"]}
    assert merge(base, None, doc(tags=[])) == Merged(None)  # nothing left: no file


def test_without_a_last_sync_everything_counts_as_new():
    mine, theirs = doc(tags=["sea"], faces=[face(0.1, "Maria")]), doc(tags=["boat"], faces=[face(0.5, "Nikos")])
    got = parts(merge(None, mine, theirs))
    assert sorted(got["tags"]) == ["boat", "sea"]
    assert sorted(f["name"] for f in got["faces"]) == ["Maria", "Nikos"]
    assert merge(None, doc(BRIGHT), doc(DARK)).clashes == (Clash(EDITS),)


def test_a_file_that_cannot_be_read_is_a_clash_of_its_own():
    base, good, bad = doc(BRIGHT), doc(DARK), b"{not json"
    assert merge(base, good, bad) == Merged(None, (Clash(FILE),))
    assert merge(base, bad, good) == Merged(None, (Clash(FILE),))
    assert merge(base, b"[]", good).clashes == (Clash(FILE),)
    assert merge(base, good, bad, {FILE: MINE}) == Merged(good)
    assert merge(base, good, bad, {FILE: THEIRS}) == Merged(bad)
    # a damaged last-synced copy says nothing; the two sides are compared as if there had been none
    assert parts(merge(b"\xff", doc(tags=["a"]), doc(tags=["b"])))["tags"] == ["a", "b"]


def test_a_part_this_app_does_not_know_is_carried_along():
    base = doc(BRIGHT, rating=3)
    assert parts(merge(base, doc(DARK, rating=3), doc(BRIGHT, rating=5, tags=["x"]))) == {
        "version": 1,
        "edits": DARK,
        "tags": ["x"],
        "rating": 5,
    }
    both = merge(base, doc(BRIGHT, rating=4, tags=["a"]), doc(BRIGHT, rating=5, tags=["b"]))
    assert both.clashes == (Clash(OTHER),)
    answered = merge(base, doc(BRIGHT, rating=4, tags=["a"]), doc(BRIGHT, rating=5, tags=["b"]), {OTHER: THEIRS})
    assert parts(answered)["rating"] == 5


def test_the_newer_version_number_is_kept():
    mine = json.dumps({"version": 2, "tags": ["a"]}).encode()
    assert parts(merge(doc(tags=["x"]), mine, doc(tags=["x", "b"])))["version"] == 2


def test_the_result_is_written_the_way_the_app_writes_it(tmp_path):
    photo = tmp_path / "IMG_1.jpg"
    photo.write_bytes(b"x")
    sidecar.save_edits(photo, EditSettings(exposure=1.5))
    sidecar.save_tags(photo, ["boat", "sea"])  # new tags of both sides come out in a fixed order
    written = sidecar.sidecar_path(photo).read_bytes()
    edits = json.loads(written)["edits"]
    combined = merge(doc(edits), doc(edits, tags=["sea"]), doc(edits, tags=["boat"]))
    assert combined.content == written


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------
def test_tags_added_on_either_side_stay_and_removed_on_either_side_go():
    base = ["sea", "boat", "kayak"]
    got = m.merge_tags(base, ["sea", "kayak", "sunset"], ["boat", "kayak", "Crete"])
    assert got[0] == "kayak" and sorted(got[1:]) == ["Crete", "sunset"]


def test_the_same_tag_in_another_spelling_is_one_tag():
    assert m.merge_tags(["Sea"], ["Sea", "boat"], ["sea", "Boat"]) == ["Sea", "Boat"]
    assert m.merge_tags([], ["  kayak   camping "], ["Kayak Camping"]) in (["  kayak   camping "], ["Kayak Camping"])


def test_tags_removed_on_both_sides_and_added_on_both():
    assert m.merge_tags(["a", "b"], ["b", "c"], ["b", "c"]) == ["b", "c"]
    assert m.merge_tags(["a"], [], ["a"]) == []


def test_unusable_tags_are_ignored():
    got = parts(merge(doc(tags=["a"]), doc(tags=["a", 5, "", "b"]), doc(tags=["a", "c"])))
    assert got["tags"][0] == "a" and sorted(got["tags"][1:]) == ["b", "c"]


# ---------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------
def test_faces_named_on_both_sides_are_all_kept():
    got, clashes = m.merge_faces([], [face(0.1, "Maria")], [face(0.5, "Nikos")])
    assert clashes == () and sorted(f["name"] for f in got) == ["Maria", "Nikos"]


def test_the_same_face_named_the_same_on_both_is_one_entry():
    got, clashes = m.merge_faces([], [face(0.1, "Maria")], [face(0.105, "maria")])  # a slightly different frame
    assert clashes == () and len(got) == 1 and got[0]["name"].casefold() == "maria"


def test_the_same_face_with_two_names_is_a_clash_until_answered():
    mine, theirs = [face(0.1, "Maria")], [face(0.105, "Eleni")]
    got, clashes = m.merge_faces([], mine, theirs)
    assert got == [] and len(clashes) == 1 and clashes[0][1:] == ("Maria", "Eleni")
    assert [f["name"] for f in m.merge_faces([], mine, theirs, MINE)[0]] == ["Maria"]
    assert [f["name"] for f in m.merge_faces([], mine, theirs, THEIRS)[0]] == ["Eleni"]
    whole = merge(None, doc(faces=mine, tags=["a"]), doc(faces=theirs, tags=["b"]))
    assert [c.part for c in whole.clashes] == [FACES] and whole.clashes[0].names[0][1:] == ("Maria", "Eleni")
    assert parts(merge(None, doc(faces=mine, tags=["a"]), doc(faces=theirs, tags=["b"]), {FACES: THEIRS}))["faces"][0][
        "name"
    ] == "Eleni"


def test_a_face_renamed_on_one_side_only_takes_the_new_name():
    base = [face(0.1, "Maria"), face(0.5, "Nikos")]
    got, clashes = m.merge_faces(base, [face(0.1, "Marina"), face(0.5, "Nikos")], base + [face(0.8, "Eleni")])
    assert clashes == () and [f["name"] for f in got] == ["Marina", "Nikos", "Eleni"]


def test_a_name_removed_on_one_side_is_removed_and_a_changed_face_beats_a_removed_one():
    base = [face(0.1, "Maria"), face(0.5, "Nikos")]
    got, _ = m.merge_faces(base, [face(0.5, "Nikos")], base)
    assert [f["name"] for f in got] == ["Nikos"]
    got, clashes = m.merge_faces(base, [face(0.5, "Nikos")], [face(0.1, "Marina"), face(0.5, "Nikos")])
    assert clashes == () and sorted(f["name"] for f in got) == ["Marina", "Nikos"]


def test_what_else_was_said_about_a_face_combines():
    base = [face(0.1, **{"not": ["Maria"]})]
    mine = [face(0.1, **{"not": ["Maria", "Eleni"]})]
    theirs = [face(0.1, "Nikos", **{"not": ["Maria"]})]
    got, clashes = m.merge_faces(base, mine, theirs)
    assert clashes == () and got == [face(0.1, "Nikos", **{"not": ["Eleni", "Maria"]})]
    # a refusal taken back on one side goes; a face hidden on one side is hidden
    got, _ = m.merge_faces(base, [face(0.1, "Nikos")], [face(0.1, hidden=True, **{"not": ["Maria"]})])
    assert got == [face(0.1, "Nikos", hidden=True)]
    # a name is never also among the names the face was refused for
    got, _ = m.merge_faces([], [face(0.1, "Maria")], [face(0.1, "Maria", **{"not": ["maria", "Eleni"]})])
    assert got == [face(0.1, "Maria", **{"not": ["Eleni"]})]


def test_unusable_face_entries_are_left_out():
    got, clashes = m.merge_faces([], [{"box": [2, 0, 1, 1], "name": "x"}, "junk", face(0.1, "Maria")], [face(0.5)])
    assert clashes == () and got == [face(0.1, "Maria")]


# ---------------------------------------------------------------------------
# Either side gets the same result
# ---------------------------------------------------------------------------
NAMES = ["Maria", "Nikos", "Eleni", "maria"]
TAGS = ["sea", "boat", "Sea", "kayak", "Κρήτη", "sunset"]


def random_doc(rng: random.Random, near: dict | None = None) -> bytes | None:
    """A made-up settings file; with ``near``, a changed copy of that one."""
    data = json.loads(json.dumps(near)) if near else {}
    if rng.random() < 0.15:
        return None
    if rng.random() < 0.5:
        data["edits"] = rng.choice([BRIGHT, DARK, {"exposure": 2.0}, None])
    tags = [t for t in data.get("tags", []) if rng.random() < 0.8]
    tags += rng.sample(TAGS, rng.randint(0, 2))
    data["tags"] = tags
    faces = [f for f in data.get("faces", []) if rng.random() < 0.8]
    for entry in faces:
        if rng.random() < 0.3:
            entry["name"] = rng.choice(NAMES)
    for _ in range(rng.randint(0, 2)):
        entry = face(rng.choice([0.1, 0.11, 0.4, 0.7]), rng.choice(NAMES + [""]))
        if rng.random() < 0.3:
            entry["hidden"] = True
        if rng.random() < 0.3:
            entry["not"] = rng.sample(NAMES, 1)
        faces.append(entry)
    data["faces"] = faces
    return m.encode(data)


def swap(answers: dict) -> dict:
    return {part: (THEIRS if side == MINE else MINE) for part, side in answers.items()}


@pytest.mark.parametrize("seed", range(300))
def test_both_devices_work_out_the_same_result(seed):
    rng = random.Random(seed)
    base = random_doc(rng)
    near = json.loads(base) if base else None
    mine, theirs = random_doc(rng, near), random_doc(rng, near)
    here, there = merge(base, mine, theirs), merge(base, theirs, mine)
    assert here.content == there.content
    assert [c.part for c in here.clashes] == [c.part for c in there.clashes]
    for a, b in zip(here.clashes, there.clashes):
        assert sorted((box, x, y) for box, x, y in a.names) == sorted((box, y, x) for box, x, y in b.names)
    # with every clash answered the same way round, still the same, and nothing is left to ask
    answers = {c.part: rng.choice([MINE, THEIRS]) for c in here.clashes}
    done, mirrored = merge(base, mine, theirs, answers), merge(base, theirs, mine, swap(answers))
    assert done.clashes == () and mirrored.clashes == ()
    assert done.content == mirrored.content
    # combining again with the result changes nothing
    assert merge(base, done.content, done.content).content == done.content
    assert merge(mine, done.content, mine).content == done.content
