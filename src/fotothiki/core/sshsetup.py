"""The app's own SSH identity for a server (backup storage, or another computer for Sync). No Qt here.

A separate key and ``known_hosts`` live in ``<config>/ssh`` so the user's own ``~/.ssh`` is never read or
changed. The account's password is used once, through ``SSH_ASKPASS`` or Paramiko, to install the public key;
after that every connection (including restic's) uses the key only.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .paths import config_dir
from .proc import hidden_window, system_env
from . import fsutil

TIMEOUT = 60  # seconds for any single ssh/sftp/keygen call
_AUTHORIZED_KEYS = ".ssh/authorized_keys"
DEFAULT_PORT = 22  # the usual SSH port; a server that uses another is written ``host:port``


class SshError(Exception):
    """A failure with a short sentence fit to show the user in ``.message``."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class KeyNotAccepted(SshError):
    """The server refused this computer's key (and the key-only login was what was tried)."""


class HostKeyChanged(SshError):
    """ssh refused the connection because the host's key is not the one saved. Nothing was sent."""


@dataclass(frozen=True)
class HostKey:
    """A host key as the server offered it. Unverified: only to be shown and, after the user confirms, saved."""

    line: str  # the known_hosts line, with this app's host label
    fingerprint: str  # "SHA256:..."


KNOWN, NEW, CHANGED = "known", "new", "changed"


@dataclass(frozen=True)
class HostCheck:
    """Where a host stands: ``known`` (a key is saved; ssh checks it), ``new`` (nothing saved; ``found`` is what
    answered) or ``changed`` (``saved`` is the saved fingerprint, ``found`` what answers now, None if unreadable)."""

    state: str
    host: str
    port: int
    saved: str = ""
    found: HostKey | None = None


def split_server(text: str, default_port: int = DEFAULT_PORT) -> tuple[str, int]:
    """Split what the user typed into ``(host, port)``: ``host``, ``host:port``, ``[v6addr]`` or ``[v6addr]:port``.

    A bare IPv6 address (several colons, no brackets) is a host without a port. Raises ``ValueError`` with a
    sentence fit to show when the host is empty or the port is not a number from 1 to 65535."""
    text = text.strip()
    port_text: str | None = None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise ValueError("The server address is not complete.")
        host, rest = text[1:end], text[end + 1:]
        if rest.startswith(":"):
            port_text = rest[1:]
        elif rest:
            raise ValueError("The server address is not valid.")
    elif text.count(":") == 1:
        host, port_text = text.split(":")
    else:
        host = text
    host = host.strip()
    if not host:
        raise ValueError("Enter the server's address.")
    if port_text is None:
        return host, default_port
    port_text = port_text.strip()
    if not (port_text.isascii() and port_text.isdigit() and 1 <= int(port_text) <= 65535):
        raise ValueError("The port must be a number from 1 to 65535.")
    return host, int(port_text)


def format_server(host: str, port: int, default_port: int = DEFAULT_PORT) -> str:
    """The inverse of ``split_server``: the port is written only when it is not the usual one."""
    shown = f"[{host}]" if ":" in host else host
    return shown if port == default_port else f"{shown}:{port}"


def ssh_dir() -> Path:
    """``<config>/ssh``, created private (0700)."""
    path = config_dir() / "ssh"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _default_key() -> Path:
    return ssh_dir() / "id_ed25519"


def _default_known_hosts() -> Path:
    return ssh_dir() / "known_hosts"


@dataclass(frozen=True)
class SshTarget:
    host: str
    user: str
    port: int = DEFAULT_PORT
    key_file: Path = field(default_factory=_default_key)
    known_hosts: Path = field(default_factory=_default_known_hosts)

    @property
    def destination(self) -> str:
        return f"{self.user}@{self.host}"


# ---------------------------------------------------------------------------
# Pure helpers (no process, no disk): easy to test
# ---------------------------------------------------------------------------
def _ssh_path(path: Path) -> str:
    """A path as ssh is given it. On Windows with forward slashes: ssh reads a backslash inside the quotes of an
    option as an escape, and Windows OpenSSH reads either slash as a separator."""
    return path.as_posix() if sys.platform == "win32" else str(path)


def _known_hosts_option(target: SshTarget) -> str:
    # ssh splits this option's value on spaces (it may list several files), and on macOS the settings
    # folder is under "Application Support", so the path has to be quoted inside the value.
    return f'UserKnownHostsFile="{_ssh_path(target.known_hosts)}"'


def ssh_options(target: SshTarget, *, batch: bool = True) -> list[str]:
    """Options shared by sftp and restic's ssh: our key only, our known_hosts, no prompts."""
    return [
        "-i", _ssh_path(target.key_file),
        "-o", "IdentitiesOnly=yes",
        "-o", _known_hosts_option(target),
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"BatchMode={'yes' if batch else 'no'}",
        "-o", "ConnectTimeout=20",
        "-o", "ServerAliveInterval=60",
        "-o", "ServerAliveCountMax=3",
    ]  # fmt: skip


def _sftp_command(target: SshTarget, *, password_login: bool) -> list[str]:
    """The sftp command line; commands are read from stdin (``-b -``)."""
    if password_login:
        # `sftp -b` turns BatchMode on, which disables password login, and the first -o value wins,
        # so BatchMode=no must come before -b.
        argv = [
            "sftp",
            "-o", "BatchMode=no",
            "-o", "PreferredAuthentications=password",
            "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1",
            "-o", _known_hosts_option(target),
            "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=20",
        ]  # fmt: skip
    else:
        argv = ["sftp", *ssh_options(target, batch=True)]
    return [*argv, "-P", str(target.port), "-b", "-", target.destination]


def _merge_authorized_keys(existing: str, public_key: str) -> str:
    """``existing`` with ``public_key`` appended unless already present; other lines are kept as they are."""
    lines = existing.splitlines()
    new = public_key.strip()
    ident = new.split()[:2]  # key type and data; the comment may differ
    for line in lines:
        if line.split()[:2] == ident:
            return existing if existing.endswith("\n") or not existing else existing + "\n"
    separator = "" if not existing or existing.endswith("\n") else "\n"
    return existing + separator + new + "\n"


def _q(path: str | Path) -> str:
    """Quote a path for an sftp batch line."""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _host_label(target: SshTarget) -> str:
    """How known_hosts names the host: bare on port 22, ``[host]:port`` otherwise."""
    return target.host if target.port == 22 else f"[{target.host}]:{target.port}"


def _askpass_script() -> str:
    return "#!/bin/sh\nprintf '%s' \"$FOTOTHIKI_ASKPASS\"\n"


def _is_key_mismatch(stderr: str) -> bool:
    low = stderr.lower()
    return "remote host identification has changed" in low or "host key verification failed" in low


def _is_denied(stderr: str) -> bool:
    low = stderr.lower()
    return "permission denied" in low or "authentication failed" in low


def _fail(stderr: str, *, password: bool = False) -> SshError:
    """The exception for a failed ssh/sftp run: ``HostKeyChanged`` for a key mismatch, ``KeyNotAccepted`` when
    the key was refused, else ``SshError``."""
    if _is_key_mismatch(stderr):
        cls: type[SshError] = HostKeyChanged
    elif _is_denied(stderr) and not password:
        cls = KeyNotAccepted
    else:
        cls = SshError
    return cls(_explain(stderr, password=password))


def _explain(stderr: str, *, password: bool = False) -> str:
    """Turn ssh/sftp's complaint into a sentence for the user."""
    low = stderr.lower()
    if _is_key_mismatch(stderr):
        return "The server's identity does not match the one saved earlier. Nothing was sent."
    if _is_denied(stderr):
        if password:
            return "The server did not accept that user name and password."
        return "The server did not accept this computer's key. Install the key again."
    if "timed out" in low or "timeout" in low:
        return "The server did not answer in time."
    if any(s in low for s in ("could not resolve", "name or service not known", "nodename nor servname")):
        return "That server name cannot be found. Check the address."
    if any(s in low for s in ("connection refused", "no route", "network is unreachable", "connection closed",
                              "connection reset", "unreachable")):
        return "Cannot reach the server. Check the network connection and the port."
    return "The server connection failed."


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------
def windows_openssh_dir() -> Path | None:
    """Windows' own OpenSSH (an optional feature that is on by default). Looked at before PATH: a Git or PuTTY
    ``ssh`` further along it must never be the one that holds this app's key and known_hosts."""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    folder = Path(root) / "System32" / "OpenSSH"
    return folder if (folder / "ssh.exe").is_file() else None


def _tool(name: str) -> str | None:
    if sys.platform == "win32":
        folder = windows_openssh_dir()
        if folder is not None and (folder / f"{name}.exe").is_file():
            return str(folder / f"{name}.exe")
    return shutil.which(name)


def ssh_program() -> str:
    """The ``ssh`` to start: Windows' own OpenSSH on Windows, else whatever ``ssh`` PATH finds."""
    return (_tool("ssh") or "ssh") if sys.platform == "win32" else "ssh"


def _cli_sftp() -> bool:
    """Whether the ``sftp`` program is used. Never on Windows: its password helper is a shell script, so the
    in-process client (paramiko) does the same work there."""
    return sys.platform != "win32" and bool(_tool("sftp"))


def _run(
    argv: list[str],
    *,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    executable = _tool(argv[0])
    if not executable:
        raise SshError(f"OpenSSH is not installed ({argv[0]} not found).")
    argv = [executable, *argv[1:]]
    try:
        return subprocess.run(
            argv,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env=env if env is not None else system_env(),
            **hidden_window(),
        )
    except subprocess.TimeoutExpired:
        raise SshError("The server did not answer in time.") from None
    except OSError:
        raise SshError(f"Could not run {Path(argv[0]).name}.") from None


def _short_hostname() -> str:
    return socket.gethostname().split(".")[0] or "computer"


def _openssh_comment(pem: bytes, comment: str | None = None) -> str | bytes:
    """Read or set the comment in an unencrypted Ed25519 key. Cryptography writes it empty
    and discards it on load, but ssh-keygen -y takes the comment from the private file."""
    from paramiko import Message

    header, *body, footer = pem.splitlines()
    raw = base64.b64decode(b"".join(body))
    envelope = Message(raw)
    if envelope.get_bytes(15) != b"openssh-key-v1\0" or envelope.get_string() != b"none":
        raise ValueError
    envelope.get_string()  # KDF
    envelope.get_string()  # KDF options
    if envelope.get_int() != 1:
        raise ValueError
    envelope.get_string()  # public key
    prefix = envelope.get_so_far()
    private = Message(envelope.get_string())
    private.get_bytes(8)  # two check integers
    if private.get_string() != b"ssh-ed25519":
        raise ValueError
    private.get_string()  # public bytes
    private.get_string()  # private bytes
    if comment is None:
        return private.get_string().decode()
    data = private.get_so_far() + Message().add_string(comment).asbytes()
    data += bytes(range(1, 1 + (-len(data) % 8)))
    encoded = base64.encodebytes(prefix + Message().add_string(data).asbytes())
    return header + b"\n" + encoded + footer + b"\n"


def _python_key(key_file: Path, pub: Path) -> str:
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    creating = not key_file.exists()
    try:
        if creating:
            key = Ed25519PrivateKey.generate()
            comment = f"fotothiki@{_short_hostname()}"
            pem = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, ser.NoEncryption())
            contents = _openssh_comment(pem, comment)
            with os.fdopen(os.open(key_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY | fsutil.O_BINARY, 0o600), "wb") as stream:
                stream.write(contents)
        else:
            pem = key_file.read_bytes()
            key = ser.load_ssh_private_key(pem, password=None)
            comment = _openssh_comment(pem)
        public = key.public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH)
        line = f"{public.decode()} {comment}".rstrip()
        if not pub.exists() or pub.read_bytes().strip() != line.encode():
            pub.write_text(line + "\n", encoding="utf-8", newline="\n")
        return line
    except Exception:
        raise SshError("Could not create the SSH key." if creating else "Could not read the SSH key.") from None


def protect_key(key_file: Path) -> bool:
    """Windows: leave the key file readable by the current user only (``icacls``), which is what Windows
    OpenSSH insists on (it refuses a key that others can read). The POSIX counterpart is the 0600 it is made
    with. True when the file is as private as that; False when it could not be done (then ssh says so itself)."""
    if sys.platform != "win32":
        return True
    name = os.environ.get("USERNAME")
    if not name or not key_file.exists():
        return False
    domain = os.environ.get("USERDOMAIN")
    account = f"{domain}\\{name}" if domain else name
    try:
        proc = subprocess.run(
            ["icacls", str(key_file), "/inheritance:r", "/grant:r", f"{account}:F"],
            capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL, env=system_env(),
            **hidden_window(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def ensure_key(key_file: Path) -> str:
    """Create an ed25519 key without passphrase if missing; return the public key line."""
    line = _ensure_key(key_file)
    protect_key(key_file)
    return line


def _ensure_key(key_file: Path) -> str:
    pub = Path(str(key_file) + ".pub")
    if not key_file.parent.exists():
        key_file.parent.mkdir(parents=True, mode=0o700)  # private from the start; ssh-keygen makes the key 0600
    if not _tool("ssh-keygen"):
        return _python_key(key_file, pub)
    if not key_file.exists():
        proc = _run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", f"fotothiki@{_short_hostname()}", "-q",
             "-f", str(key_file)]
        )  # fmt: skip
        if proc.returncode != 0 or not key_file.exists():
            raise SshError("Could not create the SSH key.")
    if not pub.exists():
        proc = _run(["ssh-keygen", "-y", "-f", str(key_file)])
        if proc.returncode != 0 or not proc.stdout.strip():
            raise SshError("Could not read the SSH key.")
        pub.write_text(proc.stdout.strip() + "\n", encoding="utf-8", newline="\n")
    return pub.read_text(encoding="utf-8").strip()


def _fingerprint(lines: list[str]) -> str:
    if not _tool("ssh-keygen"):
        from cryptography.hazmat.primitives.serialization import load_ssh_public_key

        try:
            _, kind, data, *_ = lines[0].split()
            load_ssh_public_key(f"{kind} {data}".encode())
            digest = hashlib.sha256(base64.b64decode(data, validate=True)).digest()
            return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
        except Exception:
            raise SshError("Could not read the server's host key.") from None
    proc = _run(["ssh-keygen", "-l", "-f", "-"], stdin="\n".join(lines) + "\n")
    parts = proc.stdout.split()
    if proc.returncode != 0 or len(parts) < 2 or not parts[1].startswith("SHA256:"):
        raise SshError("Could not read the server's host key.")
    return parts[1]


def _host_lines(target: SshTarget) -> list[str]:
    try:
        text = target.known_hosts.read_text(encoding="utf-8")
    except OSError:
        return []
    label = _host_label(target)
    return [ln for ln in text.splitlines() if ln.split(" ", 1)[0].split(",")[0] == label]


def host_fingerprint(target: SshTarget) -> str | None:
    """The fingerprint already stored for this host, or None."""
    lines = _host_lines(target)
    return _fingerprint(lines[:1]) if lines else None


def _same_host(line: str, label: str) -> bool:
    return line.split(" ", 1)[0].split(",")[0] == label


def _write_known_hosts(target: SshTarget, lines: list[str]) -> None:
    target.known_hosts.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.known_hosts.with_name(target.known_hosts.name + ".tmp")
    tmp.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8", newline="\n")
    fsutil.replace(tmp, target.known_hosts)


def _other_hosts(target: SshTarget) -> list[str]:
    try:
        old = target.known_hosts.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    label = _host_label(target)
    return [ln for ln in old if ln.strip() and not _same_host(ln, label)]


@contextmanager
def _transport(target: SshTarget):
    """Negotiate only the host key type we save. Never expose a library or server diagnostic."""
    import paramiko

    log = logging.getLogger("paramiko.fotothiki")
    log.propagate = False
    if not log.handlers:
        log.addHandler(logging.NullHandler())
    try:
        with socket.create_connection((target.host, target.port), timeout=15) as sock:
            with paramiko.Transport(sock) as transport:
                transport.set_log_channel(log.name)
                transport.get_security_options().key_types = ("ssh-ed25519",)
                transport.banner_timeout = transport.handshake_timeout = 15
                transport.auth_timeout = transport.channel_timeout = TIMEOUT
                transport.start_client(timeout=15)
                yield transport
    except SshError:
        raise
    except paramiko.ssh_exception.IncompatiblePeer:
        raise SshError("The server gave no host key.") from None
    except socket.gaierror:
        raise _fail("could not resolve") from None
    except TimeoutError:
        raise _fail("timed out") from None
    except (ConnectionError, EOFError):
        raise _fail("connection closed") from None
    except Exception:
        raise _fail("") from None


@contextmanager
def _session(target: SshTarget, password: str | None = None):
    import paramiko

    with _transport(target) as transport:
        remote = transport.get_remote_server_key()
        saved = _host_lines(target)
        if not saved:
            raise SshError("The server's identity has not been confirmed.")
        if saved[0].split()[1:3] != [remote.get_name(), remote.get_base64()]:
            raise _fail("host key verification failed")
        try:
            if password is None:
                try:
                    key = paramiko.Ed25519Key.from_private_key_file(str(target.key_file))
                except Exception:
                    raise SshError("Could not read the SSH key.") from None
                transport.auth_publickey(target.user, key)
            else:
                transport.auth_password(target.user, password, fallback=False)
            if not transport.is_authenticated():
                raise paramiko.AuthenticationException()
        except paramiko.AuthenticationException:
            raise _fail("permission denied", password=password is not None) from None
        with transport.open_sftp_client() as client:
            client.get_channel().settimeout(TIMEOUT)
            yield client


def scan_host_key(target: SshTarget) -> HostKey:
    """Ask the server for its ed25519 host key. Saves nothing: the answer is unverified."""
    if not _tool("ssh-keyscan"):
        with _transport(target) as transport:
            key = transport.get_remote_server_key()
            line = f"{_host_label(target)} {key.get_name()} {key.get_base64()}"
        return HostKey(line, _fingerprint([line]))
    proc = _run(["ssh-keyscan", "-T", "15", "-p", str(target.port), "-t", "ed25519", target.host])
    label = _host_label(target)
    found = [
        label + " " + ln.split(" ", 1)[1]
        for ln in proc.stdout.splitlines()
        if ln.strip() and not ln.startswith("#") and " " in ln
    ]
    if not found:
        raise SshError(_explain(proc.stderr) if proc.stderr.strip() else "The server gave no host key.")
    return HostKey(found[0], _fingerprint(found[:1]))


def trust_host_key(target: SshTarget, key: HostKey) -> None:
    """Save ``key`` as this host's key, replacing any line saved for the same host. Call only after the user
    confirmed the fingerprint."""
    label = _host_label(target)
    if not _same_host(key.line, label):
        raise SshError("That key is for another host.")
    _write_known_hosts(target, [*_other_hosts(target), key.line])


def forget_host_key(target: SshTarget) -> None:
    """Remove the saved key of this host only; other hosts stay."""
    if not target.known_hosts.exists():
        return
    _write_known_hosts(target, _other_hosts(target))


def check_host(target: SshTarget) -> HostCheck:
    """``known`` when a key is saved (nothing is fetched: ssh enforces it), else ``new`` with the scanned key."""
    saved = host_fingerprint(target)
    if saved:
        return HostCheck(KNOWN, target.host, target.port, saved)
    return HostCheck(NEW, target.host, target.port, "", scan_host_key(target))


def changed_check(target: SshTarget) -> HostCheck:
    """After ``HostKeyChanged``: what to show. Scans for the key answering now; if that fails only the saved one
    is known. With no saved key at all it is ``new`` (or an error if the scan fails)."""
    saved = host_fingerprint(target) or ""
    try:
        found: HostKey | None = scan_host_key(target)
    except SshError:
        if not saved:
            raise
        found = None
    if not saved:
        return HostCheck(NEW, target.host, target.port, "", found)
    return HostCheck(CHANGED, target.host, target.port, saved, found)


def confirm_host(target: SshTarget, key: HostKey) -> HostCheck:
    """The user confirmed ``key`` (the one that was shown). Saves it unless a different key is saved already,
    which is reported as ``changed`` and left alone."""
    saved = host_fingerprint(target)
    if saved and saved != key.fingerprint:
        return HostCheck(CHANGED, target.host, target.port, saved, key)
    trust_host_key(target, key)
    return HostCheck(KNOWN, target.host, target.port, key.fingerprint)


def _sftp(
    target: SshTarget, batch: str, *, password: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run an sftp batch. With ``password`` the login goes through a throwaway SSH_ASKPASS helper."""
    argv = _sftp_command(target, password_login=password is not None)
    if password is None:
        return _run(argv, stdin=batch)
    tmpdir = Path(tempfile.mkdtemp(prefix="fotothiki-askpass-"))
    try:
        os.chmod(tmpdir, 0o700)
        helper = tmpdir / "askpass.sh"
        helper.write_text(_askpass_script(), encoding="utf-8", newline="\n")
        os.chmod(helper, 0o700)
        env = system_env()
        env.update(
            SSH_ASKPASS=str(helper),
            SSH_ASKPASS_REQUIRE="force",
            FOTOTHIKI_ASKPASS=password,
        )
        env.setdefault("DISPLAY", "fotothiki:0")  # older ssh only uses SSH_ASKPASS when DISPLAY is set
        return _run(argv, stdin=batch, env=env)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def install_key(target: SshTarget, password: str) -> None:
    """Add our public key to the server's ``.ssh/authorized_keys``, keeping any other keys there."""
    public_key = ensure_key(target.key_file)
    if not _cli_sftp():
        with _session(target, password) as client:
            try:
                client.stat(".ssh")
            except FileNotFoundError:
                client.mkdir(".ssh", mode=0o700)
            client.chmod(".ssh", 0o700)
            try:
                with client.open(_AUTHORIZED_KEYS, "rb") as stream:
                    existing = stream.read().decode("utf-8", "surrogateescape")
            except FileNotFoundError:
                existing = ""
            merged = _merge_authorized_keys(existing, public_key)
            if merged != existing:
                # Append only. A failed write must never truncate someone else's keys.
                addition = merged[len(existing):]
                with client.open(_AUTHORIZED_KEYS, "ab") as stream:
                    stream.write(addition.encode())
            client.chmod(_AUTHORIZED_KEYS, 0o600)
        return
    work = Path(tempfile.mkdtemp(prefix="fotothiki-keys-"))
    try:
        os.chmod(work, 0o700)
        local = work / "authorized_keys"
        # Leading "-" ignores errors only for mkdir (the folder may exist already). The download is not
        # ignored: only "the file is not there" may start a fresh list, any other failure must stop here,
        # or the upload below would replace keys we could not read.
        first = _sftp(
            target,
            f"-mkdir .ssh\nchmod 700 .ssh\nget {_AUTHORIZED_KEYS} {_q(local)}\n",
            password=password,
        )
        if first.returncode != 0:
            low = first.stderr.lower()
            if local.exists() or not ("not found" in low or "no such file" in low):
                raise _fail(first.stderr, password=True)
            existing = ""
        else:
            existing = local.read_text(encoding="utf-8", errors="surrogateescape") if local.exists() else ""
        merged = _merge_authorized_keys(existing, public_key)
        if merged == existing:
            return
        local.write_text(merged, encoding="utf-8", errors="surrogateescape", newline="\n")
        second = _sftp(
            target,
            f"put {_q(local)} {_AUTHORIZED_KEYS}\nchmod 600 {_AUTHORIZED_KEYS}\n",
            password=password,
        )
        if second.returncode != 0:
            raise _fail(second.stderr, password=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_connection(target: SshTarget) -> None:
    """Log in with the key only; raises SshError saying what is wrong."""
    if not _cli_sftp():
        with _session(target) as client:
            client.normalize(".")
        return
    proc = _sftp(target, "pwd\n")
    if proc.returncode != 0:
        raise _fail(proc.stderr)


# pytest would otherwise try to collect this function when it is imported into a test module.
test_connection.__test__ = False  # type: ignore[attr-defined]


def remote_listing(target: SshTarget, path: str = ".") -> list[str]:
    """Names inside a remote folder; empty if the folder does not exist."""
    if not _cli_sftp():
        with _session(target) as client:
            try:
                return client.listdir(path)
            except FileNotFoundError:
                return []
    proc = _sftp(target, f"ls -1 {_q(path)}\n")
    if proc.returncode != 0:
        low = proc.stderr.lower()
        if "not found" in low or "no such file" in low:
            return []
        raise _fail(proc.stderr)
    names = []
    for line in proc.stdout.splitlines():
        line = line.rstrip()
        if not line or line.startswith("sftp>"):  # batch mode echoes each command
            continue
        names.append(line.rsplit("/", 1)[-1])
    return names


__all__ = [
    "CHANGED",
    "KNOWN",
    "NEW",
    "HostCheck",
    "HostKey",
    "DEFAULT_PORT",
    "HostKeyChanged",
    "KeyNotAccepted",
    "SshError",
    "SshTarget",
    "changed_check",
    "check_host",
    "confirm_host",
    "ensure_key",
    "forget_host_key",
    "format_server",
    "host_fingerprint",
    "install_key",
    "remote_listing",
    "scan_host_key",
    "split_server",
    "ssh_dir",
    "ssh_options",
    "test_connection",
    "trust_host_key",
]
