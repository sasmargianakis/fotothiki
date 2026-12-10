import json
import threading
from pathlib import Path

from PySide6.QtGui import QPainter

from conftest import wait_until
from fotothiki.backup import BackupManager
from fotothiki.core import foldersizes as core
from fotothiki.core.backup_config import BackupConfig, FolderRef
from fotothiki.drives import VolumeMonitor
from fotothiki.foldersizes import FolderSizes
from fotothiki.state import AppState
from fotothiki.ui.folder_panel import FolderPanel


def make_state(settings, tmp_path, name="photos"):
    state = AppState(settings, drives=VolumeMonitor(lambda: [], watch=False))
    root = tmp_path / name
    (root / "trips" / "spain").mkdir(parents=True)
    (root / "trips" / "spain" / "a.jpg").write_bytes(b"x" * 2000)
    state.add_root(root)
    return state, root


def test_counts_persists_and_reloads(qapp, settings, tmp_path):
    state, root = make_state(settings, tmp_path)
    file = tmp_path / "sizes.json"
    sizes = FolderSizes(state, file=file, debounce_ms=10)
    wait_until(qapp, lambda: sizes.size(root) is not None)
    assert sizes.size(root) == 2000 and sizes.size(root / "trips") == 2000
    assert json.loads(file.read_text())["sizes"][str(root / "trips" / "spain")] == 2000
    sizes.shutdown()
    # a new run shows the saved numbers at once, before any pass
    again = FolderSizes(state, file=file, auto_start=False)
    assert again.size(root / "trips") == 2000
    again.shutdown()


def test_one_pass_at_a_time_and_merged_triggers(qapp, settings, tmp_path):
    state, root = make_state(settings, tmp_path)
    gate, calls, active, worst = threading.Event(), [], [0], [0]

    def counter(path, stop):
        calls.append(path)
        active[0] += 1
        worst[0] = max(worst[0], active[0])
        gate.wait(5)
        active[0] -= 1
        return {str(path): 1}

    sizes = FolderSizes(state, file=tmp_path / "s.json", counter=counter, debounce_ms=10)
    for _ in range(5):
        sizes.recount()
    wait_until(qapp, lambda: len(calls) == 1)
    sizes.recount()
    wait_until(qapp, lambda: not sizes._timer.isActive())
    assert len(calls) == 1  # the second ask waits for the running pass
    gate.set()
    wait_until(qapp, lambda: len(calls) == 2 and not sizes._running)
    assert worst[0] == 1
    sizes.shutdown()


def test_away_root_is_never_counted(qapp, settings, tmp_path):
    away = FolderRef(Path("/Volumes/GONE/Archive"), "uuid-gone", "GONE", "Archive")
    settings.setValue("library/root_refs", json.dumps([away.to_dict()]))
    state = AppState(settings, drives=VolumeMonitor(lambda: [], watch=False))
    calls = []
    sizes = FolderSizes(state, file=tmp_path / "s.json", counter=lambda p, s: calls.append(p), debounce_ms=5)
    wait_until(qapp, lambda: not sizes.busy())
    assert calls == []
    sizes.shutdown()


def test_shutdown_stops_a_running_pass(qapp, settings, tmp_path):
    state, root = make_state(settings, tmp_path)
    seen = threading.Event()

    def counter(path, stop):
        seen.set()
        stop.wait(10)
        return None

    sizes = FolderSizes(state, file=tmp_path / "s.json", counter=counter, debounce_ms=5)
    wait_until(qapp, seen.is_set)
    sizes.shutdown()  # returns without waiting 10 seconds
    assert not sizes._running


def test_delegate_shows_size_and_elides_name(qapp, settings, tmp_path, monkeypatch):
    state = AppState(settings, drives=VolumeMonitor(lambda: [], watch=False))
    root = tmp_path / "photos"
    long = "A very long folder name that cannot possibly fit in the narrow panel at all"
    (root / long).mkdir(parents=True)
    state.add_root(root)
    sizes = FolderSizes(state, file=tmp_path / "s.json", counter=lambda p, s: {str(p): 543_000_000_000,
                                                                                 str(p / long): 6_400_000_000},
                        debounce_ms=5)
    wait_until(qapp, lambda: sizes.size(root) is not None)
    backup = BackupManager(state.drives, BackupConfig(file_path=tmp_path / "backup.json"))
    panel = FolderPanel(state, backup, sizes)
    panel.resize(300, 400)
    panel.show()
    panel._select_folder(root / long)
    drawn = []
    real = QPainter.drawText

    def spy(self, *args):
        drawn.append(args[-1] if isinstance(args[-1], str) else None)
        return real(self, *args)

    monkeypatch.setattr(QPainter, "drawText", spy)
    panel.grab()
    texts = [t for t in drawn if t]
    assert "543 GB" in texts and "6.4 GB" in texts
    assert any(t.endswith("…") and long.startswith(t[:-1]) for t in texts)
    panel.close()
    sizes.shutdown()
