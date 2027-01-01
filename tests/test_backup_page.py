from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel
from backup_support import collect, live, make_manager, make_photos, managers, snap, stamp, stub_connected  # noqa: F401
from backup_support import ready_repo, template_repo, existing_repo  # noqa: F401
from conftest import wait_until

from fotothiki.backup import FolderEntry, ProbeResult, Run, RunProgress, RunResult, group_runs
from fotothiki.core import restic as restic_mod
from fotothiki.core.backup_config import FolderRef, FolderStats
from fotothiki.ui import backup_format as fmt
from fotothiki.ui.backup_page import BackupPage
from fotothiki.ui.main_window import MainWindow

NOW = datetime(2026, 12, 2, 22, 0)


class ClockAtNow(datetime):
    """``datetime`` with the clock stopped at NOW, for texts that name a day by how long ago it was."""

    @classmethod
    def now(cls, tz=None):
        return NOW


def entry(path="/p/a", available=True, last="", files=0, size=0, excluded=0, external=False):
    ref = FolderRef(Path(path), "U1" if external else "", "DRIVE" if external else "", "Archive" if external else "")
    return FolderEntry(ref, Path(path) if available else None, available, FolderStats(last, files, size, "x"), excluded)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
def test_dates():
    assert fmt.format_when(datetime(2026, 12, 2, 21, 40), NOW) == "Today 21:40"
    assert fmt.format_when(datetime(2026, 12, 1, 9, 12), NOW) == "Yesterday 09:12"
    assert fmt.format_when(datetime(2026, 11, 14, 8, 5), NOW) == "14 Nov 08:05"
    assert fmt.format_when(datetime(2025, 11, 14, 8, 5), NOW) == "14 Nov 2025 08:05"
    assert fmt.format_when(datetime(2026, 12, 2, 21, 40), NOW, capital=False) == "today 21:40"
    assert fmt.format_day(datetime(2026, 12, 1, 9, 12), NOW, capital=False) == "yesterday"
    assert fmt.format_day(datetime(2026, 11, 14), NOW) == "14 Nov"


def test_aware_times_are_shown_in_local_time():
    when = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    assert fmt.local(when).tzinfo is None
    assert fmt.local(when) == when.astimezone().replace(tzinfo=None)


def test_counts_and_sizes():
    assert fmt.format_count(1410) == "1,410"
    assert fmt.plural(1, "folder") == "1 folder" and fmt.plural(2, "folder") == "2 folders"
    assert fmt.folder_excluded_text(0) == ""
    assert fmt.folder_excluded_text(1) == " · 1 folder excluded"
    assert fmt.folder_excluded_text(3) == " · 3 folders excluded"


def test_destination_and_last_backup_lines():
    assert fmt.destination_title("u1", False) == "Backup server · u1"
    assert fmt.destination_title("u1", True) == "Local test repository"
    assert fmt.last_backup_line("", None, NOW) == "No backup yet"
    assert fmt.last_backup_line("2026-12-02T21:40:00", 2_200_000_000, NOW) == "Last backup today 21:40 · 2.2 GB stored"
    assert fmt.last_backup_line("2026-12-02T21:40:00", None, NOW) == "Last backup today 21:40"


def test_folder_stats_text():
    assert fmt.folder_stats_text(entry(last="2026-12-02T21:40:00", files=1410, size=2_200_000_000), NOW) == "1,410 files · 2.2 GB"
    assert fmt.folder_stats_text(entry(), NOW) == "Not backed up yet"
    assert fmt.folder_stats_text(entry(available=False, last="2026-11-14T10:00:00"), NOW) == "Not connected · last backed up 14 Nov"
    assert fmt.folder_stats_text(entry(available=False), NOW) == "Not connected · not backed up yet"


def test_run_summary_sums_the_snapshot_sizes():
    run = Run("r1", datetime(2026, 12, 2, 21, 40), "barbara",
              (snap("aaaa", datetime(2026, 12, 2, 21, 40), size=1_000_000_000),
               snap("bbbb", datetime(2026, 12, 2, 21, 40), "/p/b", size=1_200_000_000)))
    assert fmt.run_summary(run, NOW) == "Today 21:40 · barbara · 2 folders · 2.2 GB"


def test_progress_texts():
    p = RunProgress(1, 2, "barbara", 25.0, 312, 1410, 1_200_000_000, 2_200_000_000, 240)
    assert fmt.progress_title(p, "backup") == "Folder 1 of 2 · barbara"
    assert fmt.progress_detail(p, "backup") == "312 of 1,410 files · 1.2 of 2.2 GB · about 4 min left"
    assert fmt.progress_detail(p, "restore") == "Restoring 312 of 1,410 files · 1.2 of 2.2 GB · about 4 min left"
    assert fmt.progress_title(p, "restore") == "Restoring · barbara"
    unknown = RunProgress(2, 2, "x", 50.0, 5, 10, 500, 1_500_000, None)
    assert fmt.progress_detail(unknown, "backup") == "5 of 10 files · 500 B of 1.5 MB"
    assert fmt.progress_title(None, "backup") == "Starting…" and fmt.progress_title(None, "restore") == "Restoring…"
    assert fmt.progress_percent(p) == 25 and fmt.progress_percent(None) == 0
    assert fmt.format_remaining(20) == "less than a minute" and fmt.format_remaining(3700) == "1 h 2 min"


def test_result_texts():
    ok = RunResult("backup", True, False, "Backed up 1 folder; nothing new to upload.")
    assert fmt.result_texts(ok) == (ok.message, "", "", "")
    skipped = RunResult("backup", False, False, "None of the folders to back up are connected.", skipped=("A", "B"))
    assert fmt.result_texts(skipped)[1] == "Skipped, not connected: A, B"
    already = RunResult("backup", True, False, "Backed up 1 folder. Not backed up because not connected: A.", skipped=("A",))
    assert fmt.result_texts(already)[1] == ""  # the message already says it
    warned = RunResult("backup", True, False, "ok", warnings=tuple(f"w{i}" for i in range(8)))
    _, _, label, tip = fmt.result_texts(warned)
    assert label == "8 warnings" and tip.startswith("w0\nw1") and tip.endswith("… and 3 more")


def test_start_blocker_reasons():
    here, away = entry(), entry(available=False)
    assert fmt.start_blocker(True, "restic is not installed.", [here], False) == "restic is not installed."
    assert "Connect" in fmt.start_blocker(False, "", [here], False)
    assert "Include in backup" in fmt.start_blocker(True, "", [], False)
    assert "connected" in fmt.start_blocker(True, "", [away], False)
    assert fmt.start_blocker(True, "", [here], True)
    assert fmt.start_blocker(True, "", [here, away], False) == ""


def test_install_hint_per_platform():
    assert "restic.exe" in fmt.install_hint("win32") and "winget install restic.restic" in fmt.install_hint("win32")
    assert "apt" not in fmt.install_hint("win32") and "brew" not in fmt.install_hint("win32")
    assert fmt.install_hint("darwin") == "To install it: brew install restic"
    assert "sudo apt install restic" in fmt.install_hint("linux") and "~/.local/bin" in fmt.install_hint("linux")


def test_restore_target_helpers(tmp_path):
    assert fmt.default_restore_target("Trips", datetime(2026, 12, 2, 9, 0), tmp_path) == tmp_path / "Restored photos" / "Trips 2026-12-02"
    assert fmt.target_problem(tmp_path / "new") == ""
    empty = tmp_path / "empty"
    empty.mkdir()
    assert fmt.target_problem(empty) == ""
    (empty / "x").write_text("x")
    assert "not empty" in fmt.target_problem(empty)
    assert "file" in fmt.target_problem(empty / "x")
    assert fmt.target_problem("  ")
    done = RunResult("restore", True, False, "Restored 1410 files to /x.", ("A",))
    assert fmt.restored_text(done, "/x") == "Restored 1,410 files to /x"
    assert fmt.restored_text(RunResult("restore", False, False, "boom"), "/x") == "boom"


def test_password_problem():
    assert "8" in fmt.password_problem("short", "short")
    assert "match" in fmt.password_problem("longenough", "different1")
    assert fmt.password_problem("longenough", "longenough") == ""


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------
@pytest.fixture
def make_page(qapp, state, managers):
    pages = []

    def make(manager):
        page = BackupPage(state, manager)
        page.resize(900, 700)
        pages.append(page)
        return page

    yield make
    for page in pages:
        page.close()


class FakeThread:
    """Stands in for a running task thread: the manager only joins it."""

    def join(self, timeout=None):
        pass

    def is_alive(self):
        return False


def history_calls(manager, monkeypatch):
    calls = []
    monkeypatch.setattr(manager, "refresh_history", lambda: calls.append(1))
    return calls


def test_not_connected_page(make_manager, make_page, monkeypatch):
    m = make_manager()
    m._tool_problem = ""
    page = make_page(m)
    page.refresh()
    assert page.connect_button is not None and page.settings_button is None
    texts = [label.text() for label in page.findChildren(QLabel)]
    assert "No backup storage connected" in texts  # "the storage" alone is storage sync's
    assert not page.start_button.isEnabled() and "Connect" in page.start_button.toolTip()
    assert not page.history_card.isVisibleTo(page) and not page.progress_card.isVisibleTo(page)
    assert not page.restic_card.isVisibleTo(page) and not page.result_box.isVisibleTo(page)
    assert page.folder_rows == []
    shown = [w.text() for w in page.folders_card.findChildren(type(page.restic_label)) if w.text()]
    assert any("Include in backup" in t for t in shown)


def test_nothing_is_asked_before_the_page_is_shown(make_manager, make_page, monkeypatch):
    m = make_manager()

    def boom(*a, **k):
        raise AssertionError("the manager must not be consulted before the page is shown")

    monkeypatch.setattr(type(m), "restic_problem", boom)
    monkeypatch.setattr(type(m), "connected", property(boom))
    page = make_page(m)
    m.changed.emit()
    m.runStateChanged.emit("idle")
    m.historyChanged.emit()
    assert page.folder_rows == []


def test_history_loads_on_first_show_only(stub_connected, make_page, monkeypatch, qapp):
    m = stub_connected()
    calls = []

    def refresh():
        calls.append(1)
        m._task_thread = FakeThread()  # "busy": the task started

    monkeypatch.setattr(m, "refresh_history", refresh)
    page = make_page(m)
    assert calls == []  # not at construction
    page.refresh()
    assert calls == []  # not while hidden
    page.show()
    qapp.processEvents()
    assert calls == [1]
    assert page.history_status.text() == "Loading…"
    page.hide()
    page.show()
    m.changed.emit()
    assert calls == [1]  # once
    m._task_thread = None


def test_history_waits_for_a_connection(make_manager, make_page, monkeypatch, qapp):
    from fotothiki.core import secrets

    m = make_manager()
    m._tool_problem = ""
    calls = []

    def refresh():
        calls.append(1)
        m._task_thread = FakeThread()  # the task started

    monkeypatch.setattr(m, "refresh_history", refresh)
    page = make_page(m)
    page.show()
    assert calls == []  # not connected: nothing to load
    m.config.host, m.config.user = "h", "u"
    secrets.set_secret("repository-password", "x")
    m._has_password = None
    m.changed.emit()
    assert calls == [1]
    m._task_thread = None


def test_connected_page_and_start_button(stub_connected, make_page, tmp_path, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    photos = make_photos(tmp_path / "photos")
    m.include(photos)
    m.config.last_run = datetime.now().astimezone().isoformat(timespec="seconds")
    page = make_page(m)
    page.refresh()
    assert page.settings_button is not None and page.connect_button is None
    assert page.destination_status.text().startswith("Last backup today")
    assert page.start_button.isEnabled() and page.start_button.toolTip() == ""
    assert len(page.folder_rows) == 1 and page.folder_rows[0].stats_label.text() == "Not backed up yet"
    m.clear(photos)
    assert page.folder_rows == [] and not page.start_button.isEnabled()
    assert "Include in backup" in page.start_button.toolTip()


def test_included_rows_and_the_unavailable_one(stub_connected, make_page, tmp_path, monkeypatch):
    monkeypatch.setattr(fmt, "datetime", ClockAtNow)
    m = stub_connected()
    history_calls(m, monkeypatch)
    photos = make_photos(tmp_path / "photos")
    m.include(photos)
    m.exclude(photos / "b")
    away = FolderRef(Path("/Volumes/DRIVE/Archive"), "U1", "DRIVE", "Archive")
    m.config.included.append(away)
    m.config.set_stats(away, FolderStats("2026-11-14T10:00:00", 5, 5000, "x"))
    m.changed.emit()
    page = make_page(m)
    page.refresh()
    rows = {r.entry.ref.display: r for r in page.folder_rows}
    local = rows[FolderRef(photos).display]
    assert local.excluded_label.text() == " · 1 folder excluded" and local.stats_label.text() == "Not backed up yet"
    gone = rows["DRIVE / Archive"]
    assert gone.stats_label.text() == "Not connected · last backed up 14 Nov"
    assert not gone.entry.available and gone.stats_label.property("role") == "faint"
    # the × is only there while hovering, and removes the entry
    assert not local.remove_button.isVisible() and local.remove_button.toolTip() == "Remove from backup"
    local.remove_button.click()
    assert m.status(photos) == "none" and [r.entry.ref.display for r in page.folder_rows] == ["DRIVE / Archive"]
    assert m.config.excluded == []  # clearing the include dropped its excludes


def test_hover_shows_the_remove_button(stub_connected, make_page, tmp_path, monkeypatch, qapp):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtWidgets import QApplication

    m = stub_connected()
    history_calls(m, monkeypatch)
    m.include(make_photos(tmp_path / "photos"))
    page = make_page(m)
    page.show()
    page.refresh()
    qapp.processEvents()
    row = page.folder_rows[0]
    assert not row.remove_button.isVisible()
    QApplication.sendEvent(row, QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
    assert row.remove_button.isVisible()
    QApplication.sendEvent(row, QEvent(QEvent.Type.Leave))
    assert not row.remove_button.isVisible()


def test_running_shows_progress_and_hides_the_button(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    page.refresh()
    assert page.start_button.isVisibleTo(page) and not page.progress_card.isVisibleTo(page)
    m._set_state("running")
    assert page.progress_card.isVisibleTo(page) and not page.start_button.isVisibleTo(page)
    assert page.progress_title.text() == "Starting…"
    m.progressChanged.emit(RunProgress(1, 2, "barbara", 25.0, 312, 1410, 1_200_000_000, 2_200_000_000, 240))
    assert page.progress_title.text() == "Folder 1 of 2 · barbara"
    assert page.progress_detail.text() == "312 of 1,410 files · 1.2 of 2.2 GB · about 4 min left"
    assert not page.progress_hint.isHidden()  # "Cancel is safe…" shows for a backup
    assert page.progress_bar.value() == 25
    assert page.cancel_button.isEnabled() and page.cancel_button.text() == "Cancel"
    m._set_state("cancelling")
    assert not page.cancel_button.isEnabled() and page.cancel_button.text() == "Cancelling…"
    m._set_state("idle")
    assert not page.progress_card.isVisibleTo(page) and page.start_button.isVisibleTo(page)


def test_a_restore_run_says_restoring(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    m._run_kind = "restore"
    m._set_state("running")
    m.progressChanged.emit(RunProgress(1, 1, "Trips", 10.0, 1, 10, 100, 1000, None))
    assert page.progress_title.text() == "Restoring · Trips"
    assert page.progress_detail.text().startswith("Restoring 1 of 10 files")
    assert page.progress_hint.isHidden()  # not for a restore
    m._set_state("idle")


def test_result_line(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    m._last_result = RunResult("backup", True, False, "Backed up 1 folder; nothing new to upload.", warnings=("w1", "w2"))
    m.runFinished.emit(m._last_result)
    assert page.result_box.isVisibleTo(page) and page.result_label.text().startswith("Backed up 1 folder")
    assert page.result_label.property("role") == "dim"
    assert page.warnings_label.text() == "2 warnings" and "w1" in page.warnings_label.toolTip()
    m._last_result = RunResult("backup", False, False, "boom", skipped=("A",))
    m.runFinished.emit(m._last_result)
    assert page.result_label.property("role") == "warn"
    assert page.skipped_label.text() == "Skipped, not connected: A" and not page.warnings_label.isVisibleTo(page)
    m._set_state("running")  # the next run starts: the line goes away
    assert not page.result_box.isVisibleTo(page)
    m._set_state("idle")


def test_restic_problem_card(make_manager, make_page, monkeypatch):
    m = make_manager()
    monkeypatch.setattr(restic_mod, "find_restic", lambda: None)
    page = make_page(m)
    page.refresh()
    assert page.restic_card.isVisibleTo(page) and page.restic_label.text() == "restic is not installed."
    assert "install" in page.install_label.text()
    assert not page.start_button.isEnabled() and page.start_button.toolTip() == "restic is not installed."
    monkeypatch.setattr(restic_mod, "find_restic", lambda: Path("/bin/true"))
    monkeypatch.setattr(restic_mod, "restic_version", lambda b: (0, 18, 0))
    page.recheck_button.click()
    assert not page.restic_card.isVisibleTo(page)


def feed_history(m, count, ok=True):
    snaps = [snap(f"s{i:03d}", datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc) + timedelta(days=i), run=f"r{i}")
             for i in range(count)]
    m._task_thread = FakeThread()
    m._on_task_done("history", ok, "" if ok else "The server did not answer.", (snaps, 5000) if ok else None)


def test_history_rows_and_show_all(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    feed_history(m, 12)
    assert len(page.history_rows) == 10 and page.show_all_button is not None
    assert "Show all (12)" in page.show_all_button.text()
    page.show_all_button.click()
    assert len(page.history_rows) == 12
    page.show_all_button.click()
    assert len(page.history_rows) == 10
    feed_history(m, 3)
    assert len(page.history_rows) == 3 and page.show_all_button is None
    assert "folder" in page.history_rows[0].summary_label.text()


def test_history_empty_and_failed_states(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    calls = history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    feed_history(m, 0)
    assert page.history_status.text() == "No backups yet" and page.try_again_button is None
    feed_history(m, 0, ok=False)
    assert page.history_status.text() == "The server did not answer."
    assert page.try_again_button is not None
    before = len(calls)
    m._task_thread = FakeThread()
    page.try_again_button.click()
    assert len(calls) == before + 1 and page.history_status.text() == "Loading…"
    m._task_thread = None


def test_restore_button_opens_the_dialog_for_that_run(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    page.show()
    feed_history(m, 2)
    opened = []
    monkeypatch.setattr(page, "show_restore_dialog", lambda run: opened.append(run))
    page.refresh()
    page.history_rows[0].restore_button.click()
    assert opened == [m.runs()[0]]
    dialog = page.make_restore_dialog(m.runs()[0])
    assert dialog.windowTitle().startswith("Restore from ")
    dialog.deleteLater()


def test_settings_and_connect_open_the_destination_dialog(stub_connected, make_manager, make_page, monkeypatch):
    shown = []
    for connected in (False, True):
        m = stub_connected() if connected else make_manager()
        m._tool_problem = ""
        history_calls(m, monkeypatch)
        page = make_page(m)
        monkeypatch.setattr(page, "show_destination_dialog", lambda: shown.append(connected))
        page.refresh()
        (page.settings_button if connected else page.connect_button).click()
    assert shown == [False, True]


def test_one_dialog_at_a_time(stub_connected, make_page, monkeypatch):
    m = stub_connected()
    history_calls(m, monkeypatch)
    page = make_page(m)
    made = []

    class Fake:
        def exec(self):
            page.show_destination_dialog()  # a second one while the first is open
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(page, "make_destination_dialog", lambda: made.append(1) or Fake())
    page.show_destination_dialog()
    assert made == [1]
    assert page._dialog is None


def test_main_window_shutdown_closes_an_open_dialog(qapp, state, monkeypatch):
    window = MainWindow(state)
    page = window.content.backup_page
    dialog = page.make_destination_dialog()
    page._dialog = dialog
    dialog.show()
    window.shutdown()
    assert not dialog.isVisible()
    dialog.deleteLater()


@live
def test_a_real_run_shows_up_on_the_page(qapp, ready_repo, make_manager, make_page, tmp_path):
    m = make_manager()
    m.config.host = ""  # the repository override makes it connected
    photos = make_photos(tmp_path / "photos")
    m.include(photos)
    page = make_page(m)
    page.show()
    wait_until(qapp, lambda: page.history_status is not None and page.history_status.text() == "No backups yet")
    assert page.start_button.isEnabled()
    page.start_button.click()
    assert page.progress_card.isVisibleTo(page)
    wait_until(qapp, lambda: m.state == "idle" and page.result_box.isVisibleTo(page), 60)
    wait_until(qapp, lambda: len(page.history_rows) == 1 and not m.busy)
    assert page.result_label.text().startswith("Backed up 1 folder")
    assert page.folder_rows[0].stats_label.text().startswith("2 files")
