"""A small SFTP server inside the test process, for what a real OpenSSH cannot be made to do on request: drop the
connection after so many bytes of an upload or at the Nth request, overwrite on a plain rename, not offer
``posix-rename``, fail a call with a plain failure, or present another host key. It works on the real files of a
folder (so a symbolic link in it is a real link) and listens on 127.0.0.1 only. Only paths inside the folder it was
given are served; everything else is answered with "permission denied".

Not a model of OpenSSH: just enough SFTP for ``SftpStorage``. Logins: one public key, found in ``authorized``.
"""

from __future__ import annotations

import os
import socket
import threading

import paramiko
from paramiko import (
    SFTP_FAILURE,
    SFTP_OK,
    SFTP_PERMISSION_DENIED,
    SFTPAttributes,
    SFTPHandle,
    SFTPServer,
    SFTPServerInterface,
)
from paramiko.sftp import CMD_VERSION

POSIX_RENAME = "posix-rename@openssh.com"


class _Handle(SFTPHandle):
    def __init__(self, fake, flags=0):
        super().__init__(flags)
        self.fake = fake

    def stat(self):
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)

    def chattr(self, attr):
        try:
            SFTPServer.set_file_attr(self.filename, attr)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def write(self, offset, data):
        keep = self.fake.keep_only
        if keep is not None:  # a server that says "done" and keeps less than it was sent
            data = data[: max(0, keep - offset)]
            if not data:
                return SFTP_OK
        result = super().write(offset, data)
        self.fake._written(len(data))
        return result


class _Interface(SFTPServerInterface):
    def __init__(self, server, fake):
        super().__init__(server)
        self.fake = fake

    # paths: absolute paths of this computer, held inside the fake's folder

    @staticmethod
    def _local(path):
        """The path as this computer spells it. On Windows a server speaks "/C:/dir/file" (as Windows OpenSSH does)."""
        if os.name == "nt":
            if len(path) > 2 and path[0] == "/" and path[2] == ":":
                path = path[1:]
            path = path.replace("/", "\\")
        return path

    @staticmethod
    def _wire(path):
        if os.name == "nt":
            path = "/" + path.replace("\\", "/")
        return path

    def canonicalize(self, path):
        path = self._local(path)
        text = path if os.path.isabs(path) else os.path.join(self.fake.root, path)
        real = os.path.realpath(text)  # a link on the way is resolved, as OpenSSH does
        return self._wire(real)

    def _path(self, path):
        path = self._local(path)
        text = path if os.path.isabs(path) else os.path.join(self.fake.root, path)
        text = os.path.normpath(text)
        if text != self.fake.root and not text.startswith(self.fake.root + os.sep):
            return None
        return text

    def _checked(self, op):
        status = self.fake.fail_with.get(op)
        return status

    def list_folder(self, path):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        try:
            names = os.listdir(os.fsencode(real))
            out = []
            for raw in names:
                attr = SFTPAttributes.from_stat(os.lstat(os.path.join(os.fsencode(real), raw)))
                attr.filename = raw  # raw bytes: a name that is not valid UTF-8 goes out as it is
                out.append(attr)
            return out
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)

    def stat(self, path):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        try:
            return SFTPAttributes.from_stat(os.stat(real))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)

    def lstat(self, path):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        try:
            return SFTPAttributes.from_stat(os.lstat(real))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)

    def open(self, path, flags, attr):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        failing = self._checked("open")
        if failing is not None:
            return failing
        try:
            mode = getattr(attr, "st_mode", None)
            fd = os.open(real, flags | getattr(os, "O_BINARY", 0), mode if mode is not None else 0o666)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)
        if flags & os.O_WRONLY:
            fstr = "ab" if flags & os.O_APPEND else "wb"
        elif flags & os.O_RDWR:
            fstr = "a+b" if flags & os.O_APPEND else "r+b"
        else:
            fstr = "rb"
        try:
            handle = os.fdopen(fd, fstr)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)
        made = _Handle(self.fake, flags)
        made.filename = real
        made.readfile = handle
        made.writefile = handle
        return made

    def remove(self, path):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        failing = self._checked("remove")
        if failing is not None:
            return failing
        try:
            os.remove(real)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def rename(self, oldpath, newpath):
        old, new = self._path(oldpath), self._path(newpath)
        if old is None or new is None:
            return SFTP_PERMISSION_DENIED
        failing = self._checked("rename")
        if failing is not None:
            return failing
        if self.fake.fail_rename is not None and self.fake.fail_rename(old.replace(os.sep, "/"), new.replace(os.sep, "/")):
            return SFTP_FAILURE
        try:
            if self.fake.rename_overwrites:
                os.replace(old, new)
            else:
                os.link(old, new)  # what OpenSSH does for a file: refuses when the name is taken
                os.unlink(old)
        except OSError as exc:
            return SFTP_FAILURE if exc.errno == 17 else SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def posix_rename(self, oldpath, newpath):
        old, new = self._path(oldpath), self._path(newpath)
        if old is None or new is None:
            return SFTP_PERMISSION_DENIED
        failing = self._checked("posix_rename")
        if failing is not None:
            return failing
        try:
            os.replace(old, new)
        except OSError as exc:
            return SFTP_FAILURE if exc.errno in (21, 39) else SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def mkdir(self, path, attr):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        failing = self._checked("mkdir")
        if failing is not None:
            return failing
        try:
            os.mkdir(real)
        except OSError as exc:
            return SFTP_FAILURE if exc.errno == 17 else SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def rmdir(self, path):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        try:
            os.rmdir(real)
        except OSError as exc:
            return SFTP_FAILURE if exc.errno in (39, 20) else SFTPServer.convert_errno(exc.errno)
        return SFTP_OK

    def chattr(self, path, attr):
        real = self._path(path)
        if real is None:
            return SFTP_PERMISSION_DENIED
        try:
            SFTPServer.set_file_attr(real, attr)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)
        return SFTP_OK


class _Server(SFTPServer):
    """The request loop. Counts requests, can drop the connection at one, and says which extensions it has."""

    def _send_server_version(self):
        import struct

        from paramiko.message import Message
        from paramiko.sftp import CMD_INIT

        kind, data = self._read_packet()
        if kind != CMD_INIT:
            raise paramiko.SFTPError("Incompatible sftp protocol")
        version = struct.unpack(">I", data[:4])[0]
        pairs = ["check-file", "md5,sha1"]
        if self.fake.offer_posix_rename:
            pairs += [POSIX_RENAME, "1"]
        message = Message()
        message.add_int(3)
        message.add(*pairs)
        self._send_packet(CMD_VERSION, message)
        return version

    def __init__(self, channel, name, server, sftp_si, *args, **kwargs):
        self.fake = args[0]
        super().__init__(channel, name, server, sftp_si, *args, **kwargs)

    def _process(self, t, request_number, msg):
        if self.fake._request_arrived():
            transport = self.sock.get_transport()
            if transport is not None:
                transport.close()
            return
        super()._process(t, request_number, msg)


class _Auth(paramiko.ServerInterface):
    def __init__(self, fake):
        self.fake = fake

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_none(self, username):
        self.fake.login_attempts += 1
        return paramiko.AUTH_FAILED

    def check_auth_password(self, username, password):
        self.fake.login_attempts += 1
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        self.fake.login_attempts += 1
        wanted = self.fake.authorized
        if username == self.fake.user and wanted is not None and key.get_base64() == wanted.get_base64():
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED


class FakeSftp:
    """Start with ``FakeSftp(folder, authorized_key)``; ``.port`` is where it listens; ``.stop()`` ends it.

    Switches (set them at any time):
    ``drop_after_bytes``    close the connection once, after that many bytes of file data were written (then None)
    ``drop_at_request``     close the connection once, at that request number (counted over the whole life; then None)
    ``rename_overwrites``   a plain rename replaces what is there instead of refusing
    ``offer_posix_rename``  say that ``posix-rename@openssh.com`` is there (read when a connection starts)
    ``fail_with``           {operation: status}: answer that operation with a plain failure status
    ``fail_rename``         a function (old, new) -> bool: that rename fails with a plain failure
    ``keep_only``           answer every write with "done" but keep only that many bytes of a file
    ``host_key``            the key the next connection presents
    ``down``                refuse (close at once) every new connection
    ``login_attempts``      how many logins were tried, of any kind
    """

    def __init__(self, folder, authorized, user="tester", host_key=None):
        self.root = os.path.realpath(str(folder))
        self.authorized = authorized
        self.user = user
        self.host_key = host_key or paramiko.RSAKey.generate(2048)
        self.drop_after_bytes: int | None = None
        self.drop_at_request: int | None = None
        self.rename_overwrites = False
        self.offer_posix_rename = True
        self.fail_with: dict[str, int] = {}
        self.fail_rename = None
        self.keep_only: int | None = None
        self.down = False
        self.login_attempts = 0
        self.requests = 0
        self.connections = 0
        self.written = 0
        self._lock = threading.Lock()
        self._transports: list[paramiko.Transport] = []
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._running = True
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self):
        while self._running:
            try:
                connection, _ = self._sock.accept()
            except OSError:
                return
            if self.down or not self._running:
                connection.close()
                continue
            self.connections += 1
            try:
                transport = paramiko.Transport(connection)
                transport.add_server_key(self.host_key)
                transport.set_subsystem_handler("sftp", _Server, _Interface, self)
                with self._lock:
                    self._transports.append(transport)
                transport.start_server(server=_Auth(self))
            except Exception:
                connection.close()

    def _request_arrived(self) -> bool:
        with self._lock:
            self.requests += 1
            if self.drop_at_request is not None and self.requests >= self.drop_at_request:
                self.drop_at_request = None
                return True
        return False

    def _written(self, count: int) -> None:
        drop = False
        with self._lock:
            self.written += count
            if self.drop_after_bytes is not None:
                self.drop_after_bytes -= count
                if self.drop_after_bytes <= 0:
                    self.drop_after_bytes = None
                    drop = True
        if drop:
            self.drop_connections()

    def drop_connections(self) -> None:
        with self._lock:
            transports, self._transports = self._transports, []
        for transport in transports:
            transport.close()

    def stop(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except OSError:
            pass
        self.drop_connections()
