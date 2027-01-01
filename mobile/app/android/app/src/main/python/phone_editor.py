"""One editor per open photo. The session worker serialises rendering and saves."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

from fotothiki.core import crop, decode, develop, library, preview, thumbnails
from fotothiki.core.grade import WB_LIMIT, Grade
from phone_tags import document


WHITE_BALANCE = ("temp", "tint")


def merge_edits(edits, edited):
    """Put the fields the phone edits into ``edits``. The rest stays, in the colour grade too: curves and
    other fields a preset set on the desktop, and any a newer version added."""
    for key in (*develop.TONE_FIELDS, "crop"):
        edits[key] = edited[key]
    shift = edited.get("grade")
    shift = shift if isinstance(shift, dict) else {}
    grade = edits.get("grade")
    grade = dict(grade) if isinstance(grade, dict) else {}
    for key in WHITE_BALANCE:
        if key in grade or shift.get(key):
            grade[key] = shift.get(key, 0)
    if grade.keys() <= set(Grade().to_dict()) and Grade.from_dict(grade).is_default():
        edits.pop("grade", None)  # as the desktop saves a photo without a grade
    else:
        edits["grade"] = grade


class Drafts:
    """Local overrides only. Tag publication always starts from the catalogue sidecar."""
    def __init__(self, directory, tags):
        self.directory = directory
        self.tags = tags
        self.db = tags.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS drafts (
            path TEXT PRIMARY KEY, fingerprint TEXT, base TEXT, settings BLOB, folder TEXT
        )""")

        # A process killed between staging and committing leaves only an unreferenced
        # directory. Never infer pending changes from a directory listing.
        directory.mkdir(parents=True, exist_ok=True)
        live = {row[0] for row in self.db.execute("SELECT folder FROM drafts")}
        for child in directory.iterdir():
            if child.name.startswith(("save-", "working-")) and child.name not in live:
                shutil.rmtree(child, ignore_errors=True)

    def pending(self):
        return [r[0] for r in self.db.execute("SELECT path FROM drafts ORDER BY path")]

    def _render_legacy(self, session, photo, folder):
        # E2 saved local JPEGs only. Keep those intact until both new files exist.
        with (folder / "display").open("rb") as stream:
            if stream.read(12)[8:] == b"WEBP":
                return
        editor = Editor(session, photo, False)
        editor.save(editor.initial())

    def publish(self, session, path):
        """One explicit save/retry. Publish both immutable images before advertising edits."""
        from fotothiki.core.storagesync import derivatives as naming, records
        from fotothiki.core.storagesync.viewer import ViewerReader

        self.tags.require()
        row = self.db.execute("SELECT fingerprint,base,settings,folder FROM drafts WHERE path=?", (path,)).fetchone()
        if not row:
            return True
        fingerprint, base, settings, name = row
        folder = self.directory / name
        store = session.store
        reader = ViewerReader(store, self.tags.catalogue.library_id)
        catalogue = self.tags.catalogue

        def current():
            catalogue.refresh(reader)
            return next((p for p in catalogue.photos(path.rpartition("/")[0]) if p.path == path), None)

        photo = current()
        code = thumbnails.edits_code(settings)

        def compatible(p):
            return p and p.fingerprint == fingerprint and p.edits in (base, code)

        if not compatible(photo) or path in self.tags.pending():
            return False
        self._render_legacy(session, photo, folder)
        settings, folder = self.get(photo, editing=True)
        code = thumbnails.edits_code(settings)
        targets = naming.names(Path(path), fingerprint, settings)
        for target, kind in zip(targets[:2], ("thumb", "display"), strict=True):
            entry = store.stat(target)
            if entry is not None:
                if entry.is_dir or not entry.size:
                    raise ValueError("Invalid derivative on storage.")
                continue
            file = folder / kind
            with file.open("rb") as stream:
                store.write(target, stream, file.stat().st_size, only_if_absent=True)

        # The desktop might have moved or edited the photo during the uploads.
        photo = current()
        if not compatible(photo):
            return False
        if photo.edits != code:
            data = document(photo)
            edited = json.loads(settings)["edits"]
            # Merge only fields the phone actually edits. Keep the latest tags and faces.
            merge_edits(data.setdefault("edits", {}), edited)
            payload = json.dumps(data, indent=2).encode()
            if len(payload) > records.MAX_INLINE or thumbnails.edits_code(payload) != code:
                raise ValueError("Incompatible settings.")
            if not self.tags.write_settings(store, reader, photo, payload):
                return False
            photo = current()
            if not compatible(photo) or photo.edits != code:
                return False

        # Do not discard the only local view before the cache has accepted the result.
        session.cache.accept_edit(photo, folder)
        with self.db:
            self.db.execute("DELETE FROM drafts WHERE path=? AND folder=?", (path, folder.name))
            self.db.execute("DELETE FROM publishing WHERE path=?", (path,))
        shutil.rmtree(folder, ignore_errors=True)
        return True

    def usage(self):
        return sum(f.stat().st_size for (name,) in self.db.execute("SELECT folder FROM drafts")
                   for f in (self.directory / name).iterdir() if f.is_file())

    def get(self, photo, *, editing=False):
        row = self.db.execute("SELECT fingerprint,base,settings,folder FROM drafts WHERE path=?",
                              (photo.path,)).fetchone()
        if row:
            fingerprint, base, settings, folder = row
            if photo.fingerprint == fingerprint and photo.edits in (base, thumbnails.edits_code(settings)):
                return settings, self.directory / folder
            if editing:
                raise ValueError("This photo changed since the local edit.")
        return photo.settings, None

    def save(self, editor, state):
        self.tags.require()
        photo = editor.photo
        if self.db.execute("SELECT 1 FROM publishing WHERE path=?", (photo.path,)).fetchone():
            raise ValueError("Retry pending edit first.")
        _, old = self.get(photo, editing=True)
        data = document(photo)
        chosen = editor.settings(state)
        edits = dict(data.get("edits", {}))
        # Keep unsupported fields from the desktop intact, including future settings.
        merge_edits(edits, chosen.to_dict())
        data["edits"] = edits
        payload = json.dumps(data, indent=2).encode()
        folder = Path(tempfile.mkdtemp(prefix="save-", dir=self.directory))
        try:
            shutil.copyfile(editor.path, folder / editor.path.name)
            derivatives(folder, photo, payload)
            for file in folder.iterdir():
                # Windows only lets a file opened for writing be flushed.
                with file.open("r+b" if sys.platform == "win32" else "rb") as stream:
                    os.fsync(stream.fileno())
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,?,?)",
                                (photo.path, photo.fingerprint, photo.edits, payload, folder.name))
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if old:
            shutil.rmtree(old, ignore_errors=True)


def original_name(photo):
    return "photo" + Path(photo.path).suffix


def named_original(session, photo, temp):
    _, folder = session.drafts.get(photo)
    source = folder / original_name(photo) if folder else None
    if not source or not source.is_file():
        source = session.cache.fetch(session.reader, photo, "original")
    # LibRaw dispatches by extension. Android can forbid hard links within cacheDir.
    named = Path(temp) / original_name(photo)
    shutil.copyfile(source, named)
    with named.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != photo.fingerprint:
            raise ValueError("Editing source changed.")
    return named



def display_webp(image, target):
    """Android Pillow has no WebP codec. Hand lossless RGB to the platform encoder."""
    from fotothiki.core.storagesync.derivatives import WEBP_QUALITY

    if not hasattr(sys, "getandroidapilevel"):
        image.save(target, "WEBP", quality=WEBP_QUALITY)
        return
    from java import jclass

    factory = jclass("android.graphics.BitmapFactory")
    formats = jclass("android.graphics.Bitmap$CompressFormat")
    codec = formats.WEBP_LOSSY if sys.getandroidapilevel() >= 30 else formats.WEBP
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        png = Path(temp) / "rgb.png"
        image.save(png, "PNG", compress_level=1)
        bitmap = factory.decodeFile(str(png))
        if bitmap is None:
            raise ValueError("Could not decode the rendered photo.")
        try:
            stream = jclass("java.io.FileOutputStream")(str(target))
            try:
                if not bitmap.compress(codec, WEBP_QUALITY, stream):
                    raise OSError("WebP encoding failed.")
            finally:
                stream.close()
        finally:
            bitmap.recycle()


def derivatives(folder, photo, settings):
    """Use desktop rendering on a protected source, without making a new RAW PNG."""
    from fotothiki.core.storagesync.derivatives import DISPLAY_PX

    path = folder / original_name(photo)
    raw = library.is_raw(Path(photo.path))
    if path.is_file():
        source = decode.load_source(path, half_size=True, allow_preview=False)
    elif raw:
        path = folder / "raw.png"
        source = preview.read(path)
    else:
        raise ValueError("Missing draft source.")
    chosen = thumbnails.settings_from(settings)
    (folder / "thumb").write_bytes(thumbnails.encode_thumb(path, chosen, source))
    if raw and path.suffix.lower() != ".png" and max(source.linear.shape[:2]) < preview.PX:
        source = decode.load_source(path, allow_preview=False)
    image = thumbnails.render_edited(path, chosen, source=source, px=DISPLAY_PX)
    display_webp(image, folder / "display")


class Editor:
    def __init__(self, session, photo, original):
        session.tags.require()
        document(photo)
        self.photo = photo
        self.drafts = session.drafts
        data, folder = self.drafts.get(photo, editing=True)
        self.current = thumbnails.settings_from(data)
        # Keep a private working copy from the moment Edit opens. Android may
        # reclaim cacheDir at any time, including before the user taps Done.
        self.work = tempfile.TemporaryDirectory(prefix="working-", dir=self.drafts.directory)
        pinned = folder / original_name(photo) if folder else None
        self.raw_preview = (library.is_raw(Path(photo.path)) and not original
                            and not (pinned and pinned.is_file()))
        if self.raw_preview:
            raw = folder / "raw.png" if folder else None
            if not raw or not raw.is_file():
                raw = session.cache.fetch(session.reader, photo, "raw")
            self.path = Path(self.work.name) / "raw.png"
            shutil.copyfile(raw, self.path)
            source = preview.read(self.path)
        else:
            self.path = named_original(session, photo, self.work.name)
            source = decode.load_source(self.path, half_size=True, allow_preview=False)
        if folder and not (folder / self.path.name).exists():
            # Upgrade a local E2 draft without replacing its last good rendering.
            temp = folder / "source.part"
            shutil.copyfile(self.path, temp)
            temp.replace(folder / self.path.name)
        self.source = replace(source, linear=preview.fit(source.linear, 2048))
        self.small = replace(self.source, linear=preview.fit(self.source.linear, 1200))
        self.size = source.full_size

    def initial(self):
        return json.dumps(dict(light=self.light(self.current), wb=self.white_balance(self.current), wb_limit=WB_LIMIT,
                               crop=asdict(self.current.crop),
                               aspects={a.id: " ".join(filter(None, (a.group, a.label, a.text)))
                                        for a in crop.ASPECTS}, preview=self.raw_preview))

    @staticmethod
    def light(settings):
        return [getattr(settings, key) for key in develop.TONE_FIELDS]

    @staticmethod
    def white_balance(settings):
        return [getattr(settings.grade, key) for key in WHITE_BALANCE]

    def auto(self):
        return json.dumps(self.light(develop.auto_settings(self.small.linear, self.small.scene_referred)))

    def geometry(self, start, operation, value="", dx=0., dy=0.):
        c = crop.CropSettings.from_dict(json.loads(start))
        if operation == "aspect":
            c = crop.with_aspect(c, value, self.size)
        elif operation == "angle":
            c = crop.with_angle(c, float(value), self.size)
        elif operation == "turn":
            c = crop.turned(c, int(value), self.size)
        elif operation == "reset":
            c = crop.CropSettings()
        else:
            w, h = crop.oriented_size(self.size, c.turns)
            if operation == "move":
                c = crop.moved(c, dx*w, dy*h, self.size)
            elif operation in crop.HANDLES:
                ratio = crop.ratio_of(c.aspect, self.size, c.turns)
                c = crop.resized(c, operation, dx*w, dy*h, self.size, ratio)
            else:
                raise ValueError("Unknown gesture")
        return json.dumps(asdict(c))

    def settings(self, state):
        values = json.loads(state)
        tone = dict(zip(develop.TONE_FIELDS, values["light"], strict=True))
        shift = dict(zip(WHITE_BALANCE, values["wb"], strict=True))
        chosen = develop.EditSettings.from_dict(dict(tone, crop=values["crop"], grade=shift))
        grade = replace(self.current.grade, temp=chosen.grade.temp, tint=chosen.grade.tint)
        return replace(self.current.with_tone(chosen), crop=chosen.crop, grade=grade)

    def image(self, chosen, edge):
        return thumbnails.render_edited(self.path, chosen, self.small if edge <= 1200 else self.source, px=edge)

    def render(self, state, mode="light"):
        chosen = self.settings(state)
        if mode == "before":
            chosen = develop.EditSettings()
        elif mode == "frame":
            chosen = replace(chosen, crop=crop.CropSettings(turns=chosen.crop.turns, flip=chosen.crop.flip))
        image = self.image(chosen, 2048 if mode == "share" else 1200)
        data = io.BytesIO()
        image.save(data, "JPEG", quality=92)
        return data.getvalue()

    def save(self, state):
        self.drafts.save(self, state)
