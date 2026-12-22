"""Export size presets: shipped defaults plus a user-editable copy in the config folder. No Qt."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .paths import config_dir
from . import fsutil

PRESETS_FILENAME = "export_presets.json"
MIN_PX, MAX_PX = 16, 20000
MODES = ("long_edge", "exact")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class Preset:
    id: str
    group: str
    name: str
    mode: str  # "long_edge", "exact", "width" or "original"
    long_edge: int | None = None
    width: int | None = None
    height: int | None = None

    @property
    def label(self) -> str:
        return f"{self.group} / {self.name}" if self.group else self.name


def original_preset() -> Preset:
    return Preset("original", "", "Original size", "original")


def custom_width_preset(width: int) -> Preset:
    width = _check_px(width, "width")
    return Preset(f"custom-{width}w", "Custom", f"{width} px wide", "width", width=width)


def _check_px(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be a whole number")
    if not MIN_PX <= value <= MAX_PX:
        raise ValueError(f"{what} must be between {MIN_PX} and {MAX_PX}")
    return value


def _parse_preset(raw: object) -> Preset:
    if not isinstance(raw, dict):
        raise ValueError("a preset must be an object")
    pid = raw.get("id")
    if not isinstance(pid, str) or not _SLUG.match(pid):
        raise ValueError(f"bad id {pid!r}: use lowercase letters, digits, '-' or '_'")
    where = f"preset {pid!r}"
    name, group = raw.get("name"), raw.get("group", "")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{where}: missing name")
    if not isinstance(group, str):
        raise ValueError(f"{where}: group must be text")
    mode = raw.get("mode")
    try:
        if mode == "long_edge":
            return Preset(pid, group, name, mode, long_edge=_check_px(raw.get("long_edge"), "long_edge"))
        if mode == "exact":
            return Preset(pid, group, name, mode, width=_check_px(raw.get("width"), "width"),
                          height=_check_px(raw.get("height"), "height"))
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None
    raise ValueError(f"{where}: mode must be one of {', '.join(MODES)}")


def parse_presets(text: str) -> list[Preset]:
    """Parse and validate a presets file. Raises ``ValueError`` with a readable message."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON ({exc})") from None
    if not isinstance(data, dict) or not isinstance(data.get("presets"), list):
        raise ValueError('expected {"version": 1, "presets": [...]}')
    if data.get("version") != 1:
        raise ValueError(f"unsupported version {data.get('version')!r}")
    presets: list[Preset] = []
    seen: set[str] = set()
    for raw in data["presets"]:
        preset = _parse_preset(raw)
        if preset.id in seen:
            raise ValueError(f"duplicate id {preset.id!r}")
        seen.add(preset.id)
        presets.append(preset)
    if not presets:
        raise ValueError("no presets defined")
    return presets


def _default_text() -> str:
    return (resources.files("fotothiki.data") / PRESETS_FILENAME).read_text(encoding="utf-8")


def default_presets() -> list[Preset]:
    return parse_presets(_default_text())


def user_presets_path() -> Path:
    return config_dir() / PRESETS_FILENAME


def _write_defaults(path: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".presets-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_default_text())
        fsutil.replace(tmp, path)
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except FileNotFoundError:
            pass
        raise


def load_presets() -> tuple[list[Preset], str | None]:
    """Return ``(presets, problem)``. ``problem`` is a message when the user's file was unusable
    and the defaults were used instead; an existing user file is never overwritten."""
    defaults = default_presets()
    try:
        path = user_presets_path()
        if not path.exists():
            _write_defaults(path)
            return defaults, None
        try:
            return parse_presets(path.read_text(encoding="utf-8")), None
        except (ValueError, UnicodeDecodeError) as exc:
            return defaults, f"Could not use {path}: {exc}. Using the built-in presets."
    except OSError as exc:
        return defaults, f"Could not read or create the presets file: {exc}. Using the built-in presets."
