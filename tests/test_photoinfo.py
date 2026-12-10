"""Camera details: raster EXIF, TIFF-structured raw, CR3, RAF, and the text formatting."""

import struct
from datetime import datetime

from PIL import Image

from fotothiki.core import photoinfo
from fotothiki.core.photoinfo import PhotoInfo, read, rows, summary

CAMERA = {
    0x010F: ("a", "GoPro"), 0x0110: ("a", "HERO11 Black"),
}
EXIF = {
    0x829A: ("r", [(1, 480)]), 0x829D: ("r", [(5, 2)]), 0x8827: ("s", [100]),
    0x920A: ("r", [(29, 10)]), 0xA405: ("s", [16]), 0x9003: ("a", "2026:08:14 11:42:07"),
    0xA434: ("a", "Test lens 2.9mm"), 0x9204: ("sr", [(3, 10)]), 0x8822: ("s", [2]),
    0x9209: ("s", [0]), 0xA403: ("s", [0]),
}
GPS = {
    1: ("a", "N"), 2: ("r", [(35, 1), (20, 1), (1932, 100)]),
    3: ("a", "E"), 4: ("r", [(25, 1), (8, 1), (3120, 100)]),
}


def _entry_bytes(e, kind, value):
    """(type, count, payload bytes) of one typed value."""
    if kind == "a":
        data = value.encode() + b"\x00"
        return 2, len(data), data
    if kind == "s":
        return 3, len(value), struct.pack(e + "H" * len(value), *value)
    if kind == "l":
        return 4, len(value), struct.pack(e + "I" * len(value), *value)
    if kind == "r":
        return 5, len(value), b"".join(struct.pack(e + "II", *v) for v in value)
    if kind == "sr":
        return 10, len(value), b"".join(struct.pack(e + "ii", *v) for v in value)
    raise ValueError(kind)


def _ifd(e, entries, at):
    """The bytes of an IFD placed at offset ``at``, with its out-of-line values after it."""
    entries = sorted(entries.items())
    table = 2 + 12 * len(entries) + 4
    out = struct.pack(e + "H", len(entries))
    extra = b""
    for tag, (kind, value) in entries:
        typ, count, data = _entry_bytes(e, kind, value) if kind != "ptr" else (4, 1, b"")
        if kind == "ptr":
            out += struct.pack(e + "HHII", tag, 4, 1, value)
            continue
        if len(data) <= 4:
            out += struct.pack(e + "HHI", tag, typ, count) + data.ljust(4, b"\x00")
        else:
            out += struct.pack(e + "HHII", tag, typ, count, at + table + len(extra))
            extra += data + (b"\x00" if len(data) % 2 else b"")
    return out + struct.pack(e + "I", 0) + extra


def tiff(e="<", ifd0=None, exif=None, gps=None, magic=None, extra0=None):
    """A little TIFF: IFD0 -> Exif IFD (+ GPS IFD). Returns bytes."""
    ifd0 = dict(ifd0 or {})
    ifd0.update(extra0 or {})
    exif_bytes = gps_bytes = b""
    # sizes do not depend on pointer values, so lay out with dummy pointers first
    if exif:
        ifd0[0x8769] = ("ptr", 0)
    if gps:
        ifd0[0x8825] = ("ptr", 0)
    size0 = len(_ifd(e, ifd0, 8))
    exif_at = 8 + size0
    if exif:
        ifd0[0x8769] = ("ptr", exif_at)
        exif_bytes = _ifd(e, exif, exif_at)
    gps_at = exif_at + len(exif_bytes)
    if gps:
        ifd0[0x8825] = ("ptr", gps_at)
        gps_bytes = _ifd(e, gps, gps_at)
    head = (magic or (b"II*\x00" if e == "<" else b"MM\x00*")) + struct.pack(e + "I", 8)
    return head + _ifd(e, ifd0, 8) + exif_bytes + gps_bytes


def _check_full(info: PhotoInfo):
    assert info.camera == "GoPro HERO11 Black"
    assert info.lens == "Test lens 2.9mm"
    assert info.focal_mm == 2.9 and info.focal35 == 16
    assert info.aperture == 2.5
    assert abs(info.shutter_s - 1 / 480) < 1e-9
    assert info.iso == 100
    assert abs(info.exposure_bias - 0.3) < 1e-9
    assert info.exposure_program == 2 and info.flash == 0 and info.white_balance == 0
    assert info.taken == datetime(2026, 8, 14, 11, 42, 7)
    assert abs(info.gps[0] - (35 + 20 / 60 + 19.32 / 3600)) < 1e-6
    assert abs(info.gps[1] - (25 + 8 / 60 + 31.2 / 3600)) < 1e-6


def test_jpeg_exif(tmp_path):
    exif = Image.Exif()
    exif[0x010F] = "GoPro"
    exif[0x0110] = "HERO11 Black"
    ex = exif.get_ifd(0x8769)
    ex[0x829A] = 1 / 480
    ex[0x829D] = 2.5
    ex[0x8827] = 100
    ex[0x920A] = 2.9
    ex[0xA405] = 16
    ex[0x9003] = "2026:08:14 11:42:07"
    ex[0xA434] = "Test lens 2.9mm"
    ex[0x9204] = 0.3
    ex[0x8822] = 2
    ex[0x9209] = 0
    ex[0xA403] = 0
    g = exif.get_ifd(0x8825)
    g[1], g[2] = "N", (35.0, 20.0, 19.32)
    g[3], g[4] = "E", (25.0, 8.0, 31.2)
    p = tmp_path / "a.jpg"
    Image.new("RGB", (40, 30)).save(p, exif=exif)
    info = read(p)
    _check_full(info)
    assert (info.width, info.height) == (40, 30)
    assert info.file_name == "a.jpg" and info.file_size == p.stat().st_size


def test_jpeg_orientation_swaps_size(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6
    p = tmp_path / "r.jpg"
    Image.new("RGB", (40, 30)).save(p, exif=exif)
    info = read(p)
    assert (info.width, info.height) == (30, 40)


def test_jpeg_without_exif(tmp_path):
    p = tmp_path / "plain.jpg"
    Image.new("RGB", (8, 8)).save(p)
    info = read(p)
    assert info.camera is None and info.iso is None and info.taken is None and info.gps is None
    assert (info.width, info.height) == (8, 8)
    assert info.file_name == "plain.jpg"


def test_png_reads(tmp_path):
    p = tmp_path / "x.png"
    Image.new("RGB", (5, 4)).save(p)
    assert (read(p).width, read(p).height) == (5, 4)


def test_make_not_repeated(tmp_path):
    p = tmp_path / "c.nef"
    p.write_bytes(tiff("<", {0x010F: ("a", "Canon"), 0x0110: ("a", "Canon EOS R5")}))
    assert read(p).camera == "Canon EOS R5"


def test_make_only_and_nul_trim(tmp_path):
    p = tmp_path / "c.arw"
    p.write_bytes(tiff("<", {0x010F: ("a", "SONY   "), 0x0110: ("a", "ILCE-7M4 ")}))
    assert read(p).camera == "SONY ILCE-7M4"


def test_tiff_raw_little_endian(tmp_path):
    p = tmp_path / "a.arw"
    p.write_bytes(tiff("<", CAMERA, EXIF, GPS))
    _check_full(read(p))
    assert read(p).width is None


def test_tiff_raw_big_endian(tmp_path):
    p = tmp_path / "a.nef"
    p.write_bytes(tiff(">", CAMERA, EXIF, GPS))
    _check_full(read(p))


def test_inline_short_big_endian(tmp_path):
    p = tmp_path / "b.dng"
    p.write_bytes(tiff(">", None, {0x8827: ("s", [6400]), 0xA403: ("s", [1])}))
    info = read(p)
    assert info.iso == 6400 and info.white_balance == 1


def test_date_falls_back_to_ifd0(tmp_path):
    p = tmp_path / "d.cr2"
    p.write_bytes(tiff("<", {0x0132: ("a", "2020:01:02 03:04:05")}, {0x8827: ("s", [200])}))
    assert read(p).taken == datetime(2020, 1, 2, 3, 4, 5)


def test_focal35_zero_is_unknown(tmp_path):
    p = tmp_path / "z.arw"
    p.write_bytes(tiff("<", None, {0xA405: ("s", [0]), 0x920A: ("r", [(50, 1)])}))
    info = read(p)
    assert info.focal35 is None and info.focal_mm == 50


def test_orf_magic(tmp_path):
    p = tmp_path / "o.orf"
    p.write_bytes(tiff("<", CAMERA, EXIF, GPS, magic=b"IIRO"))
    _check_full(read(p))


def test_rw2_embedded_jpeg(tmp_path):
    exif = Image.Exif()
    exif[0x010F] = "Panasonic"
    exif[0x0110] = "DC-GH5"
    exif.get_ifd(0x8769)[0x8827] = 800
    import io

    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "JPEG", exif=exif)
    jpeg = buf.getvalue()
    # IFD0 holds only the 0x002E pointer (type UNDEFINED); the JPEG follows the IFD
    entry_at = 8 + 2 + 12 + 4
    ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x002E, 7, len(jpeg), entry_at) + struct.pack("<I", 0)
    p = tmp_path / "p.rw2"
    p.write_bytes(b"IIU\x00" + struct.pack("<I", 8) + ifd + jpeg)
    info = read(p)
    assert info.camera == "Panasonic DC-GH5" and info.iso == 800


def test_raf_wraps_jpeg(tmp_path):
    exif = Image.Exif()
    exif[0x010F] = "FUJIFILM"
    exif[0x0110] = "X-T5"
    exif.get_ifd(0x8769)[0x829D] = 4.0
    import io

    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "JPEG", exif=exif)
    jpeg = buf.getvalue()
    head = b"FUJIFILMCCD-RAW 0201".ljust(84, b"\x00") + struct.pack(">II", 160, len(jpeg))
    p = tmp_path / "f.raf"
    p.write_bytes(head.ljust(160, b"\x00") + jpeg + b"\x00" * 100)
    info = read(p)
    assert info.camera == "FUJIFILM X-T5" and info.aperture == 4.0


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def test_cr3_boxes(tmp_path):
    cmt1 = tiff("<", {0x010F: ("a", "Canon"), 0x0110: ("a", "Canon EOS R5")})
    # CMT2 is a TIFF whose first IFD is the Exif IFD itself
    exif_ifd = _ifd("<", EXIF, 8)
    cmt2 = b"II*\x00" + struct.pack("<I", 8) + exif_ifd
    gps_ifd = _ifd("<", GPS, 8)
    cmt4 = b"II*\x00" + struct.pack("<I", 8) + gps_ifd
    uuid = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
    inner = uuid + _box(b"CMT1", cmt1) + _box(b"CMT2", cmt2) + _box(b"CMT4", cmt4)
    data = _box(b"ftyp", b"crx \x00\x00\x00\x01crx isom") + _box(b"moov", _box(b"uuid", inner)) + _box(b"mdat", b"\x00" * 50)
    p = tmp_path / "c.cr3"
    p.write_bytes(data)
    info = read(p)
    assert info.camera == "Canon EOS R5"
    assert info.iso == 100 and info.aperture == 2.5
    assert info.gps is not None and info.gps[0] > 35


def test_garbage_and_missing(tmp_path):
    p = tmp_path / "g.arw"
    p.write_bytes(b"\xff" * 300)
    info = read(p)
    assert info == PhotoInfo(file_name="g.arw", file_size=300)
    j = tmp_path / "g.jpg"
    j.write_bytes(b"not a jpeg")
    assert read(j) == PhotoInfo(file_name="g.jpg", file_size=10)
    gone = read(tmp_path / "nope.nef")
    assert gone == PhotoInfo(file_name="nope.nef")


def test_truncated_tiff(tmp_path):
    p = tmp_path / "t.arw"
    p.write_bytes(tiff("<", CAMERA, EXIF, GPS)[:60])
    read(p)  # must not raise


def test_cache_follows_file_changes(tmp_path):
    p = tmp_path / "k.arw"
    p.write_bytes(tiff("<", None, {0x8827: ("s", [100])}))
    assert read(p).iso == 100
    p.write_bytes(tiff("<", None, {0x8827: ("s", [200]), 0xA403: ("s", [0])}))
    assert read(p).iso == 200


# ---------------------------------------------------------------- formatting

def test_format_helpers():
    f = photoinfo
    assert f.format_shutter(1 / 480) == "1/480 s"
    assert f.format_shutter(0.5) == "0.5 s"
    assert f.format_shutter(2) == "2 s"
    assert f.format_shutter(1.3) == "1.3 s"
    assert f.format_aperture(2.5) == "f/2.5" and f.format_aperture(8.0) == "f/8" and f.format_aperture(1.4) == "f/1.4"
    assert f.format_focal(2.9) == "2.9 mm" and f.format_focal(50.0) == "50 mm" and f.format_focal(16) == "16 mm"
    assert f.format_ev(0.3) == "+0.3" and f.format_ev(-1) == "-1.0"
    assert f.format_file_size(9_400_000) == "9.4 MB" and f.format_file_size(512_000) == "512.0 KB"
    assert f.format_gps(35.33874, 25.14421) == "35.3387° N, 25.1442° E"
    assert f.format_gps(-1.5, -2.5) == "1.5000° S, 2.5000° W"


def test_summary():
    info = PhotoInfo(aperture=2.5, shutter_s=1 / 480, iso=100, focal_mm=2.9, focal35=16)
    assert summary(info) == ["f/2.5", "1/480 s", "ISO 100", "16 mm"]
    assert summary(PhotoInfo(iso=400, focal_mm=50.0)) == ["ISO 400", "50 mm"]
    assert summary(PhotoInfo()) == []


def test_rows_full():
    info = PhotoInfo(
        camera="GoPro HERO11 Black", lens="Lens", focal_mm=2.9, focal35=16, exposure_program=2, exposure_bias=0.3,
        flash=1, white_balance=0, taken=datetime(2026, 8, 14, 11, 42), width=5568, height=4872,
        file_size=9_400_000, file_name="GOPR0123.JPG", gps=(35.33874, 25.14421),
    )
    assert rows(info) == [
        ("Camera", "GoPro HERO11 Black"),
        ("Lens", "Lens"),
        ("Focal length", "2.9 mm (16 mm equiv.)"),
        ("Exposure", "Auto, +0.3 EV"),
        ("Flash", "Fired"),
        ("White balance", "Auto"),
        ("Taken", "14 Aug 2026, 11:42"),
        ("Dimensions", "5568 × 4872 (27.1 MP)"),
        ("File", "GOPR0123.JPG · 9.4 MB"),
        ("Location", "35.3387° N, 25.1442° E"),
    ]


def test_rows_partial_and_size_override():
    info = PhotoInfo(focal_mm=50.0, exposure_program=1, exposure_bias=0.0, flash=16, white_balance=1,
                     width=10, height=10, file_name="a.ARW", file_size=2_000)
    got = dict(rows(info, size=(6000, 4000)))
    assert got["Focal length"] == "50 mm"
    assert got["Exposure"] == "Manual"
    assert got["Flash"] == "Did not fire"
    assert got["White balance"] == "Manual"
    assert got["Dimensions"] == "6000 × 4000 (24.0 MP)"
    assert got["File"] == "a.ARW · 2.0 KB"
    assert "Camera" not in got and "Taken" not in got and "Location" not in got


def test_rows_exposure_variants():
    assert dict(rows(PhotoInfo(exposure_bias=0.3)))["Exposure"] == "+0.3 EV"
    assert dict(rows(PhotoInfo(exposure_bias=-1.0, exposure_program=3)))["Exposure"] == "Aperture priority, -1.0 EV"
    assert dict(rows(PhotoInfo(exposure_program=4)))["Exposure"] == "Shutter priority"
    assert dict(rows(PhotoInfo(exposure_program=5)))["Exposure"] == "Auto"
    assert rows(PhotoInfo()) == []


def test_camera_drops_company_words():
    from fotothiki.core.photoinfo import _camera
    assert _camera("NIKON CORPORATION", "NIKON 1 J4") == "NIKON 1 J4"
    assert _camera("OLYMPUS IMAGING CORP.", "E-M1") == "OLYMPUS E-M1"
    assert _camera("SONY", "ILCE-7C") == "SONY ILCE-7C"
    assert _camera("Canon", "Canon EOS R5") == "Canon EOS R5"
    assert _camera("GoPro", "HERO11 Black") == "GoPro HERO11 Black"
    assert _camera(None, "X") == "X"
