"""Finding faces in a photo and turning each into numbers that can be compared. No Qt in this module.

Two small open models do the work, run with ONNX Runtime on the processor, on this computer only:

- **YuNet** (``face_detection_yunet_2023mar.onnx``, MIT) finds faces: a box, five points (the eyes, the
  nose tip, the mouth corners) and a score for each.
- **SFace** (``face_recognition_sface_2021dec.onnx``, Apache 2.0) turns a face, turned upright and cut to
  112 x 112 by its five points, into 128 numbers. Two faces of one person give numbers that point the same
  way: their cosine is high (:data:`SAME_PERSON`).

The models are not in the repository or the wheel: the bundled apps carry them, and everyone else runs
``fotothiki --fetch-models`` (see ``core/models.py``, which also says where they are looked for). Without
them, or without ONNX Runtime, :func:`problem` says so and nothing here is called.

Boxes and points are fractions of the upright, uncropped photo (0..1 from its top left corner), so they
do not depend on the size the photo was looked at, and stay right whatever the crop tool does later.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from . import models

DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = "face_recognition_sface_2021dec.onnx"

LOOK_PX = 1600  # the long edge a photo is looked at
_DET = 640  # YuNet's fixed input, square
_STRIDES = (8, 16, 32)
_FACE_PX = 112  # SFace's input
EMBED_DIM = 128
# where SFace expects the five points in its 112 x 112 input (the template it was trained with)
_TEMPLATE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                      [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float64)

SCORE_MIN = 0.80  # below this YuNet's finds are too often not faces
SCORE_MIN_TILE = 0.86  # the closer look finds small things; ask for more there
MIN_FACE_PX = 26  # narrower than this (at LOOK_PX) a face is too small to tell people apart
_NMS_IOU = 0.3
SAME_PERSON = 0.363  # cosine from which SFace's authors call two faces the same person

Box = tuple[float, float, float, float]  # x, y, width, height as fractions of the photo


@dataclass(frozen=True)
class Face:
    """One face found in a photo."""

    box: Box
    score: float
    points: tuple[tuple[float, float], ...]  # five (x, y) fractions; empty for a face marked by hand
    embedding: np.ndarray  # float32, length EMBED_DIM, unit length


def problem() -> str:
    """Why faces cannot be looked for on this computer; "" when they can."""
    if any(models.find(name) is None for name in (DETECTOR_FILE, RECOGNIZER_FILE)):
        return "The face models are not installed (run: fotothiki --fetch-models)."
    try:
        import onnxruntime  # noqa: F401
    except Exception:  # not installed, or its library does not load on this system
        return "ONNX Runtime is not installed."
    return ""


def available() -> bool:
    return problem() == ""


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------
def iou(a: Box, b: Box) -> float:
    """How much two boxes overlap: 0 (apart) to 1 (the same box)."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = min(ax + aw, bx + bw) - max(ax, bx)
    h = min(ay + ah, by + bh) - max(ay, by)
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / (aw * ah + bw * bh - inter)


def _nms(found: list[tuple[np.ndarray, np.ndarray, float]]) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """Keep the best-scored of every group of overlapping finds. Each is (box x y w h px, points 5x2 px, score)."""
    kept: list[tuple[np.ndarray, np.ndarray, float]] = []
    for item in sorted(found, key=lambda f: -f[2]):
        box = tuple(item[0])
        if all(iou(box, tuple(k[0])) <= _NMS_IOU and not _inside(box, tuple(k[0])) for k in kept):
            kept.append(item)
    return kept


def _inside(a: Box, b: Box) -> bool:
    """True when most of the smaller box lies in the other: the same face found at two scales."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = min(ax + aw, bx + bw) - max(ax, bx)
    h = min(ay + ah, by + bh) - max(ay, by)
    if w <= 0 or h <= 0:
        return False
    return w * h >= 0.6 * min(aw * ah, bw * bh)


def similarity_transform(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """The 2 x 3 matrix (rotation, one scale, shift; no mirroring) that best carries the points ``src`` onto
    ``dst`` in the least-squares sense (Umeyama)."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    mu_s, mu_d = src.mean(axis=0), dst.mean(axis=0)
    s, d = src - mu_s, dst - mu_d
    cov = d.T @ s / len(src)
    u, sing, vt = np.linalg.svd(cov)
    sign = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        sign[1] = -1.0
    rot = u @ np.diag(sign) @ vt
    var = (s ** 2).sum() / len(src)
    scale = float((sing * sign).sum() / var) if var > 0 else 1.0
    matrix = np.zeros((2, 3))
    matrix[:, :2] = scale * rot
    matrix[:, 2] = mu_d - scale * rot @ mu_s
    return matrix


def align(image: np.ndarray, points_px: np.ndarray) -> np.ndarray:
    """The face whose five points are ``points_px`` (pixels of ``image``), upright, 112 x 112 RGB."""
    forward = similarity_transform(points_px, _TEMPLATE)
    full = np.vstack([forward, [0.0, 0.0, 1.0]])
    inverse = np.linalg.inv(full)  # PIL wants output -> input
    coeffs = tuple(inverse[:2].reshape(-1))
    out = Image.fromarray(image).transform((_FACE_PX, _FACE_PX), Image.Transform.AFFINE, coeffs,
                                           resample=Image.Resampling.BILINEAR)
    return np.asarray(out)


def box_points(box_px: tuple[float, float, float, float]) -> np.ndarray:
    """Five points guessed from a box alone (a face marked by hand that the finder does not see): where
    eyes, nose and mouth sit in an average upright face."""
    x, y, w, h = box_px
    # the template's points as fractions of the face box YuNet would draw around it
    rel = np.array([[0.30, 0.38], [0.70, 0.38], [0.50, 0.60], [0.34, 0.80], [0.66, 0.80]])
    return rel * [w, h] + [x, y]


# ---------------------------------------------------------------------------
# the models
# ---------------------------------------------------------------------------
class Engine:
    """The two models, loaded once. Safe to call from several threads."""

    def __init__(self, folder: Path | None = None, threads: int = 2):
        import onnxruntime as ort

        def where(name: str) -> Path:
            path = Path(folder) / name if folder is not None else models.find(name)
            if path is None:
                raise FileNotFoundError(problem())
            return path

        options = ort.SessionOptions()
        options.log_severity_level = 3  # the model files carry harmless warnings
        options.intra_op_num_threads = max(1, threads)
        options.inter_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        self._detector = ort.InferenceSession(str(where(DETECTOR_FILE)), options, providers=providers)
        self._recognizer = ort.InferenceSession(str(where(RECOGNIZER_FILE)), options, providers=providers)
        self._det_in = self._detector.get_inputs()[0].name
        self._rec_in = self._recognizer.get_inputs()[0].name

    # ---- finding ---------------------------------------------------------------------------
    def _detect_square(self, square: np.ndarray, score_min: float) -> list[tuple[np.ndarray, np.ndarray, float]]:
        """Faces in a 640 x 640 RGB picture, in its pixels."""
        blob = square[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None]  # BGR, 0..255, as it was trained
        out = self._detector.run(None, {self._det_in: np.ascontiguousarray(blob)})
        found: list[tuple[np.ndarray, np.ndarray, float]] = []
        for i, stride in enumerate(_STRIDES):
            cls, obj, bbox, kps = (out[i][0, :, 0], out[3 + i][0, :, 0], out[6 + i][0], out[9 + i][0])
            score = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
            for idx in np.nonzero(score >= score_min)[0]:
                cols = _DET // stride
                r, c = divmod(int(idx), cols)
                cx = (c + bbox[idx, 0]) * stride
                cy = (r + bbox[idx, 1]) * stride
                w = math.exp(min(float(bbox[idx, 2]), 10.0)) * stride
                h = math.exp(min(float(bbox[idx, 3]), 10.0)) * stride
                points = (kps[idx].reshape(5, 2) + [c, r]) * stride
                found.append((np.array([cx - w / 2, cy - h / 2, w, h]), points.astype(np.float64),
                              float(score[idx])))
        return found

    def detect(self, image: np.ndarray) -> list[tuple[np.ndarray, np.ndarray, float]]:
        """Faces in an RGB uint8 picture: (box x y w h, five points, score), all in its pixels, best first.

        The whole picture is looked at once, shrunk to 640; then, if it is bigger, again in overlapping
        640 px tiles at up to twice that size, which finds the small faces of a group photo.
        """
        height, width = image.shape[:2]
        if height < 8 or width < 8:
            return []
        pil = Image.fromarray(image)
        found: list[tuple[np.ndarray, np.ndarray, float]] = []

        scale = _DET / max(width, height)
        small = pil if scale >= 1 else pil.resize((max(1, round(width * scale)), max(1, round(height * scale))),
                                                  Image.Resampling.BILINEAR)
        scale = small.width / width
        for box, points, score in self._detect_square(_pad(np.asarray(small)), SCORE_MIN):
            found.append((box / scale, points / scale, score))

        if max(width, height) > _DET * 1.25:
            scale2 = min(1.0, 2 * _DET / max(width, height))
            mid = pil if scale2 >= 1 else pil.resize((round(width * scale2), round(height * scale2)),
                                                     Image.Resampling.BILINEAR)
            scale2 = mid.width / width
            pixels = np.asarray(mid)
            for top in _tile_starts(mid.height):
                for left in _tile_starts(mid.width):
                    tile = _pad(pixels[top:top + _DET, left:left + _DET])
                    for box, points, score in self._detect_square(tile, SCORE_MIN_TILE):
                        if _cut_by_tile(box, left, top, mid.width, mid.height):
                            continue
                        box = box + [left, top, 0, 0]
                        found.append((box / scale2, (points + [left, top]) / scale2, score))
        return _nms(found)

    # ---- comparing -------------------------------------------------------------------------
    def embed_aligned(self, face: np.ndarray) -> np.ndarray:
        """The 128 numbers of an upright 112 x 112 RGB face, scaled to unit length."""
        blob = face.astype(np.float32).transpose(2, 0, 1)[None]  # RGB, 0..255
        vector = self._recognizer.run(None, {self._rec_in: np.ascontiguousarray(blob)})[0][0]
        norm = float(np.linalg.norm(vector))
        return (vector / norm if norm > 0 else vector).astype(np.float32)

    def embed(self, image: np.ndarray, points_px: np.ndarray) -> np.ndarray:
        return self.embed_aligned(align(image, points_px))

    # ---- a whole photo ---------------------------------------------------------------------
    def analyse(self, image: np.ndarray) -> list[Face]:
        """Every face in ``image`` that is big enough to tell people apart, biggest first."""
        height, width = image.shape[:2]
        min_px = MIN_FACE_PX * max(width, height) / LOOK_PX
        faces: list[Face] = []
        for box, points, score in self.detect(image):
            if box[2] < min_px:
                continue
            faces.append(Face(box=_fraction_box(box, width, height), score=round(score, 4),
                              points=tuple((float(x) / width, float(y) / height) for x, y in points),
                              embedding=self.embed(image, points)))
        return sorted(faces, key=lambda f: -(f.box[2] * f.box[3]))

    def face_at(self, image: np.ndarray, box: Box) -> Face:
        """The face in ``box`` (fractions), which a person marked by hand. The finder is asked to look at
        that part alone, enlarged; if it still sees no face there, the points are guessed from the box."""
        height, width = image.shape[:2]
        x, y, w, h = box[0] * width, box[1] * height, box[2] * width, box[3] * height
        pad = 0.6 * max(w, h)
        left, top = int(max(0, x - pad)), int(max(0, y - pad))
        right, bottom = int(min(width, x + w + pad)), int(min(height, y + h + pad))
        points = None
        if right - left >= 8 and bottom - top >= 8:
            part = image[top:bottom, left:right]
            best = 0.0
            for fbox, fpoints, _score in self.detect(part):
                moved = (fbox[0] + left, fbox[1] + top, fbox[2], fbox[3])
                overlap = iou(moved, (x, y, w, h))
                if overlap > max(best, 0.25):
                    best, points = overlap, fpoints + [left, top]
        if points is None:
            points = box_points((x, y, w, h))
        return Face(box=tuple(float(v) for v in box), score=0.0,
                    points=tuple((float(px) / width, float(py) / height) for px, py in points),
                    embedding=self.embed(image, np.asarray(points)))


def _pad(pixels: np.ndarray) -> np.ndarray:
    """``pixels`` (at most 640 each way) in the top left corner of a black 640 x 640 square."""
    h, w = pixels.shape[:2]
    if (h, w) == (_DET, _DET):
        return pixels
    square = np.zeros((_DET, _DET, 3), dtype=np.uint8)
    square[:h, :w] = pixels[:_DET, :_DET]
    return square


def _tile_starts(length: int) -> list[int]:
    """Where 640 px tiles start so that they cover ``length`` and overlap by at least a quarter."""
    if length <= _DET:
        return [0]
    count = math.ceil((length - _DET) / (_DET * 0.75)) + 1
    return [round(i * (length - _DET) / (count - 1)) for i in range(count)]


def _cut_by_tile(box: np.ndarray, left: int, top: int, width: int, height: int) -> bool:
    """True for a find that touches an inner edge of its tile: the face goes on in the next tile, where it
    is seen whole (or in the look at the whole picture)."""
    x, y, w, h = box
    edge = 2.0
    return ((x <= edge and left > 0) or (y <= edge and top > 0)
            or (x + w >= _DET - edge and left + _DET < width)
            or (y + h >= _DET - edge and top + _DET < height))


def _fraction_box(box: np.ndarray, width: int, height: int) -> Box:
    x = min(max(float(box[0]), 0.0), width - 1.0)
    y = min(max(float(box[1]), 0.0), height - 1.0)
    w = min(float(box[0] + box[2]), float(width)) - x
    h = min(float(box[1] + box[3]), float(height)) - y
    return (x / width, y / height, max(w, 1.0) / width, max(h, 1.0) / height)


_engine: Engine | None = None
_engine_lock = threading.Lock()


def engine() -> Engine:
    """The shared engine, loaded on first use (about a tenth of a second)."""
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = Engine()
        return _engine


def load_image(path: Path, px: int = LOOK_PX) -> np.ndarray:
    """The photo as it is looked at: upright, without its edits or crop, at most ``px`` on the long edge
    (a RAW file through its built-in preview). Raises ``thumbnails.ThumbnailError`` when it cannot be read."""
    from .thumbnails import render_preview

    return np.asarray(render_preview(Path(path), px))


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


def face_crop(image: np.ndarray, box: Box, size: int = 96, margin: float = 0.35) -> Image.Image:
    """A square picture of the face in ``box`` with some room around it, ``size`` px, for lists."""
    height, width = image.shape[:2]
    x, y, w, h = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    side = max(w, h) * (1 + 2 * margin)
    cx, cy = x + w / 2, y + h / 2
    left, top = cx - side / 2, cy - side / 2
    return Image.fromarray(image).crop((round(left), round(top), round(left + side), round(top + side))).resize(
        (size, size), Image.Resampling.LANCZOS)
