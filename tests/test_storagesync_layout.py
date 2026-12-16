"""Names on the storage and the format file (docs/design/storage-sync.md, section 2)."""

import json

import pytest

from fotothiki.core.storage.base import AREA, HELD, clean_path
from fotothiki.core.storagesync import layout
from fotothiki.core.storagesync.layout import FormatInfo, LayoutError, NewerFormat

DEVICE = "0123456789abcdef"
HASH = "ab" + "0" * 62


def test_ids_are_random_and_recognised():
    a, b = layout.new_device_id(), layout.new_device_id()
    assert a != b and layout.is_device_id(a) and layout.is_device_id(b)
    lib = layout.new_library_id()
    assert layout.is_library_id(lib) and not layout.is_device_id(lib) and not layout.is_library_id(a)
    assert not layout.is_device_id("../../etc") and not layout.is_device_id(None)


def test_every_name_of_ours_is_inside_the_area_and_a_clean_path():
    names = [
        layout.FORMAT_FILE,
        layout.device_file(DEVICE),
        layout.log_folder(DEVICE),
        layout.log_file(DEVICE, 42),
        layout.index_folder(DEVICE),
        layout.staging_folder(DEVICE),
        layout.held_batch("20261212T101500Z", DEVICE),
        layout.preview_file(HASH),
        layout.thumb_file(HASH),
        layout.thumb_file(HASH, "0a1b2c3d4e5f"),
        layout.SCRATCH,
    ]
    for name in names:
        assert clean_path(name) == name
        assert layout.is_ours(name)
    assert layout.held_batch("20261212T101500Z", DEVICE).startswith(HELD + "/")


def test_the_library_is_not_ours():
    assert layout.is_ours(AREA)
    for path in ("", "2024/Crete/IMG_1.ARW", ".fotothiki/IMG_1.ARW.json", ".fotothiki-storage2/x", ".fotothiki-held/x"):
        assert not layout.is_ours(path)


def test_record_file_names_sort_by_number_and_read_back():
    assert layout.log_file(DEVICE, 42) == f"{AREA}/log/{DEVICE}/00000042.jsonl.gz"
    assert layout.log_file(DEVICE, 9) < layout.log_file(DEVICE, 10) < layout.log_file(DEVICE, 100)
    assert layout.log_number("00000042.jsonl.gz") == 42
    for other in ("42.jsonl.gz", "00000000.jsonl.gz", "00000042.jsonl", "0000004x.jsonl.gz", "x00000042.jsonl.gz", ""):
        assert layout.log_number(other) is None


@pytest.mark.parametrize("number", [0, -1, 100_000_000, 1.5, "7", True])
def test_a_record_file_number_out_of_range_is_refused(number):
    with pytest.raises(LayoutError):
        layout.log_file(DEVICE, number)


@pytest.mark.parametrize("device", ["", "abc", "0123456789ABCDEF", "0123456789abcde/", "../../../etc/passwd", None])
def test_a_bad_device_id_never_becomes_a_path(device):
    for make in (layout.device_file, layout.log_folder, layout.index_folder, layout.staging_folder):
        with pytest.raises(LayoutError):
            make(device)
    with pytest.raises(LayoutError):
        layout.held_batch("20261212T101500Z", device)


def test_holding_batches_are_named_by_utc_time_and_device():
    name = layout.held_batch("20261212T101500Z", DEVICE).rsplit("/", 1)[1]
    assert layout.parse_batch(name) == ("20261212T101500Z", DEVICE)
    for other in ("2026-12-12_101500", "20261212T101500Z", f"20261212T101500_{DEVICE}", "incoming", ""):
        assert layout.parse_batch(other) is None
    with pytest.raises(LayoutError):
        layout.held_batch("2026-12-12_101500", DEVICE)


def test_previews_and_thumbnails_are_named_by_the_originals_fingerprint():
    assert layout.preview_file(HASH) == f"{AREA}/previews/ab/{HASH}.png"
    assert layout.preview_fingerprint(layout.preview_file(HASH)) == HASH
    assert layout.preview_fingerprint(f"{AREA}/previews/cd/{HASH}.png") is None
    assert layout.preview_fingerprint(f"{AREA}/previews/ab/{HASH}.jpg") is None
    assert layout.thumb_file(HASH) == f"{AREA}/thumbs/ab/{HASH}.jpg"
    assert layout.thumb_file(HASH, "0a1b2c3d4e5f") == f"{AREA}/thumbs/ab/{HASH}.0a1b2c3d4e5f.jpg"
    for bad in ("", "abc", HASH.upper(), HASH + "0", "../" + HASH[3:]):
        with pytest.raises(LayoutError):
            layout.preview_file(bad)
    with pytest.raises(LayoutError):
        layout.thumb_file(HASH, "../x")


def test_format_file_round_trip():
    info = FormatInfo(layout.new_library_id(), "2026-12-12T10:15:00Z")
    assert FormatInfo.decode(info.encode()) == info
    assert json.loads(info.encode())["format"] == layout.FORMAT


def test_a_newer_format_is_refused_with_its_own_error():
    raw = json.dumps({"format": layout.FORMAT + 1, "library_id": layout.new_library_id()}).encode()
    with pytest.raises(NewerFormat):
        FormatInfo.decode(raw)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"format": 1}',
        b'{"format": "1", "library_id": "00000000000000000000000000000000"}',
        b'{"format": 0, "library_id": "00000000000000000000000000000000"}',
        b'{"format": true, "library_id": "00000000000000000000000000000000"}',
        b'{"format": 1, "library_id": "short"}',
    ],
)
def test_a_format_file_that_is_not_ours_is_refused(raw):
    with pytest.raises(LayoutError) as caught:
        FormatInfo.decode(raw)
    assert not isinstance(caught.value, NewerFormat)


def test_a_batch_name_tells_when_it_was_begun_by_its_devices_clock():
    name = layout.held_batch("20261212T101500Z", "0123456789abcdef").rsplit("/", 1)[1]
    assert layout.batch_time(name) == 1797070500.0
    assert layout.batch_time("20261341T101500Z_0123456789abcdef") is None  # no such date
    assert layout.batch_time("not-a-batch") is None
