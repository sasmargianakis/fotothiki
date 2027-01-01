"""Edit settings stored next to the photos. No Qt in this module.

``<photo folder>/.fotothiki/<photo file name>.json`` holds ``{"version": 1, "edits": {...}}``: the six
Light sliders, the Effects sliders that were moved, under ``"crop"`` the crop, straighten angle, turns and flip, and under ``"spots"`` the
things removed from the photo (Remove, Heal, Clone). Next to ``"edits"`` the file may hold ``"faces"``:
the faces a person named, refused or hid (see ``facetags``), and ``"tags"``: the free-text tags the user gave
the photo, a list of strings in the order they were added (see ``tagnames``). Edits, faces and tags are each
kept whatever happens to the other two; the file goes only when all three are empty. The
folder is hidden so it travels with the photo folder without cluttering it. Only that one file
is ever written or removed; the photo itself is never touched.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

from . import legacy
from .develop import EFFECT_FIELDS, EditSettings
from . import fsutil

SIDECAR_DIR = legacy.SIDECAR_DIR
VERSION = 1
_OWNED = ("version", "edits", "faces", "tags")  # the keys this module writes; any other key is kept as it is
_DEFAULT = EditSettings()
_lock = threading.RLock()  # one read-change-write of a sidecar at a time (tags, faces and edits all save)
saving = _lock  # the storage sync holds it for the moment it replaces a sidecar, so no save falls in between


class SidecarError(OSError):
    """The sidecar exists but cannot be read as it is (denied, damaged, not a JSON object). Nothing is
    written over it: the settings in it may be all the owner has. An ``OSError`` so the callers that already
    handle a folder that cannot be written handle this too."""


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
    """What is written for ``settings``. Effects at their defaults are left out, so edits made before the
    Effects panel existed keep their file and their thumbnail token, and an older copy of the app reads the file as it is.
    The same goes for the lens correction while it is off and untouched, and for the colour grade and
    the preset name while a photo has none. A lens profile in use is written with its numbers (``lensprofile``), so
    that a device without the RAW file draws the same picture."""
    data = settings.to_dict()
    if settings.lens.is_default():
        data.pop("lens", None)
    if settings.grade.is_default():
        data.pop("grade", None)
    if not settings.preset:
        data.pop("preset", None)
    for field in EFFECT_FIELDS:
        if data[field] == getattr(_DEFAULT, field):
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


def _read_strict(photo: Path) -> dict:
    """The sidecar as it is on disk, for a save that keeps what it does not change. Only a file that is not
    there counts as "no settings" ({}); a file that cannot be read or understood raises ``SidecarError``."""
    path = read_path(photo)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SidecarError(getattr(exc, "errno", None) or errno.EIO,
                           f"The settings file of {Path(photo).name} cannot be read: {exc}", str(path)) from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SidecarError(errno.EIO, f"The settings file of {Path(photo).name} is damaged: {exc}", str(path)) from exc
    if not isinstance(data, dict):
        raise SidecarError(errno.EIO, f"The settings file of {Path(photo).name} is not what was expected",
                           str(path))
    return data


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


def _parts(photo: Path) -> tuple[dict | None, list, list, dict]:
    """(edits or None, faces, tags, the other keys) of the sidecar as it is on disk. Raises ``SidecarError``
    when the file is there and cannot be read."""
    data = _read_strict(photo)
    edits = data.get("edits")
    faces = data.get("faces")
    extra = {k: v for k, v in data.items() if k not in _OWNED}
    if isinstance(data.get("version"), int) and data["version"] > VERSION:
        extra["version"] = data["version"]  # written by a newer app: not lowered
    return (edits if isinstance(edits, dict) and edits else None,
            faces if isinstance(faces, list) else [], tags_of(data), extra)


def save_faces(photo: Path, faces: list) -> None:
    """Write the ``"faces"`` list, leaving the edits and tags as they are. An empty list takes the key out, and
    the file with it when it holds nothing else. Raises ``OSError`` when the folder cannot be written and
    ``SidecarError`` when the file there cannot be read (it is then left as it is)."""
    with _lock:
        edits, _faces, tags, extra = _parts(photo)
        _write(photo, edits, list(faces), tags, extra)


def save_tags(photo: Path, tags: list[str]) -> None:
    """Write the ``"tags"`` list, leaving the edits and faces as they are. An empty list takes the key out, and
    the file with it when it holds nothing else. Raises ``OSError`` when the folder cannot be written and
    ``SidecarError`` when the file there cannot be read (it is then left as it is)."""
    with _lock:
        edits, faces, _tags, extra = _parts(photo)
        _write(photo, edits, faces, list(tags), extra)


def save_edits(photo: Path, settings: EditSettings) -> None:
    """Write the sidecar atomically; default settings remove it (and the folder, once empty), unless it
    also holds named faces or tags, which stay.

    Raises ``OSError`` when the folder cannot be written and ``SidecarError`` when the file there cannot be
    read (it is then left as it is).
    """
    with _lock:
        _edits, faces, tags, extra = _parts(photo)
        _write(photo, None if settings.is_default() else _stored(settings), faces, tags, extra)


def _write(photo: Path, edits: dict | None, faces: list, tags: list, extra: dict | None = None) -> None:
    target = sidecar_path(photo)
    extra = extra or {}
    if edits is None and not faces and not tags and not any(k != "version" for k in extra):
        try:
            fsutil.remove_file(target)
        except FileNotFoundError:
            return
        try:
            fsutil.remove_dir(target.parent)  # only succeeds when empty
        except OSError:
            pass
        return
    target.parent.mkdir(parents=True, exist_ok=True)  # a photo shown from its preview may have no folder here
    content: dict = {"version": VERSION}
    content.update(extra)  # keys of a newer app, kept
    if edits is not None:
        content["edits"] = edits
    if faces:
        content["faces"] = faces
    if tags:
        content["tags"] = tags
    payload = json.dumps(content, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        fsutil.replace(tmp_name, target)
    except BaseException:
        try:
            fsutil.remove_file(tmp_name)
        except OSError:
            pass
        raise
