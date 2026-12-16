"""Change records: the file format and the one rule (docs/design/storage-sync.md, sections 1 and 2)."""

import gzip
import json
import random

import pytest

from fotothiki.core.storage.base import Stamp
from fotothiki.core.storagesync import layout, records
from fotothiki.core.storagesync.layout import NewerFormat
from fotothiki.core.storagesync.records import (
    FILE,
    FOLDER,
    GONE,
    INDEX,
    BadRecords,
    Header,
    Record,
    Versions,
    agreed,
    content_hash,
    covers,
    decode,
    encode,
    iter_decode,
    make_id,
    parse_id,
    ready,
    same_content,
    supersede,
)

A = "aaaaaaaaaaaaaaaa"
B = "bbbbbbbbbbbbbbbb"
C = "cccccccccccccccc"
H1 = content_hash(b"one")
H2 = content_hash(b"two")
PHOTO = "2024/Κρήτη/IMG_0412.ARW"


def file(record_id, path=PHOTO, data=b"one", **more) -> Record:
    return Record(record_id, path, FILE, hash=content_hash(data), size=len(data), **more)


def gone(record_id, path=PHOTO, **more) -> Record:
    return Record(record_id, path, GONE, **more)


# ---------------------------------------------------------------------------
# Ids, records, headers
# ---------------------------------------------------------------------------
def test_ids_read_back():
    assert parse_id(make_id(A, 42, 7)) == (A, 42, 7)


@pytest.mark.parametrize("bad", ["", "x", f"{A}:0:1", f"{A}:1:0", f"{A}:1", f"{A.upper()}:1:1", f"{A}:1:1:1", None, 5])
def test_a_bad_id_is_refused(bad):
    with pytest.raises(BadRecords):
        parse_id(bad)


def test_a_full_record_survives_json():
    text = '{"version": 1, "tags": ["θάλασσα"]}'
    raw = text.encode("utf-8")
    record = Record(
        make_id(A, 3, 1),
        "2024/Κρήτη/.fotothiki/IMG_0412.ARW.json",
        FILE,
        hash=content_hash(raw),
        size=len(raw),
        mtime=1_765_000_000.5,
        at=1_765_000_100.0,
        prev=(make_id(B, 1, 4), make_id(C, 2, 2)),
        moved_from="2023/old/.fotothiki/IMG_0412.ARW.json",
        stamp=Stamp(len(raw), "etag-1"),
        inline=text,
    )
    assert Record.from_json(json.loads(json.dumps(record.to_json()))) == record
    moved = gone(make_id(A, 3, 2), moved_to="2025/new/IMG_0412.ARW", prev=(make_id(A, 1, 1),), at=5.0)
    assert Record.from_json(moved.to_json()) == moved
    folder = Record(make_id(A, 3, 3), "2025/new", FOLDER)
    assert Record.from_json(folder.to_json()) == folder
    assert set(folder.to_json()) == {"id", "path", "kind"}  # nothing that is not needed


@pytest.mark.parametrize(
    "change",
    [
        {"path": ""},
        {"path": "/abs"},
        {"path": "a/../b"},
        {"path": "a//b"},
        {"path": ".fotothiki-storage/log/x"},
        {"path": ".fotothiki-storage"},
        {"path": "\u03b9\u0308\u0301.jpg"},  # not NFC: iota with its two accents as separate characters
        {"path": None},
        {"kind": "link"},
        {"kind": None},
        {"hash": "abc"},
        {"hash": H1.upper()},
        {"size": -1},
        {"size": 1.5},
        {"size": True},
        {"mtime": "yesterday"},
        {"mtime": float("nan")},
        {"at": None},
        {"prev": ["nonsense"]},
        {"prev": "x"},
        {"prev": [make_id(A, 1, 1)]},  # itself
        {"prev": [make_id(B, 1, 1), make_id(B, 1, 1)]},
        {"from": PHOTO},  # from its own path
        {"from": "../x"},
        {"to": "somewhere/else"},  # a file cannot have moved away
        {"stamp": {"size": -1, "tag": "t"}},
        {"stamp": {"tag": "t"}},
        {"stamp": "etag"},
        {"stamp": {"size": 3, "tag": 5}},
        {"inline": "not the content"},
        {"inline": 5},
        {"id": "nonsense"},
    ],
)
def test_a_damaged_file_record_is_refused(change):
    data = file(make_id(A, 1, 1)).to_json()
    data.update(change)
    with pytest.raises(BadRecords):
        Record.from_json(data)


@pytest.mark.parametrize(
    "change",
    [{"hash": H1}, {"size": 3}, {"mtime": 1.0}, {"stamp": {"size": 0, "tag": ""}}, {"from": "a/b"}, {"to": PHOTO}],
)
def test_something_gone_has_no_content_and_no_origin(change):
    data = gone(make_id(A, 1, 1)).to_json()
    data.update(change)
    with pytest.raises(BadRecords):
        Record.from_json(data)


def test_a_record_must_be_an_object():
    for bad in ([], "x", None, 5):
        with pytest.raises(BadRecords):
            Record.from_json(bad)


def test_inline_content_must_match_the_fingerprint_and_fit():
    text = "x" * (records.MAX_INLINE + 1)
    raw = text.encode()
    with pytest.raises(BadRecords):
        Record(make_id(A, 1, 1), "a/.fotothiki/b.json", FILE, hash=content_hash(raw), size=len(raw), inline=text)
    with pytest.raises(BadRecords):
        Record(make_id(A, 1, 1), "a/.fotothiki/b.json", FILE, hash=H1, size=4, inline="one")  # wrong size


@pytest.mark.parametrize(
    "change",
    [
        {"device": "x"},
        {"device": None},
        {"kind": "other"},
        {"number": 0},  # a record file starts at 1
        {"number": -1},
        {"number": "1"},
        {"seen": {"x": 1}},
        {"seen": {B: -1}},
        {"seen": {B: 1.5}},
        {"seen": [B]},
        {"seen": {A: 3}},  # its own writer
        {"written": "now"},
        {"format": 0},
        {"format": "1"},
    ],
)
def test_a_damaged_header_is_refused(change):
    data = Header(A, 1, {B: 2}, 10.0).to_json()
    data.update(change)
    with pytest.raises(BadRecords):
        Header.from_json(data)


def test_an_index_header_has_no_number_and_may_list_its_writer():
    header = Header(A, 0, {A: 3, B: 2}, 10.0, INDEX)
    assert Header.from_json(header.to_json()) == header
    with pytest.raises(BadRecords):
        Header(A, 1, {}, 0.0, INDEX)


def test_a_newer_format_is_refused_with_its_own_error():
    data = Header(A, 1).to_json()
    data["format"] = layout.FORMAT + 1
    with pytest.raises(NewerFormat):
        Header.from_json(data)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def some_records():
    return [
        file(make_id(A, 2, 1), mtime=5.0, at=6.0),
        gone(make_id(A, 2, 2), "2024/old.jpg", prev=(make_id(B, 1, 1),)),
        Record(make_id(A, 2, 3), "2024/new folder", FOLDER),
    ]


def test_a_file_round_trips_and_is_the_same_bytes_every_time():
    header = Header(A, 2, {B: 1}, 99.0)
    raw = encode(header, some_records())
    assert raw == encode(header, some_records())
    assert decode(raw) == (header, some_records())
    assert raw[:2] == b"\x1f\x8b"  # plain gzip: readable with any tool
    first = json.loads(gzip.decompress(raw).split(b"\n")[0])
    assert first["device"] == A and first["number"] == 2


def test_names_are_kept_as_text_not_escaped():
    raw = encode(Header(A, 1), [file(make_id(A, 1, 1))])
    assert "Κρήτη".encode("utf-8") in gzip.decompress(raw)


def test_a_record_file_holds_only_its_own_devices_records_numbered_by_line():
    header = Header(A, 2)
    for wrong in (make_id(B, 2, 1), make_id(A, 3, 1), make_id(A, 2, 2)):
        with pytest.raises(BadRecords):
            encode(header, [file(wrong)])
    # and a file that claims it anyway is refused when read
    lines = [json.dumps(header.to_json()), json.dumps(file(make_id(B, 2, 1)).to_json())]
    with pytest.raises(BadRecords):
        decode(gzip.compress(("\n".join(lines) + "\n").encode()))


def test_an_index_file_holds_records_of_any_device():
    header = Header(A, 0, {A: 2, B: 1}, 0.0, INDEX)
    found = [file(make_id(B, 1, 1)), gone(make_id(A, 2, 2), "x.jpg")]
    assert decode(encode(header, found)) == (header, found)


def test_reading_in_small_pieces_gives_the_same():
    header = Header(A, 2, {B: 1}, 99.0)
    raw = encode(header, some_records())
    for step in (1, 2, 7, 64):
        pieces = [raw[i : i + step] for i in range(0, len(raw), step)]
        assert list(iter_decode(pieces)) == [header, *some_records()]


def test_every_cut_of_a_file_is_refused():
    raw = encode(Header(A, 2, {B: 1}, 99.0), some_records())
    for cut in range(len(raw)):
        with pytest.raises(BadRecords):
            decode(raw[:cut])


def test_damage_is_refused():
    raw = encode(Header(A, 2), some_records())
    for bad in (b"", b"not gzip at all", raw + b"x", raw + raw, gzip.compress(b""), gzip.compress(b"\n")):
        with pytest.raises(BadRecords):
            decode(bad)
    with pytest.raises(BadRecords):
        decode(gzip.compress(b'{"not": "a header"}\n'))
    with pytest.raises(BadRecords):  # a last line without its end
        decode(gzip.compress(json.dumps(Header(A, 2).to_json()).encode()))
    with pytest.raises(BadRecords):
        decode(gzip.compress(json.dumps(Header(A, 2).to_json()).encode() + b"\n{broken\n"))
    with pytest.raises(BadRecords):
        decode(gzip.compress(b"x" * (records.MAX_LINE + 2)))


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
def test_a_new_version_replaces_the_one_it_names():
    v1 = file(make_id(A, 1, 1))
    v2 = file(make_id(B, 1, 1), data=b"two", prev=(v1.id,))
    assert supersede([], v1) == [v1]
    assert supersede([v1], v2) == [v2]
    assert agreed([v2]) == v2


def test_two_changes_made_from_the_same_version_both_stay():
    v1 = file(make_id(A, 1, 1))
    from_b = file(make_id(B, 1, 1), data=b"two", prev=(v1.id,))
    from_c = file(make_id(C, 1, 1), data=b"three", prev=(v1.id,))
    one_way = supersede(supersede([v1], from_b), from_c)
    other_way = supersede(supersede([v1], from_c), from_b)
    assert one_way == other_way == [from_b, from_c]
    assert agreed(one_way) is None


def test_an_answer_replaces_both():
    from_b = file(make_id(B, 1, 1), data=b"two")
    from_c = file(make_id(C, 1, 1), data=b"three")
    answer = file(make_id(B, 2, 1), data=b"two", prev=(from_b.id, from_c.id))
    assert supersede([from_b, from_c], answer) == [answer]


def test_the_same_record_twice_changes_nothing():
    v1 = file(make_id(A, 1, 1))
    assert supersede([v1], v1) == [v1]


def test_a_record_made_from_a_version_no_longer_known_stands_beside_the_current_one():
    # v1 was replaced by v2 and dropped from an index; a late record made from v1 is a conflict with v2
    v2 = file(make_id(B, 1, 1), data=b"two", prev=(make_id(A, 1, 1),))
    late = file(make_id(C, 1, 1), data=b"three", prev=(make_id(A, 1, 1),))
    assert supersede([v2], late) == [v2, late]


def test_versions_of_different_paths_are_not_mixed():
    with pytest.raises(ValueError):
        supersede([file(make_id(A, 1, 1), "a.jpg")], file(make_id(B, 1, 1), "b.jpg"))


def test_versions_that_say_the_same_agree():
    same_b = file(make_id(B, 1, 1), data=b"merged")
    same_c = file(make_id(C, 1, 1), data=b"merged")
    assert same_content(same_b, same_c)
    assert agreed([same_c, same_b]) == same_b  # the same one whichever order
    assert agreed([gone(make_id(B, 1, 1)), gone(make_id(C, 1, 1), moved_to="x/y.ARW")]) is not None
    assert agreed([gone(make_id(B, 1, 1)), same_c]) is None
    assert agreed([Record(make_id(B, 1, 1), "d", FOLDER), Record(make_id(C, 1, 1), "d", FOLDER)]) is not None
    assert agreed([]) is None
    assert not same_content(file(make_id(B, 1, 1)), Record(make_id(C, 1, 1), PHOTO, FOLDER))


def test_ready_needs_the_devices_own_order_and_everything_its_writer_had_read():
    assert ready(Header(A, 1), {})
    assert not ready(Header(A, 2), {})  # its first file is not in yet
    assert not ready(Header(A, 1), {A: 1})  # already in
    assert not ready(Header(A, 1, {B: 2}), {B: 1})
    assert ready(Header(A, 1, {B: 2}), {B: 2})
    assert ready(Header(A, 1, {B: 2}), {B: 5})
    with pytest.raises(ValueError):
        ready(Header(A, 0, {}, 0.0, INDEX), {})


def test_versions_refuses_a_file_twice_and_out_of_order():
    versions = Versions()
    first = (Header(A, 1), [file(make_id(A, 1, 1))])
    second = (Header(A, 2), [file(make_id(A, 2, 1), data=b"two", prev=(make_id(A, 1, 1),))])
    assert not versions.apply(*second)
    assert versions.apply(*first)
    assert not versions.apply(*first)
    assert versions.apply(*second)
    assert [r.id for r in versions.current(PHOTO)] == [make_id(A, 2, 1)]
    assert versions.cursors == {A: 2}
    with pytest.raises(ValueError):
        versions.apply(Header(A, 0, {}, 0.0, INDEX), [])
    with pytest.raises(ValueError):
        versions.load_index(Header(A, 3), [])


def simulate(seed: int):
    """Three devices change a few paths, sometimes without reading the others first. Returns the record files
    in the order they were written."""
    rng = random.Random(seed)
    devices = [A, B, C]
    views = {d: Versions() for d in devices}
    numbers = dict.fromkeys(devices, 0)
    written: list[tuple[Header, list[Record]]] = []
    paths = [f"p{i}.jpg" for i in range(4)]

    def read_all(device: str) -> None:
        moved = True
        while moved:
            moved = any(views[device].apply(h, r) for h, r in written)

    for step in range(40):
        device = rng.choice(devices)
        if rng.random() < 0.7:
            read_all(device)
        view = views[device]
        numbers[device] += 1
        number = numbers[device]
        found = []
        for line, path in enumerate(rng.sample(paths, rng.randint(1, 3)), start=1):
            prev = tuple(r.id for r in view.current(path))
            if rng.random() < 0.2 and prev:
                found.append(gone(make_id(device, number, line), path, prev=prev, at=float(step)))
            else:
                data = f"{device}-{step}-{rng.randint(0, 2)}".encode()
                found.append(file(make_id(device, number, line), path, data, prev=prev, at=float(step)))
        seen = {d: n for d, n in view.cursors.items() if d != device}
        item = (Header(device, number, seen, float(step)), found)
        assert view.apply(*item)
        written.append(item)
    return written


def fold(files, rng=None) -> Versions:
    """Take every file in, in the given order (shuffled when ``rng`` is given), retrying what is not ready."""
    waiting = list(files)
    if rng is not None:
        rng.shuffle(waiting)
    versions = Versions()
    while waiting:
        left = [item for item in waiting if not versions.apply(*item)]
        assert len(left) < len(waiting), "some file never became ready"
        waiting = left
    return versions


@pytest.mark.parametrize("seed", range(25))
def test_the_order_files_arrive_in_does_not_matter(seed):
    files = simulate(seed)
    expected = fold(files)
    rng = random.Random(seed * 7919 + 1)
    for _ in range(10):
        other = fold(files, rng)
        assert other.paths == expected.paths
        assert other.cursors == expected.cursors


def test_the_made_up_histories_do_contain_conflicts():
    # otherwise the two tests around this one would prove nothing about them
    with_conflicts = [seed for seed in range(25) if fold(simulate(seed)).conflicts()]
    assert len(with_conflicts) >= 5


@pytest.mark.parametrize("seed", range(10))
def test_starting_from_an_index_gives_the_same_as_reading_everything(seed):
    files = simulate(seed)
    expected = fold(files)
    for cut in (0, len(files) // 3, len(files) // 2, len(files)):
        early = Versions()
        waiting = list(files[:cut])
        while waiting:  # the first ``cut`` files are a prefix in written order, so each becomes ready
            left = [item for item in waiting if not early.apply(*item)]
            if len(left) == len(waiting):
                break
            waiting = left
        header, found = early.index(A, now=1000.0)
        raw = encode(header, found)
        joined = Versions()
        read_header, read_records = decode(raw)
        joined.load_index(read_header, read_records)
        assert joined.paths == early.paths and joined.cursors == early.cursors
        rest = [item for item in files if item[0].number > joined.cursors.get(item[0].device, 0)]
        while rest:
            left = [item for item in rest if not joined.apply(*item)]
            assert len(left) < len(rest)
            rest = left
        assert joined.paths == expected.paths
        assert joined.cursors == expected.cursors


def test_the_index_forgets_what_is_long_gone_but_never_a_conflict():
    versions = Versions()
    versions.apply(
        Header(A, 1),
        [
            gone(make_id(A, 1, 1), "old.jpg", at=10.0),
            gone(make_id(A, 1, 2), "recent.jpg", at=900.0),
            file(make_id(A, 1, 3), "kept.jpg", at=10.0),
            gone(make_id(A, 1, 4), "fought.jpg", at=10.0),
        ],
    )
    versions.apply(Header(B, 1), [file(make_id(B, 1, 1), "fought.jpg", at=11.0)])
    assert versions.conflicts() == ["fought.jpg"]
    header, found = versions.index(A, now=1000.0, keep_gone=500.0)
    assert header.kind == INDEX and header.seen == {A: 1, B: 1} and header.number == 0
    assert sorted({r.path for r in found}) == ["fought.jpg", "kept.jpg", "recent.jpg"]
    assert len([r for r in found if r.path == "fought.jpg"]) == 2


def test_covers():
    assert covers({A: 3, B: 2}, {A: 3, B: 1})
    assert covers({A: 3, B: 2}, {})
    assert not covers({A: 3}, {A: 3, B: 1})
    assert not covers({A: 2, B: 2}, {A: 3})
