"""Throwaway servers for the storage tests: a MinIO container for the S3 backend, an Apache ``mod_dav``
container for the WebDAV backend and an OpenSSH (``atmoz/sftp``) container for the SFTP backend.

``minio_server`` is a session fixture (import it into the test module that needs it). It starts one container on
127.0.0.1 with a random free port and made-up logins, creates one bucket, and stops the container at the end of the
session, and at exit of the process too, so a run that is killed politely leaves nothing behind. When Docker or a
MinIO image is not there, or the server is not ready within 60 seconds, every test that asks for it is skipped.

MinIO no longer publishes its images on Docker Hub; ``FOTOTHIKI_TEST_MINIO_IMAGE`` names another one, and
otherwise these are tried in turn (an image that is already on this computer is used without pulling).
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import pytest

SKIP_MESSAGE = "Docker with a MinIO image is needed for the S3 storage tests"
IMAGES = ("minio/minio", "quay.io/minio/minio", "bitnamilegacy/minio")
READY_SECONDS = 60
PULL_SECONDS = 300


@dataclass(frozen=True)
class MinioServer:
    endpoint: str
    bucket: str
    access_key: str
    secret_key: str
    image: str
    version: str
    container: str

    def storage(self, **kwargs):
        """An ``S3Storage`` on the bucket, with its own random prefix unless one is given."""
        from fotothiki.core.storage.s3 import S3Storage

        kwargs.setdefault("prefix", f"t-{secrets.token_hex(6)}")
        return S3Storage(self.endpoint, self.bucket, self.access_key, self.secret_key, **kwargs)


def _run(args: list[str], timeout: float = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _have_image(image: str) -> bool:
    result = _run(["docker", "image", "inspect", image])
    return result is not None and result.returncode == 0


def _find_image() -> str | None:
    wanted = os.environ.get("FOTOTHIKI_TEST_MINIO_IMAGE")
    for image in (wanted,) if wanted else IMAGES:
        if _have_image(image):
            return image
    for image in (wanted,) if wanted else IMAGES:
        result = _run(["docker", "pull", image], timeout=PULL_SECONDS)
        if result is not None and result.returncode == 0 and _have_image(image):
            return image
    return None


def _stop(name: str) -> None:
    _run(["docker", "stop", "-t", "2", name], timeout=60)
    _run(["docker", "rm", "-f", name], timeout=60)  # also when --rm had not run yet


def _ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/minio/health/ready", timeout=2) as answer:
            return answer.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _serving(name: str, port: int) -> bool:
    """The server is up for good: it answers, and it has printed its banner. (The Bitnami image starts MinIO once
    to set it up, stops it, and starts it again, so "answers" alone is too early.)"""
    if not _ready(port):
        return False
    logs = _run(["docker", "logs", name], timeout=30)
    return logs is not None and "API: http" in (logs.stdout + logs.stderr)


def _version(name: str, image: str) -> str:
    result = _run(["docker", "exec", name, "minio", "--version"])
    if result is not None and result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip().splitlines()[0]
    result = _run(["docker", "image", "inspect", image, "--format", "{{json .Config.Labels}}"])
    try:
        labels = json.loads(result.stdout) if result is not None else None
    except ValueError:
        labels = None
    return json.dumps(labels) if labels else image


@pytest.fixture(scope="session")
def minio_server():
    if shutil.which("docker") is None:
        pytest.skip(SKIP_MESSAGE)
    info = _run(["docker", "info"], timeout=30)
    if info is None or info.returncode != 0:
        pytest.skip(SKIP_MESSAGE)
    image = _find_image()
    if image is None:
        pytest.skip(SKIP_MESSAGE)
    name = f"fotothiki-test-minio-{secrets.token_hex(4)}"
    access_key = f"fotothiki-{secrets.token_hex(4)}"
    secret_key = secrets.token_urlsafe(18)
    port = _free_port()
    command = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:9000"]
    command += ["-e", f"MINIO_ROOT_USER={access_key}", "-e", f"MINIO_ROOT_PASSWORD={secret_key}", image]
    if "bitnami" not in image:
        command += ["server", "/data"]
    started = _run(command, timeout=120)
    if started is None or started.returncode != 0:
        pytest.skip(SKIP_MESSAGE)
    atexit.register(_stop, name)
    try:
        deadline = time.monotonic() + READY_SECONDS
        while not _serving(name, port):
            if time.monotonic() > deadline:
                pytest.skip(SKIP_MESSAGE)
            time.sleep(0.5)
        from fotothiki.core.storage.s3 import S3Storage

        endpoint = f"http://127.0.0.1:{port}"
        bucket = f"fotothiki-test-{secrets.token_hex(4)}"
        maker = S3Storage(endpoint, bucket, access_key, secret_key)
        made = False
        for _ in range(20):
            answer = maker._send("PUT", None)
            status = answer.status
            answer.peek()
            if status in (200, 409):
                made = True
                break
            time.sleep(0.5)
        maker.close()
        if not made:
            pytest.skip(SKIP_MESSAGE)
        yield MinioServer(endpoint, bucket, access_key, secret_key, image, _version(name, image), name)
    finally:
        _stop(name)


# WebDAV: Apache httpd with mod_dav

WEBDAV_SKIP_MESSAGE = "Docker with an Apache httpd image is needed for the WebDAV storage tests"
WEBDAV_IMAGES = ("httpd:2.4",)  # the Debian image: the Alpine one has no DBM driver, which mod_dav's locks need
WEBDAV_ROOT = "/dav"

_HTTPD_CONF = """\
ServerRoot "/usr/local/apache2"
Listen 80
ServerName localhost
LoadModule mpm_event_module modules/mod_mpm_event.so
LoadModule authn_file_module modules/mod_authn_file.so
LoadModule authn_core_module modules/mod_authn_core.so
LoadModule authz_core_module modules/mod_authz_core.so
LoadModule authz_user_module modules/mod_authz_user.so
LoadModule auth_basic_module modules/mod_auth_basic.so
LoadModule dav_module modules/mod_dav.so
LoadModule dav_fs_module modules/mod_dav_fs.so
LoadModule unixd_module modules/mod_unixd.so
LoadModule alias_module modules/mod_alias.so
LoadModule log_config_module modules/mod_log_config.so
LoadModule mime_module modules/mod_mime.so
User daemon
Group daemon
ErrorLog /proc/self/fd/2
LogLevel warn
Timeout 60
DavLockDB /dav-lock/DavLock
DavDepthInfinity Off
LimitXMLRequestBody 0
Alias /dav /dav
<Directory "/dav">
  Dav On
  AuthType Basic
  AuthName "test"
  AuthUserFile /conf/htpasswd
  Require valid-user
</Directory>
"""


@dataclass(frozen=True)
class WebDavServer:
    url: str  # the server's WebDAV root, no trailing slash
    user: str
    password: str
    image: str
    version: str
    container: str

    def make_folder(self, name: str) -> str:
        """A new folder directly under the root; its address."""
        address = f"{self.url}/{name}"
        request = urllib.request.Request(address, method="MKCOL", headers={"Authorization": self.authorization()})
        with urllib.request.urlopen(request, timeout=10) as answer:
            assert answer.status == 201
        return address

    def authorization(self, password: str | None = None) -> str:
        token = base64.b64encode(f"{self.user}:{password or self.password}".encode()).decode()
        return f"Basic {token}"

    def storage(self, **kwargs):
        """A ``WebDavStorage`` on its own new random folder of the server."""
        from fotothiki.core.storage.webdav import WebDavStorage

        return WebDavStorage(self.make_folder(f"t-{secrets.token_hex(6)}"), self.user, self.password, allow_plain_http=True, **kwargs)


def _dav_ready(port: int, user: str, password: str) -> bool:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{WEBDAV_ROOT}/",
        method="PROPFIND",
        headers={"Authorization": f"Basic {token}", "Depth": "0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as answer:
            return answer.status == 207
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _find_webdav_image() -> str | None:
    wanted = os.environ.get("FOTOTHIKI_TEST_WEBDAV_IMAGE")
    images = (wanted,) if wanted else WEBDAV_IMAGES
    for image in images:
        if _have_image(image):
            return image
    for image in images:
        result = _run(["docker", "pull", image], timeout=PULL_SECONDS)
        if result is not None and result.returncode == 0 and _have_image(image):
            return image
    return None


def _remove_tree(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(scope="session")
def webdav_server():
    if shutil.which("docker") is None:
        pytest.skip(WEBDAV_SKIP_MESSAGE)
    info = _run(["docker", "info"], timeout=30)
    if info is None or info.returncode != 0:
        pytest.skip(WEBDAV_SKIP_MESSAGE)
    image = _find_webdav_image()
    if image is None:
        pytest.skip(WEBDAV_SKIP_MESSAGE)
    user = f"fotothiki-{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(12)
    config = tempfile.mkdtemp(prefix="fotothiki-webdav-")
    atexit.register(_remove_tree, config)
    os.chmod(config, 0o755)  # the server's workers read these files as another user
    digest = base64.b64encode(hashlib.sha1(password.encode(), usedforsecurity=False).digest()).decode()
    with open(os.path.join(config, "htpasswd"), "w") as handle:
        handle.write(f"{user}:{{SHA}}{digest}\n")
    with open(os.path.join(config, "httpd.conf"), "w") as handle:
        handle.write(_HTTPD_CONF)
    for name in ("htpasswd", "httpd.conf"):
        os.chmod(os.path.join(config, name), stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    name = f"fotothiki-test-webdav-{secrets.token_hex(4)}"
    port = _free_port()
    script = (
        f"mkdir -p {WEBDAV_ROOT} /dav-lock && chown daemon:daemon {WEBDAV_ROOT} /dav-lock"
        " && exec httpd-foreground -f /conf/httpd.conf"
    )
    command = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:80"]
    command += ["-v", f"{config}:/conf:ro", "--entrypoint", "sh", image, "-c", script]
    started = _run(command, timeout=120)
    if started is None or started.returncode != 0:
        _remove_tree(config)
        pytest.skip(WEBDAV_SKIP_MESSAGE)
    atexit.register(_stop, name)
    try:
        deadline = time.monotonic() + READY_SECONDS
        while not _dav_ready(port, user, password):
            if time.monotonic() > deadline:
                pytest.skip(WEBDAV_SKIP_MESSAGE)
            time.sleep(0.3)
        result = _run(["docker", "exec", name, "httpd", "-v"])
        version = result.stdout.strip().splitlines()[0] if result is not None and result.stdout.strip() else image
        yield WebDavServer(f"http://127.0.0.1:{port}{WEBDAV_ROOT}", user, password, image, version, name)
    finally:
        _stop(name)
        _remove_tree(config)


# SFTP: OpenSSH in the atmoz/sftp image

SFTP_SKIP_MESSAGE = "Docker with the atmoz/sftp:alpine image is needed for the SFTP storage tests"
SFTP_IMAGE = "atmoz/sftp:alpine"  # never pulled here: the test is skipped when it is not on this computer
SFTP_HOME_FOLDER = "upload"  # the one folder of the user's chroot that the user may write in


@dataclass(frozen=True)
class SftpServer:
    host: str
    port: int
    user: str
    key_file: str  # the client's private key, made for this run
    known_hosts: str  # holds the server's own host key, asked of the server when it had started
    folder: str  # the server's folder (as the user sees it) that every test folder is made in
    image: str
    version: str
    container: str

    def connect(self):
        """A plain paramiko SFTP client logged in as the test user (for setting up and looking at the server)."""
        import paramiko

        client = paramiko.SSHClient()
        client.load_host_keys(self.known_hosts)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            self.host, self.port, username=self.user, pkey=paramiko.PKey.from_path(self.key_file),
            allow_agent=False, look_for_keys=False, timeout=10,
        )
        return client, client.open_sftp()

    def make_folder(self, name: str) -> str:
        """A new folder under the test folder; its path on the server."""
        path = f"{self.folder}/{name}"
        client, sftp = self.connect()
        try:
            sftp.mkdir(path)
        finally:
            client.close()
        return path

    def exec(self, command: str) -> str:
        """Run a shell command inside the container as root; its output."""
        result = _run(["docker", "exec", self.container, "sh", "-c", command], timeout=60)
        assert result is not None and result.returncode == 0, result.stderr if result else "docker exec failed"
        return result.stdout

    def disk_path(self, path: str) -> str:
        """Where a path of the user's chroot is inside the container."""
        return f"/home/{self.user}{path}"

    def storage(self, **kwargs):
        """An ``SftpStorage`` on its own new random folder of the server."""
        from fotothiki.core.storage.sftp import SftpStorage

        folder = self.make_folder(f"t-{secrets.token_hex(6)}")
        return SftpStorage(self.host, self.port, self.user, folder, self.key_file, self.known_hosts, **kwargs)


def _sftp_up(host: str, port: int, key_file: str, known_hosts: str, user: str) -> bool:
    import paramiko

    client = paramiko.SSHClient()
    try:
        client.load_host_keys(known_hosts)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            host, port, username=user, pkey=paramiko.PKey.from_path(key_file),
            allow_agent=False, look_for_keys=False, timeout=3, banner_timeout=3, auth_timeout=3,
        )
        sftp = client.open_sftp()
        sftp.listdir(f"/{SFTP_HOME_FOLDER}")
        return True
    except Exception:
        return False
    finally:
        client.close()


def _host_key_line(host: str, port: int, path: str) -> bool:
    """Ask the server for its host key and write it to a known_hosts file."""
    import paramiko

    try:
        with socket.create_connection((host, port), timeout=3) as sock:
            transport = paramiko.Transport(sock)
            try:
                transport.start_client(timeout=5)
                key = transport.get_remote_server_key()
            finally:
                transport.close()
    except Exception:
        return False
    keys = paramiko.HostKeys()
    keys.add(f"[{host}]:{port}", key.get_name(), key)
    keys.save(path)
    return True


@pytest.fixture(scope="session")
def sftp_server():
    if shutil.which("docker") is None:
        pytest.skip(SFTP_SKIP_MESSAGE)
    info = _run(["docker", "info"], timeout=30)
    if info is None or info.returncode != 0 or not _have_image(SFTP_IMAGE):
        pytest.skip(SFTP_SKIP_MESSAGE)
    import paramiko

    user = f"fotothiki-{secrets.token_hex(3)}"
    config = tempfile.mkdtemp(prefix="fotothiki-sftp-")
    atexit.register(_remove_tree, config)
    os.chmod(config, 0o755)  # the container reads the public key as another user
    key = paramiko.RSAKey.generate(2048)
    key_file = os.path.join(config, "client-key")
    key.write_private_key_file(key_file)
    public = os.path.join(config, "client-key.pub")
    with open(public, "w") as handle:
        handle.write(f"{key.get_name()} {key.get_base64()} test\n")
    os.chmod(public, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    known_hosts = os.path.join(config, "known_hosts")
    name = f"fotothiki-test-sftp-{secrets.token_hex(4)}"
    port = _free_port()
    command = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:22"]
    command += ["-v", f"{public}:/home/{user}/.ssh/keys/client-key.pub:ro", SFTP_IMAGE, f"{user}::1001:100:{SFTP_HOME_FOLDER}"]
    started = _run(command, timeout=120)
    if started is None or started.returncode != 0:
        _remove_tree(config)
        pytest.skip(SFTP_SKIP_MESSAGE)
    atexit.register(_stop, name)
    try:
        deadline = time.monotonic() + READY_SECONDS
        while not (
            _host_key_line("127.0.0.1", port, known_hosts) and _sftp_up("127.0.0.1", port, key_file, known_hosts, user)
        ):
            if time.monotonic() > deadline:
                pytest.skip(SFTP_SKIP_MESSAGE)
            time.sleep(0.3)
        result = _run(["docker", "exec", name, "sshd", "-V"])
        text = ((result.stdout + result.stderr) if result is not None else "").strip()
        version = text.splitlines()[0] if text else SFTP_IMAGE
        yield SftpServer("127.0.0.1", port, user, key_file, known_hosts, f"/{SFTP_HOME_FOLDER}", SFTP_IMAGE, version, name)
    finally:
        _stop(name)
        _remove_tree(config)
