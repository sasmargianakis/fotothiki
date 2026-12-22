import json
import os
import shutil
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest
from backup_support import known_hosts_text
from conftest import wait_until
from sync_support import (  # noqa: F401
    FakeCore, World, collect, fake_ssh_setup, hold, item, progress, put, real_unison,
)

from fotothiki import sync as S
from fotothiki.core import held, sshsetup
from fotothiki.core import unison as U
from fotothiki.core.sync_config import PAIR_DRIVE, PAIR_REMOTE
from fotothiki.drives import VolumeMonitor


@pytest.fixture
def core(monkeypatch):
    return FakeCore(monkeypatch)


@pytest.fixture
def worlds(qapp):
    made = []

    def make(tmp_path, **kw):
        world = World(tmp_path, **kw)
        made.append(world)
        return world

    yield make
    for world in made:
        world.sync.shutdown()


def idle(qapp, sync):
    wait_until(qapp, lambda: sync.state == S.IDLE and not sync.busy)


def ready_pair(world, key=PAIR_DRIVE, first_done=True):
    world.config.pair(key).first_done = first_done


# ---------------------------------------------------------------------------------------------
# Locations, tool, settings
# ---------------------------------------------------------------------------------------------
def test_a_new_manager_does_nothing(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, library=False)
    sync = world.sync
    assert sync.state == S.IDLE and not sync.busy and sync._run_thread is None and sync._task_thread is None
    assert not core.previewed and not core.applied
    assert sync.remote_status.state == S.R_UNKNOWN and not sync._remote_looked


def test_library_not_chosen_yet(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, library=False)
    local, remote, drive = world.sync.locations()
    assert local.status == S.UNSET and "Choose the library folder" in local.message
    assert remote.status == S.UNSET and drive.status == S.UNSET
    assert world.sync.blocker(PAIR_DRIVE) == "choose the library folder first"


def test_locations_connected_and_drive_follows_the_volume_monitor(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    changes = collect(world.sync.changed)
    local, _remote, drive = world.sync.locations()
    assert local.status == S.CONNECTED and local.path == world.library and local.name == "This computer"
    assert drive.status == S.CONNECTED and drive.path == world.drive_lib and drive.name == "2TBnvme"
    assert drive.path_text == "2TBnvme/Photos"
    world.unplug()
    drive = world.sync.locations()[2]
    assert drive.status == S.ABSENT and drive.path is None and changes
    assert world.sync.blocker(PAIR_DRIVE) == "plug the drive in to sync"
    world.plug()
    assert world.sync.locations()[2].status == S.CONNECTED and world.sync.blocker(PAIR_DRIVE) == ""
    assert world.config.drive.last_seen  # seen while plugged in


def test_an_unplugged_drive_is_never_probed_by_path(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path, drive=True, plugged=False)
    touched = []
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: touched.append(str(self)) or real_is_dir(self))
    world.sync.locations()
    world.sync.pairs()
    assert not [t for t in touched if str(world.volume.mount_point) in t]


def test_unison_missing_and_too_old(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    sync = world.sync
    assert sync.tool_state == "ok" and sync.unison_version == (2, 53, 7)
    core.local_error = U.UnisonError("missing", "Unison is not installed on this computer.")
    sync.recheck_tool()
    assert sync.tool_state == "missing" and sync.blocker(PAIR_DRIVE) == "Unison is not installed here"
    assert not sync.start_preview(PAIR_DRIVE)
    core.local_error = U.UnisonError("too_old", "Unison 2.48.0 here is too old; version 2.52 or newer is needed.")
    sync.recheck_tool()
    assert sync.tool_state == "too_old" and sync.blocker(PAIR_DRIVE) == "Unison here is too old"
    core.local_error = None
    sync.recheck_tool()
    assert sync.tool_state == "ok" and sync.blocker(PAIR_DRIVE) == ""


def test_set_library_forgets_that_a_pair_was_synced(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    world.config.mark_synced(PAIR_DRIVE, "x")
    other = tmp_path / "Other"
    other.mkdir()
    assert world.sync.set_library(other)
    assert world.config.library.path == other and not world.config.pair(PAIR_DRIVE).first_done
    saved = json.loads((tmp_path / "sync.json").read_text())
    assert saved["library"]["path"] == str(other)


def test_set_drive_needs_a_removable_volume(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError):
        world.sync.set_drive(plain)
    assert not world.config.drive.configured
    assert world.sync.set_drive(world.drive_lib)
    assert world.config.drive.volume_uuid == "drive-uuid-1" and world.config.drive.rel_path == "Photos"


def test_hold_days_are_kept_in_range_and_saved(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    world.sync.set_hold_days(0)
    assert world.sync.hold_days == 1
    world.sync.set_hold_days(45)
    assert json.loads((tmp_path / "sync.json").read_text())["hold_days"] == 45


# ---------------------------------------------------------------------------------------------
# The other computer
# ---------------------------------------------------------------------------------------------
def look(qapp, sync):
    assert sync.check_remote()
    wait_until(qapp, lambda: sync.remote_status.state != S.R_CHECKING)
    idle(qapp, sync)


def test_remote_connected_with_its_held_numbers(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    look(qapp, world.sync)
    status = world.sync.remote_status
    assert status.state == S.R_OK and status.version == (2, 54, 0) and status.host_name == "macbook"
    remote = world.sync.locations()[1]
    assert remote.status == S.CONNECTED and remote.name == "MacBook Pro" and not remote.holder
    assert world.sync.held_stats(S.REMOTE) == S.HeldStats(18, 412_000_000)
    assert world.config.remote.last_seen and world.config.remote.host_name == "macbook"


def test_remote_away(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    core.probe_raises = U.UnisonError("unreachable", "Cannot reach the other computer. Is it awake?")
    look(qapp, world.sync)
    remote = world.sync.locations()[1]
    assert remote.status == S.AWAY and remote.message == "Can't be reached. Is it switched on and on the network?"
    assert world.sync.held_stats(S.REMOTE) is None
    assert world.sync.blocker(PAIR_REMOTE) == "can't be reached"


def test_remote_key_problems_keep_ssh_own_sentence(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    core.probe_raises = U.UnisonError("unreachable", "The other computer did not accept this computer's key. Set it up again.")
    look(qapp, world.sync)
    assert "did not accept" in world.sync.locations()[1].message


def test_remote_without_unison_or_with_an_old_one_or_without_the_library(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    sync = world.sync
    base = core.remote_info
    core.remote_info = U.RemoteInfo("macbook", base.abs_path, None, None, True, "/Users/s")
    look(qapp, sync)
    assert sync.remote_status.state == S.R_MISSING and sync.blocker(PAIR_REMOTE) == "Unison is missing there"
    assert "brew install unison" in sync.locations()[1].message
    core.remote_info = U.RemoteInfo("macbook", base.abs_path, base.unison_path, (2, 48, 0), True, "/Users/s")
    look(qapp, sync)
    assert sync.remote_status.state == S.R_TOO_OLD and "2.48" in sync.locations()[1].message
    assert sync.locations()[1].status == S.CONNECTED  # it is reachable; the row says what is wrong
    core.remote_info = U.RemoteInfo("macbook", base.abs_path, base.unison_path, (2, 54, 0), False, "/Users/s")
    look(qapp, sync)
    assert sync.remote_status.state == S.R_NO_LIBRARY and "was not found" in sync.remote_status.message


def test_the_page_asks_for_one_look_per_session(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    sync = world.sync
    sync.look_at_remote_once()
    wait_until(qapp, lambda: sync.remote_status.state == S.R_OK)
    idle(qapp, sync)
    core.probe_raises = U.UnisonError("unreachable", "x")
    sync.look_at_remote_once()  # not again
    assert sync.remote_status.state == S.R_OK


def test_set_remote_installs_the_key_with_the_password_once_and_does_not_keep_it(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True)
    done = collect(world.sync.remoteSetupFinished)
    world.sync.set_remote("mac.local", "alex", "~/Pictures/Photos", "MacBook Pro", "s3cret-pass")
    wait_until(qapp, lambda: done)
    assert done[0] == (True, "") and calls["install"] == ["s3cret-pass"]
    remote = world.config.remote
    assert (remote.host, remote.user, remote.port, remote.name) == ("mac.local", "alex", 22, "MacBook Pro")
    assert world.sync.remote_status.state == S.R_OK
    assert "s3cret-pass" not in (tmp_path / "sync.json").read_text()


def _remote_setup(qapp, world, *args, **kw):
    done, questions = collect(world.sync.remoteSetupFinished), collect(world.sync.remoteKeyQuestion)
    world.sync.set_remote("new.local", "alex", "~/Pictures/Photos", "New PC", *args, **kw)
    wait_until(qapp, lambda: done or questions)
    return done, questions


def test_a_first_use_computer_is_asked_about_before_anything_is_sent(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=())
    done, questions = _remote_setup(qapp, world, "s3cret-pass")
    assert not done and len(questions) == 1
    check = questions[0]
    assert (check.state, check.host, check.port, check.found.fingerprint) == ("new", "new.local", 22, "SHA256:KEY1")
    assert calls["test"] == 0 and calls["install"] == []  # no login, no password
    assert known_hosts_text("new.local", 22) == "" and not world.config.remote.configured
    again, questions = _remote_setup(qapp, world, "s3cret-pass")  # cancelled: asked again
    assert len(questions) == 1 and not again and known_hosts_text("new.local", 22) == ""


def test_confirming_the_key_trusts_the_shown_one_then_installs_with_the_password(qapp, tmp_path, worlds, core,
                                                                                 monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=())
    _done, questions = _remote_setup(qapp, world, "s3cret-pass")
    shown = questions[0].found
    calls["hostkey"]["scan"] = "EVIL"  # must not matter: the shown key is the one that is saved
    done, _q = _remote_setup(qapp, world, "s3cret-pass", trusted=shown)
    assert done[-1] == (True, "") and calls["install"] == ["s3cret-pass"]
    assert "[new.local]" not in known_hosts_text("new.local", 22)  # port 22 is written bare
    assert "new.local ssh-ed25519 KEY1" in known_hosts_text("new.local", 22)
    assert "EVIL" not in known_hosts_text("new.local", 22)
    assert world.config.remote.host == "new.local"


def test_a_trusted_computer_is_not_asked_about(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=("new.local",))
    done, questions = _remote_setup(qapp, world, "pw")
    assert done[0] == (True, "") and not questions and calls["hostkey"]["scans"] == 0


def test_a_changed_key_is_reported_with_both_fingerprints_and_nothing_is_sent(qapp, tmp_path, worlds, core,
                                                                              monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=("new.local",))
    calls["hostkey"]["scan"] = "KEY2"

    def mismatch(target):
        calls["test"] += 1
        raise sshsetup.HostKeyChanged("The server's identity does not match the one saved earlier.")

    monkeypatch.setattr(sshsetup, "test_connection", mismatch)
    before = known_hosts_text("new.local", 22)
    done, questions = _remote_setup(qapp, world, "pw")
    assert not done and questions[0].state == "changed"
    assert (questions[0].saved, questions[0].found.fingerprint) == ("SHA256:KEY1", "SHA256:KEY2")
    assert calls["install"] == [] and known_hosts_text("new.local", 22) == before
    assert not world.config.remote.configured


def test_forgetting_the_saved_key_makes_the_next_setup_ask(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    calls = fake_ssh_setup(monkeypatch, fail_first=True, trusted=("new.local", "mac.local"))
    world.sync.forget_host_key("new.local", "alex")
    assert "new.local" not in known_hosts_text("new.local", 22) and "mac.local" in known_hosts_text("x", 22)
    _done, questions = _remote_setup(qapp, world, "pw")
    assert questions[0].state == "new" and calls["install"] == []


def test_set_remote_reports_a_wrong_password_and_saves_nothing(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    fake_ssh_setup(monkeypatch, fail_first=True, install_error="That password was not accepted.")
    done = collect(world.sync.remoteSetupFinished)
    world.sync.set_remote("mac.local", "alex", "~/Pictures/Photos", "", "wrong")
    wait_until(qapp, lambda: done)
    assert done[0] == (False, "That password was not accepted.") and not world.config.remote.configured


def test_set_remote_without_a_password_says_one_is_needed(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path)
    fake_ssh_setup(monkeypatch, fail_first=True)
    done = collect(world.sync.remoteSetupFinished)
    world.sync.set_remote("mac.local", "alex", "~/Pictures/Photos", "", "")
    wait_until(qapp, lambda: done)
    assert done[0][0] is False and "login password" in done[0][1]


def test_set_remote_needs_a_name_and_a_user(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    done = collect(world.sync.remoteSetupFinished)
    world.sync.set_remote("", "", "", "", "")
    assert done and done[0][0] is False and not world.sync.busy


def test_setting_up_another_computer_forgets_the_pairs_history(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path, remote=True)
    world.config.mark_synced(PAIR_REMOTE, "x")
    fake_ssh_setup(monkeypatch)
    done = collect(world.sync.remoteSetupFinished)
    world.sync.set_remote("other.local", "alex", "~/Pictures/Photos", "Mac Mini", "")
    wait_until(qapp, lambda: done)
    assert done[0][0] and not world.config.pair(PAIR_REMOTE).first_done


# ---------------------------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------------------------
def preview_for(qapp, sync, key=PAIR_DRIVE, force=None):
    assert sync.start_preview(key, force)
    assert sync.state == S.CHECKING
    wait_until(qapp, lambda: sync.state != S.CHECKING)
    return sync.preview


def test_a_first_sync_asks_which_side_is_right_before_anything_runs(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    asked = collect(world.sync.firstChoiceNeeded)
    assert world.sync.needs_first_choice(PAIR_DRIVE)
    assert not world.sync.start_preview(PAIR_DRIVE)
    assert asked == [PAIR_DRIVE] and world.sync.state == S.IDLE and not core.previewed


def test_a_preview_with_no_archive_asks_again_even_when_it_was_synced_before(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("a.ARW", "new", "absent")], no_archive=True)
    asked = collect(world.sync.firstChoiceNeeded)
    assert world.sync.start_preview(PAIR_DRIVE)
    wait_until(qapp, lambda: asked)
    assert world.sync.state == S.IDLE and world.sync.preview is None


def test_preview_builds_the_plan_and_changes_nothing(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([
        item("new-here.ARW", "new", "absent", size=500),
        item("edit.json", "unchanged", "changed", size=40),
        item("gone.ARW", "unchanged", "deleted", size=70),
        item("both.json", "changed", "changed", conflict=True),
    ])
    states, phases = collect(world.sync.stateChanged), collect(world.sync.phaseChanged)
    data = preview_for(qapp, world.sync)
    assert world.sync.state == S.PREVIEW and states == [S.CHECKING, S.PREVIEW]
    plan = data.plan
    assert plan.count(U.TO_B, U.NEW) == 1 and plan.count(U.TO_A, U.CHANGED) == 1 and plan.count(U.TO_A, U.DELETED) == 1
    assert [c.path for c in data.conflicts] == ["both.json"] and data.unresolved == 1
    assert not core.applied and phases  # "Looking at Trip"
    pair = core.previewed[0]
    assert pair.fat and pair.a.path == world.library and pair.b.path == world.drive_lib and pair.a.host_name == "studio-pc"


def test_nothing_to_do_is_shown_as_such(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    data = preview_for(qapp, world.sync)
    assert data.nothing_to_do and data.plan.is_empty


def test_preview_of_the_other_computer_probes_first_and_uses_its_answer(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    ready_pair(world, PAIR_REMOTE)
    data = preview_for(qapp, world.sync, PAIR_REMOTE)
    pair = core.previewed[0]
    assert pair.b.remote and pair.b.host_name == "macbook" and not pair.fat
    assert pair.b.path == PurePosixPath("/Users/alex/Pictures/Photos") and pair.b.unison_path.endswith("/unison")
    assert world.sync.remote_status.usable and data.other == "MacBook Pro"


def test_preview_stops_when_the_other_computer_cannot_be_reached(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    ready_pair(world, PAIR_REMOTE)
    core.probe_raises = U.UnisonError("unreachable", "Cannot reach the other computer.")
    done = collect(world.sync.syncFinished)
    assert world.sync.start_preview(PAIR_REMOTE)
    wait_until(qapp, lambda: done)
    assert not done[0].ok and done[0].kind == "preview" and "on the network" in done[0].message
    assert world.sync.state == S.IDLE and not core.previewed and world.sync.remote_status.state == S.R_AWAY


def test_a_failed_comparison_is_reported(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_raises = U.UnisonError("fatal", "Unison stopped: something.")
    done = collect(world.sync.syncFinished)
    assert world.sync.start_preview(PAIR_DRIVE)
    wait_until(qapp, lambda: done)
    assert done[0].message == "Unison stopped: something." and world.sync.state == S.IDLE


def test_cancel_during_the_comparison_goes_back_to_idle_quietly(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.wait_for_cancel = True
    done = collect(world.sync.syncFinished)
    assert world.sync.start_preview(PAIR_DRIVE)
    wait_until(qapp, lambda: core.started.is_set())
    world.sync.cancel()
    assert world.sync.state == S.CANCELLING
    wait_until(qapp, lambda: world.sync.state == S.IDLE)
    assert not done and world.sync.preview is None


def test_only_one_pair_at_a_time(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True, remote=True)
    ready_pair(world)
    ready_pair(world, PAIR_REMOTE)
    core.wait_for_cancel = True
    assert world.sync.start_preview(PAIR_DRIVE)
    assert not world.sync.start_preview(PAIR_REMOTE) and not world.sync.can_start(PAIR_REMOTE)
    assert world.sync.blocker(PAIR_REMOTE) == "busy"
    world.sync.cancel()
    wait_until(qapp, lambda: world.sync.state == S.IDLE)


def test_discard_preview(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    preview_for(qapp, world.sync)
    world.sync.discard_preview()
    assert world.sync.state == S.IDLE and world.sync.preview is None and not core.applied


# ---------------------------------------------------------------------------------------------
# Conflicts and apply
# ---------------------------------------------------------------------------------------------
CONFLICTS = [item("one.json", "changed", "changed", conflict=True), item("two.json", "changed", "changed", conflict=True)]


def test_conflict_choices_go_to_unison_and_skipped_ones_do_not(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("x.ARW", "new", "absent"), *CONFLICTS])
    sync = world.sync
    preview_for(qapp, sync)
    changed = collect(sync.previewChanged)
    sync.set_choice("one.json", "b")
    sync.set_choice("two.json", "a")
    sync.set_choice("two.json", None)  # skipped again
    sync.set_choice("nope.json", "a")  # not a conflict: ignored
    sync.set_choice("one.json", "x")  # not a side: ignored
    assert changed and sync.choices() == {"one.json": "b"} and sync.preview.unresolved == 1
    assert sync.apply()
    assert sync.state == S.RUNNING
    wait_until(qapp, lambda: sync.state == S.IDLE)
    call = core.applied[0]
    assert call["choices"] == {"one.json": "b"} and call["force"] is None and call["auto_paths"] == []


def test_apply_settles_properties_only_differences_towards_a(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    props = U.Item("d.ARW", U.SideState("props", 1, None, "file"), U.SideState("props", 1, None, "file"), True, True)
    core.preview_result = U.Preview([props])
    sync = world.sync
    preview_for(qapp, sync)
    assert sync.preview.nothing_to_do  # nothing to show
    assert sync.apply()  # but the dates are set
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert core.applied[0]["auto_paths"] == ["d.ARW"]


def test_a_finished_sync_is_recorded(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("new.ARW", "new", "absent", size=500)])
    core.apply_result = U.Result(copied_to_b=["new.ARW", "x.ARW"], deleted_on_a=["gone.ARW"], finished=True,
                                 skipped=[("s.ARW", "in use")])
    core.progress = [progress(percent=50.0), progress(percent=100.0, done_items=10, done_bytes=1000)]
    sync = world.sync
    preview_for(qapp, sync)
    seen, finished, paths = collect(sync.progressChanged), collect(sync.syncFinished), collect(sync.pathsChanged)
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert seen and isinstance(seen[0], U.Progress)
    out = finished[0]
    assert out.ok and out.copied == 2 and out.deleted == 1 and len(out.skipped) == 1
    assert out.summary == "2 copied, 1 deleted (held 30 days), 1 skipped"
    state = world.config.pair(PAIR_DRIVE)
    assert state.first_done and state.last_summary == out.summary and state.last_sync
    assert sync.last_result is out and sync.preview is None
    assert sorted(paths[0]) == sorted([str(world.library / "gone.ARW"), str(world.drive_lib / "new.ARW"),
                                       str(world.drive_lib / "x.ARW")])
    assert json.loads((tmp_path / "sync.json").read_text())["pairs"]["drive"]["last_summary"] == out.summary


def test_the_measured_speed_is_kept_for_the_next_estimate(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent", size=100_000_000)])
    core.progress = [progress(done_bytes=100_000_000, total_bytes=100_000_000, percent=100.0)]
    core.apply_result = U.Result(copied_to_b=["n.ARW"], finished=True)
    sync = world.sync
    preview_for(qapp, sync)
    import time as _time

    real_sleep = threading_sleep(core, 3.2)  # make the run last long enough to count as a measurement
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE, timeout=30)
    assert 20_000_000 < world.config.pair(PAIR_DRIVE).rate < 40_000_000
    assert real_sleep is not None and _time


def threading_sleep(core, seconds):
    """Make the fake ``apply`` take ``seconds`` before it returns."""
    import time

    original = core.apply

    def slow(*a, **k):
        result = original(*a, **k)
        time.sleep(seconds)
        return result

    U.apply = slow
    return original


def test_a_cancelled_sync_is_not_recorded_as_synced(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync)
    core.wait_for_cancel = True
    finished = collect(sync.syncFinished)
    core.started.clear()
    assert sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    sync.cancel()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    out = finished[0]
    assert out.cancelled and not out.ok and "What was copied stays" in out.message
    assert world.config.pair(PAIR_DRIVE).last_sync == ""


def test_a_sync_that_dies_is_reported_and_not_recorded(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world, first_done=False)
    core.preview_result = U.Preview([item("n.ARW", "present", "absent")], no_archive=True)
    core.apply_raises = U.UnisonError("fatal", "Unison stopped: disk full.")
    sync = world.sync
    preview_for(qapp, sync, force="a")
    finished = collect(sync.syncFinished)
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert not finished[0].ok and finished[0].message == "Unison stopped: disk full."
    assert not world.config.pair(PAIR_DRIVE).first_done  # the first-sync question comes up again


@pytest.mark.parametrize("notify", [True, False])
def test_forced_preview_cannot_follow_a_different_drive_at_the_same_path(qapp, tmp_path, worlds, core, notify):
    world = worlds(tmp_path, drive=True)
    sync = world.sync
    assert preview_for(qapp, sync, force=U.A)
    # Same label, directory and even stat information. Only the volume UUID changed.
    world.volumes[:] = [replace(world.volume, uuid="drive-uuid-2")]
    if notify:
        world.drives.refresh(sync=True)
        assert sync.preview is None
    sync.apply()  # the mount notification may still be pending
    idle(qapp, sync)
    assert not core.applied and not world.config.pair(PAIR_DRIVE).first_done
    assert sync.preview is None


def test_an_empty_comparison_is_not_recorded_after_a_silent_drive_swap(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    assert preview_for(qapp, world.sync)
    world.volumes[:] = [replace(world.volume, uuid="drive-uuid-2")]
    world.sync.apply()
    idle(qapp, world.sync)
    assert not world.config.pair(PAIR_DRIVE).last_summary and not core.applied


def test_other_computer_comparison_also_checks_a_removable_local_library(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    world.config.set_library(world.drive_lib, world.volumes)
    assert preview_for(qapp, world.sync, PAIR_REMOTE, force=U.B)
    world.volumes[:] = [replace(world.volume, uuid="drive-uuid-2")]
    world.drives.refresh(sync=True)
    assert world.sync.preview is None and not world.sync.apply()
    assert not core.applied


def test_reconnecting_the_drive_does_not_revive_a_discarded_comparison(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    assert preview_for(qapp, world.sync, force=U.B)
    world.unplug()
    world.plug()
    assert world.sync.preview is None and not world.sync.apply()
    assert not core.applied


@pytest.mark.parametrize("root", ["library", "drive_lib"])
def test_replaced_folder_invalidates_even_an_empty_comparison(qapp, tmp_path, worlds, core, root):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    assert preview_for(qapp, world.sync)
    folder = getattr(world, root)
    folder.rename(folder.with_name("Original"))
    folder.mkdir()
    assert not world.sync.apply()
    assert world.sync.preview is None and not world.config.pair(PAIR_DRIVE).last_summary
    assert not core.applied


def test_a_forced_first_sync_is_applied_even_when_nothing_differs_and_ends_with_first_done(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    core.preview_result = U.Preview([], no_archive=True)
    sync = world.sync
    data = preview_for(qapp, sync, force="a")
    assert data.nothing_to_do and data.force == "a"
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert core.applied and core.applied[0]["force"] == "a"  # Unison saves its archives only when it runs
    assert world.config.pair(PAIR_DRIVE).first_done


def test_forced_plan_makes_the_other_side_match(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    core.preview_result = U.Preview([item("only-b.jpg", "absent", "present"), item("only-a.jpg", "present", "absent")],
                                    no_archive=True)
    data = preview_for(qapp, world.sync, force="a")
    assert data.plan.count(U.TO_B, U.DELETED) == 1 and data.plan.count(U.TO_B, U.NEW) == 1
    assert not data.plan.of(U.TO_A)
    world.sync.discard_preview()
    data = preview_for(qapp, world.sync, force="b")
    assert data.plan.count(U.TO_A, U.DELETED) == 1 and data.plan.count(U.TO_A, U.NEW) == 1


def test_an_empty_later_sync_is_marked_without_running_unison(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    sync = world.sync
    preview_for(qapp, sync)
    finished = collect(sync.syncFinished)
    assert sync.apply()
    idle(qapp, sync)
    assert not core.applied
    assert finished[0].summary == "everything matched" and world.config.pair(PAIR_DRIVE).last_summary == "everything matched"


# ---------------------------------------------------------------------------------------------
# Holding folders
# ---------------------------------------------------------------------------------------------
OLD, NEW = "2026-01-01_100000", datetime.now().strftime("%Y-%m-%d_%H%M%S")


def test_a_sync_removes_what_was_held_long_enough_here_and_counts_the_rest(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    hold(world.library, OLD, "old/a.ARW", "xxxx")
    hold(world.library, NEW, "recent/b.ARW", "yy")
    hold(world.drive_lib, OLD, "old/c.ARW")
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync)
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert not (world.library / held.HELD_DIR / OLD).exists() and (world.library / held.HELD_DIR / NEW).exists()
    assert not (world.drive_lib / held.HELD_DIR / OLD).exists()
    assert sync.held_stats(S.LOCAL) == S.HeldStats(1, 2) and sync.held_stats(S.DRIVE) == S.HeldStats(0, 0)


def test_the_other_computers_held_numbers_are_read_after_a_sync_but_never_expired(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    ready_pair(world, PAIR_REMOTE)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync, PAIR_REMOTE)
    core.remote_held = (5, 99)
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE)
    assert sync.held_stats(S.REMOTE) == S.HeldStats(5, 99)


def test_maintenance_at_start_expires_the_library_and_a_plugged_in_drive(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    hold(world.library, OLD, "a.ARW")
    hold(world.drive_lib, OLD, "b.ARW")
    hold(world.library, NEW, "keep.ARW")
    world.sync.start_maintenance()
    idle(qapp, world.sync)
    assert not (world.library / held.HELD_DIR / OLD).exists() and not (world.drive_lib / held.HELD_DIR / OLD).exists()
    assert (world.library / held.HELD_DIR / NEW).exists()
    assert world.sync.held_stats(S.LOCAL).files == 1


def test_maintenance_leaves_an_unplugged_drive_alone(qapp, tmp_path, worlds, core, monkeypatch):
    world = worlds(tmp_path, drive=True, plugged=False)
    hold(world.drive_lib, OLD, "b.ARW")  # it is there on disk, but the drive is "away" for the app
    calls = []
    real_expire = held.expire
    monkeypatch.setattr(held, "expire", lambda root, days, now: calls.append(Path(root)) or real_expire(root, days, now))
    world.sync.start_maintenance()
    idle(qapp, world.sync)
    assert world.drive_lib not in calls and (world.drive_lib / held.HELD_DIR / OLD).exists()


def test_maintenance_never_runs_during_a_sync(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    hold(world.library, OLD, "a.ARW")
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync)
    core.wait_for_cancel = True
    core.started.clear()
    assert sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    sync.start_maintenance()
    sync.refresh_held()
    assert not sync.busy and (world.library / held.HELD_DIR / OLD).exists()
    sync.cancel()
    wait_until(qapp, lambda: sync.state == S.IDLE)


def test_hold_days_apply_at_the_next_check(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    recent = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d_%H%M%S")
    hold(world.library, recent, "a.ARW")
    world.sync.start_maintenance()
    idle(qapp, world.sync)
    assert (world.library / held.HELD_DIR / recent).exists()  # 30 days
    world.sync.set_hold_days(7)
    assert (world.library / held.HELD_DIR / recent).exists()  # changing the number removes nothing by itself
    world.sync.start_maintenance()
    idle(qapp, world.sync)
    assert not (world.library / held.HELD_DIR / recent).exists()


def load(qapp, sync, key):
    got = collect(sync.heldLoaded)
    assert sync.load_held(key)
    wait_until(qapp, lambda: got)
    idle(qapp, sync)
    return got[0]


def test_view_lists_the_batches_of_a_local_holding_folder(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    hold(world.library, NEW, "Trip/a.ARW", "12345")
    key, batches, error = load(qapp, world.sync, S.LOCAL)
    assert key == S.LOCAL and not error and batches[0].name == NEW and batches[0].files[0].rel == "Trip/a.ARW"
    assert load(qapp, world.sync, S.DRIVE)[1] == []


def test_view_of_the_other_computer_is_read_only(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, remote=True)
    look(qapp, world.sync)
    core.remote_batches = [held.Batch(NEW, datetime.now(), (held.HeldFile("Trip/a.ARW", 5),))]
    key, batches, error = load(qapp, world.sync, S.REMOTE)
    assert key == S.REMOTE and batches[0].count == 1
    assert not world.sync.can_modify_held(S.REMOTE)
    assert not world.sync.restore_held(S.REMOTE, NEW, ["Trip/a.ARW"])
    assert not world.sync.empty_held(S.REMOTE)


def test_restore_puts_files_back_reports_clashes_and_says_what_changed(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    hold(world.library, NEW, "Trip/a.ARW", "from-the-hold")
    hold(world.library, NEW, "Trip/b.ARW", "held-b")
    put(world.library, "Trip/b.ARW", "there-now")
    restored, changed = collect(world.sync.heldRestored), collect(world.sync.pathsChanged)
    assert world.sync.restore_held(S.LOCAL, NEW, ["Trip/a.ARW", "Trip/b.ARW"])
    wait_until(qapp, lambda: restored)
    key, result = restored[0]
    assert key == S.LOCAL and result.restored == ["Trip/a.ARW"] and result.clashes == ["Trip/b.ARW"]
    assert (world.library / "Trip/a.ARW").read_text() == "from-the-hold"
    assert (world.library / "Trip/b.ARW").read_text() == "there-now"  # never over a file that is there now
    assert changed == [[str(world.library / "Trip/a.ARW")]]
    idle(qapp, world.sync)
    assert world.sync.held_stats(S.LOCAL).files == 1  # recounted


def test_restore_of_a_missing_file_is_a_message_not_a_crash(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    hold(world.library, NEW, "Trip/a.ARW")
    done = collect(world.sync.taskFinished)
    assert world.sync.restore_held(S.LOCAL, NEW, ["Trip/nope.ARW"])
    wait_until(qapp, lambda: done)
    assert done[0][:2] == ("restore", False)


def test_empty_now_removes_everything_held_here_for_good(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    hold(world.library, NEW, "a.ARW", "12345")
    hold(world.library, OLD, "b.ARW", "123")
    hold(world.drive_lib, NEW, "c.ARW")
    put(world.library, "keep.ARW")
    emptied = collect(world.sync.heldEmptied)
    assert world.sync.empty_held(S.LOCAL)
    wait_until(qapp, lambda: emptied)
    assert emptied[0] == (S.LOCAL, 2, 8)
    assert not list((world.library / held.HELD_DIR).glob("*")) and (world.library / "keep.ARW").exists()
    assert (world.drive_lib / held.HELD_DIR / NEW / "c.ARW").exists()  # the drive's own folder is untouched
    assert world.sync.held_stats(S.LOCAL) == S.HeldStats(0, 0)


def test_the_drives_holding_folder_can_be_emptied_only_while_it_is_plugged_in(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    hold(world.drive_lib, NEW, "c.ARW")
    assert world.sync.can_modify_held(S.DRIVE)
    world.unplug()
    assert not world.sync.can_modify_held(S.DRIVE) and not world.sync.empty_held(S.DRIVE)
    assert (world.drive_lib / held.HELD_DIR / NEW / "c.ARW").exists()


def test_held_folders_cannot_be_changed_during_a_sync(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    preview_for(qapp, world.sync)
    assert not world.sync.can_modify_held(S.LOCAL) or world.sync.state == S.IDLE
    core.wait_for_cancel = True
    core.started.clear()
    world.sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    assert not world.sync.can_modify_held(S.LOCAL) and not world.sync.empty_held(S.LOCAL)
    world.sync.cancel()
    wait_until(qapp, lambda: world.sync.state == S.IDLE)


# ---------------------------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------------------------
def test_shutdown_cancels_a_running_sync_and_waits(qapp, tmp_path, core):
    world = World(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("n.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync)
    core.wait_for_cancel = True
    core.started.clear()
    assert sync.apply()
    wait_until(qapp, lambda: core.started.is_set())
    assert sync.running
    sync.shutdown()
    assert sync._run_thread is None or not sync._run_thread.is_alive()
    assert not sync.apply() and not sync.start_preview(PAIR_DRIVE)


# ---------------------------------------------------------------------------------------------
# The real Unison, on folders in tmp_path (a drive pair: nothing leaves the machine)
# ---------------------------------------------------------------------------------------------
@real_unison
def test_real_unison_first_sync_then_a_later_sync_through_the_manager(qapp, tmp_path, worlds):
    world = worlds(tmp_path, drive=True)
    sync = world.sync
    put(world.library, "Trip/a.ARW", "from-here")
    put(world.library, "Trip/.fotothiki/a.ARW.json", "{}")
    put(world.drive_lib, "Trip/a.ARW", "different-there")
    put(world.drive_lib, "extra-on-drive.txt", "x")
    # the first sync asks which side is right
    asked = collect(sync.firstChoiceNeeded)
    sync.start_preview(PAIR_DRIVE)
    assert asked == [PAIR_DRIVE]
    data = preview_for(qapp, sync, force="a")
    assert data.plan.count(U.TO_B, U.DELETED) == 1 and data.plan.count(U.TO_B, U.CHANGED) == 1
    assert (world.drive_lib / "extra-on-drive.txt").exists()  # the preview changed nothing
    finished = collect(sync.syncFinished)
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE, timeout=60)
    assert finished[0].ok, finished[0].message
    assert (world.drive_lib / "Trip/a.ARW").read_text() == "from-here"
    assert not (world.drive_lib / "extra-on-drive.txt").exists()
    assert world.config.pair(PAIR_DRIVE).first_done
    # what the drive lost is in its own holding folder, and the page's numbers say so
    held_files = [p for p in (world.drive_lib / held.HELD_DIR).rglob("*") if p.is_file()]
    assert sorted(p.name for p in held_files) == ["a.ARW", "extra-on-drive.txt"]
    assert sync.held_stats(S.DRIVE).files == 2
    # a later sync carries a change both ways without asking
    put(world.drive_lib, "Trip/new-on-drive.ARW", "d")
    put(world.library, "Trip/new-here.ARW", "h")
    data = preview_for(qapp, sync)
    assert data.plan.count(U.TO_A, U.NEW) == 1 and data.plan.count(U.TO_B, U.NEW) == 1 and not data.conflicts
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE, timeout=60)
    assert (world.library / "Trip/new-on-drive.ARW").exists() and (world.drive_lib / "Trip/new-here.ARW").exists()
    # nothing left to do: "everything matched" without running anything
    data = preview_for(qapp, sync)
    assert data.nothing_to_do
    assert sync.apply()
    idle(qapp, sync)
    assert world.config.pair(PAIR_DRIVE).last_summary == "everything matched"


@real_unison
def test_real_unison_forced_first_sync_with_nothing_to_do_saves_unisons_state(qapp, tmp_path, worlds):
    world = worlds(tmp_path, drive=True)
    sync = world.sync
    put(world.library, "a.ARW", "same")
    shutil.copy2(world.library / "a.ARW", world.drive_lib / "a.ARW")
    data = preview_for(qapp, sync, force="a")
    assert data.nothing_to_do
    assert sync.apply()
    wait_until(qapp, lambda: sync.state == S.IDLE, timeout=60)
    assert world.config.pair(PAIR_DRIVE).first_done
    sync.start_preview(PAIR_DRIVE)  # now it has an archive: it does not ask again
    wait_until(qapp, lambda: sync.state == S.PREVIEW)
    assert sync.preview.nothing_to_do and not sync.preview.plan.no_archive


@real_unison
def test_real_unison_state_never_goes_to_the_home_folder(qapp, tmp_path, worlds):
    world = worlds(tmp_path, drive=True)
    put(world.library, "a.ARW", "x")
    preview_for(qapp, world.sync, force="a")
    assert world.sync.apply()
    wait_until(qapp, lambda: world.sync.state == S.IDLE, timeout=60)
    state = Path(os.environ["FOTOTHIKI_SYNC_STATE"])
    assert state.is_dir() and str(state).startswith(str(tmp_path))


def test_set_remote_needs_a_folder_when_none_is_saved(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path)
    done = collect(world.sync.remoteSetupFinished)
    assert world.config.remote.path == ""
    world.sync.set_remote("mac.local", "alex", "  ", "", "")
    wait_until(qapp, lambda: done)
    assert done[0] == (False, "Enter the folder that holds the photos on that computer.")
    assert world.config.remote.path == "" and not world.config.remote.configured


# ---------------------------------------------------------------------------------------------
# A library that storage sync keeps only in part (design section 14; #43)
# ---------------------------------------------------------------------------------------------
def test_a_library_kept_only_in_part_blocks_the_sync_also_when_nested(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    sync = world.sync
    assert sync.blocker(PAIR_DRIVE) == ""
    for partial in (world.library, world.library / "2024", world.library.parent):
        sync.partly_kept_library = lambda p=partial: p
        assert "keeps only part" in sync.blocker(PAIR_DRIVE) and "keeps only part" in sync.blocker(PAIR_REMOTE)
    sync.partly_kept_library = lambda: world.drive_lib  # the drive's library is the one kept in part
    assert "keeps only part" in sync.blocker(PAIR_DRIVE)
    sync.partly_kept_library = lambda: tmp_path / "elsewhere"
    assert sync.blocker(PAIR_DRIVE) == ""
    sync.partly_kept_library = lambda: (_ for _ in ()).throw(OSError("cannot tell"))
    assert "keeps only part" in sync.blocker(PAIR_DRIVE)  # cannot tell: it does not run


def test_apply_is_refused_when_the_library_became_partial_after_the_comparison(qapp, tmp_path, worlds, core):
    world = worlds(tmp_path, drive=True)
    ready_pair(world)
    core.preview_result = U.Preview([item("x.ARW", "new", "absent")])
    sync = world.sync
    preview_for(qapp, sync)
    sync.partly_kept_library = lambda: world.library
    assert not sync.apply() and not core.applied
