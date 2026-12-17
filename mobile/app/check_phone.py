"""Run from the checkout with .venv/bin/python mobile/app/check_phone.py."""
import hashlib
from io import BytesIO
import json
import re
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from PIL.TiffImagePlugin import IFDRational

sys.path.insert(0, str(Path(__file__).parent / "android/app/src/main/python"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import phone
import phone_sync
from fotothiki.core import sidecar, develop, held


def check_viewer_cache(tmp):
    """The viewer uses Android cacheDir, not the existing editor cache in filesDir."""
    context = SimpleNamespace(getCacheDir=lambda: tmp / "cache", getFilesDir=lambda: tmp / "files")
    viewer = phone.viewer_cache(SimpleNamespace(getApplicationContext=lambda: context), "a" * 32)
    try:
        assert viewer.cache.parent == tmp / "cache"
        assert viewer.offline.parent == tmp / "files"
        assert viewer.limit == 25_000_000_000 and viewer.wifi_only
    finally:
        viewer.close()


def check(root):
    phone.start(str(root))
    camera = root.parent / "Camera.jpg"
    exif = Image.Exif()
    coord = tuple(map(IFDRational, [1, 2, 3]))
    exif[34853] = {1: "N", 2: coord, 3: "E", 4: coord}
    Image.linear_gradient("L").resize((2400, 1200)).convert("RGB").save(camera, exif=exif)
    original = camera.read_bytes()
    rel = "Trips/Coast/Camera.jpg"
    p = root / rel
    for _ in range(2):
        temp = root.parent / "picked.tmp"
        temp.write_bytes(original)
        phone.import_file(str(temp), "Trips/Coast", camera.name)
    assert len(json.loads(phone.photos())) == 2
    # The library in Pictures/Fotothiki is on another volume than the picker's copy: links and renames fail with
    # EXDEV. #23: another writer puts "Camera (3).jpg" there while the photo is copied; it is never replaced.
    import errno as _errno
    import os as _os
    import shutil as _shutil
    from fotothiki.core import noreplace
    real_move, real_copy = noreplace.move_new, _shutil.copyfile

    def across(a, b, **kw):
        if root in Path(b).parents and root not in Path(a).parents:
            raise OSError(_errno.EXDEV, "Invalid cross-device link")
        return real_move(a, b, **kw)

    def copy_then_clash(a, b, *args, **kw):
        out = real_copy(a, b, *args, **kw)
        (root / "Trips/Coast/Camera (3).jpg").write_bytes(b"theirs")
        return out

    temp = root.parent / "picked.tmp"
    temp.write_bytes(original)
    with patch.object(noreplace, "move_new", across), patch.object(_shutil, "copyfile", copy_then_clash):
        third = Path(phone.import_file(str(temp), "Trips/Coast", camera.name))
    assert third.name == "Camera (4).jpg" and third.read_bytes() == original
    assert (root / "Trips/Coast/Camera (3).jpg").read_bytes() == b"theirs"
    assert not list(third.parent.glob(".*fotothiki-part")) and not list(root.parent.glob("picked*"))
    _os.unlink(third)
    _os.unlink(root / "Trips/Coast/Camera (3).jpg")
    # Where the file system has neither a no-replace rename nor hard links (Android's shared storage may not):
    # noreplace's last way still never takes a name that is in use.
    def no_links(a, b, *args, **kw):
        raise OSError(_errno.EPERM, "Operation not permitted")

    temp.write_bytes(original)
    with patch.object(noreplace, "_native", lambda *a: None), patch.object(_os, "link", no_links):
        third = Path(phone.import_file(str(temp), "Trips/Coast", camera.name))
    assert third.name == "Camera (3).jpg" and third.read_bytes() == original
    _os.unlink(third)
    assert len(json.loads(phone.photos())) == 2
    for unsafe in ("../escape", "/absolute", ".fotothiki-held", "Trips/.fotothiki"):
        try:
            phone.path(unsafe)
        except ValueError:
            continue
        raise AssertionError(unsafe)
    vals = "[0.4,12,-35,30,8,-5]"
    assert phone.render(rel, 360) != phone.render(rel, 360, vals)
    assert len(json.loads(phone.auto(rel))) == 6
    phone.tags(rel, '[" sea  kayak ", "SEA KAYAK"]')
    phone.save(rel, vals)
    settings = p.parent / ".fotothiki/Camera.jpg.json"
    assert sidecar.load_edits(p) == develop.EditSettings(*json.loads(vals))
    assert sidecar.load_tags(p) == ["sea kayak"]
    saved = settings.read_bytes()
    for small, size in [(True, (2048, 1024)), (False, (2400, 1200))]:
        for gps in (False, True):
            data, w, h, included = phone.export(rel, small, gps)
            image = Image.open(BytesIO(data))
            assert image.size == (w, h) == size
            assert bool(image.getexif().get_ifd(34853)) == included == gps
    # #33: a crop made on the desktop is in what the phone exports and shares (the desktop's render_photo)
    from dataclasses import replace as _replace
    from fotothiki.core.crop import CropSettings
    sidecar.save_edits(p, _replace(sidecar.load_edits(p), crop=CropSettings(w=0.5, h=0.5)))
    data, w, h, _ = phone.export(rel, False, False)
    assert (w, h) == Image.open(BytesIO(data)).size == (1200, 600), (w, h)
    assert phone.dimensions(rel) == "1200 × 600"  # the Export page shows the size the export comes out at
    # A quarter turn puts the vertical gradient across the picture. The viewer, live sliders and
    # both sides of a conflict must honour the crop and which end of the gradient it covers.
    left = _replace(sidecar.load_edits(p), crop=CropSettings(turns=1, cx=0.25, w=0.5))
    right = _replace(left, crop=CropSettings(turns=1, cx=0.75, w=0.5))
    sidecar.save_edits(p, left)
    with Image.open(BytesIO(phone.render(rel, 2000))) as viewer:
        assert viewer.size == (500, 2000), viewer.size
        assert viewer.getpixel((20, 1000))[0] > viewer.getpixel((480, 1000))[0]
    with Image.open(BytesIO(phone.render(rel, 360, vals))) as live:
        assert live.size == (90, 360)
    def comparison(edits):
        return phone.render_side(str(p), json.dumps(edits.to_dict()), 1200)

    assert comparison(left) == phone.render_side(str(p), None, 1200)
    assert comparison(left) != comparison(right)
    assert comparison(left) != comparison(_replace(left, vignette=-80))
    assert comparison(left) != comparison(_replace(left, lens=develop.LensSettings(on=True)))
    clone = develop.Spot(tool="clone", points=((0.5, 0.75),), radius=0.04, source=(0, -0.5))
    assert comparison(left) != comparison(_replace(left, spots=(clone,)))
    assert p.read_bytes() == original and sidecar.load_edits(p) == left
    settings.write_bytes(saved)
    scans = []
    events = SimpleNamespace(event=lambda name, payload: None, indexPhotos=lambda data: scans.append(json.loads(data)))
    with patch.object(phone_sync, "_events", events), patch.object(phone_sync, "_library", root):
        old = root / "Trips/Old.JPG"
        phone_sync._signal("pathsChanged", ([str(old), str(p), str(settings), root / ".fotothiki-held/x.jpg",
                                            root / "Trips/.fotothiki/x.jpg", root / ".hidden.jpg",
                                            root / "../other.jpg", camera, root / "Notes.txt"],))
        phone_sync._signal("pathsChanged", ([str(p)],))
        assert scans == [[str(old), str(p)], [str(p)]]
        phone.delete(rel)
        assert scans[-1] == [str(p)] and len(scans) == 3
    assert not p.exists() and not settings.exists()
    batch, _, _, since, until = json.loads(phone.holding())[0]
    assert all(re.fullmatch(r"[1-9]\d? [A-Z][a-z]{2}", d) for d in (since, until)), (since, until)
    assert held.batches(root)[0].count == 2
    p.write_bytes(b"clash")
    try:
        phone.restore(batch, rel)
    except FileExistsError:
        assert p.read_bytes() == b"clash"
    else:
        raise AssertionError("restore overwrote a file")
    p.rename(p.with_name("clash"))
    with patch.object(phone_sync, "_events", events), patch.object(phone_sync, "_library", root):
        phone.restore(batch, rel)
        assert scans[-1] == [str(p)] and len(scans) == 4
    assert settings.read_bytes() == saved and p.read_bytes() == camera.read_bytes() == original
    phone.delete(rel)
    phone.empty()
    assert not held.batches(root) and camera.read_bytes() == original
    check_offline_preview(root, camera, vals)
    print("Passed. Camera SHA-256", hashlib.sha256(original).hexdigest())


def check_offline_preview(root, camera, values):
    rel = "Away/Photo.jpg"
    h = hashlib.sha256(camera.read_bytes()).hexdigest()
    copy = root.parent / "previews" / h[:2] / (h + ".png")  # as the sync keeps them
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(phone.stored.make(camera))
    index = {rel: str(copy)}
    manager = SimpleNamespace(config=SimpleNamespace(enabled=True), previews=lambda: index, note_change=lambda: None)
    with (patch.object(phone_sync, "_m", manager), patch.object(phone_sync, "_library", root),
          patch.object(phone_sync, "_on_loop", lambda fn: fn()),
          patch.dict("os.environ", FOTOTHIKI_CACHE_DIR=str(root.parent / "cache"))):
        cached = phone_sync.fetched_path(rel)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(camera.read_bytes())
        assert phone.original(rel) == cached
        manager.config.enabled = False
        assert [rel, [], True] in json.loads(phone.photos())
        before = phone.render(rel, 360)
        phone.save(rel, values)
        phone.tags(rel, '["Trip"]')
        assert phone.render(rel, 360) != before
        # The thumbnail with these edits came from the storage: the grid shows it, made smaller to the tile.
        code = sidecar.settings_token(phone.settings(rel))
        thumb = root.parent / "previews" / "thumbs" / h[:2] / f"{h}.{code}.jpg"
        thumb.parent.mkdir(parents=True)
        Image.new("RGB", (500, 333), (0, 0, 255)).save(thumb, "JPEG")
        with Image.open(BytesIO(phone.render(rel, 360))) as tile:
            assert tile.size == (360, 240) and tile.getpixel((180, 120))[2] > 200
        assert phone.render(rel, 360, values) != phone.render(rel, 360)  # while moving a slider: drawn
        phone.save(rel, json.dumps([v + 0.1 for v in json.loads(values)]))
        with Image.open(BytesIO(phone.render(rel, 360))) as tile:
            assert tile.getpixel((tile.width // 2, tile.height // 2))[2] < 200  # other edits: not that one
        assert [rel, ["Trip"], True] in json.loads(phone.photos())
        assert phone.original(rel) is None
        from dataclasses import replace
        from fotothiki.core.crop import CropSettings
        sidecar.save_edits(root / rel, replace(phone.settings(rel), crop=CropSettings(turns=1)))
        with Image.open(BytesIO(phone.render(rel, 1200))) as viewer:
            assert viewer.size == (600, 1200)
        assert phone_sync.fetch(rel, False) == phone_sync.fetch(rel, True) == ""
        for action, reason in [(lambda: phone.export(rel, False, False), "sync is off"),
                               (lambda: phone.delete(rel), "not on this phone")]:
            try:
                action()
            except ValueError as exc:
                assert reason in str(exc)
            else:
                raise AssertionError("A preview was treated as a local original")
        assert not (root / rel).exists() and sidecar.load_tags(root / rel) == ["Trip"]
        manager.config.enabled = True
        index[rel] = str(root.parent / ("a" * 64 + ".png"))
        assert phone.original(rel) is None  # another library can use the same relative name
        # #55: a photo only on the storage, directly in the library or not, is never made a folder by an import
        index["top.jpg"] = str(copy)
        for folder in ("top.jpg", "top.jpg/inner", rel):
            temp = root.parent / "picked.tmp"
            temp.write_bytes(camera.read_bytes())
            try:
                phone.import_file(str(temp), folder, "new.jpg")
            except ValueError:
                pass
            else:
                raise AssertionError(f"imported into {folder}")
            assert not (root / folder).exists() and not (root / "top.jpg").exists()
            temp.unlink()


def check_fetch(tmp):
    """Fetching an original into the cache (phone_sync.py): #49 each event carries its own result, #53 only the
    version that was asked for is ever cached."""
    red, blue = b"red photo", b"blue photo"
    fp = hashlib.sha256(red).hexdigest()
    rel = "Away/Photo.jpg"
    heard = []
    events = SimpleNamespace(event=lambda name, payload: heard.append((name, payload)), indexPhotos=lambda d: None)
    storage_has = {"bytes": blue}  # a newer version reached the storage after the preview this phone shows

    asked_for = []

    def fetch_original(path, dest, expect=""):
        asked_for.append(expect)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(storage_has["bytes"])
        return True

    manager = SimpleNamespace(config=SimpleNamespace(enabled=True), previews=lambda: {rel: f"/p/{fp[:2]}/{fp}.png"},
                              fetch_original=fetch_original)
    with (patch.object(phone_sync, "_m", manager), patch.object(phone_sync, "_events", events),
          patch.object(phone_sync, "_on_loop", lambda fn: fn()), patch.object(phone_sync, "_fetching", None),
          patch.dict("os.environ", FOTOTHIKI_CACHE_DIR=str(tmp / "cache"))):
        # #49: two results arrive before the phone reads the first; each event still has its own
        phone_sync._signal("taskFinished", ("login", True, ""))
        phone_sync._signal("taskFinished", ("restore", False, "no"))
        assert [json.loads(p) for _n, p in heard] == [["login", True, ""], ["restore", False, "no"]]
        heard.clear()
        # #53: the storage's bytes are not the version asked for: thrown away, and the fetch failed
        dest = Path(phone_sync.fetch(rel, False))
        assert asked_for == [fp]  # and the sync is told which version is meant, so it does not bring another
        assert dest == phone_sync.fetched_path(rel) and dest.parent.parent.name == fp
        assert phone_sync.fetch(rel, False) == ""  # never a second fetch while one is out
        phone_sync._signal("taskFinished", ("fetch", True, ""))
        assert not dest.exists() and not list(dest.parent.iterdir())
        assert json.loads(heard[-1][1])[:2] == ["fetch", False]
        # the right version is cached
        storage_has["bytes"] = red
        assert phone_sync.fetch(rel, False) == str(dest)
        phone_sync._signal("taskFinished", ("fetch", True, ""))
        assert dest.read_bytes() == red and json.loads(heard[-1][1])[:2] == ["fetch", True]
        assert phone_sync.fetch(rel, False) == str(dest)  # a cache hit, checked: no new fetch
        assert phone_sync._fetching is None
        # a wrong copy already in the cache (from before this check existed) is never used
        dest.write_bytes(blue)
        assert phone_sync.fetch(rel, False) == str(dest) and not dest.exists() and phone_sync._fetching is not None
        phone_sync._signal("taskFinished", ("fetch", True, ""))
        assert dest.read_bytes() == red


def check_delete_kept(tmp):
    """#19: Delete of a photo kept on a phone that shows previews is a deletion of the photo and its settings on
    every device; Free up space is not. The real sync engine, a made-up storage and a made-up computer."""
    import os
    from fotothiki.core.storage.memory import MemoryStorage
    from fotothiki.core.storagesync.engine import Engine
    from fotothiki.core.storagesync.state import State

    storage = MemoryStorage()
    lib, computer = tmp / "library", tmp / "computer"
    computer.mkdir()
    phone.start(str(lib))

    def device(root, name, **more):
        state = State(tmp / f"{name}.sqlite")
        return Engine(root, storage, state, name=name, **more)

    pc = device(computer, "pc", make_preview=lambda path: b"PREVIEW:" + path.read_bytes())
    pc.join()
    for name in ("a.jpg", "b.jpg"):
        (computer / "Trips").mkdir(exist_ok=True)
        Image.new("RGB", (8, 8), "red" if name == "a.jpg" else "blue").save(computer / "Trips" / name)
    sidecar.save_tags(computer / "Trips/a.jpg", ["sea"])
    sidecar.save_tags(computer / "Trips/b.jpg", ["hill"])
    pc.sync_once()
    mine = device(lib, "phone", previews_dir=tmp / "previews", away_all=True)
    mine.join()
    mine.sync_once()
    pc.sync_once()  # makes the previews
    mine.sync_once()
    side = {n: f"Trips/.fotothiki/{n}.json" for n in ("a.jpg", "b.jpg")}
    for name in ("a.jpg", "b.jpg"):
        mine.fetch_original(f"Trips/{name}", lib / "Trips" / name)  # "Keep on this phone"
    mine.sync_once()
    manager = SimpleNamespace(config=SimpleNamespace(enabled=True), note_change=lambda: None,
                              previews=lambda: mine.shown_from_previews())
    events = SimpleNamespace(event=lambda name, payload: None, indexPhotos=lambda d: None)
    with (patch.object(phone_sync, "_m", manager), patch.object(phone_sync, "_events", events),
          patch.object(phone_sync, "_library", lib), patch.object(phone_sync, "_on_loop", lambda fn: fn()),
          patch.object(phone_sync.sc, "state_file", lambda: tmp / "phone.sqlite")):
        phone.delete("Trips/a.jpg")  # the owner's Delete
    assert not (lib / "Trips/a.jpg").exists() and not (lib / side["a.jpg"]).exists()
    os.unlink(lib / "Trips/b.jpg")  # as Free up space leaves it: only the photo is gone
    done = mine.sync_once()
    there = storage.snapshot()
    assert done.removed_there == 2, done
    assert "Trips/a.jpg" not in there and side["a.jpg"] not in there  # deleted together...
    assert "Trips/b.jpg" in there and side["b.jpg"] in there  # ...and what is only not kept here stays
    pc.sync_once()
    assert not (computer / "Trips/a.jpg").exists() and not (computer / side["a.jpg"]).exists()
    assert (computer / "Trips/b.jpg").exists() and sidecar.load_tags(computer / "Trips/b.jpg") == ["hill"]
    assert len(held.batches(computer)[0].files) == 2  # the computer can still put both back
    mine.sync_once()
    assert "Trips/a.jpg" not in mine.shown_from_previews()
    # while sync is off, Delete tells nobody and still works
    (lib / "Trips/c.jpg").write_bytes((computer / "Trips/b.jpg").read_bytes())
    phone.delete("Trips/c.jpg")
    assert not (lib / "Trips/c.jpg").exists()


def check_holding(tmp):
    """The phone's holding folder: #47 Restore brings back the chosen photo and its settings only, #27 Empty now
    counts every held file and removes only the batches the owner was shown."""
    from datetime import datetime, timedelta

    lib = tmp / "library"
    phone.start(str(lib), str(tmp / "private"))
    now = datetime(2026, 12, 14, 12, 0, 0)

    def hold(files, when):
        incoming = held.incoming_dir(lib)
        for rel, data in files.items():
            (incoming / rel).parent.mkdir(parents=True, exist_ok=True)
            (incoming / rel).write_bytes(data)
        return held.seal(lib, when)

    first = hold({"Trips/A.jpg": b"a1", "Trips/.fotothiki/A.jpg.json": b"{1}", "Trips/B.jpg": b"b",
                  "Trips/.fotothiki/B.jpg.json": b"{b}", "Other/.fotothiki/C.jpg.json": b"{c}"}, now)
    second = hold({"Trips/A.jpg": b"a2"}, now + timedelta(seconds=1))  # another version of the same path
    shown = json.loads(phone.holding_summary())
    assert shown == {"batches": [second, first], "files": 6, "bytes": 2 + 3 + 1 + 3 + 3 + 2, "photos": 3}, shown
    phone.restore(first, "Trips/A.jpg")
    assert (lib / "Trips/A.jpg").read_bytes() == b"a1" and (lib / "Trips/.fotothiki/A.jpg.json").read_bytes() == b"{1}"
    assert not (lib / "Trips/B.jpg").exists() and not (lib / "Other/.fotothiki/C.jpg.json").exists()
    assert {f.rel for f in held.batches(lib)[1].files} == {"Trips/B.jpg", "Trips/.fotothiki/B.jpg.json",
                                                         "Other/.fotothiki/C.jpg.json"}
    try:
        phone.restore(second, "Trips/A.jpg")  # the photo is here again: never over it
    except FileExistsError:
        pass
    else:
        raise AssertionError("restore went over a photo that is here")
    shown = json.loads(phone.holding_summary())
    later = hold({"Trips/D.jpg": b"d"}, now + timedelta(seconds=2))  # held after the owner looked
    phone.empty(json.dumps(shown["batches"]))
    assert [b.name for b in held.batches(lib)] == [later]


def check_free(tmp):
    """Free up space: #56 the phone counts what the engine will remove, #57 each freed photo reaches the index."""
    lib = tmp / "library"
    phone.start(str(lib), str(tmp / "private"))
    files = {"Trips/a.jpg": 20, "Trips/b.jpg": 21, "Trips/Coast/c.jpg": 22, "Trips/notes.txt": 4,
             "Trips/.fotothiki/a.jpg.json": 9, "Trips/.DS_Store": 7, "top.jpg": 5, "Away/x.jpg": 6}
    for rel, size in files.items():
        (lib / rel).parent.mkdir(parents=True, exist_ok=True)
        (lib / rel).write_bytes(b"x" * size)
    # the engine frees every synced file below the folder but the settings files: 3 photos and the notes, 67 bytes
    assert json.loads(phone.folders_here()) == [["Away", 1, 6, 0], ["Trips", 3, 67, 1]]
    scans = []
    events = SimpleNamespace(event=lambda name, payload: None, indexPhotos=lambda d: scans.append(json.loads(d)))
    manager = SimpleNamespace(config=SimpleNamespace(keep_previews=True, previews_only=True, skip_folders=[]),
                              free_now=lambda folders: True)
    with (patch.object(phone_sync, "_m", manager), patch.object(phone_sync, "_events", events),
          patch.object(phone_sync, "_library", lib), patch.object(phone_sync, "_on_loop", lambda fn: fn())):
        assert phone_sync.free_folder("Trips")
        for rel in ("Trips/a.jpg", "Trips/b.jpg", "Trips/Coast/c.jpg", "Trips/notes.txt"):
            (lib / rel).unlink()
        removed = ["Trips/a.jpg", "Trips/b.jpg", "Trips/Coast/c.jpg", "Trips/notes.txt"]
        phone_sync._signal("pathsChanged", ([str(lib / rel) for rel in removed],))
        assert sorted(scans[-1]) == sorted(str(lib / r) for r in ("Trips/a.jpg", "Trips/b.jpg", "Trips/Coast/c.jpg"))


def check_place(tmp):
    """Moving a library kept inside the app to the shared Pictures/Fotothiki (phone_place.py)."""
    import os
    import shutil
    import phone_place as place
    from fotothiki.core import storage_config as sc

    private = tmp / "files"
    src, dst = private / "Pictures/Photos", tmp / "sdcard/Pictures/Fotothiki"
    files = {"Trips/a.jpg": b"a" * 3000, "Trips/.fotothiki/a.jpg.json": b"{}", ".fotothiki-held/x/b.jpg": b"b"}
    for rel, data in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(data)
    (src / "Empty").mkdir()
    os.utime(src / "Trips/a.jpg", ns=(10**18, 10**18))
    stagings = lambda: sorted(p.name for p in dst.parent.glob(".Fotothiki-moving*")) if dst.parent.exists() else []
    with patch.dict(os.environ, {"FOTOTHIKI_CONFIG_DIR": str(private / "config")}):
        cfg = sc.StorageConfig.load()
        cfg.set_library(src)
        cfg.save()
        steps = []

        class Stop:
            def step(self, *a):
                steps.append(a)

            def cancelled(self):
                return len(steps) > 1  # after the first file

        assert place.move(src, dst, Stop(), private) == "stopped"
        assert not dst.exists() and stagings() == [] and src.is_dir() and not (private / place.RECORD).exists()
        # #4: a folder that cannot be read during the walk stops the move before anything is made
        real_scandir = os.scandir

        def unreadable(path="."):
            if Path(path).name == "Trips":
                raise PermissionError(13, "Permission denied", str(path))
            return real_scandir(path)

        with patch.object(os, "scandir", unreadable):
            try:
                place.move(src, dst, None, private)
            except PermissionError:
                pass
            else:
                raise AssertionError("A move went on past a folder it could not read")
        assert not dst.exists() and stagings() == [] and {r: (src / r).read_bytes() for r in files} == files
        # a link inside the library is not something the move can carry: refused, nothing made
        (src / "link.jpg").symlink_to(src / "Trips/a.jpg")
        try:
            place.move(src, dst, None, private)
        except OSError:
            pass
        else:
            raise AssertionError("A library with a link in it was moved")
        (src / "link.jpg").unlink()
        assert not dst.exists() and stagings() == []
        # #22: a folder named like the old staging folder is not the app's: it stays as it is, with what is in it
        foreign = dst.parent / ".Fotothiki-moving"
        foreign.mkdir(parents=True)
        (foreign / "someone's.jpg").write_bytes(b"j")
        # A move cut short (the app closed) leaves its own staging folder and record: only its listed files go
        cut = SimpleNamespace(step=lambda *a: None, cancelled=lambda: False)
        with patch.object(place, "_copy_checked", side_effect=[3000, KeyboardInterrupt()]):
            with patch.object(place, "drop_staging"):  # the closed app never got to clean up
                try:
                    place.move(src, dst, cut, private)
                except KeyboardInterrupt:
                    pass
        left = [n for n in stagings() if n != ".Fotothiki-moving"]
        assert len(left) == 1 and (private / place.RECORD).exists()
        (dst.parent / left[0] / "Trips/a.jpg").write_bytes(b"a" * 3000)  # the copy that was made
        (dst.parent / left[0] / "not-listed.txt").write_bytes(b"n")  # something else put there
        steps.clear()
        go = SimpleNamespace(step=lambda *a: steps.append(a), cancelled=lambda: False)
        assert place.move(src, dst, go, private) == "moved"
        assert (foreign / "someone's.jpg").read_bytes() == b"j"
        assert (dst.parent / left[0] / "not-listed.txt").read_bytes() == b"n"  # kept: the record does not name it
        assert not (dst.parent / left[0] / "Trips").exists() and not (private / place.RECORD).exists()
        shutil.rmtree(dst.parent / left[0])
        assert steps[-1] == (3, 3, 3003, 3003) and stagings() == [".Fotothiki-moving"]
        assert {r: (dst / r).read_bytes() for r in files} == files and (dst / "Empty").is_dir()
        assert not (dst / place.MARKER).exists()
        assert (dst / "Trips/a.jpg").stat().st_mtime_ns == 10**18
        assert src.is_dir()  # still there until finish
        # #5: the shared copy was replaced after the handoff (an empty folder, a changed file): finish keeps
        # every private original it cannot find there byte for byte
        aside = tmp / "aside"
        dst.rename(aside)
        dst.mkdir()
        with patch.dict(os.environ):
            os.environ.pop("FOTOTHIKI_CONFIG_DIR")  # finish runs before phone.start has set it
            assert place.finish(src, dst, private) is False
        assert {r: (src / r).read_bytes() for r in files} == files
        dst.rmdir()
        aside.rename(dst)
        (dst / "Trips/a.jpg").write_bytes(b"A" * 3000)  # same size, other bytes
        assert place.finish(src, dst, private) is False
        assert (src / "Trips/a.jpg").read_bytes() == b"a" * 3000
        assert not (src / "Trips/.fotothiki/a.jpg.json").exists() and not (src / ".fotothiki-held").exists()
        (dst / "Trips/a.jpg").write_bytes(b"a" * 3000)
        assert place.finish(src, dst, private) is True
        assert not src.exists() and Path(sc.StorageConfig.load().library.path) == dst
        assert place.finish(src, dst, private) is True  # again after the app was closed half way: nothing more
        assert place.count_photos(dst) == 1 and place.holds_files(dst) and not place.holds_files(tmp / "none")
        # one file seen through two names (the private library a link to the shared one) proves nothing
        (tmp / "linked").symlink_to(dst, target_is_directory=True)
        assert place.finish(tmp / "linked", dst, private) is False and (dst / "Trips/a.jpg").exists()
        try:
            place.move(private, dst, go, private)  # dst holds the library now
        except FileExistsError:
            pass
        else:
            raise AssertionError("A move into a folder that holds files was not refused")
        # a failed copy leaves the library and removes the staging folder
        src2 = tmp / "src2"
        (src2 / "a.jpg").parent.mkdir(parents=True)
        (src2 / "a.jpg").write_bytes(b"x")
        with patch.object(place, "_digest", lambda p: "wrong"):
            try:
                place.move(src2, tmp / "dst2", go, private)
            except OSError:
                pass
            else:
                raise AssertionError("A copy that reads back wrong was accepted")
        assert (src2 / "a.jpg").read_bytes() == b"x" and not (tmp / "dst2").exists()
        assert not list(tmp.glob(".Fotothiki-moving*"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check_viewer_cache(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp).resolve() / "library")
    with tempfile.TemporaryDirectory() as tmp:
        check_fetch(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check_free(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check_holding(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check_delete_kept(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        check_place(Path(tmp))
