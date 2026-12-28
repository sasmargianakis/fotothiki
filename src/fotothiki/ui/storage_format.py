"""Text for the Storage view of the Sync page, the dot on the Sync button and the quit question, as small pure
functions (no widgets, so they test without a display). Every sentence is the one of ``mockups/storage-sync.html``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..core import storage_status as status_codes
from ..storagesync import (
    COMPARING, IDLE, OFF, P_ERROR, P_FULL, P_HOST, P_LOGIN, P_OFFLINE, SYNCING, STOPPING, DeviceRow, LibraryInfo,
    Run, Status, StorageInfo,
)  # fmt: skip
from .backup_format import format_count, format_remaining, plural
from .sync_format import held_line, rate_text, size_and_count, size_text, sync_time

# ---- what a button of the top card does (the page maps each to a manager call or a signal) ------------
A_SYNC, A_STOP, A_PAUSE, A_RESUME = "sync", "stop", "pause", "resume"
A_QUESTIONS, A_JOIN, A_SETTINGS, A_LOGIN, A_REJOIN = "questions", "join", "settings", "login", "rejoin"
A_SETUP = "setup"

# ---- the switch at the top of the Sync page -----------------------------------------------------------
VIEW_COMPUTERS, VIEW_STORAGE = "computers", "storage"
VIEW_LABELS = ((VIEW_COMPUTERS, "Computers and drive"), (VIEW_STORAGE, "Storage"))

# ---- the Storage view while storage sync is off ---------------------------------------------------------
OFF_TITLE = "Storage sync is off"
OFF_TEXT = (
    "Keeps this library the same on your computers and your phone, through a storage of your own "
    "(S3, SFTP or WebDAV). No Fotothiki account and no Fotothiki server. No device has to be switched on "
    "for another one to sync."
)
OFF_NOTHING = "Until you set it up, nothing is contacted and nothing is uploaded."
OFF_WARNING = (
    "The storage holds your photos as plain files, not encrypted: choose one only you can reach. "
    "It is not a backup: a photo you delete is deleted on every device (after 30 days in the holding folders). "
    "Backup stays as it is."
)
FIRST_UPLOAD_NOTE = ("You can keep working, quit or shut down. It carries on where it stopped. "
                     "Nothing on this computer is changed.")


@dataclass(frozen=True)
class TopCard:
    """The top card of the Storage view: its icon, words, and the one button it may have."""

    title: str
    sub: str = ""
    icon: str = "ok"  # "ok" (green check), "sync", "warn" (orange "!"), "question" (orange "?")
    warn: bool = False  # the title is drawn in the warning colour
    bar: int | None = None  # None: no bar; 0..100; -1: a bar that only says "busy"
    current: str = ""  # the file on its way, faint, under the bar
    button: str = ""  # "" : no button
    action: str = ""  # one of the A_ constants
    main: bool = False  # the button is the white one
    enabled: bool = True  # False: the button is shown but cannot be pressed
    note: str = ""  # a sentence under the card (first upload)


# ---------------------------------------------------------------------------------------------
# Small pieces
# ---------------------------------------------------------------------------------------------
def changes_waiting(n: int) -> str:
    """"12 changes waiting" / "1 change waiting"."""
    return f"{plural(n, 'change')} waiting"


def question_count(n: int) -> str:
    return f"{n} question waits for your answer" if n == 1 else f"{n} questions wait for your answer"


def last_synced(when: datetime | None, now: datetime | None = None) -> str:
    return "Never synced yet" if when is None else f"Last synced {sync_time(when, now)}"


def _of(done: int, total: int) -> str:
    """"12.8 of 205 GB": the unit once when both sides have the same one."""
    d, t = size_text(done), size_text(total)
    if d.split()[-1] == t.split()[-1]:
        d = d.rsplit(" ", 1)[0]
    return f"{d} of {t}"


def progress_line(run: Run | None) -> str:
    """"12.8 of 205 GB · 3,180 of 48,112 files · 10.9 MB/s · about 4 h 50 min left"."""
    if run is None or run.phase != status_codes.MOVING:
        return ""
    parts = []
    if run.size:
        parts.append(_of(run.done_size, run.size))
    if run.files:
        parts.append(f"{format_count(run.done)} of {format_count(run.files)} files")
    if run.rate:
        parts.append(rate_text(run.rate))
    if run.seconds_left is not None:
        parts.append(f"about {format_remaining(round(run.seconds_left))} left")
    return " · ".join(parts)


def progress_percent(run: Run | None) -> int:
    """How far the running sync is: by bytes when it moves files, else by what it has looked at."""
    if run is None:
        return 0
    if run.phase == status_codes.MOVING and run.size:
        return max(0, min(100, int(run.done_size * 100 / run.size)))
    if run.files:
        return max(0, min(100, int(run.done * 100 / run.files)))
    return 0


def current_line(run: Run | None) -> str:
    """"↑ Trips/2026/Harbour/A7C02104.ARW" (up to the storage) or "↓ ..." (down to this computer)."""
    if run is None or not run.path:
        return ""
    arrow = {status_codes.UP: "↑ ", status_codes.DOWN: "↓ "}.get(run.direction, "")
    return arrow + run.path


_STAGES = {
    status_codes.CHECKING_PREVIEWS: "checking previews",
    status_codes.CHECKING_THUMBS: "checking thumbnails",
    status_codes.CHECKING_DISPLAYS: "checking viewing copies",
    status_codes.FINALIZING: "finishing sync",
}


def syncing_title(run: Run | None) -> str:
    """"Syncing · 5 of 12" while files move, a plainer sentence while it looks."""
    if run is None or run.phase == status_codes.LOOKING:
        return "Syncing · looking for changes"
    if run.phase in _STAGES:
        count = f" · {format_count(run.done)} checked" if run.done else ""
        return "Syncing · " + _STAGES[run.phase] + count
    if run.phase == status_codes.READING:
        return "Syncing · reading the storage"
    if run.phase == status_codes.COMPARING:
        return "Syncing · comparing" + (f" {format_count(run.done)} of {format_count(run.files)}" if run.files else "")
    if run.phase == status_codes.PREVIEWING:
        return "Syncing · previews" + (f" {format_count(run.done + 1)} of {format_count(run.files)}" if run.files else "")
    if run.files:
        return f"Syncing · {format_count(min(run.done + 1, run.files))} of {format_count(run.files)}"
    return "Syncing"


# ---------------------------------------------------------------------------------------------
# The stop messages (section 7)
# ---------------------------------------------------------------------------------------------
def _host_of(storage: StorageInfo | None) -> str:
    """The server's name out of "files.example.com · photos/library" ("" when it is not known)."""
    return storage.display.split(" · ")[0].strip() if storage is not None and storage.display else ""


def stop_card(status: Status, storage: StorageInfo | None, library: LibraryInfo) -> TopCard:
    """The top card for a problem (``status.problem`` is not empty and not "offline")."""
    problem = status.problem
    waiting = status.waiting
    if problem == status_codes.MISSING:
        where = f"{library.display} · " if library.display else ""
        return TopCard("The library folder is not there",
                       f"{where}is its drive connected? Nothing was synced and nothing was deleted.",
                       "warn", True, button="Check again", action=A_SYNC)
    if problem == status_codes.EMPTY:
        files = storage.files if storage is not None else 0
        had = f"it had {format_count(files)} files" if files else "it had files"
        return TopCard(f"The library folder is empty, but {had} at the last sync",
                       "Nothing was changed. If the photos are on a drive that is not connected, connect it and "
                       "check again.", "warn", True, button="Check again", action=A_SYNC)
    if problem == status_codes.NO_LIBRARY:
        return TopCard("The storage does not hold this library any more",
                       "The folder on the storage is empty or was replaced. Nothing was changed on this computer. "
                       "Your photos here are untouched.", "warn", True, button="Check again", action=A_SYNC)
    if problem == status_codes.OTHER_LIBRARY:
        return TopCard("The storage holds another library than this one",
                       "Nothing was changed. Check the address in Settings.", "warn", True,
                       button="Settings…", action=A_SETTINGS)
    if problem == P_LOGIN:
        return TopCard("The storage did not accept the login",
                       "Was the key or password changed? Nothing was changed.", "warn", True,
                       button="Log in again…", action=A_LOGIN)
    if problem == P_HOST:
        host = _host_of(storage)
        who = f"{host} answered" if host else "The server answered"
        return TopCard("The server is not the one this app knows",
                       f"{who} with another identity than before. No login was sent. If you replaced the server, "
                       "confirm it with Log in again….", "warn", True, button="Log in again…", action=A_LOGIN)
    if problem == P_FULL:
        held = storage.held if storage is not None else None
        lead = f"{plural(waiting, 'change')} {'is' if waiting == 1 else 'are'} waiting. " if waiting else ""
        inside = f" (its holding folder has {size_text(held.size)})" if held is not None and held.size else ""
        return TopCard("The storage is full", f"{lead}Free space on the storage{inside}, then sync again.",
                       "warn", True, button="Try now", action=A_SYNC)
    if problem in (status_codes.COPIED, status_codes.OUTDATED):
        return TopCard("This computer's sync data is older than what it already sent",
                       "It was restored from a backup or copied from another computer. It has to join the library "
                       "again; joining never deletes or replaces anything here.", "warn", True,
                       button="Join again…", action=A_REJOIN)
    if problem == status_codes.NEWER:
        return TopCard("The library on the storage was written by a newer Fotothiki",
                       "Update Fotothiki on this computer to sync again. Nothing was changed.", "warn", True)
    # P_ERROR, status_codes.NOT_EMPTY and anything this screen does not know yet: say what the manager says
    return TopCard("Sync stopped", status.message or "Something went wrong. Nothing was changed.", "warn", True,
                   button="Try now", action=A_SYNC)


# ---------------------------------------------------------------------------------------------
# The top card for every state
# ---------------------------------------------------------------------------------------------
def top_card(status: Status, run: Run | None = None, storage: StorageInfo | None = None,
             library: LibraryInfo | None = None, now: datetime | None = None) -> TopCard:
    """What the top card says, and which button it has, for the manager's ``status()`` (and ``run()``)."""
    library = library or LibraryInfo()
    if status.state == OFF:
        return TopCard(OFF_TITLE, "", "sync", button="Set up…", action=A_SETUP, main=True)
    first = status.joining and status.first_upload
    joining = status.joining
    if status.state == COMPARING:
        total = run.files if run is not None else 0
        sub = (f"Looked at {format_count(run.done)} of {format_count(total)} files · nothing is copied"
               if run is not None and total else "Nothing is copied.")
        return TopCard("Comparing this computer with the storage", sub, "sync", bar=progress_percent(run) if total else -1,
                       current=current_line(run), button="Stop", action=A_STOP)
    if status.state == STOPPING:
        return TopCard("Stopping…", "The file on its way finishes first.", "sync", button="Stop", action=A_STOP,
                       enabled=False)
    # a join was compared and waits for Start
    if status.join_waits and not status.problem:
        return TopCard("Ready to join the library on the storage",
                       "The comparison is done. Nothing has been copied or changed yet.", "question",
                       button="Show…", action=A_JOIN, main=True)
    if status.compare_needed and not status.problem and status.state != SYNCING:
        return TopCard("Joining the library on the storage",
                       "The comparison is not finished. Nothing has been copied or changed.", "sync",
                       button="Compare again", action=A_SYNC, main=True)
    # the first upload (or the first sync of a computer that joined) is running, paused or waiting
    if joining and not status.problem:
        title = "First upload to the storage" if first else "First sync with the storage"
        if status.paused:
            return TopCard(title + " paused", "It carries on where it stopped when you press Resume.", "sync",
                           button="Resume", action=A_RESUME, main=True, note=FIRST_UPLOAD_NOTE)
        if status.state == SYNCING:
            stage = run is not None and run.phase in _STAGES
            sub = syncing_title(run) if stage else progress_line(run)
            return TopCard(title, sub, "sync", bar=-1 if stage else progress_percent(run), current=current_line(run),
                           button="Pause", action=A_PAUSE, note=FIRST_UPLOAD_NOTE)
        return TopCard(title, "Carries on in a moment.", "sync", bar=0, button="Pause", action=A_PAUSE,
                       note=FIRST_UPLOAD_NOTE)
    if status.state == SYNCING:
        return TopCard(syncing_title(run), "", "sync", bar=progress_percent(run) if run is not None and
                       (run.phase == status_codes.MOVING or run.files) else -1, current=current_line(run),
                       button="Stop", action=A_STOP)
    # idle from here on
    if status.problem == P_OFFLINE:
        retry = "Tries again every few minutes." if status.automatic else "Press Try now when it is back."
        sub = (f"{plural(status.waiting, 'change')} {'is' if status.waiting == 1 else 'are'} waiting and go up when "
               f"it is back. {retry} You can keep working."
               if status.waiting else f"{retry} You can keep working.")
        return TopCard("The storage can't be reached", sub, "warn", True, button="Try now", action=A_SYNC)
    if status.problem:
        return stop_card(status, storage, library)
    if status.questions:
        rest = ("Everything else is in sync. " if not status.waiting else "")
        return TopCard(question_count(status.questions),
                       rest + "Those photos stay as they are on every device until you answer.", "question", True,
                       button="Answer…", action=A_QUESTIONS, main=True)
    when = last_synced(status.last_sync, now)
    if status.waiting:
        if status.automatic:
            return TopCard(changes_waiting(status.waiting), f"{when} · they go up in under a minute", "sync",
                           button="Sync now", action=A_SYNC)
        tail = f"last synced {sync_time(status.last_sync, now)}" if status.last_sync is not None else "never synced yet"
        return TopCard(f"Not synced · {changes_waiting(status.waiting)}",
                       f'Sync is set to "Only when I press Sync" · {tail}', "sync",
                       button="Sync now", action=A_SYNC, main=True)
    tail = ("syncs by itself a minute after you stop making changes" if status.automatic
            else 'Sync is set to "Only when I press Sync"')
    return TopCard("Everything is in sync", f"{when} · {tail}", "ok", button="Sync now", action=A_SYNC)


# ---------------------------------------------------------------------------------------------
# The dot on the Sync button
# ---------------------------------------------------------------------------------------------
def dot_tooltip(status: Status, run: Run | None = None, storage: StorageInfo | None = None,
                library: LibraryInfo | None = None) -> str:
    """The sentence the Sync button shows when the dot is showing: the same one as the top card's title. "" when
    there is no dot (the button keeps its own tooltip)."""
    if not status.dot:
        return ""
    return top_card(status, run, storage, library).title


# ---------------------------------------------------------------------------------------------
# The storage row and the devices
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class StorageRow:
    name: str  # "S3" (bold)
    detail: str  # "s3.example.com · photos/library" (dim)
    size: str  # "48,112 files · 205 GB"
    held: str  # "Held for 30 days: 57 files · 2.1 GB"
    status: str  # "Connected"
    ok: bool  # the status is drawn green


def storage_row(info: StorageInfo) -> StorageRow:
    return StorageRow(info.label or "Storage", info.display, size_and_count(info.files, info.size),
                      held_line(info.hold_days, info.held), "Connected" if info.connected else "Not reached",
                      info.connected)


@dataclass(frozen=True)
class DeviceLine:
    title: str  # "This computer", "Laptop"
    detail: str  # "Studio PC" (dim, after the title); "" for the others
    sub: str  # the second line
    held: str  # "" for every device but this computer
    icon: str  # "desktop", "laptop", "device-mobile"
    this: bool
    link: str = ""  # the link after this computer's second line ("Change…"); "" for the others


def device_icon(name: str) -> str:
    """The manager does not say what kind of device it is, so the name decides ("Phone", "Laptop", ...)."""
    low = name.lower()
    if any(word in low for word in ("phone", "pixel", "galaxy", "android", "mobile", "tablet", "ipad")):
        return "device-mobile"
    if any(word in low for word in ("laptop", "book", "notebook", "thinkpad", "xps")):
        return "laptop"
    return "desktop"


CHANGE_KEEP = "Change…"


def keeps_text(keeps: str) -> str:
    return "keeps everything" if keeps == "everything" else "keeps chosen folders"


def this_computer_sub(library: LibraryInfo) -> str:
    """"~/Pictures/Photos · keeps everything · 205 GB"."""
    parts = [library.display] if library.display else []
    parts.append(keeps_text(library.keeps))
    if library.size:
        parts.append(size_text(library.size))
    return " · ".join(parts)


def device_lines(devices: list[DeviceRow], library: LibraryInfo, own_name: str,
                 now: datetime | None = None) -> list[DeviceLine]:
    """One line per device, this computer first (whatever order the manager gave)."""
    ordered = sorted(devices, key=lambda d: not d.this)
    lines: list[DeviceLine] = []
    if not any(d.this for d in ordered):
        ordered.insert(0, DeviceRow("", own_name, None, True))
    for d in ordered:
        if d.this:
            lines.append(DeviceLine("This computer", d.name or own_name, this_computer_sub(library),
                                    held_line(library.hold_days, library.held), "desktop", True, CHANGE_KEEP))
            continue
        name = d.name or "A device"
        sub = ("Has not finished a sync yet" if d.synced is None else f"Last synced {sync_time(d.synced, now)}")
        lines.append(DeviceLine(name, "", sub, "", device_icon(d.name), False))
    return lines


# ---------------------------------------------------------------------------------------------
# The question when the app quits with changes waiting
# ---------------------------------------------------------------------------------------------
def quit_title(n: int) -> str:
    return f"{n} change is not on the storage yet" if n == 1 else f"{n} changes are not on the storage yet"


QUIT_TEXT = "They are safe on this computer and go up the next time Fotothiki is open."
QUIT_CANCEL = "Cancel"
QUIT_LATER = "Quit, send them next time"
QUIT_SEND = "Send them, then quit"
