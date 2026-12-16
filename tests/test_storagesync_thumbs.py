"""Thumbnails with edits on the storage (#4, storage-sync.md "Previews and thumbnails"): made with the photo's
current edits by a device that has its original or its preview, only while some device keeps previews; brought
to a device that shows photos from previews; and removed when no photo shows them any more. Real pictures."""

from __future__ import annotations

import io
import json

from PIL import Image
from storagesync_devices import Device
from test_storagesync_previews import Clock, days_pass, everything_on

from fotothiki.core import preview
from fotothiki.core.develop import EditSettings
from fotothiki.core.sidecar import settings_token
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storage_config import _make_thumb
from fotothiki.core.storagesync import engine as eng
from fotothiki.core.storagesync import layout
from fotothiki.core.thumbnails import STORAGE_THUMB_PX, edits_code

OLD = 1_700_000_000
PHOTO = "2024/trip/IMG_0.jpg"
SETTINGS = "2024/trip/.fotothiki/IMG_0.jpg.json"


def jpeg(size=(1200, 800), colour=(200, 120, 40)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG", quality=92)
    return out.getvalue()


def fingerprint(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def thumbs_on(storage) -> dict[str, bytes]:
    return {p: d for p, d in everything_on(storage).items() if p.startswith(layout.THUMBS + "/")}


def code(**edits) -> str:
    return settings_token(EditSettings.from_dict(edits)) if edits else ""


def make(tmp_path, storage, **kw):
    return Device(tmp_path, kw.pop("name"), storage, make_preview=preview.make, make_thumb=_make_thumb, **kw)


def scene(tmp_path, storage=None, edits=None):
    storage = storage if storage is not None else MemoryStorage()
    original = jpeg()
    a = make(tmp_path, storage, name="a").join()
    a.write(PHOTO, original, when=OLD)
    if edits:
        a.sidecar(PHOTO, edits=edits)
    a.sync()
    b = make(tmp_path, storage, name="b", previews_dir=tmp_path / "b-previews", away_all=True).join()
    b.sync()  # says it keeps previews
    a.sync()  # a makes the preview and the thumbnail
    b.sync()  # b brings them
    return storage, a, b, fingerprint(original)


def test_none_are_made_while_no_device_keeps_previews(tmp_path):
    storage = MemoryStorage()
    a = make(tmp_path, storage, name="a").join()
    a.write(PHOTO, jpeg(), when=OLD)
    a.sidecar(PHOTO, edits={"exposure": 1.0})
    a.sync()
    a.sync()
    assert thumbs_on(storage) == {}


def test_the_thumbnail_shows_the_edits_and_reaches_the_phone(tmp_path):
    storage, a, b, h = scene(tmp_path, edits={"exposure": -2.0})
    c = code(exposure=-2.0)
    assert c and c == edits_code(a.files()[SETTINGS])
    thumbs = thumbs_on(storage)
    assert list(thumbs) == [layout.thumb_file(h, c)]
    picture = Image.open(io.BytesIO(thumbs[layout.thumb_file(h, c)]))
    assert picture.format == "JPEG" and max(picture.size) == STORAGE_THUMB_PX
    plain = Image.open(io.BytesIO(_make_thumb(a.root / PHOTO, None)))
    import numpy as np

    assert np.asarray(picture.convert("L")).mean() < np.asarray(plain.convert("L")).mean() - 20  # -2 EV is darker
    local = tmp_path / "b-previews" / eng.THUMBS_DIR / h[:2] / f"{h}.{c}.jpg"
    assert local.read_bytes() == thumbs[layout.thumb_file(h, c)]
    assert PHOTO not in b.files()  # still no original on the phone, and no thumbnail in its library
    assert not any(".jpg" in p and "thumb" in p for p in b.files())


def test_an_edit_on_the_phone_makes_a_new_thumbnail_from_its_preview_and_the_old_one_goes(tmp_path):
    clock = Clock()
    storage, a, b, h = scene(tmp_path, MemoryStorage(clock=clock), edits={"exposure": 1.0})
    old = layout.thumb_file(h, code(exposure=1.0))
    b.write(SETTINGS, json.dumps({"version": 1, "edits": {"exposure": 1.0, "contrast": 40}}).encode(), when=OLD + 9)
    b.sync()  # the phone has only the preview: it makes the new thumbnail from that
    new = layout.thumb_file(h, code(exposure=1.0, contrast=40))
    assert set(thumbs_on(storage)) == {old, new}
    folder = tmp_path / "b-previews" / eng.THUMBS_DIR / h[:2]
    assert [p.name for p in folder.iterdir()] == [new.rsplit("/", 1)[-1]]  # the old one left the phone
    a.sync()
    assert a.files()[SETTINGS] == b.files()[SETTINGS]
    days_pass(clock, eng.PREVIEW_UNUSED_DAYS, a, b)
    assert old in thumbs_on(storage)  # not yet
    before = everything_on(storage)
    days_pass(clock, 2, a, b)
    after = everything_on(storage)
    assert set(thumbs_on(storage)) == {new}
    assert all(layout.thumb_name(p) for p in set(before) - set(after))  # only the thumbnail went
    assert a.files()[PHOTO] == jpeg()


def test_a_photo_without_edits_has_a_plain_thumbnail(tmp_path):
    storage, _a, _b, h = scene(tmp_path)
    assert list(thumbs_on(storage)) == [layout.thumb_file(h, "")]
    assert (tmp_path / "b-previews" / eng.THUMBS_DIR / h[:2] / f"{h}.jpg").is_file()


def test_a_photo_that_cannot_be_read_is_not_tried_again(tmp_path):
    storage = MemoryStorage()
    calls = []

    def broken(path, settings, *, is_preview=False):
        calls.append(path)
        raise ValueError("cannot read")

    a = Device(tmp_path, "a", storage, make_preview=preview.make, make_thumb=broken).join()
    a.write(PHOTO, jpeg(), when=OLD)
    a.sync()
    b = make(tmp_path, storage, name="b", previews_dir=tmp_path / "b-previews", away_all=True).join()
    b.sync()
    a.sync()
    a.sync()
    assert len(calls) == 1


def test_the_name_says_which_photo_and_edits(tmp_path):
    h = "ab" * 32
    assert layout.thumb_name(layout.thumb_file(h, "0123456789ab")) == (h, "0123456789ab")
    assert layout.thumb_name(layout.thumb_file(h)) == (h, "")
    assert layout.thumb_name(layout.preview_file(h)) is None
    assert layout.thumb_name(f"{layout.THUMBS}/ab/{h}.XYZ.jpg") is None
