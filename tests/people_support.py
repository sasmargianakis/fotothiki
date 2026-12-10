"""Helpers for the People tests: photos with made-up faces, so no test needs the real models."""

from __future__ import annotations

from pathlib import Path

import threading
import time

import numpy as np
from PIL import Image

from fotothiki.core import faceindex, facetags, otherscan
from fotothiki.core.sshsetup import SshTarget
from fotothiki.core.faces import EMBED_DIM, Face
from fotothiki.core.library import PhotoInfo
from fotothiki.people import PeopleManager


def vector(person: int, variant: int = 0) -> np.ndarray:
    """A unit vector for a face of made-up person number ``person``. Two variants of one person are close
    (cosine about 0.97); two persons are far apart (cosine about 0)."""
    base = np.zeros(EMBED_DIM, dtype=np.float32)
    base[person % EMBED_DIM] = 1.0
    wobble = np.zeros(EMBED_DIM, dtype=np.float32)
    wobble[(person * 7 + variant + 40) % EMBED_DIM] = 0.25 if variant else 0.0
    v = base + wobble
    return (v / np.linalg.norm(v)).astype(np.float32)


def make_photo(path: Path, size: tuple[int, int] = (120, 80), colour=(90, 120, 150)) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path, "JPEG")
    return path


class FakeFaces:
    """Stands in for the finder. ``faces[file name]`` is a list of (box, person number, variant): what
    "looking" at that photo finds. Names already in the photo's sidecar are joined on, as the real look does."""

    def __init__(self, faces: dict[str, list[tuple[tuple[float, float, float, float], int, int]]] | None = None):
        self.faces = dict(faces or {})
        self.looked: list[Path] = []

    def look(self, index: faceindex.FaceIndex, _engine, photo: PhotoInfo) -> bool:
        self.looked.append(photo.path)
        found = [Face(box=box, score=0.95, points=(), embedding=vector(person, variant))
                 for box, person, variant in self.faces.get(photo.path.name, [])]
        tags = facetags.load(photo.path)
        pairs = facetags.match(tags, [f.box for f in found])
        by_face = {b: tags[t] for t, b in pairs.items()}
        index.put(photo, [(face, by_face.get(i)) for i, face in enumerate(found)],
                  facetags.tags_mtime_ns(photo.path))
        return True

    def face_at(self, _image, box):  # the engine's part for a frame drawn by hand
        return Face(box=tuple(box), score=0.0, points=(), embedding=vector(99))


def make_comparison(same: int = 3, there: int | None = None, already: int = 0, only_there: int = 1,
                    only_here: int = 0) -> otherscan.Comparison:
    matches = tuple((i, PhotoInfo(Path(f"/lib/{i}.jpg"), str(i), "JPEG", 1, 10)) for i in range(same))
    return otherscan.Comparison(there=same + only_there if there is None else there, matches=matches,
                                already=already, only_there=only_there, only_here=only_here)


def make_source(name: str = "Studio PC") -> otherscan.Source:
    return otherscan.Source(name=name, target=SshTarget("studio-pc", "me", 22), remote_library="~/Library",
                            local_library=None)


class FakeOther:
    """Stands in for ``core.otherscan``. ``block`` makes ``download`` wait (honouring ``cancel``) until
    ``release`` is set; ``error`` is an exception to raise there; ``compare_error`` one for ``compare``."""

    CANCELLED = otherscan.CANCELLED
    OtherScanError = otherscan.OtherScanError

    def __init__(self, comparison: otherscan.Comparison | None = None, *, error: Exception | None = None,
                 compare_error: Exception | None = None, take_error: Exception | None = None, block: bool = False,
                 taken: int | None = None):
        self.comparison = comparison or make_comparison()
        self.error, self.compare_error, self.take_error = error, compare_error, take_error
        self.block = block
        self.release = threading.Event()
        self.started = threading.Event()
        self.taken = self.comparison.same if taken is None else taken
        self.downloads: list[tuple] = []
        self.compares: list[tuple] = []
        self.takes: list[tuple] = []

    def sentence(self, code: str, name: str) -> str:
        return f"sentence {code} {name}"

    def download(self, source, folder, *, on_progress=None, cancel=None):
        assert Path(folder).is_dir()
        self.downloads.append((source, Path(folder)))
        self.started.set()
        if on_progress:
            on_progress(0, 0)
            time.sleep(0.12)  # past the throttle
            on_progress(21_000_000, 34_000_000)
        if self.block:
            while not self.release.is_set():
                if cancel is not None and cancel.is_set():
                    raise otherscan.OtherScanError(otherscan.CANCELLED, "cancelled")
                self.release.wait(0.01)
        if self.error is not None:
            raise self.error
        file = Path(folder) / "faces.sqlite"
        file.write_bytes(b"x")
        if on_progress:
            on_progress(34_000_000, 34_000_000)
        return file, "/home/there/Library"

    def compare(self, file, photos, looked, local_library, remote_library):
        self.compares.append((file, list(photos), dict(looked), local_library, remote_library))
        if self.compare_error is not None:
            raise self.compare_error
        return self.comparison

    def take_over(self, index, file, comparison):
        self.takes.append((index, file, comparison))
        if self.take_error is not None:
            raise self.take_error
        return self.taken


def make_people(state, fake: FakeFaces, **kwargs) -> PeopleManager:
    """A PeopleManager over ``fake`` (no models, no real looking), with its record in the test's cache folder."""
    return PeopleManager(state, look=fake.look, engine=lambda: fake, problem=lambda: "", workers=1, **kwargs)


def settle(qapp, people: PeopleManager, timeout: float = 20.0) -> None:
    """Spin the event loop until nothing is being looked at or worked out."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if not people.busy():
            qapp.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("people manager did not settle")


BOX_A = (0.10, 0.10, 0.20, 0.30)
BOX_B = (0.60, 0.15, 0.20, 0.30)
