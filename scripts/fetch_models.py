#!/usr/bin/env python3
"""Download the two face models Fotothiki uses into ``src/fotothiki/data/models``.

This is for the app-bundle builds (AppImage, macOS .app), which carry the models inside the package data
folder. They are not kept in the repository (38 MB). The build scripts run this before they package the
app; run it once by hand in a fresh checkout: ``python3 scripts/fetch_models.py``.

The list of models, their pinned URLs and SHA-256 sums live in ``src/fotothiki/core/models.py``. Users of
the wheel run ``fotothiki --fetch-models`` instead, which downloads into their cache folder.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "fotothiki"


def main() -> int:
    # core/models.py needs only the standard library (no Qt); importing it creates no user folders.
    sys.path.insert(0, str(SRC.parent))
    from fotothiki.core import models

    target = SRC / "data" / "models"
    try:
        models.fetch(target, progress=print)
    except models.FetchError as err:
        print(f"Failed: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
