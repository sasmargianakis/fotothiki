"""Text for the Backup page and its dialogs, as small pure functions (no Qt, so they test without a display)."""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

from ..backup import FolderEntry, Run, RunProgress, RunResult, human_size

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
HISTORY_LIMIT = 10
WARNINGS_IN_TOOLTIP = 5
MIN_PASSWORD = 8


def local(when: datetime) -> datetime:
    """``when`` as local wall-clock time (a naive time is taken as already local)."""
    return when.astimezone().replace(tzinfo=None) if when.tzinfo is not None else when


def parse_time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def format_day(when: datetime, now: datetime | None = None, *, capital: bool = True) -> str:
    """"Today", "Yesterday", "14 Nov", or "14 Nov 2025" when not this year."""
    when, now = local(when), local(now or datetime.now())
    days = (now.date() - when.date()).days
    if days == 0:
        return "Today" if capital else "today"
    if days == 1:
        return "Yesterday" if capital else "yesterday"
    text = f"{when.day} {MONTHS[when.month - 1]}"
    return text if when.year == now.year else f"{text} {when.year}"


def format_when(when: datetime, now: datetime | None = None, *, capital: bool = True) -> str:
    """"Today 21:40", "Yesterday 09:12", "14 Nov 21:40" (with the year when it is not this year)."""
    return f"{format_day(when, now, capital=capital)} {local(when):%H:%M}"


def format_count(n: int) -> str:
    return f"{n:,}"


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def destination_title(user: str, local_test: bool) -> str:
    return "Local test repository" if local_test else f"Backup server · {user}" if user else "Backup server"


def last_backup_line(last_run: str, stored_size: int | None, now: datetime | None = None) -> str:
    when = parse_time(last_run)
    text = "No backup yet" if when is None else f"Last backup {format_when(when, now, capital=False)}"
    if when is not None and stored_size:
        text += f" · {human_size(stored_size)} stored"
    return text


def folder_excluded_text(count: int) -> str:
    return f" · {plural(count, 'folder')} excluded" if count else ""


def folder_stats_text(entry: FolderEntry, now: datetime | None = None) -> str:
    when = parse_time(entry.stats.last_backup)
    if not entry.available:
        if when is None:
            return "Not connected · not backed up yet"
        return f"Not connected · last backed up {format_day(when, now, capital=False)}"
    if when is None:
        return "Not backed up yet"
    return f"{format_count(entry.stats.files)} files · {human_size(entry.stats.size)}"


def run_summary(run: Run, now: datetime | None = None) -> str:
    size = sum(s.size for s in run.snapshots)
    parts = [format_when(run.time, now), run.host, plural(len(run.snapshots), "folder"), human_size(size)]
    return " · ".join(p for p in parts if p)


def progress_title(progress: RunProgress | None, kind: str) -> str:
    if progress is None:
        return "Restoring…" if kind == "restore" else "Starting…"
    if kind == "restore":
        return f"Restoring · {progress.folder}"
    return f"Folder {progress.folder_index} of {progress.folder_count} · {progress.folder}"


def progress_detail(progress: RunProgress | None, kind: str) -> str:
    if progress is None:
        return ""
    parts = []
    if progress.total_files:
        parts.append(f"{format_count(progress.files_done)} of {format_count(progress.total_files)} files")
    if progress.total_bytes:
        parts.append(_bytes_text(progress.bytes_done, progress.total_bytes))
    if progress.seconds_remaining is not None:
        parts.append(f"about {format_remaining(progress.seconds_remaining)} left")
    text = " · ".join(parts)
    return f"Restoring {text}" if kind == "restore" and text else text


def _bytes_text(done: int, total: int) -> str:
    """"1.2 of 2.2 GB": the unit once when both numbers have the same one."""
    d, t = human_size(done), human_size(total)
    if d.split()[-1] == t.split()[-1]:
        d = d.rsplit(" ", 1)[0]
    return f"{d} of {t}"


def format_remaining(seconds: int) -> str:
    if seconds < 45:
        return "less than a minute"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def progress_percent(progress: RunProgress | None) -> int:
    return 0 if progress is None else max(0, min(100, round(progress.percent)))


def result_texts(result: RunResult) -> tuple[str, str, str, str]:
    """The result line's parts: message, skipped line, warnings label, warnings tooltip (each may be "")."""
    skipped = ""
    if result.skipped and not all(name in result.message for name in result.skipped):
        skipped = f"Skipped, not connected: {', '.join(result.skipped)}"
    warnings = ""
    tip = ""
    if result.warnings:
        warnings = plural(len(result.warnings), "warning")
        shown = result.warnings[:WARNINGS_IN_TOOLTIP]
        tip = "\n".join(shown)
        if len(result.warnings) > len(shown):
            tip += f"\n… and {len(result.warnings) - len(shown)} more"
    return result.message, skipped, warnings, tip


def start_blocker(connected: bool, restic_problem: str, folders: list[FolderEntry], busy: bool) -> str:
    """Why "Back up now" cannot be used right now, or "" when it can."""
    if restic_problem:
        return restic_problem
    if not connected:
        return "Connect a storage first."
    if not folders:
        return "Mark a folder with “Include in backup” first."
    if not any(f.available for f in folders):
        return "None of the folders to back up is connected."
    if busy:
        return "Wait a moment: the backup is busy."
    return ""


def install_hint(platform: str | None = None) -> str:
    platform = platform or sys.platform
    if platform == "win32":
        return ("restic.exe belongs next to Fotothiki.exe. Get it from github.com/restic/restic/releases "
                "(restic 0.17 or newer), or run: winget install restic.restic")
    if platform == "darwin":
        return "To install it: brew install restic"
    return "To install it: sudo apt install restic, or put the official restic binary in ~/.local/bin if the packaged one is too old."


def default_restore_target(folder_name: str, when: datetime, home: Path | None = None) -> Path:
    return (home or Path.home()) / "Restored photos" / f"{folder_name or 'photos'} {local(when):%Y-%m-%d}"


def target_problem(path: Path | str) -> str:
    """"" when a restore may go into ``path`` (new or empty folder), else what is wrong."""
    text = str(path).strip()
    if not text:
        return "Choose a folder to restore into."
    target = Path(text)
    try:
        if not target.exists():
            return ""
        if not target.is_dir():
            return "That is a file, not a folder."
        if any(target.iterdir()):
            return "That folder is not empty. Choose a new or empty folder."
    except OSError as exc:
        return f"That folder cannot be used: {exc.strerror or exc}"
    return ""


def restored_text(result: RunResult, target: Path | str) -> str:
    match = re.match(r"Restored (\d+) files? to ", result.message)
    if match:
        count = int(match.group(1))
        return f"Restored {format_count(count)} {'file' if count == 1 else 'files'} to {target}"
    return result.message


def password_problem(first: str, second: str) -> str:
    """What is wrong with a new backup password and its repeat ("" when fine)."""
    if len(first) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if first != second:
        return "The two passwords do not match."
    return ""
