from pathlib import Path

from conftest import wait_until
from fotothiki.core import volumes as volumes_mod
from fotothiki.core.volumes import Volume
from fotothiki.drives import VolumeMonitor


def vol(name: str) -> Volume:
    return Volume(Path("/Volumes") / name, name, f"uuid-{name}", True)


def test_reads_once_at_construction(qapp):
    calls = []

    def reader():
        calls.append(1)
        return [vol("A")]

    mon = VolumeMonitor(reader, watch=False)
    assert mon.volumes == [vol("A")] and len(calls) == 1
    mon.shutdown()


def test_refresh_emits_changed_only_when_the_list_differs(qapp):
    current = {"v": [vol("A")]}
    mon = VolumeMonitor(lambda: list(current["v"]), watch=False)
    seen = []
    mon.changed.connect(lambda: seen.append(1))

    mon.refresh()
    wait_until(qapp, lambda: mon._thread is not None and not mon._thread.is_alive())
    qapp.processEvents()
    assert seen == []  # same list: no signal

    current["v"] = [vol("A"), vol("B")]
    mon.refresh()
    wait_until(qapp, lambda: len(seen) == 1)
    assert mon.volumes == [vol("A"), vol("B")]
    mon.shutdown()


def test_refresh_sync(qapp):
    current = {"v": []}
    mon = VolumeMonitor(lambda: list(current["v"]), watch=False)
    seen = []
    mon.changed.connect(lambda: seen.append(1))
    current["v"] = [vol("A")]
    mon.refresh(sync=True)
    assert seen == [1] and mon.volumes == [vol("A")]


def test_failing_reader_keeps_the_old_list(qapp):
    state = {"fail": False}

    def reader():
        if state["fail"]:
            raise OSError("boom")
        return [vol("A")]

    mon = VolumeMonitor(reader, watch=False)
    state["fail"] = True
    mon.refresh()
    wait_until(qapp, lambda: mon._thread is not None and not mon._thread.is_alive())
    qapp.processEvents()
    assert mon.volumes == [vol("A")]
    mon.shutdown()


def test_watched_folder_change_triggers_a_debounced_reread(qapp, tmp_path, monkeypatch):
    watched = tmp_path / "media"
    watched.mkdir()
    monkeypatch.setattr(volumes_mod, "watch_dirs", lambda: [watched])
    current = {"v": []}
    reads = []

    def reader():
        reads.append(1)
        return list(current["v"])

    mon = VolumeMonitor(reader)
    seen = []
    mon.changed.connect(lambda: seen.append(1))
    current["v"] = [vol("A")]
    (watched / "A").mkdir()  # the directory appears first ...
    (watched / "B").mkdir()  # ... and a second change right after must not cause a second read
    wait_until(qapp, lambda: len(seen) == 1)
    assert mon.volumes == [vol("A")]
    assert len(reads) == 2  # construction + one debounced read
    mon.shutdown()


def test_shutdown_stops_further_reads(qapp):
    current = {"v": []}
    mon = VolumeMonitor(lambda: list(current["v"]), watch=False)
    seen = []
    mon.changed.connect(lambda: seen.append(1))
    mon.shutdown()
    current["v"] = [vol("A")]
    mon.refresh()
    mon.refresh(sync=True)
    qapp.processEvents()
    assert seen == []
