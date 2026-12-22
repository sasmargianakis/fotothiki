"""Backup settings and the folders marked for backup. No Qt in this module.

A folder on a removable drive is remembered by the drive's identity plus its path inside the drive,
so it can be found again when the drive is mounted somewhere else.
"""

from __future__ import annotations

import json
import os
import socket
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import legacy
from .paths import config_dir
from .sshsetup import DEFAULT_PORT
from .volumes import Volume, find_volume, volume_for
from . import fsutil

LEGACY_PORT = 23  # what a saved connection without a port meant before the port could be chosen

INCLUDED, INHERITED, EXCLUDED, EXCLUDED_INHERITED, NONE = (
    "included",
    "inherited",
    "excluded",
    "excluded-inherited",
    "none",
)


@dataclass(frozen=True)
class FolderRef:
    path: Path  # absolute path as last seen
    volume_uuid: str = ""
    volume_label: str = ""
    rel_path: str = ""  # POSIX path relative to the volume's mount point ("" = the mount point itself)

    @property
    def external(self) -> bool:
        return bool(self.volume_uuid or self.volume_label)

    @property
    def display(self) -> str:
        if self.external:
            name = self.volume_label or self.volume_uuid
            return f"{name} / {self.rel_path}" if self.rel_path else name
        try:
            rel = self.path.relative_to(Path.home())
        except (ValueError, RuntimeError):
            return str(self.path)
        return "~" if str(rel) == "." else str(Path("~") / rel)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["path"] = str(self.path)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "FolderRef":
        return cls(
            Path(str(d["path"])),
            str(d.get("volume_uuid", "")),
            str(d.get("volume_label", "")),
            str(d.get("rel_path", "")),
        )


def make_ref(path: Path, volumes: list[Volume] | None = None) -> FolderRef:
    """A ref for ``path``; only a path on an external volume gets a volume identity."""
    vol = volume_for(path, volumes)
    if vol is None or not vol.external:
        return FolderRef(path)
    rel = path.relative_to(vol.mount_point).as_posix()
    return FolderRef(path, vol.uuid, vol.label, "" if rel == "." else rel)


def resolve(ref: FolderRef, volumes: list[Volume] | None = None) -> Path | None:
    """Where the folder is right now, or None when it is not available."""
    if not ref.external:
        return ref.path if _is_dir(ref.path) else None
    vol = find_volume(ref.volume_uuid, ref.volume_label, volumes)
    if vol is None:
        return None  # the drive is away: do not touch the old path
    target = vol.mount_point / ref.rel_path if ref.rel_path else vol.mount_point
    return target if _is_dir(target) else None


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


@dataclass(frozen=True)
class FolderStats:
    """What the Backup page shows for a folder; kept so it can be shown while the drive is away."""

    last_backup: str = ""  # ISO 8601 with offset, "" = never
    files: int = 0
    size: int = 0  # bytes
    snapshot_id: str = ""


def _default_repo_dir(data: dict) -> str:
    """A saved file with a server but no ``repo_dir`` was made when the folder was always ``lrlight-backup``;
    only a brand-new configuration gets the new name."""
    return legacy.OLD_REPO_DIR if data.get("host") or data.get("user") else legacy.REPO_DIR


def _default_port(data: dict) -> int:
    """The port of a saved file that has none: files from before the port was a choice meant 23 (the port the
    server it was made for used), so they keep it. A file with no server yet gets the usual port."""
    return LEGACY_PORT if data.get("host") or data.get("user") else DEFAULT_PORT


def _sort_key(ref: FolderRef) -> tuple[str, str]:
    return (ref.display.lower(), str(ref.path))


def _under(path: Path, ancestor: Path) -> bool:
    """True when ``path`` is strictly inside ``ancestor``."""
    return ancestor in path.parents


@dataclass
class BackupConfig:
    """Connection details and the folders marked for backup. Saved as backup.json in the config folder."""

    host: str = ""
    user: str = ""
    port: int = DEFAULT_PORT
    repo_dir: str = legacy.REPO_DIR
    host_name: str = ""  # stable name for this machine in snapshots; filled on first save
    included: list[FolderRef] = field(default_factory=list)
    excluded: list[FolderRef] = field(default_factory=list)
    stats: dict[str, FolderStats] = field(default_factory=dict)  # keyed by str(ref.path)
    last_run: str = ""  # ISO time of the last finished backup run
    file_path: Path | None = field(default=None, repr=False, compare=False)

    # -- persistence ------------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> "BackupConfig":
        """Read the file; a missing or unreadable one gives an empty config."""
        path = path or config_dir() / "backup.json"
        cfg = cls(file_path=path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cfg
            loaded = cls(
                host=str(data.get("host", "")),
                user=str(data.get("user", "")),
                port=int(data["port"]) if "port" in data else _default_port(data),
                repo_dir=str(data["repo_dir"]) if "repo_dir" in data else _default_repo_dir(data),
                host_name=str(data.get("host_name", "")),
                included=[FolderRef.from_dict(d) for d in data.get("included", [])],
                excluded=[FolderRef.from_dict(d) for d in data.get("excluded", [])],
                stats={k: FolderStats(**v) for k, v in data.get("stats", {}).items()},
                last_run=str(data.get("last_run", "")),
                file_path=path,
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return cfg
        loaded.included.sort(key=_sort_key)
        loaded.excluded.sort(key=_sort_key)
        return loaded

    def save(self) -> None:
        """Atomic write: temp file in the same folder, then replace."""
        if not self.host_name:
            self.host_name = socket.gethostname().split(".")[0]
        path = self.file_path or config_dir() / "backup.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "version": 1,
            "host": self.host,
            "user": self.user,
            "port": self.port,
            "repo_dir": self.repo_dir,
            "host_name": self.host_name,
            "included": [r.to_dict() for r in self.included],
            "excluded": [r.to_dict() for r in self.excluded],
            "stats": {k: asdict(v) for k, v in self.stats.items()},
            "last_run": self.last_run,
        }
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, indent=2)
            fsutil.replace(tmp, path)
        except BaseException:
            try:
                fsutil.remove_file(tmp)
            except OSError:
                pass
            raise

    # -- connection -------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return bool(self.host and self.user)

    @property
    def repository(self) -> str:
        """``$FOTOTHIKI_BACKUP_REPO`` (a local test repository) if set, else the SFTP URL."""
        override = os.environ.get("FOTOTHIKI_BACKUP_REPO")
        if override:
            return override
        return f"sftp://{self.user}@{self.host}:{self.port}/{self.repo_dir}"

    # -- marking ----------------------------------------------------------------------------

    def status(self, path: Path) -> str:
        """How ``path`` is marked, by pure path comparison; the nearest marked ancestor wins."""
        inc = {r.path for r in self.included}
        exc = {r.path for r in self.excluded}
        if path in inc:
            return INCLUDED
        if path in exc:
            return EXCLUDED
        for parent in path.parents:
            if parent in exc:
                return EXCLUDED_INHERITED
            if parent in inc:
                return INHERITED
        return NONE

    def include(self, path: Path, volumes: list[Volume] | None = None) -> None:
        st = self.status(path)
        if st in (INCLUDED, INHERITED):
            return
        if st == EXCLUDED:
            self.excluded = [r for r in self.excluded if r.path != path]
            return
        if st == NONE:
            # The new folder swallows included folders below it (their excludes stay).
            for r in [r for r in self.included if _under(r.path, path)]:
                self._drop_include(r)
        self._add(self.included, make_ref(path, volumes))

    def exclude(self, path: Path, volumes: list[Volume] | None = None) -> None:
        st = self.status(path)
        if st == INCLUDED:
            self.clear(path)
        elif st == INHERITED:
            for r in [r for r in self.included if _under(r.path, path)]:
                self._drop_include(r)
            self.excluded = [r for r in self.excluded if not _under(r.path, path)]
            self._add(self.excluded, make_ref(path, volumes))

    def clear(self, path: Path) -> None:
        """Remove an include or exclude set exactly at ``path``.

        Dropping an include also drops the excludes under it (except those that belong to an
        include nested inside it) and its stats.
        """
        self.excluded = [r for r in self.excluded if r.path != path]
        if not any(r.path == path for r in self.included):
            return
        nested = [r.path for r in self.included if _under(r.path, path)]
        self.excluded = [
            r
            for r in self.excluded
            if not _under(r.path, path) or any(n == r.path or n in r.path.parents for n in nested)
        ]
        self.included = [r for r in self.included if r.path != path]
        self.stats.pop(str(path), None)

    def excludes_for(self, ref: FolderRef) -> list[Path]:
        """The excluded paths under this included folder, as stored."""
        return [r.path for r in self.excluded if _under(r.path, ref.path)]

    def excluded_count(self, ref: FolderRef) -> int:
        return len(self.excludes_for(ref))

    # -- stats ------------------------------------------------------------------------------

    def set_stats(self, ref: FolderRef, stats: FolderStats) -> None:
        self.stats[str(ref.path)] = stats

    def remap(self, old: Path, new: Path, volumes: list[Volume] | None = None) -> bool:
        """A folder was renamed or moved from ``old`` to ``new``: marks on it or inside it follow it. Its stats
        move with it too (the next backup stores the folder under its new path). True when anything changed."""
        changed = False
        for refs in (self.included, self.excluded):
            for i, ref in enumerate(refs):
                if ref.path == old or _under(ref.path, old):
                    moved = new / ref.path.relative_to(old) if ref.path != old else new
                    refs[i] = make_ref(moved, volumes)
                    if str(ref.path) in self.stats:
                        self.stats[str(moved)] = self.stats.pop(str(ref.path))
                    changed = True
        if changed:
            self.included.sort(key=_sort_key)
            self.excluded.sort(key=_sort_key)
        return changed

    def stats_for(self, ref: FolderRef) -> FolderStats:
        return self.stats.get(str(ref.path), FolderStats())

    # -- helpers ----------------------------------------------------------------------------

    def _drop_include(self, ref: FolderRef) -> None:
        self.included = [r for r in self.included if r.path != ref.path]
        self.stats.pop(str(ref.path), None)

    @staticmethod
    def _add(refs: list[FolderRef], ref: FolderRef) -> None:
        refs[:] = [r for r in refs if r.path != ref.path]
        refs.append(ref)
        refs.sort(key=_sort_key)
