#!/usr/bin/env python3
"""Build ``src/fotothiki/data/lensfun/index.jsonl``, the compact copy of the Lensfun database the app reads.

    git clone https://github.com/lensfun/lensfun.git /some/folder
    git -C /some/folder checkout 87f8212fb2378b23f40b02cb9c826894970ebb3a
    python3 scripts/build_lensfun_index.py /some/folder

The same commit always gives the same file. To take a newer database, change ``COMMIT`` and run it again; then run
``scripts/check_lensfun.py`` and the tests. Needs only the standard library.

The result is adapted from the Lensfun database and stays under its licence, CC BY-SA 3.0: only the arrangement
changes, no number does. What is left out: comments, ``real-focal`` (it has no part in these corrections), the crop
marks, the names in other languages than English, and lenses without any measurement.

The first line is the index: where it comes from, the mounts, the cameras and the lenses. Each further line holds the
measurements of one lens, and the index says where it starts, so the app reads only the one it needs.
"""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

COMMIT = "87f8212fb2378b23f40b02cb9c826894970ebb3a"
DATE = "2026-12-27"
OUT = Path(__file__).resolve().parent.parent / "src" / "fotothiki" / "data" / "lensfun" / "index.jsonl"

# model -> its terms, in the order they are stored. A model that is not here is left out with a message: the app
# then says "Not measured for this lens".
MODELS = {
    "distortion": {"poly3": ("k1",), "poly5": ("k1", "k2"), "ptlens": ("a", "b", "c")},
    "tca": {"linear": ("kr", "kb"), "poly3": ("vr", "vb", "cr", "cb", "br", "bb")},
    "vignetting": {"pa": ("k1", "k2", "k3")},
}
_ONE = {"kr", "kb", "vr", "vb"}  # what these are when a file does not give them; the other terms are 0
_AXES = {"distortion": ("focal",), "tca": ("focal",), "vignetting": ("focal", "aperture", "distance")}


def _number(text: str) -> float | int:
    value = float(text)
    return int(value) if value == int(value) else value


def _text(node, tag: str) -> str:
    return " ".join((node.findtext(tag) or "").split())


def _names(node, tag: str) -> tuple[str, str]:
    """(the name as cameras write it, the name to show)."""
    plain, english = "", ""
    for child in node.findall(tag):
        text = " ".join((child.text or "").split())
        if child.get("lang") is None:
            plain = plain or text
        elif child.get("lang") == "en":
            english = english or text
    return plain, english or plain


def _ratio(text: str) -> float:
    if not text:
        return 1.5
    if ":" in text:
        a, b = text.split(":")
        return float(a) / float(b)
    return float(text)


def _measurements(lens, label: str) -> dict:
    """{kind: [model, [axes and terms], ...]} of one <lens>; only the first model of a kind, as Lensfun does."""
    found: dict = {}
    for calibration in lens.findall("calibration"):
        for node in calibration:
            if node.tag not in MODELS:
                continue
            model = node.get("model")
            terms = MODELS[node.tag].get(model)
            if terms is None:
                print(f"{label}: {node.tag} model {model!r} is unknown, left out", file=sys.stderr)
                continue
            rows = found.setdefault(node.tag, [model])
            if rows[0] != model:
                print(f"{label}: a second {node.tag} model, left out", file=sys.stderr)
                continue
            at = [_number(node.get(axis)) for axis in _AXES[node.tag]]
            row = at + [_number(node.get(term, "1" if term in _ONE else "0")) for term in terms]
            same = next((i for i, other in enumerate(rows) if i and other[:len(at)] == at), None)
            if same is None:
                rows.append(row)
            else:  # measured twice: the later one counts, as in Lensfun 0.3
                rows[same] = row
    return found


def _range(lens, tag: str) -> list:
    node = lens.find(tag)
    if node is None:
        return []
    if node.get("value"):
        return [_number(node.get("value"))] * 2
    return [_number(node.get("min")), _number(node.get("max"))] if node.get("min") and node.get("max") else []


def build(source: Path) -> bytes:
    mounts: dict[str, list[str]] = {}
    cameras, lenses = [], {}
    for path in sorted((source / "data" / "db").glob("*.xml")):
        root = ElementTree.parse(path).getroot()
        for node in root.findall("mount"):
            fits = mounts.setdefault(_text(node, "name"), [])
            fits += [" ".join(c.text.split()) for c in node.findall("compat") if c.text]
        for node in root.findall("camera"):
            cameras.append([_text(node, "maker"), _text(node, "model"), _text(node, "mount"),
                            _number(node.findtext("cropfactor"))])
        for node in root.findall("lens"):
            maker, _ = _names(node, "maker")
            name, shown = _names(node, "model")
            measured = _measurements(node, f"{path.name}: {name}")
            if not measured:
                continue
            entry = lenses.setdefault((maker, name), {"shown": shown, "mounts": [], "focal": [], "aperture": [],
                                                      "sets": []})
            entry["mounts"] += [m for m in (" ".join(m.text.split()) for m in node.findall("mount"))
                                if m not in entry["mounts"]]
            entry["focal"] = entry["focal"] or _range(node, "focal")
            entry["aperture"] = entry["aperture"] or _range(node, "aperture")
            entry["sets"].append({"crop": _number(node.findtext("cropfactor")),
                                  "aspect": round(_ratio(_text(node, "aspect-ratio")), 6), **measured})

    def line(data) -> bytes:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"

    listed, body, at = [], [], 0
    for (maker, name), entry in sorted(lenses.items()):
        numbers = line(entry["sets"])
        # [maker, name, name to show, mounts, focal range, aperture range, [[crop, what was measured]...], start, length]
        what = [[s["crop"], "".join(k for k, kind in (("l", "distortion"), ("f", "tca"), ("c", "vignetting"))
                                    if kind in s)] for s in entry["sets"]]
        listed.append([maker, name, "" if entry["shown"] == name else entry["shown"], entry["mounts"],
                       entry["focal"], entry["aperture"], what, at, len(numbers)])
        body.append(numbers)
        at += len(numbers)
    head = {
        "about": "Compact index of the Lensfun database, made by scripts/build_lensfun_index.py of Fotothiki. "
                 "Adapted from the Lensfun database, https://github.com/lensfun/lensfun, by the Lensfun contributors.",
        "license": "CC-BY-SA-3.0, https://creativecommons.org/licenses/by-sa/3.0/",
        "commit": COMMIT, "date": DATE,
        "mounts": {name: sorted(set(fits)) for name, fits in sorted(mounts.items()) if fits},
        "cameras": sorted(cameras), "lenses": listed,
    }
    return line(head) + b"".join(body)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    source = Path(sys.argv[1])
    at = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    changed = subprocess.run(["git", "-C", str(source), "status", "--porcelain", "data/db"], capture_output=True, text=True)
    if at != COMMIT or changed.stdout.strip():
        raise SystemExit(f"{source} must be a clean checkout of Lensfun's commit {COMMIT} (it is at {at or 'none'})")
    data = build(source)
    OUT.write_bytes(data)
    head = json.loads(data.split(b"\n", 1)[0])
    print(f"{OUT}: {len(data)} bytes, {len(head['cameras'])} cameras, {len(head['lenses'])} lenses")


if __name__ == "__main__":
    main()
