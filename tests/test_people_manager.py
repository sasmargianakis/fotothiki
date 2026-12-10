from pathlib import Path

from fotothiki.core import facetags, sidecar
from fotothiki.core.develop import EditSettings

from people_support import BOX_A, BOX_B, FakeFaces, make_people, make_photo, settle


def _library(tmp_path, state, count=4):
    root = tmp_path / "lib"
    photos = [make_photo(root / "a" / f"p{i}.jpg") for i in range(count)]
    state.add_root(root)
    return root, photos


def _move(photo: Path, target: Path) -> None:
    """Move a photo with its sidecar, as the app and a file manager's folder move do."""
    target.parent.mkdir(parents=True, exist_ok=True)
    old, new = sidecar.sidecar_path(photo), sidecar.sidecar_path(target)
    photo.rename(target)
    if old.exists():
        new.parent.mkdir(exist_ok=True)
        old.rename(new)


def test_look_name_guess_confirm_and_sidecar(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state)
    fake = FakeFaces({"p0.jpg": [(BOX_A, 1, 0), (BOX_B, 2, 0)], "p1.jpg": [(BOX_A, 1, 1)],
                      "p2.jpg": [(BOX_A, 2, 1)], "p3.jpg": []})
    people = make_people(state, fake)
    assert people.scan_state == "off"
    people.start_scan()
    settle(qapp, people)
    assert people.scan_state == "done" and people.scan_progress == (4, 4)
    assert sorted(fake.looked) == sorted(photos)

    faces = people.faces(photos[0])
    assert [f.name for f in faces] == ["", ""] and not people.people()
    first = next(f for f in faces if f.box == BOX_A)
    people.name_face(first.id, "  Maria ")
    assert [(p.name, p.photos, p.to_check) for p in people.people()] == [("Maria", 1, 1)]
    assert facetags.load(photos[0])[0].name == "Maria"
    guess = people.faces(photos[1])[0]
    assert (guess.name, guess.guess) == ("", "Maria")
    lists = people.person_photos("Maria")
    assert lists.confirmed == [photos[0]] and [p for p, _ in lists.guesses] == [photos[1]]

    people.confirm_photos([photos[1]], "Maria")
    assert [(p.photos, p.to_check) for p in people.people()] == [(2, 0)]
    assert facetags.load(photos[1])[0].name == "Maria"
    people.shutdown()


def test_refusing_hiding_and_clearing(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state, 2)
    fake = FakeFaces({"p0.jpg": [(BOX_A, 1, 0)], "p1.jpg": [(BOX_A, 1, 1), (BOX_B, 5, 0)]})
    people = make_people(state, fake)
    people.start_scan()
    settle(qapp, people)
    people.name_face(people.faces(photos[0])[0].id, "Maria")
    people.reject_photos([photos[1]], "Maria")
    assert people.person_photos("Maria").guesses == []
    assert facetags.load(photos[1])[0].rejected == ("Maria",)
    other = next(f for f in people.faces(photos[1]) if f.box == BOX_B)
    people.hide_face(other.id)
    assert [f.box for f in people.faces(photos[1])] == [BOX_A]
    people.clear_face(people.faces(photos[0])[0].id)
    assert not people.people() and facetags.load(photos[0]) == []
    assert not sidecar.sidecar_path(photos[0]).exists()
    people.shutdown()


def test_names_survive_an_edit_and_a_new_record(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state, 2)
    fake = FakeFaces({"p0.jpg": [(BOX_A, 1, 0)], "p1.jpg": [(BOX_A, 1, 1)]})
    people = make_people(state, fake)
    people.start_scan()
    settle(qapp, people)
    people.name_face(people.faces(photos[0])[0].id, "Maria")
    sidecar.save_edits(photos[0], EditSettings(exposure=20))
    assert facetags.load(photos[0])[0].name == "Maria"
    sidecar.save_edits(photos[0], EditSettings())  # back to no edits: the file stays for the name
    assert facetags.load(photos[0])[0].name == "Maria"
    people.shutdown()

    # another computer (or a lost cache): the names come back from the sidecars when the photos are looked at
    again = make_people(state, FakeFaces(fake.faces), index_file=tmp_path / "other.sqlite")
    settle(qapp, again)
    assert again.scan_state == "done"
    assert [(p.name, p.photos, p.to_check) for p in again.people()] == [("Maria", 1, 1)]
    again.shutdown()


def test_moved_renamed_and_gone_photos(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state, 3)
    fake = FakeFaces({f"p{i}.jpg": [(BOX_A, 1, i)] for i in range(3)})
    people = make_people(state, fake)
    people.start_scan()
    settle(qapp, people)
    for photo in photos:
        people.name_face(people.faces(photo)[0].id, "Maria")
    target = root / "b" / "p0.jpg"
    _move(photos[0], target)
    people.photos_moved([(photos[0], target)])
    assert target in people.person_photos("Maria").confirmed
    photos[1].unlink()
    people.photos_gone([photos[1]])
    assert len(people.person_photos("Maria").confirmed) == 2
    # moved outside the app: found again by name, size and date, without another look
    looked = len(fake.looked)
    outside = root / "c" / "p2.jpg"
    _move(photos[2], outside)
    state.refresh_folders()
    people._start_pass(None)
    settle(qapp, people)
    assert len(fake.looked) == looked
    assert outside in people.person_photos("Maria").confirmed
    people.shutdown()


def test_rename_merge_and_forget(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state, 3)
    fake = FakeFaces({"p0.jpg": [(BOX_A, 1, 0)], "p1.jpg": [(BOX_A, 2, 0)], "p2.jpg": [(BOX_A, 3, 0)]})
    people = make_people(state, fake)
    people.start_scan()
    settle(qapp, people)
    for photo, name in zip(photos, ("Maria", "Nikos", "Eleni")):
        people.name_face(people.faces(photo)[0].id, name)
    people.rename_person("Maria", "Mary")
    assert people.names() == ["Eleni", "Mary", "Nikos"] and facetags.load(photos[0])[0].name == "Mary"
    people.rename_person("Nikos", "mary")  # someone else's name: the two become one
    assert [(p.name, p.photos) for p in people.people()] == [("Eleni", 1), ("Mary", 2)]
    people.forget_person("Mary")
    assert people.names() == ["Eleni"] and facetags.load(photos[1]) == []
    people.shutdown()


def test_pause_and_request(qapp, state, tmp_path):
    root, photos = _library(tmp_path, state, 3)
    fake = FakeFaces({"p1.jpg": [(BOX_A, 1, 0)]})
    people = make_people(state, fake)
    assert people.photo_state(photos[1]) == "unknown"
    people.request(photos[1])  # the People tool opened on it: looked at although the look was never started
    settle(qapp, people)
    assert people.photo_state(photos[1]) == "ready" and fake.looked == [photos[1]]
    assert people.scan_state == "off"
    people.start_scan()
    people.pause_scan()
    assert people.scan_state == "paused" and state.people_scan_pref() == "paused"
    people.start_scan()
    settle(qapp, people)
    assert people.scan_state == "done" and len(fake.looked) == 3
    people.shutdown()
