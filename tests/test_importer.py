import json
import os
import threading
from datetime import date, datetime
from pathlib import Path

import pytest
from import_support import fake_raw, jpeg_with_date, make_card
from link_support import is_link, link_file
from fotothiki.core import importer
from fotothiki.core.importer import CardFile, Ledger


def card_file(path, taken: datetime, size=100):
    """A CardFile; the file is created (``size`` bytes of 'c') when it does not exist yet."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"c" * size)
    return CardFile(path, size, taken)


# ---- date taken ---------------------------------------------------------------------------

def test_date_taken_from_jpeg_exif(tmp_path):
    p = tmp_path / "a.JPG"
    jpeg_with_date(p, "2026:12:03 14:05:06")
    os.utime(p, (1, 1))  # an old modification time must not win
    assert importer.date_taken(p) == datetime(2026, 12, 3, 14, 5, 6)


@pytest.mark.parametrize("endian", ["<", ">"])
def test_date_taken_from_tiff_based_raw(tmp_path, endian):
    p = tmp_path / "DSC01234.ARW"
    fake_raw(p, "2026:03:04 05:06:07", endian)
    os.utime(p, (1, 1))
    assert importer.date_taken(p) == datetime(2026, 3, 4, 5, 6, 7)


def test_date_taken_falls_back_to_the_modification_time(tmp_path):
    p = tmp_path / "plain.jpg"
    jpeg_with_date(p, None)
    mtime = datetime(2025, 7, 8, 9, 10, 11).timestamp()
    os.utime(p, (mtime, mtime))
    assert importer.date_taken(p) == datetime(2025, 7, 8, 9, 10, 11)


@pytest.mark.parametrize("bad", ["0000:00:00 00:00:00", "garbage garbage garb", ""])
def test_a_bad_exif_date_falls_back_to_the_modification_time(tmp_path, bad):
    p = tmp_path / "x.ARW"
    fake_raw(p, bad)
    mtime = datetime(2024, 1, 2, 3, 4, 5).timestamp()
    os.utime(p, (mtime, mtime))
    assert importer.date_taken(p) == datetime(2024, 1, 2, 3, 4, 5)


def test_a_file_that_is_not_an_image_does_not_raise(tmp_path):
    p = tmp_path / "broken.jpg"
    p.write_bytes(b"\x00" * 10)
    mtime = datetime(2024, 1, 2, 3, 4, 5).timestamp()
    os.utime(p, (mtime, mtime))
    assert importer.date_taken(p) == datetime(2024, 1, 2, 3, 4, 5)


# ---- scanning ------------------------------------------------------------------------------

def test_find_dcim_ignores_case_and_returns_none_without_it(tmp_path):
    card = tmp_path / "c"
    (card / "dcim").mkdir(parents=True)
    assert importer.find_dcim(card).name == "dcim"
    other = tmp_path / "d"
    (other / "PRIVATE").mkdir(parents=True)
    assert importer.find_dcim(other) is None
    assert importer.find_dcim(tmp_path / "missing") is None


def test_scan_finds_photos_only_inside_dcim(tmp_path):
    card = make_card(tmp_path)
    dcim = card / "DCIM"
    jpeg_with_date(dcim / "100MSDCF" / "DSC00001.JPG", "2026:12:02 10:00:00")
    fake_raw(dcim / "100MSDCF" / "DSC00001.ARW", "2026:12:02 10:00:00")
    jpeg_with_date(dcim / "101MSDCF" / "DSC00002.jpg", "2026:12:03 11:00:00")
    for junk in ("100MSDCF/C0001.MP4", "100MSDCF/C0001M01.XML", "100MSDCF/MOV.MOV", "100MSDCF/a.MTS",
                 "100MSDCF/b.m2ts", "100MSDCF/c.avi", "100MSDCF/d.THM", "100MSDCF/.hidden.JPG",
                 "100MSDCF/._DSC00001.JPG"):
        (dcim / junk).write_bytes(b"x")
    jpeg_with_date(card / "PRIVATE" / "AVF_INFO" / "stray.jpg", "2026:01:01 00:00:00")
    jpeg_with_date(card / "AVF_INFO" / "stray2.jpg", "2026:01:01 00:00:00")
    found = importer.scan_card(dcim)
    assert sorted(f.name for f in found) == ["DSC00001.ARW", "DSC00001.JPG", "DSC00002.jpg"]
    assert found[-1].taken == datetime(2026, 12, 3, 11, 0, 0)
    assert all(f.size > 0 for f in found)


def test_scan_of_300_files_is_fast(tmp_path):
    import time

    dcim = make_card(tmp_path) / "DCIM" / "100MSDCF"
    for i in range(150):
        jpeg_with_date(dcim / f"DSC{i:05d}.JPG", f"2026:12:03 10:{i % 60:02d}:00")
        fake_raw(dcim / f"DSC{i:05d}.ARW", f"2026:12:03 10:{i % 60:02d}:00", payload=50_000)
    start = time.monotonic()
    found = importer.scan_card(tmp_path / "card" / "DCIM")
    assert len(found) == 300
    assert time.monotonic() - start < 3


def test_scan_can_be_cancelled(tmp_path):
    dcim = make_card(tmp_path) / "DCIM"
    jpeg_with_date(dcim / "100MSDCF" / "a.jpg", None)
    stop = threading.Event()
    stop.set()
    assert importer.scan_card(dcim, stop) == []


# ---- the ledger ----------------------------------------------------------------------------

def test_ledger_remembers_by_name_size_and_date(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    f = card_file(tmp_path / "DSC1.ARW", datetime(2026, 12, 3, 10), 500)
    assert not ledger.has(f)
    ledger.add(f)
    ledger.save()
    again = Ledger(tmp_path / "ledger.json")
    assert again.has(f)
    assert not again.has(card_file(tmp_path / "DSC1.ARW", datetime(2026, 12, 3, 10), 501))  # another size
    assert not again.has(card_file(tmp_path / "DSC1.ARW", datetime(2026, 12, 3, 11), 500))  # another time
    assert again.has(card_file(tmp_path / "other-folder" / "DSC1.ARW", datetime(2026, 12, 3, 10), 500))


def test_ledger_same_key_different_content_is_not_imported(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    taken = datetime(2026, 12, 3, 10)
    one = card_file(tmp_path / "a" / "DSC1.ARW", taken, 500)
    two = card_file(tmp_path / "b" / "DSC1.ARW", taken, 500)
    two.path.write_bytes(b"d" * 500)
    ledger.add(one)
    assert ledger.has(one) and not ledger.has(two)
    assert ledger.contains("DSC1.ARW", 500, taken)  # the key alone is known
    ledger.add(two)
    ledger.save()
    again = Ledger(tmp_path / "ledger.json")
    assert again.has(one) and again.has(two)
    one.path.unlink()
    assert not again.has(one)  # unreadable: offered again


def test_ledger_ignores_the_middle_of_large_files_but_not_the_ends(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    taken = datetime(2026, 12, 3, 10)
    size = 400_000
    a = tmp_path / "a.ARW"
    a.write_bytes(b"x" * size)
    ledger.add(CardFile(a, size, taken))
    b = tmp_path / "b" / "a.ARW"
    b.parent.mkdir()
    b.write_bytes(b"x" * (size - 1) + b"y")  # the last byte differs
    assert not ledger.has(CardFile(b, size, taken))


def test_a_version_1_ledger_still_loads_and_counts(tmp_path):
    path = tmp_path / "ledger.json"
    taken = datetime(2026, 12, 3, 10)
    f = card_file(tmp_path / "DSC1.ARW", taken, 500)
    key = importer._ledger_key("DSC1.ARW", 500, taken)
    path.write_text(json.dumps({"version": 1, "imported": [key]}))
    ledger = Ledger(path)
    assert len(ledger) == 1 and ledger.has(f)
    other = card_file(tmp_path / "x" / "DSC1.ARW", taken, 500)
    other.path.write_bytes(b"z" * 500)
    assert ledger.has(other)  # a legacy entry has no fingerprint: the key decides, as before


def test_a_saved_ledger_is_version_2_and_keeps_every_key_for_older_versions(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = Ledger(path)
    taken = datetime(2026, 12, 3, 10)
    f = card_file(tmp_path / "DSC1.ARW", taken, 500)
    ledger.add(f)
    ledger.save()
    data = json.loads(path.read_text())
    key = importer._ledger_key("DSC1.ARW", 500, taken)
    assert data["version"] == 2 and data["imported"] == [key]
    assert len(data["digests"][key]) == 1
    assert Ledger(path).has(f)


def test_adding_a_file_that_cannot_be_read_records_nothing(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json")
    ledger.add(CardFile(tmp_path / "gone.ARW", 10, datetime(2026, 1, 1)))
    assert len(ledger) == 0


def test_ledger_survives_a_damaged_file_and_defaults_to_the_config_folder(tmp_path, config_dir):
    bad = tmp_path / "ledger.json"
    bad.write_text("{not json")
    assert len(Ledger(bad)) == 0
    assert Ledger().path == config_dir / importer.LEDGER_NAME


def test_split_imported(tmp_path):
    ledger = Ledger(tmp_path / "l.json")
    a = card_file(tmp_path / "a.jpg", datetime(2026, 1, 1, 1))
    b = card_file(tmp_path / "b.jpg", datetime(2026, 1, 1, 2))
    ledger.add(a)
    assert importer.split_imported([a, b], ledger) == ([b], [a])


# ---- the plan -------------------------------------------------------------------------------

def cf(tmp_path, name, taken, size=10, folder="100MSDCF"):
    return card_file(tmp_path / "card" / "DCIM" / folder / name, taken, size)


def test_names_of_day_folders():
    d = date(2026, 12, 3)
    assert importer.day_folder_name(d) == "03-12-2026"
    assert importer.day_folder_name(d, "  Harbour   walk ") == "03-12-2026 Harbour walk"
    assert importer.day_folder_name(d, 'a/b:c*?"<>|') == "03-12-2026 a b c"
    assert importer.day_folder_name(d, "..") == "03-12-2026"


def test_plan_groups_by_day_and_layout(tmp_path):
    base = tmp_path / "Photos"
    files = [cf(tmp_path, "A.JPG", datetime(2026, 12, 2, 23, 59)), cf(tmp_path, "B.JPG", datetime(2026, 12, 3, 0, 1)),
             cf(tmp_path, "C.JPG", datetime(2026, 12, 3, 9))]
    plan = importer.plan_import(files, base, "year_day", {date(2026, 12, 3): "Harbour walk"})
    assert [d.folder for d in plan.days] == [base / "2026" / "02-12-2026", base / "2026" / "03-12-2026 Harbour walk"]
    assert [len(d.files) for d in plan.days] == [1, 2]
    assert plan.count == 3 and plan.size == 30
    flat = importer.plan_import(files, base, "day", {date(2026, 12, 3): "Harbour walk"})
    assert [d.folder for d in flat.days] == [base / "02-12-2026", base / "03-12-2026 Harbour walk"]
    with pytest.raises(ValueError):
        importer.plan_import(files, base, "weird")


def test_plan_skips_files_already_in_the_day_folder(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "A.JPG").write_bytes(b"c" * 10)        # same name, size and contents: already imported
    (folder / "b.jpg").write_bytes(b"x" * 99)        # same name (any case), other size: a different photo
    files = [cf(tmp_path, "A.JPG", datetime(2026, 12, 3, 9), 10), cf(tmp_path, "B.JPG", datetime(2026, 12, 3, 10), 10)]
    plan = importer.plan_import(files, base)
    assert plan.skipped == 1
    assert [p.target.name for p in plan.files] == ["B-2.JPG"]


def test_same_name_and_size_but_other_contents_is_imported_as_a_new_file(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "A.ARW").write_bytes(b"x" * 10)
    (folder / "A.JPG").write_bytes(b"j" * 10)
    raw = cf(tmp_path, "A.ARW", datetime(2026, 12, 3, 9), 10)   # same size, other bytes
    jpg = cf(tmp_path, "A.JPG", datetime(2026, 12, 3, 9), 10)
    jpg.path.write_bytes(b"j" * 10)                               # this one really is the same
    plan = importer.plan_import([raw, jpg], base)
    assert plan.skipped == 1
    assert [p.target.name for p in plan.files] == ["A-2.ARW"]
    report = importer.run_import(plan, None)
    assert report.imported == 1 and not report.failed
    assert (folder / "A.ARW").read_bytes() == b"x" * 10
    assert (folder / "A-2.ARW").read_bytes() == b"c" * 10


def test_raw_and_jpeg_keep_one_stem_when_only_the_raw_differs(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "A.ARW").write_bytes(b"x" * 10)
    raw = cf(tmp_path, "A.ARW", datetime(2026, 12, 3, 9), 10)
    jpg = cf(tmp_path, "A.JPG", datetime(2026, 12, 3, 9), 10)
    plan = importer.plan_import([raw, jpg], base)
    assert sorted(p.target.name for p in plan.files) == ["A-2.ARW", "A-2.JPG"]


def test_an_unreadable_card_file_is_not_skipped(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "A.JPG").write_bytes(b"c" * 10)
    gone = CardFile(tmp_path / "card" / "A.JPG", 10, datetime(2026, 12, 3, 9))  # does not exist
    plan = importer.plan_import([gone], base)
    assert plan.skipped == 0 and [p.target.name for p in plan.files] == ["A-2.JPG"]


def test_a_genuine_repeat_is_skipped_and_reported_as_imported_before(tmp_path):
    card = card_with_photos(tmp_path, 2)
    files = importer.scan_card(card / "DCIM")
    base = tmp_path / "Photos"
    ledger = Ledger(tmp_path / "ledger.json")
    importer.run_import(importer.plan_import(files, base), ledger)
    ledger.save()
    plan = importer.plan_import(files, base)
    assert plan.count == 0 and plan.skipped == 2
    new, old = importer.split_imported(files, Ledger(tmp_path / "ledger.json"))
    assert new == [] and len(old) == 2


def test_name_clash_gets_a_number_before_the_extension(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "DSC01234.JPG").write_bytes(b"other camera")
    (folder / "DSC01234-2.JPG").write_bytes(b"other camera again")
    plan = importer.plan_import([cf(tmp_path, "DSC01234.JPG", datetime(2026, 12, 3, 9), 5)], base)
    assert [p.target.name for p in plan.files] == ["DSC01234-3.JPG"]


def test_raw_and_jpeg_pair_stay_together_when_one_clashes(tmp_path):
    base = tmp_path / "Photos"
    folder = base / "2026" / "03-12-2026"
    folder.mkdir(parents=True)
    (folder / "DSC01234.JPG").write_bytes(b"someone else's")  # only the JPEG name is taken
    t = datetime(2026, 12, 3, 9)
    plan = importer.plan_import([cf(tmp_path, "DSC01234.ARW", t, 50), cf(tmp_path, "DSC01234.JPG", t, 5)], base)
    assert sorted(p.target.name for p in plan.files) == ["DSC01234-2.ARW", "DSC01234-2.JPG"]


def test_two_card_folders_with_the_same_file_name_do_not_overwrite_each_other(tmp_path):
    base = tmp_path / "Photos"
    t = datetime(2026, 12, 3, 9)
    files = [cf(tmp_path, "DSC00001.JPG", t, 10, "100MSDCF"), cf(tmp_path, "DSC00001.JPG", t, 11, "101MSDCF"),
             cf(tmp_path, "DSC00001.ARW", t, 12, "100MSDCF")]
    plan = importer.plan_import(files, base)
    names = sorted(p.target.name for p in plan.files)
    assert names == ["DSC00001-2.JPG", "DSC00001.ARW", "DSC00001.JPG"]
    assert len({p.target for p in plan.files}) == 3


@pytest.mark.parametrize("existing", [False, True])
def test_raw_takes_the_jpeg_from_its_own_card_folder(tmp_path, existing):
    base = tmp_path / "Photos"
    t = datetime(2026, 12, 3, 9)
    other = cf(tmp_path, "X.JPG", t, 10, "100MSDCF")
    raw = cf(tmp_path, "X.ARW", t, 50, "101MSDCF")
    jpeg = cf(tmp_path, "X.JPG", t, 11, "101MSDCF")
    folder = importer.day_folder(base, t.date())
    if existing:
        folder.mkdir(parents=True)
        (folder / "X.JPG").write_bytes(b"already here")
    plan = importer.plan_import([other, jpeg, raw], base)
    stem = "X-2" if existing else "X"
    assert {p.source.path: p.target for p in plan.files} == {
        raw.path: folder / f"{stem}.ARW",
        jpeg.path: folder / f"{stem}.JPG",
        other.path: folder / ("X-3.JPG" if existing else "X-2.JPG"),
    }


@pytest.mark.parametrize("already_there", [False, True])
def test_unrelated_raw_and_jpeg_cannot_share_a_destination_stem(tmp_path, already_there):
    base = tmp_path / "Photos"
    t = datetime(2026, 12, 3, 9)
    jpeg = cf(tmp_path, "X.JPG", t, 10, "100MSDCF")
    raw = cf(tmp_path, "X.ARW", t, 50, "101MSDCF")
    folder = importer.day_folder(base, t.date())
    if already_there:
        folder.mkdir(parents=True)
        (folder / "X.JPG").write_bytes(jpeg.path.read_bytes())
    plan = importer.plan_import([jpeg, raw], base)
    assert plan.skipped == int(already_there)
    report = importer.run_import(plan, None)
    assert not report.failed
    assert {p.stem for p in folder.iterdir()} == {"X", "X-2"}


def test_plan_changes_nothing_on_disk(tmp_path):
    base = tmp_path / "Photos"
    importer.plan_import([cf(tmp_path, "A.JPG", datetime(2026, 12, 3, 9))], base)
    assert not base.exists()


# ---- copying --------------------------------------------------------------------------------

def card_with_photos(tmp_path, count=4):
    dcim = make_card(tmp_path) / "DCIM" / "100MSDCF"
    for i in range(count):
        taken = f"2026:12:0{2 + i % 2} 10:{i:02d}:00"
        fake_raw(dcim / f"DSC{i:05d}.ARW", taken, payload=3_000_000)
        os.utime(dcim / f"DSC{i:05d}.ARW", (1_700_000_000 + i, 1_700_000_000 + i))
    return tmp_path / "card"


def test_copy_writes_the_files_keeps_mtime_and_remembers_them(tmp_path):
    card = card_with_photos(tmp_path)
    before = {p: p.read_bytes() for p in (card / "DCIM").rglob("*.ARW")}
    files = importer.scan_card(card / "DCIM")
    base = tmp_path / "Photos"
    plan = importer.plan_import(files, base, "year_day", {date(2026, 12, 2): "Day one"})
    ledger = Ledger(tmp_path / "ledger.json")
    seen = []
    report = importer.run_import(plan, ledger, progress=lambda *a: seen.append(a))
    assert report.imported == 4 and not report.failed and not report.cancelled
    assert [d.name for d in report.folders] == ["02-12-2026 Day one", "03-12-2026"]
    for planned in plan.files:
        assert planned.target.read_bytes() == before[planned.source.path]
        assert planned.target.stat().st_mtime == planned.source.path.stat().st_mtime
    assert not list(base.rglob("*" + importer.PART_SUFFIX))
    assert {p: p.read_bytes() for p in (card / "DCIM").rglob("*.ARW")} == before  # the card is untouched
    last = seen[-1]
    assert last[0] == 4 and last[1] == 4 and last[2] == last[3] == plan.size
    assert all(a[2] <= a[3] for a in seen)
    # saved: a second run offers nothing
    again = Ledger(tmp_path / "ledger.json")
    new, old = importer.split_imported(files, again)
    assert new == [] and len(old) == 4


def test_importing_the_same_card_twice_copies_nothing_the_second_time(tmp_path):
    card = card_with_photos(tmp_path)
    base, ledger_path = tmp_path / "Photos", tmp_path / "ledger.json"
    files = importer.scan_card(card / "DCIM")
    importer.run_import(importer.plan_import(files, base), Ledger(ledger_path))
    new, _old = importer.split_imported(files, Ledger(ledger_path))
    assert new == []
    # without the ledger (it was lost) the identical files in the day folders are recognised
    plan = importer.plan_import(files, base)
    assert plan.count == 0 and plan.skipped == 4


def test_cancel_leaves_no_partial_files(tmp_path):
    card = card_with_photos(tmp_path, 4)
    files = importer.scan_card(card / "DCIM")
    base = tmp_path / "Photos"
    plan = importer.plan_import(files, base)
    cancel = threading.Event()
    ledger = Ledger(tmp_path / "ledger.json")

    def stop_in_the_middle(done, total, bytes_done, bytes_total, target):
        if done == 1 and bytes_done > plan.files[0].source.size + 100_000:  # inside the second file
            cancel.set()

    report = importer.run_import(plan, ledger, progress=stop_in_the_middle, cancel=cancel)
    assert report.cancelled and report.imported == 1
    left = sorted(p.name for p in base.rglob("*") if p.is_file())
    assert left == [report.copied[0].name]
    assert len(Ledger(tmp_path / "ledger.json")) == 1  # only what really arrived is remembered


def test_cancel_before_the_start_copies_nothing(tmp_path):
    card = card_with_photos(tmp_path, 2)
    plan = importer.plan_import(importer.scan_card(card / "DCIM"), tmp_path / "Photos")
    cancel = threading.Event()
    cancel.set()
    report = importer.run_import(plan, None, cancel=cancel)
    assert report.cancelled and report.imported == 0
    assert not (tmp_path / "Photos").exists()


def test_a_file_that_cannot_be_read_is_reported_and_the_rest_go_on(tmp_path):
    card = card_with_photos(tmp_path, 3)
    files = importer.scan_card(card / "DCIM")
    plan = importer.plan_import(files, tmp_path / "Photos")
    victim = plan.files[1].source.path
    victim.unlink()
    report = importer.run_import(plan, Ledger(tmp_path / "l.json"))
    assert report.imported == 2 and [p for p, _msg in report.failed] == [victim]
    assert not list((tmp_path / "Photos").rglob("*" + importer.PART_SUFFIX))


def test_an_existing_target_is_never_overwritten(tmp_path):
    card = card_with_photos(tmp_path, 1)
    files = importer.scan_card(card / "DCIM")
    plan = importer.plan_import(files, tmp_path / "Photos")
    target = plan.files[0].target
    target.parent.mkdir(parents=True)
    target.write_bytes(b"appeared after the plan")
    report = importer.run_import(plan, None)
    assert report.imported == 0 and len(report.failed) == 1
    assert target.read_bytes() == b"appeared after the plan"


def test_a_file_that_appears_at_the_target_while_copying_is_not_overwritten(tmp_path):
    card = card_with_photos(tmp_path, 2)
    files = importer.scan_card(card / "DCIM")
    base = tmp_path / "Photos"
    plan = importer.plan_import(files, base)
    first = plan.files[0]
    ledger = Ledger(tmp_path / "ledger.json")
    planted = []

    def plant(done, total, bytes_done, bytes_total, target):
        if target == first.target and not planted:
            first.target.write_bytes(b"someone else's file")
            planted.append(True)

    report = importer.run_import(plan, ledger, progress=plant)
    assert planted
    assert first.target.read_bytes() == b"someone else's file"
    assert [p for p, _msg in report.failed] == [first.source.path]
    assert "already in" in report.failed[0][1]
    assert report.imported == 1
    assert not list(base.rglob("*" + importer.PART_SUFFIX))
    assert not ledger.has(first.source) and ledger.has(plan.files[1].source)
    ledger.save()
    # the next import offers it again, now under a new name
    again = importer.plan_import(files, base)
    assert [p.source for p in again.files] == [first.source]
    assert again.files[0].target.name != first.target.name
    assert "-2" in again.files[0].target.stem
    report2 = importer.run_import(again, Ledger(tmp_path / "ledger.json"))
    assert report2.imported == 1 and not report2.failed
    assert again.files[0].target.read_bytes() == first.source.path.read_bytes()
    assert first.target.read_bytes() == b"someone else's file"


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_import_leaves_an_original_linked_at_the_old_temp_name_untouched(tmp_path, link):
    src = tmp_path / "a.jpg"
    src.write_bytes(b"card")
    target = tmp_path / "out" / src.name
    target.parent.mkdir()
    original = target.parent / "other.jpg"
    original.write_bytes(b"original")
    old_temp = target.with_name("." + target.name + importer.PART_SUFFIX)
    if link == "symlink":
        link_file(old_temp, original)
    else:
        old_temp.hardlink_to(original)

    assert importer._copy_one(src, target, threading.Event(), lambda n: None)
    assert original.read_bytes() == b"original"
    assert old_temp.samefile(original)
    assert not is_link(target) and target.read_bytes() == src.read_bytes()


def test_concurrent_imports_never_share_a_temporary_file(tmp_path):
    first, second = tmp_path / "first.jpg", tmp_path / "second.jpg"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    target = tmp_path / "out.jpg"

    def finish_second(n):
        assert importer._copy_one(second, target, threading.Event(), lambda n: None)

    with pytest.raises(FileExistsError):
        importer._copy_one(first, target, threading.Event(), finish_second)
    assert target.read_bytes() == b"second"
    assert not list(tmp_path.glob("*" + importer.PART_SUFFIX))


def test_a_failed_publish_leaves_no_reservation_or_temp_file(tmp_path, monkeypatch):
    src = tmp_path / "a.jpg"
    src.write_bytes(b"data")
    target = tmp_path / "out" / "a.jpg"
    target.parent.mkdir()

    def boom(*_a):
        raise OSError("disk gone")

    monkeypatch.setattr(importer, "publish_new", boom)
    with pytest.raises(OSError):
        importer._copy_one(src, target, threading.Event(), lambda n: None)
    assert list(target.parent.iterdir()) == []


def test_while_a_file_is_copied_nothing_is_visible_that_a_sync_would_carry(tmp_path):
    """Review #35: no empty file under the final name, and the unfinished one has a name no sync carries, so a
    program killed at this point leaves nothing the storage sync or Unison would pick up."""
    from fotothiki.core import neversync

    src = tmp_path / "a.jpg"
    src.write_bytes(b"x" * (5 * 1024 * 1024))
    target = tmp_path / "out" / "a.jpg"
    target.parent.mkdir()
    seen = []

    def watch(n):
        seen.append(sorted(p.name for p in target.parent.iterdir()))

    importer._copy_one(src, target, threading.Event(), watch)
    assert len(seen) >= 2
    for names in seen:
        assert "a.jpg" not in names  # the final name is not there until the copy is whole
        carried = [n for n in names if not neversync.is_never_synced(n, storage=True) and not neversync.is_never_synced(n)]
        assert carried == []
    assert [p.name for p in target.parent.iterdir()] == ["a.jpg"] and target.read_bytes() == src.read_bytes()


def test_an_earlier_versions_leftover_is_not_synced_either():
    from fotothiki.core import neversync

    assert neversync.is_never_synced(".a.jpg.lrimport-part") and neversync.is_never_synced(".a.jpg.lrimport-part", storage=True)


# ---- eject ----------------------------------------------------------------------------------

class Runner:
    def __init__(self, results):
        self.results, self.calls = list(results), []

    def __call__(self, cmd, **_kw):
        self.calls.append(cmd)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result

        class Done:
            returncode, stdout, stderr = result

        return Done()


def test_eject_on_macos_uses_diskutil():
    run = Runner([(0, "", "")])
    assert importer.eject_card("/Volumes/CARD", "darwin", run) == (True, "")
    assert run.calls == [["diskutil", "eject", str(Path("/Volumes/CARD"))]]


def test_eject_on_linux_unmounts_then_powers_off(monkeypatch):
    monkeypatch.setattr(importer, "_device_for_mount", lambda _m: "/dev/sdb1")
    run = Runner([(0, "", ""), (0, "", "")])
    assert importer.eject_card("/media/u/CARD", "linux", run) == (True, "")
    assert run.calls == [["udisksctl", "unmount", "-b", "/dev/sdb1"], ["udisksctl", "power-off", "-b", "/dev/sdb1"]]


def test_eject_on_linux_falls_back_to_gio(monkeypatch):
    monkeypatch.setattr(importer, "_device_for_mount", lambda _m: "/dev/sdb1")
    run = Runner([FileNotFoundError(), (0, "", "")])
    assert importer.eject_card("/media/u/CARD", "linux", run) == (True, "")
    assert run.calls[1][:3] == ["gio", "mount", "-e"]


def test_eject_failure_is_a_message_not_an_exception(monkeypatch):
    monkeypatch.setattr(importer, "_device_for_mount", lambda _m: "")
    run = Runner([(1, "", "Error ejecting\nTarget is busy")])
    ok, message = importer.eject_card("/media/u/CARD", "linux", run)
    assert not ok and "busy" in message
    ok, message = importer.eject_card("/x", "darwin", Runner([OSError("no diskutil")]))
    assert not ok and "no diskutil" in message
    assert importer.eject_card("/x", "win32", Runner([]))[0] is False


def test_power_off_failure_after_unmount_is_still_a_success(monkeypatch):
    monkeypatch.setattr(importer, "_device_for_mount", lambda _m: "/dev/sdb1")
    run = Runner([(0, "", ""), (1, "", "not authorized")])
    ok, message = importer.eject_card("/media/u/CARD", "linux", run)
    assert ok and "removed" in message


# ---- text -------------------------------------------------------------------------------------

def test_date_range_text():
    d = date
    assert importer.date_range_text(d(2026, 12, 3), d(2026, 12, 3)) == "3 Dec 2026"
    assert importer.date_range_text(d(2026, 12, 2), d(2026, 12, 3)) == "2 – 3 Dec 2026"
    assert importer.date_range_text(d(2026, 11, 28), d(2026, 12, 3)) == "28 Nov – 3 Dec 2026"
    assert importer.date_range_text(d(2025, 12, 28), d(2026, 1, 3)) == "28 Dec 2025 – 3 Jan 2026"
    assert importer.date_range_text(d(2026, 12, 3), d(2026, 12, 2)) == "2 – 3 Dec 2026"


def test_size_text():
    assert importer.size_text(3_100_000_000) == "3.1 GB"
    assert importer.size_text(420_000_000) == "420 MB"
    assert importer.size_text(12_000) == "12 KB"
    assert importer.size_text(1_600_000_000, unit_of=3_100_000_000) == "1.6"
