"""Where the backup repository password and the storage logins are kept. No Qt in this module.

The macOS Keychain or the Linux Secret Service when available, on Windows a file in the settings folder whose
values are protected with DPAPI (readable only by the same Windows user), else a private JSON file in the
settings folder. The secret never goes on a command line: it travels on stdin. On a phone the app hands its own store
to ``use_store`` (the Android Keystore); then that store is the only one, with no fallback to a file.
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import legacy
from .paths import config_dir
from .proc import system_env
from . import fsutil

SERVICE = legacy.SERVICE
OLD_SERVICE = legacy.OLD_SERVICE  # where an earlier version of the app kept its secrets
_SECURITY = "/usr/bin/security"
_TIMEOUT = 20

_DPAPI_FILE = "secrets.dpapi"  # Windows: {name: base64 of the DPAPI blob}, in the settings folder
_DPAPI_ENTROPY = b"Fotothiki storage login"  # a program that only calls DPAPI as this user does not read it by chance

# Set once a system store failed (no D-Bus session, locked...), so later calls go straight to the file.
_force_file = False


@dataclass(frozen=True)
class Store:
    """A store the platform supplies: ``get`` returns None for a name it does not hold."""

    get: Callable[[str], str | None]
    put: Callable[[str, str], None]
    delete: Callable[[str], None]
    label: str


_store: Store | None = None


def use_store(store: Store | None) -> None:
    """Keep every secret in ``store`` from now on (None goes back to the system's own stores). Its errors are
    not caught: a phone has no safe file to fall back to."""
    global _store
    _store = store


def _secrets_file() -> Path:
    override = os.environ.get("FOTOTHIKI_SECRETS_FILE")
    return Path(override) if override else config_dir() / "secrets.json"


def backend() -> str:
    """``"platform"``, ``"keychain"``, ``"secret-service"``, ``"dpapi"`` or ``"file"``."""
    if _store is not None:
        return "platform"
    if os.environ.get("FOTOTHIKI_SECRETS_FILE") or _force_file:
        return "file"
    if sys.platform == "win32":
        return "dpapi"
    if sys.platform == "darwin" and os.path.exists(_SECURITY):
        return "keychain"
    if sys.platform.startswith("linux") and shutil.which("secret-tool"):
        return "secret-service"
    return "file"


def backend_label() -> str:
    if _store is not None:
        return _store.label
    return {
        "keychain": "the macOS Keychain",
        "secret-service": "the system keyring",
        "dpapi": "Windows' protection for your account",
    }.get(backend(), "a private file in the settings folder")


# ---------------------------------------------------------------------------
# File backend
# ---------------------------------------------------------------------------
def _file_read(path: Path | None = None) -> dict[str, str]:
    try:
        data = json.loads((path or _secrets_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


def _file_write(data: dict[str, str], path: Path | None = None) -> None:
    path = path or _secrets_file()
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700)  # a folder we make is private from the start
    # mkstemp creates the file 0600, so the secret is never readable by others, even briefly.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".secrets-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
        os.chmod(tmp, 0o600)
        fsutil.replace(tmp, path)
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Windows: DPAPI (CryptProtectData for the current user), values in a file of the settings folder
# ---------------------------------------------------------------------------
def _dpapi_file() -> Path:
    return config_dir() / _DPAPI_FILE


@functools.lru_cache(maxsize=1)
def _blob_type():
    """The ``DATA_BLOB`` structure of the Windows API (made once: ctypes wants one class for every use)."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    return Blob


def _blob_in(data: bytes):
    import ctypes

    Blob = _blob_type()
    buffer = ctypes.create_string_buffer(data, len(data))
    return Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer, Blob


def _dpapi_call(data: bytes, protect: bool) -> bytes:
    """``CryptProtectData`` or ``CryptUnprotectData`` on ``data``, for the current user only. ``OSError`` when
    Windows refuses (a blob of another user or computer, or damaged)."""
    import ctypes
    from ctypes import wintypes

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    source, keep_source, Blob = _blob_in(data)
    entropy, keep_entropy, _ = _blob_in(_DPAPI_ENTROPY)
    out = Blob()
    pblob = ctypes.POINTER(Blob)
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = (pblob, wintypes.LPCWSTR, pblob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pblob)
        args = (ctypes.byref(source), "Fotothiki", ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out))
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = (pblob, ctypes.c_void_p, pblob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pblob)
        args = (ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out))  # 0x1: no UI
    function.restype = wintypes.BOOL
    if not function(*args):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
        del keep_source, keep_entropy


def _dpapi_get(name: str) -> str | None:
    """The saved value, or None: not saved, or saved by another user or on another computer (then the app asks
    for the login again)."""
    stored = _file_read(_dpapi_file()).get(name)
    if stored is None:
        return None
    try:
        return _dpapi_call(base64.b64decode(stored, validate=True), False).decode("utf-8")
    except (OSError, ValueError, binascii.Error):
        return None


def _dpapi_set(name: str, value: str) -> None:
    blob = _dpapi_call(value.encode("utf-8"), True)
    data = _file_read(_dpapi_file())
    data[name] = base64.b64encode(blob).decode("ascii")
    _file_write(data, _dpapi_file())


def _dpapi_delete(name: str) -> None:
    data = _file_read(_dpapi_file())
    if name in data:
        del data[name]
        _file_write(data, _dpapi_file())


# ---------------------------------------------------------------------------
# macOS Keychain (`security -i` reads commands from stdin)
# ---------------------------------------------------------------------------
def _quote(value: str) -> str:
    """Double-quote ``value`` for a `security -i` command line (backslash and quote escaped)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


_HEX = "hex:"


def _keychain_encode(value: str) -> str:
    """`security -w` prints anything that is not plain printable ASCII as hex, so store those as hex."""
    if value.isascii() and value.isprintable() and not value.startswith(_HEX):
        return value
    return _HEX + value.encode("utf-8").hex()


def _keychain_decode(stored: str) -> str:
    if stored.startswith(_HEX):
        try:
            return bytes.fromhex(stored[len(_HEX):]).decode("utf-8")
        except ValueError:
            pass
    return stored


def keychain_add_line(name: str, value: str) -> str:
    return f"add-generic-password -U -s {SERVICE} -a {_quote(name)} -w {_quote(_keychain_encode(value))}\n"


def keychain_find_line(name: str, service: str = SERVICE) -> str:
    return f"find-generic-password -s {service} -a {_quote(name)} -w\n"


def keychain_delete_line(name: str) -> str:
    return f"delete-generic-password -s {SERVICE} -a {_quote(name)}\n"


def _run(argv: list[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=stdin if stdin is not None else None,
        stdin=None if stdin is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        env=system_env(),
    )


def _keychain_get(name: str, service: str = SERVICE) -> str | None:
    proc = _run([_SECURITY, "-i"], keychain_find_line(name, service))
    out = proc.stdout.rstrip("\n")
    # In interactive mode the exit code is not reliable; a miss prints an error and no value.
    if proc.returncode != 0 or not out or "could not be found" in proc.stderr:
        return None
    return _keychain_decode(out)


def _keychain_set(name: str, value: str) -> None:
    proc = _run([_SECURITY, "-i"], keychain_add_line(name, value))
    if proc.returncode != 0 or "error" in proc.stderr.lower():
        raise OSError(proc.stderr.strip() or "keychain write failed")


def _keychain_delete(name: str) -> None:
    _run([_SECURITY, "-i"], keychain_delete_line(name))


# ---------------------------------------------------------------------------
# Linux Secret Service
# ---------------------------------------------------------------------------
def _ss_attrs(name: str, service: str = SERVICE) -> list[str]:
    return ["service", service, "account", name]


def _ss_get(name: str, service: str = SERVICE) -> str | None:
    proc = _run(["secret-tool", "lookup", *_ss_attrs(name, service)], None)
    if proc.returncode != 0:
        if proc.stderr.strip():  # a real failure; a plain miss prints nothing
            raise OSError(proc.stderr.strip())
        return None
    return proc.stdout or None


def _ss_set(name: str, value: str) -> None:
    proc = _run(["secret-tool", "store", "--label", f"Fotothiki {name}", *_ss_attrs(name)], value)
    if proc.returncode != 0:
        raise OSError(proc.stderr.strip() or "secret-tool failed")


def _ss_delete(name: str) -> None:
    _run(["secret-tool", "clear", *_ss_attrs(name)], None)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def _fall_back() -> None:
    global _force_file
    _force_file = True


def _legacy_get(kind: str, name: str) -> str | None:
    """A secret the app saved under its old service name: returned, and copied (best effort) under the new one.
    The old entry is never removed. A failing lookup here is a miss, not a reason to leave the system store."""
    if legacy.disabled():
        return None
    try:
        value = _keychain_get(name, OLD_SERVICE) if kind == "keychain" else _ss_get(name, OLD_SERVICE)
    except (OSError, subprocess.SubprocessError):
        return None
    if value is None:
        return None
    try:
        if kind == "keychain":
            _keychain_set(name, value)
        else:
            _ss_set(name, value)
    except (OSError, subprocess.SubprocessError):
        pass
    return value


def _delete_legacy(kind: str, name: str) -> None:
    if kind == "keychain":
        _run([_SECURITY, "-i"], f"delete-generic-password -s {OLD_SERVICE} -a {_quote(name)}\n")
    else:
        _run(["secret-tool", "clear", *_ss_attrs(name, OLD_SERVICE)], None)


def get_secret(name: str) -> str | None:
    if _store is not None:
        return _store.get(name)
    kind = backend()
    if kind == "dpapi":
        value = _dpapi_get(name)  # (a file that cannot be unprotected is "nothing saved")
        return value if value is not None else _file_read().get(name)  # a secret saved before a fallback
    if kind != "file":
        try:
            value = _keychain_get(name) if kind == "keychain" else _ss_get(name)
            if value is not None:
                return value
            value = _legacy_get(kind, name)
            if value is not None:
                return value
            # A secret saved before a fallback may still be in the file.
            return _file_read().get(name)
        except (OSError, subprocess.SubprocessError):
            _fall_back()
    return _file_read().get(name)


def set_secret(name: str, value: str) -> None:
    if _store is not None:
        _store.put(name, value)
        return
    kind = backend()
    if kind == "dpapi":
        _dpapi_set(name, value)  # (no fallback to plain text here: a failure raises OSError, nothing is saved)
        return
    elif kind != "file":
        try:
            if kind == "keychain":
                _keychain_set(name, value)
            else:
                _ss_set(name, value)
            return
        except (OSError, subprocess.SubprocessError):
            _fall_back()
    data = _file_read()
    data[name] = value
    _file_write(data)


def delete_secret(name: str) -> None:
    if _store is not None:
        _store.delete(name)
        return
    kind = backend()
    if kind == "dpapi":
        _dpapi_delete(name)  # (never switches the process to the plain file)
    elif kind != "file":
        try:
            if kind == "keychain":
                _keychain_delete(name)
            else:
                _ss_delete(name)
            if not legacy.disabled():  # the user deleted it: the old copy must not come back on the next lookup
                _delete_legacy(kind, name)
        except (OSError, subprocess.SubprocessError):
            _fall_back()
    data = _file_read()
    if name in data:
        del data[name]
        _file_write(data)
