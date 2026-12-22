"""Storage sync settings of this device: which storage, where the library is, the limits. No Qt in this module.

``storage.json`` in the config folder, written like ``sync.json``. A storage login is never in that file, in a
message or in a ``repr``: it is kept only through ``secrets.py`` (the system keyring, else a private file) and
read only by ``open_storage``.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import protected, secrets
from .backup_config import FolderRef, make_ref, resolve
from .paths import config_dir
from .sync_config import clamp_days, short_hostname
from .volumes import Volume
from . import fsutil

if TYPE_CHECKING:
    from .storage.base import Storage
    from .storagesync.engine import Engine
    from .storagesync.state import State

KIND_S3 = "s3"
KIND_WEBDAV = "webdav"
KIND_FOLDER = "folder"
KIND_SFTP = "sftp"
KINDS = (KIND_S3, KIND_WEBDAV, KIND_FOLDER, KIND_SFTP)
USABLE_KINDS = (KIND_S3, KIND_WEBDAV, KIND_FOLDER, KIND_SFTP)

DEFAULT_HOLD_DAYS = 30
DEFAULT_DELETE_LIMIT = 50
MIN_DELETE_LIMIT, MAX_DELETE_LIMIT = 1, 100000

SECRET_S3_ACCESS = "storage-s3-access-key"
SECRET_S3_SECRET = "storage-s3-secret-key"
SECRET_WEBDAV_PASSWORD = "storage-webdav-password"
_ALL_SECRETS = (SECRET_S3_ACCESS, SECRET_S3_SECRET, SECRET_WEBDAV_PASSWORD)

_POSIX = os.name == "posix"


class StorageConfigError(Exception):
    """A plain sentence for the owner. It never contains a login."""


# ---------------------------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------------------------
def _text(data: dict, key: str, default: str = "") -> str:
    value = data.get(key, default)
    return value if isinstance(value, str) else default


def _flag(data: dict, key: str, default: bool) -> bool:
    value = data.get(key, default)
    return value if isinstance(value, bool) else default


def _number(value: object, low: int, high: int, default: int) -> int:
    """A whole number clamped into range; anything that is not a number is the default."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        return max(low, min(high, int(value)))
    except (OverflowError, ValueError):
        return default


def _hold_days(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_HOLD_DAYS
    try:
        return clamp_days(int(value))
    except (OverflowError, ValueError):
        return DEFAULT_HOLD_DAYS


def _ref(value: object) -> FolderRef | None:
    if isinstance(value, dict) and isinstance(value.get("path"), str) and value.get("path"):
        try:
            return FolderRef.from_dict(value)
        except (TypeError, ValueError):
            return None
    return None


def _without_login(url: str) -> str:
    """The address without any ``user:password@`` part. Nothing is moved anywhere else."""
    url = url.strip()
    try:
        parts = urllib.parse.urlsplit(url)
        netloc = parts.netloc
    except ValueError:
        return url
    if "@" not in netloc:
        return url
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc.rsplit("@", 1)[1]))


# ---------------------------------------------------------------------------------------------
# addresses (none holds a secret)
# ---------------------------------------------------------------------------------------------
@dataclass
class S3Address:
    endpoint: str = ""
    bucket: str = ""
    region: str = "us-east-1"
    prefix: str = ""
    path_style: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.endpoint.strip() and self.bucket.strip())

    @property
    def display(self) -> str:
        prefix = self.prefix.strip("/")
        return f"{self.bucket}/{prefix}" if prefix else self.bucket

    def normalize(self) -> None:
        self.endpoint = _without_login(self.endpoint)
        self.bucket = self.bucket.strip()
        self.region = self.region.strip() or "us-east-1"
        self.prefix = self.prefix.strip().strip("/")


@dataclass
class WebDavAddress:
    url: str = ""
    user: str = ""
    plain_http_ok: bool = False  # the owner accepted that a login sent to an http:// address is not protected

    @property
    def configured(self) -> bool:
        return bool(self.url.strip())

    @property
    def display(self) -> str:
        try:
            parts = urllib.parse.urlsplit(_without_login(self.url))
            host = parts.netloc
        except ValueError:
            return ""
        path = parts.path.rstrip("/")
        return f"{host}{path}"

    def normalize(self) -> None:
        self.url = _without_login(self.url)
        self.user = self.user.strip()


def _webdav_address(data: dict) -> WebDavAddress:
    url = _text(data, "url")
    # A storage set up before this setting existed was set up with the warning in view: it keeps working.
    if "plain_http_ok" not in data:
        accepted = url.strip().lower().startswith("http://")
    else:
        accepted = data["plain_http_ok"] is True
    return WebDavAddress(url=url, user=_text(data, "user"), plain_http_ok=accepted)


@dataclass
class SftpAddress:
    """A server, the login name and the library's folder on it. The key is the app's own (``sshsetup``): none is stored here."""

    host: str = ""
    port: int = 22
    user: str = ""
    folder: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.host.strip() and self.user.strip() and self.folder.strip())

    @property
    def display(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        shown = host if self.port == 22 else f"{host}:{self.port}"
        folder = self.folder.strip().strip("/")
        return f"{shown}/{folder}" if folder else shown

    def normalize(self) -> None:
        host = self.host.strip()
        if "@" in host:
            host = host.rsplit("@", 1)[1]  # a login in the address is dropped, not moved
        self.host = host.strip()
        self.port = _number(self.port, 1, 65535, 22)
        self.user = self.user.strip()
        self.folder = self.folder.strip()


@dataclass
class FolderAddress:
    folder: FolderRef | None = None

    @property
    def configured(self) -> bool:
        return self.folder is not None

    @property
    def display(self) -> str:
        if self.folder is None:
            return ""
        return self.folder.path.name or self.folder.display

    def normalize(self) -> None:
        pass


# ---------------------------------------------------------------------------------------------
# the settings
# ---------------------------------------------------------------------------------------------
@dataclass
class StorageConfig:
    """Saved as storage.json in the config folder."""

    enabled: bool = False
    kind: str = ""
    library: FolderRef | None = None
    device_name: str = ""
    s3: S3Address = field(default_factory=S3Address)
    webdav: WebDavAddress = field(default_factory=WebDavAddress)
    folder: FolderAddress = field(default_factory=FolderAddress)
    sftp: SftpAddress = field(default_factory=SftpAddress)
    hold_days: int = DEFAULT_HOLD_DAYS
    pending_free: list[str] = field(default_factory=list)  # stays on disk until Free has run
    skip_folders: list[str] = field(default_factory=list)  # folders of the library this device does not keep
    # Previews (#23). A device that keeps previews shows what it does not keep from them (the phone; not offered
    # on a computer yet). "Previews only": it keeps no original but its own, until they are freed.
    keep_previews: bool = False
    previews_only: bool = False
    delete_limit: int = DEFAULT_DELETE_LIMIT
    last_sync: str = ""
    last_summary: str = ""
    automatic: bool = True  # False: "Only when I press Sync"
    gentle_previews: bool = False  # "Copies for the phone: Gently": render one photo's browsing copies at a time (#25)
    paused: bool = False  # the owner paused the first upload: nothing starts by itself until Sync now
    join_waits: bool = False  # a join was compared and waits for "Start"
    first_upload: bool = False  # the storage was empty when sync was turned on; the first upload is not finished
    file_path: Path | None = field(default=None, repr=False, compare=False)

    # -- persistence ------------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> "StorageConfig":
        """Read the file; a missing or damaged one gives defaults, a damaged field only its own default."""
        path = path or config_dir() / "storage.json"
        cfg = cls(file_path=path)
        cfg.normalize()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cfg
        if not isinstance(data, dict):
            return cfg
        try:
            cfg = cls._from_dict(data, path)
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            cfg = cls(file_path=path)
        cfg.normalize()
        return cfg

    @classmethod
    def _from_dict(cls, data: dict, path: Path) -> "StorageConfig":
        def section(key: str) -> dict:
            value = data.get(key)
            return value if isinstance(value, dict) else {}

        s3, webdav, folder = section("s3"), section("webdav"), section("folder")
        sftp = section("sftp")
        kind = _text(data, "kind")
        return cls(
            enabled=_flag(data, "enabled", False),
            kind=kind if kind in KINDS else "",
            library=_ref(data.get("library")),
            device_name=_text(data, "device_name"),
            s3=S3Address(
                endpoint=_text(s3, "endpoint"),
                bucket=_text(s3, "bucket"),
                region=_text(s3, "region", "us-east-1"),
                prefix=_text(s3, "prefix"),
                path_style=_flag(s3, "path_style", True),
            ),
            webdav=_webdav_address(webdav),
            folder=FolderAddress(_ref(folder.get("folder"))),
            sftp=SftpAddress(
                host=_text(sftp, "host"),
                port=_number(sftp.get("port"), 1, 65535, 22),
                user=_text(sftp, "user"),
                folder=_text(sftp, "folder"),
            ),
            hold_days=_hold_days(data.get("hold_days", DEFAULT_HOLD_DAYS)),
            delete_limit=_number(data.get("delete_limit"), MIN_DELETE_LIMIT, MAX_DELETE_LIMIT, DEFAULT_DELETE_LIMIT),
            last_sync=_text(data, "last_sync"),
            last_summary=_text(data, "last_summary"),
            automatic=_flag(data, "automatic", True),
            gentle_previews=_flag(data, "gentle_previews", False),
            paused=_flag(data, "paused", False),
            join_waits=_flag(data, "join_waits", False),
            first_upload=_flag(data, "first_upload", False),
            pending_free=[f for f in data["pending_free"] if isinstance(f, str)]
            if isinstance(data.get("pending_free"), list) else [],
            skip_folders=[f for f in data.get("skip_folders") or [] if isinstance(f, str)],
            keep_previews=_flag(data, "keep_previews", False),
            previews_only=_flag(data, "previews_only", False),
            file_path=path,
        )

    def normalize(self) -> None:
        """Fill in what can be derived and keep values in range. A login in an address is dropped, not moved."""
        if self.kind not in KINDS:
            self.kind = ""
        self.device_name = self.device_name.strip() or short_hostname()  # shown to the other devices as typed
        self.s3.normalize()
        self.webdav.normalize()
        self.folder.normalize()
        self.sftp.normalize()
        self.hold_days = _hold_days(self.hold_days)
        self.delete_limit = _number(self.delete_limit, MIN_DELETE_LIMIT, MAX_DELETE_LIMIT, DEFAULT_DELETE_LIMIT)

    def to_dict(self) -> dict:
        self.normalize()
        return {
            "version": 1,
            "enabled": self.enabled,
            "kind": self.kind,
            "library": self.library.to_dict() if self.library else None,
            "device_name": self.device_name,
            "s3": {
                "endpoint": self.s3.endpoint,
                "bucket": self.s3.bucket,
                "region": self.s3.region,
                "prefix": self.s3.prefix,
                "path_style": self.s3.path_style,
            },
            "webdav": {"url": self.webdav.url, "user": self.webdav.user, "plain_http_ok": self.webdav.plain_http_ok},
            "folder": {"folder": self.folder.folder.to_dict() if self.folder.folder else None},
            "sftp": {"host": self.sftp.host, "port": self.sftp.port, "user": self.sftp.user, "folder": self.sftp.folder},
            "hold_days": self.hold_days,
            "delete_limit": self.delete_limit,
            "last_sync": self.last_sync,
            "last_summary": self.last_summary,
            "automatic": self.automatic,
            "gentle_previews": self.gentle_previews,
            "paused": self.paused,
            "join_waits": self.join_waits,
            "first_upload": self.first_upload,
            "skip_folders": list(self.skip_folders),
            "pending_free": list(self.pending_free) if self.enabled else [],
            "keep_previews": self.keep_previews,
            "previews_only": self.previews_only and self.keep_previews,
        }

    def save(self) -> None:
        """Atomic write, readable by the owner only: temp file in the same folder, then replace."""
        path = self.file_path or config_dir() / "storage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self.to_dict(), f, indent=2)
            if _POSIX:
                os.chmod(tmp, 0o600)
            fsutil.replace(tmp, path)
        except BaseException:
            try:
                fsutil.remove_file(tmp)
            except OSError:
                pass
            raise

    # -- what is chosen ---------------------------------------------------------------------

    def address(self) -> S3Address | WebDavAddress | FolderAddress | SftpAddress | None:
        return {
            KIND_S3: self.s3, KIND_WEBDAV: self.webdav, KIND_FOLDER: self.folder, KIND_SFTP: self.sftp,
        }.get(self.kind)

    @property
    def configured(self) -> bool:
        address = self.address()
        return address is not None and address.configured and self.library is not None

    @property
    def display(self) -> str:
        address = self.address()
        return address.display if address is not None else ""

    def set_library(self, path: Path, volumes: list[Volume] | None = None) -> None:
        self.library = make_ref(Path(path), volumes)

    def set_storage_folder(self, path: Path, volumes: list[Volume] | None = None) -> None:
        self.folder = FolderAddress(make_ref(Path(path), volumes))


# ---------------------------------------------------------------------------------------------
# logins: only through secrets.py
# ---------------------------------------------------------------------------------------------
def set_s3_login(access_key: str, secret_key: str) -> None:
    secrets.set_secret(SECRET_S3_ACCESS, access_key)
    secrets.set_secret(SECRET_S3_SECRET, secret_key)


def set_webdav_password(password: str) -> None:
    secrets.set_secret(SECRET_WEBDAV_PASSWORD, password)


def has_login(cfg: StorageConfig) -> bool:
    """Whether what the chosen kind needs is stored (a folder needs none)."""
    if cfg.kind == KIND_FOLDER:
        return True
    if cfg.kind == KIND_S3:
        return bool(secrets.get_secret(SECRET_S3_ACCESS)) and bool(secrets.get_secret(SECRET_S3_SECRET))
    if cfg.kind == KIND_WEBDAV:
        return bool(secrets.get_secret(SECRET_WEBDAV_PASSWORD))
    if cfg.kind == KIND_SFTP:  # no secret is stored: the login is the app's own key file
        from .sshsetup import SshTarget

        return SshTarget("", "").key_file.is_file()
    return False


def forget_logins() -> None:
    for name in _ALL_SECRETS:
        secrets.delete_secret(name)


# ---------------------------------------------------------------------------------------------
# putting it to use
# ---------------------------------------------------------------------------------------------
def state_file() -> Path:
    """This device's sync database: in the config folder, never inside the library."""
    return config_dir() / "storage-sync" / "state.sqlite"


def previews_dir() -> Path:
    """Where this device keeps the previews it shows (#23): next to its sync database, never in the library."""
    return state_file().parent / "previews"


def _make_preview(path: Path) -> bytes:
    from .preview import make  # decoding (rawpy) is loaded only when a preview is made

    return make(path)


def _make_thumb(path: Path, settings: bytes | None, *, is_preview: bool = False) -> bytes:
    from .thumbnails import storage_thumb  # decoding is loaded only when a thumbnail is made

    return storage_thumb(path, settings, is_preview=is_preview)


def open_state() -> State:
    from .storagesync.state import State

    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    if _POSIX:
        os.chmod(path.parent, 0o700)
    return State(path)


def library_folder(cfg: StorageConfig, volumes: list[Volume] | None = None) -> Path:
    if cfg.library is None:
        raise StorageConfigError("Choose the library folder first.")
    found = resolve(cfg.library, volumes)
    if found is None:
        raise StorageConfigError("The library folder cannot be found right now. Is its drive connected?")
    try:
        protected.check_library_root(found)
    except ValueError as exc:
        raise StorageConfigError(str(exc)) from None
    return found


def _same_or_nested(a: str, b: str) -> bool:
    """Whether real paths a and b are the same, or one lies inside the other."""
    a, b = os.path.normcase(a), os.path.normcase(b)
    sep = os.sep
    return a == b or a.startswith(b.rstrip(sep) + sep) or b.startswith(a.rstrip(sep) + sep)


def open_storage(
    cfg: StorageConfig,
    volumes: list[Volume] | None = None,
    *,
    client: object | None = None,
    s3_login: tuple[str, str] | None = None,
    webdav_password: str | None = None,
) -> Storage:
    """The connector for the chosen storage. Raises StorageConfigError with a plain sentence.

    ``s3_login`` (access key, secret key) and ``webdav_password`` stand in for the stored login, so that a login
    that is only being tried (Test connection, set-up) can be used without storing it. Nothing is stored here."""
    from .storage.base import StorageError

    # Each connector is loaded only for its own kind: the SFTP one needs paramiko, which the phone has only when
    # SFTP is used.
    if cfg.kind not in USABLE_KINDS:
        raise StorageConfigError("Choose where the library is kept first.")
    try:
        if cfg.kind == KIND_S3:
            from .storage.s3 import S3Storage

            if not cfg.s3.configured:
                raise StorageConfigError("The storage address or the bucket is missing.")
            if s3_login is not None:
                access, secret = s3_login
            else:
                access, secret = secrets.get_secret(SECRET_S3_ACCESS), secrets.get_secret(SECRET_S3_SECRET)
            if not access or not secret:
                raise StorageConfigError("The storage login is missing. Enter the access key and the secret key.")
            return S3Storage(
                cfg.s3.endpoint, cfg.s3.bucket, access, secret,
                prefix=cfg.s3.prefix, region=cfg.s3.region, path_style=cfg.s3.path_style,
                client=client,  # type: ignore[arg-type]
            )
        if cfg.kind == KIND_WEBDAV:
            from .storage.webdav import WebDavStorage

            if not cfg.webdav.configured:
                raise StorageConfigError("The storage address is missing.")
            password = webdav_password if webdav_password is not None else secrets.get_secret(SECRET_WEBDAV_PASSWORD)
            if not password:
                raise StorageConfigError("The storage password is missing.")
            return WebDavStorage(
                cfg.webdav.url, cfg.webdav.user, password, client=client,  # type: ignore[arg-type]
                allow_plain_http=cfg.webdav.plain_http_ok,
            )
        if cfg.kind == KIND_SFTP:
            from .sshsetup import SshTarget
            from .storage.sftp import SftpStorage

            if not cfg.sftp.configured:
                raise StorageConfigError("The server address, the user or the folder on the server is missing.")
            target = SshTarget(cfg.sftp.host, cfg.sftp.user, cfg.sftp.port)
            if not target.key_file.is_file():
                raise StorageConfigError("The key for the server is missing. Set up the connection to the server first.")
            return SftpStorage(
                cfg.sftp.host, cfg.sftp.port, cfg.sftp.user, cfg.sftp.folder, target.key_file, target.known_hosts
            )
        # folder
        from .storage.folder import FolderStorage

        if cfg.folder.folder is None:
            raise StorageConfigError("Choose the storage folder first.")
        library = library_folder(cfg, volumes)
        where = resolve(cfg.folder.folder, volumes)
        if where is None:
            raise StorageConfigError("The storage folder cannot be found right now. Is its drive connected?")
        if _same_or_nested(os.path.realpath(where), os.path.realpath(library)):
            raise StorageConfigError("The storage folder cannot be the library folder, or inside it or around it.")
        return FolderStorage(where)
    except StorageConfigError:
        raise
    except (ValueError, StorageError) as exc:
        raise StorageConfigError(str(exc)) from None


PREVIEW_WORKERS_VARIABLE = "FOTOTHIKI_PREVIEW_WORKERS"


def preview_workers() -> int | None:
    """How many browsing copies the sync renders and sends at the same time (#25), when the environment variable
    ``FOTOTHIKI_PREVIEW_WORKERS`` says so (1: one after the other, as before; at most 16). None: the engine's own
    choice of renders (``PREVIEW_WORKERS``) with ``PREVIEW_UPLOADS`` uploads. The owner's "Gently"
    (``gentle_previews``) lowers the renders to one while it is on, and never raises them."""
    text = os.environ.get(PREVIEW_WORKERS_VARIABLE, "").strip()
    if not text.isdigit() or int(text) < 1:
        return None
    return min(int(text), 16)


def most_preview_renders() -> int:
    """How many photos this computer renders browsing copies of at once with "Quickly": the "up to 4" of the
    settings. 1: there is nothing to choose, and the choice is not shown."""
    from .storagesync.engine import PREVIEW_WORKERS

    workers = preview_workers()
    return PREVIEW_WORKERS if workers is None else workers


def make_engine(
    cfg: StorageConfig,
    storage: Storage,
    state: State,
    *,
    clock: Callable[[], float] = time.time,
    volumes: list[Volume] | None = None,
) -> Engine:
    from .storagesync.engine import PREVIEW_UPLOADS, Engine

    workers = preview_workers()
    return Engine(
        library_folder(cfg, volumes), storage, state,
        clock=clock, limit=cfg.delete_limit, name=cfg.device_name, keep_days=cfg.hold_days,
        away=tuple(cfg.skip_folders),
        away_all=cfg.keep_previews and cfg.previews_only,
        previews_dir=previews_dir() if cfg.keep_previews else None,
        make_preview=_make_preview,
        make_thumb=_make_thumb,
        **({"preview_uploads": PREVIEW_UPLOADS} if workers is None else {"preview_workers": workers, "preview_uploads": workers}),
    )
