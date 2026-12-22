"""SSH setup without OpenSSH, using only the in-process loopback server."""
import logging
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import paramiko
import pytest

import sftp_fake
from fotothiki.core import sshsetup as ssh

PASSWORD = "secret-marker"


def _who_can_open(path) -> list[str]:
    """Windows: the accounts in the file's ACL, as ``icacls`` lists them, user names only and in lower case."""
    out = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
    names = []
    for line in out.splitlines():
        line = line.replace(str(path), "").strip()
        if ":(" in line:
            names.append(line.split(":(")[0].split("\\")[-1].lower())
    return names
TOOLS = ssh._tool


@pytest.fixture(autouse=True)
def no_tools(monkeypatch):
    monkeypatch.setattr(ssh, "_tool", lambda name: None)


class _Login(sftp_fake._Auth):
    def get_allowed_auths(self, username):
        return "publickey,password"

    def check_auth_password(self, username, password):
        self.fake.login_attempts += 1
        if username == self.fake.user and password == PASSWORD:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        self.fake.login_attempts += 1
        path = Path(self.fake.root) / ".ssh/authorized_keys"
        if username == self.fake.user and path.exists():
            for line in path.read_bytes().splitlines():
                if line.split()[:2] == [b"ssh-ed25519", key.get_base64().encode()]:
                    return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED


def _key(path):
    ssh.ensure_key(path)
    return paramiko.Ed25519Key.from_private_key_file(str(path))


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(sftp_fake, "_Auth", _Login)
    home = tmp_path / "home"
    home.mkdir()
    fake = sftp_fake.FakeSftp(home, None, user="marker-user", host_key=_key(tmp_path / "server"))
    try:
        yield fake, ssh.SshTarget("127.0.0.1", fake.user, fake.port)
    finally:
        fake.stop()


def test_create_and_reuse(tmp_path, monkeypatch):
    path = tmp_path / "identity"
    monkeypatch.setattr(ssh.socket, "gethostname", lambda: "phone.example")
    line = ssh.ensure_key(path)
    assert line.startswith("ssh-ed25519 ") and line.endswith(" fotothiki@phone")
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    else:  # Windows has no permission bits: the key is readable by the current user only (ACL)
        assert _who_can_open(path) == [os.environ["USERNAME"].lower()]
    before = path.read_bytes()
    path.with_suffix(".pub").unlink()
    monkeypatch.setattr(ssh.socket, "gethostname", lambda: "renamed")
    assert ssh.ensure_key(path) == line
    assert path.read_bytes() == before
    assert path.with_suffix(".pub").read_text() == line + "\n"
    if shutil.which("ssh-keygen"):  # Windows OpenSSH refuses a key file others can read: it must read this one
        assert subprocess.check_output(["ssh-keygen", "-y", "-f", path], text=True).strip() == line


def test_trust_and_change(server, tmp_path):
    fake, target = server
    ssh.ensure_key(target.key_file)
    check = ssh.check_host(target)
    assert check.state == ssh.NEW and not target.known_hosts.exists()
    assert check.found.line == f"[127.0.0.1]:{fake.port} ssh-ed25519 {fake.host_key.get_base64()}"
    assert check.found.fingerprint == fake.host_key.fingerprint
    with pytest.raises(ssh.SshError) as unknown:
        ssh.test_connection(target)
    assert type(unknown.value) is ssh.SshError
    ssh.confirm_host(target, check.found)
    assert ssh.check_host(target).state == ssh.KNOWN
    fake.host_key = _key(tmp_path / "replacement")
    with pytest.raises(ssh.HostKeyChanged):
        ssh.test_connection(target)
    with pytest.raises(ssh.HostKeyChanged):
        ssh.install_key(target, PASSWORD)
    assert fake.login_attempts == 0
    changed = ssh.changed_check(target)
    assert changed.state == ssh.CHANGED and changed.saved == check.found.fingerprint
    assert changed.found.fingerprint == fake.host_key.fingerprint
    ssh.forget_host_key(target)
    assert ssh.check_host(target).state == ssh.NEW


@pytest.mark.skipif(not all(map(shutil.which, ("ssh-keygen", "ssh-keyscan"))), reason="needs OpenSSH")
def test_interchange(server, monkeypatch):
    fake, target = server
    key = ssh.scan_host_key(target)
    ssh.trust_host_key(target, key)
    with monkeypatch.context() as desktop:
        desktop.setattr(ssh, "_tool", TOOLS)
        assert ssh.host_fingerprint(target) == key.fingerprint
        scanned = ssh.scan_host_key(target)
        assert scanned == key
        ssh.trust_host_key(target, scanned)
        line = ssh.ensure_key(target.key_file)
    assert ssh.host_fingerprint(target) == key.fingerprint
    assert ssh.ensure_key(target.key_file) == line
    ssh.install_key(target, PASSWORD)
    ssh.test_connection(target)


@pytest.mark.parametrize("old", [b"", b"# old\xff\r\nssh-rsa AAAAother somebody"])
def test_install_and_login(server, old, caplog):
    fake, target = server
    folder = Path(fake.root) / ".ssh"
    keys = folder / "authorized_keys"
    if old:
        folder.mkdir()
        keys.write_bytes(old)
    line = ssh.ensure_key(target.key_file)
    ssh.confirm_host(target, ssh.scan_host_key(target))
    caplog.set_level(logging.DEBUG, logger="paramiko.fotothiki")
    with pytest.raises(ssh.KeyNotAccepted) as refused:
        ssh.test_connection(target)
    with pytest.raises(ssh.SshError) as wrong:
        ssh.install_key(target, PASSWORD + "wrong")
    assert type(wrong.value) is ssh.SshError and "password" in wrong.value.message
    assert fake.login_attempts == 2
    ssh.install_key(target, PASSWORD)
    assert fake.login_attempts == 3
    ssh.test_connection(target)
    ssh.install_key(target, PASSWORD)
    if sys.platform != "win32":  # Windows has no permission bits
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    assert keys.read_bytes() == old + (b"\n" if old else b"") + line.encode() + b"\n"
    assert ssh.remote_listing(target, ".ssh") == ["authorized_keys"]
    assert ssh.remote_listing(target, "absent") == []
    for secret in (target.host, target.user, PASSWORD, line.split()[1], fake.host_key.get_base64()):
        assert secret not in str(refused.value) + str(wrong.value) + caplog.text


def test_storage_manager_and_connector_share_the_identity(server):
    from fotothiki import storagesync
    from fotothiki.core import storage_config as sc

    fake, target = server
    folder = Path(fake.root) / "library"
    folder.mkdir()
    (folder / "example.jpg").write_bytes(b"example")
    address = sc.SftpAddress(target.host, target.port, target.user, "library")
    cfg = sc.StorageConfig(kind=sc.KIND_SFTP, sftp=address)
    check = storagesync._prepare_sftp(cfg, PASSWORD)
    assert check.state == ssh.NEW and fake.login_attempts == 0
    ssh.confirm_host(target, check.found)
    assert storagesync._prepare_sftp(cfg, PASSWORD) is None
    storage = sc.open_storage(cfg)
    try:
        assert storage.stat("example.jpg").size == 7
    finally:
        storage.close()


def test_unreadable_authorized_keys_are_left_alone(server):
    fake, target = server
    keys = Path(fake.root) / ".ssh/authorized_keys"
    keys.parent.mkdir()
    keys.write_bytes(b"existing key\n")
    ssh.confirm_host(target, ssh.scan_host_key(target))
    fake.fail_with["open"] = paramiko.SFTP_PERMISSION_DENIED
    with pytest.raises(ssh.SshError, match="^The server connection failed[.]$"):
        ssh.install_key(target, PASSWORD)
    assert keys.read_bytes() == b"existing key\n"


def test_unexpected_diagnostic_is_private(server, monkeypatch, caplog):
    fake, target = server
    diagnostic = f"{target.destination} {PASSWORD} {fake.host_key.get_base64()}"

    def fail(*args, **kwargs):
        raise paramiko.SSHException(diagnostic)

    monkeypatch.setattr(paramiko.Transport, "start_client", fail)
    with pytest.raises(ssh.SshError) as error:
        ssh.scan_host_key(target)
    assert str(error.value) == "The server connection failed."
    assert diagnostic not in caplog.text
    assert ssh._explain(diagnostic) == "The server connection failed."
