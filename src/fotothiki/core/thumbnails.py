"""Disk-cached thumbnails. No Qt in this module; originals are only ever read."""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import cloud
from . import crop as cropmod
from . import effects, lens
from . import retouch
from .decode import Source, load_source
from .develop import EditSettings, build_local_model, local_luminance, render, resample
from .library import is_raw
from .paths import cache_dir
from .sidecar import settings_token
from . import fsutil

THUMB_PX = 720
JPEG_QUALITY = 85

_ORIENTATION_TAG = 0x0112
# LibRaw ``sizes.flip`` -> EXIF orientation value
_FLIP_TO_EXIF = {0: 1, 3: 3, 5: 8, 6: 6}


class ThumbnailError(Exception):
    """The photo could not be read or decoded."""


def thumbnail_path(photo_path: Path, mtime_ns: int, size: int, edits_token: str = "") -> Path:
    """Cache location for a photo; a changed mtime, size or set of edits yields a different file."""
    key = f"{Path(photo_path).absolute()}|{mtime_ns}|{size}"
    if edits_token:
        key += f"|{edits_token}"
    digest = hashlib.sha1(key.encode("utf-8", "surrogateescape")).hexdigest()
    return cache_dir() / "thumbs" / digest[:2] / f"{digest}.jpg"


def _fit(image: Image.Image, px: int = THUMB_PX) -> Image.Image:
    image = image.convert("RGB")
    if max(image.size) > px:
        image.thumbnail((px, px), Image.Resampling.LANCZOS)
    return image


def _render_raster(path: Path, px: int = THUMB_PX) -> Image.Image:
    with Image.open(path) as image:
        if image.format == "JPEG":
            image.draft("RGB", (px, px))
        image.load()
        image = ImageOps.exif_transpose(image)
        return _fit(image, px)


def _render_raw(path: Path, px: int = THUMB_PX) -> Image.Image:
    import rawpy

    with rawpy.imread(str(path)) as raw:
        flip = _FLIP_TO_EXIF.get(raw.sizes.flip, 1)
        shape = raw.sizes.width / max(1, raw.sizes.height)
        try:
            thumb = raw.extract_thumb()
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            thumb = None
        if thumb is not None and thumb.format == rawpy.ThumbFormat.JPEG:
            with Image.open(io.BytesIO(thumb.data)) as image:
                image.draft("RGB", (px, px))
                image.load()
                if _same_shape(image.size, shape):
                    if image.getexif().get(_ORIENTATION_TAG) is not None:
                        image = ImageOps.exif_transpose(image)  # the preview states its own orientation: trust it
                    elif flip != 1:
                        image = image.transpose(_TRANSPOSE[flip])
                    return _fit(image, px)
        elif thumb is not None and thumb.format == rawpy.ThumbFormat.BITMAP:
            image = Image.fromarray(thumb.data)
            if _same_shape(image.size, shape):
                if flip != 1:
                    image = image.transpose(_TRANSPOSE[flip])
                return _fit(image, px)
    # No usable embedded preview, or one cut to another shape (Lightroom's panoramas carry a preview
    # of their own crop): develop the photo as the view and the edited thumbnails do.
    return render_edited(path, EditSettings())


def _same_shape(size: tuple[int, int], raw_shape: float) -> bool:
    """The preview has the photo's shape (either way round), give or take rounding."""
    shape = size[0] / max(1, size[1])
    return any(abs(shape / s - 1.0) <= 0.03 for s in (raw_shape, 1.0 / raw_shape))


_TRANSPOSE = {3: Image.Transpose.ROTATE_180, 6: Image.Transpose.ROTATE_270, 8: Image.Transpose.ROTATE_90}


def render_edited(path: Path, settings: EditSettings, source=None, px: int = THUMB_PX) -> Image.Image:
    """Develop the photo (half-size for RAW) through the edit engine, with its spots removed, and
    cut it to its crop. ``source``: the photo already read (a preview), else it is read from ``path``."""
    if source is None:
        source = load_source(path, half_size=True)
    if settings.lens.active():
        source = lens.correct_source(source, settings.lens, lens.focal35_of(path))
    linear = retouch.apply(source.linear, settings.spots)
    h, w = linear.shape[:2]
    # scaled so that the *cropped* picture comes out at thumbnail size
    kept = cropmod.output_size(cropmod.constrain(settings.crop, (w, h)), (w, h))
    scale = min(1.0, px / max(kept))
    view = resample(linear, (max(1, round(w * scale)), max(1, round(h * scale)))) if scale < 1 else linear
    local = None
    if settings.shadows or settings.highlights:
        local = local_luminance(view, build_local_model(source.linear))
    rgb = cropmod.apply(render(view, local, settings, source.scene_referred), settings.crop)
    if effects.active(settings):
        full = source.full_size  # the effects are sized on the full-resolution cropped picture
        picture = cropmod.output_size(cropmod.constrain(settings.crop, full), full)
        rgb = effects.apply(rgb, settings, effects.Frame(picture))
    return _fit(Image.fromarray(np.ascontiguousarray(rgb)), px)


STORAGE_THUMB_PX = 500  # the thumbnails with edits on the storage (storage-sync.md, "Previews and thumbnails")


def settings_from(data: bytes | None) -> EditSettings:
    """The edits in a settings file's bytes; the defaults for none or an unusable file."""
    import json

    try:
        edits = json.loads(data.decode("utf-8")).get("edits") if data else None
        return EditSettings.from_dict(edits) if isinstance(edits, dict) and edits else EditSettings()
    except Exception:
        return EditSettings()


def edits_code(data: bytes | None) -> str:
    """The short code of the edits in a settings file's bytes, the one the storage's thumbnail is named by;
    "" without edits. The same as this computer's own thumbnails use (``settings_token``)."""
    return settings_token(settings_from(data))


def storage_thumb(path: Path, settings: bytes | None, *, is_preview: bool = False) -> bytes:
    """The storage's thumbnail of a photo as it looks with the edits in ``settings`` (a settings file's bytes),
    at most ``STORAGE_THUMB_PX``: a JPEG, from the original at ``path``, or from its preview when
    ``is_preview``. Raises for a photo that cannot be read."""
    from . import preview

    source = preview.read(path) if is_preview else load_source(path, half_size=True)
    return encode_thumb(path, settings_from(settings), source)


def encode_thumb(path: Path, edits: EditSettings, source: Source) -> bytes:
    """Encode the existing storage thumbnail using an already decoded source."""
    image = render_edited(path, edits, source=source, px=STORAGE_THUMB_PX)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def render_thumbnail(photo_path: Path, settings: EditSettings | None = None) -> Image.Image:
    """RGB image, at most THUMB_PX on the long edge, upright. Non-default ``settings`` are applied."""
    path = Path(photo_path)
    try:
        elsewhere = cloud.source_of(path)
        if elsewhere is not None and elsewhere[0] == "preview":  # the edit engine reads the preview
            return render_edited(path, settings if settings is not None else EditSettings())
        if settings is not None and not settings.is_default():
            return render_edited(path, settings)
        if elsewhere is not None:
            path = elsewhere[1]  # the original brought from the storage
        return _render_raw(path) if is_raw(path) else _render_raster(path)
    except ThumbnailError:
        raise
    except Exception as exc:  # decoders raise many unrelated types
        raise ThumbnailError(f"cannot read {path.name}: {exc}") from exc


def render_preview(photo_path: Path, px: int) -> Image.Image:
    """The photo without its edits or crop: RGB, upright, at most ``px`` on the long edge (a RAW file
    through its built-in preview, which may be smaller). Used to look for faces; nothing is cached."""
    path = Path(photo_path)
    try:
        return _render_raw(path, px) if is_raw(path) else _render_raster(path, px)
    except ThumbnailError:
        raise
    except Exception as exc:  # decoders raise many unrelated types
        raise ThumbnailError(f"cannot read {path.name}: {exc}") from exc


def ensure_thumbnail(photo_path: Path, mtime_ns: int, size: int, settings: EditSettings | None = None) -> Path:
    """Return the cached thumbnail, rendering it first when missing."""
    token = settings_token(settings) if settings is not None else ""
    target = thumbnail_path(photo_path, mtime_ns, size, token)
    if target.exists():
        return target
    image = render_thumbnail(photo_path, settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            image.save(handle, "JPEG", quality=JPEG_QUALITY)
        fsutil.replace(tmp_name, target)
    except BaseException:
        try:
            fsutil.remove_file(tmp_name)
        except OSError:
            pass
        raise
    return target
