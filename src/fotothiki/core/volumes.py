"""Which volumes are mounted right now, and which one a path lives on. No Qt in this module.

Everything here works from the list of mounted volumes (the mount table, ``/Volumes``), never by
touching a stored path: a stale mount of an unplugged drive can hang ``stat`` for a long time.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .proc import system_env


@dataclass(frozen=True)
class Volume:
    mount_point: Path
    label: str  # e.g. "PHOTOS-DRIVE"; the mount point's name if nothing better
    uuid: str  # filesystem/volume UUID, "" when unknown
    external: bool  # True for removable / secondary volumes, False for the system and home volumes


# ---------------------------------------------------------------------------------------------
# Public API


def mounted_volumes(*, fresh: bool = False) -> list[Volume]:
    """The volumes mounted now, read from the mount table only. Internal ones may be missing."""
    try:
        if sys.platform == "darwin":
            return _macos_volumes(fresh=fresh)
        if sys.platform.startswith("linux"):
            return _linux_volumes()
    except OSError:
        pass
    return []


def volume_for(path: Path, volumes: list[Volume] | None = None) -> Volume | None:
    """The volume whose mount point is the longest prefix of ``path`` (pure path comparison)."""
    if volumes is None:
        volumes = mounted_volumes()
    best: Volume | None = None
    for vol in volumes:
        if path == vol.mount_point or vol.mount_point in path.parents:
            if best is None or len(vol.mount_point.parts) > len(best.mount_point.parts):
                best = vol
    return best


def find_volume(uuid: str, label: str = "", volumes: list[Volume] | None = None) -> Volume | None:
    """A mounted external volume with this UUID.

    Without a UUID the label decides. With a UUID that matches nothing, the label is tried only
    against volumes that have no UUID of their own (network shares): a drive with a different UUID
    but the same label is a different drive.
    """
    if volumes is None:
        volumes = mounted_volumes()
    if uuid:
        for vol in volumes:
            if vol.uuid == uuid:
                return vol
    if not label:
        return None
    for vol in volumes:
        if vol.external and vol.label == label and (not uuid or not vol.uuid):
            return vol
    return None


def watch_dirs() -> list[Path]:
    """Existing folders whose content changes when a drive is plugged in; the UI watches these."""
    if sys.platform == "darwin":
        candidates = [Path("/Volumes")]
    elif sys.platform.startswith("linux"):
        user = os.environ.get("USER") or _safe_user()
        candidates = [Path("/media") / user, Path("/run/media") / user, Path("/media"), Path("/mnt")]
    else:
        candidates = []
    found = []
    for p in candidates:
        try:
            if p.is_dir():
                found.append(p)
        except OSError:
            pass
    return found


def _safe_user() -> str:
    try:
        return Path.home().name
    except (RuntimeError, KeyError):
        return ""


# ---------------------------------------------------------------------------------------------
# macOS

_diskutil_cache: dict[tuple[str, int], tuple[str, str, bool]] = {}


def _parse_diskutil(plist_bytes: bytes) -> tuple[str, str]:
    """``(uuid, label)`` from ``diskutil info -plist`` output; empty strings when missing."""
    try:
        data = plistlib.loads(plist_bytes)
    except (plistlib.InvalidFileException, ValueError, OSError):
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    uuid = data.get("VolumeUUID") or ""
    label = data.get("VolumeName") or ""
    return str(uuid), str(label)


def _parse_internal(plist_bytes: bytes) -> bool:
    """True when diskutil says the volume is on a built-in disk (e.g. the Recovery volume)."""
    try:
        data = plistlib.loads(plist_bytes)
    except (plistlib.InvalidFileException, ValueError, OSError):
        return False
    return isinstance(data, dict) and bool(data.get("Internal", False))


def _diskutil_info(mount: Path, dev: int, *, fresh: bool = False) -> tuple[str, str, bool]:
    """``(uuid, label, internal)`` for a mount point."""
    key = (str(mount), dev)
    if not fresh and key in _diskutil_cache:
        return _diskutil_cache[key]
    try:
        out = subprocess.run(
            ["diskutil", "info", "-plist", str(mount)],
            capture_output=True,
            timeout=5,
            check=True,
            env=system_env(),
        ).stdout
        info = (*_parse_diskutil(out), _parse_internal(out))
    except (OSError, subprocess.SubprocessError):  # e.g. network shares, or diskutil missing
        info = ("", "", False)
    _diskutil_cache[key] = info
    return info


def _macos_volumes(*, fresh: bool = False) -> list[Volume]:
    root = Path("/Volumes")
    vols: list[Volume] = []
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return vols
    for entry in entries:
        # The boot volume shows up as a symlink to "/"; it is not external.
        if entry.is_symlink() or not os.path.ismount(entry.path):
            continue
        mount = Path(entry.path)
        try:
            dev = os.stat(mount).st_dev
        except OSError:
            continue
        uuid, label, internal = _diskutil_info(mount, dev, fresh=fresh)
        if internal:
            continue  # built-in disks are always there; only volumes that can go away matter here
        vols.append(Volume(mount, label or mount.name, uuid, True))
    return vols


# ---------------------------------------------------------------------------------------------
# Linux

_EXTERNAL_ROOTS = (Path("/media"), Path("/run/media"), Path("/mnt"))
_NETWORK_FS = frozenset({"cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs"})
_VIRTUAL_FS = frozenset(
    {
        "tmpfs", "ramfs", "proc", "sysfs", "overlay", "squashfs", "erofs", "autofs", "devtmpfs",
        "devpts", "cgroup", "cgroup2", "securityfs", "debugfs", "tracefs", "configfs", "fusectl",
        "pstore", "bpf", "mqueue", "hugetlbfs", "binfmt_misc", "efivarfs", "rpc_pipefs", "nsfs",
        "fuse.portal", "fuse.gvfsd-fuse", "selinuxfs",
    }
)  # fmt: skip


def _unescape_octal(text: str) -> str:
    """Undo mountinfo's ``\\040``-style escapes (bytes in octal, so UTF-8 survives)."""
    if "\\" not in text:
        return text
    raw = text.encode("utf-8", "surrogateescape")
    raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m.group(1), 8) & 0xFF]), raw)
    return raw.decode("utf-8", "replace")


def _parse_mountinfo(text: str) -> list[tuple[Path, str, str]]:
    """``(mount_point, fstype, source)`` for each line of ``/proc/self/mountinfo``."""
    mounts = []
    for line in text.splitlines():
        parts = line.split(" ")
        try:
            sep = parts.index("-")
        except ValueError:
            continue
        if sep < 6 or len(parts) < sep + 3:
            continue
        mount = _unescape_octal(parts[4])
        mounts.append((Path(mount), parts[sep + 1], _unescape_octal(parts[sep + 2])))
    return mounts


def _unescape_hex(name: str) -> str:
    """Undo udev's ``\\x20`` escapes in ``/dev/disk/by-label`` names."""
    raw = name.encode("utf-8", "surrogateescape")
    raw = re.sub(rb"\\x([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
    return raw.decode("utf-8", "replace")


def _disk_links(kind: str) -> dict[str, str]:
    """Map real device path -> link name for ``/dev/disk/by-<kind>/``."""
    folder = Path("/dev/disk") / kind
    result: dict[str, str] = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return result
    for name in names:
        try:
            result[os.path.realpath(folder / name)] = name
        except OSError:
            continue
    return result


def _is_under_external_root(mount: Path) -> bool:
    return any(root in mount.parents for root in _EXTERNAL_ROOTS)


def _linux_volumes() -> list[Volume]:
    try:
        text = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    uuids = labels = None  # read lazily: only needed when a drive is present
    vols: list[Volume] = []
    seen: set[Path] = set()
    for mount, fstype, source in _parse_mountinfo(text):
        if fstype in _VIRTUAL_FS or mount in seen:
            continue
        seen.add(mount)
        external = _is_under_external_root(mount)
        uuid, label = "", mount.name
        if external and fstype not in _NETWORK_FS and source.startswith("/dev/"):
            if uuids is None:
                uuids, labels = _disk_links("by-uuid"), _disk_links("by-label")
            dev = os.path.realpath(source)
            uuid = uuids.get(dev, "")
            label = _unescape_hex(labels[dev]) if dev in labels else mount.name
        if not external and mount != Path("/"):
            continue  # internal volumes only matter as "not external"; keep just the root
        vols.append(Volume(mount, label or mount.name, uuid, external))
    return vols
