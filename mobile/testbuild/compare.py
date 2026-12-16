"""Desktop side of the Android test build: make the test inputs, run the same test here, compare the outputs.

    .venv/bin/python mobile/testbuild/compare.py prepare <samples>          # JPEG and preview from the RAW file
    .venv/bin/python mobile/testbuild/compare.py desktop <samples> <out>    # the image test on this computer
    .venv/bin/python mobile/testbuild/compare.py compare <desktop out> <phone out>

<samples> holds sony_a7m3.ARW (a CC0 sample from raw.pixls.us; see docs/design/android-test-build.md).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))
sys.path.insert(0, str(HERE / "android" / "app" / "src" / "main" / "python"))

import fotobench  # noqa: E402  (the same module the phone runs)
from fotothiki.core import decode, develop  # noqa: E402

RAW = "sony_a7m3.ARW"


def prepare(samples: Path) -> None:
    """The JPEG (the RAW file developed without edits, as a camera JPEG stand-in) and the 2000 px preview."""
    src = decode.load_source(samples / RAW)
    rgb = develop.render_full(src.linear, develop.EditSettings(), src.scene_referred)
    Image.fromarray(rgb).save(samples / "sony_a7m3.jpg", quality=92)
    preview = fotobench.make_preview(src.linear)
    np.save(samples / "preview.npy", preview)
    np.savez_compressed(samples / "preview.npz", linear=preview)
    for name in ("sony_a7m3.jpg", "preview.npy", "preview.npz"):
        print(f"{name}: {(samples / name).stat().st_size / 1e6:.1f} MB")


def desktop(samples: Path, out: Path) -> None:
    res = fotobench.run(str(samples / RAW), str(samples / "sony_a7m3.jpg"), str(samples / "preview.npy"), str(out))
    print(json.dumps(res, indent=2))


def _load(path: Path) -> np.ndarray:
    return np.load(path) if path.suffix == ".npy" else np.asarray(Image.open(path))


def compare(a: Path, b: Path) -> dict:
    """Largest difference per output, in its own units (16-bit codes for linear data, 0-255 for pictures)."""
    report = {}
    for name in sorted(p.name for p in a.iterdir() if p.suffix in (".npy", ".png")):
        if not (b / name).exists():
            report[name] = "missing on the phone"
            continue
        x, y = _load(a / name).astype(np.int32), _load(b / name).astype(np.int32)
        if x.shape != y.shape:
            report[name] = f"shapes differ: {x.shape} vs {y.shape}"
            continue
        d = np.abs(x - y)
        report[name] = {"max_difference": int(d.max()), "share_of_values_different": float((d > 0).mean()),
                        "values_off_by_more_than_1": int((d > 1).sum()), "shape": list(x.shape)}
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    {"prepare": prepare, "desktop": desktop, "compare": compare}[cmd](*map(Path, args))
