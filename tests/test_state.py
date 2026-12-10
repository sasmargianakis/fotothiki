from fotothiki.state import AppState


def make_dirs(tmp_path, *names):
    dirs = []
    for name in names:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        dirs.append(d)
    return dirs


def test_roots_persist_across_instances(qapp, settings, tmp_path):
    a, b = make_dirs(tmp_path, "a", "b")
    state = AppState(settings)
    state.add_root(a)
    state.add_root(b)
    state.add_root(a)  # duplicate ignored
    assert AppState(settings).roots == [a, b]
    state.remove_root(a)
    assert AppState(settings).roots == [b]


def test_history_back_and_forward(state, tmp_path):
    a, b, c = make_dirs(tmp_path, "a", "b", "c")
    assert not state.can_go_back() and not state.can_go_forward()
    state.open_folder(a)
    assert not state.can_go_back()
    state.open_folder(b)
    state.open_folder(c)
    state.go_back()
    assert state.folder == b and state.can_go_forward()
    state.go_back()
    assert state.folder == a and not state.can_go_back()
    state.go_forward()
    assert state.folder == b


def test_new_navigation_clears_forward(state, tmp_path):
    a, b, c = make_dirs(tmp_path, "a", "b", "c")
    state.open_folder(a)
    state.open_folder(b)
    state.go_back()
    assert state.can_go_forward()
    state.open_folder(c)
    assert not state.can_go_forward()
    state.go_back()
    assert state.folder == a


def test_reopening_current_folder_is_not_history(state, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    state.open_folder(a)
    state.open_folder(a)
    assert not state.can_go_back()


def test_removing_root_of_open_folder_clears_it(state, tmp_path):
    root, other = make_dirs(tmp_path, "root", "other")
    nested = root / "x" / "y"
    nested.mkdir(parents=True)
    state.add_root(root)
    state.add_root(other)
    state.open_folder(other)
    state.open_folder(nested)
    seen = []
    state.folderChanged.connect(seen.append)
    state.remove_root(root)
    assert state.folder is None and seen == [None]
    assert not state.can_go_back() and not state.can_go_forward()


def test_removing_unrelated_root_keeps_folder(state, tmp_path):
    a, b = make_dirs(tmp_path, "a", "b")
    state.add_root(a)
    state.add_root(b)
    state.open_folder(a)
    state.remove_root(b)
    assert state.folder == a


def test_favorites_toggle_and_persist(qapp, settings, tmp_path):
    a, b = make_dirs(tmp_path, "a", "b")
    state = AppState(settings)
    state.toggle_favorite(a)
    state.toggle_favorite(b)
    assert state.is_favorite(a)
    assert AppState(settings).favorites == [a, b]
    state.toggle_favorite(a)
    assert not state.is_favorite(a)
    assert AppState(settings).favorites == [b]


def test_sort_thumbnail_size_and_selection(qapp, settings):
    from pathlib import Path

    from fotothiki import theme
    from fotothiki.state import AppState

    state = AppState(settings)
    assert (state.sort_key, state.sort_descending) == ("date", True)
    assert state.thumbnail_size == theme.THUMB_DEFAULT
    state.set_sort("name", False)
    state.set_thumbnail_size(10_000)
    assert state.thumbnail_size == theme.THUMB_MAX
    state.set_thumbnail_size(1)
    assert state.thumbnail_size == theme.THUMB_MIN
    seen = []
    state.selectionChanged.connect(lambda: seen.append(state.selection))
    state.set_selection([Path("/a")])
    state.set_selection([Path("/a")])
    assert seen == [[Path("/a")]]

    again = AppState(settings)  # sort and size persist, selection does not
    assert (again.sort_key, again.sort_descending) == ("name", False)
    assert again.thumbnail_size == theme.THUMB_MIN
    assert again.selection == []


# ---- mapped folders that are away, and the Backup page ---------------------------------------
import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from fotothiki.core.volumes import Volume  # noqa: E402
from fotothiki.drives import VolumeMonitor  # noqa: E402


class Drives:
    """A VolumeMonitor whose volume list the test controls."""

    def __init__(self, *vols):
        self.vols = list(vols)
        self.monitor = VolumeMonitor(lambda: list(self.vols), watch=False)

    def set(self, *vols):
        self.vols = list(vols)
        self.monitor.refresh(sync=True)


def external_volume(mount: Path, uuid="U1", label="PHOTOS") -> Volume:
    mount.mkdir(parents=True, exist_ok=True)
    return Volume(mount, label, uuid, True)


@pytest.fixture
def guard_path(monkeypatch):
    """Fail the test if the given path (or anything under it) is looked at on disk."""
    banned: list[Path] = []
    real = {name: getattr(Path, name) for name in ("is_dir", "exists", "stat", "iterdir", "is_file")}

    def make(name):
        def wrapper(self, *a, **k):
            if any(self == b or b in self.parents for b in banned):
                raise AssertionError(f"{name}() on {self}")
            return real[name](self, *a, **k)

        return wrapper

    for name in real:
        monkeypatch.setattr(Path, name, make(name))
    return banned


def test_missing_root_is_kept(qapp, settings, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    state = AppState(settings, drives=Drives().monitor)
    state.add_root(a)
    a.rmdir()
    again = AppState(settings, drives=Drives().monitor)
    assert again.roots == [a]
    assert not again.root_available(a)
    assert again.root_display(a) == "a" and not again.root_is_external(a)
    a.mkdir()
    assert AppState(settings, drives=Drives().monitor).root_available(a)


def test_old_roots_key_is_migrated_once_and_keeps_missing_paths(qapp, settings, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    gone = tmp_path / "gone"
    settings.setValue("library/roots", [str(a), str(gone)])
    state = AppState(settings, drives=Drives().monitor)
    assert state.roots == [a, gone]
    assert not state.root_available(gone)
    assert json.loads(str(settings.value("library/root_refs")))[1]["path"] == str(gone)
    # later changes go to the new key only; the old one is not read again
    state.remove_root(gone)
    assert AppState(settings, drives=Drives().monitor).roots == [a]


def test_external_root_follows_the_drive(qapp, settings, tmp_path, guard_path):
    mount = tmp_path / "drive"
    drives = Drives(external_volume(mount))
    (mount / "Archive" / "2020").mkdir(parents=True)
    root = mount / "Archive"
    state = AppState(settings, drives=drives.monitor)
    state.add_root(root)
    assert state.root_is_external(root) and state.root_available(root)
    assert state.root_display(root) == "PHOTOS / Archive"
    changes = []
    state.rootsChanged.connect(lambda: changes.append(1))

    guard_path.append(mount)  # from now on the drive's path must not be touched
    drives.set()  # unplugged
    assert state.roots == [root] and not state.root_available(root)
    assert changes == [1]
    drives.set()  # same list again: nothing to report
    assert changes == [1]
    # a fresh start while the drive is away reads nothing from it either
    away = AppState(settings, drives=Drives().monitor)
    assert away.roots == [root] and not away.root_available(root)
    assert away.last_folder() is None

    guard_path.clear()
    drives.set(external_volume(mount))
    assert state.root_available(root) and changes == [1, 1]


def test_drive_back_at_another_mount_point_updates_the_path(qapp, settings, tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    drives = Drives(external_volume(first))
    (first / "Archive").mkdir()
    state = AppState(settings, drives=drives.monitor)
    state.add_root(first / "Archive")
    drives.set()
    (second / "Archive").mkdir(parents=True)
    drives.set(external_volume(second))
    assert state.roots == [second / "Archive"] and state.root_available(second / "Archive")
    assert AppState(settings, drives=drives.monitor).roots == [second / "Archive"]  # stored


def test_open_folder_is_cleared_when_its_drive_goes_but_the_root_stays(qapp, settings, tmp_path):
    mount = tmp_path / "drive"
    drives = Drives(external_volume(mount))
    (mount / "Archive" / "x").mkdir(parents=True)
    (other,) = make_dirs(tmp_path, "other")
    state = AppState(settings, drives=drives.monitor)
    state.add_root(mount / "Archive")
    state.add_root(other)
    state.open_folder(other)
    state.open_folder(mount / "Archive" / "x")
    seen = []
    state.folderChanged.connect(seen.append)
    drives.set()
    assert state.folder is None and seen == [None]
    assert not state.can_go_back() and not state.can_go_forward()
    assert state.roots == [mount / "Archive", other]


def test_open_folder_elsewhere_survives_a_drive_change(qapp, settings, tmp_path):
    mount = tmp_path / "drive"
    drives = Drives(external_volume(mount))
    (mount / "Archive").mkdir()
    (other,) = make_dirs(tmp_path, "other")
    state = AppState(settings, drives=drives.monitor)
    state.add_root(mount / "Archive")
    state.add_root(other)
    state.open_folder(other)
    drives.set()
    assert state.folder == other


def test_last_folder_under_an_away_root_is_none(qapp, settings, tmp_path):
    mount = tmp_path / "drive"
    drives = Drives(external_volume(mount))
    (mount / "Archive" / "x").mkdir(parents=True)
    state = AppState(settings, drives=drives.monitor)
    state.add_root(mount / "Archive")
    state.open_folder(mount / "Archive" / "x")
    assert AppState(settings, drives=drives.monitor).last_folder() == mount / "Archive" / "x"
    drives.set()
    assert AppState(settings, drives=drives.monitor).last_folder() is None


def test_page_rules(state, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    (tmp_path / "a" / "p.jpg").touch()
    seen = []
    state.pageChanged.connect(seen.append)
    assert state.page == "library"
    state.set_page("backup")
    state.set_page("backup")
    assert state.page == "backup" and seen == ["backup"]
    with pytest.raises(ValueError):
        state.set_page("nowhere")
    state.open_folder(a)  # a real folder takes you back to the library
    assert state.page == "library" and seen == ["backup", "library"]

    state.open_photo(a / "p.jpg")
    assert state.view_mode == "single"
    state.set_page("backup")  # leaving single view first
    assert state.view_mode == "grid" and state.current_photo is None and state.page == "backup"
    state.open_photo(a / "p.jpg")
    assert state.page == "library" and state.view_mode == "single"


def test_clearing_the_folder_does_not_leave_the_backup_page(state, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    state.add_root(a)
    state.open_folder(a)
    state.set_page("backup")
    state.remove_root(a)
    assert state.page == "backup"


def test_crop_mode_rules(state, tmp_path):
    (a,) = make_dirs(tmp_path, "a")
    photo = a / "p.jpg"
    photo.touch()
    seen = []
    state.cropModeChanged.connect(seen.append)
    state.set_crop_mode(True)
    assert not state.crop_mode and seen == []  # only in single view
    state.open_photo(photo)
    state.set_zoom_mode("100")
    state.set_crop_mode(True)
    assert state.crop_mode and state.zoom_mode == "fit" and seen == [True]
    state.set_zoom_mode("100")
    assert state.zoom_mode == "fit"
    state.show_grid()
    assert not state.crop_mode and seen == [True, False]
    state.open_photo(photo)
    assert not state.crop_mode


def test_remove_mode_rules(state, tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    seen, looks = [], []
    state.removeModeChanged.connect(seen.append)
    state.spotViewChanged.connect(lambda: looks.append(1))
    state.set_remove_mode(True)
    assert not state.remove_mode and seen == []  # only in single view
    state.open_photo(photo)
    state.set_zoom_mode("100")
    state.set_remove_mode(True)
    assert state.remove_mode and (state.zoom_mode, state.zoom_scale) == ("scale", 1.0) and seen == [True]  # spots are checked at 100% too
    state.set_crop_mode(True)  # one tool at a time
    assert state.crop_mode and not state.remove_mode and seen == [True, False]
    state.set_remove_mode(True)
    assert state.remove_mode and not state.crop_mode
    state.show_grid()
    assert not state.remove_mode

    assert state.spot_outlines and not state.visualize_spots and state.visualize_threshold == 40
    state.set_spot_outlines(False)
    state.set_visualize_spots(True)
    state.set_visualize_threshold(500)
    state.set_visualize_threshold(500)  # no change, no signal
    assert not state.spot_outlines and state.visualize_spots and state.visualize_threshold == 100
    assert len(looks) == 3


def test_show_tag_and_a_person_are_never_shown_together(state, tmp_path):
    state.add_root(tmp_path)
    state.open_folder(tmp_path)
    shown, people = [], []
    state.tagsShownChanged.connect(lambda: shown.append(state.shown_tags))
    state.personChanged.connect(lambda: people.append(state.person))
    state.show_person("Maria")
    state.show_tag("Kayak")
    assert state.person is None and state.shown_tags == ("Kayak",)
    assert people == ["Maria", None] and shown == [("Kayak",)]
    state.show_tag("kayak")  # the same tag: nothing happens
    assert shown == [("Kayak",)]
    state.show_person("Maria")  # ends the tags
    assert state.shown_tags == () and state.person == "Maria" and shown[-1] == ()
    state.show_tag("  ")
    assert state.person == "Maria"


def test_toggle_shown_tag_adds_removes_and_closes(state, tmp_path):
    state.add_root(tmp_path)
    state.open_folder(tmp_path)
    shown = []
    state.tagsShownChanged.connect(lambda: shown.append(state.shown_tags))
    state.toggle_shown_tag("a")  # none shown: it is show_tag
    state.toggle_shown_tag("B")
    state.toggle_shown_tag("A")  # same tag, other case: taken out
    assert state.shown_tags == ("B",)
    state.toggle_shown_tag("b")  # the last one: the tags close
    assert state.shown_tags == () and shown == [("a",), ("a", "B"), ("B",), ()]
    state.close_tags()
    assert len(shown) == 4
    state.show_person("Maria")
    state.toggle_shown_tag("a")  # a person is shown: the tag replaces it
    assert state.person is None and state.shown_tags == ("a",)


def test_opening_a_folder_ends_the_tags_even_the_same_one(state, tmp_path):
    (tmp_path / "x").mkdir()
    state.add_root(tmp_path)
    state.open_folder(tmp_path)
    state.show_tag("a")
    state.open_folder(tmp_path)  # back to the folder that was open
    assert state.shown_tags == ()
    state.show_tag("a")
    state.open_folder(tmp_path / "x")
    assert state.shown_tags == () and state.folder == tmp_path / "x"
    state.show_tag("a")
    state.go_back()
    assert state.shown_tags == ()


def test_tag_rename_and_removal_keep_the_shown_tags_right(state, tmp_path):
    state.add_root(tmp_path)
    state.open_folder(tmp_path)
    state.show_tag("a")
    state.toggle_shown_tag("b")
    state.tag_renamed("A", "B")  # a merge must not leave a duplicate
    assert state.shown_tags == ("B",)
    state.tag_renamed("B", "C")
    assert state.shown_tags == ("C",)
    state.toggle_shown_tag("d")
    state.tag_removed("c")
    assert state.shown_tags == ("d",)
    state.tag_removed("D")
    assert state.shown_tags == ()


def test_the_scope_is_shared_with_the_tags(state, tmp_path):
    state.add_root(tmp_path)
    state.open_folder(tmp_path)
    shown = []
    state.tagsShownChanged.connect(lambda: shown.append(1))
    state.set_person_scope("folder")
    assert shown == []
    state.show_tag("a")
    shown.clear()
    state.set_person_scope("library")
    assert shown == [1] and state.person_scope == "library"


def test_tag_lists_are_kept_in_the_settings(state):
    assert state.tag_list_pref("recent") == []
    state.set_tag_list_pref("recent", ["a", "b"])
    assert state.tag_list_pref("recent") == ["a", "b"] and state.tag_list_pref("last") == []
