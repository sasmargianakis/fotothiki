"""What one device remembers between syncs (docs/design/storage-sync.md, section 4)."""

import random
import sqlite3

import pytest

from fotothiki.core.storagesync import records as rec
from fotothiki.core.storagesync.records import FILE, FOLDER, Header, Record, content_hash
from fotothiki.core.storagesync.scan import CLASH, UNREADABLE, Found, Problem
from fotothiki.core.storagesync.state import Base, State, StateError

from test_storagesync_records import A, B, PHOTO, file, fold, simulate

ME = "0123456789abcdef"


@pytest.fixture
def state(tmp_path):
    state = State(tmp_path / "state.sqlite")
    state.put("device", ME)
    yield state
    state.close()


def fields(path, data=b"one", **more) -> dict:
    return {"path": path, "kind": FILE, "hash": content_hash(data), "size": len(data), **more}


def test_it_keeps_what_it_is_told_across_a_restart(tmp_path):
    first = State(tmp_path / "s.sqlite")
    first.put("device", ME)
    first.put("library", "ab" * 16)
    first.set_base(Base(PHOTO, FILE, f"{A}:1:1", "c" * 64, 5, 5, 123, True, "", b"{}"))
    first.close()
    again = State(tmp_path / "s.sqlite")
    assert again.device == ME and again.library == "ab" * 16
    assert again.base(PHOTO) == Base(PHOTO, FILE, f"{A}:1:1", "c" * 64, 5, 5, 123, True, "", b"{}")
    assert again.base("other.jpg") is None and again.base_count() == 1
    again.put("library", None)
    assert again.library == ""
    again.close()


def test_a_damaged_or_newer_database_is_refused_in_plain_words(tmp_path):
    (tmp_path / "bad.sqlite").write_bytes(b"this is not a database at all, not even close" * 10)
    with pytest.raises(StateError):
        State(tmp_path / "bad.sqlite")
    state = State(tmp_path / "new.sqlite")
    state.put("schema", "99")
    state.close()
    with pytest.raises(StateError):
        State(tmp_path / "new.sqlite")


def test_a_change_is_whole_or_not_at_all(state):
    with pytest.raises(RuntimeError):
        with state:
            state.set_base(Base("a.jpg", FILE, f"{A}:1:1"))
            state.put("x", "1")
            raise RuntimeError("killed")
    assert state.base("a.jpg") is None and state.get("x") is None


@pytest.mark.parametrize("seed", range(25))
def test_the_records_read_give_the_same_current_versions_as_the_reference(state, seed):
    files = simulate(seed)
    expected = fold(files)
    waiting = list(files)
    random.Random(seed).shuffle(waiting)
    while waiting:
        left = [item for item in waiting if not state.apply(*item)]
        assert len(left) < len(waiting)
        waiting = left
    assert state.cursors() == expected.cursors
    assert list(state.remote_paths()) == sorted(expected.paths)
    for path, found in expected.paths.items():
        assert state.current(path) == found
    assert not any(state.apply(*item) for item in files)  # nothing is taken in twice


def test_the_walk_result_and_what_could_not_be_seen(state):
    state.start_walk()
    state.add_found(Found("2024", True, 0, 1, "2024"), None)
    state.add_found(Found("2024/IMG.JPG", False, 10, 2, "2024/IMG.JPG"), "a" * 64)
    state.add_problem(Problem("2024/img.jpg", CLASH, False))
    state.add_problem(Problem("locked", UNREADABLE, True))
    assert state.disk("2024/IMG.JPG").hash == "a" * 64 and state.disk("2024").is_dir
    assert state.disk("nothing") is None and state.disk_count() == 2 and state.disk_inside("2024") == 1
    assert state.disk_with_fold("2024/img.jpg") == ["2024/IMG.JPG"] and state.disk_with_fold("2024/IMG.JPG") == []
    assert state.is_unknown("locked") and state.is_unknown("locked/a/b.jpg") and state.is_unknown("2024/img.jpg")
    assert not state.is_unknown("2024/img.jpg/x") and not state.is_unknown("2024/IMG.JPG")
    assert not state.is_unknown("locked2/a.jpg") and not state.is_unknown("lock")
    state.start_walk()
    assert state.disk_count() == 0 and state.problems() == []
    state.add_problem(Problem("", UNREADABLE, True))  # the library folder itself
    assert state.is_unknown("anything/at/all.jpg")


def test_only_paths_where_something_happened_are_looked_at(state):
    same = Base("same.jpg", FILE, f"{A}:1:1", "a" * 64, 3, 3, 10)
    state.set_base(same)
    state.set_base(Base("edited.jpg", FILE, f"{A}:1:2", "b" * 64, 3, 3, 10))
    state.set_base(Base("deleted.jpg", FILE, f"{A}:1:3", "c" * 64, 3, 3, 10))
    state.set_base(Base("changed-there.jpg", FILE, f"{A}:1:4", "d" * 64, 3, 3, 10))
    state.set_base(Base("folder", FOLDER, f"{A}:1:5"))
    records = [
        file(f"{A}:1:1", "same.jpg", b"1"),
        file(f"{A}:1:2", "edited.jpg", b"2"),
        file(f"{A}:1:3", "deleted.jpg", b"3"),
        file(f"{A}:1:4", "changed-there.jpg", b"4"),
        Record(f"{A}:1:5", "folder", FOLDER),
        file(f"{A}:1:6", "new-there.jpg", b"6"),
        rec.Record(f"{A}:1:7", "long-gone.jpg", rec.GONE),
    ]
    assert state.apply(Header(A, 1), records)
    assert state.apply(Header(B, 1, {A: 1}), [file(f"{B}:1:1", "changed-there.jpg", b"new", prev=(f"{A}:1:4",))])
    state.start_walk()
    for name, content in (("same.jpg", "a" * 64), ("edited.jpg", "e" * 64), ("changed-there.jpg", "d" * 64)):
        state.add_found(Found(name, False, 3, 10, name), content)
    state.add_found(Found("new-here.jpg", False, 3, 10, "new-here.jpg"), None)
    state.add_found(Found("folder", True, 0, 10, "folder"), None)
    assert list(state.changed_paths()) == [
        "changed-there.jpg",
        "deleted.jpg",
        "edited.jpg",
        "new-here.jpg",
        "new-there.jpg",
    ]


def test_moved_from_candidates_are_files_of_that_size_no_longer_on_disk(state):
    state.set_base(Base("old/a.ARW", FILE, f"{A}:1:1", "a" * 64, 500, 500, 1))
    state.set_base(Base("old/b.ARW", FILE, f"{A}:1:2", "b" * 64, 500, 500, 1))
    state.set_base(Base("old/c.ARW", FILE, f"{A}:1:3", "c" * 64, 501, 501, 1))
    state.start_walk()
    state.add_found(Found("old/b.ARW", False, 500, 1, "old/b.ARW"), "b" * 64)
    assert [b.path for b in state.gone_from_disk(500)] == ["old/a.ARW"]
    assert state.base_inside("old") == 3 and state.base_inside("ol") == 0


# ---------------------------------------------------------------------------
# Changes waiting for their record
# ---------------------------------------------------------------------------
def test_base_moves_only_together_with_the_written_record_file(state):
    assert state.next_log(1.0) is None
    state.apply(Header(A, 1), [file(f"{A}:1:1", "old.jpg", b"old")])
    state.queue(fields("new.jpg", b"new"), Base("new.jpg", FILE, "", content_hash(b"new"), 3, 3, 77))
    state.queue({"path": "old.jpg", "kind": rec.GONE, "prev": [f"{A}:1:1"]}, None)
    state.set_base(Base("old.jpg", FILE, f"{A}:1:1", content_hash(b"old"), 3, 3, 5))
    assert state.waiting() == 2 and state.base("new.jpg") is None

    number, raw = state.next_log(50.0)
    assert number == 1
    assert state.next_log(99.0) == (number, raw)  # asked again (after a kill): the very same file
    header, made = rec.decode(raw)
    assert header == Header(ME, 1, {A: 1}, 50.0)
    assert [r.id for r in made] == [f"{ME}:1:1", f"{ME}:1:2"] and made[1].prev == (f"{A}:1:1",)
    assert state.base("new.jpg") is None and state.base("old.jpg") is not None  # not yet

    assert state.log_written() == made
    assert state.base("new.jpg") == Base("new.jpg", FILE, f"{ME}:1:1", content_hash(b"new"), 3, 3, 77)
    assert state.base("old.jpg") is None
    assert state.current("new.jpg") == [made[0]] and state.current("old.jpg") == [made[1]]
    assert state.cursors() == {A: 1, ME: 1} and state.waiting() == 0
    assert state.next_log(60.0) is None and state.log_written() == []

    state.queue(fields("new.jpg", b"newer", prev=[f"{ME}:1:1"]), Base("new.jpg", FILE, "", content_hash(b"newer"), 5))
    number, raw = state.next_log(70.0)
    assert number == 2 and rec.decode(raw)[0].seen == {A: 1}


def test_a_path_changed_twice_before_its_record_is_written_gets_two_records_in_a_row(state):
    state.queue(fields("a.jpg", b"one"), Base("a.jpg", FILE, "", content_hash(b"one"), 3))
    state.queue(fields("a.jpg", b"two!"), Base("a.jpg", FILE, "", content_hash(b"two!"), 4))
    _number, raw = state.next_log(1.0)
    made = rec.decode(raw)[1]
    assert made[1].prev == (made[0].id,)
    state.log_written()
    assert [r.id for r in state.current("a.jpg")] == [made[1].id] and state.base("a.jpg").entry == made[1].id


def test_a_base_that_must_not_agree_keeps_its_entry_and_a_settings_file_keeps_its_content(state):
    state.queue(fields("q.jpg", b"theirs"), Base("q.jpg", FILE, f"{A}:9:9", content_hash(b"mine"), 4), agree=False)
    state.queue(
        fields("d/.fotothiki/q.jpg.json", b"{}", inline="{}"),
        Base("d/.fotothiki/q.jpg.json", FILE, "", content_hash(b"{}"), 2, content=b"{}"),
    )
    state.next_log(1.0)
    made = state.log_written()
    assert state.base("q.jpg").entry == f"{A}:9:9" and state.current("q.jpg") == [made[0]]
    assert state.base("d/.fotothiki/q.jpg.json").content == b"{}" and made[1].inline == "{}"


def test_many_waiting_changes_are_written_in_files_of_limited_size(state, monkeypatch):
    from fotothiki.core.storagesync import state as module

    monkeypatch.setattr(module, "LOG_BATCH", 3)
    for n in range(7):
        state.queue(fields(f"{n}.jpg", b"x"), Base(f"{n}.jpg", FILE, "", content_hash(b"x"), 1))
    sizes = []
    while (item := state.next_log(1.0)) is not None:
        sizes.append(len(rec.decode(item[1])[1]))
        state.log_written()
    assert sizes == [3, 3, 1] and state.base_count() == 7 and state.cursors() == {ME: 3}


# ---------------------------------------------------------------------------
# Unfinished local steps, and questions
# ---------------------------------------------------------------------------
def test_unfinished_local_steps_are_remembered_until_done(state):
    one = state.note("place", "a.jpg", {"temp": "a.jpg.x.fotothiki-part", "hash": "a" * 64})
    two = state.note("temp", "b.jpg", {"temp": "b.jpg.y.fotothiki-part"})
    assert [(seq, action, path) for seq, action, path, _data in state.noted()] == [
        (one, "place", "a.jpg"),
        (two, "temp", "b.jpg"),
    ]
    state.done(one)
    assert [seq for seq, *_rest in state.noted()] == [two]


def test_questions_stay_until_they_no_longer_apply_and_keep_their_answer(state):
    state.ask("conflict", "a.jpg", {"mine": "x"}, 10.0)
    state.ask("conflict", "b.jpg", {"mine": "y"}, 11.0)
    assert state.answer("conflict", "a.jpg", "mine") and not state.answer("conflict", "zzz.jpg", "mine")
    state.ask("conflict", "a.jpg", {"mine": "x2"}, 99.0)  # seen again by the next sync
    question = state.question("conflict", "a.jpg")
    assert (question.data, question.created, question.answer) == ({"mine": "x2"}, 10.0, "mine")
    state.close_questions_except({("conflict", "a.jpg")})
    assert [q.path for q in state.questions()] == ["a.jpg"]
    state.close_question("conflict", "a.jpg")
    assert state.questions() == [] and state.question("conflict", "a.jpg") is None


def test_the_database_is_an_ordinary_sqlite_file_with_the_tables_of_the_design(tmp_path):
    State(tmp_path / "s.sqlite").close()
    tables = {row[0] for row in sqlite3.connect(tmp_path / "s.sqlite").execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"base", "remote", "cursors", "journal", "questions"} <= tables
