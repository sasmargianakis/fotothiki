"""Folders of generated pairs for the Duplicates page tests (and the screenshots)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image



def picture(seed, size=(64, 48), shift=(0, 0, 0)):
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 256, (6, 8, 3)).astype(np.int16)
    img = Image.fromarray(small.astype(np.uint8)).resize(size, Image.Resampling.BILINEAR)
    arr = np.asarray(img).astype(np.int16) + np.array(shift)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def save(path, seed=1, size=(64, 48), taken=None, subsec=None, model=None, shift=(0, 0, 0), quality=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    if subsec:
        exif.get_ifd(0x8769)[0x9291] = subsec
    if model:
        exif[0x0110] = model
    picture(seed, size, shift).save(path, quality=quality or (85 if "edit" in path.name else 92), exif=exif)
    return path


def make_scene(root: Path) -> dict[str, tuple[str, str]]:
    """Pairs of every kind, some in a subfolder. Returns {kind key: (original name, copy name)} of the pairs in
    ``root`` itself; each kind there has exactly one pair."""
    root = Path(root)
    save(root / "ident.jpg", seed=1)
    (root / "ident_copy.jpg").write_bytes((root / "ident.jpg").read_bytes())
    save(root / "same.jpg", seed=2)
    save(root / "same_edited.jpg", seed=2, shift=(1, 0, 0), quality=92)
    save(root / "slight.jpg", seed=3)
    save(root / "slight_edited.jpg", seed=3, shift=(3, 3, 3))
    save(root / "bright.jpg", seed=4)
    save(root / "bright_edited.jpg", seed=4, shift=(40, 0, -30))
    save(root / "crop.jpg", seed=5, size=(64, 48))
    save(root / "crop_edited.jpg", seed=5, size=(40, 48))
    save(root / "shot1.jpg", seed=6, taken="2026:05:05 12:00:00", model="ILCE-7M3", subsec="123")
    save(root / "holiday.jpg", seed=6, taken="2026:05:05 12:00:00", model="ILCE-7M3", subsec="123", shift=(30, 30, 30))
    save(root / "lonely.jpg", seed=9)
    return {
        "identical": ("ident.jpg", "ident_copy.jpg"),
        "same": ("same.jpg", "same_edited.jpg"),
        "slight": ("slight.jpg", "slight_edited.jpg"),
        "edited": ("bright.jpg", "bright_edited.jpg"),
        "cropped": ("crop.jpg", "crop_edited.jpg"),
        "same_shot": ("shot1.jpg", "holiday.jpg"),
    }

