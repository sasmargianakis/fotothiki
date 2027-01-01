#!/usr/bin/env python3
"""Compare ``fotothiki.core.lensfun`` with the Lensfun library, for every lens of the index.

    PYTHONPATH=src <python with lensfunpy, numpy and Pillow> scripts/check_lensfun.py <the Lensfun checkout>

``lensfunpy`` is a tool of this check only, never a part of the app: install it in a virtual environment of its own.
Each lens is taken at its measured focal lengths and between them, on a sensor like the measured one and on a smaller one,
through the same code that draws a photo (``core.lens``). The errors are pixels on a 6000 x 4000 photo, and for the
dark corners the relative error of the light. Exits with 1 when one is above the limit.

The library takes a picture's edge to be the middle of its outer pixels, Fotothiki their outer side. The formulas are
compared on the same frame, and that is what must agree; "its frame" is the difference with the library called for the same
6000 x 4000 pixels, for information.
"""

from __future__ import annotations

import collections
import json
import math
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

import lensfunpy
from fotothiki.core import lensfun
from fotothiki.core.lens import _BLUE, _GREEN, _RED, LensSettings, _light_table, _LIGHT_STEPS, _ProfileModel

W, H = 6000, 4000
POINTS = 41
LIMIT_PX, LIMIT_LIGHT = 0.5, 0.01
FLAGS = lensfunpy.ModifyFlags
_reference: dict = {}


def reference(folder: str) -> dict:
    """{(name, crop): lens} of the library. It reads version 1 of the format; what version 2 adds has no part here."""
    if not _reference:
        for path in sorted(Path(folder, "data", "db").glob("*.xml")):
            text = path.read_text(encoding="utf-8").replace('version="2"', 'version="1"')
            text = re.sub(r'\sreal-focal="[^"]*"', "", text)
            db = lensfunpy.Database(xml=text, load_common=False, load_bundled=False)
            for lens in db.lenses:
                _reference.setdefault((" ".join(lens.model.split()), round(lens.crop_factor, 3)), (lens, db))
    return _reference


def check(job: tuple[str, int]) -> list[tuple]:
    folder, number = job
    lens = lensfun._index().lenses[number]
    sets = lensfun._measurements(lens)
    camera = lensfun._Camera("", 1.0)
    lensfun._camera = lambda _shot: camera  # any crop factor, without a camera of the database
    found = []
    for crop in {s["crop"] * factor for s in sets for factor in (1.0, 1.3)}:
        camera = lensfun._Camera("", crop)
        picked = {kind: lensfun._closest(sets, kind, crop) for kind in ("distortion", "tca", "vignetting")}
        focals = sorted({row[0] for s in picked.values() if s for kind in ("distortion", "tca") for row in s.get(kind, [0])[1:]}
                        | {row[0] for s in picked.values() if s for row in s.get("vignetting", [0])[1:]})
        focals += [round((a + b) / 2, 1) for a, b in zip(focals, focals[1:])]
        for focal in focals:
            rows = picked["vignetting"]["vignetting"][1:] if picked["vignetting"] else []
            apertures = sorted({row[1] for row in rows}) or [8]
            for aperture in {apertures[0], round(math.sqrt(apertures[0] * apertures[-1]), 1)}:
                got = lensfun.profile(lens, lensfun.Shot(focal=focal, aperture=aperture))
                found += compare(folder, lens, picked, crop, focal, aperture, got)
    return found


def compare(folder, lens, picked, crop, focal, aperture, got) -> list[tuple]:
    out = []

    def modifier(kind: str, w: int, h: int, flags: int, **extra):
        there = reference(folder).get((lens.name, round(picked[kind]["crop"], 3)))
        if there is None:
            return None
        m = lensfunpy.Modifier(there[0], crop, w, h)
        m.initialize(focal, aperture, 1000.0, scale=1.0, flags=flags, **extra)
        return m

    def note(kind: str, error: float | None, more: str = "") -> None:
        model = picked[kind][kind][0]
        out.append((f"{kind} {model}{more}", error, lens.name, crop, focal, aperture))

    lines, tca, dark = (picked[k] for k in ("distortion", "tca", "vignetting"))

    def places(m, frame: int, colours: bool) -> list[tuple[int, np.ndarray, np.ndarray]]:
        """[(channel, radii in the corrected picture, the library's radii in the photo)], from the middle to a corner."""
        cx, cy = (W + frame - 1) / 2, (H + frame - 1) / 2
        x, y = np.linspace(cx, 0, POINTS).astype(int).tolist(), np.linspace(cy, 0, POINTS).astype(int).tolist()
        r = np.hypot(np.array(x) - cx, np.array(y) - cy)
        call = m.apply_subpixel_geometry_distortion if colours and lines is not None else (
            m.apply_subpixel_distortion if colours else m.apply_geometry_distortion)
        # one pixel at a time: for four and more the library uses quick approximations, up to 6 px off its own formula
        found = np.array([call(a, b, 1, 1)[0, 0] for a, b in zip(x, y)]).reshape(POINTS, -1, 2)
        away = np.hypot(found[..., 0] - cx, found[..., 1] - cy)
        return [(c, r, away[:, i]) for i, c in (enumerate((_RED, _GREEN, _BLUE)) if colours else [(0, _GREEN)])]

    def positions(kind: str, colours: bool, flags: int, settings: LensSettings, channels: tuple, name: str = "") -> None:
        for frame, label in ((1, ""), (0, ", its frame")):
            m = modifier(kind, W + frame, H + frame, flags)
            if m is None:
                return note(kind, math.nan)
            model, worst = _ProfileModel(W, H, settings), 0.0
            for channel, r, theirs in places(m, frame, colours):
                seen = theirs <= math.hypot(W, H) / 2  # beyond it there is no photo
                if channel in channels:
                    worst = max(worst, float(np.abs(r * model.factor(r, channel) - theirs)[seen].max()))
            note(kind, worst, name + label)

    if lines is not None:
        if got is None or not got.has("lines"):
            note("distortion", None)
        else:
            positions("distortion", False, FLAGS.DISTORTION, LensSettings(profile=got), (_GREEN,))
            if tca is not None and got.has("fringes") and tca["crop"] == lines["crop"]:
                positions("tca", True, FLAGS.DISTORTION | FLAGS.TCA, LensSettings(profile=got), (_RED, _BLUE), " + lines")
    if tca is not None:
        if got is None or not got.has("fringes"):
            note("tca", None)
        else:
            lines = None
            positions("tca", True, FLAGS.TCA, LensSettings(profile=got, lines=False), (_RED, _BLUE))
    if dark is not None:
        w, h = 300, 200
        m = modifier("vignetting", w + 1, h + 1, FLAGS.VIGNETTING, pixel_format=np.float32)
        if m is None:
            note("vignetting", math.nan)
        elif got is None or not got.has("corners"):
            note("vignetting", None)
        else:
            picture = np.ones((h + 1, w + 1, 3), np.float32)
            done = m.apply_color_modification(picture)
            table = _light_table(LensSettings(profile=got))
            yy, xx = np.mgrid[0:h + 1, 0:w + 1]
            r2 = ((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / (w * w + h * h) * 4
            ours = table[np.minimum(r2 * _LIGHT_STEPS, _LIGHT_STEPS).astype(int)]
            note("vignetting", float(np.abs(ours / picture[..., 1] - 1).max()) if done else math.nan)
    return out


def main() -> int:
    folder = sys.argv[1]
    count = len(lensfun._index().lenses)
    results = collections.defaultdict(list)
    with ProcessPoolExecutor(12) as pool:
        for found in pool.map(check, ((folder, n) for n in range(count)), chunksize=8):
            for name, error, *what in found:
                results[name].append((error, what))
    failed = False
    for name, found in sorted(results.items()):
        numbers = [e for e, _ in found if e is not None and not math.isnan(e)]
        left_out = sorted({what[0] for e, what in found if e is None})
        unknown = sorted({what[0] for e, what in found if e is not None and math.isnan(e)})
        limit = LIMIT_LIGHT if name.startswith("vignetting") else LIMIT_PX
        above = [(e, what) for e, what in found if e is not None and e > limit]
        failed |= not numbers or (bool(above) and not name.endswith("its frame"))
        print(json.dumps({"model": name, "compared": len(numbers), "worst": round(max(numbers, default=0), 4),
                          "99.9%": round(float(np.quantile(numbers, 0.999)), 4) if numbers else None,
                          "median": round(float(np.median(numbers)), 5) if numbers else None, "limit": limit,
                          "above": len(above), "not measured": sum(e is None for e, _ in found),
                          "not in the library": len(unknown)}))
        worst: dict = {}
        for e, what in sorted(above, key=lambda item: -item[0]):
            worst.setdefault(what[0], (e, what))
        for e, what in list(worst.values())[:30]:
            print("   above:", round(e, 3), *what)
        if left_out:
            print("   not measured or not possible:", len(left_out), "lenses:", "; ".join(left_out[:12]))
        if unknown:
            print("   not in the library:", "; ".join(unknown[:12]))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
