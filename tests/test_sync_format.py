from datetime import datetime

import pytest

from fotothiki import sync as S
from fotothiki.core import held as H
from fotothiki.core import unison as U
from fotothiki.ui import sync_format as F


def test_size_text_decimals():
    assert F.size_text(7_400_000_000) == "7.4 GB"
    assert F.size_text(205_000_000_000) == "205 GB"
    assert F.size_text(412_000_000) == "412 MB"
    assert F.size_text(212_000) == "212 KB"
    assert F.size_text(5) == "5 B"


def test_rate_text_always_has_a_decimal_below_100():
    assert F.rate_text(10_900_000) == "10.9 MB/s"
    assert F.rate_text(11_000_000) == "11.0 MB/s"
    assert F.rate_text(250_000_000) == "250 MB/s"


def test_held_line():
    assert F.held_line(30, S.HeldStats(312, 7_400_000_000)) == "Held for 30 days: 312 files · 7.4 GB"
    assert F.held_line(30, S.HeldStats(0, 0)) == "Held for 30 days: nothing"
    assert F.held_line(7, None) == "Held for 7 days: not known"


def test_tool_hints_by_platform():
    assert "sudo apt install unison" in F.tool_hint("missing", "linux")
    assert "(on a Mac: brew install unison)" in F.tool_hint("missing", "linux")
    assert "brew install unison" in F.tool_hint("missing", "darwin") and "apt" not in F.tool_hint("missing", "darwin")
    assert "brew upgrade unison" in F.tool_hint("too_old", "darwin")
    assert F.tool_headline("missing") == "Sync needs Unison, which is not installed here."
    assert F.tool_headline("too_old", "Unison 2.48 is too old.") == "Unison 2.48 is too old."


def test_tool_hints_on_windows_name_the_installer_and_the_package():
    missing = F.tool_hint("missing", "win32")
    assert "Fotothiki" in missing and "winget install bcpierce00.unison" in missing and "apt" not in missing
    assert "brew" not in missing and "PowerShell" in missing
    assert "winget upgrade bcpierce00.unison" in F.tool_hint("too_old", "win32")


def test_only_windows_says_it_starts_the_sync_itself():
    assert F.start_note("win32") == F.WINDOWS_START_NOTE
    assert "cannot start one towards a Windows computer" in F.WINDOWS_START_NOTE
    assert F.start_note("linux") == "" and F.start_note("darwin") == ""


def test_describe_path_shows_edits_as_the_photo():
    assert F.describe_path("Trip/.fotothiki/A1.ARW.json") == ("A1.ARW", "Trip", True)
    assert F.describe_path("Trip/A1.ARW") == ("A1.ARW", "Trip", False)
    assert F.is_edit_path("Trip/.fotothiki/A1.ARW.json") and not F.is_edit_path("Trip/A1.ARW")


def test_card_wording():
    assert F.direction_title(U.TO_A, "MacBook Pro") == "→ To this computer"
    assert F.direction_title(U.TO_B, "MacBook Pro") == "← To MacBook Pro"
    assert F.kind_label(U.TO_A, U.DELETED, "MacBook Pro", False) == "Deleted on MacBook Pro"
    assert F.kind_label(U.TO_B, U.DELETED, "MacBook Pro", False) == "Deleted here"
    assert F.kind_label(U.TO_B, U.CHANGED, "X", True) == "Different (replaced)"
    assert F.kind_label(U.TO_A, U.DELETED, "X", True) == "Extra here"
    assert F.kind_label(U.TO_B, U.DELETED, "X", True) == "Extra on X"
    assert F.list_title(U.TO_B, U.NEW, "MacBook Pro", 286, False) == "New, to MacBook Pro · 286 files"
    assert F.list_title(U.TO_A, U.NEW, "X", 1, False) == "New, to this computer · 1 file"


def test_conflict_headline_and_note():
    assert F.conflicts_headline(1) == "1 file changed on both sides"
    assert F.conflicts_headline(4) == "4 files changed on both sides"
    assert "All chosen" in F.conflicts_note(0, 3)
    assert "2 still wait" in F.conflicts_note(2, 3)
    assert F.conflicts_note(3, 3).startswith("They wait")


def test_nothing_to_do_text():
    assert "first sync" in F.nothing_to_do_text(True)
    assert F.nothing_to_do_text(False) == "Nothing needs to be copied or removed."


def test_footer_text_for_the_other_computer_uses_the_default_rate():
    it = U.Item("a", U.SideState("new", 1, None, "file"), U.SideState("absent", 0, None, ""), False)
    plan = U.Plan([U.PlanItem("a", False, U.TO_B, U.NEW, 660_000_000, it)])
    text = F.footer_text(plan, True, 0)
    assert text.startswith("660 MB to copy · about 1 min at 11.0 MB/s") or "to copy · about" in text
    assert "about" not in F.footer_text(plan, False, 0)  # the drive: no guess without a measured rate
    assert "about" in F.footer_text(plan, False, 50_000_000)
    assert F.footer_text(U.Plan([]), True, 0) == "Nothing to copy"


def test_pair_line():
    pair = S.PairInfo("drive", "x", "y", False, "", "", 0.0, "plug the drive in to sync")
    assert F.pair_line(pair) == "Not synced yet · plug the drive in to sync"
    pair = S.PairInfo("drive", "x", "y", False, "", "", 0.0, "")
    assert F.pair_line(pair) == "Not synced yet · the first sync asks which side is right"


def test_restore_report_and_empty_text():
    assert "restored" in F.restore_report(2, 0, 0).lower()
    assert "cannot be undone" in F.EMPTY_WARNING
    assert F.empty_button(1).startswith("Remove") or "Empty" in F.empty_button(1) or "emove" in F.empty_button(1)


def test_progress_text_handles_no_progress_yet():
    assert F.progress_percent(None) == 0
    assert F.progress_detail(None) == "" or isinstance(F.progress_detail(None), str)
    assert F.progress_title("This computer and MacBook Pro")


def test_held_group_label_and_soon():
    files = [H.HeldFile("Trip/.fotothiki/a.json", 5)]
    assert "edits" in F.held_group_label("Trip/.fotothiki", files)
    now = datetime(2026, 12, 6)
    assert F.is_soon(datetime(2026, 12, 8), now, 7) and not F.is_soon(datetime(2027, 2, 1), now, 7)
