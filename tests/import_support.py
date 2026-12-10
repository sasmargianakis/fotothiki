"""Helpers that build made-up camera cards for the import tests."""

import struct

from PIL import Image


def jpeg_with_date(path, taken: str | None, size=(16, 12), color=(120, 60, 30)):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    if taken is None:
        im.save(path, quality=80)
        return
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = taken
    im.save(path, quality=80, exif=exif)


def fake_raw(path, taken: str | None, endian="<", payload=2000):
    """A file with a TIFF header, an Exif IFD and DateTimeOriginal, like an ARW or a DNG (no real pixels)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    e = endian
    magic = b"II*\x00" if e == "<" else b"MM\x00*"
    text = (taken or "").encode() + b"\x00"
    ifd0_at = 8
    exif_at = ifd0_at + 2 + 12 + 4
    text_at = exif_at + 2 + 12 + 4
    out = magic + struct.pack(e + "I", ifd0_at)
    out += struct.pack(e + "H", 1) + struct.pack(e + "HHII", 0x8769, 4, 1, exif_at) + struct.pack(e + "I", 0)
    out += struct.pack(e + "H", 1) + struct.pack(e + "HHII", 0x9003, 2, len(text), text_at) + struct.pack(e + "I", 0)
    out += text + b"\x00" * payload
    path.write_bytes(out)


def make_card(tmp_path, name="card"):
    card = tmp_path / name
    (card / "DCIM" / "100MSDCF").mkdir(parents=True)
    return card


def build_card(root, *, dates=("2026:12:02", "2026:12:03"), per_day=2, payload=20_000, label="Untitled"):
    """A card folder with a DCIM tree: per day ``per_day`` ARW+JPG pairs, a video and a Sony PRIVATE folder.
    Returns the card folder."""
    card = root / label
    dcim = card / "DCIM" / "100MSDCF"
    n = 0
    for day in dates:
        for i in range(per_day):
            n += 1
            when = f"{day} 1{i}:00:00"
            fake_raw(dcim / f"DSC{n:05d}.ARW", when, payload=payload)
            jpeg_with_date(dcim / f"DSC{n:05d}.JPG", when)
    (dcim / "C0001.MP4").write_bytes(b"video")
    (card / "PRIVATE" / "SONY").mkdir(parents=True)
    (card / "PRIVATE" / "SONY" / "x.XML").write_text("x")
    return card
