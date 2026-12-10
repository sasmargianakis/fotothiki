"""Find edited copies and duplicates under a folder. Read-only: nothing in the library is changed.

    .venv/bin/python scripts/find_duplicates.py FOLDER [--no-looks] [--csv OUT.csv] [--workers N]
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

from fotothiki.core import duplicates as dup
from fotothiki.core.duplicates import MetaCache

KINDS = (dup.KIND_IDENTICAL, dup.KIND_EDIT_COPY, dup.KIND_SAME_SHOT)
LOOKS = (dup.LOOK_SAME, dup.LOOK_SLIGHT, dup.LOOK_EDITED, dup.LOOK_CROPPED, dup.LOOK_UNKNOWN)
GB = 1024 ** 3


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--no-looks", action="store_true", help="group only; do not compare the pictures")
    ap.add_argument("--csv", type=Path, help="write one row per copy to this file")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    root = args.folder.resolve()
    if not root.is_dir():
        print(f"not a folder: {root}", file=sys.stderr)
        return 1

    cache = MetaCache()
    photos_seen = 0
    orphans = 0
    all_groups: list[dup.DuplicateGroup] = []
    copies_per_folder: Counter[Path] = Counter()

    def progress(folder: Path, done: int, total: int) -> None:
        print(f"\rfolder {done}/{total}\x1b[K", end="", file=sys.stderr, flush=True)

    for folder, groups in dup.find_in_tree(root, looks=not args.no_looks, cache=cache,
                                           workers=args.workers, progress=progress):
        photos = dup.scan_photos(folder)  # a listing only; the photos themselves are not opened
        photos_seen += len(photos)
        orphans += len(dup.edit_orphans(photos))
        all_groups.extend(groups)
        copies_per_folder[folder] = sum(len(g.copies) for g in groups)
    print("\r\x1b[K", end="", file=sys.stderr)
    cache.close()

    copies = [(g, c) for g in all_groups for c in g.copies]
    print(f"Root: {root}")
    print(f"Photos seen: {photos_seen}")
    print(f"Groups: {len(all_groups)}")
    print(f"Copies: {len(copies)}")
    print(f"Bytes of copies: {sum(c.photo.size for _, c in copies)} ({sum(c.photo.size for _, c in copies) / GB:.2f} GB)")

    print("\nCopies by kind and look (count / GB)")
    count: Counter = Counter()
    size: Counter = Counter()
    for _, c in copies:
        count[(c.kind, c.look)] += 1
        size[(c.kind, c.look)] += c.photo.size
    print(f"{'kind':<12}" + "".join(f"{look:>18}" for look in LOOKS) + f"{'total':>18}")
    for kind in KINDS:
        cells = [f"{count[(kind, look)]} / {size[(kind, look)] / GB:.2f}" for look in LOOKS]
        n = sum(count[(kind, look)] for look in LOOKS)
        s = sum(size[(kind, look)] for look in LOOKS)
        print(f"{kind:<12}" + "".join(f"{cell:>18}" for cell in cells) + f"{f'{n} / {s / GB:.2f}':>18}")

    print("\nCopies per top-level folder (count / GB)")
    top_count: Counter = Counter()
    top_size: Counter = Counter()
    for g, c in copies:
        rel = g.folder.relative_to(root)
        top = rel.parts[0] if rel.parts else "."
        top_count[top] += 1
        top_size[top] += c.photo.size
    for top in sorted(top_count):
        print(f"  {top}: {top_count[top]} / {top_size[top] / GB:.2f}")

    print(f"\nEdit-named files with no original: {orphans}")

    print("\nFolders with the most copies")
    for folder, n in copies_per_folder.most_common(15):
        if n:
            print(f"  {n:>6}  {folder}")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["folder", "original", "original_size", "copy", "copy_size", "kind", "look", "difference"])
            for g, c in copies:
                w.writerow([str(g.folder), g.original.name, g.original.size, c.photo.name, c.photo.size,
                            c.kind, c.look, "" if c.difference is None else f"{c.difference:.2f}"])
        print(f"\nWrote {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
