import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fake_exe import fake_program
from fotothiki.core import sshsetup
from fotothiki.core.sshsetup import SshError, SshTarget

needs_keygen = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen not installed")
# Windows never runs the sftp program (its password helper is a shell script): the in-process client does that work,
# see test_sshsetup_paramiko.py. The fake ssh-keyscan has a Windows form (an .exe) and runs there too.
posix_tools = pytest.mark.skipif(sys.platform == "win32", reason="Windows never runs sftp: paramiko does that work")


@pytest.fixture
def target(tmp_path):
    ssh = tmp_path / "App Support" / "ssh"  # a space, as on macOS
    ssh.mkdir(parents=True)
    return SshTarget(
        host="u1.example.test", user="u1", port=23, key_file=ssh / "id_ed25519", known_hosts=ssh / "known_hosts"
    )


def test_ssh_dir_is_private(tmp_path):
    path = sshsetup.ssh_dir()
    assert path == tmp_path / "config" / "ssh"
    if sys.platform != "win32":  # Windows has no permission bits
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_target_defaults(tmp_path):
    t = SshTarget(host="h", user="u")
    assert t.port == 22
    assert t.key_file == tmp_path / "config" / "ssh" / "id_ed25519"
    assert t.known_hosts == tmp_path / "config" / "ssh" / "known_hosts"


def test_ssh_options_exact(target):
    opts = sshsetup.ssh_options(target)
    key, known = sshsetup._ssh_path(target.key_file), sshsetup._ssh_path(target.known_hosts)
    assert opts == [
        "-i", key,
        "-o", "IdentitiesOnly=yes",
        "-o", f'UserKnownHostsFile="{known}"',
        "-o", "StrictHostKeyChecking=yes",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=20",
        "-o", "ServerAliveInterval=60",
        "-o", "ServerAliveCountMax=3",
    ]  # fmt: skip
    assert "BatchMode=no" in sshsetup.ssh_options(target, batch=False)
    assert "App Support" in opts[1]  # one argv item, spaces intact


def test_sftp_command_password_puts_batchmode_before_b(target):
    cmd = sshsetup._sftp_command(target, password_login=True)
    assert cmd[0] == "sftp"
    assert cmd.index("BatchMode=no") < cmd.index("-b")
    assert cmd[cmd.index("-b") + 1] == "-"
    for opt in ("PreferredAuthentications=password", "PubkeyAuthentication=no", "NumberOfPasswordPrompts=1",
                "StrictHostKeyChecking=yes", f'UserKnownHostsFile="{sshsetup._ssh_path(target.known_hosts)}"'):
        assert opt in cmd
    assert "BatchMode=yes" not in cmd
    assert cmd[cmd.index("-P") + 1] == "23"
    assert cmd[-1] == "u1@u1.example.test"


def test_sftp_command_key_login(target):
    cmd = sshsetup._sftp_command(target, password_login=False)
    assert cmd[:1] == ["sftp"]
    assert cmd[cmd.index("-i") + 1] == sshsetup._ssh_path(target.key_file)
    assert "BatchMode=yes" in cmd and "PubkeyAuthentication=no" not in cmd
    assert cmd[-5:] == ["-P", "23", "-b", "-", "u1@u1.example.test"]


def test_merge_authorized_keys():
    ours = "ssh-ed25519 AAAAours fotothiki@mac"
    other = "ssh-rsa AAAAother someone@else"
    assert sshsetup._merge_authorized_keys("", ours) == ours + "\n"
    merged = sshsetup._merge_authorized_keys(other, ours)  # no trailing newline in the original
    assert merged == other + "\n" + ours + "\n"
    again = sshsetup._merge_authorized_keys(merged, ours)
    assert again == merged and again.count("AAAAours") == 1
    # same key with a different comment is still the same key
    assert sshsetup._merge_authorized_keys(merged, "ssh-ed25519 AAAAours renamed") == merged


def test_sftp_quoting():
    assert sshsetup._q("/a b/c") == '"/a b/c"'
    assert sshsetup._q('we"ird\\x') == '"we\\"ird\\\\x"'


@posix_tools
def test_askpass_helper_prints_env_value(tmp_path):
    helper = tmp_path / "askpass.sh"
    helper.write_text(sshsetup._askpass_script())
    helper.chmod(0o700)
    secret = "pa ss\"w'ord$x\\n %s"
    out = subprocess.run([str(helper)], env={"FOTOTHIKI_ASKPASS": secret}, capture_output=True, text=True)
    assert out.stdout == secret  # exact: no newline, nothing expanded


def test_explain_messages():
    assert "identity" in sshsetup._explain("WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!")
    assert "identity" in sshsetup._explain("Host key verification failed.")
    assert "password" in sshsetup._explain("Permission denied (password).", password=True)
    assert "key" in sshsetup._explain("Permission denied (publickey).")
    assert "in time" in sshsetup._explain("ssh: connect to host x port 23: Operation timed out")
    assert "Cannot reach" in sshsetup._explain("Connection refused")
    assert "cannot be found" in sshsetup._explain("Could not resolve hostname x")


# ---------------------------------------------------------------------------
# Real ssh-keygen, no network
# ---------------------------------------------------------------------------
@needs_keygen
def test_ensure_key_creates_and_is_idempotent(target):
    pub = sshsetup.ensure_key(target.key_file)
    assert pub.startswith("ssh-ed25519 ") and "fotothiki@" in pub
    if sys.platform != "win32":  # Windows has no permission bits
        assert stat.S_IMODE(target.key_file.stat().st_mode) == 0o600
    before = target.key_file.read_bytes()
    assert sshsetup.ensure_key(target.key_file) == pub
    assert target.key_file.read_bytes() == before


@needs_keygen
def test_ensure_key_recreates_missing_public_file(target):
    pub = sshsetup.ensure_key(target.key_file)
    Path(str(target.key_file) + ".pub").unlink()
    assert sshsetup.ensure_key(target.key_file).split()[:2] == pub.split()[:2]


# ---------------------------------------------------------------------------
# Fake ssh tools on PATH: exercises the whole flow without a network
# ---------------------------------------------------------------------------
@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    log = tmp_path / "log"
    log.mkdir()
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    sftp = bindir / "sftp"
    sftp.write_text(
        "#!/bin/sh\n"
        'echo "$@" >> "$FAKE_LOG/args"\n'
        'echo "$SSH_ASKPASS" >> "$FAKE_LOG/askpass_path"\n'
        '[ -n "$SSH_ASKPASS" ] && "$SSH_ASKPASS" >> "$FAKE_LOG/pw" && echo >> "$FAKE_LOG/pw"\n'
        'echo "$SSH_ASKPASS_REQUIRE|$DISPLAY" >> "$FAKE_LOG/askenv"\n'
        'cat >> "$FAKE_LOG/batch"\n'
        'if [ -n "$FAKE_REMOTE_KEYS" ]; then\n'
        '  # emulate `-get .ssh/authorized_keys <local>`\n'
        '  printf "%s" "$FAKE_REMOTE_KEYS" > "$FAKE_GET_TARGET"\n'
        "fi\n"
        'echo "sftp> ls -1 ."; echo "dir/one"; echo "two"\n'
        "exit ${FAKE_EXIT:-0}\n"
    )
    sftp.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


@posix_tools
@needs_keygen
def test_install_key_fresh_account(target, fake_bin):
    sshsetup.install_key(target, "s3cret pw")
    batches = (fake_bin / "batch").read_text()
    pub = sshsetup.ensure_key(target.key_file)
    assert "-mkdir .ssh" in batches and "chmod 700 .ssh" in batches
    assert "\nget .ssh/authorized_keys" in batches  # not "-get": a failed download must stop the setup
    assert "put " in batches and "chmod 600 .ssh/authorized_keys" in batches
    assert (fake_bin / "pw").read_text().split("\n")[0] == "s3cret pw"
    askenv = (fake_bin / "askenv").read_text().strip().splitlines()[0]
    assert askenv.startswith("force|") and askenv != "force|"
    # the password never appears in any command line, and the helper dir is gone
    assert "s3cret" not in (fake_bin / "args").read_text()
    helper = Path((fake_bin / "askpass_path").read_text().splitlines()[0])
    assert not helper.exists() and not helper.parent.exists()
    assert pub  # key was created on the way


@posix_tools
@needs_keygen
def test_install_key_skips_second_run_when_present(target, fake_bin, monkeypatch):
    pub = sshsetup.ensure_key(target.key_file)
    # the fake `-get` writes into the temp dir the code picked: find it from the batch the fake saw
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text(
        "#!/bin/sh\n"
        'cat > "$FAKE_LOG/batch_$$"\n'
        'echo run >> "$FAKE_LOG/runs"\n'
        "local=$(sed -n 's/^get .ssh\\/authorized_keys \"\\(.*\\)\"$/\\1/p' \"$FAKE_LOG\"/batch_$$)\n"
        '[ -n "$local" ] && printf "%s\\n" "$FAKE_REMOTE_KEYS" > "$local"\n'
        "exit 0\n"
    )
    monkeypatch.setenv("FAKE_REMOTE_KEYS", "ssh-rsa AAAAother x\n" + pub)
    sshsetup.install_key(target, "pw")
    assert (fake_bin / "runs").read_text().count("run") == 1  # already there: nothing uploaded


@posix_tools
@needs_keygen
def test_install_key_reports_auth_failure(target, fake_bin, monkeypatch):
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text("#!/bin/sh\ncat >/dev/null\necho 'Permission denied (password).' >&2\nexit 255\n")
    with pytest.raises(SshError) as err:
        sshsetup.install_key(target, "bad")
    assert "password" in err.value.message


@posix_tools
def test_connection_and_listing(target, fake_bin, monkeypatch):
    sshsetup.test_connection(target)
    assert sshsetup.remote_listing(target) == ["one", "two"]  # echo line dropped, paths trimmed
    assert "pwd" in (fake_bin / "batch").read_text()
    assert "-i" in (fake_bin / "args").read_text()
    monkeypatch.setenv("FAKE_EXIT", "255")
    with pytest.raises(SshError):
        sshsetup.test_connection(target)


@posix_tools
def test_listing_missing_folder_is_empty(target, fake_bin):
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text('#!/bin/sh\ncat >/dev/null\necho "Can\'t ls: \\"/x\\" not found" >&2\nexit 1\n')
    assert sshsetup.remote_listing(target, "fotothiki-backup") == []


def _fake_scan(tmp_path, monkeypatch, target, key_file: str):
    """A fake ssh-keyscan on PATH that answers with the public key of ``key_file``; counts its runs. On Windows it is
    an .exe that ``_tool`` hands out in place of the system's OpenSSH one."""
    pub = sshsetup.ensure_key(tmp_path / key_file).split()
    bindir = tmp_path / ("scanbin-" + key_file)
    bindir.mkdir()
    scan = fake_program(
        bindir / "ssh-keyscan",
        sh=("#!/bin/sh\n"
            'echo run >> "$FAKE_SCANS"\n'
            f'echo "# {target.host}:23 SSH-2.0-x"\n'
            f'echo "{target.host} {pub[0]} {pub[1]}"\n'),
        py=("import os\n"
            "open(os.environ['FAKE_SCANS'], 'a').write('run\\n')\n"
            f"print('# {target.host}:23 SSH-2.0-x')\n"
            f"print('{target.host} {pub[0]} {pub[1]}')\n"),
    )
    _use_scan(monkeypatch, bindir, scan)
    monkeypatch.setenv("FAKE_SCANS", str(tmp_path / "scans"))
    return pub[1]


def _use_scan(monkeypatch, bindir, scan):
    if sys.platform == "win32":
        real = sshsetup._tool
        monkeypatch.setattr(sshsetup, "_tool", lambda name: str(scan) if name == "ssh-keyscan" else real(name))
    else:
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


def _scans(tmp_path) -> int:
    path = tmp_path / "scans"
    return path.read_text().count("run") if path.exists() else 0


@needs_keygen
def test_scan_host_key_saves_nothing(target, tmp_path, monkeypatch):
    _fake_scan(tmp_path, monkeypatch, target, "k1")
    target.known_hosts.write_text("[other.host]:23 ssh-ed25519 AAAAkeep\n")
    key = sshsetup.scan_host_key(target)
    assert key.fingerprint.startswith("SHA256:")
    assert key.line.startswith(f"[{target.host}]:23 ssh-ed25519 ")  # non-default port is bracketed
    assert target.known_hosts.read_text() == "[other.host]:23 ssh-ed25519 AAAAkeep\n"
    assert sshsetup.host_fingerprint(target) is None


@needs_keygen
def test_scan_host_key_nothing_returned(target, tmp_path, monkeypatch):
    bindir = tmp_path / "scanbin"
    bindir.mkdir()
    scan = fake_program(bindir / "ssh-keyscan", sh="#!/bin/sh\nexit 0\n", py="")
    _use_scan(monkeypatch, bindir, scan)
    with pytest.raises(SshError):
        sshsetup.scan_host_key(target)


@needs_keygen
def test_trust_replaces_only_this_hosts_line_and_forget_removes_only_it(target, tmp_path, monkeypatch):
    first = sshsetup.ensure_key(tmp_path / "ka").split()
    second = sshsetup.ensure_key(tmp_path / "kb").split()
    label = f"[{target.host}]:23"
    other = "[other.host]:23 ssh-ed25519 AAAAkeep"
    target.known_hosts.write_text(f"{other}\n{label} {first[0]} {first[1]}\n")
    new_key = sshsetup.HostKey(f"{label} {second[0]} {second[1]}", "SHA256:x")
    sshsetup.trust_host_key(target, new_key)
    lines = target.known_hosts.read_text().splitlines()
    assert lines == [other, new_key.line]  # replaced, not duplicated; the other host untouched
    sshsetup.forget_host_key(target)
    assert target.known_hosts.read_text().splitlines() == [other]
    assert sshsetup.host_fingerprint(target) is None
    sshsetup.forget_host_key(target)  # nothing to forget: no error
    with pytest.raises(SshError):  # a key for another host is never written under this one
        sshsetup.trust_host_key(target, sshsetup.HostKey("[else.host]:23 ssh-ed25519 AAAA", "SHA256:y"))


def test_forget_without_a_known_hosts_file_is_fine(target):
    assert not target.known_hosts.exists()
    sshsetup.forget_host_key(target)
    assert not target.known_hosts.exists()


@needs_keygen
def test_check_host_new_known_and_changed(target, tmp_path, monkeypatch):
    sshsetup.ensure_key(tmp_path / "k1")  # (made by _fake_scan)
    wanted = _fake_scan(tmp_path, monkeypatch, target, "k1")
    new = sshsetup.check_host(target)
    assert new.state == sshsetup.NEW and new.found.fingerprint.startswith("SHA256:") and new.saved == ""
    assert (new.host, new.port) == (target.host, 23) and not target.known_hosts.exists()  # nothing saved
    sshsetup.trust_host_key(target, new.found)
    known = sshsetup.check_host(target)
    assert known.state == sshsetup.KNOWN and known.saved == new.found.fingerprint and known.found is None
    assert _scans(tmp_path) == 1  # a known host is not scanned: ssh enforces the saved key
    # another key answers now
    _fake_scan(tmp_path, monkeypatch, target, "k2")
    changed = sshsetup.changed_check(target)
    assert changed.state == sshsetup.CHANGED
    assert changed.saved == new.found.fingerprint and changed.found.fingerprint != changed.saved
    assert wanted  # the first key's data is what stayed saved
    assert sshsetup.host_fingerprint(target) == new.found.fingerprint


@needs_keygen
def test_confirm_host_saves_the_shown_key_but_not_over_a_different_saved_one(target, tmp_path, monkeypatch):
    _fake_scan(tmp_path, monkeypatch, target, "k1")
    shown = sshsetup.scan_host_key(target)
    assert sshsetup.confirm_host(target, shown).state == sshsetup.KNOWN
    assert sshsetup.host_fingerprint(target) == shown.fingerprint
    _fake_scan(tmp_path, monkeypatch, target, "k2")
    other = sshsetup.scan_host_key(target)
    result = sshsetup.confirm_host(target, other)
    assert result.state == sshsetup.CHANGED and sshsetup.host_fingerprint(target) == shown.fingerprint


@posix_tools
@pytest.mark.parametrize("stderr", [
    "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!",
    "Host key verification failed.\r\nConnection closed",
])
def test_a_key_mismatch_raises_host_key_changed(target, fake_bin, monkeypatch, stderr):
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{stderr}' >&2\nexit 255\n")
    for call in (lambda: sshsetup.test_connection(target), lambda: sshsetup.remote_listing(target),
                 lambda: sshsetup.install_key(target, "pw")):
        with pytest.raises(sshsetup.HostKeyChanged) as caught:
            call()
        assert isinstance(caught.value, SshError) and "identity" in caught.value.message


@posix_tools
def test_other_failures_are_plain_ssh_errors(target, fake_bin):
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text("#!/bin/sh\ncat >/dev/null\necho 'Permission denied (publickey).' >&2\nexit 255\n")
    with pytest.raises(SshError) as caught:
        sshsetup.test_connection(target)
    assert not isinstance(caught.value, sshsetup.HostKeyChanged)


@pytest.mark.parametrize("text, expected", [
    ("storage.example.com", ("storage.example.com", 22)),
    ("  storage.example.com  ", ("storage.example.com", 22)),
    ("storage.example.com:23", ("storage.example.com", 23)),
    ("storage.example.com: 2222 ", ("storage.example.com", 2222)),
    ("10.0.0.5:65535", ("10.0.0.5", 65535)),
    ("[2001:db8::1]", ("2001:db8::1", 22)),
    ("[2001:db8::1]:23", ("2001:db8::1", 23)),
    ("2001:db8::1", ("2001:db8::1", 22)),  # a bare IPv6 address has no port
])
def test_split_server(text, expected):
    assert sshsetup.split_server(text) == expected


def test_split_server_default_port():
    assert sshsetup.split_server("h", 2200) == ("h", 2200) and sshsetup.split_server("h:22", 2200) == ("h", 22)


@pytest.mark.parametrize("text", ["", "  ", ":23", "h:", "h:abc", "h:0", "h:65536", "h:-1", "[::1", "[::1]x", "[]:22", "h:²"])
def test_split_server_refuses_what_is_not_an_address(text):
    with pytest.raises(ValueError) as caught:
        sshsetup.split_server(text)
    assert str(caught.value)


def test_format_server_shows_the_port_only_when_it_is_not_22():
    assert sshsetup.format_server("h", 22) == "h" and sshsetup.format_server("h", 23) == "h:23"
    assert sshsetup.format_server("::1", 22) == "[::1]" and sshsetup.format_server("::1", 2200) == "[::1]:2200"
    for text in ("h", "h:23", "[::1]", "[::1]:2200"):
        assert sshsetup.format_server(*sshsetup.split_server(text)) == text


def test_a_refused_key_is_its_own_error_and_a_refused_password_is_not():
    denied = "u@h: Permission denied (publickey,password)."
    assert isinstance(sshsetup._fail(denied), sshsetup.KeyNotAccepted)
    assert "this computer's key" in sshsetup._fail(denied).message and "storage box" not in sshsetup._fail(denied).message
    typed = sshsetup._fail(denied, password=True)
    assert type(typed) is SshError and "user name and password" in typed.message
    assert type(sshsetup._fail("connect to host h port 22: Connection refused")) is SshError


@posix_tools
@needs_keygen
def test_install_key_stops_when_the_existing_list_cannot_be_read(target, fake_bin):
    """Review #31: only "not found" may start a fresh authorized_keys; any other failure uploads nothing."""
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text(
        "#!/bin/sh\n"
        'cat >> "$FAKE_LOG/batch"\n'
        "echo 'remote open(\"/home/u/.ssh/authorized_keys\"): Permission denied' >&2\n"
        "exit 1\n"
    )
    with pytest.raises(SshError):
        sshsetup.install_key(target, "pw")
    assert "put " not in (fake_bin / "batch").read_text()


@posix_tools
@needs_keygen
def test_install_key_starts_a_new_list_when_the_file_is_not_there(target, fake_bin):
    script = fake_bin.parent / "fakebin" / "sftp"
    script.write_text(
        "#!/bin/sh\n"
        'cat >> "$FAKE_LOG/batch"\n'
        'if grep -q "^get " "$FAKE_LOG/batch" && ! grep -q "^put " "$FAKE_LOG/batch"; then\n'
        "  echo 'File \"/home/u/.ssh/authorized_keys\" not found.' >&2; exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    sshsetup.install_key(target, "pw")
    assert "put " in (fake_bin / "batch").read_text()


# ---------------------------------------------------------------------------
# Windows: OpenSSH's own tools, paths in forward slashes, the key's ACL
# ---------------------------------------------------------------------------
def test_on_windows_ssh_is_given_forward_slashes(target, monkeypatch):
    """ssh reads a backslash inside the quotes of an option as an escape; Windows OpenSSH reads either slash."""
    from pathlib import PureWindowsPath

    monkeypatch.setattr(sys, "platform", "win32")
    windows = SshTarget("h", "u", 22, PureWindowsPath("C:/Users/Some One/AppData/Roaming/Fotothiki/ssh/id_ed25519"),
                        PureWindowsPath("C:/Users/Some One/AppData/Roaming/Fotothiki/ssh/known_hosts"))
    opts = sshsetup.ssh_options(windows)
    assert opts[:2] == ["-i", "C:/Users/Some One/AppData/Roaming/Fotothiki/ssh/id_ed25519"]
    assert 'UserKnownHostsFile="C:/Users/Some One/AppData/Roaming/Fotothiki/ssh/known_hosts"' in opts
    assert not any("\\" in o for o in opts)
    monkeypatch.setattr(sys, "platform", "linux")
    assert sshsetup.ssh_options(target)[1] == str(target.key_file)  # elsewhere the path is untouched


def test_on_windows_the_systems_openssh_comes_before_any_other_ssh(tmp_path, monkeypatch):
    """A Git or PuTTY ssh further along PATH must never be the one that holds this app's key and known_hosts."""
    system = tmp_path / "Windows"
    (system / "System32" / "OpenSSH").mkdir(parents=True)
    for name in ("ssh", "ssh-keygen", "ssh-keyscan"):
        (system / "System32" / "OpenSSH" / f"{name}.exe").write_text("x")
    monkeypatch.setenv("SystemRoot", str(system))
    monkeypatch.setattr(sshsetup.shutil, "which", lambda name: f"C:/Git/usr/bin/{name}.exe")
    monkeypatch.setattr(sys, "platform", "win32")
    assert sshsetup.windows_openssh_dir() == system / "System32" / "OpenSSH"
    assert sshsetup._tool("ssh-keygen") == str(system / "System32" / "OpenSSH" / "ssh-keygen.exe")
    assert sshsetup.ssh_program() == str(system / "System32" / "OpenSSH" / "ssh.exe")
    assert sshsetup._tool("sftp") == "C:/Git/usr/bin/sftp.exe"  # not part of that folder here: PATH answers
    (system / "System32" / "OpenSSH" / "ssh.exe").unlink()
    assert sshsetup.windows_openssh_dir() is None and sshsetup.ssh_program() == "C:/Git/usr/bin/ssh.exe"
    monkeypatch.setattr(sys, "platform", "linux")
    assert sshsetup.ssh_program() == "ssh" and sshsetup._tool("ssh") == "C:/Git/usr/bin/ssh.exe"


def test_the_key_is_protected_only_on_windows(tmp_path, monkeypatch):
    key = tmp_path / "k"
    key.write_text("x")
    calls = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sshsetup.subprocess, "run", lambda *a, **k: calls.append(a) or None)
    assert sshsetup.protect_key(key) is True and calls == []  # POSIX: made 0600, nothing to do here


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is Windows' own")
def test_protect_key_leaves_the_key_to_the_current_user(tmp_path):
    key = tmp_path / "id_test"
    key.write_text("not a real key")
    assert sshsetup.protect_key(key) is True
    out = subprocess.run(["icacls", str(key)], capture_output=True, text=True).stdout
    users = [ln.replace(str(key), "").strip().split(":(")[0].split("\\")[-1].lower()
             for ln in out.splitlines() if ":(" in ln]
    assert users == [os.environ["USERNAME"].lower()]  # no inherited "Users", no "Everyone"
    assert sshsetup.protect_key(tmp_path / "missing") is False


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is Windows' own")
def test_a_key_made_by_the_app_is_protected_and_ssh_keygen_can_read_it(target):
    pub = sshsetup.ensure_key(target.key_file)
    out = subprocess.run(["icacls", str(target.key_file)], capture_output=True, text=True).stdout
    assert "Everyone" not in out and "BUILTIN\\Users" not in out and "Authenticated Users" not in out
    if shutil.which("ssh-keygen"):  # Windows OpenSSH refuses a key that others can read
        assert subprocess.check_output([sshsetup._tool("ssh-keygen"), "-y", "-f", str(target.key_file)],
                                       text=True).split()[:2] == pub.split()[:2]
