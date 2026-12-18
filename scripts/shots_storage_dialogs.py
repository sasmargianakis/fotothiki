"""Render one state of the storage sync dialogs to a PNG, offscreen, with a fake manager and made-up data.

    env PYTHONPATH=src QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/shots_storage_dialogs.py q-edits out.png

States: q-edits q-face q-deleted q-file q-two-places q-big-delete q-lost-settings q-lost-settings-here q-went-back
q-deleted-elsewhere held-loading held held-empty held-confirm settings check-running check-ok check-warn turn-off keep-loading keep-everything
keep-chosen keep-loose keep-too-big keep-blocked kept-note.

Nothing is contacted: the manager is a real ``StorageSync`` built without timers, its private fields are set to
made-up data and every method a dialog calls is replaced by a stand-in. Photos are drawn into a temp folder.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_scratch = tempfile.TemporaryDirectory(prefix="fotothiki-shot-")
os.environ.setdefault("FOTOTHIKI_CONFIG_DIR", str(Path(_scratch.name) / "config"))
os.environ.setdefault("FOTOTHIKI_CACHE_DIR", str(Path(_scratch.name) / "cache"))
os.environ.setdefault("FOTOTHIKI_SECRETS_FILE", str(Path(_scratch.name) / "secrets.json"))

from PIL import Image, ImageDraw  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fotothiki import APP_NAME, theme  # noqa: E402
from fotothiki import storagesync as ss  # noqa: E402
from fotothiki.core import held  # noqa: E402
from fotothiki.core import storage_config as sc  # noqa: E402
from fotothiki.core.storagesync import engine as eng  # noqa: E402
from fotothiki.drives import VolumeMonitor  # noqa: E402
from fotothiki.ui import storage_dialogs as sd  # noqa: E402

STATES = (
    "q-edits q-face q-deleted q-file q-two-places q-big-delete q-lost-settings q-lost-settings-here q-went-back "
    "q-deleted-elsewhere held-loading held held-empty held-confirm settings check-running check-ok check-warn turn-off keep-loading keep-everything "
    "keep-chosen keep-loose keep-too-big keep-blocked kept-note"
).split()

NOW = datetime(2026, 12, 12, 14, 32)


def make_photo(path: Path, tint: int = 0, size=(1200, 800)) -> Path:
    """A made-up harbour at dawn: sky gradient, sea, a boat and a person's face to frame."""
    w, h = size
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        if t < 0.55:
            draw.line([(0, y), (w, y)], fill=(int(70 + 160 * t), int(100 + 90 * t), int(150 - 40 * t + tint)))
        else:
            draw.line([(0, y), (w, y)], fill=(int(40 + 40 * (1 - t)), int(80 + 60 * (1 - t)), int(110 + 60 * (1 - t))))
    draw.ellipse((w * 0.62, h * 0.12, w * 0.74, h * 0.30), fill=(250, 220, 150))
    draw.polygon([(w * 0.2, h * 0.62), (w * 0.5, h * 0.62), (w * 0.44, h * 0.7), (w * 0.26, h * 0.7)], fill=(60, 40, 30))
    draw.rectangle((w * 0.34, h * 0.4, w * 0.355, h * 0.62), fill=(220, 220, 220))
    draw.ellipse((w * 0.58, h * 0.55, w * 0.68, h * 0.85), fill=(225, 180, 150))  # the face
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=90)
    return path


def make_manager(tmp: Path) -> ss.StorageSync:
    cfg = sc.StorageConfig(file_path=tmp / "storage.json", enabled=True, kind=sc.KIND_S3, device_name="Studio PC")
    s = ss.StorageSync(VolumeMonitor(lambda: [], watch=False), cfg, autostart=False)
    s._storage = ss.StorageInfo(sc.KIND_S3, "S3", "s3.example.com · photos/library", 48_112, 205_000_000_000,
                                ss.HeldStats(57, 2_100_000_000), 30, True)
    s.calls = []
    for name in ("answer", "restore_held", "set_automatic", "set_gentle_previews", "set_delete_limit", "set_hold_days",
                 "set_device_name"):
        setattr(s, name, lambda *a, name=name: s.calls.append((name, *a)))
    s.most_preview_renders = lambda: 4  # "up to 4 photos at a time", whatever computer renders the shot
    s.load_held = lambda: s.calls.append(("load_held",)) or True
    s.empty_held = lambda: s.calls.append(("empty_held",)) or True
    s.check_storage = lambda: s.calls.append(("check_storage",)) or True
    return s


def questions_for(state: str, tmp: Path) -> list[ss.QuestionView]:
    walk = "Trips/2026/28-11-2026 Harbour walk"
    laptop = ss.Side("Laptop", datetime(2026, 12, 3, 21, 14), "Exposure +0.40 · Shadows +30",
                     make_photo(tmp / "a.jpg"), {"exposure": 0.4, "shadows": 30})
    mine = ss.Side(ss.THIS_COMPUTER, datetime(2026, 12, 5, 9, 2), "Contrast -40 · Crop 3:2",
                   make_photo(tmp / "a.jpg"), {"contrast": -40, "crop": {"aspect": "3:2", "w": 1, "h": 0.75}})
    keep = (ss.Choice("Keep Laptop's", eng.THEIRS), ss.Choice("Keep this computer's", eng.MINE))
    hold = "The other version goes to the holding folder for 30 days."
    two_more = [
        ss.QuestionView("b", ss.Q_FILE, "Another kind of file changed on both", "Trips/2026/Crete/route.gpx",
                        mine=ss.Side(ss.THIS_COMPUTER, datetime(2026, 12, 5, 9, 2), "51 KB"),
                        theirs=ss.Side("Laptop", datetime(2026, 12, 3, 21, 14), "48 KB"), choices=keep, footer=hold),
        ss.QuestionView("c", ss.Q_TWO_PLACES, "Moved to two places", "Trips/2026/Crete/A7C02003.ARW",
                        mine=ss.Side(ss.THIS_COMPUTER, None, "Family/2026"), theirs=ss.Side("Laptop", None, "Trips/2026/Crete"),
                        choices=(ss.Choice("Keep it in Trips/2026/Crete", eng.THEIRS),
                                 ss.Choice("Keep it in Family/2026", eng.MINE))),
    ]
    first: ss.QuestionView
    if state == "q-edits":
        first = ss.QuestionView("a", ss.Q_EDITS, "Edited on two devices", f"{walk}/.fotothiki/A7C01988.ARW.json",
                                mine=mine, theirs=laptop, choices=keep, footer=hold)
    elif state == "q-face":
        frame = (0.58, 0.55, 0.10, 0.30)
        photo = make_photo(tmp / "f.jpg")
        first = ss.QuestionView("a", ss.Q_FACE, "One face, two names", "Family/2026/DSC04390.JPG",
                                mine=ss.Side(ss.THIS_COMPUTER, None, "Marina", photo, None, frame),
                                theirs=ss.Side("Laptop", None, "Maria", photo, None, frame),
                                choices=(ss.Choice("Maria", eng.THEIRS), ss.Choice("Marina", eng.MINE)), footer=hold)
    elif state == "q-deleted":
        first = ss.QuestionView("a", ss.Q_DELETED, "Deleted on one, edited on the other", "Family/2026/DSC04417.JPG",
                                mine=ss.Side(ss.THIS_COMPUTER, datetime(2026, 12, 5, 18, 40), "Edited"),
                                theirs=ss.Side("Laptop", datetime(2026, 12, 4, 10, 0), "Deleted"),
                                choices=(ss.Choice("Keep the photo", eng.MINE),
                                         ss.Choice("Delete it everywhere", eng.THEIRS, danger=True)),
                                footer="Until you answer, the photo stays.")
    elif state == "q-file":
        first = two_more[0]
        two_more = two_more[1:]
    elif state == "q-two-places":
        first = two_more[1]
        two_more = two_more[:1]
    elif state == "q-big-delete":
        some = tuple(f"Trips/2024/Crete/A7C00{311 + i}.ARW" for i in range(40))
        first = ss.QuestionView("a", ss.Q_BIG_DELETE, "A big deletion", text=(
            "320 photos were deleted on another device. Delete them on this computer too? They would go to the "
            "holding folder here for 30 days. \"No, put them back\" returns them to every other device."),
            count=320, some=some, choices=(ss.Choice("Delete them here too", eng.YES, danger=True),
                                           ss.Choice("No, put them back", eng.NO)),
            footer="Until you answer, those photos stay here; everything else syncs.")
    elif state in ("q-lost-settings", "q-lost-settings-here"):
        from types import SimpleNamespace  # the manager's own words, so the picture shows what the app says

        where = eng.HERE if state.endswith("-here") else eng.THERE
        some = [f"Trips/2026/Crete/A7C0{2001 + i}.ARW" for i in range(20)]
        asked = SimpleNamespace(kind=eng.LOST_SETTINGS, path=where, data={"count": 150, "some": some})
        first = replace(ss._big_view(SimpleNamespace(days=30), asked)[0][0], id="a")
    elif state == "q-went-back":
        first = ss.QuestionView("a", ss.Q_WENT_BACK, "This library looks restored from an older copy", text=(
            "412 photos on this computer are older than they were at the last sync. That happens when a library is "
            "put back from a backup. Sending them would replace newer edits on every device. \"Get the newer ones "
            "back\" brings the storage's versions to this computer instead."), count=412,
            some=("Trips/2026/Crete/A7C02001.ARW", "Trips/2026/Crete/A7C02002.ARW"),
            choices=(ss.Choice("Get the newer ones back", eng.NO), ss.Choice("Send the older ones", eng.YES, danger=True)),
            footer="Whatever is replaced, here or there, goes to a holding folder for 30 days.")
    else:  # q-deleted-elsewhere
        first = ss.QuestionView("a", ss.Q_DELETED_ELSEWHERE, "Deleted on another device", text=(
            "12 photos on this computer were deleted on another device. \"Put them back\" returns them to every "
            "device."), count=12, some=("Family/2025/DSC03100.JPG",),
            choices=(ss.Choice("Put them back", eng.MINE), ss.Choice("Remove them here too", eng.THEIRS)),
            footer="\"Remove them here too\" moves them to this computer's holding folder for 30 days.")
    return [first, *two_more]


def held_batches() -> list[held.Batch]:
    walk = "Trips/2026/28-11-2026 Harbour walk"

    def files(prefix: str, count: int, size: int, ext: str, start: int = 1944) -> tuple[held.HeldFile, ...]:
        return tuple(held.HeldFile(f"{prefix}/A7C0{start + i}.{ext}", size // count) for i in range(count))

    new = held.Batch("20261206T224105Z_ab12", datetime(2026, 12, 6, 22, 41, 5),
                     files(walk, 41, 1_900_000_000, "ARW") + files("Family/2026/.fotothiki", 9, 40_000, "JPG.json", 1))
    old = held.Batch("20261112T090000Z_cd34", datetime(2026, 11, 12, 9, 0, 0),
                     files("Archives/2019/Island", 7, 210_000_000, "ARW", 100))
    return [new, old]


def check_result(state: str) -> ss.CheckResult:
    lines = [
        ss.CheckLine("ok", "48,105 files are where they should be"),
        ss.CheckLine("ok", "5 files were missing on the storage and were sent again from this computer",
                     tuple(f"Trips/2026/Crete/A7C0{2100 + i}.ARW" for i in range(5))),
        ss.CheckLine("ok", "2 files were missing and were put back from the storage's holding folder"),
    ]
    if state == "check-warn":
        lines.append(ss.CheckLine("warn", "1 file is missing and is not on this computer either",
                                  ("Family/2025/DSC03100.JPG",)))
    return ss.CheckResult(True, "", tuple(lines))


GB = 1_000_000_000
BLOCKED = ("This computer also uses Sync between computers for this library, so it has to keep all of it. "
           "That sync would take the folders that are not here for deleted.")


def keep_info(state: str) -> ss.KeepInfo:
    """Made-up folders: Trips/2024 is partly kept, Trips/2025 and Archives are not."""
    rows = [
        ("Archives", 4_100, 103, False), ("Archives/2019", 2_300, 60, False), ("Archives/2020", 1_800, 43, False),
        ("Family", 1_390, 9, True), ("Family/2025", 410, 2, True), ("Family/2026", 940, 7, True),
        ("Trips", 11_204, 93, True), ("Trips/2024", 1_204, 4, True), ("Trips/2024/Crete", 880, 3, False),
        ("Trips/2024/Lisbon", 324, 1, True), ("Trips/2025", 6_400, 58, False), ("Trips/2026", 3_600, 31, True),
    ]
    everything = state in ("keep-everything", "keep-blocked")
    folders = tuple(ss.FolderRow(p, f, g * GB, True if everything else k) for p, f, g, k in rows)
    free, here = (20 * GB, 10 * GB) if state == "keep-too-big" else (61 * GB, 44 * GB)
    return ss.KeepInfo(folders, 48_112, 205 * GB, free, here, state != "keep-blocked",
                       BLOCKED if state == "keep-blocked" else "")


def main() -> None:
    state, out = sys.argv[1], sys.argv[2]
    if state not in STATES:
        raise SystemExit(f"state must be one of: {' '.join(STATES)}")
    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(theme.base_stylesheet())
    tmp = Path(_scratch.name)
    storage = make_manager(tmp)
    if state.startswith("q-"):
        storage._questions = questions_for(state, tmp)
        dialog = sd.QuestionsDialog(storage)
    elif state.startswith("held-") and state != "held-confirm" or state == "held":
        dialog = sd.StorageHeldDialog(storage, now=NOW)
        if state != "held-loading":
            storage.heldLoaded.emit("storage", [] if state == "held-empty" else held_batches(), "")
            if state == "held":
                dialog.tree.topLevelItem(0).setExpanded(True)
                dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0).child(0))
    elif state == "held-confirm":
        dialog = sd.EmptyStorageHeldDialog(57, "2.1 GB", 30)
    elif state == "settings":
        dialog = sd.StorageSettingsDialog(storage)
    elif state == "turn-off":
        dialog = sd.TurnOffDialog()
    elif state == "kept-note":
        dialog = sd.KeptNoteDialog(12)
    elif state.startswith("keep-"):
        storage.load_keep = lambda: True
        dialog = sd.KeepDialog(storage)
        if state != "keep-loading":
            storage.keepLoaded.emit(keep_info(state))
            if state in ("keep-chosen", "keep-too-big", "keep-loose"):
                dialog.tree.expandAll()
            if state == "keep-loose":  # every sub-folder of Family unticked: its own 40 files go with it
                for path in ("Family/2025", "Family/2026"):
                    dialog._items[path].setCheckState(0, sd.UNCHECKED)
    else:
        dialog = sd.CheckDialog(storage)
        if state != "check-running":
            storage.checkFinished.emit(check_result(state))
    dialog.show()
    app.processEvents()
    if state == "check-warn":
        dialog.rows[-1].toggle()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        app.processEvents()
        pending = getattr(dialog, "_previews", None)  # a preview loader; the keep dialog's is a flag
        if not hasattr(pending, "pending") or not pending.pending():
            break
        time.sleep(0.02)
    app.processEvents()
    if not dialog.grab().save(out):
        raise SystemExit(f"could not write {out}")
    dialog.close()
    storage.shutdown()


if __name__ == "__main__":
    main()
