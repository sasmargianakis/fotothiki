"""Sync settings: which folders are synced with which, and what the last sync said. No Qt in this module.

``sync.json`` in the config folder, written like ``backup.json``. The library folder on a drive is remembered
by the drive's identity plus its path inside the drive (see ``backup_config.FolderRef``), so it is found again
wherever the drive is mounted.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .backup_config import FolderRef, make_ref, resolve
from .paths import config_dir
from .volumes import Volume, find_volume
from . import fsutil

DEFAULT_HOLD_DAYS = 30
MIN_HOLD_DAYS, MAX_HOLD_DAYS = 1, 365
DEFAULT_REMOTE_PATH = ""  # a new set-up asks for the folder
LEGACY_REMOTE_PATH = "~/Pictures/LightroomLibrary"  # what a saved computer without a folder meant before it was asked
PAIR_REMOTE, PAIR_DRIVE = "remote", "drive"


def short_hostname() -> str:
    """This computer's short name in lower case: the name Unison's archives are filed under."""
    return (socket.gethostname().split(".")[0] or "computer").lower()


def clamp_days(value: object) -> int:
    try:
        days = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return DEFAULT_HOLD_DAYS
    return max(MIN_HOLD_DAYS, min(MAX_HOLD_DAYS, days))


def _rate(value: object) -> float:
    try:
        rate = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return rate if rate > 0 and rate < 1e12 else 0.0


def _text(data: dict, key: str, default: str = "") -> str:
    value = data.get(key, default)
    return value if isinstance(value, str) else default


def _remote_path(remote: dict) -> str:
    """The saved folder; a saved computer with none keeps meaning the folder files from before always used."""
    path = _text(remote, "path")
    if path or not (remote.get("host") and remote.get("user")):
        return path
    return LEGACY_REMOTE_PATH


@dataclass
class RemoteConfig:
    """The other computer."""

    host: str = ""
    user: str = ""
    port: int = 22
    path: str = DEFAULT_REMOTE_PATH  # its library folder; "~" is resolved there by the probe
    name: str = ""  # shown to the user, e.g. "MacBook Pro"
    host_name: str = ""  # its short lower-case host name, from the probe (UNISONLOCALHOSTNAME there)
    last_seen: str = ""  # ISO time of the last successful contact

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user)

    @property
    def display(self) -> str:
        return self.name or self.host


@dataclass
class DriveConfig:
    """The library folder on the external drive."""

    volume_uuid: str = ""
    volume_label: str = ""
    rel_path: str = ""  # POSIX path of the library folder inside the drive
    last_seen: str = ""  # ISO time the drive was last found mounted

    @property
    def configured(self) -> bool:
        return bool(self.volume_uuid or self.volume_label)

    @property
    def display(self) -> str:
        name = self.volume_label or self.volume_uuid
        return f"{name} / {self.rel_path}" if self.rel_path else name


@dataclass
class PairState:
    first_done: bool = False  # the "which side is right?" question has been answered and the first sync ran
    last_sync: str = ""  # ISO time of the last finished sync of this pair
    last_summary: str = ""  # e.g. "698 copied, 80 deleted (held 30 days), 1 skipped"
    rate: float = 0.0  # bytes per second measured in the last sync that copied a good amount; 0 = not known


@dataclass
class SyncConfig:
    """Saved as sync.json in the config folder."""

    machine_name: str = ""
    library: FolderRef | None = None  # this computer's library folder; None until chosen
    drive: DriveConfig = field(default_factory=DriveConfig)
    remote: RemoteConfig = field(default_factory=RemoteConfig)
    hold_days: int = DEFAULT_HOLD_DAYS
    pairs: dict[str, PairState] = field(default_factory=lambda: {PAIR_REMOTE: PairState(), PAIR_DRIVE: PairState()})
    file_path: Path | None = field(default=None, repr=False, compare=False)

    # -- persistence ------------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> "SyncConfig":
        """Read the file; a missing or unreadable one gives defaults."""
        path = path or config_dir() / "sync.json"
        cfg = cls(file_path=path)
        cfg.normalize()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cfg
            library = data.get("library")
            drive = data.get("drive") if isinstance(data.get("drive"), dict) else {}
            remote = data.get("remote") if isinstance(data.get("remote"), dict) else {}
            pairs_raw = data.get("pairs") if isinstance(data.get("pairs"), dict) else {}
            pairs = {PAIR_REMOTE: PairState(), PAIR_DRIVE: PairState()}
            for key, value in pairs_raw.items():
                if isinstance(value, dict):
                    pairs[str(key)] = PairState(
                        first_done=bool(value.get("first_done", False)),
                        last_sync=_text(value, "last_sync"),
                        last_summary=_text(value, "last_summary"),
                        rate=_rate(value.get("rate", 0.0)),
                    )
            loaded = cls(
                machine_name=_text(data, "machine_name"),
                library=FolderRef.from_dict(library) if isinstance(library, dict) and library.get("path") else None,
                drive=DriveConfig(
                    volume_uuid=_text(drive, "volume_uuid"),
                    volume_label=_text(drive, "volume_label"),
                    rel_path=_text(drive, "rel_path"),
                    last_seen=_text(drive, "last_seen"),
                ),
                remote=RemoteConfig(
                    host=_text(remote, "host"),
                    user=_text(remote, "user"),
                    port=int(remote.get("port", 22)),
                    path=_remote_path(remote),
                    name=_text(remote, "name"),
                    host_name=_text(remote, "host_name"),
                    last_seen=_text(remote, "last_seen"),
                ),
                hold_days=clamp_days(data.get("hold_days", DEFAULT_HOLD_DAYS)),
                pairs=pairs,
                file_path=path,
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return cfg
        loaded.normalize()
        return loaded

    def normalize(self) -> None:
        """Fill in what can be derived and keep values in range."""
        if not self.machine_name:
            self.machine_name = short_hostname()
        self.machine_name = self.machine_name.strip().lower()
        self.hold_days = clamp_days(self.hold_days)
        for key in (PAIR_REMOTE, PAIR_DRIVE):
            self.pairs.setdefault(key, PairState())

    def to_dict(self) -> dict:
        self.normalize()
        return {
            "version": 1,
            "machine_name": self.machine_name,
            "library": self.library.to_dict() if self.library else None,
            "drive": {
                "volume_uuid": self.drive.volume_uuid,
                "volume_label": self.drive.volume_label,
                "rel_path": self.drive.rel_path,
                "last_seen": self.drive.last_seen,
            },
            "remote": {
                "host": self.remote.host,
                "user": self.remote.user,
                "port": self.remote.port,
                "path": self.remote.path,
                "name": self.remote.name,
                "host_name": self.remote.host_name,
                "last_seen": self.remote.last_seen,
            },
            "hold_days": self.hold_days,
            "pairs": {
                key: {"first_done": p.first_done, "last_sync": p.last_sync, "last_summary": p.last_summary,
                      "rate": p.rate}
                for key, p in self.pairs.items()
            },
        }

    def save(self) -> None:
        """Atomic write: temp file in the same folder, then replace."""
        path = self.file_path or config_dir() / "sync.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self.to_dict(), f, indent=2)
            fsutil.replace(tmp, path)
        except BaseException:
            try:
                fsutil.remove_file(tmp)
            except OSError:
                pass
            raise

    # -- library folders --------------------------------------------------------------------

    def set_library(self, path: Path, volumes: list[Volume] | None = None) -> None:
        self.library = make_ref(Path(path), volumes)

    def library_path(self, volumes: list[Volume] | None = None) -> Path | None:
        """This computer's library folder if it is there now."""
        return resolve(self.library, volumes) if self.library else None

    def set_drive(self, path: Path, volumes: list[Volume] | None = None) -> None:
        """Remember ``path`` (a folder on an external drive) as the library on the drive."""
        ref = make_ref(Path(path), volumes)
        if not ref.external:
            raise ValueError(f"{path} is not on an external drive.")
        self.drive = DriveConfig(ref.volume_uuid, ref.volume_label, ref.rel_path, self.drive.last_seen)

    def drive_path(self, volumes: list[Volume] | None = None) -> Path | None:
        """The library folder on the drive if the drive is mounted now (and the folder is on it), else None."""
        if not self.drive.configured:
            return None
        vol = find_volume(self.drive.volume_uuid, self.drive.volume_label, volumes)
        if vol is None:
            return None
        target = vol.mount_point / self.drive.rel_path if self.drive.rel_path else vol.mount_point
        try:
            return target if target.is_dir() else None
        except OSError:
            return None

    def drive_connected(self, volumes: list[Volume] | None = None) -> bool:
        return self.drive_path(volumes) is not None

    def mark_drive_seen(self, now: datetime | None = None) -> None:
        self.drive.last_seen = (now or datetime.now()).astimezone().isoformat(timespec="seconds")

    def mark_remote_seen(self, now: datetime | None = None) -> None:
        self.remote.last_seen = (now or datetime.now()).astimezone().isoformat(timespec="seconds")

    # -- pairs ------------------------------------------------------------------------------

    def pair(self, key: str) -> PairState:
        return self.pairs.setdefault(key, PairState())

    def mark_synced(self, key: str, summary: str, now: datetime | None = None) -> None:
        """A sync of this pair finished (even with some files skipped): the first-sync question is over."""
        state = self.pair(key)
        state.first_done = True
        state.last_sync = (now or datetime.now()).astimezone().isoformat(timespec="seconds")
        state.last_summary = summary

    def set_rate(self, key: str, rate: float) -> None:
        """Remember the speed the last sync of this pair measured (bytes per second)."""
        self.pair(key).rate = _rate(rate)

    def reset_pair(self, key: str) -> None:
        """Forget that a pair was synced (the other side changed: its next sync asks which side is right again)."""
        self.pairs[key] = PairState()
