"""What a preview is (#23): how close is an edit made on a stored preview to one made on the exact data?

    PYTHONPATH=src .venv/bin/python mobile/testbuild/preview_formats.py <samples>

<samples> holds sony_a7m3.ARW's 2000 px linear preview (preview.npy) and its JPEG (sony_a7m3.jpg), as made by
`compare.py prepare`. For each way of storing a preview, the photo is edited with the same sliders on the stored
preview and on the exact linear 16-bit preview (which #12 measured against the desktop: within 1 step of 255), at
screen size and at the preview's full 2000 px, and the results are compared pixel by pixel.
"""

import io
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent / "android/app/src/main/python"))
import fotobench  # noqa: E402

from fotothiki.core import decode, develop  # noqa: E402
from fotothiki.core.develop import EditSettings  # noqa: E402

EDITS = {
    "six sliders": fotobench.SETTINGS,
    "lift shadows": EditSettings(exposure=2.0, shadows=100, blacks=50),
    "recover highlights": EditSettings(exposure=-2.0, highlights=-100, whites=-50),
}


def renders(linear: np.ndarray, scene: bool) -> dict:
    view, local = fotobench.slider_view(linear)
    full_local = develop.local_luminance(linear, develop.build_local_model(linear))
    out = {}
    for name, settings in EDITS.items():
        out["screen", name] = develop.render(view, local, settings, scene)
        out["2000 px", name] = develop.render(linear, full_local, settings, scene)
    return out


def stored(image: np.ndarray, fmt: str, **options) -> tuple[np.ndarray, int]:
    buf = io.BytesIO()
    Image.fromarray(image).save(buf, fmt, **options)
    size = buf.tell()
    buf.seek(0)
    return np.asarray(Image.open(buf).convert("RGB")), size


def gamma3(linear: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(np.power(linear.astype(np.float32) / 65535, 1 / 3) * 255), 0, 255).astype(np.uint8)


def from_gamma3(code: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(np.power(code.astype(np.float32) / 255, 3) * 65535), 0, 65535).astype(np.uint16)


def srgb8(linear: np.ndarray) -> np.ndarray:
    a = linear.astype(np.float32) / 65535
    v = np.where(a <= 0.0031308, 12.92 * a, 1.055 * np.power(a, 1 / 2.4) - 0.055)
    return np.clip(np.rint(v * 255), 0, 255).astype(np.uint8)


def report(label: str, exact: dict, linear: np.ndarray, size: int, scene: bool) -> None:
    got = renders(linear, scene)
    parts = []
    for key, want in exact.items():
        diff = np.abs(got[key].astype(np.int16) - want.astype(np.int16))
        parts.append(f"{key[0]} {key[1]}: max {diff.max()}, >2 {100 * (diff > 2).mean():.1f}%")
    print(f"{label:34s} {size / 1e6:5.2f} MB | " + " | ".join(parts), flush=True)


def main(samples: Path) -> None:
    raw = np.load(samples / "preview.npy")
    exact = renders(raw, True)
    print("RAW original (sony_a7m3.ARW)")
    code, size = stored(gamma3(raw), "PNG", optimize=True)
    report("  gamma 3, 8-bit PNG", exact, from_gamma3(code), size, True)
    code, size = stored(srgb8(raw), "JPEG", quality=98, subsampling=0)
    report("  sRGB 8-bit JPEG q98 4:4:4", exact, decode._SRGB_TO_LINEAR[code], size, True)
    code, size = stored(srgb8(raw), "JPEG", quality=95)
    report("  sRGB 8-bit JPEG q95", exact, decode._SRGB_TO_LINEAR[code], size, True)

    jpeg = fotobench.make_preview(decode.load_source(samples / "sony_a7m3.jpg").linear)
    exact = renders(jpeg, False)
    print("JPEG original (sony_a7m3.jpg)")
    code, size = stored(gamma3(jpeg), "PNG", optimize=True)
    report("  gamma 3, 8-bit PNG", exact, from_gamma3(code), size, False)
    code, size = stored(srgb8(jpeg), "JPEG", quality=98, subsampling=0)
    report("  smaller JPEG q98 4:4:4", exact, decode._SRGB_TO_LINEAR[code], size, False)
    for quality in (90, 95):
        code, size = stored(srgb8(jpeg), "JPEG", quality=quality)
        report(f"  smaller JPEG q{quality}", exact, decode._SRGB_TO_LINEAR[code], size, False)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
