"""A panorama as a file: which photos go into it, reading them, and writing the picture. No Qt.

``core/panorama.py`` joins arrays; this module is what a panorama needs around that. The single photos are
read as they are, without their edits, and are never written to. The panorama is a new JPEG next to the
first photo, named after it (``IMG_1234-Pano.jpg``, as Lightroom names its panoramas); a name that is taken
is never replaced, the new file gets ``-2``, ``-3``. It carries the first photo's date, camera and lens and
its file time, so it sorts next to the photos it was made from.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

from . import cloud, fsutil, panorama, photoinfo
from .decode import load_source
from .develop import EditSettings, render_full
from .export import srgb_icc_profile
from .library import is_raw
from .move import base_name, publish_new

SUFFIX = "-Pano"
JPEG_QUALITY = 95
# The small copies the photos are looked at and the preview is made from.
PREVIEW_PIXELS = 1_500_000
SOFTWARE = "Fotothiki panorama"

_TAG_MODEL, _TAG_SOFTWARE, _TAG_DATETIME = 0x0110, 0x0131, 0x0132
_TAG_EXIF_IFD, _TAG_TAKEN, _TAG_LENS = 0x8769, 0x9003, 0xA434


def frames(selection: Sequence[Path]) -> list[Path]:
    """The photos of ``selection`` that go into a panorama, in its order. Where a RAW photo and its JPEG
    (same folder, same name) are both selected only the RAW is taken: they are one shot."""
    paths = [Path(p) for p in dict.fromkeys(selection)]
    raws = {(p.parent, base_name(p)) for p in paths if is_raw(p)}
    return [p for p in paths if is_raw(p) or (p.parent, base_name(p)) not in raws]


def target(first: Path) -> Path:
    """The name a panorama that starts with ``first`` is given, if it is free."""
    return first.with_name(f"{first.stem}{SUFFIX}.jpg")


def scene_referred(photos: Sequence[Path]) -> bool:
    """Whether the photos are RAW (their values need the base curve to be shown). A mix counts as not."""
    return all(is_raw(cloud.original_path(Path(p))) for p in photos)


def small(photo: Path) -> tuple[np.ndarray, tuple[int, int]]:
    """A small copy of ``photo`` (linear uint16) and the photo's full (width, height)."""
    source = load_source(cloud.original_path(Path(photo)), half_size=True, allow_preview=False)
    return panorama.scaled(source.linear, PREVIEW_PIXELS), source.full_size


def full(photo: Path) -> np.ndarray:
    """``photo`` at full size, linear uint16."""
    return load_source(cloud.original_path(Path(photo)), allow_preview=False).linear


def picture(joined: panorama.Panorama, rectangle: tuple[int, int, int, int] | None, raw: bool) -> np.ndarray:
    """The joined photos as an 8-bit sRGB picture, without edits, cut to ``rectangle`` (x, y, width, height)
    when one is given."""
    linear = joined.linear if rectangle is None else panorama.cropped(joined, rectangle)
    return render_full(linear, EditSettings(), raw)


def look(first: EditSettings) -> EditSettings:
    """The edits a new panorama starts with: the Light and Effects sliders of its first photo and, when a
    preset gave that photo its colours, those and the preset's name. The crop, the spots and the lens
    correction belong to that photo's own picture and are not taken."""
    return replace(EditSettings().with_tone(first).with_effects(first), grade=first.grade, preset=first.preset)


def _exif(first: Path) -> bytes:
    info = photoinfo.read(cloud.original_path(first))
    exif = Image.Exif()
    exif[_TAG_SOFTWARE] = SOFTWARE
    if info.camera:
        exif[_TAG_MODEL] = info.camera
    details = exif.get_ifd(_TAG_EXIF_IFD)
    if info.taken is not None:
        stamp = info.taken.strftime("%Y:%m:%d %H:%M:%S")
        exif[_TAG_DATETIME] = stamp
        details[_TAG_TAKEN] = stamp
    if info.lens:
        details[_TAG_LENS] = info.lens
    return exif.tobytes()


def write(rgb: np.ndarray, first: Path) -> Path:
    """Save the picture ``rgb`` (uint8, height x width x 3) as the panorama of the photos that start with
    ``first`` and return the path it got. Written under a hidden name first and then given its own: a
    file that is already there is never replaced, and a half-written panorama is never seen."""
    first = Path(first)
    wanted = target(first)
    image = Image.fromarray(np.ascontiguousarray(rgb), "RGB")
    fd, tmp = tempfile.mkstemp(dir=wanted.parent, prefix=f".{wanted.stem}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            image.save(fh, format="JPEG", quality=JPEG_QUALITY, subsampling=0, optimize=True,
                       icc_profile=srgb_icc_profile(), exif=_exif(first))
        try:
            like = os.stat(cloud.original_path(first))
            os.utime(tmp, ns=(like.st_mtime_ns, like.st_mtime_ns))
            if not fsutil.WINDOWS:  # a temporary file is private; the panorama is read like its photos are
                os.chmod(tmp, (stat.S_IMODE(like.st_mode) & 0o666) | 0o600)
        except OSError:
            pass  # it then has today's date, nothing worse
        n = 1
        while True:  # the name asked for, then -2, -3 ...
            final = wanted if n == 1 else wanted.with_name(f"{wanted.stem}-{n}{wanted.suffix}")
            if not os.path.lexists(final):
                try:
                    publish_new(Path(tmp), final)  # never over a file that appeared since the look
                    return final
                except FileExistsError:
                    pass
            n += 1
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except FileNotFoundError:
            pass
        raise
