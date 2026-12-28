"""Viewer session on the Android worker. No sync manager, device registration or disk scan."""
import json
import os
import time
from pathlib import Path

from fotothiki.core import secrets, storage_config as sc
from fotothiki.core.storagesync.catalogue import Catalogue
from fotothiki.core.storagesync.viewer import ViewerReader

LOGIN = "viewer-v1"


def _open(data):
    if data.get("existing"):
        config = sc.StorageConfig.load()
        if config.kind not in (sc.KIND_S3, sc.KIND_SFTP, sc.KIND_WEBDAV) or not config.enabled:
            raise ValueError("No previous connection.")
        return sc.open_storage(config)
    kind = data["kind"]
    if kind == "sftp":
        return _sftp(data)
    if not data["server"].lower().startswith("https://"):
        raise ValueError("Use HTTPS.")
    config = sc.StorageConfig(kind=kind)
    if kind == "s3":
        config.s3 = sc.S3Address(data["server"], data["bucket"], data["region"], data["folder"])
        config.normalize()
        return sc.open_storage(config, s3_login=(data["user"], data["password"]))
    if kind == "webdav":
        config.webdav = sc.WebDavAddress(data["server"], data["user"])
        config.normalize()
        return sc.open_storage(config, webdav_password=data["password"])
    raise ValueError("Unsupported storage.")


def _sftp(data):
    """Check a fingerprint obtained separately before password authentication. No key installation."""
    import base64
    import hashlib
    import paramiko
    from fotothiki.core.storage.sftp import SftpStorage
    from fotothiki.core.storage.base import WrongLogin

    expected = data["fingerprint"].strip()
    if not expected.startswith("SHA256:") or not data["password"]:
        raise ValueError("Supply the server fingerprint and password.")

    class Pinned(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            digest = hashlib.sha256(key.asbytes()).digest()
            if "SHA256:" + base64.b64encode(digest).decode().rstrip("=") != expected:
                raise WrongLogin("Server fingerprint does not match.")

    class ViewerSftp(SftpStorage):
        def _open_ssh(self):
            client = paramiko.SSHClient()
            try:
                client.set_missing_host_key_policy(Pinned())
                client.connect(self._host, self._port, username=self._user, password=data["password"],
                               allow_agent=False, look_for_keys=False, timeout=self._connect_timeout,
                               auth_timeout=self._connect_timeout, banner_timeout=self._connect_timeout)
                return client
            except Exception:
                client.close()
                raise

    return ViewerSftp(data["server"], int(data["port"]), data["user"], data["folder"], None, None)


class Session:
    def __init__(self, private, cache_factory):
        self.catalogue = Catalogue(Path(private) / "viewer")
        from phone_tags import Tags
        self.tags = Tags(Path(private) / "viewer", self.catalogue)
        from phone_editor import Drafts
        self.drafts = Drafts(Path(private) / "viewer" / "drafts", self.tags)
        self.factory = cache_factory
        self.store = self.reader = self.cache = None
        if self.catalogue.library_id:
            self.cache = self.factory(self.catalogue.library_id)

    def connected_before(self):
        return bool(self.catalogue.library_id)

    def connect(self, draft=""):
        login = draft or secrets.get_secret(LOGIN)
        if not login:
            raise ValueError("No saved login.")
        store = _open(json.loads(login))
        try:
            reader = ViewerReader(store, self.catalogue.library_id)
            self.catalogue.refresh(reader)
            if not self.cache:
                self.cache = self.factory(reader.library_id)
            if draft:
                secrets.set_secret(LOGIN, draft)
        except Exception:
            store.close()
            raise
        old = self.store
        self.store, self.reader = store, reader
        if old:
            old.close()

    def browse_group(self, section, label, by_date=False):
        groups = self.tags.groups()[section]
        if not label:
            self.photos = {}
            return json.dumps([[name, len(items)] for _, (name, items) in sorted(groups.items())])
        _, items = groups.get(label.casefold(), (label, []))
        photos = sorted(items, key=lambda p: (Path(p.path).name.casefold(), p.path))
        if by_date:
            photos.sort(key=lambda p: (p.mtime is None, -(p.mtime or 0)))
        self.photos = {photo.path: photo for photo in photos}
        return json.dumps([[p.path, -1] for p in photos])

    def browse(self, folder, by_date=False):
        albums = self.catalogue.albums(folder, by_date=by_date)
        photos = self.catalogue.photos(folder, by_date=by_date)
        self.photos = {photo.path: photo for photo in photos}
        return json.dumps([[a.path, a.photos] for a in albums] +
                          [[p.path, -2 if p.conflict else -1] for p in photos], ensure_ascii=False)

    def image(self, path, kind="thumb"):
        photo = self.photos[path]
        if photo.conflict or (kind != "original" and photo.edits is None):
            return ""
        if kind in ("thumb", "display"):
            _, folder = self.drafts.get(photo)
            if folder:
                return str(folder / kind)
        local = self.cache.lookup(photo, kind)
        if local:
            return str(local)
        if not self.reader:
            return ""
        return str(self.cache.fetch(self.reader, photo, kind))

    def pin(self, path):
        photo = self.photos[path]
        for kind in ("thumb", "display"):
            self.cache.fetch(self.reader, photo, kind, group="photo:" + path)

    def editing(self, enabled):
        self.tags.enabled = bool(enabled)

    def tag_names(self, paths):
        return self.tags.names([self.photos[path] for path in json.loads(paths)])

    def save_tags(self, paths, add, remove):
        self.tags.queue([self.photos[path] for path in json.loads(paths)], json.loads(add), json.loads(remove))

    def sync_tags(self):
        self.tags.require()
        if self.store is None:
            self.connect()
        return self.tags.publish(self.store)

    def sync_edits(self, path=None):
        self.tags.require()
        if self.store is None:
            self.connect()
        paths = [path] if path else self.drafts.pending()
        remaining = 0
        try:
            for item in paths:
                if not self.drafts.publish(self, item):
                    remaining += 1
        finally:
            if getattr(self, "photos", None):
                self.browse(next(iter(self.photos)).rpartition("/")[0])
        return remaining

    def storage_info(self):
        usage = self.cache.usage()
        drafts, = self.tags.db.execute("SELECT COUNT(*) FROM drafts").fetchone()
        return json.dumps(dict(drafts=drafts, draft_paths=self.drafts.pending(), draft_bytes=self.drafts.usage(), pending=self.tags.pending(), limit=self.cache.limit, wifi=bool(self.cache.wifi_only),
                               cached=usage.cached, thumbs=usage.thumbnails, displays=usage.displays,
                               editing=usage.editing, offline=usage.offline, groups=self.cache.groups()))

    def configure(self, limit, wifi):
        self.cache.configure(limit=int(limit), wifi_only=wifi)

    def clear(self):
        self.cache.clear()

    def remove(self, group):
        self.cache.remove_offline(group)

    def bulk(self, folder, progress):
        """Check cancellation between items. Keep completed pins for an interrupted retry."""
        from fotothiki.core.storage.base import NotFound, Offline
        from fotothiki.core.storagesync.viewer_cache import ALL_THUMBNAILS, InvalidPreview

        photos = list(self.catalogue.subtree(folder or ""))
        progress.total(len(photos))

        def selection():
            for n, photo in enumerate(photos, 1):
                if not progress.advance(n):
                    raise InterruptedError()
                yield photo

        group = ALL_THUMBNAILS if folder is None else "album:" + folder

        def pin(photo, kind):
            if photo.conflict or photo.edits is None:
                return False
            for delay in (1, 3, 10, 30, 60, 0):
                try:
                    if self.reader is None and not self.cache.lookup(photo, kind):
                        self.cache.require_bulk_network()
                        self._reopen()
                    try:
                        self.cache.fetch(self.reader, photo, kind, group=group)
                    except (NotFound, InvalidPreview):
                        return False
                    return True
                except (Offline, ConnectionError, TimeoutError) as error:
                    if str(error) == "Waiting for Wi-Fi.":
                        raise
                    self.reader = None
                    if not delay:
                        raise Offline("Connection interrupted.") from error
                    for remaining in range(delay, 0, -1):
                        if not progress.retrying(remaining):
                            raise InterruptedError()
                        time.sleep(1)
                    if not progress.retrying(0):
                        raise InterruptedError()

        return self.cache.pin_group(group, selection(), pin)

    def _reopen(self):
        """Reconnect to the same library without changing the catalogue mid-download."""
        login = secrets.get_secret(LOGIN)
        if not login:
            raise ValueError("No saved login.")
        store = _open(json.loads(login))
        try:
            reader = ViewerReader(store, self.catalogue.library_id)
        except Exception:
            store.close()
            raise
        old = self.store
        self.store, self.reader = store, reader
        if old is not None and old is not store:
            old.close()

    def raw(self, path):
        from fotothiki.core.library import is_raw
        return is_raw(Path(path))

    def editor(self, path, original=False):
        from phone_editor import Editor
        return Editor(self, self.photos[path], original)

    def export_options(self):
        from fotothiki.core.presets import default_presets
        return json.dumps([[p.id, p.label, p.mode == "exact"] for p in default_presets()])

    def export(self, path, preset_id="original", webp=False, cached=False, border=False):
        """Cached exports only use the already rendered display, never the network."""
        import io
        import tempfile
        from phone_editor import named_original, display_webp
        from fotothiki.core.export import render_photo, fit_image, FIT_BORDER, FIT_CROP
        from fotothiki.core.presets import default_presets, original_preset
        from fotothiki.core.thumbnails import settings_from

        photo = self.photos[path]
        if photo.conflict or photo.edits is None:
            raise ValueError("Unresolved settings.")
        preset = next(p for p in [original_preset(), *default_presets()] if p.id == preset_id)
        data, folder = self.drafts.get(photo)
        with tempfile.TemporaryDirectory(dir=getattr(self, "export_scratch", self.cache.cache.parent)) as temp:
            if cached:
                source = folder / "display" if folder else self.cache.lookup(photo, "display")
                if not source:
                    raise FileNotFoundError("No cached preview.")
                image = _read_display(source, Path(temp))
            else:
                image = render_photo(named_original(self, photo, temp), settings_from(data))
            image = fit_image(image, preset, FIT_BORDER if border else FIT_CROP)
            if webp:
                target = Path(temp) / "export.webp"
                display_webp(image, target)
                return target.read_bytes()
            out = io.BytesIO()
            image.save(out, "JPEG", quality=95)
            return out.getvalue()

    def close(self):
        if self.store:
            self.store.close()
        if self.cache:
            self.cache.close()
        self.tags.db.close()
        self.catalogue.close()


def start(context):
    import phone

    app = context.getApplicationContext()
    private = Path(str(app.getFilesDir()))
    os.environ["FOTOTHIKI_CONFIG_DIR"] = str(private / "config")
    phone.use_logins()
    return Session(private, lambda library: phone.viewer_cache(app, library))

def _read_display(source, temp):
    import sys
    from PIL import Image
    if hasattr(sys, "getandroidapilevel"):
        # Android Pillow lacks WebP support. Decode via the platform without
        # reapplying any of the edits already baked into the display.
        from java import jclass
        bitmap = jclass("android.graphics.BitmapFactory").decodeFile(str(source))
        if bitmap is None:
            raise ValueError("Unreadable preview.")
        source = temp / "preview.png"
        try:
            stream = jclass("java.io.FileOutputStream")(str(source))
            try:
                if not bitmap.compress(jclass("android.graphics.Bitmap$CompressFormat").PNG, 100, stream):
                    raise OSError("Preview conversion failed.")
            finally:
                stream.close()
        finally:
            bitmap.recycle()
    with Image.open(source) as image:
        return image.convert("RGB")
