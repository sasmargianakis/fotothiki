"""The two face models: where they are looked for, and how they are downloaded. No Qt in this module.

They are not in the repository or the wheel (38 MB). The bundled apps carry them in the package data
folder (``fotothiki/data/models``, put there by ``scripts/fetch_models.py`` at build time). Everyone else
runs ``fotothiki --fetch-models`` once, which downloads them into the user's cache folder
(``cache_dir()/models``). :func:`find` looks in the package folder first, then in the user folder.

The models come from OpenCV's model zoo, at a fixed commit, and every download is checked against the
SHA-256 recorded here, so a changed or broken file is refused:

- YuNet face detection (MIT licence)
- SFace face recognition (Apache 2.0 licence)
"""

from __future__ import annotations

import hashlib
import os
import socket
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from .paths import cache_dir
from . import fsutil


class Model(NamedTuple):
    name: str
    url: str
    sha256: str


COMMIT = "48b10fa505aeb51fbd127fc60a5c660040e823b7"  # opencv/opencv_zoo
BASE = f"https://github.com/opencv/opencv_zoo/raw/{COMMIT}/models"
MODELS: tuple[Model, ...] = (
    Model("face_detection_yunet_2023mar.onnx", f"{BASE}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
          "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    Model("face_recognition_sface_2021dec.onnx", f"{BASE}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
          "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)

Opener = Callable[..., object]  # like urllib.request.urlopen: opener(url, timeout=...) -> readable, closable


class FetchError(Exception):
    """A download that did not work; the message is a plain sentence for the person running it."""


def package_dir() -> Path:
    """The folder inside the package where the bundled apps carry the models."""
    return Path(__file__).resolve().parent.parent / "data" / "models"


def user_dir() -> Path:
    """The folder ``fotothiki --fetch-models`` downloads into."""
    return cache_dir() / "models"


def find(name: str) -> Path | None:
    """The model file called ``name``: the package folder first, then the user folder; None if neither has it."""
    for folder in (package_dir(), user_dir()):
        path = folder / name
        if path.is_file():
            return path
    return None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(target_dir: Path | None = None, opener: Opener | None = None,
          progress: Callable[[str], None] = lambda line: None) -> list[Path]:
    """Download whatever of the models is missing or damaged into ``target_dir`` (default: the user folder).

    Each file goes to a temporary name in the same folder, is checked against its SHA-256 and only then
    renamed into place, so a half download or a wrong file never takes the real name. Files that are already
    there and whole are left alone. Raises :class:`FetchError`. Returns the paths of all the model files.
    """
    folder = Path(target_dir) if target_dir is not None else user_dir()
    open_url = opener or urllib.request.urlopen
    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for model in MODELS:
        target = folder / model.name
        paths.append(target)
        if target.is_file() and sha256(target) == model.sha256:
            progress(f"{model.name}: already here")
            continue
        progress(f"{model.name}: downloading")
        fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=model.name + ".", suffix=".part")
        try:
            try:
                with os.fdopen(fd, "wb") as out:
                    response = open_url(model.url, timeout=120)
                    try:
                        for block in iter(lambda: response.read(1 << 20), b""):  # type: ignore[attr-defined]
                            out.write(block)
                    finally:
                        close = getattr(response, "close", None)
                        if close:
                            close()
            except urllib.error.HTTPError as err:
                raise FetchError(f"{model.name}: the server answered \"{err.code} {err.reason}\" "
                                 f"for {model.url}.") from err
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as err:
                reason = getattr(err, "reason", err)
                raise FetchError(f"{model.name}: could not download it ({reason}). "
                                 "Check the internet connection and try again.") from err
            except OSError as err:
                raise FetchError(f"{model.name}: could not write it into {folder} ({err}).") from err
            got = sha256(Path(tmp_name))
            if got != model.sha256:
                raise FetchError(f"{model.name}: the download is not the expected file "
                                 f"(SHA-256 {got}), so it was not kept.")
            fsutil.replace(tmp_name, target)
            os.chmod(target, 0o644)
            progress(f"{model.name}: done")
        finally:
            if os.path.exists(tmp_name):
                fsutil.remove_file(tmp_name)
    return paths


def main(argv: list[str] | None = None) -> int:
    """``fotothiki --fetch-models``: download into the user folder, print progress, return the exit code."""
    import sys

    folder = user_dir()
    print(f"Fetching the face models into {folder}")
    try:
        fetch(folder, progress=print)
    except FetchError as err:
        print(f"Failed: {err}", file=sys.stderr)
        return 1
    print("The face models are ready.")
    return 0
