"""Lightroom develop presets: read them, keep them, put one on photos. No Qt.

A preset file (``.lrtemplate``, the older Lua form, or ``.xmp``, the newer one) is a list of Lightroom
settings. ``parse`` turns one into a :class:`Preset`: the Light and Effects sliders it sets and the parts of a
colour grade it sets (``core/grade.py``), in this app's own units. The pictures are close to Lightroom's, not
the same: the two programs do their maths differently. What a preset asks for that this app does not have
(sharpening, local adjustments, lens profiles, camera calibration) is listed in ``Preset.skipped``.

A preset only changes what it sets: a photo keeps its other sliders, and always its crop, its removed spots
and its lens correction.

The presets the owner imported are kept as the files they were, untouched, one folder per group, in
``<settings folder>/develop-presets``. So an export gives back the original files (for Lightroom, or for
this app on another computer), and nothing here ever needs converting. Import reads a ``.zip`` or ``.tar``
by itself, and a ``.rar`` or ``.7z`` through an unpacker found on the computer (unar, 7-Zip, unrar, bsdtar).
Deleting a preset removes this app's copy of the file; photos that used it keep their look.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Iterator
from xml.etree import ElementTree

from . import fsutil, sidecar, winnames
from . import grade as grademod
from .develop import EFFECT_FIELDS, TONE_FIELDS, EditSettings, preset_name
from .paths import config_dir
from .proc import hidden_window, system_env

LIBRARY_DIRNAME = "develop-presets"
PRESET_SUFFIXES = (".lrtemplate", ".xmp")
ZIP_SUFFIXES = (".zip",)
TAR_SUFFIXES = (".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
UNPACKER_SUFFIXES = (".rar", ".7z")
ARCHIVE_SUFFIXES = ZIP_SUFFIXES + TAR_SUFFIXES + UNPACKER_SUFFIXES
MAX_PRESET_BYTES = 2 * 1024 * 1024   # a preset is a few kB; anything bigger is not one
MAX_MEMBERS = 200_000                # files looked at in one archive or folder
DEFAULT_GROUP = "Imported"
_UNPACK_TIMEOUT = 600

# How Lightroom's sliders map to this app's (factor on the Lightroom value). Chosen by eye against the
# descriptions of the controls; see the module docstring about how close the result is.
_CONTRAST = 0.6
_HIGHLIGHTS = 0.8
_SHADOWS = 0.8
_CLARITY_TO_TEXTURE = 0.5
_VIGNETTE = 0.8
_LENS_VIGNETTE = 0.6
_GRAIN = 0.7
_DENOISE = 0.6
_BRIGHTNESS_STOPS = 1.0     # old presets: Brightness 0..100 around 50, as exposure
_OLD_BLACKS = 1.5           # old presets: Shadows (the black point) 0..100 around 5
_SHARPEN_DEFAULT = 40       # at or below this Lightroom is only doing its usual sharpening

_LR_BANDS = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")
_BASIC_2012 = ("Exposure2012", "Contrast2012", "Highlights2012", "Shadows2012", "Whites2012", "Blacks2012")
_CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"


class PresetError(ValueError):
    """The file is not a develop preset this app can use. ``reason`` is a short key for counting."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


class ArchiveError(OSError):
    """An archive or folder could not be opened; the message is for the owner."""


@dataclass(frozen=True)
class Preset:
    name: str
    edit: dict = field(default_factory=dict)    # EditSettings fields the preset sets (Light and Effects)
    grade: dict = field(default_factory=dict)   # Grade fields the preset sets
    skipped: tuple[str, ...] = ()               # what it asks for that this app does not have, in plain words


# ---------------------------------------------------------------------------
# Reading the files
# ---------------------------------------------------------------------------
class _Lua:
    """Just enough of Lua's data syntax for a ``.lrtemplate``: ``s = { key = value, ... }``."""

    _MAX_DEPTH = 40

    def __init__(self, text: str):
        self.text, self.pos = text, 0

    def fail(self, what: str):
        raise PresetError("unreadable", f"{what} at character {self.pos}")

    def skip(self) -> None:
        text, n = self.text, len(self.text)
        while self.pos < n:
            ch = text[self.pos]
            if ch.isspace() or ch == "﻿":
                self.pos += 1
            elif text.startswith("--", self.pos):
                end = text.find("\n", self.pos)
                self.pos = n if end < 0 else end
            else:
                break

    def peek(self) -> str:
        self.skip()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def name(self) -> str:
        start = self.pos
        while self.pos < len(self.text) and (self.text[self.pos].isalnum() or self.text[self.pos] == "_"):
            self.pos += 1
        if start == self.pos:
            self.fail("expected a name")
        return self.text[start:self.pos]

    def string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out = []
        while True:
            if self.pos >= len(self.text):
                self.fail("text without an end")
            ch = self.text[self.pos]
            self.pos += 1
            if ch == quote:
                return "".join(out)
            if ch == "\\" and self.pos < len(self.text):
                nxt = self.text[self.pos]
                self.pos += 1
                out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            else:
                out.append(ch)

    def value(self, depth: int = 0):
        ch = self.peek()
        if ch == "{":
            return self.table(depth + 1)
        if ch in "\"'":
            return self.string()
        if ch.isdigit() or ch in "-+.":
            start = self.pos
            self.pos += 1
            while self.pos < len(self.text) and (self.text[self.pos].isalnum() or self.text[self.pos] in ".+-"):
                self.pos += 1
            try:
                return float(self.text[start:self.pos])
            except ValueError:
                self.fail("bad number")
        word = self.name()
        if word in ("true", "false"):
            return word == "true"
        if word == "nil":
            return None
        if self.peek() == "(":  # a constructor such as AgColor( 1, 1, 1 ): its arguments as a list
            self.pos += 1
            args = []
            while self.peek() not in (")", ""):
                args.append(self.value(depth + 1))
                if self.peek() == ",":
                    self.pos += 1
            if self.peek() != ")":
                self.fail("expected )")
            self.pos += 1
            return args
        if self.peek() in "\"'":  # LOC "$$$/path=Text": a translated text, the part after = is the text
            return self.string().rpartition("=")[2]
        self.fail(f"unexpected {word!r}")

    def table(self, depth: int):
        if depth > self._MAX_DEPTH:
            self.fail("nested too deep")
        self.pos += 1  # {
        keyed: dict = {}
        listed: list = []
        while True:
            ch = self.peek()
            if ch == "}":
                self.pos += 1
                break
            if ch == "":
                self.fail("table without an end")
            if ch == "[":
                self.pos += 1
                key = self.value(depth)
                if self.peek() != "]":
                    self.fail("expected ]")
                self.pos += 1
                if self.peek() != "=":
                    self.fail("expected =")
                self.pos += 1
                keyed[key if isinstance(key, str) else repr(key)] = self.value(depth)
            else:
                start = self.pos
                is_key = False
                if ch.isalpha() or ch == "_":
                    word = self.name()
                    if self.peek() == "=":
                        self.pos += 1
                        keyed[word] = self.value(depth)
                        is_key = True
                    else:
                        self.pos = start
                if not is_key:
                    listed.append(self.value(depth))
            if self.peek() in ",;":
                self.pos += 1
        return keyed if keyed else listed

    def document(self) -> dict:
        self.skip()
        self.name()
        if self.peek() != "=":
            self.fail("expected =")
        self.pos += 1
        if self.peek() != "{":
            self.fail("expected a table")
        data = self.value()
        return data if isinstance(data, dict) else {}


_NOT_DEVELOP = {"LocalizedAdjustmentPreset": "brush", "Print": "print", "Slideshow": "other-kind",
                "Web": "other-kind", "Export": "other-kind", "Metadata": "other-kind",
                "FilenameTemplate": "other-kind", "Watermark": "other-kind"}


def _lrtemplate_settings(data: bytes) -> dict:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    doc = _Lua(text).document()
    kind = doc.get("type")
    value = doc.get("value")
    settings = value.get("settings") if isinstance(value, dict) else None
    if isinstance(kind, str) and kind != "Develop":
        raise PresetError(_NOT_DEVELOP.get(kind, "other-kind"), f"a {kind} preset, not a develop preset")
    if not isinstance(settings, dict):
        raise PresetError("not-a-preset", "no develop settings in the file")
    return settings


def _xmp_value(text: str):
    text = text.strip()
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return float(text)
    except ValueError:
        return text


def _xmp_settings(data: bytes) -> dict:
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise PresetError("unreadable", "the file declares its own entities")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise PresetError("unreadable", str(exc)) from None
    settings: dict = {}
    for desc in root.iter(f"{_RDF}Description"):
        for key, value in desc.attrib.items():
            if key.startswith(_CRS):
                settings[key[len(_CRS):]] = _xmp_value(value)
        for child in desc:
            if not child.tag.startswith(_CRS):
                continue
            items = [li.text or "" for li in child.iter(f"{_RDF}li")]
            name = child.tag[len(_CRS):]
            if child.find(f"{_RDF}Seq") is not None:
                if all("," in item for item in items) and items:  # a curve: "x, y" per point
                    flat: list = []
                    for item in items:
                        flat.extend(_xmp_value(part) for part in item.split(","))
                    settings[name] = flat
                else:
                    settings[name] = items  # local adjustments and the like: only "is it there" matters
            elif not len(child) and child.text and child.text.strip():
                settings[name] = _xmp_value(child.text)
    if not settings:
        raise PresetError("not-a-preset", "no Lightroom settings in the file")
    return settings


def _number(settings: dict, key: str) -> float | None:
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def _on(settings: dict, key: str) -> bool:
    """A section of the preset that is switched on (the default when the switch is not in the file)."""
    return settings.get(key) is not False


def _bands(settings: dict, prefix: str) -> tuple | None:
    values = [_number(settings, prefix + band) for band in _LR_BANDS]
    if all(v is None for v in values):
        return None
    return tuple(v or 0 for v in values)


def _convert(settings: dict) -> tuple[dict, dict, tuple[str, ...]]:
    """Lightroom's settings as (EditSettings fields, Grade fields, what was left out)."""
    def num(key):
        return _number(settings, key)

    edit: dict = {}
    grade: dict = {}

    def put(target: dict, name: str, value: float | None, factor: float = 1.0) -> None:
        if value is not None:
            target[name] = value * factor

    # --- Light
    if any(num(k) is not None for k in _BASIC_2012):
        put(edit, "exposure", num("Exposure2012"))
        put(edit, "contrast", num("Contrast2012"), _CONTRAST)
        put(edit, "highlights", num("Highlights2012"), _HIGHLIGHTS)
        put(edit, "shadows", num("Shadows2012"), _SHADOWS)
        put(edit, "whites", num("Whites2012"))
        put(edit, "blacks", num("Blacks2012"))
    else:  # presets from before Lightroom 4: other sliders, other resting values
        exposure, brightness = num("Exposure"), num("Brightness")
        if exposure is not None or brightness is not None:
            edit["exposure"] = (exposure or 0.0) + ((brightness - 50.0) / 100.0 * _BRIGHTNESS_STOPS
                                                    if brightness is not None else 0.0)
        if num("Contrast") is not None:
            edit["contrast"] = (num("Contrast") - 25.0) * _CONTRAST
        put(edit, "highlights", num("HighlightRecovery"), -_HIGHLIGHTS)
        put(edit, "shadows", num("FillLight"), _SHADOWS)
        if num("Shadows") is not None:
            edit["blacks"] = -(num("Shadows") - 5.0) * _OLD_BLACKS

    # --- Effects
    clarity = num("Clarity2012") if num("Clarity2012") is not None else num("Clarity")
    put(edit, "texture", clarity, _CLARITY_TO_TEXTURE)
    put(edit, "dehaze", num("Dehaze"))
    effects_on = _on(settings, "EnableEffects")
    post, lens_vignette = num("PostCropVignetteAmount"), num("VignetteAmount")
    if post is not None or lens_vignette is not None:
        if post and effects_on:
            edit["vignette"] = post * _VIGNETTE
        elif lens_vignette and _on(settings, "EnableVignettes"):
            edit["vignette"] = lens_vignette * _LENS_VIGNETTE
        else:
            edit["vignette"] = 0
    if num("GrainAmount") is not None:
        edit["grain"] = num("GrainAmount") * _GRAIN if effects_on else 0
    if num("LuminanceSmoothing") is not None:
        edit["denoise"] = num("LuminanceSmoothing") * _DENOISE if _on(settings, "EnableDetail") else 0

    # --- Colour
    for name, key in (("temp", "IncrementalTemperature"), ("tint", "IncrementalTint")):
        if num(key) is not None:
            grade[name] = min(100.0, max(-100.0, num(key)))  # Lightroom's own range; the app's sliders go further
    put(grade, "saturation", num("Saturation"))
    put(grade, "vibrance", num("Vibrance"))
    for name, keys in (("curve", ("ToneCurvePV2012", "ToneCurve")), ("curve_red", ("ToneCurvePV2012Red",)),
                       ("curve_green", ("ToneCurvePV2012Green",)), ("curve_blue", ("ToneCurvePV2012Blue",))):
        for key in keys:
            if isinstance(settings.get(key), list):
                grade[name] = settings[key]
                break
    regions = [num("Parametric" + part) for part in ("Shadows", "Darks", "Lights", "Highlights")]
    if any(v is not None for v in regions):
        grade["regions"] = tuple(v or 0 for v in regions)
        splits = [num(f"Parametric{part}Split") for part in ("Shadow", "Midtone", "Highlight")]
        if all(v is not None for v in splits):
            grade["splits"] = tuple(splits)
    colour_on = _on(settings, "EnableColorAdjustments")
    for name, prefix in (("hue", "HueAdjustment"), ("sat", "SaturationAdjustment"), ("lum", "LuminanceAdjustment")):
        values = _bands(settings, prefix)
        if values is not None:
            grade[name] = values if colour_on else (0,) * len(_LR_BANDS)
    if isinstance(settings.get("ConvertToGrayscale"), bool):
        grade["gray"] = settings["ConvertToGrayscale"]
    mix = _bands(settings, "GrayMixer")
    if mix is not None:
        grade["gray_mix"] = mix if _on(settings, "EnableGrayscaleMix") else (0,) * len(_LR_BANDS)
    split_on = _on(settings, "EnableSplitToning")
    for name, key in (("shadow_hue", "SplitToningShadowHue"), ("shadow_sat", "SplitToningShadowSaturation"),
                      ("highlight_hue", "SplitToningHighlightHue"),
                      ("highlight_sat", "SplitToningHighlightSaturation"), ("balance", "SplitToningBalance")):
        if num(key) is not None:
            grade[name] = num(key) if split_on or name.endswith("hue") else 0

    # --- What is left out
    skipped: list[str] = []
    if (num("Sharpness") or 0) > _SHARPEN_DEFAULT and _on(settings, "EnableDetail"):
        skipped.append("sharpening")
    local = ("GradientBasedCorrections", "CircularGradientBasedCorrections", "PaintBasedCorrections",
             "MaskGroupBasedCorrections")
    if any(settings.get(key) for key in local):
        skipped.append("local adjustments")
    balance = settings.get("WhiteBalance")
    if "temp" not in grade and "tint" not in grade and (
            (isinstance(balance, str) and balance not in ("As Shot", "Custom", ""))
            or (balance == "Custom" and num("Temperature") is not None)):
        skipped.append("white balance")
    calibration = ("RedHue", "RedSaturation", "GreenHue", "GreenSaturation", "BlueHue", "BlueSaturation",
                   "ShadowTint")
    if _on(settings, "EnableCalibration") and any(num(key) for key in calibration):
        skipped.append("camera calibration")
    lens = ("LensManualDistortionAmount", "PerspectiveVertical", "PerspectiveHorizontal", "PerspectiveRotate",
            "PerspectiveUpright", "ChromaticAberrationR", "ChromaticAberrationB", "DefringePurpleAmount",
            "DefringeGreenAmount")
    if _on(settings, "EnableLensCorrections") and (num("LensProfileEnable") or any(num(key) for key in lens)):
        skipped.append("lens corrections")
    if any(settings.get(key) is True for key in ("AutoTone", "AutoExposure", "AutoContrast", "AutoShadows",
                                                 "AutoBrightness")):
        skipped.append("auto tone")
    return edit, grade, tuple(skipped)


def parse(filename: str, data: bytes) -> Preset:
    """The preset in a file's bytes. Raises ``PresetError`` when it is not a develop preset, cannot be read,
    or sets nothing this app has."""
    lower = filename.lower()
    if lower.endswith(".lrtemplate"):
        settings = _lrtemplate_settings(data)
    elif lower.endswith(".xmp"):
        settings = _xmp_settings(data)
    else:
        raise PresetError("not-a-preset", "not a preset file")
    raw_edit, raw_grade, skipped = _convert(settings)
    checked = EditSettings.from_dict(raw_edit).to_dict()  # clamped and rounded as any saved edit
    edit = {key: checked[key] for key in raw_edit}
    grade = grademod.clean(raw_grade)
    if not edit and not grade:
        raise PresetError("nothing-to-use", "the preset sets nothing this app has")
    return Preset(preset_name(Path(filename).stem) or "Preset", edit, grade, skipped)


def apply(settings: EditSettings, preset: Preset) -> EditSettings:
    """``settings`` with the preset on top: what the preset sets is replaced, the rest stays, and so do the
    crop, the removed spots and the lens correction."""
    edit = {key: value for key, value in preset.edit.items() if key in TONE_FIELDS or key in EFFECT_FIELDS}
    return replace(settings, **edit, grade=replace(settings.grade, **preset.grade), preset=preset.name)


def without_preset(settings: EditSettings) -> EditSettings:
    """``settings`` with the colour grade and the preset's name taken off; the sliders stay where they are."""
    return replace(settings, grade=grademod.Grade(), preset="")


def remove_preset(settings: EditSettings, presets: Iterable[Preset]) -> EditSettings:
    """``without_preset``, but a white balance the user set stays. ``presets`` are the kept ones with the name of the
    photo's preset: where one of them still has its own shift on the photo, that shift goes. When none can be read,
    nobody can tell whose the white balance is, and it stays."""
    mine = {key: getattr(settings.grade, key) for key in ("temp", "tint")}
    for preset in presets:
        shift = {key: preset.grade[key] for key in mine if key in preset.grade}
        if shift and all(mine[key] == value for key, value in shift.items()):
            mine.update(dict.fromkeys(shift, 0))
            break
    return replace(settings, grade=grademod.Grade(**mine), preset="")


# ---------------------------------------------------------------------------
# The presets kept by the app
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Entry:
    """One kept preset: its group (a folder), its name and its file."""

    group: str
    name: str
    path: Path


def library_dir() -> Path:
    return config_dir() / LIBRARY_DIRNAME


def _is_preset_name(name: str) -> bool:
    return name.lower().endswith(PRESET_SUFFIXES) and not name.startswith(".")


def _sort_key(text: str) -> tuple:
    """Names in the order a person expects: "Winter 9" before "Winter 10", whatever the case."""
    parts: list = []
    number = ""
    word = ""
    for ch in text.casefold():
        if ch.isdigit():
            if word:
                parts.append((1, word))
                word = ""
            number += ch
        else:
            if number:
                parts.append((0, int(number)))
                number = ""
            word += ch
    if number:
        parts.append((0, int(number)))
    if word:
        parts.append((1, word))
    return tuple(parts)


def list_presets() -> list[Entry]:
    """Every kept preset, by group and name. Only the folders are read, not the files."""
    root = library_dir()
    entries: list[Entry] = []
    try:
        groups = [g for g in os.scandir(root) if g.is_dir(follow_symlinks=False) and not g.name.startswith(".")]
    except OSError:
        return []
    for group in groups:
        try:
            with os.scandir(group.path) as it:
                for item in it:
                    if _is_preset_name(item.name) and item.is_file(follow_symlinks=False):
                        entries.append(Entry(group.name, Path(item.name).stem, Path(item.path)))
        except OSError:
            continue
    return sorted(entries, key=lambda e: (_sort_key(e.group), _sort_key(e.name), e.path.name))


def groups(entries: Iterable[Entry]) -> dict[str, list[Entry]]:
    out: dict[str, list[Entry]] = {}
    for entry in entries:
        out.setdefault(entry.group, []).append(entry)
    return out


@lru_cache(maxsize=512)
def _load(path: str, mtime_ns: int, size: int) -> Preset:
    with open(path, "rb") as handle:
        data = handle.read(MAX_PRESET_BYTES + 1)
    return parse(os.path.basename(path), data)


def load(entry: Entry) -> Preset:
    """The preset of a kept file. Raises ``OSError`` or ``PresetError`` when the file went or was changed
    into something unusable."""
    st = os.stat(entry.path)
    return _load(str(entry.path), st.st_mtime_ns, st.st_size)


def _safe_part(text: str, fallback: str) -> str:
    """``text`` as a file or folder name that every system this app runs on accepts."""
    cleaned = "".join("_" if ch in '<>:"/\\|?*' or ord(ch) < 32 else ch for ch in text)
    cleaned = " ".join(cleaned.split()).strip(". ")[:100].strip(". ")
    if not cleaned:
        return fallback
    # a device name (NUL, CON.txt) is kept apart from the device by a leading underscore
    return f"_{cleaned}" if winnames.part_rewritten(cleaned) else cleaned


def _inside_library(path: Path) -> bool:
    root = library_dir().resolve()
    try:
        return Path(path).resolve().parent.parent == root
    except OSError:
        return False


def delete(entries: Iterable[Entry]) -> int:
    """Remove the app's copy of these presets (and a group's folder once it is empty). Returns how many went.
    Photos are not touched: one that used a preset keeps its look."""
    removed = 0
    folders: set[Path] = set()
    for entry in entries:
        if not _inside_library(entry.path) or not _is_preset_name(entry.path.name):
            continue
        try:
            fsutil.remove_file(entry.path)
            removed += 1
        except FileNotFoundError:
            pass
        folders.add(entry.path.parent)
    for folder in folders:
        try:
            fsutil.remove_dir(folder)  # only succeeds when empty
        except OSError:
            pass
    return removed


def export_zip(entries: Iterable[Entry], dest: Path) -> int:
    """Write the original files of ``entries`` into a zip at ``dest``, one folder per group. Returns how many
    were written. The zip is complete or not there."""
    dest = Path(dest)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".presets-", suffix=".tmp")
    count = 0
    try:
        with os.fdopen(fd, "wb") as handle, zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                try:
                    data = entry.path.read_bytes()
                except OSError:
                    continue
                archive.writestr(f"{entry.group}/{entry.path.name}", data)
                count += 1
        fsutil.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return count


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
@dataclass
class ImportReport:
    added: list[Entry] = field(default_factory=list)
    already: int = 0                                  # the same file was kept before
    skipped: Counter = field(default_factory=Counter)  # reason -> how many (see SKIP_WORDS)
    errors: list[str] = field(default_factory=list)   # sources that could not be opened, in plain words
    cancelled: bool = False

    @property
    def groups(self) -> list[str]:
        return sorted({entry.group for entry in self.added}, key=_sort_key)


# What the reasons mean, for the screen: (one, many)
SKIP_WORDS = {
    "brush": ("brush preset", "brush presets"),
    "print": ("print template", "print templates"),
    "other-kind": ("preset of another kind", "presets of another kind"),
    "not-a-preset": ("file that is not a Lightroom preset", "files that are not Lightroom presets"),
    "nothing-to-use": ("preset with nothing Fotothiki can apply", "presets with nothing Fotothiki can apply"),
    "unreadable": ("file that could not be read", "files that could not be read"),
    "too-large": ("file too large to be a preset", "files too large to be presets"),
}


def _suffix_of(name: str, suffixes: tuple[str, ...]) -> bool:
    return name.lower().endswith(suffixes)


def _mend_name(name: str) -> str:
    """A zip member's name that carries no "this is UTF-8" mark. Most such names are UTF-8 all the same, read
    here (or by the program that made the zip) as an old DOS code page: they are put back when they come out
    as proper UTF-8."""
    if name.isascii():
        return name
    for codec in ("cp437", "cp850"):
        try:
            return name.encode(codec).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return name


def _zip_members(path: Path) -> Iterator[tuple[str, str, Callable[[], bytes] | None]]:
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ArchiveError(f"{path.name} could not be opened: {exc}") from exc
    with archive:
        for info in archive.infolist():
            name = info.filename
            if not info.flag_bits & 0x800:
                name = _mend_name(name)
            parts = PurePosixPath(name.replace("\\", "/")).parts
            if info.is_dir() or not parts or "__MACOSX" in parts or not _is_preset_name(parts[-1]):
                continue
            group = parts[-2] if len(parts) > 1 else path.stem
            if info.file_size > MAX_PRESET_BYTES:
                yield group, parts[-1], None
                continue

            def read(info=info) -> bytes:
                with archive.open(info) as member:
                    return member.read(MAX_PRESET_BYTES + 1)

            yield group, parts[-1], read


def _tar_members(path: Path) -> Iterator[tuple[str, str, Callable[[], bytes] | None]]:
    try:
        archive = tarfile.open(path)
    except (OSError, tarfile.TarError) as exc:
        raise ArchiveError(f"{path.name} could not be opened: {exc}") from exc
    with archive:
        for info in archive:
            parts = PurePosixPath(info.name).parts
            if not info.isfile() or not parts or not _is_preset_name(parts[-1]):
                continue
            group = parts[-2] if len(parts) > 1 and parts[-2] not in (".", "/") else path.name.split(".")[0]
            if info.size > MAX_PRESET_BYTES:
                yield group, parts[-1], None
                continue

            def read(info=info) -> bytes:
                member = archive.extractfile(info)
                return member.read(MAX_PRESET_BYTES + 1) if member else b""

            yield group, parts[-1], read


def _folder_members(folder: Path, top_group: str) -> Iterator[tuple[str, str, Callable[[], bytes] | None]]:
    for current, dirs, files in os.walk(folder):  # never follows a link to a folder
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__MACOSX"]
        for name in files:
            if not _is_preset_name(name):
                continue
            path = Path(current) / name
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if not os.path.isfile(path) or fsutil.islink_quiet(path):
                continue
            group = top_group if Path(current) == folder else Path(current).name
            if st.st_size > MAX_PRESET_BYTES:
                yield group, name, None
            else:
                yield group, name, path.read_bytes


def _unpackers(archive: Path, out: Path) -> list[list[str]]:
    """The commands that may unpack ``archive`` into ``out``, for the programs found on this computer."""
    found: list[list[str]] = []

    def have(*names: str) -> str | None:
        for name in names:
            exe = shutil.which(name)
            if exe:
                return exe
        return None

    if exe := have("unar"):
        found.append([exe, "-quiet", "-force-overwrite", "-no-directory", "-output-directory", str(out), str(archive)])
    if exe := have("7zz", "7z", "7za"):
        found.append([exe, "x", "-y", "-bd", f"-o{out}", str(archive)])
    if exe := have("unrar"):
        found.append([exe, "x", "-o+", "-inul", str(archive), str(out) + os.sep])
    # tar is bsdtar on macOS and Windows, and bsdtar reads rar and 7z; GNU tar (Linux) does not
    if exe := have("bsdtar", *(("tar",) if sys.platform in ("darwin", "win32") else ())):
        found.append([exe, "-xf", str(archive), "-C", str(out)])
    return found


def _unpack(archive: Path, work: Path) -> Path:
    """Unpack a .rar or .7z into a new folder under ``work`` with whichever program manages it."""
    if not _unpackers(archive, work):
        raise ArchiveError(
            f"To open {archive.name} this computer needs a program that unpacks {archive.suffix} files "
            "(unar, 7-Zip or unrar). Unpack it yourself and import the folder instead.")
    for index in range(len(_unpackers(archive, work))):  # each program gets a folder of its own
        out = work / f"try{index}"
        out.mkdir()
        command = _unpackers(archive, out)[index]
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=_UNPACK_TIMEOUT, env=system_env(),
                                  **hidden_window())
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return out
    raise ArchiveError(f"{archive.name} could not be unpacked. Unpack it yourself and import the folder instead.")


def _keep(group: str, filename: str, data: bytes, report: ImportReport) -> None:
    """Check one preset file and store it."""
    try:
        parse(filename, data)
    except PresetError as exc:
        report.skipped[exc.reason] += 1
        return
    except RecursionError:
        report.skipped["unreadable"] += 1
        return
    folder = library_dir() / _safe_part(group, DEFAULT_GROUP)
    suffix = next(s for s in PRESET_SUFFIXES if filename.lower().endswith(s))
    stem = _safe_part(filename[:-len(suffix)], "Preset")
    folder.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        target = folder / (f"{stem}{suffix}" if number == 1 else f"{stem} ({number}){suffix}")
        try:
            if target.read_bytes() == data:
                report.already += 1
                return
        except FileNotFoundError:
            break
        except OSError:
            if number >= 1000:  # a name this system cannot open at all: give up, never go round for ever
                raise
        number += 1
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".import-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        fsutil.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    report.added.append(Entry(folder.name, target.stem, target))


def import_from(
    sources: Iterable[Path],
    *,
    progress: Callable[[int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> ImportReport:
    """Take in every develop preset found in ``sources``: preset files, folders (with their subfolders) and
    archives. A preset's group is the folder it sat in. A file kept before is not kept twice; another preset
    of the same name gets a number. ``progress`` is called with the number of files looked at so far.
    Nothing raises for a bad source: what could not be opened is told in ``ImportReport.errors``."""
    report = ImportReport()
    seen = 0
    with tempfile.TemporaryDirectory(prefix="fotothiki-presets-") as work:
        for index, source in enumerate(Path(s) for s in sources):
            try:
                if source.is_dir():
                    members = _folder_members(source, source.name)
                elif _suffix_of(source.name, ZIP_SUFFIXES):
                    members = _zip_members(source)
                elif _suffix_of(source.name, TAR_SUFFIXES):
                    members = _tar_members(source)
                elif _suffix_of(source.name, UNPACKER_SUFFIXES):
                    area = Path(work) / str(index)
                    area.mkdir()
                    members = _folder_members(_unpack(source, area), source.stem)
                elif _is_preset_name(source.name) and source.is_file():
                    members = iter([(DEFAULT_GROUP, source.name,
                                     source.read_bytes if source.stat().st_size <= MAX_PRESET_BYTES else None)])
                else:
                    report.errors.append(f"{source.name} is not a preset, a folder or an archive this app opens.")
                    continue
                for group, filename, read in members:
                    if cancelled is not None and cancelled():
                        report.cancelled = True
                        return report
                    seen += 1
                    if seen > MAX_MEMBERS:
                        report.errors.append(f"{source.name} holds too many files; the rest was left out.")
                        break
                    if read is None:
                        report.skipped["too-large"] += 1
                    else:
                        try:
                            data = read()
                        except Exception:  # a damaged member, a wrong password: this one file is skipped
                            report.skipped["unreadable"] += 1
                        else:
                            if len(data) > MAX_PRESET_BYTES:
                                report.skipped["too-large"] += 1
                            else:
                                _keep(group, filename, data, report)
                    if progress is not None:
                        progress(seen)
            except ArchiveError as exc:
                report.errors.append(str(exc))
            except OSError as exc:
                report.errors.append(f"{source.name} could not be read: {exc.strerror or exc}")
    return report


# ---------------------------------------------------------------------------
# Many photos at once
# ---------------------------------------------------------------------------
@dataclass
class BatchResult:
    before: dict[Path, EditSettings] = field(default_factory=dict)  # the photos changed, with what they had
    unchanged: list[Path] = field(default_factory=list)             # already looked like this
    failed: list[tuple[Path, str]] = field(default_factory=list)    # settings file could not be written
    cancelled: bool = False


def apply_to_files(
    preset: Preset,
    photos: Iterable[Path],
    *,
    progress: Callable[[int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> BatchResult:
    """Put ``preset`` on every photo in ``photos`` by writing their sidecars; the photos themselves are not
    touched. ``BatchResult.before`` is what :func:`restore_files` needs to take it back. (The desktop app goes
    through its edit session instead, so the open photo stays in step; this is the same thing without it.)"""
    result = BatchResult()
    for done, photo in enumerate(dict.fromkeys(Path(p) for p in photos), start=1):
        if cancelled is not None and cancelled():
            result.cancelled = True
            break
        try:
            with sidecar.saving:
                current = sidecar.load_edits(photo)
                after = apply(current, preset)
                if after == current:
                    result.unchanged.append(photo)
                else:
                    sidecar.save_edits(photo, after)
                    result.before[photo] = current
        except OSError as exc:
            result.failed.append((photo, exc.strerror or str(exc)))
        if progress is not None:
            progress(done)
    return result


def restore_files(before: dict[Path, EditSettings]) -> list[tuple[Path, str]]:
    """Undo of :func:`apply_to_files`: every photo gets back the sliders, the grade and the preset name it had.
    Its crop, spots and lens correction are left as they are now, in case they were changed since."""
    failed: list[tuple[Path, str]] = []
    for photo, old in before.items():
        try:
            with sidecar.saving:
                current = sidecar.load_edits(photo)
                sidecar.save_edits(photo, current.with_look(old).with_lens(current))
        except OSError as exc:
            failed.append((photo, exc.strerror or str(exc)))
    return failed
