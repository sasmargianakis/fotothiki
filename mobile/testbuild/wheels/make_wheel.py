"""Pack a cross-built rawpy extension and rawpy's Python files into a wheel (used by build_rawpy.sh)."""

from __future__ import annotations

import argparse
import base64
import hashlib
import re
import zipfile
from pathlib import Path

PY_FILES = ("__init__.py", "enhance.py", "_version.py", "_rawpy.pyi", "py.typed")


def _record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return f"{name},sha256={digest},{len(data)}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True, help="the unpacked rawpy sdist")
    ap.add_argument("--ext", type=Path, required=True, help="the built _rawpy extension module")
    ap.add_argument("--tag", required=True, help="e.g. cp313-cp313-android_24_arm64_v8a")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    version = re.search(r'"([^"]+)"', (args.src / "rawpy" / "_version.py").read_text()).group(1)
    dist_info = f"rawpy-{version}.dist-info"
    files: dict[str, bytes] = {f"rawpy/{n}": (args.src / "rawpy" / n).read_bytes() for n in PY_FILES}
    files[f"rawpy/{args.ext.name}"] = args.ext.read_bytes()
    files[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: rawpy\nVersion: {version}\n"
        "Summary: RAW image processing for Python, a wrapper for libraw (Android build by Fotothiki's build_rawpy.sh)\n"
        "License: MIT\nRequires-Dist: numpy>=1.26.0\n"
    ).encode()
    files[f"{dist_info}/WHEEL"] = (
        f"Wheel-Version: 1.0\nGenerator: fotothiki-make_wheel\nRoot-Is-Purelib: false\nTag: {args.tag}\n"
    ).encode()
    files[f"{dist_info}/licenses/LICENSE"] = (args.src / "LICENSE").read_bytes()
    files[f"{dist_info}/licenses/LICENSE.LibRaw"] = (args.src / "LICENSE.LibRaw").read_bytes()

    record = [_record_line(n, d) for n, d in files.items()] + [f"{dist_info}/RECORD,,"]
    files[f"{dist_info}/RECORD"] = ("\n".join(record) + "\n").encode()

    args.out.mkdir(parents=True, exist_ok=True)
    wheel = args.out / f"rawpy-{version}-{args.tag}.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))  # same bytes on every build
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    print(wheel)


if __name__ == "__main__":
    main()
