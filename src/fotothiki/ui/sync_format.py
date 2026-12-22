"""Text for the Sync page and its dialogs, as small pure functions (no widgets, so they test without a display)."""

from __future__ import annotations

import sys
from datetime import datetime

from ..core import held as held_mod
from ..core import unison as U
from ..core.unison import Plan, PlanItem, Progress
from .backup_format import MONTHS, format_count, format_day, format_remaining, local, parse_time, plural
from ..sync import (
    ABSENT, AWAY, CONNECTED, DEFAULT_RATE, PROBLEM, UNKNOWN, UNSET, HeldStats, Location, PairInfo, RemoteStatus,
    SyncOutcome,
)  # fmt: skip

LIST_LIMIT = 50_000  # file lists show every file; the model is virtual, so this is only a guard


# ---------------------------------------------------------------------------------------------
# Dates and sizes
def size_text(n: int) -> str:
    """"7.4 GB", "205 GB", "412 MB", "212 KB": one decimal below 100, none from 100 up (and none for KB and bytes)."""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            if unit in ("B", "KB") or size >= 100:
                return f"{round(size):d} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1000
    return f"{n} B"


def short_when(when: datetime) -> str:
    """"3 Dec 21:14" (no "today": it says what happened on a day, not how long ago)."""
    when = local(when)
    return f"{when.day} {MONTHS[when.month - 1]} {when:%H:%M}"


def short_day(when: datetime) -> str:
    when = local(when)
    return f"{when.day} {MONTHS[when.month - 1]}"


def sync_time(when: datetime, now: datetime | None = None) -> str:
    """"28 Nov, 21:14", "today, 22:41", "yesterday, 09:12"."""
    return f"{format_day(when, now, capital=False)}, {local(when):%H:%M}"


def rate_text(bytes_per_second: float) -> str:
    mb = bytes_per_second / 1_000_000
    return f"{mb:.1f} MB/s" if mb < 100 else f"{mb:.0f} MB/s"


def size_and_count(count: int | None, size: int | None) -> str:
    parts = []
    if count:
        parts.append(f"{format_count(count)} files")
    if size:
        parts.append(size_text(size))
    return " · ".join(parts)


# ---------------------------------------------------------------------------------------------
# The page: locations
def install_command(platform: str | None = None) -> str:
    platform = platform or sys.platform
    if platform == "win32":
        return "winget install bcpierce00.unison"
    return "brew install unison" if platform == "darwin" else "sudo apt install unison"


def tool_headline(state: str, message: str = "") -> str:
    """The first line of the Unison problem card."""
    if state == "missing":
        return "Sync needs Unison, which is not installed here."
    return message or "Unison could not be used here."


def tool_hint(state: str, platform: str | None = None) -> str:
    """The second line: how to install or upgrade it, for the platform this runs on."""
    platform = platform or sys.platform
    minimum = ".".join(str(n) for n in U.MIN_VERSION[:2])
    where = "In a terminal" if platform != "win32" else "In PowerShell"
    if state == "too_old":
        upgrade = ("brew upgrade unison" if platform == "darwin" else
                   "winget upgrade bcpierce00.unison" if platform == "win32" else "sudo apt install --only-upgrade unison")
        return f"{where}: {upgrade}. Version {minimum} or newer."
    command = install_command(platform)
    if platform == "win32":
        return (f"Unison comes with Fotothiki: install Fotothiki again, or in PowerShell: {command}. "
                f"Version {minimum} or newer.")
    other = "" if platform in ("darwin", "win32") else " (on a Mac: brew install unison)"
    return f"{where}: {command}{other}. Version {minimum} or newer."


def held_line(days: int, stats: HeldStats | None) -> str:
    """"Held for 30 days: 312 files · 7.4 GB" / "... nothing" / "... not known"."""
    head = f"Held for {days} days: "
    if stats is None:
        return head + "not known"
    if stats.files == 0 and stats.size == 0:
        return head + "nothing"
    return head + size_and_count(stats.files, stats.size)


def location_name_line(loc: Location) -> tuple[str, str]:
    """(bold name, dim detail) of a row: "This computer", "studio-pc"."""
    return loc.name, loc.detail


def location_path_line(loc: Location, size: int | None) -> str:
    """"~/Pictures/Photos · 205 GB" (the size when known)."""
    if not loc.path_text:
        return loc.message
    return f"{loc.path_text} · {size_text(size)}" if size else loc.path_text


def status_word(loc: Location) -> tuple[str, str]:
    """(word, colour role) at the right of a row."""
    if loc.status == CONNECTED:
        return "Connected", "ok"
    if loc.status == AWAY:
        return "Away", "warn"
    if loc.status == ABSENT:
        return "Not connected", "faint"
    if loc.status == PROBLEM:
        return "Problem", "warn"
    if loc.status == UNKNOWN:
        return ("Looking…" if loc.message else ""), "faint"
    return "", "faint"


def drive_absent_line(loc: Location, now: datetime | None = None) -> str:
    """"Not connected · last seen 28 Nov"."""
    seen = parse_time(loc.last_seen)
    return f"Not connected · last seen {short_day(seen)}" if seen else "Not connected"


def holder_hint(loc: Location, other: str) -> str:
    """Where "Empty now" is not offered: "Empty now: on the other computer"."""
    return f"Empty now: on {other}"


def versions_line(here: tuple[int, ...] | None, status: RemoteStatus, other: str) -> str:
    """"Unison 2.53.7 here · 2.54.0 on MacBook Pro"."""
    if here is None:
        return ""
    text = f"Unison {U.version_text(here)} here"
    if status.version:
        text += f" · {U.version_text(status.version)} on {other}"
    return text


WINDOWS_START_NOTE = "A sync is started from this computer. Another computer cannot start one towards a Windows computer."


def start_note(platform: str | None = None) -> str:
    """The one line that is only true on Windows: the other computer cannot start a sync towards it (that needs
    an ssh server on Windows). Empty elsewhere."""
    return WINDOWS_START_NOTE if (platform or sys.platform) == "win32" else ""


# ---------------------------------------------------------------------------------------------
# The page: pairs
def pair_line(pair: PairInfo, now: datetime | None = None) -> str:
    """"Last synced 28 Nov, 21:14 · everything matched", or "Not synced yet · the first sync asks which side is
    right"; with the reason when it cannot be done now ("... · plug the drive in to sync")."""
    when = parse_time(pair.last_sync)
    if when is None:
        text = "Not synced yet"
        if not pair.blocker or pair.blocker == "busy":
            return text + " · the first sync asks which side is right"
        return f"{text} · {pair.blocker}"
    text = f"Last synced {sync_time(when, now)}"
    tail = pair.last_summary
    if pair.blocker and pair.blocker != "busy":
        tail = pair.blocker
    return f"{text} · {tail}" if tail else text


def result_lines(outcome: SyncOutcome) -> tuple[str, str, str]:
    """(message, problems line, tooltip with the files): what the page says after a sync."""
    problems = []
    if outcome.skipped:
        problems.append(f"{plural(len(outcome.skipped), 'file')} skipped")
    if outcome.failed:
        problems.append(f"{plural(len(outcome.failed), 'file')} failed")
    tip_lines = [f"{path}: {why}" for path, why in [*outcome.failed, *outcome.skipped][:8]]
    more = len(outcome.failed) + len(outcome.skipped) - len(tip_lines)
    if more > 0:
        tip_lines.append(f"… and {more} more")
    return outcome.message, ", ".join(problems), "\n".join(tip_lines)


# ---------------------------------------------------------------------------------------------
# The preview
def is_edit_path(path: str) -> bool:
    """A photo's edits (and the albums file) live in hidden ``.fotothiki`` folders."""
    folders = path.split("/")[:-1]
    return ".fotothiki" in folders or ".lrlight" in folders  # the second: not yet converted on the other side


def describe_path(path: str) -> tuple[str, str, bool]:
    """(name, folder, is_edits): ``Trip/.fotothiki/A1.ARW.json`` is shown as the photo "A1.ARW", edits."""
    parts = path.split("/")
    name, folder = parts[-1], parts[:-1]
    if folder and folder[-1] in (".fotothiki", ".lrlight"):
        folder = folder[:-1]
        if name.endswith(".json"):
            return name[: -len(".json")], "/".join(folder), True
        return name, "/".join(folder), True
    return name, "/".join(folder), False


# (direction, action) -> key of the card line
KINDS = (U.NEW, U.CHANGED, U.DELETED)


def direction_title(direction: str, other: str) -> str:
    """The card headings: "→ To this computer" and "← To MacBook Pro"."""
    return "→ To this computer" if direction == U.TO_A else f"← To {other}"


def kind_label(direction: str, kind: str, other: str, forced: bool) -> str:
    if kind == U.NEW:
        return "New"
    if kind == U.CHANGED:
        return "Different (replaced)" if forced else "Changed"
    if forced:
        return "Extra here" if direction == U.TO_A else f"Extra on {other}"
    return f"Deleted on {other}" if direction == U.TO_A else "Deleted here"


def kind_note(items: list[PlanItem], kind: str) -> str:
    """"(edits)" when every changed file is a photo's edits (it is faint, beside "Changed")."""
    if kind != U.CHANGED or not items:
        return ""
    files = [path for item in items for path, _size in item.files]
    return "(edits)" if files and all(is_edit_path(p) for p in files) else ""


def line_files(plan: Plan, direction: str, kind: str) -> list[tuple[str, int]]:
    """(path, bytes) of every file in one line of the preview (a folder counts as its files)."""
    return [file for item in plan.of(direction, kind) for file in item.files]


def line_count_text(count: int) -> str:
    return f"{format_count(count)} file" + ("" if count == 1 else "s")


def list_title(direction: str, kind: str, other: str, count: int, forced: bool) -> str:
    """"New, to MacBook Pro · 286 files"."""
    where = "to this computer" if direction == U.TO_A else f"to {other}"
    if kind == U.DELETED:
        what = "Deleted" if not forced else "Extra"
        where = "from this computer" if direction == U.TO_A else f"from {other}"
        if forced:
            where = "on this computer" if direction == U.TO_A else f"on {other}"
        return f"{what}, {where} · {line_count_text(count)}"
    label = {U.NEW: "New", U.CHANGED: "Different" if forced else "Changed"}[kind]
    return f"{label}, {where} · {line_count_text(count)}"


def estimate(bytes_to_copy: int, rate: float, measured: bool) -> str:
    """"about 47 min at 11 MB/s": for the other computer always (a default rate until one was measured), for the
    drive only when a rate was measured. "" when no estimate is shown."""
    if bytes_to_copy <= 0 or rate <= 0:
        return ""
    return f"about {format_remaining(round(bytes_to_copy / rate))} at {rate_text(rate)}"


def footer_text(plan: Plan, remote_pair: bool, rate: float) -> str:
    """"31.2 GB to copy · about 47 min at 11 MB/s · deleted files go to the holding folders"."""
    to_copy = plan.bytes_to_copy()
    parts = []
    if to_copy:
        parts.append(f"{size_text(to_copy)} to copy")
        effective = rate if rate > 0 else (DEFAULT_RATE if remote_pair else 0)
        text = estimate(to_copy, effective, rate > 0)
        if text:
            parts.append(text)
    else:
        parts.append("Nothing to copy")
    # Same photo, another date (copies made by hand): nothing is copied, only the date is set. Say so, or a
    # first sync of two identical libraries shows zeros everywhere above a Sync button.
    dated = sum(plan.count(d, U.PROPS) for d in (U.TO_A, U.TO_B))
    if dated:
        parts.append(f"the dates of {plural(dated, 'file')} are set to match")
    deletes = sum(plan.count(d, U.DELETED) for d in (U.TO_A, U.TO_B))
    if deletes or plan.force:
        parts.append("deleted files go to the holding folders" if not plan.force
                     else "what differs goes to the holding folders")
    return " · ".join(parts)


def conflicts_headline(count: int) -> str:
    return f"{plural(count, 'file')} changed on both sides" if count != 1 else "1 file changed on both sides"


def conflicts_note(unresolved: int, total: int) -> str:
    if total and unresolved == 0:
        return "All chosen. Everything is ready to sync."
    if unresolved < total:
        return f"{unresolved} still wait for your choice. Everything else can be synced without them."
    return "They wait for your choice. Everything else can be synced without them."


def nothing_to_do_text(first: bool) -> str:
    if first:
        return "Both sides already match. Press Done to finish the first sync."
    return "Nothing needs to be copied or removed."


# ---------------------------------------------------------------------------------------------
# Conflicts
KEEP_LABELS = ("Keep the photo", "Delete on both", "Skip for now")


def conflict_labels(item: PlanItem, other: str) -> tuple[str, str, str]:
    """The three choices, in order [the other side | this computer | skip], or [keep | delete | skip] when one
    side deleted the file. The first two answer "whose version wins"."""
    if item.item.conflict_kind == "edit_vs_delete":
        return KEEP_LABELS
    return (f"{other}'s", "This computer's", "Skip for now")


def conflict_choice_side(item: PlanItem, index: int) -> str | None:
    """Which side wins for button ``index`` of ``conflict_labels``: "a", "b" or None (skip)."""
    if index == 2:
        return None
    it = item.item
    if it.conflict_kind == "edit_vs_delete":
        a_deleted = it.a.status == U.DELETED
        keep = U.B if a_deleted else U.A  # the side that still has the file keeps it
        gone = U.A if a_deleted else U.B
        return keep if index == 0 else gone
    return U.B if index == 0 else U.A


def conflict_index(item: PlanItem, side: str | None) -> int:
    for index in range(3):
        if conflict_choice_side(item, index) == side:
            return index
    return 2


def _what(it: U.SideState, edits: bool) -> str:
    return "edited" if edits else "changed"


def conflict_text(item: PlanItem, other: str) -> str:
    """"Trips/2026/28-11-2026 Harbour walk · edited on MacBook Pro 3 Dec 21:14 · edited here 5 Dec 09:02"."""
    name, folder, edits = describe_path(item.path)
    it = item.item
    parts = [folder] if folder else []
    kind = it.conflict_kind
    if kind == "edit_vs_delete":
        a_deleted = it.a.status == U.DELETED
        deleted_here, changed = (True, it.b) if a_deleted else (False, it.a)
        who_deleted = "here" if deleted_here else f"on {other}"
        who_changed = f"on {other}" if deleted_here else "here"
        parts.append(f"deleted {who_deleted}")
        when = f" {short_when(changed.mtime)}" if changed.mtime else ""
        parts.append(f"{'its edits' if edits else 'it'} changed {who_changed}{when}")
    elif kind == "type":
        parts.append("a folder on one side, a file on the other")
    elif kind == "different":
        parts.append("different on both sides")
    else:
        verb = _what(it.a, edits)
        a_when = f" {short_when(it.a.mtime)}" if it.a.mtime else ""
        b_when = f" {short_when(it.b.mtime)}" if it.b.mtime else ""
        parts.append(f"{verb} on {other}{b_when}")
        parts.append(f"{verb} here{a_when}")
    return " · ".join(parts)


def conflict_name(item: PlanItem) -> tuple[str, bool]:
    name, _folder, edits = describe_path(item.path)
    return name, edits


# ---------------------------------------------------------------------------------------------
# First sync
def first_sync_intro(other: str) -> str:
    return (f"{other} and this computer have never been synced by Fotothiki. When a photo is on one side only, "
            "Unison cannot tell yet whether it is new there or was deleted on the other side. It can only know "
            "that from the second sync on.")


def first_sync_explain(days: int) -> str:
    return ("Photos that are the same on both sides are not copied, even if their dates differ (every file is read "
            "once on each side to compare, so this first look takes a while). Anything the other side has extra, "
            f"or has in another version, is moved to its holding folder for {days} days, not removed. You see the "
            "full list before anything happens. From the next sync on, changes go both ways.")


FIRST_SYNC_QUESTION = "So choose the side that is right today. The other side is made to match it:"


# ---------------------------------------------------------------------------------------------
# Progress
def progress_title(pair_title: str) -> str:
    return f"Syncing {pair_title}"


def progress_percent(progress: Progress | None) -> int:
    return 0 if progress is None else max(0, min(100, round(progress.percent)))


def _bytes_text(done: int, total: int) -> str:
    d, t = size_text(done), size_text(total)
    if d.split()[-1] == t.split()[-1]:
        d = d.rsplit(" ", 1)[0]
    return f"{d} of {t}"


def progress_detail(progress: Progress | None) -> str:
    """"12.8 of 31.2 GB · 318 of 825 files · 10.9 MB/s · about 28 min left"."""
    if progress is None:
        return ""
    parts = []
    if progress.total_bytes:
        parts.append(_bytes_text(progress.done_bytes, progress.total_bytes))
    if progress.total_items:
        parts.append(f"{format_count(progress.done_items)} of {format_count(progress.total_items)} files")
    if progress.bytes_per_second:
        parts.append(rate_text(progress.bytes_per_second))
    if progress.eta_seconds is not None:
        parts.append(f"about {format_remaining(progress.eta_seconds)} left")
    return " · ".join(parts)


def progress_current(progress: Progress | None) -> str:
    """"→ Trips/2026/01-12-2026/A7C02104.ARW": the arrow points the way the page's titles do (the other
    computer on the left, this computer on the right)."""
    if progress is None or not progress.current_path:
        return ""
    if progress.current_action == "delete":
        return f"Removing {progress.current_path}"
    arrow = "→" if progress.current_direction == U.TO_A else "←"
    return f"{arrow} {progress.current_path}"


def phase_text(text: str) -> str:
    return text or "Comparing…"


# ---------------------------------------------------------------------------------------------
# The holding folder
def held_title(name: str, stats: HeldStats | None) -> str:
    """"Held on this computer · 312 files · 7.4 GB"."""
    tail = size_and_count(stats.files, stats.size) if stats and (stats.files or stats.size) else "nothing"
    return f"Held on {name} · {tail}"


def held_group_label(folder: str, files: list[held_mod.HeldFile]) -> str:
    """The "Was in" text of a group: the folder, and "(edits)" when the files are a photo's edits."""
    if not folder:
        return "(the top folder)"
    leaf = next((n for n in (".fotothiki", ".lrlight") if folder.endswith("/" + n) or folder == n), "")
    if leaf:
        base = folder[: -len(leaf)].rstrip("/")
        return f"{base or '(the top folder)'} (edits)"
    return folder


def goes_on(batch: held_mod.Batch, days: int):
    from datetime import timedelta

    return batch.held_on + timedelta(days=days)


def is_soon(when: datetime, now: datetime, soon_days: int) -> bool:
    return (when - now).days < soon_days


def empty_question(name: str) -> str:
    return "Empty the holding folder?"


def empty_body(name: str, files: int, size: int) -> str:
    return f"<b>{format_count(files)} files · {size_text(size)}</b> held on {name} will be removed for good."


EMPTY_WARNING = "This cannot be undone. They do not go to the Trash."


def empty_remaining(days: int) -> str:
    return f"Left alone, each file goes by itself {days} days after it was held."


def empty_button(files: int) -> str:
    return f"Remove {format_count(files)} file{'' if files == 1 else 's'} for good"


def restore_report(restored: int, clashes: int, failed: int) -> str:
    parts = []
    if restored:
        parts.append(f"Restored {plural(restored, 'file')}.")
    if clashes:
        parts.append(f"{clashes} not restored: a file with that name is there now.")
    if failed:
        parts.append(f"{failed} could not be restored.")
    return " ".join(parts) or "Nothing was restored."


# ---------------------------------------------------------------------------------------------
# Settings and the other computer
def days_text(days: int) -> str:
    return "day" if days == 1 else "days"
