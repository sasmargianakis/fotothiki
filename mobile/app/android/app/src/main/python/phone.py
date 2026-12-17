"""Private library adapter. Android serialises calls on one worker, including across rotations."""
from dataclasses import replace
from datetime import datetime, timedelta
from functools import lru_cache
from io import BytesIO
import errno
import json
import os
import shutil
from pathlib import Path

from PIL import Image
from fotothiki.core import decode, develop, held, library, noreplace, sidecar, tagnames, thumbnails
from fotothiki.core import preview as stored

DAYS = 30


def use_logins():
    """Storage logins go to the Android Keystore (Logins.kt), never to a file. Only on the phone: the desktop
    check of this module runs without Java."""
    from java import jclass
    from fotothiki.core import secrets

    logins = jclass("org.fotothiki.Logins")
    secrets.use_store(secrets.Store(get=lambda n: logins.get(n), put=lambda n, v: logins.put(n, v),
                                    delete=lambda n: logins.delete(n), label="this phone's secure store"))


def check_login_put():
    """Emulator check: keep a random test marker (not a real login) and say what it is, to search for it."""
    from fotothiki.core import secrets

    marker = "marker-" + __import__("secrets").token_hex(8)
    secrets.set_secret("fotothiki-check", marker)
    return json.dumps({"backend": secrets.backend(), "same": secrets.get_secret("fotothiki-check") == marker,
                       "marker": marker})


def check_login_delete():
    from fotothiki.core import secrets

    before = secrets.get_secret("fotothiki-check") is not None
    secrets.delete_secret("fotothiki-check")
    return json.dumps({"was_there": before, "gone": secrets.get_secret("fotothiki-check") is None})


def viewer_cache(context, library_id):
    """Call on the viewer worker only. Android can reclaim cacheDir independently of filesDir."""
    from fotothiki.core.storagesync.viewer_cache import ViewerCache

    app = context.getApplicationContext()

    def wifi():
        from java import jclass

        NetworkCapabilities = jclass("android.net.NetworkCapabilities")

        manager = app.getSystemService("connectivity")
        network = manager.getActiveNetwork()
        caps = manager.getNetworkCapabilities(network) if network else None
        return bool(caps and caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI))

    return ViewerCache(Path(str(app.getCacheDir())), Path(str(app.getFilesDir())), library_id, wifi)


def start(folder, private=None):
    global root
    # Settings, the sync's own records and the cache live in the app's private folder ``private`` (by default two
    # levels above a library kept inside the app), never inside the library: the sync must not send its own records
    # to the storage. The library itself may be the shared Pictures/Fotothiki (phone_place.py).
    import os
    private = Path(private).resolve() if private else Path(folder).resolve().parents[1]
    os.environ.setdefault("FOTOTHIKI_CONFIG_DIR", str(private / "config"))
    os.environ.setdefault("FOTOTHIKI_CACHE_DIR", str(private / "cache"))
    try:
        use_logins()
    except ModuleNotFoundError as e:  # only the desktop check (check_phone.py), which has no Java
        if e.name != "java":
            raise
    root = Path(folder).resolve()
    root.mkdir(exist_ok=True, parents=True)
    held.ensure_held_local(root)
    held.seal(root, datetime.now())
    # The storage sync's own incoming folder is sealed only by the sync manager, under its lock.
    held.expire(root, DAYS, datetime.now(), storage_incoming=False)


def _changed(paths=()):
    """Tell storage sync the library changed, so that it syncs a minute after the owner stops. Nothing happens
    while sync is off, and nothing here may stop the owner's own change."""
    try:
        import phone_sync

        phone_sync.index_photos(paths)
        phone_sync.note_change()
    except Exception:
        pass


def path(rel):
    if not rel or any(p.startswith(".") or not p for p in rel.split("/")):
        raise ValueError("Choose a folder in the library.")
    target = root / rel
    if not target.resolve().is_relative_to(root):
        raise ValueError("Choose a folder in the library.")
    return target


def photos():
    def visit(folder):
        for sub in library.list_subfolders(folder):
            if not sub.is_symlink():
                yield from visit(sub)
        for p in sorted(folder.iterdir()):
            if library.is_image(p) and p.is_file() and not p.name.startswith("."):
                yield [p.relative_to(root).as_posix(), sidecar.load_tags(p), False]
    here = list(visit(root))
    seen = {row[0] for row in here}
    # Photos this phone does not keep, shown from their previews (#23): the third value says so.
    away = [[rel, sidecar.load_tags(root / rel), True] for rel in sorted(_previews()) if rel not in seen]
    return json.dumps(sorted(here + away, key=lambda row: row[0]))


def folders_here():
    """[[top folder, photos, bytes, other files]] of what "Free up space" would remove from this phone: every file
    the storage sync has in that folder (as its own walk finds them), not only the photos, and never the settings
    files, which a phone keeps for the whole library."""
    from fotothiki.core.storagesync import scan
    from fotothiki.core.storagesync.engine import is_settings

    found = {}
    for item in scan.walk(root):
        if not isinstance(item, scan.Found) or item.is_dir or "/" not in item.path or is_settings(item.path):
            continue
        top = item.path.split("/", 1)[0]
        count, size, other = found.get(top, (0, 0, 0))
        image = library.is_image(Path(item.path))
        found[top] = (count + image, size + item.size, other + (not image))
    return json.dumps([[top, n, size, other] for top, (n, size, other) in sorted(found.items())])


def _previews():
    """{library path: preview file} from the local index, even while sync is off."""
    try:
        import phone_sync

        return json.loads(phone_sync.previews())
    except Exception:
        return {}


def only_preview(rel):
    """True when only the preview of this photo is on the phone."""
    return not path(rel).is_file() and rel in _previews()


def original(rel):
    """The original of ``rel`` on the phone: in the library, or fetched into the cache for one use. None when
    only the preview is here."""
    p = path(rel)
    if p.is_file():
        return p
    import phone_sync

    fetched = phone_sync.fetched_path(rel) if phone_sync.enabled() else None
    return fetched if fetched is not None and fetched.is_file() else None


def import_file(temp, folder, name):
    """The picker supplies untrusted names. Publish only a decodable, complete, private copy."""
    if Path(name).name != name or name.startswith(".") or not library.is_image(Path(name)):
        raise ValueError("Choose a supported photo.")
    dest = path(folder)
    # A photo of that name (here, or on the storage and shown from its preview) is not a folder: a folder put in
    # its place would block it for good.
    shown = _previews()
    parts = folder.split("/")
    for i in range(1, len(parts) + 1):
        above = "/".join(parts[:i])
        if above in shown or (os.path.lexists(root / above) and not (root / above).is_dir()):
            raise ValueError("A photo has that name. Choose another folder.")
    dest.mkdir(parents=True, exist_ok=True)
    source = dest / name
    # Stage with the real extension for RAW detection, outside the visible library.
    staged = Path(temp).with_suffix(source.suffix)
    Path(temp).rename(staged)
    decode.load_source(staged, half_size=True)
    part = dest / f".{source.name}.{os.getpid()}.fotothiki-part"
    try:
        try:
            candidate = _publish(staged, source)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            # The library is Pictures/Fotothiki, on another volume than the app's cache: copy beside it first, so
            # the photo appears whole or not at all.
            shutil.copyfile(staged, part)
            candidate = _publish(part, source)
    finally:
        part.unlink(missing_ok=True)
    staged.unlink(missing_ok=True)
    _changed()
    return str(candidate)


def _publish(whole, source):
    """Name the finished file ``whole`` ``source``, or "name (2)", "name (3)"… Each name is taken only if it is
    free at that moment (core/noreplace.py): a file another writer puts there after a check is never replaced."""
    number = 1
    candidate = source
    while sidecar.sidecar_path(candidate).exists() or not noreplace.move_new(whole, candidate):
        number += 1
        candidate = source.with_name(f"{source.stem} ({number}){source.suffix}")
    return candidate


def light(settings):
    return json.dumps([getattr(settings, f) for f in develop.TONE_FIELDS])


def settings(rel, values=None):
    current = sidecar.load_edits(path(rel))
    if values is None:
        return current
    return replace(current, **dict(zip(develop.TONE_FIELDS, json.loads(values), strict=True)))


def edit(rel):
    return light(settings(rel))


def _settings_folder(rel):
    """A photo shown from its preview may be in a folder that is not on the phone yet: its settings file
    still goes there, as on every device."""
    p = path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def save(rel, values):
    sidecar.save_edits(_settings_folder(rel), settings(rel, values))
    _changed()


def tags(rel, names):
    sidecar.save_tags(_settings_folder(rel), tagnames.unique(json.loads(names)))
    _changed()


@lru_cache(maxsize=1)
def preview(p, mtime, edge):
    src = decode.load_source(p, half_size=True)
    return _fit(src, edge)


@lru_cache(maxsize=1)
def from_preview(file, mtime, edge):
    return _fit(stored.read(Path(file)), edge)


def _fit(src, edge):
    """Keep the original dimensions for scaling effects, but bound the working pixels on the phone."""
    h, w = src.linear.shape[:2]
    if max(h, w) <= edge:
        return src
    scale = edge / max(h, w)
    size = max(1, round(w * scale)), max(1, round(h * scale))
    return replace(src, linear=develop.resample(src.linear, size))


def small(rel, edge=1200):
    p = path(rel)
    if not p.is_file():
        file = _previews().get(rel)
        if file is None:
            raise ValueError("Photo unavailable.")
        return from_preview(file, Path(file).stat().st_mtime_ns, edge)
    return preview(p, p.stat().st_mtime_ns, edge)


def auto(rel):
    src = small(rel)
    return light(develop.auto_settings(src.linear, src.scene_referred))


THUMB_EDGE = 500  # the storage's thumbnails with edits (core/thumbnails.py STORAGE_THUMB_PX)


def stored_thumb(rel, edge):
    """A photo shown from its preview, small and as saved: the thumbnail with its current edits that the sync
    brought, made smaller to ``edge``. None when there is none for its current edits (it is drawn from the
    preview then, as before)."""
    if edge > THUMB_EDGE or path(rel).is_file():
        return None
    file = _previews().get(rel)
    if file is None:
        return None
    h = Path(file).stem
    code = sidecar.settings_token(settings(rel))
    thumb = Path(file).parent.parent / "thumbs" / h[:2] / (f"{h}.{code}.jpg" if code else f"{h}.jpg")
    try:
        with Image.open(thumb) as image:
            if max(image.size) <= edge:
                return thumb.read_bytes()
            image = image.convert("RGB")
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            out = BytesIO()
            image.save(out, "JPEG", quality=90)
            return out.getvalue()
    except OSError:
        return None


def render(rel, edge, values=None):
    if values is None:
        quick = stored_thumb(rel, edge)
        if quick is not None:
            return quick
    return _edited_jpeg(rel, edge, settings(rel, values), 92)


def _edited_jpeg(rel, edge, chosen, quality):
    image = thumbnails.render_edited(path(rel), chosen, source=small(rel, edge), px=edge)
    out = BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


def dimensions(rel):
    """The size a full-size export comes out at: the photo's, cut to its crop (as export draws it)."""
    p = path(rel)
    if not p.is_file():
        file = _previews().get(rel)
        if file is None:
            return ""
        w, h = stored.read(Path(file)).full_size
        return _cropped(rel, w, h)
    if library.is_raw(p):
        return ""
    with Image.open(p) as image:
        w, h = image.size
        if image.getexif().get(274, 1) in (5, 6, 7, 8):
            w, h = h, w
        return _cropped(rel, w, h)


def _cropped(rel, w, h):
    from fotothiki.core import crop as cropmod

    w, h = cropmod.output_size(settings(rel).crop, (w, h))
    return f"{w} × {h}"


def export(rel, limited, location):
    p = original(rel)
    if p is None:
        import phone_sync

        if not phone_sync.enabled() and only_preview(rel):
            raise ValueError("Storage sync is off. The full photo is on the storage.")
        raise ValueError("Fetch the original first.")
    # The desktop's own export picture: lens, Remove spots, Light, crop and straighten, effects. A crop or a removed
    # area made on any device is never undone in what the phone sends out; if that cannot be drawn here, nothing is.
    try:
        from fotothiki.core.export import render_photo
    except ImportError as exc:
        raise ValueError("This phone cannot draw the photo with all its edits, so it was not exported.") from exc
    image = render_photo(p, settings(rel))
    if limited:
        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
    # Start with empty metadata even when the owner opts into sharing GPS.
    exif = Image.Exif()
    if location:
        try:
            with Image.open(p) as source_file:
                gps = source_file.getexif().get_ifd(34853)
                if gps:
                    exif[34853] = gps
        except (OSError, KeyError, ValueError):
            pass
    out = BytesIO()
    image.save(out, "JPEG", quality=95, exif=exif)
    return out.getvalue(), image.width, image.height, bool(exif)


def delete(rel):
    photo = path(rel)
    if only_preview(rel):
        raise ValueError("This photo is not on this phone. Only its preview is here.")
    if not photo.is_file() or not library.is_image(photo):
        raise ValueError("Photo unavailable.")
    # Storage sync is told first that this is the owner's Delete, of the photo and its settings together: a
    # photo that is only missing here would count as "not kept on this phone" (as after Free up space).
    import phone_sync

    phone_sync.note_deleted([p.relative_to(root).as_posix() for p in (photo, sidecar.sidecar_path(photo))])
    held.ensure_held_local(root)
    held.seal(root, datetime.now())
    incoming = held.incoming_dir(root)
    incoming.mkdir()
    moved = []
    try:
        for p in (photo, sidecar.sidecar_path(photo)):
            if p.exists():
                target = incoming / p.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                p.rename(target)
                moved.append((p, target))
        if not held.seal(root, datetime.now()):
            raise OSError("Could not hold the photo.")
    except Exception:
        for p, target in reversed(moved):
            target.rename(p)
        raise
    preview.cache_clear()
    _changed([photo])


def day(d):
    # Android 10 printed "%-d" literally (seen on the API 29 emulator), so build the day here.
    return f"{d.day} {d:%b}"


def holding():
    return json.dumps([[b.name, f.rel, f.size, day(b.held_on), day(b.held_on + timedelta(days=DAYS))]
                       for b in held.batches(root) for f in b.files if library.is_image(Path(f.rel))])


def holding_summary():
    """What "Empty now" removes for good, as the owner is shown it: every file of every batch held here (settings
    files and repeated versions of a path included), and the names of those batches, so that only they go."""
    batches = held.batches(root)
    files = [f for b in batches for f in b.files]
    return json.dumps({"batches": [b.name for b in batches], "files": len(files), "bytes": sum(f.size for f in files),
                       "photos": sum(1 for f in files if library.is_image(Path(f.original)))})


def restore(batch, rel):
    """Put back the held photo ``rel`` of ``batch`` (as ``holding`` lists it) and its settings file, nothing else
    of that batch. Never over a file that is here."""
    found = next((b for b in held.batches(root) if b.name == batch), None)
    one = next((f for f in found.files if f.rel == rel), None) if found is not None else None
    if one is None:
        raise FileNotFoundError("That photo is not in the holding folder any more.")
    photo = path(one.original)
    settings_rel = sidecar.sidecar_path(photo).relative_to(root).as_posix()
    if photo.exists() or sidecar.sidecar_path(photo).exists():
        raise FileExistsError("A file is here already.")
    # The settings held with this version of the photo: the same version suffix, if the batch has several.
    suffix = one.rel[len(one.original):]
    side = next((f for f in found.files if f.original == settings_rel and f.rel[len(f.original):] == suffix), None)
    result = held.restore(root, batch, one.rel)
    if side is not None and one.original in result.restored:
        more = held.restore(root, batch, side.rel)
        result.restored.extend(more.restored)
        result.clashes.extend(more.clashes)
        result.failed.extend(more.failed)
    _changed(root / name for name in result.restored)
    if result.failed or result.clashes:
        raise OSError("Some files could not be restored.")


def empty(batches=None):
    """Remove for good what is held here. ``batches`` (JSON list): only the batches the owner was shown."""
    held.empty(root, None if batches is None else list(json.loads(batches)))


def check_sync_imports():
    """Emulator check: every module storage sync may load, and the first one that fails."""
    import importlib

    names = ["sqlite3", "ssl", "http.client", "xml.etree.ElementTree", "fotothiki.storagesync",
             "fotothiki.core.storage.s3", "fotothiki.core.storage.webdav", "fotothiki.core.storage.folder",
             "fotothiki.core.storagesync.check", "fotothiki.core.storage.sftp",
             "fotothiki.core.export"]  # export needs Pillow's ImageCms: without it the phone exports nothing
    out = {}
    for name in names:
        try:
            importlib.import_module(name)
            out[name] = "ok"
        except Exception as exc:
            out[name] = f"{type(exc).__name__}: {exc}"
    return json.dumps(out)


def check_reach():
    """Emulator check: can Python reach the test server on the computer (10.0.2.2:9010)?"""
    import http.client

    try:
        conn = http.client.HTTPConnection("10.0.2.2", 9010, timeout=5)
        conn.request("GET", "/minio/health/ready")
        return json.dumps({"status": conn.getresponse().status})
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def render_side(photo, edits, edge):
    """One side of a question: the photo at ``photo`` (a path in the library) drawn with ``edits`` (JSON of a
    settings file's edits; None: as its own settings file says)."""
    target = Path(photo).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Choose a photo in the library.")
    rel = target.relative_to(root).as_posix()
    chosen = settings(rel) if edits is None else develop.EditSettings.from_dict(json.loads(edits))
    return _edited_jpeg(rel, edge, chosen, 90)


def holding_all():
    """Every file held on this phone, settings files included, for the Sync page's holding folder."""
    return json.dumps([[b.name, f.rel, f.size, day(b.held_on), day(b.held_on + timedelta(days=DAYS))]
                       for b in held.batches(root) for f in b.files])


def restore_file(batch, rel):
    """Put one held file back where it was; never over a file that is here. Returns the Restored as JSON."""
    result = held.restore(root, batch, rel)
    _changed(root / name for name in result.restored)
    return json.dumps({"restored": result.restored, "clashes": result.clashes,
                       "failed": [path for path, _reason in result.failed]})


def check_codecs():
    """Emulator check: can the phone write and read back a lossless WebP exactly (the preview format of #23)?"""
    import io
    import time

    import numpy as np
    from PIL import features

    data = (np.arange(256 * 256 * 3, dtype=np.uint32) * 2654435761 % 251).astype(np.uint8).reshape(256, 256, 3)
    out = {"webp": features.check("webp"), "avif": features.check("avif"), "jpeg2000": features.check("jpg_2000")}
    try:
        buf = io.BytesIO()
        Image.fromarray(data).save(buf, "WEBP", lossless=True)
        buf.seek(0)
        start = time.perf_counter()
        back = np.asarray(Image.open(buf).convert("RGB"))
        out["webp_lossless_exact"] = bool((back == data).all())
        out["decode_ms"] = round((time.perf_counter() - start) * 1000, 1)
    except Exception as exc:
        out["webp_error"] = f"{type(exc).__name__}: {exc}"
    return json.dumps(out)
