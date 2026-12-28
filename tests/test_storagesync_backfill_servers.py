"""Browsing copies made several photos at a time (#25) through real servers: S3 (MinIO), WebDAV (Apache) and SFTP
(OpenSSH), each in a throwaway container on 127.0.0.1 (``storage_servers``; skipped without Docker or the images).

Two desktops that make the copies of the same library at the same moment end with each copy once and byte for byte
what one desktop alone makes; a transfer cut off half way leaves nothing under the real name and the next sync
finishes it; an edit made while its photo renders is not published."""

from __future__ import annotations

import io
import secrets
import threading

import pytest
from dng_support import scene as dng_scene
from dng_support import write_linear_dng
from PIL import Image
from storage_servers import minio_server, sftp_server, webdav_server  # noqa: F401  (session fixtures)
from storagesync_devices import Device

from fotothiki.core.storage.base import Offline
from fotothiki.core.storagesync import derivatives, layout, records
from fotothiki.core.storagesync.state import State

SERVERS = {"s3": "minio_server", "webdav": "webdav_server", "sftp": "sftp_server"}
DERIVED = (layout.THUMBS + "/", layout.DISPLAYS + "/", layout.PREVIEWS + "/")
EDITED = "2024/trip/IMG_1.jpg"


@pytest.fixture(params=sorted(SERVERS))
def two(request):
    """Two connections to one new, empty storage location, as two computers would have."""
    kind = request.param
    server = request.getfixturevalue(SERVERS[kind])
    name = f"t-{secrets.token_hex(6)}"
    if kind == "s3":
        made = [server.storage(prefix=name) for _ in range(2)]
    elif kind == "webdav":
        from fotothiki.core.storage.webdav import WebDavStorage

        address = server.make_folder(name)
        made = [WebDavStorage(address, server.user, server.password, allow_plain_http=True) for _ in range(2)]
    else:
        from fotothiki.core.storage.sftp import SftpStorage

        folder = server.make_folder(name)
        made = [
            SftpStorage(server.host, server.port, server.user, folder, server.key_file, server.known_hosts)
            for _ in range(2)
        ]
    for storage in made:
        storage.check_abilities()
    yield made
    for storage in made:
        storage.close()


def jpeg(n: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (320 + 16 * n, 200 + 8 * n), (25 * n % 255, 90, 200 - 11 * n)).save(out, "JPEG", quality=90)
    return out.getvalue()


def desktop(tmp_path, name: str, storage) -> Device:
    return Device(tmp_path, name, storage, preview_workers=4, preview_uploads=8)  # the desktop default (#25 P3)


def with_library(tmp_path, pc: Device) -> None:
    for n in range(10):
        pc.write(f"2024/trip/IMG_{n}.jpg", jpeg(n), when=1_700_000_000)
    pc.write("2024/raw/DSC_1.dng", write_linear_dng(tmp_path / "make.dng", dng_scene(320, 240)).read_bytes())
    pc.sidecar(EDITED, edits={"exposure": 0.6})


def expected(pc: Device) -> dict[str, bytes]:
    """What one desktop alone makes, rendered here without any storage."""
    files: dict[str, bytes] = {}
    for rel, data in pc.files().items():
        if "/.fotothiki/" in rel:
            continue
        settings = pc.root / rel.rpartition("/")[0] / ".fotothiki" / f"{rel.rpartition('/')[2]}.json"
        sidecar = settings.read_bytes() if settings.is_file() else None
        files.update(derivatives.generate(pc.root / rel, records.content_hash(data), sidecar))
    return files


def derived(storage) -> dict[str, bytes]:
    return {
        entry.path: b"".join(storage.read(entry.path))
        for entry in storage.list(layout.AREA, recursive=True)
        if not entry.is_dir and entry.path.startswith(DERIVED)
    }


def made(summary) -> int:
    return summary.thumbs_made + summary.displays_made + summary.previews_made


def test_two_desktops_make_the_same_copies_at_the_same_moment(tmp_path, two):
    first, second = two
    a = desktop(tmp_path, "a", first).join()
    with_library(tmp_path, a)
    a.sync()  # the originals, before the upgrade
    b = desktop(tmp_path, "b", second).join()
    b.sync()
    want = expected(a)
    assert len(want) == 11 + 11 + 1

    gate = threading.Barrier(2)
    summaries, errors = {}, []

    def run(pc: Device) -> None:
        # The database is opened on the thread that uses it, as the app does.
        try:
            pc.state = State(pc.home / "state.sqlite")
            pc.engine = pc._engine()
            pc.engine.publish_viewer = True
            gate.wait(timeout=30)
            summaries[pc.name] = pc.sync()
        except BaseException as exc:  # noqa: BLE001 (reported below)
            errors.append(exc)
        finally:
            pc.state.close()

    for pc in (a, b):
        pc.state.close()
    threads = [threading.Thread(target=run, args=(pc,)) for pc in (a, b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=300)
    assert not errors and set(summaries) == {"a", "b"}
    assert derived(first) == want  # every copy once, byte for byte, whoever made it
    total = made(summaries["a"]) + made(summaries["b"])
    if first.abilities.refuses_existing_write:
        assert total == len(want)  # the storage refused the second of each: never written twice
    else:
        assert total >= len(want)  # this server looks first, then writes the same bytes
    assert not summaries["a"].notes and not summaries["b"].notes
    assert not [t.name for t in threading.enumerate() if t.name.startswith("storage-sync")]


class Cut(io.RawIOBase):
    """A source that gives out half way, as a dropped connection does."""

    def __init__(self, data: bytes):
        self.data, self.at = data, 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        half = len(self.data) // 2
        if self.at >= half:
            raise Offline("the connection dropped")
        piece = self.data[self.at : min(self.at + len(buffer), half)]
        buffer[: len(piece)] = piece
        self.at += len(piece)
        return len(piece)


def test_a_transfer_cut_off_half_way_is_finished_by_the_next_sync(tmp_path, two):
    storage = two[0]
    pc = desktop(tmp_path, "pc", storage).join()
    with_library(tmp_path, pc)
    pc.sync()
    pc.engine.publish_viewer = True
    want = expected(pc)
    real, cut = storage.write, []

    def write(path, source, size, **kw):
        if path.startswith(layout.DISPLAYS) and not cut:
            cut.append(path)
            source = io.BufferedReader(Cut(source.read()))
        return real(path, source, size, **kw)

    storage.write = write
    with pytest.raises(Offline):
        pc.sync()
    storage.write = real
    assert cut and storage.stat(cut[0]) is None  # nothing half written under the real name
    assert not [t.name for t in threading.enumerate() if t.name.startswith("storage-sync")]
    pc.sync()
    assert derived(storage) == want


def test_an_edit_made_while_its_photo_renders_is_not_published(tmp_path, two, monkeypatch):
    storage = two[0]
    pc = desktop(tmp_path, "pc", storage).join()
    with_library(tmp_path, pc)
    pc.sync()
    pc.engine.publish_viewer = True
    target = "2024/trip/IMG_4.jpg"
    h = records.content_hash(pc.files()[target])
    generate = derivatives.generate

    def race(path, content, *rest):
        result = generate(path, content, *rest)
        if content == h:
            pc.sidecar(target, edits={"exposure": -1})
        return result

    monkeypatch.setattr(derivatives, "generate", race)
    pc.sync()
    names = derived(storage)
    assert layout.thumb_file(h) not in names and layout.display_file(h) not in names
    monkeypatch.setattr(derivatives, "generate", generate)
    pc.sync()  # the edit goes up, then its copies
    assert derived(storage) == expected(pc)  # the edited copies; the unedited ones were never made


def test_sftp_parallel_inventory_and_repair(tmp_path, sftp_server):
    from fotothiki.core.storage.sftp import SftpStorage

    server = sftp_server
    folder = server.make_folder(f"t-{secrets.token_hex(6)}")
    storage = SftpStorage(server.host, server.port, server.user, folder, server.key_file, server.known_hosts)
    try:
        storage.check_abilities()
        pc = desktop(tmp_path, "pc", storage).join()
        with_library(tmp_path, pc)
        pc.engine.publish_viewer = pc.engine.parallel_inventory = True
        pc.sync()
        want = expected(pc)
        assert derived(storage) == want
        pc.engine.refresh_viewer = True
        assert made(pc.sync()) == 0
        missing = next(path for path in want if path.startswith(layout.DISPLAYS))
        assert storage.delete(missing)
        assert made(pc.sync()) == 1
        assert derived(storage) == want
        assert not any(t.name.startswith("storage-inventory") for t in threading.enumerate())
    finally:
        storage.close()
