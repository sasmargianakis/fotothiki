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
        if sys.platform == "win32":
            return _windows_volumes()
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
        for vol in volumes:
            if _same_ntfs_serial(vol.uuid, uuid):
                return vol
    if not label:
        return None
    for vol in volumes:
        if vol.external and vol.label == label and (not uuid or not vol.uuid):
            return vol
    return None


def _same_ntfs_serial(a: str, b: str) -> bool:
    """An NTFS drive named by its 32-bit serial (8 hex digits, as Windows reads it without admin rights)
    is the one named by the full 64-bit serial (16 digits, as Linux shows it) when the last 8 agree."""
    hexd = "0123456789ABCDEF"
    if len(a) > len(b):
        a, b = b, a
    return (len(a) == 8 and len(b) == 16 and all(c in hexd for c in a + b)
            and b.endswith(a))


def watch_dirs() -> list[Path]:
    """Existing folders whose content changes when a drive is plugged in; the UI watches these."""
    if sys.platform == "darwin":
        candidates = [Path("/Volumes")]
    elif sys.platform.startswith("linux"):
        user = os.environ.get("USER") or _safe_user()
        candidates = [Path("/media") / user, Path("/run/media") / user, Path("/media"), Path("/mnt")]
    else:
        candidates = []  # Windows: the drive monitor compares ``drive_mask`` on a timer instead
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


# ---------------------------------------------------------------------------------------------
# Windows
#
# Drive letters from GetLogicalDrives; type, label and serial from the Win32 calls. Nothing here
# touches a folder on a drive: a drive that is not ready (empty card reader) is skipped, and
# SEM_FAILCRITICALERRORS stops Windows from asking the user to insert a disk.

_DRIVE_REMOVABLE, _DRIVE_FIXED, _DRIVE_REMOTE = 2, 3, 4  # GetDriveTypeW results kept; others are skipped
_SEM_FAILCRITICALERRORS = 1


def drive_mask() -> int:
    """Bit mask of the drive letters in use (bit 0 = A:). One cheap call, no disk access."""
    if sys.platform != "win32":
        return 0
    import ctypes

    return int(ctypes.windll.kernel32.GetLogicalDrives())


def removable_mask() -> int:
    """Bit mask of the drives that are removable (card readers, USB sticks), ready or not."""
    if sys.platform != "win32":
        return 0
    import ctypes

    k32 = ctypes.windll.kernel32
    mask, out = drive_mask(), 0
    for i in range(26):
        if mask & (1 << i) and k32.GetDriveTypeW(f"{chr(65 + i)}:\\") == _DRIVE_REMOVABLE:
            out |= 1 << i
    return out


def _fat_serial(serial: int) -> str:
    """``XXXX-XXXX``, upper case, as ``/dev/disk/by-uuid`` shows a FAT/exFAT volume."""
    return f"{(serial >> 16) & 0xFFFF:04X}-{serial & 0xFFFF:04X}"


def _volume_identity(fs: str, serial32: int, ntfs_serial64: int | None) -> str:
    """The id Linux shows for the same drive: FAT/exFAT ``XXXX-XXXX``, NTFS 16 hex digits."""
    if fs.upper() == "NTFS":
        if ntfs_serial64 is not None:
            return f"{ntfs_serial64:016X}"
        return f"{serial32:08X}"  # 32-bit serial only: not the id Linux shows, but stable
    return _fat_serial(serial32)


def _ntfs_serial64(letter: str) -> int | None:
    """The full 64-bit NTFS serial through FSCTL_GET_NTFS_VOLUME_DATA, or None (no rights, not NTFS)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    wintypes.LPVOID]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # The drive's root folder, not the volume device: the device refuses the question without admin rights.
    # access 0 (only query attributes), share read/write/delete, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS
    handle = k32.CreateFileW(f"{letter}:\\", 0, 7, None, 3, 0x02000000, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        buf = ctypes.create_string_buffer(96)  # NTFS_VOLUME_DATA_BUFFER starts with the 64-bit serial
        got = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(handle, 0x90064, None, 0, buf, len(buf), ctypes.byref(got), None)
        if not ok or got.value < 8:
            return None
        return int.from_bytes(buf.raw[:8], "little")
    finally:
        k32.CloseHandle(handle)


_ntfs_serials: dict[tuple[str, int], int | None] = {}


def removable_state() -> tuple:
    """What the poll compares: for each removable drive, whether it is ready and its serial. Asks only those
    drives (no volume handle, nothing for the fixed ones)."""
    if sys.platform != "win32":
        return ()
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    old = wintypes.DWORD(0)
    k32.SetThreadErrorMode(_SEM_FAILCRITICALERRORS, ctypes.byref(old))
    out = []
    try:
        mask = removable_mask()
        for i in range(26):
            if mask & (1 << i):
                serial = wintypes.DWORD(0)
                ready = bool(k32.GetVolumeInformationW(f"{chr(65 + i)}:\\", None, 0, ctypes.byref(serial), None, None, None, 0))
                out.append((i, ready, serial.value if ready else 0))
    finally:
        k32.SetThreadErrorMode(old.value, None)
    return tuple(out)


def _windows_volumes() -> list[Volume]:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    mask = drive_mask()
    system = (os.environ.get("SystemDrive") or "C:")[:1].upper()
    # Per thread, so the reader thread does not change the error mode of the whole process.
    old = wintypes.DWORD(0)
    k32.SetThreadErrorMode(_SEM_FAILCRITICALERRORS, ctypes.byref(old))
    vols: list[Volume] = []
    try:
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = chr(ord("A") + i)
            root = f"{letter}:\\"
            kind = k32.GetDriveTypeW(root)
            if kind not in (_DRIVE_REMOVABLE, _DRIVE_FIXED, _DRIVE_REMOTE):
                continue  # CD-ROM, RAM disk, unknown, no root
            external = kind != _DRIVE_FIXED or letter != system
            label_buf = ctypes.create_unicode_buffer(261)
            fs_buf = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD(0)
            uuid, label = "", ""
            if kind == _DRIVE_REMOTE:
                pass  # a share has no id of its own, and asking a disconnected one can wait long
            else:
                ok = k32.GetVolumeInformationW(root, label_buf, 261, ctypes.byref(serial), None, None,
                                               fs_buf, 261)
                if not ok:
                    continue  # not ready: an empty card reader
                label = label_buf.value
                fs = fs_buf.value
                wide = None
                if fs.upper() == "NTFS":  # (asked once per drive and serial: it needs a volume handle)
                    key = (letter, serial.value)
                    if key not in _ntfs_serials:
                        _ntfs_serials[key] = _ntfs_serial64(letter)
                    wide = _ntfs_serials[key]
                uuid = _volume_identity(fs, serial.value, wide)
            vols.append(Volume(Path(root), label or f"{letter}:", uuid, external))
    finally:
        k32.SetThreadErrorMode(old.value, None)
    return vols
