from link_support import link_dir

from fotothiki.core import library


def scanned(folder, recursive=False):
    return [p.name for p in library.scan_photos(folder, recursive)]


def touch(root, *names):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def test_hidden_files_and_folders_are_skipped(tmp_path):
    touch(tmp_path, "a.jpg", ".hidden.jpg", ".cache/b.jpg", "notes.txt")
    (tmp_path / "visible").mkdir()
    (tmp_path / ".git").mkdir()
    assert scanned(tmp_path, True) == ["a.jpg"]
    assert [p.name for p in library.list_subfolders(tmp_path)] == ["visible"]


def test_extensions_are_case_insensitive(tmp_path):
    touch(tmp_path, "a.ARW", "b.JpG", "c.jpeg", "d.doc")
    assert scanned(tmp_path) == ["a.ARW", "b.JpG", "c.jpeg"]


def test_recursive_versus_flat(tmp_path):
    touch(tmp_path, "top.jpg", "sub/inner.jpg", "sub/deeper/leaf.arw")
    assert scanned(tmp_path) == ["top.jpg"]
    assert scanned(tmp_path, True) == ["inner.jpg", "leaf.arw", "top.jpg"]


def test_recursive_scan_does_not_reenter_the_same_folder_through_links(tmp_path, monkeypatch):
    child = tmp_path / "album"
    child.mkdir()
    (child / "a.jpg").touch()
    for name in ("back", "again"):
        link_dir(child / name, tmp_path)
    real = library.os.scandir
    visits = []

    def bounded(folder):
        visits.append(folder)
        assert len(visits) <= 2
        return real(folder)

    with monkeypatch.context() as patch:
        patch.setattr(library.os, "scandir", bounded)
        assert scanned(tmp_path, True) == ["a.jpg"]
    assert visits == [tmp_path, child]


def test_package_folders_are_skipped(tmp_path):
    touch(tmp_path, "Photos.photoslibrary/x.jpg", "Some.app/y.jpg", "real/z.jpg")
    assert [p.name for p in library.list_subfolders(tmp_path)] == ["real"]
    assert scanned(tmp_path, True) == ["z.jpg"]
    assert not library.has_subfolders(tmp_path / "real")


def test_sorting_is_case_insensitive_by_name(tmp_path):
    touch(tmp_path, "b.jpg", "A.jpg", "c.jpg")
    for name in ("Zeta", "alpha", "Beta"):
        (tmp_path / name).mkdir()
    assert scanned(tmp_path) == ["A.jpg", "b.jpg", "c.jpg"]
    assert [p.name for p in library.list_subfolders(tmp_path)] == ["alpha", "Beta", "Zeta"]


def test_missing_folder_lists_nothing(tmp_path):
    missing = tmp_path / "nope"
    assert library.scan_photos(missing) == []
    assert library.list_subfolders(missing) == []
    assert not library.has_subfolders(missing)


def photo(name, mtime=0, size=1):
    from pathlib import Path

    path = Path("/x") / name
    return library.PhotoInfo(path, path.stem, library.format_label(path), mtime, size)


def test_scan_photos_reports_metadata(tmp_path):
    touch(tmp_path, "b.JPEG", "a.ARW")
    (tmp_path / "a.ARW").write_bytes(b"12345")
    found = library.scan_photos(tmp_path)
    assert [(p.stem, p.format, p.size) for p in found] == [("a", "ARW", 5), ("b", "JPG", 0)]
    assert found[0].mtime_ns == (tmp_path / "a.ARW").stat().st_mtime_ns
    assert found[0].path == tmp_path / "a.ARW"


def test_filter_is_case_insensitive_on_file_name():
    photos = [photo("DSC0341.ARW"), photo("img_9.jpg"), photo("DSC0342.ARW")]
    assert [p.name for p in library.filter_photos(photos, "dsc034")] == ["DSC0341.ARW", "DSC0342.ARW"]
    assert [p.name for p in library.filter_photos(photos, ".JPG")] == ["img_9.jpg"]
    assert library.filter_photos(photos, "") == photos
    assert library.filter_photos(photos, "zzz") == []


def test_sort_by_name_both_directions():
    photos = [photo("b.jpg"), photo("A.jpg"), photo("c.jpg")]
    assert [p.name for p in library.sort_photos(photos, "name", False)] == ["A.jpg", "b.jpg", "c.jpg"]
    assert [p.name for p in library.sort_photos(photos, "name", True)] == ["c.jpg", "b.jpg", "A.jpg"]


def test_sort_by_date_breaks_ties_by_name():
    photos = [photo("c.jpg", 5), photo("a.jpg", 9), photo("b.jpg", 5), photo("d.jpg", 1)]
    assert [p.name for p in library.sort_photos(photos, "date", False)] == ["d.jpg", "b.jpg", "c.jpg", "a.jpg"]
    assert [p.name for p in library.sort_photos(photos, "date", True)] == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]


def test_sort_by_type_breaks_ties_by_name():
    photos = [photo("z.jpg"), photo("b.ARW"), photo("a.jpg"), photo("a.ARW")]
    assert [p.name for p in library.sort_photos(photos, "type", False)] == ["a.ARW", "b.ARW", "a.jpg", "z.jpg"]
    assert [p.name for p in library.sort_photos(photos, "type", True)] == ["a.jpg", "z.jpg", "a.ARW", "b.ARW"]


def test_sort_rejects_unknown_key():
    import pytest

    with pytest.raises(ValueError):
        library.sort_photos([], "size")


def test_day_folders_sort_by_their_date_not_by_the_day_of_the_month():
    names = ["15-01-2027 Late", "03-12-2026 Harbour walk", "20-11-2026", "03-12-2026", "Zebra", "2026-12-01 iso"]
    ordered = sorted(names, key=library.folder_sort_key)
    assert ordered == ["20-11-2026", "2026-12-01 iso", "03-12-2026", "03-12-2026 Harbour walk",
                       "15-01-2027 Late", "Zebra"]


def test_other_folder_names_sort_as_before():
    # impossible dates and digits after the year are not dates: they keep their plain-text place
    assert library.folder_sort_key("99-13-2026 x") == "99-13-2026 x"
    assert library.folder_sort_key("12-34-5678") == "12-34-5678"
    assert library.folder_sort_key("03-12-20267") == "03-12-20267"
    assert library.folder_sort_key("Alpha") == "alpha"


def test_list_subfolders_orders_day_folders_by_date(tmp_path):
    for name in ("03-12-2026 Harbour walk", "28-11-2026", "01-01-2027", "Misc"):
        (tmp_path / name).mkdir()
    assert [p.name for p in library.list_subfolders(tmp_path)] == [
        "28-11-2026", "03-12-2026 Harbour walk", "01-01-2027", "Misc"]


def test_the_sync_holding_folder_is_never_listed_or_scanned(tmp_path):
    touch(tmp_path, "Trip/a.jpg", ".fotothiki-held/2026-12-06_224105/Trip/b.jpg", ".fotothiki-held/incoming/c.jpg")
    assert [p.name for p in library.list_subfolders(tmp_path)] == ["Trip"]
    assert scanned(tmp_path, True) == ["a.jpg"]
    only_held = tmp_path / "Other"
    touch(only_held, ".fotothiki-held/x/d.jpg")
    assert not library.has_subfolders(only_held)
