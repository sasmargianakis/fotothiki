"""Desktop generation for the mobile viewer. No storage access or changes to originals.

The caller supplies the verified original's fingerprint and sidecar, and rechecks that
the source still matches before publishing. Pass only known good paths in available.
"""

from __future__ import annotations

import io
from collections.abc import Set
from pathlib import Path

from .. import decode, preview, thumbnails
from ..library import is_raw
from . import layout

DISPLAY_PX = 2048
WEBP_QUALITY = 75


def names(path: Path, fingerprint: str, settings: bytes | None) -> tuple[str, ...]:
    """The catalogue and backfill use the same names. Tags do not change the image."""
    code = thumbnails.edits_code(settings)
    files = (layout.thumb_file(fingerprint, code), layout.display_file(fingerprint, code))
    return files + (layout.preview_file(fingerprint),) if is_raw(path) else files


def generate(path: Path, fingerprint: str, settings: bytes | None,
             available: Set[str] = frozenset(), *, encode_display=None) -> dict[str, bytes]:
    """Render only missing files, sharing one decoded source across the requested sizes."""
    thumb, display, *raw = names(path, fingerprint, settings)
    missing = {thumb, display, *raw} - available
    if not missing:
        return {}

    source = decode.load_source(path, half_size=True, allow_preview=False)
    edits = thumbnails.settings_from(settings)
    result = {}
    if thumb in missing:
        result[thumb] = thumbnails.encode_thumb(path, edits, source)
    # Match the legacy thumbnail (half-size RAW) and preview.make (full decode for
    # small sensors), even when a later repair regenerates just one of these files.
    if raw and max(source.linear.shape[:2]) < preview.PX and missing != {thumb}:
        source = decode.load_source(path, allow_preview=False)
    if display in missing:
        image = thumbnails.render_edited(path, edits, source=source, px=DISPLAY_PX)
        if encode_display is not None:
            result[display] = encode_display(image)
        else:
            out = io.BytesIO()
            image.save(out, "WEBP", quality=WEBP_QUALITY)
            result[display] = out.getvalue()
    if raw and raw[0] in missing:
        result[raw[0]] = preview.from_source(source)
    return result
