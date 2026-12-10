import json
from datetime import datetime
from pathlib import Path

import pytest

from fotothiki.core import sync_config
from fotothiki.core.sync_config import DriveConfig, PairState, RemoteConfig, SyncConfig
from fotothiki.core.volumes import Volume

DRIVE = Volume(Path("/media/u/2TBnvme"), "2TBnvme", "AAAA-1111", True)
ROOT = Volume(Path("/"), "root", "", False)


def test_defaults(tmp_path):
    cfg = SyncConfig.load()
    assert cfg.file_path == tmp_path / "config" / "sync.json"
    assert cfg.machine_name == sync_config.short_hostname() and cfg.machine_name == cfg.machine_name.lower()
    assert cfg.library is None and cfg.hold_days == 30
    assert cfg.remote.port == 22 and cfg.remote.path == "" and not cfg.remote.configured
    assert not cfg.drive.configured
    assert set(cfg.pairs) == {"remote", "drive"} and not cfg.pair("remote").first_done


def test_round_trip(tmp_path):
    cfg = SyncConfig.load()
    cfg.machine_name = "Studio-PC"
    cfg.set_library(tmp_path / "Pictures", [ROOT])
    cfg.set_drive(Path("/media/u/2TBnvme/Photos"), [ROOT, DRIVE])
    cfg.remote = RemoteConfig("mac.tail.ts.net", "alex", 2222, "~/Pics", "MacBook Pro", "alex-laptop",
                              "2026-12-06T22:00:00+02:00")
    cfg.hold_days = 45
    cfg.mark_synced("remote", "3 copied", datetime(2026, 12, 6, 22, 41, 5))
    cfg.save()
    back = SyncConfig.load()
    assert back.machine_name == "studio-pc"
    assert back.library.path == tmp_path / "Pictures" and not back.library.external
    assert back.drive == DriveConfig("AAAA-1111", "2TBnvme", "Photos", "")
    assert back.remote == cfg.remote
    assert back.hold_days == 45
    assert back.pair("remote").first_done and back.pair("remote").last_summary == "3 copied"
    assert back.pair("remote").last_sync.startswith("2026-12-06T22:41:05")
    assert not back.pair("drive").first_done
    assert json.loads(back.file_path.read_text())["version"] == 1


@pytest.mark.parametrize("raw, expected", [(0, 1), (-4, 1), (1, 1), (30, 30), (365, 365), (9999, 365), ("12", 12), ("x", 30), (None, 30)])
def test_hold_days_are_clamped(raw, expected, tmp_path):
    path = tmp_path / "sync.json"
    path.write_text(json.dumps({"version": 1, "hold_days": raw}))
    assert SyncConfig.load(path).hold_days == expected
    cfg = SyncConfig(hold_days=raw if isinstance(raw, int) else 30)
    cfg.file_path = path
    cfg.save()
    assert SyncConfig.load(path).hold_days == sync_config.clamp_days(raw if isinstance(raw, int) else 30)


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", '{"remote": 5, "drive": [], "pairs": 3, "library": "x"}',
                                  '{"remote": {"port": "abc"}}'])
def test_corrupt_or_odd_files_give_usable_defaults(tmp_path, text):
    path = tmp_path / "sync.json"
    path.write_text(text)
    cfg = SyncConfig.load(path)
    assert cfg.hold_days == 30 and cfg.pair("remote") is not None and cfg.pair("drive") is not None
    assert cfg.file_path == path


def test_missing_file_is_fine(tmp_path):
    cfg = SyncConfig.load(tmp_path / "nowhere" / "sync.json")
    assert cfg.library is None


def test_save_is_atomic_and_leaves_no_temp_files(tmp_path):
    cfg = SyncConfig.load()
    cfg.save()
    cfg.save()
    assert sorted(p.name for p in (tmp_path / "config").iterdir()) == ["sync.json"]


def test_drive_path_follows_the_drive(tmp_path):
    mount = tmp_path / "mnt" / "2TBnvme"
    (mount / "Photos").mkdir(parents=True)
    vol = Volume(mount, "2TBnvme", "AAAA-1111", True)
    cfg = SyncConfig()
    cfg.set_drive(mount / "Photos", [vol])
    assert cfg.drive.rel_path == "Photos"
    assert cfg.drive_path([vol]) == mount / "Photos" and cfg.drive_connected([vol])
    moved = tmp_path / "other" / "Drive"  # the same drive mounted somewhere else
    (moved / "Photos").mkdir(parents=True)
    assert cfg.drive_path([Volume(moved, "2TBnvme", "AAAA-1111", True)]) == moved / "Photos"
    assert cfg.drive_path([]) is None  # away: no stale path is touched
    assert cfg.drive_path([Volume(moved, "2TBnvme", "BBBB-2222", True)]) is None  # another drive, same label
    assert SyncConfig().drive_path([vol]) is None
    (mount / "Photos").rmdir()
    assert cfg.drive_path([vol]) is None  # drive there, folder not


def test_set_drive_refuses_an_internal_folder(tmp_path):
    with pytest.raises(ValueError):
        SyncConfig().set_drive(tmp_path, [Volume(Path("/"), "root", "", False)])


def test_library_path(tmp_path):
    cfg = SyncConfig()
    assert cfg.library_path() is None
    (tmp_path / "lib").mkdir()
    cfg.set_library(tmp_path / "lib", [ROOT])
    assert cfg.library_path([ROOT]) == tmp_path / "lib"
    (tmp_path / "lib").rmdir()
    assert cfg.library_path([ROOT]) is None


def test_pair_state_helpers():
    cfg = SyncConfig()
    cfg.mark_synced("drive", "ok", datetime(2026, 1, 2, 3, 4, 5))
    assert cfg.pair("drive").first_done
    cfg.reset_pair("drive")
    assert cfg.pair("drive") == PairState()
    cfg.mark_drive_seen(datetime(2026, 1, 2, 3, 4, 5))
    cfg.mark_remote_seen(datetime(2026, 1, 2, 3, 4, 5))
    assert cfg.drive.last_seen.startswith("2026-01-02T03:04:05") and cfg.remote.last_seen.startswith("2026-01-02")


def _write(tmp_path, remote):
    path = tmp_path / "sync.json"
    path.write_text(json.dumps({"remote": remote}))
    return SyncConfig.load(path)


def test_a_new_set_up_has_no_remote_folder_chosen_for_it(tmp_path):
    assert sync_config.DEFAULT_REMOTE_PATH == "" and RemoteConfig().path == ""
    assert _write(tmp_path, {}).remote.path == ""
    assert _write(tmp_path, {"host": "", "user": ""}).remote.path == ""


def test_a_saved_computer_keeps_its_folder_or_the_one_it_always_meant(tmp_path):
    assert _write(tmp_path, {"host": "h", "user": "u", "path": "~/Pics"}).remote.path == "~/Pics"
    assert _write(tmp_path, {"host": "h", "user": "u"}).remote.path == "~/Pictures/LightroomLibrary"
    assert _write(tmp_path, {"host": "h", "user": "u", "path": ""}).remote.path == "~/Pictures/LightroomLibrary"
