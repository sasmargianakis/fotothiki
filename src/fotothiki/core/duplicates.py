"""Find edited copies and duplicates of photos, folder by folder. Nothing here needs a display.

Nothing is ever changed: the module only reads photos (headers, and small decodes for the picture look)
and writes its own cache database in the app's cache folder.

Within one folder, photos are joined into groups by three kinds of link: identical content, an
edit-suffixed name (``A_edited.jpg`` next to ``A.jpg``) and the same shot (equal capture time, sub-second
and camera model). Groups never reach across folders.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import struct
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from .importer import _parse_exif_date, _read_ifd
from .library import PhotoInfo, is_raw, list_subfolders, scan_photos as _scan_photos
from .paths import cache_dir

KIND_IDENTICAL = "identical"
KIND_EDIT_COPY = "edit_copy"
KIND_SAME_SHOT = "same_shot"
_KIND_RANK = {KIND_IDENTICAL: 3, KIND_EDIT_COPY: 2, KIND_SAME_SHOT: 1}

LOOK_SAME = "same"
LOOK_SLIGHT = "slight"
LOOK_EDITED = "edited"
LOOK_CROPPED = "cropped"
LOOK_UNKNOWN = "unknown"

SAME_LOOK = 1.0  # mean absolute difference (0-255, all three channels) under which two pictures look the same
SLIGHT_LOOK = 6.0  # from SAME_LOOK up to here the copy is slightly changed; from here it is edited
ASPECT_TOLERANCE = 0.02
FINGERPRINT_SIDE = 32

_EDIT_SUFFIX = re.compile(r"(?i)[_ -]edit(ed)?([_ -]?\d+)?$")

_TAG_MODEL = 0x0110
_TAG_SOFTWARE = 0x0131
_TAG_EXIF_IFD = 0x8769
_TAG_DATE_ORIGINAL = 0x9003
_TAG_SUBSEC_ORIGINAL = 0x9291
_TAG_ORIENTATION = 0x0112


def is_edit_name(stem: str) -> bool:
    """True when ``stem`` ends in an edit suffix such as ``_edited``, ``_edited-1`` or ``-edit``."""
    return _EDIT_SUFFIX.search(stem) is not None


def base_stem(stem: str) -> str:
    """``stem`` without its trailing edit suffix."""
    return _EDIT_SUFFIX.sub("", stem)


# ---- metadata ------------------------------------------------------------------------------

@dataclass(frozen=True)
class ShotMeta:
    taken: datetime | None = None
    subsec: str = ""
    model: str = ""
    software: str = ""
    width: int = 0
    height: int = 0


EMPTY_META = ShotMeta()


def _ascii(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    return str(value).strip("\x00 \t\r\n") if value is not None else ""


def _read_tiff_meta(f) -> ShotMeta | None:
    """Header-only read of a TIFF-structured file (ARW, DNG, NEF ...): a few small reads, no pixels."""
    f.seek(0)
    head = f.read(8)
    if len(head) < 8 or head[:2] not in (b"II", b"MM") or head[2:4] not in (b"*\x00", b"\x00*"):
        return None
    end = "<" if head[:2] == b"II" else ">"
    (first,) = struct.unpack(end + "I", head[4:8])
    ifd0 = _read_ifd(f, first, end)

    def text(entry, limit=128) -> str:
        if entry is None or entry[0] != 2 or entry[1] > limit:
            return ""
        if entry[1] <= 4:  # stored inline in the value field
            return _ascii(struct.pack(end + "I", entry[2])[:entry[1]])
        f.seek(entry[2])
        return _ascii(f.read(entry[1]))

    taken = None
    subsec = ""
    pointer = ifd0.get(_TAG_EXIF_IFD)
    if pointer is not None and pointer[0] == 4:
        exif = _read_ifd(f, pointer[2], end)
        date = exif.get(_TAG_DATE_ORIGINAL)
        if date is not None and date[0] == 2 and 19 <= date[1] <= 64:
            f.seek(date[2])
            taken = _parse_exif_date(f.read(19).decode("ascii", "replace"))
        subsec = text(exif.get(_TAG_SUBSEC_ORIGINAL), 16)
    return ShotMeta(taken, subsec, text(ifd0.get(_TAG_MODEL)), text(ifd0.get(_TAG_SOFTWARE)))


def _read_pillow_meta(path: Path) -> ShotMeta:
    from PIL import Image

    with Image.open(path) as im:  # header only
        width, height = im.size
        exif = im.getexif()
        sub = exif.get_ifd(_TAG_EXIF_IFD)
        taken = sub.get(_TAG_DATE_ORIGINAL)
        return ShotMeta(
            _parse_exif_date(taken) if isinstance(taken, str) else None,
            _ascii(sub.get(_TAG_SUBSEC_ORIGINAL)),
            _ascii(exif.get(_TAG_MODEL)),
            _ascii(exif.get(_TAG_SOFTWARE)),
            width,
            height,
        )


def read_meta(path: Path) -> ShotMeta:
    """Capture time, camera and pixel size from the file header. Empty (never an error) when unreadable."""
    try:
        if is_raw(path):
            with open(path, "rb") as f:
                return _read_tiff_meta(f) or EMPTY_META
        return _read_pillow_meta(path)
    except Exception:
        return EMPTY_META


# ---- fingerprints --------------------------------------------------------------------------

@dataclass(frozen=True, eq=False)
class Fingerprint:
    aspect: float  # width / height of the upright picture
    pixels: np.ndarray  # FINGERPRINT_SIDE x FINGERPRINT_SIDE x 3, uint8 RGB


def _rgb_32(image) -> np.ndarray:
    from PIL import Image

    small = image.convert("RGB").resize((FINGERPRINT_SIDE, FINGERPRINT_SIDE), Image.Resampling.BILINEAR)
    return np.asarray(small, dtype=np.uint8).copy()


def _compute_fingerprint(path: Path) -> Fingerprint | None:
    from PIL import Image, ImageOps

    try:
        if path.suffix.lower() in (".jpg", ".jpeg"):
            with Image.open(path) as im:
                width, height = im.size
                if im.getexif().get(_TAG_ORIENTATION, 1) in (5, 6, 7, 8):
                    width, height = height, width
                im.draft("RGB", (160, 160))
                im.load()
                upright = ImageOps.exif_transpose(im)
                pixels = _rgb_32(upright)
            return Fingerprint(width / max(1, height), pixels)
        from .thumbnails import render_thumbnail

        image = render_thumbnail(path)
        return Fingerprint(image.width / max(1, image.height), _rgb_32(image))
    except Exception:
        return None


def fingerprint(path: Path) -> Fingerprint | None:
    """Aspect ratio and a 32x32 RGB picture of the upright photo; None when it cannot be decoded."""
    return _compute_fingerprint(Path(path))


def difference(a: Fingerprint, b: Fingerprint) -> float | None:
    """Mean absolute difference over all three channels (0-255); None when the aspect ratios differ by over 2 % (a crop)."""
    if abs(a.aspect - b.aspect) > ASPECT_TOLERANCE * max(a.aspect, b.aspect):
        return None
    return float(np.mean(np.abs(a.pixels.astype(np.int16) - b.pixels.astype(np.int16))))


# ---- cache ---------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
    meta_ok INTEGER NOT NULL DEFAULT 0,
    taken TEXT, subsec TEXT, model TEXT, software TEXT, width INTEGER, height INTEGER,
    fp_ok INTEGER NOT NULL DEFAULT 0, aspect REAL, fp BLOB,
    sha1 TEXT
)
"""


class MetaCache:
    """Reads and fingerprints remembered in a sqlite file, keyed by path, mtime and size.

    Safe to share between threads. If the database cannot be opened or written, the cache turns itself
    off and every lookup is a miss.
    """

    def __init__(self, path: Path | None = None):
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        try:
            target = Path(path) if path is not None else cache_dir() / "duplicates.sqlite"
            target.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(target), check_same_thread=False, timeout=10)
            db.execute(_SCHEMA)
            db.commit()
            self._db = db
        except Exception:
            self._db = None

    @property
    def enabled(self) -> bool:
        return self._db is not None

    def _row(self, photo: PhotoInfo) -> sqlite3.Row | tuple | None:
        return self._db.execute(
            "SELECT meta_ok, taken, subsec, model, software, width, height, fp_ok, aspect, fp, sha1 "
            "FROM files WHERE path=? AND mtime_ns=? AND size=?",
            (str(photo.path), photo.mtime_ns, photo.size),
        ).fetchone()

    def _upsert(self, photo: PhotoInfo, assignments: dict) -> None:
        key = (str(photo.path), photo.mtime_ns, photo.size)
        cur = self._db.execute("SELECT mtime_ns, size FROM files WHERE path=?", (key[0],)).fetchone()
        if cur is None or (cur[0], cur[1]) != (key[1], key[2]):
            self._db.execute("DELETE FROM files WHERE path=?", (key[0],))
            self._db.execute("INSERT INTO files (path, mtime_ns, size) VALUES (?,?,?)", key)
        sets = ", ".join(f"{name}=?" for name in assignments)
        self._db.execute(f"UPDATE files SET {sets} WHERE path=?", (*assignments.values(), key[0]))

    def _safely(self, fn, default=None):
        if self._db is None:
            return default
        with self._lock:
            try:
                return fn()
            except Exception:
                self._db = None  # broken: carry on without
                return default

    def get_meta(self, photo: PhotoInfo) -> ShotMeta | None:
        def run():
            row = self._row(photo)
            if row is None or not row[0]:
                return None
            taken = datetime.fromisoformat(row[1]) if row[1] else None
            return ShotMeta(taken, row[2] or "", row[3] or "", row[4] or "", row[5] or 0, row[6] or 0)

        return self._safely(run)

    def put_meta(self, photo: PhotoInfo, meta: ShotMeta) -> None:
        self._safely(lambda: self._upsert(photo, {
            "meta_ok": 1, "taken": meta.taken.isoformat() if meta.taken else None, "subsec": meta.subsec,
            "model": meta.model, "software": meta.software, "width": meta.width, "height": meta.height,
        }))

    def get_fingerprint(self, photo: PhotoInfo) -> tuple[bool, Fingerprint | None]:
        """``(known, fingerprint)``: known but None means the file was tried and cannot be decoded."""
        def run():
            row = self._row(photo)
            if row is None or not row[7]:
                return (False, None)
            if row[9] is None:
                return (True, None)
            if len(row[9]) != FINGERPRINT_SIDE ** 2 * 3:
                return (False, None)  # an older, differently shaped fingerprint: recompute
            pixels = np.frombuffer(row[9], dtype=np.uint8).reshape(FINGERPRINT_SIDE, FINGERPRINT_SIDE, 3).copy()
            return (True, Fingerprint(float(row[8]), pixels))

        return self._safely(run, (False, None))

    def put_fingerprint(self, photo: PhotoInfo, fp: Fingerprint | None) -> None:
        self._safely(lambda: self._upsert(photo, {
            "fp_ok": 1, "aspect": fp.aspect if fp else None, "fp": fp.pixels.tobytes() if fp else None,
        }))

    def get_sha1(self, photo: PhotoInfo) -> str | None:
        def run():
            row = self._row(photo)
            return row[10] if row else None

        return self._safely(run)

    def put_sha1(self, photo: PhotoInfo, digest: str) -> None:
        self._safely(lambda: self._upsert(photo, {"sha1": digest}))

    def commit(self) -> None:
        self._safely(lambda: self._db.commit())

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                try:
                    self._db.commit()
                    self._db.close()
                except Exception:
                    pass
                self._db = None


# ---- result types --------------------------------------------------------------------------

@dataclass(frozen=True)
class Copy:
    photo: PhotoInfo
    kind: str  # KIND_*: the strongest link tying it to the group
    look: str  # LOOK_*, against the group's original
    difference: float | None


@dataclass(frozen=True)
class DuplicateGroup:
    folder: Path
    original: PhotoInfo
    copies: tuple[Copy, ...]

    @property
    def size_of_copies(self) -> int:
        return sum(c.photo.size for c in self.copies)


# ---- grouping ------------------------------------------------------------------------------

class _Union:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _sha1(path: Path) -> str | None:
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def edit_orphans(photos: list[PhotoInfo]) -> list[PhotoInfo]:
    """Edit-named photos for which no photo with the plain name exists in the same list."""
    plain = {p.stem.lower() for p in photos if not is_edit_name(p.stem)}
    return [p for p in photos if is_edit_name(p.stem) and base_stem(p.stem).lower() not in plain]


def _original_key(p: PhotoInfo):
    return (is_edit_name(p.stem), not is_raw(p.path), -p.size, p.name.lower())


class _FolderRun:
    def __init__(self, folder: Path, photos: list[PhotoInfo], looks: bool, cache: MetaCache | None,
                 workers: int, cancelled: Callable[[], bool] | None):
        self.folder = folder
        self.photos = photos
        self.looks = looks
        self.cache = cache
        self.workers = max(1, workers)
        self.cancelled = cancelled or (lambda: False)
        self.meta: dict[int, ShotMeta] = {}
        self.fps: dict[int, Fingerprint | None] = {}

    # -- cached reads --
    def _meta_of(self, i: int) -> ShotMeta:
        photo = self.photos[i]
        found = self.cache.get_meta(photo) if self.cache else None
        if found is None:
            found = read_meta(photo.path)
            if self.cache:
                self.cache.put_meta(photo, found)
        return found

    def _fp_of(self, i: int) -> Fingerprint | None:
        photo = self.photos[i]
        if self.cache:
            known, fp = self.cache.get_fingerprint(photo)
            if known:
                return fp
        fp = _compute_fingerprint(photo.path)
        if self.cache:
            self.cache.put_fingerprint(photo, fp)
        return fp

    def _sha_of(self, i: int) -> str | None:
        photo = self.photos[i]
        digest = self.cache.get_sha1(photo) if self.cache else None
        if digest is None:
            digest = _sha1(photo.path)
            if digest is not None and self.cache:
                self.cache.put_sha1(photo, digest)
        return digest

    def _pool_map(self, fn, indices: list[int]) -> list:
        if not indices:
            return []
        if self.workers == 1 or len(indices) == 1:
            return [fn(i) for i in indices]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return list(pool.map(fn, indices))

    def prefetch_fps(self, indices) -> None:
        todo = [i for i in dict.fromkeys(indices) if i not in self.fps]
        for i, fp in zip(todo, self._pool_map(self._fp_of, todo)):
            self.fps[i] = fp

    # -- the work --
    def run(self) -> list[DuplicateGroup]:
        photos = self.photos
        n = len(photos)
        if n < 2:
            return []
        uf = _Union(n)
        edges: list[tuple[int, int, str]] = []

        def link(a: int, b: int, kind: str) -> None:
            edges.append((a, b, kind))
            uf.union(a, b)

        # identical: equal size, then equal hash (hashed only when sizes collide)
        by_size: dict[int, list[int]] = defaultdict(list)
        for i, p in enumerate(photos):
            by_size[p.size].append(i)
        clash = [i for ids in by_size.values() if len(ids) > 1 for i in ids]
        if self.cancelled():
            return []
        digests = dict(zip(clash, self._pool_map(self._sha_of, clash)))
        for ids in by_size.values():
            by_hash: dict[str, list[int]] = defaultdict(list)
            for i in ids:
                if len(ids) > 1 and digests.get(i):
                    by_hash[digests[i]].append(i)
            for same in by_hash.values():
                for j in same[1:]:
                    link(same[0], j, KIND_IDENTICAL)

        # edit copies, by name
        by_base: dict[str, list[int]] = defaultdict(list)
        for i, p in enumerate(photos):
            by_base[base_stem(p.stem).lower()].append(i)
        for ids in by_base.values():
            edited = [i for i in ids if is_edit_name(photos[i].stem)]
            for e in edited:
                for j in ids:
                    if j != e:
                        link(e, j, KIND_EDIT_COPY)

        # same shot, by capture time and camera
        if self.cancelled():
            return []
        self.meta = dict(zip(range(n), self._pool_map(self._meta_of, list(range(n)))))
        buckets: dict[tuple, list[int]] = defaultdict(list)
        for i in range(n):
            m = self.meta[i]
            if m.taken is not None:
                buckets[(m.taken, m.subsec, m.model)].append(i)
        pairs: list[tuple[int, int, bool]] = []  # (a, b, needs the visual check)
        for ids in buckets.values():
            for x in range(len(ids)):
                for y in range(x + 1, len(ids)):
                    a, b = ids[x], ids[y]
                    if uf.find(a) == uf.find(b):
                        continue
                    pa, pb = photos[a], photos[b]
                    if pa.stem.lower() == pb.stem.lower() and is_raw(pa.path) != is_raw(pb.path):
                        continue  # a camera's raw + jpg pair
                    ma, mb = self.meta[a], self.meta[b]
                    burst_risk = (not ma.subsec and ma.software == mb.software
                                  and (ma.width, ma.height) == (mb.width, mb.height))
                    pairs.append((a, b, burst_risk))
        if self.cancelled():
            return []
        self.prefetch_fps([i for a, b, risk in pairs if risk for i in (a, b)])
        for a, b, risk in pairs:
            if uf.find(a) == uf.find(b):
                continue
            if risk:
                fa, fb = self.fps.get(a), self.fps.get(b)
                d = difference(fa, fb) if fa and fb else None
                if d is None or d >= SAME_LOOK:
                    continue
            link(a, b, KIND_SAME_SHOT)

        # assemble the groups
        members: dict[int, list[int]] = defaultdict(list)
        for i in range(n):
            members[uf.find(i)].append(i)
        groups = [sorted(ids, key=lambda i: _original_key(photos[i])) for ids in members.values() if len(ids) > 1]
        if self.looks:
            self.prefetch_fps(i for ids in groups for i in ids if not self._identical_to_first(ids, i, edges))
        result = []
        for ids in groups:
            if self.cancelled():
                return []
            while len(ids) > 1:  # what a group leaves out (a camera pair and its own copies) is looked at again
                group, ids = self._build(ids, edges)
                if group is not None:
                    result.append(group)
        result.sort(key=lambda g: (g.original.name.lower(), g.original.name))
        return result

    @staticmethod
    def _identical_to_first(ids: list[int], i: int, edges) -> bool:
        return any(k == KIND_IDENTICAL and {a, b} == {ids[0], i} for a, b, k in edges) if i != ids[0] else False

    def _camera_pair(self, first: int, i: int) -> bool:
        """A raw original and the camera's own JPEG of it (same name, no edit suffix): a pair, not a copy.
        They can land in one group through an edited copy that carries the name of both."""
        a, b = self.photos[first], self.photos[i]
        return (is_raw(a.path) and not is_raw(b.path) and a.stem.lower() == b.stem.lower())

    def _build(self, ids: list[int], edges) -> tuple[DuplicateGroup | None, list[int]]:
        """The group around the first of ``ids``, and the photos it leaves out: the original's camera pair
        and whatever is tied only to that. They are sorted as they came, so they can be built in turn."""
        photos = self.photos
        first = ids[0]
        everyone = ids
        ids = [first] + [i for i in ids[1:] if not self._camera_pair(first, i)]
        member = set(ids)
        best: dict[int, str] = {}  # strongest link to the original
        any_best: dict[int, str] = {}  # strongest link to anything in the group
        for a, b, kind in edges:
            if a not in member or b not in member:
                continue  # a link to the camera pair that was left out says nothing about this group
            for x, y in ((a, b), (b, a)):
                if _KIND_RANK[kind] > _KIND_RANK.get(any_best.get(x), 0):
                    any_best[x] = kind
                if y == first and _KIND_RANK[kind] > _KIND_RANK.get(best.get(x), 0):
                    best[x] = kind
        copies = []
        used = {first}
        for i in ids[1:]:
            kind = best.get(i) or any_best.get(i)
            if kind is None:
                continue  # it was only tied to the camera pair that was left out
            used.add(i)
            look, diff = LOOK_UNKNOWN, None
            if self.looks:
                if best.get(i) == KIND_IDENTICAL:
                    look, diff = LOOK_SAME, 0.0
                else:
                    self.prefetch_fps([first, i])
                    fo, fc = self.fps.get(first), self.fps.get(i)
                    if fo is not None and fc is not None:
                        diff = difference(fo, fc)
                        look = _look_of(diff)
            copies.append(Copy(photos[i], kind, look, diff))
        rest = [i for i in everyone if i not in used]
        if not copies:
            return None, rest
        copies.sort(key=lambda c: c.photo.name.lower())
        return DuplicateGroup(self.folder, photos[first], tuple(copies)), rest


def _look_of(diff: float | None) -> str:
    if diff is None:
        return LOOK_CROPPED
    if diff < SAME_LOOK:
        return LOOK_SAME
    return LOOK_SLIGHT if diff < SLIGHT_LOOK else LOOK_EDITED


def _group_photos(folder: Path, photos: list[PhotoInfo], looks: bool, cache: MetaCache | None,
                  workers: int, cancelled) -> list[DuplicateGroup]:
    try:
        groups = _FolderRun(folder, photos, looks, cache, workers, cancelled).run()
    finally:
        if cache is not None:
            cache.commit()
    return groups


def scan_photos(folder: Path, *, cancelled: Callable[[], bool] | None = None) -> list[PhotoInfo]:
    """Only independent candidates: a file symlink can point at the very photo marked for Trash."""
    return _scan_photos(folder, follow_file_symlinks=False, cancelled=cancelled)


def find_in_folder(folder: Path, *, looks: bool = True, cache: MetaCache | None = None, workers: int = 4,
                   cancelled: Callable[[], bool] | None = None) -> list[DuplicateGroup]:
    """Duplicate groups among the photos directly in ``folder`` (not below it), sorted by the original's name."""
    folder = Path(folder)
    return _group_photos(folder, scan_photos(folder, cancelled=cancelled), looks, cache, workers, cancelled)


def tree_folders(root: Path, *, cancelled: Callable[[], bool] | None = None) -> list[tuple[Path, list[PhotoInfo]]]:
    """Every folder at or below ``root`` that directly holds photos, with those photos. Hidden folders are skipped."""
    found = []
    stack = [Path(root)]
    while stack:
        if cancelled is not None and cancelled():
            return []
        folder = stack.pop()
        photos = scan_photos(folder, cancelled=cancelled)
        if cancelled is not None and cancelled():
            return []
        if photos:
            found.append((folder, photos))
        stack.extend(reversed(list_subfolders(folder, follow_symlinks=False, cancelled=cancelled)))
    return found


def find_in_tree(root: Path, *, looks: bool = True, cache: MetaCache | None = None, workers: int = 4,
                 progress: Callable[[Path, int, int], None] | None = None,
                 cancelled: Callable[[], bool] | None = None) -> Iterator[tuple[Path, list[DuplicateGroup]]]:
    """Yield ``(folder, groups)`` for every folder below ``root`` that holds photos (folders without groups too)."""
    folders = tree_folders(root, cancelled=cancelled)
    total = len(folders)
    for done, (folder, photos) in enumerate(folders):
        if cancelled is not None and cancelled():
            return
        if progress is not None:
            progress(folder, done, total)
        groups = _group_photos(folder, photos, looks, cache, workers, cancelled)
        if cancelled is not None and cancelled():
            return
        yield folder, groups
    if progress is not None and total:
        progress(Path(root), total, total)
