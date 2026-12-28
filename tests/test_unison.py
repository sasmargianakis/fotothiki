import sys
import os
import shlex
import subprocess
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from fake_exe import fake_program
from link_support import link_dir
from fotothiki.core import held, restic, sshsetup, unison as U
from fotothiki.core.unison import Pair, Side, UnisonError

WINDOWS = sys.platform == "win32"
needs_sh = pytest.mark.skipif(WINDOWS, reason="this test plays the other computer with a local sh, which Windows has not")

BINARY = U.find_unison()
real = pytest.mark.skipif(BINARY is None, reason="unison is not installed")


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    """Unison's folder for the test: never the real ~/.fotothiki-sync or ~/.unison."""
    monkeypatch.setenv("FOTOTHIKI_SYNC_STATE", str(tmp_path / "state dir"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()


# ---------------------------------------------------------------------------
# Version and discovery
# ---------------------------------------------------------------------------
def test_parse_version():
    assert U.parse_version("unison version 2.53.7 (ocaml 5.2.0)") == (2, 53, 7)
    assert U.parse_version("unison version 2.54.0") == (2, 54, 0)
    assert U.parse_version("Unison version 2.48.15\n") == (2, 48, 15)
    assert U.parse_version("unison version 2.52") == (2, 52, 0)
    with pytest.raises(UnisonError) as err:
        U.parse_version("command not found")
    assert err.value.code == "fatal"


def test_compatible():
    assert U.MIN_VERSION == (2, 52, 0)
    assert U.compatible((2, 53, 7), (2, 54, 0))
    assert U.compatible((2, 52, 0), (2, 52, 0))
    assert not U.compatible((2, 48, 15), (2, 53, 7))
    assert not U.compatible((2, 53, 7), (2, 51, 5))


def fake_unison(tmp_path, output="", code=0, version="unison version 2.53.7 (ocaml 5.2.0)", extra="", name="unison",
                py_extra=""):
    """A stand-in for Unison that prints ``output``. ``extra`` is shell code run first; ``py_extra`` is the same
    promise in Python, for Windows (which has no sh): the real Unison's own arguments are ``-ui text <profile>``."""
    out = tmp_path / f"{name}.out"
    out.write_bytes(output.encode())
    sh = f"""#!/bin/sh
case "$1" in -version) echo {shlex.quote(version)}; exit 0;; esac
{extra}
cat {shlex.quote(str(out))}
exit {code}
"""
    py = f"""import os, signal, sys, time
if sys.argv[1:2] == ['-version']:
    print({version!r})
    sys.exit(0)
{py_extra}
sys.stdout.buffer.write(open({str(out)!r}, 'rb').read())
sys.stdout.flush()
sys.exit({code})
"""
    return fake_program(tmp_path / name, sh=sh, py=py)


def test_find_unison_honours_env(tmp_path, monkeypatch):
    fake = fake_unison(tmp_path)
    monkeypatch.setenv("FOTOTHIKI_UNISON", str(fake))
    assert U.find_unison() == fake
    monkeypatch.setenv("FOTOTHIKI_UNISON", str(tmp_path / "missing"))
    assert U.find_unison() != tmp_path / "missing"


def test_find_unison_not_found(monkeypatch):
    monkeypatch.delenv("FOTOTHIKI_UNISON", raising=False)
    monkeypatch.setattr(U.shutil, "which", lambda name: None)
    monkeypatch.setattr(U, "_usable", lambda p: False)
    assert U.find_unison() is None
    with pytest.raises(UnisonError) as err:
        U.local_unison()
    assert err.value.code == "missing"


def test_local_unison_too_old(tmp_path):
    old = fake_unison(tmp_path, version="unison version 2.48.15")
    with pytest.raises(UnisonError) as err:
        U.local_unison(old)
    assert err.value.code == "too_old" and "2.48.15" in err.value.message
    good = fake_unison(tmp_path, name="u2")
    assert U.local_unison(good) == (good, (2, 53, 7))


def test_state_dir_is_ours_and_not_unisons_default(tmp_path, monkeypatch):
    assert U.state_dir() == tmp_path / "state dir"
    monkeypatch.delenv("FOTOTHIKI_SYNC_STATE")
    if WINDOWS:  # next to the app's settings, not in the profile root
        monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
        assert U.state_dir() == tmp_path / "roaming" / "Fotothiki" / "sync" / "unison"
    else:
        assert U.state_dir() == tmp_path / "home" / ".fotothiki-sync" / "unison"


def test_keep_awake_command_reason(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(restic, "_WINDOWS", False, raising=False)  # Windows asks the system itself, no helper program
    monkeypatch.setattr(restic.shutil, "which", lambda name: f"/usr/bin/{name}")
    argv = restic.keep_awake_command(7, "A sync is running")
    assert "--why=A sync is running" in argv and "--pid=7" in argv
    assert "--why=A backup is running" in restic.keep_awake_command(7)  # the default is unchanged


# ---------------------------------------------------------------------------
# Sides, roots and the profile
# ---------------------------------------------------------------------------
def local_pair(tmp_path, fat=False, a_name="pc lib", b_name="drive lib"):
    a, b = tmp_path / a_name, tmp_path / b_name
    a.mkdir(exist_ok=True)
    b.mkdir(exist_ok=True)
    return Pair(Side("This computer", a, "studio-pc"), Side("2TBnvme", b, "drive"), fat=fat)


def ssh_target(tmp_path):
    ssh = tmp_path / "App Support" / "ssh"
    ssh.mkdir(parents=True, exist_ok=True)
    return sshsetup.SshTarget("mac.example.test", "alex", 2222, ssh / "id_ed25519", ssh / "known_hosts")


def remote_side(tmp_path, path="/Users/alex/Pictures/Photo Library", **kw):
    return Side("MacBook Pro", Path(path), "alex-laptop", ssh_target(tmp_path), "/opt/homebrew/bin/unison",
                "/Users/alex", **kw)


def test_remote_root_is_an_ssh_url_with_a_double_slash(tmp_path):
    side = remote_side(tmp_path)
    assert side.remote
    assert side.root == "ssh://alex@mac.example.test//Users/alex/Pictures/Photo Library"
    assert side.held_dir == "/Users/alex/Pictures/Photo Library/.fotothiki-held"
    assert side.incoming.endswith("/.fotothiki-held/incoming")
    assert side.state == "/Users/alex/.fotothiki-sync/unison"
    assert replace_home(side).state == "$HOME/.fotothiki-sync/unison"
    local = Side("This computer", tmp_path / "x y", "pc")
    assert not local.remote and local.root == str(tmp_path / "x y")


def test_the_other_computers_folder_is_always_a_posix_path(tmp_path):
    """On Windows a plain ``Path("/Users/alex/Pictures")`` would turn into backslashes."""
    for given in (Path("/Users/alex/Pictures/Photo Library"), PurePosixPath("/Users/alex/Pictures/Photo Library"),
                  PureWindowsPath("/Users/alex/Pictures/Photo Library")):
        side = Side("MacBook Pro", given, "alex-laptop", ssh_target(tmp_path), "/opt/homebrew/bin/unison", "/Users/alex")
        assert isinstance(side.path, PurePosixPath) and str(side.path) == "/Users/alex/Pictures/Photo Library"
        assert side.root == "ssh://alex@mac.example.test//Users/alex/Pictures/Photo Library"
        assert "\\" not in side.held_dir and "\\" not in side.incoming


def replace_home(side):
    from dataclasses import replace

    return replace(side, home="")


def test_profile_for_a_remote_side(tmp_path):
    pair = Pair(Side("This computer", tmp_path / "lib", "studio-pc"), remote_side(tmp_path))
    text = U.build_profile(pair, preview=True)
    lines = text.splitlines()
    assert lines[1] == f"root = {tmp_path / 'lib'}"
    assert lines[2] == "root = ssh://alex@mac.example.test//Users/alex/Pictures/Photo Library"
    for name in (".DS_Store", "._*", ".fotothiki-held", ".Trash*", ".Trashes", "$RECYCLE.BIN", "System Volume Information",
                 "*.sync-conflict*", "*.fotothiki-part", ".fseventsd", ".Spotlight-V100", ".TemporaryItems"):
        assert f"ignore = Name {name}" in lines
    for pref in ("times = true", "perms = 0", "dontchmod = true", "links = false", "batch = true", "backup = Name *",
                 "backuploc = central", "maxbackups = 1", "backupprefix =", "backupsuffix = .$VERSION.lrheld"):
        assert pref in lines
    assert "fat = true" not in lines and not any(ln.startswith("ui") for ln in lines)  # ui is command-line only
    # nothing may change in a preview, on either root
    for root in (pair.root("a"), pair.root("b")):
        assert [f"nocreation = {root}", f"nodeletion = {root}", f"noupdate = {root}"] == [
            ln for ln in lines if ln.endswith(f"= {root}") and ln.startswith("no")
        ]
    assert not any(ln.startswith(("force", "forcepartial")) for ln in lines)
    # ssh: Unison splits at spaces and understands only backslash, so spaces are escaped; the port is an ssh option
    sshargs = next(ln for ln in lines if ln.startswith("sshargs = "))
    key, known = (sshsetup._ssh_path(f) for f in (pair.b.ssh.key_file, pair.b.ssh.known_hosts))
    assert "-i " + key.replace(" ", "\\ ") in sshargs
    assert "-p 2222" in sshargs and "BatchMode=yes" in sshargs
    assert 'UserKnownHostsFile="' + known.replace(" ", "\\ ") + '"' in sshargs
    if WINDOWS:  # ssh reads a backslash inside the quotes as an escape: forward slashes only
        assert "\\\\" not in sshargs.replace("\\ ", "")
    servercmd = next(ln for ln in lines if ln.startswith("servercmd = "))
    assert servercmd == (
        "servercmd = UNISONBACKUPDIR='/Users/alex/Pictures/Photo\\ Library/.fotothiki-held/incoming' "
        "UNISON=/Users/alex/.fotothiki-sync/unison UNISONLOCALHOSTNAME=alex-laptop /opt/homebrew/bin/unison"
    )
    assert U.build_profile(pair, preview=False).count("nocreation") == 0
    # ssh is started through remote-ssh.sh, which keeps ssh's messages out of Unison's output
    script = tmp_path / "remote-ssh.sh"
    assert f"sshcmd = {script}" in U.build_profile(pair, preview=True, ssh_script=script).splitlines()


@needs_sh
def test_remote_ssh_script_keeps_ssh_messages_out_of_the_output(tmp_path):
    """ssh makes its stderr non-blocking; shared with Unison's stdout that made Unison die with Sys_blocked_io once
    the pipe was full. The script gives ssh a file for stderr and leaves stdout (Unison's protocol) alone."""
    script = U._ensure_remote_ssh(tmp_path)
    assert os.access(script, os.X_OK)
    ssh = tmp_path / "ssh-like"
    ssh.write_text('#!/bin/sh\necho "protocol $*"\necho "Warning: a message" >&2\n')
    ssh.chmod(0o755)
    log = tmp_path / "run.ssh.log"
    env = {**os.environ, U.SSH_PROGRAM_VAR: str(ssh), U.SSH_LOG_VAR: str(log)}
    done = subprocess.run([str(script), "-l", "me", "host"], capture_output=True, text=True, env=env)
    assert done.stdout == "protocol -l me host\n" and done.stderr == ""
    assert log.read_text() == "Warning: a message\n"
    assert U._ensure_remote_ssh(tmp_path) == script


def test_profile_apply_options(tmp_path):
    pair = local_pair(tmp_path, fat=True)
    text = U.build_profile(pair, preview=False, force="b", choices={"Trip/a.ARW": "a", "[old]/b*.jpg": "b"},
                           auto_paths=["x/y.ARW"], local_program="/usr/bin/unison")
    lines = text.splitlines()
    assert "fat = true" in lines
    assert f"force = {pair.root('b')}" in lines
    assert f"forcepartial = Path Trip/a.ARW -> {pair.root('a')}" in lines
    assert f"forcepartial = Path \\[old\\]/b\\*.jpg -> {pair.root('b')}" in lines
    assert f"forcepartial = Path x/y.ARW -> {pair.root('a')}" in lines  # properties only: towards a
    assert not any(ln.startswith("no") and "=" in ln and ln.split("=")[0].strip() in ("nocreation", "noupdate") for ln in lines)
    # a drive on this computer is reached through the local-server script, with its own variables
    server = next(ln for ln in lines if ln.startswith("servercmd = "))
    if WINDOWS:  # a drive path starts with its letter; the variables come from the environment (local-server.cmd)
        assert pair.root("b") == f"ssh://fotothiki@localhost/{pair.b.path.as_posix()}"
        assert any(ln.startswith("sshcmd = ") and ln.endswith("local-server.cmd") for ln in lines)
        assert server == "servercmd = unison"  # the program comes from the environment (FOTOTHIKI_SERVER_PROGRAM)
    else:
        assert pair.root("b").startswith("ssh://fotothiki@localhost//")
        assert any(ln.startswith("sshcmd = ") and ln.endswith("local-server.sh") for ln in lines)
        assert "UNISONLOCALHOSTNAME=drive" in server and "drive\\ lib/.fotothiki-held/incoming" in server
    with pytest.raises(ValueError):
        U.plan(U.Preview([]), force="x")


def test_glob_escape():
    assert U.glob_escape("a b/[1]{x}*?\\.jpg") == "a b/\\[1\\]\\{x\\}\\*\\?\\\\.jpg"
    assert U.glob_escape("Αγία Γαλήνη/x.jpg") == "Αγία Γαλήνη/x.jpg"


@needs_sh
def test_local_server_script_runs_the_command_in_a_shell(tmp_path):
    script = U._ensure_local_server(tmp_path)
    assert os.access(script, os.X_OK)
    done = subprocess.run([str(script), "-l", "fotothiki", "localhost", "-e", "none", "A='x y'", "env"], capture_output=True,
                          text=True)
    assert "A=x y" in done.stdout.splitlines()
    assert U._ensure_local_server(tmp_path) == script  # rewritten only when it changed


def test_is_ignored():
    assert U.is_ignored(".DS_Store") and U.is_ignored("Trip/._x.jpg") and U.is_ignored(".fotothiki-held/a/b")
    assert U.is_ignored("a/$RECYCLE.BIN/x") and U.is_ignored("x.fotothiki-part") and U.is_ignored("a/.Trash-1000/b")
    assert not U.is_ignored("Trip/.fotothiki/a.ARW.json") and not U.is_ignored("Trip/a.ARW")


# ---------------------------------------------------------------------------
# Reading a preview (captured from Unison 2.53.7 and 2.54.0)
# ---------------------------------------------------------------------------
FIRST_SYNC = """Unison 2.53.7 (ocaml 5.2.0): Contacting server...
Looking for changes
Warning: No archive files were found for these roots, whose canonical names are:
\t/tmp/A
\t//mac//tmp/B
This can happen either
because this is the first time you have synchronized these roots,
Reconciling changes
file     <-?-> file       Trip/1.ARW
A            : file               modified on 2026-12-06 at 22:28:49  size 4         unknown permissions
B            : file               modified on 2026-12-06 at 22:28:49  size 4         unknown permissions
props    <-?-> props      Trip/s.ARW
A            : changed props      modified on 2026-12-06 at 22:28:49  size 5         unknown permissions
B            : changed props      modified on 2020-01-01 at  0:00:00  size 5         unknown permissions
         <=?=> dir        emptyb
A            : absent
B            : dir                modified on 2026-12-06 at 22:28:49  size 0         unknown permissions
dir      <=?=>            newdir
A            : dir                modified on 2026-12-06 at 22:28:49  size 6         unknown permissions
B            : absent
         <=?=> file       only b.txt
A            : absent
B            : file               modified on 2026-12-06 at 22:28:49  size 2         unknown permissions

0 items will be synced, 5 skipped
0 B to be synced from A to B
0 B to be synced from B to A
No updates to propagate
Synchronization complete at 22:28:49  (0 items transferred, 5 skipped, 0 failed)
  skipped: Trip/1.ARW (contents changed on both sides)
"""

LATER_SYNC = """Unison 2.53.7 (ocaml 5.2.0): Contacting server...
Looking for changes
\\ Αγία Γαλήνη/x.jpg          \rReconciling changes
changed  <-?-> changed    Trip/b.json
local        : changed file       modified on 2026-12-06 at 22:29:04  size 12        unknown permissions
Alex-... : changed file       modified on 2026-12-06 at 22:29:04  size 13        unknown permissions
new file <=?=>            gib.dat
local        : new file           modified on 2026-12-06 at 22:29:05  size 3000000000 unknown permissions
Alex-... : absent
         <=?=> new file   new on mac.ARW
local        : absent
Alex-... : new file           modified on 2026-12-06 at 22:29:04  size 2         unknown permissions
new dir  <=?=>            newd [1]
local        : new dir            modified on 2026-12-06 at 22:29:04  size 3000000   unknown permissions
Alex-... : absent
         <=?=> deleted    Αγία Γαλήνη/x.jpg
local        : unchanged file     modified on 2026-12-06 at 22:28:49  size 2         unknown permissions
Alex-... : deleted
deleted  <=?=>            gone.jpg
local        : deleted
Alex-... : unchanged file     modified on 2026-12-06 at 22:28:49  size 3         unknown permissions
         <=?=> changed    Trip/2.ARW
local        : unchanged file     modified on 2026-12-06 at 22:22:35  size 6         unknown permissions
Alex-... : changed file       modified on 2026-12-06 at 22:24:05  size 14        unknown permissions
changed  <-?-> deleted    keep or not.jpg
local        : changed file       modified on 2026-12-06 at 22:22:35  size 6         unknown permissions
Alex-... : deleted
         <=?=> props      Trip/p.ARW
local        : unchanged file     modified on 2026-12-06 at 22:22:35  size 6         unknown permissions
Alex-... : changed props      modified on 2026-12-06 at 22:24:05  size 6         unknown permissions

7 items will be synced, 1 skipped
"""


def test_parse_first_sync_preview():
    pv = U.parse_preview(FIRST_SYNC)
    assert pv.no_archive
    assert [i.path for i in pv.items] == ["Trip/1.ARW", "Trip/s.ARW", "emptyb", "newdir", "only b.txt"]
    one, props, emptyb, newdir, only_b = pv.items
    assert one.conflict and one.a.status == "present" and one.b.status == "present" and one.conflict_kind == "different"
    assert one.a.size == 4 and one.a.mtime == datetime(2026, 12, 6, 22, 28, 49) and not one.is_dir
    assert props.conflict and props.props_only and props.a.status == "props"
    assert props.b.mtime == datetime(2020, 1, 1, 0, 0, 0)
    assert emptyb.is_dir and not emptyb.conflict and emptyb.a.status == "absent" and emptyb.b.status == "present"
    assert newdir.is_dir and newdir.a.size == 6 and newdir.b.status == "absent"
    assert only_b.path == "only b.txt" and only_b.b.size == 2 and only_b.a.mtime is None


def test_parse_later_sync_preview():
    pv = U.parse_preview(LATER_SYNC)
    assert not pv.no_archive
    got = {i.path: i for i in pv.items}
    assert list(got) == ["Trip/b.json", "gib.dat", "new on mac.ARW", "newd [1]", "Αγία Γαλήνη/x.jpg", "gone.jpg",
                         "Trip/2.ARW", "keep or not.jpg", "Trip/p.ARW"]
    assert got["Trip/b.json"].conflict and got["Trip/b.json"].conflict_kind == "both_changed"
    assert got["gib.dat"].a.status == "new" and got["gib.dat"].a.size == 3_000_000_000
    assert got["new on mac.ARW"].a.status == "absent" and got["new on mac.ARW"].b.status == "new"
    assert got["newd [1]"].is_dir and got["newd [1]"].a.size == 3_000_000 and got["newd [1]"].a.kind == "dir"
    assert got["Αγία Γαλήνη/x.jpg"].b.status == "deleted" and got["Αγία Γαλήνη/x.jpg"].a.status == "unchanged"
    assert got["gone.jpg"].a.status == "deleted" and got["gone.jpg"].b.status == "unchanged"
    assert got["Trip/2.ARW"].b.status == "changed" and got["Trip/2.ARW"].a.status == "unchanged"
    assert got["keep or not.jpg"].conflict and got["keep or not.jpg"].conflict_kind == "edit_vs_delete"
    assert got["Trip/p.ARW"].b.status == "props" and got["Trip/p.ARW"].props_only and not got["Trip/p.ARW"].conflict


def test_parse_ignores_noise_and_tolerates_junk():
    assert U.parse_preview("").items == []
    assert U.parse_preview("Nothing to do: replicas have not changed since last sync.\n").items == []
    text = "garbage\r\n" + LATER_SYNC.replace("\n", "\r\n")
    assert len(U.parse_preview(text).items) == 9
    # a skipped-list line must never be taken for an item
    assert U.parse_preview("  skipped: <=?=> x (y)\nA : absent\nB : absent\n").items == []


def test_parse_a_path_that_ends_in_text_like_an_arrow_and_trailing_spaces():
    text = "new file ---->            odd <-?-> name.jpg  \nA : new file           modified on 2026-12-06 at 22:29:04  size 1\nB : absent\n"
    assert [i.path for i in U.parse_preview(text).items] == ["odd <-?-> name.jpg"]


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
def test_plan_without_force():
    pv = U.parse_preview(LATER_SYNC)
    plan = U.plan(pv)
    by = {i.path: i for i in plan.items}
    assert (by["gib.dat"].direction, by["gib.dat"].action, by["gib.dat"].size) == ("to_b", "new", 3_000_000_000)
    assert (by["new on mac.ARW"].direction, by["new on mac.ARW"].action, by["new on mac.ARW"].size) == ("to_a", "new", 2)
    assert (by["newd [1]"].direction, by["newd [1]"].action, by["newd [1]"].is_dir) == ("to_b", "new", True)
    # deleted on the other computer: it goes from this computer too; the size is what gets held
    assert (by["Αγία Γαλήνη/x.jpg"].direction, by["Αγία Γαλήνη/x.jpg"].action, by["Αγία Γαλήνη/x.jpg"].size) == ("to_a", "deleted", 2)
    assert (by["gone.jpg"].direction, by["gone.jpg"].action, by["gone.jpg"].size) == ("to_b", "deleted", 3)
    assert (by["Trip/2.ARW"].direction, by["Trip/2.ARW"].action, by["Trip/2.ARW"].size) == ("to_a", "changed", 14)
    assert (by["Trip/p.ARW"].direction, by["Trip/p.ARW"].action, by["Trip/p.ARW"].size) == ("to_a", "props", 0)
    assert [c.path for c in plan.conflicts] == ["Trip/b.json", "keep or not.jpg"]
    assert plan.count("to_a", "new") == 1 and plan.count("to_b", "new") == 2 and plan.count("to_a", "deleted") == 1
    assert plan.size("to_b", "new") == 3_003_000_000
    assert plan.bytes_to_copy("to_b") == 3_003_000_000 and plan.bytes_to_copy("to_a") == 2 + 14
    assert plan.bytes_to_copy() == 3_003_000_000 + 16
    assert plan.has_work and not plan.is_empty and plan.auto_paths == []
    assert [i.path for i in plan.unexpanded] == ["newd [1]"]


def test_plan_properties_only_on_both_sides_settles_itself():
    plan = U.plan(U.parse_preview(FIRST_SYNC))
    props = next(i for i in plan.items if i.path == "Trip/s.ARW")
    assert props.direction == "auto" and props.action == "props" and props.size == 0
    assert plan.auto_paths == ["Trip/s.ARW"]
    assert [c.path for c in plan.conflicts] == ["Trip/1.ARW"]
    assert {i.path: (i.direction, i.action) for i in plan.items if i.direction != "conflict"} == {
        "Trip/s.ARW": ("auto", "props"), "emptyb": ("to_a", "new"), "newdir": ("to_b", "new"), "only b.txt": ("to_a", "new"),
    }


def test_plan_with_force_a_makes_b_match():
    plan = U.plan(U.parse_preview(FIRST_SYNC), force="a")
    got = {i.path: (i.direction, i.action) for i in plan.items}
    assert got == {
        "Trip/1.ARW": ("to_b", "changed"),  # both there, different: b's version is held
        "Trip/s.ARW": ("to_b", "props"),
        "emptyb": ("to_b", "deleted"),  # only on b: removed there (held)
        "newdir": ("to_b", "new"),
        "only b.txt": ("to_b", "deleted"),
    }
    assert plan.conflicts == [] and plan.force == "a" and plan.no_archive


def test_plan_with_force_b_makes_a_match():
    plan = U.plan(U.parse_preview(FIRST_SYNC), force="b")
    got = {i.path: (i.direction, i.action) for i in plan.items}
    assert got == {
        "Trip/1.ARW": ("to_a", "changed"),
        "Trip/s.ARW": ("to_a", "props"),
        "emptyb": ("to_a", "new"),
        "newdir": ("to_a", "deleted"),
        "only b.txt": ("to_a", "new"),
    }
    assert plan.size("to_a", "deleted") == 6  # a's folder, held
    assert plan.size("to_a", "new") == 0 + 2


def test_plan_force_overrides_conflicts_and_changes_on_the_losing_side():
    pv = U.parse_preview(LATER_SYNC)
    plan = U.plan(pv, force="a")
    by = {i.path: (i.direction, i.action) for i in plan.items}
    assert by["Trip/b.json"] == ("to_b", "changed") and by["keep or not.jpg"] == ("to_b", "new")
    assert by["new on mac.ARW"] == ("to_b", "deleted")  # new only on b: removed there
    assert by["gone.jpg"] == ("to_b", "deleted") and by["Trip/2.ARW"] == ("to_b", "changed")
    assert by["Αγία Γαλήνη/x.jpg"] == ("to_b", "new")  # a still has it; b deleted it: a's version wins back


def test_expand_plan_counts_files_in_folders_local(tmp_path):
    pair = local_pair(tmp_path)
    (pair.a.path / "newd [1]" / "sub").mkdir(parents=True)
    (pair.a.path / "newd [1]" / "a.ARW").write_text("12345")
    (pair.a.path / "newd [1]" / "sub" / "b b.ARW").write_text("123")
    (pair.a.path / "newd [1]" / ".DS_Store").write_text("junk")
    (pair.a.path / "newd [1]" / "sub" / ".fotothiki").mkdir()
    (pair.a.path / "newd [1]" / "sub" / ".fotothiki" / "b b.ARW.json").write_text("{}")
    link_dir(pair.a.path / "newd [1]" / "link", pair.a.path)  # a link is never followed (a junction on Windows)
    (pair.b.path / "gone").mkdir()
    (pair.b.path / "gone" / "x.jpg").write_text("1")
    pv = U.Preview([
        U.Item("newd [1]", U.SideState("new", 8, None, "dir"), U.SideState("absent"), False),
        U.Item("gone", U.SideState("deleted"), U.SideState("unchanged", 1, None, "dir"), False),
        U.Item("single.jpg", U.SideState("new", 4, None, "file"), U.SideState("absent"), False),
    ])
    plan = U.expand_plan(U.plan(pv), pair)
    new, gone, single = plan.items
    assert new.files == (("newd [1]/a.ARW", 5), ("newd [1]/sub/.fotothiki/b b.ARW.json", 2), ("newd [1]/sub/b b.ARW", 3))
    assert new.file_count == 3 and plan.count("to_b", "new") == 4 and plan.unexpanded == []
    assert gone.files == (("gone/x.jpg", 1),) and gone.direction == "to_b" and gone.action == "deleted"
    assert single.files == (("single.jpg", 4),)


@needs_sh
def test_list_files_remote_through_a_local_shell(tmp_path):
    root = tmp_path / "my lib"
    (root / "Νέο Άλμπουμ" / "sub").mkdir(parents=True)
    (root / "Νέο Άλμπουμ" / "a b.jpg").write_text("12345")
    (root / "Νέο Άλμπουμ" / "sub" / "c.jpg").write_text("12")
    (root / "Νέο Άλμπουμ" / "._junk").write_text("x")
    (root / "other").mkdir()
    (root / "other" / "total").write_text("123")  # a file called "total" is not wc's summary line
    side = remote_side(tmp_path, path=str(root))

    def run(script):
        return subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True).stdout

    nfd = unicodedata.normalize("NFD", "Νέο Άλμπουμ")  # as a Mac would have spelled it
    got = U.list_files(side, [nfd, "other", "missing"], run)
    # A Mac answers in the spelling it was asked with, Linux in the one on disk: compare without the spelling.
    def nfc(files):
        return [(unicodedata.normalize("NFC", p), size) for p, size in files]

    assert nfc(got[nfd]) == [("Νέο Άλμπουμ/a b.jpg", 5), ("Νέο Άλμπουμ/sub/c.jpg", 2)]
    assert got["other"] == [("other/total", 3)]
    assert got["missing"] == []
    # and the local walk finds a folder that Unison spelled the other way
    local = Side("This computer", root, "pc")
    assert nfc(U.list_files(local, [nfd], None)[nfd]) == [("Νέο Άλμπουμ/a b.jpg", 5), ("Νέο Άλμπουμ/sub/c.jpg", 2)]
    assert U.list_files(local, [], None) == {}


# ---------------------------------------------------------------------------
# Progress and the report of a run
# ---------------------------------------------------------------------------
def test_parse_size_units():
    assert U.parse_size("19", "") == 19
    assert U.parse_size("1.5", "K") == 1536
    assert U.parse_size("2.80", "G") == int(2.80 * 1024**3)
    assert U.parse_size("4.8", "M") == int(4.8 * 1024**2)


@pytest.mark.parametrize(
    "line, expected",
    [
        (" 84%  2/6  (19 B of 19 B)  --:-- ETA", (84.0, 2, 6, 19, 19, None, None)),
        ("  0%  0/5  (128 KiB of 2.80 GiB)  --:-- ETA", (0.0, 0, 5, 131072, int(2.80 * 1024**3), None, None)),
        (" 24%  0/5  (706 MiB of 2.80 GiB)  2.30 GiB/s    00:00:01 ETA",
         (24.0, 0, 5, 706 * 1024**2, int(2.80 * 1024**3), int(2.30 * 1024**3), 1)),
        ("100%  3/3  (4.8 MiB of 4.8 MiB)  01:02:03 ETA", (100.0, 3, 3, int(4.8 * 1024**2), int(4.8 * 1024**2), None, 3723)),
        (" 50%  1/2  (1.2 KiB of 2.4 KiB)  11 KiB/s  00:10 ETA", (50.0, 1, 2, 1228, 2457, 11 * 1024, 10)),
    ],
)
def test_parse_progress(line, expected):
    assert U.parse_progress(line) == expected


def test_parse_progress_rejects_other_lines():
    assert U.parse_progress("[BGN] Copying x from a to b") is None
    assert U.parse_progress("Synchronization complete at 22:24:06  (4 items transferred, 0 skipped, 0 failed)") is None


APPLY_OUTPUT = (
    "Unison 2.53.7 (ocaml 5.2.0): Contacting server...\n"
    "Looking for changes\n"
    "Reconciling changes\n"
    "new file ---->            kib.dat  \n"
    "A            : new file           modified on 2026-12-06 at 22:29:04  size 1500      unknown permissions\n"
    "B            : absent\n"
    "\n"
    "5 items will be synced, 1 skipped\n"
    "Propagating updates\n"
    "Starting...\r           \r[CONFLICT] Skipping Trip/b.json\n"
    "  contents changed on both sides\n"
    "[BGN] Copying gib.dat from {A} to {B}\n"
    "  0%  0/5  (128 KiB of 2.80 GiB)  --:-- ETA\r"
    " 24%  0/5  (706 MiB of 2.80 GiB)  2.30 GiB/s    00:00:01 ETA\r"
    "[END] Copying gib.dat\n"
    " 99%  1/5  (2.79 GiB of 2.80 GiB)  1.01 GiB/s    00:00:00 ETA\n"
    "[BGN] Updating file Trip/2 [x].ARW from {B} to {A}\n"
    "[END] Updating file Trip/2 [x].ARW\n"
    "[BGN] Copying properties for Trip/s.ARW from {A} to {B}\n"
    "[END] Copying properties for Trip/s.ARW\n"
    "[BGN] Copying new from the trip from {B} to {A}\n"
    "[END] Copying new from the trip\n"
    "[BGN] Deleting Αγία Γαλήνη/x.jpg from {A}\n"
    "[END] Deleting Αγία Γαλήνη/x.jpg\n"
    "[BGN] Deleting only b.txt from {B}\n"
    "[END] Deleting only b.txt\n"
    "100%  5/5  (2.80 GiB of 2.80 GiB)  00:00:00 ETA\n"
    "Saving synchronizer state\n"
    "Synchronization complete at 22:29:30  (6 items transferred, 1 skipped, 1 failed)\n"
    "  skipped: Trip/b.json (contents changed on both sides)\n"
    "  failed: bad (name) (Permission denied (os error))\n"
)


def test_apply_reads_a_run_with_a_fake_unison(tmp_path):
    pair = local_pair(tmp_path)
    shown = APPLY_OUTPUT.format(A=pair.a.path, B=f"//drive/{pair.b.path}")  # a server's root as Unison prints it
    fake = fake_unison(tmp_path, shown, code=2)
    events = []
    result = U.apply(pair, on_progress=events.append, binary=fake)
    assert result.transferred == 6 and result.finished and not result.cancelled and not result.ok
    assert result.skipped == [("Trip/b.json", "contents changed on both sides")]
    assert result.failed == [("bad (name)", "Permission denied (os error)")]
    assert result.copied_to_b == ["gib.dat"] and result.copied_to_a == ["Trip/2 [x].ARW", "new from the trip"]
    assert result.props_on_b == ["Trip/s.ARW"] and result.props_on_a == []
    assert result.deleted_on_a == ["Αγία Γαλήνη/x.jpg"] and result.deleted_on_b == ["only b.txt"]
    assert result.copied == 3 and result.deleted == 2
    first = events[0]
    assert (first.current_path, first.current_direction, first.current_action) == ("gib.dat", "to_b", "copy")
    mid = next(e for e in events if e.percent == 24.0)
    assert mid.done_bytes == 706 * 1024**2 and mid.total_bytes == int(2.80 * 1024**3) and mid.total_items == 5
    assert mid.eta_seconds == 1 and mid.bytes_per_second == int(2.30 * 1024**3) and mid.current_path == "gib.dat"
    assert any(e.current_action == "update" and e.current_direction == "to_a" for e in events)
    assert any(e.current_action == "delete" and e.current_direction == "to_a" for e in events)
    assert events[-1].percent == 100.0 and events[-1].done_items == 5 and events[-1].current_path == ""


def test_apply_with_nothing_to_do_is_a_clean_run(tmp_path):
    fake = fake_unison(tmp_path, "Unison 2.53.7: Contacting server...\nNothing to do: replicas have not changed since last sync.\n")
    result = U.apply(local_pair(tmp_path), binary=fake)
    assert result.finished and result.transferred == 0 and result.ok


def test_apply_writes_a_profile_and_environment(tmp_path):
    pair = local_pair(tmp_path)
    capture = tmp_path / "capture"
    extra = f'cp "$UNISON/$3.prf" {shlex.quote(str(capture))}.prf; env > {shlex.quote(str(capture))}.env; echo "$@" > {shlex.quote(str(capture))}.argv'
    py_extra = (f"import shutil\nc = {str(capture)!r}\nshutil.copy(os.path.join(os.environ['UNISON'], sys.argv[3] + '.prf'), c + '.prf')\n"
                "open(c + '.env', 'w', encoding='utf-8').write(''.join(f'{k}={v}\\n' for k, v in os.environ.items()))\n"
                "open(c + '.argv', 'w').write(' '.join(sys.argv[1:]) + '\\n')\n")
    fake = fake_unison(tmp_path, "Synchronization complete at 1:00:00  (0 items transferred, 0 skipped, 0 failed)\n", extra=extra,
                       py_extra=py_extra)
    U.apply(pair, force="a", choices={"x y.ARW": "b"}, auto_paths=["p.ARW"], binary=fake)
    profile = Path(str(capture) + ".prf").read_text().splitlines()
    assert f"force = {pair.root('a')}" in profile and f"forcepartial = Path x y.ARW -> {pair.root('b')}" in profile
    env = dict(line.split("=", 1) for line in Path(str(capture) + ".env").read_text().splitlines() if "=" in line)
    assert env["UNISON"] == str(tmp_path / "state dir")
    assert Path(env["UNISONBACKUPDIR"]) == pair.a.path / ".fotothiki-held" / "incoming"
    assert env["UNISONLOCALHOSTNAME"] == "studio-pc"
    if WINDOWS:  # what local-server.cmd gives the drive's own Unison, and the program it starts
        assert Path(env[U.SERVER_BACKUP_VAR]) == pair.b.path / ".fotothiki-held" / "incoming"
        assert env[U.SERVER_HOST_VAR] == "drive" and Path(env[U.SERVER_PROGRAM_VAR]) == fake
        assert (tmp_path / "state dir" / "local-server.cmd").is_file()
    assert Path(str(capture) + ".argv").read_text().split()[:2] == ["-ui", "text"]
    assert list((tmp_path / "state dir").glob("*.prf")) == []  # the profile is removed after the run
    assert (pair.a.path / ".fotothiki-held").is_dir() and (pair.b.path / ".fotothiki-held").is_dir()


def test_apply_seals_what_unison_held(tmp_path):
    pair = local_pair(tmp_path)
    extra = f'mkdir -p "$UNISONBACKUPDIR/Trip" && echo old > "$UNISONBACKUPDIR/Trip/a.ARW"'
    py_extra = ("d = os.path.join(os.environ['UNISONBACKUPDIR'], 'Trip')\nos.makedirs(d)\n"
                "open(os.path.join(d, 'a.ARW'), 'wb').write(b'old\\n')\n")
    fake = fake_unison(tmp_path, "Synchronization complete at 1:00:00  (1 item transferred, 0 skipped, 0 failed)\n", extra=extra,
                       py_extra=py_extra)
    result = U.apply(pair, binary=fake)
    assert result.held_a and result.held_b is None
    assert (pair.a.path / ".fotothiki-held" / result.held_a / "Trip" / "a.ARW").read_text() == "old\n"
    assert not (pair.a.path / ".fotothiki-held" / "incoming").exists()


def test_errors_from_a_dead_run(tmp_path):
    pair = local_pair(tmp_path)
    cases = [
        ("Fatal error: Lost connection with the server\n", "unreachable"),
        ("ssh: connect to host x port 22: Connection refused\nFatal error: Lost connection with the server\n", "unreachable"),
        ("sh: unison: command not found\nFatal error: Lost connection with the server\n", "missing"),
        ("Fatal error: Cannot find canonical name of /x: No such file or directory\n", "no_root"),
        ("Fatal error: something strange\n", "fatal"),
    ]
    for output, code in cases:
        fake = fake_unison(tmp_path, output, code=3)
        for call in (lambda: U.preview(pair, binary=fake), lambda: U.apply(pair, binary=fake)):
            with pytest.raises(UnisonError) as err:
                call()
            assert err.value.code == code, output
    with pytest.raises(UnisonError) as err:
        U.preview(pair, binary=fake_unison(tmp_path, "Fatal error: something strange\n", code=3))
    assert err.value.message == "something strange"


def test_missing_folder_is_reported_before_anything_runs(tmp_path):
    pair = local_pair(tmp_path)
    pair.b.path.rmdir()
    fake = fake_unison(tmp_path)
    for call in (lambda: U.preview(pair, binary=fake), lambda: U.apply(pair, binary=fake)):
        with pytest.raises(UnisonError) as err:
            call()
        assert err.value.code == "no_root" and "2TBnvme" in err.value.message
    assert not pair.b.path.exists()  # not even created


def test_binary_problems_are_reported(tmp_path):
    pair = local_pair(tmp_path)
    with pytest.raises(UnisonError) as err:
        U.preview(pair, binary=tmp_path / "no such unison")
    assert err.value.code == "missing"
    with pytest.raises(UnisonError) as err:
        U.apply(pair, binary=fake_unison(tmp_path, version="unison version 2.40.0"))
    assert err.value.code == "too_old"


def test_cancel_before_start_runs_nothing(tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UnisonError) as err:
        U.apply(local_pair(tmp_path), cancel=cancel, binary=fake_unison(tmp_path))
    assert err.value.code == "cancelled"


def test_cancel_sends_sigint_and_returns_a_result(tmp_path, interruptible_children):
    """On Windows the same promise with CTRL_BREAK: the program is asked to stop and gets to answer."""
    pair = local_pair(tmp_path)
    marker = tmp_path / "got-sigint"
    extra = f"trap 'echo got > {shlex.quote(str(marker))}; exit 3' INT\necho '[BGN] Copying a.ARW from x to y'\nsleep 20 & wait"
    py_extra = (f"def stop(*_):\n    open({str(marker)!r}, 'w').write('got')\n    sys.exit(3)\n"
                "signal.signal(signal.SIGBREAK, stop)\nprint('[BGN] Copying a.ARW from x to y', flush=True)\nfor _ in range(200):\n    time.sleep(0.1)\n")
    fake = fake_unison(tmp_path, "", extra=extra, py_extra=py_extra)
    cancel = threading.Event()
    threading.Timer(0.8, cancel.set).start()
    started = time.monotonic()
    result = U.apply(pair, cancel=cancel, binary=fake)
    assert result.cancelled and time.monotonic() - started < 10
    assert marker.exists()


def test_cancel_kills_a_unison_that_ignores_sigint(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "_CANCEL_GRACE", 0.5)
    pair = local_pair(tmp_path)
    fake = fake_unison(tmp_path, "", extra="trap '' INT\nsleep 30 & wait",
                       py_extra="signal.signal(signal.SIGBREAK, signal.SIG_IGN)\nfor _ in range(300):\n    time.sleep(0.1)\n")
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    started = time.monotonic()
    result = U.apply(pair, cancel=cancel, binary=fake)
    assert result.cancelled and time.monotonic() - started < 10


def test_preview_cancel_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "_CANCEL_GRACE", 0.5)
    fake = fake_unison(tmp_path, "", extra="trap 'exit 3' INT\nsleep 30 & wait",
                       py_extra="signal.signal(signal.SIGBREAK, lambda *_: sys.exit(3))\nfor _ in range(300):\n    time.sleep(0.1)\n")
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(UnisonError) as err:
        U.preview(local_pair(tmp_path), cancel=cancel, binary=fake)
    assert err.value.code == "cancelled"


def test_preview_reports_status_lines(tmp_path):
    fake = fake_unison(tmp_path, "Unison 2.53.7: Contacting server...\nLooking for changes\n- a/b.jpg\r\\ a/c.jpg\rReconciling changes\n")
    seen = []
    pv = U.preview(local_pair(tmp_path), on_status=seen.append, binary=fake)
    assert pv.items == [] and seen == ["Contacting the other side", "Looking for changes", "Looking at a/b.jpg",
                                       "Looking at a/c.jpg", "Reconciling changes"]


# ---------------------------------------------------------------------------
# The other computer: probe and runner
# ---------------------------------------------------------------------------
def local_shell(script: str) -> str:
    return subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True).stdout


@needs_sh
def test_remote_probe_through_a_local_shell(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Pictures" / "My Lib").mkdir(parents=True)
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    fake = fake_unison(bin_dir, version="unison version 2.54.0 (ocaml 5.3.0)")
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    info = U.remote_probe(ssh_target(tmp_path), "~/Pictures/My Lib", local_shell)
    assert info.path_exists and info.abs_path == str((home / "Pictures" / "My Lib").resolve())
    assert info.unison_path == str(fake) and info.version == (2, 54, 0) and info.home == str(home)
    assert info.host_name == info.host_name.lower() and info.host_name
    missing = U.remote_probe(ssh_target(tmp_path), "Pictures/Nope", local_shell)  # relative: from home
    assert not missing.path_exists and missing.abs_path == str(home / "Pictures" / "Nope")
    assert U.remote_probe(ssh_target(tmp_path), "/abs/nowhere", local_shell).abs_path == "/abs/nowhere"
    assert U.remote_probe(ssh_target(tmp_path), "~", local_shell).abs_path == str(home.resolve())


@needs_sh
def test_remote_probe_without_unison(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    script = U.probe_script("~/x")
    out = subprocess.run(["/bin/sh", "-s"], input=script, capture_output=True, text=True,
                         env={"PATH": "/nonexistent", "HOME": str(tmp_path / "home")}).stdout
    info = U.parse_probe(out)
    assert info.version is None or info.unison_path  # /usr/bin/unison may be found by the fixed list
    with pytest.raises(UnisonError):
        U.parse_probe("nonsense")


def test_check_remote_messages():
    ok = U.RemoteInfo("mac", "/x", "/opt/homebrew/bin/unison", (2, 54, 0), True)
    U.check_remote(ok, (2, 53, 7))
    with pytest.raises(UnisonError) as err:
        U.check_remote(U.RemoteInfo("mac", "/x", None, None, True), (2, 53, 7), "the MacBook")
    assert err.value.code == "missing" and "brew install unison" in err.value.message and "MacBook" in err.value.message
    with pytest.raises(UnisonError) as err:
        U.check_remote(U.RemoteInfo("mac", "/x", "/u", (2, 48, 15), True), (2, 53, 7), "the MacBook")
    assert err.value.code == "too_old" and "2.48.15" in err.value.message and "brew upgrade unison" in err.value.message


def fake_ssh(tmp_path, log: Path | None = None) -> Path:
    """Stands in for ssh: logs its arguments, skips the options, runs the command in a local shell."""
    script = tmp_path / "fake-ssh"
    script.write_text(
        "#!/bin/sh\n"
        + (f'printf "%s\\n" "$@" > {shlex.quote(str(log))}\n' if log else "")
        + 'while [ $# -gt 0 ] && [ "$1" != none ]; do shift; done\n'
        + 'if [ "$1" = none ]; then shift; fi\n'
        + 'while [ $# -gt 0 ]; do case "$1" in -i|-o|-p) shift; shift;; *) break;; esac; done\n'
        + 'exec /bin/sh -c "$*"\n'
    )
    script.chmod(0o755)
    return script


def test_remote_runner_feeds_the_script_on_stdin(tmp_path):
    log = tmp_path / "ssh.log"
    ssh = fake_program(
        tmp_path / "ssh-for-runner",
        sh=f'#!/bin/sh\nprintf "%s\\n" "$@" > {shlex.quote(str(log))}\nexec sh -s\n',
        py=("import sys\n"
            f"open({str(log)!r}, 'w').write(''.join(a + '\\n' for a in sys.argv[1:]))\n"
            "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"),  # no sh here: the script itself comes back
    )
    run = U.make_remote_runner(ssh_target(tmp_path), ssh_command=str(ssh))
    script = "echo hello; echo 'ünï'\n"
    # Windows: the script must reach the other computer's sh with plain "\n", never "\r\n" (sh reads \r as text)
    assert run(script) == (script if WINDOWS else "hello\nünï\n")
    argv = log.read_text().splitlines()
    assert argv[-3:] == ["alex@mac.example.test", "sh", "-s"]
    assert "-p" in argv and "2222" in argv and "BatchMode=yes" in argv
    assert any("App Support" in a for a in argv)
    assert (sshsetup._ssh_path(ssh_target(tmp_path).key_file) in argv)


@pytest.mark.parametrize(
    "stderr, code, needle",
    [
        ("ssh: connect to host x port 22: Connection timed out", "unreachable", "did not answer"),
        ("ssh: connect to host x port 22: Connection refused", "unreachable", "Remote Login"),
        ("ssh: Could not resolve hostname x", "unreachable", "cannot be found"),
        ("alex@x: Permission denied (publickey).", "unreachable", "key"),
        ("Host key verification failed.", "unreachable", "identity"),
    ],
)
def test_remote_runner_explains_ssh_failures(tmp_path, stderr, code, needle):
    ssh = fake_program(tmp_path / "bad-ssh", sh=f"#!/bin/sh\necho {shlex.quote(stderr)} >&2\nexit 255\n",
                       py=f"import sys\nsys.stderr.write({stderr + chr(10)!r})\nsys.exit(255)\n")
    run = U.make_remote_runner(ssh_target(tmp_path), ssh_command=str(ssh))
    with pytest.raises(UnisonError) as err:
        run("true\n")
    assert err.value.code == code and needle in err.value.message


def test_remote_runner_a_failing_script_is_not_a_connection_problem(tmp_path):
    ssh = fake_program(tmp_path / "ok-ssh", sh="#!/bin/sh\nexec sh -s\n",
                       py="import sys\nsys.stdin.buffer.read()\nsys.stderr.write('broken\\n')\nsys.exit(4)\n")
    run = U.make_remote_runner(ssh_target(tmp_path), ssh_command=str(ssh))
    with pytest.raises(UnisonError) as err:
        run("echo broken >&2; exit 4\n")
    assert err.value.code == "fatal" and "broken" in err.value.message


# ---------------------------------------------------------------------------
# Real Unison
# ---------------------------------------------------------------------------
class Lib:
    """Two library folders (this computer's, and a drive's or the other computer's), a pair and a clock for mtimes."""

    def __init__(self, tmp_path, **kw):
        self.pair = local_pair(tmp_path, **kw)
        self.a, self.b = self.pair.a.path, self.pair.b.path
        self.clock = 1_700_000_000

    def put(self, side: Path, rel: str, text: str, age: int | None = None) -> Path:
        path = side / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.clock += 100
        os.utime(path, (self.clock if age is None else age, self.clock if age is None else age))
        return path

    def preview(self) -> U.Preview:
        return U.preview(self.pair)

    def plan(self, force=None) -> U.Plan:
        return U.plan(self.preview(), force=force)

    def apply(self, **kw) -> U.Result:
        return U.apply(self.pair, **kw)

    @staticmethod
    def tree(root: Path) -> dict[str, str]:
        found = {}
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_file() and not rel.startswith(".fotothiki-held"):
                found[unicodedata.normalize("NFC", rel)] = path.read_text()
        return found

    @staticmethod
    def held(root: Path) -> dict[str, str]:
        """What the holding folder keeps, without the batch name."""
        found = {}
        base = root / ".fotothiki-held"
        for path in sorted(base.rglob("*")) if base.exists() else []:
            if path.is_file():
                found[unicodedata.normalize("NFC", "/".join(path.relative_to(base).parts[1:]))] = path.read_text()
        return found

    def same(self) -> bool:
        return self.tree(self.a) == self.tree(self.b)


@pytest.fixture
def lib(tmp_path):
    return Lib(tmp_path)


def first_sync_scenario(lib):
    lib.put(lib.a, "Trip/a.ARW", "from-a")
    lib.put(lib.a, "Trip/only-a.ARW", "only-a")
    lib.put(lib.b, "Trip/a.ARW", "B-different")
    lib.put(lib.b, "only-b.txt", "only-b")
    lib.put(lib.b, "Old Folder/x.jpg", "xx")


@real
def test_first_sync_force_a_makes_b_match_and_holds_what_it_removes(lib):
    first_sync_scenario(lib)
    pv = lib.preview()
    assert pv.no_archive and {i.path for i in pv.items} == {"Trip/a.ARW", "Trip/only-a.ARW", "only-b.txt", "Old Folder"}
    plan = U.plan(pv, force="a")
    assert plan.count("to_b", "deleted") == 2 and plan.count("to_b", "changed") == 1 and plan.count("to_b", "new") == 1
    assert lib.tree(lib.b) == {"Trip/a.ARW": "B-different", "only-b.txt": "only-b", "Old Folder/x.jpg": "xx"}  # unchanged
    result = lib.apply(force="a")
    assert result.ok and result.transferred == 4
    assert lib.same() and lib.tree(lib.b) == {"Trip/a.ARW": "from-a", "Trip/only-a.ARW": "only-a"}
    # what b lost is in b's own holding folder, with its paths; a lost nothing
    assert lib.held(lib.b) == {"Trip/a.ARW": "B-different", "only-b.txt": "only-b", "Old Folder/x.jpg": "xx"}
    assert result.held_b and result.held_a is None and lib.held(lib.a) == {}
    assert sorted(result.deleted_on_b) == ["Old Folder", "only-b.txt"]
    assert set(result.copied_to_b) == {"Trip/a.ARW", "Trip/only-a.ARW"} and result.deleted_on_a == []
    # the next sync has an archive and finds nothing to do
    again = lib.preview()
    assert not again.no_archive and again.items == []


@real
def test_first_sync_force_b_makes_a_match(lib):
    first_sync_scenario(lib)
    result = lib.apply(force="b")
    assert result.ok and lib.same()
    assert lib.tree(lib.a) == {"Trip/a.ARW": "B-different", "only-b.txt": "only-b", "Old Folder/x.jpg": "xx"}
    assert lib.held(lib.a) == {"Trip/a.ARW": "from-a", "Trip/only-a.ARW": "only-a"}
    assert result.held_a and result.held_b is None and lib.held(lib.b) == {}


@real
def test_first_sync_with_the_same_content_and_other_dates_only_sets_dates(lib):
    lib.put(lib.a, "x.ARW", "same", age=1_600_000_000)
    lib.put(lib.b, "x.ARW", "same", age=1_500_000_000)
    plan = lib.plan()
    assert plan.auto_paths == ["x.ARW"] and plan.conflicts == []
    result = lib.apply(auto_paths=plan.auto_paths)
    assert result.ok and result.props_on_b == ["x.ARW"] and result.copied == 0 and result.skipped == []
    assert int((lib.b / "x.ARW").stat().st_mtime) == 1_600_000_000  # a's date won
    assert lib.held(lib.a) == {} and lib.held(lib.b) == {}  # nothing was replaced
    assert lib.preview().items == []


@real
def test_second_sync_goes_both_ways(lib):
    for name in ("keep", "edit-on-a", "edit-on-b", "del-on-a", "del-on-b"):
        lib.put(lib.a, f"Trip/{name}.ARW", f"{name}-v1")
    lib.put(lib.a, "Trip/.fotothiki/keep.ARW.json", '{"v": 1}')
    assert lib.apply(force="a").ok and lib.same()

    lib.put(lib.a, "Trip/new-on-a.ARW", "new-a")
    lib.put(lib.b, "Trip/new-on-b.ARW", "new-b")
    lib.put(lib.b, "Αγία Γαλήνη/new.jpg", "greek")
    lib.put(lib.a, "Trip/edit-on-a.ARW", "edit-on-a-v2-longer")
    lib.put(lib.b, "Trip/edit-on-b.ARW", "edit-on-b-v2-longer")
    (lib.a / "Trip/del-on-a.ARW").unlink()
    (lib.b / "Trip/del-on-b.ARW").unlink()
    lib.put(lib.a, "Trip/.fotothiki/keep.ARW.json", '{"v": 2, "edits": {}}')

    plan = U.expand_plan(lib.plan(), lib.pair)
    got = {(i.direction, i.action): sorted(i.path for i in plan.of(i.direction, i.action)) for i in plan.items}
    assert got[("to_b", "new")] == ["Trip/new-on-a.ARW"]
    assert got[("to_a", "new")] == ["Trip/new-on-b.ARW", "Αγία Γαλήνη"]
    assert got[("to_b", "changed")] == ["Trip/.fotothiki/keep.ARW.json", "Trip/edit-on-a.ARW"]
    assert got[("to_a", "changed")] == ["Trip/edit-on-b.ARW"]
    assert got[("to_b", "deleted")] == ["Trip/del-on-a.ARW"] and got[("to_a", "deleted")] == ["Trip/del-on-b.ARW"]
    assert plan.conflicts == [] and plan.count("to_a", "new") == 2 and plan.count("to_b", "deleted") == 1
    assert plan.bytes_to_copy("to_b") == len("new-a") + len("edit-on-a-v2-longer") + len('{"v": 2, "edits": {}}')

    result = lib.apply()
    assert result.ok and result.transferred == 8 and result.skipped == []
    assert lib.same()
    assert "Trip/del-on-a.ARW" not in lib.tree(lib.b) and "Trip/del-on-b.ARW" not in lib.tree(lib.a)
    assert lib.tree(lib.a)["Trip/edit-on-b.ARW"] == "edit-on-b-v2-longer" and lib.tree(lib.b)["Αγία Γαλήνη/new.jpg"] == "greek"
    # each computer holds what it lost, under its own batch
    assert lib.held(lib.a) == {"Trip/del-on-b.ARW": "del-on-b-v1", "Trip/edit-on-b.ARW": "edit-on-b-v1"}
    assert lib.held(lib.b) == {"Trip/del-on-a.ARW": "del-on-a-v1", "Trip/edit-on-a.ARW": "edit-on-a-v1",
                               "Trip/.fotothiki/keep.ARW.json": '{"v": 1}'}
    assert lib.preview().items == []


@real
def test_a_conflict_is_left_alone_unless_chosen(lib):
    lib.put(lib.a, "Trip/c.ARW", "v1")
    lib.put(lib.a, "Trip/other.ARW", "o1")
    assert lib.apply(force="a").ok
    lib.put(lib.a, "Trip/c.ARW", "edited on a")
    lib.put(lib.b, "Trip/c.ARW", "edited on b!")
    lib.put(lib.a, "Trip/other.ARW", "o2-longer")
    plan = lib.plan()
    assert [c.path for c in plan.conflicts] == ["Trip/c.ARW"] and plan.conflicts[0].item.conflict_kind == "both_changed"
    assert plan.conflicts[0].item.a.size == len("edited on a") and plan.conflicts[0].item.b.size == len("edited on b!")
    result = lib.apply()
    assert result.skipped == [("Trip/c.ARW", "contents changed on both sides")] and result.transferred == 1
    assert (lib.a / "Trip/c.ARW").read_text() == "edited on a" and (lib.b / "Trip/c.ARW").read_text() == "edited on b!"
    assert lib.tree(lib.b)["Trip/other.ARW"] == "o2-longer"
    assert [c.path for c in lib.plan().conflicts] == ["Trip/c.ARW"]  # comes up again next time


@real
@pytest.mark.parametrize("winner", ["a", "b"])
def test_a_conflict_resolved_by_choice_holds_the_other_version(lib, winner):
    lib.put(lib.a, "Trip/c.ARW", "v1")
    assert lib.apply(force="a").ok
    lib.put(lib.a, "Trip/c.ARW", "edited on a")
    lib.put(lib.b, "Trip/c.ARW", "edited on b!")
    result = lib.apply(choices={"Trip/c.ARW": winner})
    assert result.ok and result.skipped == []
    text = "edited on a" if winner == "a" else "edited on b!"
    assert (lib.a / "Trip/c.ARW").read_text() == text and (lib.b / "Trip/c.ARW").read_text() == text
    loser_held = lib.held(lib.b if winner == "a" else lib.a)
    assert loser_held == {"Trip/c.ARW": "edited on b!" if winner == "a" else "edited on a"}
    assert lib.preview().items == []


@real
@pytest.mark.parametrize("winner", ["a", "b"])
def test_deleted_on_one_side_edited_on_the_other(lib, winner):
    lib.put(lib.a, "Family/d.JPG", "v1")
    lib.put(lib.a, "Family/.fotothiki/d.JPG.json", "{}")
    assert lib.apply(force="a").ok
    (lib.a / "Family/d.JPG").unlink()  # deleted here ...
    lib.put(lib.b, "Family/d.JPG", "edited on b")  # ... its content edited on the other side
    plan = lib.plan()
    [conflict] = plan.conflicts
    assert conflict.path == "Family/d.JPG" and conflict.item.conflict_kind == "edit_vs_delete"
    assert conflict.item.a.status == "deleted" and conflict.item.b.status == "changed"
    assert lib.apply().skipped[0][0] == "Family/d.JPG"  # left for later
    result = lib.apply(choices={"Family/d.JPG": winner})
    assert result.ok
    if winner == "a":  # "delete on both": the edited copy is held on b
        assert not (lib.b / "Family/d.JPG").exists() and lib.held(lib.b) == {"Family/d.JPG": "edited on b"}
    else:  # "keep the photo": it comes back on a
        assert (lib.a / "Family/d.JPG").read_text() == "edited on b" and lib.held(lib.b) == {}
    assert lib.same() and lib.preview().items == []


@real
def test_greek_folder_stored_two_ways_is_one_folder(tmp_path):
    """The drive pair: exFAT keeps a name as it was written (a Mac writes "ί" as two characters), and the
    ``fat`` option makes Unison treat both spellings as the same name. Without it two folders on this
    computer's own file system are two folders."""
    lib = Lib(tmp_path, fat=True)
    name = "Αγία Γαλήνη"
    nfc, nfd = (unicodedata.normalize(f, name) for f in ("NFC", "NFD"))
    assert nfc != nfd
    lib.put(lib.a, f"{nfc}/x.jpg", "greek")
    lib.put(lib.b, f"{nfd}/x.jpg", "greek")
    for side, folder in ((lib.a, nfc), (lib.b, nfd)):
        os.utime(side / folder / "x.jpg", (1_600_000_000, 1_600_000_000))
    assert lib.preview().items == []  # the same folder, the same file
    assert lib.apply(force="a").ok
    assert lib.preview().items == []
    # an edit on the b side (stored the other way) reaches a, and no second folder appears
    lib.put(lib.b, f"{nfd}/x.jpg", "greek edited")
    plan = lib.plan()
    [item] = plan.items
    assert (item.direction, item.action) == ("to_a", "changed")
    assert unicodedata.normalize("NFC", item.path) == f"{nfc}/x.jpg"
    assert lib.apply().ok
    assert [p.name for p in lib.a.iterdir() if p.name != ".fotothiki-held"] == [nfc]
    assert [p.name for p in lib.b.iterdir() if p.name != ".fotothiki-held"] == [nfd]
    assert (lib.a / nfc / "x.jpg").read_text() == "greek edited"
    # a conflict inside it, chosen with the path exactly as Unison printed it
    lib.put(lib.a, f"{nfc}/y.jpg", "y1")
    assert lib.apply().ok
    lib.put(lib.a, f"{nfc}/y.jpg", "y on a")
    lib.put(lib.b, f"{nfd}/y.jpg", "y on b!")
    [conflict] = lib.plan().conflicts
    result = lib.apply(choices={conflict.path: "b"})
    assert result.ok and result.skipped == []
    assert (lib.a / nfc / "y.jpg").read_text() == "y on b!"


@real
def test_names_with_spaces_and_glob_characters(lib):
    names = ["we ird[1]{a}*?/f[1]*.jpg", "we ird[1]{a}*?/f1x.jpg", "a  b/c d.ARW", "#hash/x.jpg", "100% [raw]/{x}.ARW",
             "back\\slash/x.ARW", "comma,dir/a,b.jpg", "tilde~/x.jpg"]
    pick, lookalike = "we ird[1]{a}*?/f[1]*.jpg", "we ird[1]{a}*?/f1x.jpg"
    if WINDOWS:  # Windows names cannot hold * ? or a backslash: the glob characters left are enough, and the look-alike
        names = ["we ird[1]{a}/f[1].jpg", "we ird[1]{a}/f1.jpg", "a  b/c d.ARW", "#hash/x.jpg", "100% [raw]/{x}.ARW",
                 "comma,dir/a,b.jpg", "tilde~/x.jpg"]
        pick, lookalike = "we ird[1]{a}/f[1].jpg", "we ird[1]{a}/f1.jpg"
    for n in names:
        lib.put(lib.a, n, "v1")
    assert lib.apply(force="a").ok and lib.same()
    for n in names:
        lib.put(lib.a, n, "edited on a")
        lib.put(lib.b, n, "edited on b!")
    assert sorted(c.path for c in lib.plan().conflicts) == sorted(names)
    # choose for one name only: its look-alikes must stay untouched (the path is a glob, so it has to be escaped)
    result = lib.apply(choices={pick: "b"})
    assert len(result.skipped) == len(names) - 1 and result.transferred == 1
    assert (lib.a / pick).read_text() == "edited on b!"
    assert (lib.a / lookalike).read_text() == "edited on a"
    # every one of them can be chosen, in one run, in both directions
    choices = {n: ("a" if i % 2 else "b") for i, n in enumerate(names)}
    result = lib.apply(choices=choices)
    assert result.ok and result.skipped == []
    for n, winner in choices.items():
        expected = "edited on a" if winner == "a" else "edited on b!"
        if n == pick:
            expected = "edited on b!"
        assert (lib.a / n).read_text() == expected == (lib.b / n).read_text(), n


@real
@pytest.mark.skipif(WINDOWS, reason="a Windows name cannot hold the > of an arrow")
def test_a_name_with_an_arrow_can_be_chosen(lib):
    name = "Trip/a -> b.ARW"
    lib.put(lib.a, name, "v1")
    assert lib.apply(force="a").ok
    lib.put(lib.a, name, "edited on a")
    lib.put(lib.b, name, "edited on b!")
    result = lib.apply(choices={name: "b"})
    assert result.ok and (lib.a / name).read_text() == "edited on b!"


@real
def test_ignored_names_are_not_synced(lib):
    for rel in (".DS_Store", "Trip/._a.ARW", ".Trashes/x", "$RECYCLE.BIN/x", "System Volume Information/x",
                "Trip/a.sync-conflict-1.ARW", "Trip/b.ARW.fotothiki-part", ".Spotlight-V100/x", ".fotothiki-held/2020-01-01_000000/x.ARW"):
        lib.put(lib.a, rel, "junk")
    lib.put(lib.a, "Trip/a.ARW", "photo")
    lib.put(lib.a, "Trip/.fotothiki/a.ARW.json", "{}")
    assert lib.apply(force="a").ok
    assert lib.tree(lib.b) == {"Trip/a.ARW": "photo", "Trip/.fotothiki/a.ARW.json": "{}"}
    assert not (lib.b / ".fotothiki-held" / "2020-01-01_000000").exists()


@real
def test_fat_option_is_accepted(tmp_path):
    lib = Lib(tmp_path, fat=True)
    lib.put(lib.a, "Trip/a.ARW", "photo")
    assert lib.apply(force="a").ok and lib.tree(lib.b) == {"Trip/a.ARW": "photo"}
    lib.put(lib.a, "Trip/a.ARW", "photo edited")
    assert [(i.direction, i.action) for i in lib.plan().items] == [("to_b", "changed")]


@real
def test_a_held_file_held_again_before_sealing_keeps_both(lib):
    """Unison names an older held copy ``<name>.1.lrheld``; sealing first means this only happens after a crash."""
    lib.put(lib.a, "a.ARW", "v1")
    assert lib.apply(force="a").ok
    incoming = lib.b / ".fotothiki-held" / "incoming"
    incoming.mkdir(parents=True)
    (incoming / "a.ARW").write_text("left over from a crashed sync")
    lib.put(lib.a, "a.ARW", "v2-longer")
    result = lib.apply()  # the leftover is sealed first (its own batch), then v1 is held in a new one
    assert result.ok and len(held.batches(lib.b)) == 2
    assert sorted(f.rel for b in held.batches(lib.b) for f in b.files) == ["a.ARW", "a.ARW"]


@real
def test_stale_profiles_do_not_pile_up_and_archives_stay_in_our_folder(lib, tmp_path):
    lib.put(lib.a, "a.ARW", "v1")
    assert lib.apply(force="a").ok
    lib.preview()
    names = sorted(p.name for p in (tmp_path / "state dir").iterdir())
    assert not any(n.endswith(".prf") for n in names) and any(n.startswith("ar") for n in names)
    assert not (tmp_path / "home" / ".unison").exists()


@real
@needs_sh
def test_a_remote_side_through_a_fake_ssh(tmp_path):
    """The whole remote code path (roots, sshargs with spaces, servercmd and its quoting, held folder) with a
    local shell instead of a network."""
    log = tmp_path / "ssh.log"
    ssh = fake_ssh(tmp_path, log)
    remote_home = tmp_path / "remote home"
    remote_lib = remote_home / "Pictures" / "Photo Library"
    remote_lib.mkdir(parents=True)
    side = Side("MacBook Pro", remote_lib, "macbook", ssh_target(tmp_path), str(BINARY), str(remote_home), str(ssh))
    a = tmp_path / "pc lib"
    a.mkdir()
    pair = Pair(Side("This computer", a, "studio-pc"), side)

    def run(script):  # what the other computer would run
        return subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True).stdout

    (a / "Trip").mkdir()
    (a / "Trip" / "a b.ARW").write_text("from-a")
    (remote_lib / "only-remote.jpg").write_text("only-remote")
    pv = U.preview(pair, run_remote=run)
    assert pv.no_archive and {i.path for i in pv.items} == {"Trip", "only-remote.jpg"}
    argv = log.read_text().splitlines()
    assert argv[:5] == ["-l", "alex", "mac.example.test", "-e", "none"]
    assert "-i" in argv and "2222" in argv and any(w.startswith("UNISONBACKUPDIR=") for w in argv)
    assert str(pair.b.ssh.key_file) in argv  # the space in "App Support" survived Unison's splitting
    result = U.apply(pair, force="a", run_remote=run)
    assert result.ok and result.copied_to_b == ["Trip"] and result.deleted_on_b == ["only-remote.jpg"]
    assert (remote_lib / "Trip" / "a b.ARW").read_text() == "from-a"
    assert result.held_b and not result.held_a
    assert (remote_lib / ".fotothiki-held" / result.held_b / "only-remote.jpg").read_text() == "only-remote"
    assert held.remote_stats(run, remote_lib) == (1, 11)
    # the other computer's Unison state lives in its own ~/.fotothiki-sync/unison
    assert any(p.name.startswith("ar") for p in (remote_home / ".fotothiki-sync" / "unison").iterdir())
    # later: a change on the remote reaches a
    (remote_lib / "Trip" / "a b.ARW").write_text("remote edit!")
    os.utime(remote_lib / "Trip" / "a b.ARW", (2_000_000_000, 2_000_000_000))
    pv = U.preview(pair, run_remote=run)
    [item] = pv.items
    assert U.plan(pv).items[0].direction == "to_a" and item.b.status == "changed"
    assert U.apply(pair, run_remote=run).ok and (a / "Trip" / "a b.ARW").read_text() == "remote edit!"
    assert held.remote_stats(run, remote_lib)[0] == 1  # b lost nothing this time
    assert [b.count for b in held.batches(a)] == [1]  # a held its old version


@real
@needs_sh
def test_a_missing_remote_library_folder_is_reported_and_never_created(tmp_path):
    ssh = fake_ssh(tmp_path)
    missing = tmp_path / "remote home" / "no such folder"
    side = Side("MacBook Pro", missing, "macbook", ssh_target(tmp_path), str(BINARY), str(tmp_path / "remote home"), str(ssh))
    a = tmp_path / "pc lib"
    a.mkdir()
    pair = Pair(Side("This computer", a, "studio-pc"), side)

    def run(script):
        return subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True).stdout

    for call in (lambda: U.preview(pair, run_remote=run), lambda: U.apply(pair, force="a", run_remote=run)):
        with pytest.raises(UnisonError) as err:
            call()
        assert err.value.code == "no_root" and "MacBook Pro" in err.value.message
    assert not missing.exists()


def test_a_broken_remote_unison_is_reported_as_missing(tmp_path):
    fake = fake_unison(
        tmp_path,
        "Unison 2.53.7: Contacting server...\nbash: /opt/homebrew/bin/unison: No such file or directory\n"
        "Error: Lost connection with the server\n",
        code=3,
    )
    with pytest.raises(UnisonError) as err:
        U.preview(local_pair(tmp_path), binary=fake)
    assert err.value.code == "missing"


@real
def test_ssh_messages_from_the_log_explain_a_failed_run(tmp_path):
    """ssh's messages are in a file now, not in Unison's output: they still decide the error."""
    ssh = fake_program(tmp_path / "ssh-refused",
                       sh='#!/bin/sh\necho "ssh: connect to host x port 22: Connection refused" >&2\nexit 255\n',
                       py="import sys\nsys.stderr.write('ssh: connect to host x port 22: Connection refused\\n')\nsys.exit(255)\n")
    side = Side("MacBook Pro", tmp_path / "remote", "macbook", ssh_target(tmp_path), str(BINARY), str(tmp_path),
                str(ssh))
    a = tmp_path / "pc lib"
    a.mkdir()
    pair = Pair(Side("This computer", a, "studio-pc"), side)
    with pytest.raises(UnisonError) as err:
        U.preview(pair, run_remote=lambda script: "")
    assert err.value.code == "unreachable" and "MacBook Pro" in err.value.message
    assert not list(U.state_dir().glob("*.ssh.log"))  # the run's log is removed (Windows has none: ssh speaks on Unison's output)


def test_unreachable_messages_name_the_computer(tmp_path):
    fake = fake_unison(tmp_path, "ssh: connect to host x port 22: Operation timed out\nFatal error: Lost connection with the server\n", code=3)
    pair = Pair(Side("This computer", tmp_path, "pc"), remote_side(tmp_path))
    with pytest.raises(UnisonError) as err:
        U.preview(pair, binary=fake, run_remote=lambda script: "")
    assert err.value.code == "unreachable" and err.value.message.startswith("MacBook Pro did not answer")


# ---------------------------------------------------------------------------
# Windows: finding Unison, the profile for a drive, the roots as Unison prints them
# (the forms are checked on every platform with ``U._WINDOWS`` set; the .cmd and the real run only on Windows)
# ---------------------------------------------------------------------------
@pytest.fixture
def as_windows(monkeypatch):
    monkeypatch.setattr(U, "_WINDOWS", True)


def windows_pair(a="C:/Users/me/Pictures/Library", b="E:/Photos"):
    return Pair(Side("This computer", PureWindowsPath(a), "studio-pc"), Side("2TBnvme", PureWindowsPath(b), "tbnvme"), fat=True)


def test_windows_finds_unison_next_to_the_app_before_the_usual_places(tmp_path, monkeypatch, as_windows):
    app = tmp_path / "Programs" / "Fotothiki"
    (app / "unison").mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(app / "Fotothiki.exe"))
    for name in ("LOCALAPPDATA", "USERPROFILE", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "FOTOTHIKI_UNISON"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(U.shutil, "which", lambda name: None)
    monkeypatch.setattr(U, "_usable", lambda p: p.is_file())
    assert U.find_unison() is None
    inner = app / "unison" / "unison.exe"
    inner.write_text("x")
    assert U.find_unison() == inner  # the installer's own subfolder
    beside = app / "unison.exe"
    beside.write_text("x")
    assert U.find_unison() == beside  # next to Fotothiki.exe comes first
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    links = tmp_path / "local" / "Microsoft" / "WinGet" / "Links"
    links.mkdir(parents=True)
    (links / "unison.exe").write_text("x")
    assert U.find_unison() == beside
    beside.unlink()
    inner.unlink()
    assert U.find_unison() == links / "unison.exe"  # a winget install
    monkeypatch.setattr(U.shutil, "which", lambda name: "C:/tools/unison.exe")
    assert U.find_unison() == Path("C:/tools/unison.exe")  # PATH before the places


def test_windows_profile_for_a_drive_uses_a_local_server_cmd_and_one_name_for_every_letter(as_windows, monkeypatch, tmp_path):
    monkeypatch.setenv("FOTOTHIKI_SYNC_STATE", str(tmp_path / "state"))
    pair = windows_pair()
    lines = U.build_profile(pair, preview=False, force="a", local_program="C:\\Program Files\\Unison\\unison.exe").splitlines()
    assert lines[1] == "root = " + str(PureWindowsPath("C:/Users/me/Pictures/Library"))
    assert lines[2] == "root = ssh://fotothiki@localhost/E:/Photos"
    assert f"sshcmd = {tmp_path / 'state' / 'local-server.cmd'}" in lines
    assert "servercmd = unison" in lines  # the script ignores it: the program's path is not on cmd's command line
    assert not any("Program" in ln for ln in lines)
    assert not any(ln.startswith("servercmd") and "UNISONBACKUPDIR" in ln for ln in lines)  # that is in the environment
    # a drive that comes back as F: is the same pair: its archive is filed under one name
    assert "rootalias = //tbnvme/E:/Photos -> //tbnvme/DRIVE/Photos" in lines
    assert "rootalias = //studio-pc/C:/Users/me/Pictures/Library -> //studio-pc/DRIVE/Users/me/Pictures/Library" in lines
    other = U.build_profile(windows_pair(b="F:/Photos"), preview=False, force="a").splitlines()
    assert "rootalias = //tbnvme/F:/Photos -> //tbnvme/DRIVE/Photos" in other
    unc = U.build_profile(windows_pair(b="//nas/photos/lib"), preview=False).splitlines()
    assert not any("//nas" in ln and ln.startswith("rootalias") for ln in unc)
    assert "root = ssh://fotothiki@localhost///nas/photos/lib" in unc


def test_windows_uses_its_own_ssh_as_unisons_sshcmd(tmp_path, monkeypatch, as_windows):
    ssh_exe = "C:/Windows/System32/OpenSSH/ssh.exe"
    monkeypatch.setattr(sshsetup, "ssh_program", lambda: ssh_exe)
    fake = fake_unison(tmp_path)
    pair = Pair(Side("This computer", tmp_path / "lib", "studio-pc"), remote_side(tmp_path))
    (tmp_path / "lib").mkdir()
    prepared = U._prepare(pair, preview=True, force=None, choices=None, auto_paths=(), run_remote=lambda script: "",
                          binary=fake, cancel=None, seal_old=False)
    text = prepared.profile.read_text()
    prepared.profile.unlink()
    lines = text.splitlines()
    assert f"sshcmd = {Path(ssh_exe)}" in lines  # no remote-ssh.sh: ssh's messages stay on Unison's output
    assert prepared.ssh_log is None and not (U.state_dir() / "remote-ssh.sh").exists()
    assert not any(U.SSH_LOG_VAR in k or U.SSH_PROGRAM_VAR in k for k in prepared.env)
    assert "UNISONBACKUPDIR=/Users/alex/Pictures/Photo\\ Library/.fotothiki-held/incoming" not in text  # not a local server
    assert any(ln.startswith("servercmd = UNISONBACKUPDIR='/Users/alex/Pictures/Photo") for ln in lines)  # for the other computer's sh
    assert not any(ln.startswith("rootalias") and "alex" in ln for ln in lines)


def test_a_test_ssh_command_replaces_the_windows_ssh(tmp_path, monkeypatch, as_windows):
    monkeypatch.setattr(sshsetup, "ssh_program", lambda: "C:/Windows/System32/OpenSSH/ssh.exe")
    fake = fake_unison(tmp_path)
    (tmp_path / "lib").mkdir()
    pair = Pair(Side("This computer", tmp_path / "lib", "studio-pc"), remote_side(tmp_path, ssh_command="C:/fake/ssh.exe"))
    prepared = U._prepare(pair, preview=True, force=None, choices=None, auto_paths=(), run_remote=lambda script: "",
                          binary=fake, cancel=None, seal_old=False)
    lines = prepared.profile.read_text().splitlines()
    prepared.profile.unlink()
    assert "sshcmd = C:/fake/ssh.exe" in lines


def test_windows_roots_as_unison_prints_them(as_windows):
    pair = windows_pair(b="e:/Photos")  # the letter as the user's folder dialog gave it
    forms = U._root_forms(pair, "b")
    for form in ("//tbnvme/E:/Photos", "//tbnvme/e:/Photos", "e:/Photos", "E:/Photos", "e:\\Photos"):
        assert form in forms, form
    reader = U._ApplyReader(pair, None)
    reader.feed("[BGN] Copying x.jpg from C:/Users/me/Pictures/Library to //tbnvme/E:/Photos")
    reader.feed("[BGN] Updating file y.jpg from //tbnvme/E:/Photos to C:/Users/me/Pictures/Library")
    reader.feed("[BGN] Deleting z.jpg from //tbnvme/E:/Photos")
    assert reader.result.copied_to_b == ["x.jpg"] and reader.result.copied_to_a == ["y.jpg"]
    assert reader.result.deleted_on_b == ["z.jpg"]


def test_names_windows_cannot_hold_are_explained_in_plain_words(monkeypatch):
    unix = "The name of this Unix file is not allowed under Windows.  (File 'a:b.txt')"
    case = "Two or more files on a case-sensitive system have names identical except for case.  They cannot be synchronized."
    pair = windows_pair()
    for windows in (True, False):
        monkeypatch.setattr(U, "_WINDOWS", windows)
        reader = U._ApplyReader(pair, None)
        reader.feed(f"  skipped: a:b.txt ({unix})")
        reader.feed(f"  skipped: foo.txt ({case})")
        reader.feed("  skipped: c.txt (contents changed on both sides)")
        (p1, w1), (p2, w2), (p3, w3) = reader.result.skipped
        assert (p1, p2, p3) == ("a:b.txt", "foo.txt", "c.txt") and w3 == "contents changed on both sides"
        if windows:
            assert "Windows cannot keep this name" in w1 and "stays on the other computer" in w1
            assert "capital letters" in w2 and "Unix" not in w1 + w2
        else:
            assert w1.startswith("The name of this Unix file") and w2.startswith("Two or more files")


@pytest.mark.skipif(not WINDOWS, reason="local-server.cmd is the Windows form of the local-server script")
def test_local_server_cmd_runs_the_command_with_the_drives_own_variables(tmp_path):
    script = U._ensure_local_server(tmp_path)
    assert script.name == "local-server.cmd" and U._ensure_local_server(tmp_path) == script
    show = tmp_path / "show.py"
    show.write_text("import os, sys\nprint(os.environ['UNISONBACKUPDIR'])\nprint(os.environ['UNISONLOCALHOSTNAME'])\n"
                    "print(os.environ['HOME'])\nsys.exit(7)\n")
    env = {**os.environ, U.SERVER_BACKUP_VAR: "D:/Photo Library/.fotothiki-held/incoming", U.SERVER_HOST_VAR: "tbnvme",
           U.SERVER_PROGRAM_VAR: sys.executable}
    env.pop("HOME", None)
    # Unison calls it like ssh: five words, then the program (here ignored: it comes from the environment) and its arguments
    done = subprocess.run([str(script), "-l", "fotothiki", "localhost", "-e", "none", "ignored", str(show)],
                          capture_output=True, text=True, env=env)
    assert done.stdout.splitlines() == ["D:/Photo Library/.fotothiki-held/incoming", "tbnvme", os.environ["USERPROFILE"]]
    assert done.returncode == 7  # Unison's own exit code reaches the caller


@pytest.mark.skipif(not WINDOWS, reason="the process tree of a run is ended with taskkill on Windows")
def test_windows_cancel_ends_the_whole_tree_of_a_run(tmp_path):
    """A program that ignores CTRL_BREAK and starts a child of its own: after the grace period both are gone."""
    child = tmp_path / "child.txt"
    (tmp_path / "child.py").write_text(f"import os, time\nopen({str(child)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    py = ("import signal, subprocess, sys, time\n"
          f"p = subprocess.Popen([sys.executable, {str(tmp_path / 'child.py')!r}])\n"
          "signal.signal(signal.SIGBREAK, signal.SIG_IGN)\n"
          "for _ in range(600):\n    time.sleep(0.1)\n")
    fake = fake_program(tmp_path / "tree", sh="", py=py)
    cancel = threading.Event()
    seen = []
    old = U._CANCEL_GRACE
    U._CANCEL_GRACE = 0.5
    try:
        threading.Timer(1.5, cancel.set).start()
        out = U._run_unison([str(fake)], dict(os.environ), cancel=cancel, on_line=seen.append)
    finally:
        U._CANCEL_GRACE = old
    assert out.cancelled and child.exists()
    pid = int(child.read_text())
    time.sleep(0.5)
    tasks = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    assert str(pid) not in tasks


@pytest.mark.skipif(WINDOWS, reason="a POSIX permission bit")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can search any folder")
def test_list_local_leaves_out_what_it_cannot_look_at(tmp_path):
    (tmp_path / "Trip" / "locked").mkdir(parents=True)
    (tmp_path / "Trip" / "a.jpg").write_bytes(b"aa")
    (tmp_path / "Trip" / "locked" / "b.jpg").write_bytes(b"b")
    os.chmod(tmp_path / "Trip" / "locked", 0o444)  # listable, not searchable
    try:
        assert U._list_local(tmp_path, ["Trip"]) == {"Trip": [("Trip/a.jpg", 2)]}
    finally:
        os.chmod(tmp_path / "Trip" / "locked", 0o755)


@pytest.mark.skipif(not WINDOWS, reason="local-server.cmd is run by cmd.exe")
@pytest.mark.parametrize("bad", ["a&b", "a^b", "100%PATH%", "u&mkdir PWNED&rem"])
def test_local_server_cmd_is_never_put_in_a_folder_cmd_would_misread(tmp_path, monkeypatch, bad):
    safe = tmp_path / "safe"
    monkeypatch.setenv("LOCALAPPDATA", str(safe))
    monkeypatch.chdir(tmp_path)
    script = U._ensure_local_server(tmp_path / bad)
    assert not any(c in str(script) for c in "&^%") and script.is_file()
    show = tmp_path / "show.py"
    show.write_text("print('ran')\n")
    env = {**os.environ, U.SERVER_BACKUP_VAR: "D:/x", U.SERVER_HOST_VAR: "h", U.SERVER_PROGRAM_VAR: sys.executable}
    done = subprocess.run([str(script), "-l", "fotothiki", "localhost", "-e", "none", "unison", str(show)],
                          capture_output=True, text=True, env=env)
    assert done.stdout.split() == ["ran"] and not (tmp_path / "PWNED").exists()


@pytest.mark.skipif(not WINDOWS, reason="local-server.cmd is run by cmd.exe")
def test_local_server_cmd_without_a_safe_folder_says_so(tmp_path, monkeypatch):
    for var in ("LOCALAPPDATA", "APPDATA", "ProgramData", "PUBLIC"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(U.UnisonError) as err:
        U._ensure_local_server(tmp_path / "a&b")
    assert err.value.code == "no_server_folder"


@pytest.mark.skipif(not WINDOWS, reason="Windows names are not case sensitive")
def test_a_root_given_in_another_case_is_still_the_roots_name(tmp_path):
    (tmp_path / "Photos").mkdir()
    given = str(tmp_path / "photos").replace("\\", "/")
    pair = Pair(Side("This computer", PureWindowsPath("C:/Lib"), "studio-pc"), Side("Drive", PureWindowsPath(given), "tbnvme"))
    on_disk = U._true_case(given)
    assert on_disk.endswith("/Photos")
    assert on_disk in {f for f in U._root_forms(pair, "b")} or on_disk.lstrip("/") in "".join(U._root_forms(pair, "b"))
    lines = U._root_aliases(pair)
    drive = on_disk[0].upper()
    assert any(ln.startswith(f"rootalias = //tbnvme/{drive}:") and "/Photos ->" in ln for ln in lines)
    assert any("/photos ->" in ln for ln in lines)
    reader = U._ApplyReader(pair, None)
    reader.feed(f"[BGN] Copying f2.txt from C:/Lib to //tbnvme/{on_disk[0].upper()}{on_disk[1:]}")
    assert reader.result.copied_to_b == ["f2.txt"]


@pytest.mark.skipif(not WINDOWS, reason="Job Objects exist on Windows only")
def test_ending_a_run_also_ends_what_unison_left_behind_when_it_is_gone(tmp_path):
    import subprocess
    import time

    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess,sys,time;"
        "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(300)']);"
        f"open(r'{pidfile}','w').write(str(c.pid));time.sleep(300)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], **U._spawn_flags())
    try:
        U._job_attach(proc)
        assert proc._fotothiki_job
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.1)
        child = int(pidfile.read_text())

        def alive(pid):
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
            return str(pid) in out

        assert alive(child)
        subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)], capture_output=True)  # the parent dies by itself
        proc.wait(timeout=10)
        assert alive(child)
        U._kill_group(proc)
        for _ in range(50):
            if not alive(child):
                break
            time.sleep(0.1)
        assert not alive(child)
        assert proc._fotothiki_job is None
    finally:
        U._kill_group(proc)
        proc.kill()
        proc.wait()


def test_a_run_without_a_job_is_ended_as_before():
    import subprocess

    proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(300)"], **({} if WINDOWS else {"start_new_session": True}))
    try:
        assert getattr(proc, "_fotothiki_job", None) is None
        U._job_end(proc)  # nothing to end: no error
        U._kill_group(proc)
        proc.wait(timeout=10)
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()


def test_a_windows_unison_ended_from_outside_is_not_a_finished_sync(tmp_path, monkeypatch):
    """taskkill / End task give exit code 1 and no closing line: that is an error, as a signal is on POSIX."""
    monkeypatch.setattr(U, "_WINDOWS", True)
    monkeypatch.setattr(U, "_run_unison", lambda *a, **k: U._Outcome(1, [], False))
    with pytest.raises(U.UnisonError):
        U.apply(local_pair(tmp_path), binary=fake_unison(tmp_path))


def test_a_windows_unison_with_its_closing_line_and_code_1_is_finished(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "_WINDOWS", True)

    def run(argv, env, on_line=None, **k):
        on_line("Synchronization complete at 10:00:00  (1 item transferred, 1 skipped, 0 failed)")
        return U._Outcome(1, [], False)

    monkeypatch.setattr(U, "_run_unison", run)
    result = U.apply(local_pair(tmp_path), binary=fake_unison(tmp_path))
    assert result.finished


@pytest.mark.skipif(not WINDOWS, reason="Job Objects exist on Windows only")
def test_run_unison_ends_a_helper_left_behind_when_the_parent_is_gone(tmp_path):
    """Through _run_unison itself: the parent starts a child that holds the pipe and exits; the run returns and the child is gone."""
    pidfile = tmp_path / "child.pid"
    py = ("import os, subprocess, sys, time\n"
          "c = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(300)'])\n"
          f"open({str(pidfile)!r}, 'w').write(str(c.pid))\n"
          "time.sleep(1.5)\nos._exit(0)\n")
    fake = fake_program(tmp_path / "orphan", sh="", py=py)
    t0 = time.monotonic()
    out = U._run_unison([str(fake)], dict(os.environ))
    assert time.monotonic() - t0 < 30 and out.code == 0
    pid = int(pidfile.read_text())
    for _ in range(50):
        if str(pid) not in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout:
            break
        time.sleep(0.1)
    assert str(pid) not in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout


@pytest.mark.skipif(not WINDOWS, reason="Job Objects exist on Windows only")
def test_job_attach_to_a_finished_process_falls_back_quietly():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    U._job_attach(proc)
    assert proc._fotothiki_job is None
    U._kill_group(proc)
