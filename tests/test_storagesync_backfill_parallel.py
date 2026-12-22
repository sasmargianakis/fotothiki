"""Browsing copies made several photos at a time (#25, ``Engine._backfill_together``).

What must hold: the storage ends exactly as one photo at a time leaves it (the same files, byte for byte, and the
same counts); renders and uploads stay within their bounds and really overlap; Pause stops soon, leaves no worker
behind and a later sync sends nothing twice; a failed upload stops the sync as before; another device's copy is
never written over; a photo or edits that change while it renders are not published."""

from __future__ import annotations

import io
import threading
import time

import pytest
from dng_support import scene as dng_scene
from dng_support import write_linear_dng
from PIL import Image
from storagesync_devices import Device

from fotothiki.core.storage.base import Offline
from fotothiki.core.storage.memory import MemoryStorage
from fotothiki.core.storagesync import derivatives, engine, layout, records
from fotothiki.core.storagesync.steps import EngineStorage

DERIVED = (layout.THUMBS + "/", layout.DISPLAYS + "/", layout.PREVIEWS + "/")


def jpeg(size, colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG", quality=90)
    return out.getvalue()


def dng(tmp_path) -> bytes:
    return write_linear_dng(tmp_path / "make.dng", dng_scene(320, 240)).read_bytes()


def library(tmp_path, photos: int = 10) -> dict[str, bytes]:
    """Photos of every kind the backfill meets: JPEGs of several sizes, the same DNG at two paths (one edited, so
    they share the PNG and not the rest), and a file that only looks like a photo."""
    files = {
        f"2024/trip/IMG_{n}.jpg": jpeg((240 + 40 * (n % 4), 160 + 30 * (n % 3)), (20 * n % 255, 120, 255 - 9 * n))
        for n in range(photos)
    }
    raw = dng(tmp_path)
    files["2024/raw/DSC_1.dng"] = raw
    files["2024/copy/DSC_1.dng"] = raw
    files["2024/trip/broken.jpg"] = b"not a jpeg at all"
    return files


def device(tmp_path, name: str, files: dict[str, bytes], store=None, *, workers: int, transfers: int, **more) -> Device:
    """A desktop that sent its library before the upgrade, now with the backfill switched on."""
    store = store if store is not None else MemoryStorage()
    pc = Device(tmp_path / name, "desktop", store, transfers=transfers, preview_workers=workers, **more).join()
    for rel, data in files.items():
        pc.write(rel, data, when=1_700_000_000)
    pc.sidecar("2024/trip/IMG_1.jpg", edits={"exposure": 0.5})
    pc.sidecar("2024/copy/DSC_1.dng", edits={"exposure": -0.3, "contrast": 20})
    pc.sync()
    pc.engine.publish_viewer = True
    return pc


def derived(store) -> dict[str, bytes]:
    return {path: data for path, data in store.snapshot().items() if path.startswith(DERIVED)}


def written(store) -> list[str]:
    return [args[0] for op, args in store.calls if op == "write" and args[0].startswith(DERIVED)]


def counts(summary) -> tuple:
    return summary.thumbs_made, summary.displays_made, summary.previews_made, summary.notes


def workers_alive() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("storage-sync")]


@pytest.fixture
def one_at_a_time(tmp_path):
    files = library(tmp_path)
    pc = device(tmp_path, "one", files, workers=1, transfers=1)
    summary = pc.sync()
    return files, pc.storage, summary


@pytest.mark.parametrize("workers,transfers", [(4, 4), (2, 1), (1, 3), (3, 8)])
def test_the_result_is_the_one_at_a_time_result(tmp_path, one_at_a_time, workers, transfers):
    files, alone, alone_summary = one_at_a_time
    pc = device(tmp_path, "many", files, workers=workers, transfers=transfers)
    summary = pc.sync()
    assert derived(pc.storage) == derived(alone)
    assert counts(summary) == counts(alone_summary)
    # 10 JPEGs (one edited) and two DNG paths (one edited): a thumbnail and a WebP each, one PNG for both DNGs
    assert counts(summary) == (12, 12, 1, ["Could not make viewing copies for 1 items."])
    assert sorted(written(pc.storage)) == sorted(set(written(pc.storage)))  # nothing rendered or sent twice
    assert not workers_alive()
    again = pc.sync()
    assert counts(again)[:3] == (0, 0, 0)


def test_one_worker_and_one_transfer_stay_on_the_sync_thread(tmp_path, monkeypatch):
    threads = set()
    generate = derivatives.generate

    def where(*args):
        threads.add(threading.current_thread().name)
        return generate(*args)

    monkeypatch.setattr(derivatives, "generate", where)
    device(tmp_path, "one", library(tmp_path, 3), workers=1, transfers=1).sync()
    assert threads == {threading.current_thread().name}
    threads.clear()
    device(tmp_path, "many", library(tmp_path, 3), workers=2, transfers=2).sync()
    assert threads and all(name.startswith("storage-sync-render") for name in threads)
    threads.clear()
    # Originals still move four at a time; their copies are made one after the other.
    device(tmp_path, "fallback", library(tmp_path, 3), workers=1, transfers=4, preview_uploads=1).sync()
    assert threads == {threading.current_thread().name}


def test_the_environment_can_ask_for_one_at_a_time(monkeypatch):
    from fotothiki.core import storage_config as sc

    for text, wanted in [("", None), ("0", None), ("two", None), ("-2", None), ("1", 1), ("6", 6), ("99", 16)]:
        monkeypatch.setenv(sc.PREVIEW_WORKERS_VARIABLE, text)
        assert sc.preview_workers() == wanted
    monkeypatch.delenv(sc.PREVIEW_WORKERS_VARIABLE)
    assert sc.preview_workers() is None


class Watch:
    """Counts what runs at the same time: renders (``derivatives.generate``) and uploads of browsing copies."""

    def __init__(self, monkeypatch, render_s: float = 0.03, upload_s: float = 0.03):
        self.lock = threading.Lock()
        self.rendering = self.uploading = 0
        self.max_rendering = self.max_uploading = 0
        self.overlap = False  # a render and an upload at the same moment
        self.open: dict[str, set[str] | None] = {}  # fingerprint -> copies rendered and not sent yet (None: rendering)
        self.max_open = 0
        generate, put = derivatives.generate, EngineStorage.put

        def timed_generate(path, content, *rest):
            with self.lock:
                self.rendering += 1
                self.max_rendering = max(self.max_rendering, self.rendering)
                self.overlap |= self.uploading > 0
                self.open[content] = None
                self.max_open = max(self.max_open, len(self.open))
            try:
                time.sleep(render_s)
                files = generate(path, content, *rest)
            except BaseException:
                with self.lock:
                    self.rendering -= 1
                    del self.open[content]
                raise
            with self.lock:
                self.rendering -= 1
                if files:
                    self.open[content] = set(files)
                else:
                    del self.open[content]
            return files

        def timed_put(eng, path, data, **kw):
            if not path.startswith(DERIVED):
                return put(eng, path, data, **kw)
            with self.lock:
                self.uploading += 1
                self.max_uploading = max(self.max_uploading, self.uploading)
                self.overlap |= self.rendering > 0
            try:
                time.sleep(upload_s)
                return put(eng, path, data, **kw)
            finally:
                with self.lock:
                    self.uploading -= 1
                    for content, names in list(self.open.items()):
                        if names is not None and path in names:
                            names.discard(path)
                            if not names:
                                del self.open[content]

        monkeypatch.setattr(derivatives, "generate", timed_generate)
        monkeypatch.setattr(EngineStorage, "put", timed_put)


def test_renders_and_uploads_overlap_within_their_bounds(tmp_path, monkeypatch):
    watch = Watch(monkeypatch)
    pc = device(tmp_path, "pc", library(tmp_path, 16), workers=3, transfers=2)
    summary = pc.sync()
    assert summary.displays_made == 18
    assert watch.max_rendering == 3
    assert watch.max_uploading == 2
    assert watch.overlap  # photos are rendered while earlier ones go up
    assert not workers_alive()


def test_rendered_photos_waiting_for_an_upload_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "PREVIEW_QUEUE", 2)
    watch = Watch(monkeypatch, render_s=0.0, upload_s=0.05)  # uploads are the slow part
    pc = device(tmp_path, "pc", library(tmp_path, 12), workers=4, transfers=1)
    assert pc.sync().displays_made == 14
    assert watch.max_rendering <= 2
    assert watch.max_open <= 2  # photos rendered or rendering and not all sent: the queue's size


def test_waiting_copies_are_bounded_in_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "PREVIEW_QUEUE_BYTES", 1)  # any rendered photo fills it
    watch = Watch(monkeypatch, render_s=0.0, upload_s=0.02)
    pc = device(tmp_path, "pc", library(tmp_path, 10), workers=4, transfers=2)
    assert pc.sync().displays_made == 12
    assert watch.max_open <= 4  # what was rendering when the first one came back, no more


def test_gently_renders_one_photo_at_a_time_and_still_uploads_several(tmp_path, monkeypatch, one_at_a_time):
    files, alone, alone_summary = one_at_a_time
    watch = Watch(monkeypatch, render_s=0.01, upload_s=0.05)
    pc = device(tmp_path, "gentle", files, workers=4, transfers=4)
    pc.engine.preview_limit = lambda: 1
    summary = pc.sync()
    assert derived(pc.storage) == derived(alone) and counts(summary) == counts(alone_summary)
    assert watch.max_rendering == 1
    assert watch.max_uploading > 1  # sending costs the network, not the processor
    assert not workers_alive()


def test_gently_takes_effect_during_a_sync(tmp_path, monkeypatch):
    """The owner picks Gently while copies are made: renders already running end, then one at a time."""
    lock = threading.Lock()
    seen = {"now": 0, "started": 0, "before": 0, "after": 0, "gentle": False, "quiet": False}
    generate = derivatives.generate

    def timed(path, content, *rest):
        with lock:
            seen["now"] += 1
            seen["started"] += 1
            key = "after" if seen["quiet"] else "before"
            seen[key] = max(seen[key], seen["now"])
        try:
            time.sleep(0.03)
            return generate(path, content, *rest)
        finally:
            with lock:
                seen["now"] -= 1
                if seen["gentle"] and seen["now"] == 0:
                    seen["quiet"] = True  # every render started before the change has ended

    def limit():
        with lock:
            seen["gentle"] |= seen["started"] >= 8
            return 1 if seen["gentle"] else 4

    monkeypatch.setattr(derivatives, "generate", timed)
    pc = device(tmp_path, "pc", library(tmp_path, 30), workers=4, transfers=4)
    pc.engine.preview_limit = limit
    assert pc.sync().displays_made == 32
    assert seen["before"] == 4 and seen["after"] == 1
    assert not workers_alive()


def test_a_limit_never_raises_the_renders(tmp_path, monkeypatch):
    watch = Watch(monkeypatch)
    pc = device(tmp_path, "pc", library(tmp_path, 12), workers=2, transfers=2)
    pc.engine.preview_limit = lambda: 16
    assert pc.sync().displays_made == 14
    assert watch.max_rendering == 2


@pytest.mark.parametrize("workers,transfers", [(1, 1), (4, 4)])
def test_pause_stops_soon_and_nothing_is_sent_twice(tmp_path, monkeypatch, workers, transfers):
    Watch(monkeypatch, render_s=0.02, upload_s=0.02)
    pc = device(tmp_path, "pc", library(tmp_path, 16), workers=workers, transfers=transfers)
    store = pc.storage
    store.calls.clear()
    with pytest.raises(engine.Cancelled):
        pc.engine.sync_once(lambda: len(written(store)) >= 5)
    assert not workers_alive()
    stopped_at = len(written(store))
    assert 5 <= stopped_at <= 5 + transfers  # only the uploads that were running ended
    pc.reopen()
    pc.engine.publish_viewer = True
    pc.sync()
    names = written(store)
    assert len(names) == len(set(names)) == 18 + 18 + 1  # every copy once, across both syncs
    assert not [a[0] for op, a in store.calls if op == "write" and not a[0].startswith(layout.AREA)]  # no original


@pytest.mark.parametrize("workers,transfers", [(1, 1), (3, 3)])
def test_a_failed_upload_stops_the_sync_and_the_next_one_finishes(tmp_path, workers, transfers):
    pc = device(tmp_path, "pc", library(tmp_path, 8), workers=workers, transfers=transfers)
    store = pc.storage
    cut = []

    def fail(_number, operation, args):
        if operation == "write" and args[0].startswith(layout.DISPLAYS) and not cut:
            cut.append(args[0])
            raise Offline("the connection dropped")

    store.faults.on_call = fail
    with pytest.raises(Offline):
        pc.sync()
    store.faults.on_call = None
    assert not workers_alive()
    assert cut[0] not in store.snapshot()
    pc.sync()
    everything = derived(store)
    assert cut[0] in everything
    assert len([p for p in everything if p.startswith(layout.DISPLAYS)]) == 10


@pytest.mark.parametrize("workers,transfers", [(1, 1), (4, 4)])
def test_another_devices_copy_is_never_written_over(tmp_path, workers, transfers):
    files = library(tmp_path, 6)
    pc = device(tmp_path, "pc", files, workers=workers, transfers=transfers)
    store = pc.storage
    theirs = layout.display_file(records.content_hash(files["2024/trip/IMG_0.jpg"]))
    empty = layout.display_file(records.content_hash(files["2024/trip/IMG_2.jpg"]))
    done = []

    def meanwhile(_number, operation, args):
        # Right after this device looked at what is there: another device puts its copies.
        if operation == "list" and args[0] == layout.DISPLAYS and not done:
            done.append(True)
            store.write(theirs, io.BytesIO(b"their webp"), 10)
            store.write(empty, io.BytesIO(b""), 0)

    store.faults.after_call = meanwhile
    summary = pc.sync()
    assert store.snapshot()[theirs] == b"their webp"
    assert store.snapshot()[empty] == b""
    assert summary.displays_made == 8 - 2
    assert summary.notes == ["Could not make viewing copies for 2 items."]  # the broken file and the empty one


@pytest.mark.parametrize("workers,transfers", [(1, 1), (4, 4)])
@pytest.mark.parametrize("change", ["settings", "photo"])
def test_a_change_during_its_render_is_not_published(tmp_path, monkeypatch, workers, transfers, change):
    files = library(tmp_path, 6)
    pc = device(tmp_path, "pc", files, workers=workers, transfers=transfers)
    target = "2024/trip/IMG_3.jpg"
    h = records.content_hash(files[target])
    generate = derivatives.generate

    def race(path, content, *rest):
        result = generate(path, content, *rest)
        if content == h:
            if change == "settings":
                pc.sidecar(target, edits={"exposure": 1})
            else:
                pc.write(target, jpeg((300, 200), (1, 2, 3)))
        return result

    monkeypatch.setattr(derivatives, "generate", race)
    summary = pc.sync()
    assert layout.thumb_file(h) not in pc.storage.snapshot()
    assert layout.display_file(h) not in pc.storage.snapshot()
    assert summary.displays_made == 8 - 1
    monkeypatch.setattr(derivatives, "generate", generate)
    pc.engine.refresh_viewer = True
    pc.sync()  # the new edits or the new photo get their copies next time
    names = [p for p in pc.storage.snapshot() if p.startswith(layout.DISPLAYS)]
    assert len(names) == 8


def test_progress_counts_photos_and_never_runs_past_the_last(tmp_path, monkeypatch):
    pc = device(tmp_path, "pc", library(tmp_path, 12), workers=3, transfers=2)
    seen = []
    monkeypatch.setattr(engine.Engine, "_report", lambda self, progress, now=False: seen.append(progress))
    pc.sync()
    previewing = [p for p in seen if p.phase == engine.PREVIEWING]
    assert previewing
    photos = 12 + 1 + 1  # JPEGs, the broken one, one DNG fingerprint
    assert {p.files for p in previewing} == {photos}
    done = [p.done for p in previewing]
    assert done == sorted(done)
    assert max(done) <= photos - 1
    assert all(p.path and p.direction == engine.UP for p in previewing)


@pytest.mark.parametrize(
    "cores,memory_gib,wanted",
    [(16, 29, 4), (8, 16, 4), (8, 8, 2), (4, 32, 2), (16, 3, 1), (1, 64, 1), (None, 64, 1)],
)
def test_renders_at_once_follow_the_cores_and_the_memory(monkeypatch, cores, memory_gib, wanted):
    monkeypatch.setattr(engine.os, "cpu_count", lambda: cores)
    pages = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": memory_gib * 1024**3 // 4096}
    monkeypatch.setattr(engine.os, "sysconf", lambda name: pages[name], raising=False)
    monkeypatch.setattr(engine, "_windows_memory", lambda: memory_gib * 1024**3)  # what Windows asks instead
    assert engine._preview_workers() == wanted


def test_renders_at_once_without_a_memory_figure(monkeypatch):
    monkeypatch.setattr(engine.os, "cpu_count", lambda: 12)

    def unknown(name):
        raise ValueError(name)

    monkeypatch.setattr(engine.os, "sysconf", unknown, raising=False)
    monkeypatch.setattr(engine, "_windows_memory", lambda: unknown("memory"))
    assert engine._preview_workers() == 4
