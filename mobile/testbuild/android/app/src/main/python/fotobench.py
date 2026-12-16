"""The image test, run unchanged on the phone and on the desktop (mobile/testbuild/compare.py).

It uses Fotothiki's own ``fotothiki.core`` code, exactly as the desktop app does:
  * a RAW file and a JPEG through ``core.decode.load_source`` and ``core.develop.render_full``;
  * a preview-sized picture (2000 px long side, linear 16-bit), as issue #16 edits without the original:
    the time to open it, and the time for one slider update.
Every output is written to ``out_dir`` so the desktop can compare pixel by pixel.
"""

from __future__ import annotations

import json
import os
import platform
import resource
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import PIL
import rawpy
from PIL import Image

from fotothiki.core import decode, develop
from fotothiki.core.develop import EditSettings

# The six Light sliders, all away from zero, so every part of the tone code runs.
SETTINGS = EditSettings(exposure=0.7, contrast=25, highlights=-45, shadows=40, whites=12, blacks=-18)
PREVIEW_PX = 2000          # long side of the preview held for editing on the phone (#16)
VIEW_SIZE = (1080, 720)    # a landscape photo fitted to a phone screen held upright
UPDATES = 12               # slider moves timed for the median


def _t(fn, *args, **kwargs):
    start = time.perf_counter()
    value = fn(*args, **kwargs)
    return value, round((time.perf_counter() - start) * 1000.0, 1)


def versions() -> dict:
    return {
        "python": sys.version.split()[0],
        "machine": platform.machine(),
        "numpy": np.__version__,
        "pillow": PIL.__version__,
        "rawpy": rawpy.__version__,
        "libraw": ".".join(map(str, rawpy.libraw_version)),
        "libraw_flags": {k: v for k, v in rawpy.flags.items() if v},
        "cpus": os.cpu_count(),
    }


def make_preview(linear: np.ndarray, px: int = PREVIEW_PX) -> np.ndarray:
    """What the storage would hold for a RAW file: the developed linear data, scaled to ``px``."""
    h, w = linear.shape[:2]
    scale = px / max(h, w)
    return develop.resample(linear, (round(w * scale), round(h * scale)))


def slider_view(preview: np.ndarray, size: tuple[int, int] = VIEW_SIZE):
    """The pixels a screen shows, and their local-luminance map; built once when a photo opens."""
    view = develop.resample(preview, size)
    local = develop.local_luminance(view, develop.build_local_model(preview))
    return view, local


def slider_settings(i: int) -> EditSettings:
    """A different value on every move, so no lookup table comes from the cache."""
    return EditSettings(exposure=round(0.2 + 0.05 * i, 2), contrast=25, highlights=-45,
                        shadows=40 - i, whites=12, blacks=-18)


def _peak_mb() -> float:
    """The most memory this process has used so far (Linux and Android report kilobytes)."""
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def run(raw_path: str, jpeg_path: str, preview_path: str, out_dir: str, full: bool = True) -> dict:
    """The whole image test. ``preview_path`` is a .npy made on the desktop (compare.py prepare)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    res: dict = {"versions": versions(), "settings": SETTINGS.to_dict(), "times_ms": {}}
    t = res["times_ms"]

    # The preview: open it, then move sliders
    preview, t["preview_load_npy"] = _t(np.load, preview_path)
    npz = Path(preview_path).with_suffix(".npz")
    if npz.exists():
        _, t["preview_load_npz"] = _t(lambda p: np.load(p)["linear"], npz)
    (view, local), t["preview_prepare_view"] = _t(slider_view, preview)
    rgb, t["preview_first_render"] = _t(develop.render, view, local, SETTINGS, True)
    Image.fromarray(rgb).save(out / "preview_view_render.png")
    t["preview_open_total"] = round(t["preview_load_npy"] + t["preview_prepare_view"] + t["preview_first_render"], 1)

    moves = [_t(develop.render, view, local, slider_settings(i), True)[1] for i in range(UPDATES)]
    t["slider_update_view_median"] = statistics.median(moves)
    t["slider_update_view_max"] = max(moves)

    # The same at the preview's own size (zoomed in, or a larger screen)
    model = develop.build_local_model(preview)
    local_full = develop.local_luminance(preview, model)
    rgb = develop.render(preview, local_full, SETTINGS, True)
    Image.fromarray(rgb).save(out / "preview_full_render.png")
    moves = [_t(develop.render, preview, local_full, slider_settings(i), True)[1] for i in range(UPDATES // 2)]
    t["slider_update_2000px_median"] = statistics.median(moves)
    res["preview_shape"] = list(preview.shape)

    res["peak_memory_mb_after_preview"] = _peak_mb()  # the preview is done first, so this is its own peak

    # RAW at full size, as the desktop opens it in the single-photo view and for export
    if full:
        src, t["raw_open_full"] = _t(decode.load_source, Path(raw_path))
        rgb, t["raw_render_full"] = _t(develop.render_full, src.linear, SETTINGS, src.scene_referred)
        np.save(out / "raw_linear_full.npy", src.linear)
        Image.fromarray(rgb).save(out / "raw_render_full.png", compress_level=1)
        res["raw_size"] = list(src.full_size)
        del src, rgb

    # RAW at half size, as the desktop makes its edited thumbnails
    src, t["raw_open_half"] = _t(decode.load_source, Path(raw_path), half_size=True)
    rgb, t["raw_render_half"] = _t(develop.render_full, src.linear, SETTINGS, src.scene_referred)
    np.save(out / "raw_linear_half.npy", src.linear)
    Image.fromarray(rgb).save(out / "raw_render_half.png", compress_level=1)
    del src, rgb

    # JPEG: the same code, without the camera curve
    src, t["jpeg_open"] = _t(decode.load_source, Path(jpeg_path))
    rgb, t["jpeg_render_full"] = _t(develop.render_full, src.linear, SETTINGS, src.scene_referred)
    Image.fromarray(rgb).save(out / "jpeg_render_full.png", compress_level=1)
    del src, rgb

    res["peak_memory_mb_after_raw"] = _peak_mb()

    (out / "image_results.json").write_text(json.dumps(res, indent=2))
    return res


# --- the slider in the app's screen ------------------------------------------------------------------------
_state: dict = {}


def open_for_slider(preview_path: str, width: int, height: int) -> float:
    """Load a preview and fit it to ``width`` x ``height``; returns the milliseconds it took."""
    start = time.perf_counter()
    preview = np.load(preview_path)
    h, w = preview.shape[:2]
    scale = min(width / w, height / h)
    _state["view"], _state["local"] = slider_view(preview, (max(1, round(w * scale)), max(1, round(h * scale))))
    return (time.perf_counter() - start) * 1000.0


def render_rgba(exposure: float, shadows: int) -> bytes:
    """One slider update: the fitted preview with these values, as RGBA bytes for an Android Bitmap."""
    settings = EditSettings(exposure=exposure, contrast=SETTINGS.contrast, highlights=SETTINGS.highlights,
                            shadows=shadows, whites=SETTINGS.whites, blacks=SETTINGS.blacks)
    rgb = develop.render(_state["view"], _state["local"], settings, True)
    rgba = np.empty(rgb.shape[:2] + (4,), dtype=np.uint8)
    rgba[..., :3] = rgb
    rgba[..., 3] = 255
    return rgba.tobytes()


def view_size() -> list[int]:
    h, w = _state["view"].shape[:2]
    return [w, h]
