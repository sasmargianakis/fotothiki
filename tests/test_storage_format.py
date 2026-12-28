from datetime import datetime

from fotothiki import storagesync as ss
from fotothiki.core import storage_config as sc
from fotothiki.core.storagesync import engine as eng
from fotothiki.ui import storage_format as fmt

NOW = datetime(2026, 12, 12, 15, 0)
TODAY = datetime(2026, 12, 12, 14, 32)
INFO = ss.StorageInfo(sc.KIND_S3, "S3", "s3.example.com · photos/library", 48_112, 205_000_000_000,
                      ss.HeldStats(57, 2_100_000_000), 30, True)
LIB = ss.LibraryInfo(None, "~/Pictures/Photos", True, 48_112, 205_000_000_000, "everything",
                     ss.HeldStats(312, 7_400_000_000))


def card(status, run=None, info=INFO, library=LIB):
    return fmt.top_card(status, run, info, library, NOW)


def idle(**kw):
    return ss.Status(state=ss.IDLE, last_sync=TODAY, **kw)


def test_everything_in_sync():
    c = card(idle())
    assert (c.title, c.button, c.action, c.icon, c.main) == ("Everything is in sync", "Sync now", fmt.A_SYNC, "ok", False)
    assert c.sub == "Last synced today, 14:32 · syncs by itself a minute after you stop making changes"


def test_changes_waiting_in_both_modes():
    c = card(idle(waiting=12))
    assert c.title == "12 changes waiting"
    assert c.sub == "Last synced today, 14:32 · they go up in under a minute"
    assert card(idle(waiting=1)).title == "1 change waiting"
    m = card(ss.Status(state=ss.IDLE, waiting=12, automatic=False, last_sync=datetime(2026, 12, 11, 19, 5)))
    assert m.title == "Not synced · 12 changes waiting"
    assert m.sub == 'Sync is set to "Only when I press Sync" · last synced yesterday, 19:05'
    assert m.main and m.button == "Sync now"


def test_syncing_shows_the_file_and_a_stop_button():
    run = ss.Run(eng.MOVING, 4, 12, 410, 1000, "Family/2026/DSC04417.JPG", eng.DOWN, 9e6, 52.0)
    c = card(ss.Status(state=ss.SYNCING, waiting=12), run)
    assert c.title == "Syncing · 5 of 12" and c.bar == 41
    assert c.current == "↓ Family/2026/DSC04417.JPG" and (c.button, c.action) == ("Stop", fmt.A_STOP)
    assert fmt.syncing_title(ss.Run(eng.LOOKING)) == "Syncing · looking for changes"
    assert fmt.syncing_title(None) == "Syncing · looking for changes"
    assert fmt.syncing_title(ss.Run(eng.READING)) == "Syncing · reading the storage"
    assert card(ss.Status(state=ss.STOPPING)).enabled is False


def test_offline_questions_and_the_dot_sentence():
    c = card(idle(problem=ss.P_OFFLINE, waiting=12))
    assert c.title == "The storage can't be reached" and c.warn and (c.button, c.action) == ("Try now", fmt.A_SYNC)
    assert c.sub == ("12 changes are waiting and go up when it is back. Tries again every few minutes. "
                     "You can keep working.")
    manual = card(idle(problem=ss.P_OFFLINE, waiting=12, automatic=False))
    assert manual.sub == ("12 changes are waiting and go up when it is back. Press Try now when it is back. "
                          "You can keep working.")
    assert card(idle(problem=ss.P_OFFLINE, automatic=False)).sub == "Press Try now when it is back. You can keep working."
    assert card(idle(problem=ss.P_OFFLINE)).sub == "Tries again every few minutes. You can keep working."
    q = card(idle(questions=3))
    assert q.title == "3 questions wait for your answer" and q.button == "Answer…" and q.main and q.icon == "question"
    assert q.sub == "Everything else is in sync. Those photos stay as they are on every device until you answer."
    assert card(idle(questions=1)).title == "1 question waits for your answer"
    assert card(idle(questions=2, waiting=5)).sub == "Those photos stay as they are on every device until you answer."


def test_first_upload_running_and_paused():
    run = ss.Run(eng.MOVING, 3180, 48_112, 12_800_000_000, 205_000_000_000,
                 "Trips/2026/01-12-2026 Harbour/A7C02104.ARW", eng.UP, 10_900_000.0, 17_400.0)
    status = ss.Status(state=ss.SYNCING, joining=True, first_upload=True)
    c = card(status, run)
    assert c.title == "First upload to the storage" and (c.button, c.action) == ("Pause", fmt.A_PAUSE)
    assert c.sub == "12.8 of 205 GB · 3,180 of 48,112 files · 10.9 MB/s · about 4 h 50 min left"
    assert c.bar == 6 and c.current == "↑ Trips/2026/01-12-2026 Harbour/A7C02104.ARW"
    assert c.note == ("You can keep working, quit or shut down. It carries on where it stopped. "
                      "Nothing on this computer is changed.")
    p = card(ss.Status(state=ss.IDLE, joining=True, first_upload=True, paused=True))
    assert p.title == "First upload to the storage paused" and (p.button, p.action) == ("Resume", fmt.A_RESUME)
    assert card(ss.Status(state=ss.SYNCING, joining=True), run).title == "First sync with the storage"


def test_progress_line_leaves_out_what_is_not_known():
    assert fmt.progress_line(None) == ""
    assert fmt.progress_line(ss.Run(eng.LOOKING)) == ""
    run = ss.Run(eng.MOVING, 1, 3, 5_000_000, 31_000_000)
    assert fmt.progress_line(run) == "5.0 of 31.0 MB · 1 of 3 files"


def test_joining_states():
    w = card(ss.Status(state=ss.IDLE, joining=True, join_waits=True))
    assert w.title == "Ready to join the library on the storage"
    assert (w.button, w.action) == ("Show…", fmt.A_JOIN)
    run = ss.Run(eng.COMPARING, 21_400, 48_112)
    c = card(ss.Status(state=ss.COMPARING, joining=True), run)
    assert c.title == "Comparing this computer with the storage" and (c.button, c.action) == ("Stop", fmt.A_STOP)
    assert c.bar == 44 and "21,400 of 48,112" in c.sub
    assert card(ss.Status(state=ss.COMPARING, joining=True), ss.Run(eng.COMPARING)).bar == -1


def test_every_stop_message():
    def stop(problem, **kw):
        return card(idle(problem=problem, **kw))

    c = stop(eng.MISSING)
    assert (c.title, c.button, c.action) == ("The library folder is not there", "Check again", fmt.A_SYNC)
    assert c.sub == "~/Pictures/Photos · is its drive connected? Nothing was synced and nothing was deleted."
    c = stop(eng.EMPTY)
    assert c.title == "The library folder is empty, but it had 48,112 files at the last sync"
    assert c.sub.startswith("Nothing was changed. If the photos are on a drive that is not connected")
    assert c.button == "Check again"
    c = stop(eng.NO_LIBRARY)
    assert c.title == "The storage does not hold this library any more" and c.button == "Check again"
    c = stop(eng.OTHER_LIBRARY)
    assert (c.title, c.sub, c.button, c.action) == ("The storage holds another library than this one",
                                                    "Nothing was changed. Check the address in Settings.",
                                                    "Settings…", fmt.A_SETTINGS)
    c = stop(ss.P_LOGIN)
    assert (c.title, c.button, c.action) == ("The storage did not accept the login", "Log in again…", fmt.A_LOGIN)
    c = stop(ss.P_HOST)
    assert c.title == "The server is not the one this app knows"
    assert (c.button, c.action) == ("Log in again…", fmt.A_LOGIN)
    assert c.sub.endswith("If you replaced the server, confirm it with Log in again….")
    assert c.sub.startswith("s3.example.com answered with another identity than before. No login was sent.")
    c = stop(ss.P_FULL, waiting=214)
    assert c.title == "The storage is full" and c.button == "Try now"
    assert c.sub == "214 changes are waiting. Free space on the storage (its holding folder has 2.1 GB), then sync again."
    for problem in (eng.COPIED, eng.OUTDATED):
        c = stop(problem)
        assert c.title == "This computer's sync data is older than what it already sent"
        assert (c.button, c.action) == ("Join again…", fmt.A_REJOIN)
    c = stop(eng.NEWER)
    assert c.title == "The library on the storage was written by a newer Fotothiki" and c.button == ""
    c = stop(ss.P_ERROR, message="The server said no.")
    assert c.title == "Sync stopped" and c.sub == "The server said no." and c.button == "Try now"
    assert all(stop(p).warn for p in (eng.MISSING, eng.EMPTY, ss.P_LOGIN, eng.NEWER))


def test_off_card():
    c = card(ss.Status())
    assert c.title == "Storage sync is off" and (c.button, c.action, c.main) == ("Set up…", fmt.A_SETUP, True)
    assert "Until you set it up, nothing is contacted" in fmt.OFF_NOTHING


def test_dot_tooltip_is_the_status_sentence():
    assert fmt.dot_tooltip(idle()) == ""
    assert fmt.dot_tooltip(idle(waiting=12)) == "12 changes waiting"
    assert fmt.dot_tooltip(idle(questions=3)) == "3 questions wait for your answer"
    assert fmt.dot_tooltip(idle(problem=ss.P_LOGIN)) == "The storage did not accept the login"
    run = ss.Run(eng.MOVING, 4, 12, 1, 2)
    assert fmt.dot_tooltip(ss.Status(state=ss.SYNCING), run) == "Syncing · 5 of 12"


def test_storage_row_and_devices():
    row = fmt.storage_row(INFO)
    assert (row.name, row.detail, row.size, row.status, row.ok) == (
        "S3", "s3.example.com · photos/library", "48,112 files · 205 GB", "Connected", True)
    assert row.held == "Held for 30 days: 57 files · 2.1 GB"
    assert fmt.storage_row(ss.StorageInfo(connected=False)).status == "Not reached"
    laptop = datetime(2026, 12, 12, 13, 50)
    devices = [ss.DeviceRow("b", "Laptop", laptop), ss.DeviceRow("a", "Studio PC", TODAY, True),
               ss.DeviceRow("c", "Phone", datetime(2026, 12, 9, 22, 14)), ss.DeviceRow("d", "", None)]
    lines = fmt.device_lines(devices, LIB, "Studio PC", NOW)
    assert [d.title for d in lines] == ["This computer", "Laptop", "Phone", "A device"]
    this = lines[0]
    assert this.detail == "Studio PC" and this.sub == "~/Pictures/Photos · keeps everything · 205 GB"
    assert this.held == "Held for 30 days: 312 files · 7.4 GB"
    assert this.link == "Change…" and all(d.link == "" for d in lines[1:])
    assert lines[1].sub == "Last synced today, 13:50" and lines[2].sub == "Last synced 9 Dec, 22:14"
    assert lines[3].sub == "Has not finished a sync yet"
    assert [d.icon for d in lines] == ["desktop", "laptop", "device-mobile", "desktop"]


def test_quit_question():
    assert fmt.quit_title(12) == "12 changes are not on the storage yet"
    assert fmt.quit_title(1) == "1 change is not on the storage yet"
    assert fmt.QUIT_TEXT == "They are safe on this computer and go up the next time Fotothiki is open."
    assert (fmt.QUIT_CANCEL, fmt.QUIT_LATER, fmt.QUIT_SEND) == ("Cancel", "Quit, send them next time",
                                                               "Send them, then quit")


def test_this_computer_says_what_it_keeps_and_its_own_holding_days():
    chosen = ss.LibraryInfo(None, "~/Pictures/Photos", True, 100, 41_000_000_000, "chosen",
                            ss.HeldStats(3, 1_000_000), hold_days=14, skipped=2)
    this = fmt.device_lines([], chosen, "Studio PC", NOW)[0]
    assert this.sub == "~/Pictures/Photos · keeps chosen folders · 41.0 GB"
    assert this.held == "Held for 14 days: 3 files · 1.0 MB"  # this computer's days, not the storage's


def test_inventory_and_finalization_clear_the_last_transfer():
    for phase, label in ((eng.CHECKING_PREVIEWS, "checking previews"), (eng.CHECKING_THUMBS, "checking thumbnails"),
                         (eng.CHECKING_DISPLAYS, "checking viewing copies"), (eng.FINALIZING, "finishing sync")):
        run = ss.Run(phase)
        normal = card(ss.Status(state=ss.SYNCING), run)
        first = card(ss.Status(state=ss.SYNCING, joining=True, first_upload=True), run)
        assert label in normal.title and label in first.sub
        assert first.bar == normal.bar == -1
        assert first.current == normal.current == ""
    assert "123 checked" in fmt.syncing_title(ss.Run(eng.CHECKING_THUMBS, 123))
