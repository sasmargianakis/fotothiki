import plistlib
from pathlib import Path
from subprocess import CompletedProcess

from fotothiki.core import volumes as V
from fotothiki.core.volumes import Volume, find_volume, mounted_volumes, volume_for, watch_dirs

MOUNTINFO = r"""22 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
23 22 259:3 / /home rw,relatime shared:2 - ext4 /dev/nvme0n1p3 rw
24 22 0:21 / /tmp rw,nosuid,nodev shared:3 - tmpfs tmpfs rw
25 22 7:0 / /snap/core22/1 ro,nodev,relatime shared:4 - squashfs /dev/loop0 ro
26 22 8:17 / /media/alex/PHOTOS\040DRIVE rw,nosuid,nodev shared:5 - exfat /dev/sdb1 rw,uid=1000
27 22 0:30 / /mnt/nas rw,relatime shared:6 - cifs //nas/share rw
"""


def test_parse_mountinfo_unescapes_and_reads_fstype():
    mounts = V._parse_mountinfo(MOUNTINFO)
    by_mount = {m[0]: m for m in mounts}
    assert len(mounts) == 6
    usb = by_mount[Path("/media/alex/PHOTOS DRIVE")]
    assert usb[1:] == ("exfat", "/dev/sdb1")
    assert by_mount[Path("/")][1] == "ext4"
    assert by_mount[Path("/tmp")][1] == "tmpfs"
    assert by_mount[Path("/snap/core22/1")][1] == "squashfs"


def test_parse_mountinfo_skips_garbage():
    assert V._parse_mountinfo("nonsense\n\n1 2 3\n") == []


def test_unescape_hex():
    assert V._unescape_hex(r"MY\x20DRIVE") == "MY DRIVE"
    assert V._unescape_hex("PLAIN") == "PLAIN"


def test_linux_volumes_from_sample(monkeypatch, tmp_path):
    sample = tmp_path / "mountinfo"
    sample.write_text(MOUNTINFO)
    real_read = Path.read_text

    def fake_read(self, *a, **k):
        if self.as_posix() == "/proc/self/mountinfo":
            return real_read(sample, *a, **k)
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", fake_read)
    monkeypatch.setattr(
        V,
        "_disk_links",
        lambda kind: {"/dev/sdb1": "ABCD-1234" if kind == "by-uuid" else r"PHOTOS\x20DRIVE"},
    )
    monkeypatch.setattr(V.os.path, "realpath", lambda p: str(p))
    vols = {v.mount_point: v for v in V._linux_volumes()}
    usb = vols[Path("/media/alex/PHOTOS DRIVE")]
    assert (usb.uuid, usb.label, usb.external) == ("ABCD-1234", "PHOTOS DRIVE", True)
    nas = vols[Path("/mnt/nas")]
    assert (nas.uuid, nas.label, nas.external) == ("", "nas", True)
    assert not vols[Path("/")].external
    assert Path("/tmp") not in vols and Path("/snap/core22/1") not in vols


def test_fresh_macos_lookup_ignores_a_reused_device_number(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "_diskutil_cache", {(str(tmp_path), 42): ("old", "Photos", False)})
    reply = plistlib.dumps({"VolumeUUID": "new", "VolumeName": "Photos", "Internal": False})
    monkeypatch.setattr(V.subprocess, "run", lambda *a, **kw: CompletedProcess([], 0, stdout=reply))
    assert V._diskutil_info(tmp_path, 42, fresh=True) == ("new", "Photos", False)


def test_parse_diskutil():
    data = plistlib.dumps({"VolumeUUID": "1111-2222", "VolumeName": "Photos", "Other": 1})
    assert V._parse_diskutil(data) == ("1111-2222", "Photos")
    assert V._parse_diskutil(plistlib.dumps({})) == ("", "")
    assert V._parse_diskutil(b"not a plist") == ("", "")


VOLS = [
    Volume(Path("/"), "root", "", False),
    Volume(Path("/media/u/DRIVE"), "DRIVE", "AAAA", True),
    Volume(Path("/media/u/DRIVE/nested"), "NESTED", "BBBB", True),
    Volume(Path("/mnt/nas"), "nas", "", True),
]


def test_volume_for_longest_prefix():
    assert volume_for(Path("/media/u/DRIVE/pics"), VOLS).uuid == "AAAA"
    assert volume_for(Path("/media/u/DRIVE/nested/x"), VOLS).uuid == "BBBB"
    assert volume_for(Path("/media/u/DRIVE"), VOLS).uuid == "AAAA"
    assert volume_for(Path("/home/me"), VOLS).mount_point == Path("/")
    # a sibling with a shared name prefix is not on the volume
    assert volume_for(Path("/media/u/DRIVE2/x"), VOLS[1:]) is None


def test_find_volume_by_uuid_then_label():
    assert find_volume("AAAA", "whatever", VOLS).label == "DRIVE"
    assert find_volume("", "DRIVE", VOLS).uuid == "AAAA"
    assert find_volume("", "", VOLS) is None
    # unknown uuid + same label as a drive with a different uuid: a different drive
    assert find_volume("ZZZZ", "DRIVE", VOLS) is None
    # unknown uuid falls back to label only for volumes without a uuid
    assert find_volume("ZZZZ", "nas", VOLS).mount_point == Path("/mnt/nas")
    # internal volumes never match by label
    assert find_volume("", "root", VOLS) is None


def test_mounted_volumes_real_machine():
    vols = mounted_volumes()
    for v in vols:
        if v.mount_point == Path("/"):
            assert not v.external
    assert all(isinstance(v, Volume) for v in vols)


def test_watch_dirs_are_existing_dirs():
    assert all(p.is_dir() for p in watch_dirs())
