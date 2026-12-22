"""Export edited photos to sized JPEG/WebP files. No Qt.

One photo is decoded and rendered once at full resolution and cut to its crop (``core.crop``: turns,
flip, straighten, crop rectangle); every requested size is then made from that 8-bit sRGB picture, so a
size with a fixed shape takes its centred region of the *cropped* picture: nothing more is lost when the
crop already has that shape. Originals are never written: any target that would replace a source photo is refused.

A target name that is already taken is replaced only when the file there is this same photo's earlier export (each
export file carries a small mark in its EXIF "Software" field: "Fotothiki export" and a short code of the source's
path). Anything else, such as a library photo that happens to sit at ``export/original/x.jpg``, is left alone and
the new file takes the next free name (``x-2.jpg``). A file made by another photo's export is not replaced either.
"""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import re
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
from PIL import Image, ImageCms

from . import crop as cropmod
from . import effects, lens
from . import retouch
from .decode import load_source
from .develop import EditSettings, render_full
from .move import publish_new
from .presets import Preset
from . import fsutil

FORMATS = {"jpeg": ".jpg", "webp": ".webp"}
FIT_CROP = "crop"
FIT_BORDER = "border"

_LANCZOS = Image.Resampling.LANCZOS


# ---------------------------------------------------------------------------
# Sizes
# ---------------------------------------------------------------------------
def target_size(preset: Preset, source_size: tuple[int, int]) -> tuple[int, int]:
    """Output (width, height) for a photo of ``source_size`` (width, height)."""
    sw, sh = source_size
    if preset.mode == "exact":
        return preset.width, preset.height
    if preset.mode == "original":
        return sw, sh
    if preset.mode == "width":
        scale = min(1.0, preset.width / sw)
    elif preset.mode == "long_edge":
        scale = min(1.0, preset.long_edge / max(sw, sh))
    else:
        raise ValueError(f"unknown preset mode {preset.mode!r}")
    if scale >= 1.0:
        return sw, sh
    return max(1, round(sw * scale)), max(1, round(sh * scale))


def fit_image(img: Image.Image, preset: Preset, fit: str) -> Image.Image:
    """Resize ``img`` (RGB) for ``preset``. ``fit`` only matters for ``exact`` presets."""
    iw, ih = img.size
    tw, th = target_size(preset, (iw, ih))
    if preset.mode != "exact":
        return img if (tw, th) == (iw, ih) else img.resize((tw, th), _LANCZOS)

    if fit == FIT_CROP:
        # Take the centred region with the target's aspect ratio straight from the source, then resample
        # it once: no intermediate rounding, so the result is exactly tw x th.
        if iw * th > ih * tw:  # photo is wider than the target
            cw = ih * tw / th
            box = ((iw - cw) / 2, 0.0, (iw + cw) / 2, float(ih))
        else:
            ch = iw * th / tw
            box = (0.0, (ih - ch) / 2, float(iw), (ih + ch) / 2)
        return img.resize((tw, th), _LANCZOS, box=box)
    if fit == FIT_BORDER:
        scale = min(tw / iw, th / ih)
        nw = min(tw, max(1, round(iw * scale)))
        nh = min(th, max(1, round(ih * scale)))
        canvas = Image.new("RGB", (tw, th), (0, 0, 0))
        canvas.paste(img.resize((nw, nh), _LANCZOS), ((tw - nw) // 2, (th - nh) // 2))
        return canvas
    raise ValueError(f"unknown fit {fit!r}")


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExportTarget:
    photo: Path
    preset: Preset
    path: Path


def plan_outputs(photos: Iterable[Path], presets: Iterable[Preset], dest: Path, fmt: str) -> list[ExportTarget]:
    """One target per photo and preset: ``dest/<preset id>/<stem><ext>``.

    Different sources sharing a stem get ``-2``, ``-3`` ... in input order, so a batch never overwrites
    itself. The same photo listed twice is exported once. An earlier export of the same photo is replaced when it is
    written; any other file at a name is left alone and the new file takes the next free one (``_save_atomic``).
    """
    ext = FORMATS[fmt]
    presets = list(presets)
    unique: list[Path] = []
    for photo in photos:
        photo = Path(photo)
        if photo not in unique:
            unique.append(photo)

    used: set[str] = set()
    names: dict[Path, str] = {}
    for photo in unique:
        n, name = 1, photo.stem
        while (name + ext).lower() in used:
            n += 1
            name = f"{photo.stem}-{n}"
        used.add((name + ext).lower())
        names[photo] = name

    return [
        ExportTarget(photo, preset, Path(dest) / preset.id / (names[photo] + ext))
        for photo in unique
        for preset in presets
    ]


def default_destination(folder: Path) -> Path:
    return Path(folder) / "export"


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
_icc_lock = threading.Lock()
_icc_bytes: bytes | None = None


def srgb_icc_profile() -> bytes:
    global _icc_bytes
    with _icc_lock:
        if _icc_bytes is None:
            _icc_bytes = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        return _icc_bytes


def _same_file(a: Path, b: Path) -> bool:
    try:
        if a.resolve() == b.resolve():
            return True
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def check_targets(targets: Iterable[ExportTarget], protected: Iterable[Path]) -> None:
    """Raise ``ValueError`` if any target would replace one of the ``protected`` source photos."""
    protected = [Path(p) for p in protected]
    for target in targets:
        for src in protected:
            if _same_file(target.path, src):
                raise ValueError(f"refusing to overwrite the original photo {src}")


_XML_BAD = re.compile("[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
XMP_MAX_BYTES = 60_000  # a JPEG's XMP segment holds at most 65 502 bytes


def xmp_packet(keywords: Iterable[str]) -> bytes | None:
    """A minimal XMP packet with ``keywords`` as ``dc:subject`` (what other programs and phones read as keywords),
    or None when there are none to write. The text is escaped, characters XML cannot hold are left out, a keyword
    appears once, and keywords that would not fit a JPEG's XMP segment are dropped from the end."""
    seen: set[str] = set()
    words: list[str] = []
    for word in keywords:
        word = _XML_BAD.sub("", str(word)).strip()
        if word and word not in seen:
            seen.add(word)
            words.append(word)

    def build(items: list[str]) -> bytes:
        bag = "".join(f"<rdf:li>{escape(w)}</rdf:li>" for w in items)
        return (
            '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:subject><rdf:Bag>{bag}</rdf:Bag></dc:subject>"
            "</rdf:Description></rdf:RDF></x:xmpmeta>\n"
            '<?xpacket end="w"?>'
        ).encode("utf-8")

    while words and len(build(words)) > XMP_MAX_BYTES:
        words.pop()
    return build(words) if words else None


_TAG_SOFTWARE = 0x0131
_MARK = "Fotothiki export"


def export_mark(photo: Path) -> str:
    """The mark an export of ``photo`` carries: the same photo (by its path) always gives the same text."""
    code = hashlib.sha1(os.fsencode(os.fspath(photo))).hexdigest()[:16]
    return f"{_MARK} {code}"


def is_export_of(path: Path, photo: Path) -> bool:
    """True when the file at ``path`` is an earlier export of ``photo``: a picture whose EXIF "Software" holds
    ``photo``'s mark. Anything else, or anything unreadable, is not (and so is never replaced)."""
    try:
        with Image.open(path) as img:
            return img.getexif().get(_TAG_SOFTWARE) == export_mark(photo)
    except Exception:  # noqa: BLE001 - not an image, damaged, a folder ...: not ours
        return False


def _save_atomic(img: Image.Image, path: Path, fmt: str, quality: int, keywords: Iterable[str] = (),
                 *, source: Path | None = None) -> Path:
    """Write ``img`` to ``path`` and return the path it really got. An export of ``source`` made earlier is
    replaced; any other file is never touched: the new file takes the next free name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    icc = srgb_icc_profile()
    if fmt == "jpeg":
        opts = dict(format="JPEG", quality=quality, optimize=True, progressive=True, icc_profile=icc)
    elif fmt == "webp":
        opts = dict(format="WEBP", quality=quality, method=4, icc_profile=icc)
    else:
        raise ValueError(f"unknown format {fmt!r}")
    xmp = xmp_packet(keywords)
    if xmp is not None:
        opts["xmp"] = xmp
    if source is not None:
        exif = Image.Exif()
        exif[_TAG_SOFTWARE] = export_mark(source)
        opts["exif"] = exif.tobytes()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            img.save(fh, **opts)
        n = 1
        while True:  # the name asked for, then -2, -3 ...
            final = path if n == 1 else path.with_name(f"{path.stem}-{n}{path.suffix}")
            if os.path.lexists(final):
                if source is not None and is_export_of(final, source):
                    fsutil.replace(tmp, final)  # this photo's own earlier export: the one thing a new export replaces
                    return final
            else:
                try:
                    publish_new(Path(tmp), final)  # never over a file that appeared since the check
                    return final
                except FileExistsError:
                    pass
            n += 1
    except BaseException:
        try:
            fsutil.remove_file(tmp)
        except FileNotFoundError:
            pass
        raise


def render_photo(photo: Path, settings: EditSettings) -> Image.Image:
    """Decode ``photo`` and render it at full resolution with its edits, Remove spots, crop and effects: an 8-bit
    sRGB picture. Export and sharing both start here, so a shared photo looks exactly like an exported one.
    A photo shown only from its preview is refused: a preview is never exported or shared as the photo."""
    from . import cloud

    original = cloud.original_path(Path(photo))
    src = load_source(original, allow_preview=False)
    if settings.lens.active():
        src = lens.correct_source(src, settings.lens, lens.focal35_of(original))
    linear = retouch.apply(src.linear, settings.spots)
    rgb = cropmod.apply(render_full(linear, settings, src.scene_referred), settings.crop)
    del linear
    rgb = effects.apply_full(rgb, settings)
    del src
    image = Image.fromarray(np.ascontiguousarray(rgb), "RGB")
    del rgb
    return image


def export_photo(
    photo: Path,
    settings: EditSettings,
    targets: list[ExportTarget],
    fmt: str,
    quality: int,
    fit: str,
    *,
    cancel: threading.Event | None = None,
    on_written: Callable[[Path], None] | None = None,
    protected: Iterable[Path] = (),
    keywords: Iterable[str] = (),
) -> None:
    """Decode ``photo`` once, render it once with its crop, and write every target. ``keywords`` (the photo's
    tags, when the user asked for them) go into each file as XMP ``dc:subject``; none, no XMP at all.

    Raises ``ValueError`` before touching the disk if a target would replace ``photo`` (or any path in
    ``protected``). ``cancel`` is checked before each file; ``on_written`` is called after each one.
    """
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    photo = Path(photo)
    check_targets(targets, [photo, *protected])
    if not targets or (cancel is not None and cancel.is_set()):
        return

    image = render_photo(photo, settings)
    for target in targets:
        if cancel is not None and cancel.is_set():
            return
        written = _save_atomic(fit_image(image, target.preset, fit), target.path, fmt, quality, keywords,
                               source=photo)
        if on_written is not None:
            on_written(written)


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExportJob:
    photo: Path
    settings: EditSettings
    targets: list[ExportTarget]
    keywords: tuple[str, ...] = ()  # written into each file as XMP keywords; empty for none


@dataclass
class ExportReport:
    written: list[Path] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)
    cancelled: bool = False


def default_workers() -> int:
    # Each photo in flight holds about 0.7 GB at 15 megapixels, so stay modest by default.
    return max(1, min(2, (os.cpu_count() or 2) // 2))


def _reason(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def run_export(
    jobs: list[ExportJob],
    fmt: str,
    quality: int,
    fit: str,
    progress: Callable[[int, int, Path], None] | None = None,
    cancel: threading.Event | None = None,
    workers: int | None = None,
) -> ExportReport:
    """Run ``jobs`` on a thread pool; one failing photo never stops the others.

    ``progress(done_files, total_files, last_path)`` is called after every written file, **from worker
    threads** (calls are serialised, but not on the caller's thread: marshal to the UI thread yourself).
    ``total_files`` counts every planned target, so after failures ``done`` may stay below it.
    """
    report = ExportReport()
    total = sum(len(j.targets) for j in jobs)
    lock = threading.Lock()
    protected = [j.photo for j in jobs]

    def on_written(path: Path) -> None:
        with lock:
            report.written.append(path)
            if progress is not None:
                progress(len(report.written), total, path)

    def run(job: ExportJob) -> None:
        if cancel is not None and cancel.is_set():
            return
        try:
            export_photo(job.photo, job.settings, job.targets, fmt, quality, fit,
                         cancel=cancel, on_written=on_written, protected=protected, keywords=job.keywords)
        except Exception as exc:  # noqa: BLE001 - report, never abort the batch
            with lock:
                report.failed.append((job.photo, _reason(exc)))

    with ThreadPoolExecutor(max_workers=workers or default_workers()) as pool:
        list(pool.map(run, jobs))

    failed_files = sum(len(j.targets) for j in jobs if any(j.photo == f[0] for f in report.failed))
    report.cancelled = bool(cancel is not None and cancel.is_set() and len(report.written) + failed_files < total)
    return report
