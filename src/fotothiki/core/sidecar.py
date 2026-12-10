"""Edit settings stored next to the photos. No Qt in this module.

``<photo folder>/.fotothiki/<photo file name>.json`` holds ``{"version": 1, "edits": {...}}``: the six
Light sliders, the Effects sliders that are not 0, under ``"crop"`` the crop, straighten angle, turns and flip, and under ``"spots"`` the
things removed from the photo (Remove, Heal, Clone). Next to ``"edits"`` the file may hold ``"faces"``:
the faces a person named, refused or hid (see ``facetags``), and ``"tags"``: the free-text tags the user gave
the photo, a list of strings in the order they were added (see ``tagnames``). Edits, faces and tags are each
kept whatever happens to the other two; the file goes only when all three are empty. The
folder is hidden so it travels with the photo folder without cluttering it. Only that one file
is ever written or removed; the photo itself is never touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from . import legacy
from .develop import EFFECT_FIELDS, EditSettings

SIDECAR_DIR = legacy.SIDECAR_DIR
VERSION = 1


def sidecar_path(photo: Path) -> Path:
    """Where ``photo``'s sidecar is written. A folder still holding an old ``.lrlight`` is converted first."""
    photo = Path(photo)
    legacy.migrate_folder(photo.parent)
    return photo.parent / SIDECAR_DIR / f"{photo.name}.json"


def read_path(photo: Path) -> Path:
    """Where ``photo``'s sidecar is read from: ``sidecar_path``, or the old ``.lrlight`` file when the folder could
    not be converted (read-only media) and the new file is not there."""
    photo = Path(photo)
    new = sidecar_path(photo)
    if legacy.has_leftovers(photo.parent) and not new.exists():
        return legacy.readable_sidecar(photo)
    return new


def load_edits(photo: Path) -> EditSettings:
    """The saved edits for ``photo``; default settings when there are none or the file is unusable."""
    try:
        data = json.loads(read_path(photo).read_text(encoding="utf-8"))
        edits = data["edits"]
        if not isinstance(edits, dict):
            return EditSettings()
        return EditSettings.from_dict(edits)
    except Exception:  # missing, unreadable, malformed: all mean "no edits"
        return EditSettings()


def _stored(settings: EditSettings) -> dict:
    """What is written for ``settings``. Effects at 0 are left out, so edits made before the Effects panel
    existed keep their file and their thumbnail token, and an older copy of the app reads the file as it is.
    The same goes for the lens correction while it is off and untouched."""
    data = settings.to_dict()
    if settings.lens.is_default():
        data.pop("lens", None)
    for field in EFFECT_FIELDS:
        if not data.get(field):
            data.pop(field, None)
    return data


def settings_token(settings: EditSettings) -> str:
    """Short stable identifier of a settings value ("" for the defaults)."""
    if settings.is_default():
        return ""
    text = json.dumps(_stored(settings), sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def edits_token(photo: Path) -> str:
    """Identifies the photo's current saved edits; "" when it has none."""
    return settings_token(load_edits(photo))


def _read(photo: Path) -> dict:
    """The sidecar as it is on disk; {} when there is none or it is unusable."""
    try:
        data = json.loads(read_path(photo).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_faces(photo: Path) -> list:
    """The raw ``"faces"`` list of the photo's sidecar ([] when it has none)."""
    faces = _read(photo).get("faces")
    return faces if isinstance(faces, list) else []


def load_tags(photo: Path) -> list[str]:
    """The ``"tags"`` of the photo's sidecar, as written ([] when there are none; a malformed list reads as
    none, entries that are not strings are skipped)."""
    return tags_of(_read(photo))


def tags_of(data: dict) -> list[str]:
    tags = data.get("tags")
    if not isinstance(tags, list):
        return []
    return [t for t in tags if isinstance(t, str) and t]


def _parts(photo: Path) -> tuple[dict | None, list, list]:
    """(edits or None, faces, tags) of the sidecar as it is on disk."""
    data = _read(photo)
    edits = data.get("edits")
    faces = data.get("faces")
    return (edits if isinstance(edits, dict) and edits else None,
            faces if isinstance(faces, list) else [], tags_of(data))


def save_faces(photo: Path, faces: list) -> None:
    """Write the ``"faces"`` list, leaving the edits and tags as they are. An empty list takes the key out, and
    the file with it when it holds nothing else. Raises ``OSError`` when the folder cannot be written."""
    edits, _faces, tags = _parts(photo)
    _write(photo, edits, list(faces), tags)


def save_tags(photo: Path, tags: list[str]) -> None:
    """Write the ``"tags"`` list, leaving the edits and faces as they are. An empty list takes the key out, and
    the file with it when it holds nothing else. Raises ``OSError`` when the folder cannot be written."""
    edits, faces, _tags = _parts(photo)
    _write(photo, edits, faces, list(tags))


def save_edits(photo: Path, settings: EditSettings) -> None:
    """Write the sidecar atomically; default settings remove it (and the folder, once empty), unless it
    also holds named faces or tags, which stay.

    Raises ``OSError`` when the folder cannot be written.
    """
    _edits, faces, tags = _parts(photo)
    _write(photo, None if settings.is_default() else _stored(settings), faces, tags)


def _write(photo: Path, edits: dict | None, faces: list, tags: list) -> None:
    target = sidecar_path(photo)
    if edits is None and not faces and not tags:
        try:
            target.unlink()
        except FileNotFoundError:
            return
        try:
            target.parent.rmdir()  # only succeeds when empty
        except OSError:
            pass
        return
    target.parent.mkdir(exist_ok=True)
    content: dict = {"version": VERSION}
    if edits is not None:
        content["edits"] = edits
    if faces:
        content["faces"] = faces
    if tags:
        content["tags"] = tags
    payload = json.dumps(content, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
