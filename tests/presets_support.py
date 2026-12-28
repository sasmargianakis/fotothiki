"""Made-up presets and photos for the presets screens' tests (never a real pack)."""

from __future__ import annotations

import zipfile
from pathlib import Path

from PIL import Image

from fotothiki.core import lrpresets as lp
from test_lrpresets import BRUSH, LRTEMPLATE, OLD, PRINT, XMP


def make_library(config: Path) -> dict[str, list[Path]]:
    """Two groups: "Warm" (Warm film, Mono) and "Old" (Old school)."""
    root = config / lp.LIBRARY_DIRNAME
    files = {"Warm": {"Warm film.lrtemplate": LRTEMPLATE, "Mono.xmp": XMP}, "Old": {"Old school.lrtemplate": OLD}}
    out: dict[str, list[Path]] = {}
    for group, members in files.items():
        (root / group).mkdir(parents=True)
        out[group] = []
        for name, text in members.items():
            path = root / group / name
            path.write_text(text)
            out[group].append(path)
    return out


def make_zip(path: Path) -> Path:
    """Three presets in two groups, a brush preset, a print template and a note."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Pack/Sunny/Warm film.lrtemplate", LRTEMPLATE)
        archive.writestr("Pack/Sunny/Mono.xmp", XMP)
        archive.writestr("Pack/Retro/Old school.lrtemplate", OLD)
        archive.writestr("Pack/Brushes/Soften skin.lrtemplate", BRUSH)
        archive.writestr("Pack/Print.lrtemplate", PRINT)
        archive.writestr("Pack/readme.txt", "hello")
    return path


def make_photos(folder: Path, count: int = 4) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        path = folder / f"IMG_{i}.jpg"
        Image.new("RGB", (120, 80), (i * 30, 100, 160)).save(path)
        paths.append(path)
    return paths


def entry_named(entries, name: str):
    return next(e for e in entries if e.name == name)
