"""Render the main window to a PNG without showing it.

    .venv/bin/python scripts/screenshot.py out.png --folder ~/Pictures --open DCIM/10161019
    .venv/bin/python scripts/screenshot.py out.png --folder ~/Pictures --open DCIM/10161019 \\
        --single DSC03422.ARW --edits '{"shadows":60,"highlights":-50}' --zoom 100 --before

    # the Effects panel: --effects needs --single; effect values go into --edits
    .venv/bin/python scripts/screenshot.py fx.png --folder DIR --single DSC03077.ARW --effects \\
        --edits '{"texture": 30, "dehaze": 25, "vignette": -35, "grain": 20, "glow": 15, "sharpen": 45, "denoise": 20}'
    # the Presets panel (the library comes from $FOTOTHIKI_CONFIG_DIR/develop-presets): --presets needs --single;
    # --preset NAME clicks that preset, --preset-search TEXT types in the search field, --preset-group NAME opens a
    # group, --preset-hover NAME rests the pointer on a preset (the photo shows it, nothing is saved)
    .venv/bin/python scripts/screenshot.py presets.png --folder DIR --single A.jpg --presets --preset-group "Uplift"
    # presets dialogs over the shaded window: apply (for --select photos), folder (this --folder), result
    # (a made-up import report), progress, export, delete; bar = the grid with the bar after applying the
    # first preset to the --select photos
    .venv/bin/python scripts/screenshot.py apply.png --folder DIR --select A.jpg --select B.jpg --preset-shot apply
    # the crop tool: --crop needs --single; crop values go into --edits
    .venv/bin/python scripts/screenshot.py crop.png --folder DIR --single DSC03077.ARW --crop \\
        --edits '{"crop": {"aspect": "ig-portrait", "w": 1, "h": 0.8333}}'

    # the Remove tool: --remove needs --single; --spot TOOL:X,Y[;X,Y...] paints a spot (fractions of the photo),
    # --spot-size sets the brush size, --visualize switches Visualize spots on
    .venv/bin/python scripts/screenshot.py remove.png --folder DIR --single DSC03077.ARW --remove \\
        --spot 'heal:0.5,0.45;0.55,0.46' --spot clone:0.2,0.7 --spot-size 20

    .venv/bin/python scripts/screenshot.py export_dialog.png --folder DIR --select A.ARW --select B.ARW --export-dialog
    .venv/bin/python scripts/screenshot.py export_done.png --folder DIR --export-run OUT_DIR \\
        --export-sizes instagram-portrait --export-custom 1600 --export-format webp

    # card import: --import-card is a folder with a DCIM tree standing in for a card (nothing is mounted);
    # --import-shot picks what to render: banner, dialog, copying (made-up numbers), done (a real copy into
    # --import-into, default a temp folder), banner-copying, banner-done. --import-name 2026-12-03:Harbour walk
    # names a day, --import-layout day switches to "Day only", --import-card-name sets the label
    .venv/bin/python scripts/screenshot.py banner.png --folder DIR --import-card CARD --import-shot banner
    .venv/bin/python scripts/screenshot.py import.png --folder DIR --import-card CARD --import-shot dialog \
        --import-name 2026-12-03:Harbour walk

    # the Keyboard shortcuts dialog over the shaded window (whole window, dialog composited in)
    .venv/bin/python scripts/screenshot.py help.png --folder DIR --help-dialog

    # Auto straighten: the grid's right-click menu (composited in), the bar at the bottom of the grid (it measures the
    # --select photos for real; "running" holds the third photo back), and the Crop panel's Auto button with the
    # measured line shown (needs --single --crop). Nothing is saved.
    .venv/bin/python scripts/screenshot.py m.png --folder DIR --select A.ARW --select B.ARW --straighten-menu
    .venv/bin/python scripts/screenshot.py bar.png --folder DIR --select A.ARW --select B.ARW --straighten-bar done
    .venv/bin/python scripts/screenshot.py auto.png --folder DIR --single A.ARW --crop --crop-auto

    # moving photos: --cut NAME (repeatable) marks photos as cut (dimmed, with the "cut" bar); --move-bar done shows the
    # bar after a move, with a made-up result (nothing is moved): 3 photos to "Trips / Holiday2026"
    .venv/bin/python scripts/screenshot.py cut.png --folder DIR --cut A.ARW --cut B.ARW
    .venv/bin/python scripts/screenshot.py moved.png --folder DIR --move-bar done

    .venv/bin/python scripts/screenshot.py backup.png --folder DIR --backup-include DIR/Trips \
        --backup-exclude DIR/Trips/Spain --fake-external PHOTOS-DRIVE:Archive --open Trips --backup-page

    # a real (local) restic repository in a temp folder, one real backup of the --backup-include folders, then the page,
    # a dialog or the restore dialog; --backup-progress shows the running state with made-up numbers
    .venv/bin/python scripts/screenshot.py b.png --folder DIR --backup-include DIR/Trips --backup-connected --backup-page
    .venv/bin/python scripts/screenshot.py p.png --folder DIR --backup-include DIR/Trips --backup-progress --backup-page
    .venv/bin/python scripts/screenshot.py d.png --backup-dialog password-new      # connect|password-new|password-existing|connected
    .venv/bin/python scripts/screenshot.py r.png --folder DIR --backup-include DIR/Trips --backup-connected --restore-dialog

    # shared galleries: all against an in-process fake gallery server (tests/gallery_support.py), no network.
    # folders: --tree-menu REL grabs the window with the folder tree's right-click menu of REL (relative to
    # --folder) open; --name-dialog rename:REL / new:REL grabs the Rename / New folder dialog over the window;
    # --cut-folder REL shows REL as cut (dimmed row, with the bar)
    .venv/bin/python scripts/screenshot.py m.png --folder DIR --tree-menu Trip
    # --share-menu: the grid with the right-click menu (and the Share button and rail icon);
    # --share-dialog [--share-mode new|add] [--share-title TEXT]: the Share dialog; --share-shot uploading|done|stopped
    # uploads for real (to the fake server) and grabs that dialog page, bar-uploading|bar-done|bar-stopped grab the
    # window with the bar instead; --gallery-connect [form|ok|error]: the Connect dialog;
    # --galleries-page [--no-gallery-server]: the Shared galleries page
    .venv/bin/python scripts/screenshot.py s.png --folder DIR --select A.ARW --select B.ARW --share-dialog --share-title "Harbour walk"
    .venv/bin/python scripts/screenshot.py p.png --folder DIR --select A.ARW --galleries-page

    # Tags tab: --tab tags; --show-tag TAG (repeat for photos that have all) shows a tag's photos; --tag-filter TEXT types
    # in "Find a tag"; --tag-list-menu TAG / --tag-rename-dialog TAG grab the row's menu / the Rename tag dialog;
    # --search-tags TEXT types in the search field and grabs the tag suggestions. Tags come from sidecars in --folder.
    .venv/bin/python scripts/screenshot.py t.png --folder DIR --show-tag beach --show-tag sunset --tab tags
    .venv/bin/python scripts/screenshot.py s.png --folder DIR --search-tags kay

Screenshot runs never write into the photo folder: the edit session is told not to save sidecars. They never
use the real settings folder or keychain either: the backup settings and secrets live in a temp folder.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32" and os.environ["QT_QPA_PLATFORM"] == "offscreen":
    # the offscreen platform has no system fonts of its own and draws wide-spaced, clipped text without these
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))  # the fake gallery server lives there
# QT_SCALE_FACTOR and FOTOTHIKI_CACHE_DIR must be in the environment before Qt / fotothiki read them,
# so the arguments they come from are peeked at here, ahead of the imports.
_pre = argparse.ArgumentParser(add_help=False)
_pre.add_argument("--scale", type=float)
_pre.add_argument("--cache", type=Path)
_pre_args, _ = _pre.parse_known_args()
if _pre_args.scale:
    os.environ["QT_SCALE_FACTOR"] = str(_pre_args.scale)
_temp_scratch = tempfile.TemporaryDirectory(prefix="fotothiki-shot-")
os.environ.setdefault("FOTOTHIKI_CONFIG_DIR", str(Path(_temp_scratch.name) / "config"))
os.environ.setdefault("FOTOTHIKI_SECRETS_FILE", str(Path(_temp_scratch.name) / "secrets.json"))
if sys.platform == "win32":  # nothing may reach the real profile: the app-data folders point into the scratch folder too
    os.environ["APPDATA"] = str(Path(_temp_scratch.name) / "appdata")
    os.environ["LOCALAPPDATA"] = str(Path(_temp_scratch.name) / "localappdata")
    os.environ.setdefault("FOTOTHIKI_SETTINGS_FILE", str(Path(_temp_scratch.name) / "settings.ini"))
_temp_cache = None
if _pre_args.cache is not None:
    os.environ["FOTOTHIKI_CACHE_DIR"] = str(_pre_args.cache)
else:
    _temp_cache = tempfile.TemporaryDirectory(prefix="fotothiki-cache-")
    os.environ["FOTOTHIKI_CACHE_DIR"] = _temp_cache.name

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtGui import QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fotothiki import APP_NAME, theme  # noqa: E402
from fotothiki.backup import SECRET_NAME, BackupManager, RunProgress  # noqa: E402
from fotothiki.core import restic as restic_mod  # noqa: E402
from fotothiki.core import secrets  # noqa: E402
from fotothiki.core.backup_config import BackupConfig, FolderRef, FolderStats  # noqa: E402
from fotothiki.core.develop import EditSettings  # noqa: E402
from fotothiki.core.volumes import Volume  # noqa: E402
from fotothiki.drives import VolumeMonitor  # noqa: E402
from fotothiki.editing import EditSession  # noqa: E402
from fotothiki.galleries import GalleryManager  # noqa: E402
from fotothiki.state import AppState, ExportPrefs, ImportPrefs  # noqa: E402
from fotothiki.ui.main_window import MainWindow  # noqa: E402


def _size(text: str) -> tuple[int, int]:
    width, _, height = text.lower().partition("x")
    return int(width), int(height)


def _wait_until_ready(app, window, timeout_s: float = 120.0) -> None:
    """Run the event loop until the catalog has loaded and every visible thumbnail has arrived."""
    grid = window.content.grid
    catalog = window.content.catalog
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
        if not catalog.loading and grid.visible_thumbnails_ready():
            break
    app.processEvents()


def _wait_until_single_ready(app, window, timeout_s: float = 120.0) -> None:
    """Run the event loop until the photo's edited render is painted and the filmstrip thumbnails are in."""
    view, strip = window.content.photo_view, window.content.filmstrip
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
        if view.is_settled() and strip.visible_thumbnails_ready():
            break
    app.processEvents()


def _parse_spot(parser, text: str) -> tuple[str, list[tuple[float, float]]]:
    tool, _, rest = text.partition(":")
    try:
        points = [(float(x), float(y)) for x, y in (pair.split(",") for pair in rest.split(";") if pair)]
    except ValueError:
        parser.error(f"--spot {text!r}: expected TOOL:X,Y[;X,Y...]")
    if tool not in ("remove", "heal", "clone") or not points:
        parser.error(f"--spot {text!r}: expected TOOL:X,Y[;X,Y...] with TOOL remove, heal or clone")
    return tool, points


def _grab_export_dialog(app, window, state, args):
    """Open the export dialog over the window (not modal here) and grab the dialog; with --export-run,
    run the export first and grab the finished page."""
    prefs = ExportPrefs(
        preset_ids=tuple(i for i in args.export_sizes.split(",") if i) or ("facebook-feed", "instagram-portrait"),
        custom_width=args.export_custom or 1600,
        custom_on=args.export_custom is not None,
        fmt=args.export_format,
    )
    state.set_export_prefs(prefs)
    dialog = window.make_export_dialog()
    if args.export_run is not None:
        dialog.set_destination(args.export_run.resolve())
    dialog.show()
    app.processEvents()
    if args.export_run is not None:
        dialog.start_export()
        deadline = time.monotonic() + 600
        while dialog.page != "done" and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()
    image = dialog.grab()
    dialog.shutdown()
    dialog.close()
    return image


def _grab_help_dialog(app, window):
    """Show the shade and the Keyboard shortcuts dialog over the window (not modal here) and grab the whole
    window with the dialog painted in at its place."""
    from fotothiki.ui.help_dialog import Shade

    shade = Shade(window)
    shade.show()
    shade.raise_()
    dialog = window.make_help_dialog()
    dialog.adjustSize()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


OTHER_SCAN_SHOTS = ("offer", "paused", "fetching", "comparing", "done", "dialog", "problem")


class _FakeOtherScan:
    """Stands in for the core of "use the other computer's scan": nothing is fetched, no computer is reached."""

    @staticmethod
    def sentence(code: str, name: str) -> str:
        return f"{name} cannot be reached."


def _fake_other_comparison():
    from fotothiki.core.otherscan import Comparison

    return Comparison(there=58022, matches=tuple((i, None) for i in range(57845)), already=0, only_there=177,
                      only_here=0)


def _fake_other_source():
    from fotothiki.core.otherscan import Source
    from fotothiki.core.sshsetup import SshTarget

    return Source("Studio PC", SshTarget("made-up.invalid", "nobody", 22), "~/Pictures/Photos", None)


def _make_other_scan_people(state, tmp: Path):
    """A PeopleManager whose record is in the temp folder, whose finder counts as there, and whose other computer
    is made up."""
    from fotothiki.people import PeopleManager

    return PeopleManager(state, index_file=tmp / "shot-faces.sqlite", problem=lambda: "", auto_start=False,
                         other=_FakeOtherScan)


def _show_other_scan(app, window, shot: str) -> None:
    """Put the People tab into this state with made-up numbers (no thread, no network)."""
    people = window.people
    people.set_scan_source(_fake_other_source)
    people._other_source = _fake_other_source()
    if shot == "paused":
        window._state.set_people_scan_pref("paused")
        people._planned_once, people._total, people._done = True, 57845, 12300
    elif shot in ("fetching", "comparing"):
        people._other_state = shot
        people._other_progress = (21_000_000, 34_000_000) if shot == "fetching" else (0, 0)
    elif shot == "done":
        window._state.set_people_scan_pref("on")
        people._planned_once, people._total, people._done = True, 57845, 57845
        people._other_note = "57,845 photos taken over from Studio PC's scan"
    people.scanChanged.emit()
    people.otherScanChanged.emit()
    _spin(app, lambda: False, 0.3)


def _grab_other_scan_dialog(app, window, shot: str):
    """The dialog over the window, as ``--help-dialog`` does it."""
    from fotothiki.ui.help_dialog import Shade
    from fotothiki.ui.other_scan_dialog import OtherScanDialog, OtherScanProblemDialog

    if shot == "dialog":
        dialog = OtherScanDialog("Studio PC", _fake_other_comparison(), window)
    else:
        dialog = OtherScanProblemDialog("Studio PC", "unreachable", "Studio PC cannot be reached. Is it switched on?",
                                        window)
    shade = Shade(window)
    shade.show()
    shade.raise_()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


def _fake_move_report(window) -> None:
    """Show the bar after a move: three photos went to Trips / Holiday2026, one of them renamed. Nothing moves."""
    from fotothiki.core.move import Step
    from fotothiki.ui.move_actions import Report

    photos = [p.path for p in window.content.catalog.photos][:3]
    target = Path("/nowhere/Holiday2026")
    steps = [Step(p, target / (p.name if i else f"{p.stem}-2{p.suffix}")) for i, p in enumerate(reversed(photos))]
    window.mover._report = Report(steps, sum(1 for s in steps if s.source.name != s.target.name), target,
                                  "Trips / Holiday2026")
    window.mover.changed.emit()


def _grab_straighten_menu(app, window):
    """The grid's context menu for the first selected photo, painted into a grab of the window where a real
    right-click would have opened it."""
    from PySide6.QtCore import QPoint

    grid = window.content.grid
    selected = window.content.catalog.photos and [p for p in window.content.catalog.photos
                                                  if p.path in set(window._state.selection)]
    row = grid.model().row_of(selected[0].path) if selected else 0
    index = grid.model().index(row or 0)
    rect = grid.visualRect(index)
    spot = rect.center() + QPoint(40, 40)
    menu = grid.build_context_menu(index)
    menu.adjustSize()
    where = grid.viewport().mapTo(window, spot)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(where, menu.grab())
    painter.end()
    menu.deleteLater()
    return image


def _fake_tag_report(window) -> None:
    """Show the bar after tagging the selected (else the first three) photos. Nothing is tagged."""
    from fotothiki.ui.tag_actions import TagReport, tagged_text

    count = len(window._state.selection) or min(3, len(window.content.catalog.photos))
    window.tag_actions._set_report(TagReport(tagged_text(count, ["kayak camping"])))


def _grab_tag_box(app, window, text: str):
    """The window with the tag box open for the selected photos (the open photo in single view), TEXT typed."""
    actions = window.tag_actions
    paths = actions.shown_paths()
    if not paths:
        print("--tag-box needs photos: use --select NAME or --single NAME", file=sys.stderr)
        return None
    box = actions.open_box(paths)
    box.type(text)
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    where = box.mapToGlobal(box.rect().topLeft()) - window.mapToGlobal(window.rect().topLeft())
    painter = QPainter(image)
    painter.drawPixmap(where, box.grab())
    painter.end()
    box.close()
    return image


def _photo_named(window, name: str):
    return next((p for p in window.content.catalog.photos if p.name == name), None)


def _grab_rename_menu(app, window, name: str):
    """The grid with NAME selected and its right-click menu painted where a real right-click would open it."""
    from PySide6.QtCore import QPoint

    photo = _photo_named(window, name)
    if photo is None:
        print(f"{name} is not in the opened folder", file=sys.stderr)
        return None
    grid = window.content.grid
    grid.select_paths([photo.path])
    app.processEvents()
    index = grid.model().index(grid.model().row_of(photo.path))
    menu = grid.build_context_menu(index)
    menu.adjustSize()
    where = grid.viewport().mapTo(window, grid.visualRect(index).center() + QPoint(40, 40))
    where.setX(min(where.x(), window.width() - menu.width() - 4))  # a real menu opens to the left at the edge
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(where, menu.grab())
    painter.end()
    menu.deleteLater()
    return image


def _grab_tag_menu(app, window):
    """The grid with the selected photos and the right-click menu of the first one (shows Tags…)."""
    from PySide6.QtCore import QPoint

    grid = window.content.grid
    selected = [p for p in window.content.catalog.photos if p.path in set(window._state.selection)]
    row = grid.model().row_of(selected[0].path) if selected else 0
    index = grid.model().index(row)
    menu = grid.build_context_menu(index)
    menu.adjustSize()
    where = grid.viewport().mapTo(window, grid.visualRect(index).center() + QPoint(40, 40))
    where.setX(min(where.x(), window.width() - menu.width() - 4))
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(where, menu.grab())
    painter.end()
    menu.deleteLater()
    return image


def _grab_tag_list_menu(app, window, name: str):
    """The Tags tab with the right-click menu of tag NAME painted where a real right-click on its row would open it."""
    from PySide6.QtCore import QPoint

    panel = window.folder_panel
    tab = panel.tab_index("tags")
    if tab is None:
        print("this window has no Tags tab", file=sys.stderr)
        return None
    panel.set_tab(tab)
    app.processEvents()
    tag_list = panel.tag_list
    rect = tag_list.row_rect(name)
    if rect.isNull():
        print(f"there is no tag {name!r} in the list", file=sys.stderr)
        return None
    menu = tag_list.build_context_menu(name)
    menu.adjustSize()
    where = tag_list._list.viewport().mapTo(window, rect.center() + QPoint(30, 8))
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(where, menu.grab())
    painter.end()
    menu.deleteLater()
    return image


def _grab_tag_rename_dialog(app, window, name: str):
    """The Rename tag dialog for NAME over the shaded window."""
    from fotothiki.ui.help_dialog import Shade

    panel = window.folder_panel
    panel.set_tab(panel.tab_index("tags"))
    app.processEvents()
    dialog = panel.tag_list.make_rename_dialog(name)
    shade = Shade(window)
    shade.show()
    shade.raise_()
    dialog.adjustSize()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


def _grab_search_tags(app, window, text: str):
    """The window with TEXT typed in the search field and the tag suggestions open under it."""
    field = window.top_bar._search
    window.activateWindow()
    field.setFocus()
    _spin(app, lambda: field.hasFocus(), 2)
    field.setText(text)
    _spin(app, lambda: False, 0.3)
    if not window.top_bar.suggestions_open():
        print(f"no tag suggestions for {text!r} (is there a tag with that in its name?)", file=sys.stderr)
        return None
    return window.grab().toImage()


def _grab_rename_dialog(app, window, spec: str):
    """The Rename photo dialog for ``NAME[:NEWBASE]`` over the shaded window, with NEWBASE typed if given."""
    from fotothiki.ui.help_dialog import Shade

    name, _, typed = spec.partition(":")
    photo = _photo_named(window, name)
    if photo is None:
        print(f"{name} is not in the opened folder", file=sys.stderr)
        return None
    dialog = window.mover.make_rename_dialog(photo.path)
    if typed:
        dialog.edit.setText(typed)
    shade = Shade(window)
    shade.show()
    shade.raise_()
    dialog.adjustSize()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


def _fake_rename_report(window) -> None:
    """Show the bar after renaming the selected (else the first) photo and its partners. Nothing is renamed."""
    from fotothiki.core import rename
    from fotothiki.ui.move_actions import Report

    photos = window.content.catalog.photos
    selected = [p for p in photos if p.path in set(window._state.selection)]
    photo = (selected or photos)[0].path
    base = "Harbour-walk-cliffs"
    steps = rename.plan_rename(photo, base)
    window.mover._report = Report(steps, 0, photo.parent, "", rename_base=base)
    window.mover.changed.emit()


def _grab_tree_menu(app, window, root: Path, rel: str):
    """The folder tree's menu for the folder ``root / rel``, painted into a grab of the window where a real
    right-click on its row would have opened it."""
    from PySide6.QtCore import QPoint

    panel = window.folder_panel
    item = panel._item_for(root if rel in ("", ".") else root / rel)
    if item is None:
        print(f"{rel} is not in the folder tree", file=sys.stderr)
        return None
    index = item.index()
    app.processEvents()
    tree = panel._tree
    menu = panel._build_tree_menu(index)
    menu.adjustSize()
    spot = tree.visualRect(index).center() + QPoint(60, 8)
    where = tree.viewport().mapTo(window, spot)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(where, menu.grab())
    painter.end()
    menu.deleteLater()
    return image


def _grab_name_dialog(app, window, root: Path, spec: str):
    """The Rename folder / New folder dialog (``rename:REL`` or ``new:REL``) over the shaded window."""
    from fotothiki.core import folders
    from fotothiki.ui.folder_dialogs import make_name_dialog
    from fotothiki.ui.help_dialog import Shade

    kind, _, rel = spec.partition(":")
    folder = root if rel in ("", ".") else root / rel
    if kind == "rename":
        dialog = make_name_dialog("Rename folder", f"Rename “{folder.name}” to:", folder.name,
                                  lambda n: folders.rename_problem(folder, n), "Rename", window)
    elif kind == "new":
        dialog = make_name_dialog("New folder", f"New folder in “{folder.name}”:",
                                  folders.free_name(folder, folders.NEW_FOLDER_NAME),
                                  lambda n: folders.new_problem(folder, n), "Create", window)
    else:
        print("--name-dialog expects rename:REL or new:REL", file=sys.stderr)
        return None
    shade = Shade(window)
    shade.show()
    shade.raise_()
    dialog.adjustSize()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


def _grab_dialog(app, window, dialog):
    """``dialog`` (not modal here) over the shaded window, centred, painted into a grab of the window."""
    from fotothiki.ui.help_dialog import Shade

    shade = Shade(window)
    shade.show()
    shade.raise_()
    dialog.adjustSize()
    centre = window.rect().center()
    dialog.move(window.mapToGlobal(centre).x() - dialog.width() // 2,
                window.mapToGlobal(centre).y() - dialog.height() // 2)
    dialog.show()
    _spin(app, lambda: False, 1.5)  # the Before / After pictures are drawn on a worker thread
    image = window.grab().toImage()
    painter = QPainter(image)
    painter.drawPixmap(centre.x() - dialog.width() // 2, centre.y() - dialog.height() // 2, dialog.grab())
    painter.end()
    dialog.close()
    shade.deleteLater()
    return image


def _grab_preset_shot(app, window, state, shot: str, args):
    """One of the presets dialogs, or the grid with the bar after applying a preset. The made-up pieces are the
    import report and a pick of the first kept preset; the library and the photos are the real ones given."""
    from collections import Counter

    from fotothiki.core import library as photolib
    from fotothiki.core import lrpresets
    from fotothiki.core.lrpresets import Entry, ImportReport
    from fotothiki.ui import presets_dialogs as pd

    library = window.preset_library
    entries = library.entries
    if not entries and shot in ("apply", "folder", "export", "delete", "bar"):
        print("the presets library is empty (FOTOTHIKI_CONFIG_DIR/develop-presets)", file=sys.stderr)
        return None
    if shot in ("apply", "folder"):
        session = window.session
        if shot == "apply":
            photos = list(state.selection)
            if not photos:
                print("select photos first (--select)", file=sys.stderr)
                return None
            title, counts, sample = f"Apply a preset to {pd.photos_word(len(photos))}", (len(photos), None), photos[0]
        else:
            here = photolib.scan_photos(state.folder)
            below = photolib.scan_photos(state.folder, recursive=True)
            title = f"Apply a preset to the {len(here)} photos in “{state.folder.name}”"
            counts, sample = (len(here), len(below)), (here or below)[0].path
        dialog = pd.ApplyPresetDialog(title, entries, sample, session.settings_of(sample), counts, window)
        if args.preset_search:
            dialog.list.search.setText(args.preset_search)
        for group in args.preset_group:
            dialog.list.expand_group(group)
        chosen = next((e for e in dialog.list.model.find_named(args.preset)), None) if args.preset else None
        if chosen is not None:
            dialog.list.reveal(chosen)
            dialog._on_clicked(chosen)
        return _grab_dialog(app, window, dialog)
    if shot == "result":
        report = ImportReport(added=[Entry(f"Group {i % 9 + 1}", f"P{i}", Path(f"/x/{i}")) for i in range(7332)],
                              already=20, skipped=Counter({"brush": 42, "print": 19, "unreadable": 1}),
                              errors=["Pack.rar needs an unpacker (unar, 7-Zip or unrar) on this computer."])
        return _grab_dialog(app, window, pd.make_result_dialog(report, window))
    if shot == "progress":
        dialog = pd.ImportProgressDialog(window)
        dialog.set_count(3120)
        return _grab_dialog(app, window, dialog)
    if shot == "export":
        group = entries[0].group
        choices = [("preset", "The selected preset"),
                   ("group", f"This group ({len(library.groups()[group])})"),
                   ("all", f"All presets ({pd.count_text(len(entries))})")]
        return _grab_dialog(app, window, pd.ExportPresetsDialog(choices, "group", window))
    if shot == "delete":
        group = entries[0].group
        return _grab_dialog(app, window, pd.make_delete_dialog(len(library.groups()[group]), group, window))
    if shot == "bar":
        entry = next((e for e in entries if e.name == args.preset), entries[0])
        batch = window.content.presets_batch
        if not batch.start(lrpresets.load(entry), list(state.selection)):
            print("select photos first (--select)", file=sys.stderr)
            return None
        _spin(app, lambda: not batch.running, 60)
        _spin(app, lambda: False, 0.3)
        return window.grab().toImage()
    print(f"unknown --preset-shot {shot}", file=sys.stderr)
    return None


def _grab_straighten_bar(app, window, mode):
    """Run Auto straighten on the selected photos and grab the window with the bar. "running" measures the
    first two photos and holds the third back; "done" lets the batch finish."""
    import threading

    from fotothiki.core import straighten

    batch = window.content.straighten
    gate = threading.Event()
    real = straighten.measure_photo
    seen = []

    def gated(path, *args, **kwargs):
        seen.append(path)
        if mode == "running" and len(seen) >= 3:
            gate.wait(60)
        return real(path, *args, **kwargs)

    straighten.measure_photo = gated
    try:
        if not batch.start(list(window._state.selection)):
            print("select photos first (--select)", file=sys.stderr)
            return None
        if mode == "running":
            _spin(app, lambda: batch.summary.total >= 2, 120)
            _spin(app, lambda: False, 0.3)
        else:
            _spin(app, lambda: not batch.running, 300)
            _spin(app, lambda: False, 0.3)
        image = window.grab()
        gate.set()
        batch.cancel()
        _spin(app, lambda: not batch.running, 60)
    finally:
        straighten.measure_photo = real
    return image.toImage() if hasattr(image, "toImage") else image


def _grab_import(app, window, state, args, tmp: Path):
    """The card import screens. The card is a plain folder with a DCIM tree, shown as a mounted volume."""
    from datetime import date

    from fotothiki.core.importer import LAYOUT_DAY, LAYOUT_YEAR_DAY, plan_import

    shot = args.import_shot
    _spin(app, lambda: not state.cards.busy, 60)
    card = state.cards.cards[0] if state.cards.cards else None
    if card is None:
        print("no card found: --import-card needs a folder with a DCIM folder in it", file=sys.stderr)
        return None
    into = (args.import_into or tmp / "Photos").resolve()
    state.set_import_prefs(ImportPrefs(into, LAYOUT_DAY if args.import_layout == "day" else LAYOUT_YEAR_DAY, True))
    names = {}
    for spec in args.import_name:
        day, _, text = spec.partition(":")
        names[date.fromisoformat(day)] = text
    app.processEvents()
    if shot == "banner":
        return window.grab().toImage()
    if shot == "banner-copying":
        runner = state.importer
        runner._running, runner._progress = True, (112, 220, 1_600_000_000, 3_100_000_000)
        state._import_card = card
        state.set_import_hidden(True)
        app.processEvents()
        return window.grab().toImage()
    if shot == "banner-done":
        plan = plan_import(list(card.files), into, LAYOUT_YEAR_DAY, names)
        state.start_import(card, plan, into, open_when_done=False)
        state.set_import_hidden(True)
        _spin(app, lambda: state.import_report is not None, 120)
        app.processEvents()
        return window.grab().toImage()
    dialog = window.make_import_dialog()
    dialog.show()
    app.processEvents()
    dialog.set_layout(LAYOUT_DAY if args.import_layout == "day" else LAYOUT_YEAR_DAY)
    for day, text in names.items():
        dialog.set_day_name(day, text)
    if shot == "copying":
        runner = state.importer
        runner._running, runner._progress = True, (112, 220, 1_600_000_000, 3_100_000_000)
        state._import_card = card
        state.importChanged.emit()
    elif shot == "done":
        dialog.start_import()
        _spin(app, lambda: dialog.page == "done", 120)
    app.processEvents()
    image = dialog.grab()
    state.importer._running = False
    dialog.close()
    return image


# ---------------------------------------------------------------------------
# Shared galleries (an in-process fake server; nothing leaves this computer)
# ---------------------------------------------------------------------------
SHOT_TODAY = None  # set in main: a fixed "today", so dates do not change from day to day
GALLERY_KEY = "k" * 40
SHOT_GALLERIES = (
    # title, photos, from, to, expires, views, zips, saved
    ("Harbour walk", 128, "2026-12-03", "2026-12-03", "2027-01-03", 5, 2, 14),
    ("Loutro to Marmara · 3 days", 342, "2026-11-28", "2026-11-30", "2026-12-30", 11, 3, 0),
    ("Sweetwater beach", 96, "2026-11-15", "2026-11-15", "2026-12-15", 0, 0, 0),
    ("Agia Roumeli", 74, "2026-11-05", "2026-11-05", "2026-12-05", 3, 0, 1),
)


def _quick_client(address, key):
    from fotothiki.core.galleryclient import GalleryClient

    return GalleryClient(address, key, backoff=(0, 0), sleep=lambda _s: None)


def _fill_fake_server(server, covers: list[bytes]) -> None:
    for i, (title, count, first, last, expires, views, zips, saved) in reversed(list(enumerate(SHOT_GALLERIES))):
        made = server.add_gallery(title, first, last, expires, photos_count=count, views=views,
                                  zip_downloads=zips, photo_downloads=saved, cover="cover.jpg")
        server.photos[made["slug"]]["cover.jpg"] = {"thumb": covers[i % len(covers)], "view": b"", "full": b""}
    server.used = 2_100_000_000


def _cover_jpegs(window, count: int = 4) -> list[bytes]:
    """Small JPEGs of the first photos of the opened folder, from the grid's own thumbnails."""
    from PySide6.QtCore import QBuffer, QIODevice

    out = []
    for photo in window.content.catalog.photos[:count]:
        pixmap = window.content.grid.loader.pixmap(photo.path)
        if pixmap is None:
            continue
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        pixmap.toImage().save(buffer, "JPG", 85)
        out.append(bytes(buffer.data()))
    return out or [b"\xff\xd8\xff"]


def _share_request_dialog(window, args):
    dialog = window.make_share_dialog(add_to=window.galleries.galleries[0]["slug"] if args.share_mode == "add" else "")
    if args.share_title:
        dialog.title_edit.setText(args.share_title)
    return dialog


def _grab_share(app, window, state, server, args):
    from fotothiki.galleries import FINISHED, RUNNING

    manager = window.galleries
    manager.refresh()
    _spin(app, lambda: not manager.refreshing, 30)
    dialog = _share_request_dialog(window, args)
    dialog.show()
    app.processEvents()
    shot = args.share_shot
    if shot is None:
        image = dialog.grab()
        dialog.close()
        return image
    bar_only = shot.startswith("bar-")
    kind = shot.removeprefix("bar-")
    if kind == "uploading":
        server.gate, server.gate_after = __import__("threading").Event(), 6  # two photos whole, the third held
    request = dialog.build_request()
    if bar_only:
        dialog.close()
        dialog.deleteLater()
    if not manager.start_share(request):
        print("could not start the share: select photos first (--select)", file=sys.stderr)
        return None
    if kind == "stopped":
        _spin(app, lambda: len(server.put_log) >= 9, 600)
        server.fail_puts = 10_000_000
    if kind == "uploading":
        _spin(app, lambda: len(server.put_log) >= 6 and manager.progress[0] >= 2, 600)
        _spin(app, lambda: False, 0.4)
    else:
        _spin(app, lambda: manager.job_state == FINISHED, 900)
        _spin(app, lambda: False, 0.4)
    image = (window.grab() if bar_only else dialog.grab())
    if hasattr(image, "toImage"):
        image = image.toImage()
    if manager.job_state == RUNNING:
        manager.cancel()
        server.gate.set()
        _spin(app, lambda: not manager.busy, 60)
    if not bar_only:
        dialog.close()
    return image


def _grab_connect(app, window, server, args):
    dialog = window.make_connect_dialog()
    dialog.show()
    app.processEvents()
    if args.gallery_connect == "form":
        dialog.address.setText("https://galleries.example.com")
        dialog.key.setText(GALLERY_KEY)
        return dialog.grab()
    dialog.address.setText(server.url)
    dialog.key.setText(GALLERY_KEY if args.gallery_connect == "ok" else "wrong-key")
    theme.CONNECT_CLOSE_MS = 10_000_000
    dialog.save()
    _spin(app, lambda: not dialog._checking, 30)
    app.processEvents()
    if dialog.saved:  # show the address the real server would have
        dialog.address.setText("https://galleries.example.com")
    image = dialog.grab()
    dialog.close()
    return image


def _grab_galleries_page(app, window, state, server):
    manager = window.galleries
    state.set_page("galleries")
    _spin(app, lambda: not manager.refreshing and manager.connection != "unknown", 30)
    _spin(app, lambda: all(manager.thumb_path(x) for x in manager.galleries), 30)
    app.processEvents()
    _spin(app, lambda: False, 0.3)
    return window.grab().toImage()


SHOT_PASSWORD = "fotothiki-screenshot"  # a throwaway password for the throwaway local repository
FAKE_FINGERPRINT = "SHA256:Kq3v0m1xH7Zr9tE2yB8cNfJ4uWdLpA6sGoXhRiVbYTk"


def _spin(app, condition, timeout_s: float = 120.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return False


def _connect_local_backup(app, backup, repo: Path) -> bool:
    """Create and open a local restic repository, then run one real backup of the marked folders."""
    if restic_mod.find_restic() is None:
        print("restic is not installed: skipping --backup-connected (no repository, no history)", file=sys.stderr)
        return False
    opened: list[bool] = []
    backup.taskFinished.connect(lambda kind, ok, _m: opened.append(ok) if kind == "open" else None)
    backup.open_repository(SHOT_PASSWORD, create=True)
    if not _spin(app, lambda: opened) or not opened[0]:
        print("could not create the local repository", file=sys.stderr)
        return False
    _spin(app, lambda: not backup.busy)
    if backup.can_start():
        finished: list[object] = []
        backup.runFinished.connect(finished.append)
        backup.start()
        if not _spin(app, lambda: finished, 600):
            print("the backup did not finish", file=sys.stderr)
            return False
    _spin(app, lambda: not backup.busy and backup.state == "idle")
    return True


def _fake_connected(backup, spec: str) -> None:
    """Pretend to be connected to HOST:USER without any network (the password is a dummy in the temp store)."""
    host, _, user = spec.partition(":")
    backup.config.host, backup.config.user = host, user or "u123456-sub1"
    secrets.set_secret(SECRET_NAME, "unused")
    backup.fingerprint = lambda: FAKE_FINGERPRINT  # type: ignore[method-assign]


def _add_external(backup, spec: str) -> None:
    """LABEL:REL[:YYYY-MM-DD] -> an included folder on a drive that is not mounted."""
    label, _, rest = spec.partition(":")
    rel, _, day = rest.partition(":")
    ref = FolderRef(Path("/Volumes") / label / rel, f"fake-{label}", label, rel.strip("/"))
    backup.config.included.append(ref)
    backup.config.included.sort(key=lambda r: r.display.lower())
    if day:
        backup.config.set_stats(ref, FolderStats(f"{day}T18:20:00+00:00", 3120, 8_400_000_000, "x"))
    backup.changed.emit()


def _grab_backup_dialog(app, window, backup, args):
    page = window.content.backup_page
    if args.restore_dialog:
        runs = backup.runs()
        if not runs:
            print("no backup history: use --backup-connected with --backup-include", file=sys.stderr)
            return None
        dialog = page.make_restore_dialog(runs[0])
    else:
        dialog = page.make_destination_dialog()
        if args.backup_dialog in ("password-new", "password-existing"):
            dialog.show_password_step("missing" if args.backup_dialog == "password-new" else "present",
                                      FAKE_FINGERPRINT)
    dialog.show()
    app.processEvents()
    image = dialog.grab()
    dialog.close()
    return image


SYNC_SHOTS = ("page", "first", "first-picked", "preview", "nothing", "conflicts", "progress", "done", "held", "held-open", "empty",
              "missing", "away", "toold", "settings", "remote")


def _fake_files(count: int, total: int, prefix: str, ext: str, first=()) -> list[tuple[str, int]]:
    """``count`` made-up files adding up to ``total`` bytes; ``first`` are listed before the rest."""
    files = list(first)
    rest = count - len(files)
    left = total - sum(size for _p, size in files)
    for i in range(rest):
        size = left // rest if i < rest - 1 else left - (left // rest) * (rest - 1)
        files.append((f"{prefix}/A7C{2300 + i}.{ext}", size))
    return files


def _fake_plan_item(direction: str, action: str, files: list[tuple[str, int]]):
    from fotothiki.core import unison as U

    path = files[0][0].rsplit("/", 1)[0]
    total = sum(size for _p, size in files)
    absent = U.SideState("absent")
    there = U.SideState("new" if action == "new" else "changed" if action == "changed" else "deleted", total, None, "dir")
    if direction == "to_b":
        item = U.Item(path, there, absent, False)
    else:
        item = U.Item(path, absent, there, False)
    return U.PlanItem(path, True, direction, action, total, item, tuple(files))


def _fake_conflicts():
    from datetime import datetime as dt

    from fotothiki.core import unison as U

    def edited(when: dt):
        return U.SideState("changed", 5600, when, "file")

    def conflict(path: str, a: U.SideState, b: U.SideState):
        item = U.Item(path, a, b, True)
        return U.PlanItem(path, False, U.CONFLICT, U.CHANGED, 0, item)

    folder = "Trips/2026/28-11-2026 Harbour walk/.fotothiki"
    return [
        conflict(f"{folder}/A7C01988.ARW.json", edited(dt(2026, 12, 5, 9, 2)), edited(dt(2026, 12, 3, 21, 14))),
        conflict(f"{folder}/A7C02003.ARW.json", edited(dt(2026, 12, 5, 9, 5)), edited(dt(2026, 12, 3, 21, 20))),
        conflict("Family/2026/.fotothiki/DSC04417.JPG.json", U.SideState("deleted"), edited(dt(2026, 12, 5, 18, 40))),
    ]


def _fake_preview(sync, nothing: bool = False):
    from datetime import datetime as dt

    from fotothiki.core import unison as U
    from fotothiki.sync import PreviewData

    if nothing:
        plan = U.Plan(())
    else:
        pantanasa = "Trips/2026/28-11-2026 Harbour walk"
        galini = "Trips/2026/04-12-2026 Old Town"
        items = [
            _fake_plan_item("to_a", "new", _fake_files(412, 18_600_000_000, "Trips/2026/01-12-2026 Beach", "ARW")),
            _fake_plan_item("to_a", "changed", _fake_files(38, 212_000, f"{pantanasa}/.fotothiki", "ARW.json")),
            _fake_plan_item("to_a", "deleted", _fake_files(57, 2_100_000_000, pantanasa, "ARW")),
            _fake_plan_item("to_b", "new", _fake_files(286, 12_600_000_000, galini, "ARW", first=[
                (f"{galini}/A7C02211.ARW", 47_200_000), (f"{galini}/A7C02212.ARW", 46_800_000),
                (f"{galini}/.fotothiki/A7C02212.ARW.json", 1_000)])),
            _fake_plan_item("to_b", "changed", _fake_files(9, 51_000, "Family/2026/.fotothiki", "JPG.json")),
            _fake_plan_item("to_b", "deleted", _fake_files(23, 900_000_000, "Archives/2019/Gavdos", "ARW")),
            *_fake_conflicts(),
        ]
        plan = U.Plan(tuple(items))
    pair = U.Pair(U.Side("This computer", Path("/fake/a"), "studio-pc"), U.Side("MacBook Pro", Path("/fake/b"), "mac"))
    return PreviewData("remote", pair, plan, None, "MacBook Pro", dt(2026, 12, 6, 22, 0), 0.0)


def _fake_held_batches():
    from datetime import datetime as dt

    from fotothiki.core import held

    pantanasa = "Trips/2026/28-11-2026 Harbour walk"
    first = [(f"{pantanasa}/A7C01944.ARW", 46_000_000), (f"{pantanasa}/A7C01945.ARW", 47_000_000)]
    group_a = _fake_files(57, 2_100_000_000, pantanasa, "ARW", first=first)
    group_b = _fake_files(9, 40_000, "Family/2026/.fotothiki", "JPG.json")
    group_c = _fake_files(246, 5_300_000_000, "Archives/2019/Gavdos", "ARW")
    new = held.Batch("2026-12-06_224105", dt(2026, 12, 6, 22, 41, 5),
                     tuple(held.HeldFile(p, s) for p, s in [*group_a, *group_b]))
    old = held.Batch("2026-11-12_090000", dt(2026, 11, 12, 9, 0, 0), tuple(held.HeldFile(p, s) for p, s in group_c))
    return [new, old]


def _make_fake_sync(state, tmp: Path, shot: str, mount: Path):
    """A SyncManager with made-up state: no ssh, no Unison, no holding folder is ever looked at."""
    from datetime import datetime as dt

    from PySide6.QtCore import QTimer

    from fotothiki import sync as sync_mod
    from fotothiki.core.sync_config import DriveConfig, PairState, RemoteConfig, SyncConfig
    from fotothiki.core.volumes import Volume as Vol

    cfg = SyncConfig(file_path=tmp / "sync.json", machine_name="studio-pc")
    cfg.set_library(Path.home() / "Pictures" / "Photos", state.drives.volumes)
    cfg.remote = RemoteConfig("alex-laptop", "alex", 22, "~/Pictures/Photos", "MacBook Pro",
                              "alex-laptop", "2026-12-06T21:50:00")
    cfg.drive = DriveConfig("fake-uuid-2tb", "2TBnvme", "Photos", "2026-11-28T21:40:00")
    today = dt.now().astimezone().replace(hour=22, minute=41, second=0, microsecond=0)
    cfg.pairs["remote"] = PairState(True, "2026-11-28T21:14:00", "everything matched")
    cfg.pairs["drive"] = PairState(shot == "away", "2026-11-28T21:40:00" if shot == "away" else "",
                                   "everything matched" if shot == "away" else "")
    sync = sync_mod.SyncManager(state.drives, cfg)
    sync._tool = ("", (2, 53, 7), "")
    sync._remote_looked = True
    status = sync_mod.RemoteStatus(sync_mod.R_OK, "", (2, 54, 0), "alex-laptop", "/Users/alex/Pictures/Photos")
    if shot == "away":
        status = sync_mod.RemoteStatus(sync_mod.R_AWAY, sync_mod.AWAY_TEXT)
    elif shot == "toold":
        status = sync_mod.RemoteStatus(sync_mod.R_TOO_OLD, "Unison on MacBook Pro is 2.48, too old to talk to 2.53.7 here. "
                                       "It needs 2.52 or newer: brew upgrade unison", (2, 48, 0))
    sync._remote = status
    sync._held = {sync_mod.LOCAL: sync_mod.HeldStats(312, 7_400_000_000),
                  sync_mod.REMOTE: sync_mod.HeldStats(18, 412_000_000), sync_mod.DRIVE: sync_mod.HeldStats(0, 0)}
    if shot == "missing":
        sync._tool = ("Unison is not installed on this computer.", None, "missing")
    sync.refresh_held = lambda expire=False: None  # type: ignore[method-assign]
    sync.check_remote = lambda: False  # type: ignore[method-assign]
    sync.look_at_remote_once = lambda: None  # type: ignore[method-assign]
    batches = _fake_held_batches()
    sync.load_held = lambda key: (QTimer.singleShot(0, lambda: sync.heldLoaded.emit(key, batches, "")), True)[1]  # type: ignore[method-assign]
    sync._fake_today = today  # type: ignore[attr-defined]
    return sync


def _inject_sync_sizes(window) -> None:
    lib = Path.home() / "Pictures" / "Photos"
    mount = Path(os.environ["FOTOTHIKI_SHOT_MOUNT"])
    window.sizes._sizes = {str(lib): 205_000_000_000, str(mount / "Photos"): 198_000_000_000}
    window.sizes.changed.emit()


def _grab_sync(app, window, state, sync, shot: str, args):
    """Fill the Sync page or one of its dialogs with made-up data and grab it. Nothing is started."""
    from datetime import datetime as dt

    from fotothiki.sync import PREVIEW, RUNNING, SyncOutcome
    from fotothiki.core import unison as U
    from fotothiki.ui import sync_dialogs as dlg

    page = window.content.sync_page
    state.set_page("sync")
    _inject_sync_sizes(window)
    _spin(app, lambda: False, 0.2)
    page.refresh()
    window.resize(1400, 900)
    if shot in ("page", "missing", "away", "toold"):
        _spin(app, lambda: False, 0.3)
        return window.grab().toImage()
    if shot in ("preview", "nothing", "conflicts", "progress", "done"):
        sync._pair_key = "remote"
        if shot in ("preview", "nothing", "conflicts"):
            sync._preview = _fake_preview(sync, nothing=shot == "nothing")
            sync._set_state(PREVIEW)
            sync.previewChanged.emit()
            if shot == "preview":
                page._toggle_line(U.TO_B, U.NEW)
        elif shot == "progress":
            sync._progress = U.Progress(41.0, 318, 825, 12_800_000_000, 31_200_000_000, 28 * 60, 10_900_000.0,
                                        "Trips/2026/01-12-2026 Beach/A7C02104.ARW", U.TO_A, "copy")
            sync._phase = "apply"
            sync._set_state(RUNNING)
            sync.progressChanged.emit(sync._progress)
        else:
            sync._config.mark_synced("remote", "698 copied, 80 deleted (held 30 days), 1 skipped", sync._fake_today)
            outcome = SyncOutcome("sync", "remote", True, False,
                                  "Synced MacBook Pro: 698 copied, 80 deleted (held 30 days), 1 skipped.",
                                  "698 copied, 80 deleted (held 30 days), 1 skipped", 698, 80,
                                  skipped=(("Family/2026/DSC04417.JPG", "the file is open in another program"),))
            sync._last_result = outcome
            sync.syncFinished.emit(outcome)
        _spin(app, lambda: False, 0.3)
        if shot != "conflicts":
            return window.grab().toImage()
        dialog = page.make_conflict_dialog()
    elif shot in ("first", "first-picked"):
        dialog = dlg.FirstSyncDialog(sync, "remote", {"local": 205_000_000_000, "other": 231_000_000_000}, window)
        if shot == "first-picked":
            dialog.this_choice.click()
    elif shot in ("held", "held-open", "empty"):
        if shot == "empty":
            dialog = dlg.EmptyHeldDialog(sync, "this computer", 312, 7_400_000_000, window)
        else:
            dialog = dlg.HeldDialog(sync, "local", "this computer", window, now=dt(2026, 12, 6, 23, 0))
            _spin(app, lambda: dialog.tree.topLevelItemCount() > 0, 5)
            if shot == "held-open":
                dialog.tree.topLevelItem(0).setExpanded(True)
                dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0).child(1))
            else:
                dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0))
    elif shot == "settings":
        dialog = dlg.SyncSettingsDialog(sync, window)
    else:  # remote
        dialog = dlg.RemoteDialog(sync, window)
        dialog.password_edit.setText("x" * 10)
    dialog.show()
    _spin(app, lambda: False, 0.4)
    image = dialog.grab().toImage()
    dialog.close()
    return image


STORAGE_STOPS = ("missing", "empty", "no-library", "other-library", "login", "host", "full", "outdated", "newer")
STORAGE_SHOTS = ("off", "on", "waiting", "syncing", "manual", "offline", "questions", "first-upload", "paused",
                 "comparing", "join-waits", "quit", "computers") + STORAGE_STOPS


def _make_fake_storage(state, tmp: Path, shot: str):
    """A StorageSync with made-up state: nothing is contacted, nothing is read from a library, no timer runs."""
    from datetime import datetime as dt
    from datetime import timedelta

    from fotothiki import storagesync as ss
    from fotothiki.core import storage_config as sc
    from fotothiki.core.storagesync import engine as eng

    on = shot not in ("off", "computers")
    cfg = sc.StorageConfig(file_path=tmp / "storage.json", enabled=on, kind=sc.KIND_S3 if on else "",
                           device_name="Studio PC")
    storage = ss.StorageSync(state.drives, cfg, autostart=False)
    today = dt.now().replace(hour=14, minute=32, second=0, microsecond=0)
    kwargs: dict = {"state": ss.IDLE, "last_sync": today}
    run = None
    problems = {"missing": eng.MISSING, "empty": eng.EMPTY, "no-library": eng.NO_LIBRARY,
                "other-library": eng.OTHER_LIBRARY, "login": ss.P_LOGIN, "host": ss.P_HOST, "full": ss.P_FULL,
                "outdated": eng.OUTDATED, "newer": eng.NEWER}
    if shot in ("waiting", "syncing", "manual", "offline", "quit"):
        kwargs["waiting"] = 12
    if shot == "waiting":
        pass
    elif shot == "syncing":
        kwargs["state"] = ss.SYNCING
        run = ss.Run(eng.MOVING, 4, 12, 410_000_000, 1_000_000_000, "Family/2026/DSC04417.JPG", eng.DOWN, 9_500_000.0,
                     52.0)
    elif shot == "manual":
        kwargs["automatic"] = False
        kwargs["last_sync"] = (today - timedelta(days=1)).replace(hour=19, minute=5)
    elif shot == "offline":
        kwargs["problem"] = ss.P_OFFLINE
    elif shot == "questions":
        kwargs["questions"] = 3
    elif shot in ("first-upload", "paused"):
        kwargs.update(joining=True, first_upload=True, last_sync=None)
        if shot == "first-upload":
            kwargs["state"] = ss.SYNCING
            run = ss.Run(eng.MOVING, 3_180, 48_112, 12_800_000_000, 205_000_000_000,
                         "Trips/2026/01-12-2026 Harbour/A7C02104.ARW", eng.UP, 10_900_000.0, 17_400.0)
        else:
            kwargs["paused"] = True
    elif shot == "comparing":
        kwargs.update(state=ss.COMPARING, joining=True, last_sync=None)
        run = ss.Run(eng.COMPARING, 21_400, 48_112, 0, 0, "Trips/2026/01-12-2026 Harbour/A7C02104.ARW")
    elif shot == "join-waits":
        kwargs.update(joining=True, join_waits=True, last_sync=None)
    elif shot in problems:
        kwargs["problem"] = problems[shot]
        kwargs["waiting"] = 214 if shot == "full" else 0
    if shot == "off":
        kwargs = {"state": ss.OFF}
    held_store = ss.HeldStats(57, 2_100_000_000)
    storage._status = ss.Status(**kwargs)
    storage._run = run
    if on:
        storage._storage = ss.StorageInfo(sc.KIND_S3, "S3", "s3.example.com · photos/library", 48_112, 205_000_000_000,
                                          held_store, 30, connected=shot not in ("offline", "login", "host"))
        storage._library = ss.LibraryInfo(Path("/studio/Photos"), "~/Pictures/Photos", True, 48_112, 205_000_000_000,
                                          "everything", ss.HeldStats(312, 7_400_000_000))
        storage._devices = [ss.DeviceRow("a", "Studio PC", today, True),
                            ss.DeviceRow("b", "Laptop", today.replace(hour=13, minute=50)),
                            ss.DeviceRow("c", "Phone", dt(2026, 12, 9, 22, 14))]
    return storage


def _grab_storage(app, window, state, storage, shot: str):
    """Show the Storage view (or the quit question) with made-up data and grab it. Nothing is started."""
    page = window.content.sync_page
    state.set_page("sync")
    window.resize(1400, 900)
    page._on_switch("computers" if shot == "computers" else "storage")  # as if the owner had pressed it
    storage.changed.emit()
    if storage._run is not None:
        storage.progressChanged.emit(storage._run)
    _spin(app, lambda: False, 0.4)
    if shot == "quit":
        dialog = window.make_quit_dialog(12)
        dialog.show()
        _spin(app, lambda: False, 0.4)
        image = dialog.grab().toImage()
        dialog.close()
        return image
    return window.grab().toImage()


def _show_from_previews(originals: Path, root: Path, tmp: Path) -> None:
    """Photos under ``originals`` show in ``root`` from previews made here, as storage sync would leave them."""
    from fotothiki.core import cloud, library as lib, preview
    from fotothiki.ui import main_window as mw

    shown = {}
    for file in sorted(originals.rglob("*")):
        if file.is_file() and lib.is_image(file):
            rel = file.relative_to(originals).as_posix()
            out = tmp / "previews" / f"{len(shown)}.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(preview.make(file))
            shown[rel] = str(out)

    def refresh(self, *_args) -> None:
        if cloud.set_shown(root, shown):
            self._on_sync_changed_paths([], from_storage=True)

    mw.MainWindow._refresh_cloud = refresh


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--folder", type=Path, help="folder to add as a root, expand and open")
    parser.add_argument("--open", dest="subdir", type=Path, help="deeper folder, relative to --folder, to open")
    parser.add_argument("--favorite", type=Path, action="append", default=[], help="folder to star (repeatable)")
    parser.add_argument("--size", type=_size, default=(1440, 900), metavar="WxH")
    parser.add_argument("--select", action="append", default=[], metavar="NAME", help="file name to select (repeatable)")
    parser.add_argument("--thumb-size", type=int, metavar="N", help="thumbnail size in logical px")
    parser.add_argument("--search", default="", metavar="TEXT", help="filter by file name")
    parser.add_argument("--scale", type=float, metavar="F", help="QT_SCALE_FACTOR, for a HiDPI render")
    parser.add_argument("--cache", type=Path, metavar="DIR", help="thumbnail cache folder (default: a temp dir)")
    parser.add_argument("--cloud", type=Path, metavar="DIR",
                        help="originals laid out as in --folder that this computer shows from previews only")
    parser.add_argument("--single", metavar="NAME", help="open this file (in the opened folder) in single view")
    parser.add_argument("--edits", metavar="JSON", help='edit settings to apply, e.g. \'{"shadows":60}\' (not saved)')
    parser.add_argument("--scroll-panel", action="store_true",
                        help="scroll the Edit panel to the bottom (needs --single), for a window too short to show it all")
    parser.add_argument("--crop", action="store_true", help="open the crop tool (needs --single)")
    parser.add_argument("--remove", action="store_true", help="open the Remove tool (needs --single)")
    parser.add_argument("--effects", action="store_true",
                        help="show the Effects panel instead of the Edit panel (needs --single; effect values go into --edits)")
    parser.add_argument("--presets", action="store_true", help="show the Presets panel (needs --single)")
    parser.add_argument("--preset", metavar="NAME", help="click the preset NAME in the panel (with --presets), or pick it in a dialog")
    parser.add_argument("--preset-search", metavar="TEXT", default="", help="type TEXT in the presets search field")
    parser.add_argument("--preset-group", action="append", default=[], metavar="NAME", help="open this group of presets (repeatable)")
    parser.add_argument("--preset-hover", metavar="NAME", help="rest the pointer on the preset NAME: the photo shows it")
    parser.add_argument("--preset-shot", choices=("apply", "folder", "result", "progress", "export", "delete", "bar"),
                        help="grab a presets dialog over the window, or the grid with the bar after applying --preset")
    parser.add_argument("--spot", action="append", default=[], metavar="TOOL:X,Y[;X,Y...]",
                        help="paint a spot: remove|heal|clone and points as fractions of the photo (repeatable)")
    parser.add_argument("--spot-size", type=int, default=30, metavar="N", help="brush size of the --spot strokes")
    parser.add_argument("--visualize", action="store_true", help="switch Visualize spots on")
    parser.add_argument("--zoom", choices=("fit", "fill", "100", "200", "400"), default="fit")
    parser.add_argument("--before", action="store_true", help="show the unedited photo")
    parser.add_argument("--full-view", action="store_true", help="full view (F), with the floating bar and the hint")
    parser.add_argument("--tab", choices=("favorites", "browse", "people", "tags"), default="browse")
    parser.add_argument("--export-dialog", action="store_true", help="open the export dialog and grab the dialog")
    parser.add_argument("--straighten-menu", action="store_true", help="grab the grid with the Auto straighten menu")
    parser.add_argument("--straighten-bar", choices=("running", "done"), help="grab the grid with the Auto straighten bar")
    parser.add_argument("--cut", action="append", default=[], metavar="NAME",
                        help="file name to show as cut (repeatable): dimmed in the grid, with the bar")
    parser.add_argument("--tree-menu", metavar="REL", help="grab the folder tree with the right-click menu of REL (relative to --folder)")
    parser.add_argument("--name-dialog", metavar="KIND:REL", help="grab the dialog: rename:REL or new:REL (relative to --folder)")
    parser.add_argument("--rename-menu", metavar="NAME", help="grab the grid with the right-click menu of the photo NAME (shows Rename…)")
    parser.add_argument("--rename-dialog", metavar="NAME[:NEWBASE]", help="grab the Rename photo dialog for NAME, with NEWBASE typed")
    parser.add_argument("--rename-bar", action="store_true", help="grab the grid with the bar after a (made-up) rename")
    parser.add_argument("--tag", action="append", default=[], metavar="NAME:TAG",
                        help="put TAG on the file NAME of the opened folder first (repeatable); writes a sidecar, "
                             "so --folder must be inside the system temp folder")
    parser.add_argument("--show-tag", action="append", default=[], metavar="TAG",
                        help="show the photos with TAG in the grid (after --tag); repeat it for the photos that have all")
    parser.add_argument("--tag-list-menu", metavar="TAG", help="grab the Tags tab with the right-click menu of TAG")
    parser.add_argument("--tag-rename-dialog", metavar="TAG", help="grab the Rename tag dialog for TAG over the window")
    parser.add_argument("--tag-filter", metavar="TEXT", help="type TEXT in the Tags tab's \"Find a tag\" field")
    parser.add_argument("--search-tags", metavar="TEXT", help="type TEXT in the search field and grab the window with the tag suggestions")
    parser.add_argument("--tag-box", nargs="?", const="", default=None, metavar="TEXT",
                        help="open the tag box for the --select photos (or the --single one), type TEXT, grab the window")
    parser.add_argument("--tag-bar", action="store_true", help="grab the grid with the bar after a (made-up) tagging")
    parser.add_argument("--tag-menu", action="store_true", help="grab the grid with the right-click menu (shows Tags…)")
    parser.add_argument("--cut-folder", metavar="REL", help="show REL (relative to --folder) as cut: dimmed row and the bar")
    parser.add_argument("--move-bar", choices=("done",), help="grab the grid with the bar after a (made-up) move")
    parser.add_argument("--crop-auto", action="store_true", help="press Auto in the Crop panel and grab it (needs --crop)")
    parser.add_argument("--help-dialog", action="store_true", help="grab the window with the Keyboard shortcuts dialog")
    parser.add_argument("--export-run", type=Path, metavar="DIR",
                        help="export the dialog's scope into DIR and grab the finished page")
    parser.add_argument("--export-sizes", default="", metavar="IDS", help="comma-separated preset ids to tick")
    parser.add_argument("--export-custom", type=int, metavar="PX", help="tick the custom width and set it")
    parser.add_argument("--export-format", choices=("jpeg", "webp"), default="jpeg")
    parser.add_argument("--import-card", type=Path, metavar="DIR",
                        help="a folder with a DCIM tree that stands in for a mounted camera card")
    parser.add_argument("--import-card-name", default="Untitled", metavar="LABEL")
    parser.add_argument("--import-shot", default="dialog",
                        choices=("banner", "dialog", "copying", "done", "banner-copying", "banner-done"))
    parser.add_argument("--import-into", type=Path, metavar="DIR", help="the base folder of the import")
    parser.add_argument("--import-name", action="append", default=[], metavar="YYYY-MM-DD:TEXT",
                        help="name a day folder (repeatable)")
    parser.add_argument("--import-layout", choices=("year_day", "day"), default="year_day")
    parser.add_argument("--share-menu", action="store_true", help="grab the grid with the right-click menu (Share as gallery…)")
    parser.add_argument("--share-dialog", action="store_true", help="grab the Share dialog")
    parser.add_argument("--share-mode", choices=("new", "add"), default="new")
    parser.add_argument("--share-title", metavar="TEXT", help="the gallery title to type in the Share dialog")
    parser.add_argument("--share-shot", choices=("uploading", "done", "stopped", "bar-uploading", "bar-done", "bar-stopped"),
                        help="really share the selection to the fake server and grab this state")
    parser.add_argument("--gallery-connect", nargs="?", const="form", choices=("form", "ok", "error"),
                        help="grab the Connect dialog (form: filled in; ok / error: after Save against the fake server)")
    parser.add_argument("--galleries-page", action="store_true", help="show the Shared galleries page")
    parser.add_argument("--no-gallery-server", action="store_true", help="with --galleries-page: no server set up yet")
    parser.add_argument("--backup-page", action="store_true", help="show the Backup page")
    parser.add_argument("--backup-include", type=Path, action="append", default=[], metavar="PATH",
                        help="mark a folder 'include in backup' (repeatable; temp config, never the real one)")
    parser.add_argument("--backup-exclude", type=Path, action="append", default=[], metavar="PATH",
                        help="mark a folder 'exclude from backup' (repeatable)")
    parser.add_argument("--fake-external", action="append", default=[], metavar="LABEL:REL",
                        help="map a folder on a drive that is not mounted, to show 'Not connected' (repeatable)")
    parser.add_argument("--backup-external", action="append", default=[], metavar="LABEL:REL[:DAY]",
                        help="an included folder on a drive that is not mounted, optionally last backed up on DAY")
    parser.add_argument("--backup-connected", action="store_true",
                        help="make a local restic repository (temp), open it and back up the --backup-include folders")
    parser.add_argument("--backup-progress", action="store_true", help="show the running state with made-up numbers")
    parser.add_argument("--backup-dialog", choices=("connect", "password-new", "password-existing", "connected"),
                        help="grab the backup storage dialog in this state")
    parser.add_argument("--restore-dialog", action="store_true", help="grab the restore dialog (needs --backup-connected)")
    parser.add_argument("--backup-host", metavar="HOST:USER",
                        help="look connected to this backup server without any network (for the 'connected' dialog)")
    parser.add_argument("--no-restic", action="store_true", help="act as if restic were not installed")
    parser.add_argument("--sync-page", action="store_true",
                        help="show the Sync page with made-up data (no ssh, no Unison, no holding folder is touched)")
    parser.add_argument("--sync-shot", choices=SYNC_SHOTS,
                        help="grab the Sync page or one of its dialogs with made-up data: " + ", ".join(SYNC_SHOTS))
    parser.add_argument("--storage-shot", choices=STORAGE_SHOTS,
                        help="grab the Storage view of the Sync page (or the quit question) with made-up data: "
                             + ", ".join(STORAGE_SHOTS))
    parser.add_argument("--other-scan", choices=OTHER_SCAN_SHOTS,
                        help="show the People tab (or its dialog) for the other computer's scan, with made-up data "
                             "(no network, no real record): " + ", ".join(OTHER_SCAN_SHOTS))
    parser.add_argument("--panel-width", type=int, metavar="PX", help="the width of the folder panel (240 to 720)")
    args = parser.parse_args()
    if args.other_scan:
        args.tab = "people"
    if args.full_view and not args.single:
        parser.error("--full-view needs --single")
    if args.crop and not args.single:
        parser.error("--crop needs --single")
    if args.crop_auto and not (args.crop and args.single):
        parser.error("--crop-auto needs --single and --crop")
    if args.effects and not args.single:
        parser.error("--effects needs --single")
    if args.presets and not args.single:
        parser.error("--presets needs --single")
    if args.remove and not args.single:
        parser.error("--remove needs --single")
    if args.remove and args.crop:
        parser.error("--remove and --crop cannot be combined")
    if (args.spot or args.visualize) and not args.remove:
        parser.error("--spot and --visualize need --remove")
    spots = [_parse_spot(parser, text) for text in args.spot]
    tag_jobs: list[tuple[str, str]] = []
    for text in args.tag:
        name, _, tag = text.partition(":")
        if not name or not tag.strip():
            parser.error(f"--tag wants NAME:TAG, not {text!r}")
        tag_jobs.append((name, tag))
    if tag_jobs:
        temp_root = Path(tempfile.gettempdir()).resolve()
        if args.folder is None or temp_root not in args.folder.resolve().parents:
            parser.error(f"--tag writes a sidecar next to the photo, so --folder must be a folder inside "
                         f"{temp_root} (use a copy; a real photo folder is never written to)")
    if (args.tag_box is not None or args.tag_bar or args.tag_menu) and args.folder is None:
        parser.error("--tag-box, --tag-bar and --tag-menu need --folder")
    if args.backup_host and (args.backup_page or args.backup_connected):
        parser.error("--backup-host is for dialogs only: the page would try to reach the server")
    if args.no_restic:
        restic_mod.find_restic = lambda: None
    repo_dir = Path(_temp_scratch.name) / "restic-repo"
    if args.backup_connected:
        os.environ["FOTOTHIKI_BACKUP_REPO"] = str(repo_dir)

    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())

    with tempfile.TemporaryDirectory() as tmp:
        settings = QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
        fakes = []
        for spec in args.fake_external:
            label, _, rel = spec.partition(":")
            fakes.append(FolderRef(Path("/Volumes") / label / rel, f"fake-{label}", label, rel.strip("/")).to_dict())
        if fakes:
            settings.setValue("library/root_refs", json.dumps(fakes))
        drives = None
        sync_shot = args.sync_shot or ("page" if args.sync_page else None)
        fake_sync_shot = sync_shot or ("page" if args.storage_shot else None)
        if fake_sync_shot:
            # Made-up data only. HOME becomes a temp folder, so "~/Pictures/Photos" is drawn without a
            # real folder, the real library, ssh, Unison or any holding folder ever being looked at.
            os.environ["HOME"] = str(Path(tmp) / "home")
            os.environ["USERPROFILE"] = os.environ["HOME"]  # Path.home() reads this one on Windows
            (Path(tmp) / "home" / "Pictures" / "Photos").mkdir(parents=True)
            mount = Path(tmp) / "media" / "2TBnvme"
            (mount / "Photos").mkdir(parents=True)
            os.environ["FOTOTHIKI_SHOT_MOUNT"] = str(mount)
            os.environ["FOTOTHIKI_SYNC_STATE"] = str(Path(tmp) / "unison-state")
            plugged = [] if fake_sync_shot == "away" else [Volume(mount, "2TBnvme", "fake-uuid-2tb", True)]
            drives = VolumeMonitor(lambda: list(plugged), watch=False)
        if args.import_card is not None:
            card_volume = Volume(args.import_card.resolve(), args.import_card_name, "fake-card", True)
            drives = VolumeMonitor(lambda: [card_volume], watch=False)
        state = AppState(settings, drives=drives)
        session = EditSession(persist=False)  # never write sidecars into the photo folder
        gallery_shot = bool(args.share_menu or args.share_dialog or args.share_shot or args.gallery_connect
                            or args.galleries_page)
        fake_server = galleries = None
        if gallery_shot:
            from datetime import date as _date

            from gallery_support import FakeGalleryServer

            from fotothiki.core import galleries as gcore

            fake_server = FakeGalleryServer(key=GALLERY_KEY)
            fake_server.today = _date(2026, 12, 4)
            if not (args.gallery_connect or args.no_gallery_server):
                gcore.save_config(gcore.GalleryConfig(fake_server.url))
                gcore.set_key(fake_server.url, GALLERY_KEY)
            galleries = GalleryManager(client_factory=_quick_client, today=lambda: _date(2026, 12, 4))
            import atexit

            atexit.register(galleries.shutdown)  # whatever way the run ends, no worker outlives the manager
        backup = BackupManager(state.drives, BackupConfig(file_path=Path(tmp) / "backup.json"),
                               protected=lambda: state.roots)
        sync = (_make_fake_sync(state, Path(tmp), fake_sync_shot, Path(tmp) / "media" / "2TBnvme")
                if fake_sync_shot else None)
        storage = _make_fake_storage(state, Path(tmp), args.storage_shot) if args.storage_shot else None
        people = _make_other_scan_people(state, Path(tmp)) if args.other_scan else None
        if args.cloud is not None and args.folder is not None:
            _show_from_previews(args.cloud.resolve(), args.folder.resolve(), Path(tmp))
        window = MainWindow(state, session, backup, galleries, sync=sync, people=people, storage=storage)
        if args.panel_width:
            state.set_folder_panel_width(args.panel_width)
        for path in args.backup_include:
            backup.include(path.resolve())
        for path in args.backup_exclude:
            backup.exclude(path.resolve())
        for spec in args.backup_external:
            _add_external(backup, spec)
        if args.backup_host:
            _fake_connected(backup, args.backup_host)
        window.resize(*args.size)
        for favorite in args.favorite:
            state.toggle_favorite(favorite.resolve())
        if args.folder is not None:
            root = args.folder.resolve()
            window.open_root(root)
            if args.subdir is not None:
                state.open_folder(root / args.subdir)
        window.folder_panel.set_tab(window.folder_panel.tab_index(args.tab))

        if args.thumb_size:
            state.set_thumbnail_size(args.thumb_size)
        if args.search:
            state.set_search(args.search)
        if args.backup_page:
            state.set_page("backup")
        if args.backup_connected and not _connect_local_backup(app, backup, repo_dir):
            return 1
        if args.backup_progress:
            backup._set_state("running")  # a made-up run: nothing is started
            backup.progressChanged.emit(RunProgress(1, 2, "~/Pictures/barbara", 37.0, 312, 1410,
                                                    1_200_000_000, 2_200_000_000, 240))
        window.show()  # offscreen, but the view needs real geometry to know what is visible
        _spin(app, lambda: not window.sizes.busy(), 120)  # the folder sizes are counted in the background
        if args.backup_page:  # the grid is hidden behind the page, so its thumbnails are not waited for
            _spin(app, lambda: not window.content.catalog.loading, 30)
        else:
            _wait_until_ready(app, window)
        if args.backup_page:
            _spin(app, lambda: not backup.busy and backup.state in ("idle", "running"), 60)
        if tag_jobs:
            _spin(app, lambda: not window.tags.busy, 60)
            for name, tag in tag_jobs:
                photo = _photo_named(window, name)
                if photo is None:
                    print(f"{name} is not in the opened folder", file=sys.stderr)
                    return 1
                window.tags.add([photo.path], tag)
            _spin(app, lambda: False, 0.2)
        if args.tag_list_menu or args.tag_rename_dialog or args.tag_filter:
            args.tab = "tags"
            window.folder_panel.set_tab(window.folder_panel.tab_index("tags"))
        if args.tab == "tags":
            _spin(app, lambda: not window.tags.busy, 60)  # the list is read from the record, which is brought up to date
            _spin(app, lambda: False, 0.2)
        if args.tag_filter:
            window.folder_panel.tag_list.set_filter(args.tag_filter)
        if args.show_tag:
            _spin(app, lambda: not window.tags.busy, 60)
            state.show_tag(args.show_tag[0])
            for more in args.show_tag[1:]:
                state.toggle_shown_tag(more)
            _wait_until_ready(app, window)
        if args.select:
            paths = [p.path for p in window.content.catalog.photos if p.name in set(args.select)]
            window.content.grid.select_paths(paths)
            _wait_until_ready(app, window)
        if args.cut:
            window.mover.cut([p.path for p in window.content.catalog.photos if p.name in set(args.cut)])
        if args.cut_folder is not None:
            if args.folder is None:
                parser.error("--cut-folder needs --folder")
            window.mover.cut_folder_at(args.folder.resolve() / args.cut_folder)
        if args.tag_bar:
            _fake_tag_report(window)
        if args.move_bar:
            _fake_move_report(window)
        if args.rename_bar:
            _fake_rename_report(window)
        if args.single:
            photos = [p.path for p in window.content.catalog.photos if p.name == args.single]
            if not photos:
                print(f"{args.single} is not in the opened folder", file=sys.stderr)
                return 1
            state.open_photo(photos[0])
            if args.edits:
                session.set_settings(EditSettings.from_dict(json.loads(args.edits)))
            state.set_side_panel("presets" if args.presets else "effects" if args.effects else "edit")
            state.set_edit_panel_open(True)
            if args.zoom in ("fit", "fill", "100"):
                state.set_zoom_mode(args.zoom)
            else:
                state.set_zoom_scale(int(args.zoom) / 100)
            state.set_show_before(args.before)
            _wait_until_single_ready(app, window)
            if args.scroll_panel:
                app.processEvents()
                window.edit_panel.scroll_to_bottom()
                app.processEvents()
            if args.presets:
                panel = window.presets_panel
                if args.preset_search:
                    panel.list.search.setText(args.preset_search)
                for group in args.preset_group:
                    panel.list.expand_group(group)
                if args.preset:
                    chosen = panel.list.model.find_named(args.preset)
                    if not chosen:
                        print(f"no preset called {args.preset}", file=sys.stderr)
                        return 1
                    panel.apply_entry(chosen[0])
                    _wait_until_single_ready(app, window)
                if args.preset_hover:
                    chosen = panel.list.model.find_named(args.preset_hover)
                    if not chosen:
                        print(f"no preset called {args.preset_hover}", file=sys.stderr)
                        return 1
                    panel.list.reveal(chosen[0])
                    panel._on_hovered(chosen[0])
                    _wait_until_single_ready(app, window)
                _spin(app, lambda: False, 0.3)
            if args.crop:
                state.set_crop_mode(True)
                _wait_until_single_ready(app, window)
            if args.crop_auto:
                if not _spin(app, lambda: session.source is not None, 120):
                    print("the photo's source did not arrive", file=sys.stderr)
                    return 1
                window.crop_panel.auto_button.click()
                _spin(app, lambda: False, 0.3)
            if args.remove:
                state.set_remove_mode(True)
                _wait_until_single_ready(app, window)
                if args.visualize:
                    state.set_visualize_spots(True)
                if spots:
                    if not _spin(app, lambda: session.source is not None, 120):
                        print("the photo's source did not arrive", file=sys.stderr)
                        return 1
                    for tool, points in spots:
                        session.set_brush_tool(tool)
                        session.set_brush_size(args.spot_size)
                        session.add_spot(points)
                _wait_until_single_ready(app, window)
            if args.full_view:
                state.set_full_view(True)
                _wait_until_single_ready(app, window)
                _spin(app, lambda: False, 0.3)
        if fake_server is not None:
            _fill_fake_server(fake_server, _cover_jpegs(window))
        if args.other_scan:
            _show_other_scan(app, window, args.other_scan)
        if args.other_scan in ("dialog", "problem"):
            image = _grab_other_scan_dialog(app, window, args.other_scan)
        elif args.storage_shot:
            _inject_sync_sizes(window)
            image = _grab_storage(app, window, state, storage, args.storage_shot)
        elif sync_shot:
            image = _grab_sync(app, window, state, sync, sync_shot, args)
        elif args.backup_dialog or args.restore_dialog:
            image = _grab_backup_dialog(app, window, backup, args)
        elif args.gallery_connect:
            image = _grab_connect(app, window, fake_server, args)
        elif args.galleries_page:
            image = _grab_galleries_page(app, window, state, fake_server)
        elif args.share_dialog or args.share_shot:
            image = _grab_share(app, window, state, fake_server, args)
            if image is None:
                return 1
        elif args.share_menu:
            image = _grab_straighten_menu(app, window)
            if image is None:
                return 1
        elif args.import_card is not None:
            image = _grab_import(app, window, state, args, Path(tmp))
            if image is None:
                return 1
        elif args.help_dialog:
            image = _grab_help_dialog(app, window)
        elif args.tree_menu is not None:
            image = _grab_tree_menu(app, window, args.folder.resolve(), args.tree_menu)
            if image is None:
                return 1
        elif args.rename_menu is not None:
            image = _grab_rename_menu(app, window, args.rename_menu)
            if image is None:
                return 1
        elif args.tag_box is not None:
            image = _grab_tag_box(app, window, args.tag_box)
            if image is None:
                return 1
        elif args.tag_menu:
            image = _grab_tag_menu(app, window)
        elif args.tag_list_menu is not None:
            image = _grab_tag_list_menu(app, window, args.tag_list_menu)
            if image is None:
                return 1
        elif args.tag_rename_dialog is not None:
            image = _grab_tag_rename_dialog(app, window, args.tag_rename_dialog)
            if image is None:
                return 1
        elif args.search_tags is not None:
            image = _grab_search_tags(app, window, args.search_tags)
            if image is None:
                return 1
        elif args.rename_dialog:
            image = _grab_rename_dialog(app, window, args.rename_dialog)
            if image is None:
                return 1
        elif args.name_dialog:
            image = _grab_name_dialog(app, window, args.folder.resolve(), args.name_dialog)
            if image is None:
                return 1
        elif args.preset_shot:
            image = _grab_preset_shot(app, window, state, args.preset_shot, args)
            if image is None:
                return 1
        elif args.straighten_menu:
            image = _grab_straighten_menu(app, window)
        elif args.straighten_bar:
            image = _grab_straighten_bar(app, window, args.straighten_bar)
            if image is None:
                return 1
        elif args.export_dialog or args.export_run is not None:
            image = _grab_export_dialog(app, window, state, args)
        else:
            image = window.grab()
        window.shutdown()
        if fake_server is not None:
            fake_server.close()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if not image.save(str(args.output)):
            print(f"could not write {args.output}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
