"""Made-up lens profiles, and small files with the header of a Sony ARW around them (no picture inside)."""

import struct
from dataclasses import replace

from fotothiki.core import lensprofile

LINES = (11, 1100, 1000, 800, 500, 200, -100, -500, -900, -1300, -1700, -2100)
FRINGES = (22, *(1200,) * 11, *(-1500,) * 11)
LIGHT = (16, *range(0, 9600, 600))  # its own count, as the RX100 VI writes it
SIZE = (240, 160)


def tags(lines=LINES, fringes=FRINGES, light=LIGHT, corrected=0) -> dict:
    return {0x7032: ("h", light), 0x7035: ("h", fringes), 0x7036: ("h", (corrected,)), 0x7037: ("h", lines)}


def profile(name="Test 9mm F2", **fields) -> lensprofile.LensProfile:
    values = {tag: value if len(value) > 1 else value[0] for tag, (_kind, value) in tags(**fields).items()}
    return lensprofile.from_sony_tags(values, name)


def from_lensfun() -> lensprofile.LensProfile:
    """The same without the fringes, as a lens of the Lensfun database that was only partly measured."""
    return replace(profile(), source=lensprofile.LENSFUN, red=None, blue=None)


def _ifd(entries: dict, at: int) -> bytes:
    """One IFD at the file offset ``at``, its long values behind it."""
    kinds = {"s": (2, 1), "H": (3, 2), "I": (4, 4), "h": (8, 2), "R": (5, 8), "u": (7, 1)}
    table, extra = b"", b""
    behind = at + 2 + 12 * len(entries) + 4
    for tag, (kind, value) in sorted(entries.items()):
        code, width = kinds[kind]
        if kind == "R":
            blob = b"".join(struct.pack("<II", *pair) for pair in value)
        elif kind == "u":
            blob = value
        else:
            blob = value.encode() + b"\0" if kind == "s" else struct.pack(f"<{len(value)}{kind}", *value)
        inside = blob.ljust(4, b"\0") if len(blob) <= 4 else struct.pack("<I", behind + len(extra))
        extra += blob if len(blob) > 4 else b""
        table += struct.pack("<HHI", tag, code, len(blob) // width) + inside
    return struct.pack("<H", len(entries)) + table + bytes(4) + extra


def arw(path, sub=None, make="SONY", lens="Test 9mm F2"):
    """Write a file with only the header of an ARW; ``sub`` holds the SubIFD's tags."""
    exif = _ifd({0xA434: ("s", lens)}, 400)
    data = b"II*\0" + struct.pack("<I", 8)
    data += _ifd({0x010F: ("s", make), 0x0110: ("s", "DSC-TEST"), 0x014A: ("I", (800,)), 0x8769: ("I", (400,))}, 8)
    path.write_bytes((data.ljust(400, b"\0") + exif).ljust(800, b"\0") + _ifd(tags() if sub is None else sub, 800))
    return path


def raw(path, make="Canon", model="Canon EOS 5D Mark III", lens="EF24-70mm f/2.8L II USM", focal=30, aperture=3.2, nikon=None):
    """Write a file with only the header of a TIFF-like RAW; ``nikon`` is the maker's note of the lens's numbers."""
    def rational(*values) -> tuple:
        return "R", tuple((round(v * 10), 10) for v in values)

    exif = {0x829D: rational(aperture), 0x920A: rational(focal), **({0xA434: ("s", lens)} if lens else {})}
    data = b"II*\0" + struct.pack("<I", 8) + _ifd({0x010F: ("s", make), 0x0110: ("s", model), 0x8769: ("I", (400,))}, 8)
    if nikon:
        exif[0x927C] = ("u", b"Nikon\0\2\x11\0\0II*\0" + struct.pack("<I", 8) + _ifd({0x84: rational(*nikon)}, 8))
    path.write_bytes(data.ljust(400, b"\0") + _ifd(exif, 400))
    return path
