import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageStat
from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtTest import QTest

from conftest import wait_until
from fotothiki.core import export as core_export
from fotothiki.core import sidecar
from fotothiki.core.develop import EditSettings
from fotothiki.core.presets import user_presets_path
from fotothiki.state import AppState, ExportPrefs
from fotothiki.ui.export_dialog import ExportDialog, summary_text
from fotothiki.ui.main_window import MainWindow

LEFT = Qt.MouseButton.LeftButton


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FOTOTHIKI_CONFIG_DIR", str(tmp_path / "cfg"))


def make_folder(tmp_path, count=5, size=(300, 200), color=(100, 100, 100)):
    folder = tmp_path / "photos"
    folder.mkdir()
    for i in range(count):
        Image.new("RGB", size, color).save(folder / f"IMG_{i}.jpg", quality=95)
    return folder


def open_window(qapp, state, folder, count):
    window = MainWindow(state)
    window.resize(1300, 800)
    window.show()
    state.open_folder(folder)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.grid.model().rowCount() == count)
    state.set_sort(key="name", descending=False)
    return window


@pytest.fixture
def env(qapp, state, tmp_path):
    folder = make_folder(tmp_path)
    window = open_window(qapp, state, folder, 5)
    yield window, folder
    window.shutdown()


_dialogs: list[ExportDialog] = []


@pytest.fixture(autouse=True)
def close_dialogs():
    yield
    while _dialogs:  # a leftover modal dialog would swallow the next test's shortcuts
        dialog = _dialogs.pop()
        dialog.shutdown()
        dialog.close()


def dialog_for(window) -> ExportDialog:
    dialog = window.make_export_dialog()
    _dialogs.append(dialog)
    return dialog


def finish(qapp, dialog):
    wait_until(qapp, lambda: dialog.page == "done")


def tick_only(dialog, *ids):
    for key, row in dialog.size_rows.items():
        row.setChecked(key in ids)
    dialog.custom_row.setChecked(False)


# ---- scope ----------------------------------------------------------------------------
def test_default_scope_single_view(env):
    window, folder = env
    window.content.catalog  # noqa: B018
    window._state.open_photo(folder / "IMG_2.jpg")
    dialog = dialog_for(window)
    assert dialog.scope() == "this" and dialog.photos() == [folder / "IMG_2.jpg"]
    assert dialog.scope_rows["this"].detail() == "IMG_2"


def test_default_scope_grid_selection_sizes(env, state):
    window, folder = env
    grid = window.content.grid
    dialog = dialog_for(window)  # nothing selected
    assert dialog.scope() == "folder" and len(dialog.photos()) == 5
    assert not dialog.scope_rows["this"].isEnabled() and not dialog.scope_rows["selection"].isEnabled()

    grid.select_paths([folder / "IMG_3.jpg"])
    dialog = dialog_for(window)
    assert dialog.scope() == "this" and dialog.photos() == [folder / "IMG_3.jpg"]
    assert dialog.scope_rows["selection"].isEnabled()

    grid.select_paths([folder / "IMG_1.jpg", folder / "IMG_4.jpg"])
    dialog = dialog_for(window)
    assert dialog.scope() == "selection" and dialog.photos() == [folder / "IMG_1.jpg", folder / "IMG_4.jpg"]
    assert dialog.scope_rows["selection"].detail() == "2" and dialog.scope_rows["folder"].detail() == "5"
    assert dialog.scope_rows["this"].detail() == "IMG_1"  # the first selected photo


def test_whole_folder_ignores_search_and_respects_subfolders(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=3)
    (folder / "sub").mkdir()
    Image.new("RGB", (60, 40)).save(folder / "sub" / "DEEP.jpg")
    window = open_window(qapp, state, folder, 3)
    state.set_search("IMG_1")
    wait_until(qapp, lambda: window.content.grid.model().rowCount() == 1)
    dialog = dialog_for(window)
    dialog.set_scope("folder")
    assert len(dialog.photos()) == 3 and dialog.scope_rows["folder"].detail() == "3"
    state.set_search("")
    state.set_include_subfolders(True)
    wait_until(qapp, lambda: not window.content.catalog.loading and window.content.catalog.total == 4)
    assert len(dialog_for(window).photos()) == 4
    window.shutdown()


def test_scope_radio_buttons_are_exclusive_and_clickable(env):
    window, folder = env
    window.content.grid.select_paths([folder / "IMG_0.jpg", folder / "IMG_1.jpg"])
    dialog = dialog_for(window)
    dialog.show()
    QTest.mouseClick(dialog.scope_rows["folder"], LEFT)
    assert dialog.scope() == "folder" and not dialog.scope_rows["selection"].isChecked()
    assert summary_text(5, 1) in dialog.summary.text()


# ---- counts, summary, buttons -------------------------------------------------------------
def test_summary_text():
    assert summary_text(8, 3) == "8 photos × 3 sizes = 24 files"
    assert summary_text(1, 1) == "1 photo × 1 size = 1 file"
    assert summary_text(1, 2) == "1 photo × 2 sizes = 2 files"
    assert summary_text(4, 0) == "Tick at least one size"


def test_counts_follow_ticks_and_scope(env):
    window, folder = env
    window.content.grid.select_paths([folder / f"IMG_{i}.jpg" for i in range(3)])
    dialog = dialog_for(window)
    tick_only(dialog, "facebook-feed", "instagram-portrait")
    assert dialog.summary.text() == "3 photos × 2 sizes = 6 files"
    assert dialog.export_button.text() == "Export 6 files" and dialog.export_button.isEnabled()
    dialog.size_rows["original"].setChecked(True)
    assert dialog.summary.text() == "3 photos × 3 sizes = 9 files"
    dialog.set_scope("folder")
    assert dialog.summary.text() == "5 photos × 3 sizes = 15 files"
    dialog.custom_row.setChecked(True)
    assert dialog.file_count() == 20
    dialog.set_scope("this")
    tick_only(dialog, "original")
    assert dialog.summary.text() == "1 photo × 1 size = 1 file" and dialog.export_button.text() == "Export 1 file"


def test_primary_button_disabled_without_sizes(env):
    window, _ = env
    dialog = dialog_for(window)
    tick_only(dialog)
    assert dialog.summary.text() == "Tick at least one size"
    assert not dialog.export_button.isEnabled() and dialog.export_button.text() == "Export"
    dialog.start_export()  # does nothing
    assert dialog.page == "form" and not dialog.is_running()


def test_custom_width_editing_ticks_it_and_is_bounded(env):
    window, _ = env
    dialog = dialog_for(window)
    dialog.show()
    tick_only(dialog)
    assert dialog.custom_width.value() == 1600 and not dialog.custom_row.isChecked()
    edit = dialog.custom_width.lineEdit()
    edit.selectAll()
    QTest.keyClicks(edit, "900")
    assert dialog.custom_row.isChecked() and dialog.custom_width.value() == 900
    assert [p.id for p in dialog.selected_presets()] == ["custom-900w"]
    dialog.custom_width.setValue(5)
    assert dialog.custom_width.value() == 16
    dialog.custom_width.setValue(99999)
    assert dialog.custom_width.value() == 20000


def test_shape_control_dims_without_exact_sizes(env):
    window, _ = env
    dialog = dialog_for(window)
    tick_only(dialog, "original", "facebook-feed")
    assert not dialog.shape.isEnabled()
    dialog.custom_row.setChecked(True)
    assert not dialog.shape.isEnabled()
    dialog.size_rows["instagram-square"].setChecked(True)
    assert dialog.shape.isEnabled()
    assert dialog.fit() == "crop"
    dialog.shape.setCurrentIndex(1)
    assert dialog.fit() == "border"


def test_size_list_follows_presets_file_with_right_aligned_details(env):
    window, _ = env
    dialog = dialog_for(window)
    assert list(dialog.size_rows)[:3] == ["original", "facebook-feed", "facebook-story"]
    assert dialog.size_rows["original"].detail() == "full resolution"
    assert dialog.size_rows["facebook-feed"].detail() == "2048 px long edge"
    assert dialog.size_rows["instagram-landscape"].detail() == "1080 × 566"
    assert not dialog.problem_label.isVisibleTo(dialog)


def test_bad_presets_file_shows_problem(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=2)
    window = open_window(qapp, state, folder, 2)
    user_presets_path().write_text("{ nope")
    dialog = dialog_for(window)
    assert dialog.problem_label.isVisibleTo(dialog) and "Could not use" in dialog.problem_label.text()
    assert "instagram-portrait" in dialog.size_rows  # built-in presets are used
    window.shutdown()


def test_edit_presets_opens_the_file(env, monkeypatch):
    window, _ = env
    dialog = dialog_for(window)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    dialog.edit_presets_button.click()
    assert opened == [QUrl.fromLocalFile(str(user_presets_path()))]
    assert "next time" in dialog.edit_presets_button.toolTip()


def test_destination_default_browse_and_tooltip(env, monkeypatch, tmp_path):
    window, folder = env
    dialog = dialog_for(window)
    assert dialog.destination() == folder / "export"
    assert dialog.path_field.toolTip() == str(folder / "export")
    chosen = tmp_path / "elsewhere" / "a" / "very" / "long" / "path" / "indeed" / "yes"
    monkeypatch.setattr("fotothiki.ui.export_dialog.QFileDialog.getExistingDirectory", lambda *a, **k: str(chosen))
    dialog.browse_button.click()
    assert dialog.destination() == chosen and dialog.path_field.toolTip() == str(chosen)
    dialog.path_field.resize(150, 34)
    assert "…" in dialog.path_field.shown_text() and dialog.path_field.shown_text().endswith("yes")


# ---- format and remembered settings -------------------------------------------------------------
def test_quality_is_remembered_per_format(env):
    window, _ = env
    dialog = dialog_for(window)
    assert dialog.fmt() == "jpeg" and dialog.quality.value() == 90
    dialog.quality.setValue(70)
    dialog.format_control.setCurrentIndex(1)
    assert dialog.fmt() == "webp" and dialog.quality.value() == 85
    dialog.quality.setValue(60)
    dialog.format_control.setCurrentIndex(0)
    assert dialog.quality.value() == 70
    dialog.format_control.setCurrentIndex(1)
    assert dialog.quality.value() == 60


def test_prefs_round_trip_through_a_new_app_state(env, settings):
    window, folder = env
    window.content.grid.select_paths([folder / "IMG_0.jpg", folder / "IMG_1.jpg"])
    dialog = dialog_for(window)
    tick_only(dialog, "facebook-story", "instagram-square")
    dialog.custom_width.setValue(900)
    dialog.shape.setCurrentIndex(1)
    dialog.format_control.setCurrentIndex(1)
    dialog.quality.setValue(61)
    dialog.format_control.setCurrentIndex(0)
    dialog.quality.setValue(77)
    dialog.set_scope("folder")
    dialog.set_destination(folder / "elsewhere")

    again = AppState(QSettings(settings.fileName(), QSettings.Format.IniFormat))
    prefs = again.export_prefs()
    assert prefs == ExportPrefs(preset_ids=("facebook-story", "instagram-square"), custom_width=900, custom_on=True,
                                fit="border", fmt="jpeg", quality_jpeg=77, quality_webp=61)

    reopened = dialog_for(window)  # a fresh dialog reads them back; scope and destination are not remembered
    assert [k for k, r in reopened.size_rows.items() if r.isChecked()] == ["facebook-story", "instagram-square"]
    assert reopened.custom_row.isChecked() and reopened.custom_width.value() == 900
    assert reopened.fit() == "border" and reopened.fmt() == "jpeg" and reopened.quality.value() == 77
    reopened.format_control.setCurrentIndex(1)
    assert reopened.quality.value() == 61
    assert reopened.scope() == "selection" and reopened.destination() == folder / "export"


def test_prefs_garbage_falls_back(settings, qapp):
    settings.setValue("export/custom_width", 5)
    settings.setValue("export/format", "gif")
    settings.setValue("export/fit", "stretch")
    settings.setValue("export/quality_jpeg", 900)
    prefs = AppState(settings).export_prefs()
    assert (prefs.custom_width, prefs.fmt, prefs.fit, prefs.quality_jpeg) == (16, "jpeg", "crop", 100)


# ---- running --------------------------------------------------------------------------------------
def webp_dims(path):
    with Image.open(path) as image:
        return image.format, image.size


def mean_value(path):
    with Image.open(path) as image:
        return ImageStat.Stat(image.convert("L")).mean[0]


def test_real_export_webp_two_sizes_with_edit(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=3)
    sidecar.save_edits(folder / "IMG_1.jpg", EditSettings(exposure=1.5))
    window = open_window(qapp, state, folder, 3)
    dest = tmp_path / "out"
    dialog = dialog_for(window)
    dialog.show()
    dialog.set_scope("folder")
    tick_only(dialog, "instagram-square")
    dialog.custom_width.setValue(100)
    dialog.format_control.setCurrentIndex(1)
    dialog.set_destination(dest)
    assert dialog.export_button.text() == "Export 6 files"
    QTest.mouseClick(dialog.export_button, LEFT)
    assert dialog.page == "running" and dialog.is_running()
    finish(qapp, dialog)
    assert dialog.done_title.text() == "6 files written"
    assert dialog.done_path.path() == str(dest) and dialog.reveal_button.isEnabled()
    assert not dialog.failures.isVisibleTo(dialog)
    assert not dialog.is_running()

    for i in range(3):
        assert webp_dims(dest / "instagram-square" / f"IMG_{i}.webp") == ("WEBP", (1080, 1080))
        assert webp_dims(dest / "custom-100w" / f"IMG_{i}.webp") == ("WEBP", (100, 67))
    plain = mean_value(dest / "custom-100w" / "IMG_0.webp")
    assert mean_value(dest / "custom-100w" / "IMG_1.webp") > plain + 20  # the saved edit was applied
    assert abs(mean_value(dest / "custom-100w" / "IMG_2.webp") - plain) < 2
    assert not list(dest.rglob("*.tmp"))
    assert sorted(p.name for p in folder.iterdir()) == [".fotothiki", "IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg"]

    QTest.mouseClick(dialog.done_button, LEFT)
    assert dialog.result() == 1
    window.shutdown()


def test_reveal_opens_destination(qapp, state, tmp_path, monkeypatch):
    folder = make_folder(tmp_path, count=1)
    window = open_window(qapp, state, folder, 1)
    dialog = dialog_for(window)
    tick_only(dialog, "original")
    dialog.start_export()
    finish(qapp, dialog)
    assert dialog.done_title.text() == "1 file written"
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    dialog.reveal_button.click()
    assert opened == [QUrl.fromLocalFile(str(folder / "export"))]
    assert (folder / "export" / "original" / "IMG_0.jpg").exists()
    window.shutdown()


def test_pending_edits_are_flushed_before_export(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=2)
    window = open_window(qapp, state, folder, 2)
    state.open_photo(folder / "IMG_0.jpg")
    window.session.update(exposure=2.0)  # still inside the debounce window
    assert not sidecar.sidecar_path(folder / "IMG_0.jpg").exists()
    dialog = dialog_for(window)
    assert dialog.scope() == "this"
    tick_only(dialog, "original")
    dialog.start_export()
    assert sidecar.load_edits(folder / "IMG_0.jpg").exposure == 2.0
    finish(qapp, dialog)
    assert mean_value(folder / "export" / "original" / "IMG_0.jpg") > 180
    window.shutdown()


def test_corrupt_source_is_listed_and_the_rest_written(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=3)
    (folder / "IMG_bad.jpg").write_bytes(b"not a jpeg")
    window = open_window(qapp, state, folder, 4)
    dialog = dialog_for(window)
    tick_only(dialog, "original", "facebook-feed")
    dialog.show()
    dialog.start_export()
    finish(qapp, dialog)
    assert dialog.done_title.text() == "6 files written"
    assert dialog.failed_title.text() == "1 photo could not be exported"
    assert dialog.failures.isVisibleTo(dialog)
    lines = [dialog._failure_layout.itemAt(i).widget().text() for i in range(dialog._failure_layout.count())
             if dialog._failure_layout.itemAt(i).widget() is not None]
    assert len(lines) == 1 and lines[0].startswith("IMG_bad.jpg — ")
    assert not (folder / "export" / "original" / "IMG_bad.jpg").exists()
    window.shutdown()


@pytest.fixture
def slow_saves(monkeypatch):
    real = core_export._save_atomic

    def slow(*args, **kwargs):
        time.sleep(0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(core_export, "_save_atomic", slow)


def big_batch(qapp, state, tmp_path):
    folder = make_folder(tmp_path, count=12)
    window = open_window(qapp, state, folder, 12)
    dialog = dialog_for(window)
    dialog.show()
    dialog.set_scope("folder")
    tick_only(dialog, "original", "facebook-feed", "instagram-square")
    return window, folder, dialog


def test_cancel_during_batch_stops_cleanly(qapp, state, tmp_path, slow_saves):
    window, folder, dialog = big_batch(qapp, state, tmp_path)
    dialog.start_export()
    wait_until(qapp, lambda: dialog.progress.value() >= 1)
    assert dialog.count_label.text().endswith("of 36 files") and dialog.file_label.text().endswith(".jpg")
    QTest.mouseClick(dialog.stop_button, LEFT)
    assert dialog.stop_button.text() == "Stopping…" and not dialog.stop_button.isEnabled()
    finish(qapp, dialog)
    written = len(dialog.report().written)
    assert dialog.report().cancelled and 1 <= written < 36
    assert dialog.done_title.text() == f"Stopped — {written} of 36 files written"
    assert not list((folder / "export").rglob("*.tmp")) and not list((folder / "export").rglob(".*"))
    assert len(list((folder / "export").rglob("*.jpg"))) == written
    window.shutdown()


def test_closing_mid_run_cancels_and_waits_for_the_worker(qapp, state, tmp_path, slow_saves):
    window, folder, dialog = big_batch(qapp, state, tmp_path)
    dialog.start_export()
    wait_until(qapp, lambda: dialog.progress.value() >= 1)
    dialog.reject()  # the X, Escape and the window's close button all end here
    assert dialog.is_running() and dialog.isVisible()  # not gone until the worker has stopped
    wait_until(qapp, lambda: not dialog.isVisible())
    assert not dialog.is_running() and dialog._thread is None
    assert dialog.result() == 0
    assert not list((folder / "export").rglob("*.tmp"))
    assert len(list((folder / "export").rglob("*.jpg"))) < 36
    window.shutdown()


def test_shutdown_with_running_batch_joins_the_worker(qapp, state, tmp_path, slow_saves):
    window, folder, dialog = big_batch(qapp, state, tmp_path)
    dialog.start_export()
    wait_until(qapp, lambda: dialog.progress.value() >= 1)
    dialog.shutdown()
    assert not dialog.is_running() and dialog._thread is None
    assert not list((folder / "export").rglob("*.tmp"))
    window.shutdown()


# ---- entry points ----------------------------------------------------------------------------------------
@pytest.fixture
def opened(monkeypatch):
    seen = []
    monkeypatch.setattr(ExportDialog, "exec", lambda self: seen.append(self) or 0)
    return seen


def test_grid_context_menu_opens_dialog_for_the_selection(env, opened):
    window, folder = env
    grid = window.content.grid
    grid.select_paths([folder / "IMG_1.jpg", folder / "IMG_2.jpg"])
    menu = grid.build_context_menu(grid.model().index(1))
    assert [a.text() for a in menu.actions()] == ["Auto straighten", "Apply preset…", "Merge 2 photos into a panorama…", "", "Export…", "Share as gallery…", "Tags…\tT", ("Show in Explorer" if sys.platform == "win32" else "Show in file manager"), "", "Rename…\tF2", "Cut 2 photos" + "\t" + QKeySequence(QKeySequence.StandardKey.Cut).toString(QKeySequence.SequenceFormat.NativeText), "Move 2 photos to new folder…", "Move to Trash…"]
    next(a for a in menu.actions() if a.objectName() == "export").trigger()
    assert len(opened) == 1
    assert opened[0].scope() == "selection" and opened[0].photos() == [folder / "IMG_1.jpg", folder / "IMG_2.jpg"]


def test_shortcut_opens_dialog(qapp, env, opened):
    window, folder = env
    window.content.grid.select_paths([folder / "IMG_0.jpg"])
    window.activateWindow()
    wait_until(qapp, window.isActiveWindow)
    QTest.keyClick(window, Qt.Key.Key_E, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert len(opened) == 1 and opened[0].scope() == "this"
    assert opened[0].photos() == [folder / "IMG_0.jpg"]


def test_top_bar_button_opens_dialog_in_single_view(env, opened):
    window, folder = env
    button = window.top_bar.export_button
    assert button.isEnabled() and button.text() == "Export"
    window._state.open_photo(folder / "IMG_3.jpg")
    QTest.mouseClick(button, LEFT)
    assert len(opened) == 1 and opened[0].scope() == "this" and opened[0].photos() == [folder / "IMG_3.jpg"]


def test_export_button_disabled_without_folder_or_photos(qapp, state, tmp_path, opened):
    window = MainWindow(state)
    window.show()
    assert not window.top_bar.export_button.isEnabled()
    window.show_export_dialog()
    assert not opened
    empty = tmp_path / "empty"
    empty.mkdir()
    state.open_folder(empty)
    wait_until(qapp, lambda: not window.content.catalog.loading)
    assert not window.top_bar.export_button.isEnabled()
    folder = make_folder(tmp_path, count=1)
    state.open_folder(folder)
    wait_until(qapp, lambda: window.top_bar.export_button.isEnabled())
    window.shutdown()
